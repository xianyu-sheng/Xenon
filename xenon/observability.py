"""Cross-task metrics over the ledgers already on disk (#131, P2).

The design (`docs/reference/OBSERVABILITY.md` §7) calls for `xenon stats`: the
same numbers `replay.metrics` gives for one task, folded across tasks.  It is a
projection, which is the whole point — no new instrumentation, no second record,
no network.

Three rules this module follows, because a statistics command that guesses is
worse than no statistics command:

* **Unknown is not zero.** A model without a price entry contributes tokens but
  no cost, and the model is named in `cost_unknown_models`. The design forbids
  guessing prices, so the built-in default table is *not* used here.
* **Unreadable is not empty.** A ledger that cannot be parsed is counted in
  `unreadable`, not silently skipped: a shrinking denominator is how a metrics
  page starts lying.
* **Missing is `null`.** A tool receipt without timestamps contributes to call
  counts but not to percentiles, and `receipts_without_duration` says how many
  were left out.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

WINDOW_UNITS = {"h": 3600.0, "d": 86400.0, "w": 604800.0}


@dataclass(frozen=True, slots=True)
class LedgerWindow:
    """Which ledgers were read, and the instant range they cover."""

    directory: Path
    paths: tuple[Path, ...]
    since: float | None = None
    unreadable: tuple[str, ...] = ()


def parse_since(text: str) -> float | None:
    """`7d` / `12h` / `2w` / `all` → a cutoff epoch, or None for "all"."""

    raw = (text or "").strip().lower()
    if not raw or raw == "all":
        return None
    unit = raw[-1]
    if unit not in WINDOW_UNITS:
        raise ValueError(f"窗口写法应为 7d / 12h / 2w / all，收到: {text!r}")
    try:
        amount = float(raw[:-1])
    except ValueError as exc:
        raise ValueError(f"窗口写法应为数字+单位，收到: {text!r}") from exc
    if amount <= 0:
        raise ValueError("窗口必须为正数")
    import time

    return time.time() - amount * WINDOW_UNITS[unit]


def collect(directory: Path | str, *, since: float | None = None) -> LedgerWindow:
    """Read every ledger under ``directory`` (newest first), skipping an empty one."""

    root = Path(directory).expanduser()
    if not root.is_dir():
        raise FileNotFoundError(f"账本目录不存在: {root}")
    entries: list[tuple[float, Path]] = []
    for path in root.glob("*.jsonl"):
        try:
            stat = path.stat()
        except OSError:
            continue
        if since is not None and stat.st_mtime < since:
            continue
        entries.append((stat.st_mtime, path))
    entries.sort(reverse=True)
    return LedgerWindow(directory=root, paths=tuple(path for _, path in entries), since=since)


def aggregate(
    window: LedgerWindow, *, reader: Any | None = None
) -> dict[str, Any]:
    """Fold every ledger into the metric set, and say what could not be folded."""

    read = reader or _default_reader()
    unreadable: list[str] = []
    producers: dict[str, int] = {}
    turns = {"ledgers": 0, "delivered": 0, "not_delivered": 0, "codes": {}}
    tools: dict[str, dict[str, Any]] = {}
    tool_durations: dict[str, list[float]] = {}
    tool_calls = tool_failures = tool_without_duration = 0
    llm = {
        "calls": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cache_hit_tokens": 0,
        "latency_seconds": [],
        "cost": 0.0,
        "cost_known": True,
        "cost_unknown_models": [],
    }
    gates = {"allow": 0, "veto": 0, "require_approval": 0, "user_denied": 0}
    gate_opened: dict[str, float] = {}
    gate_waits: list[float] = []
    gate_unresolved = 0

    for path in window.paths:
        try:
            events = list(read(path))
        # broad-ok: one corrupt ledger must not blank the rest; it is counted as unreadable
        except Exception:  # noqa: BLE001
            unreadable.append(path.name)
            continue
        if not events:
            unreadable.append(path.name)
            continue
        turns["ledgers"] += 1
        delivered = False
        for event in events:
            kind = _kind(event)
            payload = _payload(event)
            if kind == "task_started":
                # Which build wrote this ledger.  Without it a failure cannot be
                # dated, and "is this still broken?" collapses into guessing
                # from the file's mtime.
                stamp = payload.get("producer") or {}
                version = str(stamp.get("app") or "") if isinstance(stamp, dict) else ""
                key = version or "unlabelled"
                producers[key] = producers.get(key, 0) + 1
            elif kind == "finalized":
                delivered = True
            elif kind == "delivered":
                if payload.get("accepted") is not None:
                    delivered = bool(payload.get("accepted")) or delivered
            elif kind == "tool_receipt":
                receipt = payload.get("receipt") or {}
                name = str(receipt.get("tool") or "?")
                status = str(receipt.get("status") or "?")
                tool_calls += 1
                bucket = tools.setdefault(name, {"calls": 0, "failures": 0})
                bucket["calls"] += 1
                if status not in {"ok", "success"}:
                    bucket["failures"] += 1
                    tool_failures += 1
                started = receipt.get("started_at")
                ended = receipt.get("ended_at")
                if isinstance(started, (int, float)) and isinstance(ended, (int, float)):
                    if ended >= started:
                        tool_durations.setdefault(name, []).append(
                            (float(ended) - float(started)) * 1000.0
                        )
                    else:
                        tool_without_duration += 1
                else:
                    tool_without_duration += 1
            elif kind == "model_usage":
                llm["calls"] += 1
                llm["prompt_tokens"] += int(payload.get("prompt_tokens") or 0)
                llm["completion_tokens"] += int(payload.get("completion_tokens") or 0)
                llm["cache_hit_tokens"] += int(payload.get("cache_hit_tokens") or 0)
                latency = payload.get("latency_seconds")
                if isinstance(latency, (int, float)) and latency > 0:
                    llm["latency_seconds"].append(float(latency))
                price = price_for(str(payload.get("model") or ""))
                if price is None:
                    llm["cost_known"] = False
                    model = str(payload.get("model") or "?")
                    if model not in llm["cost_unknown_models"]:
                        llm["cost_unknown_models"].append(model)
                else:
                    prompt = int(payload.get("prompt_tokens") or 0)
                    hit = int(payload.get("cache_hit_tokens") or 0)
                    miss = max(0, prompt - hit)
                    completion = int(payload.get("completion_tokens") or 0)
                    llm["cost"] += (
                        hit / 1_000_000 * price["input_cache_hit"]
                        + miss / 1_000_000 * price["input_cache_miss"]
                        + completion / 1_000_000 * price["output"]
                    )
            elif kind == "policy_decision":
                decision = str(payload.get("kind") or "")
                if decision in gates:
                    gates[decision] += 1
                gate_id = str(payload.get("gate_id") or "")
                if gate_id and decision == "require_approval":
                    gate_opened[gate_id] = _epoch(event)
            elif kind == "user_approval":
                if payload.get("approved") is False:
                    gates["user_denied"] += 1
                gate_id = str(payload.get("gate_id") or "")
                opened = gate_opened.get(gate_id) if gate_id else payload.get("opened_at")
                resolved = _epoch(event)
                if isinstance(opened, (int, float)) and resolved is not None and resolved >= opened:
                    gate_waits.append((resolved - float(opened)) * 1000.0)
                else:
                    # No opening record: count it, never assume a wait.
                    gate_unresolved += 1

        if delivered:
            turns["delivered"] += 1
        else:
            turns["not_delivered"] += 1
            code = _run_code(events)
            turns["codes"][code] = turns["codes"].get(code, 0) + 1

    all_durations = [value for values in tool_durations.values() for value in values]
    return {
        "window": {
            "directory": str(window.directory),
            "ledgers": len(window.paths),
            "readable": turns["ledgers"],
            "unreadable": unreadable,
        },
        "turns": turns,
        "producers": dict(sorted(producers.items())),
        "tools": {
            "calls": tool_calls,
            "failures": tool_failures,
            "success_rate": _ratio(tool_calls - tool_failures, tool_calls),
            "duration_ms": {
                "p50": _percentile(all_durations, 50),
                "p95": _percentile(all_durations, 95),
            },
            "by_tool": [
                {
                    "tool": name,
                    "calls": data["calls"],
                    "failures": data["failures"],
                    "p50_ms": _percentile(tool_durations.get(name, []), 50),
                }
                for name, data in sorted(tools.items(), key=lambda item: -item[1]["calls"])
            ],
            "receipts_without_duration": tool_without_duration,
        },
        "llm": {
            "calls": llm["calls"],
            "prompt_tokens": llm["prompt_tokens"],
            "completion_tokens": llm["completion_tokens"],
            "cache_hit_tokens": llm["cache_hit_tokens"],
            "cache_hit_ratio": _ratio(llm["cache_hit_tokens"], llm["prompt_tokens"]),
            "latency_seconds": {
                "p50": _percentile(llm["latency_seconds"], 50),
                "p95": _percentile(llm["latency_seconds"], 95),
            },
            # `null` when any call lacked a price, per the design's rule: never
            # guess a price, say the number is incomplete.
            "cost": round(llm["cost"], 6) if llm["cost_known"] else None,
            "cost_unknown_models": llm["cost_unknown_models"],
        },
        "gates": gates,
        "gate_wait": {
            "p50_ms": _percentile(gate_waits, 50),
            "p95_ms": _percentile(gate_waits, 95),
            "samples": len(gate_waits),
            "unresolved": gate_unresolved,
        },
    }


def _default_reader() -> Any:
    from xenon.ledger.store import Ledger

    def _read(path: Path) -> Iterable[Any]:
        return Ledger(path, path.stem).read()

    return _read


def _kind(event: Any) -> str:
    return str(
        getattr(getattr(event, "kind", None), "value", getattr(event, "kind", ""))
    )


def _payload(event: Any) -> dict[str, Any]:
    raw = getattr(event, "payload", None)
    return dict(raw) if isinstance(raw, dict) else {}


def _epoch(event: Any) -> float | None:
    """Event timestamp as a POSIX second, or None when it cannot be parsed."""

    from datetime import datetime

    raw = getattr(event, "ts", None)
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.fromisoformat(raw).timestamp()
    except ValueError:
        return None


def _run_code(events: Sequence[Any]) -> str:
    """Why this turn did not deliver — the same token `xenon_blocking_reason` prints."""

    from xenon.replay import why

    try:
        return str(why(events).get("code") or "unknown")
    # broad-ok: a broken projection must not stop the fold; the code becomes unknown
    except Exception:  # noqa: BLE001
        return "unknown"


def price_for(model_id: str) -> dict[str, float] | None:
    """The price for an exact model, or None.  Never a default guess (§14.4)."""

    from xenon.utils.deepseek_cache import _LEGACY_MODEL_ALIASES, _MODEL_PRICING

    key = (model_id or "").lower().rsplit("/", 1)[-1].replace("_", "-")
    key = _LEGACY_MODEL_ALIASES.get(key, key)
    if key in _MODEL_PRICING:
        return dict(_MODEL_PRICING[key])
    for name, pricing in _MODEL_PRICING.items():
        if name in key:
            return dict(pricing)
    return None


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _percentile(values: Sequence[float], pct: float) -> float | None:
    """Nearest-rank, so a small sample cannot invent a smooth curve."""

    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(round((pct / 100) * len(ordered))) - 1))
    return round(ordered[index], 3)


def render_stats(data: dict[str, Any]) -> str:
    """Ten lines a human can read, and the caveats that make them true."""

    window = data["window"]
    turns = data["turns"]
    tools = data["tools"]
    llm = data["llm"]
    producers = data.get("producers") or {}
    known = {key: value for key, value in producers.items() if key != "unlabelled"}
    producer_line = ""
    if known:
        labelled = " · ".join(f"{key}×{value}" for key, value in known.items())
        missing = int(producers.get("unlabelled", 0) or 0)
        producer_line = "产出者    " + labelled + (
            f"（另有 {missing} 份未标注版本）" if missing else ""
        )
    lines = [
        f"窗口      {window['directory']} · {window['readable']} 份账本"
        + (f"（{len(window['unreadable'])} 份读不出）" if window["unreadable"] else ""),
        f"轮次      交付 {turns['delivered']} · 未交付 {turns['not_delivered']}"
        + (
            " · " + "、".join(f"{k}×{v}" for k, v in sorted(turns["codes"].items()))
            if turns["codes"]
            else ""
        ),
        f"工具      调用 {tools['calls']} · 失败 {tools['failures']}"
        + (f"（成功率 {tools['success_rate']:.0%}）" if tools["success_rate"] is not None else ""),
    ]
    if producer_line:
        lines.append(producer_line)
    duration = tools["duration_ms"]
    if duration["p50"] is not None:
        lines.append(f"工具耗时  p50 {duration['p50']:.0f}ms · p95 {duration['p95']:.0f}ms")
    if tools["receipts_without_duration"]:
        lines.append(
            f"          另有 {tools['receipts_without_duration']} 条回执没有时间戳，未计入分位"
        )
    for row in tools["by_tool"][:5]:
        suffix = f" · p50 {row['p50_ms']:.0f}ms" if row["p50_ms"] is not None else ""
        lines.append(f"          {row['tool']}: {row['calls']} 次，失败 {row['failures']}{suffix}")
    latency = llm["latency_seconds"]
    lines.append(
        f"模型      调用 {llm['calls']} · tokens {llm['prompt_tokens']}+{llm['completion_tokens']}"
        + (
            f" · 缓存命中 {llm['cache_hit_ratio']:.0%}"
            if llm["cache_hit_ratio"] is not None
            else ""
        )
    )
    if latency["p50"] is not None:
        lines.append(f"          延迟 p50 {latency['p50']:.2f}s · p95 {latency['p95']:.2f}s")
    if llm["cost"] is None:
        lines.append(
            "成本      未知（" + "、".join(llm["cost_unknown_models"]) + " 没有价目条目，不猜价）"
        )
    else:
        lines.append(f"成本      ¥{llm['cost']:.4f}")
    gates = data["gates"]
    wait = data.get("gate_wait") or {}
    lines.append(
        f"权限      放行 {gates['allow']} · 拒绝 {gates['veto']} · "
        f"需批准 {gates['require_approval']} · 用户拒绝 {gates['user_denied']}"
    )
    if wait.get("p50_ms") is not None:
        lines.append(
            f"审批等待  p50 {wait['p50_ms']:.0f}ms · p95 {wait['p95_ms']:.0f}ms"
            f"（{wait['samples']} 次可测）"
        )
    if wait.get("unresolved"):
        lines.append(
            f"          另有 {wait['unresolved']} 次批准没有开门记录，未计入分位"
        )
    return "\n".join(lines)


#: The Prometheus surface, frozen here on purpose: renaming a metric after a
#: dashboard depends on it is a silent break. Adding one is fine; changing a
#: name needs a note in OBSERVABILITY.md §7.
PROMETHEUS_NAMES = (
    "xenon_ledgers_total",
    "xenon_ledgers_unreadable_total",
    "xenon_turns_total",
    "xenon_block_codes_total",
    "xenon_tool_calls_total",
    "xenon_tool_failures_total",
    "xenon_tool_success_ratio",
    "xenon_tool_duration_ms",
    "xenon_llm_calls_total",
    "xenon_llm_prompt_tokens_total",
    "xenon_llm_completion_tokens_total",
    "xenon_llm_cache_hit_tokens_total",
    "xenon_llm_cache_hit_ratio",
    "xenon_llm_latency_seconds",
    "xenon_llm_cost_estimate",
    "xenon_llm_cost_unknown",
    "xenon_gate_decisions_total",
    "xenon_gate_wait_ms",
    "xenon_gate_wait_unresolved_total",
)


def _escape_label(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
    )


def _line(name: str, value: float, labels: dict[str, str] | None = None) -> str:
    if labels:
        body = ",".join(f'{key}="{_escape_label(str(val))}"' for key, val in labels.items())
        return f"{name}{{{body}}} {value}"
    return f"{name} {value}"


def render_prometheus(data: dict[str, Any]) -> str:
    """Prometheus text format.  Unknown is omitted (and flagged), never zero."""

    window = data["window"]
    turns = data["turns"]
    tools = data["tools"]
    llm = data["llm"]
    gates = data["gates"]
    lines: list[str] = []

    lines.append("# HELP xenon_ledgers_total Ledgers read for this window.")
    lines.append("# TYPE xenon_ledgers_total gauge")
    lines.append(_line("xenon_ledgers_total", window["readable"]))
    lines.append(_line("xenon_ledgers_unreadable_total", len(window["unreadable"])))

    lines.append("# TYPE xenon_turns_total counter")
    lines.append(_line("xenon_turns_total", turns["delivered"], {"outcome": "delivered"}))
    lines.append(
        _line("xenon_turns_total", turns["not_delivered"], {"outcome": "not_delivered"})
    )
    lines.append("# TYPE xenon_block_codes_total counter")
    for code, count in sorted(turns["codes"].items()):
        lines.append(_line("xenon_block_codes_total", count, {"code": code}))

    lines.append("# TYPE xenon_tool_calls_total counter")
    lines.append("# TYPE xenon_tool_failures_total counter")
    for row in tools["by_tool"]:
        label = {"tool": row["tool"]}
        lines.append(_line("xenon_tool_calls_total", row["calls"], label))
        lines.append(_line("xenon_tool_failures_total", row["failures"], label))
    if tools["success_rate"] is not None:
        lines.append("# TYPE xenon_tool_success_ratio gauge")
        lines.append(_line("xenon_tool_success_ratio", tools["success_rate"]))
    duration = tools["duration_ms"]
    if duration["p50"] is not None:
        lines.append("# TYPE xenon_tool_duration_ms gauge")
        for name, value in (("0.5", duration["p50"]), ("0.95", duration["p95"])):
            if value is not None:
                lines.append(_line("xenon_tool_duration_ms", value, {"quantile": name}))

    lines.append("# TYPE xenon_llm_calls_total counter")
    lines.append(_line("xenon_llm_calls_total", llm["calls"]))
    lines.append("# TYPE xenon_llm_prompt_tokens_total counter")
    lines.append(_line("xenon_llm_prompt_tokens_total", llm["prompt_tokens"]))
    lines.append("# TYPE xenon_llm_completion_tokens_total counter")
    lines.append(_line("xenon_llm_completion_tokens_total", llm["completion_tokens"]))
    lines.append("# TYPE xenon_llm_cache_hit_tokens_total counter")
    lines.append(_line("xenon_llm_cache_hit_tokens_total", llm["cache_hit_tokens"]))
    if llm["cache_hit_ratio"] is not None:
        lines.append("# TYPE xenon_llm_cache_hit_ratio gauge")
        lines.append(_line("xenon_llm_cache_hit_ratio", llm["cache_hit_ratio"]))
    latency = llm["latency_seconds"]
    if latency["p50"] is not None:
        lines.append("# TYPE xenon_llm_latency_seconds gauge")
        for name, value in (("0.5", latency["p50"]), ("0.95", latency["p95"])):
            if value is not None:
                lines.append(_line("xenon_llm_latency_seconds", value, {"quantile": name}))
    lines.append("# TYPE xenon_llm_cost_estimate gauge")
    if llm["cost"] is None:
        # A zero here would read as "free", which is the opposite of "unknown".
        lines.append(_line("xenon_llm_cost_unknown", 1))
    else:
        lines.append(_line("xenon_llm_cost_unknown", 0))
        lines.append(_line("xenon_llm_cost_estimate", llm["cost"]))

    lines.append("# TYPE xenon_gate_decisions_total counter")
    for decision, count in sorted(gates.items()):
        lines.append(_line("xenon_gate_decisions_total", count, {"decision": decision}))

    wait = data.get("gate_wait") or {}
    if wait.get("p50_ms") is not None:
        lines.append("# TYPE xenon_gate_wait_ms gauge")
        for name, value in (("0.5", wait["p50_ms"]), ("0.95", wait["p95_ms"])):
            if value is not None:
                lines.append(_line("xenon_gate_wait_ms", value, {"quantile": name}))
    if wait.get("unresolved"):
        lines.append("# TYPE xenon_gate_wait_unresolved_total counter")
        lines.append(_line("xenon_gate_wait_unresolved_total", wait["unresolved"]))
    return "\n".join(lines) + "\n"


def to_json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)
