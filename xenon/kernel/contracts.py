"""Kernel contracts: the semantic interface between the loop and its consumers.

This module intentionally contains **no behavior** and imports only the standard
library.  It must never import the legacy engine, tool handlers or the REPL.
The purity guard in ``scripts/check_kernel_purity.py`` enforces that rule.

Terminology:

* A **capability** is what the loop can ask for (read/search/edit/verify/vcs/
  shell/remote).  Concrete tool names belong to the catalog, not the kernel.
* An **effect** is a fact produced by one tool execution: a file hash, a test
  result, a commit, a workspace delta.  The ledger stores facts; the model
  produces claims.
* **V0/V1/V2** are execution verification tiers.  They are unrelated to Xenon's
  existing L0/L1/L2 trust layers (evidence/structure/semantics).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping

SCHEMA_VERSION = "kernel/v1"
DELIVERY_ROLLBACK_OBLIGATION = "delivery-rollback"


# ── capabilities and effects ───────────────────────────────────────────────


class Capability(str, Enum):
    """Closed capability set.  Adding one is a contract change, not a config."""

    READ = "read"
    SEARCH = "search"
    DISCOVER = "discover"
    EDIT = "edit"
    VERIFY = "verify"
    VCS = "vcs"
    SHELL = "shell"
    REMOTE = "remote"


class EffectKind(str, Enum):
    FS_WRITE = "fs_write"
    FS_DELETE = "fs_delete"
    TEST_RUN = "test_run"
    VCS_COMMIT = "vcs_commit"
    VCS_PUSH = "vcs_push"
    READ = "read"
    SEARCH = "search"
    NETWORK = "network"
    WORKSPACE_PROBE = "workspace_probe"
    OPAQUE = "opaque"
    TOOL_DISCOVERY = "tool_discovery"


class Risk(str, Enum):
    INFO = "info"
    WRITE = "write"
    SENSITIVE = "sensitive"


@dataclass(frozen=True, slots=True)
class FsWrite:
    """Files changed by one call.  ``changed=False`` means a real no-op."""

    paths: tuple[str, ...]
    hashes: Mapping[str, str] = field(default_factory=dict)
    changed: bool = True
    created_paths: tuple[str, ...] = ()

    @property
    def kind(self) -> EffectKind:
        return EffectKind.FS_WRITE


@dataclass(frozen=True, slots=True)
class FsDelete:
    paths: tuple[str, ...]
    changed: bool = True

    @property
    def kind(self) -> EffectKind:
        return EffectKind.FS_DELETE


@dataclass(frozen=True, slots=True)
class TestRun:
    """Structured test result.  ``tests_run == 0`` is not a passing test."""

    # Pytest otherwise tries to collect this dataclass as a test class.
    __test__ = False

    target: str
    framework: str = "pytest"
    tests_run: int = 0
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    exit_code: int = 0
    command: str = ""
    deselected: int = 0
    xfailed: int = 0
    xpassed: int = 0
    cases: tuple[tuple[str, str], ...] = ()
    case_coverage: str = "unavailable"
    revision: str = ""

    @property
    def kind(self) -> EffectKind:
        return EffectKind.TEST_RUN


@dataclass(frozen=True, slots=True)
class VcsCommit:
    sha: str
    branch: str = ""
    files: tuple[str, ...] = ()

    @property
    def kind(self) -> EffectKind:
        return EffectKind.VCS_COMMIT


@dataclass(frozen=True, slots=True)
class VcsPush:
    remote: str
    branch: str
    sha: str = ""

    @property
    def kind(self) -> EffectKind:
        return EffectKind.VCS_PUSH


@dataclass(frozen=True, slots=True)
class ReadFact:
    path: str
    content_hash: str = ""
    # Bounded content explicitly returned by a read tool.  The ledger keeps it
    # so the model can act on what it read; raw tool output is still never
    # copied into the model view.
    content: str = ""

    @property
    def kind(self) -> EffectKind:
        return EffectKind.READ


@dataclass(frozen=True, slots=True)
class SearchFact:
    """A content search that ran: what was asked and what came back.

    A search has no side effect, but it is not a no-op either: the receipt used
    to carry nothing but ``status: ok`` and the model was left to answer "how
    many matches, in which files" from its own imagination (or to reach for a
    ``shell`` that a read-only boundary vetoes).  ``count`` is what the tool
    reported finding (before paging); ``matches`` is the bounded page the
    receipt keeps; ``truncated`` says the scan or the page stopped early, so a
    partial answer can be labelled partial instead of read as zero.
    """

    query: str = ""
    path: str = ""
    matches: tuple[Mapping[str, Any], ...] = ()
    count: int = 0
    truncated: bool = False
    scanned: int = 0
    note: str = ""

    @property
    def kind(self) -> EffectKind:
        return EffectKind.SEARCH


@dataclass(frozen=True, slots=True)
class WorkspaceProbe:
    """A deterministic look at the worktree, taken by the host (not the model).

    ``dirty_paths`` is every path the VCS reports as changed; ``verified_paths``
    is what the ledger can account for.  "No stray changes" therefore becomes a
    question with an answer instead of a semantic guess.

    ``baseline_paths`` separates "dirty because this turn did it" from "dirty
    before the turn even started".  A repository that was already dirty must
    not make every turn look like it left unverified work behind: the resolver
    subtracts this set before calling a path stray.
    """

    dirty_paths: tuple[str, ...] = ()
    verified_paths: tuple[str, ...] = ()
    head: str = ""
    baseline_paths: tuple[str, ...] = ()
    #: Paths the VCS reports as new and that were not present in the baseline.
    #: A script the agent ran can create output files without leaving an
    #: FsWrite fact (the kernel never sees inside the subprocess); this is how
    #: "the script wrote the output" becomes provable.
    created_paths: tuple[str, ...] = ()
    # Content comparisons are independent of whether git status was available.
    file_states: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    vcs_available: bool = True


@dataclass(frozen=True, slots=True)
class NetworkFact:
    url: str
    status: int = 0
    # Bounded textual payload returned by an external tool (for MCP/read-only
    # remote calls).  Raw tool output is still not copied blindly; the gateway
    # only stores the explicit content field.
    content: str = ""

    @property
    def kind(self) -> EffectKind:
        return EffectKind.NETWORK


@dataclass(frozen=True, slots=True)
class Opaque:
    """A shell effect observed from the workspace, not declared by the tool."""

    command: str
    exit_code: int = 0
    workspace_delta: tuple[str, ...] = ()

    @property
    def kind(self) -> EffectKind:
        return EffectKind.OPAQUE


@dataclass(frozen=True, slots=True)
class ToolDiscovery:
    """Result of a read-only tool search (defect 6 / Capability.DISCOVER).

    Each matched tool is projected with its full parameters so the model can
    bind it correctly on the next call, but nothing was executed.  These are
    catalog facts, deterministic — not model output.  ``note`` carries the
    harness's own caveat (for example "no intent match; showing tools by
    name") so a fallback listing is never mistaken for a relevant answer.
    """

    matches: tuple[Mapping[str, Any], ...]
    count: int = 0
    truncated: bool = False
    note: str = ""

    @property
    def kind(self) -> EffectKind:
        return EffectKind.TOOL_DISCOVERY


Effect = (
    FsWrite
    | FsDelete
    | TestRun
    | VcsCommit
    | VcsPush
    | ReadFact
    | SearchFact
    | NetworkFact
    | WorkspaceProbe
    | Opaque
    | ToolDiscovery
)


# ── task and phases ────────────────────────────────────────────────────────


class TaskMode(str, Enum):
    TASK = "task"
    CHAT = "chat"
    AUTO = "auto"
    # Stop after the plan is accepted; execution waits for an external
    # approval.  This is a result mode, not a strategy shortcut.
    PLAN = "plan"


class TaskPhase(str, Enum):
    CREATED = "created"
    INTAKE = "intake"
    RUNNING = "running"
    THINKING = "thinking"
    TOOL_CALL = "tool_call"
    RECONCILING = "reconciling"
    REPAIRING = "repairing"
    REPLANNING = "replanning"
    AUDITING = "auditing"
    PLANNED = "planned"
    DELIVERING = "delivering"
    DELIVERED = "delivered"
    FINALIZED = "finalized"
    BLOCKED = "blocked"
    ABORTED = "aborted"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class Budget:
    max_tokens: int | None = None
    max_wall_seconds: float | None = None
    # Steps are a *last resort*, not the primary loop brake: the deterministic
    # loop detector is.  A complex task legitimately takes many steps, and a
    # small cap forces a partial result.  ``None`` means no limit at all.
    max_steps: int | None = None
    # The gentle brake.  A run that stops learning anything for this long is
    # stalled; a run that keeps learning new facts is never stopped by time
    # alone.  ``None`` disables it.
    max_stall_seconds: float | None = 180.0
    # Repair/replan budgets are policy caps, not token budgets.  They are
    # counted by the runtime so a strategy cannot retry forever.
    # Enough for a test→fix→test→fix→test cycle.  Two was one too few for a
    # feature task that fails a test, reads the source, fixes it, and re-runs:
    # the budget exhausted after the *second* identical failure, before the
    # fix ever landed (#461).
    max_repair_attempts: int = 4
    max_replans: int = 3
    # V2 audit rounds across repeated Finish attempts.  The first audit is
    # always allowed; a second unresolved round must block/abstain.
    max_audit_rounds: int = 1
    # Plan rounds for one turn.  An unmet task-level audit starts another
    # round with the gaps as input; after the cap the answer is still returned
    # with its gaps disclosed (#423).  The cap is the brake, not a gate.
    max_plan_rounds: int = 3
    # Total context window of the model doing the work, in tokens.  0 means
    # "unknown", in which case the view falls back to a heuristic.  Knowing
    # the real window is what makes compaction trigger at the right point:
    # an 8k model and a 200k model should not share one magic multiplier.
    context_window: int = 0


# Caps mirror the context manager: a project snapshot or retrieved memory must
# never crowd out the working set or the action protocol.
_MAX_CONTEXT_BLOCK_CHARS = 20_000
_MAX_CONTEXT_TOTAL_CHARS = 40_000


@dataclass(frozen=True, slots=True)
class WriteScope:
    """Where the user's own words let this task write.

    The turn's :class:`ExecutionPolicy` already decides tool calls, but the
    obligation derivation reads only the objective text.  Without the same
    facts a read-only turn is asked to ``file_changed`` a file it was
    explicitly told to leave alone ("读 calc.py 并说明 bug，先不要改任何文件"
    opened a ``file_changed(calc.py)`` obligation nobody could discharge, and
    the turn was downgraded to partial debt for obeying the user).
    """

    allows_write: bool = True
    #: A relative negation ("不要修改其他文件") — only these paths are writable.
    allowed_paths: tuple[str, ...] = ()
    #: A named negation ("不要修改 probe.txt") — these paths are never writable.
    protected_paths: tuple[str, ...] = ()

    @property
    def is_open(self) -> bool:
        return self.allows_write and not self.allowed_paths and not self.protected_paths

    def permits(self, path: str) -> bool:
        """Whether a write to *path* is within the scope the user granted."""

        if not self.allows_write:
            return False
        target = _scope_path(path)
        if not target:
            return True
        for raw in self.protected_paths:
            if (raw == TEST_SCOPE and is_test_target(path)) or _same_path(target, raw):
                return False
        if not self.allowed_paths:
            return True
        return any(_same_path(target, raw) for raw in self.allowed_paths)


# Reserved category in the existing serialized protected-path list.
TEST_SCOPE = "<test-files>"


def is_test_target(path: str) -> bool:
    """Conventional test layouts. Custom locations require an explicit path."""
    parts = str(path).replace("\\", "/").casefold().strip("/").split("/")
    name = parts[-1]
    stem = name.rsplit(".", 1)[0]
    return (
        any(part in {"tests", "test", "__tests__"} for part in parts)
        or name.startswith("test_") or name == "conftest.py"
        or stem.endswith(("_test", ".test", ".spec"))
    )


def _scope_path(value: str) -> str:
    return str(value).replace("\\", "/").strip().lower().lstrip("./").rstrip("/")


def _same_path(target: str, raw: str) -> bool:
    other = _scope_path(raw)
    if not other:
        return False
    return target == other or target.endswith("/" + other) or other.endswith("/" + target)


@dataclass(frozen=True, slots=True)
class TaskSpec:
    task_id: str
    objective: str
    workspace: str
    constraints: tuple[str, ...] = ()
    mode: TaskMode = TaskMode.AUTO
    deadline: float | None = None  # absolute epoch seconds; see Budget for duration
    budget: Budget = field(default_factory=Budget)
    # #201: push is an explicit user request, never a default finalize action.
    allow_push: bool = False
    # #287: deliver despite gaps the harness could not verify (evidence stays
    # PARTIAL and the gap is recorded as user-accepted).  Never overrides a
    # violated verdict.
    accept_debt: bool = False
    schema_version: str = SCHEMA_VERSION
    # The user's own words, kept separate from the strategy-facing prompt.
    # Legacy callers may omit it; projections then fall back to ``objective``.
    user_objective: str = ""
    # The front-end conversation this task belongs to (empty outside the REPL).
    # Recorded so "earlier tasks in this session" means the same conversation,
    # not every task that happens to share a ledger directory.
    session_id: str = ""
    # The lightweight intent classification that chose this turn's shape and
    # level (design doc §13.3).  Recorded at intake so a replay can answer
    # "why did this run as a task/chat at this level" from the ledger alone.
    intent: str = ""
    intent_source: str = ""
    # Explicit V2 obligations supplied by the caller/intake layer.
    obligations: tuple[Obligation, ...] = ()
    # The write permission the user's words imply.  Obligation derivation must
    # not demand a file change the same words forbade.
    write_scope: WriteScope = field(default_factory=WriteScope)
    # Session-level reference material the front-end wants the model to see:
    # project rules, retrieved memories, and similar.  It is **reference**,
    # never instruction and never evidence, and it is part of the view hash so
    # identical inputs produce an identical prompt.
    #
    # ``context_blocks`` is the *volatile* tier: retrieved memories keyed to
    # this request, and any other block whose text changes between turns.  It
    # sits in the turn message (after the objective), never in the system
    # prompt, because the provider serialises system -> tools -> messages and a
    # single changed byte here would re-bill the whole tool block.
    context_blocks: tuple[tuple[str, str], ...] = ()
    # The *stable* tier: project rules, the skill index, and anything else that
    # is byte-identical for every turn of a session until the files behind it
    # change.  It belongs in the system prompt so it is cached once per model,
    # not once per turn.
    stable_context: tuple[tuple[str, str], ...] = ()
    # MCP tools whose full schema the *session* has already shown (they ran in
    # an earlier task).  The view keeps such a tool expanded instead of
    # resetting it to an index row at every task boundary: a schema that flips
    # back and forth rewrites the tool block, and the provider caches an exact
    # prefix.  Empty for a headless task; the REPL supplies its session set.
    expanded_tools: tuple[str, ...] = ()
    # Which task delegated this one (empty for a top-level task).  Recorded in
    # TASK_STARTED so the call tree is derivable from ledgers alone — a child
    # used to be traceable only through the naming convention in its task_id.
    parent_task_id: str = ""
    # Which dispatch this task belongs to.  A label, not a scheduler: it says
    # "these ran as one batch", never in what order or with what dependencies.
    batch_id: str = ""
    # #369: how many times the loop detector may *teach* one signal before it
    # kills the run.  0 restores the old behaviour (detect -> block, no
    # corrective turn).  Teaching is a hint into the next view, never a
    # permission: evidence, approval and delivery rules are unchanged.
    #
    # 3, not 1: a measured run spent its single corrective turn, kept reading
    # the same two files, and was killed before it ever tried an edit — the
    # model was never given a second chance to act on the advice.  Three turns
    # costs nothing when the run is already stuck and is the difference between
    # "retried once" and "had a chance to change course".
    max_loop_corrections: int = 3
    # #372 B3: the turn path this task was reached from (root -> current, the
    # branch summary).  Non-empty only after a rewind/fork: a model on a side
    # branch must know where it came from.  Rendered as a ``Turn path:``
    # system-prompt line when present; linear chat never grows it.
    turn_path: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Reject a malformed task at the boundary, not three layers down.

        The legacy engines learned this the hard way: ``run(None)`` used to
        crash inside execution-policy text handling instead of saying "your
        objective is not a string".  The kernel keeps that lesson.
        """

        if not isinstance(self.parent_task_id, str):
            raise ValueError("parent_task_id must be a string")
        if not isinstance(self.batch_id, str):
            raise ValueError("batch_id must be a string")
        if not isinstance(self.max_loop_corrections, int) or self.max_loop_corrections < 0:
            raise ValueError("max_loop_corrections must be an int >= 0")
        if not all(isinstance(item, str) for item in self.turn_path):
            raise ValueError("turn_path items must be strings")
        total = 0
        for tier, blocks in (
            ("context block", self.context_blocks),
            ("stable context block", self.stable_context),
        ):
            for label, text in blocks:
                if not str(label).strip():
                    raise ValueError(f"{tier} label must not be empty")
                if not isinstance(text, str):
                    raise ValueError(f"{tier} text must be a string")
                total += len(text)
                if len(text) > _MAX_CONTEXT_BLOCK_CHARS:
                    raise ValueError(
                        f"{tier} {label!r} exceeds "
                        f"{_MAX_CONTEXT_BLOCK_CHARS} chars"
                    )
        if total > _MAX_CONTEXT_TOTAL_CHARS:
            raise ValueError(
                f"session context exceeds {_MAX_CONTEXT_TOTAL_CHARS} chars"
            )
        for name, value in (
            ("task_id", self.task_id),
            ("objective", self.objective),
            ("workspace", self.workspace),
        ):
            if not isinstance(value, str):
                raise ValueError(f"{name} 必须为非空字符串")
            if name != "workspace" and not value.strip():
                raise ValueError(f"{name} 必须为非空字符串")


