"""Transcript adapters: one per agent format Xenon can read claims from.

Each adapter turns a transcript into *claims* (never facts).  The registry and
``resolve_adapter`` live here; the shared claim/judgement machinery stays in
:mod:`xenon.external`, which re-exports this package's public names so the
historical import surface is unchanged.
"""

from __future__ import annotations

from pathlib import Path

from xenon.external import ClaimAdapter

from xenon.adapters.claude_code import ClaudeCodeAdapter, read_claude_code_claims
from xenon.adapters.codex import CodexAdapter, read_codex_claims
from xenon.adapters.deepseek_harness import (
    DeepSeekHarnessAdapter,
    read_deepseek_harness_claims,
)
from xenon.adapters.openhands import OpenHandsAdapter, read_openhands_claims
from xenon.adapters.pi import PiAdapter
from xenon.adapters.swe_agent import SweAgentAdapter, read_swe_agent_claims

__all__ = [
    "ADAPTERS",
    "resolve_adapter",
    "ClaudeCodeAdapter",
    "CodexAdapter",
    "DeepSeekHarnessAdapter",
    "OpenHandsAdapter",
    "PiAdapter",
    "SweAgentAdapter",
    "read_claude_code_claims",
    "read_codex_claims",
    "read_deepseek_harness_claims",
    "read_openhands_claims",
    "read_swe_agent_claims",
]

#: Every transcript format Xenon can read claims from, in sniffing order.
ADAPTERS: tuple[ClaimAdapter, ...] = (
    ClaudeCodeAdapter(),
    CodexAdapter(),
    DeepSeekHarnessAdapter(),
    PiAdapter(),
    OpenHandsAdapter(),
    SweAgentAdapter(),
)


def resolve_adapter(transcript: Path, agent: str = "") -> ClaimAdapter | None:
    """Pick an adapter by explicit name first, then by format.

    An explicit name that matches nothing returns ``None`` rather than falling
    back to sniffing: the caller asked for a specific parser, and quietly using
    another one would attribute claims to the wrong agent.
    """

    if agent:
        for adapter in ADAPTERS:
            if adapter.name == agent:
                return adapter
        return None
    for adapter in ADAPTERS:
        try:
            if adapter.sniff(transcript):
                return adapter
        except OSError:
            continue
    return None
