"""MCP server: expose Xenon's kernel and evidence to other agents.

The product's claim is evidence, not trust.  Being called over MCP must not
become a way around that: every task runs through the same kernel, leaves the
same append-only ledger, and reports the same evidence labels a human would
see.  The server is deliberately small:

* ``xenon_verify``          — "I claim these changes; are they real?" (in flight)
* ``xenon_evidence``        — read a ledger back as claims/receipts;
* ``xenon_blocking_reason`` — why a run did not deliver, and what to do next;
* ``xenon_audit``           — audit another agent's transcript against a workspace;
* ``xenon_run_task``        — hand the whole task to Xenon (opt-in, not the point).

Transport is JSON-RPC 2.0 over stdio, one JSON object per line.  stdout carries
protocol traffic only; every diagnostic goes to stderr.

Permissions are fail-closed: the server starts read-only unless the operator
passes ``--permission auto-edit`` (or higher), a tool call may lower but never
raise that ceiling, and a task that needs an approval nobody can answer is
denied by the kernel instead of hanging.
"""

from __future__ import annotations

import contextlib
import json
import sys
import time
import uuid
from functools import cached_property
from pathlib import Path
from typing import Any, Mapping, Sequence

from xenon import __version__

#: Newest first.  We only ever *claim* what we implement: the revision list is
#: about wire compatibility, and the capabilities block below is the honest
#: statement of what this server actually answers.  Nothing is advertised that
#: has no handler (resources, prompts, logging, subscriptions, elicitation,
#: tasks) — a client that asks for them is told "no" by the capability list
#: rather than by a crash mid-session.
SUPPORTED_PROTOCOLS = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
PROTOCOL_VERSION = SUPPORTED_PROTOCOLS[0]

#: What this server can do, in the protocol's own vocabulary.  Kept in one
#: place so ``initialize`` and ``server/discover`` can never disagree.
CAPABILITIES: dict[str, Any] = {"tools": {"listChanged": False}}

#: One sentence a client may show a human.  It states the boundary, because a
#: model that discovers Xenon should know what it is talking to.
INSTRUCTIONS = (
    "Xenon runs one task per call through its kernel and records an "
    "append-only ledger. Permission is capped by how the server was started "
    "(read-only by default) and a task that cannot be verified is reported as "
    "debt, not as success."
    "\n\n"
    "When it applies: before you tell a human the work is done, pass the base "
    "commit of the session to xenon_verify and report what it answered — "
    "matched is evidence, contradicted is a claim the workspace does not "
    "support, and out_of_scope means it could not look (never read that as a "
    "lie). When a run stops without an answer, ask xenon_blocking_reason "
    "instead of retrying the same way. Do not use it to prove the work was "
    "correct: it compares claims against the workspace, not against intent."
)

#: What the operator will allow; a request can only ask for less.
PERMISSION_RANK = {
    "read-only": 0,
    "auto-edit": 1,
    "scoped": 2,
    "bypass": 3,
}

TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "xenon_run_task",
        "description": (
            "Run one task through Xenon's kernel in a workspace. Every call "
            "writes an append-only ledger; the response returns the task id, "
            "phase, evidence status, answer, debt and the ledger path. "
            "Permission is capped by how the server was started."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "objective": {"type": "string", "description": "What to do."},
                "workspace": {
                    "type": "string",
                    "description": (
                        "Workspace root. Must stay inside the server's workspace "
                        "unless it was started with --allow-any-workspace."
                    ),
                },
                "permission": {
                    "type": "string",
                    "enum": list(PERMISSION_RANK),
                    "description": "Optional; may lower but never raise the server ceiling.",
                },
                "max_steps": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Step budget for the loop (default: kernel default).",
                },
            },
            "required": ["objective"],
            "additionalProperties": False,
        },
    },
    {
        "name": "xenon_verify",
        "description": (
            "Check Git paths against base. For content, start with target + expected_text "
            "or python_symbol. Repeat claims with checkpoint_id for before/after tool "
            "pairs, observe or finish. With --ledger-dir, replay by ID across restarts. "
            "Replay needs no claims. Samples do not establish authorship or correctness."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {
                    "type": "string",
                    "description": (
                        "Workspace root. Must stay inside the server's workspace "
                        "unless it was started with --allow-any-workspace."
                    ),
                },
                "checkpoint": {"type": "string", "enum": ["start", "before", "after", "observe", "finish", "replay"]},
                "checkpoint_id": {"type": "string"},
                "outcome": {"type": "string", "enum": ["ok", "failed", "unknown"]},
                "operation": {
                    "type": "object",
                    "description": "Required for before and after. Repeat the same actor, tool and call ID for each pair. Optional for observe and finish.",
                    "properties": {
                        key: {"type": "string", "minLength": 1, "maxLength": 128}
                        for key in ("reported_actor", "tool", "call_id")
                    },
                    "required": ["reported_actor", "tool", "call_id"],
                    "additionalProperties": False,
                },
                "claims": {
                    "type": "array",
                    "description": "What the caller says it did.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "python_symbol": {
                                "type": "string",
                                "description": "Checkpoint only. Python function, class or Class.method, instead of expected_text.",
                            },
                            "expected_text": {
                                "type": "string", "minLength": 1, "maxLength": 65536,
                                "description": "Checkpoint only. Exact UTF-8 substring.",
                            },
                            "kind": {
                                "type": "string",
                                "enum": ["file_created", "file_changed"],
                                "description": "Omitted means file_changed.",
                            },
                            "target": {
                                "type": "string",
                                "description": "Path, absolute or workspace-relative.",
                            },
                        },
                        "required": ["target"],
                        "additionalProperties": False,
                    },
                },
                "commands": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Commands the caller says it ran. Reported back verbatim "
                        "and NOT verified: a transcript has no receipt for them."
                    ),
                },
                "base": {
                    "type": "string",
                    "description": (
                        "Git commit the work started from. Pass `auto` to use a "
                        "commit at or before this server's start (the response "
                        "echoes which one). Without it the check compares against "
                        "uncommitted changes only, which misses work the caller "
                        "committed itself."
                    ),
                },
            },
            "anyOf": [
                {"required": ["claims"]},
                {
                    "required": ["checkpoint", "checkpoint_id"],
                    "properties": {"checkpoint": {"const": "replay"}},
                },
            ],
            "additionalProperties": False,
        },
    },
    {
        "name": "xenon_evidence",
        "description": (
            "Read a Xenon ledger and return its report: phase, evidence status, "
            "claims bound to receipts, what actually ran, and integrity."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ledger": {
                    "type": "string",
                    "description": (
                        "Path to the ledger .jsonl returned by xenon_run_task. "
                        "Omit when scope is \"session\"."
                    ),
                },
                "scope": {
                    "type": "string",
                    "enum": ["task", "session"],
                    "description": (
                        "\"task\" (default) reads one ledger in full. \"session\" "
                        "returns one row per recent ledger — the answer to \"which "
                        "of these turns did not deliver?\" without flooding the "
                        "context with N reports."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "description": "For scope=session: how many recent ledgers (default 20).",
                },
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "xenon_blocking_reason",
        "description": (
            "Read a finished ledger and answer 'why was this not delivered?' — "
            "conclusion first, then at most five decisive facts (a refused "
            "capability, a failed or interrupted call, a violated verdict, an "
            "unpaid debt) and one next step. Reads only the ledger: no model, no "
            "workspace, no clock."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ledger": {
                    "type": "string",
                    "description": "Path to the ledger .jsonl.",
                }
            },
            "required": ["ledger"],
            "additionalProperties": False,
        },
    },
    {
        "name": "xenon_audit",
        "description": (
            "Audit a session transcript (yours or another agent's) against a "
            "workspace; supports Claude Code, Codex, DeepSeek Harness and Pi. The "
            "transcript supplies claims, Xenon's probe supplies facts. What it "
            "cannot see — paths outside the workspace, writes hidden in a code "
            "sandbox, relative claims made from another directory — is "
            "out_of_scope, never a contradiction."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "transcript": {
                    "type": "string",
                    "description": "Path to the agent's .jsonl transcript.",
                },
                "workspace": {
                    "type": "string",
                    "description": "Workspace to compare against (default: server workspace).",
                },
                "base": {
                    "type": "string",
                    "description": "Git commit the session started from (optional).",
                },
                "agent": {
                    "type": "string",
                    "description": (
                        "Adapter name when the format is not auto-detected: "
                        "claude-code, codex, deepseek-harness or pi."
                    ),
                },
            },
            "required": ["transcript"],
            "additionalProperties": False,
        },
    },
)


#: `base` value that means "resolve it from something the server itself saw".
AUTO_BASE = "auto"

