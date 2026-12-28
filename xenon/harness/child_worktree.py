"""Per-child git worktrees: isolation instead of a race (#358).

Two children sharing one workspace clobber each other.  Observed on a real run:
both edited a different function of the same file, and the second write erased
the first — while both ledgers reported the edit as done.

`parallel-branching.md` says write conflicts must be statically decidable (disjoint
target sets).  A child's objective is natural language, so there is no target set
to compare.  Isolation is therefore not an optimisation, it is the only honest
answer: each child gets its own checkout, and its work comes back as a patch that
the parent applies deliberately.

What this deliberately does not do: merge.  A merge conflict needs an arbiter,
and the arbiter must not be the model.  The patch either applies cleanly or it is
reported as a conflict the caller has to deal with.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class WorktreeUnavailable(RuntimeError):
    """The workspace is not a git checkout, so isolation cannot be provided."""


def _git(*args: str, cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=check,
        stdin=subprocess.DEVNULL,
    )


def is_git_workspace(workspace: str | Path) -> bool:
    """True when a worktree can be created here."""

    root = Path(workspace)
    if not root.is_dir():
        return False
    probe = _git("rev-parse", "--is-inside-work-tree", cwd=root, check=False)
    return probe.returncode == 0 and probe.stdout.strip() == "true"


@dataclass
class ChildWorktree:
    """One child's private checkout, plus the patch it produced."""

    workspace: Path
    path: Path
    base: str
    _created_by_us: bool = True

    @classmethod
    def create(cls, workspace: str | Path, child_id: str) -> ChildWorktree:
        root = Path(workspace).resolve()
        if not is_git_workspace(root):
            raise WorktreeUnavailable(f"{root} is not a git worktree")
        head = _git("rev-parse", "HEAD", cwd=root).stdout.strip()
        if not head:
            raise WorktreeUnavailable("repository has no commits to branch from")
        parent = Path(tempfile.mkdtemp(prefix=f"{child_id}-wt-"))
        target = parent / "tree"
        created = _git(
            "worktree", "add", "--detach", str(target), head, cwd=root, check=False
        )
        if created.returncode != 0:
            shutil.rmtree(parent, ignore_errors=True)
            raise WorktreeUnavailable(
                "git worktree add failed: " + (created.stderr or "").strip()[:200]
            )
        return cls(workspace=root, path=target, base=head)

    def patch(self) -> str:
        """The child's work as a unified diff against the base commit.

        Staging writes the blobs needed by three-way merge, including new
        files. No temporary commit, signing, or commit hooks are needed.
        """
        _git("add", "-A", cwd=self.path)
        return _git("diff", "--cached", "--binary", self.base, cwd=self.path).stdout

    def cleanup(self) -> None:
        """Remove the checkout.  Never raises: cleanup must not mask a result."""

        if not self._created_by_us:
            return
        try:
            _git("worktree", "remove", "--force", str(self.path), cwd=self.workspace)
        except Exception:  # noqa: BLE001 — best effort
            pass
        shutil.rmtree(self.path.parent, ignore_errors=True)
        _git("worktree", "prune", cwd=self.workspace, check=False)


def apply_patch(workspace: str | Path, patch: str) -> tuple[bool, str]:
    """Apply a child's patch to the parent workspace.

    ``--3way`` is used so a conflict is reported as a conflict instead of being
    silently applied at the wrong offset.  Returns ``(applied, reason)``.
    """

    if not patch.strip():
        return True, "empty patch"
    root = Path(workspace)
    if not is_git_workspace(root):
        return False, f"{root} is not a git worktree"

    # A three-way apply can write conflict markers AND stage unrelated
    # changes before returning failure. Merge only in an isolated index,
    # then publish the clean delta with ordinary all-or-nothing --index.
    def run(*args: str, data: bytes | None = None) -> bytes:
        return subprocess.run(
            ["git", *args], cwd=root, input=data, capture_output=True,
            env=env, check=True, timeout=60,
        ).stdout

    env = os.environ.copy()
    try:
        with tempfile.TemporaryDirectory() as folder:
            index = os.fsdecode(run("rev-parse", "--git-path", "index").rstrip(b"\r\n"))
            temp_index = Path(folder) / "index"
            if (root / index).exists():
                shutil.copyfile(root / index, temp_index)
            env["GIT_INDEX_FILE"] = str(temp_index)
            before = run("write-tree").decode("ascii").strip()
            run("apply", "--cached", "--3way", "--ignore-whitespace",
                "--whitespace=nowarn", "-", data=patch.encode("utf-8"))
            delta = run("diff", "--cached", "--binary", "--no-renames",
                        "--no-ext-diff", "--no-textconv", before)
            if not delta:
                return True, "already applied"
        applied = subprocess.run(
            ["git", "apply", "--index", "--whitespace=nowarn", "-"],
            cwd=root, input=delta, capture_output=True, check=False,
        )
    except subprocess.CalledProcessError as exc:
        return False, exc.stderr.decode(errors="replace").strip()[-400:] or "patch preflight failed"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)[:400]
    if applied.returncode == 0:
        return True, "applied"
    reason = (applied.stderr or applied.stdout).decode(errors="replace").strip()
    return False, reason[:400] or "git apply failed"


def worktree_paths(workspace: str | Path) -> list[str]:
    """Every worktree git knows about (used to assert cleanup)."""

    root = Path(workspace)
    if not is_git_workspace(root):
        return []
    listing = _git("worktree", "list", "--porcelain", cwd=root, check=False)
    return [
        line.split(" ", 1)[1]
        for line in listing.stdout.splitlines()
        if line.startswith("worktree ")
    ]


def as_dict(item: Any) -> dict[str, Any]:
    """Small helper for evidence payloads."""

    return {
        "workspace": str(getattr(item, "workspace", "")),
        "path": str(getattr(item, "path", "")),
        "base": str(getattr(item, "base", "")),
    }


__all__ = [
    "ChildWorktree",
    "WorktreeUnavailable",
    "apply_patch",
    "as_dict",
    "is_git_workspace",
    "worktree_paths",
]
