"""Deterministic worktree probe.

``NO_STRAY_CHANGES`` used to abstain forever because the kernel has no way to
look at the worktree — and it must not: the kernel is pure, it does not shell
out.  So the observation is made here (outside the kernel), handed to the
runtime, and recorded as a receipt effect.  The resolver then reads a *ledger
fact*, which keeps replay reproducible: the same ledger always answers the
same way, even if the worktree has changed since.

Returning ``None`` means "cannot tell" (no git, unreadable repo).  That stays
honest: a probe that cannot run must not look like a clean worktree.
"""

from __future__ import annotations

import ast
import hashlib
import subprocess
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from xenon.kernel.contracts import WorkspaceProbe

__all__ = ["GitWorktreeProbe"]


def _filtered(paths: Sequence[str]) -> tuple[str, ...]:
    """Cache and VCS bookkeeping are not "stray source changes"."""

    return tuple(
        path
        for path in paths
        if "__pycache__/" not in path
        and ".pytest_cache/" not in path
        and not path.endswith((".pyc", ".pyo"))
        and not path.startswith(".xenon/")
    )


def _integer_assignment(data: bytes, name: str) -> int | None:
    """One literal module assignment only. Never import or execute the file."""
    try:
        tree = ast.parse(data.decode("utf-8-sig"))
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        return None
    stores = [n for n in ast.walk(tree) if isinstance(n, ast.Name)
              and n.id == name and isinstance(n.ctx, (ast.Store, ast.Del))]
    if len(stores) != 1:
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign) and node.targets == stores:
            literal = node.value
            sign = 1
            if isinstance(literal, ast.UnaryOp) and isinstance(literal.op, ast.USub):
                sign, literal = -1, literal.operand
            if isinstance(literal, ast.Constant) and type(literal.value) is int:
                return sign * literal.value
    return None


