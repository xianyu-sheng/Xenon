"""Gateway adapter over the legacy seven-stage ToolExecutor.

The adapter owns the translation from a tool result to typed effects.  Legacy
handlers keep working; the kernel only sees ``ToolReceipt`` facts.  The gateway
also turns off the legacy evidence ledger: the kernel ledger is the only
durable source.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Mapping, Sequence

from xenon.engine.context import AgentContext
from xenon.engine.tool_runtime import ToolRuntime
from xenon.engine.tool_tracker import ToolExecutionTracker
from xenon.kernel.contracts import (
    Capability,
    EffectKind,
    FsWrite,
    NetworkFact,
    Opaque,
    PolicyDecisionKind,
    ReadFact,
    ReceiptStatus,
    SearchFact,
    TestRun,
    ToolCall,
    ToolDiscovery,
    ToolReceipt,
    ToolSpec,
    VcsCommit,
    VcsPush,
)
from xenon.kernel.paths import python_test_selectors
from xenon.kernel.protocols import BoundToolPolicy
from xenon.nodes.tool_executor import ToolExecuteResult, ToolExecutor

_WRITE_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "append_file",
        "batch_write",
        "batch_edit",
        "apply_patch",
        "refactor",
        "edit_with_llm",
    }
)
_READ_TOOLS = frozenset({"read", "read_file", "read_document"})
#: Tools that answer "what is in the files" without changing them.  The
#: capability is the structural signal; the names keep the legacy adapters on
#: the same path.
_SEARCH_TOOLS = frozenset({"search", "search_files"})
#: How many search hits a receipt keeps.  The tool already bounds its page;
#: this is the second, tighter bound so one broad pattern cannot fill a ledger
#: event.  ``count`` still reports the full number the tool found.
_SEARCH_MATCHES_KEPT = 50
_SEARCH_MATCH_CHARS = 300
_TEST_TOOLS = frozenset({"run_tests"})
_SHELL_TOOLS = frozenset({"bash", "command", "run_script"})
_NETWORK_TOOLS = frozenset(
    {"web_fetch", "docs_fetch", "github_fetch", "mcp_call"}
)
_COMMIT_RE = re.compile(r"\[[^\]]*?([0-9a-f]{7,40})[^\]]*\]", re.IGNORECASE)
_COMMIT_META = (";", "&&", "||", "|", "`", "$(")
#: How much of a tool's output the receipt carries for the model.  The full
#: bytes stay in the result cache under ``raw_ref``; this is the bounded view
#: the next step actually reads.
_OBSERVATION_CHARS = 4000


def _as_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item)]
    return []


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _targets(params: Mapping[str, Any]) -> list[str]:
    paths: list[str] = []
    for key in ("file_path", "path"):
        value = params.get(key)
        if isinstance(value, str) and value:
            paths.append(value)
    for key in ("files", "edits"):
        values = params.get(key)
        if not isinstance(values, list):
            continue
        for item in values:
            if not isinstance(item, Mapping):
                continue
            value = item.get("file_path") or item.get("path")
            if isinstance(value, str) and value:
                paths.append(value)
    seen: set[str] = set()
    result: list[str] = []
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        result.append(path)
    return result


def _sha256_file(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _search_matches(
    meta: Mapping[str, Any],
) -> tuple[Mapping[str, Any], ...]:
    """The hits a search receipt keeps: bounded, and never a bare string."""

    raw = meta.get("matches")
    hits: list[Mapping[str, Any]] = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, Mapping):
                hit = dict(item)
                content = hit.get("content")
                if isinstance(content, str) and len(content) > _SEARCH_MATCH_CHARS:
                    hit["content"] = content[:_SEARCH_MATCH_CHARS]
                hits.append(hit)
            elif item:
                hits.append({"file": str(item)})
            if len(hits) >= _SEARCH_MATCHES_KEPT:
                break
    if not hits:
        # ``search`` without a pattern is a directory listing.  Keep the names
        # as hits so the model sees *what* came back, not just that something
        # came back.
        for path in _as_list(meta.get("files"))[:_SEARCH_MATCHES_KEPT]:
            hits.append({"file": path})
    return tuple(hits)


def _search_note(meta: Mapping[str, Any], *, listed: bool) -> str:
    """The harness's own caveats on this result, carried into the receipt."""

    notes: list[str] = []
    if listed:
        notes.append("no pattern was given, so this is a directory listing")
    if meta.get("scan_truncated"):
        notes.append("the scan stopped early (file or time limit); results may be incomplete")
    skipped = _as_int(meta.get("skipped_large"))
    if skipped:
        notes.append(f"{skipped} file(s) above the size limit were skipped")
    if meta.get("next_cursor"):
        notes.append("more matches exist than this page returned")
    return "; ".join(notes)


