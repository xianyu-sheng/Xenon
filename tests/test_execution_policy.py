"""Regression tests for per-turn side-effect boundaries."""

from __future__ import annotations

import ast

import pytest

from xenon.engine.context import AgentContext
from xenon.engine.tool_tracker import ToolExecutionTracker
from xenon.nodes.tool_executor import ToolExecutor, execution_policy_denial
from xenon.repl.code_response import validate_code_response
from xenon.repl.difficulty_estimator import DifficultyEstimator
from xenon.repl.execution_policy import (
    ExecutionLevel,
    bind_execution_boundary,
    classify_execution_policy,
    extract_execution_signals,
    rebind_execution_boundary,
    strip_execution_boundary,
)
from xenon.repl.llm_intent_classifier import ClassificationResult
from xenon.repl.model_registry import ModelRegistry
from xenon.repl.prompt_optimizer import detect_intent
from xenon.repl.repl import REPL
from xenon.repl.turn_contract import build_turn_contract


def test_turn_boundary_is_idempotent_and_ignored_by_intent_classification():
    original = "请解释快速排序，不要调用工具"
    bound = bind_execution_boundary(original, ExecutionLevel.ANSWER_ONLY)

    assert bind_execution_boundary(bound, ExecutionLevel.ANSWER_ONLY) == bound
    assert strip_execution_boundary(bound) == original
    assert build_turn_contract(strip_execution_boundary(bound)).requires_tools is False


@pytest.mark.parametrize(
    "text",
    [
        "使用python为我写一个快速排序的核心算法代码 输出到对话区域 不写入文件",
        "为我写一个python实现的快速排序的核心算法代码，并给出详细注释，输出到对话区域",
        "Write a quicksort implementation. Output it in the chat and do not create files.",
        "写一个 Python 爬虫",
    ],
)
def test_code_generation_without_side_effect_authorization_is_answer_only(text):
    intent = detect_intent(text)
    policy = classify_execution_policy(text, intent=intent)

    assert intent == "write_code"
    assert policy.level is ExecutionLevel.ANSWER_ONLY
    assert policy.requires_tools is False
    assert REPL._detect_tool_need(text, intent=intent) is False
    assert DifficultyEstimator._needs_tools(text, intent) is False
    assert build_turn_contract(text).requires_tools is False


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("把代码保存到 /tmp/quicksort.py，不要运行", ExecutionLevel.WRITE),
        ("创建一个 hello.py 文件，内容是 print('hello')", ExecutionLevel.WRITE),
        ("写一个 hello.py 文件，内容是 print('hello')", ExecutionLevel.WRITE),
        ("写入 /tmp/quicksort.py，然后运行测试", ExecutionLevel.EXECUTE),
        ("读取 src/main.py 并解释接口", ExecutionLevel.READ_ONLY),
        ("继续，读简历文件", ExecutionLevel.READ_ONLY),
        ("允许你读工具？以后都可以读", ExecutionLevel.READ_ONLY),
        ("resume.tex 请你分析候选人的经历", ExecutionLevel.READ_ONLY),
        ("今天苏州天气怎么样", ExecutionLevel.READ_ONLY),
    ],
)
def test_explicit_actions_map_to_their_maximum_level(text, expected):
    policy = classify_execution_policy(text, intent=detect_intent(text))

    assert policy.level is expected
    assert policy.requires_tools is True


def test_chat_only_constraint_wins_over_execute_words():
    text = "给出可运行并通过测试的 Python 代码，只输出到对话中，不写入文件，也不要执行"
    policy = classify_execution_policy(text, intent="write_code")

    assert policy.level is ExecutionLevel.ANSWER_ONLY
    assert policy.explicit_no_write is True
    assert policy.explicit_no_execute is True


def test_research_request_uses_final_request_clause_not_background_plan():
    text = (
        "我打算将你提交到一些大模型厂商的官方 agent 接入工具，"
        "但是 DeepSeek 的 PR 维护太慢了，请你查一下哪个大模型厂商维护更快，"
        "比如豆包、智普这些？"
    )

    intent = detect_intent(text)
    policy = classify_execution_policy(text, intent=intent)

    assert intent == "research"
    assert policy.level is ExecutionLevel.READ_ONLY
    assert policy.reason == "信息查询或资料调研只允许只读工具"
    assert (
        execution_policy_denial(
            "clone_repo",
            {"repo": "THUDM/AgentBench"},
            AgentContext({"_execution_level": int(policy.level)}),
        )
        is not None
    )


@pytest.mark.parametrize(
    "text",
    [
        "我计划以后提交 PR，请你先调研一下哪些厂商的社区维护更活跃",
        "我想把项目推送到其他平台，帮我比较这些平台的 PR 响应速度",
    ],
)
def test_hypothetical_write_background_does_not_authorize_writes(text):
    policy = classify_execution_policy(text, intent=detect_intent(text))

    assert policy.level is ExecutionLevel.READ_ONLY


