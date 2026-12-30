"""Offline measurement of fact indexing in the two fixed finish-runtime plans."""

import json
import runpy
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from xenon.kernel.contracts import FsWrite, ReceiptStatus, ToolReceipt
from xenon.kernel.controller import index_facts
from xenon.ledger.events import receipt_from_payload
from xenon.ledger.store import Ledger


def observe(run):
    """Count actual calls, keeping only synthetic fact IDs in process."""
    counts = Counter()
    prefixes = {}
    active = []
    rows = []

    def probe(frame, event, result):
        code = frame.f_code
        if code is receipt_from_payload.__code__ and event == "call":
            counts["decoded"] += 1
        if code is not index_facts.__code__:
            return
        if event == "call":
            ledger = frame.f_locals["ledger"]
            cutoff = frame.f_locals["up_to_seq"]
            watermark = ledger.watermark()
            seq = watermark if cutoff is None else min(cutoff, watermark)
            key = (getattr(ledger, "_ledger", ledger), seq)
            caller = frame.f_back
            name = Path(caller.f_code.co_filename).stem + "." + caller.f_code.co_name
            active.append((key, name, cutoff, counts["decoded"]))
        elif event == "return":
            key, name, cutoff, prior = active.pop()
            if result is None:
                return
            ids = [(f.fact_id, f.receipt_id) for f in result]
            repeated = key in prefixes
            assert prefixes.setdefault(key, ids) == ids
            rows.append(
                dict(
                    seq=key[1],
                    caller=name,
                    cutoff=cutoff,
                    repeated=repeated,
                    decoded=counts["decoded"] - prior,
                )
            )

    previous = sys.getprofile()
    sys.setprofile(probe)
    try:
        run()
    finally:
        sys.setprofile(previous)
    return dict(
        index_calls=len(rows),
        prefixes=len(prefixes),
        decoded=counts["decoded"],
        repeated_decodes=sum(r["decoded"] for r in rows if r["repeated"]),
        rows=rows,
    )


def controls():
    for name in ("left", "right"):
        ledger = Ledger.in_memory(name)
        for i in (1, 2):
            ledger.append_receipt(
                ToolReceipt(
                    receipt_id=f"{name}-{i}",
                    call_id=str(i),
                    task_id=name,
                    tool="edit",
                    status=ReceiptStatus.OK,
                    effects=(FsWrite(paths=(f"{name}-{i}.py",)),),
                )
            )
            current = index_facts(ledger)
            assert len(current) == i
            assert current[-1].receipt_id == f"{name}-{i}"
            assert index_facts(ledger, up_to_seq=1) == current[:1]


def measure():
    exercise = runpy.run_path(str(Path(__file__).with_name("run.py")))["exercise"]
    control = observe(controls)
    assert (control["index_calls"], control["prefixes"]) == (8, 4)
    assert [r["cutoff"] for r in control["rows"]] == [None, 1] * 4
    for broken in (False, True):
        with TemporaryDirectory() as first, TemporaryDirectory() as second:
            baseline = exercise(Path(first), broken)
            output = Path(second) / "counts.json"
            command = (
                sys.executable,
                "-I",
                str(Path(__file__).resolve()),
                "--record",
                str(output),
            )
            measured = exercise(Path(second), broken, instrument=command)
            assert baseline == measured
            stats = json.loads(output.read_text())
            assert stats["index_calls"] >= stats["prefixes"] > 0
            assert stats["decoded"] > 0
            print(json.dumps({**measured, **stats}, sort_keys=True))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions must be enabled")
    if sys.argv[1:2] == ["--record"]:
        from xenon.main import cli

        destination = Path(sys.argv[2])
        del sys.argv[1:3]

        def execute():
            try:
                cli()
            except SystemExit as exc:
                if exc.code not in (None, 0):
                    raise

        destination.write_text(json.dumps(observe(execute)))
    else:
        measure()
