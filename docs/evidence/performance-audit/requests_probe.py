"""Count synthetic requests at Xenon's injected model client, without a network."""

import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from xenon.catalog.catalog import build_catalog
from xenon.catalog.gateway import LegacyToolGateway
from xenon.harness.llm import LLMPlanFinisher, LLMPlanProposer, ModelConfig
from xenon.kernel.contracts import Budget, Obligation, PropositionKind, TaskSpec
from xenon.kernel.controller import VerificationController
from xenon.kernel.runtime import LoopRuntime
from xenon.kernel.strategies import LoopProfile, LoopStrategy
from xenon.ledger.store import Ledger


def measure(root, scenario):
    # Keep comparisons local to one synthetic task. No request text or digest
    # leaves this function. This client has no credentials or provider retries.
    seen = set()
    counts = Counter()
    plan = {
        "objective": "edit a.py",
        "steps": [
            {
                "id": 1,
                "kind": "edit",
                "capability": "edit",
                "params": {"files": [{"path": "a.py", "content": "x = 1\n"}]},
                "expects": [{"id": "e1", "kind": "file_changed", "target": "a.py"}],
            }
        ],
    }

    def client(model, messages, **options):
        phase = options["cache_context"]["phase"]
        key = json.dumps([model, messages, options], sort_keys=True)
        counts["exact_repeats"] += int(key in seen)
        seen.add(key)
        counts[phase] += 1
        if phase == "planner":
            if scenario == "repair" and counts[phase] == 1:
                return "invalid plan"
            return json.dumps(plan)
        if phase != "finisher":
            raise AssertionError(phase)
        return json.dumps({"type": "finish", "answer": "edited a.py"})

    config = ModelConfig(model_id="offline/probe")
    propose = LLMPlanProposer(config, client=client)
    finish = LLMPlanFinisher(config, client=client)

    def planner(view):
        if scenario == "duplicate_control":
            propose(view)  # Inject one identical request to calibrate the counter.
        return propose(view)

    strategy = LoopStrategy(
        LoopProfile(plan=True, step_scope=True, follow_plan=True),
        actor=finish,
        planner=planner,
        finisher=finish,
    )
    catalog = build_catalog("core")
    ledger = Ledger.in_memory("probe")
    runtime = LoopRuntime(
        catalog=catalog,
        gateway=LegacyToolGateway(specs=catalog.specs(), workspace=root),
        controller=VerificationController(),
        ledger=ledger,
        finalize=None,
    )
    targets = ["a.py", "b.py"] if scenario == "gap" else ["a.py"]
    result = runtime.run(
        TaskSpec(
            task_id="probe",
            objective="change " + " and ".join(targets),
            workspace=str(root),
            obligations=tuple(
                Obligation(id=name, kind=PropositionKind.FILE_CHANGED, target=name)
                for name in targets
            ),
            budget=Budget(max_plan_rounds=3, max_audit_rounds=1),
        ),
        strategy,
    )
    assert ledger.verify().valid
    started = [
        e.payload["tool"] for e in ledger.read() if e.kind.value == "tool_started"
    ]
    assert started == ["apply_patch"]
    assert (root / "a.py").read_bytes() == b"x = 1\n"
    counts["writes"] = len(started)
    return {**counts, "evidence": result.evidence_status.value}


if __name__ == "__main__":
    expected = {
        "baseline": (1, 1, 0, "verified"),
        "duplicate_control": (2, 1, 1, "verified"),
        "repair": (2, 1, 0, "verified"),
        "gap": (3, 3, 0, "partial"),
    }
    for case, values in expected.items():
        with TemporaryDirectory() as tmp:
            report = measure(Path(tmp), case)
            print(case, json.dumps(report, sort_keys=True))
            assert (
                tuple(
                    report[k]
                    for k in ("planner", "finisher", "exact_repeats", "evidence")
                )
                == values
            )
