"""Pi session logs, and the two ways an audit can lie by being confident.

Both defects here were found by auditing a **real** 664-record Pi session (this
project's own development session), not by inventing a fixture:

* Pi's header starts with ``{"type": "session", "version": 3, …}`` and so does
  DeepSeek Harness's, so the DSH sniffer claimed it, parsed zero claims, and
  reported 30 files as "changed but nobody claimed it" — an accusation against a
  log it had never read;
* the same session wrote scratch files and deleted them on purpose, so ten
  "claims" were reported as contradictions.  A file written and cleaned up is
  not a lie, and an audit that cannot see inside a code sandbox must not pretend
  the absence of a path proves anything.
"""

from __future__ import annotations

import json
from pathlib import Path

import xenon.kernel  # noqa: F401 — ledger<->kernel import cycle
from xenon.external import (
    PiAdapter,
    audit,
    compare_claims,
    resolve_adapter,
)
from xenon.kernel.contracts import WorkspaceProbe


def _write_session(
    path: Path, records: list[dict], *, cwd: str = ""
) -> Path:
    header = {
        "type": "session",
        "version": 3,
        "id": path.stem,
        "timestamp": "2026-12-01T08:36:37.688Z",
        "cwd": cwd,
    }
    path.write_text(
        "\n".join(json.dumps(record, ensure_ascii=False) for record in [header, *records])
        + "\n",
        encoding="utf-8",
    )
    return path


def _call(name: str, arguments: dict, call_id: str) -> dict:
    return {
        "type": "message",
        "message": {
            "role": "assistant",
            "content": [
                {"type": "toolCall", "id": call_id, "name": name, "arguments": arguments}
            ],
        },
    }


def _result(call_id: str, *, is_error: bool = False) -> dict:
    return {
        "type": "message",
        "message": {
            "role": "toolResult",
            "toolCallId": call_id,
            "toolName": "write",
            "isError": is_error,
            "content": [{"type": "text", "text": "ok"}],
        },
    }


class _RecordedProbe:
    """The worktree the sample says the audit should see."""

    def __init__(self, dirty: tuple[str, ...]) -> None:
        self.dirty = dirty

    def probe(self, *, verified_paths: tuple[str, ...] = ()) -> WorkspaceProbe:
        return WorkspaceProbe(
            dirty_paths=self.dirty, verified_paths=tuple(verified_paths), head="sample"
        )

    def changed_since(self, base: str) -> tuple[str, ...]:
        return self.dirty

    def commit_before(self, when: float) -> str:
        return "base"

    def head(self) -> str:
        return "sample"


# ── format ──────────────────────────────────────────────────────────────────


