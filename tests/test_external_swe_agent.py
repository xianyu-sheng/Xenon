"""SWE-agent trajectories, in both on-disk shapes.

SWE-agent's ``edit`` never names its file: it edits whatever ``open`` /
``create`` made current.  The adapter tracks that state, so the tests below are
really about whether the current-file tracking survives failed opens, creates
that become the current file, and edits that land on the right path.
"""

from __future__ import annotations

import json
from pathlib import Path

from xenon.external import SweAgentAdapter, resolve_adapter


def _ai(action: str) -> dict:
    """One ``ai`` record whose fenced code block is the action."""

    return {"role": "ai", "text": f"reasoning prose\n\n```\n{action}\n```"}


def _user(observation: str) -> dict:
    return {"role": "user", "text": observation}


def _system() -> dict:
    return {"role": "system", "system_prompt": "you are an agent", "text": None}


def _chat(path: Path, *records: dict) -> Path:
    path.write_text(
        "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n",
        encoding="utf-8",
    )
    return path


def _traj(path: Path, *steps: tuple[str, str]) -> Path:
    """The native ``.traj`` shape: ``{"info": ..., "trajectory": [...]}``."""

    path.write_text(
        json.dumps(
            {
                "info": {"instance_id": "x"},
                "trajectory": [
                    {"action": action, "observation": obs} for action, obs in steps
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


# ── format ──────────────────────────────────────────────────────────────────


def test_a_chat_stream_is_read_as_swe_agent(tmp_path: Path) -> None:
    transcript = _chat(
        tmp_path / "s.jsonl",
        _system(),
        _user("issue text"),
        _ai("ls -F"),
    )

    assert isinstance(resolve_adapter(transcript), SweAgentAdapter)


def test_a_native_traj_is_read_as_swe_agent(tmp_path: Path) -> None:
    transcript = _traj(tmp_path / "s.traj", ("python -c 'x'", "output"))

    assert isinstance(resolve_adapter(transcript), SweAgentAdapter)


def test_openhands_is_not_mistaken_for_swe_agent(tmp_path: Path) -> None:
    transcript = tmp_path / "oh.jsonl"
    transcript.write_text(
        json.dumps({"role": "assistant", "content": "hi", "tool_calls": []}) + "\n",
        encoding="utf-8",
    )

    assert SweAgentAdapter().sniff(transcript) is False


# ── claims ──────────────────────────────────────────────────────────────────


def test_open_then_edit_claims_the_opened_file(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _chat(
        tmp_path / "s.jsonl",
        _system(),
        _user("issue"),
        _ai("open src/a.py 10"),
        _user("[File: /repo/src/a.py (50 lines total)]\n10:x"),
        _ai("edit 12:14"),
        _user("[File: /repo/src/a.py (50 lines total)]\n12:new"),
    )

    changes, commands, dropped = SweAgentAdapter().read(transcript, workspace=workspace)

    assert [(item.path, item.kind.value) for item in changes] == [
        ("src/a.py", "file_changed")
    ]
    assert commands == ()
    assert dropped == 0


def test_create_sets_current_file_and_folds_into_change(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _chat(
        tmp_path / "s.jsonl",
        _system(),
        _user("issue"),
        _ai("create b.py"),
        _user("[File: /repo/b.py (0 lines total)]"),
        _ai("edit 1:1"),
        _user("[File: /repo/b.py (1 lines total)]\n1:print(1)"),
    )

    changes, _, _ = SweAgentAdapter().read(transcript, workspace=workspace)

    # create then edit: the edit outranks the create, but the file was created.
    assert [(item.path, item.kind.value) for item in changes] == [("b.py", "file_changed")]
    assert changes[0].calls == 2


def test_create_alone_is_file_created(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _chat(
        tmp_path / "s.jsonl",
        _system(),
        _user("issue"),
        _ai("create scratch.py"),
        _user("[File: /repo/scratch.py (0 lines total)]"),
    )

    changes, _, _ = SweAgentAdapter().read(transcript, workspace=workspace)

    assert [(item.path, item.kind.value) for item in changes] == [
        ("scratch.py", "file_created")
    ]


def test_a_failed_open_does_not_move_the_current_file(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _chat(
        tmp_path / "s.jsonl",
        _system(),
        _user("issue"),
        _ai("open wrong/path.py 1"),
        _user("File wrong/path.py not found"),
        _ai("edit 1:1"),
        _user("[File: /repo/wrong/path.py (1 lines total)]"),
    )

    changes, _, _ = SweAgentAdapter().read(transcript, workspace=workspace)

    # The open failed, so the edit has no known target — a blind spot, not a claim.
    assert changes == ()


def test_a_failed_create_is_an_attempt_not_a_claim(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _chat(
        tmp_path / "s.jsonl",
        _system(),
        _user("issue"),
        _ai("create existing.py"),
        _user("File already exists"),
    )

    changes, _, dropped = SweAgentAdapter().read(transcript, workspace=workspace)

    assert changes == ()
    assert dropped == 1


def test_a_syntax_error_edit_is_still_a_claim(tmp_path: Path) -> None:
    # SWE-agent applies the edit and only reports a linter warning, so the file
    # really did change and the claim must stand.
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _chat(
        tmp_path / "s.jsonl",
        _system(),
        _user("issue"),
        _ai("open a.py"),
        _user("[File: /repo/a.py (5 lines total)]"),
        _ai("edit 2:2"),
        _user("Your proposed edit has introduced new syntax error(s).\nERRORS:\n- F821"),
    )

    changes, _, dropped = SweAgentAdapter().read(transcript, workspace=workspace)

    assert [(item.path, item.kind.value) for item in changes] == [("a.py", "file_changed")]
    assert dropped == 0


def test_shell_commands_are_claimed_and_editing_commands_are_not(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _chat(
        tmp_path / "s.jsonl",
        _system(),
        _user("issue"),
        _ai("python reproduce.py"),
        _user("Traceback (most recent call last): ..."),
        _ai("git diff"),
        _user("diff --git a/x b/x"),
        _ai("scroll_up"),
        _user("[File: /repo/a.py]"),
        _ai("submit"),
        _user(""),
    )

    changes, commands, _ = SweAgentAdapter().read(transcript, workspace=workspace)

    assert changes == ()
    assert [item.command for item in commands] == ["python reproduce.py", "git diff"]


def test_a_delete_command_is_visible_to_removed_paths(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _chat(
        tmp_path / "s.jsonl",
        _system(),
        _user("issue"),
        _ai("create scratch.py"),
        _user("[File: /repo/scratch.py (0 lines total)]"),
        _ai("rm scratch.py"),
        _user(""),
    )

    _, commands, _ = SweAgentAdapter().read(transcript, workspace=workspace)

    assert any("rm scratch.py" in item.command for item in commands)


def test_blind_spots_counts_edits_with_no_open_file(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _chat(
        tmp_path / "s.jsonl",
        _system(),
        _user("issue"),
        _ai("edit 1:1"),
        _user("[File: /repo/a.py (1 lines total)]"),
        _ai("edit 2:2"),
        _user("[File: /repo/a.py (1 lines total)]"),
    )

    adapter = SweAgentAdapter()
    changes, _, _ = adapter.read(transcript, workspace=workspace)

    assert changes == ()
    assert adapter.blind_spots(transcript) == {"edit_without_open": 2}


def test_native_traj_reads_actions_directly(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _traj(
        tmp_path / "s.traj",
        ("open a.py", "[File: /repo/a.py (3 lines total)]"),
        ("edit 1:1", "[File: /repo/a.py (3 lines total)]"),
        ("python -m pytest", "1 passed"),
    )

    changes, commands, _ = SweAgentAdapter().read(transcript, workspace=workspace)

    assert [(item.path, item.kind.value) for item in changes] == [("a.py", "file_changed")]
    assert [item.command for item in commands] == ["python -m pytest"]
