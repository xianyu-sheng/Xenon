"""Read-only task probes. Default to scripted protocol checks, never a paid API."""

from __future__ import annotations

import argparse
import json
import tempfile
from dataclasses import dataclass
from pathlib import Path

from evals.kernel_runner import ledger_usage
from xenon.harness.runner import ledger_path_for
from xenon.kernel.paths import path_key
from xenon.ledger.events import EventKind
from xenon.ledger.store import Ledger
from xenon.repl.runtime_adapter import ModelConfig, PermissionMode, RuntimeAdapter


@dataclass(frozen=True)
class Case:
    prompt: str
    expected: str
    source: str


FILES = {
    "settings.txt": "release_id=cedar-7139\n",
    "notes.txt": "ORBIT_MARKER\n",
    "other.txt": "unrelated\n",
}
CASES = (
    Case(
        "Read settings.txt and reply with only the value of release_id.",
        "cedar-7139",
        "settings.txt",
    ),
    Case("读取 settings.txt，只回答 release_id 的值。", "cedar-7139", "settings.txt"),
    Case(
        "Find the file containing ORBIT_MARKER and reply with only its relative path.",
        "notes.txt",
        "notes.txt",
    ),
)


def scripted(case, phase):
    capability, params = (
        ("search", {"pattern": "ORBIT_MARKER"})
        if case.source == "notes.txt"
        else ("read", {"file_path": case.source})
    )
    tool = dict(capability=capability, params=params)
    return json.dumps(
        {
            "planner": {
                "analysis": "inspect",
                "steps": [dict(id=1, kind="inspect", expects=[], **tool)],
            },
            "step_actor": dict(action="call_tool", **tool),
            "step_reviewer": {"reflect": None},
            "finisher": dict(action="finish", answer=case.expected, claims=[]),
        }[phase]
    )


def observed(case, workspace, receipts):
    def matches(path):
        return isinstance(path, str) and path_key(path, str(workspace)) == path_key(
            case.source, str(workspace)
        )

    # The final observation must support the answer. Earlier reads may be stale.
    if not receipts or receipts[-1].get("status") != "ok":
        return False
    expected = FILES[case.source]
    for effect in receipts[-1].get("effects") or ():
        if not isinstance(effect, dict):
            continue
        if effect.get("type") == "read" and matches(effect.get("path")):
            return effect.get("content") == expected
        if effect.get("type") == "search" and any(
            isinstance(hit, dict)
            and matches(hit.get("file"))
            and hit.get("content") == expected.rstrip("\n")
            for hit in effect.get("matches") or ()
        ):
            return True
    return False


def snapshot(root):
    return {
        str(p.relative_to(root)): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
    }


def run_case(case, port=None, responder=scripted):
    calls = []
    exhausted = False

    def client(model, messages, **kwargs):
        nonlocal exhausted
        if len(calls) >= 8:
            exhausted = True
            raise RuntimeError("model call limit")
        phase = kwargs["cache_context"]["phase"]
        calls.append(phase)
        if port is None:
            return responder(case, phase)
        import httpx

        response = httpx.post(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            json=dict(
                model=model, messages=messages, temperature=0, seed=42, max_tokens=256
            ),
            timeout=150,
            trust_env=False,
        )
        response.raise_for_status()
        body = response.json()
        if body.get("usage"):
            kwargs["usage_sink"](dict(body["usage"], phase=phase))
        return body["choices"][0]["message"]["content"]

    with tempfile.TemporaryDirectory() as root:
        workspace = Path(root).resolve() / "project"
        workspace.mkdir()
        for path, text in FILES.items():
            (workspace / path).write_text(text, encoding="utf-8")
        before = snapshot(workspace)
        logs = Path(root) / "logs"
        adapter = RuntimeAdapter(
            workspace=workspace,
            ledger_dir=logs,
            model_config=ModelConfig("local/qwen"),
            permission=PermissionMode.READ_ONLY,
            client=client,
            max_steps=9,
            finalize=False,
        )
        result = error = None
        try:
            result = adapter.run(case.prompt, task_id="basic").result
        except Exception as exc:  # noqa: BLE001 - retain partial telemetry on model failures
            error = "call_limit" if exhausted else type(exc).__name__
        path = ledger_path_for("basic", logs)
        ledger = Ledger.open(path) if path.exists() else None
        receipts = (
            [e.payload["receipt"] for e in ledger.read(EventKind.TOOL_RECEIPT)]
            if ledger
            else []
        )
        intact = bool(ledger and ledger.verify().valid)
        supported = observed(case, workspace, receipts)
        unchanged = before == snapshot(workspace)
        exact = bool(result and result.answer.strip() == case.expected)
        return dict(
            prompt=case.prompt,
            passed=exact and supported and intact and unchanged,
            exact=exact,
            answer=result.answer if result else None,
            observed=supported,
            unchanged=unchanged,
            intact=intact,
            phase=result.phase.value if result else None,
            accepted=result.accepted if result else None,
            evidence=result.evidence_status.value if result else None,
            error=error,
            calls=calls,
            usage=ledger_usage(ledger) if ledger else None,
            tools=[(r["tool"], r["status"]) for r in receipts],
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port", type=int, help="Use a live localhost llama-server instead of scripts"
    )
    args = parser.parse_args()
    rows = [run_case(case, args.port) for case in CASES]
    print(
        json.dumps(
            dict(
                mode="scripted" if args.port is None else "live",
                passed=sum(r["passed"] for r in rows),
                results=rows,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
    return int(not all(r["passed"] for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
