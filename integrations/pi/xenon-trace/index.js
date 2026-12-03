// Xenon tee for Pi (#496).
//
// Placement matters more than anything else in this file: Xenon does not run
// these tools, does not see their internals, and does not block them. It sits on
// Pi's tool boundary and copies what flows past:
//
//   Pi → tool_call  → [this] → the real tool (unchanged) → tool_result → [this] → Pi
//
// Fail-open, deliberately: if Xenon cannot be reached, the tool still runs and
// the adapter reports a *gap* afterwards. "Nothing recorded" must never be
// readable as "nothing happened", and the tool must never be slower or weaker
// because we are watching.
//
// Install: copy this directory to ~/.pi/agent/extensions/xenon-trace/ (global)
// or .pi/extensions/ (project), then /reload. Requires `xenon` on PATH, or set
// XENON_BIN to the executable.

import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";

// Resolve the recorder without hardcoding a machine path: env first, then a
// config.json next to this file (installed copies), then PATH.
let CONFIG = {};
try {
  CONFIG = JSON.parse(readFileSync(new URL("./config.json", import.meta.url), "utf-8"));
} catch {
  CONFIG = {};
}
const BIN = process.env.XENON_BIN || CONFIG.bin || "xenon";
const TRACE_DIR = process.env.XENON_TRACE_DIR || CONFIG.traceDir || "";
const MAX_BUFFERED = 500;

export default function xenonTrace(pi) {
  let child = null;
  let session = "";
  let buffered = [];
  let dropped = 0;
  let retry = null;
  let disabledUntil = 0;

  const spawnRecorder = () => {
    const args = ["record", "--session", session];
    if (TRACE_DIR) args.push("--trace-dir", TRACE_DIR);
    const proc = spawn(BIN, args, { stdio: ["pipe", "ignore", "ignore"] });
    proc.on("error", () => {
      child = null;
    });
    proc.on("exit", (code) => {
      if (child === proc) child = null;
      if (code === 3) {
        // Another window owns this session's ledger. Writing from two
        // recorders interleaves lines and breaks the chain, so this adapter
        // backs off instead of fighting for the file; Xenon recorded the
        // reason in the sidecar gap file.  Backoff, not "disabled": a stale
        // lock from a killed process must not silence the rest of the session.
        // Keep the events.  The owner may be our own orphaned child (a stale
        // lock): when it dies, the retry must be able to prove the gap and
        // still write what happened, instead of silently losing the window.
        disabledUntil = Date.now() + 15_000;
        scheduleFlush();
      } else if (buffered.length > 0) {
        scheduleFlush();
      }
    });
    // EPIPE arrives as a stream error, not a throw: a dead recorder must not
    // take the session down with it.
    proc.stdin.on("error", () => {
      child = null;
      // EPIPE arrives asynchronously after the child died; without this the
      // next event buffers but nothing ever retries.
      scheduleFlush();
    });
    return proc;
  };

  const flush = () => {
    if (Date.now() < disabledUntil) {
      scheduleFlush();
      return;
    }
    if (retry) {
      clearTimeout(retry);
      retry = null;
    }
    if (!child) {
      // Reconnect, then *state* what was lost before writing anything else.
      child = spawnRecorder();
      if (!child) {
        // Still down. Keep the buffered events and try again: dropping them
        // silently is the one thing this adapter must never do.
        scheduleFlush();
        return;
      }
      if (buffered.length > 0 || dropped > 0) {
        sendRaw({ op: "gap", reason: "xenon unreachable", missed: buffered.length + dropped });
        buffered = [];
        dropped = 0;
      }
    }
    const pending = buffered;
    buffered = [];
    for (const line of pending) {
      try {
        child.stdin.write(line + "\n");
      } catch {
        buffered.push(line);
        child = null;
        break;
      }
    }
  };

  const send = (event) => {
    if (!child || Date.now() < disabledUntil) {
      // Keep the tool path fast: buffer, and let `flush` declare the gap.
      buffered.push(JSON.stringify(event));
      if (buffered.length > MAX_BUFFERED) {
        buffered.shift();
        dropped += 1;
      }
      return;
    }
    try {
      child.stdin.write(JSON.stringify(event) + "\n");
    } catch {
      buffered.push(JSON.stringify(event));
      child = null;
    }
  };

  pi.on("session_start", async (_event, ctx) => {
    try {
      session = ctx.sessionManager.getSessionId() || `pi-${Date.now()}`;
    } catch {
      session = `pi-${Date.now()}`;
    }
    child = spawnRecorder();
  });

  pi.on("tool_call", async (event) => {
    send({
      op: "start",
      call_id: event.toolCallId,
      tool: event.toolName,
      args: event.input || {},
      parent_id: event.parentToolCallId || null,
      actor: "pi",
    });
  });

  pi.on("tool_result", async (event) => {
    send({
      op: "end",
      call_id: event.toolCallId,
      tool: event.toolName,
      status: event.isError ? "failed" : "ok",
      observation: summarize(event.content),
      error: event.isError ? summarize(event.content) : "",
    });
  });

  pi.on("session_shutdown", async () => {
    for (const line of buffered) {
      try {
        child?.stdin.write(line + "\n");
      } catch {
        misses += 1;
      }
    }
    buffered = [];
    try {
      child?.stdin.end();
    } catch {
      misses += 1;
    }
    child = null;
  });
}

/** Bounded on purpose: the record is 2000 chars per arg, same as Xenon's cap. */
function summarize(content) {
  try {
    if (!Array.isArray(content)) return "";
    const text = content
      .map((part) => (part && part.type === "text" ? part.text : ""))
      .filter(Boolean)
      .join("\n");
    return text.length > 2000 ? text.slice(0, 2000) : text;
  } catch {
    return "";
  }
}
