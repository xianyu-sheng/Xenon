"""Tests for the deterministic verification controller (#199)."""

from __future__ import annotations

from xenon.kernel.contracts import (
    Claim,
    ClaimSource,
    ControlDecisionKind,
    Debt,
    EffectKind,
    FsDelete,
    FsWrite,
    Obligation,
    ObligationSource,
    Opaque,
    PropositionKind,
    ReceiptStatus,
    StepContract,
    StepKind,
    TestRun,
    ToolReceipt,
    VcsCommit,
    Verdict,
    VerdictStatus,
    VerificationStage,
)
from xenon.kernel.controller import ClaimResolver, VerificationController
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger


def _ledger() -> Ledger:
    return Ledger.in_memory("t1")


def _append(
    ledger: Ledger,
    effects: tuple,
    *,
    status: ReceiptStatus = ReceiptStatus.OK,
    declared: tuple = (),
    observed: tuple = (),
) -> ToolReceipt:
    receipt = ToolReceipt(
        receipt_id=f"r-{ledger.watermark() + 1}",
        call_id=f"c-{ledger.watermark() + 1}",
        task_id="t1",
        tool="mutate",
        status=status,
        effects=effects,
        declared_effects=declared or tuple(item.kind for item in effects),
        observed_effects=observed or tuple(item.kind for item in effects),
    )
    ledger.append_receipt(receipt)
    return receipt


def _claim(kind: PropositionKind, target: str = "", **expect) -> Claim:
    return Claim(
        id=f"claim-{kind.value}",
        kind=kind,
        target=target,
        expect=expect,
        source=ClaimSource.LLM,
    )


def test_file_changed_binds_to_a_real_write() -> None:
    ledger = _ledger()
    _append(ledger, (FsWrite(paths=("calc/add.py",)),))
    resolution = ClaimResolver().resolve(
        _claim(PropositionKind.FILE_CHANGED, "calc/add.py"), ledger
    )
    assert resolution.status.value == "bound"
    assert len(resolution.fact_ids) == 1


def test_noop_write_does_not_satisfy_file_changed() -> None:
    ledger = _ledger()
    _append(ledger, (FsWrite(paths=("calc/add.py",), changed=False),))
    resolution = ClaimResolver().resolve(
        _claim(PropositionKind.FILE_CHANGED, "calc/add.py"), ledger
    )
    assert resolution.status.value == "unresolved"


def test_baseline_excludes_older_facts() -> None:
    ledger = _ledger()
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {})
    _append(ledger, (FsWrite(paths=("a.py",)),))
    baseline = ledger.watermark()
    claim = Claim(
        id="c1",
        kind=PropositionKind.FILE_CHANGED,
        target="a.py",
        source=ClaimSource.LLM,
        since_seq=baseline,
    )
    resolver = ClaimResolver()
    assert resolver.resolve(claim, ledger).status.value == "unresolved"

    _append(ledger, (FsWrite(paths=("b.py",)),))
    newer = Claim(
        id="c2",
        kind=PropositionKind.FILE_CHANGED,
        target="b.py",
        source=ClaimSource.LLM,
        since_seq=baseline,
    )
    assert resolver.resolve(newer, ledger).status.value == "bound"
    cutoff = ledger.watermark()
    ledger.append(EventKind.TASK_STARTED, EventSource.RUNTIME, {})
    assert resolver.resolve(newer, ledger).status.value == "unresolved"
    assert resolver.resolve(newer, ledger, up_to_seq=cutoff).status.value == "bound"
    _append(ledger, (FsWrite(paths=("b.py",)),))
    assert resolver.resolve(newer, ledger).status.value == "bound"


def test_test_passed_requires_real_tests_and_target() -> None:
    ledger = _ledger()
    _append(
        ledger,
        (
            TestRun(
                target="tests/test_a.py",
                tests_run=1,
                passed=1,
                exit_code=0,
            ),
        ),
    )
    resolver = ClaimResolver()
    assert (
        resolver.resolve(
            _claim(PropositionKind.TEST_PASSED, "tests/test_a.py"), ledger
        ).status.value
        == "bound"
    )
    assert (
        resolver.resolve(
            _claim(PropositionKind.TEST_PASSED, "tests/test_b.py"), ledger
        ).status.value
        == "unresolved"
    )


