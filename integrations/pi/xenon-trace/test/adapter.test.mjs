// The tee's recovery paths, tested the way a harness would drive them (#508).
//
// Why these tests exist: a real session lost about a fifth of its call pairs
// while every write "succeeded".  `child.stdin.write` is asynchronous — bytes
// handed to a recorder that then dies are gone, nothing throws, and the buffer
// is empty.  The invariant is not "never lose an event"; it is "if you lose
// one, the record says so".
//
// The adapter is loaded from a temp copy with exactly one line substituted: the
// spawn call, because a `.mjs` cannot be exec'd directly on Windows.  Everything
// under test (handlers, buffering, reconcile, sidecar) is byte-identical, and
// `test_only_the_launch_line_differs` pins that.

import { strict as assert } from "node:assert";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync, existsSync, chmodSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { test } from "node:test";

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, "..", "index.js");
const SPAWN_LINE = 'const proc = spawn(BIN, args, { stdio: ["pipe", "ignore", "ignore"] });';
const PATCHED_LINE =
  'const proc = spawn(process.execPath, [process.env.FAKE_BIN, ...args], { stdio: ["pipe", "ignore", "ignore"] });';

const FAKE = `#!/usr/bin/env node
import { appendFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";

const argv = process.argv.slice(2);
const session = argv[argv.indexOf("--session") + 1] || "session";
const at = argv.indexOf("--trace-dir");
const dir = at >= 0 ? argv[at + 1] : join(process.env.HOME || ".", ".xenon", "ledger");
const safe = String(session).replace(/[^A-Za-z0-9._-]/g, "-") || "session";
const target = join(dir, \`trace-\${safe}.jsonl\`);
mkdirSync(dirname(target), { recursive: true });
const exitAfter = Number(process.env.FAKE_EXIT_AFTER || 0);
const exitCode = Number(process.env.FAKE_EXIT_CODE || 0);
let count = 0;
let buffer = "";
process.stdin.setEncoding("utf8");
process.stdin.on("end", () => process.exit(0));
process.stdin.on("data", (chunk) => {
  buffer += chunk;
  for (;;) {
    const index = buffer.indexOf(String.fromCharCode(10));
    if (index < 0) break;
    const line = buffer.slice(0, index);
    buffer = buffer.slice(index + 1);
    if (!line.trim()) continue;
    appendFileSync(target, line + String.fromCharCode(10), "utf8");
    count += 1;
    if (exitAfter && count >= exitAfter) process.exit(exitCode);
  }
});
`;

function workspace(env = {}) {
  const dir = mkdtempSync(join(tmpdir(), "xenon-tee-"));
  const fake = join(dir, "fake-recorder.mjs");
  writeFileSync(fake, FAKE, "utf8");
  chmodSync(fake, 0o755);

  const source = readFileSync(SOURCE, "utf8");
  const patched = source.replace(SPAWN_LINE, PATCHED_LINE);
  const adapter = join(dir, "adapter.mjs");
  writeFileSync(adapter, patched, "utf8");
  return { dir, fake, adapter, source, patched, env };
}

async function drive(space, { session = "repro", pairs = 3 } = {}) {
  const dir = space.dir;
  Object.assign(process.env, {
    FAKE_BIN: space.fake,
    XENON_TRACE_DIR: dir,
    ...space.env,
  });
  for (const key of Object.keys(space.env)) process.env[key] = String(space.env[key]);

  const handlers = {};
  const crashes = [];
  const onCrash = (err) => crashes.push(String((err && err.message) || err));
  process.on("uncaughtException", onCrash);
  process.on("unhandledRejection", onCrash);

  const { default: adapter } = await import(`${pathToFileURL(space.adapter).href}?v=${Math.random()}`);
  adapter({ on: (name, fn) => { handlers[name] = fn; } });

  await handlers.session_start({}, { sessionManager: { getSessionId: () => session } });
  await new Promise((resolve) => setTimeout(resolve, 150));

  for (let index = 0; index < pairs; index += 1) {
    await handlers.tool_call({ toolCallId: `s${index}`, toolName: "bash", input: { command: `echo ${index}` } });
    await handlers.tool_result({
      toolCallId: `s${index}`,
      toolName: "bash",
      isError: false,
      content: [{ type: "text", text: `out${index}` }],
    });
  }

  await new Promise((resolve) => setTimeout(resolve, 250));
  await handlers.session_shutdown({});
  await new Promise((resolve) => setTimeout(resolve, 100));
  process.off("uncaughtException", onCrash);
  process.off("unhandledRejection", onCrash);

  const safe = String(session).replace(/[^A-Za-z0-9._-]/g, "-") || "session";
  const trace = join(dir, `trace-${safe}.jsonl`);
  const sidecar = join(dir, `trace-${safe}.gaps.jsonl`);
  const rows = existsSync(trace)
    ? readFileSync(trace, "utf8").split("\n").filter(Boolean).map((line) => JSON.parse(line))
    : [];
  const gaps = existsSync(sidecar)
    ? readFileSync(sidecar, "utf8").split("\n").filter(Boolean).map((line) => JSON.parse(line))
    : [];
  return { rows, gaps, crashes };
}

