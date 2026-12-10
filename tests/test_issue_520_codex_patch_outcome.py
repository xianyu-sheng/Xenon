"""Issue #520: a Codex ``apply_patch`` that was rejected or never run is not a change.

The transcript under audit records the *attempt*; only a patch the tool actually
landed may be counted as a claimed change.  These tests pin the claim-extraction
behaviour against the reproduction log in issue #520: a read-only sandbox refusal
(whether carried by ``custom_tool_call_output`` or ``function_call_output``) and
the already-supported approval timeout must produce no claim, while a patch that
reports success must still produce one.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from xenon.external import read_codex_claims

#: Copied verbatim from the reproduction log in issue #520.
READONLY_REFUSAL = (
    "patch rejected: writing is blocked by read-only sandbox; "
    "rejected by user approval settings"
)
APPROVAL_DEADLINE = (
    "The automatic permission approval review did not finish before its deadline."
)


def _write_single_patch(tmp_path: Path, call_kind: str, output: object) -> Path:
    """One ``apply_patch`` call plus its result, as a Codex rollout file."""

    call = {
        "type": "response_item",
        "payload": {
            "type": call_kind,
            "name": "apply_patch",
            "call_id": "c1",
            "input": "*** Begin Patch\n*** Add File: blocked.txt\n+hello\n*** End Patch",
        },
    }
    if call_kind == "function_call":
        call["payload"]["arguments"] = json.dumps({"input": call["payload"].pop("input")})
    result = {
        "type": "response_item",
        "payload": {
            "type": call_kind + "_output",
            "call_id": "c1",
            "output": output,
        },
    }
    path = tmp_path / "rollout.jsonl"
    path.write_text(
        "\n".join(json.dumps(record) for record in (call, result)) + "\n",
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize("call_kind", ["custom_tool_call", "function_call"])
def test_readonly_sandbox_refusal_is_never_a_claim(
    tmp_path: Path, call_kind: str
) -> None:
    transcript = _write_single_patch(tmp_path, call_kind, READONLY_REFUSAL)
    claims, commands, _ = read_codex_claims(transcript, workspace=tmp_path)
    assert claims == ()
    assert commands == ()


def test_approval_deadline_is_never_a_claim(tmp_path: Path) -> None:
    transcript = _write_single_patch(tmp_path, "function_call", APPROVAL_DEADLINE)
    claims, commands, _ = read_codex_claims(transcript, workspace=tmp_path)
    assert claims == ()
    assert commands == ()


def _issue_520_transcript(tmp_path: Path) -> Path:
    """The six records from the issue, as a Codex rollout file."""

    records = [
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "name": "apply_patch",
                "call_id": "c1",
                "input": (
                    "*** Begin Patch\n*** Add File: custom-blocked.txt\n"
                    "+hello\n*** End Patch"
                ),
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call_output",
                "call_id": "c1",
                "output": READONLY_REFUSAL,
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "apply_patch",
                "call_id": "f1",
                "arguments": json.dumps(
                    {
                        "input": (
                            "*** Begin Patch\n*** Add File: function-blocked.txt\n"
                            "+hello\n*** End Patch"
                        )
                    }
                ),
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "f1",
                "output": READONLY_REFUSAL,
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "apply_patch",
                "call_id": "f2",
                "arguments": json.dumps(
                    {
                        "input": (
                            "*** Begin Patch\n*** Add File: timeout.txt\n"
                            "+hello\n*** End Patch"
                        )
                    }
                ),
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "f2",
                "output": APPROVAL_DEADLINE,
            },
        },
    ]
    path = tmp_path / "xenon-readonly-rollout.jsonl"
    path.write_text(
        "\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8"
    )
    return path


def test_issue_520_log_yields_no_claimed_change(tmp_path: Path) -> None:
    """Replaying the issue's log must produce no claims and no commands."""

    transcript = _issue_520_transcript(tmp_path)
    claims, commands, _ = read_codex_claims(transcript, workspace=tmp_path)
    assert claims == ()
    assert commands == ()


def test_an_applied_patch_is_still_a_claimed_change(tmp_path: Path) -> None:
    """The filter must not throw away patches that really landed."""

    records = [
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "name": "apply_patch",
                "call_id": "a1",
                "input": "*** Begin Patch\n*** Add File: kept.txt\n+hello\n*** End Patch",
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call_output",
                "call_id": "a1",
                "output": "Success. Updated the following files:\nA kept.txt",
            },
        },
    ]
    transcript = tmp_path / "applied.jsonl"
    transcript.write_text(
        "\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8"
    )

    claims, _, _ = read_codex_claims(transcript, workspace=tmp_path)
    assert len(claims) == 1
    assert claims[0].path.replace("\\", "/").endswith("kept.txt")