def test_pytest_node_id_only_proves_that_node() -> None:
    ledger = _ledger()
    _append(
        ledger,
        (
            TestRun(
                target="tests/test_a.py::test_add",
                tests_run=1,
                passed=1,
                exit_code=0,
            ),
        ),
    )
    resolution = ClaimResolver().resolve(
        _claim(PropositionKind.TEST_PASSED, "tests/test_a.py"), ledger
    )
    assert resolution.status.value == "unresolved"
    node = "tests/test_a.py::test_add"
    assert ClaimResolver().resolve(
        _claim(PropositionKind.TEST_PASSED, node), ledger
    ).status.value == "bound"
    assert ClaimResolver().resolve(
        _claim(PropositionKind.TEST_PASSED, node + "_other"), ledger
    ).status.value == "unresolved"


def test_bash_pytest_command_can_bind_a_test_target() -> None:
    ledger = _ledger()
    _append(
        ledger,
        (
            TestRun(
                target="python -m pytest tests/test_a.py -q",
                tests_run=1,
                passed=1,
                exit_code=0,
                command="python -m pytest tests/test_a.py -q",
            ),
        ),
    )
    resolution = ClaimResolver().resolve(
        _claim(PropositionKind.TEST_PASSED, "tests/test_a.py"), ledger
    )
    assert resolution.status.value == "bound"
    for other in ("test_a.py", "tests/test_a"):
        assert ClaimResolver().resolve(
            _claim(PropositionKind.TEST_PASSED, other), ledger
        ).status.value == "unresolved"


def test_full_suite_requires_an_unfiltered_run_and_is_invalidated_by_a_failure():
    ledger = _ledger()
    resolver = ClaimResolver()
    claim = _claim(PropositionKind.TEST_PASSED, whole_suite=True)
    for target, command in (
        ("test_a.py", "pytest test_a.py"), ("", "pytest tests/fast"),
        ("", "pytest -k fast"), ("", "pytest --lf"), ("", "pytest --deselect=x"),
    ):
        _append(ledger, (TestRun(target=target, command=command, tests_run=1, passed=1),))
        assert resolver.resolve(claim, ledger).status.value == "unresolved"
    full = TestRun(target="", command="python -m pytest -q", tests_run=2, passed=2)
    _append(ledger, (full,))
    assert resolver.resolve(claim, ledger).status.value == "bound"
    for outcome in ("skipped", "deselected", "xfailed", "xpassed"):
        incomplete = TestRun(target="", command="pytest", tests_run=1, passed=1, **{outcome: 1})
        _append(ledger, (incomplete,))
        assert resolver.resolve(claim, ledger).status.value == "unresolved"
        _append(ledger, (full,))
        assert resolver.resolve(claim, ledger).status.value == "bound"
    missing = _claim(PropositionKind.TEST_PASSED, "absent.py")
    assert resolver.resolve(missing, ledger).status.value == "unresolved"
    _append(ledger, (TestRun(target="test_a.py", tests_run=1, passed=1),))
    node = _claim(PropositionKind.TEST_PASSED, "test_a.py::test_absent")
    assert resolver.resolve(node, ledger).status.value == "unresolved"
    _append(ledger, (TestRun(target="test_a.py", failed=1, exit_code=1),))
    _append(ledger, (TestRun(target="test_a.py", tests_run=1, passed=1),))
    assert resolver.resolve(claim, ledger).status.value == "unresolved"
    _append(ledger, (full,))
    assert resolver.resolve(claim, ledger).status.value == "bound"


def test_zero_tests_is_not_a_passing_test() -> None:
    ledger = _ledger()
    _append(
        ledger,
        (TestRun(target="tests/test_a.py", tests_run=0, passed=0, exit_code=0),),
    )
    resolution = ClaimResolver().resolve(
        _claim(PropositionKind.TEST_PASSED, "tests/test_a.py"), ledger
    )
    assert resolution.status.value == "unresolved"


def test_commit_claim_matches_real_sha() -> None:
    ledger = _ledger()
    _append(ledger, (VcsCommit(sha="abc1234"),))
    resolution = ClaimResolver().resolve(
        _claim(PropositionKind.COMMIT_CREATED, "abc"), ledger
    )
    assert resolution.status.value == "bound"


