# Can Xenon answer a simple workspace question?

Run from a source checkout with Xenon installed. The three fixed tasks ask for
one configuration value in English and Chinese, then the relative path of a
file containing a marker. Each task gets a fresh three-file workspace, a
separate ledger and the interactive RuntimeAdapter in read-only mode.

```sh
python -m evals.basic_tasks
python -m pytest -q tests/test_basic_tasks.py tests/test_eval_kernel_runner.py
```

The default client supplies scripted proposals **and answers**. This checks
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

## Local diagnostic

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
