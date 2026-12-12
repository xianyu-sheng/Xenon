// Copy beside run.mjs in the temporary Pi installation. Run from the repo root.
import { writeFileSync, readFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import assert from "node:assert/strict";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { mkdtempSync } from "node:fs";

const lab = mkdtempSync(join(tmpdir(), "xenon-cost-"));
const bin = join(lab, "count");
const counts = join(lab, "calls");
writeFileSync(bin, '#!/bin/sh\necho $$ >> "$COUNTS"\nexec xenon "$@"\n', {
  mode: 0o700,
});
for (const reuse of [false, true]) {
  writeFileSync(counts, "");
  const run = spawnSync(
    process.execPath,
    [new URL("./run.mjs", import.meta.url).pathname],
    {
      env: {
        ...process.env,
        XENON_BIN: bin,
        COUNTS: counts,
        XENON_BENCH: reuse ? "reuse" : "fresh",
      },
      stdio: "inherit",
    },
  );
  assert.equal(run.status, 0);
  const starts = readFileSync(counts, "utf8").trim().split("\n").length;
  assert.equal(starts, reuse ? 4 : 43);
}