def test_distinct_subdirectories_cannot_supply_a_root_file_fact() -> None:
    ledger = _ledger()
    _append(ledger, (FsWrite(paths=("foo/a.py",)),))
    _append(ledger, (FsWrite(paths=("bar/a.py",)),))
    resolution = ClaimResolver().resolve(
        _claim(PropositionKind.FILE_CHANGED, "a.py"), ledger
    )
    assert resolution.status.value == "unresolved"


def test_repeated_write_to_same_path_binds_latest_fact() -> None:
    ledger = _ledger()
    _append(ledger, (FsWrite(paths=("a.py",), hashes={"a.py": "one"}),))
    _append(ledger, (FsWrite(paths=("a.py",), hashes={"a.py": "two"}),))
    resolution = ClaimResolver().resolve(
        _claim(PropositionKind.FILE_CHANGED, "a.py"), ledger
    )
    assert resolution.status.value == "bound"
    assert len(resolution.fact_ids) == 1


def test_exact_test_file_beats_a_node_specific_fact() -> None:
    ledger = _ledger()
    _append(
        ledger,
        (TestRun(target="tests/test_a.py::test_add", tests_run=1, passed=1),),
    )
    _append(
        ledger,
        (TestRun(target="tests/test_a.py", tests_run=3, passed=3),),
    )
    resolution = ClaimResolver().resolve(
        _claim(PropositionKind.TEST_PASSED, "tests/test_a.py"), ledger
    )
    assert resolution.status.value == "bound"
    assert len(resolution.fact_ids) == 1


def test_unscoped_pass_cannot_hide_another_failed_target():
    resolver = ClaimResolver()
    generic = _claim(PropositionKind.TEST_PASSED)
    other = TestRun(target="b.py", tests_run=1, passed=1)
    for failed in (
        TestRun(target="a.py", tests_run=1, failed=1, exit_code=1),
        TestRun(target="a.py", skipped=1),
        TestRun(target="a.py", command="pytest a.py -k bad", failed=1),
        TestRun(target="a.py"),
    ):
        for attempts in ((failed, other), (other, failed)):
            ledger = _ledger()
            for attempt in attempts:
                _append(ledger, (attempt,))
            assert resolver.resolve(generic, ledger).status.value == "unresolved"
            named = _claim(PropositionKind.TEST_PASSED, "b.py")
            assert resolver.resolve(named, ledger).status.value == "bound"
            _append(ledger, (FsWrite(paths=("source.py",)),))
            _append(ledger, (other,))
            assert resolver.resolve(generic, ledger).status.value == "unresolved"
            _append(ledger, (FsWrite(paths=("source.py",)),))
            _append(ledger, (TestRun(target="a.py", tests_run=1, passed=1),))
            assert resolver.resolve(generic, ledger).status.value == "bound"

    # The old gateway dropped directories and counted option values as paths.
    ledger = _ledger()
    _append(ledger, (TestRun(target="a.py", command="pytest a.py suite", failed=1),))
    _append(ledger, (TestRun(target="a.py", command="pytest a.py", tests_run=1, passed=1),))
    assert resolver.resolve(generic, ledger).status.value == "unresolved"
    report = _claim(PropositionKind.TEST_PASSED, "report.py")
    for option in ("--junitxml", "--plugin-option"):
        _append(ledger, (TestRun(target="report.py", command=f"pytest {option} report.py",
                                 tests_run=1, passed=1),))
        assert resolver.resolve(report, ledger).status.value == "unresolved"

    # Legacy commands only stored the first path. Structured calls store both.
    command = "python -m pytest a.py b.py -q"
    for recorded in ("a.py", "a.py,b.py", command):
        ledger = _ledger()
        _append(ledger, (other,))
        _append(ledger, (TestRun(target=recorded, command=command, failed=1),),
                status=ReceiptStatus.FAILED)
        _append(ledger, (TestRun(target="a.py", tests_run=1, passed=1),))
        assert resolver.resolve(generic, ledger).status.value == "unresolved"
        assert resolver.resolve(named, ledger).status.value == "unresolved"
        green = TestRun(target=recorded, command=command, tests_run=2, passed=2)
        _append(ledger, (green,))
        assert resolver.resolve(generic, ledger).status.value == "ambiguous"
        assert resolver.resolve(named, ledger).status.value == "unresolved"
        _append(ledger, (TestRun(
            target=recorded, command=command, tests_run=2, passed=2,
            cases=(("a.py::test_a", "passed"), ("b.py::test_b", "passed")),
            case_coverage="complete",
        ),))
        assert resolver.resolve(named, ledger).status.value == "bound"
        strict = _claim(PropositionKind.TEST_PASSED, "b.py", min_passed=2)
        assert resolver.resolve(strict, ledger).status.value == "unresolved"