class GitWorktreeProbe:
    """Read ``git status`` and the current head for one workspace."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        timeout: float = 30.0,
        base: str | None = None,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.timeout = timeout
        # ``base`` anchors what counts as "different from where this session
        # started".  Reviewing a finished session against a bare worktree asks
        # the wrong question: work the agent already committed is not dirty, so
        # every committed file would read as an unmet claim.
        self.base = base
        #: Dirty paths when the current turn began -> their fingerprint.
        #: ``None`` means no baseline has been captured yet.  Without it, a
        #: repository that was already dirty before the turn blames the turn
        #: for every pre-existing path ("unverified changes") and pushes the
        #: model to re-read and re-edit files it never touched.
        self._baseline: dict[str, tuple[int, int] | None] | None = None

        self._watched: dict[str, tuple[str | None, list[Any]]] = {}

    def _snapshot(self, target: str, name: str) -> tuple[str | None, int | None]:
        path = self.workspace / target
        try:
            if path.resolve() != path or not path.is_relative_to(self.workspace):
                return None, None
            try:
                path.stat()
            except FileNotFoundError:
                return "", None
            if not path.is_file():
                return None, None
            with path.open("rb") as stream:
                data = stream.read(1_048_577)
            if len(data) > 1_048_576:
                return None, None
        except (OSError, ValueError, RuntimeError):
            return None, None
        return hashlib.sha256(data).hexdigest(), _integer_assignment(data, name) if name else None

    def watch_changes(self, targets: Mapping[str, Mapping[str, Any]]) -> None:
        """Keep baseline hashes local. Record only comparisons for declared paths."""
        for path, expect in targets.items():
            rule = expect.get("python_assignment")
            if not isinstance(rule, (list, tuple)) or len(rule) != 3:
                rule = []
            digest, old = self._snapshot(path, str(rule[0]) if rule else "")
            self._watched[path] = (digest, list(rule) if rule and old == rule[1] else [])

    def _file_states(self) -> dict[str, dict[str, Any]]:
        states = {}
        for path, (before, rule) in self._watched.items():
            after, value = self._snapshot(path, str(rule[0]) if rule else "")
            state: dict[str, Any] = {"changed": bool(after and before is not None and after != before)}
            if rule and value == rule[2]:
                state["assignment"] = rule
            states[path] = state
        return states

    def begin_turn(self) -> None:
        """Forget the previous turn's baseline so the next probe records one."""

        self._baseline = None
        self._watched.clear()

    def probe(self, *, verified_paths: tuple[str, ...] = ()) -> WorkspaceProbe | None:
        entries = self._status_entries()
        if entries is None:
            if not self._watched:
                return None
            return WorkspaceProbe(file_states=self._file_states(), vcs_available=False)
        changes = _filtered([path for _, path in entries])
        untracked = {path for code, path in entries if code == "??"}
        fingerprints = {path: self._fingerprint(path) for path in changes}
        if self._baseline is None:
            # Nothing has run yet in this turn: the current dirt *is* the
            # baseline, so none of it is attributable here — and the probe
            # must *say so*.  Reporting an empty baseline made every
            # consumer treat the inherited dirt as this turn's work: a C10
            # run's pre-existing untracked buggy_calc.py satisfied
            # ``file_changed(buggy_calc.py)`` before the agent had touched
            # it.  "I recorded the baseline" and "there is no baseline" are
            # different facts; only the first is true.
            self._baseline = fingerprints
            baseline = tuple(sorted(changes))
            created: tuple[str, ...] = ()
        else:
            # A path that was already dirty becomes this turn's business only
            # once its content moves while the turn is running.
            baseline = tuple(
                sorted(
                    path
                    for path in changes
                    if path in self._baseline
                    and self._baseline[path] == fingerprints[path]
                )
            )
            created = tuple(
                sorted(
                    path
                    for path in untracked
                    if path in changes and path not in self._baseline
                )
            )
        return WorkspaceProbe(
            dirty_paths=changes,
            verified_paths=tuple(verified_paths),
            head=self._head(),
            baseline_paths=baseline,
            created_paths=created,
            file_states=self._file_states(),
        )

    def _fingerprint(self, path: str) -> tuple[int, int] | None:
        """Cheap identity for a dirty path; None when it cannot be read."""

        try:
            stat = (self.workspace / path).stat()
        except OSError:
            return None
        return (stat.st_size, stat.st_mtime_ns)

    def changed_since(self, base: str) -> tuple[str, ...] | None:
        """Paths differing between ``base`` and the worktree.  None = cannot tell."""

        if not base:
            return self._status_changes()
        tracked = self._run("diff", "--relative", "--no-renames", "--name-only", "-z", base, "--", ".")
        if tracked is None or tracked.returncode != 0:
            return None
        entries = self._status_entries()
        if entries is None:
            return None
        paths = {
            item
            for item in tracked.stdout.decode("utf-8", errors="replace").split("\0")
            if item
        }
        # Compare tracked content directly to the base so a reverted edit
        # cannot survive the union of two intermediate diffs.
        paths.update(path for code, path in entries if code == "??")
        return _filtered(sorted(paths))

    def known_paths(self, paths: Iterable[str], *, base: str = "") -> frozenset[str]:
        """Confirm exact workspace-relative names in the index, worktree or audit trees."""
        requested = set(paths)
        if not requested:
            return frozenset()

        def matches(*args: str) -> set[str]:
            result = self._run(*args)
            if result is None or result.returncode != 0:
                return set()
            names = result.stdout.decode("utf-8", errors="surrogateescape").split("\0")
            return requested.intersection(names)

        confirmed = matches("ls-files", "--cached", "--others", "--exclude-standard", "-z")
        if confirmed != requested:
            confirmed.update(matches("ls-tree", "-r", "--name-only", "-z", "HEAD"))
        if confirmed != requested and base and base != "HEAD":
            commit = self.resolve(base)
            if commit:
                confirmed.update(matches("ls-tree", "-r", "--name-only", "-z", commit))
        return frozenset(confirmed)

    def commits_after(self, when: float, path: str = "") -> tuple[str, ...] | None:
        """Commits touching ``path`` newer than ``when`` (UNIX seconds).

        The caller is asking a temporal question that a diff cannot answer:
        "this edit is not in ``base..HEAD`` — did it land anyway, before the
        baseline was taken?"  An empty tuple means "no commit says so", not
        "cannot tell"; ``None`` says the repository could not be asked.

        ``--since`` filters on *commit* date, which is the right clock here:
        the declaration carries a wall-clock timestamp and the commit that
        carried the change out was made at some wall-clock moment.
        """

        args = ["log", f"--since=@{int(when)}", "--format=%H"]
        if path:
            args += ["--", path]
        result = self._run(*args)
        if result is None or result.returncode != 0:
            return None
        text = result.stdout.decode("utf-8", errors="replace")
        return tuple(line.strip() for line in text.splitlines() if line.strip())

    def commit_before(self, when: float) -> str:
        """Newest commit at or before ``when`` (a UNIX timestamp).

        Used to anchor an audit at the state the reviewed session started
        from.  An empty result means "cannot tell", which the caller must
        treat as such rather than as "no changes".
        """

        result = self._run(
            "rev-list", "-1", f"--before={int(when)}", "HEAD"
        )
        if result is None or result.returncode != 0:
            return ""
        return result.stdout.decode("utf-8", errors="replace").strip()

    def resolve(self, ref: str) -> str:
        """Full SHA for ``ref``, or "" when git cannot resolve it.

        A base echoed back as the string the caller typed ("HEAD", "HEAD~1")
        cannot be compared with `head`, so a caller cannot see that the two are
        the same commit and the diff is therefore empty by construction.
        """

        result = self._run("rev-parse", "--verify", f"{ref}^{{commit}}")
        if result is None or result.returncode != 0:
            return ""
        return result.stdout.decode("utf-8", errors="replace").strip()

    def head(self) -> str:
        return self._head()

    def _run(self, *args: str) -> subprocess.CompletedProcess[bytes] | None:
        try:
            return subprocess.run(
                ["git", *args],
                cwd=self.workspace,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                check=False,
                timeout=self.timeout,
            )
        except (OSError, subprocess.SubprocessError):
            return None

    def _status_changes(self) -> tuple[str, ...] | None:
        entries = self._status_entries()
        if entries is None:
            return None
        return _filtered([path for _, path in entries])

    def _status_entries(self) -> tuple[tuple[str, str], ...] | None:
        """(status code, path) for every change, including ``??`` new files."""

        result = self._run(
            "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--", "."
        )
        if result is None or result.returncode != 0:
            return None
        if not result.stdout:
            return ()
        # Porcelain v1 emits repository-root names even with a pathspec.
        # Remove exactly Git's cwd prefix before matching or fingerprinting.
        prefix = self._run("rev-parse", "--show-prefix")
        if prefix is None or prefix.returncode != 0:
            return None
        root = prefix.stdout.removesuffix(b"\n").decode("utf-8", errors="replace")
        pairs = []
        for entry in result.stdout.decode("utf-8", errors="replace").split("\0"):
            if not entry:
                continue
            path = entry[3:]
            if not path.startswith(root) or len(path) == len(root):
                return None
            pairs.append((entry[:2], path[len(root):]))
        return tuple(pairs)

    def _head(self) -> str:
        result = self._run("rev-parse", "HEAD")
        if result is None or result.returncode != 0:
            return ""
        return result.stdout.decode("utf-8", errors="replace").strip()
