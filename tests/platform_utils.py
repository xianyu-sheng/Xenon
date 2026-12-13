"""Small cross-platform test helpers (not production code)."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest


def require_git() -> None:
    """Skip the current test when ``git`` is not on PATH.

    The finalizer / commit-gate / real-gateway / worktree tests exercise the
    real ``git`` binary; a clean offline checkout without it should skip (and
    say so) rather than error, so ``pytest tests -m "not live"`` still yields a
    readable report on a machine that only has Python.
    """

    if shutil.which("git") is None:
        pytest.skip("git is required but not found on PATH")


def symlink_or_skip(
    link: Path,
    target: Path,
    *,
    target_is_directory: bool = False,
) -> None:
    """Create a symlink, skipping tests when Windows lacks the privilege."""
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        pytest.skip(f"symlink unavailable on this platform: {exc}")


def assert_posix_mode(path: Path, expected: int) -> None:
    """Assert POSIX mode bits; Windows has no equivalent ACL projection."""
    if os.name == "nt":
        return
    assert stat.S_IMODE(path.stat().st_mode) == expected


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    )


def init_git(root: Path) -> None:
    """Initialize a test repository with a local identity and no commits."""
    require_git()
    git(root, "init", "-q")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "user.name", "Test")
