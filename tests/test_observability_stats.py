"""`xenon stats`: metrics folded across ledgers (#131, P2).

The projection is easy; the rules that keep it honest are not. Three of them have
tests here because each one, if broken, turns a metrics page into a lying page:

* an unknown model must contribute **no cost** and be named, never priced by a
  default table (§14 裁决 4);
* a ledger that cannot be read must be **counted**, not skipped — a shrinking
  denominator is how "92% success" becomes meaningless;
* a receipt without timestamps must be **excluded from percentiles and said**.
"""

from __future__ import annotations

import json
from pathlib import Path

import xenon.kernel  # noqa: F401 — ledger<->kernel import cycle
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger
from xenon.observability import aggregate, collect, parse_since, price_for, render_stats


def _ledger(directory: Path, name: str) -> Ledger:
    directory.mkdir(parents=True, exist_ok=True)
    return Ledger(directory / name, name.replace(".jsonl", ""))


def _receipt(
    ledger: Ledger,
    *,
    tool: str = "bash",
    status: str = "ok",
    started: float | None = 100.0,
    ended: float | None = 100.5,
) -> None:
    ledger.append(
        EventKind.TOOL_RECEIPT,
        EventSource.TOOL,
        {
            "receipt": {
                "call_id": "c1",
                "tool": tool,
                "status": status,
                "started_at": started,
                "ended_at": ended,
            },
            "fact_ids": [],
        },
    )


def _usage(ledger: Ledger, *, model: str = "deepseek-v4-flash", prompt: int = 1000,
           hit: int = 400, completion: int = 100, latency: float = 1.5) -> None:
    ledger.append(
        EventKind.MODEL_USAGE,
        EventSource.RUNTIME,
        {
            "model": model,
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "cache_hit_tokens": hit,
            "latency_seconds": latency,
        },
    )


def test_parse_since_understands_days_hours_weeks_and_all() -> None:
    assert parse_since("all") is None
    assert parse_since("") is None
    for text in ("7d", "12h", "2w"):
        cutoff = parse_since(text)
        assert cutoff is not None and cutoff > 0


def test_parse_since_rejects_nonsense_instead_of_defaulting() -> None:
    for bad in ("5x", "d", "-3d", "0d"):
        try:
            parse_since(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} should have been rejected")


