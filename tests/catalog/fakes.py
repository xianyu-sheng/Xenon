"""Minimal runtime services and scripted responses for gateway adapter tests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from xenon.nodes.tool_executor import ToolExecuteResult


class FakeExecutor:
    def __init__(self, raw: dict[str, Any], *, error: str | None = None) -> None:
        self.calls = 0
        self.raw = raw
        self.error = error

    def execute(
        self,
        tool: str,
        params: dict[str, Any],
        context: Any,
        tracker: Any,
    ) -> ToolExecuteResult:
        self.calls += 1
        if self.error:
            raise RuntimeError(self.error)
        return ToolExecuteResult(
            tool_name=tool,
            success=bool(self.raw.get("success", True)),
            observation="ok",
            raw=self.raw,
        )


@dataclass
class Services:
    workspace: str
    task_id: str = "t1"
    current_step_id: str | None = None
    verified_paths: tuple[str, ...] | None = None
