"""The tee and its closure report (#496).

The point of these tests is not that the code runs.  Each one pins a way the
record could stop being true:

* a retried append must not double-count a call,
* a call that started and never finished must stay visible (crash evidence),
* a window that was not recorded must be *stated*, because fail-open otherwise
  turns "nothing recorded" into "nothing happened",
* and — the two that matter most — a claim the workspace does not support must
  land in `called_but_unchanged`, while a change no recorded call explains must
  land in `changed_but_uncalled`.

If those last two do not fire, the tee is decoration.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import xenon.kernel  # noqa: F401 — ledger<->kernel import cycle
from xenon.trace import TraceRecorder, closure, render_closure


def _git(workspace: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=workspace, check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def test_a_retry_after_a_reconnect_does_not_double_count(tmp_path: Path) -> None:
    rec = TraceRecorder("s1", directory=tmp_path)
    first = rec.start("c1", "bash", {"command": "ls"})
    rec.close()
    again = TraceRecorder("s1", directory=tmp_path).start("c1", "bash", {"command": "ls"})

    assert first.written is True
    assert again.written is False and again.duplicate is True
    assert closure("s1", workspace=tmp_path, directory=tmp_path).calls == 1


def test_a_call_that_started_and_never_ended_stays_visible(tmp_path: Path) -> None:
    rec = TraceRecorder("s2", directory=tmp_path)
    rec.start("c1", "bash", {"command": "sleep 100"})

    report = closure("s2", workspace=tmp_path, directory=tmp_path)

    assert report.orphans == ("c1",)
    assert report.consistent is False
    assert "崩溃" in render_closure(report)


def test_a_result_without_a_start_is_flagged_not_dropped(tmp_path: Path) -> None:
    rec = TraceRecorder("s3", directory=tmp_path)
    result = rec.end("c9", tool="bash", status="ok")

    report = closure("s3", workspace=tmp_path, directory=tmp_path)

    assert result.orphan_result is True
    assert report.orphan_results == ("c9",)
    assert report.consistent is False


def test_a_recording_gap_is_reported_because_fail_open_must_not_be_silent(
    tmp_path: Path,
) -> None:
    rec = TraceRecorder("s4", directory=tmp_path)
    rec.gap("xenon unreachable", missed=3)

    report = closure("s4", workspace=tmp_path, directory=tmp_path)

    assert report.gaps and report.gaps[0]["missed"] == 3
    assert report.consistent is False


def test_a_write_claim_the_workspace_does_not_support_is_caught(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rec = TraceRecorder("s5", directory=tmp_path)
    rec.start("c1", "write", {"path": "ghost.txt"})
    rec.end("c1", tool="write", status="ok")

    report = closure("s5", workspace=repo, directory=tmp_path)

    assert [row["target"] for row in report.called_but_unchanged] == ["ghost.txt"]
    assert report.consistent is False
    assert "说改了没变" in render_closure(report)


def test_a_write_claim_the_workspace_supports_is_not_flagged(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "new.txt").write_text("x", encoding="utf-8")
    rec = TraceRecorder("s6", directory=tmp_path)
    rec.start("c1", "write", {"path": "new.txt"})
    rec.end("c1", tool="write", status="ok")

    report = closure("s6", workspace=repo, directory=tmp_path)

    assert report.called_but_unchanged == ()
    # `a.txt` is unchanged, so the only caller-explained path is new.txt and the
    # report must still be consistent: one write, one file, no other changes.
    assert report.changed_but_uncalled == ()


def test_a_change_no_recorded_call_explains_is_caught(tmp_path: Path) -> None:
    """A subprocess or a person writes a file; the tee never saw it."""

    repo = _repo(tmp_path)
    rec = TraceRecorder("s7", directory=tmp_path)
    rec.start("c1", "read", {"path": "a.txt"})
    rec.end("c1", tool="read", status="ok")
    (repo / "silent.txt").write_text("x", encoding="utf-8")

    report = closure("s7", workspace=repo, directory=tmp_path)

    assert "silent.txt" in report.changed_but_uncalled
    assert report.consistent is False
    assert "变了没调用" in render_closure(report)


def test_a_path_named_in_a_shell_command_explains_the_change(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rec = TraceRecorder("s8", directory=tmp_path)
    rec.start("c1", "bash", {"command": "printf x > via-shell.txt"})
    rec.end("c1", tool="bash", status="ok")
    (repo / "via-shell.txt").write_text("x", encoding="utf-8")

    report = closure("s8", workspace=repo, directory=tmp_path)

    assert report.changed_but_uncalled == ()
    # It is explained by the command text, but the record still says the
    # attribution is textual, not a per-path receipt.
    assert report.write_capable_calls == 1


def test_an_unreadable_record_is_not_treated_as_empty(tmp_path: Path) -> None:
    (tmp_path / "trace-bad.jsonl").write_text("not json\n", encoding="utf-8")

    report = closure("bad", workspace=tmp_path, directory=tmp_path)

    assert report.unreadable
    assert report.consistent is False


def test_a_workspace_without_vcs_says_it_cannot_tell(tmp_path: Path) -> None:
    rec = TraceRecorder("s9", directory=tmp_path)
    rec.start("c1", "write", {"path": "x.txt"})
    rec.end("c1", tool="write", status="ok")

    report = closure("s9", workspace=tmp_path, directory=tmp_path)

    assert report.changed_known is False
    assert report.consistent is False


def test_args_are_bounded_so_one_huge_command_cannot_fill_the_ledger(
    tmp_path: Path,
) -> None:
    from xenon.trace import ARGS_LIMIT

    rec = TraceRecorder("s10", directory=tmp_path)
    rec.start("c1", "bash", {"command": "x" * (ARGS_LIMIT + 1000)})

    payload = json.loads(
        (tmp_path / "trace-s10.jsonl").read_text(encoding="utf-8").splitlines()[0]
    )["payload"]

    assert len(payload["args"]["command"]) == ARGS_LIMIT
    assert payload["args"]["command__truncated"] == ARGS_LIMIT + 1000


def test_the_cli_record_and_closure_round_trip(tmp_path: Path, monkeypatch) -> None:
    import io
    import sys

    from xenon import main as main_mod

    repo = _repo(tmp_path)
    (repo / "made.txt").write_text("x", encoding="utf-8")
    stream = io.StringIO(
        json.dumps({"op": "start", "call_id": "c1", "tool": "write",
                    "args": {"path": "made.txt"}}) + "\n"
        + json.dumps({"op": "end", "call_id": "c1", "tool": "write", "status": "ok"}) + "\n"
    )
    monkeypatch.setattr(sys, "stdin", stream)

    class _Record:
        session = "cli"
        trace_dir = str(tmp_path)

    assert main_mod._cmd_record(_Record()) == 0

    class _Closure(_Record):
        root = str(repo)
        base = None
        json = True

    assert main_mod._cmd_closure(_Closure()) == 0


def test_a_recorded_session_is_reloaded_with_its_call_ids(tmp_path: Path) -> None:
    """A restarted adapter must not re-append what is already on disk."""

    first = TraceRecorder("s11", directory=tmp_path)
    first.start("c1", "bash", {"command": "ls"})
    first.end("c1", tool="bash", status="ok")
    first.close()

    second = TraceRecorder("s11", directory=tmp_path)

    assert second.start("c1", "bash", {"command": "ls"}).duplicate is True
    assert second.end("c1", tool="bash", status="ok").duplicate is True
    assert closure("s11", workspace=tmp_path, directory=tmp_path).calls == 1


def test_a_call_without_an_id_is_refused(tmp_path: Path) -> None:
    rec = TraceRecorder("s12", directory=tmp_path)
    for call in (lambda: rec.start("", "bash"), lambda: rec.end("", tool="bash")):
        try:
            call()
        except ValueError:
            continue
        raise AssertionError("an empty call_id must be refused")


def test_an_unknown_status_string_is_recorded_as_failure(tmp_path: Path) -> None:
    rec = TraceRecorder("s13", directory=tmp_path)
    rec.start("c1", "bash", {"command": "ls"})
    rec.end("c1", tool="bash", status="weird")

    payload = json.loads(
        (tmp_path / "trace-s13.jsonl").read_text(encoding="utf-8").splitlines()[-1]
    )["payload"]

    assert payload["receipt"]["status"] == "failed"


def test_paths_nested_in_args_still_explain_a_change(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rec = TraceRecorder("s14", directory=tmp_path)
    rec.start("c1", "bash", {"command": ["git", "add", "nested.txt"]})
    rec.end("c1", tool="bash", status="ok")
    (repo / "nested.txt").write_text("x", encoding="utf-8")

    report = closure("s14", workspace=repo, directory=tmp_path)

    assert report.changed_but_uncalled == ()


def test_a_write_without_a_path_cannot_be_checked_and_is_not_blamed(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    rec = TraceRecorder("s15", directory=tmp_path)
    rec.start("c1", "edit", {"old_string": "a", "new_string": "b"})
    rec.end("c1", tool="edit", status="ok")

    report = closure("s15", workspace=repo, directory=tmp_path)

    assert report.called_but_unchanged == ()


def test_the_card_lists_more_than_ten_unexplained_paths(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    for index in range(12):
        (repo / f"f{index}.txt").write_text("x", encoding="utf-8")

    card = render_closure(closure("s16", workspace=repo, directory=tmp_path))

    assert "…另有 2 个" in card


def test_the_card_states_when_the_record_is_unreadable(tmp_path: Path) -> None:
    (tmp_path / "trace-s17.jsonl").write_text("{}\nnot json\n", encoding="utf-8")

    card = render_closure(closure("s17", workspace=tmp_path, directory=tmp_path))

    assert "读不出" in card


def test_the_default_ledger_dir_is_under_the_users_home(monkeypatch) -> None:
    from xenon.trace import default_ledger_dir, trace_path

    # The autouse isolation fixture points XENON_LEDGER_DIR at a temp dir; clear
    # it so this test observes the true fallback (home/.xenon/ledger).
    monkeypatch.delenv("XENON_LEDGER_DIR", raising=False)

    assert default_ledger_dir().name == "ledger"
    assert trace_path("weird/session id").name == "trace-weird-session-id.jsonl"


def test_the_cli_record_command_needs_a_session(capsys) -> None:
    from xenon import main as main_mod

    class _Args:
        session = None
        trace_dir = None

    assert main_mod._cmd_record(_Args()) == 2
    assert "--session" in capsys.readouterr().err


def test_the_cli_record_command_reports_bad_lines_and_unknown_ops(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import io
    import sys

    from xenon import main as main_mod

    stream = io.StringIO("not json\n\n" + json.dumps({"op": "bogus"}) + "\n")
    monkeypatch.setattr(sys, "stdin", stream)

    class _Args:
        session = "cli2"
        trace_dir = str(tmp_path)

    assert main_mod._cmd_record(_Args()) == 0
    err = capsys.readouterr().err
    assert "not JSON" in err and "unknown op" in err


def test_the_cli_record_command_accepts_a_gap(tmp_path: Path, monkeypatch) -> None:
    import io
    import sys

    from xenon import main as main_mod

    stream = io.StringIO(
        json.dumps({"op": "gap", "reason": "offline", "missed": 2}) + "\n"
    )
    monkeypatch.setattr(sys, "stdin", stream)

    class _Args:
        session = "cli3"
        trace_dir = str(tmp_path)

    assert main_mod._cmd_record(_Args()) == 0
    assert closure("cli3", workspace=tmp_path, directory=tmp_path).gaps[0]["missed"] == 2


def test_the_cli_record_command_survives_a_bad_event_without_dying(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Fail-open means a malformed event costs that event, not the session."""

    import io
    import sys

    from xenon import main as main_mod

    stream = io.StringIO(json.dumps({"op": "start", "call_id": "", "tool": "bash"}) + "\n")
    monkeypatch.setattr(sys, "stdin", stream)

    class _Args:
        session = "cli4"
        trace_dir = str(tmp_path)

    assert main_mod._cmd_record(_Args()) == 0
    assert "call_id" in capsys.readouterr().err


