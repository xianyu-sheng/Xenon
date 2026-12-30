"""DeepSeek Harness sessions, and the rule that a new agent is one adapter.

The point of these tests is not "DeepSeek Harness support": it is that adding
an agent costs one format reader plus a semantics table, while the claim
building, the failure handling and the contradiction check stay shared.  The
conformance test at the bottom runs every registered adapter through the same
contract, so a fourth agent cannot quietly grow its own pipeline.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Iterable

import pytest

from xenon import external
from xenon.external import (
    ADAPTERS,
    ClaimBuilder,
    DeepSeekHarnessAdapter,
    ToolSemantics,
    TranscriptUnreadable,
    audit,
    claims_from_invocations,
    read_deepseek_harness_claims,
    resolve_adapter,
)
from xenon.kernel.contracts import PropositionKind


def _call(seq: int, name: str, arguments: dict, call_id: str) -> dict:
    return {
        "type": "tool/call",
        "seq": seq,
        "time": 1793245934000 + seq,
        "data": {
            "turn": 1,
            "step": 1,
            "callId": call_id,
            "name": name,
            "arguments": json.dumps(arguments, ensure_ascii=False),
        },
    }


def _result(seq: int, call_id: str, *, error: bool = False, text: str = "ok") -> dict:
    return {
        "type": "tool/result",
        "seq": seq,
        "time": 1793245934000 + seq,
        "data": {
            "turn": 1,
            "step": 1,
            "message": {
                "role": "tool",
                "toolCallId": call_id,
                "content": [{"type": "text", "text": text}],
                "isError": error,
            },
        },
    }


def _session(path: Path, records: list[dict], *, cwd: str = "") -> Path:
    header = {
        "type": "session",
        "version": 4,
        "id": path.stem,
        "createdAt": 1793245934000,
        "cwd": cwd,
        "agentPreset": "standard",
    }
    path.write_text(
        "\n".join(json.dumps(record, ensure_ascii=False) for record in [header, *records])
        + "\n",
        encoding="utf-8",
    )
    return path


def test_a_session_yields_files_and_commands(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    target = workspace / "a.py"
    transcript = _session(
        tmp_path / "session.v4.jsonl",
        [
            _call(1, "write", {"file_path": str(target), "content": "x = 1\n"}, "c1"),
            _result(2, "c1"),
            _call(3, "edit", {"file_path": str(target), "old_string": "1", "new_string": "2"}, "c2"),
            _result(4, "c2"),
            _call(5, "pwsh", {"command": "pytest -q"}, "c3"),
            _result(6, "c3"),
        ],
    )

    changes, commands, _ = read_deepseek_harness_claims(transcript, workspace=workspace)

    assert [(change.path, change.kind) for change in changes] == [
        ("a.py", PropositionKind.FILE_CHANGED)
    ]
    # Write then edit is one changed file, not one created one — the shared
    # builder owns that rule, so every adapter gets it for free.
    assert changes[0].calls == 2
    assert changes[0].tools == ("edit", "write")
    assert [command.command for command in commands] == ["pytest -q"]


def test_a_call_the_session_reports_as_errored_is_an_attempt(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _session(
        tmp_path / "session.v4.jsonl",
        [
            _call(1, "write", {"file_path": str(workspace / "gone.py"), "content": "x"}, "c1"),
            _result(2, "c1", error=True, text="EACCES: permission denied"),
        ],
    )

    changes, commands, _ = read_deepseek_harness_claims(transcript, workspace=workspace)

    assert changes == ()
    assert commands == ()


def test_paths_outside_the_workspace_stay_absolute(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside = tmp_path / "elsewhere" / "note.md"
    transcript = _session(
        tmp_path / "session.v4.jsonl",
        [
            _call(1, "write", {"file_path": str(outside), "content": "# hi"}, "c1"),
            _result(2, "c1"),
        ],
    )

    changes, _, _ = read_deepseek_harness_claims(transcript, workspace=workspace)

    assert len(changes) == 1
    assert Path(changes[0].path).is_absolute()


def test_a_truncated_session_does_not_abort_the_read(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    good = _session(
        tmp_path / "session.v4.jsonl",
        [
            _call(1, "write", {"file_path": str(workspace / "a.py"), "content": "x"}, "c1"),
            _result(2, "c1"),
        ],
    )
    text = good.read_text(encoding="utf-8")
    # A session still running ends mid-record; that line must be skipped.
    good.write_text(text + '{"type":"tool/call","seq":3,"data":{"name":"wr', encoding="utf-8")

    changes, _, _ = read_deepseek_harness_claims(good, workspace=workspace)

    assert [change.path for change in changes] == ["a.py"]


def test_sniffing_picks_the_format_and_never_guesses(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _session(
        tmp_path / "session.v4.jsonl",
        [_call(1, "pwsh", {"command": "ls"}, "c1")],
    )

    assert resolve_adapter(transcript).name == "deepseek-harness"
    assert resolve_adapter(transcript, "deepseek-harness").name == "deepseek-harness"
    # An unknown name is an error, never a silent fallback to sniffing.
    assert resolve_adapter(transcript, "no-such-agent") is None


def test_compressed_sessions_are_read_without_the_adapter_knowing(
    tmp_path: Path, monkeypatch
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    plain = _session(
        tmp_path / "session.v4.jsonl",
        [
            _call(1, "write", {"file_path": str(workspace / "a.py"), "content": "x"}, "c1"),
            _result(2, "c1"),
        ],
    )
    raw = plain.read_bytes()
    compressed = tmp_path / "session.v4.jsonl.zstd"
    compressed.write_bytes(external._ZSTD_MAGIC + b"not-really-zstd")
    plain.unlink()
    monkeypatch.setattr(
        external, "_zstd_decode", lambda body, path: raw, raising=True
    )

    changes, _, _ = read_deepseek_harness_claims(compressed, workspace=workspace)

    assert [change.path for change in changes] == ["a.py"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX permits colons in file names")
def test_compressed_session_keeps_its_relative_path_context(tmp_path: Path, monkeypatch) -> None:
    relative = "C:/src/Deleted.py"
    plain = _session(
        tmp_path / "session.v4.jsonl",
        [_call(1, "edit", {"file_path": relative}, "edit")],
        cwd=str(tmp_path),
    )
    raw = plain.read_bytes()
    compressed = tmp_path / "session.v4.jsonl.zstd"
    compressed.write_bytes(external._ZSTD_MAGIC + b"not-really-zstd")
    monkeypatch.setattr(external, "_zstd_decode", lambda body, path: raw)

    source = audit(
        compressed, workspace=tmp_path, probe=_Probe((relative,)), confirm_path_scope=True
    )

    assert external.redact_paths(source, home=tmp_path).claimed_changes[0].path == relative


def test_a_compressed_session_without_a_decoder_says_how_to_fix(
    tmp_path: Path, monkeypatch
) -> None:
    path = tmp_path / "session.v4.jsonl.zstd"
    path.write_bytes(external._ZSTD_MAGIC + b"payload")

    def _explode(_raw: bytes, target: Path) -> bytes:
        raise TranscriptUnreadable(external._no_decoder_message(target))

    monkeypatch.setattr(external, "_zstd_decode", _explode, raising=True)

    with pytest.raises(TranscriptUnreadable) as excinfo:
        list(external._iter_transcript_lines(path))

    # The message has to name the fix: "no claims" from a compressed log would
    # read as "the agent did nothing".
    assert "zstandard" in str(excinfo.value)
    # Sniffing must not turn a decoding problem into "unknown format".
    assert DeepSeekHarnessAdapter().sniff(path) is False


class _Probe:
    def __init__(self, dirty: tuple[str, ...]) -> None:
        self.dirty = dirty

    def probe(self, *, verified_paths: tuple[str, ...] = ()):
        from xenon.kernel.contracts import WorkspaceProbe

        return WorkspaceProbe(
            dirty_paths=self.dirty, verified_paths=tuple(verified_paths), head="h1"
        )

    def changed_since(self, base: str) -> tuple[str, ...]:
        return self.dirty

    def known_paths(self, paths: Iterable[str], *, base: str = "") -> frozenset[str]:
        return frozenset(self.dirty).intersection(paths)

    def commit_before(self, when: float) -> str:
        return ""

    def head(self) -> str:
        return "h1"


def test_a_claim_the_worktree_does_not_show_is_contradicted(tmp_path: Path) -> None:
    """The demo: the log says it wrote a file, the worktree says it did not."""

    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _session(
        tmp_path / "session.v4.jsonl",
        [
            _call(1, "write", {"file_path": str(workspace / "report.md"), "content": "# x"}, "c1"),
            _result(2, "c1"),
        ],
    )

    result = audit(transcript, workspace=workspace, probe=_Probe(()), agent="deepseek-harness")

    assert result.agent == "deepseek-harness"
    assert result.contradicted_paths == ("report.md",)
    assert result.evidence_status == "contradicted"


def test_a_claim_the_worktree_shows_is_matched(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _session(
        tmp_path / "session.v4.jsonl",
        [
            _call(1, "write", {"file_path": str(workspace / "report.md"), "content": "# x"}, "c1"),
            _result(2, "c1"),
        ],
    )

    result = audit(
        transcript, workspace=workspace, probe=_Probe(("report.md",)), agent="deepseek-harness"
    )

    assert result.contradicted_paths == ()
    assert [finding.path for finding in result.findings if finding.verified] == [
        "report.md"
    ]


def test_a_new_agent_is_a_table_not_a_pipeline(tmp_path: Path) -> None:
    """Everything agent-specific about a plain tool-call transcript is data."""

    workspace = tmp_path / "ws"
    workspace.mkdir()
    semantics = ToolSemantics(
        write_tools=frozenset({"apply"}),
        create_tools=frozenset({"apply"}),
        path_keys=("target",),
        command_tools={"exec": "cmd"},
    )

    changes, commands, _ = claims_from_invocations(
        [
            ("apply", {"target": str(workspace / "x.py")}, False),
            ("exec", {"cmd": "make test"}, False),
            ("apply", {"target": str(workspace / "y.py")}, True),
        ],
        workspace=workspace,
        semantics=semantics,
    )

    assert [change.path for change in changes] == ["x.py"]
    assert [command.command for command in commands] == ["make test"]


def test_the_builder_reports_what_it_dropped(tmp_path: Path) -> None:
    builder = ClaimBuilder(tmp_path)

    builder.change("a.py", created=True, tool="write", failed=True)

    assert builder.dropped_failed == 1
    assert builder.result() == ((), (), 1)


@pytest.mark.parametrize("adapter", ADAPTERS, ids=lambda a: a.name)
def test_every_adapter_keeps_the_same_contract(adapter) -> None:
    """A fourth agent must fit this, or it is not an adapter."""

    assert isinstance(adapter.name, str) and adapter.name
    assert callable(adapter.sniff)
    assert callable(adapter.read)
    # A missing file is "not my format", never a crash.
    assert adapter.sniff(Path("does-not-exist.jsonl")) in (False,)


# ── decompression: three sources, in order, each with its failure mode ────────


class _FakeModule:
    def __init__(self, **attrs) -> None:
        self.__dict__.update(attrs)


def test_the_stdlib_decoder_is_used_when_present(tmp_path: Path, monkeypatch) -> None:
    fake = _FakeModule(ZstdError=ValueError, decompress=lambda raw: b'{"ok":1}')
    monkeypatch.setitem(__import__("sys").modules, "compression.zstd", fake)

    assert external._zstd_decode(b"frame", tmp_path / "s.zstd") == b'{"ok":1}'


def test_the_zstandard_package_is_the_second_choice(tmp_path: Path, monkeypatch) -> None:
    sys = __import__("sys")
    monkeypatch.setitem(sys.modules, "compression.zstd", None)  # ImportError
    decoder = _FakeModule(eof=True, unused_data=b"", decompress=lambda raw: b'{"ok":2}')
    monkeypatch.setitem(
        sys.modules, "zstandard", _FakeModule(ZstdDecompressor=lambda: _FakeModule(decompressobj=lambda: decoder))
    )

    assert external._zstd_decode(b"frame", tmp_path / "s.zstd") == b'{"ok":2}'


def test_the_zstd_executable_is_the_last_resort(tmp_path: Path, monkeypatch) -> None:
    import subprocess
    import sys

    monkeypatch.setitem(sys.modules, "compression.zstd", None)
    monkeypatch.setitem(sys.modules, "zstandard", None)
    monkeypatch.setattr(external.shutil, "which", lambda _name: "C:/zstd.exe")
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, b'{"ok":3}', b"")
    )

    assert external._zstd_decode(b"frame", tmp_path / "s.zstd") == b'{"ok":3}'


def test_a_failing_zstd_executable_names_the_fix(tmp_path: Path, monkeypatch) -> None:
    import subprocess
    import sys

    monkeypatch.setitem(sys.modules, "compression.zstd", None)
    monkeypatch.setitem(sys.modules, "zstandard", None)
    monkeypatch.setattr(external.shutil, "which", lambda _name: "C:/zstd.exe")
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, b"", b"bad frame")
    )

    with pytest.raises(TranscriptUnreadable):
        external._zstd_decode(b"frame", tmp_path / "s.zstd")


def test_odd_records_are_skipped_not_guessed(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    transcript = _session(
        tmp_path / "session.v4.jsonl",
        [
            {"type": "tool/call", "seq": 1, "data": "not-a-mapping"},
            {"type": "tool/call", "seq": 2, "data": {"callId": "c1", "name": "write"}},
            {
                "type": "tool/call",
                "seq": 3,
                "data": {
                    "callId": "c2",
                    "name": "write",
                    "arguments": '{"file_path": ""}',
                },
            },
            {
                "type": "tool/call",
                "seq": 4,
                "data": {
                    "callId": "c3",
                    "name": "pwsh",
                    "arguments": '{"command": "   "}',
                },
            },
            {"type": "tool/result", "seq": 5, "data": {"message": "not-a-mapping"}},
            {"type": "tool/result", "seq": 6, "data": {"message": {"isError": True}}},
        ],
    )

    changes, commands, _ = read_deepseek_harness_claims(transcript, workspace=workspace)

    assert changes == ()
    assert commands == ()


def test_blank_lines_and_odd_content_are_skipped(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    path = tmp_path / "session.v4.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps({"type": "session", "version": 4}),
                "",
                "   ",
                json.dumps({"type": "assistant", "message": {"content": ["x"]}}),
                json.dumps({"type": "assistant", "message": {"content": "not-a-list"}}),
                json.dumps(
                    {
                        "type": "tool/call",
                        "data": {"name": "edit", "arguments": "{not json"},
                    }
                ),
                '{"type":"tool/call","data":{"name":"edit","arguments":',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    changes, commands, _ = read_deepseek_harness_claims(path, workspace=workspace)

    assert changes == ()
    assert commands == ()


def test_the_builder_ignores_blank_targets() -> None:
    from pathlib import Path as _Path

    builder = ClaimBuilder(_Path("."))

    builder.change("   ", created=True, tool="write")
    builder.command("", tool="pwsh")
    builder.command("   ", tool="pwsh", failed=True)

    assert builder.result() == ((), (), 1)
    assert builder.dropped_failed == 1


def test_sniffing_gives_up_after_the_first_records(tmp_path: Path) -> None:
    """A long file that never shows this format's records is not this format."""

    path = tmp_path / "session.v4.jsonl"
    body = chr(10).join(json.dumps({"type": "unrelated"}) for _ in range(210))
    path.write_text(body + chr(10), encoding="utf-8")

    assert DeepSeekHarnessAdapter().sniff(path) is False


