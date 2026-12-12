// Opt-in, awaited content sampling. The existing nonblocking trace tee is independent.
import { createInterface } from "node:readline";
import { statSync } from "node:fs";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { isAbsolute, join } from "node:path";

// Serialize callbacks so each sample has one response. Never retry a write
// after losing a connection: the ledger may already contain that event.
function createClient(config) {
  let active,
    timer,
    revision,
    next = 0;
  let tail = Promise.resolve();
  function close() {
    clearTimeout(timer);
    active?.child.stdin.end();
    active = undefined;
  }
  function connect() {
    const child = spawn(
      process.env.XENON_BIN || "xenon",
      [
        "mcp-serve",
        "--workspace",
        config.workspace,
        "--permission",
        "read-only",
        "--ledger-dir",
        config.ledgerDir,
      ],
      { stdio: ["pipe", "pipe", "inherit"] },
    );
    const lines = createInterface({ input: child.stdout })[
      Symbol.asyncIterator
    ]();
    const transport = { child, lines };
    const stop = () => {
      if (active === transport) close();
      child.kill();
    };
    child.on("error", stop);
    child.stdin.on("error", stop);
    child.on("exit", () => {
      if (active === transport) close();
    });
    active = transport;
    return transport;
  }
  async function request(args) {
    clearTimeout(timer);
    try {
      const marker = config.reloadFile && statSync(config.reloadFile).mtimeMs;
      if (marker !== revision) close();
      revision = marker;
      const fresh = !active;
      const { child, lines } = active || connect();
      timer = setTimeout(() => child.kill("SIGKILL"), 15000);
      function send(method, params, id) {
        child.stdin.write(
          JSON.stringify({ jsonrpc: "2.0", method, params, id }) + "\n",
        );
      }
      async function rpc(method, params) {
        const id = ++next;
        send(method, params, id);
        const line = await lines.next();
        if (line.done) throw new Error("Xenon MCP disconnected");
        const response = JSON.parse(line.value);
        if (response.id !== id || response.error)
          throw new Error(response.error?.message || "Unexpected Xenon reply");
        return response.result;
      }
      if (fresh) {
        await rpc("initialize", {
          protocolVersion: "2025-06-18",
          capabilities: {},
          clientInfo: { name: "pi-checkpoints", version: "1" },
        });
        send("notifications/initialized", {});
      }
      const result = await rpc("tools/call", {
        name: "xenon_verify",
        arguments: args,
      });
      if (result.isError) throw new Error(result.content[0].text);
      const report = JSON.parse(result.content[0].text);
      if (!report.durable)
        throw new Error("A durable Xenon MCP server is required");
      clearTimeout(timer);
      if (config.reloadFile) timer = setTimeout(close, 10000);
      else close();
      return report;
    } catch (error) {
      close();
      throw error;
    }
  }
  return {
    verify(args) {
      const task = tail.then(() => request(args));
      tail = task.catch(() => {});
      return task;
    },
    close: () => tail.then(close),
  };
}

export default function checkpoints(pi) {
  const configFile = process.env.XENON_CHECKPOINT_CONFIG;
  if (!configFile) return;
  let session;
  const gap = (ctx, error) => {
    const message = "Xenon observation gap: " + error.message;
    if (ctx?.hasUI && ctx.ui?.notify) ctx.ui.notify(message, "warning");
    else console.error(message);
  };

  pi.on("session_start", async (_event, ctx) => {
    await session?.client.close();
    session = undefined;
    try {
      const config = JSON.parse(readFileSync(configFile, "utf8"));
      if (!isAbsolute(config.workspace) || !isAbsolute(config.ledgerDir)) {
        throw new Error("workspace and ledgerDir must be absolute paths");
      }
      const root = realpathSync(ctx.cwd);
      if (root !== realpathSync(config.workspace)) return;
      const actor = process.env.XENON_ACTOR || config.actor;
      if (!actor) throw new Error("Set XENON_ACTOR or config.actor");
      const sessionId = ctx.sessionManager.getSessionId();
      if (!sessionId) throw new Error("No Pi session ID");
      const dir = join(config.ledgerDir, "pi-sessions");
      mkdirSync(dir, { recursive: true });
      const file = join(
        dir,
        createHash("sha256")
          .update(JSON.stringify([root, sessionId]))
          .digest("hex"),
      );
      if (config.reloadFile && !isAbsolute(config.reloadFile))
        throw new Error("reloadFile must be absolute");
      const client = createClient(config);
      let key = config.checkpointId;
      if (!key) {
        try {
          key = readFileSync(file, "utf8");
        } catch (e) {
          if (e.code !== "ENOENT") throw e;
        }
      }
      if (!key) {
        const report = await client.verify({
          checkpoint: "start",
          claims: config.claims,
        });
        key = report.checkpoint_id;
        writeFileSync(file, key, { flag: "wx", mode: 0o600 });
      } else {
        const report = await client.verify({
          checkpoint: "replay",
          checkpoint_id: key,
        });
        if (report.finished) throw new Error("Checkpoint already finished");
        if (report.pending.length)
          gap(ctx, new Error("Unfinished tool calls in checkpoint " + key));
      }
      session = { config, key, actor, client };
      if (ctx.hasUI) ctx.ui.notify("Xenon checkpoint " + key, "info");
      else console.error("Xenon checkpoint " + key);
    } catch (e) {
      gap(ctx, e);
    }
  });

  async function capture(checkpoint, event, ctx) {
    if (!session) return;
    const { config, key, actor } = session;
    try {
      const args = {
        checkpoint,
        checkpoint_id: key,
        claims: config.claims,
        operation: {
          reported_actor: actor,
          tool: event.toolName,
          call_id: event.toolCallId,
        },
      };
      if (checkpoint === "after") {
        args.outcome =
          event.isError === true
            ? "failed"
            : event.isError === false
              ? "ok"
              : "unknown";
      }
      await session.client.verify(args);
    } catch (e) {
      gap(ctx, e);
    }
  }
  pi.on("tool_call", (event, ctx) => capture("before", event, ctx));
  pi.on("tool_result", (event, ctx) => capture("after", event, ctx));
  // A Pi session can be reopened and peers may still be working. Only the
  // coordinator should finish the shared checkpoint.
  pi.on("session_shutdown", async () => {
    await session?.client.close();
    session = undefined;
  });
}