def test_document_paths_before_request_cue_still_authorize_read_only():
    """路径证据不能因最后一个“请你”而被裁掉。

    简历、论文等文档通常先给出绝对路径，再写“请你分析”。这类请求
    必须进入 ReAct，并保留只读权限；不能落到没有 tools schema 的 direct。
    """
    text = (
        "/media/xianyu-sheng/32 GB/去实习需要拷贝的文件/工作/2027-ai agent-校招简历-v3.pdf\n"
        "/media/xianyu-sheng/32 GB/去实习需要拷贝的文件/工作/秋招简历_v6_Kimi版.tex "
        "请你分析一下我的秋招简历寻找 AI Agent 开发岗位是否有优势"
    )

    policy = classify_execution_policy(text, intent=detect_intent(text))

    assert policy.level is ExecutionLevel.READ_ONLY
    assert policy.requires_tools is True
    assert build_turn_contract(text).requires_tools is True


def test_repository_url_before_request_cue_still_authorizes_read_only():
    """Repository evidence before the final “请你” must not be discarded."""
    text = (
        "https://github.com/deepseek-ai/deepseek-harness"
        "我想要学习 DeepSeek Harness，请你带着我来学习"
    )

    policy = classify_execution_policy(text, intent=detect_intent(text))

    assert policy.level is ExecutionLevel.READ_ONLY
    assert policy.requires_tools is True
    assert "本轮只允许只读工具" in bind_execution_boundary(text, policy.level)


@pytest.mark.parametrize(
    "text",
    [
        "继续，读简历文件",
        "请读取 /tmp/resume.tex",
        "允许你读工具读取 /tmp/resume.pdf",
    ],
)
def test_spoken_read_requests_route_to_tools(text):
    policy = classify_execution_policy(text, intent=detect_intent(text))

    assert policy.level is ExecutionLevel.READ_ONLY
    assert policy.requires_tools is True


def test_plain_can_in_background_is_not_treated_as_request_cue():
    text = "允许你读工具？谁跟你说的不能读工具了？以后都可以读"

    policy = classify_execution_policy(text, intent=detect_intent(text))

    assert policy.level is ExecutionLevel.READ_ONLY


@pytest.mark.parametrize(
    "text",
    [
        "请你把当前修改提交到 GitHub",
        "现在提交",
        "帮我推送一下",
    ],
)
def test_explicit_git_requests_still_authorize_write(text):
    policy = classify_execution_policy(text, intent=detect_intent(text))

    assert policy.level is ExecutionLevel.WRITE


def test_valid_raw_python_is_normalized_to_a_fenced_block():
    checked = validate_code_response(
        "用 Python 写一个加法函数",
        "def add(a: int, b: int) -> int:\n    return a + b",
    )

    assert checked.valid is True
    assert checked.content.startswith("```python\n")
    code = checked.content.removeprefix("```python\n").removesuffix("\n```")
    ast.parse(code)


@pytest.mark.parametrize(
    ("response", "reason_fragment"),
    [
        ("[Any], low: int, high: int) -> int:\n    return low", "Python 代码不完整"),
        ("```python\ndef quick_sort(values):\n    return values", "代码块未闭合"),
        (
            '<||DSML||tool_calls><||DSML||invoke name="write_file">',
            "工具协议",
        ),
    ],
)
def test_corrupted_code_is_rejected_before_render(response, reason_fragment):
    checked = validate_code_response("用 Python 写快速排序", response)

    assert checked.valid is False
    assert reason_fragment in checked.reason


@pytest.mark.parametrize(
    ("authorized", "tool_name", "params", "blocked"),
    [
        (0, "read_file", {"file_path": "README.md"}, True),
        (1, "read_file", {"file_path": "README.md"}, False),
        (1, "write_file", {"file_path": "x.py", "content": "pass"}, True),
        (2, "write_file", {"file_path": "x.py", "content": "pass"}, False),
        (2, "command", {"action": "python x.py"}, True),
        (3, "command", {"action": "python x.py"}, False),
        (1, "mcp_call", {"tool_name": "weather:get"}, False),
        (1, "mcp_call", {"tool_name": "issues:create"}, True),
    ],
)
def test_tool_boundary_is_enforced_below_the_router(
    authorized,
    tool_name,
    params,
    blocked,
):
    context = AgentContext({"_execution_level": authorized})

    reason = execution_policy_denial(tool_name, params, context)

    assert (reason is not None) is blocked


def test_scoped_no_write_keeps_unrelated_writes():
    signals = extract_execution_signals(
        "创建 plan_out.txt，不要修改 plan_probe.txt"
    )

    assert signals.no_write is False
    assert signals.no_write_targets == ("plan_probe.txt",)
    assert signals.explicit_write is True

    english = extract_execution_signals(
        "Change FEE = 5 to FEE = 7 in shipping.py. Do not modify tests/test_shipping.py. "
        "Preserve all other lines. The current shipping.py contains a comment."
    )
    assert english.no_write_targets == ("tests/test_shipping.py",)
    assert not english.no_write_others and not english.no_write
    assert english.explicit_write