# ── catalog and receipts ───────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    pack: str
    capabilities: frozenset[Capability]
    effects: frozenset[EffectKind]
    risk: Risk
    params_schema: Mapping[str, Any] = field(default_factory=dict)
    #: A real JSON Schema (``{"type":"object","properties":{...},"required":[...]}``)
    #: for native function calling.  ``params_schema`` stays as the human-
    #: readable hint rendered in prompts; this is the machine-readable one that
    #: constrains decoding.  Prose descriptions let a model invent parameter
    #: names -- ``files`` where the tool takes ``file_path`` -- because nothing
    #: ever told the decoder what was legal.
    json_schema: Mapping[str, Any] = field(default_factory=dict)
    description: str = ""
    preferences: Mapping[str, int] = field(default_factory=dict)
    #: The tool can only act on something that was named.  A call with no
    #: target is a malformed proposal, not a tool failure: binding must refuse
    #: it before anything executes (#405).
    requires_target: bool = False


@dataclass(frozen=True, slots=True)
class ToolIntent:
    capability: Capability
    params: Mapping[str, Any] = field(default_factory=dict)
    targets: tuple[str, ...] = ()
    prefer: str | None = None


#: The two payload shapes an edit intent can carry (see ``apply_patch``).
_WRITE_PAYLOAD_KEYS = ("files", "edits")


