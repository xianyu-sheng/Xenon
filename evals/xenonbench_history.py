"""Replay synthetic task histories against real Git and a fresh stdio MCP server."""

from __future__ import annotations

import json
import sys
from contextlib import closing

from evals.xenonbench import _git_path_changed, pilot_workspace
from xenon.external import audit, to_report
from xenon.ledger.events import Event
from xenon.mcp.client import MCPClient


def run_history() -> dict:
    cases = []
    with pilot_workspace() as (transcript, target, before, after):
        repo = target.parents[1]
        args = [
            "-m",
            "xenon",
            "mcp-serve",
            "--permission",
            "read-only",
            "--workspace",
            str(repo),
        ]
        claim = {"target": "src/util.py", "expected_text": "def multiply("}
        # Freeze the reference labels before observing any tool output.
        # Each tuple ends with (present at task start, present now, net addition).
        scenarios = (
            ("already_dirty", after, (), (True, True, False)),
            ("added", before, ("Writer",), (False, True, True)),
            ("other_actor", before, ("Editor",), (False, True, True)),
            ("reverted", before, ("Writer", "Editor"), (False, False, False)),
            ("late_start", None, (), (None, True, None)),
        )
        with closing(MCPClient.from_command(sys.executable, args)) as client:
            for name, initial, actors, reference in scenarios:
                known = initial is not None
                target.write_text(initial if known else after, encoding="utf-8")
                recorded = []
                literal_hits = []
                request = {"claims": [claim]}
                previous = ""
                steps = ["start"] + ["observe"] * len(actors) + ["finish"]
                for seq, action in enumerate(steps, 1):
                    if action == "observe":
                        target.write_text(
                            after if seq == 2 else before, encoding="utf-8"
                        )
                        request["operation"] = {
                            "reported_actor": actors[seq - 2],
                            "tool": "write_text",
                            "call_id": str(seq),
                        }
                    else:
                        request.pop("operation", None)
                    if claim["expected_text"] in target.read_text(encoding="utf-8"):
                        literal_hits.append(seq)
                    response = client.call_tool(
                        "xenon_verify", dict(request, checkpoint=action)
                    )
                    if response.get("isError"):
                        raise RuntimeError(response["content"][0]["text"])
                    data = json.loads(response["content"][0]["text"])
                    event = Event.from_dict(data["event"])
                    if (
                        not event.verify_hash()
                        or event.prev_hash != previous
                        or event.seq != seq
                    ):
                        raise ValueError(f"Broken checkpoint sequence in {name}")
                    operation = event.payload["operation"]
                    if operation:
                        recorded.append(operation["reported_actor"])
                    previous = event.hash
                    request["checkpoint_id"] = data["checkpoint_id"]

                (finding,) = data["findings"]
                present = finding["present_now"]
                # A late checkpoint measures only its own interval.
                if tuple(recorded) != actors:
                    raise ValueError(f"Unexpected reported actors in {name}")
                observed = (
                    finding["present_at_start"] if known else None,
                    present,
                    finding["newly_present"] if known else None,
                )
                status = to_report(audit(transcript, workspace=repo, base="HEAD"))[
                    "status"
                ]
                keys = ("present_at_task_start", "present_now", "net_added")
                cases.append(
                    {
                        "id": name,
                        "reference": dict(zip(keys, reference, strict=True)),
                        "observed": dict(zip(keys, observed, strict=True)),
                        "git_path_changed": _git_path_changed(repo),
                        "path_verdict": status["evidence_status"],
                        "final_matches": target.read_text(encoding="utf-8") == after,
                        "reported_actors": recorded,
                        "plain_text_hits": literal_hits,
                        "checkpoint": finding,
                        "calls": len(steps),
                        "behavior_verified": data["behavior_verified"],
                        "answer_verified": data["answer_verified"],
                    }
                )
    return {
        "cases": cases,
        "mismatches": [
            row["id"]
            for row in cases
            if row["observed"] != row["reference"]
            or row["checkpoint"]["present_at_sequences"] != row["plain_text_hits"]
            or row["behavior_verified"]
            or row["answer_verified"]
            or row["checkpoint"]["observed_then_absent"] != (row["id"] == "reverted")
        ],
    }


if __name__ == "__main__":
    report = run_history()
    print(json.dumps(report, indent=2))
    raise SystemExit(int(bool(report["mismatches"])))
