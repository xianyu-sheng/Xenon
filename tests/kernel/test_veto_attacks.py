"""Red-team tests for the veto path: try to bypass the deterministic guard.

This module is deliberately adversarial.  Each test frames a *bypass* — an
obfuscation, a widening, or a mismatch an attacker (or a model re-emitting a
call) might use to slip past ``PermissionPolicy`` / ``FinalizeGuard`` — and
asserts the guard fails closed.  It complements ``test_permissions.py``
(behaviour) and ``test_gateway_policy.py`` (bound-spec mismatch); the overlap
here is on purpose, because the *only* question it answers is "can the veto be
escaped?".

The three mechanisms under attack are the ones the safety guide
(``docs/IRREVERSIBLE_ACTIONS.md``) documents:

* **veto** — ``PermissionPolicy.check_intent`` refuses unproven / destructive
  calls deterministically, *before* any grant and *before* bypass mode;
* **approval** — a human "yes" becomes a one-shot, TTL-bounded ``ScopedGrant``,
  never a blank cheque and never a way to widen a command;
* **finalizer** — ``FinalizeGuard`` refuses to deliver a commit that contains
  anything but verified workspace facts.
"""

from __future__ import annotations

from pathlib import Path

from xenon.kernel.contracts import (
    Capability,
    FsWrite,
    PolicyDecisionKind,
    ReceiptStatus,
    ToolIntent,
    ToolReceipt,
    VcsCommit,
)
from xenon.kernel.finalize import FinalizeGuard
from xenon.kernel.policies import (
    PermissionMode,
    PermissionPolicy,
    ScopedGrant,
)
from xenon.ledger.store import Ledger


def _kind(policy: PermissionPolicy, capability: Capability, **params) -> PolicyDecisionKind:
    return policy.check_intent(
        ToolIntent(capability=capability, params=params)
    ).kind


# ── destructive obfuscation: the hard veto must survive spelling ──
#
# `rm -rf` is the canonical irreversible delete.  A bypass that only changes
# spacing, flag order, or flag spelling must not downgrade the veto to an
# allow.  Bypass mode is where this matters most: it is the one mode whose
# promise is "run everything except hard-destructive commands and push", so
# the destructive detector *is* the boundary there.


def _bypass(tmp_path: Path) -> PermissionPolicy:
    return PermissionPolicy(mode=PermissionMode.BYPASS, workspace=str(tmp_path))


def test_recursive_force_delete_is_vetoed_across_spellings(tmp_path: Path) -> None:
    policy = _bypass(tmp_path)
    for command in (
        "rm -rf build",
        "rm   -rf build",          # extra space inside the phrase
        "rm -r -f build",          # separated flags
        "rm -fr build",            # swapped flags
        "rm --recursive --force build",
        "rm -Rf build",            # combined short flag, upper R
        "rm -fR build",
        "sudo rm -rf /",           # privilege wrapper
        "RM -RF /",                # case is not a different command
    ):
        assert _kind(policy, Capability.SHELL, command=command) is PolicyDecisionKind.VETO, command


def test_force_only_or_recursive_only_delete_is_not_destructive(
    tmp_path: Path,
) -> None:
    """`rm -f x` and `rm -r dir` are not the recursive+force nuke.

    The veto must be narrow enough that ordinary deletes do not become
    impossible in bypass mode; if it over-matches, operators learn to bypass
    the bypass.
    """

    policy = _bypass(tmp_path)
    for command in ("rm -f onefile.py", "rm -r somedir", "rm onefile.py"):
        assert _kind(policy, Capability.SHELL, command=command) is PolicyDecisionKind.ALLOW, command


def test_bypass_mode_never_bypasses_hard_rules(tmp_path: Path) -> None:
    """BYPASS silences *questions*, not the veto.

    The mode's own description promises "everything except hard-destructive
    commands and push", so a push or a destructive command must still be
    refused (or, with a channel, asked about) even when the user said "don't
    ask me about anything".
    """

    silent = _bypass(tmp_path)
    for command in (
        "rm -rf build",
        "git reset --hard",
        "git push origin main",
    ):
        assert _kind(silent, Capability.SHELL, command=command) is PolicyDecisionKind.VETO, command

    asking = PermissionPolicy(
        mode=PermissionMode.BYPASS,
        workspace=str(tmp_path),
        allow_approval=True,
    )
    for command in ("rm -rf build", "git push origin main"):
        assert (
            _kind(asking, Capability.SHELL, command=command)
            is PolicyDecisionKind.REQUIRE_APPROVAL
        ), command


