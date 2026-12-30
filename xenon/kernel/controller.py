"""Deterministic verification controller (#199).

V0 reconciles one receipt, V1 closes a step, V2 audits a claim.  The model never
decides whether a claim is true: it proposes claims, and this module binds them
to receipt facts or returns unresolved/ambiguous/abstained.

A claim with no fact is not a failure of the tool; it is an unproven claim.  It
opens debt and blocks delivery until a fact exists or the user accepts the gap.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Iterable, Sequence

from xenon.kernel.contracts import (
    Capability,
    Claim,
    ClaimSource,
    ControlDecision,
    ControlDecisionKind,
    Debt,
    FsDelete,
    FsWrite,
    Obligation,
    Opaque,
    PropositionKind,
    ReceiptStatus,
    Resolution,
    ResolutionStatus,
    StepContract,
    TestRun,
    VcsCommit,
    VcsPush,
    Verdict,
    VerdictStatus,
    VerificationStage,
    WorkspaceProbe,
)
from xenon.kernel.paths import path_key, python_test_selectors
from xenon.ledger.events import (
    EventKind,
    effect_from_payload,
    effect_to_payload,
    fact_id,
    receipt_from_payload,
)
from xenon.ledger.projections import latest_run_events


@dataclass(frozen=True, slots=True)
class Fact:
    fact_id: str
    effect: Any
    seq: int
    receipt_id: str
    workspace: str = ""
    receipt_status: ReceiptStatus = ReceiptStatus.OK


def index_facts(ledger: Any, up_to_seq: int | None = None) -> tuple[Fact, ...]:
    """Limit facts to the run active at the requested historical cutoff."""
    events = tuple(ledger.read(up_to_seq=up_to_seq))
    return facts_from_events(latest_run_events(events))


def facts_from_events(events: Iterable[Any]) -> tuple[Fact, ...]:
    """Flatten a run already scoped by the caller, preserving ledger order."""

    workspace = ""
    facts: list[Fact] = []
    for event in events:
        payload = event.payload or {}
        if event.kind is EventKind.TASK_STARTED:
            workspace = str(payload.get("workspace") or "")
        if (
            event.kind is EventKind.WORKSPACE_PROBED
            and payload.get("type") == "workspace_probe"
        ):
            facts.append(
                Fact(
                    fact_id=f"fact-{event.seq}-workspace",
                    effect=effect_from_payload(payload),
                    seq=event.seq,
                    receipt_id="workspace_probe",
                    workspace=workspace,
                )
            )
        if event.kind is not EventKind.TOOL_RECEIPT:
            continue
        receipt_payload = payload.get("receipt")
        if not isinstance(receipt_payload, dict):
            continue
        receipt = receipt_from_payload(receipt_payload)
        stored_ids = list(payload.get("fact_ids") or ())
        for index, effect in enumerate(receipt.effects):
            # A failed rerun is counterevidence, never proof of a write or pass.
            if receipt.status is not ReceiptStatus.OK and not (
                isinstance(effect, TestRun)
                or (isinstance(effect, Opaque) and effect.workspace_delta)
            ):
                continue
            identifier = (
                stored_ids[index]
                if index < len(stored_ids)
                else fact_id(effect_to_payload(effect))
            )
            facts.append(
                Fact(
                    fact_id=identifier,
                    effect=effect,
                    seq=event.seq,
                    receipt_id=receipt.receipt_id,
                    receipt_status=receipt.status,
                    workspace=workspace,
                )
            )
    return tuple(facts)


def _path_match(paths: Iterable[str], target: str, workspace: str = "") -> bool:
    if not target:
        return bool(tuple(paths))
    wanted = path_key(target, workspace)
    return any(path_key(path, workspace) == wanted for path in paths)


def _test_target_match(actual: str, target: str) -> bool:
    return (
        actual == target
        or actual.startswith(target + "::")
        or target.startswith(actual + "::")
    )


def _case_in_test_scope(node: str, target: str, workspace: str) -> bool:
    if node == target or node.startswith(target + "::"):
        return True
    if not target or "::" in target or target.endswith(".py") or "::" not in node:
        return False
    root = PurePosixPath(path_key(target, workspace))
    path = PurePosixPath(path_key(node.partition("::")[0], workspace))
    return ".." not in root.parts and ".." not in path.parts and path.is_relative_to(root)


def _limited_test_run(
    run: TestRun, target: str, *, whole_suite: bool = False, minimum: int = 1,
) -> bool:
    """A subset can contradict a broader pass but cannot establish one."""
    try:
        tokens = shlex.split(run.command)
    except ValueError:
        return True
    # Skip the interpreter's module selector, not pytest's marker filter.
    pytest_command = False
    if len(tokens) >= 3 and tokens[1] == "-m" and tokens[2] in ("pytest", "unittest"):
        interpreter = tokens[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
        pytest_command = tokens[2] == "pytest" and bool(
            re.fullmatch(r"python(?:[0-9]+(?:\.[0-9]+)?)?(?:\.exe)?", interpreter)
        )
        tokens = tokens[3:]
    elif tokens and tokens[0].replace("\\", "/").rsplit("/", 1)[-1] in ("pytest", "py.test", "pytest.exe"):
        pytest_command = True
        tokens = tokens[1:]
    if whole_suite:
        # Empty target alone is insufficient: a command may name a directory
        # or a selector not recovered by the gateway.
        return bool(run.target) or not run.command or any(
            t not in {"-q", "-qq", "-v", "-vv", "--quiet", "--verbose", "-s",
                      "--disable-warnings", "--no-header", "--no-summary", "-x"}
            and not t.startswith(("--tb=", "--color=", "--maxfail="))
            for t in tokens
        )
    if any(
        token.startswith(("-k", "-m")) or token.partition("=")[0] in {
            "--lf", "--last-failed", "--deselect", "--ignore", "--ignore-glob",
            "--stepwise", "--sw", "--failed", "--select", "--only",
        }
        for token in tokens
    ):
        return True
    scopes = _test_scopes(run)
    if not scopes:
        return True
    if not target or (not run.target and target == run.framework):
        return False
    if target in scopes:
        return False
    # A complete file run can prove an individual recorded node. Never infer
    # a class, an unparameterized group or a per-node count from file totals.
    path, _, node = target.partition("::")
    if (
        not node or minimum != 1 or run.framework != "pytest" or not pytest_command
        or not path.endswith(".py") or scopes != (path,) or run.target != path
        or run.case_coverage != "complete" or len(run.cases) != run.tests_run
        or run.tests_run != run.passed or tokens.count(path) != 1
        or any(t not in {path, "-q", "-qq", "--quiet", "-v", "-vv", "--verbose", "-s", "-x"}
               for t in tokens)
    ):
        return True
    passed_nodes = {name for name, status in run.cases
                    if status == "passed" and name.startswith(path + "::")}
    return len(passed_nodes) != run.tests_run or target not in passed_nodes


def _test_scopes(run: TestRun) -> tuple[str, ...]:
    # Do not split a serialized target on commas: pytest parameter IDs may
    # contain them. Older gateways also retained only the first selector.
    selectors = python_test_selectors(run.command, run.target)
    if selectors is None:
        return ()
    return selectors or ("",)


def _test_matches(effect: TestRun, target: str) -> bool:
    if not target:
        return True
    if not effect.target and target == effect.framework:
        return True
    scopes = _test_scopes(effect)
    # An ambiguous failed attempt may invalidate prior evidence, but cannot
    # prove a target just because a legacy receipt named it.
    if not scopes:
        return True
    return any(_test_target_match(item, target) for item in scopes) or any(
        _test_target_match(node, target) for node, _ in effect.cases
    )


def _match_key(fact: Fact, claim: Claim) -> str:
    """The concrete entity a fact matched, used to reject cross-target guesses."""

    effect = fact.effect
    if isinstance(effect, (FsWrite, WorkspaceProbe)):
        # File matches are already exact within the recorded workspace.
        return path_key(claim.target)
    if isinstance(effect, TestRun):
        if path_key(effect.target) == path_key(claim.target):
            return path_key(effect.target)
        if effect.command:
            return path_key(effect.command)
        return path_key(effect.target)
    if isinstance(effect, VcsCommit):
        return effect.sha
    if isinstance(effect, VcsPush):
        return f"{effect.remote}:{effect.branch}"
    return fact.fact_id


def _probe_work_matches(
    facts: Sequence[Fact], claim: Claim, *, created: bool
) -> tuple[Fact, ...]:
    """Workspace probes as write evidence, scoped to this turn.

    A script the agent ran can create or change files without leaving an
    FsWrite fact — the kernel never sees inside the subprocess.  The probe
    does see the result, and ``baseline_paths`` keeps pre-existing dirt out.
    Without this, "write a script, run it, the script writes the output"
    could never be proven: a measured run produced the file and still
    delivered "failed" because only an apply_patch receipt counted as a
    created-file fact.
    """

    matches: list[Fact] = []
    for fact in facts:
        effect = fact.effect
        if not isinstance(effect, WorkspaceProbe):
            continue
        paths = effect.created_paths if created else effect.dirty_paths
        baseline = {path_key(item, fact.workspace) for item in effect.baseline_paths}
        attributable = [
            path for path in paths if path_key(path, fact.workspace) not in baseline
        ]
        if _path_match(attributable, claim.target, fact.workspace):
            matches.append(fact)
    return tuple(matches)


def _unique_facts(matches: Sequence[Fact]) -> tuple[Fact, ...]:
    seen: set[str] = set()
    result: list[Fact] = []
    for fact in matches:
        if fact.fact_id in seen:
            continue
        seen.add(fact.fact_id)
        result.append(fact)
    return tuple(result)


def obligation_claim(obligation: Obligation) -> Claim:
    return Claim(
        id=obligation.id,
        kind=obligation.kind,
        target=obligation.target,
        expect=dict(obligation.expect),
        source=ClaimSource.USER,
        since_seq=obligation.since_seq,
    )


class ClaimResolver:
    """Bind a claim to facts; zero/multi matches are explicit, never guessed."""

    def resolve(
        self,
        claim: Claim,
        ledger: Any,
        up_to_seq: int | None = None,
    ) -> Resolution:
        return self.resolve_facts(claim, index_facts(ledger, up_to_seq=up_to_seq))

    def resolve_facts(self, claim: Claim, facts: Sequence[Fact]) -> Resolution:
        """Apply the same time window to standalone and batched checks."""
        if claim.since_seq and claim.kind is not PropositionKind.NO_STRAY_CHANGES:
            facts = tuple(item for item in facts if item.seq > claim.since_seq)
        # ``no_stray_changes`` is a *state* predicate: what matters is the
        # newest observation of the worktree, not only observations made after
        # the obligation was declared (the probe usually predates the plan).
        return self._resolve(claim, facts)

    def _resolve(self, claim: Claim, facts: Sequence[Fact]) -> Resolution:
        kind = claim.kind
        if kind is PropositionKind.FILE_CHANGED:
            # A historical write cannot override a later observation of a
            # reverted file. Old ledgers without snapshots keep path evidence.
            required = claim.expect.get("python_assignment")
            for fact in reversed(facts):
                effect = fact.effect
                if isinstance(effect, FsDelete) and _path_match(effect.paths, claim.target, fact.workspace):
                    return self._latest(claim, [], "target deleted after the last observation")
                if isinstance(effect, FsWrite) and _path_match(effect.paths, claim.target, fact.workspace):
                    break
                if not isinstance(effect, WorkspaceProbe):
                    continue
                state = next((
                    value for path, value in effect.file_states.items()
                    if claim.target and _path_match((path,), claim.target, fact.workspace)
                ), None)
                if state is None:
                    break
                if state.get("changed") is not True:
                    return self._latest(claim, [], "no confirmed net file change from the task baseline")
                if required and state.get("assignment") != required:
                    return self._latest(claim, [], "requested Python assignment change not established")
                return self._latest(claim, [fact], "")
            if required:
                return self._latest(claim, [], "missing final assignment observation")
            matches = _unique_facts(
                [
                    fact
                    for fact in facts
                    if isinstance(fact.effect, FsWrite)
                    and fact.effect.changed
                    and _path_match(fact.effect.paths, claim.target, fact.workspace)
                ]
                + list(_probe_work_matches(facts, claim, created=False))
            )
            return self._latest(claim, matches, "no changed file fact")

        if kind is PropositionKind.FILE_CREATED:
            matches = _unique_facts(
                [
                    fact
                    for fact in facts
                    if isinstance(fact.effect, FsWrite)
                    and _path_match(fact.effect.created_paths, claim.target, fact.workspace)
                ]
                + list(_probe_work_matches(facts, claim, created=True))
            )
            return self._latest(claim, matches, "no created file fact")

        if kind is PropositionKind.TEST_PASSED:
            minimum = max(1, int(claim.expect.get("min_passed") or 1))
            whole_suite = bool(claim.expect.get("whole_suite"))
            # Select attempts before checking success. Filtering first resurrects
            # an older pass after a failed, timed out or empty rerun.
            latest: dict[tuple[str, tuple[str, ...]], Fact] = {}
            # A workspace change expires passes, but cannot prove a failed
            # target was repaired. Only a matching retry can do that.
            pending: set[tuple[str, tuple[str, ...]]] = set()
            missing = "no passing test fact for target"
            for fact in facts:
                run = fact.effect
                # A pass describes the workspace tested at that sequence.
                # Without dependency evidence a later edit requires a rerun.
                if (
                    isinstance(run, (FsWrite, FsDelete)) and run.changed and run.paths
                ) or (isinstance(run, Opaque) and run.workspace_delta):
                    if latest:
                        missing = "workspace changed after the last test; rerun the target"
                        latest.clear()
                    continue
                if not isinstance(run, TestRun) or not _test_matches(run, claim.target):
                    continue
                incomplete = run.skipped or run.deselected or run.xfailed or run.xpassed
                limited = _limited_test_run(
                    run, claim.target, whole_suite=whole_suite, minimum=minimum,
                )
                passed = (
                    fact.receipt_status is ReceiptStatus.OK and run.tests_run > 0
                    and run.passed > 0 and not (run.failed or run.errors or run.exit_code)
                    and not incomplete
                )
                selectors = _test_scopes(run)
                if claim.target and len(selectors) > 1:
                    # Totals across selectors cannot prove a per-scope minimum.
                    observed = [(node, outcome) for node, outcome in run.cases
                                if _case_in_test_scope(node, claim.target, fact.workspace)]
                    limited |= (run.case_coverage != "complete" or len(observed) < minimum
                                or len({node for node, _ in observed}) != len(observed)
                                or any(outcome != "passed" for _, outcome in observed))
                scope = (run.framework, selectors)
                if not claim.target and not whole_suite:
                    # A directory selector may have no structured file target.
                    if not selectors or (
                        selectors == ("",) and _limited_test_run(run, "", whole_suite=True)
                    ):
                        scope = (run.framework, (run.command,))
                    if not passed:
                        pending.add(scope)
                    elif not limited:
                        pending.discard(scope)
                if incomplete or limited:
                    # A new full run of the same file supersedes earlier node
                    # evidence even when totals agree but the node disappeared.
                    file, _, node = claim.target.partition("::")
                    if not passed or (
                        node and selectors == (file,) and not _limited_test_run(run, file)
                    ):
                        latest.clear()
                    if not latest:
                        missing = (
                            "test selection incomplete: skipped, deselected or expected outcomes"
                            if incomplete else "limited test selection does not establish the full target"
                        )
                    continue
                missing = "no passing test fact for target"
                if claim.target:
                    latest.clear()
                if passed:
                    latest[scope] = fact
                else:
                    latest.pop(scope, None)
            if pending:
                return self._latest(claim, [], "unresolved test attempt; rerun the affected target")
            matches = [
                fact for fact in latest.values()
                if (not claim.expect.get("explicit_target") or fact.effect.target)
                and fact.effect.passed >= minimum
            ]
            return self._latest(claim, matches, missing)

        if kind is PropositionKind.COMMIT_CREATED:
            matches = _unique_facts(
                [
                    fact
                    for fact in facts
                    if isinstance(fact.effect, VcsCommit)
                    and fact.effect.sha
                    and (
                        not claim.target
                        or fact.effect.sha.startswith(claim.target)
                    )
                ]
            )
            return self._latest(claim, matches, "no commit fact")

        if kind is PropositionKind.PUSHED:
            matches = _unique_facts(
                [
                    fact
                    for fact in facts
                    if isinstance(fact.effect, VcsPush)
                    and (
                        not claim.target
                        or claim.target in {fact.effect.remote, fact.effect.branch}
                    )
                ]
            )
            return self._latest(claim, matches, "no push fact")

        if kind is PropositionKind.NO_STRAY_CHANGES:
            return self._resolve_workspace_clean(claim, facts)

        if kind is PropositionKind.TOOL_SUCCEEDED:
            return Resolution(
                claim_id=claim.id,
                status=ResolutionStatus.ABSTAINED,
                reason="receipt status is not indexed as a claim fact",
            )

        if kind in {
            PropositionKind.REQUIREMENT_MET,
            PropositionKind.ANSWER_DELIVERED,
        }:
            return Resolution(
                claim_id=claim.id,
                status=ResolutionStatus.ABSTAINED,
                reason="semantic claim needs a coverage binder or user acceptance",
            )

        return Resolution(
            claim_id=claim.id,
            status=ResolutionStatus.ABSTAINED,
            reason=f"unsupported claim kind: {kind.value}",
        )

    def _resolve_workspace_clean(
        self, claim: Claim, facts: Sequence[Fact]
    ) -> Resolution:
        """Bind "no stray changes" to the host's worktree probe.

        The probe is taken by the host (the kernel never shells out) and
        recorded as a receipt effect, so this stays a ledger fact: the same
        ledger always answers the same way.  No probe in the ledger means the
        honest answer is still "cannot tell".
        """

        probes = [
            fact for fact in facts if isinstance(fact.effect, WorkspaceProbe)
        ]
        if not probes or not probes[-1].effect.vcs_available:
            return Resolution(
                claim_id=claim.id,
                status=ResolutionStatus.ABSTAINED,
                reason="no workspace probe in the ledger yet",
            )
        probe = probes[-1].effect
        root = probes[-1].workspace
        verified = {path_key(item, root) for item in probe.verified_paths}
        # Dirt that predates the turn and has not moved since is not this
        # turn's debt; only paths this turn left unverified are stray.
        baseline = {path_key(item, root) for item in probe.baseline_paths}
        # A file that did not exist when the turn began was produced by this
        # turn's work, even when a subprocess wrote it instead of a receipted
        # write.  A measured data-cleaning task created its output from a
        # script and was told the worktree held an "unverified path" — the
        # only path was the deliverable.  Modification of a pre-existing file
        # still needs a receipt; creation does not.
        created = {path_key(item, root) for item in probe.created_paths}
        covered = verified | baseline | created
        stray = [path for path in probe.dirty_paths if path_key(path, root) not in covered]
        if stray:
            return Resolution(
                claim_id=claim.id,
                status=ResolutionStatus.UNRESOLVED,
                reason=(
                    "worktree contains unverified paths: "
                    + ", ".join(sorted(stray))
                ),
                fact_ids=(probes[-1].fact_id,),
            )
        return Resolution(
            claim_id=claim.id,
            status=ResolutionStatus.BOUND,
            fact_ids=(probes[-1].fact_id,),
        )

    @staticmethod
    def _latest(
        claim: Claim, matches: Sequence[Fact], missing: str
    ) -> Resolution:
        if not matches:
            return Resolution(
                claim_id=claim.id,
                status=ResolutionStatus.UNRESOLVED,
                reason=missing,
            )
        if len(matches) == 1:
            return Resolution(
                claim_id=claim.id,
                status=ResolutionStatus.BOUND,
                fact_ids=(matches[0].fact_id,),
            )
        if not claim.target:
            return Resolution(
                claim_id=claim.id,
                status=ResolutionStatus.AMBIGUOUS,
                reason="multiple facts and no target",
                candidates=tuple(item.fact_id for item in matches),
            )
        wanted = path_key(claim.target)
        exact = [
            item for item in matches if _match_key(item, claim) == wanted
        ]
        keys = {_match_key(item, claim) for item in matches}
        if not exact and len(keys) > 1:
            return Resolution(
                claim_id=claim.id,
                status=ResolutionStatus.AMBIGUOUS,
                reason="multiple distinct entities match the target",
                candidates=tuple(item.fact_id for item in matches),
            )
        pool = exact or list(matches)
        latest = max(pool, key=lambda item: item.seq)
        return Resolution(
            claim_id=claim.id,
            status=ResolutionStatus.BOUND,
            fact_ids=(latest.fact_id,),
        )


def implied_obligations(
    step: StepContract, *, since_seq: int | None = None
) -> tuple[Obligation, ...]:
    """What a step's own action promises, when the plan did not say (#419).

    Only ``edit`` is derived here.  It is the one action whose promise is
    unambiguous — "this step changes a file" — and the one that real plans
    never declared, which is why V1 never ran.  Reads are free (a read step
    that produced no new fact is a repeat, not a lie), verify steps are judged
    by the finish claim, and shell/remote steps by their receipt.

    Names of tools and parameters stay out of the kernel (K003): the decision
    is made from the capability alone.
    """

    intent = getattr(step, "intent", None)
    if intent is None:
        return ()
    if getattr(intent, "capability", None) is not Capability.EDIT:
        return ()
    targets = tuple(getattr(intent, "targets", ()) or ())
    return (
        Obligation(
            id=f"step-{step.id}-file-changed",
            kind=PropositionKind.FILE_CHANGED,
            target=targets[0] if targets else "",
            since_seq=int(since_seq or 0),
        ),
    )


class VerificationController:
    """The single verification authority for V0/V1/V2."""

    def __init__(self, resolver: ClaimResolver | None = None) -> None:
        self._resolver = resolver or ClaimResolver()

    def reconcile(
        self, step: StepContract | None, receipt: Any
    ) -> Verdict:
        obligation_id = (
            step.expects[0].id
            if step is not None and step.expects
            else receipt.receipt_id
        )
        if receipt.status is not ReceiptStatus.OK:
            return Verdict(
                obligation_id=obligation_id,
                stage=VerificationStage.V0,
                status=VerdictStatus.VIOLATED,
                reason=f"receipt status: {receipt.status.value}",
            )
        unexpected = set(receipt.observed_effects) - set(
            receipt.declared_effects
        )
        if unexpected:
            return Verdict(
                obligation_id=obligation_id,
                stage=VerificationStage.V0,
                status=VerdictStatus.UNVERIFIABLE,
                reason=(
                    "observed effects not declared by the tool: "
                    + ", ".join(sorted(item.value for item in unexpected))
                ),
            )
        for effect in receipt.effects:
            if isinstance(effect, TestRun):
                if effect.exit_code != 0:
                    return Verdict(
                        obligation_id=obligation_id,
                        stage=VerificationStage.V0,
                        status=VerdictStatus.VIOLATED,
                        reason=f"test exit code {effect.exit_code}",
                    )
                if effect.tests_run == 0:
                    return Verdict(
                        obligation_id=obligation_id,
                        stage=VerificationStage.V0,
                        status=VerdictStatus.UNVERIFIABLE,
                        reason="test command ran zero tests",
                    )
            if isinstance(effect, VcsCommit) and not effect.sha:
                return Verdict(
                    obligation_id=obligation_id,
                    stage=VerificationStage.V0,
                    status=VerdictStatus.VIOLATED,
                    reason="commit has no sha",
                )
        return Verdict(
            obligation_id=obligation_id,
            stage=VerificationStage.V0,
            status=VerdictStatus.SATISFIED,
            fact_ids=(),
        )

    def close_step(
        self, step: StepContract, ledger: Any, *, since_seq: int | None = None
    ) -> tuple[Verdict, ...]:
        """V1: did this step produce what its own action implies?

        ``step.expects`` is the explicit form, but a model-authored plan almost
        never fills it (a real 6-receipt task declared ``expects: []`` on every
        step), which left V1 as code that never ran.  So when the plan is
        silent, the *action the step was executed with* supplies the
        expectation: an edit that writes nothing is a step that did not happen.

        This is a matching check, not a judgement about correctness: it asks
        "is there a fact for what you just did", never "was it the right thing".
        """

        obligations = step.expects or implied_obligations(step, since_seq=since_seq)
        return self.obligation_verdicts(obligations, ledger)

    def obligation_verdicts(
        self, obligations: Sequence[Obligation], ledger: Any
    ) -> tuple[Verdict, ...]:
        claims = tuple(map(obligation_claim, obligations))
        return self._verdicts_for(
            claims, self.resolve_many(claims, ledger), VerificationStage.V1
        )

    def resolve(self, claim: Claim, ledger: Any) -> Resolution:
        """Resolve one claim; callers use this to report resolutions honestly."""

        return self._resolver.resolve(claim, ledger)

    def resolve_many(
        self, claims: Sequence[Claim], ledger: Any
    ) -> tuple[Resolution, ...]:
        """Share an index within one batch only. Custom resolvers own their reads."""
        if not claims:
            return ()
        if type(self._resolver) is not ClaimResolver:
            return tuple(self.resolve(claim, ledger) for claim in claims)
        facts = index_facts(ledger)
        return tuple(self._resolver.resolve_facts(claim, facts) for claim in claims)

    def _verdicts_for(
        self,
        claims: Sequence[Claim],
        resolutions: Sequence[Resolution],
        stage: VerificationStage,
    ) -> tuple[Verdict, ...]:
        return tuple(
            self._resolution_verdict(claim.id, resolution, stage)
            for claim, resolution in zip(claims, resolutions, strict=True)
        )

    def audit_many(
        self, claims: Sequence[Claim], ledger: Any
    ) -> tuple[tuple[Verdict, ...], tuple[Resolution, ...]]:
        """Emit final verdicts and their supporting resolutions from the same pass."""
        resolutions = self.resolve_many(claims, ledger)
        return self._verdicts_for(
            claims, resolutions, VerificationStage.V2
        ), resolutions

    def audit(self, claim: Claim | None, ledger: Any, debt: Sequence[Debt]) -> Verdict:
        if claim is None:
            # No claim means nothing was asserted, so there is nothing to
            # confirm.  This used to return SATISFIED, which made a task that
            # could not express a single verifiable obligation report itself as
            # verified: an unknown objective ("exec"), a prose-only ask, or an
            # intake that derived zero obligations.  Satisfaction with no
            # proposition is not evidence — an empty set trivially satisfies
            # "all are satisfied".
            return Verdict(
                obligation_id="task",
                stage=VerificationStage.V2,
                status=VerdictStatus.UNVERIFIABLE,
                reason="open debt" if debt else "no verifiable claim",
            )
        resolution = self.resolve(claim, ledger)
        return self._resolution_verdict(
            claim.id, resolution, VerificationStage.V2
        )

    def decide(
        self, verdicts: Sequence[Verdict], debt: Sequence[Debt]
    ) -> ControlDecision:
        violated = [
            item for item in verdicts if item.status is VerdictStatus.VIOLATED
        ]
        if violated:
            return ControlDecision(
                kind=ControlDecisionKind.BLOCK,
                reason="; ".join(item.reason or item.obligation_id for item in violated),
                obligation_ids=tuple(item.obligation_id for item in violated),
            )
        # A gap the operator accepted stops blocking delivery, but it never
        # stops being a gap: the evidence status stays PARTIAL.
        accepted = {
            item.obligation.id
            for item in debt
            if item.acceptable and item.user_accepted
        }
        unverifiable = [
            item
            for item in verdicts
            if item.status is VerdictStatus.UNVERIFIABLE
            and item.obligation_id not in accepted
        ]
        if unverifiable:
            return ControlDecision(
                kind=ControlDecisionKind.ABSTAIN,
                reason="; ".join(
                    item.reason or item.obligation_id for item in unverifiable
                ),
                obligation_ids=tuple(
                    item.obligation_id for item in unverifiable
                ),
            )
        if debt:
            blocking = [
                item
                for item in debt
                if not (item.acceptable and item.user_accepted)
            ]
            if blocking:
                return ControlDecision(
                    kind=ControlDecisionKind.BLOCK,
                    reason="open debt",
                    obligation_ids=tuple(
                        item.obligation.id for item in blocking
                    ),
                )
            # Every remaining gap is one the operator explicitly accepted and
            # that carries no evidence of failure.  Delivering is allowed; the
            # evidence status stays PARTIAL because nothing was verified.
            return ControlDecision(
                kind=ControlDecisionKind.DELIVER,
                reason=(
                    f"user accepted {len(debt)} unverified gap(s): "
                    + ", ".join(item.obligation.id for item in debt)
                ),
                obligation_ids=tuple(item.obligation.id for item in debt),
            )
        return ControlDecision(kind=ControlDecisionKind.DELIVER)

    def _obligation_verdict(
        self, obligation: Obligation, ledger: Any
    ) -> Verdict:
        return self.obligation_verdicts((obligation,), ledger)[0]

    @staticmethod
    def _resolution_verdict(
        obligation_id: str,
        resolution: Resolution,
        stage: VerificationStage,
    ) -> Verdict:
        if resolution.status is ResolutionStatus.BOUND:
            return Verdict(
                obligation_id=obligation_id,
                stage=stage,
                status=VerdictStatus.SATISFIED,
                fact_ids=resolution.fact_ids,
            )
        if resolution.status is ResolutionStatus.UNRESOLVED:
            return Verdict(
                obligation_id=obligation_id,
                stage=stage,
                status=VerdictStatus.VIOLATED,
                reason=resolution.reason or "no matching fact",
            )
        return Verdict(
            obligation_id=obligation_id,
            stage=stage,
            status=VerdictStatus.UNVERIFIABLE,
            reason=resolution.reason or resolution.status.value,
            fact_ids=resolution.fact_ids,
        )
