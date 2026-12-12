import { execFileSync } from "node:child_process";
import {
  SessionManager,
  ExtensionRunner,
  discoverAndLoadExtensions,
  createWriteToolDefinition,
} from "@mariozechner/pi-coding-agent";
import {
  mkdtempSync,
  mkdirSync,
  writeFileSync,
  readFileSync,
  readdirSync,
} from "node:fs";
import { join, resolve } from "node:path";
import { tmpdir } from "node:os";
import assert from "node:assert/strict";
const root = mkdtempSync(join(tmpdir(), "pi-xenon-"));
const workspace = join(root, "work"),
  ledgerDir = join(root, "ledger");
mkdirSync(workspace);
const configFile = join(root, "config.json");
process.env.XENON_CHECKPOINT_CONFIG = configFile;
delete process.env.XENON_ACTOR;
const bench = process.env.XENON_BENCH;
const reloadFile = bench === "reuse" ? join(root, "revision") : undefined;
if (reloadFile) writeFileSync(reloadFile, "1");
const claims = [{ target: "calc.py", python_symbol: "multiply" }];
async function open(actor, checkpointId) {
  writeFileSync(
    configFile,
    JSON.stringify({
      workspace,
      ledgerDir,
      claims,
      actor,
      checkpointId,
      reloadFile,
    }),
  );
  const { extensions, errors, runtime } = await discoverAndLoadExtensions(
    [resolve("integrations/pi/xenon-checkpoints/index.js")],
    workspace,
    root,
  );
  assert.deepEqual(errors, []);
  const runner = new ExtensionRunner(
    extensions,
    runtime,
    workspace,
    SessionManager.inMemory(workspace),
    {},
  );
  await runner.emit({ type: "session_start", reason: "startup" });
  return runner;
}
const writer = await open("Writer");
const pointer = join(ledgerDir, "pi-sessions");
const key = readFileSync(join(pointer, readdirSync(pointer)[0]), "utf-8");
const editor = !bench && (await open("Editor", key));
const tool = createWriteToolDefinition(workspace);
async function invoke(runner, content, id) {
  const input = { path: "calc.py", content };
  const event = { toolName: "write", toolCallId: id, input };
  await runner.emitToolCall({ ...event, type: "tool_call" });
  const result = await tool.execute(id, input);
  await runner.emitToolResult({
    ...event,
    type: "tool_result",
    isError: false,
    content: result.content,
  });
}
if (bench) {
  const times = [];
  for (let i = 0; i < 20; i++) {
    if (i === 10 && reloadFile) writeFileSync(reloadFile, "2");
    const t = performance.now();
    await invoke(
      writer,
      "def multiply(a,b): return a*b + " + i + "\n",
      "call-" + i,
    );
    times.push(performance.now() - t);
  }
  await writer.emit({ type: "session_shutdown", reason: "quit" });
  times.sort((a, b) => a - b);
  console.log(bench, "median ms", (times[9] + times[10]) / 2);
} else {
  await invoke(writer, "def multiply(a,b): return a*b\n", "call-1");
  await invoke(editor, "# def multiply(a,b): return a*b\n", "call-1");
  await invoke(writer, "def multiply(a,b): return a*b\n", "call-2");
}
function verify(args) {
  const messages = [
    {
      id: 1,
      method: "initialize",
      params: {
        protocolVersion: "2025-06-18",
        capabilities: {},
        clientInfo: { name: "pi-example", version: "1" },
      },
    },
    { method: "notifications/initialized" },
    {
      id: 2,
      method: "tools/call",
      params: {
        name: "xenon_verify",
        arguments: { checkpoint_id: key, ...args },
      },
    },
  ];
  const output = execFileSync(
    process.env.XENON_BIN || "xenon",
    [
      "mcp-serve",
      "--workspace",
      workspace,
      "--permission",
      "read-only",
      "--ledger-dir",
      ledgerDir,
    ],
    {
      encoding: "utf8",
      timeout: 15000,
      input:
        messages
          .map((m) => JSON.stringify({ jsonrpc: "2.0", ...m }))
          .join("\n") + "\n",
    },
  );
  const result = JSON.parse(output.trim().split("\n").at(-1)).result;
  assert.equal(result.isError, false, result.content[0].text);
  return JSON.parse(result.content[0].text);
}
const finish = verify({ checkpoint: "finish", claims });
const replay = verify({ checkpoint: "replay" });
assert.deepEqual(replay, finish);
if (bench) {
  assert.equal(replay.event.seq, 42);
  assert.equal(replay.timeline.filter((row) => row.changes.length).length, 20);
} else {
  assert.equal(replay.event.seq, 8);
  const rows = replay.timeline
    .filter((row) => row.action === "after")
    .map((row) => [
      row.operation.reported_actor,
      row.operation.call_id,
      row.changes[0].symbol_changes[0].action,
    ]);
  assert.deepEqual(rows, [
    ["Writer", "call-1", "add"],
    ["Editor", "call-1", "delete"],
    ["Writer", "call-2", "add"],
  ]);
  console.table(rows);
  console.log("Restart and replay matched all 8 events.");
  console.log("Temporary directory:", root);
}