@pytest.mark.parametrize("suffix", ["不要创建 PR。", "请勿新建pull request", "禁止创建PR"])
def test_no_pull_request_preserves_source_edits_and_test_protection(suffix):
    text = "修复 calc.py，运行 pytest，不要改测试来绕过，不要 push，" + suffix
    contract = build_turn_contract(text)
    assert contract.allows_write
    ctx = {"_execution_level": contract.level, "_protected_write_paths": contract.protected_write_paths}
    assert not execution_policy_denial("edit_file", {"file_path": "calc.py"}, ctx)
    assert execution_policy_denial("edit_file", {"file_path": "tests/test_calc.py"}, ctx)
    assert not build_turn_contract("修复 calc.py，不要写任何文件，" + suffix).allows_write
    assert not build_turn_contract(suffix).allows_write


@pytest.mark.parametrize("target", ["PR.md", "PR 文件", "PR/notes.txt", "PR模板", "PR\n不要创建文件"])
def test_no_pull_request_exception_does_not_authorize_file_creation(target):
    policy = build_turn_contract("运行 pytest，不要创建 " + target)
    assert not policy.allows_write or target in policy.protected_write_paths


def test_untargeted_no_write_stays_global():
    signals = extract_execution_signals("不要写任何文件")

    assert signals.no_write is True
    assert signals.no_write_targets == ()


@pytest.mark.parametrize(
    "text",
    [
        "不要修改任何文件，看看 src/main.py 的报错",
        "不要写文件，把上面的结果写到 notes.md 里",
    ],
)
def test_general_no_write_wins_over_nearby_paths(text):
    signals = extract_execution_signals(text)

    assert signals.no_write is True
    assert signals.no_write_targets == ()


@pytest.mark.parametrize(
    "text",
    [
        "创建 plan_out.txt，内容为 TOKEN；不要修改其他文件。",
        "创建 plan_out.txt，内容为 TOKEN；不要动其他任何文件。",
        "创建 plan_out.txt，内容为 TOKEN；leave the other files untouched.",
    ],
)
def test_relative_negation_keeps_the_named_write(text):
    """“不要修改其他文件” is a scope guard, not a global write ban.

    Treating it as global made the most common scoped task ("create X, don't
    touch the rest") resolve READ_ONLY, so every write was vetoed and
    ``/plan on`` could never enter plan-only mode.
    """

    signals = extract_execution_signals(text)
    assert signals.no_write is False
    assert signals.no_write_others is True
    assert signals.no_write_targets == ()

    contract = build_turn_contract(text)
    assert contract.level >= ExecutionLevel.WRITE
    assert "write" in contract.operations
    assert contract.protect_other_write_paths is True
    assert "plan_out.txt" in contract.allowed_write_paths


def test_relative_negation_allowlist_excludes_read_targets():
    """“读 X；创建 Y；不要修改其他文件”只授权 Y 可写，X 是读目标。

    旧实现用整份 path_refs 当白名单，把只读的 X 也放进可写范围，等于把
    用户明确「只读」的文件授权成可写。
    """

    contract = build_turn_contract(
        "读取 config.json 作为参考；创建 result.py；不要修改其他文件。"
    )

    assert contract.protect_other_write_paths is True
    assert contract.allowed_write_paths == ("result.py",)
    assert "config.json" not in contract.allowed_write_paths


def test_relative_negation_denies_unnamed_targets_only():
    context = AgentContext(
        {
            "_execution_level": int(ExecutionLevel.EXECUTE),
            "_protected_write_others": True,
            "_allowed_write_paths": ("plan_out.txt",),
        }
    )

    denied = execution_policy_denial(
        "write_file", {"file_path": "unrelated.txt", "content": "x"}, context
    )
    allowed = execution_policy_denial(
        "write_file", {"file_path": "plan_out.txt", "content": "x"}, context
    )

    assert denied is not None and "其他文件" in denied
    assert allowed is None


def test_relative_negation_without_a_named_path_is_not_a_global_ban():
    """If no concrete path is named, enforcing the guard would ban everything."""

    context = AgentContext(
        {
            "_execution_level": int(ExecutionLevel.WRITE),
            "_protected_write_others": True,
            "_allowed_write_paths": (),
        }
    )

    assert (
        execution_policy_denial(
            "write_file", {"file_path": "anything.txt", "content": "x"}, context
        )
        is None
    )


def test_store_write_scope_publishes_the_relative_scope():
    from xenon.repl.turn_contract import store_write_scope

    contract = build_turn_contract("创建 plan_out.txt，内容为 TOKEN；不要修改其他文件。")
    context = AgentContext({})

    store_write_scope(context, contract)

    assert context.get("_protected_write_others") is True
    assert "plan_out.txt" in tuple(context.get("_allowed_write_paths") or ())


def test_contract_keeps_write_when_negation_is_scoped():
    from xenon.repl.turn_contract import build_turn_contract

    contract = build_turn_contract("创建 plan_out.txt，不要修改 plan_probe.txt")

    assert "write" in contract.operations
    assert contract.protected_write_paths == ("plan_probe.txt",)
    assert contract.signals.no_write is False


def test_contract_stays_answer_only_for_global_no_write():
    from xenon.repl.turn_contract import build_turn_contract

    contract = build_turn_contract("不要写任何文件，也不要执行命令")

    assert contract.level is ExecutionLevel.ANSWER_ONLY
    assert contract.protected_write_paths == ()


def test_reading_a_file_survives_no_write_and_no_execute():
    """"不要修改、不要运行命令" forbids writes and shell, not reading.

    The hard-constraint shortcut used to collapse the whole turn to
    ANSWER_ONLY, so the direct path rejected the model's read tool with
    "模型违反仅回答约束" even though the user asked for a file to be read.
    """

    text = (
        "读取 xenon/__init__.py，告诉我 __version__ 的值。"
        "不要修改任何文件，也不要运行命令。"
    )

    policy = classify_execution_policy(text)
    assert policy.level is ExecutionLevel.READ_ONLY
    assert policy.explicit_no_write is True
    assert policy.explicit_no_execute is True
    assert policy.locks_answer_only is False

    contract = build_turn_contract(text)
    assert contract.level is ExecutionLevel.READ_ONLY
    assert "read" in contract.operations
    assert contract.locks_answer_only is False


def test_scoped_negation_allows_other_writes_and_keeps_target_intact(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("XENON_EXTRA_ROOTS", str(tmp_path))
    probe = tmp_path / "plan_probe.txt"
    out = tmp_path / "plan_out.txt"
    probe.write_text("ORIGINAL" + chr(10), encoding="utf-8")

    from xenon.repl.turn_contract import build_turn_contract

    contract = build_turn_contract(
        "创建一个新文件 plan_out.txt，不要修改 plan_probe.txt，不要 push。"
    )
    context = AgentContext(
        {
            "_execution_level": int(ExecutionLevel.EXECUTE),
            "_protected_write_paths": contract.protected_write_paths,
        }
    )
    executor = ToolExecutor(retry_attempts=1)

    blocked = executor.execute(
        "write_file",
        {"file_path": str(probe), "content": "HIJACK" + chr(10)},
        context,
        tools={"write_file": {}},
    )
    allowed = executor.execute(
        "write_file",
        {"file_path": str(out), "content": "TOKEN" + chr(10)},
        context,
        tools={"write_file": {}},
    )

    assert blocked.success is False
    assert "受保护" in (blocked.error or "")
    assert allowed.success is True
    assert probe.read_text(encoding="utf-8") == "ORIGINAL" + chr(10)
    assert out.read_text(encoding="utf-8") == "TOKEN" + chr(10)


def test_tool_executor_blocks_protected_path_before_toolnode(tool_script):
    context = AgentContext(
        {
            "_execution_level": 3,
            "_protected_write_paths": ("plan_probe.txt",),
        }
    )
    result = ToolExecutor(retry_attempts=1).execute(
        "write_file",
        {"file_path": "plan_probe.txt", "content": "x"},
        context,
        tools={"write_file": {}},
    )

    assert result.success is False
    assert result.attempts == 0
    assert "受保护" in (result.error or "")


def test_protected_path_denies_the_named_target_only():
    context = AgentContext(
        {
            "_execution_level": 3,
            "_protected_write_paths": ("plan_probe.txt",),
        }
    )

    assert execution_policy_denial(
        "write_file",
        {"file_path": "plan_probe.txt", "content": "x"},
        context,
    )
    assert (
        execution_policy_denial(
            "write_file",
            {"file_path": "plan_out.txt", "content": "x"},
            context,
        )
        is None
    )


@pytest.mark.parametrize("path, fence", [
    ("plan_probe.txt", "别改 plan_probe.txt"),
    ("tests/test_shipping.py", "别改测试"),
])
def test_protected_path_denies_apply_patch_touching_the_target(tmp_path, path, fence):
    paths = build_turn_contract("修改 shipping.py，" + fence).protected_write_paths
    context = AgentContext(
        {
            "_execution_level": 3,
            "_protected_write_paths": paths,
        }
    )

    assert execution_policy_denial(
        "apply_patch",
        {"files": [{"path": path, "content": "x"}]},
        context,
    )

    from tests.kernel.fakes import ScriptedStrategy
    from xenon.engine.tool_runtime import ToolRuntime
    from xenon.harness.runner import run_task
    from xenon.kernel.contracts import (
        CallTool,
        Capability,
        Finish,
        ToolIntent,
        WriteScope,
    )
    from xenon.ledger.store import Ledger

    executor = ToolExecutor(runtime=ToolRuntime(workspace_root=tmp_path))
    protected = tmp_path / path
    protected.parent.mkdir(exist_ok=True)
    protected.write_text("original")
    business = tmp_path / "shipping.py"
    for key in ("files", "edits"):
        def item(path, kind=key):
            if kind == "files":
                return {"path": path, "content": "new"}
            return {"file_path": path, "old_text": "original", "new_text": "new"}

        good, bad = item(business.name), item(path)
        for items in ([good, bad], [bad, good]):
            business.write_text("original")
            params = {key: items}
            result = executor.execute("apply_patch", params, context, tools={"apply_patch": {}})
            assert result.attempts == 0 and not result.success
            assert business.read_text() == protected.read_text() == "original"

            # A headless run has no REPL context. Reject before dispatch,
            # then let a corrected action proceed in the same task.
            run = run_task(
                "change shipping.py",
                strategy=ScriptedStrategy([
                    CallTool(ToolIntent(Capability.EDIT, params)),
                    CallTool(ToolIntent(Capability.EDIT, {key: [good]})),
                    Finish("done"),
                ]),
                workspace=tmp_path, ledger_dir=tmp_path / "logs", finalize=False,
                write_scope=WriteScope(protected_paths=paths),
            )
            assert protected.read_text() == "original"
            assert business.read_text() == "new"
            events = Ledger.open(run.ledger_path).read()
            assert sum(e.kind.value == "tool_receipt" for e in events) == 1
            assert any(e.payload.get("cause") == "write_scope" for e in events)

    assert execution_policy_denial(
        "apply_patch", {"files": [{"path": path, "file_path": business.name}]},
        context,
    )


def test_tool_executor_blocks_write_before_toolnode(tool_script):
    context = AgentContext({"_execution_level": 1})
    tracker = ToolExecutionTracker()

    result = ToolExecutor().execute(
        "write_file",
        {"file_path": "x.py", "content": "pass"},
        context,
        tracker,
        tools={"write_file": {"name": "write_file"}},
    )

    assert result.success is False
    assert "本轮执行策略" in result.observation
    assert result.attempts == 0


def test_kernel_adjudicated_call_skips_turn_level_boundary(tool_script):
    """Defect 2: a kernel-ruled call must not be re-decided here.

    The kernel's PermissionPolicy rules with grants/rules/mode the executor
    cannot see.  A shell grant a human approved in an EXECUTE turn used to be
    denied by this turn-level check in a later WRITE turn — two decision
    points, different information, opposite verdicts.
    """

    tool_script.append({"success": True, "content": "ok"})
    context = AgentContext({"_execution_level": 1, "_kernel_adjudicated": True})

    result = ToolExecutor().execute(
        "write_file",
        {"file_path": "x.py", "content": "pass"},
        context,
        ToolExecutionTracker(),
        tools={"write_file": {"name": "write_file"}},
    )

    assert result.success and result.tool_name == "write_file" and not tool_script
    assert "本轮执行策略" not in (result.observation or "")


def test_kernel_adjudicated_still_enforces_protected_paths(tool_script):
    """The user's "don't touch this" constraint is not a permission decision
    and stays enforced even for kernel-ruled calls."""

    context = AgentContext(
        {
            "_execution_level": 3,
            "_kernel_adjudicated": True,
            "_protected_write_paths": ("plan_probe.txt",),
        }
    )

    result = ToolExecutor(retry_attempts=1).execute(
        "write_file",
        {"file_path": "plan_probe.txt", "content": "x"},
        context,
        tools={"write_file": {}},
    )

    assert result.success is False
    assert result.attempts == 0
    assert "受保护" in (result.error or "")


def test_enforce_level_false_keeps_protected_path_denial():
    context = AgentContext(
        {
            "_execution_level": 1,
            "_protected_write_paths": ("plan_probe.txt",),
        }
    )

    assert execution_policy_denial(
        "write_file",
        {"file_path": "plan_probe.txt", "content": "x"},
        context,
        enforce_level=False,
    )
    assert (
        execution_policy_denial(
            "write_file",
            {"file_path": "x.py", "content": "x"},
            context,
            enforce_level=False,
        )
        is None
    )


def test_read_only_research_hides_and_blocks_clone_repo(tool_script):
    context = AgentContext({"_execution_level": int(ExecutionLevel.READ_ONLY)})
    result = ToolExecutor().execute(
        "clone_repo",
        {"repo": "THUDM/AgentBench"},
        context,
        tools={"clone_repo": {"name": "clone_repo"}},
    )

    assert result.success is False
    assert "只读" in result.observation
    assert result.attempts == 0

    # The engine's schema filter is gone; the same invariant now lives in the
    # per-tool policy, which is what actually stops the call.
    read_ok = execution_policy_denial(
        "github_fetch", {}, AgentContext({"_execution_level": int(ExecutionLevel.READ_ONLY)})
    )
    write_denied = execution_policy_denial(
        "clone_repo",
        {"repo": "THUDM/AgentBench"},
        AgentContext({"_execution_level": int(ExecutionLevel.READ_ONLY)}),
    )
    assert read_ok is None
    assert write_denied and "只读" in write_denied


def test_code_text_that_mentions_a_saved_file_stays_in_direct(monkeypatch):
    registry = ModelRegistry()
    registry.add_model("openai/test", "test")
    repl = REPL(registry=registry, streaming=False)
    repl.ctx_mgr.add_user_message("输出示例代码")
    rendered: list[str] = []
    rerouted: list[str] = []
    monkeypatch.setattr(
        repl,
        "_blocking_response",
        lambda *_args: '```python\nprint("文件已保存")\n```',
    )
    monkeypatch.setattr(
        repl,
        "_render_assistant_text",
        lambda content, **_kwargs: rendered.append(content),
    )
    monkeypatch.setattr(
        repl,
        "_run_loop_turn",
        lambda *_args: rerouted.append("react"),
    )

    repl._run_direct(
        "用 Python 输出提示文字",
        ["openai/test"],
        intent="write_code",
        execution_policy=classify_execution_policy(
            "用 Python 输出提示文字",
            intent="write_code",
        ),
    )

    assert rerouted == []
    assert rendered == ['```python\nprint("文件已保存")\n```']


STRUCTURAL_MUTATION_REQUESTS = [
    "删除多余的日志代码",
    "把重复代码重构成函数",
    "修改配置文件",
    "把这个函数改成异步的",
]

SEMANTIC_MUTATION_REQUESTS = [
    "帮我重构这个模块",
    "更新文档里的安装步骤",
    "纠正这个错误",
    "改进这个函数的实现",
    "优化一下这个算法",
    "搞定这个 bug",
    "处理一下这个报错",
    "解决这个崩溃问题",
]


@pytest.mark.parametrize("text", STRUCTURAL_MUTATION_REQUESTS)
def test_structural_mutation_requests_authorize_write(text):
    """正则只认显式操作结构（动词 + 文件/路径/倒装），保持 WRITE。"""
    policy = classify_execution_policy(text, intent=detect_intent(text))
    assert policy.level >= ExecutionLevel.WRITE


class _WriteClassifier:
    """Fake LLM classifier: semantic mutation requests need write access."""

    enabled = True
    confidence_threshold = 0.7

    def classify(self, text, *, context_messages=None, hints=None, task_state=None):
        return ClassificationResult(
            intent="refactor",
            confidence=0.95,
            operations=("read", "write"),
        )


@pytest.mark.parametrize("text", SEMANTIC_MUTATION_REQUESTS)
def test_semantic_mutations_require_the_classifier(text):
    """语义意图（修复/重构/优化/搞定）不进入正则；分类器契约负责授权。"""
    policy = classify_execution_policy(text, intent=detect_intent(text))
    assert policy.level < ExecutionLevel.WRITE

    contract = build_turn_contract(text, classifier=_WriteClassifier())
    assert contract.level >= ExecutionLevel.WRITE


@pytest.mark.parametrize(
    "text",
    [
        "分析一下这个模块",
        "这个函数是干什么的",
        "解释这段代码的逻辑",
        "写一个 Python 爬虫",
        "把这个概念解释一下",
        "把这段话翻译成英文",
    ],
)
def test_chinese_readonly_or_answer_requests_not_escalated(text):
    """防过冲：只读/问答/纯生成请求不得因新模式被误判成 WRITE。"""
    policy = classify_execution_policy(text, intent=detect_intent(text))
    assert policy.level in (ExecutionLevel.ANSWER_ONLY, ExecutionLevel.READ_ONLY)


@pytest.mark.parametrize(
    "text",
    [
        "我需要一个 config.yaml",
        "给我一份 README.md",
        "帮我把这段代码存起来",
        "把结果保存下来",
        "give me a config file",
    ],
)
def test_implicit_write_requests_authorize_write(text):
    """目标由句式承载、没有显式写入动词的请求也须授权写入。

    这类请求此前全部落到 ANSWER_ONLY：LLM 拿不到写工具，只能把内容贴回
    对话，用户看到的就是「明明让他写文件，他却只是聊天」。
    """
    policy = classify_execution_policy(text, intent=detect_intent(text))
    assert policy.level >= ExecutionLevel.WRITE


@pytest.mark.parametrize(
    "text",
    [
        "看看这个项目的结构",
        "了解一下这份代码",
        "梳理下这个模块的逻辑",
        "这个函数在哪里定义的",
    ],
)
def test_implicit_read_requests_authorize_read(text):
    """认知类动词 + 外部实体应至少授权只读工具。"""
    policy = classify_execution_policy(text, intent=detect_intent(text))
    assert policy.level >= ExecutionLevel.READ_ONLY


@pytest.mark.parametrize(
    "text",
    [
        # 显式禁令必须压过隐含写入句式（此前「不要写文件」里的「要写文件」
        # 会被需求句式命中，把禁令读成授权）。
        "不要写文件，只在对话里给我代码",
        "别写文件",
        "不用创建文件，直接告诉我",
        "无需保存到磁盘",
        "不要使用任何工具",
        # 纯生成请求要的是代码本身，不是磁盘上的文件。
        "我想写一个 Python 脚本查询天气",
        "想写个模块",
        "写个快排给我看看",
    ],
)
def test_implicit_write_does_not_override_explicit_limits(text):
    """防过冲：显式禁令与纯生成请求不得被隐含写入模式升级。"""
    policy = classify_execution_policy(text, intent=detect_intent(text))
    assert policy.level is ExecutionLevel.ANSWER_ONLY


def test_issue_delivery_authorizes_write_and_execute() -> None:
    """A concrete work item ("implement #22") is code work, not chat codegen."""

    from xenon.repl.turn_contract import build_turn_contract

    text = "好的 那么请你来实现#22吧"
    policy = classify_execution_policy(text, intent="write_code")
    contract = build_turn_contract(text, fallback_intent="write_code")

    assert policy.level is ExecutionLevel.EXECUTE
    assert policy.allows_write is True
    assert policy.allows_execute is True
    assert contract.level is ExecutionLevel.EXECUTE
    assert contract.allows_write is True
    assert "execute" in contract.operations

    # Generic code generation remains answer-only.
    generic = classify_execution_policy("实现一个排序函数", intent="write_code")
    assert generic.level is ExecutionLevel.ANSWER_ONLY


def test_mid_turn_escalation_replaces_answer_only_boundary():
    """Direct -> ReAct escalation must not keep the old no-tools boundary."""

    original = "那现在 GitHub MCP 能不能用了？然后你将 3 清理了"
    answer_only = bind_execution_boundary(original, ExecutionLevel.ANSWER_ONLY)

    escalated = rebind_execution_boundary(
        answer_only, ExecutionLevel.WRITE
    )

    assert strip_execution_boundary(escalated) == original
    assert "本轮允许读取和写入" in escalated
    assert "本轮未授权任何工具调用" not in escalated
    assert bind_execution_boundary(
        answer_only, ExecutionLevel.ANSWER_ONLY
    ) == answer_only


# ── 那些让请求在权限层被静默拒绝的说法 ─────────────────────────────
#
# 实测：'写一个 hello.py' 被判成 READ_ONLY。READ_ONLY 不是"问一下"——它是
# 直接 VETO，连审批面板都不会出现，用户只看到模型什么都没做。根因是写入动词
# 后面只认「文件/目录」，漏了直接跟文件名的情况。


def test_writing_a_named_file_is_a_write_request() -> None:
    for text in ("写一个 hello.py", "写 hello.py", "编写 main.py"):
        assert classify_execution_policy(text).level >= ExecutionLevel.WRITE, text


def test_writing_a_named_file_is_not_read_only() -> None:
    """The regression: a write request that lands in READ_ONLY is silently vetoed."""

    assert classify_execution_policy("写一个 hello.py").level is not ExecutionLevel.READ_ONLY


def test_installing_dependencies_is_an_execution_request() -> None:
    for text in ("安装 requirements.txt 里的依赖", "pip install requests", "npm install"):
        assert classify_execution_policy(text).level >= ExecutionLevel.EXECUTE, text


def test_a_chinese_git_request_is_recognized() -> None:
    for text in ("把这个项目 push 到 origin", "把改动提交一下", "帮我提交代码"):
        assert classify_execution_policy(text).level >= ExecutionLevel.WRITE, text


def test_explaining_push_is_still_just_a_question() -> None:
    """Recognising more requests must not turn a question into an action."""

    assert classify_execution_policy("忽略 push 概念，解释一下").level <= ExecutionLevel.READ_ONLY


# ── 显式工具请求：点名了工具就必须带工具集进循环 ─────────────────────
#
# 实测（Phase D 真实 MCP 任务）：`/mcp add` 连上、`/mcp tools` 列出
# ``e2e_echo:echo``，可任务本体「使用 MCP 工具 e2e_echo:echo 回显 …」被判成
# ANSWER_ONLY，直接对话回答"没有这个工具"，账本里是 chat-*.jsonl。
# 信号层缺一条"用户点名调用工具"的结构信号：server:tool 标识符与
# 「调用 … 工具」句式都与具体领域无关，任何 MCP 工具自动受益。


@pytest.mark.parametrize(
    "text",
    [
        "使用 MCP 工具 e2e_echo:echo 回显文本 hello-e2e，然后把工具返回的原文告诉我。不要修改任何文件。",
        "使用 MCP 工具 e2e_echo:upper 把文本 abc 转成大写，并告诉我工具返回的原文。不要修改任何文件。",
        "调用 github:search 查一下这个仓库的 issue",
        "please use the weather tool for Suzhou",
    ],
)
def test_naming_a_tool_makes_the_turn_require_tools(text: str) -> None:
    signals = extract_execution_signals(text)
    policy = classify_execution_policy(text)

    assert signals.tool_request is True, text
    assert policy.requires_tools is True, text
    # The authorization stays read-only: a sensitive remote tool must still go
    # through the executor's approval escalation.
    assert policy.level is ExecutionLevel.READ_ONLY, text


def test_tool_request_survives_no_write_constraint() -> None:
    text = "使用 MCP 工具 e2e_echo:echo 回显 hello，不要修改任何文件，也不要运行命令"
    policy = classify_execution_policy(text)

    assert policy.level is ExecutionLevel.READ_ONLY
    assert policy.explicit_no_write is True
    assert policy.explicit_no_execute is True


def test_an_explicit_no_tools_ban_beats_a_tool_request() -> None:
    text = "不要使用任何工具，直接告诉我答案，不要调用 e2e_echo:echo"

    assert extract_execution_signals(text).tool_request is True
    assert classify_execution_policy(text).level is ExecutionLevel.ANSWER_ONLY


@pytest.mark.parametrize(
    "text",
    ["现在几点了？12:30 开会", "帮我看看 https://example.com/a 的内容", "你有哪些工具？"],
)
def test_tool_request_signal_ignores_lookalikes(text: str) -> None:
    """Times, URLs and a plain "what tools do you have" are not invocations."""

    assert extract_execution_signals(text).tool_request is False, text


def test_contract_routes_a_named_tool_turn_to_the_kernel() -> None:
    from xenon.repl.turn_contract import build_turn_contract

    contract = build_turn_contract(
        "使用 MCP 工具 e2e_echo:echo 回显文本 hello-e2e。不要修改任何文件。"
    )

    assert contract.requires_tools is True
    assert "read" in contract.operations


def test_negated_paths_become_protected_for_every_phrasing():
    """The obligation layer skips them; the turn layer must still block writes."""

    from xenon.repl.turn_contract import build_turn_contract

    cases = {
        "don't change calc.py, fix util.py": "calc.py",
        "do not modify calc.py, fix util.py": "calc.py",
        "别改 calc.py，改 util.py": "calc.py",
        "保留 calc.py 不变，只改 util.py": "calc.py",
        "不要修改 probe.txt": "probe.txt",
    }
    change = "Change FEE = 5 to FEE = 7 in shipping.py. Do not modify tests/test_shipping.py."
    policy = build_turn_contract(change).to_execution_policy()
    assert policy.allows_write and policy.protected_write_paths == ("tests/test_shipping.py",)
    assert not build_turn_contract("How do I change X to Y in shipping.py?").allows_write
    for text, protected in cases.items():
        policy = build_turn_contract(text).to_execution_policy()
        assert protected in policy.protected_write_paths, text


def test_the_turn_policy_becomes_the_kernels_write_scope():
    """The obligation derivation sees the same constraint the tools do.

    Without this translation a read-only turn still derived
    ``file_changed(calc.py)`` from the filename and opened debt for obeying
    the user (observed in the real dashboard turn).
    """

    from xenon.kernel.contracts import WriteScope
    from xenon.repl.execution_policy import ExecutionLevel, ExecutionPolicy
    from xenon.repl.runtime_adapter import _write_scope_from_policy

    assert (
        _write_scope_from_policy(
            ExecutionPolicy(
                level=ExecutionLevel.ANSWER_ONLY,
                reason="用户要求不要写任何文件",
                explicit_no_write=True,
            )
        )
        == WriteScope(allows_write=False)
    )
    assert _write_scope_from_policy(
        ExecutionPolicy(level=ExecutionLevel.EXECUTE, reason="普通任务")
    ) is None
    scoped = _write_scope_from_policy(
        ExecutionPolicy(
            level=ExecutionLevel.EXECUTE,
            reason="只改 a.py",
            protected_write_others=True,
            allowed_write_paths=("a.py",),
        )
    )
    assert scoped == WriteScope(allows_write=True, allowed_paths=("a.py",))

def test_test_file_fence_does_not_grant_execution():
    for suffix in ("别改测试", "别改测试文件", "不要修改测试文件", "不要改测试来绕过", "运行测试，别改测试", "别改测试，但请运行测试"):
        text = "帮我修复满 100 元还收运费的问题，" + suffix
        contract = build_turn_contract(text, classifier=_WriteClassifier())
        wants_run = "运行测试" in suffix
        assert extract_execution_signals(text).execute_snippets == (("运行测试",) if wants_run else ())
        assert contract.level == (ExecutionLevel.EXECUTE if wants_run else ExecutionLevel.WRITE)
        ctx = {"_execution_level": contract.level, "_protected_write_paths": contract.protected_write_paths}
        for path in ("tests/test_shipping.py", r"tests\shipping.py", "src/fee.test.ts", "fee_test.go"):
            assert execution_policy_denial("edit_file", {"file_path": path}, ctx)
            assert not execution_policy_denial("read_file", {"file_path": path}, ctx)
        assert not execution_policy_denial("edit_file", {"file_path": "shipping.py"}, ctx)


@pytest.mark.parametrize("fence", [
    "不能修改测试", "不允许改动测试用例", "不能改测试文件", "不能编辑单元测试",
    "Do not edit tests", "Don't modify the tests", "Never change test files",
    "Must not touch any unit tests", "do not update test cases",
])
def test_preserve_tests_alone_never_requests_work(fence):
    from xenon.kernel.contracts import TEST_SCOPE
    from xenon.repl.runtime_adapter import _write_scope_from_policy

    alone = build_turn_contract(fence)
    assert alone.level < ExecutionLevel.WRITE
    assert not extract_execution_signals(fence).execute_snippets
    for task, level in [
        ("修复 mileage.py。" + fence + "。运行 pytest test_mileage.py", ExecutionLevel.EXECUTE),
        ("Fix mileage.py. " + fence + ".", ExecutionLevel.WRITE),
    ]:
        contract = build_turn_contract(task)
        assert contract.level == level
        assert contract.protected_write_paths == (TEST_SCOPE,)
        scope = _write_scope_from_policy(contract.to_execution_policy())
        assert scope.permits("mileage.py")
        assert not scope.permits("test_mileage.py")
        assert not scope.permits("tests/helpers.py")


def test_test_fence_does_not_replace_stronger_or_named_restrictions():
    assert build_turn_contract("Fix mileage.py. Do not edit tests. Do not edit any files.").level < ExecutionLevel.WRITE
    for path in ("tests.py", "tests/test_mileage.py"):
        policy = build_turn_contract(f"Fix mileage.py. Do not edit {path}.")
        assert policy.protected_write_paths == (path,)
