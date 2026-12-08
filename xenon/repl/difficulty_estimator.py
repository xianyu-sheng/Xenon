"""
v0.4.0: Task difficulty estimator.

Extends detect_intent's 11-category regex classifier with
quantitative complexity scoring. Outputs TaskProfile for AutoRouter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class TaskProfile:
    """Task profile used by AutoRouter for model selection."""

    intent: str | None = None
    complexity: float = 0.3
    requires_reasoning: bool = False
    requires_code_generation: bool = False
    requires_tools: bool = False
    requires_long_context: bool = False
    estimated_tokens: int = 0
    expects_streaming: bool = True


class DifficultyEstimator:
    """Analyzes user input and produces a TaskProfile."""

    def estimate(
        self,
        user_input: str,
        context_messages: list[dict] | None = None,
        *,
        intent: str | None = None,
        requires_tools: bool | None = None,
    ) -> TaskProfile:
        context = context_messages or []
        if intent is None:
            intent = self._detect_intent(user_input)
        complexity = self._measure_complexity(user_input, intent)
        if requires_tools is None:
            requires_tools = self._needs_tools(user_input, intent)
        requires_code = intent in (
            "write_code",
            "convert",
            "refactor",
            "debug",
            "write_test",
        )
        requires_reasoning = intent in (
            "debug",
            "design",
            "refactor",
            "novel",
            "write_test",
            "explain",
        )
        est_tokens = self._estimate_tokens(user_input, context)

        return TaskProfile(
            intent=intent,
            complexity=complexity,
            requires_reasoning=requires_reasoning,
            requires_code_generation=requires_code,
            requires_tools=requires_tools,
            estimated_tokens=est_tokens,
            requires_long_context=est_tokens > 32000,
            expects_streaming=True,
        )

    @staticmethod
    def _detect_intent(text: str) -> str | None:
        """路由启发（降级/兼容）：仅正则意图词表，不再额外调 LLM。"""
        from xenon.repl.prompt_optimizer import detect_intent

        return detect_intent(text)

    @staticmethod
    def _measure_complexity(text: str, intent: str | None) -> float:
        # 空/纯空白输入没有任何任务信号，按最低复杂度处理——否则
        # 空串会落到 intent_base 的默认 0.3 + 基础 0.3 = 0.6（tier 3），
        # 把「无任务」调度成「标准任务」。
        if not text or not text.strip():
            return 0.1
        score = 0.3
        intent_base = {
            "chat": 0.05,
            "query": 0.1,
            "research": 0.3,
            "explain": 0.3,
            "write_code": 0.5,
            "convert": 0.5,
            "write_test": 0.5,
            "debug": 0.6,
            "refactor": 0.6,
            "write_doc": 0.4,
            "write_report": 0.3,
            "design": 0.7,
            "novel": 0.6,
        }
        score += intent_base.get(intent, 0.3)
        if re.search(
            r"(?:多步|逐步|迭代|反复|多个文件|整个|项目|工程|系统|重构|重写|迁移|改造)",
            text,
        ):
            score += 0.15
        if re.search(r"(?:性能|优化|安全|并发|分布式|架构|设计模式)", text):
            score += 0.15
        if re.search(r"(?:复杂|困难|很难|挑战|大规模)", text):
            score += 0.1
        # v0.5.6: 更细致的长度感知。长度是「信息密度」的弱信号——
        # 重复字符/刷屏内容（如 "x"*100000）长度大但信息量为零，
        # 不能按长文处理加分，否则噪声输入被调度成 tier 5 困难任务。
        text_len = len(text)
        is_repetitive = text_len > 200 and len(set(text)) <= 4
        if not is_repetitive:
            if text_len > 200:
                score += 0.05
            if text_len > 500:
                score += 0.08
            if text_len > 1000:
                score += 0.1
        # v0.5.6: 有换行/分段说明用户花了心思，任务可能更细
        if "\n" in text:
            score += 0.03
        # v0.5.6: 代码块标记说明有代码要处理
        if "```" in text:
            score += 0.05
        file_refs = len(re.findall(r"\b\w+\.(?:py|js|ts|java|go|rs)\b", text))
        score += min(file_refs * 0.05, 0.15)
        return min(score, 1.0)

    @staticmethod
    def estimate_tier(profile: TaskProfile) -> int:
        """从 TaskProfile 估计任务层级 (1-5)，用于多优先级队列调度。

        - complexity ≤ 0.2 → tier 1 (琐碎：问候、简单查询)
        - complexity ≤ 0.4 → tier 2 (轻量：解释、翻译)
        - complexity ≤ 0.6 → tier 3 (标准：代码生成、调试)
        - complexity ≤ 0.8 → tier 4 (复杂：重构、多文件)
        - complexity > 0.8 → tier 5 (旗舰：架构设计)
        """
        c = profile.complexity
        if c <= 0.2:
            tier = 1
        elif c <= 0.4:
            tier = 2
        elif c <= 0.6:
            tier = 3
        elif c <= 0.8:
            tier = 4
        else:
            tier = 5

        # 需要推理的任务至少升至 tier 3
        if profile.requires_reasoning and tier < 3:
            tier = 3
        # 需要代码生成且复杂度高，升至 tier 4
        if profile.requires_code_generation and c > 0.5 and tier < 4:
            tier = 4

        return tier

    @staticmethod
    def _needs_tools(text: str, intent: str | None) -> bool:
        from xenon.repl.turn_contract import build_turn_contract

        return build_turn_contract(text, fallback_intent=intent).requires_tools

    @staticmethod
    def _estimate_tokens(
        user_input: str,
        context_messages: list[dict],
    ) -> int:
        # ``len // 2`` mis-sizes Chinese by ~2x (CJK is ~1 token/char, not 2
        # chars/token) — the exact bug ``xenon.kernel.tokens`` was written to
        # fix.  Route on the real count, not a per-language fiction.
        from xenon.kernel.tokens import count_tokens

        total = user_input
        for m in context_messages:
            total += m.get("content", "")
        return count_tokens(total)
