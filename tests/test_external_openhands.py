"""OpenHands event streams (the OpenAI chat shape), and the editor sub-commands.

OpenHands logs the messages it sends to the model directly: an assistant record
carries ``tool_calls`` (``function.name`` + ``function.arguments`` as a JSON
string), a ``tool`` record carries the observation back under the same
``tool_call_id``.  Its one writing tool, ``str_replace_editor``, is really four
commands in a trench coat — ``view`` only reads, ``create`` creates, and
``str_replace`` / ``insert`` change a file in place — so the adapter reads those
sub-commands itself instead of pretending they are one flat tool.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import xenon.kernel  # noqa: F401 — ledger<->kernel import cycle
from xenon.external import OpenHandsAdapter, resolve_adapter


def _assistant(call_id: str, name: str, arguments: dict) -> dict:
    """One OpenHands assistant record carrying a single tool call."""

    return {
        "role": "assistant",
        "content": "thinking",
        "name": None,
        "tool_call_id": None,
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ],
    }


def _tool(call_id: str, name: str, content: str) -> dict:
    return {
        "role": "tool",
        "content": content,
        "name": name,
        "tool_call_id": call_id,
        "tool_calls": None,
    }


def _write_stream(path: Path, records: list[dict]) -> Path:
    path.write_text(
        "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n",
        encoding="utf-8",
    )
    return path


# ── format ──────────────────────────────────────────────────────────────────


def test_an_openhands_stream_is_read_as_openhands(tmp_path: Path) -> None:
    transcript = _write_stream(
        tmp_path / "events.jsonl",
        [_assistant("c1", "execute_bash", {"command": "pytest -q"})],
    )

    assert isinstance(resolve_adapter(transcript), OpenHandsAdapter)


def test_a_claude_code_log_is_not_mistaken_for_openhands(tmp_path: Path) -> None:
    transcript = tmp_path / "claude.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {"content": [{"type": "tool_use", "name": "Bash"}]},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    assert OpenHandsAdapter().sniff(transcript) is False
    assert resolve_adapter(transcript).name == "claude-code"


# ── claims ──────────────────────────────────────────────────────────────────


def test_editor_view_only_reads_and_claims_nothing(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_stream(
        tmp_path / "events.jsonl",
        [
            _assistant(
                "c1", "str_replace_editor", {"command": "view", "path": "/workspace"}
            ),
            _tool("c1", "str_replace_editor", "files and directories..."),
        ],
    )

    changes, commands, dropped = OpenHandsAdapter().read(transcript, workspace=workspace)

    assert changes == ()
    assert commands == ()
    assert dropped == 0


def test_editor_create_then_replace_folds_into_one_change(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    target = workspace / "a.py"
    transcript = _write_stream(
        tmp_path / "events.jsonl",
        [
            _assistant(
                "c1", "str_replace_editor", {"command": "create", "path": str(target)}
            ),
            _tool("c1", "str_replace_editor", "File created"),
            _assistant(
                "c2",
                "str_replace_editor",
                {"command": "str_replace", "path": str(target), "old_str": "x", "new_str": "y"},
            ),
            _tool("c2", "str_replace_editor", "The file has been updated."),
        ],
    )

    changes, commands, _ = OpenHandsAdapter().read(transcript, workspace=workspace)

    assert [(item.path, item.kind.value) for item in changes] == [("a.py", "file_changed")]
    assert changes[0].calls == 2
    assert commands == ()


def test_execute_bash_is_a_command_claim(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_stream(
        tmp_path / "events.jsonl",
        [
            _assistant("c1", "execute_bash", {"command": "pytest -q"}),
            _tool("c1", "execute_bash", "1 passed in 0.01s\n[The command completed with exit code 0]"),
        ],
    )

    changes, commands, _ = OpenHandsAdapter().read(transcript, workspace=workspace)

    assert changes == ()
    assert [item.command for item in commands] == ["pytest -q"]


def test_a_failed_bash_call_is_an_attempt_not_a_claim(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_stream(
        tmp_path / "events.jsonl",
        [
            _assistant("c1", "execute_bash", {"command": "pytest -q"}),
            _tool("c1", "execute_bash", "2 failed\n[The command completed with exit code 1]"),
        ],
    )

    changes, commands, dropped = OpenHandsAdapter().read(transcript, workspace=workspace)

    assert commands == ()
    assert dropped == 1


def test_a_failed_editor_edit_is_an_attempt_not_a_claim(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    target = workspace / "a.py"
    transcript = _write_stream(
        tmp_path / "events.jsonl",
        [
            _assistant(
                "c1",
                "str_replace_editor",
                {"command": "str_replace", "path": str(target), "old_str": "zzz", "new_str": "y"},
            ),
            _tool(
                "c1",
                "str_replace_editor",
                "The string to replace was not found in the file.",
            ),
        ],
    )

    changes, _, dropped = OpenHandsAdapter().read(transcript, workspace=workspace)

    assert changes == ()
    assert dropped == 1


def test_sandbox_root_is_stripped_to_repo_relative(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_stream(
        tmp_path / "events.jsonl",
        [
            _assistant(
                "c1",
                "str_replace_editor",
                {"command": "create", "path": "/workspace/my-repo__1.0/a.py"},
            ),
            _tool("c1", "str_replace_editor", "File created successfully"),
            _assistant(
                "c2", "execute_bash", {"command": "cd /workspace/my-repo__1.0 && rm a.py"}
            ),
            _tool("c2", "execute_bash", "ok [The command completed with exit code 0]"),
        ],
    )

    changes, commands, _ = OpenHandsAdapter().read(transcript, workspace=workspace)

    assert [(item.path, item.kind.value) for item in changes] == [("a.py", "file_created")]
    # the sandbox prefix is gone from the command too, so the delete stays visible
    assert any("rm a.py" in item.command for item in commands)


def test_host_workspace_inside_container_prefix_keeps_its_own_root(
    tmp_path: Path,
) -> None:
    # No files are created outside tmp_path. Claim extraction is read-only.
    workspace = Path("/workspace/checkout/nested")
    if not workspace.is_absolute():
        pytest.skip("POSIX absolute host paths only")
    transcript = _write_stream(
        tmp_path / "events.jsonl",
        [
            _assistant(
                "c1",
                "str_replace_editor",
                {"command": "create", "path": str(workspace / "a.py")},
            ),
            _assistant(
                "c2",
                "str_replace_editor",
                {"command": "create", "path": "/workspace/checkout/other/a.py"},
            ),
        ],
    )
    changes, _, _ = OpenHandsAdapter().read(transcript, workspace=workspace)
    assert {item.path for item in changes} == {"a.py", "/workspace/checkout/other/a.py"}


def test_sandbox_prefix_is_only_removed_at_a_directory_boundary(tmp_path: Path) -> None:
    transcript = _write_stream(
        tmp_path / "events.jsonl",
        [
            _assistant(
                "c1",
                "str_replace_editor",
                {"command": "create", "path": "/workspace/project/a.py"},
            ),
            _assistant(
                "c2",
                "str_replace_editor",
                {"command": "create", "path": "/workspace/project-old/a.py"},
            ),
            _assistant(
                "c3",
                "execute_bash",
                {"command": "cd /workspace/project && rm /workspace/project-old/a.py"},
            ),
        ],
    )
    changes, commands, _ = OpenHandsAdapter().read(transcript, workspace=tmp_path)
    assert {item.path for item in changes} == {"a.py", "/workspace/project-old/a.py"}
    assert "rm /workspace/project-old/a.py" in commands[0].command


def test_parent_component_is_not_a_sandbox_name(tmp_path: Path) -> None:
    path = "/workspace/../outside.py"
    transcript = _write_stream(
        tmp_path / "events.jsonl",
        [
            _assistant("c1", "str_replace_editor", {"command": "create", "path": path}),
        ],
    )
    changes, _, _ = OpenHandsAdapter().read(transcript, workspace=tmp_path)
    assert changes[0].path == path


def test_malformed_tool_calls_are_skipped_not_counted(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _write_stream(
        tmp_path / "events.jsonl",
        [
            _assistant("c1", "execute_bash", {}),  # no command key
            {
                "role": "assistant",
                "content": "text",
                "name": None,
                "tool_call_id": None,
                "tool_calls": [
                    {"id": "c2", "type": "function", "function": {"name": "", "arguments": "{}"}},
                    {"id": "c3", "type": "function", "function": {"name": "execute_bash", "arguments": "not-json"}},
                ],
            },
            _assistant("c4", "execute_bash", {"command": "echo hi"}),
        ],
    )

    changes, commands, _ = OpenHandsAdapter().read(transcript, workspace=workspace)

    assert changes == ()
    assert [item.command for item in commands] == ["echo hi"]
