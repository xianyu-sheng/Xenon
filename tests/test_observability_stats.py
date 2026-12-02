"""`xenon stats`: metrics folded across ledgers (#131, P2).

The projection is easy; the rules that keep it honest are not. Three of them have
tests here because each one, if broken, turns a metrics page into a lying page:

* an unknown model must contribute **no cost** and be named, never priced by a
  default table (§14 裁决 4);
* a ledger that cannot be read must be **counted**, not skipped — a shrinking
  denominator is how "92% success" becomes meaningless;
* a receipt without timestamps must be **excluded from percentiles and said**.
"""

from __future__ import annotations

import json
from pathlib import Path

import xenon.kernel  # noqa: F401 — ledger<->kernel import cycle
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger
from xenon.observability import aggregate, collect, parse_since, price_for, render_stats


def _ledger(directory: Path, name: str) -> Ledger:
    directory.mkdir(parents=True, exist_ok=True)
    return Ledger(directory / name, name.replace(".jsonl", ""))


def _receipt(
    ledger: Ledger,
    *,
    tool: str = "bash",
    status: str = "ok",
    started: float | None = 100.0,
    ended: float | None = 100.5,
) -> None:
    ledger.append(
        EventKind.TOOL_RECEIPT,
        EventSource.TOOL,
        {
            "receipt": {
                "call_id": "c1",
                "tool": tool,
                "status": status,
                "started_at": started,
                "ended_at": ended,
            },
            "fact_ids": [],
        },
    )


def _usage(ledger: Ledger, *, model: str = "deepseek-v4-flash", prompt: int = 1000,
           hit: int = 400, completion: int = 100, latency: float = 1.5) -> None:
    ledger.append(
        EventKind.MODEL_USAGE,
        EventSource.RUNTIME,
        {
            "model": model,
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "cache_hit_tokens": hit,
            "latency_seconds": latency,
        },
    )


def test_parse_since_understands_days_hours_weeks_and_all() -> None:
    assert parse_since("all") is None
    assert parse_since("") is None
    for text in ("7d", "12h", "2w"):
        cutoff = parse_since(text)
        assert cutoff is not None and cutoff > 0


def test_parse_since_rejects_nonsense_instead_of_defaulting() -> None:
    for bad in ("5x", "d", "-3d", "0d"):
        try:
            parse_since(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} should have been rejected")