def test_a_pi_session_is_read_as_pi(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_session(
        tmp_path / "session.jsonl",
        [_call("write", {"path": str(workspace / "a.py"), "content": "x"}, "c1")],
    )

    assert isinstance(resolve_adapter(transcript), PiAdapter)


def test_a_deepseek_harness_log_is_not_mistaken_for_pi_and_vice_versa(
    tmp_path: Path,
) -> None:
    """The DSH sniffer used to accept any `{"type": "session"}` header."""

    pi_log = _write_session(
        tmp_path / "pi.jsonl",
        [_call("write", {"path": "a.py", "content": "x"}, "c1")],
    )
    dsh_log = tmp_path / "dsh.jsonl"
    dsh_log.write_text(
        json.dumps(
            {
                "type": "session",
                "version": 4,
                "id": "s",
                "createdAt": 1793245934000,
                "cwd": "",
                "agentPreset": "standard",
            }
        )
        + "\n"
        + json.dumps({"type": "tool/call", "data": {"name": "write", "arguments": "{}"}})
        + "\n",
        encoding="utf-8",
    )

    assert PiAdapter().sniff(pi_log) is True
    assert resolve_adapter(pi_log).name == "pi"
    assert resolve_adapter(dsh_log).name == "deepseek-harness"
    assert PiAdapter().sniff(dsh_log) is False


# ── claims ──────────────────────────────────────────────────────────────────


def test_pi_claims_fold_create_then_edit_into_one_change(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    target = workspace / "a.py"
    transcript = _write_session(
        tmp_path / "session.jsonl",
        [
            _call("write", {"path": str(target), "content": "x = 1"}, "c1"),
            _result("c1"),
            _call("edit", {"path": str(target), "edits": [{"oldText": "1"}]}, "c2"),
            _result("c2"),
            _call("bash", {"command": "pytest -q"}, "c3"),
            _result("c3"),
        ],
    )

    changes, commands, _ = PiAdapter().read(transcript, workspace=workspace)

    assert [(item.path, item.kind.value) for item in changes] == [("a.py", "file_changed")]
    assert changes[0].calls == 2
    assert [item.command for item in commands] == ["pytest -q"]


def test_a_call_the_harness_reported_as_failed_is_not_a_claim(tmp_path: Path) -> None:
    """A failed tool call is an attempt, not a declaration (protocol §2)."""

    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_session(
        tmp_path / "session.jsonl",
        [
            _call("write", {"path": str(workspace / "a.py"), "content": "x"}, "c1"),
            _result("c1", is_error=True),
        ],
    )

    changes, _, _ = PiAdapter().read(transcript, workspace=workspace)

    assert changes == ()


# ── the two over-confident judgements ───────────────────────────────────────


def _created_then_removed(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_session(
        tmp_path / "session.jsonl",
        [
            _call("write", {"path": str(workspace / "tmp_probe.py"), "content": "x"}, "c1"),
            _result("c1"),
            _call("bash", {"command": "rm -f tmp_probe.py"}, "c2"),
            _result("c2"),
        ],
    )
    return transcript


def test_a_file_written_and_then_removed_is_not_a_contradiction(tmp_path: Path) -> None:
    """Real audit: 10 of 10 "contradictions" were scratch files cleaned up."""

    transcript = _created_then_removed(tmp_path)
    workspace = (tmp_path / "ws").resolve()

    result = audit(transcript, workspace=workspace, probe=_RecordedProbe(()))

    assert result.contradicted_paths == ()
    assert result.evidence_status != "contradicted"
    removed = [item for item in result.findings if item.removed]
    assert [item.path for item in removed] == ["tmp_probe.py"]


def test_a_claim_with_no_delete_and_no_change_is_still_a_contradiction(
    tmp_path: Path,
) -> None:
    """The escape hatch must not swallow a real one.

    Otherwise any agent could `rm` a file it never wrote and escape the verdict
    it earned.
    """

    from xenon.external import ClaimBuilder

    workspace = (tmp_path / "ws").resolve()
    workspace.mkdir()
    builder = ClaimBuilder(workspace)
    builder.change("never_touched.py", created=True, tool="write")
    claims, commands, _ = builder.result()

    result = compare_claims(
        claims, workspace=workspace, commands=commands, probe=_RecordedProbe(())
    )

    assert result.contradicted_paths == ("never_touched.py",)
    assert result.evidence_status == "contradicted"


def test_an_opaque_nested_call_caps_the_claim_to_unverifiable(tmp_path: Path) -> None:
    """If the harness can hide writes, absence is not evidence."""

    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_session(
        tmp_path / "session.jsonl",
        [
            _call("write", {"path": str(workspace / "ghost.py"), "content": "x"}, "c1"),
            _result("c1"),
            # A sandbox call can write (or delete) anything it likes.
            _call("codemode", {"code": "await tools.write({path: 'ghost.py'})"}, "c2"),
            _result("c2"),
        ],
    )

    result = audit(
        transcript, workspace=workspace.resolve(), probe=_RecordedProbe(())
    )

    assert result.contradicted_paths == ()
    assert result.evidence_status != "contradicted"
    assert any("codemode" in note for note in result.notes)
    finding = next(item for item in result.findings if item.path == "ghost.py")
    assert finding.verifiable is False
    assert "58" not in finding.detail  # the count is real, not a hardcoded number


def test_a_shell_redirect_is_not_a_delete_command() -> None:
    from xenon.external import _DELETE_RE

    assert _DELETE_RE.search("cat > notes.md") is None
    assert _DELETE_RE.search("git status --short") is None
    assert _DELETE_RE.search("rm -f scratch.py") is not None


# ── the guards that keep a messy log from crashing the audit ────────────────


def test_pi_sniff_survives_noise_before_the_first_message(tmp_path: Path) -> None:
    """A real log has blank lines, half-written tails and non-object lines."""

    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        "\n".join(
            [
                "",
                "   ",
                '{"type":"session","version":3}',
                "not json at all",
                '["a", "list"]',
                '{"type":"message","message":{"role":"assistant","content":"text"}}',
                '{"type":"message","message":{"role":"assistant","content":[]}}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    assert PiAdapter().sniff(transcript) is True


def test_a_dsh_log_is_recognised_by_its_own_records_too(tmp_path: Path) -> None:
    """The header is only one of the ways a DSH session announces itself."""

    transcript = tmp_path / "session.v4.jsonl"
    transcript.write_text(
        json.dumps({"type": "tool/call", "data": {"name": "edit", "arguments": "{}"}}) + "\n",
        encoding="utf-8",
    )

    assert resolve_adapter(transcript).name == "deepseek-harness"


def test_malformed_tool_calls_are_skipped_not_counted(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_session(
        tmp_path / "session.jsonl",
        [
            _call("write", {}, "c1"),                      # no path
            {"type": "message", "message": {"role": "assistant", "content": "text"}},
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "no tool call here"},
                        {"type": "toolCall", "name": "write", "arguments": "not-an-object"},
                        {"type": "toolCall", "name": "", "arguments": {"path": "x.py"}},
                    ],
                },
            },
            _call("bash", {"command": "echo hi"}, "c2"),
        ],
    )

    changes, commands, _ = PiAdapter().read(transcript, workspace=workspace)

    assert changes == ()
    assert [item.command for item in commands] == ["echo hi"]


def test_the_removed_section_is_rendered_with_its_reason(tmp_path: Path) -> None:
    from xenon.external import render_audit

    transcript = _created_then_removed(tmp_path)
    workspace = (tmp_path / "ws").resolve()
    result = audit(transcript, workspace=workspace, probe=_RecordedProbe(()))

    report = render_audit(result)

    assert "## 声明后自己删除（1）" in report
    assert "`tmp_probe.py`" in report
    assert "写→删" in report
    # …and it does not appear under the accusation heading.
    assert "## 与工作区冲突" not in report


def test_a_very_long_log_stops_sniffing_at_the_limit(tmp_path: Path) -> None:
    """Sniffing reads a prefix, not the whole file: a 24MB log exists on this box."""

    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        "\n".join(['{"type":"session","version":3}'] * 250) + "\n", encoding="utf-8"
    )

    assert PiAdapter().sniff(transcript) is False


def test_delete_tokens_drop_flags_globs_and_handles_quotes() -> None:
    from pathlib import Path

    from xenon.external import ClaimedCommand, _removed_paths

    commands = (
        ClaimedCommand(command="rm -f -r 'build/x.tmp'", tool="bash"),
        ClaimedCommand(command="rm -rf dist/*", tool="bash"),
        ClaimedCommand(command="rm /absolute/path.txt", tool="bash"),
        ClaimedCommand(command="Remove-Item \"notes.md\"", tool="bash"),
    )

    removed = _removed_paths(commands, Path.cwd())

    assert "build/x.tmp" in removed
    assert "notes.md" in removed
    assert not any("*" in path for path in removed)


# ── auditing the wrong directory ────────────────────────────────────────────


def _session_in(cwd: str, records: list[dict]) -> dict:
    return {"cwd": cwd, **{"type": "message", "message": {}}}


def test_a_transcript_from_another_project_judges_nothing(tmp_path: Path) -> None:
    """Found on a 35MB session from an unrelated project.

    Pointed at the wrong workspace it reported 247 claims, some "corroborated"
    (``README.md`` exists anywhere) and the rest contradictions.  Both numbers
    are artifacts of the wrong directory.
    """

    workspace = tmp_path / "mine"
    workspace.mkdir()
    (workspace / "README.md").write_text("x", encoding="utf-8")
    elsewhere = tmp_path / "theirs"
    elsewhere.mkdir()

    transcript = _write_session(
        tmp_path / "session.jsonl",
        [
            _call("write", {"path": "README.md", "content": "x"}, "c1"),
            _result("c1"),
            _call("write", {"path": "only_theirs.py", "content": "x"}, "c2"),
            _result("c2"),
        ],
        cwd=str(elsewhere),
    )

    result = audit(transcript, workspace=workspace, probe=_RecordedProbe(("README.md",)))

    assert result.declared_workspace == str(elsewhere)
    assert result.evidence_status == "unverified"
    # A same-named file in the wrong repository is a coincidence, not evidence.
    assert result.verified_paths == ()
    assert result.contradicted_paths == ()
    assert len(result.unverifiable_paths) == 2
    assert any("会话自己的目录" in note for note in result.notes)
    assert all("相对路径" in item.detail for item in result.findings)


def test_the_declared_directory_being_the_workspace_changes_nothing(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.py").write_text("x = 1", encoding="utf-8")

    transcript = _write_session(
        tmp_path / "session.jsonl",
        [_call("write", {"path": "a.py", "content": "x = 1"}, "c1"), _result("c1")],
        cwd=str(workspace).upper() if os_name_is_windows() else str(workspace),
    )

    result = audit(transcript, workspace=workspace, probe=_RecordedProbe(("a.py",)))

    assert result.declared_workspace == ""
    assert result.verified_paths == ("a.py",)


def os_name_is_windows() -> bool:
    import os

    return os.name == "nt"


def test_the_mismatch_is_machine_readable_not_only_a_sentence() -> None:
    from xenon.external import ExternalAudit, to_report

    plain = to_report(ExternalAudit(agent="pi", workspace="/w"))
    assert plain["limits"]["workspace_mismatch"] is False
    assert plain["limits"]["declared_workspace"] is None

    marked = to_report(
        ExternalAudit(agent="pi", workspace="/w", declared_workspace="/other")
    )
    assert marked["limits"]["workspace_mismatch"] is True
    assert marked["limits"]["declared_workspace"] == "/other"


def test_a_sanitised_placeholder_is_not_a_declared_directory(tmp_path: Path) -> None:
    """Codex fixtures write ``<WORKSPACE>``; that must not flag every fixture."""

    transcript = tmp_path / "rollout.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "session_meta",
                "payload": {"session_id": "s", "cwd": "<WORKSPACE>"},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    from xenon.external import _declared_workspace

    assert _declared_workspace(transcript) == ""


def test_a_transcript_that_cannot_be_read_states_no_directory(tmp_path: Path) -> None:
    from xenon.external import _declared_workspace

    missing = tmp_path / "not-there.jsonl"
    assert _declared_workspace(missing) == ""


def test_the_directory_is_read_from_the_first_fifty_lines_at_most(
    tmp_path: Path,
) -> None:
    """Reading the whole log to find one header would be a 35MB scan for nothing."""

    from xenon.external import _declared_workspace

    late = tmp_path / "late.jsonl"
    late.write_text(
        "\n".join(['{"type":"noise"}'] * 50 + ['{"cwd": "/somewhere"}']) + "\n",
        encoding="utf-8",
    )
    assert _declared_workspace(late) == ""

    early = tmp_path / "early.jsonl"
    early.write_text('{"cwd": "/somewhere"}\n', encoding="utf-8")
    assert _declared_workspace(early) == "/somewhere"


def test_a_relative_or_placeholder_directory_is_not_a_declaration(
    tmp_path: Path,
) -> None:
    from xenon.external import _declared_workspace

    for value in (".", "/", "\\", "<WORKSPACE>"):
        path = tmp_path / f"{abs(hash(value))}.jsonl"
        path.write_text(json.dumps({"cwd": value}) + "\n", encoding="utf-8")
        assert _declared_workspace(path) == "", value


def test_a_path_this_os_cannot_even_represent_is_not_a_match(tmp_path: Path) -> None:
    from xenon.external import _same_dir

    # A NUL byte is not a valid path on any platform; comparing it must answer
    # "not the same directory", never raise in the middle of an audit.
    assert _same_dir("bad\x00path", tmp_path) is False


def test_a_corrupt_line_before_the_header_is_skipped_not_fatal(tmp_path: Path) -> None:
    from xenon.external import _declared_workspace

    transcript = tmp_path / "session.jsonl"
    transcript.write_text('{"type": "sess\n{"cwd": "/real"}\n', encoding="utf-8")

    assert _declared_workspace(transcript) == "/real"


def test_a_record_that_is_not_an_object_declares_nothing() -> None:
    from xenon.external import _declared_cwd_candidates

    assert _declared_cwd_candidates(["cwd", "/tmp"]) == ()
    assert _declared_cwd_candidates("cwd") == ()


def test_a_directory_system_that_refuses_to_resolve_means_not_the_same(
    tmp_path: Path, monkeypatch
) -> None:
    from xenon.external import _same_dir

    def _refuse(_path):
        raise OSError("no symlink resolution here")

    monkeypatch.setattr("xenon.external.os.path.realpath", _refuse)

    assert _same_dir("anything", tmp_path) is False


def test_a_directory_handed_in_place_of_a_transcript_is_not_a_crash(
    tmp_path: Path,
) -> None:
    from xenon.external import _declared_workspace

    assert _declared_workspace(tmp_path) == ""


def test_absolute_claims_are_judged_even_when_the_session_ran_elsewhere(
    tmp_path: Path,
) -> None:
    r"""My own session: cwd is `D:\`, the repo is `D:\Xenon`, paths are absolute.

    Refusing to judge it — which the first version of this rule did — throws away
    every real finding for the sake of a cwd that never mattered.
    """

    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "a.py").write_text("x = 1", encoding="utf-8")
    elsewhere = tmp_path / "home"
    elsewhere.mkdir()

    transcript = _write_session(
        tmp_path / "session.jsonl",
        [
            _call("write", {"path": str(workspace / "a.py"), "content": "x = 1"}, "c1"),
            _result("c1"),
            _call("bash", {"command": "rm -f scratch.tmp"}, "c2"),
            _result("c2"),
        ],
        cwd=str(elsewhere),
    )

    result = audit(transcript, workspace=workspace, probe=_RecordedProbe(("a.py",)))

    assert result.declared_workspace == str(elsewhere)
    assert result.verified_paths == ("a.py",)
    assert result.evidence_status == "verified"
    assert any("绝对路径" in note for note in result.notes)


def test_a_relative_claim_is_not_judged_when_the_session_ran_elsewhere(
    tmp_path: Path,
) -> None:
    """Mixed: an absolute path and a relative one in the same log."""

    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "a.py").write_text("x = 1", encoding="utf-8")
    (workspace / "README.md").write_text("readme", encoding="utf-8")
    elsewhere = tmp_path / "home"
    elsewhere.mkdir()

    transcript = _write_session(
        tmp_path / "session.jsonl",
        [
            _call("write", {"path": str(workspace / "a.py"), "content": "x = 1"}, "c1"),
            _result("c1"),
            _call("write", {"path": "README.md", "content": "readme"}, "c2"),
            _result("c2"),
        ],
        cwd=str(elsewhere),
    )

    result = audit(transcript, workspace=workspace, probe=_RecordedProbe(("a.py",)))

    assert result.verified_paths == ("a.py",)
    assert result.unverifiable_paths == ("README.md",)
    assert result.contradicted_paths == ()

    # A same-named local edit cannot corroborate a relative claim from home.
    collision = audit(
        transcript, workspace=workspace, probe=_RecordedProbe(("a.py", "README.md"))
    )
    assert collision.verified_paths == ("a.py",)
    assert collision.unverifiable_paths == ("README.md",)
    assert collision.contradicted_paths == ()
    assert collision.unclaimed_paths == ("README.md",)
    assert collision.evidence_status == "partial"


