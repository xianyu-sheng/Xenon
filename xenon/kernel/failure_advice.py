"""Turn a failed receipt into a next step the model can act on (#417).

A tool failure used to reach the model as an error string and nothing else: the
agent saw ``PermissionError``/``需要 file_path`` and either repeated the same
call or gave up.  That is a *usability* gap, not a verification one — Xenon
still records the failure either way — so the fix is to say what to do next,
never to block anything.

Design rules, in the same spirit as the rest of the harness:

* **advice only**: this module never executes, never blocks, never mutates a
  receipt.  It appends one note to the next view;
* **derived, not guessed**: every branch keys off the receipt's own error text
  or the tool's declared schema, so the same failure always gets the same
  advice (replay-safe, no clock, no I/O);
* **bounded**: at most one advice line per failure, and the note list the view
  shows is already capped.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

__all__ = [
    "advice_for_blocked_run",
    "advice_for_failure",
    "advice_for_run_failure",
]

#: A run that stopped because the *turn* was not allowed to do something.  The
#: reader here is whoever asked for the run (another agent, or the human), not
#: our model: retrying inside the loop is already over, so "ask for escalation"
#: would be advice to a process that no longer exists.
_BOUNDARY_REFUSAL = re.compile(
    r"read[- ]only mode|只读模式|boundary refuses|requires approval|needs an approver",
    re.I,
)

_BOUNDARY_REFUSAL_ADVICE = (
    "这一轮是被权限边界拒的，不是工具坏了：任务需要写或执行权限。"
    "以更高的 `--permission`（例如 auto-edit）启动 MCP server / 在 Terminal 里交互式跑，"
    "或者由调用方自己完成这一步——同一个任务在只读服务里重试不会变。"
)


def advice_for_blocked_run(reason: str) -> str:
    """One sentence for a run that a boundary stopped, or ``""``."""

    if not reason:
        return ""
    if _BOUNDARY_REFUSAL.search(str(reason)):
        return _BOUNDARY_REFUSAL_ADVICE
    return ""

#: What to tell whoever asked for this run when it died on our side of the
#: boundary.  Not the same reader as ``advice_for_failure``: that one advises our
#: model about a failed *tool*; this one answers a caller about a failed *run*,
#: and the caller is usually another agent or a human who can only choose between
#: "fix the account" and "try again".
_RUN_FAILURE_ADVICE: dict[str, str] = {
    "llm": (
        "模型调用失败（provider / 账号侧），不是任务本身失败。检查该 provider 的额度与凭据；"
        "账本已记下原因，用 `xenon_evidence` 可复读。"
    ),
    "network": (
        "网络问题，不是任务本身失败；重试前先确认 provider 是否可达。"
        "账本已记下原因，用 `xenon_evidence` 可复读。"
    ),
    "cancelled": "这次运行被取消了，不是失败；需要的话重新发起。",
}

_RUN_FAILURE_FALLBACK = (
    "读 `ledger` 指的那份账本（`xenon_evidence`）看它死在哪一步。"
)


def advice_for_run_failure(failure: Mapping[str, Any] | None) -> str:
    """One sentence for a run that failed before it could be finalized.

    ``failure`` is an ``ErrorEnvelope.to_dict()`` (or an empty mapping when the
    record did not carry one).  The kind picks the sentence; the retry flag
    decides the tail, in so many words — a caller should not have to infer
    "retry me" from a conditional clause.
    """

    if not failure:
        return _RUN_FAILURE_FALLBACK
    kind = str(failure.get("kind") or "")
    advice = _RUN_FAILURE_ADVICE.get(kind, _RUN_FAILURE_FALLBACK)
    if kind in _RUN_FAILURE_ADVICE:
        advice += (
            " 这类失败可以重试。"
            if failure.get("retryable")
            else " 不可重试：重试只会得到同一个答案。"
        )
    return advice

#: (pattern, advice).  Ordered: the first match wins, so put the specific
#: cases before the generic ones.
_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"省略内容的占位注释"),
        "No files changed. Read the original and retry with edits using file_path, "
        "old_text and new_text. Do not repeat the incomplete whole-file replacement.",
    ),
    (
        # A boundary refusal is not a failure to work around: the capability is
        # there and a human can widen the turn for one call.  Without this line
        # a real run hit "read-only mode" twice, never asked, and delivered an
        # unverified guess — the user saw "这里没有弹出授权".
        re.compile(r"read[- ]only mode|只读模式|boundary refuses", re.I),
        "The turn's boundary refused this call, not the tool.  If the task "
        "really needs it, ask for exactly this call with `request_escalation` "
        "(same capability and params) — the user may approve it for one call.  "
        "Do not answer from guesswork instead.",
    ),
    (
        # The command precheck refuses unquoted `$var` / `$()` / backticks
        # before anything runs, and its message ends with a hint about
        # PowerShell variables — which used to match the "missing parameter"
        # rule below and send the model off to fix the wrong thing (#456).
        re.compile(
            r"SecurityError|未授权的 shell|命令包含未授权|unquoted \$|运行时拼装", re.I
        ),
        "Nothing ran: the command precheck refused this as a runtime-assembled "
        "command (unquoted `$var`, `$()`, or backticks).  Quote the arguments, "
        "or put the logic in a script and run that with `run_script`.  Do not "
        "re-send it unchanged.",
    ),
    (
        re.compile(r"需要\s*\w+|is required|missing required|required argument", re.I),
        "The call is missing a required parameter.  Read the tool's `params` in "
        "this view and pass exactly those names; if the task is already done, "
        "submit `finish` instead of retrying.",
    ),
    (
        re.compile(r"not found|不存在|no such file|ENOENT", re.I),
        "That path does not exist.  Search the workspace first (it also tells "
        "you the real name), then read the file it reports.",
    ),
    (
        re.compile(r"is a directory|这是一个目录|EISDIR", re.I),
        "That path is a directory.  Use `search` to list it, or read a file "
        "inside it.",
    ),
    (
        re.compile(r"permission denied|拒绝访问|EACCES|Errno 13", re.I),
        "The operating system refused this path.  It is not an approval issue: "
        "the path itself is not readable/writable by this process.  Pick another "
        "location in the workspace.",
    ),
    (
        re.compile(r"path (?:escapes|is outside)|路径越界|outside the workspace", re.I),
        "The target is outside the workspace fence.  Either work inside the "
        "workspace, or ask the operator to allow that directory — the refusal "
        "is a decision, not a bug.",
    ),
    (
        re.compile(r"timed? ?out|timeout|超时", re.I),
        "The call timed out.  Do not repeat it unchanged: narrow the target "
        "(one file, a smaller range) or use a cheaper check.",
    ),
    (
        re.compile(r"ambiguous|多匹配|multiple matches", re.I),
        "Several resources match.  Name exactly one of the candidates reported "
        "by the error before calling again.",
    ),
    (
        re.compile(r"tests? failed|测试失败", re.I),
        "The test run failed.  Read the failing test's output to see which "
        "source it exercises, edit that source, then re-run the tests.  Do not "
        "re-run the same failing test unchanged, and do not claim `test_passed` "
        "until the run is green.",
    ),
    (
        re.compile(r"exit code|non-zero exit|status 4\d\d|status 5\d\d", re.I),
        "The command exited non-zero.  Read its stderr above; the next call "
        "should address that specific error, not re-run the command.",
    ),
)

_GENERIC = (
    "That call failed.  The error above is the evidence: change one thing "
    "(target, parameter, or tool) before calling again."
)


def _error_text(receipt: Mapping[str, Any]) -> str:
    parts = [str(receipt.get("error") or "")]
    for effect in receipt.get("effects") or ():
        if isinstance(effect, Mapping):
            parts.append(str(effect.get("error") or ""))
            # A ``test_run`` receipt carries ``failed``/``tests_run`` counts, not
            # an ``error`` string.  Surface them so a test failure reaches the
            # model as "2 of 4 tests failed" instead of falling through to the
            # generic "change one thing" advice (#461: the model re-ran the same
            # failing test unchanged instead of editing the source).
            failed = effect.get("failed")
            if isinstance(failed, int) and failed > 0:
                total = effect.get("tests_run")
                parts.append(
                    f"{failed} of {total} tests failed"
                    if isinstance(total, int)
                    else f"{failed} tests failed"
                )
    return " ".join(part for part in parts if part)


#: A traceback line ``E   AttributeError: 'NoneType' object has no attribute
#: 'resolve'``.  The exception is the *specific* bug; the generic test advice
#: ("read the failing test's output") sent the model back to re-run the same
#: test instead of editing the one line that raised (#462).
_EXC_LINE = re.compile(r"\b([A-Za-z_]\w*(?:Error|Exception|Warning)):\s*([^\n]{0,160})")
#: The ``file.py:123`` a traceback's summary line names.
_FILE_LINE = re.compile(r"([A-Za-z0-9_./\\-]+\.py):(\d+)")


def _exception_summary(text: str) -> str:
    """The one exception a traceback is really about, with its location.

    ``AttributeError: 'NoneType' object has no attribute 'resolve'`` plus the
    file and line, or ``""`` when the failure is not a code exception.
    """

    exc = _EXC_LINE.search(text)
    if not exc:
        return ""
    kind = exc.group(1)
    message = " ".join(exc.group(2).split()).rstrip(":")
    summary = f"{kind}: {message}" if message else kind
    loc = _FILE_LINE.search(text)
    if loc:
        summary += f" ({loc.group(1)}:{loc.group(2)})"
    return summary


def advice_for_failure(receipt: Mapping[str, Any]) -> str:
    """One actionable sentence for a failed receipt, or ``""``.

    ``receipt`` is the ledger payload's ``receipt`` mapping (the same shape the
    view already reads), so this works on a replayed ledger with no live objects.
    """

    status = str(receipt.get("status") or "")
    if status not in {"failed", "denied", "timeout", "timed_out"}:
        return ""
    text = _error_text(receipt)
    # pytest output includes plugin names (e.g. timeout) and arbitrary
    # assertion text. Prefer the structured result over incidental words.
    match_text = text
    if status in {"timeout", "timed_out"}:
        match_text = "timeout"
    elif status == "failed" and any(
        isinstance(effect, Mapping) and effect.get("type") == "test_run"
        and isinstance(effect.get("failed"), int) and effect["failed"] > 0
        for effect in receipt.get("effects") or ()
    ):
        match_text = "tests failed"
    for pattern, advice in _RULES:
        if pattern.search(match_text):
            exc = _exception_summary(text)
            if exc:
                return f"{advice} The specific error was: {exc}."
            return advice
    return _GENERIC