def written_paths(intent: ToolIntent) -> tuple[str, ...]:
    """Paths an edit intent overwrites, in either payload shape.

    ``files`` entries rewrite whole files; ``edits`` entries patch existing
    ones.  Both are *writes*, and both name their path differently — the two
    call sites that care (whether a plan could have authored the payload, and
    whether execution can follow it as bound) must agree on that list.
    """

    params = intent.params if isinstance(intent.params, Mapping) else {}
    paths: list[str] = []
    for item in params.get("files") or ():
        if isinstance(item, Mapping) and item.get("path"):
            paths.append(str(item["path"]))
    for item in params.get("edits") or ():
        if isinstance(item, Mapping) and item.get("file_path"):
            paths.append(str(item["file_path"]))
    return tuple(paths)


def has_written_payload(intent: ToolIntent) -> bool:
    """Whether the intent carries content to write, not just a description."""

    params = intent.params if isinstance(intent.params, Mapping) else {}
    return any(bool(params.get(key)) for key in _WRITE_PAYLOAD_KEYS)


@dataclass(frozen=True, slots=True)
class ToolCall:
    spec_name: str
    params: Mapping[str, Any] = field(default_factory=dict)
    # Set by the catalog at bind time.  Gateway-level policies use this to
    # verify that the bound tool actually advertises the requested capability.
    capability: Capability | None = None
    # Minted by the runtime before dispatch so ``tool_started`` and the receipt
    # share one id.  Empty means "let the gateway mint one" (callers that do not
    # go through the kernel loop).
    call_id: str = ""