def test_the_cli_closure_command_needs_a_session(capsys) -> None:
    from xenon import main as main_mod

    class _Args:
        session = None
        root = None
        base = None
        json = False
        trace_dir = None

    assert main_mod._cmd_closure(_Args()) == 2
    assert "用法" in capsys.readouterr().out


def test_the_cli_closure_command_prints_a_card_and_returns_one(
    tmp_path: Path, capsys
) -> None:
    from xenon import main as main_mod

    class _Args:
        session = "nope"
        root = str(tmp_path)
        base = None
        json = False
        trace_dir = str(tmp_path)

    assert main_mod._cmd_closure(_Args()) == 1
    assert "判定" in capsys.readouterr().out


def test_the_cli_dispatches_record_and_closure(tmp_path: Path, monkeypatch) -> None:
    import sys

    import xenon.main as main_mod

    seen: dict = {}
    monkeypatch.setattr(main_mod, "_cmd_record", lambda args: seen.setdefault("r", args.session) and 0)
    monkeypatch.setattr(main_mod, "_cmd_closure", lambda args: seen.setdefault("c", args.session) and 0)
    monkeypatch.setattr(main_mod, "_launch_ts", lambda _args: None)

    for command in ("record", "closure"):
        monkeypatch.setattr(sys, "argv", ["xenon", command, "--session", "s-dispatch"])
        try:
            main_mod.cli()
        except SystemExit as exc:
            assert exc.code == 0

    assert seen == {"r": "s-dispatch", "c": "s-dispatch"}


