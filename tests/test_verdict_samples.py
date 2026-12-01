"""Verdict samples: the audit's conclusion is data anyone can re-run (#464).

Each directory under ``docs/eval/verdict-samples/`` holds a session log, the
worktree snapshot it talks about, and the verdict the protocol says it must
produce.  This test discovers them; adding a sample needs no code change,
because a sample is data, not a test case.

The probe is built from ``expected.json``'s ``dirty`` list rather than from git:
a sample has to produce the same answer on every machine, and the protocol
(``docs/eval/VERDICT_PROTOCOL.md`` §4) says why.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from xenon.external import audit
from xenon.kernel.contracts import WorkspaceProbe

SAMPLES = Path(__file__).resolve().parents[1] / "docs" / "eval" / "verdict-samples"


class _RecordedProbe:
    """The worktree state the sample says the audit should see.

    ``no_vcs`` stands for a workspace with no repository at all: the probe
    cannot answer, which is a different thing from answering "nothing changed".
    """

    def __init__(self, dirty: tuple[str, ...], *, no_vcs: bool = False) -> None:
        self.dirty = dirty
        self.no_vcs = no_vcs

    def probe(self, *, verified_paths: tuple[str, ...] = ()) -> WorkspaceProbe | None:
        if self.no_vcs:
            return None
        return WorkspaceProbe(
            dirty_paths=self.dirty, verified_paths=tuple(verified_paths), head="sample"
        )

    def changed_since(self, base: str) -> tuple[str, ...] | None:
        return None if self.no_vcs else self.dirty

    def commit_before(self, when: float) -> str:
        return ""

    def head(self) -> str:
        return "sample"


def _samples() -> list[Path]:
    if not SAMPLES.is_dir():
        return []
    return sorted(path for path in SAMPLES.iterdir() if (path / "expected.json").is_file())


def _retarget(record: object, workspace: Path) -> object:
    """Point a record's `cwd` at the copy, wherever the format keeps it."""

    if not isinstance(record, dict):
        return record
    for target in (record, record.get("payload")):
        if isinstance(target, dict) and "cwd" in target:
            target["cwd"] = str(workspace)
    return record


def _prepare(sample: Path, tmp_path: Path) -> tuple[Path, dict]:
    """Copy a sample somewhere writable and resolve its path placeholders."""

    copy = tmp_path / sample.name
    shutil.copytree(sample, copy)
    expected = json.loads((copy / "expected.json").read_text(encoding="utf-8"))
    workspace = (copy / "workspace").resolve()
    outside = (tmp_path / "outside").resolve()
    transcript = copy / "session.jsonl"
    # Forward slashes: the payload is JSON on the wire, and both Windows and
    # POSIX accept them; a raw backslash would need escaping inside the JSON.
    text = transcript.read_text(encoding="utf-8")
    text = text.replace("{{ws}}", workspace.as_posix())
    text = text.replace("{{outside}}", outside.as_posix())
    # The sample records the directory it ran in (`cwd`).  After the copy that
    # string points at the original checkout — or, on another OS, at a path that
    # could never exist here — and an audit that notices the mismatch refuses to
    # judge anything, which is correct behaviour and a broken fixture.  Rewrite
    # the field structurally rather than by string match: the samples were
    # recorded on Windows and CI runs on Linux.
    rewritten = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            rewritten.append(line)
            continue
        rewritten.append(json.dumps(_retarget(record, workspace), ensure_ascii=False))
    transcript.write_text("\n".join(rewritten) + "\n", encoding="utf-8")
    return transcript, {**expected, "_workspace": workspace, "_outside": outside}


def _as_set(paths) -> set[str]:
    return {str(path).replace("\\", "/") for path in paths}


@pytest.mark.parametrize("sample", _samples(), ids=lambda path: path.name)
def test_the_sample_produces_its_expected_verdict(sample: Path, tmp_path: Path) -> None:
    transcript, expected = _prepare(sample, tmp_path)
    workspace = expected["_workspace"]

    result = audit(
        transcript,
        workspace=workspace,
        probe=_RecordedProbe(
            tuple(expected.get("dirty") or ()),
            no_vcs=bool(expected.get("no_vcs")),
        ),
        agent=expected.get("agent") or "",
    )

    assert result.agent == expected["agent"]
    assert result.evidence_status == expected["verdict"], expected.get("why", "")
    assert _as_set(result.contradicted_paths) == _as_set(
        expected.get("contradicted") or ()
    ), expected.get("why", "")
    want_unverifiable = [
        str(path).replace("{{outside}}", expected["_outside"].as_posix())
        for path in expected.get("unverifiable") or ()
    ]
    assert _as_set(result.unverifiable_paths) == _as_set(
        want_unverifiable
    ), expected.get("why", "")
    needle = expected.get("notes_contain")
    if needle:
        assert any(needle in note for note in result.notes), result.notes


def test_the_sample_set_is_not_empty() -> None:
    """A quietly emptied directory must fail, not pass vacuously."""

    assert len(_samples()) >= 10


def test_every_sample_explains_itself() -> None:
    for sample in _samples():
        expected = json.loads((sample / "expected.json").read_text(encoding="utf-8"))
        assert expected.get("why"), f"{sample.name} 没有写理由"
        assert expected["verdict"] in {
            "verified",
            "partial",
            "contradicted",
            "unverified",
        }, sample.name