class BindingStatus(str, Enum):
    BOUND = "bound"
    UNRESOLVED = "unresolved"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True, slots=True)
class ToolBinding:
    """Capability -> tool resolution.  Ambiguity is explicit, never silent."""

    status: BindingStatus
    call: ToolCall | None = None
    candidates: tuple[str, ...] = ()
    reason: str = ""


class ReceiptStatus(str, Enum):
    OK = "ok"
    FAILED = "failed"
    DENIED = "denied"
    TIMEOUT = "timeout"


@dataclass(frozen=True, slots=True)
class ToolReceipt:
    receipt_id: str
    call_id: str
    task_id: str
    tool: str
    status: ReceiptStatus
    exit_code: int | None = None
    step_id: str | None = None
    effects: tuple[Effect, ...] = ()
    declared_effects: tuple[EffectKind, ...] = ()
    observed_effects: tuple[EffectKind, ...] = ()
    raw_ref: str = ""
    error: str = ""
    started_at: float = 0.0
    ended_at: float = 0.0
    #: Bounded, model-facing projection of what the tool returned.  Without it
    #: a receipt says only "status: ok", so a git/shell/test result was
    #: unanswerable: the full bytes live in the result cache, but the model had
    #: no reason to fetch them.  Read effects keep their own content field;
    #: this is the generic channel for every other tool.
    observation: str = ""
    #: Validated paths rejected during preflight. Diagnostic only, never writes.
    preflight_failures: tuple[str, ...] = ()