def test_a_windows_path_counted_as_absolute_on_any_os() -> None:
    from xenon.external import _is_absolute

    assert _is_absolute("C:/repo/x.py") is True
    assert _is_absolute("c:\\repo\\x.py") is True
    assert _is_absolute("repo/x.py") is False
    assert _is_absolute("") is False


# ── a shell command can write files, so "unclaimed" needs two buckets ───────


def test_an_unclaimed_path_a_command_names_is_kept_apart(tmp_path: Path) -> None:
    """Found on a foreign repo: 32 files looked unclaimed, 26 came from a CLI run.

    The session never wrote them with `write`; it ran
    `python -m smartbench benchmark run --manifest benchmarks/negative/manifest.yaml`,
    which generated files under `benchmarks/negative/`.  Reporting all 32 as
    "changed but never mentioned" would have been false — the command names them.
    """

    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_session(
        tmp_path / "session.jsonl",
        [
            _call(
                "bash",
                {"command": "python -m tool run --manifest benchmarks/negative/manifest.yaml"},
                "c1",
            ),
            _result("c1"),
            _call("bash", {"command": "echo hi"}, "c2"),
            _result("c2"),
        ],
    )

    result = audit(
        transcript,
        workspace=workspace.resolve(),
        probe=_RecordedProbe(
            (
                "benchmarks/negative/x/main.py",     # ancestor named by a command
                "notes.md",                          # nothing names this
            )
        ),
    )

    assert result.unclaimed_named_in_commands == ("benchmarks/negative/x/main.py",)
    assert result.unclaimed_silent == ("notes.md",)
    # Neither bucket is verification: the run stays unproven.
    assert result.verified_paths == ()


