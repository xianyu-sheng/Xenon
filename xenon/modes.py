"""Describe the single kernel loop.

Xenon has exactly one loop — Plan → React → Reflect, re-rounding from its own
gaps until delivery is provable.  There is no mode to select: the retired
"thinking mode" names (``direct`` / ``react`` / ``plan-execute`` / …) were only
presets of ``LoopProfile`` phase parameters, and that surface is gone.  This
module only describes the one loop for the surfaces that still print it.
"""

from __future__ import annotations

from xenon.kernel.strategies import DEFAULT_PROFILE, LoopProfile

__all__ = ["describe_loop", "loop_phases"]


def loop_phases(profile: LoopProfile | None = None) -> str:
    """The phases the single loop runs, as one display string.

    ``profile`` is optional and defaults to the loop's own profile.  Callers
    that still hold a profile (a status-bar snapshot, a test fixture) may pass
    it, but every task runs the same loop, so the default is always correct.
    """

    profile = profile or DEFAULT_PROFILE
    phases: list[str] = []
    if profile.plan:
        phases.append("Plan（含计划审查）" if profile.plan_review else "Plan")
    if profile.step_scope:
        phases.append("React（按计划）" if profile.follow_plan else "React（逐步）")
    else:
        phases.append("React")
    reflect: list[str] = []
    if profile.step_reflect:
        reflect.append("每步校验")
    if profile.reflects:
        reflect.append(f"收尾×{profile.reflect_rounds}")
    if reflect:
        phases.append("Reflect（" + "、".join(reflect) + "）")
    return " → ".join(phases)


def describe_loop(profile: LoopProfile | None = None) -> str:
    """The one line every surface uses — status bar, card, footer, panel."""

    return f"单循环 · {loop_phases(profile)}"