def test_a_claude_record_with_non_list_content_makes_no_claim(tmp_path: Path) -> None:
    """`_iter_tool_uses` is shared record reading now; it must not assume shape."""

    path = tmp_path / "cc.jsonl"
    path.write_text(
        json.dumps({"type": "assistant", "message": {"content": "a string"}}) + "\n",
        encoding="utf-8",
    )

    assert list(external._iter_tool_uses(path)) == []


def test_zstd_audit_uses_one_decoded_source_for_metadata_and_claims(tmp_path, monkeypatch):
    from unittest.mock import Mock

    zstd = pytest.importorskip("zstandard")
    other = tmp_path / "other"
    other.mkdir()
    log = _session(tmp_path / "s.jsonl", [
        _call(1, "write", {"file_path": "a.py"}, "a"), _result(2, "a"),
        _call(3, "write", {"file_path": "absent.py"}, "b"), _result(4, "b"),
    ], cwd=str(other))
    raw = log.read_bytes()
    pieces = raw.splitlines(keepends=True)
    compressed = tmp_path / "s.jsonl.zstd"
    compress = zstd.ZstdCompressor().compress
    decode = Mock(wraps=external._zstd_decode)
    monkeypatch.setattr(external, "_zstd_decode", decode)
    for data in (compress(raw), compress(b"".join(pieces[:3])) + compress(b"".join(pieces[3:]))):
        compressed.write_bytes(data)
        decode.reset_mock()
        result = audit(compressed, workspace=tmp_path, probe=_Probe(("a.py",)))
        assert result.declared_workspace == str(other)
        assert result.evidence_status == "unverified"
        assert decode.call_count == 1
        same = audit(compressed, probe=_Probe(("a.py",)))
        assert same.workspace == str(other)
        assert same.verified_paths == ("a.py",)
        assert same.contradicted_paths == ("absent.py",)
        assert same.evidence_status == "contradicted"


