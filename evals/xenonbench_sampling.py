"""Measure what survives a gap in sampling, including replay in a new process."""

from __future__ import annotations

import json
import sys
from contextlib import closing

from evals.xenonbench import _git_path_changed, pilot_workspace
from xenon.mcp.client import MCPClient


def _verify(client, **request):
    response = client.call_tool("xenon_verify", request)
    if response.get("isError"):
        raise RuntimeError(response["content"][0]["text"])
    return json.loads(response["content"][0]["text"])


def _summary(report):
    (finding,) = report["findings"]
    hits = finding["present_at_sequences"]
    return {
        "present_now": finding["present_now"],
        "hits": hits,
        # This is a benchmark interpretation, not a server field.
        "ever_present": True if hits else None,
        "observed_then_absent": finding["observed_then_absent"],
        "changes": [
            edit["action"]
            for event in report["timeline"]
            for change in event["changes"]
            for edit in change["text_changes"]
        ],
    }


def run_sampling() -> dict:
    cases, saved, mismatches = [], [], []
    with pilot_workspace() as (_, target, before, after):
        repo = target.parents[1]
        directory = repo.parent / "ledger"
        args = [
            "-m",
            "xenon",
            "mcp-serve",
            "--permission",
            "read-only",
            "--workspace",
            str(repo),
            "--ledger-dir",
            str(directory),
        ]
        claim = {"target": "src/util.py", "expected_text": "def multiply("}
        # Same endpoints. Only the fixture observes every step.
        scenarios = (
            ("never", before, (1, 3), []),
            ("missed", after, (1, 3), [2]),
            ("sampled", after, (1, 2, 3), [2]),
        )
        with closing(MCPClient.from_command(sys.executable, args)) as client:
            for name, middle, schedule, expected in scenarios:
                request = {"claims": [claim]}
                fixture_hits, plain_hits = [], []
                for step, content in enumerate((before, middle, before), 1):
                    if step == 1 or name != "never":
                        target.write_text(content, encoding="utf-8")
                    content_now = target.read_text(encoding="utf-8")
                    if content_now != content:
                        raise ValueError(f"Unexpected file at {name} step {step}")
                    if claim["expected_text"] in content_now:
                        fixture_hits.append(step)
                    if step not in schedule:
                        continue
                    if claim["expected_text"] in content_now:
                        plain_hits.append(schedule.index(step) + 1)
                    action = ("start", "observe", "finish")[step - 1]
                    result = _verify(client, checkpoint=action, **request)
                    request["checkpoint_id"] = result["checkpoint_id"]
                if (
                    fixture_hits != expected
                    or target.read_text(encoding="utf-8") != before
                ):
                    raise ValueError(f"Fixture drift in {name}")
                saved.append(result)
                cases.append(
                    dict(
                        id=name,
                        fixture_hits=fixture_hits,
                        sampled_steps=list(schedule),
                        plain_hits=plain_hits,
                        git_path_changed=_git_path_changed(repo),
                    )
                )

        files = {p: p.read_bytes() for p in directory.rglob("*.jsonl")}
        if len(files) != len(cases):
            raise ValueError("Missing checkpoint ledgers")
        # A replay must not silently consult today's workspace.
        target.write_text(after, encoding="utf-8")
        with closing(MCPClient.from_command(sys.executable, args)) as client:
            for case, original in zip(cases, saved, strict=True):
                replay = _verify(
                    client, checkpoint="replay", checkpoint_id=original["checkpoint_id"]
                )
                summary = _summary(replay)
                case["replay"] = summary
                seen = bool(case["plain_hits"])
                if (
                    replay != original
                    or not replay["finished"]
                    or not replay["durable"]
                    or replay["answer_verified"]
                    or replay["behavior_verified"]
                    or case["git_path_changed"]
                    or summary["present_now"] is not False
                    or summary["hits"] != case["plain_hits"]
                    or summary["observed_then_absent"] is not seen
                    or summary["changes"] != (["add", "delete"] if seen else [])
                ):
                    mismatches.append(case["id"])
        if files != {p: p.read_bytes() for p in directory.rglob("*.jsonl")}:
            raise ValueError("Replay modified the checkpoint ledgers")
    return {"cases": cases, "mismatches": mismatches}


if __name__ == "__main__":
    report = run_sampling()
    print(json.dumps(report, indent=2))
    raise SystemExit(int(bool(report["mismatches"])))