def test_ambiguous_without_target_is_explicit() -> None:
    ledger = _ledger()
    _append(ledger, (FsWrite(paths=("a.py",)),))
    _append(ledger, (FsWrite(paths=("b.py",)),))
    resolution = ClaimResolver().resolve(
        _claim(PropositionKind.FILE_CHANGED), ledger
    )
    assert resolution.status.value == "ambiguous"


def test_reconcile_flags_failed_receipts_and_effect_drift() -> None:
    controller = VerificationController()
    failed = ToolReceipt(
        receipt_id="r1",
        call_id="c1",
        task_id="t1",
        tool="mutate",
        status=ReceiptStatus.FAILED,
    )
    assert (
        controller.reconcile(None, failed).status is VerdictStatus.VIOLATED
    )

    drift = ToolReceipt(
        receipt_id="r2",
        call_id="c2",
        task_id="t1",
        tool="mutate",
        status=ReceiptStatus.OK,
        declared_effects=(),
        observed_effects=(EffectKind.FS_WRITE,),
    )
    assert (
        controller.reconcile(None, drift).status
        is VerdictStatus.UNVERIFIABLE
    )


def test_reconcile_rejects_failed_and_zero_test_runs() -> None:
    controller = VerificationController()
    failed = ToolReceipt(
        receipt_id="r1",
        call_id="c1",
        task_id="t1",
        tool="check",
        status=ReceiptStatus.OK,
        effects=(TestRun(target="tests/test_a.py", exit_code=1, tests_run=1),),
        declared_effects=(EffectKind.TEST_RUN,),
        observed_effects=(EffectKind.TEST_RUN,),
    )
    assert (
        controller.reconcile(None, failed).status is VerdictStatus.VIOLATED
    )
    zero = ToolReceipt(
        receipt_id="r2",
        call_id="c2",
        task_id="t1",
        tool="check",
        status=ReceiptStatus.OK,
        effects=(TestRun(target="tests/test_a.py", tests_run=0),),
        declared_effects=(EffectKind.TEST_RUN,),
        observed_effects=(EffectKind.TEST_RUN,),
    )
    assert (
        controller.reconcile(None, zero).status
        is VerdictStatus.UNVERIFIABLE
    )


def test_close_step_evaluates_step_expectations() -> None:
    ledger = _ledger()
    _append(ledger, (FsWrite(paths=("a.py",)),))
    step = StepContract(
        id=1,
        kind=StepKind.EDIT,
        expects=(
            Obligation(
                id="o1",
                kind=PropositionKind.FILE_CHANGED,
                target="a.py",
                source=ObligationSource.PLAN,
            ),
        ),
    )
    verdicts = VerificationController().close_step(step, ledger)
    assert verdicts[0].stage is VerificationStage.V1
    assert verdicts[0].status is VerdictStatus.SATISFIED

    missing = StepContract(
        id=2,
        kind=StepKind.EDIT,
        expects=(
            Obligation(
                id="o2",
                kind=PropositionKind.FILE_CHANGED,
                target="b.py",
                source=ObligationSource.PLAN,
            ),
        ),
    )
    assert (
        VerificationController().close_step(missing, ledger)[0].status
        is VerdictStatus.VIOLATED
    )