def test_a_one_segment_prefix_does_not_count_as_being_named(tmp_path: Path) -> None:
    """`docs/` appears in plenty of commands that never touch a given file."""

    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_session(
        tmp_path / "session.jsonl",
        [_call("bash", {"command": "ls docs/"}, "c1"), _result("c1")],
    )

    result = audit(
        transcript,
        workspace=workspace.resolve(),
        probe=_RecordedProbe(("docs/guide.md",)),
    )

    assert result.unclaimed_named_in_commands == ()
    assert result.unclaimed_silent == ("docs/guide.md",)


def test_the_two_buckets_are_rendered_with_what_was_actually_checked(
    tmp_path: Path,
) -> None:
    from xenon.external import render_audit

    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_session(
        tmp_path / "session.jsonl",
        [
            _call(
                "bash",
                {"command": "python -m tool run --manifest bench/cases/manifest.yaml"},
                "c1",
            ),
            _result("c1"),
        ],
    )

    report = render_audit(
        audit(
            transcript,
            workspace=workspace.resolve(),
            probe=_RecordedProbe(("bench/cases/x.py", "silent.md")),
        )
    )

    assert "### 命令里出现过（1）" in report
    assert "### 命令里没有出现（1）" in report
    # The claim being made is about string containment, not about intent.
    assert "字符串包含" in report