def test_a_ledger_that_cannot_be_opened_is_reported_not_swallowed(
    tmp_path: Path, monkeypatch
) -> None:
    from xenon.ledger.store import Ledger
    from xenon.trace import TraceRecorder

    rec = TraceRecorder("s18", directory=tmp_path)
    rec.start("c1", "bash", {"command": "ls"})

    def _boom(self):
        raise OSError("permission denied")

    monkeypatch.setattr(Ledger, "read", _boom)

    report = closure("s18", workspace=tmp_path, directory=tmp_path)

    assert "permission denied" in report.unreadable
    assert report.consistent is False
    assert "读不出" in render_closure(report)


def test_blank_lines_are_not_counted_as_unparsable(tmp_path: Path) -> None:
    (tmp_path / "trace-s19.jsonl").write_text("\n\n{}\n", encoding="utf-8")

    report = closure("s19", workspace=tmp_path, directory=tmp_path)

    assert report.unreadable == ""


def test_the_card_mentions_gaps_and_results_without_a_start(tmp_path: Path) -> None:
    rec = TraceRecorder("s20", directory=tmp_path)
    rec.gap("offline", missed=1)
    rec.end("c9", tool="bash", status="ok")

    card = render_closure(closure("s20", workspace=tmp_path, directory=tmp_path))

    assert "缺口" in card and "无来源" in card