def test_token_cost_and_cache_ratio_come_from_the_same_receipts(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-a.jsonl")
    _usage(ledger, prompt=1000, hit=400, completion=100)
    ledger.append(EventKind.FINALIZED, EventSource.RUNTIME, {"evidence_status": "verified"})

    data = aggregate(collect(tmp_path))

    assert data["llm"]["prompt_tokens"] == 1000
    assert data["llm"]["completion_tokens"] == 100
    assert data["llm"]["cache_hit_ratio"] == 0.4
    # Read the price from the table instead of restating it: a test that hardcodes
    # rates breaks (or worse, keeps passing) when pricing moves.
    price = price_for("deepseek-v4-flash")
    expected = (
        (400 / 1e6) * price["input_cache_hit"]
        + (600 / 1e6) * price["input_cache_miss"]
        + (100 / 1e6) * price["output"]
    )
    assert abs(data["llm"]["cost"] - round(expected, 6)) < 1e-9
    assert data["turns"]["delivered"] == 1


def test_an_unknown_model_makes_the_cost_null_not_a_default_price(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-b.jsonl")
    _usage(ledger, model="some-other/model")

    data = aggregate(collect(tmp_path))

    assert data["llm"]["cost"] is None
    assert "some-other/model" in data["llm"]["cost_unknown_models"]
    assert price_for("some-other/model") is None
    assert "不猜价" in render_stats(data)


def test_an_unreadable_ledger_is_counted_not_skipped(tmp_path: Path) -> None:
    good = _ledger(tmp_path, "mcp-good.jsonl")
    _receipt(good)
    (tmp_path / "mcp-bad.jsonl").write_text("{}\n", encoding="utf-8")

    def _reader(path: Path):
        if path.name == "mcp-bad.jsonl":
            raise OSError("disk gone")
        return Ledger(path, path.stem).read()

    data = aggregate(collect(tmp_path), reader=_reader)

    assert data["window"]["ledgers"] == 2
    assert data["window"]["readable"] == 1
    assert data["window"]["unreadable"] == ["mcp-bad.jsonl"]


def test_a_receipt_without_timestamps_is_excluded_from_percentiles(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-c.jsonl")
    _receipt(ledger, started=None, ended=None)

    data = aggregate(collect(tmp_path))

    assert data["tools"]["calls"] == 1
    assert data["tools"]["duration_ms"]["p50"] is None
    assert data["tools"]["receipts_without_duration"] == 1
    assert "没有时间戳" in render_stats(data)


def test_tool_failures_and_success_rate_are_per_tool(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-d.jsonl")
    _receipt(ledger, tool="bash", status="ok")
    _receipt(ledger, tool="bash", status="failed")
    _receipt(ledger, tool="read", status="ok")

    data = aggregate(collect(tmp_path))
    by_tool = {row["tool"]: row for row in data["tools"]["by_tool"]}

    assert data["tools"]["calls"] == 3
    assert data["tools"]["failures"] == 1
    assert by_tool["bash"]["failures"] == 1
    assert by_tool["read"]["failures"] == 0
    assert data["tools"]["success_rate"] == round(2 / 3, 4)


def test_gate_counts_come_from_decisions_and_denials(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, "mcp-e.jsonl")
    ledger.append(EventKind.POLICY_DECISION, EventSource.GATE, {"kind": "veto", "reason": "read-only"})
    ledger.append(EventKind.POLICY_DECISION, EventSource.GATE, {"kind": "allow", "reason": "workspace edit"})
    ledger.append(
        EventKind.USER_APPROVAL, EventSource.USER, {"approved": False, "reason": "no"}
    )

    gates = aggregate(collect(tmp_path))["gates"]

    assert gates == {"allow": 1, "veto": 1, "require_approval": 0, "user_denied": 1}


def test_undelivered_turns_carry_the_same_code_blocking_reason_prints(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path, "mcp-f.jsonl")
    ledger.append(
        EventKind.POLICY_DECISION,
        EventSource.GATE,
        {"kind": "veto", "reason": "read-only mode", "scope": ["edit"],
         "cause": "permission_denied"},
    )
    ledger.append(
        EventKind.STATE_TRANSITION,
        EventSource.RUNTIME,
        {"from": "running", "to": "blocked", "reason": "read-only mode",
         "cause": "permission_denied"},
    )

    turns = aggregate(collect(tmp_path))["turns"]

    assert turns["not_delivered"] == 1
    assert turns["codes"] == {"permission_denied": 1}


def test_the_window_filter_uses_mtime(tmp_path: Path) -> None:
    old = _ledger(tmp_path, "mcp-old.jsonl")
    _receipt(old)
    import os
    import time

    os.utime(old.path, (time.time() - 10 * 86400,) * 2)
    _receipt(_ledger(tmp_path, "mcp-new.jsonl"))

    recent = collect(tmp_path, since=time.time() - 86400)

    assert [path.name for path in recent.paths] == ["mcp-new.jsonl"]


def test_stats_survive_a_ledger_with_only_garbage(tmp_path: Path) -> None:
    (tmp_path / "mcp-garbage.jsonl").write_text(json.dumps({"kind": "nope"}) + "\n", encoding="utf-8")

    data = aggregate(collect(tmp_path))

    # A ledger with no events is "unreadable" from the fold's point of view: it
    # cannot contribute anything, and pretending it did would inflate the count.
    assert data["window"]["readable"] == 0 or data["turns"]["ledgers"] == 0