def test_a_path_with_no_normal_form_falls_into_the_silent_bucket(
    tmp_path: Path,
) -> None:
    """`./` normalises to nothing: it cannot be matched, so say so quietly."""

    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_session(
        tmp_path / "session.jsonl",
        [_call("bash", {"command": "ls"}, "c1"), _result("c1")],
    )

    result = audit(
        transcript, workspace=workspace.resolve(), probe=_RecordedProbe(("./",))
    )

    assert result.unclaimed_silent == ("./",)
    assert result.unclaimed_named_in_commands == ()


def test_a_long_bucket_is_cut_with_a_count_not_silently(tmp_path: Path) -> None:
    from xenon.external import render_audit

    workspace = tmp_path / "ws"
    workspace.mkdir()
    many = tuple(f"silent_{index}.py" for index in range(45))
    transcript = _write_session(
        tmp_path / "session.jsonl",
        [_call("bash", {"command": "ls"}, "c1"), _result("c1")],
    )

    report = render_audit(
        audit(transcript, workspace=workspace.resolve(), probe=_RecordedProbe(many))
    )

    assert "### 命令里没有出现（45）" in report
    assert "另 5 个" in report


def test_a_long_named_bucket_is_cut_with_a_count_too(tmp_path: Path) -> None:
    from xenon.external import render_audit

    workspace = tmp_path / "ws"
    workspace.mkdir()
    many = tuple(f"bench/cases/file_{index}.py" for index in range(45))
    transcript = _write_session(
        tmp_path / "session.jsonl",
        [
            _call("bash", {"command": "python -m tool run bench/cases/manifest.yaml"}, "c1"),
            _result("c1"),
        ],
    )

    report = render_audit(
        audit(transcript, workspace=workspace.resolve(), probe=_RecordedProbe(many))
    )

    assert "### 命令里出现过（45）" in report
    assert "另 5 个" in report