# ── obligations, claims, verdicts ──────────────────────────────────────────


class PropositionKind(str, Enum):
    FILE_CHANGED = "file_changed"
    FILE_CREATED = "file_created"
    TEST_PASSED = "test_passed"
    COMMIT_CREATED = "commit_created"
    PUSHED = "pushed"
    NO_STRAY_CHANGES = "no_stray_changes"
    REQUIREMENT_MET = "requirement_met"
    ANSWER_DELIVERED = "answer_delivered"
    TOOL_SUCCEEDED = "tool_succeeded"


ObligationKind = PropositionKind


class ObligationSource(str, Enum):
    USER = "user"
    PLAN = "plan"
    POLICY = "policy"


class ClaimSource(str, Enum):
    LLM = "llm"
    USER = "user"


@dataclass(frozen=True, slots=True)
class Obligation:
    id: str
    kind: PropositionKind
    target: str = ""
    expect: Mapping[str, Any] = field(default_factory=dict)
    source: ObligationSource = ObligationSource.USER
    required: bool = True
    since_seq: int = 0


@dataclass(frozen=True, slots=True)
class Claim:
    id: str
    kind: PropositionKind
    target: str = ""
    expect: Mapping[str, Any] = field(default_factory=dict)
    source: ClaimSource = ClaimSource.LLM
    since_seq: int = 0


class ResolutionStatus(str, Enum):
    BOUND = "bound"
    UNRESOLVED = "unresolved"
    AMBIGUOUS = "ambiguous"
    ABSTAINED = "abstained"


@dataclass(frozen=True, slots=True)
class Resolution:
    claim_id: str
    status: ResolutionStatus
    fact_ids: tuple[str, ...] = ()
    reason: str = ""
    candidates: tuple[str, ...] = ()


class VerificationStage(str, Enum):
    """Execution verification tiers, intentionally not named L0/L1/L2."""

    V0 = "v0"
    V1 = "v1"
    V2 = "v2"


class VerdictStatus(str, Enum):
    SATISFIED = "satisfied"
    VIOLATED = "violated"
    UNVERIFIABLE = "unverifiable"


@dataclass(frozen=True, slots=True)
class Verdict:
    obligation_id: str
    stage: VerificationStage
    status: VerdictStatus
    fact_ids: tuple[str, ...] = ()
    reason: str = ""
    # True when the binding came from a *proposal* that pointed at real facts
    # rather than from a deterministic rule.  The facts exist, but "these facts
    # prove this requirement" is still a judgement — so such a verdict may
    # support delivery but must never upgrade evidence to VERIFIED.
    from_proposal: bool = False


