"""Minimal, offline measurement of the code-mode gap (Pi/Codex vs Xenon).

Question: when a task needs several fine-grained steps (read a few files,
compute, write one result), what does Xenon actually gain and lose by
collapsing them into one ``run_script`` versus issuing individual tools?

This drives the *real* ``LegacyToolGateway`` (no model, no network) down two
paths that produce the same on-disk result, then compares what each path left
on the ledger as typed effects.  The point is not the arithmetic; it is that
``run_script`` is a leaf whose internal I/O leaves no ``FsRead``/``FsWrite``
fact, so the evidence layer cannot see it.

Reproduce:  ``python docs/evidence/codemode-gap/measure_codemode_gap.py``
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path

from xenon.catalog.gateway import LegacyToolGateway
from xenon.kernel.contracts import ToolCall
from xenon.utils.token_estimate import estimate_text_tokens


@dataclass
class Services:
    workspace: str
    task_id: str = "codemode-gap"
    current_step_id: str | None = None


def _kinds(receipt) -> list[str]:
    return [type(effect).__name__ for effect in receipt.effects]


def _tokens(receipt) -> int:
    return estimate_text_tokens(receipt.observation or "")


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td)
        (ws / "a.txt").write_text("10\n", encoding="utf-8")
        (ws / "b.txt").write_text("20\n", encoding="utf-8")
        (ws / "c.txt").write_text("30\n", encoding="utf-8")

        gateway = LegacyToolGateway(specs=(), workspace=ws)
        services = Services(workspace=str(ws))

        # Path A: individual tools — 3 reads + 1 write.
        path_a = [
            gateway.execute(
                ToolCall(spec_name="read", params={"file_path": name}),
                services,
            )
            for name in ("a.txt", "b.txt", "c.txt")
        ]
        path_a.append(
            gateway.execute(
                ToolCall(
                    spec_name="write_file",
                    params={"file_path": "sum_tools.txt", "content": "60\n"},
                ),
                services,
            )
        )

        # Path B: one run_script that does the same read/compute/write.
        code = (
            "import pathlib\n"
            "vals = [int(pathlib.Path(p).read_text().strip()) "
            "for p in ('a.txt', 'b.txt', 'c.txt')]\n"
            "pathlib.Path('sum_script.txt').write_text(str(sum(vals)) + '\\n')\n"
            "print(sum(vals))\n"
        )
        path_b = [
            gateway.execute(
                ToolCall(
                    spec_name="run_script",
                    params={"language": "python", "code": code, "cwd": str(ws)},
                ),
                services,
            )
        ]

        on_disk = {
            "sum_tools.txt": (ws / "sum_tools.txt").exists(),
            "sum_script.txt": (ws / "sum_script.txt").exists(),
        }

        print("=== code-mode gap: individual tools vs one run_script ===\n")
        for label, receipts in (("A. individual tools", path_a), ("B. run_script", path_b)):
            calls = len(receipts)
            kinds = [kind for receipt in receipts for kind in _kinds(receipt)]
            tokens = sum(_tokens(receipt) for receipt in receipts)
            statuses = [receipt.status.value for receipt in receipts]
            print(f"{label}:")
            print(f"  tool calls (round-trips) : {calls}")
            print(f"  receipt statuses         : {statuses}")
            print(f"  typed effects on ledger  : {len(kinds)} {kinds}")
            print(f"  model-observation tokens : {tokens} (est.)")
            print()

        print("on-disk results (both paths really wrote a file):")
        for name, exists in on_disk.items():
            print(f"  {name}: {'exists' if exists else 'MISSING'}")
        print()
        print("Key finding: both files exist on disk, but only sum_tools.txt")
        print("(written by write_file) has a FsWrite fact on the ledger;")
        print("sum_script.txt (written inside run_script) has none, so a")
        print("claim 'I wrote sum_script.txt' cannot be verified V0/V1/V2.")


if __name__ == "__main__":
    main()
