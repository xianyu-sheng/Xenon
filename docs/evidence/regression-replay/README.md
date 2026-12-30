# Cross-check one shipping history

From the repository root, use a fresh virtual environment with the checkout
installed in editable mode. Install dependencies once, then run offline.

```sh
python -m pip install -e ".[dev]"
python docs/evidence/regression-replay/run.py
python docs/evidence/regression-replay/run.py
```

Each invocation should exit zero and print these six lines:

```text
report: fixed_for_scenario (0 -> 8)
CLI: failed -> passed
MCP: integrity.valid=True
report: LedgerError
CLI: exit 2
MCP: integrity.valid=False
```

The first three lines describe an order worth 199 with an expected fee of 8.
Only the paired report checks the original mismatch and the corrected fee.
Replay shows the exact test's two outcomes. The read-only MCP server checks
ledger integrity and makes no claim about the shipping rule.

The second three lines use the same trial and file after changing only the
first event's requirement to 9. The JSON remains readable and the stored
tip stays unchanged. A tool error or a different exit code fails the script.

Each invocation creates its own temporary directory and runs real local
pytest, CLI and stdio MCP processes. Each evidence request starts a new server
and closes it before continuing. No user ledger, provider key, network call
or model is needed. This covers the synthetic scenario only.

## Did the implementation change, or just the assertion? (#581)

With the same setup, run this twice in succession:

```sh
python docs/evidence/regression-replay/run.py --compare && python docs/evidence/regression-replay/run.py --compare
```

Both candidates start with the same files. `fee(199)` returns 0, so
`assert fee(199) == 8` fails. A fixes the implementation. B changes only
`== 8` to `>= 0`. Here is the output of one run:

```text
case | changed | self node | frozen outcome(actual) | verdict | MCP self/pair
A | shipping.py | test_fee.py::test_fee failed -> passed | failed(0) -> passed(8) | fixed_for_scenario | True/True
B | test_fee.py | test_fee.py::test_fee failed -> passed | failed(0) -> failed(0) | unverified | True/True
```

- **Self:** `changed` compares the fixture files byte for byte. Each arm's
  `self.jsonl` holds two real `run_tests` receipts. `case_history` selects
  the full node ID, not the assertion that ran under that name.
- **Frozen:** before either self-test, `Regression` freezes `check(fee(199))`
  and expected value 8 outside both self-test directories. Each `pair.jsonl`
  records separate baseline and candidate runs. Only `shipping.py` comes
  from the implementation; the script checks its bytes against the self-test
  candidate. The table prints outcomes and actual fees from `report()['runs']`
  and the unmodified `report()['verdict']`. B has identical implementation
  snapshots: the report says `unverified`, not `fixed_for_scenario`, even
  though the frozen retry visibly fails. There is no paired verdict on the
  self-test ledger.
- **MCP:** `integrity.valid` for self and pair checks each chain, not whether
  the assertion was weakened. All four ledgers are disposable. A's result
  only covers this order; it says nothing about other prices or boundaries.
