"""#417: a failure reaches the model as a next step, not just an error string.

The point is usability, not verification: Xenon records the failure either way.
Without advice the agent repeated the same call until the loop detector killed
the turn (real dogfood: four identical ``read_file 需要 file_path`` calls).
"""

from __future__ import annotations

from tests.kernel.fakes import ScriptedStrategy, _runtime
from xenon.kernel.failure_advice import advice_for_failure


def test_a_missing_parameter_names_the_fix() -> None:
    advice = advice_for_failure(
        {"status": "failed", "error": "[exec_read] read_file 需要 file_path"}
    )

    assert "required parameter" in advice
    assert "finish" in advice, "offer the action that fits the intent"

    omitted = advice_for_failure(
        {"status": "failed", "error": "整文件写入预检失败：发现省略内容的占位注释"}
    )
    assert "edits" in omitted and "old_text" in omitted and "new_text" in omitted


def test_a_missing_path_points_at_search() -> None:
    advice = advice_for_failure({"status": "failed", "error": "文件不存在: a/b.py"})

    assert "does not exist" in advice
    assert "search" in advice.lower()


def test_a_directory_says_so() -> None:
    advice = advice_for_failure(
        {"status": "failed", "error": "这是一个目录，不是文件: D:/x"}
    )

    assert "directory" in advice


def test_an_os_permission_error_is_not_an_approval_problem() -> None:
    """The dogfood run read a directory, got Errno 13, and concluded that the
    sandbox had denied it — then asked the user for permission."""
    advice = advice_for_failure(
        {"status": "failed", "error": "PermissionError: [Errno 13] Permission denied"}
    )

    assert "not an approval issue" in advice


def test_a_workspace_fence_refusal_says_it_is_a_decision() -> None:
    advice = advice_for_failure(
        {"status": "failed", "error": "路径越界: D:/other/a.py 不在允许的目录"}
    )

    assert "ask the operator" in advice


def test_a_successful_receipt_gets_no_advice() -> None:
    assert advice_for_failure({"status": "ok"}) == ""


def test_an_unknown_failure_still_says_change_one_thing() -> None:
    advice = advice_for_failure({"status": "failed", "error": "weird internal thing"})

    assert "change one thing" in advice.lower()


def test_a_failed_test_run_says_edit_and_rerun_not_change_one_thing() -> None:
    """#461: a ``test_run`` receipt carries ``failed``/``tests_run``, not an
    ``error`` string, so it used to fall through to the generic advice.  The
    model then re-ran the same failing test unchanged until the repair budget
    died.  The advice must point at the source edit, not the tool."""
    advice = advice_for_failure(
        {
            "status": "failed",
            "effects": [
                {
                    "type": "test_run",
                    "failed": 2,
                    "passed": 2,
                    "tests_run": 4,
                    "exit_code": 1,
                    "target": "tests/test_external_audit_redact.py",
                }
            ],
        }
    )

    assert "test" in advice.lower()
    assert "edit" in advice.lower()
    assert "source" in advice.lower()
    assert "re-run" in advice.lower()
    assert "change one thing" not in advice.lower()


def test_a_failed_test_names_the_specific_exception_and_line() -> None:
    """#462: the generic "read the failing test's output" advice made the model
    re-run the same failing test; it never saw *which* line raised.  The advice
    must carry the exception and its file:line so the next edit is targeted."""
    advice = advice_for_failure(
        {
            "status": "failed",
            "error": (
                ">       workspace = workspace.resolve()\n"
                "E       AttributeError: 'NoneType' object has no attribute "
                "'resolve'\n"
                "xenon\\external.py:1160: AttributeError\n"
                "5 failed in 0.31s"
            ),
            "effects": [
                {"type": "test_run", "failed": 5, "tests_run": 5, "exit_code": 1}
            ],
        }
    )

    assert "AttributeError" in advice
    assert "resolve" in advice
    assert "external.py:1160" in advice


def test_advice_reaches_the_next_view_and_blocks_nothing() -> None:
    """The note is offered; the run continues; the failure is still recorded."""
    from xenon.kernel.contracts import Finish, TaskSpec
    from xenon.ledger.store import Ledger

    ledger = Ledger.in_memory("advice")
    runtime = _runtime(ledger)

    class _FailingGateway:
        def execute(self, call, services):
            from xenon.kernel.contracts import ReceiptStatus, ToolReceipt

            return ToolReceipt(
                receipt_id="r1",
                call_id="c1",
                task_id="advice",
                tool=call.spec_name,
                status=ReceiptStatus.FAILED,
                effects=(),
                declared_effects=(),
                error="[exec_read] read_file 需要 file_path",
            )

    runtime._gateway = _FailingGateway()
    from xenon.kernel.contracts import CallTool, Capability, ToolIntent

    result = runtime.run(
        TaskSpec(task_id="advice", objective="inspect", workspace="."),
        ScriptedStrategy(
            [
                CallTool(ToolIntent(capability=Capability.READ)),
                Finish("answered anyway"),
            ]
        ),
    )

    assert any("required parameter" in note for note in runtime._loop_notes), (
        "the next view must carry the advice"
    )
    # Advice does not stop the run: the model gets another turn and proposes
    # `Finish`.  (Whether that Finish is *delivered* is the verification
    # layer's decision — with no evidence, blocking it is correct.)
    assert result.metrics["steps"] >= 2, "the model must get a turn after a failure"


