"""Another agent's log may only make claims; the worktree decides the facts.

The temptation this guards against is real and specific: a transcript contains
tool results, including test output that says "12 passed".  Reading those as
evidence would let the party under review certify itself, which is the one
thing Xenon exists to prevent.  These tests pin the split.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Iterable

import pytest

from xenon.external import (
    ClaimedChange,
    ExternalAudit,
    Finding,
    audit,
    read_claude_code_claims,
    redact_paths,
    render_audit,
    to_report,
)
from xenon.kernel.contracts import PropositionKind, WorkspaceProbe


class FakeProbe:
    """Stands in for GitWorktreeProbe; no git involved."""

    def __init__(
        self,
        *,
        dirty: tuple[str, ...] = (),
        since: dict[str, tuple[str, ...]] | None = None,
        head: str = "head123",
        base: str = "",
        tracked: tuple[str, ...] = (),
    ) -> None:
        self.dirty = dirty
        self.since = since or {}
        self._head = head
        self.base = base
        self._known_paths = frozenset((*tracked, *dirty))

    def probe(self, *, verified_paths: tuple[str, ...] = ()) -> WorkspaceProbe:
        return WorkspaceProbe(
            dirty_paths=self.dirty,
            verified_paths=tuple(verified_paths),
            head=self._head,
        )

    def changed_since(self, base: str) -> tuple[str, ...] | None:
        return self.since.get(base, self.dirty)

    def known_paths(self, paths: Iterable[str], *, base: str = "") -> frozenset[str]:
        return self._known_paths.intersection(paths)

    def commit_before(self, when: float) -> str:
        return self.base

    def head(self) -> str:
        return self._head


def _write_transcript(path: Path, events: list[dict]) -> Path:
    path.write_text(
        "\n".join(json.dumps(event, ensure_ascii=False) for event in events) + "\n",
        encoding="utf-8",
    )
    return path


def _tool_use(name: str, payload: dict, identifier: str = "t1") -> dict:
    return {
        "type": "assistant",
        "timestamp": "2026-11-06T10:00:00.000Z",
        "message": {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": identifier, "name": name, "input": payload}
            ],
        },
    }


def test_a_claim_matches_the_worktree(tmp_path: Path) -> None:
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [_tool_use("Edit", {"file_path": str(tmp_path / "calc.py")})],
    )
    probe = FakeProbe(dirty=("calc.py",))

    result = audit(transcript, workspace=tmp_path, probe=probe)

    assert [item.path for item in result.claimed_changes] == ["calc.py"]
    assert result.findings == (Finding("calc.py", True, "工作区确有改动（calc.py）"),)
    assert result.evidence_status == "verified"


def test_a_claim_the_worktree_does_not_show_is_contradicted(tmp_path: Path) -> None:
    """The core case: the log says the file was edited, the disk disagrees."""

    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [_tool_use("Write", {"file_path": str(tmp_path / "ghost.py")})],
    )

    result = audit(transcript, workspace=tmp_path, probe=FakeProbe(dirty=()))

    assert result.contradicted_paths == ("ghost.py",)
    assert result.evidence_status == "contradicted"


def test_a_tool_result_saying_tests_passed_is_not_evidence(tmp_path: Path) -> None:
    """A transcript can claim anything.  Nothing in it becomes a fact."""

    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [
            _tool_use("Bash", {"command": "python -m pytest -q"}),
            _tool_use("Bash", {"command": "pytest --token=private"}, "t2"),
            _tool_use("Bash", {"command": "pytest"}, "missing"),
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "t2", "is_error": True},
                        {
                            "type": "tool_result",
                            "tool_use_id": "t1",
                            "content": "12 passed in 0.4s",
                            "is_error": False,
                        }
                    ],
                },
            },
        ],
    )

    result = audit(transcript, workspace=tmp_path, probe=FakeProbe(dirty=()))

    # The command is recorded as a claim; it never becomes a test fact, so the
    # run cannot be "verified" on the strength of its own output.
    assert [item.command for item in result.claimed_commands] == [
        "python -m pytest -q", "pytest --token=private", "pytest",
    ]
    assert [item.result_is_error for item in result.claimed_commands] == [False, True, None]
    tools = to_report(result)["tools"]
    assert tools["commands_not_verified"] == tools["calls"] == 3
    assert tools["failures"] == 0
    assert tools["reported_command_results"] == {"failed": 1, "returned": 1, "unknown": 1}
    assert "--token=private" not in json.dumps(to_report(result))
    assert result.evidence_status == "unverified"
    assert to_report(result)["tools"]["tests"] == []


def test_claude_drops_only_the_write_or_edit_that_reported_an_error(
    tmp_path: Path,
) -> None:
    results = [
        {"type": "tool_result", "tool_use_id": "retry", "is_error": False},
        {"type": "tool_result", "tool_use_id": "edit", "is_error": True},
        {"type": "tool_result", "tool_use_id": "write", "is_error": True},
        {"type": "tool_result", "is_error": True},
        {"type": "tool_result", "tool_use_id": " ", "is_error": True},
        {"type": "tool_result", "tool_use_id": "legacy", "is_error": "false"},
    ]
    transcript = _write_transcript(
        tmp_path / "claude.jsonl",
        [
            _tool_use("Write", {"file_path": "absent.py"}, "write"),
            _tool_use("Edit", {"file_path": "ok.py"}, "edit"),
            _tool_use("Write", {"file_path": "ok.py"}, "retry"),
            _tool_use("Edit", {"file_path": "old.py"}, "legacy"),
            _tool_use("Write", {"file_path": "pending.py"}, " "),
            {"type": "user", "message": {"content": results}},
        ],
    )

    audit_result = audit(
        transcript, workspace=tmp_path, probe=FakeProbe(dirty=("ok.py",))
    )

    assert [(c.path, c.calls) for c in audit_result.claimed_changes] == [
        ("ok.py", 1),
        ("old.py", 1),
        ("pending.py", 1),
    ]
    assert audit_result.claimed_changes[0].kind is PropositionKind.FILE_CREATED
    assert audit_result.contradicted_paths == ("old.py", "pending.py")


def test_work_committed_by_the_session_counts_via_the_baseline(tmp_path: Path) -> None:
    """A clean worktree is not the same as "nothing was done"."""

    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [_tool_use("Edit", {"file_path": str(tmp_path / "calc.py")})],
    )
    probe = FakeProbe(dirty=(), since={"abc1234": ("calc.py",)}, base="abc1234")

    result = audit(transcript, workspace=tmp_path, probe=probe)

    assert result.base == "abc1234"
    assert result.verified_paths == ("calc.py",)
    assert result.evidence_status == "verified"


def test_an_unclaimed_change_is_reported_but_not_called_a_lie(tmp_path: Path) -> None:
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [_tool_use("Edit", {"file_path": str(tmp_path / "calc.py")})],
    )
    probe = FakeProbe(dirty=("calc.py", "generated.py"))

    result = audit(transcript, workspace=tmp_path, probe=probe)

    assert result.unclaimed_paths == ("generated.py",)
    # A formatter or a shell command can dirty a file; the report states it and
    # stops there.  It is a gap, not a contradiction.
    assert result.evidence_status == "partial"


def test_an_unobservable_workspace_proves_nothing(tmp_path: Path) -> None:
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [_tool_use("Edit", {"file_path": str(tmp_path / "calc.py")})],
    )

    class BlindProbe:
        def probe(self, *, verified_paths: tuple[str, ...] = ()):
            return None

        def changed_since(self, base: str):
            return None

        def commit_before(self, when: float) -> str:
            return ""

        def head(self) -> str:
            return ""

    result = audit(transcript, workspace=tmp_path, probe=BlindProbe())

    assert result.verified_paths == ()
    assert result.contradicted_paths == ()
    assert result.unverifiable_paths
    assert result.evidence_status == "unverified"
    assert result.notes


def test_multiple_edits_to_one_file_are_one_claim(tmp_path: Path) -> None:
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [
            _tool_use("Edit", {"file_path": str(tmp_path / "calc.py")}, "t1"),
            _tool_use("Edit", {"file_path": str(tmp_path / "calc.py")}, "t2"),
        ],
    )

    claims, _, _ = read_claude_code_claims(transcript, workspace=tmp_path)

    assert len(claims) == 1
    assert claims[0].calls == 2
    assert claims[0].kind is PropositionKind.FILE_CHANGED


def test_a_write_then_edit_is_a_changed_file_not_a_created_one(tmp_path: Path) -> None:
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [
            _tool_use("Write", {"file_path": str(tmp_path / "new.py")}, "t1"),
            _tool_use("Edit", {"file_path": str(tmp_path / "new.py")}, "t2"),
        ],
    )

    claims, _, _ = read_claude_code_claims(transcript, workspace=tmp_path)

    assert claims[0].kind is PropositionKind.FILE_CHANGED


def test_a_truncated_transcript_does_not_abort_the_audit(tmp_path: Path) -> None:
    path = tmp_path / "session.jsonl"
    path.write_text(
        json.dumps(_tool_use("Edit", {"file_path": str(tmp_path / "calc.py")})) + "\n"
        + '{"type": "assistant", "message": {"content": [',
        encoding="utf-8",
    )

    claims, _, _ = read_claude_code_claims(path, workspace=tmp_path)

    assert [item.path for item in claims] == ["calc.py"]


def test_a_path_outside_the_workspace_is_reported_as_written(tmp_path: Path) -> None:
    outside = str(tmp_path.parent / "elsewhere.py")
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [_tool_use("Edit", {"file_path": outside})],
    )

    result = audit(transcript, workspace=tmp_path, probe=FakeProbe(dirty=()))

    # Xenon cannot observe it, so it can neither confirm nor refute the claim.
    assert result.contradicted_paths == ()
    assert result.unverifiable_paths == (outside,)
    assert result.evidence_status == "unverified"


def test_the_report_never_claims_a_verified_answer(tmp_path: Path) -> None:
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [_tool_use("Edit", {"file_path": str(tmp_path / "calc.py")})],
    )
    result = audit(transcript, workspace=tmp_path, probe=FakeProbe(dirty=("calc.py",)))

    report = to_report(result)

    # "Files changed" was proven.  "The change is correct" was not, so the
    # answer is never marked verified on the strength of a dirty file.
    assert report["status"]["evidence_status"] == "verified"
    assert report["status"]["verification_scope"] == "file_path"
    assert report["status"]["answer_verified"] is False
    assert report["status"]["content_verified"] is False
    assert report["status"]["behavior_verified"] is False
    assert report["limits"]["note"]


def test_render_says_claim_and_observation_not_receipt(tmp_path: Path) -> None:
    result = ExternalAudit(
        agent="claude-code",
        workspace=str(tmp_path),
        session="abc123",
        claimed_changes=(ClaimedChange("a.py", PropositionKind.FILE_CHANGED, ("Edit",), 1),),
        findings=(Finding("a.py", True, "工作区确有改动"),),
        dirty_paths=("a.py",),
        base="deadbeef",
    )

    text = render_audit(result)

    assert "External Audit" in text
    assert "日志声明" in text
    assert "工作区实测" in text
    assert "receipt" not in text.lower()


# ── adapter selection (§11.4) ────────────────────────────────────────


def test_detection_names_the_adapter_it_used(tmp_path: Path) -> None:
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [_tool_use("Edit", {"file_path": str(tmp_path / "calc.py")})],
    )

    result = audit(transcript, workspace=tmp_path, probe=FakeProbe(dirty=("calc.py",)))

    assert result.agent == "claude-code"
    assert result.claimed_changes


def test_an_unreadable_format_yields_no_claims_and_says_so(tmp_path: Path) -> None:
    # Xenon's own ledger shape: JSONL, but not a transcript any adapter reads.
    transcript = _write_transcript(
        tmp_path / "ledger.jsonl",
        [
            {"kind": "task_started", "seq": 1, "payload": {"objective": "x"}},
            {"kind": "finalized", "seq": 2, "payload": {"evidence_status": "verified"}},
        ],
    )

    result = audit(transcript, workspace=tmp_path, probe=FakeProbe(dirty=("calc.py",)))

    assert result.claimed_changes == ()
    assert result.claimed_commands == ()
    assert result.agent == "unknown"
    assert any("无法识别" in note for note in result.notes)
    # No claim was parsed, so nothing may be presented as "unclaimed" either.
    assert result.unclaimed_paths == ()
    assert result.findings == ()
    assert result.evidence_status == "unverified"


def test_an_explicit_unknown_agent_does_not_fall_back_to_sniffing(tmp_path: Path) -> None:
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [_tool_use("Edit", {"file_path": str(tmp_path / "calc.py")})],
    )

    result = audit(
        transcript,
        workspace=tmp_path,
        probe=FakeProbe(dirty=("calc.py",)),
        agent="some-other-agent",
    )

    # The caller asked for a specific parser; using another one would attribute
    # claims to the wrong agent.
    assert result.agent == "some-other-agent"
    assert result.claimed_changes == ()
    assert any("无法识别" in note for note in result.notes)


def test_an_explicit_agent_reads_a_transcript_sniffing_would_skip(tmp_path: Path) -> None:
    # The tool call is there, but the record shape sniffing looks for is not:
    # explicit selection must still parse it.
    transcript = _write_transcript(
        tmp_path / "weekend.jsonl",
        [
            {
                "type": "assistant",
                "message": {"content": [{"type": "tool_use", "name": "Edit",
                                         "input": {"file_path": "calc.py"}}]},
            }
        ],
    )

    result = audit(
        transcript,
        workspace=tmp_path,
        probe=FakeProbe(dirty=("calc.py",)),
        agent="claude-code",
    )

    assert result.agent == "claude-code"
    assert [item.path for item in result.claimed_changes] == ["calc.py"]


def _cli_args(**overrides):
    from argparse import Namespace

    base = {
        "json": False,
        "comment": False,
        "out": None,
        "strict": False,
        "base": None,
        "agent": "",
        "workspace": str(Path.cwd()),
    }
    base.update(overrides)
    return Namespace(**base)


def test_the_audit_cli_writes_artifacts(tmp_path: Path) -> None:
    from xenon.main import _cmd_audit_external

    transcript = tmp_path / "session.jsonl"
    transcript.write_text("", encoding="utf-8")
    out = tmp_path / "out"

    code = _cmd_audit_external(
        str(transcript), _cli_args(json=True, out=str(out))
    )

    assert code == 0
    artifact = out / "session.audit.json"
    assert artifact.is_file()
    report = json.loads(artifact.read_text(encoding="utf-8"))
    assert report["status"]["evidence_status"] in {
        "verified",
        "partial",
        "unverified",
        "contradicted",
    }


def _path_display_snapshot_result() -> ExternalAudit:
    inside = "src/MixedCase.py"
    outside = "/opt/xenon461-private/outside.py"
    return ExternalAudit(
        agent="claude-code",
        workspace="/home/xenon461-demo/repo",
        session="session",
        claimed_changes=(
            ClaimedChange(inside, PropositionKind.FILE_CHANGED, ("Edit",), 1),
            ClaimedChange(
                outside, PropositionKind.FILE_CHANGED, ("Edit",), 1, absolute=True
            ),
        ),
        findings=(
            Finding(inside, True, f"工作区确有改动（{inside}）"),
            Finding(outside, False, "不在审计工作区内，无法核验", verifiable=False),
        ),
        dirty_paths=(inside,),
        base="base123",
        head="head123",
    )


@pytest.mark.parametrize("snapshot_suffix", ["md", "json"])
def test_audit_cli_default_output_matches_upstream_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    snapshot_suffix: str,
) -> None:
    from xenon.main import cli

    transcript = tmp_path / "session.jsonl"
    transcript.touch()
    snapshot_result = _path_display_snapshot_result()
    monkeypatch.setattr("xenon.external.audit", lambda *args, **kwargs: snapshot_result)
    argv = ["xenon", "audit-external", str(transcript), "--workspace", str(tmp_path)]
    if snapshot_suffix == "json":
        argv.append("--json")
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exit_info:
        cli()

    snapshots = Path(__file__).parent / "fixtures" / "external-audit"
    expected = (snapshots / f"default.{snapshot_suffix}").read_bytes().replace(b"\r\n", b"\n")
    if snapshot_suffix == "md":
        expected += b"\n"  # The CLI prints a newline after the Markdown body.
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.encode("utf-8") == expected


@pytest.mark.parametrize("output_format", ["markdown", "json", "comment"])
@pytest.mark.parametrize("redact", [False, True], ids=["default", "redact"])
def test_audit_cli_path_display(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output_format: str,
    redact: bool,
) -> None:
    from xenon.main import cli

    root = tmp_path.resolve()
    home = root / "synthetic-home-461"
    workspace = home / "repo"
    workspace.mkdir(parents=True)
    inside = "src/MixedCase.py"
    missing = "docs/Missing.py"
    home_file = str(home / "private.py")
    outside_file = str(root / "synthetic-home-461-backup" / "outside.py")
    declared = str(root / "other-repo")
    paths = (str(workspace / inside), home_file, outside_file, missing)
    events = [
        _tool_use("Edit", {"file_path": path}, f"edit-{index}")
        for index, path in enumerate(paths)
    ]
    events[0]["cwd"] = declared
    events.append(_tool_use("Bash", {"command": "echo sample-command"}, "command-1"))
    transcript = _write_transcript(root / "session.jsonl", events)
    probe = FakeProbe(dirty=(inside,), base="base123")
    monkeypatch.setattr("xenon.catalog.worktree.GitWorktreeProbe", lambda _: probe)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))

    argv = ["xenon", "audit-external", str(transcript), "--workspace", str(workspace)]
    if output_format == "json":
        argv.append("--json")
    elif output_format == "comment":
        argv.extend(["--comment", "--out", str(root / "reports")])
    if redact:
        argv.append("--redact")
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exit_info:
        cli()
    captured = capsys.readouterr()
    assert exit_info.value.code == 0, captured.err.strip().splitlines()[-1:]
    output = captured.out
    if output_format == "comment":
        output = (root / "reports" / "session.comment.md").read_text(encoding="utf-8")

    def outside_label(path: str) -> str:
        digest = hashlib.sha256(path.encode("utf-8")).hexdigest()[:8]
        return f"‹outside:{digest}›"

    shown_workspace = "~/repo" if redact else str(workspace)
    shown_home = "~/private.py" if redact else home_file
    shown_outside = outside_label(outside_file) if redact else outside_file
    shown_declared = outside_label(declared) if redact else declared
    assert shown_outside != shown_declared

    if output_format == "json":
        report = json.loads(output)
        assert report["status"]["evidence_status"] == "partial"
        assert report["tools"]["calls"] == 1
        assert report["task"]["workspace"] == shown_workspace
        assert report["replay"]["ledger"] == shown_workspace
        assert report["limits"]["declared_workspace"] == shown_declared
        assert {claim["target"]: claim["status"] for claim in report["claims"]} == {
            inside: "bound",
            missing: "out_of_scope",
            shown_home: "out_of_scope",
            shown_outside: "out_of_scope",
        }
        assert set(report["delivery"]["out_of_scope_paths"]) == {
            missing,
            shown_home,
            shown_outside,
        }
        assert any(
            shown_declared in note and shown_workspace in note
            for note in report["notes"]
        )
        assert any(
            claim["target"] == missing and shown_declared in claim["reason"]
            for claim in report["claims"]
        )
    else:
        for path in (inside, missing, shown_home, shown_outside, shown_workspace):
            assert f"`{path}`" in output
        assert output.count(shown_declared) >= 3
        assert "改动 4 个文件 · 命令 1 条" in output

    if redact:
        assert "synthetic-home-461" not in output
        assert "other-repo" not in output
        assert "outside.py" not in output


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permits colons in file names")
def test_redact_keeps_windows_shaped_posix_worktree_paths(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    bound = "C:/src/Bound.py"
    clean = "C:/src/Clean.py"
    unclaimed = "C:/src/Unclaimed.py"
    foreign = "D:/external/Foreign.py"
    for path in (bound, clean):
        candidate = workspace / path
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.touch()
    events = [
        _tool_use("Edit", {"file_path": path}, f"edit-{index}")
        for index, path in enumerate((bound, clean, foreign))
    ]
    events[0]["cwd"] = str(workspace)
    events[-1]["cwd"] = "D:/external/repo"
    transcript = _write_transcript(tmp_path / "session.jsonl", events)
    source = audit(
        transcript,
        workspace=workspace,
        probe=FakeProbe(dirty=(bound, unclaimed), tracked=(clean,)),
        confirm_path_scope=True,
    )

    redacted = redact_paths(source, home=tmp_path)
    report = to_report(redacted)

    assert report["delivery"]["receipt_paths"] == [bound, unclaimed]
    assert report["delivery"]["verified_paths"] == [bound]
    assert [gap["target"] for gap in report["gaps"]] == [unclaimed]
    foreign_label = f"‹outside:{hashlib.sha256(foreign.encode('utf-8')).hexdigest()[:8]}›"
    assert {claim["target"]: claim["status"] for claim in report["claims"]} == {
        bound: "bound",
        clean: "contradicted",
        foreign_label: "out_of_scope",
    }
    bound_reason = next(
        claim["reason"] for claim in report["claims"] if claim["target"] == bound
    )
    assert bound_reason == f"工作区确有改动（{bound}）"
    markdown = render_audit(redacted)
    for path in (bound, clean, unclaimed):
        assert f"`{path}`" in markdown
    assert foreign not in markdown


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permits colons in file names")
@pytest.mark.parametrize(
    ("cwd", "native_absolute", "deleted", "kept"),
    [
        ("local", False, False, True),
        ("local", False, True, True),
        (None, True, False, True),
        (None, False, False, False),
        ("foreign", False, False, False),
    ],
    ids=["clean", "deleted", "absolute-mapped-to-worktree", "missing-cwd", "foreign-cwd"],
)
def test_redact_classifies_claim_paths_from_the_session_workspace(
    tmp_path: Path,
    cwd: str | None,
    native_absolute: bool,
    deleted: bool,
    kept: bool,
) -> None:
    workspace = tmp_path / "repo"
    workspace.mkdir()
    name = "C:/src/Clean.py"
    candidate = workspace / name
    candidate.parent.mkdir(parents=True)
    candidate.touch()
    if deleted:
        candidate.unlink()
    log_path = str(candidate) if native_absolute else name
    event = _tool_use("Edit", {"file_path": log_path})
    if cwd is not None:
        event["cwd"] = str(workspace) if cwd == "local" else "D:/external/repo"
    transcript = _write_transcript(tmp_path / "session.jsonl", [event])
    source = audit(
        transcript,
        workspace=workspace,
        probe=FakeProbe(dirty=(name,) if deleted else (), tracked=(name,)),
        confirm_path_scope=True,
    )

    redacted = redact_paths(source, home=tmp_path)

    label = name if kept else f"‹outside:{hashlib.sha256(name.encode('utf-8')).hexdigest()[:8]}›"
    assert redacted.claimed_changes[0].path == redacted.findings[0].path == label
    assert redacted.evidence_status == source.evidence_status
    if deleted:
        assert to_report(redacted)["claims"][0]["reason"] == f"工作区确有改动（{label}）"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permits colons in file names")
def test_redact_requires_repository_evidence_for_ambiguous_paths(tmp_path: Path) -> None:
    name = "R:/Unconfirmed.py"
    event = _tool_use("Edit", {"file_path": name})
    event["cwd"] = str(tmp_path)
    transcript = _write_transcript(tmp_path / "session.jsonl", [event])
    source = audit(
        transcript, workspace=tmp_path, probe=FakeProbe(), confirm_path_scope=True
    )

    redacted = redact_paths(source, home=tmp_path)

    label = f"‹outside:{hashlib.sha256(name.encode('utf-8')).hexdigest()[:8]}›"
    assert redacted.claimed_changes[0].path == redacted.findings[0].path == label


def test_git_confirms_names_from_index_head_and_base_within_workspace(tmp_path: Path) -> None:
    from xenon.catalog.worktree import GitWorktreeProbe

    workspace = tmp_path / "repo"
    workspace.mkdir()
    for name in ("clean.py", "staged.py", "committed.py"):
        (workspace / name).touch()
    (tmp_path / "elsewhere.py").touch()

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
             "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
            cwd=tmp_path,
            text=True,
        ).strip()

    git("init", "-q", "--template=")
    git("add", ".")
    git("commit", "-qm", "Seed tracked paths")
    base = git("rev-parse", "HEAD")
    git("rm", "-q", "repo/committed.py")
    git("commit", "-qm", "Remove tracked path")
    git("rm", "-q", "repo/staged.py")
    (workspace / "untracked.py").touch()

    requested = {"clean.py", "staged.py", "committed.py", "untracked.py", "elsewhere.py"}
    probe = GitWorktreeProbe(workspace)

    assert probe.known_paths(requested) == {"clean.py", "staged.py", "untracked.py"}
    assert probe.known_paths(requested, base=base) == requested - {"elsewhere.py"}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permits colons in file names")
def test_redact_distinguishes_claim_paths_from_worktree_paths(tmp_path: Path) -> None:
    name = "R:/example.py"
    source = ExternalAudit(
        agent="claude-code",
        workspace=str(tmp_path),
        claimed_changes=(
            ClaimedChange(name, PropositionKind.FILE_CHANGED, ("Edit",), 1, absolute=True),
        ),
        findings=(Finding(name, False, "无法核验", verifiable=False),),
        dirty_paths=(name,),
        unclaimed_paths=(name,),
        unclaimed_silent=(name,),
        _worktree_paths_are_relative=True,
    )

    redacted = redact_paths(source, home=tmp_path)
    report = to_report(redacted)

    label = f"‹outside:{hashlib.sha256(name.encode('utf-8')).hexdigest()[:8]}›"
    assert report["claims"][0]["target"] == label
    assert report["delivery"]["out_of_scope_paths"] == [label]
    assert report["delivery"]["receipt_paths"] == [name]
    assert report["gaps"][0]["target"] == name


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permits colons in file names")
def test_redact_uses_each_claim_target_in_its_worktree_reason(tmp_path: Path) -> None:
    observed_path = "R:/Sample.py"
    source = ExternalAudit(
        agent="codex",
        workspace=str(tmp_path),
        claimed_changes=tuple(
            ClaimedChange(path, PropositionKind.FILE_CHANGED, ("Edit",), 1, absolute=True)
            for path in (observed_path, observed_path.lower())
        ),
        findings=(
            Finding(observed_path, True, f"工作区确有改动（{observed_path}）"),
        ),
        dirty_paths=(observed_path,),
        _worktree_paths_are_relative=True,
    )

    redacted = redact_paths(source, home=tmp_path)
    report = to_report(redacted)

    assert report["delivery"]["receipt_paths"] == [observed_path]
    labels = [claim["target"] for claim in report["claims"]]
    assert all(label.startswith("‹outside:") for label in labels)
    assert len(set(labels)) == 2
    assert [claim["status"] for claim in report["claims"]] == ["bound", "unresolved"]
    assert report["claims"][0]["reason"] == f"工作区确有改动（{labels[0]}）"
    assert not report["claims"][1]["reason"]
    assert redacted.findings[0].detail == f"工作区确有改动（{labels[0]}）"
    assert to_report(redact_paths(redacted, home=tmp_path)) == report


def test_redact_preserves_distinct_git_and_claim_case(tmp_path: Path) -> None:
    claimed = "src/mixedcase.py"
    observed = "src/MixedCase.py"
    transcript = _write_transcript(
        tmp_path / "session.jsonl", [_tool_use("Edit", {"file_path": claimed})]
    )
    source = audit(transcript, workspace=tmp_path, probe=FakeProbe(dirty=(observed,)))

    redacted = redact_paths(source, home=tmp_path)
    report = to_report(redacted)

    assert report["claims"][0]["target"] == claimed
    assert report["claims"][0]["status"] != "bound"
    assert report["gaps"][0]["target"] == observed
    assert report["delivery"]["receipt_paths"] == [observed]
    assert to_report(redact_paths(redacted, home=tmp_path)) == report


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permits colons in file names")
def test_redact_keeps_the_cwd_of_each_codex_turn(tmp_path: Path) -> None:
    local = "C:/src/Deleted.py"
    foreign = "D:/src/External.py"
    events = [{"type": "session_meta", "payload": {"cwd": str(tmp_path)}}]
    for path, cwd in ((local, str(tmp_path)), (foreign, "D:/another-repo")):
        events.extend([
            {"type": "turn_context", "payload": {"cwd": cwd}},
            {"type": "response_item", "payload": {
                "type": "custom_tool_call", "name": "apply_patch",
                "input": f"*** Begin Patch\n*** Delete File: {path}\n*** End Patch",
            }},
        ])
    transcript = _write_transcript(tmp_path / "session.jsonl", events)
    source = audit(
        transcript, workspace=tmp_path, probe=FakeProbe(dirty=(local,)), confirm_path_scope=True
    )

    report = to_report(redact_paths(source, home=tmp_path))

    label = f"‹outside:{hashlib.sha256(foreign.encode('utf-8')).hexdigest()[:8]}›"
    assert {claim["target"]: claim["status"] for claim in report["claims"]} == {
        local: "bound",
        label: "out_of_scope",
    }


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permits colons in file names")
def test_redact_keeps_conservative_scope_for_combined_claims(tmp_path: Path) -> None:
    name = "R:/example.py"
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [
            _tool_use("Edit", {"file_path": str(tmp_path / name)}, "native"),
            _tool_use("Edit", {"file_path": r"R:\example.py"}, "non-native"),
        ],
    )
    source = audit(transcript, workspace=tmp_path, probe=FakeProbe())

    redacted = redact_paths(source, home=tmp_path)

    label = f"‹outside:{hashlib.sha256(name.encode('utf-8')).hexdigest()[:8]}›"
    assert [claim.path for claim in redacted.claimed_changes] == [label]
    assert redacted.claimed_changes[0].calls == 2
    assert [finding.path for finding in redacted.findings] == [label]


def test_audit_cli_redacts_both_spellings_of_symlinked_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from xenon.main import cli

    root = tmp_path.resolve()
    real_home = root / "actual-home"
    workspace = real_home / "repo"
    workspace.mkdir(parents=True)
    home = root / "home-link"
    try:
        home.symlink_to(real_home, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks are unavailable")
    transcript = _write_transcript(
        root / "session.jsonl",
        [
            _tool_use("Edit", {"file_path": str(real_home / "physical.py")}, "real"),
            _tool_use("Edit", {"file_path": str(home / "alias.py")}, "alias"),
        ],
    )
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setattr("xenon.catalog.worktree.GitWorktreeProbe", lambda _: FakeProbe())
    argv = ["xenon", "audit-external", str(transcript), "--workspace", str(home / "repo")]
    monkeypatch.setattr(sys, "argv", [*argv, "--json", "--redact"])
    with pytest.raises(SystemExit) as exit_info:
        cli()

    assert exit_info.value.code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["task"]["workspace"] == "~/repo"
    assert set(report["delivery"]["out_of_scope_paths"]) == {"~/physical.py", "~/alias.py"}


def test_redact_paths_handles_foreign_paths_and_home_boundaries(tmp_path: Path) -> None:
    home = tmp_path / "home"
    relative_paths = ("./src/MixedCase.py", r"local\KeepCase.py", "../other.py", "C:relative.py")
    outside_paths = (
        str(home / ".." / "other.py"),
        r"C:\Users\audit-demo\private.py",
        r"\\audit-server\share\private.py",
    )
    paths = (*relative_paths, str(home / "dir" / ".." / "kept.py"), *outside_paths)
    result = ExternalAudit(agent="claude-code", workspace=str(home), dirty_paths=paths)

    redacted = redact_paths(result, home=home)

    assert redacted.workspace == "~"
    expected_outside = tuple(
        f"‹outside:{hashlib.sha256(path.encode('utf-8')).hexdigest()[:8]}›"
        for path in outside_paths
    )
    assert redacted.dirty_paths == (
        *relative_paths,
        "~/kept.py",
        *expected_outside,
    )
    assert result.workspace == str(home)
    assert result.dirty_paths == paths


def test_redact_paths_preserves_links_when_short_hashes_collide(tmp_path: Path) -> None:
    # These pairs share the first eight SHA-256 digits within each pair.
    bound = "/opt/xenon461-collision/item-29999.py"
    outside = "/opt/xenon461-collision/item-56975.py"
    named = "/opt/xenon461-collision/unclaimed-2214.py"
    silent = "/opt/xenon461-collision/unclaimed-87981.py"
    result = ExternalAudit(
        agent="claude-code",
        workspace=str(tmp_path),
        claimed_changes=tuple(
            ClaimedChange(path, PropositionKind.FILE_CHANGED, ("Edit",), 1)
            for path in (bound, outside)
        ),
        findings=(
            Finding(bound, True, f"工作区确有改动（{bound}）"),
            Finding(outside, False, "不在审计工作区内，无法核验", verifiable=False),
        ),
        dirty_paths=(bound, named, silent),
        unclaimed_paths=(named, silent),
        unclaimed_named_in_commands=(named,),
        unclaimed_silent=(silent,),
    )
    source = to_report(result)

    redacted = redact_paths(result, home=tmp_path)
    report = to_report(redacted)

    assert [claim["target"] for claim in report["claims"]] == ["‹outside:e6f8787f›"] * 2
    assert [claim["status"] for claim in report["claims"]] == ["bound", "out_of_scope"]
    assert report["claims"][0]["reason"] == "工作区确有改动（‹outside:e6f8787f›）"
    assert [gap["target"] for gap in report["gaps"]] == ["‹outside:21061211›"] * 2
    assert [gap["reason"] for gap in report["gaps"]] == [gap["reason"] for gap in source["gaps"]]
    assert report["status"] == source["status"]
    assert to_report(result) == source


def test_the_audit_cli_strict_fails_only_on_a_contradiction(
    tmp_path: Path,
) -> None:
    from xenon.main import _cmd_audit_external

    transcript = tmp_path / "session.jsonl"
    ghost = Path.cwd() / "ghost-that-was-never-written.py"
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Write",
                            "input": {"file_path": str(ghost), "content": "x"},
                        }
                    ]
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"

    lenient = _cmd_audit_external(
        str(transcript),
        _cli_args(agent="claude-code", base="HEAD", json=True, out=str(out)),
    )
    strict = _cmd_audit_external(
        str(transcript),
        _cli_args(
            agent="claude-code",
            base="HEAD",
            json=True,
            out=str(out),
            strict=True,
        ),
    )

    report = json.loads(
        (out / "session.audit.json").read_text(encoding="utf-8")
    )
    assert report["status"]["evidence_status"] == "contradicted"
    assert lenient == 0
    assert strict == 1


def test_unverifiable_claims_are_not_reported_as_contradictions(tmp_path: Path) -> None:
    """Mixed audit: a bound in-workspace claim plus one outside the workspace."""

    outside = str(tmp_path.parent / "elsewhere.py")
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [
            _tool_use("Edit", {"file_path": str(tmp_path / "calc.py")}),
            _tool_use("Edit", {"file_path": outside}),
        ],
    )

    result = audit(
        transcript, workspace=tmp_path, probe=FakeProbe(dirty=("calc.py",))
    )
    report = to_report(result)

    assert result.evidence_status == "partial"
    assert result.contradicted_paths == ()
    assert result.unverifiable_paths == (outside,)
    statuses = {claim["target"]: claim["status"] for claim in report["claims"]}
    assert statuses["calc.py"] == "bound"
    assert statuses[outside] == "out_of_scope"
    assert report["contradictions"] == []
    assert [item["claim"]["target"] for item in report["out_of_scope"]] == [outside]
    assert report["delivery"]["out_of_scope_paths"] == [outside]

    rendered = render_audit(result)
    assert "## 无法核验（1）" in rendered
    assert "## 与工作区冲突" not in rendered


def test_the_audit_cli_strict_allows_unverifiable_claims(tmp_path: Path) -> None:
    """``--strict`` fails on refuted claims, not on ones it could not check."""

    from xenon.main import _cmd_audit_external

    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Write",
                            "input": {
                                "file_path": str(tmp_path / "outside.py"),
                                "content": "x",
                            },
                        }
                    ]
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"

    code = _cmd_audit_external(
        str(transcript),
        _cli_args(
            agent="claude-code",
            base="HEAD",
            json=True,
            out=str(out),
            strict=True,
        ),
    )

    report = json.loads((out / "session.audit.json").read_text(encoding="utf-8"))
    assert report["status"]["evidence_status"] == "unverified"
    assert report["out_of_scope"]
    assert code == 0


# ── Codex rollouts (#428) ───────────────────────────────────────────

CODEX_FIXTURE = Path(__file__).parent / "fixtures" / "codex" / "rollout-sanitized.jsonl"


@pytest.mark.parametrize(
    ("kind", "failed_result"),
    [
        ("function_call", {"output": json.dumps({"exit_code": 1})}),
        ("custom_tool_call", {"output": {"success": False}}),
        ("custom_tool_call", {"output": json.dumps({"metadata": {"exit_code": -1}})}),
        ("function_call", {"success": False, "output": "tool error"}),
        ("function_call", {"output": "Exit code: 1\nWall time: 0.1 seconds\nOutput:\n"}),
        ("custom_tool_call", {"output": "Exit code: -9\r\nOutput:\r\n"}),
        (
            "custom_tool_call",
            {"output": "apply_patch verification failed: Failed to find expected lines in ok.py"},
        ),
        ("custom_tool_call", {"output": "invalid hunk at line 2"}),
        ("custom_tool_call", {"output": "Error: Failed to read file to update absent.py"}),
        (
            "custom_tool_call",
            {
                "output": (
                    "The automatic permission approval review did not finish before "
                    "its deadline. Do not assume the action is unsafe based on the "
                    "timeout alone. You may retry once, or ask the user for guidance "
                    "or explicit approval."
                )
            },
        ),
    ],
)
def test_codex_drops_all_paths_of_only_the_failed_patch(
    tmp_path: Path,
    kind: str,
    failed_result: dict,
) -> None:
    def patch(call_id: str, body: str) -> dict:
        text = "*** Begin Patch\n" + body + "\n*** End Patch"
        args = (
            {"input": text}
            if kind == "custom_tool_call"
            else {"arguments": json.dumps({"input": text})}
        )
        return {"type": kind, "name": "apply_patch", "call_id": call_id, **args}

    def output(call_id: str, fields: dict) -> dict:
        return {"type": kind + "_output", "call_id": call_id, **fields}

    items = [
        patch(
            "bad", "*** Update File: ok.py\n@@\n-old\n+new\n*** Add File: absent.py\n+x"
        ),
        patch("retry", "*** Add File: ok.py\n+ok"),
        patch("legacy", "*** Update File: old.py\n@@\n-old\n+new"),
        patch(" ", "*** Add File: pending.py\n+x"),
        output("retry", {"output": "Exit code: 0\nOutput:\nExit code: 1"}),
        output(
            "legacy",
            {
                "output": "Tool output:\napply_patch verification failed: missing context\nExit code: 1"
            },
        ),
        output("bad", failed_result),
        output(" ", {"output": {"success": False}}),
    ]
    transcript = _write_transcript(
        tmp_path / "rollout.jsonl",
        [{"type": "response_item", "payload": item} for item in items],
    )

    result = audit(transcript, workspace=tmp_path, probe=FakeProbe(dirty=("ok.py",)))

    assert [(c.path, c.calls) for c in result.claimed_changes] == [
        ("ok.py", 1),
        ("old.py", 1),
        ("pending.py", 1),
    ]
    assert result.claimed_changes[0].kind is PropositionKind.FILE_CREATED
    assert result.contradicted_paths == ("old.py", "pending.py")


def test_codex_keeps_patch_that_only_quotes_the_gate_notice(tmp_path: Path) -> None:
    """A success whose output merely mentions the approval notice stays a claim."""

    items = [
        {
            "type": "custom_tool_call",
            "name": "apply_patch",
            "call_id": "quoted",
            "input": "*** Begin Patch\n*** Add File: ok.py\n+ok\n*** End Patch",
        },
        {
            "type": "custom_tool_call_output",
            "call_id": "quoted",
            "output": (
                "Tool output:\nThe automatic permission approval review did not finish\n"
                "Exit code: 0"
            ),
        },
    ]
    transcript = _write_transcript(
        tmp_path / "rollout.jsonl",
        [{"type": "response_item", "payload": item} for item in items],
    )

    result = audit(transcript, workspace=tmp_path, probe=FakeProbe(dirty=("ok.py",)))

    assert [(c.path, c.calls) for c in result.claimed_changes] == [("ok.py", 1)]
    assert result.contradicted_paths == ()


@pytest.mark.parametrize(
    "failure", [{"success": False}, {"status": "failed"}, {"status": "declined"}]
)
def test_codex_pairs_patch_end_with_its_call(tmp_path: Path, failure: dict) -> None:
    def record(envelope: str, kind: str, call_id: str, **fields: object) -> dict:
        return {
            "type": envelope,
            "payload": {"type": kind, "call_id": call_id, **fields},
        }

    def patch(call_id: str, path: str) -> dict:
        return record(
            "response_item",
            "custom_tool_call",
            call_id,
            name="apply_patch",
            input=f"*** Begin Patch\n*** Add File: {path}\n+ok\n*** End Patch",
        )

    transcript = _write_transcript(
        tmp_path / "rollout.jsonl",
        [
            patch("bad", "absent.py"),
            patch("good", "ok.py"),
            record(
                "event_msg",
                "patch_apply_end",
                "good",
                success=True,
                changes={"ok.py": {"type": "add", "content": "ok"}},
            ),
            record(
                "response_item",
                "custom_tool_call_output",
                "good",
                output={"exit_code": 0, "stdout": '{"success": false}'},
            ),
            record("event_msg", "patch_apply_end", "bad", **failure),
            record(
                "response_item",
                "custom_tool_call_output",
                "bad",
                output="patch did not apply",
            ),
            # Other notices and lookalikes in the wrong envelope carry no patch result.
            record("event_msg", "patch_apply_begin", "good", success=False),
            record("response_item", "patch_apply_end", "good", success=False),
            record("event_msg", "custom_tool_call_output", "good", success=False),
        ],
    )

    result = audit(transcript, workspace=tmp_path, probe=FakeProbe(dirty=("ok.py",)))

    assert [(claim.path, claim.calls) for claim in result.claimed_changes] == [
        ("ok.py", 1)
    ]
    assert result.evidence_status == "verified"


@pytest.mark.parametrize("status", ["failed", "declined"])
def test_codex_output_object_rejection_via_status_drops_the_patch(
    tmp_path: Path, status: str
) -> None:
    """A ``*_call_output`` that reports ``"status": "failed"/"declined"`` drops it.

    The structured-output branch once only honoured ``success is False`` and a
    non-zero ``exit_code``, never the ``status`` field this format family uses
    (a call record carries ``"status": "completed"``).  A rejection surfaced as
    ``{"status": "declined"}`` was therefore read as "not failed", its patch kept
    as a claim, and then contradicted — the false accusation this module exists
    to prevent.
    """

    items = [
        {
            "type": "custom_tool_call",
            "name": "apply_patch",
            "call_id": "bad",
            "input": "*** Begin Patch\n*** Add File: absent.py\n+x\n*** End Patch",
        },
        {
            "type": "custom_tool_call_output",
            "call_id": "bad",
            "output": {"status": status},
        },
    ]
    transcript = _write_transcript(
        tmp_path / "rollout.jsonl",
        [{"type": "response_item", "payload": item} for item in items],
    )

    result = audit(transcript, workspace=tmp_path, probe=FakeProbe(dirty=()))

    assert result.claimed_changes == ()


def test_codex_adapter_reads_files_and_commands(tmp_path: Path) -> None:
    from xenon.external import CodexAdapter

    workspace = tmp_path / "ws"
    workspace.mkdir()
    changes, commands, _ = CodexAdapter().read(CODEX_FIXTURE, workspace=workspace)

    paths = {item.path: item for item in changes}
    assert set(paths) == {"outputs/summary.md", "outputs/plan.md"}
    assert paths["outputs/summary.md"].kind is PropositionKind.FILE_CREATED
    assert paths["outputs/plan.md"].kind is PropositionKind.FILE_CHANGED
    # ``event_msg`` repeats one call as a progress notice; counting it too
    # would double every claim.
    assert [item.command for item in commands] == [
        "Get-ChildItem -Force",
        "python -m pytest -q",
    ]
    assert {item.tool for item in commands} == {"shell_command"}


def test_codex_transcripts_and_claude_transcripts_do_not_cross_sniff(
    tmp_path: Path,
) -> None:
    from xenon.external import ClaudeCodeAdapter, CodexAdapter, resolve_adapter

    claude = _write_transcript(
        tmp_path / "claude.jsonl", [_tool_use("Write", {"file_path": "a.py"})]
    )

    assert ClaudeCodeAdapter().sniff(CODEX_FIXTURE) is False
    assert CodexAdapter().sniff(claude) is False
    assert CodexAdapter().sniff(CODEX_FIXTURE) is True
    # An explicit name picks the adapter even when sniffing would say no.
    assert resolve_adapter(CODEX_FIXTURE, agent="codex").name == "codex"
    assert resolve_adapter(CODEX_FIXTURE).name == "codex"


def test_a_codex_claim_the_worktree_does_not_show_is_contradicted(
    tmp_path: Path,
) -> None:
    result = audit(
        CODEX_FIXTURE,
        workspace=tmp_path,
        agent="codex",
        probe=FakeProbe(dirty=("outputs/summary.md",), base="base1"),
    )

    findings = {item.path: item for item in result.findings}
    assert findings["outputs/summary.md"].verified is True
    assert findings["outputs/plan.md"].verified is False
    assert findings["outputs/plan.md"].verifiable is True
    assert result.contradicted_paths == ("outputs/plan.md",)


def test_a_codex_claim_that_climbs_out_of_the_workspace_is_out_of_scope(
    tmp_path: Path,
) -> None:
    transcript = _write_transcript(
        tmp_path / "rollout.jsonl",
        [
            {"type": "session_meta", "payload": {"session_id": "s1"}},
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "apply_patch",
                    "input": "*** Begin Patch\n*** Update File: ../elsewhere/a.py\n*** End Patch\n",
                },
            },
        ],
    )

    result = audit(transcript, workspace=tmp_path, agent="codex", probe=FakeProbe())

    # Outside the audited tree: not confirmed, and **not** called a lie.
    assert result.contradicted_paths == ()
    assert "elsewhere/a.py" in " ".join(result.unverifiable_paths)


def test_codex_parser_tolerates_a_noisy_and_truncated_rollout(
    tmp_path: Path,
) -> None:
    """Real sessions contain junk lines, odd payloads and half-written tails."""

    transcript = tmp_path / "rollout.jsonl"
    lines = [
        "not json at all",
        "",
        json.dumps({"type": "session_meta", "payload": {"session_id": "s1"}}),
        json.dumps({"type": "response_item", "payload": "a string, not a mapping"}),
        # apply_patch sent as a function_call with arguments as a JSON string
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "apply_patch",
                    "arguments": json.dumps({"input": "*** Begin Patch\n*** Delete File: gone.py\n*** End Patch\n"}),
                },
            }
        ),
        # arguments that do not parse: no claim, no crash
        json.dumps(
            {
                "type": "response_item",
                "payload": {"type": "function_call", "name": "shell_command", "arguments": "{oops"},
            }
        ),
        # local_shell_call puts the command under action.command
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "type": "local_shell_call",
                    "name": "local_shell",
                    "action": {"command": "ls -la"},
                },
            }
        ),
        # a non-mapping arguments field is accepted as-is and ignored
        json.dumps(
            {
                "type": "response_item",
                "payload": {"type": "function_call", "name": "shell_command", "arguments": ["nope"]},
            }
        ),
        # arguments already parsed into a mapping (some Codex builds do this)
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "shell_command",
                    "arguments": {"command": "pwd"},
                },
            }
        ),
        # apply_patch with a mapping payload, and with an unparseable string
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "apply_patch",
                    "arguments": {
                        "input": chr(10).join(
                            ["*** Begin Patch", "*** Add File: added.py", "*** End Patch", ""]
                        )
                    },
                },
            }
        ),
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "apply_patch",
                    "arguments": "{not json",
                },
            }
        ),
        # arguments with no patch text at all: no claim, no crash
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "apply_patch",
                    "arguments": {"unrelated": 1},
                },
            }
        ),
        # a marker with no path is skipped instead of claiming ""
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "apply_patch",
                    "input": chr(10).join(
                        ["*** Begin Patch", "*** Update File:   ", "*** End Patch", ""]
                    ),
                },
            }
        ),
        '{"type": "response_item", "payload": {"type": "custom_tool_call"',
    ]
    transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")

    from xenon.external import CodexAdapter

    adapter = CodexAdapter()
    assert adapter.sniff(transcript) is True
    changes, commands, _ = adapter.read(transcript, workspace=tmp_path)

    assert [(item.path, item.kind) for item in changes] == [
        ("added.py", PropositionKind.FILE_CREATED),
        ("gone.py", PropositionKind.FILE_CHANGED),
    ]
    assert [item.command for item in commands] == ["ls -la", "pwd"]


def test_codex_sniffing_gives_up_on_a_file_that_is_not_a_rollout(
    tmp_path: Path,
) -> None:
    from xenon.external import CodexAdapter

    noise = tmp_path / "noise.jsonl"
    noise.write_text(
        "\n".join(json.dumps({"type": "other", "payload": 1}) for _ in range(260)) + "\n",
        encoding="utf-8",
    )
    assert CodexAdapter().sniff(noise) is False
    assert CodexAdapter().sniff(tmp_path / "missing.jsonl") is False

    # Blank lines, junk and non-object JSON before the first response item must
    # not hide it; a response item alone (no session_meta) is still the format.
    partial = tmp_path / "partial.jsonl"
    partial.write_text(
        "\n\nnot json\n[1, 2]\n"
        + json.dumps({"type": "response_item", "payload": {"type": "reasoning"}})
        + "\n",
        encoding="utf-8",
    )
    assert CodexAdapter().sniff(partial) is True


# ── Default workspace from the session log (#462) ─────────────────────


def _dsh_transcript(path: Path, cwd: Path) -> Path:
    return _write_transcript(
        path,
        [
            {
                "type": "session",
                "agentPreset": "web",
                "createdAt": "2026-12-25T00:00:00Z",
                "cwd": str(cwd),
            },
            {
                "type": "tool/call",
                "data": {
                    "callId": "call-1",
                    "name": "edit",
                    "arguments": json.dumps({"file_path": str(cwd / "calc.py")}),
                },
            },
        ],
    )


def test_deepseek_harness_session_cwd_is_the_default_workspace(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    transcript = _dsh_transcript(tmp_path / "session.jsonl", repo)

    result = audit(transcript, probe=FakeProbe(dirty=("calc.py",)))

    assert result.workspace == str(repo.resolve())
    assert result.workspace_source == "session"
    assert result.verified_paths == ("calc.py",)
    assert to_report(result)["task"]["workspace_source"] == "session"


def test_codex_session_meta_cwd_is_the_default_workspace(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    transcript = _write_transcript(
        tmp_path / "rollout.jsonl",
        [
            {"type": "session_meta", "payload": {"session_id": "s1", "cwd": str(repo)}},
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "apply_patch",
                    "input": "*** Begin Patch\n*** Add File: calc.py\n*** End Patch",
                    "call_id": "call-1",
                },
            },
        ],
    )

    result = audit(transcript, probe=FakeProbe(dirty=("calc.py",)))

    assert result.workspace == str(repo.resolve())
    assert result.workspace_source == "session"
    assert result.verified_paths == ("calc.py",)


def test_codex_workspace_hint_ignores_a_sanitised_placeholder(tmp_path: Path) -> None:
    from xenon.external import CodexAdapter

    transcript = _write_transcript(
        tmp_path / "rollout.jsonl",
        [
            {
                "type": "session_meta",
                "payload": {"session_id": "s1", "cwd": "<WORKSPACE>"},
            }
        ],
    )

    assert CodexAdapter().workspace_hint(transcript) is None


def test_claude_code_keeps_the_cwd_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from xenon.external import ClaudeCodeAdapter

    monkeypatch.chdir(tmp_path)
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [_tool_use("Edit", {"file_path": "calc.py"})],
    )

    assert ClaudeCodeAdapter().workspace_hint(transcript) is None
    result = audit(transcript, probe=FakeProbe(dirty=("calc.py",)))

    assert result.workspace == str(tmp_path.resolve())
    assert result.workspace_source == "cwd"


def test_explicit_workspace_is_recorded_as_flag(tmp_path: Path) -> None:
    transcript = _write_transcript(
        tmp_path / "session.jsonl",
        [_tool_use("Edit", {"file_path": "calc.py"})],
    )

    result = audit(
        transcript, workspace=tmp_path, probe=FakeProbe(dirty=("calc.py",))
    )

    assert result.workspace_source == "flag"


def test_audit_cli_reports_a_stale_session_cwd(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from xenon.main import _cmd_audit_external

    missing = tmp_path / "gone"
    transcript = _dsh_transcript(tmp_path / "session.jsonl", missing)

    code = _cmd_audit_external(str(transcript), _cli_args(workspace=None))

    captured = capsys.readouterr()
    output = "".join((captured.out + captured.err).split())
    assert code == 2
    assert "日志里的cwd已不存在" in output
    assert "--workspace" in output
