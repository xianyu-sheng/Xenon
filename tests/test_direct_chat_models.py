"""``-m`` accepts a registry alias; the provider layer needs provider/model."""

from __future__ import annotations

import types

from xenon.repl.direct_chat import DirectChatMixin


class _Registry:
    def __init__(self) -> None:
        self.models = {
            "deepseek-v4-pro": types.SimpleNamespace(
                model_id="deepseek/deepseek-v4-pro"
            ),
        }

    def get_model(self, alias: str):
        return self.models.get(alias)


def test_an_alias_is_mapped_to_the_canonical_model_id() -> None:
    repl = types.SimpleNamespace(registry=_Registry())

    assert DirectChatMixin._canonical_model_ids(
        repl, ["deepseek-v4-pro"]
    ) == ["deepseek/deepseek-v4-pro"]


def test_unknown_ids_are_left_untouched() -> None:
    repl = types.SimpleNamespace(registry=_Registry())

    assert DirectChatMixin._canonical_model_ids(
        repl, ["openai/gpt-x", "bare-name"]
    ) == ["openai/gpt-x", "bare-name"]


def test_empty_model_list_closes_the_turn_with_a_setup_hint() -> None:
    from unittest.mock import Mock

    repl = Mock(spec=DirectChatMixin)
    repl._canonical_model_ids.return_value = []
    repl._turn_cancel_requested.return_value = False
    repl._has_mcp_tools = Mock(return_value=False)
    repl.agent_context = {}
    repl.ctx_mgr = Mock()
    repl._failed_models = set()
    repl._record_engine_error = Mock()
    policy = types.SimpleNamespace(level=0, reason="chat", requires_tools=False)
    result = DirectChatMixin._run_direct(repl, "你好", [], execution_policy=policy)
    assert "/setup" in result.error and "/model" in result.error
    assert "None" not in result.error
    repl._record_engine_error.assert_called_once_with(result.error, None)
