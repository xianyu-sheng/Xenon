// Opt-in, awaited content sampling. The existing nonblocking trace tee is independent.
import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { isAbsolute, join } from "node:path";

function verify(config, args) {
  // Each request opens the durable ledger in a fresh process. Changes to the
  // installed server take effect on the next callback, including after reload.
  const messages = [
    {
      id: 1,
      method: "initialize",
      params: {
        protocolVersion: "2025-06-18",
        capabilities: {},
        clientInfo: { name: "pi-checkpoints", version: "1" },
      },
    },
    { method: "notifications/initialized" },
    {
      id: 2,
      method: "tools/call",
      params: { name: "xenon_verify", arguments: args },
    },
  ];
  return new Promise((resolve, reject) => {
    const child = execFile(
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
      { timeout: 15000, maxBuffer: 8 * 1024 * 1024 },
      (error, output) => {
        if (error) return reject(error);
        try {
          const response = output
            .trim()
            .split(/\r?\n/)
            .map((line) => JSON.parse(line))
            .find((message) => message.id === 2);
          if (response?.error) throw new Error(response.error.message);
          const result = response.result;
          if (result.isError) throw new Error(result.content[0].text);
          const report = JSON.parse(result.content[0].text);
          if (!report.durable)
            throw new Error("A durable Xenon MCP server is required");
          resolve(report);
        } catch (e) {
          reject(e);
        }
      },
    );
    child.stdin.on("error", reject);
    child.stdin.end(
      messages
        .map((message) => JSON.stringify({ jsonrpc: "2.0", ...message }))
        .join("\n") + "\n",
    );
  });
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
      let key = config.checkpointId;
      if (!key) {
        try {
          key = readFileSync(file, "utf8");
        } catch (e) {
          if (e.code !== "ENOENT") throw e;
        }
      }
      if (!key) {
        const report = await verify(config, {
          checkpoint: "start",
          claims: config.claims,
        });
        key = report.checkpoint_id;
        writeFileSync(file, key, { flag: "wx", mode: 0o600 });
      } else {
        const report = await verify(config, {
          checkpoint: "replay",
          checkpoint_id: key,
        });
        if (report.finished) throw new Error("Checkpoint already finished");
        if (report.pending.length)
          gap(ctx, new Error("Unfinished tool calls in checkpoint " + key));
      }
      session = { config, key, actor };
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
      await verify(config, args);
    } catch (e) {
      gap(ctx, e);
    }
  }
  pi.on("tool_call", (event, ctx) => capture("before", event, ctx));
  pi.on("tool_result", (event, ctx) => capture("after", event, ctx));
  // A Pi session can be reopened and peers may still be working. Only the
  // coordinator should finish the shared checkpoint.
  pi.on("session_shutdown", () => {
    session = undefined;
  });
}
