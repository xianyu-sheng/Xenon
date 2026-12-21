# Can Xenon answer a simple workspace question?

Run from a source checkout with Xenon installed. The three fixed tasks ask for
one configuration value in English and Chinese, then the relative path of a
file containing a marker. Each task gets a fresh three-file workspace, a
separate ledger and the interactive RuntimeAdapter in read-only mode.

```sh
python -m evals.basic_tasks
python -m pytest -q tests/test_basic_tasks.py tests/test_lookup_evidence.py tests/test_eval_kernel_runner.py
```

When the runtime requests a model, the default client supplies scripted proposals **and answers**. This checks
routing, real file tools and the scorer. It says nothing about a model’s
ability to solve the task. The tests also inject a missing path, a refused
shell proposal, a wrong answer, and an answer obtained without the right source.

For real inference, start a local OpenAI-compatible llama.cpp server and run:

```sh
llama-server -m qwen2.5-coder-1.5b-instruct-q4_k_m.gguf --host 127.0.0.1 --port 18217 -t 3 -c 12288 -np 1 --no-webui --no-warmup
python -m evals.basic_tasks --port 18217
```

The client sends text protocol messages to loopback with temperature 0, seed
42, at most 256 output tokens per call, eight calls and nine runtime steps
per case. A nonzero exit means at least one task failed. This is a small
diagnostic, not a test of hosted models or native function calling.

## How to interpret the output

- A pass requires the exact answer after trimming whitespace, a successful
  receipt with the expected source path and fixture content, an intact ledger
  and an unchanged final file tree. A search hit must include the actual line.
  A file name alone cannot establish a value.
- Runtime phase, delivery acceptance and evidence status are independent.
  An exact answer to a fixture does not promote a partial audit to verified.
- The calls list records client attempts by phase. Usage totals come from
  ledger model_usage events, with estimates counted separately. Missing
  telemetry is null. Tool counts reflect receipts, excluding policy refusals.
- This check compares final bytes and paths. It does not monitor transient
  writes or prove that the model reasoned from the source.

## Exact value lookups

In interactive read-only mode, try either request with a flat file containing
`build_no=001` in the workspace root.

- `Read build.cfg and return only the value of build_no.`
- `读取 build.cfg，只返回 build_no 的值。`

The normal plan, permission checks and read tool still run. A single complete
read can supply the literal answer without a model call. Each nonblank line
must be a simple ASCII assignment with a unique key. The shortcut accepts
simple basenames ending in .txt, .cfg or .conf and a maximum of 8192 ASCII
characters. Comments, quoted values, sections and duplicate keys are outside
this grammar. Other requests or unclear results can still use the model.

The report independently checks the current run's tool start, receipt, V0
verdict and delivered answer. It records the matching fact in
`status.lookup_fact_id`. A search snippet or partial read cannot establish
key uniqueness. Verification refers to the recorded observation. It does
not assert that the file has stayed unchanged since then.

The two value probes now exercise this deterministic path. The marker probe
still exercises model planning and finishing. These three probes should
therefore not be used to estimate model accuracy.

With the same local inference setup described below, a fresh wheel produced
the following single run after the lookup change.

| Task | Model calls | Tool receipts | Exact answer | Runtime evidence |
|---|---:|---|---|---|
| English value | 0 | 1 read | `cedar-7139` | verified |
| Chinese value | 0 | 1 read | `cedar-7139` | verified |
| Relative path | 3 | 1 search | `notes.txt` | partial |

Only the last task sent messages to the server (5,166 tokens). Its exact
fixture answer does not prove a general ability to verify search results.

## Historical local diagnostic at e046e28

Linux CPU, llama.cpp b13543, Qwen2.5-Coder-1.5B-Instruct Q4_K_M
(SHA-256 `cc324af070c2ecbfd324a30884d2f951a7ff756aba85cb811a6ec436933bb046`).
The baseline used the wheel at `d71cd05` and a logging client with the same
tasks, model parameters and call cap. All three baseline runs requested a
ninth call and stopped without returning an answer. The baseline counts
include only the eight completed responses, using the server’s usage data.

The first revision removed write requirements from read-only plans. In a
repeat run, all three tasks finished in three calls each but only two passed.
The Chinese lookup returned the entire assignment instead of just the value.
The final prompt clarifies value-only answers. The scorer still requires
exact output and accepts a matching search line as well as a file read.

| Task | Baseline calls / tokens | Final calls / tokens | Final receipt | Exact answer |
|---|---:|---:|---|---|
| English value | 8 / 15,529 | 3 / 5,185 | read | `cedar-7139` |
| Chinese value | 8 / 15,515 | 3 / 5,258 | search | `cedar-7139` |
| Relative path | 8 / 14,840 | 3 / 5,305 | search | `notes.txt` |

All three final runs were accepted with **partial** runtime evidence. Each
had an intact ledger, an unchanged workspace and one successful tool receipt.
These fixtures informed prompt development. One final run per prompt is a
regression example, not an estimate of performance on unseen tasks.