test("only the launch line differs from the shipped adapter", () => {
  const space = workspace();

  assert.ok(space.source.includes(SPAWN_LINE), "the shipped file still spawns BIN");
  assert.ok(space.patched.includes(PATCHED_LINE));
  assert.equal(
    space.patched.replace(PATCHED_LINE, "<spawn>"),
    space.source.replace(SPAWN_LINE, "<spawn>"),
  );
});

test("a healthy recorder keeps every pair and declares nothing", async () => {
  const { rows, gaps, crashes } = await drive(workspace());

  assert.deepEqual(crashes, []);
  assert.equal(rows.filter((row) => row.op === "start").length, 3);
  assert.equal(rows.filter((row) => row.op === "end").length, 3);
  assert.deepEqual(gaps, []);
});

test("a recorder that dies mid-stream is declared, not forgotten", async () => {
  const { rows, gaps } = await drive(workspace({ FAKE_EXIT_AFTER: "1", FAKE_EXIT_CODE: "0" }), { pairs: 3 });

  // One line landed before the recorder went away; the other five are lost.
  assert.equal(rows.length, 1);
  assert.equal(gaps.length, 1);
  assert.match(gaps[0].reason, /5 event\(s\) not recorded/);
  assert.equal(gaps[0].session, "repro");
});

test("a lock-refused recorder (exit 3) is declared too, without a crash", async () => {
  const { gaps, crashes } = await drive(
    workspace({ FAKE_EXIT_AFTER: "1", FAKE_EXIT_CODE: "3" }),
    { pairs: 2 },
  );

  assert.deepEqual(crashes, []);
  assert.equal(gaps.length, 1);
  assert.match(gaps[0].reason, /3 event\(s\) not recorded/);
});

test("the sidecar name follows the recorder's own naming rule", async () => {
  // `xenon/trace.py: trace_path` replaces everything outside [A-Za-z0-9._-].
  // A session id containing a slash must not put the declaration in another
  // directory: `closure` would never find it.
  const space = workspace({ FAKE_EXIT_AFTER: "1", FAKE_EXIT_CODE: "0" });
  const { rows, gaps } = await drive(space, { session: "a/b c", pairs: 2 });

  assert.equal(rows.length, 1);
  assert.equal(gaps.length, 1);
  assert.ok(existsSync(join(space.dir, "trace-a-b-c.gaps.jsonl")));
  assert.ok(!existsSync(join(space.dir, "a")));
});

test("the recorder the CLI writes and the one the adapter counts agree", () => {
  // Cross-language contract: the adapter's sidecar must sit next to the ledger
  // `xenon closure` opens.  The Python side owns the rule; this pins the copy.
  const python = process.platform === "win32" ? "python" : "python3";
  const script = [
    "import json, sys",
    "from xenon.trace import trace_path",
    "print(json.dumps({'name': trace_path('a/b c', '/tmp').name}))",
  ].join("\n");
  const result = spawnSync(python, ["-c", script], {
    cwd: join(HERE, "..", "..", ".."),
    encoding: "utf8",
    env: { ...process.env, PYTHONIOENCODING: "utf-8" },
  });
  if (result.status !== 0) return; // the JS suite must not depend on the venv
  const name = JSON.parse(result.stdout.trim()).name;

  const safe = "a/b c".replace(/[^A-Za-z0-9._-]/g, "-") || "session";
  assert.equal(`trace-${safe}.jsonl`, name);
});