def test_refusals_are_counted_for_the_protocol_report() -> None:
    """#417: a pile of pre-dispatch refusals is a catalog problem, not a model
    problem, so it has to be countable."""
    from xenon.kernel.contracts import (
        CallTool,
        Capability,
        Finish,
        TaskSpec,
        ToolIntent,
    )
    from xenon.ledger.store import Ledger

    ledger = Ledger.in_memory("refusals")
    runtime = _runtime(ledger)
    runtime._catalog = type(
        "NoCatalog",
        (),
        {
            "specs": lambda self, profile="core": (),
            "bind": lambda self, intent: __import__(
                "xenon.kernel.contracts", fromlist=["ToolBinding"]
            ).ToolBinding(
                status=__import__(
                    "xenon.kernel.contracts", fromlist=["BindingStatus"]
                ).BindingStatus.UNRESOLVED,
                reason="no tool exposes capability read",
            ),
        },
    )()

    result = runtime.run(
        TaskSpec(task_id="refusals", objective="inspect", workspace="."),
        ScriptedStrategy(
            [
                CallTool(ToolIntent(capability=Capability.READ)),
                Finish("done"),
            ]
        ),
    )

    assert result.metrics["refusals"] >= 1
    assert runtime.status_snapshot()["refusal_total"] >= 1
    assert runtime.status_snapshot()["refusals"]


def test_a_write_without_a_verified_path_is_not_delivered(tmp_path):
    """#418: found by a real 11-receipt task on a repo with no commits.

    The tool reported ``fs_write`` with two paths and ``changed=false`` (the
    files were new, so there was nothing to diff against).  The finalizer only
    counted ``changed`` writes, saw zero paths, and delivered the run as
    ``verified`` — a claim with nothing behind it, which is the exact failure
    Xenon exists to catch.
    """
    from xenon.kernel.finalize import FinalizeGuard
    from xenon.ledger.events import EventKind, EventSource, effect_to_payload
    from xenon.ledger.store import Ledger

    ledger = Ledger.in_memory("declared")
    from xenon.kernel.contracts import FsWrite

    effect = FsWrite(
        paths=("calc.py", "test_calc.py"),
        hashes={"calc.py": "a", "test_calc.py": "b"},
        changed=False,
    )
    ledger.append(
        EventKind.TOOL_RECEIPT,
        EventSource.TOOL,
        {
            "receipt": {
                "receipt_id": "r1",
                "tool": "apply_patch",
                "status": "ok",
                "effects": [effect_to_payload(effect)],
            }
        },
    )

    decision = FinalizeGuard().check(
        ledger, workspace=tmp_path, since_seq=0
    )

    assert decision.accepted is False
    assert "reported as written" in decision.reason


def test_a_changed_write_is_still_delivered(tmp_path):
    from xenon.kernel.contracts import FsWrite
    from xenon.kernel.finalize import FinalizeGuard
    from xenon.ledger.events import EventKind, EventSource, effect_to_payload
    from xenon.ledger.store import Ledger

    ledger = Ledger.in_memory("changed")
    ledger.append(
        EventKind.TOOL_RECEIPT,
        EventSource.TOOL,
        {
            "receipt": {
                "receipt_id": "r2",
                "tool": "apply_patch",
                "status": "ok",
                "effects": [
                    effect_to_payload(
                        FsWrite(
                            paths=("calc.py",),
                            hashes={"calc.py": "a"},
                            changed=True,
                        )
                    )
                ],
            }
        },
    )

    decision = FinalizeGuard().check(ledger, workspace=tmp_path, since_seq=0)

    assert decision.accepted is True
    assert decision.verified_paths == ("calc.py",)


def test_a_boundary_refusal_points_at_request_escalation() -> None:
    """The kernel veto is a decision, and the model may ask for one call.

    A real run hit "read-only mode" twice, never asked, and delivered an
    unverified number; the user's report was "这里没有弹出授权".
    """
    advice = advice_for_failure({"status": "denied", "error": "read-only mode"})

    assert "request_escalation" in advice
    assert "not the tool" in advice


def test_a_command_precheck_refusal_is_not_a_missing_parameter() -> None:
    """Real ledger (repl-2e0eb8602d22): the refusal message ends with a hint
    about PowerShell variables, which matched the "missing parameter" rule and
    sent the model off to fix the wrong thing."""

    advice = advice_for_failure(
        {
            "status": "failed",
            "error": (
                "SecurityError: 命令包含未授权的 shell 变量/替换（未加引号的 "
                "$变量、$()、反引号、进程替换），为防止运行时拼装命令已拦截。"
                "命令工具不接受未加引号的 $变量；需要 PowerShell 变量或多步逻辑"
                '时用 `run_script(language="powershell")`。'
            ),
        }
    )

    assert "Nothing ran" in advice
    assert "run_script" in advice
    assert "required parameter" not in advice


def test_a_boundary_refusal_gets_run_level_advice() -> None:
    from xenon.kernel.failure_advice import advice_for_blocked_run

    assert "--permission" in advice_for_blocked_run("read-only mode")
    assert "--permission" in advice_for_blocked_run("只读模式")


def test_an_ordinary_veto_gets_no_run_level_advice() -> None:
    from xenon.kernel.failure_advice import advice_for_blocked_run

    assert advice_for_blocked_run("stalled: 180s without new information") == ""
    assert advice_for_blocked_run("") == ""


def test_a_run_failure_without_an_envelope_still_gets_one_sentence() -> None:
    from xenon.kernel.failure_advice import advice_for_run_failure

    assert "ledger" in advice_for_run_failure(None)
    assert "ledger" in advice_for_run_failure({})


def test_pytest_plugin_name_does_not_turn_an_assertion_into_a_timeout():
    receipt = {
        "status": "failed",
        "error": "plugins: timeout-2.4.0\nE       assert 6 == 5\ntest_add.py:4: AssertionError",
        "effects": [{"type": "test_run", "failed": 1, "tests_run": 1}],
    }
    advice = advice_for_failure(receipt)
    assert "edit" in advice and "timed out" not in advice
    assert "timed out" in advice_for_failure(dict(receipt, status="timeout"))