def test_the_cli_record_command_reports_an_unwritable_trace_dir(
    tmp_path: Path, capsys
) -> None:
    from xenon import main as main_mod

    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")

    class _Args:
        session = "cli5"
        trace_dir = str(blocker / "trace")

    assert main_mod._cmd_record(_Args()) == 2
    assert "record:" in capsys.readouterr().err


def test_the_cli_closure_accepts_the_positional_session(tmp_path: Path, capsys) -> None:
    """Documented as `xenon closure <session>`; the flag-only version lied."""

    from xenon import main as main_mod

    class _Args:
        session = None
        workflow_path = "positional"
        root = str(tmp_path)
        base = None
        json = True
        trace_dir = str(tmp_path)

    assert main_mod._cmd_closure(_Args()) == 1
    assert '"session": "positional"' in capsys.readouterr().out


def test_a_second_recorder_for_the_same_session_is_refused(tmp_path: Path) -> None:
    """One writer per ledger: two producers interleave lines and break the chain."""

    from xenon.trace import TraceBusy

    first = TraceRecorder("s21", directory=tmp_path)
    try:
        TraceRecorder("s21", directory=tmp_path)
    except TraceBusy:
        pass
    else:
        raise AssertionError("a second writer must be refused, not silently allowed")
    finally:
        first.close()

    # After the owner leaves, the lock is free again.
    again = TraceRecorder("s21", directory=tmp_path)
    assert again.start("c1", "bash", {"command": "ls"}).written is True


def test_a_busy_window_leaves_a_sidecar_gap_that_closure_reports(
    tmp_path: Path, monkeypatch
) -> None:
    """The losing window must not be invisible, only silent on the ledger."""

    import io
    import sys

    from xenon import main as main_mod

    first = TraceRecorder("s22", directory=tmp_path)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    class _Args:
        session = "s22"
        trace_dir = str(tmp_path)

    assert main_mod._cmd_record(_Args()) == 3

    report = closure("s22", workspace=tmp_path, directory=tmp_path)

    assert len(report.gaps) == 1
    assert "another recorder" in report.gaps[0]["reason"]
    assert report.consistent is False
    first.close()