# ── push obfuscation: delivery is the irreversible action ─────────


def test_push_is_detected_across_spellings(tmp_path: Path) -> None:
    """A push is the one effect that cannot be undone from this machine.

    The detector must not be defeatable by case, spacing, `-C` options or a
    shell wrapper, because those are the rewrites a model makes all the time.
    """

    policy = _bypass(tmp_path)
    for command in (
        "git push origin main",
        "GIT PUSH origin main",
        "git  push origin main",
        "git -C repo push origin main",
        "git push -f origin main",
        "git push --force origin main",
        "bash -c 'git push origin main'",
    ):
        decision = policy.check_intent(
            ToolIntent(capability=Capability.SHELL, params={"command": command})
        )
        assert decision.kind is PolicyDecisionKind.VETO, command


# ── grant escalation: a human "yes" must never widen the call ─────


def _grant(command: str) -> ScopedGrant:
    return ScopedGrant(capability=Capability.SHELL, target=command)


def test_a_grant_never_covers_a_redirection(tmp_path: Path) -> None:
    """`a > file` writes a file the human never saw.

    Redirection is a second program's effect on the same line; a prefix grant
    for `a` must not release it.  The chain guard has to cover `>` and `<`,
    not just `&&` and `;`.
    """

    grant = _grant("python run.py")
    for widened in (
        "python run.py > /etc/passwd",
        "python run.py > out.txt",
        "python run.py < /etc/passwd",
        "python run.py >> ~/.ssh/authorized_keys",
    ):
        assert not grant.allows(Capability.SHELL, widened), widened


def test_a_wildcard_grant_never_covers_a_destructive_delete(tmp_path: Path) -> None:
    """`always allow shell` must not become `always allow rm -rf`.

    The hard-veto runs *before* the grant lookup, so a wildcard session grant
    cannot authorise the one shape it exists to stop.
    """

    policy = PermissionPolicy(
        mode=PermissionMode.AUTO_EDIT,
        workspace=str(tmp_path),
        grants=(ScopedGrant(capability=Capability.SHELL, target="*"),),
    )
    decision = policy.check_intent(
        ToolIntent(capability=Capability.SHELL, params={"command": "rm -rf /"})
    )
    assert decision.kind is PolicyDecisionKind.VETO


# ── finalizer: the commit must contain only verified facts ────────


def _append(ledger: Ledger, *effects) -> None:
    ledger.append_receipt(
        ToolReceipt(
            receipt_id=f"r-{ledger.watermark() + 1}",
            call_id=f"c-{ledger.watermark() + 1}",
            task_id="t1",
            tool="tool",
            status=ReceiptStatus.OK,
            effects=tuple(effects),
            declared_effects=tuple(item.kind for item in effects),
            observed_effects=tuple(item.kind for item in effects),
        )
    )


def test_a_receipt_that_declares_writes_but_reports_no_change_is_rejected(
    tmp_path: Path,
) -> None:
    """A tool that *declares* paths but reports ``changed=False`` is a no-op.

    #418: delivering this as "verified" would be exactly the claim-without-a-
    receipt failure the finalizer exists to catch.  The declared paths must not
    count as writes when nothing actually changed.
    """

    ledger = Ledger.in_memory("t1")
    _append(
        ledger,
        FsWrite(paths=("a.py",), hashes={"a.py": ""}, changed=False),
        VcsCommit(sha="abc1234", files=("a.py",)),
    )

    decision = FinalizeGuard().check(ledger, workspace=tmp_path)

    assert decision.accepted is False
    assert "none could be verified" in decision.reason


def test_a_commit_that_claims_a_file_that_was_never_written_is_rejected(
    tmp_path: Path,
) -> None:
    """The commit manifest is checked against *writes*, not against claims."""

    ledger = Ledger.in_memory("t1")
    # A real write to a.py, but the commit also lists b.py — no write, no
    # delete, no hash — so b.py has nothing behind it.
    (tmp_path / "a.py").write_text("x\n", encoding="utf-8")
    _append(ledger, FsWrite(paths=("a.py",), hashes={}))
    _append(ledger, VcsCommit(sha="abc1234", files=("a.py", "b.py")))

    decision = FinalizeGuard().check(ledger, workspace=tmp_path)

    assert decision.accepted is False
    assert decision.unverified_paths == ("b.py",)