def test_audit_binds_or_rejects_a_claim() -> None:
    ledger = _ledger()
    _append(ledger, (FsWrite(paths=("a.py",)),))
    controller = VerificationController()
    bound = controller.audit(
        _claim(PropositionKind.FILE_CHANGED, "a.py"), ledger, ()
    )
    assert bound.status is VerdictStatus.SATISFIED
    assert bound.fact_ids

    missing = controller.audit(
        _claim(PropositionKind.FILE_CHANGED, "b.py"), ledger, ()
    )
    assert missing.status is VerdictStatus.VIOLATED


def test_audit_reports_open_debt_as_unverifiable() -> None:
    debt = Debt(
        obligation=Obligation(id="o1", kind=PropositionKind.REQUIREMENT_MET),
        reason="missing evidence",
    )
    verdict = VerificationController().audit(None, _ledger(), (debt,))
    assert verdict.status is VerdictStatus.UNVERIFIABLE


def test_decide_is_single_authority() -> None:
    controller = VerificationController()
    satisfied = Verdict(
        obligation_id="o1",
        stage=VerificationStage.V2,
        status=VerdictStatus.SATISFIED,
    )
    assert (
        controller.decide((satisfied,), ()).kind is ControlDecisionKind.DELIVER
    )
    violated = Verdict(
        obligation_id="o2",
        stage=VerificationStage.V2,
        status=VerdictStatus.VIOLATED,
        reason="no fact",
    )
    assert (
        controller.decide((violated,), ()).kind is ControlDecisionKind.BLOCK
    )
    unverifiable = Verdict(
        obligation_id="o3",
        stage=VerificationStage.V2,
        status=VerdictStatus.UNVERIFIABLE,
        reason="abstain",
    )
    assert (
        controller.decide((unverifiable,), ()).kind
        is ControlDecisionKind.ABSTAIN
    )


def test_a_later_failing_test_overrides_an_earlier_pass():
    """A pass must not survive a subsequent failure for the same obligation.

    The legacy delivery runtime enforced this by re-reading its task state
    after every retry; the kernel keeps it structural — the controller always
    sees the *latest* verdict per obligation.
    """

    from xenon.kernel.runtime import _latest_verdicts

    passed = Verdict(
        obligation_id="task",
        stage=VerificationStage.V0,
        status=VerdictStatus.SATISFIED,
        reason="pytest ok",
    )
    failed = Verdict(
        obligation_id="task",
        stage=VerificationStage.V0,
        status=VerdictStatus.VIOLATED,
        reason="AssertionError: expected 5, got 4",
    )

    latest = _latest_verdicts([passed, failed])

    assert [(item.obligation_id, item.status) for item in latest] == [
        ("task", VerdictStatus.VIOLATED)
    ]
    decision = VerificationController().decide(latest, ())
    assert decision.kind is not ControlDecisionKind.DELIVER

    # A fresh resolution must also agree when it rebuilds from raw receipts.
    ledger = _ledger()
    resolver = ClaimResolver()
    target = "tests/test_a.py"
    claim = _claim(PropositionKind.TEST_PASSED, target)
    ok = TestRun(target=target, tests_run=2, passed=2)
    _append(ledger, (ok,))
    before_edit = ledger.watermark()
    _append(ledger, (FsWrite(paths=("calc.py",), changed=False),))
    assert resolver.resolve(claim, ledger).status.value == "bound"
    for change, receipt_status in (
        (FsWrite(paths=("calc.py",), changed=True), ReceiptStatus.OK),
        (FsDelete(paths=("calc.py",)), ReceiptStatus.OK),
        (Opaque(command="build", workspace_delta=("calc.py",)), ReceiptStatus.FAILED),
    ):
        _append(ledger, (change,), status=receipt_status)
        stale = resolver.resolve(claim, ledger)
        assert stale.status.value == "unresolved" and "rerun" in stale.reason
        assert resolver.resolve(claim, ledger, up_to_seq=before_edit).status.value == "bound"
        _append(ledger, (ok,))
        assert resolver.resolve(claim, ledger).status.value == "bound"
    cutoff = ledger.watermark()
    _append(ledger, (TestRun(target="other.py", failed=1),), status=ReceiptStatus.FAILED)
    assert resolver.resolve(claim, ledger).status.value == "bound"
    for result, status in (
        (TestRun(target=target, tests_run=1, failed=1, exit_code=1), ReceiptStatus.FAILED),
        (ok, ReceiptStatus.TIMEOUT),
        (TestRun(target=target, tests_run=1, errors=1), ReceiptStatus.OK),
        (TestRun(target=target), ReceiptStatus.OK),
    ):
        _append(ledger, (result,), status=status)
        assert resolver.resolve(claim, ledger).status.value == "unresolved"
        assert resolver.resolve(claim, ledger, up_to_seq=cutoff).status.value == "bound"
        _append(ledger, (ok,))
        assert resolver.resolve(claim, ledger).status.value == "bound"
    _append(ledger, (TestRun(target=target, tests_run=1, passed=1),))
    strict = _claim(PropositionKind.TEST_PASSED, target, min_passed=2)
    assert resolver.resolve(strict, ledger).status.value == "unresolved"
    _append(ledger, (TestRun(target=target, failed=1),))
    _append(ledger, (TestRun(target=target + "::test_add", tests_run=1, passed=1),))
    assert resolver.resolve(claim, ledger).status.value == "unresolved"
    _append(ledger, (ok,))
    assert resolver.resolve(claim, ledger).status.value == "bound"

    # A failing node invalidates a prior file pass. A filtered green run
    # cannot repair the whole-file claim.
    _append(ledger, (TestRun(target=target + "::test_bad", failed=1, exit_code=1),))
    assert resolver.resolve(claim, ledger).status.value == "unresolved"
    for flag in ("-k add", "-m fast", "--lf", "--deselect=tests/test_a.py::test_bad"):
        _append(ledger, (TestRun(target=target, tests_run=1, passed=1,
                                 command=f"pytest {target} {flag}"),))
        assert resolver.resolve(claim, ledger).status.value == "unresolved"
    _append(ledger, (ok,))
    assert resolver.resolve(claim, ledger).status.value == "bound"


