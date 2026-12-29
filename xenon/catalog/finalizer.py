"""Deterministic git finalizer (#201).

This is the delivery-layer counterpart to ``LegacyToolGateway``: it stages only
verified paths, refuses stray source changes, and creates a deterministic commit
without an LLM.  It intentionally lives outside ``xenon.kernel`` because it runs
git commands; the runtime receives a ``Finalizer`` protocol implementation.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

_IGNORED_PARTS = frozenset(
    {
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".venv",
        "venv",
        "node_modules",
        # Xenon's own project-local metadata (memory auto-writes, hooks config,
        # skills, config, clone cache).  ``worktree._filtered`` already treats
        # ``.xenon/`` as "not a stray source change"; the finalizer must agree,
        # or a long session's memory init (.xenon/memory/local/*) blocks delivery
        # as "unverified paths".
        ".xenon",
    }
)
_IGNORED_SUFFIXES = (".pyc", ".pyo")


@dataclass(frozen=True, slots=True)
class FinalizeOutcome:
    accepted: bool
    reason: str = ""
    commit_sha: str | None = None
    files: tuple[str, ...] = field(default_factory=tuple)
    created: bool = False
    rolled_back: bool = False
    staged: tuple[str, ...] = field(default_factory=tuple)
    # ``True`` when the finalizer could not even look at the worktree (no git,
    # unreadable repo).  That is "we could not verify", not "we found a
    # problem", and the two must not collapse into one verdict.
    unavailable: bool = False


class GitFinalizer:
    def __init__(
        self,
        workspace: str | Path,
        *,
        timeout: float = 60.0,
        runner: Callable[..., subprocess.CompletedProcess[bytes]]
        | None = None,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.timeout = timeout
        self._runner = runner or subprocess.run
        #: Why the last git call failed, when it did.  A delivery that could
        #: not see the worktree must say what went wrong: "cannot read git
        #: status" alone made a real 60 s hang indistinguishable from "git is
        #: not installed", and neither reached the operator.
        self._last_git_error = ""

    def finalize(
        self,
        *,
        verified_paths: Sequence[str],
        objective: str,
        task_id: str,
        existing_commit_sha: str | None = None,
        baseline_paths: Sequence[str] = (),
        attributed_paths: Sequence[str] = (),
    ) -> FinalizeOutcome:
        verified = self._relative_paths(verified_paths)
        if verified is None:
            return FinalizeOutcome(
                accepted=False, reason="verified path escapes workspace"
            )
        before_hashes = {
            path: self._hash(path) for path in sorted(verified)
        }
        changes = self._status_changes()
        if changes is None:
            return FinalizeOutcome(
                accepted=False,
                reason="cannot read git status: " + self._last_error(),
                unavailable=True,
            )
        # Dirt that predates the turn (and has not moved since) belongs to
        # whoever left it there.  Only staging verified paths keeps it safe,
        # so it must not veto the commit either: refusing here made the
        # deterministic finalizer unusable in any repository with local WIP.
        baseline = self._relative_paths(baseline_paths) or set()
        # Files the turn itself created without a receipted write (a script
        # wrote them) are the turn's output, not unexplained residue.  They
        # are excused but *not staged*: a commit carries work a receipt backs,
        # so generated artifacts stay visible in the worktree instead of being
        # swept into the delivery commit.
        attributed = self._relative_paths(attributed_paths) or set()
        unverified = sorted(
            path
            for path in changes
            if not self._ignored(path)
            and path not in verified
            and path not in baseline
            and path not in attributed
        )
        if unverified:
            return FinalizeOutcome(
                accepted=False,
                reason="worktree contains unverified paths: "
                + ", ".join(unverified[:10]),
            )

        staged_paths = sorted(verified.intersection(changes))
        if any(self._hash(path) != before_hashes[path] for path in staged_paths):
            return FinalizeOutcome(accepted=False, reason="verified content changed before staging")
        if staged_paths:
            added = self._run("add", "--all", "--", *(f":(literal){p}" for p in staged_paths))
            if added.returncode != 0:
                return FinalizeOutcome(
                    accepted=False,
                    reason="git add failed: " + self._output(added),
                )
        staged = self._staged_paths()
        if staged is None:
            return FinalizeOutcome(
                accepted=False, reason="cannot read staged paths"
            )
        illegal = sorted(set(staged) - verified)
        if illegal:
            return FinalizeOutcome(
                accepted=False,
                reason="staged paths are not verified: " + ", ".join(illegal),
            )
        if not staged:
            if existing_commit_sha:
                return self._existing(existing_commit_sha, verified)
            return FinalizeOutcome(accepted=True)

        # A hook can change only the index, leaving the verified worktree
        # bytes intact. Compare Git trees so filters and CRLF stay Git's job.
        staged_tree = self._run("write-tree")
        if staged_tree.returncode != 0 or not staged_tree.stdout.strip():
            return FinalizeOutcome(accepted=False, reason="cannot snapshot staged tree")
        tree = staged_tree.stdout.decode("ascii").strip()
        if not self._matches_workspace(tree, staged) or any(
            self._hash(path) != before_hashes[path] for path in staged
        ):
            return FinalizeOutcome(accepted=False, reason="staged content changed during delivery")
        message = self._message(objective, task_id)
        committed = self._run("commit", "-m", message)
        if committed.returncode != 0:
            return FinalizeOutcome(
                accepted=False,
                reason="git commit failed: " + self._output(committed),
            )
        sha = self._head()
        if not sha:
            return FinalizeOutcome(
                accepted=False, reason="commit succeeded but HEAD is unavailable"
            )
        files = self._files_at(sha)
        unverified_files = sorted(set(files) - verified)
        if unverified_files:
            return self._reject_and_rollback(
                sha,
                "new commit contains unverified paths: "
                + ", ".join(unverified_files),
            )
        committed_tree = self._run("rev-parse", "--verify", f"{sha}^{{tree}}")
        if committed_tree.returncode != 0 or (
            committed_tree.stdout.strip() != staged_tree.stdout.strip()
        ):
            return self._reject_and_rollback(
                sha, "cannot confirm committed tree matches staged snapshot"
            )
        post_changes = self._status_changes()
        if post_changes is None:
            return self._reject_and_rollback(
                sha, "cannot verify worktree after commit"
            )
        dirty = sorted(
            path
            for path in post_changes
            if not self._ignored(path)
            and path not in baseline
            and path not in attributed
        )
        if dirty:
            return self._reject_and_rollback(
                sha,
                "commit hook left worktree dirty: " + ", ".join(dirty[:10]),
            )
        changed = sorted(
            path
            for path in verified
            if self._hash(path) != before_hashes.get(path, "")
        )
        if changed:
            return self._reject_and_rollback(
                sha,
                "commit hook changed verified files: " + ", ".join(changed[:10]),
            )
        return FinalizeOutcome(
            accepted=True,
            commit_sha=sha,
            files=files,
            created=True,
            staged=tuple(staged),
        )

    def rollback(self, commit_sha: str) -> tuple[bool, str]:
        """Undo a commit created by :meth:`finalize`.

        Returns ``(ok, reason)``.  A failed rollback is a blocking condition;
        the caller must keep the receipt and expose the residue.
        """

        error = self._rollback(commit_sha)
        return (not error, error)

    def _reject_and_rollback(
        self, sha: str, reason: str
    ) -> FinalizeOutcome:
        rollback_error = self._rollback(sha)
        if rollback_error:
            return FinalizeOutcome(
                accepted=False,
                reason=reason + "; rollback failed: " + rollback_error,
                commit_sha=sha,
            )
        return FinalizeOutcome(
            accepted=False,
            reason=reason + "; commit rolled back",
            rolled_back=True,
        )

    def _rollback(self, sha: str) -> str:
        if self._head() != sha:
            return "HEAD moved after commit"
        parent = self._run("rev-parse", "--verify", "HEAD~1")
        if parent.returncode == 0:
            result = self._run("reset", "--soft", "HEAD~1")
        else:
            result = self._run("update-ref", "-d", "HEAD")
        if result.returncode != 0:
            return self._output(result)
        return ""

    def _hash(self, path: str) -> str:
        try:
            return hashlib.sha256(
                (self.workspace / path).read_bytes()
            ).hexdigest()
        except OSError:
            return ""

    def _matches_workspace(self, tree: str, paths: Sequence[str]) -> bool:
        # Compare the immutable snapshot, not a potentially newer index.
        return self._run(
            "diff", "--quiet", "--no-ext-diff", tree, "--",
            *(f":(literal){path}" for path in paths),
        ).returncode == 0

    def _existing(
        self, sha: str, verified: set[str]
    ) -> FinalizeOutcome:
        head = self._head()
        if not head or len(sha) < 4 or not head.startswith(sha):
            return FinalizeOutcome(accepted=False, reason="existing commit is not HEAD")
        resolved = self._run("rev-parse", "--verify", "--end-of-options", sha)
        if resolved.returncode or resolved.stdout.decode("ascii").strip() != head:
            return FinalizeOutcome(accepted=False, reason="cannot resolve existing commit")
        sha = head
        files = self._files_at(sha)
        if not files:
            return FinalizeOutcome(
                accepted=False,
                reason="existing commit has no file manifest",
                commit_sha=sha,
            )
        unverified = sorted(set(files) - verified)
        if unverified:
            return FinalizeOutcome(
                accepted=False,
                reason="existing commit contains unverified paths: "
                + ", ".join(unverified),
                commit_sha=sha,
            )
        if not self._matches_workspace(sha, files) or self._head() != sha:
            return FinalizeOutcome(accepted=False, reason="existing commit no longer matches workspace")
        return FinalizeOutcome(
            accepted=True, commit_sha=sha, files=files
        )

    def _relative_paths(self, paths: Sequence[str]) -> set[str] | None:
        result: set[str] = set()
        for path in paths:
            candidate = Path(path)
            if candidate.is_absolute():
                try:
                    candidate = candidate.resolve(strict=False).relative_to(
                        self.workspace
                    )
                except (OSError, ValueError):
                    return None
            text = candidate.as_posix()
            while text.startswith("./"):
                text = text[2:]
            if not text or text == ".." or text.startswith("../"):
                return None
            if len(text) >= 2 and text[1] == ":":
                return None
            result.add(text)
        return result

    def _status_changes(self) -> tuple[str, ...] | None:
        self._last_git_error = ""
        result = self._run(
            "status", "--porcelain", "-z", "--untracked-files=all"
        )
        if result.returncode != 0:
            return None
        entries = result.stdout.decode("utf-8", errors="replace").split("\0")
        paths: list[str] = []
        index = 0
        while index < len(entries):
            entry = entries[index]
            index += 1
            if len(entry) < 3:
                continue
            code = entry[:2]
            paths.append(entry[3:])
            if code[0] in {"R", "C"} and index < len(entries):
                paths.append(entries[index])
                index += 1
        return tuple(paths)

    def _staged_paths(self) -> tuple[str, ...] | None:
        result = self._run("diff", "--cached", "--name-only", "-z")
        if result.returncode != 0:
            return None
        return tuple(
            item
            for item in result.stdout.decode(
                "utf-8", errors="replace"
            ).split("\0")
            if item
        )

    def _head(self) -> str:
        result = self._run("rev-parse", "HEAD")
        if result.returncode != 0:
            return ""
        return result.stdout.decode("utf-8", errors="replace").strip()

    def _files_at(self, sha: str) -> tuple[str, ...]:
        result = self._run("show", "--pretty=format:", "--name-only", sha)
        if result.returncode != 0:
            return ()
        return tuple(
            line.strip()
            for line in result.stdout.decode(
                "utf-8", errors="replace"
            ).splitlines()
            if line.strip()
        )

    @staticmethod
    def _ignored(path: str) -> bool:
        parts = Path(path).parts
        if any(part in _IGNORED_PARTS for part in parts):
            return True
        return path.endswith(_IGNORED_SUFFIXES)

    @staticmethod
    def _message(objective: str, task_id: str) -> str:
        # Take only a single literal subject. Git receives one argv item,
        # never the command text or any surrounding shell syntax.
        subjects = re.findall(
            r"""(?:^|&&|[;；。\n])[ \t]*(?:然后[ \t]*)?git[ \t]+commit[ \t]+-m[ \t]+"""
            r"""(?:'([^'\r\n\x00]+)'|"([^"\r\n\x00]+)")(?=[ \t]*(?:$|&&|[;；，。!\n]))""",
            objective,
        )
        if len(subjects) == 1:
            literal = (subjects[0][0] or subjects[0][1]).strip()
            if literal:
                return literal
        subject = " ".join(objective.split())[:72] or "complete task"
        return f"xenon: {subject}"

    def _last_error(self) -> str:
        return self._last_git_error or "unknown git error"

    def _run(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        try:
            result = self._runner(
                ["git", *args],
                cwd=self.workspace,
                capture_output=True,
                timeout=self.timeout,
                check=False,
                # The finalizer runs inside the protocol host, whose stdin is
                # the front-end's NDJSON pipe.  A child that inherits it may
                # wait on input forever (observed as a 60 s delivery stall on
                # an approved plan, where the same call was instant on a fresh
                # turn).  Delivery must never depend on the UI's input stream.
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            result = subprocess.CompletedProcess(
                args=["git", *args],
                returncode=1,
                stdout=b"",
                stderr=str(exc).encode("utf-8", errors="replace"),
            )
        if result.returncode != 0:
            self._last_git_error = self._output(result)
        return result

    @staticmethod
    def _output(result: subprocess.CompletedProcess[bytes]) -> str:
        text = (result.stderr or result.stdout or b"").decode(
            "utf-8", errors="replace"
        )
        return " ".join(text.split())[:500] or "unknown git error"


__all__ = ["FinalizeOutcome", "GitFinalizer"]
