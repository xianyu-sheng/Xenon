"""Offline counts, not latency estimates or a decision to skip work."""

import io
import json
import os
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from xenon.frontend.host import ProtocolHost
from xenon.ledger.events import EventKind, EventSource
from xenon.ledger.store import Ledger

ROOT = Path(__file__).resolve().parents[3]
MATRIX = ROOT / "docs/evidence/component-matrix"


def historical():
    totals = Counter()
    repeats = []
    for path in sorted(MATRIX.glob("*.ledger.jsonl")):
        totals["ledgers"] += 1
        seen = {}
        calls = []
        for line in path.read_bytes().splitlines():
            event = json.loads(line)
            payload = event["payload"]
            if event["kind"] == "model_usage":
                totals["usage_records"] += 1
                totals["zero_completion"] += int(payload["completion_tokens"] == 0)
                for key in ("prompt_tokens", "cache_hit_tokens", "cache_miss_tokens"):
                    totals[key] += payload[key]
            if event["kind"] != "tool_started":
                continue
            tool = payload["tool"]
            key = (tool, json.dumps(payload["params"], sort_keys=True))
            totals["tool_starts"] += 1
            totals["test_starts"] += int(tool == "test")
            if key in seen:
                index, seq = seen[key]
                between = calls[index + 1 :]
                repeats.append([path.name, tool, seq, event["seq"], between])
                totals["adjacent_repeats" if not between else "other_repeats"] += 1
            seen[key] = len(calls), event["seq"]
            calls.append(tool)
    return {"totals": totals, "repeats": repeats}


def queries():
    out = io.StringIO()
    host = ProtocolHost([], out=out, cwd=ROOT)
    path = MATRIX / "realbug.ledger.jsonl"
    host.last_ledger = path
    host.turn = "replay"
    results = {}
    for kind in ("dashboard.snapshot", "ledger.events", "evidence.chain", "plan.get"):
        with (
            patch.object(
                Ledger, "_load", autospec=True, side_effect=Ledger._load
            ) as loads,
            patch.object(
                Ledger, "verify", autospec=True, side_effect=Ledger.verify
            ) as checks,
        ):
            host.handle_query({"type": kind, "id": kind})
        reply = json.loads(out.getvalue().splitlines()[-1])
        if reply.get("error") or reply.get("id") != kind:
            raise RuntimeError(f"Query failed: {kind}")
        results[kind] = {
            name: sum(call.args[0].path == path for call in spy.call_args_list)
            for name, spy in (("loads", loads), ("checks", checks))
        }
    return results


def writes():
    with tempfile.TemporaryDirectory() as tmp:
        ledger = Ledger.open(Path(tmp) / "sample.jsonl", "sample")
        with (
            patch("os.fsync", wraps=os.fsync) as sync,
            patch("os.replace", wraps=os.replace) as replace,
        ):
            for n in range(20):
                ledger.append(EventKind.THOUGHT, EventSource.RUNTIME, {"n": n})
        if not Ledger.open(ledger.path).verify().valid:
            raise RuntimeError("Append probe failed to replay")
        return {"events": 20, "fsync": sync.call_count, "replace": replace.call_count}


# Probe the actual compiled reducer and server; no listener or browser required.
PROBE = """
import {emptyApp, reduce} from './frontend/dist/state.js';
import {DashboardServer} from './frontend/dist/dashboard/server.js';
let state = reduce(emptyApp(), {type:'turn.start', objective:'sample'}, 1);
const controller = {getSnapshot: () => ({state, commandRunning:false})};
const server = new DashboardServer({controller});
const bytes = () => Buffer.byteLength(server.signature());
const sizes = {};
for (let i=1; i<=1000; i++) {
  state = reduce(state, {type:'action', kind:'tool', tool:'read',
    input:{file_path:'src/file'+i+'.py'}}, 2);
  if (i===100 || i===1000) sizes[i] = bytes();
}
state = reduce(state, {type:'turn.end', answer:'done'}, 3);
sizes.finished = bytes();
state = reduce(state, {type:'turn.start', objective:'sample'}, 4);
sizes.next = bytes();
console.log(JSON.stringify(sizes));
"""

if __name__ == "__main__":
    print(
        json.dumps(
            {
                "history": historical(),
                "panel_calls": queries(),
                "append": writes(),
                "snapshot_bytes": json.loads(
                    subprocess.check_output(
                        ["node", "--input-type=module", "-e", PROBE], cwd=ROOT
                    )
                ),
            },
            indent=2,
        )
    )