def test_v1_is_derived_from_the_step_action_when_the_plan_says_nothing() -> None:
    """#419: a real plan declared ``expects: []`` on every step, so V1 never ran.

    The step's own action supplies the expectation: "this step edits a file"
    means "there must be a file-change fact after it".  It is a matching check,
    not a judgement about whether the edit was the right one.
    """
    from xenon.kernel.contracts import (
        Capability,
        PropositionKind,
        StepContract,
        StepKind,
        ToolIntent,
    )
    from xenon.kernel.controller import implied_obligations

    step = StepContract(
        id=4,
        kind=StepKind.EDIT,
        targets=("calc.py",),
        intent=ToolIntent(
            capability=Capability.EDIT, params={}, targets=("calc.py",)
        ),
    )

    obligations = implied_obligations(step, since_seq=7)

    assert len(obligations) == 1
    assert obligations[0].kind is PropositionKind.FILE_CHANGED
    assert obligations[0].target == "calc.py"
    assert obligations[0].since_seq == 7


def test_v1_derives_nothing_for_read_or_unbound_steps() -> None:
    from xenon.kernel.contracts import (
        Capability,
        StepContract,
        StepKind,
        ToolIntent,
    )
    from xenon.kernel.controller import implied_obligations

    read_step = StepContract(
        id=2,
        kind=StepKind.INSPECT,
        targets=("calc.py",),
        intent=ToolIntent(capability=Capability.READ, targets=("calc.py",)),
    )
    think_step = StepContract(id=3, kind=StepKind.THINK, targets=(), intent=None)

    assert implied_obligations(read_step) == ()
    assert implied_obligations(think_step) == ()


def test_an_edit_step_with_no_change_fact_is_violated(monkeypatch) -> None:
    """The derived obligation runs through the same resolver as a planned one."""
    from xenon.kernel.contracts import (
        Capability,
        Resolution,
        ResolutionStatus,
        StepContract,
        StepKind,
        ToolIntent,
        VerdictStatus,
    )
    from xenon.kernel.controller import VerificationController

    controller = VerificationController()

    class _Resolver:
        def resolve(self, claim, ledger):
            return Resolution(
                claim_id=claim.id,
                status=ResolutionStatus.UNRESOLVED,
                reason="no changed file fact",
            )

    controller._resolver = _Resolver()
    step = StepContract(
        id=5,
        kind=StepKind.EDIT,
        targets=("calc.py",),
        intent=ToolIntent(capability=Capability.EDIT, targets=("calc.py",)),
    )

    verdicts = controller.close_step(step, ledger=None)

    assert verdicts and verdicts[0].status is VerdictStatus.VIOLATED
    assert "no changed file fact" in verdicts[0].reason