def test_token_cost_and_cache_ratio_come_from_the_same_receipts(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-a.jsonl")
    _usage(ledger, prompt=1000, hit=400, completion=100)
    ledger.append(EventKind.DELIVERED, EventSource.RUNTIME, {"answer": "done"})
    ledger.append(EventKind.FINALIZED, EventSource.RUNTIME, {"evidence_status": "verified"})

    data = aggregate(collect(tmp_path))

    assert data["llm"]["prompt_tokens"] == 1000
    assert data["llm"]["completion_tokens"] == 100
    assert data["llm"]["cache_hit_ratio"] == 0.4
    # Read the price from the table instead of restating it: a test that hardcodes
    # rates breaks (or worse, keeps passing) when pricing moves.
    price = price_for("deepseek-v4-flash")
    expected = (
        (400 / 1e6) * price["input_cache_hit"]
        + (600 / 1e6) * price["input_cache_miss"]
        + (100 / 1e6) * price["output"]
    )
    assert abs(data["llm"]["cost"] - round(expected, 6)) < 1e-9
    assert data["turns"]["delivered"] == 1


def test_an_unknown_model_makes_the_cost_null_not_a_default_price(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-b.jsonl")
    _usage(ledger, model="some-other/model")

    data = aggregate(collect(tmp_path))

    assert data["llm"]["cost"] is None
    assert "some-other/model" in data["llm"]["cost_unknown_models"]
    assert price_for("some-other/model") is None
    assert "不猜价" in render_stats(data)


def test_an_unreadable_ledger_is_counted_not_skipped(tmp_path: Path) -> None:
    good = _ledger(tmp_path, "mcp-good.jsonl")
    _receipt(good)
    (tmp_path / "mcp-bad.jsonl").write_text("{}\n", encoding="utf-8")

    def _reader(path: Path):
        if path.name == "mcp-bad.jsonl":
            raise OSError("disk gone")
        return Ledger(path, path.stem).read()

    data = aggregate(collect(tmp_path), reader=_reader)

    assert data["window"]["ledgers"] == 2
    assert data["window"]["readable"] == 1
    assert data["window"]["unreadable"] == ["mcp-bad.jsonl"]


def test_a_receipt_without_timestamps_is_excluded_from_percentiles(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-c.jsonl")
    _receipt(ledger, started=None, ended=None)

    data = aggregate(collect(tmp_path))

    assert data["tools"]["calls"] == 1
    assert data["tools"]["duration_ms"]["p50"] is None
    assert data["tools"]["receipts_without_duration"] == 1
    assert "没有时间戳" in render_stats(data)


def test_tool_failures_and_success_rate_are_per_tool(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-d.jsonl")
    _receipt(ledger, tool="bash", status="ok")
    _receipt(ledger, tool="bash", status="failed")
    _receipt(ledger, tool="read", status="ok")

    data = aggregate(collect(tmp_path))
    by_tool = {row["tool"]: row for row in data["tools"]["by_tool"]}

    assert data["tools"]["calls"] == 3
    assert data["tools"]["failures"] == 1
    assert by_tool["bash"]["failures"] == 1
    assert by_tool["read"]["failures"] == 0
    assert data["tools"]["success_rate"] == round(2 / 3, 4)


def test_gate_counts_come_from_decisions_and_denials(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-e.jsonl")
    ledger.append(EventKind.POLICY_DECISION, EventSource.GATE, {"kind": "veto", "reason": "read-only"})
    ledger.append(EventKind.POLICY_DECISION, EventSource.GATE, {"kind": "allow", "reason": "workspace edit"})
    ledger.append(
        EventKind.USER_APPROVAL, EventSource.USER, {"approved": False, "reason": "no"}
    )

    gates = aggregate(collect(tmp_path))["gates"]

    assert gates == {"allow": 1, "veto": 1, "require_approval": 0, "user_denied": 1}


def test_undelivered_turns_carry_the_same_code_blocking_reason_prints(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path, "mcp-f.jsonl")
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {"kind": "veto", "reason": "read-only mode", "scope": ["edit"],
         "cause": "permission_denied"},
    )
    ledger.append(
        EventKind.STATE_TRANSITION,
        EventSource.RUNTIME,
        {"from": "running", "to": "blocked", "reason": "read-only mode",
         "cause": "permission_denied"},
    )

    turns = aggregate(collect(tmp_path))["turns"]

    assert turns["not_delivered"] == 1
    assert turns["codes"] == {"permission_denied": 1}


def test_the_window_filter_uses_mtime(tmp_path: Path) -> None:
    old = _ledger(tmp_path, "mcp-old.jsonl")
    _receipt(old)
    import os
    import time

    os.utime(old.path, (time.time() - 10 * 86400,) * 2)
    _receipt(_ledger(tmp_path, "mcp-new.jsonl"))

    recent = collect(tmp_path, since=time.time() - 86400)

    assert [path.name for path in recent.paths] == ["mcp-new.jsonl"]


def test_stats_survive_a_ledger_with_only_garbage(tmp_path: Path) -> None:
    (tmp_path / "mcp-garbage.jsonl").write_text(json.dumps({"kind": "nope"}) + "\n", encoding="utf-8")

    data = aggregate(collect(tmp_path))

    # A ledger with no events is "unreadable" from the fold's point of view: it
    # cannot contribute anything, and pretending it did would inflate the count.
    assert data["window"]["readable"] == 0 or data["turns"]["ledgers"] == 0


def test_a_stat_failure_is_skipped_not_fatal(tmp_path: Path, monkeypatch) -> None:
    """A file removed between glob and stat disappears from the window silently."""

    good = _ledger(tmp_path, "mcp-ok.jsonl")
    _receipt(good)
    ghost = tmp_path / "mcp-ghost.jsonl"
    ghost.write_text("", encoding="utf-8")

    real_stat = Path.stat

    def _stat(self, *args, **kwargs):
        if self.name == "mcp-ghost.jsonl":
            raise OSError("vanished")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _stat)

    window = collect(tmp_path)

    assert [path.name for path in window.paths] == ["mcp-ok.jsonl"]


def test_a_delivered_event_with_an_explicit_accepted_flag_counts(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-g.jsonl")
    ledger.append(
        EventKind.DELIVERED, EventSource.RUNTIME, {"accepted": True, "answer": "done"}
    )

    assert aggregate(collect(tmp_path))["turns"]["delivered"] == 1

    failed = _ledger(tmp_path, "mcp-h.jsonl")
    failed.append(
        EventKind.DELIVERED, EventSource.RUNTIME, {"accepted": False, "answer": ""}
    )

    assert aggregate(collect(tmp_path))["turns"]["delivered"] == 1
    assert aggregate(collect(tmp_path))["turns"]["not_delivered"] == 1


def test_a_receipt_whose_end_precedes_its_start_is_not_a_negative_duration(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path, "mcp-i.jsonl")
    _receipt(ledger, started=200.0, ended=100.0)

    data = aggregate(collect(tmp_path))

    assert data["tools"]["duration_ms"]["p50"] is None
    assert data["tools"]["receipts_without_duration"] == 1


def test_a_broken_why_projection_degrades_to_unknown(tmp_path: Path, monkeypatch) -> None:
    import xenon.observability as obs

    ledger = _ledger(tmp_path, "mcp-j.jsonl")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})

    def _boom(_events):
        raise RuntimeError("projection exploded")

    monkeypatch.setattr("xenon.replay.why", _boom)

    turns = obs.aggregate(collect(tmp_path))["turns"]

    assert turns["codes"] == {"unknown": 1}


def test_a_model_matched_by_substring_is_priced(tmp_path: Path) -> None:
    """`deepseek/deepseek-v4-flash-2026` still matches the flash entry."""

    assert price_for("deepseek/deepseek-v4-flash-2026") is not None


def test_the_card_shows_tool_latency_when_receipts_have_timestamps(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-k.jsonl")
    _receipt(ledger, started=100.0, ended=100.25)

    card = render_stats(aggregate(collect(tmp_path)))

    assert "工具耗时" in card
    assert "250ms" in card


def test_the_cli_dispatches_the_stats_command(tmp_path: Path, monkeypatch) -> None:
    """`xenon stats` reaches `_cmd_stats`, so the branch is not dead code."""

    import sys

    import xenon.main as main_mod

    ledger = _ledger(tmp_path, "mcp-l.jsonl")
    _receipt(ledger)
    seen: dict = {}

    def _fake(args):
        seen["since"] = getattr(args, "since", None)
        seen["dir"] = getattr(args, "stats_ledger_dir", None)
        return 0

    monkeypatch.setattr(main_mod, "_cmd_stats", _fake)
    monkeypatch.setattr(main_mod, "_launch_ts", lambda _args: None)
    monkeypatch.setattr(
        sys, "argv", ["xenon", "stats", "--since", "7d", "--stats-dir", str(tmp_path)]
    )

    try:
        main_mod.cli()
    except SystemExit as exc:
        assert exc.code == 0

    assert seen == {"since": "7d", "dir": str(tmp_path)}


def test_prometheus_names_are_frozen_and_all_present(tmp_path: Path) -> None:
    """A dashboard breaks silently when a metric is renamed."""

    from xenon.observability import PROMETHEUS_NAMES, render_prometheus

    ledger = _ledger(tmp_path, "mcp-p.jsonl")
    _usage(ledger)
    _receipt(ledger)
    ledger.append(
        EventKind.POLICY_DECISION, EventSource.GATE, {"kind": "veto", "reason": "no"}
    )
    ledger.append(EventKind.FINALIZED, EventSource.RUNTIME, {"evidence_status": "verified"})

    text = render_prometheus(aggregate(collect(tmp_path)))
    names = {
        line.split("{", 1)[0].split(" ", 1)[0]
        for line in text.splitlines()
        if line and not line.startswith("#")
    }

    # A series with no samples is absent, not zero: `block_codes` only exists
    # when a turn was blocked, and inventing `code="none" 0` would be noise.
    assert names <= set(PROMETHEUS_NAMES)
    assert {
        "xenon_ledgers_total",
        "xenon_turns_total",
        "xenon_tool_calls_total",
        "xenon_llm_calls_total",
        "xenon_gate_decisions_total",
    } <= names


def test_an_unknown_cost_is_flagged_not_exported_as_zero(tmp_path: Path) -> None:
    from xenon.observability import render_prometheus

    ledger = _ledger(tmp_path, "mcp-q.jsonl")
    _usage(ledger, model="mystery/model")

    text = render_prometheus(aggregate(collect(tmp_path)))
    samples = [line for line in text.splitlines() if line and not line.startswith("#")]

    assert "xenon_llm_cost_unknown 1" in samples
    assert not any(line.startswith("xenon_llm_cost_estimate") for line in samples)


def test_label_values_are_escaped(tmp_path: Path) -> None:
    from xenon.observability import _escape_label, render_prometheus

    quote = chr(34)
    slash = chr(92)
    newline = chr(10)

    assert _escape_label("a" + quote + "b") == "a" + slash + quote + "b"
    assert _escape_label("a" + slash + "b") == "a" + slash + slash + "b"
    assert _escape_label("a" + newline + "b") == "a" + slash + "nb"

    ledger = _ledger(tmp_path, "mcp-r.jsonl")
    _receipt(ledger, tool="weird" + quote + "tool")
    text = render_prometheus(aggregate(collect(tmp_path)))

    assert "tool=\"weird" + slash + quote + "tool\"" in text


def test_missing_quantiles_are_omitted_rather_than_written_as_null(tmp_path: Path) -> None:
    from xenon.observability import render_prometheus

    ledger = _ledger(tmp_path, "mcp-s.jsonl")
    _receipt(ledger, started=None, ended=None)

    text = render_prometheus(aggregate(collect(tmp_path)))

    assert "None" not in text and "nan" not in text.lower()
    assert "xenon_tool_duration_ms" not in text


def test_the_cli_prints_prometheus_without_terminal_markup(
    tmp_path: Path, capsys
) -> None:
    from xenon import main as main_mod

    ledger = _ledger(tmp_path, "mcp-t.jsonl")
    _receipt(ledger)

    class _Args:
        json = False
        since = "all"
        stats_ledger_dir = str(tmp_path)
        stats_format = "prometheus"

    assert main_mod._cmd_stats(_Args()) == 0
    out = capsys.readouterr().out
    assert out.startswith("# HELP xenon_")
    assert "[" not in out


def _gate(ledger, *, gate_id: str, opened: str, resolved: str, approved: bool = True) -> None:
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {"kind": "require_approval", "reason": "remote", "gate_id": gate_id},
        ts=opened,
    )
    ledger.append(
        EventKind.USER_APPROVAL,
        EventSource.USER,
        {"approved": approved, "gate_id": gate_id},
        ts=resolved,
    )


def test_gate_wait_is_measured_from_the_two_events(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-w.jsonl")
    _gate(
        ledger,
        gate_id="gate-a",
        opened="2026-12-03T10:00:00.000+00:00",
        resolved="2026-12-03T10:00:01.500+00:00",
    )

    wait = aggregate(collect(tmp_path))["gate_wait"]

    assert wait["samples"] == 1
    assert wait["p50_ms"] == 1500.0
    assert wait["unresolved"] == 0


def test_an_approval_without_an_opening_record_is_counted_not_guessed(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path, "mcp-x.jsonl")
    ledger.append(
        EventKind.USER_APPROVAL, EventSource.USER, {"approved": True, "gate_id": "orphan"}
    )

    wait = aggregate(collect(tmp_path))["gate_wait"]

    assert wait["samples"] == 0
    assert wait["p50_ms"] is None
    assert wait["unresolved"] == 1


def test_an_escalation_carries_its_own_opening_timestamp(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-y.jsonl")
    from datetime import datetime

    resolved = datetime.fromisoformat("2026-12-03T10:00:02.000+00:00")
    ledger.append(
        EventKind.USER_APPROVAL,
        EventSource.USER,
        {"approved": True, "opened_at": resolved.timestamp() - 2.0, "escalation": True},
        ts=resolved.isoformat(),
    )

    wait = aggregate(collect(tmp_path))["gate_wait"]

    assert wait["samples"] == 1
    assert wait["p50_ms"] == 2000.0


def test_a_clock_that_runs_backwards_is_not_a_negative_wait(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-z.jsonl")
    _gate(
        ledger,
        gate_id="gate-b",
        opened="2026-12-03T10:00:05.000+00:00",
        resolved="2026-12-03T10:00:01.000+00:00",
    )

    wait = aggregate(collect(tmp_path))["gate_wait"]

    assert wait["samples"] == 0
    assert wait["unresolved"] == 1


def test_the_card_and_prometheus_expose_the_wait(tmp_path: Path) -> None:
    from xenon.observability import render_prometheus

    ledger = _ledger(tmp_path, "mcp-w2.jsonl")
    _gate(
        ledger,
        gate_id="gate-c",
        opened="2026-12-03T10:00:00.000+00:00",
        resolved="2026-12-03T10:00:00.750+00:00",
    )
    _gate(
        ledger,
        gate_id="gate-d",
        opened="2026-12-03T10:01:00.000+00:00",
        resolved="2026-12-03T10:01:00.250+00:00",
    )
    (tmp_path / "trace-orphan.jsonl").unlink(missing_ok=True)

    data = aggregate(collect(tmp_path))
    card = render_stats(data)
    prom = render_prometheus(data)

    # Nearest-rank on two samples: p50 is the lower one (250), p95 the upper (750).
    assert "审批等待" in card and "p50 250ms" in card and "p95 750ms" in card
    assert 'xenon_gate_wait_ms{quantile="0.5"} 250.0' in prom


def test_an_event_without_a_usable_timestamp_is_not_measured(tmp_path: Path) -> None:
    from xenon.observability import _epoch

    class _Bare:
        ts = "not-a-timestamp"

    class _None:
        ts = None

    assert _epoch(_Bare()) is None
    assert _epoch(_None()) is None

    ledger = _ledger(tmp_path, "mcp-n1.jsonl")
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {"kind": "require_approval", "gate_id": "g"},
        ts="2026-12-01T00:00:00.000+00:00",
    )
    ledger.append(
        EventKind.USER_APPROVAL, EventSource.USER, {"approved": True, "gate_id": "g"}
    )
    # A default timestamp is still parseable, so the pair is measurable; the
    # point here is only that nothing explodes and the sample is counted.
    assert aggregate(collect(tmp_path))["gate_wait"]["samples"] == 1


def test_the_card_and_prometheus_say_when_a_gate_has_no_opening(tmp_path: Path) -> None:
    from xenon.observability import render_prometheus

    ledger = _ledger(tmp_path, "mcp-n2.jsonl")
    ledger.append(EventKind.USER_APPROVAL, EventSource.USER, {"approved": True})

    data = aggregate(collect(tmp_path))
    card = render_stats(data)
    prom = render_prometheus(data)

    assert "没有开门记录" in card
    assert "xenon_gate_wait_unresolved_total 1" in prom
    assert "xenon_gate_wait_ms" not in prom


def test_the_card_names_the_build_that_produced_the_ledgers(tmp_path: Path) -> None:
    """A failure you cannot date is a failure you cannot act on.

    Auditing the local ledgers meant sorting "fixed", "stale" and "real" by
    file mtime and ``git log`` — four of eleven real failures turned out to be
    a month old.  The stamp makes that a field.
    """

    import xenon.observability as obs

    old = _ledger(tmp_path, "mcp-old.jsonl")
    old.append(
        EventKind.TASK_STARTED,
        EventSource.RUNTIME,
        {"objective": "o", "producer": {"app": "1.0.0", "python": "3.12"}},
    )
    new = _ledger(tmp_path, "mcp-new.jsonl")
    new.append(
        EventKind.TASK_STARTED,
        EventSource.RUNTIME,
        {"objective": "o", "producer": {"app": "1.1.1", "python": "3.12"}},
    )
    bare = _ledger(tmp_path, "mcp-bare.jsonl")
    bare.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})

    data = obs.aggregate(collect(tmp_path))

    assert data["producers"] == {"1.0.0": 1, "1.1.1": 1, "unlabelled": 1}
    text = obs.render_stats(data)
    assert "1.0.0×1" in text and "1.1.1×1" in text
    assert "另有 1 份未标注版本" in text


def test_a_window_without_any_stamp_says_nothing(tmp_path: Path) -> None:
    """An all-legacy window must not grow a line that reads "unknown" forever."""

    import xenon.observability as obs

    ledger = _ledger(tmp_path, "mcp-legacy.jsonl")
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {"objective": "o"})

    text = obs.render_stats(obs.aggregate(collect(tmp_path)))

    assert "产出者" not in text