def _test_target(
    params: Mapping[str, Any], meta: Mapping[str, Any]
) -> str:
    explicit = (
        meta.get("test_target")
        or meta.get("test_paths")
        or params.get("test_paths")
        or params.get("file_path")
    )
    if isinstance(explicit, (list, tuple)):
        explicit = ",".join(str(item) for item in explicit)
    if explicit:
        return str(explicit)
    command = str(meta.get("command") or params.get("command") or "")
    return ",".join(python_test_selectors(command) or ())


def _commit_sha(*texts: Any) -> str:
    for text in texts:
        if not isinstance(text, str):
            continue
        match = _COMMIT_RE.search(text)
        if match:
            return match.group(1)
    return ""


def _command_text(params: Mapping[str, Any]) -> str:
    return str(
        params.get("command")
        or params.get("git_command")
        or params.get("action")
        or ""
    ).strip()


def _commit_tokens(command: str) -> list[str]:
    if not command or any(marker in command for marker in _COMMIT_META):
        return []
    try:
        return [
            item.strip("\"'").casefold()
            for item in shlex.split(command, posix=False)
            if item.strip()
        ]
    except ValueError:
        return []


def _looks_like_commit(tokens: list[str]) -> bool:
    if not tokens:
        return False
    if tokens[:2] == ["git", "commit"] or tokens[:1] == ["commit"]:
        return True
    return "commit" in tokens and "git" in tokens


def _normalize_repo_path(value: str, workspace: Path) -> str:
    candidate = Path(value)
    if candidate.is_absolute():
        try:
            candidate = candidate.resolve(strict=False).relative_to(
                workspace.resolve()
            )
        except (OSError, ValueError):
            return candidate.as_posix()
    text = candidate.as_posix()
    while text.startswith("./"):
        text = text[2:]
    return text