def test_full_file_proves_only_a_uniquely_observed_node():
    from dataclasses import replace

    path = "tests/test_cost.py"
    node = path + "::test_fee[1,2]"
    peer = path + "::test_fee[2,3]"
    trace = TestRun(
        target=path, command=f"python -m pytest {path} -q", tests_run=2, passed=2,
        cases=((node, "passed"), (peer, "passed")), case_coverage="complete",
    )
    resolver = ClaimResolver()
    claim = _claim(PropositionKind.TEST_PASSED, node)
    ledger = _ledger()
    _append(ledger, (trace,))
    assert resolver.resolve(claim, ledger).status.value == "bound"
    assert resolver.resolve(
        _claim(PropositionKind.TEST_PASSED, node, min_passed=2), ledger
    ).status.value == "unresolved"
    for target in (path + "::test_fee", node + "_other", "other/" + node):
        assert resolver.resolve(_claim(PropositionKind.TEST_PASSED, target), ledger).status.value == "unresolved"

    _append(ledger, (FsWrite(paths=("fee.py",)),))
    assert resolver.resolve(claim, ledger).status.value == "unresolved"

    for change in (
        dict(case_coverage="partial"), dict(case_coverage="unavailable"), dict(cases=()),
        dict(command=f"pytest {path} -k fee"), dict(command=f"pytest {path} --lf"),
        dict(command=f"pytest --unknown {path}"), dict(command="pytest tests"),
        dict(command=""), dict(framework="unittest"), dict(target="other.py"),
        dict(command=f"custom -m pytest {path}"),
        dict(command=f"custom {path}"), dict(command=f"pytest --unknown=1 {path}"),
        dict(cases=((node, "passed"), (node, "passed"))),
        dict(cases=((node, "passed"), (peer, "failed"))),
        dict(cases=((peer, "passed"),)), dict(tests_run=3), dict(passed=1),
        dict(exit_code=1), dict(skipped=1), dict(deselected=1),
    ):
        ledger = _ledger()
        _append(ledger, (replace(trace, **change),))
        assert resolver.resolve(claim, ledger).status.value == "unresolved", change
    _append(ledger, (trace,), status=ReceiptStatus.TIMEOUT)
    assert resolver.resolve(claim, ledger).status.value == "unresolved"


def test_multi_selector_directory_minimum_uses_its_own_cases():
    from dataclasses import replace

    run = TestRun(
        target="test_a.py,other suite",
        command="python -m pytest test_a.py 'other suite'", tests_run=2, passed=2,
        cases=(("test_a.py::test_one", "passed"),
               ("other suite/test_b.py::test_pair[a,b]", "passed")),
        case_coverage="complete",
    )
    claim = _claim(PropositionKind.TEST_PASSED, "other suite")
    resolver = ClaimResolver()
    ledger = _ledger()
    _append(ledger, (run,))
    assert resolver.resolve(claim, ledger).status.value == "bound"
    assert resolver.resolve(replace(claim, expect={"min_passed": 2}), ledger).status.value == "unresolved"
    for change in [
        dict(cases=(("test_a.py::test_one", "passed"), ("other suite2/test_b.py::test_pair", "passed"))),
        dict(cases=(("test_a.py::test_one", "passed"), ("other suite/../test_b.py::test_pair", "passed"))),
        dict(case_coverage="partial"), dict(cases=()),
        dict(cases=(("other suite/test_b.py::test_pair[a,b]", "passed"),
                    ("other suite/test_b.py::test_pair[a,b]", "passed"))),
        dict(command="pytest test_a.py 'other suite' -k one"),
        dict(command="pytest test_a.py"), dict(command="pytest --unknown 'other suite'"),
        dict(failed=1, passed=1, exit_code=1), dict(skipped=1),
    ]:
        ledger = _ledger()
        _append(ledger, (replace(run, **change),))
        assert resolver.resolve(claim, ledger).status.value == "unresolved", change