def test_a_sidecar_line_that_is_not_json_is_ignored_not_fatal(tmp_path: Path) -> None:
    rec = TraceRecorder("s23", directory=tmp_path)
    rec.path.with_suffix(".gaps.jsonl").write_text("not json\n", encoding="utf-8")

    report = closure("s23", workspace=tmp_path, directory=tmp_path)

    assert report.gaps == ()
    rec.close()


def test_both_lock_platforms_refuse_a_second_owner(
    tmp_path: Path, monkeypatch
) -> None:
    """CI is Linux, dev is Windows; neither branch may be untested.

    The lock is what keeps one writer per ledger, so both implementations are
    exercised everywhere by injecting a stateful stand-in for the absent module.
    """

    import sys
    import types

    from xenon import trace as trace_mod

    calls: list[tuple[str, int]] = []

    def _fake_module(name: str) -> types.SimpleNamespace:
        # The real implementations lock the *file*, so a different descriptor
        # still conflicts.  Emulate that by refusing the second acquire.
        state = {"acquired": False}

        def _lock(fd: int, mode: int, *_rest) -> None:
            calls.append((name, mode))
            releasing = (name == "msvcrt" and mode == 2) or (
                name == "fcntl" and mode == 4
            )
            if releasing:
                state["acquired"] = False
                return
            if state["acquired"]:
                raise OSError("locked")
            state["acquired"] = True

        if name == "msvcrt":
            return types.SimpleNamespace(
                LK_NBLCK=1, LK_UNLCK=2,
                locking=lambda fd, mode, n: _lock(fd, mode, n),
            )
        return types.SimpleNamespace(
            LOCK_EX=1, LOCK_NB=2, LOCK_UN=4,
            flock=lambda fd, mode: _lock(fd, mode),
        )

    for platform, module in (("nt", "msvcrt"), ("posix", "fcntl")):
        monkeypatch.setattr(trace_mod, "_lock_impl", lambda m=module: m)
        monkeypatch.setitem(sys.modules, module, _fake_module(module))
        handle = trace_mod._acquire_lock(tmp_path / f"{platform}.lock")
        try:
            try:
                trace_mod._acquire_lock(tmp_path / f"{platform}.lock")
            except trace_mod.TraceBusy:
                pass
            else:
                raise AssertionError(f"{platform}: a held lock must refuse a second owner")
        finally:
            handle.close()

    assert any(lib == "msvcrt" and mode == 1 for lib, mode in calls)  # LK_NBLCK
    assert any(lib == "fcntl" and mode & 1 for lib, mode in calls)  # LOCK_EX|LOCK_NB


def test_closing_through_the_windows_branch_releases_the_lock(
    tmp_path: Path, monkeypatch
) -> None:
    import sys
    import types

    from xenon import trace as trace_mod

    unlocked: list[int] = []
    monkeypatch.setattr(trace_mod, "_lock_impl", lambda: "msvcrt")
    monkeypatch.setitem(
        sys.modules,
        "msvcrt",
        types.SimpleNamespace(
            LK_NBLCK=1,
            LK_UNLCK=2,
            locking=lambda fd, mode, n: unlocked.append(mode),
        ),
    )

    rec = TraceRecorder("s27", directory=tmp_path)
    rec.close()

    assert 1 in unlocked and 2 in unlocked
    assert rec._lock is None


def test_closing_twice_is_harmless(tmp_path: Path) -> None:
    rec = TraceRecorder("s24", directory=tmp_path)
    rec.close()
    rec.close()
    assert rec._lock is None


def test_a_sidecar_that_cannot_be_written_is_not_fatal(
    tmp_path: Path, monkeypatch
) -> None:
    rec = TraceRecorder("s25", directory=tmp_path)

    def _boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("pathlib.Path.open", _boom)

    rec.note_busy(reason="lock taken")  # must not raise
    rec.close()


def test_a_busy_note_that_cannot_be_written_is_not_fatal(
    tmp_path: Path, monkeypatch
) -> None:
    from xenon import main as main_mod

    monkeypatch.setattr(
        "pathlib.Path.mkdir", lambda *a, **k: (_ for _ in ()).throw(OSError("nope"))
    )
    main_mod._record_busy_note("s26", "lock taken", str(tmp_path))  # must not raise


def test_note_busy_writes_the_sidecar_it_promises(tmp_path: Path) -> None:
    rec = TraceRecorder("s28", directory=tmp_path)
    rec.note_busy(reason="another window owns it")

    sidecar = rec.path.with_suffix(".gaps.jsonl")
    payload = json.loads(sidecar.read_text(encoding="utf-8").strip())

    assert payload["session"] == "s28"
    assert "another window" in payload["reason"]
    rec.close()


