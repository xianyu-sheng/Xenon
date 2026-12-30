"""#420: V2 must have something to verify.

`TaskSpec.obligations` existed but nothing ever filled it, so global coverage
was always empty: the task level never ran.  These tests pin the derivation and
the "disclose, never block before work" rule.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.kernel.fakes import ScriptedStrategy, _runtime
from xenon.harness.intake import derive_obligations
from xenon.kernel.contracts import PropositionKind


@pytest.mark.parametrize('command,targets', [
    ('run pytest tests -q', ['tests']),
    ('运行 python -m pytest unit', ['unit']),
    ('run pytest "other suite/test_more.py"', ['other suite/test_more.py']),
    ('run pytest test_a.py "other suite"', ['test_a.py', 'other suite']),
    ('run pytest "test_a.py::test_pair[a,b]"', ['test_a.py::test_pair[a,b]']),
    ('run pytest --junitxml report.py test_a.py', ['test_a.py']),
    ('run pytest --junitxml=report.py tests', ['tests']),
    ('run pytest --log-file run.py test_a.py', ['test_a.py']),
    ('run pytest unit -q to confirm the change', ['unit']),
])
def test_pytest_requests_keep_selectors_without_option_values(command, targets):
    assert [(o.kind, o.target) for o in derive_obligations(command)] == [
        (PropositionKind.TEST_PASSED, target) for target in targets
    ]


@pytest.mark.parametrize('task', [
    '不要运行 pytest "other suite/test_more.py"',
    'Do not run pytest tests',
    'CI: pytest "other suite/a.py" failed yesterday.',
    'How does pytest "other suite/test_more.py" work?',
])
def test_pytest_non_requests_do_not_invent_scoped_obligations(task):
    assert not derive_obligations(task)


@pytest.mark.parametrize("task", [
    "Use a targeted pytest node for verification.",
    "The pytest command uses --basetemp under this workspace.",
    "The pytest node should use an isolated temporary directory.",
])
def test_pytest_prose_does_not_become_positional_test_targets(task):
    """Mentioning pytest and nearby nouns must not invent file obligations."""
    assert derive_obligations(task) == ()


@pytest.mark.parametrize(
    "task",
    [
        "pytest reports node failure",
        "pytest failed yesterday",
        "CI: pytest tests/test_x.py failed yesterday.",
        "pytest tests/test_x.py failed yesterday.",
    ],
)
def test_sentence_initial_pytest_incident_prose_does_not_create_obligations(task):
    assert derive_obligations(task) == ()


def test_explicit_pytest_paths_survive_options_before_prose():
    task = "Run pytest --basetemp .tmp --junitxml report.py tests/test_fee.py -q."
    assert [(item.kind, item.target) for item in derive_obligations(task)] == [
        (PropositionKind.TEST_PASSED, "tests/test_fee.py")
    ]


def test_pytest_option_values_do_not_turn_following_prose_into_paths():
    targets = [
        item.target
        for item in derive_obligations("Run pytest --basetemp under this workspace.")
    ]
    assert not {"under", "this", "workspace"}.intersection(targets)


def test_ambiguous_bare_selectors_can_be_explicitly_quoted_or_path_prefixed():
    assert [item.target for item in derive_obligations('run pytest "node"')] == ["node"]
    assert [item.target for item in derive_obligations("run pytest ./node")] == ["node"]
    assert [item.target for item in derive_obligations("Run pytest node")] == ["node"]
    assert [item.target for item in derive_obligations("Use pytest test_node")] == ["test_node"]


@pytest.mark.parametrize(
    "task", ["pytest tests", "pytest tests/test_fee.py", "Run pytest"]
)
def test_unambiguous_pytest_commands_still_create_obligations(task):
    assert derive_obligations(task)


def test_unknown_pytest_options_cannot_collapse_to_any_passing_test():
    from tests.kernel.test_controller import _append, _ledger
    from xenon.kernel.contracts import Claim, TestRun
    from xenon.kernel.controller import ClaimResolver

    obligations = derive_obligations("run pytest --unknown report.py test_a.py")
    assert len(obligations) == 1
    obligation = obligations[0]
    claim = Claim("test", obligation.kind, obligation.target)
    for target, command in [("test_b.py", "pytest test_b.py"), ("", "pytest")]:
        ledger = _ledger()
        _append(ledger, (TestRun(
            target=target, command=command, tests_run=1, passed=1,
            cases=(("test_b.py::test_ok", "passed"),), case_coverage="complete",
        ),))
        assert ClaimResolver().resolve(claim, ledger).status.value == "unresolved"
    assert obligation.target != "pytest"


def test_files_and_a_test_runner_become_obligations() -> None:
    task = (
        "修改 calc.py 里的 div 和 mean，同时更新 test_calc.py 的断言，"
        "最后跑 pytest 验证。"
    )

    obligations = derive_obligations(task)

    kinds = [(item.kind, item.target) for item in obligations]
    assert (PropositionKind.FILE_CHANGED, "calc.py") in kinds
    assert (PropositionKind.FILE_CHANGED, "test_calc.py") in kinds
    assert (PropositionKind.TEST_PASSED, "test_calc.py") in kinds


def test_prose_requirements_are_not_faked_into_coverage() -> None:
    """No deterministic binding exists for prose, and inventing one would
    report coverage that does not exist."""
    obligations = derive_obligations("把代码改得更好，不要引入回归，注意可读性")

    assert obligations == ()


def test_documents_are_not_treated_as_code_changes() -> None:
    obligations = derive_obligations("更新 README.md 说明这个行为")

    assert all(item.target != "README.md" for item in obligations)


def test_the_same_file_is_only_counted_once() -> None:
    obligations = derive_obligations("改 calc.py，然后 review calc.py 再改 calc.py")

    files = [item for item in obligations if item.kind is PropositionKind.FILE_CHANGED]
    assert len(files) == 1


def test_a_bare_basename_is_not_a_second_obligation() -> None:
    """SmartBench #26 named the full path once, then ``common.py:188``.

    Deriving a third, bare ``common.py`` obligation made the run blocked on a
    file the task never asked anyone to change.
    """

    task = (
        "Fix smartbench/core/rules/common.py:188 and "
        "smartbench/cli/unified.py, then update tests/test_common.py."
    )

    files = [
        item.target
        for item in derive_obligations(task)
        if item.kind is PropositionKind.FILE_CHANGED
    ]
    assert files == [
        "smartbench/core/rules/common.py",
        "smartbench/cli/unified.py",
        "tests/test_common.py",
    ]


def test_obligations_are_bounded() -> None:
    task = " ".join(f"file{i}.py" for i in range(40))

    assert len(derive_obligations(task)) <= 12


def test_merely_named_files_in_a_question_are_not_change_obligations() -> None:
    """A filename with no governing verb was named, not asked to change.

    Defaulting such files to ``file_changed`` manufactured obligations the
    run could never satisfy (e.g. "what is the difference between a.py and
    b.py?"); an unsatisfiable contract is worse than no contract (§1.5).
    """

    obligations = derive_obligations(
        "what is the difference between shapes.py and test_shapes.py?"
    )

    assert obligations == ()


def test_a_verb_after_the_filename_can_govern() -> None:
    """Chinese verbs follow their object; scanning only before lost them."""

    kinds = [(o.kind, o.target) for o in derive_obligations("shapes.py 需要修复")]

    assert kinds == [(PropositionKind.FILE_CHANGED, "shapes.py")]


def test_needs_work_is_a_write_request() -> None:
    kinds = [(o.kind, o.target) for o in derive_obligations("b.py also needs work")]

    assert kinds == [(PropositionKind.FILE_CHANGED, "b.py")]


def test_a_verb_after_a_sequential_connector_does_not_govern() -> None:
    """'c.py then run tests' — running tests is a new action, not what c.py
    must itself do; c.py stays in the fix list governed by 'Fix'."""

    kinds = [(o.kind, o.target) for o in derive_obligations(
        "Fix a.py, b.py, and c.py then run tests"
    )]

    assert (PropositionKind.FILE_CHANGED, "c.py") in kinds
    assert (PropositionKind.TEST_PASSED, "c.py") not in kinds


def test_a_neighbouring_path_is_not_a_verb() -> None:
    """The ``tests`` in the *next* file's path is data, not an instruction.

    Measured C10 task: "buggy_calc.py 里有 bug，e2e_scratch/tests/test_x.py
    是它的测试".  ``\\btests\\b`` matched inside the second path and was read
    as "run the tests" governing ``buggy_calc.py``, so the run owed
    ``test_passed(buggy_calc.py)`` — a receipt no runner can ever produce.
    """

    task = (
        "e2e_scratch/buggy_calc.py 里有 bug，"
        "e2e_scratch/tests/test_buggy_calc.py 是它的测试。"
        "请先给出修复计划，然后修复 bug 并运行测试确认通过。"
    )

    kinds = [(o.kind, o.target) for o in derive_obligations(task)]

    assert (PropositionKind.TEST_PASSED, "e2e_scratch/buggy_calc.py") not in kinds
    assert kinds == [
        (PropositionKind.TEST_PASSED, "e2e_scratch/tests/test_buggy_calc.py")
    ]


def test_pytest_incident_is_not_a_request_to_edit_the_example_files():
    files = ["tests/kernel/test_controller.py", "tests/kernel/test_workspace_probe.py",
             "tests/test_durable_checkpoints.py"]
    for history in ("CI 报警：pytest a.py b.py 失败后只重跑 a.py 成功。",
                    "CI: pytest a.py b.py failed yesterday. "):
        task = history + "请修改 runner.py。运行 python -m pytest " + " ".join(files) + " -q"
        assert [(o.kind, o.target) for o in derive_obligations(task)] == [
            (PropositionKind.FILE_CHANGED, "runner.py"),
            *((PropositionKind.TEST_PASSED, f) for f in files),
        ]
    assert not derive_obligations("不要运行 pytest " + " ".join(files))
    assert derive_obligations("修改 b.py 让 b.py 通过测试")[0].target == "b.py"


def test_requested_pytest_paths_do_not_collapse_to_a_generic_pass():
    for task in ("运行 pytest a.py b.py", "运行 pytest a.py b.py，不要改测试。",
                 "run python -m pytest -q a.py b.py.",
                 "pytest a.py b.py", "请重跑 pytest a.py b.py 失败的用例"):
        assert [(o.kind, o.target) for o in derive_obligations(task)] == [
            (PropositionKind.TEST_PASSED, "a.py"),
            (PropositionKind.TEST_PASSED, "b.py"),
        ]
    task = "pytest tests/test_a.py tests/test_b.py 失败，修复代码直到测试通过。"
    assert [(o.kind, o.target) for o in derive_obligations(task)] == [
        (PropositionKind.TEST_PASSED, "tests/test_a.py"),
        (PropositionKind.TEST_PASSED, "tests/test_b.py"),
    ]
    task = "运行 pytest a.py b.py，通过后修改 src.py"
    assert [(o.kind, o.target) for o in derive_obligations(task)] == [
        (PropositionKind.TEST_PASSED, "a.py"),
        (PropositionKind.TEST_PASSED, "b.py"),
        (PropositionKind.FILE_CHANGED, "src.py"),
    ]


def test_a_source_file_told_to_pass_is_the_file_to_change() -> None:
    """"让 calc.py 通过测试" asks to change calc.py; no receipt names it.

    A source edit and an explicit suite request are separate obligations.
    Neither one alone proves the requested outcome.
    """

    kinds = [(o.kind, o.target) for o in derive_obligations("让 calc.py 通过全部测试")]

    assert kinds == [(PropositionKind.FILE_CHANGED, "calc.py"), (PropositionKind.TEST_PASSED, "")]
    for prompt in ("运行全部测试", "run all tests", "让 calc.py 通过全部测试"):
        assert derive_obligations(prompt)[-1].expect == {"whole_suite": True}
    for prompt in ("不要运行全部测试", "do not run all tests", "run all tests in tests/fast"):
        assert not any(o.expect.get("whole_suite") for o in derive_obligations(prompt))
    for prompt in ("如何运行全部测试", "explain how to run all tests",
                   "do not run pytest", "不要运行 pytest test_a.py"):
        assert not derive_obligations(prompt)
    for task in ("修改 shipping.py，将 FEE = 5 改为 FEE = 7，运行 test_shipping.py。",
                 "Change FEE = 5 to FEE = 7 in shipping.py."):
        assert derive_obligations(task)[0].expect == {"python_assignment": ["FEE", 5, 7]}
    for task in ("修改 shipping.py，将 FEE = 5 改为 FEE = 7.5",
                 "修改 shipping.py，不要将 FEE = 5 改为 FEE = 7",
                 "修改 shipping.py 和 price.py，将 FEE = 5 改为 FEE = 7"):
        assert not any(o.expect.get("python_assignment") for o in derive_obligations(task))
    assert derive_obligations("别改测试，运行 pytest test_a.py")[0].target == "test_a.py"
    task = "不要修改 test_a.py，运行 pytest test_b.py::TestFee::test_add[small]"
    assert [o.target for o in derive_obligations(task)] == ["test_b.py::TestFee::test_add[small]"]


def test_a_source_file_read_before_running_tests_gets_no_obligation() -> None:
    """"读 calc.py 并跑测试" reads the file; the runner is the check.

    Turning the named file into a change (or a test receipt) demanded work
    the user never asked for.
    """

    assert derive_obligations("读 calc.py 并跑测试") == ()


def test_comma_separated_file_lists_share_one_governing_verb() -> None:
    kinds = [(o.kind, o.target) for o in derive_obligations(
        "更新 a.py、b.py、c.py、d.py 四个文件的注释"
    )]

    assert kinds == [
        (PropositionKind.FILE_CHANGED, f"{name}.py")
        for name in "abcd"
    ]


def test_a_violated_task_obligation_blocks_delivery_not_execution(tmp_path: Path) -> None:
    """The rule: the agent runs; if the task level cannot confirm it, the run is
    *disclosed* as unverified.  Execution is never cut short."""
    from xenon.kernel.contracts import (
        Finish,
        Obligation,
        PropositionKind,
        TaskSpec,
    )
    from xenon.ledger.store import Ledger

    ledger = Ledger.in_memory("v2-gap")
    runtime = _runtime(ledger)
    spec = TaskSpec(
        task_id="v2-gap",
        objective="change calc.py",
        workspace=str(tmp_path),
        obligations=(
            Obligation(
                id="v2-1",
                kind=PropositionKind.FILE_CHANGED,
                target="calc.py",
            ),
        ),
    )

    result = runtime.run(spec, ScriptedStrategy([Finish("all done")]))

    # The run reached the audit (it was not stopped before doing anything)…
    kinds = {event.kind.value for event in ledger.read()}
    assert "audit_reported" in kinds
    # …and the gap was disclosed rather than silently accepted.
    assert result.accepted is True
    assert any("calc.py" in str(item) for item in result.debt) or result.debt


def test_a_negated_file_never_becomes_a_change_obligation() -> None:
    """ "don't change calc.py" is an instruction to leave it alone.

    Demanding file_changed(calc.py) made compliance impossible for an agent
    that obeyed; the turn policy registers these paths as write-protected
    instead.
    """

    for task in (
        "don't change calc.py, fix util.py",
        "do not modify calc.py, fix util.py",
        "别改 calc.py，改 util.py",
        "保留 calc.py 不变，只改 util.py",
    ):
        files = {
            item.target
            for item in derive_obligations(task)
            if item.kind is PropositionKind.FILE_CHANGED
        }
        assert "calc.py" not in files, task


def test_a_global_no_write_turn_derives_no_file_obligation() -> None:
    """ "先不要改任何文件" makes ``file_changed`` unsatisfiable by definition.

    Observed in a real turn: the objective named calc.py, the constraint
    forbade every write, and the derived obligation still demanded a change —
    the turn finished partial with debt for obeying the user.
    """

    from xenon.harness.intake import filter_obligations_for_scope
    from xenon.kernel.contracts import WriteScope

    obligations = derive_obligations("读 README.md 和 calc.py，先说 bug，先不要改任何文件")
    assert obligations, "the derivation itself still names the files"

    assert filter_obligations_for_scope(obligations, WriteScope(allows_write=False)) == ()


def test_a_scoped_write_keeps_only_the_allowed_targets() -> None:
    from xenon.harness.intake import filter_obligations_for_scope
    from xenon.kernel.contracts import WriteScope

    obligations = derive_obligations("修改 calc.py 和 util.py，不要修改其他文件")
    kept = filter_obligations_for_scope(
        obligations, WriteScope(allowed_paths=("calc.py",))
    )

    files = {item.target for item in kept}
    assert files == {"calc.py"}


def test_a_named_protected_file_is_not_demanded() -> None:
    from xenon.harness.intake import filter_obligations_for_scope
    from xenon.kernel.contracts import WriteScope

    obligations = derive_obligations("修改 calc.py，不要修改 probe.txt")
    kept = filter_obligations_for_scope(
        obligations, WriteScope(protected_paths=("probe.txt",))
    )

    assert {item.target for item in kept} == {"calc.py"}


def test_a_test_obligation_survives_a_read_only_scope() -> None:
    """Running an existing suite needs no write, so the ask stays."""

    from xenon.harness.intake import filter_obligations_for_scope
    from xenon.kernel.contracts import WriteScope

    obligations = derive_obligations("读 calc.py，然后跑 pytest 报告结果，不要改文件")
    kept = filter_obligations_for_scope(obligations, WriteScope(allows_write=False))

    assert [item.kind for item in kept] == [PropositionKind.TEST_PASSED]


def test_describing_a_regression_does_not_request_a_test_edit():
    from evals.execution_benchmark import CASES

    for case, source in (
        ("fix_bug", "math_utils.py"), ("multi_file", "pkg/calc.py"),
        ("rename_function", "utils.py"), ("two_bugs", "ops.py"),
    ):
        item = CASES[case]
        derived = derive_obligations(item.objective)
        assert [o.target for o in derived if o.kind is PropositionKind.TEST_PASSED] == [
            item.verify_cmd[3]
        ]
        assert [o.target for o in derived if o.kind is PropositionKind.FILE_CHANGED] == [source]
    for task in (
        "修复 fee.py，test_fee.py 期望返回 8。运行 pytest test_fee.py",
        "Fix fee.py, test_fee.py expects a fee of 8. Run pytest test_fee.py",
        "修复 fee.py 以通过 test_fee.py。",
    ):
        assert [(o.kind, o.target) for o in derive_obligations(task)] == [
            (PropositionKind.FILE_CHANGED, "fee.py"),
            (PropositionKind.TEST_PASSED, "test_fee.py"),
        ]


def test_the_next_action_cannot_erase_the_last_required_edit():
    for task in (
        "更新 a.py 和 b.py，运行 pytest test_a.py",
        "Update a.py and b.py, run pytest test_a.py",
        "修改 a.py、b.py，然后运行 pytest test_a.py",
    ):
        assert [(o.kind, o.target) for o in derive_obligations(task)] == [
            (PropositionKind.FILE_CHANGED, "a.py"),
            (PropositionKind.FILE_CHANGED, "b.py"),
            (PropositionKind.TEST_PASSED, "test_a.py"),
        ]
    for task in (
        "同时修改 fee.py 和 test_fee.py，运行 pytest test_fee.py",
        "修改 fee.py，更新 test_fee.py 的期望值，运行 pytest test_fee.py",
        "修改 fee.py，test_fee.py 期望 8。还要更新 test_fee.py。运行 pytest test_fee.py",
    ):
        assert [(o.kind, o.target) for o in derive_obligations(task)] == [
            (PropositionKind.FILE_CHANGED, "fee.py"),
            (PropositionKind.FILE_CHANGED, "test_fee.py"),
            (PropositionKind.TEST_PASSED, "test_fee.py"),
        ]