@dataclass(frozen=True, slots=True)
class Debt:
    obligation: Obligation
    reason: str
    attempts: int = 0
    next_action: str = ""
    user_accepted: bool = False
    # Accepting a gap means "I have no evidence either way".  A gap that came
    # from *positive* evidence of failure (a violated verdict) is never
    # acceptable, or acceptance would become a way to ship broken work.
    acceptable: bool = True


@dataclass(frozen=True, slots=True)
class CoverageClaim:
    """A V2 proposal: which artifacts/tests are believed to cover an obligation."""

    obligation_id: str
    artifact_paths: tuple[str, ...] = ()
    test_targets: tuple[str, ...] = ()
    rationale: str = ""


@dataclass(frozen=True, slots=True)
class GapProposal:
    """A V2 proposal for what is still missing.  Never a pass/fail verdict."""

    obligation_id: str
    reason: str
    next_action: str = ""


@dataclass(frozen=True, slots=True)
class AuditProposal:
    """LLM output for V2.  It is a hypothesis set, not a decision."""

    coverage: tuple[CoverageClaim, ...] = ()
    gaps: tuple[GapProposal, ...] = ()
    rationale: str = ""


@dataclass(frozen=True, slots=True)
class CoverageRow:
    """One row of the deterministic V2 coverage matrix."""

    obligation_id: str
    kind: PropositionKind
    target: str
    status: ResolutionStatus
    fact_ids: tuple[str, ...] = ()
    reason: str = ""
    next_action: str = ""
    source: str = "binder"


@dataclass(frozen=True, slots=True)
class AuditReport:
    """V2 output: coverage/gaps plus optional verdicts.

    The report never closes debt by itself; the runtime/controller decides how
    unresolved and abstained rows become debt.
    """

    coverage: tuple[CoverageRow, ...] = ()
    gaps: tuple[GapProposal, ...] = ()
    verdicts: tuple[Verdict, ...] = ()
    proposal: AuditProposal | None = None


# ── plan and actions ───────────────────────────────────────────────────────


class StepKind(str, Enum):
    INSPECT = "inspect"
    EDIT = "edit"
    VERIFY = "verify"
    COMMIT = "commit"
    CLEAN = "clean"
    EXECUTE = "execute"
    THINK = "think"


@dataclass(frozen=True, slots=True)
class StepContract:
    id: int
    kind: StepKind
    intent: ToolIntent | None = None
    targets: tuple[str, ...] = ()
    expects: tuple[Obligation, ...] = ()
    depends_on: tuple[int, ...] = ()
    prefer: str | None = None

    def planned_tests(self) -> tuple[str, ...]:
        """Concrete test targets, never shell commands or custom runners."""
        intent = self.intent
        if (
            self.kind is not StepKind.VERIFY or not isinstance(intent, ToolIntent)
            or intent.capability is not Capability.VERIFY
            or intent.prefer not in (None, "", "test")
            or not set(intent.params) <= {"test_paths", "test_framework", "timeout"}
            or intent.params.get("test_framework", "auto") not in ("auto", "pytest", "unittest")
        ):
            return ()
        paths = intent.params.get("test_paths")
        if not isinstance(paths, (list, tuple)) or not all(
            isinstance(p, str) and p.strip() and not p.lstrip().startswith("-") for p in paths
        ):
            return ()
        return tuple(paths)


@dataclass(frozen=True, slots=True)
class PlanProposal:
    steps: tuple[StepContract, ...]
    analysis: str = ""


class ActionKind(str, Enum):
    THINK = "think"
    STATE_READ = "state_read"
    CALL_TOOL = "call_tool"
    SUBMIT_PLAN = "submit_plan"
    UPDATE_PLAN = "update_plan"
    REQUEST_VERIFICATION = "request_verification"
    ASK_USER = "ask_user"
    REQUEST_ESCALATION = "request_escalation"
    FINISH = "finish"
    ABORT = "abort"
    RELEASE_STEP = "release_step"


@dataclass(frozen=True, slots=True)
class Think:
    text: str

    @property
    def kind(self) -> ActionKind:
        return ActionKind.THINK


@dataclass(frozen=True, slots=True)
class StateRead:
    """The model asked for state the harness does not ship every turn.

    Not a turn of its own: the loop answers it beside the real turn instead of
    replacing it.  Keeping it a distinct action (rather than reusing ``Think``)
    is what stops the reply from being mistaken for the model's own reasoning
    and pushing the tool receipt out of view.
    """

    text: str

    @property
    def kind(self) -> ActionKind:
        return ActionKind.STATE_READ


@dataclass(frozen=True, slots=True)
class CallTool:
    intent: ToolIntent

    @property
    def kind(self) -> ActionKind:
        return ActionKind.CALL_TOOL


@dataclass(frozen=True, slots=True)
class SubmitPlan:
    plan: PlanProposal

    @property
    def kind(self) -> ActionKind:
        return ActionKind.SUBMIT_PLAN


@dataclass(frozen=True, slots=True)
class UpdatePlan:
    plan: PlanProposal

    @property
    def kind(self) -> ActionKind:
        return ActionKind.UPDATE_PLAN