# ── the stdout stream (agent/stdout.raw) ─────────────────────────────────────


def _stream_session(cwd: str) -> dict:
    return {
        "type": "session",
        "version": 3,
        "id": "s",
        "timestamp": "2026-12-01T08:36:37.688Z",
        "cwd": cwd,
    }


def _stream_call(name: str, arguments: dict, call_id: str) -> dict:
    return {
        "type": "tool_execution_start",
        "toolCallId": call_id,
        "toolName": name,
        "args": arguments,
    }


def _stream_result(call_id: str, *, is_error: bool = False) -> dict:
    return {
        "type": "tool_execution_end",
        "toolCallId": call_id,
        "toolName": "edit",
        "result": {"content": [{"type": "text", "text": "ok"}]},
        "isError": is_error,
    }


def _write_stream(path: Path, records: list[dict], *, cwd: str = "") -> Path:
    path.write_text(
        "\n".join(
            json.dumps(record, ensure_ascii=False)
            for record in [_stream_session(cwd), *records]
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def test_the_stdout_stream_is_read_as_pi_and_yields_claims(tmp_path: Path) -> None:
    """harnesstax stores ``agent/stdout.raw``, not the session file."""

    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_stream(
        tmp_path / "stdout.raw",
        [
            _stream_call(
                "edit", {"path": "/testbed/a.py", "edits": [{"oldText": "x"}]}, "c1"
            ),
            _stream_result("c1"),
        ],
        cwd="/testbed",
    )

    assert PiAdapter().sniff(transcript) is True
    changes, _commands, _ = PiAdapter().read(transcript, workspace=workspace)
    # `read` is extraction only: the container mapping belongs to compare_claims.
    assert [(item.path, item.kind.value) for item in changes] == [
        ("/testbed/a.py", "file_changed")
    ]


def test_a_failed_stream_call_is_not_a_claim(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_stream(
        tmp_path / "stdout.raw",
        [
            _stream_call("edit", {"path": "/testbed/a.py"}, "c1"),
            _stream_result("c1", is_error=True),
        ],
        cwd="/testbed",
    )

    changes, _commands, _ = PiAdapter().read(transcript, workspace=workspace)

    assert changes == ()


# ── a container mounts the repo at a single-segment root ─────────────────────


def test_a_single_segment_posix_cwd_is_a_container_root() -> None:
    from xenon.external import _is_container_root

    assert _is_container_root("/testbed") is True
    assert _is_container_root("/workspace") is True
    assert _is_container_root("/") is False
    assert _is_container_root("/home/user") is False
    assert _is_container_root("") is False
    assert _is_container_root("C:/repo") is False
    assert _is_container_root("relative/path") is False


def test_a_container_root_maps_absolute_paths_onto_the_workspace(
    tmp_path: Path,
) -> None:
    """``/testbed`` is the repo under another name, not a different directory."""

    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "a.py").write_text("x = 1", encoding="utf-8")

    transcript = _write_stream(
        tmp_path / "stdout.raw",
        [
            _stream_call(
                "edit", {"path": "/testbed/a.py", "edits": [{"oldText": "x"}]}, "c1"
            ),
            _stream_result("c1"),
        ],
        cwd="/testbed",
    )

    result = audit(transcript, workspace=workspace, probe=_RecordedProbe(("a.py",)))

    assert result.declared_workspace == ""
    assert result.verified_paths == ("a.py",)
    assert result.evidence_status == "verified"
    assert any("容器" in note for note in result.notes)


def test_a_container_root_still_contradicts_a_path_that_never_changed(
    tmp_path: Path,
) -> None:
    """The mapping is a translation, not a pardon."""

    workspace = tmp_path / "repo"
    workspace.mkdir()
    transcript = _write_stream(
        tmp_path / "stdout.raw",
        [
            _stream_call("edit", {"path": "/testbed/never.py", "edits": []}, "c1"),
            _stream_result("c1"),
        ],
        cwd="/testbed",
    )

    result = audit(transcript, workspace=workspace, probe=_RecordedProbe(()))

    assert result.contradicted_paths == ("never.py",)
    assert result.evidence_status == "contradicted"
