"""Real offline paired runs with newly supplied tests, not output matching."""

import pytest

from xenon.ledger import Ledger
from xenon.regression import Regression

NODE = "test_shipping.py::test_199"
MATERIAL = {
    "test_shipping.py": b"from shipping import fee\nfrom xenon_expect import check\n"
    b"def test_199(order): check(fee(order))\n",
    "conftest.py": b"import pytest\n@pytest.fixture\ndef order(): return 199\n",
    "pytest.ini": b"[pytest]\n",
}
OLD = {"shipping.py": b"def fee(n): return 0\n"}
NEW = {"shipping.py": b"def fee(n): return 8 if n < 200 else 0\n"}


def pair(tmp_path, old=OLD, new=NEW, materials=MATERIAL, ledger=None):
    return Regression(
        tmp_path / "runs",
        ledger
        if ledger is not None
        else Ledger.open(tmp_path / "task.jsonl", task_id="order"),
        materials,
        old,
        new,
        node=NODE,
        requirement="Below 200 charge 8",
        original=0,
        expected=8,
    )


def test_fixed(tmp_path):
    trial = pair(tmp_path)
    trial.run("baseline")
    trial.run("candidate")
    result = trial.report()
    assert result["verdict"] == "fixed_for_scenario", result
    assert [r["actual"] for r in result["runs"]] == [0, 8]
    from xenon.ledger import read_events
    from xenon.ledger.case_history import case_history

    events = read_events(trial.ledger.path)
    assert [row["outcome"] for row in case_history(events, node_id=NODE)] == [
        "failed",
        "passed",
    ]
    assert events[1].payload["regression"]["manifest"] == result["freeze"]["manifest"]
    assert events[3].payload["regression"]["snapshots"] == result["freeze"]["snapshots"]
    assert result["runs"][0]["receipt_id"] != result["runs"][1]["receipt_id"]
    assert (
        result["runs"][0]["check"]["environment"]
        == result["runs"][1]["check"]["environment"]
    )
    with pytest.raises(ValueError, match="retries"):
        trial.run("candidate")
    (trial.root / "baseline/shipping.py").write_text("pass")
    assert trial.report()["verdict"] == "needs_human_review"


@pytest.mark.parametrize(
    "source, verdict",
    [
        ("import missing_shipping_dependency", "unverified"),
        ("def fee(n): raise AssertionError('not the target')", "unverified"),
        ("def fee(n): import pytest; pytest.skip()", "unverified"),
        ("def fee(n): return 7", "not_reproduced"),
        ("def fee(n): return 8", "not_reproduced"),
    ],
)
def test_cannot_reproduce(tmp_path, source, verdict):
    trial = pair(tmp_path, old={"shipping.py": source.encode()})
    trial.run("baseline")
    trial.run("candidate")
    assert trial.report()["verdict"] == verdict


def test_still_failing(tmp_path):
    trial = pair(tmp_path, new={"shipping.py": b"def fee(n): return 1"})
    trial.run("baseline")
    trial.run("candidate")
    assert trial.report()["verdict"] == "still_failing"


@pytest.mark.parametrize("allowed", [True, False])
def test_write_window(tmp_path, allowed):
    trial = pair(tmp_path)
    trial.run("baseline")
    trial.write(
        "candidate",
        "conftest.py",
        MATERIAL["conftest.py"] + b"# changed",
        allowed=allowed,
    )
    if allowed:
        trial.write("candidate", "conftest.py", MATERIAL["conftest.py"], allowed=True)
    trial.run("candidate")
    report = trial.report()
    assert report["verdict"] == "needs_human_review"
    assert [r["actual"] for r in report["runs"]] == [0, 8]
    actions = [entry["action"] for entry in report["audit"]]
    assert actions == (["attempt", "written"] * 2 if allowed else ["denied"])


def test_stale_or_missing(tmp_path):
    trial = pair(tmp_path)
    assert trial.report()["verdict"] == "unverified"
    with pytest.raises(ValueError):
        trial.run("other")
    with pytest.raises(ValueError):
        trial.write("baseline", "unknown", b"")
    (trial.root / "candidate/pytest.ini").unlink()
    trial.run("candidate")
    assert trial.report()["audit"][0]["action"] == "changed"


