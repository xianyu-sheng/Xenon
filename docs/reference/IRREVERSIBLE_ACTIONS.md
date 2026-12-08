# Irreversible actions: veto, approvals, finalizer

Xenon's safety surface is three mechanisms, each with one job and one source of
truth.  This page covers **only** those three.  Prompt-injection provenance and
sandbox backends are documented in
[THREAT_MODEL](../THREAT_MODEL.md) and are **not** part of these three.

The three exist because the harm they stop is the kind you cannot undo:

- a **push** is visible to the whole world from the moment it lands;
- a **destructive delete** (`rm -rf`, `reset --hard`, `clean -fdx`, …) destroys
  work with no prompt;
- a **write outside the workspace** changes something the task was never
  scoped to touch.

| Mechanism | One job | Lives in |
| --- | --- | --- |
| **Veto** | refuse a call *deterministically*, before any grant, before bypass | `xenon/kernel/policies/__init__.py` — `PermissionPolicy.check_intent` → `_hard_denial` |
| **Approvals** | turn a human "yes" into a one-shot, TTL-bounded grant — never a blank cheque | `xenon/kernel/policies/__init__.py` — `PermissionPolicy.approve`; REPL boundary in `xenon/nodes/approval_policy.py` |
| **Finalizer** | the only thing that commits; refuses any commit not backed by verified facts | `xenon/kernel/finalize.py` — `FinalizeGuard`; delivery writer in `xenon/catalog/finalizer.py` — `GitFinalizer` |

## Veto

`PermissionPolicy.check_intent` returns one of `ALLOW`, `REQUIRE_APPROVAL`, or
`VETO`.  The hard rules run **before** grant lookup and **before** the
`BYPASS` shortcut, so neither "always allow" nor "stop asking me" can silence
them:

- a **destructive command** is refused (or, with an approval channel, asked
  about) — the detector matches the *shape* (`rm` with both a recursive and a
  force flag) rather than a closed list of spellings;
- a **push** is always intercepted: it is either asked about or refused, never
  run silently;
- a **write outside the workspace** (or in read-only mode) is refused without
  asking.

Fail-closed invariant: with no approval channel, every one of these is a
`VETO`; the reason is written to the ledger so a replay can explain it.

## Approvals

Approval does **not** run a call — it issues a `ScopedGrant` for exactly the
call that was shown, bounded by a TTL (default 60 s for a one-shot grant,
`XENON_APPROVAL_TTL` overrides).  The grant is revoked after a single call.

What a grant can and cannot do:

- a grant for `python run.py` does **not** cover `python run.py; rm -rf /`,
  `… && …`, `… > /etc/passwd`, a newline, a pipe, or any second program;
- a wildcard grant (`*`) still never covers a destructive delete or a push;
- a call with **no target** gets **no grant**, so an untargeted "yes" cannot
  become a blank cheque;
- a denial, a missing approver, or an approval-provider crash all **fail
  closed**: the call never reaches the gateway and the run may reroute or stop.

## Finalizer

Only the `Finalizer` creates the delivery commit.  `FinalizeGuard` checks the
commit the gateway produced: every committed path must be backed by a
`FsWrite` / `FsDelete` fact from *this* run, and each committed file's hash
must still match the verified hash.  A push is refused unless the task sets
`allow_push`.  A receipt that *declares* writes but reports no actual change
is a no-op and is refused, not delivered as "verified".

`GitFinalizer` stages only verified paths, refuses stray worktree changes, and
rolls back its own commit if a hook leaves the worktree dirty or alters a
verified file.

## What these three are **not**

- The **veto** is a deterministic guard, not a proof the call was wise — it
  stops the call it is shown, not a later call with the same intent spelled
  differently at the tool boundary.
- **Approval is not a sandbox and not a safety proof.**  A human "yes" is a
  human decision; it does not make the content that preceded the prompt safe.
  Run untrusted tools and MCP servers in a controlled environment.
- The **finalizer** proves a commit matches this run's receipts; it does not
  prove the *content* is correct, and it does not create isolation.

One line: **veto is deterministic and un-negotiable, approval is a bounded
human decision, and only the finalizer delivers.**