@dataclass(frozen=True, slots=True)
class RequestVerification:
    claim: Claim

    @property
    def kind(self) -> ActionKind:
        return ActionKind.REQUEST_VERIFICATION


@dataclass(frozen=True, slots=True)
class AskUser:
    question: str

    @property
    def kind(self) -> ActionKind:
        return ActionKind.ASK_USER


@dataclass(frozen=True, slots=True)
class RequestEscalation:
    """Ask the human to authorize one call this turn would otherwise refuse.

    #392: the model used to have no way to say "I need to run this".  A
    read-level turn maps to a read-only policy, so a task that genuinely needs
    the network simply blocked, and the model had to invent a boundary to
    explain why (see #165).  This action is the formal request: the harness
    asks the human through the *existing* approval panel, and an approval
    becomes a one-shot ``ScopedGrant`` — recorded, revocable, consumed by
    exactly one call.

    It is a request, never a permission: the policy still decides, hard rules
    (push, destructive commands, plan mode) are refused *without* prompting,
    and a refusal blocks the task instead of asking again.
    """

    intent: ToolIntent
    reason: str

    @property
    def kind(self) -> ActionKind:
        return ActionKind.REQUEST_ESCALATION


@dataclass(frozen=True, slots=True)
class Finish:
    answer: str
    claims: tuple[Claim, ...] = ()

    @property
    def kind(self) -> ActionKind:
        return ActionKind.FINISH


@dataclass(frozen=True, slots=True)
class ReleaseStep:
    """Stop exploring the active step; close it with the evidence so far.

    This is a strategy signal, never a model action: ``parse_action`` cannot
    produce it.  The runtime still closes the step deterministically, so an
    unmet expectation becomes debt rather than a delivery.
    """

    reason: str = ""

    @property
    def kind(self) -> ActionKind:
        return ActionKind.RELEASE_STEP


@dataclass(frozen=True, slots=True)
class Abort:
    reason: str

    @property
    def kind(self) -> ActionKind:
        return ActionKind.ABORT


Action = (
    Think
    | CallTool
    | RequestEscalation
    | SubmitPlan
    | UpdatePlan
    | RequestVerification
    | AskUser
    | Finish
    | Abort
)


# ── decisions and results ──────────────────────────────────────────────────


class PolicyDecisionKind(str, Enum):
    ALLOW = "allow"
    VETO = "veto"
    REQUIRE_APPROVAL = "require_approval"


#: Why a run stopped, in tokens a program can branch on.  The reason stays a
#: sentence for humans; this is the same fact in a form that survives a
#: translation, a rewording, or a reader that is a shell script.
BLOCK_CODES = (
    "needs_user_input",
    "needs_approver",
    "permission_denied",
    "budget_exhausted",
    "plan_invalid",
    "unknown",
)


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    kind: PolicyDecisionKind
    reason: str = ""
    scope: tuple[str, ...] = ()
    ttl_seconds: float | None = None
    #: One of :data:`BLOCK_CODES`; set where the decision is made, because that
    #: is the only place that knows *why* without parsing its own prose.
    cause: str = ""


class ControlDecisionKind(str, Enum):
    ADVANCE = "advance"
    REPAIR = "repair"
    REPLAN = "replan"
    ABSTAIN = "abstain"
    BLOCK = "block"
    ABORT = "abort"
    DELIVER = "deliver"


@dataclass(frozen=True, slots=True)
class ControlDecision:
    kind: ControlDecisionKind
    reason: str = ""
    obligation_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SessionTaskRecord:
    """One earlier turn of this session, projected from its own ledger.

    A kernel task cannot see the chat transcript: the request is the fixed
    prefix plus this turn's event, and earlier turns are records, not messages.
    This is the bridge: the runtime reads the previous ledgers and the view
    carries a bounded projection (objective, delivery status, answer excerpt,
    ledger path) so a follow-up like "对上面的第一点" has a referent, and the
    model knows where the full evidence lives.
    """

    task_id: str = ""
    objective: str = ""
    status: str = ""
    answer: str = ""
    ledger: str = ""