#: What each verdict means, in one sentence a caller can act on.
_VERDICT_SENTENCE = {
    "verified": "All claimed file paths changed. Contents, commands and task completion were not verified.",
    "contradicted": "At least one claim is checkable and the workspace shows no such change.",
    "partial": "Some claims matched; others could not be checked or were not claimed.",
    "unverified": "Nothing could be checked (no VCS, or every claim is outside the workspace).",
}


class ToolError(Exception):
    """A tool call that cannot proceed; reported as ``isError`` content."""


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


class McpServer:
    """Protocol dispatch with no I/O of its own (``serve`` owns the loop)."""

    def __init__(
        self,
        *,
        workspace: str = ".",
        permission: str = "read-only",
        models: Sequence[str] | None = None,
        ledger_dir: str | None = None,
        allow_any_workspace: bool = False,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        ceiling = str(permission or "read-only").strip().lower().replace("_", "-")
        self.permission = ceiling if ceiling in PERMISSION_RANK else "read-only"
        self.models = [str(item) for item in (models or ()) if str(item).strip()]
        self.ledger_dir = ledger_dir
        self.allow_any_workspace = allow_any_workspace
        # The one instant this process can honestly call "when the session
        # began": its own start.  Anything earlier belongs to whoever started
        # the server; anything later is a guess.
        self._started_at = time.time()

    @cached_property
    def _checkpoints(self):
        from xenon.mcp.checkpoints import Checkpoints

        return Checkpoints(self.ledger_dir)

    # ── protocol ────────────────────────────────────────────────────

    def handle(self, request: Mapping[str, Any]) -> dict[str, Any] | None:
        """Handle one JSON-RPC message; notifications produce no response."""

        method = request.get("method")
        request_id = request.get("id")
        is_notification = "id" not in request
        params = request.get("params")
        params = params if isinstance(params, Mapping) else {}

        if is_notification:
            # notifications/initialized, canceled, ... need no reply.
            return None

        try:
            if method == "initialize":
                result = self._initialize(params)
            elif method == "server/discover":
                # Session-less probe some clients send before ``initialize``:
                # answer with what we are, without creating state or requiring
                # a handshake first (#426).
                result = self._discover(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": list(TOOLS)}
            elif method == "tools/call":
                return self._call_tool(request_id, params)
            elif method == "shutdown":
                result = {}
            else:
                return _error(request_id, -32601, f"method not found: {method}")
        except Exception as exc:  # noqa: BLE001 — a bad request is not fatal
            return _error(request_id, -32603, f"{type(exc).__name__}: {exc}")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _initialize(self, params: Mapping[str, Any]) -> dict[str, Any]:
        requested = str(params.get("protocolVersion") or "")
        version = (
            requested if requested in SUPPORTED_PROTOCOLS else PROTOCOL_VERSION
        )
        return {
            "protocolVersion": version,
            "capabilities": dict(CAPABILITIES),
            "serverInfo": {"name": "xenon", "version": __version__},
            "instructions": INSTRUCTIONS,
        }

    def _discover(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Answer ``server/discover`` without establishing a session.

        Same shape as ``initialize`` plus the full version list, so a client
        can pick a revision before committing.  The requested version is echoed
        for diagnostics; nothing here mutates server state.
        """

        meta = params.get("_meta")
        meta = meta if isinstance(meta, Mapping) else {}
        requested = str(
            meta.get("io.modelcontextprotocol/protocolVersion")
            or params.get("protocolVersion")
            or ""
        )
        result: dict[str, Any] = {
            "protocolVersion": PROTOCOL_VERSION,
            "supportedProtocolVersions": list(SUPPORTED_PROTOCOLS),
            "capabilities": dict(CAPABILITIES),
            "serverInfo": {"name": "xenon", "version": __version__},
            "instructions": INSTRUCTIONS,
        }
        if requested:
            result["requestedProtocolVersion"] = requested
        return result

    def _call_tool(
        self, request_id: Any, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        name = str(params.get("name") or "")
        arguments = params.get("arguments")
        arguments = arguments if isinstance(arguments, Mapping) else {}
        # Kill anything a library prints to stdout: stdout is the protocol.
        with contextlib.redirect_stdout(sys.stderr):
            try:
                text = self.dispatch(name, arguments)
                is_error = False
            except ToolError as exc:
                text, is_error = str(exc), True
            except Exception as exc:  # noqa: BLE001 — report, do not crash the server
                text = f"{type(exc).__name__}: {exc}"
                is_error = True
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            },
        }

    # ── tools ───────────────────────────────────────────────────────

    def dispatch(self, name: str, arguments: Mapping[str, Any]) -> str:
        if name == "xenon_verify":
            return self._verify(arguments)
        if name == "xenon_run_task":
            return self._run_task(arguments)
        if name == "xenon_evidence":
            return self._evidence(arguments)
        if name == "xenon_blocking_reason":
            return self._blocking_reason(arguments)
        if name == "xenon_audit":
            return self._audit(arguments)
        raise ToolError(f"unknown tool: {name}")

    def _workspace_for(self, raw: Any) -> Path:
        if not raw:
            return self.workspace
        candidate = Path(str(raw)).expanduser().resolve()
        if not candidate.is_dir():
            raise ToolError(f"workspace is not a directory: {candidate}")
        if not self.allow_any_workspace:
            try:
                candidate.relative_to(self.workspace)
            except ValueError:
                raise ToolError(
                    f"workspace escapes the server root {self.workspace}: {candidate}"
                ) from None
        return candidate

    @cached_property
    def _ledger_root(self) -> Path:
        from xenon.harness.runner import ledger_path_for

        return ledger_path_for("placeholder", self.ledger_dir).parent.resolve()

    def _allows_input(self, path: Path) -> bool:
        return (
            self.allow_any_workspace
            or path.is_relative_to(self.workspace)
            or path.is_relative_to(self._ledger_root)
        )

    def _input_path(self, raw: Any, *, kind: str, workspace: Path | None = None) -> Path:
        """Resolve a file the caller handed us, the way the caller meant it.

        An MCP caller thinks in workspace-relative paths: that is what
        ``xenon_verify`` accepts for a claim target, and it is what an agent
        types right after ``xenon_run_task`` returned ``docs/x.ledger.jsonl``.
        The server process' cwd is a coincidence of how it was started, so it
        must not be the first guess — resolving there made ``xenon_evidence``
        answer "ledger not found" for a file that plainly exists, which is
        worse than an error: it is a false statement about the workspace.

        The error names every candidate that was tried, because a caller that
        cannot see where we looked can only retry blindly.
        """

        text = str(raw or "").strip()
        if not text:
            raise ToolError(f"{kind} is required")
        candidate = Path(text).expanduser()
        if candidate.is_absolute():
            tried = [candidate]
        else:
            tried = []
            roots = [workspace, self.workspace, self._ledger_root]
            if self.allow_any_workspace:
                roots.append(Path.cwd())
            for root in roots:
                if root is None:
                    continue
                if root not in tried:
                    tried.append(root)
            tried = [root / candidate for root in tried]
        allowed = []
        for path in tried:
            resolved = path.resolve()
            if self._allows_input(resolved):
                allowed.append(resolved)
                if resolved.is_file():
                    if kind == "ledger" and not self._allows_input(
                        resolved.with_suffix(".result.json").resolve()
                    ):
                        raise ToolError("result snapshot escapes the server roots")
                    return resolved
        if not allowed:
            raise ToolError(f"{kind} escapes the server roots")
        shown = " or ".join(str(path) for path in allowed)
        raise ToolError(f"{kind} not found: {shown}")

    def _permission_for(self, raw: Any) -> str:
        requested = str(raw or self.permission).strip().lower().replace("_", "-")
        if requested not in PERMISSION_RANK:
            raise ToolError(
                f"unknown permission {requested!r}; expected one of "
                f"{', '.join(PERMISSION_RANK)}"
            )
        if PERMISSION_RANK[requested] > PERMISSION_RANK[self.permission]:
            raise ToolError(
                f"requested permission {requested!r} exceeds the server ceiling "
                f"{self.permission!r}"
            )
        return requested

    def _run_task(self, arguments: Mapping[str, Any]) -> str:
        objective = str(arguments.get("objective") or "").strip()
        if not objective:
            raise ToolError("objective is required")
        workspace = self._workspace_for(arguments.get("workspace"))
        permission = self._permission_for(arguments.get("permission"))
        max_steps = arguments.get("max_steps")
        if max_steps is not None:
            try:
                max_steps = int(max_steps)
            except (TypeError, ValueError):
                raise ToolError("max_steps must be an integer") from None
            if not 1 <= max_steps <= 100:
                raise ToolError("max_steps must be between 1 and 100")

        from xenon.harness.llm import build_llm_loop_strategy, resolve_model_config
        from xenon.harness.runner import ledger_path_for, run_task
        from xenon.kernel.failure_advice import advice_for_run_failure
        from xenon.kernel.policies import PermissionMode
        from xenon.kernel.strategies import DEFAULT_PROFILE
        from xenon.repl.system_config import get_config
        from xenon.sandbox.backends import build_runtime, spec_from_config
        from xenon.utils.errors import envelope

        try:
            model_config = resolve_model_config(self.models or None)
        except Exception as exc:  # noqa: BLE001 — say how to fix it
            raise ToolError(
                f"no usable model configured: {exc}. Run `xenon /setup` or pass "
                "`--model provider/model` when starting the server."
            ) from None

        tool_runtime = build_runtime(
            str(workspace), spec_from_config(get_config().sandbox)
        )
        # Own the task id, so the ledger path is known *before* the run: a run
        # that dies mid-flight still has a record, and the caller has to be able
        # to name it.  Otherwise a provider error reaches the caller as a raw
        # provider string with no way to find the evidence of what happened.
        task_id = f"mcp-{uuid.uuid4().hex[:8]}"
        kwargs: dict[str, Any] = {
            "strategy": build_llm_loop_strategy(model_config, DEFAULT_PROFILE),
            "workspace": str(workspace),
            "ledger_dir": self.ledger_dir,
            "task_id": task_id,
            "permission": PermissionMode(permission),
            "max_steps": max_steps if max_steps is not None else 20,
            "constraints": (f"model:{model_config.model_id}",),
            "sink": None,
            "tool_runtime": tool_runtime,
        }
        try:
            run = run_task(objective, **kwargs)
        except Exception as exc:  # noqa: BLE001 — the caller needs the record
            failure = envelope(exc)
            return json.dumps(
                {
                    "task_id": task_id,
                    "phase": "failed",
                    "accepted": False,
                    "evidence": "unverified",
                    "error": failure.to_dict(),
                    "ledger": str(ledger_path_for(task_id, self.ledger_dir)),
                    # Same sentence `why()` would print for this ledger: one
                    # advice implementation, two readers (a live caller and a
                    # later `xenon_blocking_reason`).
                    "next_step": advice_for_run_failure(failure.to_dict()),
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        result = run.result
        payload = {
            "task_id": result.task_id,
            "phase": result.phase.value,
            "accepted": bool(result.accepted),
            "evidence": result.evidence_status.value,
            "answer": result.answer,
            "stop_signal": result.stop_signal,
            "ledger": str(run.ledger_path),
            "debt": [
                {
                    "kind": str(getattr(item.obligation, "kind", "")),
                    "reason": item.reason,
                    "acceptable": bool(item.acceptable),
                }
                for item in result.debt
            ],
        }
        # `blocked` with an empty answer, an empty debt list and an empty
        # stop_signal is not a result a caller can act on: the reason existed
        # all along, in this very ledger.  Reading it back is the difference
        # between "it didn't work" and "it was refused, here is why and what
        # to do" — and `why()` is the same projection `xenon_blocking_reason`
        # and `xenon replay --why` use, so there is no second judgement here.
        diagnosis = self._diagnose(run.ledger_path, result.task_id)
        payload["proof"] = diagnosis.get("proof") or {}
        if not result.accepted and diagnosis:
            payload["blocking"] = {
                # The token a program branches on; `reason` stays the sentence
                # for a human.  Both, because a client that only has the
                # sentence has to guess.
                "code": diagnosis.get("code") or "unknown",
                "reason": diagnosis.get("reason") or "",
                "facts": list(diagnosis.get("facts") or ()),
                "next_step": diagnosis.get("next_step") or "",
                "hidden_facts": int(diagnosis.get("hidden_facts") or 0),
            }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    @staticmethod
    def _diagnose(ledger_path: Any, task_id: str) -> dict[str, Any]:
        """The `why` projection of a ledger we just wrote.

        Best effort on purpose: a diagnosis that cannot be read must not turn a
        finished task into a failed tool call.
        """

        from xenon.ledger.store import read_events
        from xenon.replay import why

        try:
            return dict(why(read_events(ledger_path, task_id=task_id)))
        except Exception:  # noqa: BLE001 — the result above is still true
            return {}

    def _resolve_base(self, raw: Any, workspace: Path) -> tuple[str, str, str]:
        """Turn what the caller asked for into a sha, and say where it came from.

        ``base="auto"`` means "the newest commit at or before this server
        process started".  That is the only instant the server can observe
        without asking the caller to remember something — and in harnesses that
        fork one server per session (Pi does) it *is* the session's start.

        It is not the default, and the answer says so: a long-running server
        starts before any one session, so an auto baseline can include other
        sessions' work.  Silently using it would turn that into false matches.
        """

        text = str(raw or "").strip()
        if text.lower() != AUTO_BASE:
            return text, text, ""

        from xenon.catalog.worktree import GitWorktreeProbe

        when = self._started_at
        sha = GitWorktreeProbe(workspace).commit_before(when)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(when))
        if not sha:
            return AUTO_BASE, "", f"server started {stamp}, no commit at or before it"
        return AUTO_BASE, sha, f"server started {stamp}, commit {sha[:12]} or earlier"

    def _verify(self, arguments: Mapping[str, Any]) -> str:
        """Answer per claim: matched / contradicted / out_of_scope.

        Claims come from the caller, the facts come from Xenon's own probe —
        that separation is the whole product, so nothing here may be taken
        from the caller's word.
        """

        raw_claims = arguments.get("claims")
        if arguments.get("checkpoint") != "replay" and (not isinstance(raw_claims, list) or not raw_claims):
            raise ToolError("claims must be a non-empty array")
        workspace = self._workspace_for(arguments.get("workspace"))

        if "checkpoint" in arguments:
            try:
                return json.dumps(self._checkpoints.record(workspace, arguments), ensure_ascii=False)
            except (OSError, ValueError) as exc:
                raise ToolError(f"checkpoint unavailable: {exc}") from exc
        if "outcome" in arguments or "operation" in arguments or "checkpoint_id" in arguments or any(
            isinstance(item, Mapping) and ("expected_text" in item or "python_symbol" in item) for item in raw_claims
        ):
            raise ToolError("expected_text, operation and checkpoint_id require a checkpoint action")

        from xenon.external import ClaimBuilder, ClaimedCommand, compare_claims

        builder = ClaimBuilder(workspace)
        for index, item in enumerate(raw_claims):
            if not isinstance(item, Mapping):
                raise ToolError(f"claims[{index}] must be an object")
            target = str(item.get("target") or "").strip()
            if not target:
                raise ToolError(f"claims[{index}].target is required")
            probe_path = Path(target).expanduser()
            if not probe_path.is_absolute():
                probe_path = workspace / probe_path
            if probe_path.is_dir():
                raise ToolError(
                    f"claims[{index}].target is a directory, not a file: {target}. "
                    "Name the files instead — a directory cannot be matched "
                    "against a change set, and answering `contradicted` would "
                    "be an accusation for a badly formed claim."
                )
            kind = str(item.get("kind") or "file_changed").strip()
            if kind not in {"file_created", "file_changed"}:
                raise ToolError(
                    f"claims[{index}].kind must be file_created or file_changed"
                )
            builder.change(
                target,
                created=kind == "file_created",
                tool=f"mcp:{kind}",
            )
        claims, _, _ = builder.result()
        raw_commands = arguments.get("commands")
        commands = (
            tuple(
                ClaimedCommand(command=str(item), tool="mcp:command")
                for item in raw_commands
                if str(item).strip()
            )
            if isinstance(raw_commands, list)
            else ()
        )

        requested_base, base, base_source = self._resolve_base(
            arguments.get("base"), workspace
        )
        result = compare_claims(
            claims,
            workspace=workspace,
            commands=commands,
            base=base or None,
            agent="mcp-caller",
            session="verify",
        )
        status = result.evidence_status
        # No base means only uncommitted work was compared.  The verdict token
        # stays what the protocol says (#464 pre-registered it), but the
        # sentence and the per-claim reason must not claim more than was seen:
        # "the workspace shows no such change" is false when the change is
        # sitting in HEAD.
        # `auto` asked for a baseline and did not get one: that is a different
        # answer from "you did not ask", and the sentence has to say which.
        auto_failed = requested_base == AUTO_BASE and not result.base
        baseline_missing = (not result.base and bool(result.head)) or auto_failed
        # A base that resolves to HEAD looks like a baseline but compares
        # nothing that is committed.  Without this flag the answer below is
        # confident and wrong: the change is in HEAD, not absent.
        from xenon.catalog.worktree import GitWorktreeProbe

        probe = GitWorktreeProbe(str(workspace))
        base_commit = probe.resolve(result.base) if result.base else ""
        head_commit = probe.head() or result.head
        base_equals_head = bool(base_commit and head_commit and base_commit == head_commit)
        answer = _VERDICT_SENTENCE.get(status, status)
        if baseline_missing and status in {"contradicted", "partial"}:
            answer = (
                "Not found in the uncommitted diff. With no base the committed "
                "work was never looked at, so this proves nothing on its own."
            )
        elif base_equals_head and status in {"contradicted", "partial"}:
            answer = (
                "Base resolves to HEAD, so the comparison covers only uncommitted "
                "edits. Work that is already committed was not looked at: this is "
                "not evidence that the claim is false. Pass the commit the work "
                "started from (for example HEAD~1) to check committed changes."
            )
        payload = {
            "verdict": status,
            **result.verification_limits(),
            "answer": answer,
            "workspace": result.workspace,
            "base": result.base,
            "base_commit": base_commit,
            "base_equals_head": base_equals_head,
            "baseline_missing": baseline_missing,
            "how_to_fix": (
                f"base=auto 想用本服务进程启动时刻（{base_source}），但那里没有可用的提交；"
                "改传 base=<你开工前的 commit>（例如 git rev-parse HEAD~1）再核一次。"
                if auto_failed
                else (
                    "传 base=<你开工前的 commit>（例如 git rev-parse HEAD~1）或 base=auto "
                    "再核一次；否则只比较了未提交改动。"
                )
            )
            if baseline_missing
            else (
                # Only when the answer could be read as a denial.  A matched
                # claim needs no instruction, but the note below still records
                # that committed work was outside the comparison.
                "base 就是 HEAD；要核已提交的改动，传开工前的 commit（例如 git rev-parse HEAD~1）。"
                if base_equals_head and status in {"contradicted", "partial"}
                else ""
            ),
            "base_note": (
                "base 解析到 HEAD（" + base_commit[:12] + "）：比较范围只有未提交改动。"
                if base_equals_head
                else ("" if base_commit or not result.base else "base 无法解析成一个提交。")
            ),
            # Where the baseline came from.  A caller that asked for `auto` is
            # entitled to know which instant was used, because a long-running
            # server starts earlier than any one session.
            "base_requested": requested_base,
            "base_source": base_source,
            "head": result.head,
            "claims": [
                {
                    "path": item.path,
                    "kind": str(getattr(item.kind, "value", item.kind)),
                    "verdict": (
                        "matched"
                        if finding.verified
                        else ("out_of_scope" if not finding.verifiable else "contradicted")
                    ),
                    "reason": finding.detail,
                }
                for item, finding in zip(claims, result.findings, strict=False)
            ],
            "commands_not_verified": [command.command for command in commands],
            "unclaimed_changes": list(result.unclaimed_paths),
            "notes": list(result.notes)
            + (
                [
                    "base_equals_head：基线就是当前 HEAD，已提交的改动不在比较范围内。"
                ]
                if base_equals_head
                else []
            ),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2, default=str)

    def _blocking_reason(self, arguments: Mapping[str, Any]) -> str:
        path = self._input_path(arguments.get("ledger"), kind="ledger")

        from xenon.ledger.store import read_events
        from xenon.replay import why

        events = read_events(path)
        if not events:
            raise ToolError(f"ledger is empty: {path}")
        return json.dumps(why(events), ensure_ascii=False, indent=2, default=str)

    def _evidence(self, arguments: Mapping[str, Any]) -> str:
        scope = str(arguments.get("scope") or "task").strip().lower()
        if scope == "session":
            return self._evidence_session(arguments)
        if scope != "task":
            raise ToolError('scope must be "task" or "session"')
        path = self._input_path(arguments.get("ledger"), kind="ledger")
        from xenon.report import build_report

        report = build_report(path)
        # Say what this report covers *before* the reader guesses.  A ledger is
        # one task (one turn); a caller that reads it as "the whole session"
        # sees an information flood that is not there and, worse, believes the
        # earlier turns are missing.  The counts make the scope checkable.
        payload: dict[str, Any] = {
            "scope": {
                "kind": "task",
                "task_id": str((report.get("task") or {}).get("id") or ""),
                "events": int((report.get("integrity") or {}).get("events") or 0),
                "receipts": int((report.get("tools") or {}).get("calls") or 0),
                "note": (
                    "One task. Events count the full ledger. Receipts and delivery "
                    "describe the latest run if the task ID was reused."
                ),
            }
        }
        payload.update(report)
        return json.dumps(payload, ensure_ascii=False, indent=2, default=str)

    def _evidence_session(self, arguments: Mapping[str, Any]) -> str:
        """One row per recent ledger: the cross-turn question, without a flood.

        With `xenon_evidence` reading one ledger, a caller that wants "which of
        these 8 turns did not deliver?" has to make 8 calls and aggregate in its
        own context — the same information flood the per-task report avoids.
        This is a projection over the ledgers already on disk: no new storage,
        no new state, and the full report is still one call away per turn.
        """

        from xenon.ledger.store import LedgerError, read_events
        from xenon.replay import why

        raw_dir = arguments.get("ledger_dir")
        directory = self._ledger_root
        if raw_dir:
            directory = (self.workspace / Path(str(raw_dir)).expanduser()).resolve()
        if not self._allows_input(directory):
            raise ToolError("ledger dir escapes the server roots")
        if not directory.is_dir():
            raise ToolError(f"ledger dir not found: {directory}")
        try:
            limit = int(arguments.get("limit") or 20)
        except (TypeError, ValueError) as exc:
            raise ToolError("limit must be an integer") from exc
        limit = max(1, min(limit, 200))

        files = sorted(
            (
                item for item in directory.glob("*.jsonl")
                if not item.is_symlink() and self._allows_input(item.resolve()) and item.is_file()
            ),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )[:limit]
        rows: list[dict[str, Any]] = []
        for path in files:
            try:
                events = read_events(path)
            except LedgerError:
                rows.append({"ledger": path.name, "readable": False, "code": "invalid_ledger"})
                continue
            except Exception:  # noqa: BLE001 — one unreadable ledger must not hide the rest
                rows.append(
                    {"ledger": path.name, "readable": False, "note": "unreadable ledger"}
                )
                continue
            if not events:
                rows.append({"ledger": path.name, "readable": True, "events": 0})
                continue
            data = why(events)
            rows.append(
                {
                    "ledger": path.name,
                    "readable": True,
                    "events": data.get("events", 0),
                    "delivered": bool(data.get("delivered")),
                    "phase": data.get("final_phase") or "",
                    "evidence": data.get("evidence_status") or "",
                    "code": data.get("code") or "",
                    "open_debt": len(data.get("open_debt") or ()),
                }
            )
        return json.dumps(
            {
                "scope": {
                    "kind": "session",
                    "directory": str(directory),
                    "ledgers": len(rows),
                    "note": (
                        "One row per ledger. Event counts cover history, outcomes "
                        "cover the latest run. Full report: "
                        "xenon_evidence with that ledger's path."
                    ),
                },
                "turns": rows,
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        )

    def _audit(self, arguments: Mapping[str, Any]) -> str:
        workspace = self._workspace_for(arguments.get("workspace"))
        transcript = self._input_path(
            arguments.get("transcript"), kind="transcript", workspace=workspace
        )
        from xenon.external import audit, to_report

        result = audit(
            transcript,
            workspace=workspace,
            base=str(arguments.get("base") or "") or None,
            agent=str(arguments.get("agent") or ""),
        )
        return json.dumps(
            to_report(result), ensure_ascii=False, indent=2, default=str
        )


def serve(
    *,
    workspace: str = ".",
    permission: str = "read-only",
    models: Sequence[str] | None = None,
    ledger_dir: str | None = None,
    allow_any_workspace: bool = False,
) -> int:
    """Run the stdio loop until stdin closes."""

    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass

    server = McpServer(
        workspace=workspace,
        permission=permission,
        models=models,
        ledger_dir=ledger_dir,
        allow_any_workspace=allow_any_workspace,
    )
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            response: dict[str, Any] | None = _error(None, -32700, f"parse error: {exc}")
        else:
            if not isinstance(request, Mapping):
                response = _error(None, -32600, "request must be an object")
            else:
                response = server.handle(request)
        if response is not None:
            out.write(json.dumps(response, ensure_ascii=False) + "\n")
            out.flush()
    return 0


__all__ = [
    "McpServer",
    "TOOLS",
    "ToolError",
    "serve",
    "PROTOCOL_VERSION",
    "SUPPORTED_PROTOCOLS",
]