def test_an_absolute_path_from_the_caller_is_matched_against_git_names(
    tmp_path: Path,
) -> None:
    """Measured false accusation: args carry `D:/repo/x.py`, git says `x.py`."""

    repo = _repo(tmp_path)
    (repo / "made.txt").write_text("x", encoding="utf-8")
    rec = TraceRecorder("s30", directory=tmp_path)
    rec.start("c1", "edit", {"path": str(repo / "made.txt")})
    rec.end("c1", tool="edit", status="ok")

    report = closure("s30", workspace=repo, directory=tmp_path)

    assert report.called_but_unchanged == ()
    assert report.consistent is True


def test_a_windows_style_absolute_path_is_normalized_too(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "win.txt").write_text("x", encoding="utf-8")
    rec = TraceRecorder("s31", directory=tmp_path)
    rec.start("c1", "edit", {"path": str(repo / "win.txt").replace("/", "\\")})
    rec.end("c1", tool="edit", status="ok")

    report = closure("s31", workspace=repo, directory=tmp_path)

    assert report.called_but_unchanged == ()


def test_a_truncated_argument_is_not_read_as_absence_of_a_call(tmp_path: Path) -> None:
    """A 2000-char cut can hide the path; asserting "nobody mentioned it" lies."""

    repo = _repo(tmp_path)
    (repo / "hidden.txt").write_text("x", encoding="utf-8")
    rec = TraceRecorder("s32", directory=tmp_path)
    rec.start(
        "c1",
        "bash",
        {"command": "python - << 'PY'\n" + "x" * 2100, "command__truncated": 5000},
    )
    rec.end("c1", tool="bash", status="ok")

    report = closure("s32", workspace=repo, directory=tmp_path)

    assert report.changed_but_uncalled == ()
    assert "hidden.txt" in report.possibly_in_truncated_args
    assert report.truncated_calls == 1
    assert report.consistent is False
    assert "截断" in render_closure(report)