class LegacyToolGateway:
    """Translate ``ToolExecutor`` results into kernel receipts."""

    def __init__(
        self,
        executor: ToolExecutor | None = None,
        *,
        specs: Sequence[ToolSpec] = (),
        workspace: str | Path | None = None,
        context: AgentContext | None = None,
        tracker: ToolExecutionTracker | None = None,
        policy: BoundToolPolicy | None = None,
        runtime: Any = None,
        catalog: Any = None,
    ) -> None:
        self._local_writes = executor is None and runtime is None
        self._executor = executor or ToolExecutor()
        self._specs = {spec.name: spec for spec in specs}
        self._workspace = Path(workspace).resolve() if workspace else None
        self._context = context or AgentContext()
        self._tracker = tracker or ToolExecutionTracker()
        self._policy = policy
        self._runtime = runtime
        #: Tool catalog backing read-only discovery (defect 6).  Optional: a
        #: gateway without it cannot serve find_tools, but everything else runs.
        self._catalog = catalog
        if self._runtime is not None:
            # An injected runtime (e.g. an eval sandbox / container) wins over
            # the host default: the kernel still decides *what* runs, the
            # injected runtime decides *where* it runs.
            if hasattr(self._executor, "set_runtime"):
                self._executor.set_runtime(self._runtime)
        elif self._workspace is not None and hasattr(
            self._executor, "set_runtime"
        ):
            self._executor.set_runtime(
                ToolRuntime(workspace_root=self._workspace)
            )

    def preflight(self, action: Any) -> str:
        """Why the tool itself would refuse this exact call, or ``""``.

        The permission policy answers "may this turn do it"; this answers
        "would the tool boundary run it even if the human said yes?".  The two
        are different, and asking a human to approve a call the tool always
        blocks makes the approval a lie: a measured run approved
        ``python -c ...`` for one shell call, the receipt came back "blocked by
        the host security filter", and the human's yes bought nothing.

        Accepts either an unbound action (``CallTool``: the shape an escalation
        carries — no spec has been bound yet) or a bound ``ToolCall``.  The
        rule is structural, not a name list: a ``shell``-capable call whose
        params carry a command is checked by the tool's own grammar.  Any
        remote tool must be available in the task catalog or live registry.
        """

        intent = getattr(action, "intent", action)
        capability = getattr(intent, "capability", None)
        if capability == Capability.REMOTE:
            name = str(intent.params.get("tool_name") or "").strip()
            spec = self._specs.get(name)
            if spec and spec.pack != "mcp" and Capability.REMOTE in spec.capabilities:
                return ""
            # A generic mcp_call adapter is not evidence that a particular
            # server:tool exists. Unknown/lazy registries can still discover.
            registry = self._context.get("_mcp_registry")
            available = getattr(registry, "tool_map", None)
            pending = getattr(registry, "has_pending_servers", None)
            missing = (
                isinstance(available, Mapping)
                and name not in available
                and not (callable(pending) and pending())
            )
            if not name or missing or (
                self._catalog is not None
                and hasattr(action, "intent")
                and self._catalog.bind(intent).call is None
            ):
                return "MCP tool unavailable. Use find_tools and choose an exact advertised name; do not invent server:tool names."
            return ""
        if str(getattr(capability, "value", capability) or "") != "shell":
            return ""
        params = dict(getattr(intent, "params", None) or {})
        # ``run_script`` carries ``code``, not a shell command; its boundary is
        # the script language, not this host's shell grammar.
        command = str(params.get("command") or params.get("cmd") or "")
        if not command:
            return ""
        from xenon.nodes.tool_node import shell_command_refusal

        return shell_command_refusal(command)

    def matching_write(self, call: ToolCall, target: str) -> tuple[str, str] | None:
        """Confirm a plain local replacement, never a patch, batch or remote write."""
        root = self._workspace
        if (
            root is None
            or not self._local_writes
            or call.spec_name != "apply_patch"
            or set(call.params) != {"files"}
        ):
            return None
        files = call.params["files"]
        if not isinstance(files, list) or len(files) != 1:
            return None
        item = files[0]
        if not isinstance(item, dict) or set(item) != {"path", "content"}:
            return None
        content = item["content"]
        if item["path"] != target or not isinstance(content, str):
            return None
        relative = Path(target)
        if relative.anchor or not relative.parts or ".." in relative.parts:
            return None
        if self._policy is not None:
            decision = self._policy.check_bound(self._specs.get(call.spec_name), call)
            if decision.kind is not PolicyDecisionKind.ALLOW:
                return None
        path = root
        try:
            for part in relative.parts:
                path /= part
                if path.is_symlink():
                    return None
            data = content.encode("utf-8")
            if not path.is_file() or path.stat().st_size != len(data):
                return None
            digest = hashlib.sha256(data).hexdigest()
            if _sha256_file(path) == digest:
                return str(path), digest
        except (OSError, ValueError):
            return None
        return None

    def execute(self, call: ToolCall, services: Any) -> ToolReceipt:
        started = time.time()
        if self._workspace is None:
            raw_workspace = str(getattr(services, "workspace", "") or "")
            if raw_workspace:
                candidate = Path(raw_workspace).resolve()
                if candidate.is_dir():
                    self._workspace = candidate
                    if hasattr(self._executor, "set_runtime"):
                        self._executor.set_runtime(
                            ToolRuntime(workspace_root=candidate)
                        )
        workspace = self._workspace or Path(
            getattr(services, "workspace", "") or "."
        ).resolve()
        spec = self._specs.get(call.spec_name)
        kernel_ruled = False
        if self._policy is not None:
            decision = self._policy.check_bound(spec, call)
            if decision.kind is not PolicyDecisionKind.ALLOW:
                return self._denied_receipt(
                    call,
                    services,
                    spec,
                    reason=decision.reason or "permission denied",
                    started=started,
                )
            # The kernel's policy has just ruled on this exact call.  Tell the
            # executor so its own boundary check does not rule a second time:
            # two decisions about one call, from different information, is how
            # an allowed in-workspace edit came back to the human while a
            # vetoed out-of-workspace edit could be waved through the panel.
            kernel_ruled = True
        commit_denied = self._precommit_denial(call, services, workspace)
        if commit_denied:
            return self._denied_receipt(
                call,
                services,
                spec,
                reason=commit_denied,
                started=started,
            )

        # Tool discovery is a deterministic catalog query: it never touches
        # the filesystem or executor, so answer it directly.
        if call.spec_name == "find_tools":
            return self._discovery_receipt(call, services, started)

        from xenon.catalog import github_public, public_read

        if call.spec_name in {github_public.NAME, public_read.NAME, public_read.WEATHER}:
            url = call.params.get("url")
            if (
                not kernel_ruled
                or call.capability is not Capability.REMOTE
                or spec is None
                or not isinstance(url, str)
                or spec.params_schema.get("url") != url
            ):
                return self._denied_receipt(call, services, spec, reason="unbound public read", started=started)
            result = (
                github_public.fetch(url) if call.spec_name == github_public.NAME
                else public_read.fetch(url, name=call.spec_name)
            )
            return self._receipt(call, result, services, started=started, ended=time.time(), workspace=workspace, before={})

        execution_call = self._execution_call(call)
        revision = ""
        if execution_call.spec_name == "run_tests":
            from xenon.catalog.worktree import GitWorktreeProbe

            probe = GitWorktreeProbe(workspace, timeout=3).probe()
            if probe and probe.head:
                revision = probe.head + ("-dirty" if probe.dirty_paths else "")
        before: dict[str, bool] = {}
        if call.spec_name in _WRITE_TOOLS:
            for path in _targets(call.params):
                candidate = Path(path)
                if not candidate.is_absolute():
                    candidate = workspace / candidate
                exists = candidate.exists()
                before[path] = exists
                before[str(candidate.resolve())] = exists
        try:
            self._mark_kernel_ruling(kernel_ruled)
            result = self._executor.execute(
                execution_call.spec_name,
                dict(execution_call.params),
                self._context,
                self._tracker,
            )
        except Exception as exc:  # noqa: BLE001 — a receipt must still exist
            result = ToolExecuteResult(
                tool_name=call.spec_name,
                success=False,
                observation="",
                error=str(exc),
            )
        finally:
            self._mark_kernel_ruling(False)
        return self._receipt(
            call,
            result,
            services,
            started=started,
            ended=time.time(),
            workspace=workspace,
            before=before,
            revision=revision,
        )

    def _mark_kernel_ruling(self, ruled: bool) -> None:
        """Flag the context while an already-adjudicated call runs.

        The executor's own boundary check predates the kernel and cannot know a
        policy already allowed this call.  The flag is scoped to the call and
        cleared in ``finally`` so a crash cannot leave it set for the next one.
        """

        setter = getattr(self._context, "set", None)
        if not callable(setter):
            return
        setter("_kernel_adjudicated", bool(ruled))

    @staticmethod
    def _execution_call(call: ToolCall) -> ToolCall:
        """Translate a per-tool MCP spec back to the one MCP executor entry."""

        if call.capability is Capability.REMOTE and call.spec_name != "mcp_call":
            params = dict(call.params)
            params["tool_name"] = call.spec_name
            return ToolCall(
                spec_name="mcp_call",
                params=params,
                capability=Capability.REMOTE,
                call_id=call.call_id,
            )
        return call

    def _precommit_denial(
        self, call: ToolCall, services: Any, workspace: Path
    ) -> str:
        command = _command_text(call.params)
        tokens = _commit_tokens(command)
        if not _looks_like_commit(tokens):
            if any(marker in command for marker in _COMMIT_META):
                lowered = command.casefold()
                if "commit" in lowered and "git" in lowered:
                    return "unsafe commit command"
            return ""
        if any(
            token
            in {
                "-c",
                "--git-dir",
                "--work-tree",
                "--no-verify",
            }
            for token in tokens
        ):
            return "commit uses an alternate repository or worktree"
        for key in ("repo_path", "cwd"):
            raw = call.params.get(key)
            if not raw:
                continue
            candidate = Path(str(raw))
            if not candidate.is_absolute():
                candidate = workspace / candidate
            try:
                if candidate.resolve(strict=False) != workspace.resolve():
                    return "commit uses an alternate repository or worktree"
            except OSError:
                return "commit uses an alternate repository or worktree"
        verified = getattr(services, "verified_paths", None)
        if verified is None:
            return ""
        staged = self._staged_paths(workspace)
        if staged is None:
            return "cannot inspect staged paths; refusing commit"
        if not staged:
            return "staged diff is empty; refusing commit"
        allowed = {
            _normalize_repo_path(path, workspace) for path in verified
        }
        staged_set = {
            _normalize_repo_path(path, workspace) for path in staged
        }
        unverified = sorted(staged_set - allowed)
        if unverified:
            return "commit contains unverified staged paths: " + ", ".join(
                unverified[:10]
            )
        return ""

    @staticmethod
    def _staged_paths(workspace: Path) -> tuple[str, ...] | None:
        try:
            process = subprocess.run(
                ["git", "diff", "--cached", "--name-only", "-z"],
                cwd=workspace,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if process.returncode != 0:
            return None
        payload = process.stdout.decode("utf-8", errors="replace")
        return tuple(item for item in payload.split("\0") if item)

    def _denied_receipt(
        self,
        call: ToolCall,
        services: Any,
        spec: ToolSpec | None,
        *,
        reason: str,
        started: float,
    ) -> ToolReceipt:
        digest = hashlib.sha256(
            json.dumps(
                [call.spec_name, sorted(call.params.items(), key=str)],
                sort_keys=True,
                default=str,
            ).encode("utf-8")
        ).hexdigest()[:12]
        receipt_id = f"denied-{digest}"
        declared = (
            tuple(sorted(spec.effects, key=lambda item: item.value))
            if spec is not None
            else ()
        )
        return ToolReceipt(
            receipt_id=receipt_id,
            call_id=call.call_id or f"{call.spec_name}-{receipt_id}",
            task_id=str(getattr(services, "task_id", "") or ""),
            step_id=getattr(services, "current_step_id", None),
            tool=call.spec_name,
            status=ReceiptStatus.DENIED,
            effects=(),
            declared_effects=declared,
            observed_effects=(),
            error=reason,
            started_at=started,
            ended_at=time.time(),
        )

    def _discovery_receipt(
        self,
        call: ToolCall,
        services: Any,
        started: float,
    ) -> ToolReceipt:
        """A read-only catalog query as one OK receipt carrying the matches."""

        params = call.params
        query = str(params.get("query") or "")
        capability = str(params.get("capability") or "")
        try:
            limit = int(params.get("limit") or 5)
        except (TypeError, ValueError):
            limit = 5

        matches: Sequence[Mapping[str, Any]] = ()
        truncated = False
        fallback = False
        if self._catalog is not None:
            try:
                matches, truncated, fallback = self._catalog.discover(
                    query, capability=capability, limit=limit
                )
            except Exception:  # noqa: BLE001 — discovery must still receipt
                matches, truncated, fallback = (), False, False

        note = ""
        if fallback:
            note = (
                "No tool matched the query; showing tools ordered by name. "
                "Try different keywords, or drop the capability filter."
            )
        elif not matches:
            # An unknown filter and a filter that legitimately matches nothing
            # both return zero matches; say which one it was, or the model can
            # only conclude "there is no such tool".
            unknown_filter = (
                bool(capability)
                and self._catalog is not None
                and not self._catalog.knows_capability(str(capability))
            )
            note = (
                f"Unknown capability filter {capability!r}; it is not one of "
                "the catalog's capabilities. Drop the filter or use a real one."
                if unknown_filter
                else "No tool matched the query; try different keywords."
            )
        effect = ToolDiscovery(
            matches=tuple(matches),
            count=len(matches),
            truncated=bool(truncated),
            note=note,
        )
        receipt_id = f"find-{uuid.uuid4().hex[:12]}"
        return ToolReceipt(
            receipt_id=receipt_id,
            call_id=call.call_id or f"find_tools-{receipt_id}",
            task_id=str(getattr(services, "task_id", "") or ""),
            step_id=getattr(services, "current_step_id", None),
            tool="find_tools",
            status=ReceiptStatus.OK,
            effects=(effect,),
            declared_effects=(EffectKind.TOOL_DISCOVERY,),
            observed_effects=(EffectKind.TOOL_DISCOVERY,),
            started_at=started,
            ended_at=time.time(),
        )

    def _receipt(
        self,
        call: ToolCall,
        result: ToolExecuteResult,
        services: Any,
        *,
        started: float,
        ended: float,
        workspace: Path,
        before: Mapping[str, bool],
        revision: str = "",
    ) -> ToolReceipt:
        meta = self._metadata(result)
        meta["revision"] = revision
        exit_code = _as_int(meta.get("exit_code"))
        if exit_code is None:
            exit_code = _as_int(meta.get("returncode"))
        effects = tuple(
            self._effects(
                call,
                result,
                meta,
                workspace=workspace,
                before=before,
                exit_code=exit_code,
            )
        )
        spec = self._specs.get(call.spec_name)
        declared = (
            tuple(sorted(spec.effects, key=lambda item: item.value))
            if spec is not None
            else tuple(effect.kind for effect in effects)
        )
        observed = tuple(effect.kind for effect in effects)
        receipt_id = result.result_id or f"receipt-{uuid.uuid4().hex[:12]}"
        status = (
            ReceiptStatus.TIMEOUT
            if result.timed_out
            else (
                ReceiptStatus.OK if result.success else ReceiptStatus.FAILED
            )
        )
        # ``model_observation`` is the bounded, model-facing projection the
        # executor already builds (command header + output summary + the
        # result_id hint).  The kernel path used to drop it on the floor, so
        # every git/shell/test receipt reached the next step as a bare
        # "status: ok" and the model had to say it could not see the output.
        observation = (
            result.model_observation
            or result.observation
            or ""
        ).strip()
        if len(observation) > _OBSERVATION_CHARS:
            observation = (
                observation[:_OBSERVATION_CHARS]
                + "\n…（模型视图已截断，完整结果见 result_id）"
            )
        return ToolReceipt(
            receipt_id=receipt_id,
            call_id=call.call_id or f"{call.spec_name}-{receipt_id}",
            task_id=str(getattr(services, "task_id", "") or ""),
            step_id=getattr(services, "current_step_id", None),
            tool=call.spec_name,
            status=status,
            exit_code=exit_code,
            effects=effects,
            declared_effects=declared,
            observed_effects=observed,
            raw_ref=result.result_id,
            error=result.error or "",
            started_at=started,
            ended_at=ended,
            observation=observation,
            preflight_failures=tuple(
                _normalize_repo_path(path, workspace)
                for path in (result.raw or {}).get("preflight_failures", ())
                if isinstance(path, str) and path
            ) if status is ReceiptStatus.FAILED and call.spec_name in {
                "apply_patch", "batch_edit", "batch_write"
            } else (),
        )

    @staticmethod
    def _metadata(result: ToolExecuteResult) -> dict[str, Any]:
        raw = result.raw if isinstance(result.raw, dict) else {}
        structured = (
            result.structured.metadata
            if result.structured is not None
            else {}
        )
        meta: dict[str, Any] = dict(raw)
        meta.update(structured)
        return meta

    def _effects(
        self,
        call: ToolCall,
        result: ToolExecuteResult,
        meta: Mapping[str, Any],
        *,
        workspace: Path,
        before: Mapping[str, bool],
        exit_code: int | None,
    ) -> list[Any]:
        params = call.params
        effects: list[Any] = []
        changed_paths = _as_list(meta.get("changed_paths"))
        write_tool = call.spec_name in _WRITE_TOOLS
        # A failed request names intended targets, not observed writes.
        # Keep explicitly reported changes even on partial failure.
        paths = tuple(changed_paths)
        if not paths and write_tool and result.success:
            paths = tuple(_targets(params))
        if paths:
            changed = bool(meta.get("changed", True))

            def _absent(path: str) -> bool:
                if path in before:
                    return before[path] is False
                candidate = Path(path)
                if not candidate.is_absolute():
                    candidate = workspace / candidate
                return before.get(str(candidate.resolve())) is False

            created = [
                path
                for path in _as_list(meta.get("created_paths"))
                if _absent(path)
            ]
            if result.success and changed and write_tool and not created:
                created = [path for path in paths if _absent(path)]
            hashes = {}
            for path in paths:
                candidate = Path(path)
                if not candidate.is_absolute():
                    candidate = workspace / candidate
                digest = _sha256_file(candidate)
                if digest:
                    hashes[path] = digest
            effects.append(
                FsWrite(
                    paths=paths,
                    hashes=hashes,
                    changed=changed,
                    created_paths=tuple(created),
                )
            )

        command = str(meta.get("command") or params.get("command") or "")
        tests_run = _as_int(meta.get("tests_run"))
        if tests_run is not None or call.spec_name in _TEST_TOOLS:
            target = _test_target(params, meta)
            effects.append(
                TestRun(
                    target=target,
                    framework=str(
                        meta.get("framework")
                        or params.get("test_framework")
                        or "pytest"
                    ),
                    tests_run=int(tests_run or 0),
                    passed=int(_as_int(meta.get("tests_passed")) or 0),
                    failed=int(_as_int(meta.get("tests_failed")) or 0),
                    errors=int(_as_int(meta.get("tests_errors")) or 0),
                    skipped=int(_as_int(meta.get("tests_skipped")) or 0),
                    deselected=int(_as_int(meta.get("tests_deselected")) or 0),
                    xfailed=int(_as_int(meta.get("tests_xfailed")) or 0),
                    xpassed=int(_as_int(meta.get("tests_xpassed")) or 0),
                    revision=meta.get("revision", ""),
                    cases=tuple(meta.get("pytest_cases", ())),
                    case_coverage=meta.get("case_coverage", "unavailable"),
                    exit_code=exit_code if exit_code is not None else 0,
                    command=command,
                )
            )

        committed_paths = _as_list(meta.get("committed_paths"))
        commit_like = bool(
            committed_paths or "commit" in command.lower()
        )
        if result.success and commit_like:
            sha = _commit_sha(
                meta.get("commit"),
                meta.get("sha"),
                meta.get("stdout"),
                meta.get("content"),
                meta.get("output"),
            )
            if sha or committed_paths:
                effects.append(
                    VcsCommit(
                        sha=sha,
                        files=tuple(committed_paths),
                    )
                )

        if result.success and "git push" in command.lower():
            effects.append(
                VcsPush(
                    remote=str(meta.get("remote") or "origin"),
                    branch=str(meta.get("branch") or ""),
                    sha=_commit_sha(meta.get("stdout"), meta.get("content")),
                )
            )

        if call.spec_name in _READ_TOOLS and result.success:
            path = str(
                meta.get("file_path")
                or meta.get("path")
                or params.get("file_path")
                or params.get("path")
                or ""
            )
            if path:
                content = (
                    result.raw.get("content")
                    if isinstance(result.raw, dict)
                    else None
                )
                digest = (
                    hashlib.sha256(content.encode("utf-8")).hexdigest()
                    if isinstance(content, str)
                    else ""
                )
                effects.append(
                    ReadFact(
                        path=path,
                        content_hash=digest,
                        content=content if isinstance(content, str) else "",
                    )
                )

        if call.capability is Capability.REMOTE or call.spec_name in _NETWORK_TOOLS:
            url = str(
                meta.get("url")
                or meta.get("source")
                or params.get("url")
                or ""
            )
            if call.spec_name == "mcp_call" or call.capability is Capability.REMOTE:
                tool_name = str(
                    params.get("tool_name")
                    or params.get("tool")
                    or call.spec_name
                    or ""
                ).strip()
                if not url or not url.startswith(
                    ("http://", "https://", "mcp://")
                ):
                    # MCP metadata often calls the tool name "source"; keep a
                    # stable remote URI instead of treating it as a web URL.
                    url = f"mcp://{tool_name or url or 'call'}"
            if url:
                content = meta.get("content")
                if not isinstance(content, str):
                    content = ""
                effects.append(
                    NetworkFact(
                        url=url,
                        status=int(
                            _as_int(meta.get("status_code"))
                            or (200 if result.success else 0)
                        ),
                        content=content[:8000],
                    )
                )

        searched = (
            call.capability is Capability.SEARCH
            or call.spec_name in _SEARCH_TOOLS
        )
        if searched and result.success:
            matches = _search_matches(meta)
            listed = _as_list(meta.get("files"))
            reported = _as_int(meta.get("match_count"))
            if reported is None:
                reported = _as_int(meta.get("count"))
            effects.append(
                SearchFact(
                    query=str(
                        meta.get("pattern")
                        or params.get("pattern")
                        or params.get("search_pattern")
                        or ""
                    ),
                    path=str(
                        meta.get("path")
                        or params.get("path")
                        or params.get("file_path")
                        or ""
                    ),
                    matches=matches,
                    count=(
                        reported
                        if reported is not None
                        else (len(listed) or len(matches))
                    ),
                    truncated=bool(
                        meta.get("scan_truncated")
                        or meta.get("truncated")
                        or meta.get("next_cursor")
                    ),
                    scanned=int(_as_int(meta.get("files_scanned")) or 0),
                    note=_search_note(meta, listed=bool(listed)),
                )
            )

        if call.spec_name in _SHELL_TOOLS and command:
            effects.append(
                Opaque(
                    command=command,
                    exit_code=exit_code if exit_code is not None else 0,
                    workspace_delta=tuple(changed_paths),
                )
            )
        return effects
