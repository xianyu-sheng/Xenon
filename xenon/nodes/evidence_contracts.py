"""Canonical low-level evidence contracts.

These names were previously copied across TaskState, EvidenceGate, the claim
gate and combined-engine evidence.  Keeping one definition prevents the copies
from drifting into different notions of "the agent wrote something".
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# Tools whose successful call can change files in the workspace.  ``command``
# and ``git`` are deliberately absent: they can be read-only (``pytest``,
# ``git status``) and their workspace effects are checked separately.
WRITE_TOOL_NAMES = frozenset(
    {
        "write_file",
        "apply_patch",
        "edit_file",
        "append_file",
        "batch_write",
        "batch_edit",
        "create_directory",
        "refactor",
        "edit_with_llm",
        "clone_repo",
    }
)

# Generated caches must not make a clean worktree look dirty.
IGNORED_DIRTY_RE = re.compile(
    r"^\?\? (?:.*/)?(?:__pycache__/|\.pytest_cache/)|^\?\? .*\.pyc$"
)


def path_key(value: Any) -> str:
    """Case-insensitive, separator-normalized key for path comparisons."""
    return str(value or "").replace("\\", "/").strip().lower()


def display_path(value: Any) -> str:
    """Normalize a path for display without changing its case."""
    text = str(value or "").replace("\\", "/").strip()
    while text.startswith("./"):
        text = text[2:]
    return text.rstrip("/")


def paths_match(expected: Any, actual: Any) -> bool:
    """Compare relative/absolute paths without depending on separators/case."""
    left = path_key(expected).lstrip("./").rstrip("/")
    right = path_key(actual).lstrip("./").rstrip("/")
    if not left or not right:
        return False
    return (
        left == right
        or right.endswith("/" + left)
        or left.endswith("/" + right)
    )


def is_test_path(path: Any) -> bool:
    """Whether a path belongs to a test artifact, not source delivery."""
    normalized = path_key(path)
    parts = [part for part in normalized.split("/") if part]
    if "tests" in parts or "test" in parts:
        return True
    return bool(parts and Path(parts[-1]).name.startswith("test_"))


# ── Test-command evidence ────────────────────────────────────────────
# A command that merely starts a test runner is not proof that tests ran.
# ``pytest --version`` and ``--collect-only`` are common false positives.  The
# same helpers are shared by TaskState, ClaimGate and delivery prompts so the
# meaning of "verification" cannot drift.

_TEST_COMMAND_RE = re.compile(
    r"(?:^|[\s;&|])(?:python(?:3(?:\.\d+)?)?\s+-m\s+)?(?:pytest|unittest)\b"
    r"|\b(?:npm|pnpm|yarn)\s+(?:run\s+)?test\b"
    r"|\b(?:cargo|go)\s+test\b"
    r"|\btox\b",
    re.IGNORECASE,
)

_NO_TEST_FLAGS = re.compile(
    r"(?:^|\s)(?:--version|--help|-h|--collect-only|--co|--fixtures|"
    r"--setup-plan|--setup-show|--trace-config|--markers|--funcargs)\b",
    re.IGNORECASE,
)

_OUTCOME = re.compile(
    r"\b(\d{1,12})\s+(passed|failed|errors?|skipped|deselected|xfailed|xpassed)\b", re.I
)
_PYTEST_END = re.compile(r"\bin [\d.]+s(?: \([\d:]+\))?\s*=*\s*$")


def command_is_test_like(command: Any) -> bool:
    """Whether a command text is intended to execute tests."""
    return bool(_TEST_COMMAND_RE.search(str(command or "")))


def is_non_test_invocation(command: Any) -> bool:
    """Whether a test-runner command explicitly asks for metadata, not tests."""
    text = str(command or "")
    return command_is_test_like(text) and bool(_NO_TEST_FLAGS.search(text))


def parse_test_counts(text: Any) -> dict[str, int]:
    """Extract deterministic test counts from common runner output.

    Returns ``tests_run`` as passed + failed + errors.  ``collected`` alone is
    deliberately not enough: collection proves discovery, not execution.
    """
    value = re.sub(r"\x1b\[[\d;]*m", "", str(text or ""))
    counts = dict.fromkeys(
        ("passed", "failed", "errors", "skipped", "deselected", "xfailed", "xpassed"), 0
    )
    # A test may print counts of its own. Prefer the final runner summary.
    for line in reversed(value.splitlines()):
        if _PYTEST_END.search(line) and (_OUTCOME.search(line) or "no tests ran" in line):
            value = line
            break
    ran = re.search(r"(?m)^Ran (\d{1,12}) tests? in [\d.]+s\s*$", value)
    if ran:
        total = int(ran[1])
        result = value[ran.end():].strip()
        for name, number in re.findall(
            r"(skipped|expected failures|unexpected successes|failures|errors)=(\d{1,12})", result
        ):
            key = {"expected failures": "xfailed", "unexpected successes": "xpassed",
                   "failures": "failed"}.get(name, name)
            counts[key] = int(number)
        if re.fullmatch(r"OK(?: \([^\n]*\))?", result):
            counts["passed"] = max(0, total - sum(counts.values()))
        return {**counts, "tests_run": total}
    # Without a timed summary accept only a standalone count line. A runner
    # with suppressed reporting may leave only progress or arbitrary output.
    if not _PYTEST_END.search(value) and not re.fullmatch(
        r"\d{1,12} [a-z]+(?:, \d{1,12} [a-z]+)*", value.strip(), re.I
    ):
        return {**counts, "tests_run": 0}
    for number, outcome in _OUTCOME.findall(value.lower()):
        key = "errors" if outcome == "error" else outcome
        counts[key] = max(counts[key], int(number))
    counts["tests_run"] = counts["passed"] + counts["failed"] + counts["errors"]
    return counts


def runner_metadata(output: str) -> dict[str, int]:
    """Use the same receipt keys for test, command and shell entry points."""
    counts = parse_test_counts(output)
    total = counts.pop("tests_run")
    return {"tests_run": total, **{f"tests_{k}": v for k, v in counts.items()}}


def tests_run_from_metadata(
    metadata: dict[str, Any] | None, text: Any = ""
) -> int:
    """Read a structured test count, falling back to output parsing."""
    meta = metadata if isinstance(metadata, dict) else {}
    for key in ("tests_run", "test_count"):
        value = meta.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return max(0, value)
    return parse_test_counts(text)["tests_run"]
