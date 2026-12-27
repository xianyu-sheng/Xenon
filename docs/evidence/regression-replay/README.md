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