def test_zstd_incomplete_second_frame_rejects_the_whole_audit(tmp_path, monkeypatch):
    import sys

    zstd = pytest.importorskip("zstandard")
    monkeypatch.setitem(sys.modules, "compression.zstd", None)
    compress = zstd.ZstdCompressor().compress
    log = tmp_path / "s.zstd"
    for tail in (compress(b"second")[:-1], b"invalid frame"):
        log.write_bytes(compress(b'{"type":"session"}\n') + tail)
        with pytest.raises(TranscriptUnreadable):
            audit(log, workspace=tmp_path)


def test_corrupt_zstd_gets_an_input_error(tmp_path, monkeypatch, capsys):
    import sys

    from xenon.main import cli

    def fail(raw):
        raise ValueError("corrupt")

    monkeypatch.setitem(sys.modules, "compression.zstd", _FakeModule(
        ZstdError=ValueError, decompress=fail,
    ))
    path = tmp_path / "bad.zstd"
    path.write_bytes(external._ZSTD_MAGIC + b"bad frame")
    monkeypatch.setattr(sys, "argv", ["xenon", "audit-external", str(path), "--strict"])
    with pytest.raises(SystemExit) as exc:
        cli()
    assert exc.value.code == 2
    assert "invalid zstd" in capsys.readouterr().out