@pytest.mark.parametrize(
    "path", ["../escape", "/absolute", "C:/test", "xenon_expect.py", "venv/bin/python"]
)
def test_unsafe_input(tmp_path, path):
    with pytest.raises(ValueError):
        pair(tmp_path, old={path: b""})


def test_inputs_must_be_distinct_and_complete(tmp_path):
    for changed in ({"materials": {}}, {"old": {}}, {"new": MATERIAL}):
        with pytest.raises(ValueError):
            pair(tmp_path, **changed)
    with pytest.raises(ValueError):
        Regression(
            tmp_path,
            Ledger.in_memory("t"),
            MATERIAL,
            OLD,
            NEW,
            node=NODE,
            requirement="fee",
            original=8,
            expected=8,
        )
    with pytest.raises(ValueError):
        Regression(
            tmp_path,
            Ledger.in_memory(""),
            MATERIAL,
            OLD,
            NEW,
            node=NODE,
            requirement="fee",
            original=0,
            expected=8,
        )


def test_replaced_workspace_and_changed_ledger(tmp_path):
    from xenon.ledger import LedgerError

    trial = pair(tmp_path)
    (trial.root / "baseline").rename(trial.root / "gone")
    trial.run("baseline")
    assert trial.report()["verdict"] == "needs_human_review"
    trial.ledger.path.write_bytes(b"")
    with pytest.raises(LedgerError):
        trial.report()


@pytest.mark.parametrize("mode", ["plain", "keyed", "memory"])
def test_changed_ledger_after_clean_pair(tmp_path, mode):
    from xenon.ledger import LedgerError

    key = b"fixture" if mode == "keyed" else None
    path = tmp_path / "trial.jsonl"
    ledger = (
        Ledger.in_memory("order")
        if mode == "memory"
        else Ledger.open(path, task_id="order", hmac_key=key)
    )
    trial = pair(tmp_path, ledger=ledger)
    trial.run("baseline")
    trial.run("candidate")
    assert trial.report()["verdict"] == "fixed_for_scenario"
    if mode == "memory":
        ledger.read()[0].payload["requirement"] = "changed"
    else:
        raw = path.read_bytes()
        path.write_bytes(raw.replace(b"Below 200 charge 8", b"Below 200 charge 9", 1))
        disk = Ledger.open(path, hmac_key=key)
        assert disk.last_hash() == ledger.last_hash()
        assert not disk.verify().valid
    with pytest.raises(LedgerError):
        trial.report()


def test_same_snapshot_not_proof(tmp_path):
    trial = pair(tmp_path, new=OLD)
    trial.run("baseline")
    trial.run("candidate")
    assert trial.report()["verdict"] == "unverified"


def test_environment_drift(tmp_path, monkeypatch):
    trial = pair(tmp_path)
    trial.run("baseline")
    extra = tmp_path / "extra"
    dist = extra / "sample-1.dist-info"
    dist.mkdir(parents=True)
    (dist / "METADATA").write_text("Name: sample\nVersion: 1\n")
    monkeypatch.setenv("PYTHONPATH", str(extra))
    trial.run("candidate")
    assert trial.report()["verdict"] == "unverified"


def test_same_line_different_assertion_is_not_a_pair(tmp_path):
    test = (
        b"from shipping import fee\nfrom xenon_expect import check\n"
        b"def test_199(order): check(0) if fee(order) == 0 else check(8)\n"
    )
    trial = pair(tmp_path, materials={**MATERIAL, "test_shipping.py": test})
    trial.run("baseline")
    trial.run("candidate")
    assert trial.report()["verdict"] == "unverified"


def test_verified_disk_snapshot_must_match_the_trial(tmp_path):
    from xenon.ledger import EventKind, EventSource, LedgerError

    trial = pair(tmp_path)
    snapshot = trial.ledger.verified_snapshot()
    assert snapshot[0] is not trial.ledger.read()[0]
    trial.ledger.read()[0].payload["requirement"] = "local change"
    with pytest.raises(LedgerError, match="changed on disk"):
        trial.report()
    other = Ledger.open(trial.ledger.path)
    other.append(EventKind.TRACE_GAP, EventSource.RUNTIME, {})
    assert other.verify().valid
    with pytest.raises(LedgerError, match="changed on disk"):
        trial.report()
