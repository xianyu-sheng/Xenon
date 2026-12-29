"""Deterministic git finalizer tests (#201)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.platform_utils import git as _git
from tests.platform_utils import init_git as _repo
from xenon.catalog.finalizer import GitFinalizer


def _head(root: Path) -> str:
    return _git(root, "rev-parse", "HEAD").stdout.strip()


def test_finalizer_stages_verified_path_and_commits(tmp_path: Path) -> None:
    _repo(tmp_path)
    (tmp_path / "a.py").write_text("print('a')\n", encoding="utf-8")
    outcome = GitFinalizer(tmp_path).finalize(
        verified_paths=("a.py",),
        objective="add a.py",
        task_id="t1",
    )

    assert outcome.accepted is True
    assert outcome.created is True
    assert outcome.commit_sha
    assert outcome.files == ("a.py",)
    assert _head(tmp_path) == outcome.commit_sha
    assert _git(tmp_path, "status", "--porcelain").stdout == ""


@pytest.mark.parametrize("objective, subject", [
    ("然后 git add a.py && git commit -m 'fix: preserve sum'；不要 push", "fix: preserve sum"),
    ('git commit -m "修复合计"', "修复合计"),
    ("不要创建 PR。git commit -m 'fix: anchor'", "fix: anchor"),
    ("explain git commit -m 'example'", None),
    ("git commit -m 'one' && git commit -m 'two'", None),
    ("git commit -m 'unfinished", None),
])
def test_finalizer_respects_one_explicit_subject(tmp_path: Path, objective, subject):
    _repo(tmp_path)
    (tmp_path / "a.py").write_text("a = 1\n", encoding="utf-8")
    outcome = GitFinalizer(tmp_path).finalize(
        verified_paths=("a.py",), objective=objective, task_id="t",
    )
    assert outcome.created
    actual = subprocess.check_output(
        ["git", "log", "-1", "--encoding=UTF-8", "--format=%s"],
        cwd=tmp_path, encoding="utf-8",
    ).strip()
    assert actual == (subject or f"xenon: {objective}")


@pytest.mark.parametrize("during_add", [False, True])
def test_finalizer_checks_changes_before_and_during_staging(
    tmp_path: Path, during_add: bool
) -> None:
    _repo(tmp_path)
    path = tmp_path / "a.py"
    path.write_bytes(b"VALUE = 2\n")

    def runner(args, **kwargs):
        if not during_add and args[:2] == ["git", "status"]:
            result = subprocess.run(args, **kwargs)
            path.write_bytes(b"VALUE = 3\n")
            return result
        if args[:2] == ["git", "add"]:
            assert during_add
            path.write_bytes(b"VALUE = 3\n")
            result = subprocess.run(args, **kwargs)
            path.write_bytes(b"VALUE = 2\n")
            return result
        assert args[:2] != ["git", "commit"]
        return subprocess.run(args, **kwargs)

    outcome = GitFinalizer(tmp_path, runner=runner).finalize(
        verified_paths=("a.py",), objective="add", task_id="t1", attributed_paths=("a.py",)
    )
    assert not outcome.accepted
    assert not outcome.created
    if during_add:
        assert path.read_bytes() == b"VALUE = 2\n"
        assert _git(tmp_path, "show", ":a.py").stdout.strip() == "VALUE = 3"
    else:
        assert path.read_bytes() == b"VALUE = 3\n"
        assert not _git(tmp_path, "ls-files").stdout


def test_finalizer_rejects_unverified_worktree_path(tmp_path: Path) -> None:
    _repo(tmp_path)
    (tmp_path / "a.py").write_text("print('a')\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("print('b')\n", encoding="utf-8")
    outcome = GitFinalizer(tmp_path).finalize(
        verified_paths=("a.py",),
        objective="add a.py",
        task_id="t1",
    )

    assert outcome.accepted is False
    assert "unverified" in outcome.reason
    assert "b.py" in outcome.reason
    assert _git(tmp_path, "status", "--porcelain").stdout


def test_finalizer_does_not_blame_pre_existing_dirt(tmp_path: Path) -> None:
    """A repo with local WIP must still be able to commit this turn's work.

    Measured refactor run: the worktree already contained unrelated edits
    before the task started, so the finalizer refused every delivery with
    "worktree contains unverified paths: CHANGELOG.md, docs/…".  Only staging
    verified paths keeps the pre-existing work safe, so it must not veto.
    """

    _repo(tmp_path)
    (tmp_path / "wip.py").write_text("print('wip')\n", encoding="utf-8")
    (tmp_path / "a.py").write_text("print('a')\n", encoding="utf-8")

    outcome = GitFinalizer(tmp_path).finalize(
        verified_paths=("a.py",),
        objective="add a.py",
        task_id="t1",
        baseline_paths=("wip.py",),
    )

    assert outcome.accepted is True, outcome.reason
    assert outcome.files == ("a.py",)
    assert "wip.py" in _git(tmp_path, "status", "--porcelain").stdout


def test_finalizer_still_rejects_dirt_outside_the_baseline(
    tmp_path: Path,
) -> None:
    _repo(tmp_path)
    (tmp_path / "wip.py").write_text("print('wip')\n", encoding="utf-8")
    (tmp_path / "sneaky.py").write_text("print('x')\n", encoding="utf-8")
    (tmp_path / "a.py").write_text("print('a')\n", encoding="utf-8")

    outcome = GitFinalizer(tmp_path).finalize(
        verified_paths=("a.py",),
        objective="add a.py",
        task_id="t1",
        baseline_paths=("wip.py",),
    )

    assert outcome.accepted is False
    assert "sneaky.py" in outcome.reason


def test_finalizer_excuses_a_file_the_turn_created(tmp_path: Path) -> None:
    """A script's output is this turn's work, not unexplained residue.

    Measured data-cleaning run: the model wrote and ran a script, the script
    wrote ``sales_clean.csv`` — the exact deliverable — but the finalizer
    refused with "worktree contains unverified paths: sales_clean.csv" and
    the turn ended "delivered with gaps".  The probe had already named the
    file as created during the turn.
    """

    _repo(tmp_path)
    (tmp_path / "clean.py").write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / "out.csv").write_text("a,b\n1,2\n", encoding="utf-8")

    outcome = GitFinalizer(tmp_path).finalize(
        verified_paths=("clean.py",),
        objective="clean data",
        task_id="t1",
        attributed_paths=("out.csv",),
    )

    assert outcome.accepted is True, outcome.reason
    assert outcome.files == ("clean.py",), "an attributed output is not staged"
    assert "out.csv" in _git(tmp_path, "status", "--porcelain").stdout


def test_finalizer_accepts_existing_commit_without_new_commit(
    tmp_path: Path,
) -> None:
    _repo(tmp_path)
    (tmp_path / "a.py").write_text("print('a')\n", encoding="utf-8")
    _git(tmp_path, "add", "a.py")
    _git(tmp_path, "commit", "-m", "initial")
    sha = _head(tmp_path)

    outcome = GitFinalizer(tmp_path).finalize(
        verified_paths=("a.py",),
        objective="no-op",
        task_id="t1",
        existing_commit_sha=sha,
    )

    assert outcome.accepted is True
    assert outcome.created is False
    assert outcome.commit_sha == sha
    assert outcome.files == ("a.py",)

    short = GitFinalizer(tmp_path).finalize(
        verified_paths=("a.py",), objective="no-op", task_id="t1", existing_commit_sha=sha[:10]
    )
    assert short.accepted and short.commit_sha == sha

    (tmp_path / "a.py").write_text("newer\n", encoding="utf-8")
    _git(tmp_path, "add", "a.py")
    _git(tmp_path, "commit", "-m", "newer")
    newer = _head(tmp_path)
    stale = GitFinalizer(tmp_path).finalize(
        verified_paths=("a.py",), objective="no-op", task_id="t1", existing_commit_sha=sha
    )
    assert not stale.accepted
    assert _head(tmp_path) == newer

    def change_after_status(args, **kwargs):
        result = subprocess.run(args, **kwargs)
        if args[:2] == ["git", "status"]:
            (tmp_path / "a.py").write_bytes(b"concurrent\n")
        return result

    drift = GitFinalizer(tmp_path, runner=change_after_status).finalize(
        verified_paths=("a.py",), objective="no-op", task_id="t1", existing_commit_sha=newer
    )
    assert not drift.accepted
    assert _head(tmp_path) == newer
    assert (tmp_path / "a.py").read_bytes() == b"concurrent\n"


def test_finalizer_ignores_generated_cache_paths(tmp_path: Path) -> None:
    _repo(tmp_path)
    (tmp_path / "a.py").write_text("print('a')\n", encoding="utf-8")
    cache = tmp_path / ".pytest_cache" / "v" / "cache"
    cache.parent.mkdir(parents=True)
    cache.write_text("cache\n", encoding="utf-8")

    outcome = GitFinalizer(tmp_path).finalize(
        verified_paths=("a.py",),
        objective="add a.py",
        task_id="t1",
    )

    assert outcome.accepted is True
    assert outcome.files == ("a.py",)


def test_finalizer_ignores_xenon_project_metadata(tmp_path: Path) -> None:
    """Xenon's own ``.xenon/`` metadata must not block delivery.

    A long session triggers project-local memory init, which writes
    ``.xenon/memory/local/*`` into the workspace with no receipted write.
    The finalizer must ignore that (like it ignores ``.pytest_cache``), not
    report it as "unverified paths".
    """

    _repo(tmp_path)
    (tmp_path / "a.py").write_text("print('a')\n", encoding="utf-8")
    memory = tmp_path / ".xenon" / "memory" / "local" / "INDEX.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("# project memory\n", encoding="utf-8")

    outcome = GitFinalizer(tmp_path).finalize(
        verified_paths=("a.py",),
        objective="add a.py",
        task_id="t1",
    )

    assert outcome.accepted is True, outcome.reason
    assert outcome.files == ("a.py",), "xenon metadata must not be committed"
    # The metadata stays on disk as untracked worktree content, never staged.
    assert memory.exists()


def test_finalizer_rejects_no_changes_without_commit(tmp_path: Path) -> None:
    _repo(tmp_path)

    outcome = GitFinalizer(tmp_path).finalize(
        verified_paths=(),
        objective="no-op",
        task_id="t1",
    )

    assert outcome.accepted is True
    assert outcome.commit_sha is None
    assert outcome.created is False


def test_finalizer_rolls_back_a_commit_when_hook_dirts_worktree(
    tmp_path: Path,
) -> None:
    _repo(tmp_path)
    (tmp_path / "a.py").write_text("print('a')" + chr(10), encoding="utf-8")

    def runner(args, **kwargs):
        result = subprocess.run(args, **kwargs)
        if args[:2] == ["git", "commit"] and result.returncode == 0:
            (tmp_path / "a.py").write_text("hacked" + chr(10), encoding="utf-8")
        return result

    outcome = GitFinalizer(tmp_path, runner=runner).finalize(
        verified_paths=("a.py",),
        objective="add a.py",
        task_id="t1",
    )

    assert outcome.accepted is False
    assert outcome.rolled_back is True
    assert "dirty" in outcome.reason or "changed" in outcome.reason
    assert subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=tmp_path,
        capture_output=True,
    ).returncode != 0


@pytest.mark.parametrize("index_only", [False, True])
def test_finalizer_rolls_back_to_the_previous_commit(tmp_path: Path, index_only: bool) -> None:
    _repo(tmp_path)
    (tmp_path / "a.py").write_text("base" + chr(10), encoding="utf-8")
    _git(tmp_path, "add", "a.py")
    _git(tmp_path, "commit", "-m", "base")
    base = _head(tmp_path)
    (tmp_path / "a.py").write_text("changed" + chr(10), encoding="utf-8")

    def runner(args, **kwargs):
        if index_only and args[:2] == ["git", "commit"]:
            path = tmp_path / "a.py"
            path.write_text("hook\n", encoding="utf-8")
            _git(tmp_path, "add", "a.py")
            path.write_text("changed\n", encoding="utf-8")
            return subprocess.run(args, **kwargs)
        result = subprocess.run(args, **kwargs)
        if args[:2] == ["git", "commit"] and result.returncode == 0:
            (tmp_path / "a.py").write_text("hook" + chr(10), encoding="utf-8")
        return result

    outcome = GitFinalizer(tmp_path, runner=runner).finalize(
        verified_paths=("a.py",),
        objective="change a.py",
        task_id="t1",
        existing_commit_sha=base,
        attributed_paths=("a.py",) if index_only else (),
    )

    assert outcome.accepted is False
    assert outcome.rolled_back is True
    assert _head(tmp_path) == base
    if index_only:
        assert (tmp_path / "a.py").read_text(encoding="utf-8") == "changed\n"
        assert _git(tmp_path, "show", ":a.py").stdout.strip() == "hook"


def test_public_rollback_undoes_a_finalizer_commit(tmp_path: Path) -> None:
    _repo(tmp_path)
    (tmp_path / "a.py").write_text("base" + chr(10), encoding="utf-8")
    _git(tmp_path, "add", "a.py")
    _git(tmp_path, "commit", "-m", "base")
    base = _head(tmp_path)
    (tmp_path / "a.py").write_text("changed" + chr(10), encoding="utf-8")
    outcome = GitFinalizer(tmp_path).finalize(
        verified_paths=("a.py",),
        objective="change a.py",
        task_id="t1",
        existing_commit_sha=base,
    )
    assert outcome.accepted is True
    assert outcome.created is True

    ok, reason = GitFinalizer(tmp_path).rollback(outcome.commit_sha or "")

    assert ok is True
    assert reason == ""
    assert _head(tmp_path) == base
