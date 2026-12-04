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
import { appendFileSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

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

// The recorder's own naming rule (xenon/trace.py: trace_path).  Kept in step by
// the round-trip test: a sidecar the reader cannot find is not a declaration.
const safeSession = (value) =>
  String(value || "").replace(/[^A-Za-z0-9._-]/g, "-") || "session";
const ledgerDir = () =>
  TRACE_DIR || process.env.XENON_LEDGER_DIR || join(homedir(), ".xenon", "ledger");

export default function xenonTrace(pi) {
  let child = null;
  let session = "";
  let buffered = [];
  let dropped = 0;
  let retry = null;
  let disabledUntil = 0;
  // How many lines this adapter handed to a recorder, and how many the ledger
  // actually gained.  A write callback only proves the bytes reached the pipe:
  // measured, eleven of twelve events were queued into a recorder that then
  // died, every callback fired, nothing threw, and the buffer was empty.  The
  // only honest acknowledgement is the record itself.
  let sentTotal = 0;
  let baselineLines = 0;

  const traceFile = () => join(ledgerDir(), `trace-${safeSession(session)}.jsonl`);

  const recordedLines = () => {
    try {
      const text = readFileSync(traceFile(), "utf8");
      return text.split("\n").filter((line) => line.trim()).length;
    } catch {
      return 0;
    }
  };

  const writeLine = (line) => {
    sentTotal += 1;
    try {
      child.stdin.write(line + "\n");
    } catch {
      sentTotal -= 1;
      child = null;
      scheduleFlush(1000);
    }
  };

  // Cross-check the two channels: what we sent, what the ledger kept.
  const reconcile = (reason) => {
    const written = Math.max(0, recordedLines() - baselineLines);
    const missing = sentTotal - written;
    if (missing > 0) declareGap(reason, missing);
    baselineLines += written;
    sentTotal = 0;
  };

  const spawnRecorder = () => {
    const args = ["record", "--session", session];
    if (TRACE_DIR) args.push("--trace-dir", TRACE_DIR);
    const proc = spawn(BIN, args, { stdio: ["pipe", "ignore", "ignore"] });
    proc.on("error", () => {
      child = null;
    });
    proc.on("exit", (code) => {
      if (child === proc) child = null;
      // The child is gone; whatever it did not append is now knowable.
      reconcile("recorder exited before writing everything");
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

  // One timer, never a pile of them: five calls to `flush` used to mean five
  // reconnects racing for the same lock.
  const scheduleFlush = (delay = 250) => {
    if (retry) return;
    retry = setTimeout(() => {
      retry = null;
      flush();
    }, delay);
    if (typeof retry.unref === "function") retry.unref();
  };

  const sendRaw = (event) => {
    const line = JSON.stringify(event);
    if (!child) {
      buffered.push(line);
      scheduleFlush();
      return;
    }
    writeLine(line);
  };

  // Say the loss out loud, next to the ledger the reader will open.  At
  // shutdown there may be no recorder left to write a trace_gap, and "nothing
  // recorded" must never be readable as "nothing happened" (#496).
  const declareGap = (reason, missed) => {
    const record = {
      session,
      reason: `${reason} (${missed} event(s) not recorded)`,
      at: Date.now() / 1000,
      adapter: "pi",
    };
    try {
      appendFileSync(
        join(ledgerDir(), `trace-${safeSession(session)}.gaps.jsonl`),
        JSON.stringify(record) + "\n",
        "utf8",
      );
    } catch {
      // Best effort by design: a sidecar that cannot be written must not take
      // the harness down with it.
    }
  };

  const flush = () => {
    if (Date.now() < disabledUntil) {
      scheduleFlush(disabledUntil - Date.now() + 50);
      return;
    }
    if (retry) {
      clearTimeout(retry);
      retry = null;
    }
    if (!child) {
      child = spawnRecorder();
      if (!child) {
        // Still down. Keep the buffered events and retry: dropping them
        // silently is the one thing this adapter must never do.
        scheduleFlush(1000);
        return;
      }
    }
    // Only the overflow is lost; the buffer is about to be written.  Declaring
    // `buffered.length` as missed and then discarding the buffer (the old
    // behaviour) reported the window as lost *and* lost it.
    if (dropped > 0) {
      sendRaw({ op: "gap", reason: "adapter buffer overflow", missed: dropped });
      dropped = 0;
    }
    const pending = buffered;
    buffered = [];
    for (const line of pending) writeLine(line);
  };

  const send = (event) => {
    const line = JSON.stringify(event);
    if (!child || Date.now() < disabledUntil) {
      // Keep the tool path fast: buffer, and make sure something will come
      // back for it.  Without the schedule these events sat here until
      // shutdown — which then wrote nothing and said nothing.
      buffered.push(line);
      if (buffered.length > MAX_BUFFERED) {
        buffered.shift();
        dropped += 1;
      }
      scheduleFlush();
      return;
    }
    writeLine(line);
  };

  pi.on("session_start", async (_event, ctx) => {
    try {
      session = ctx.sessionManager.getSessionId() || `pi-${Date.now()}`;
    } catch {
      session = `pi-${Date.now()}`;
    }
    baselineLines = recordedLines();
    sentTotal = 0;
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
    // Last chance, and the only place where "we could not write" has no
    // recorder left to say it.  Flush synchronously; whatever still cannot be
    // written goes to the sidecar, which `xenon closure` already reads.
    const unwritten = dropped + (child ? 0 : buffered.length);
    dropped = 0;
    if (buffered.length > 0 && child) {
      for (const line of buffered) writeLine(line);
      try {
        child.stdin.end();
      } catch {
        // Already gone; reconcile() below counts what actually landed.
      }
      buffered = [];
    }
    // Wait for the pipe to drain before counting: the write callbacks are the
    // only signal that the recorder had its chance.
    await new Promise((resolve) => setTimeout(resolve, 50));
    reconcile("session ended before the recorder caught up");
    if (unwritten > 0) declareGap("events discarded at shutdown", unwritten);
    // EOF is how a well-behaved recorder finishes and exits.  Leaving the pipe
    // open kept the child — and the harness — alive past the session.
    try {
      child?.stdin.end();
    } catch {
      // Already gone; nothing to close.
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