def test_a_named_path_is_still_explained_even_when_other_args_were_cut(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    rec = TraceRecorder("s33", directory=tmp_path)
    rec.start(
        "c1",
        "bash",
        {"command": "printf x > named.txt", "command__truncated": 3000},
    )
    rec.end("c1", tool="bash", status="ok")
    (repo / "named.txt").write_text("x", encoding="utf-8")

    report = closure("s33", workspace=repo, directory=tmp_path)

    assert report.possibly_in_truncated_args == ()
    assert report.changed_but_uncalled == ()


def test_normalization_handles_dot_slash_and_unresolvable_paths(tmp_path: Path) -> None:
    from xenon.trace import _normalize

    workspace = tmp_path

    assert _normalize("./x.py", workspace) == "x.py"
    # An absolute path outside the workspace cannot be made relative; keep it.
    outside = tmp_path.parent / "elsewhere.txt"
    assert _normalize(str(outside), workspace).endswith("elsewhere.txt")
    assert _normalize("", workspace) == ""


def test_a_mentioned_path_is_matched_through_normalization(tmp_path: Path) -> None:
    from xenon.trace import _mentioned

    workspace = tmp_path / "ws"
    workspace.mkdir()

    assert _mentioned("x.py", [f"{workspace}/x.py"], workspace) is True
    # Substring fails ("./x.py" does not contain "./x.py" as a clean path),
    # normalization carries it.
    assert _mentioned("./x.py", ["x.py"], workspace) is True
    assert _mentioned("x.py", ["nothing here"], workspace) is False


def test_the_card_elides_more_than_ten_truncated_paths(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rec = TraceRecorder("s34", directory=tmp_path)
    rec.start("c1", "bash", {"command": "python x", "command__truncated": 9000})
    rec.end("c1", tool="bash", status="ok")
    for index in range(12):
        (repo / f"hidden{index}.txt").write_text("x", encoding="utf-8")

    card = render_closure(closure("s34", workspace=repo, directory=tmp_path))

    assert "…另有 2 个" in card


def test_the_lock_is_taken_at_offset_zero(tmp_path: Path) -> None:
    """`a+b` parks the position at EOF; msvcrt locks from the position.

    Two processes would then lock different bytes, both "succeed", and the
    multi-writer corruption would come back — measured on Windows, invisible on
    Linux because flock locks the whole file.
    """

    from xenon.trace import _acquire_lock

    target = tmp_path / "pos.lock"
    target.write_text("preexisting\n", encoding="utf-8")

    handle = _acquire_lock(target)
    try:
        assert handle.tell() == 0
    finally:
        handle.close()


def test_the_json_report_carries_the_truncation_fields(tmp_path: Path) -> None:
    """The card showed them; the machine-readable answer must too."""

    from xenon.trace import to_json

    rec = TraceRecorder("s40", directory=tmp_path)
    rec.start("c1", "bash", {"command": "x", "command__truncated": 30000})
    rec.end("c1", tool="bash", status="ok")
    rec.close()

    payload = json.loads(to_json(closure("s40", workspace=tmp_path, directory=tmp_path)))

    assert payload["truncated_calls"] == 1
    assert "possibly_in_truncated_args" in payload


def test_since_seq_lets_a_long_session_be_judged_from_a_clean_point(
    tmp_path: Path,
) -> None:
    """Old truncation otherwise makes every path "possibly truncated" forever."""

    repo = _repo(tmp_path)
    rec = TraceRecorder("s41", directory=tmp_path)
    rec.start("c1", "bash", {"command": "x", "command__truncated": 30000})
    rec.end("c1", tool="bash", status="ok")
    mark = json.loads(
        (tmp_path / "trace-s41.jsonl").read_text(encoding="utf-8").splitlines()[-1]
    )["seq"]
    (repo / "later.txt").write_text("x", encoding="utf-8")
    rec.close()

    whole = closure("s41", workspace=repo, directory=tmp_path)
    fresh = closure("s41", workspace=repo, directory=tmp_path, since_seq=mark)

    assert whole.possibly_in_truncated_args == ("later.txt",)
    assert fresh.changed_but_uncalled == ("later.txt",)
    assert fresh.truncated_calls == 0


def _committed_edit(repo: Path, name: str, when: int) -> str:
    """Commit a file with a fixed author/commit date; return the SHA."""

    path = repo / name
    path.write_text("changed\n", encoding="utf-8")
    _git(repo, "add", name)
    stamp = f"{when} +0000"
    subprocess.run(
        ["git", "commit", "-q", "-m", f"edit {name}"],
        cwd=repo,
        check=True,
        capture_output=True,
        env={**_env(), "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp},
    )
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _env() -> dict:
    import os

    return dict(os.environ)


def test_an_edit_committed_before_the_base_is_not_an_accusation(tmp_path: Path) -> None:
    """The false accusation that motivated the third tier (#509).

    `closure --base <commit>` compared "declared" with "diff since base".  An
    edit that landed *before* the base has no diff in that window, so the tool
    said "you claimed an edit that did not happen" — ten times on a real
    session, for edits that were already in main.  The declaration carries a
    time and git carries commit dates; comparing them separates "did not
    happen" from "happened earlier".
    """

    repo = _repo(tmp_path)
    rec = TraceRecorder("s-landed", directory=tmp_path)
    rec.start("c1", "write", {"path": "a.txt"})
    rec.end("c1", tool="write", status="ok")
    rec.close()

    # Committed one minute after the call, then taken as the baseline: the
    # diff since then is empty by construction.
    sha = _committed_edit(repo, "a.txt", when=int(time.time()) + 60)

    report = closure("s-landed", workspace=repo, directory=tmp_path, base=sha)

    assert report.called_but_unchanged == ()
    assert [row["target"] for row in report.landed_before_base] == ["a.txt"]
    assert report.landed_before_base[0]["commit"] == sha[:12]
    assert "说改了没变  write" not in render_closure(report)
    assert "已落地" in render_closure(report)


def test_an_edit_with_no_commit_after_it_is_still_an_accusation(tmp_path: Path) -> None:
    """The other half of the tier: nothing explains it, so it stays accused."""

    repo = _repo(tmp_path)
    rec = TraceRecorder("s-ghost", directory=tmp_path)
    rec.start("c1", "write", {"path": "ghost.txt"})
    rec.end("c1", tool="write", status="ok")
    rec.close()

    report = closure("s-ghost", workspace=repo, directory=tmp_path)

    assert [row["target"] for row in report.called_but_unchanged] == ["ghost.txt"]
    assert report.landed_before_base == ()


def test_landed_before_base_reaches_the_json_report(tmp_path: Path) -> None:
    """A field the machine reader cannot see is a field the operator lacks."""

    repo = _repo(tmp_path)
    rec = TraceRecorder("s-json", directory=tmp_path)
    rec.start("c1", "write", {"path": "a.txt"})
    rec.end("c1", tool="write", status="ok")
    rec.close()
    sha = _committed_edit(repo, "a.txt", when=int(time.time()) + 60)

    data = closure("s-json", workspace=repo, directory=tmp_path, base=sha).to_dict()

    assert data["landed_before_base"][0]["target"] == "a.txt"


def test_an_edit_under_dot_git_is_unobservable_not_an_accusation(tmp_path: Path) -> None:
    """`git status` never reports its own directory.

    Five edits in a real session went to `.git/` scratch files and were then
    accused of not landing.  The record was right; the probe cannot see that
    directory by construction, and "invisible" must never be printed as "did
    not happen".
    """

    repo = _repo(tmp_path)
    scratch = repo / ".git" / "scratch"
    scratch.mkdir()
    (scratch / "note.txt").write_text("x", encoding="utf-8")
    rec = TraceRecorder("s-gitdir", directory=tmp_path)
    rec.start("c1", "write", {"path": ".git/scratch/note.txt"})
    rec.end("c1", tool="write", status="ok")
    rec.close()

    report = closure("s-gitdir", workspace=repo, directory=tmp_path)

    assert report.called_but_unchanged == ()
    assert [row["target"] for row in report.unobservable] == [".git/scratch/note.txt"]
    assert "看不见" in render_closure(report)
    assert "说改了没变  write" not in render_closure(report)


def test_event_epoch_refuses_to_guess() -> None:
    """No timestamp means "cannot compare", not "now".

    Guessing "now" would accuse every edit that merely predates the run.
    """

    from types import SimpleNamespace

    from xenon.trace import _event_epoch

    assert _event_epoch(SimpleNamespace(ts=1700000000.5)) == 1700000000.5
    assert _event_epoch(SimpleNamespace(ts=None)) is None
    assert _event_epoch(SimpleNamespace(ts="")) is None
    assert _event_epoch(SimpleNamespace(ts="not a date")) is None
    parsed = _event_epoch(SimpleNamespace(ts="2026-12-03T11:38:15.529+00:00"))
    assert parsed is not None and parsed > 0


def test_commits_after_filters_by_path(tmp_path: Path) -> None:
    """The tier is per path: another file's commit must not excuse this one."""

    from xenon.catalog.worktree import GitWorktreeProbe

    repo = _repo(tmp_path)
    when = int(time.time()) + 60
    _committed_edit(repo, "a.txt", when=when)

    probe = GitWorktreeProbe(str(repo))

    assert probe.commits_after(when - 120, "a.txt")
    assert probe.commits_after(when - 120, "b.txt") == ()


def test_commits_after_says_it_cannot_tell_outside_a_repository(tmp_path: Path) -> None:
    """None is not an empty tuple: "could not ask" must not read as "no commit"."""

    from xenon.catalog.worktree import GitWorktreeProbe

    plain = tmp_path / "plain"
    plain.mkdir()

    assert GitWorktreeProbe(str(plain)).commits_after(1.0, "a.txt") is None


def test_the_adapter_sidecar_record_is_counted_as_a_gap(tmp_path: Path) -> None:
    """The JS adapter writes this shape when a recorder dies mid-stream (#508).

    Its reason carries the count; `closure` must surface both, because "the
    adapter lost eleven events" is exactly the kind of hole the report exists
    to make visible.
    """

    sidecar = tmp_path / "trace-s-adapter.gaps.jsonl"
    sidecar.write_text(
        json.dumps(
            {
                "session": "s-adapter",
                "reason": "recorder exited before writing everything "
                "(11 event(s) not recorded)",
                "at": 1.0,
                "adapter": "pi",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    rec = TraceRecorder("s-adapter", directory=tmp_path)
    rec.start("c1", "bash", {"command": "ls"})
    rec.end("c1", tool="bash", status="ok")
    rec.close()

    report = closure("s-adapter", workspace=tmp_path, directory=tmp_path)

    assert len(report.gaps) == 1
    assert "11 event(s) not recorded" in str(report.gaps[0]["reason"])
    assert report.consistent is False
    assert "缺口" in render_closure(report)