@dataclass(frozen=True, slots=True)
class ModelView:
    task: TaskSpec
    system: str
    tools: tuple[Mapping[str, Any], ...]
    working_set: tuple[Mapping[str, Any], ...]
    debt: tuple[Debt, ...]
    budget: Budget
    input_seq: int
    hash: str
    #: Task-scoped briefing (objective, constraints, volatile context, layout,
    #: execution boundary).  It rides at the start of the turn message, not in
    #: ``system``: the provider serialises system -> tools -> messages, so task
    #: text in the system would re-bill the tool block on the first call of
    #: every new turn.  Stable for the whole task, so every call in the task
    #: reuses it from cache after the first.
    task_brief: str = ""
    # #372 D1: sha256 of system + tools only — the stable cache prefix.  Two
    # views with the same prefix share the provider's prompt-cache prefix; a
    # prefix-field edit changes this digest (and therefore the whole hash).
    prefix_digest: str = ""
    # #372 B3: the branch path this task was reached from; empty in linear
    # chat.
    turn_path: tuple[str, ...] = ()
    phase: TaskPhase = TaskPhase.RUNNING
    active_step: StepContract | None = None
    steps: tuple[StepContract, ...] = ()
    # Deterministic step-level verification for the active step.  Reflection
    # sits on top of this: it reacts to verdicts, it never produces them.
    step_verdicts: tuple[Verdict, ...] = ()
    # Task-level progress, one row per obligation: what the run still owes and
    # whether it has been proven.  `debt` alone cannot answer "am I done?" --
    # an empty debt means "nothing outstanding", not "everything satisfied".
    # A measured run passed its test, asked for state, read `debt: []`, and
    # then spent five more calls re-running the same test until the step
    # budget killed it: it could not tell that the only obligation it had was
    # already met.
    obligations_status: tuple[Mapping[str, Any], ...] = ()
    # Seqs folded into the ``elided`` digest entry to stay inside the
    # context budget.  Runtime bookkeeping: it lets the ledger record that
    # compaction happened without changing what the model is allowed to see.
    compacted: tuple[int, ...] = ()
    # The summary items actually folded (the dropped working-set entries),
    # not just their seqs.  The SummaryProvider renders these into the LLM
    # continuation narrative; absent, the fold stays purely deterministic.
    folded_items: tuple[Mapping[str, Any], ...] = ()
    # #369: harness-generated loop diagnoses shown to the model (rendered as
    # the ``Notes:`` system-prompt section).  A note is a hint, never a
    # constraint or a permission.
    notes: tuple[str, ...] = ()
    # #165: the runtime's execution boundary, stated rather than inferred.
    # It is stable for a whole task, so it travels with the prefix rather than
    # in per-turn state.
    boundary: str = ""
    # Earlier tasks of this session, one line each, newest first (doc §3.2).
    # Deliberately *not* part of the view hash: it is context from outside this
    # task's record, so the same ledger must still hash the same on replay.
    session_history: tuple[str, ...] = ()
    # The same earlier turns, structured: task id, objective, status, answer
    # excerpt and ledger path.  The prompt renders a bounded projection of this
    # (see ``build_model_view``), and ``get_state what="task"`` renders the
    # fuller record on demand.  Like ``session_history`` it is context from
    # outside this task's ledger, so it never enters the view hash.
    session_tasks: tuple[SessionTaskRecord, ...] = ()
    #: Plan steps the runtime has closed (``step_closed`` in the ledger), in
    #: ascending id order.  Separate from ``steps`` because ``StepContract`` is
    #: the plan the model wrote, not its progress: without this the model could
    #: not answer "which of these did I already do?" from the view, and
    #: ``get_state what="plan"`` used to reach for a ``status`` attribute that
    #: never existed (AttributeError on any non-empty plan).
    #:
    #: It is derived from the same ledger prefix as the rest of the view, so
    #: two views at the same watermark cannot differ here; it is therefore not
    #: in the hash payload, and adding it does not re-hash existing ledgers.
    closed_steps: tuple[int, ...] = ()
    #: The step the runtime closed most recently, and its deterministic
    #: verdicts.  Both are projections of the same ledger prefix (``step_closed``
    #: + ``step_verdict`` events), so two views at the same watermark cannot
    #: differ here; they are therefore not in the hash payload, and adding them
    #: does not re-hash existing ledgers.  They let the step reviewer reflect on
    #: a *closed* step — the "deterministic verify, then reflect" phase — not
    #: only the active one.
    last_closed_step: StepContract | None = None
    last_closed_verdicts: tuple[Verdict, ...] = ()
    schema_version: str = SCHEMA_VERSION


class EvidenceStatus(str, Enum):
    """How much of the answer the ledger can stand behind.

    This is a label, not a verdict on the run: a run that produced an answer
    with gaps is still a run that produced an answer.
    """

    VERIFIED = "verified"
    PARTIAL = "partial"
    UNVERIFIED = "unverified"
    ABSTAINED = "abstained"
    #: The model asserted something the facts refuse (a claim with no matching
    #: receipt, or content that changed after verification).  This is the only
    #: status worth raising a voice about, and it is still a label.
    CONTRADICTED = "contradicted"


@dataclass(frozen=True, slots=True)
class TaskResult:
    task_id: str
    accepted: bool
    phase: TaskPhase
    answer: str = ""
    claims: tuple[Claim, ...] = ()
    resolutions: tuple[Resolution, ...] = ()
    verdicts: tuple[Verdict, ...] = ()
    debt: tuple[Debt, ...] = ()
    finalize_sha: str | None = None
    evidence_status: EvidenceStatus = EvidenceStatus.UNVERIFIED
    #: Why this round stopped, when it did not finish normally.  The phase is
    #: too coarse for this (BLOCKED covers "waiting for approval", "step budget
    #: exhausted" and "stalled", which have different retry rights); the outer
    #: loop classifies by this signal.  "" = normal finish.
    stop_signal: str = ""
    metrics: Mapping[str, float] = field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION
