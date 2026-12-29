import pytest

from xenon.repl.runtime_adapter import _write_scope_from_policy
from xenon.repl.turn_contract import build_turn_contract


@pytest.mark.parametrize(
    "text",
    [
        "英文禁止写入的作用域跨过句末句点，把下一句的 other 错当成了限制。",
        "禁止写入的作用域有误。",
        "“禁止写入”的作用域判断错误。",
    ],
)
def test_description(text):
    obj = f"请修复 xenon/repl/execution_policy.py。{text}运行 pytest，不要改测试来绕过，不要 push，不要创建 PR。"
    c = build_turn_contract(obj)
    assert c.allows_write
    scope = _write_scope_from_policy(c.to_execution_policy())
    assert scope.permits("xenon/repl/execution_policy.py")
    assert not scope.permits("tests/test_scopes.py")


@pytest.mark.parametrize(
    "stop",
    [
        "禁止写入",
        "禁止写入任何文件",
        "禁止写入的文件包括所有源码",
        "禁止写入的作用域是整个仓库",
        "Do not write files.",
        "请勿修改任何文件",
    ],
)
def test_authority(stop):
    obj = f"请修复 app.py。禁止写入的作用域有误。{stop}运行 pytest。"
    assert not build_turn_contract(obj).allows_write


@pytest.mark.parametrize(
    "text",
    [
        "禁止写入的作用域有误。请解释原因，不要改任何文件。",
        "只读检查“禁止写入”的作用域判断错误。",
        "请修复 app.py。禁止写入的作用域是整个目录。",
        "请修复 app.py。禁止写入的作用域有误。禁止写入任何文件。",
        "请修复 app.py。禁止写入的作用域有误但禁止写入任何文件。",
    ],
)
def test_scope_report_never_cancels_an_instruction(text):
    assert not build_turn_contract(text).allows_write
