"""Derive verifiable obligations from the task text (#420).

V2 (task-level) verification had nothing to verify: ``TaskSpec.obligations``
existed but nothing ever filled it, so global coverage was always empty.  This
module fills it deterministically from the user's own words.

What is derived, and what is deliberately **not**:

* **derived**: a filename the task asks you to *change* ("改 calc.py") becomes
  ``file_changed(calc.py)``; a test entry point ("跑 pytest test_calc.py") or a
  file the task asks to *pass* ("让 test_x.py 通过") becomes
  ``test_passed(target)``.  Both are checked by the existing resolver against
  real facts. Explicit Python integer replacements also require a matching
  assignment at baseline and delivery. This does not verify runtime behavior.
* **not derived**: prose requirements ("不要删测试", "三处都要改").  There is no
  deterministic way to bind those to a fact, and inventing a check would be
  worse than absence: it would report coverage that does not exist.

This is the harness layer: it reads human text and emits kernel contracts.  The
kernel keeps matching claims to facts and never parses prose itself.

**Classification, not pattern matching.**  Matching a filename and demanding it
change is wrong whenever the file was merely named.  A real task — "Fix it so
test_calc.py passes" — produced ``file_changed(test_calc.py)``; editing a test
file is the opposite of the ask, so a correct run that only touched the source
file was refused.  An unanswerable-but-wrong contract is worse than no contract:
it manufactures false assurance.

So every filename is classified by what the surrounding words ask of it, using
the same read/write split the permission layer already enforces (chapter 8 of
the architecture doc) rather than a second vocabulary:

* **write**  — the file is what you must change  -> ``file_changed``
* **verify** — the file is what must pass        -> ``test_passed``
* **read**   — the file is only looked at        -> no obligation
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from xenon.kernel.contracts import Obligation, PropositionKind
from xenon.kernel.paths import PYTEST_OPTIONS_WITH_VALUE, python_test_selectors

__all__ = ["derive_obligations", "filter_obligations_for_scope"]

#: Cap so a long document cannot turn into hundreds of checks.
_MAX_OBLIGATIONS = 12

_ASSIGNMENT = re.compile(
    r"(?<![\w.])([a-zA-Z_]\w*)\s*=\s*(-?[0-9]{1,18})\s*`?\s*"
    r"(?:改为|改成|替换为|变为|(?i:to)\b|->|→)\s*`?\s*\1\s*=\s*(-?[0-9]{1,18})"
    r"(?=\s*(?:$|[，,。;；`\n]|\.(?!\d)|\bin\b))"
)

#: A code/config file named in the task.  Deliberately narrow: an extension we
#: can act on, no globs, no directories.
_FILE = re.compile(
    r"(?<![\w/\\])([A-Za-z0-9_.\-/\\]+\.(?:py|ts|tsx|js|jsx|md|json|ya?ml|toml|"
    r"go|rs|java|rb|c|cpp|h|hpp|sh|cfg|ini))(?![\w])"
)

#: Test entry points.  A concrete file wins; otherwise the runner alone.
_TEST_RUNNER = re.compile(r"\b(pytest|npm\s+test|yarn\s+test|go\s+test|ctest|tox)\b")
_PYTEST_TOKEN = re.compile(
    r"""[ \t]+("[^"\n]+"|'[^'\n]+'|(?:\[[^\]\n]*\]|[A-Za-z0-9_./\\:=\-])+)"""
)
_PYTEST_COMMAND_VERB = re.compile(
    r"(?:run|rerun|execute|use|using|running|rerunning|executing|运行|执行|跑|重跑)\s*"
    r"(?:python3?\s+-m\s+)?$",
    re.IGNORECASE,
)
_PYTEST_DIRECTORY_SELECTORS = frozenset(
    {"test", "tests", "unit", "unittest", "integration", "e2e"}
)
_RUN_COMMAND = re.compile(
    r"(?:运行|执行|跑|重跑|复现|\b(?:run|rerun|execute))\s*(?:python3?\s+-m\s+)?$", re.I
)


def _pytest_arguments(text: str) -> list[tuple[int, int, bool, tuple[str, ...]]]:
    """Separate command selectors from prose and option values."""
    commands = []
    for runner in re.finditer(r"\bpytest\b", text):
        # The word can be a topic (“a pytest node”), a package name or part of
        # an error description. Only parse it as an invocation at a command
        # boundary or immediately after an execution verb. Otherwise ordinary
        # prose becomes positional test paths and creates impossible debt.
        before = text[:runner.start()]
        command_prefix = re.split(r"[\n;；.!?！？]", before)[-1]
        at_boundary = not before.strip() or before.rstrip().endswith(
            ("`", ":", "：", "$", "。", "！", "？", ";", "；", "!", "?")
        )
        explicit_verb = _PYTEST_COMMAND_VERB.search(command_prefix) is not None
        if not at_boundary and not explicit_verb:
            continue
        requested = _request_context(text, runner.start())
        position = runner.end()
        tokens = []
        needs_option_value = False
        while match := _PYTEST_TOKEN.match(text, position):
            token = match.group(1)
            if token.lower() in {
                "failed", "fails", "passed", "passes", "yesterday", "then", "and",
                "but", "after", "before", "until", "please", "successfully", "work",
                "to", "for", "so", "if", "when", "which", "that", "with", "without",
            }:
                break
            end_sentence = token.endswith(".") and token not in (".", "..")
            selector_token = token[:-1] if end_sentence else token
            unquoted = (
                selector_token[1:-1]
                if selector_token[:1] in {"\"", "'"}
                else selector_token
            )
            if not needs_option_value and not token.startswith(("\"", "'", "-")):
                is_selector = (
                    unquoted in {".", ".."}
                    or unquoted.lower() in _PYTEST_DIRECTORY_SELECTORS
                    or unquoted.lower().startswith("test_")
                    or "::" in unquoted
                    or "/" in unquoted
                    or "\\" in unquoted
                    or Path(unquoted).suffix.lower() in {
                        ".py", ".pyw", ".txt", ".ini", ".toml", ".yaml", ".yml"
                    }
                )
                if not is_selector and not (explicit_verb and not tokens):
                    break
            # A sentence-ending dot is outside a selector. Preserve . and ..
            # as directory targets and dots inside filenames.
            tokens.append(selector_token)
            if needs_option_value:
                needs_option_value = False
            elif token in PYTEST_OPTIONS_WITH_VALUE:
                needs_option_value = True
            position = match.end()
            if end_sentence:
                break
        paths = python_test_selectors("pytest " + " ".join(tokens))
        if paths is None:
            # Unknown options may consume a selector. Keep the literal request
            # unresolved instead of accepting an unrelated default-suite pass.
            paths = ("pytest " + " ".join(tokens),)
        # In "pytest a.py b.py failed yesterday", a.py and b.py may
        # illustrate an incident. An explicit rerun still binds both files.
        historical = re.match(r"[ \t]+(?:失败|failed\b)", text[position:], re.I)
        explicit = _RUN_COMMAND.search(text[:runner.start()])
        later_invocation = re.search(r"\bpytest\b", text[runner.end():], re.I)
        later_rerun = re.search(
            r"(?:修复|修改|重跑|再次运行|再次执行|rerun|run again)",
            text[position:],
            re.I,
        )
        # At a sentence boundary, ``pytest`` can introduce either a bare
        # command or prose such as ``pytest reports node failure``. Without an
        # explicit execution verb, require a selector or a bare command with
        # no trailing sentence text before treating it as an invocation.
        trailing = text[position:].strip()
        invocation_evidence = explicit_verb or bool(tokens) or not trailing or trailing in {".", "。"}
        if not invocation_evidence:
            continue
        if historical and not explicit:
            requested = bool(later_rerun and not later_invocation)
        commands.append((runner.start(), position, requested, paths or ()))
    return commands


# Only explicit requests for the entire suite, without a trailing scope.
_WHOLE_SUITE = re.compile(
    r"(?:运行|执行|跑完?|通过)(?:全部|所有|全量)测试(?:用例)?"
    r"|\b(?:run|execute|pass)\s+(?:all\s+tests|the\s+(?:full|entire)\s+test\s+suite)\b",
    re.IGNORECASE,
)


_NON_SOURCE = re.compile(r"^(?:README|LICENSE|CHANGELOG|TASK)\.", re.IGNORECASE)

#: Words that ask for a change.  English verbs are matched on word boundaries
#: so ``create`` does not fire inside ``created_at`` and ``read`` does not fire
#: inside ``readme``.
_WRITE_EN = re.compile(
    r"\b(?:fix|fixes|fixed|fixing|update|updates|updated|editing|edit|edits|"
    r"modify|modifies|modified|change|changes|changed|implement|implements|"
    r"implemented|add|adds|added|create|creates|created|remove|removes|removed|"
    r"delete|deletes|deleted|rename|renames|renamed|refactor|refactors|"
    r"refactored|replace|replaces|replaced|write|writes|wrote|patch|patches|"
    r"adjust|adjusts|adjusted)\b"
    r"|needs?\s+(?:a\s+)?(?:work|fix|update|change|edit)"
    r"|\bwork\s+on\b"
)
_WRITE_ZH = ("修改", "修", "改", "修复", "修正", "更新", "实现", "添加", "新增",
             "删除", "移除", "重命名", "重构", "替换", "调整", "补充",
             "创建", "新建", "生成", "写入", "写")

_READ_EN = re.compile(
    r"\b(?:review|reviews|reviewed|read|reads|reading|look|looking|check|"
    r"checks|checking|analy[sz]e|analy[sz]es|inspect|inspects|examine|examines|"
    r"study|studies|browse|see|understand)\b"
)
_READ_ZH = ("查看", "看", "读", "阅读", "检查", "分析", "审查", "研究",
            "了解", "浏览", "参考")

_VERIFY_EN = re.compile(
    r"\b(?:run|runs|ran|running|execute|executes|executed|test|tests|tested|"
    r"testing|verify|verifies|verified|pytest)\b"
)
_VERIFY_ZH = ("跑", "运行", "执行", "测试", "验证")

#: A filename followed by one of these is describing a *result* the task wants,
#: not an artifact to change: "…so test_calc.py passes", "让 test_x.py 通过".
#: Matched on a word boundary: ``password`` must not read as ``pass``.
_VERIFY_OUTCOME_RE = re.compile(
    # ASCII lookahead, not ``\w``: Chinese has no word boundaries, and
    # "\w" made "通过测试" fail the guard while "password" must fail it.
    r"^(?:passes|pass|passing|failed|fails|failing|通过|失败|走通)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

#: Phrases that introduce a file the task *describes* rather than edits:
#: "fix the bug described in BUG.md".  A verb before one of these governs the
#: described thing, not the file it lives in.
_DESCRIBING = re.compile(
    r"described\s+in|mentioned\s+in|根据|描述|详见|参见", re.IGNORECASE
)

#: Negation markers.  "don't change calc.py" is an instruction to LEAVE the
#: file alone; turning it into ``file_changed`` made the obligation impossible
#: to satisfy for a compliant agent.  The turn policy layer (:mod:`xenon.repl.
#: execution_policy`) registers the same paths as write-protected.
_NEGATION_ZH = re.compile(r"(?:不要|别|勿|不得|禁止|切勿|无需)")
_NEGATION_EN = re.compile(r"\b(?:don'?t|do\s+not|never|avoid)\b", re.IGNORECASE)
#: A keep-unchanged result stated *after* the filename.
_AFTER_KEEP = re.compile(
    r"^\s*(?:不变|保持不变|原样|不动|别动|unchanged|untouched|as\s+is)",
    re.IGNORECASE,
)

#: How far back/forward to look for the word that governs a filename.  The
#: backward window is wider to span a verb plus a long directory path; the
#: forward window only needs to reach a post-positioned verb ("文件 需要修复").
_WINDOW = 32
_BACK_WINDOW = 64

#: Sentence/clause terminators.  Search for a governing verb never crosses
#: these: commas (including Chinese 、，) deliberately are NOT terminators —
#: one verb governs a comma-separated file list ("更新 a.py、b.py").
#: A Latin "." only counts when followed by whitespace/end — the dot inside
#: "a.py" is immediately followed by letters and must not cut the clause; a
#: sentence period is followed by a space.
_CLAUSE_END = re.compile(r"[。！？；\n!?;]|\.(?=\s|$)")

#: Sequential connectors.  A verb after one of these starts a *new* action and
#: does not govern the file just named ("c.py then run tests" — the tests are
#: not what c.py must do as an obligation); only the verb the file is the
#: subject/object of may govern it ("shapes.py 需要修复").
_AFTER_CONNECTOR = re.compile(
    r"\bthen\b|\bafterwards?\b|然后|接着|之后|随后|接下来"
)


def _normalise(path: str) -> str:
    value = path.replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value


def _looks_like_test(path: str) -> bool:
    """A test *entry point*, judged by naming convention rather than substring.

    ``latest.py`` and ``contest.py`` contain "test" without being tests; a
    wrongly attributed ``test_passed(latest.py)`` can never be satisfied by a
    real test receipt.
    """

    normalised = _normalise(path)
    name = normalised.rsplit("/", 1)[-1].lower()
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or name in {"test.py", "tests.py", "conftest.py"}
        or normalised.startswith("tests/")
        or "/tests/" in f"/{normalised}"
    )


def _mask_paths(segment: str) -> str:
    """Blank out file paths so an identifier cannot be read as a verb.

    Measured C10 run: "buggy_calc.py 里有 bug，e2e_scratch/tests/test_x.py …"
    — the ``tests`` inside the *next* file's path matched ``\\btests\\b`` and
    was read as a "run the tests" verb governing ``buggy_calc.py``.  The
    resulting ``test_passed(buggy_calc.py)`` could never be satisfied by a
    test receipt (no suite is named that), so the turn could not settle its
    debt.  A path is data; only the prose around it may govern it.
    """

    return _FILE.sub(lambda match: " " * len(match.group(0)), segment)


def _clause_before(text: str, start: int) -> str:
    """The current clause's text immediately before the filename.

    Capped at ``_BACK_WINDOW`` and cut at the last sentence terminator, so a
    verb governing an earlier sentence cannot win, and long paths cannot push
    the governing verb out of reach.  A describing phrase ("described in",
    "根据") also cuts: the verb before it governs the *bug*, not the file it
    is written in.
    """

    segment = text[max(0, start - _BACK_WINDOW) : start]
    boundaries = [item.end() for item in _CLAUSE_END.finditer(segment)]
    if boundaries:
        segment = segment[boundaries[-1]:]
    describing = list(_DESCRIBING.finditer(segment))
    if describing:
        segment = segment[describing[-1].end():]
    return _mask_paths(segment).lower()


def _clause_after(text: str, end: int) -> str:
    """The current clause's text immediately after the filename."""

    segment = text[end : end + _WINDOW]
    boundary = _CLAUSE_END.search(segment)
    if boundary is not None:
        segment = segment[: boundary.start()]
    # A sequential connector starts a new action; verbs beyond it cannot
    # govern this file.
    connector = _AFTER_CONNECTOR.search(segment)
    if connector is not None:
        segment = segment[: connector.start()]
    return _mask_paths(segment).lower()


def _nearest_verb(segment: str, *, side: str) -> tuple[int, str] | None:
    """The closest governing verb in one side-clause and its kind.

    Distance is measured from the filename edge: end-of-match on the left
    (``side="before"``), start-of-match on the right — so before/after results
    are directly comparable.  ``None`` when this side carries no verb.
    """

    candidates = [
        (_VERIFY_EN, _VERIFY_ZH, "verify"),
        (_WRITE_EN, _WRITE_ZH, "write"),
        (_READ_EN, _READ_ZH, "read"),
    ]
    best: tuple[int, str] | None = None
    length = len(segment)
    for en_pattern, zh_suffixes, kind in candidates:
        en_match = None
        for item in en_pattern.finditer(segment):
            en_match = item
            if side == "after":
                break  # first match is the nearest on the right
        if en_match is not None:
            distance = (
                en_match.start()
                if side == "after"
                else length - en_match.end()
            )
            if best is None or distance < best[0]:
                best = (distance, kind)
        for suffix in zh_suffixes:
            position = segment.rfind(suffix) if side == "before" else segment.find(suffix)
            if position < 0:
                continue
            distance = (
                position
                if side == "after"
                else length - (position + len(suffix))
            )
            if best is None or distance < best[0]:
                best = (distance, kind)
    return best


def _request_context(text: str, start: int) -> bool:
    """Keep a prohibition or a how-to question out of execution obligations."""
    before = re.split(r"[,，。;；.!?！？\n]", text[:start])[-1]
    return not (
        _NEGATION_ZH.search(before) or _NEGATION_EN.search(before)
        or re.search(r"怎么|如何|怎样|\b(?:how|explain|skip|without)\b", before, re.I)
    )


def _requests_suite(text: str) -> bool:
    for match in _WHOLE_SUITE.finditer(text):
        tail = text[match.end():].lstrip(" \t")
        if (not tail or tail[0] in "。；，,;.!\n") and _request_context(text, match.start()):
            return True
    return False


def _classify(text: str, start: int, end: int) -> str:
    """What does the task ask of the file at ``text[start:end]``?

    The outcome check comes first on purpose.  "Fix it so test_calc.py passes"
    has a write verb ("Fix") earlier in the sentence, but it governs a different
    file; what governs *this* one is "passes" immediately after it.

    Then the nearest governing verb on either side wins — verbs follow the
    filename as often as they precede it ("shapes.py 需要修复").  When **no**
    verb governs the file in either direction, the file was merely named; the
    safe classification is read (no obligation): an unsatisfiable contract is
    worse than no contract (design doc §1.5, calibrated 2026-11-10).
    """

    after = _clause_after(text, end)
    if _VERIFY_OUTCOME_RE.match(after.lstrip()):
        return "verify"

    before = _clause_before(text, start)
    # A test can be the subject of a description in a new clause. A verb
    # (or a function named "add") in the previous clause does not edit it.
    if _looks_like_test(_normalise(text[start:end])):
        if re.search(r"(?:以通过|使其通过|\bto pass)\s*$", before):
            return "verify" if _request_context(text, start) else "read"
        if re.search(r"[,，]\s*(?:(?:但(?:是)?|but)\s*)?$", before) and re.match(
            r"\s*(?:(?:期望|预期)(?!值|\s*(?:改|更新|修改))|描述|expects\b|describes\b)", after
        ):
            return "read"

    # Keep the shared verb for a file list ("update a.py and b.py, run
    # pytest ..."). A later clause must not steal the last list item.
    left = _nearest_verb(before, side="before")
    if left and left[1] == "write":
        after = re.split(
            r"[,，]\s*(?=运行|执行|跑|验证|(?:run|execute|verify|pytest)\b)", after, maxsplit=1
        )[0]
    right = _nearest_verb(after, side="after")
    nearest = right if right and (not left or right[0] < left[0]) else left

    kind = nearest[1] if nearest is not None else "read"
    if kind == "verify" and not _request_context(text, start):
        return "read"
    # A negated write is an instruction to leave the file alone: the turn
    # policy registers it as write-protected, and demanding ``file_changed``
    # would make compliance impossible.
    if kind == "write" and (
        _AFTER_KEEP.match(after.lstrip())
        or _NEGATION_ZH.search(before)
        or _NEGATION_EN.search(before)
    ):
        return "read"
    return kind


def derive_obligations(objective: str, *, since_seq: int = 0) -> tuple[Obligation, ...]:
    """Verifiable obligations implied by the task text, in a stable order."""

    if not objective.strip():
        return ()

    seen: set[tuple[str, str]] = set()
    obligations: list[Obligation] = []

    assignments: dict[str, list[Any]] = {}

    def add(kind: PropositionKind, target: str, *, whole_suite: bool = False) -> None:
        key = (kind.value, target)
        if key in seen or len(obligations) >= _MAX_OBLIGATIONS:
            return
        seen.add(key)
        obligations.append(
            Obligation(
                id=f"v2-{kind.value}-{len(obligations) + 1}",
                kind=kind,
                target=target,
                expect=(
                    {"python_assignment": assignments[target]}
                    if kind is PropositionKind.FILE_CHANGED and target in assignments
                    else {"whole_suite": True} if whole_suite else {}
                ),
                since_seq=since_seq,
            )
        )

    raw_files: list[str] = []
    roles: dict[str, set[str]] = {}
    test_targets: dict[str, list[str]] = {}
    #: Files the text says must "pass" / "通过" — the file itself is the thing
    #: that has to change, even when it is not a test.
    outcome_verified: set[str] = set()
    pytest_commands = _pytest_arguments(objective)
    mentions = [
        (match.start(1), match.end(1), match.group(1), None)
        for match in _FILE.finditer(objective)
        if not any(start <= match.start(1) < end for start, end, _, _ in pytest_commands)
    ]
    for start, end, requested, selectors in pytest_commands:
        for selector in selectors:
            mentions.append((start, end, selector, requested))
    for start, end, selector, argument in sorted(mentions, key=lambda mention: mention[0]):
        path = _normalise(selector.partition("::")[0])
        if not path or _NON_SOURCE.match(path):
            continue
        raw_files.append(path)
        if argument is None:
            role = _classify(objective, start, end)
        else:
            # A following write verb governs the next clause, never the
            # last positional selector. A separate edit mention still wins.
            role = "verify" if argument else "read"
        roles.setdefault(path, set()).add(role)
        if role == "verify" and (argument or _looks_like_test(path)):
            node = re.match(r"(?:::[\w-]+)+(?:\[[^\]\n]+\])?", objective[end:])
            target = _normalise(selector) if argument else path + (node.group() if node else "")
            test_targets.setdefault(path, []).append(target)
        if role == "verify" and argument is None and _VERIFY_OUTCOME_RE.match(
            _clause_after(objective, end).lstrip()
        ):
            outcome_verified.add(path)

    # A task often names a full path once and then refers to the same file by
    # basename ("common.py:188").  Treating the basename as a second target
    # invented an obligation nobody could satisfy: the run dogfooded on
    # SmartBench #26 finished blocked on a third "common.py" no one was asked
    # to change.  When a longer path already ends with the bare name, the
    # longer path wins.
    files: list[str] = []
    for path in raw_files:
        if any(
            other != path and other.endswith("/" + path)
            for other in raw_files
        ):
            continue
        files.append(path)

    # Only associate a literal replacement when its destination is unambiguous.
    sources = {p for p in files if p.endswith(".py") and "write" in roles[p]}
    replacements = list(_ASSIGNMENT.finditer(objective))
    if len(sources) == len(replacements) == 1:
        match = replacements[0]
        if _request_context(objective, match.start()):
            assignments[next(iter(sources))] = [match[1], int(match[2]), int(match[3])]

    # One role per file, strongest ask wins: a file mentioned twice, once to
    # read and once to change, still has to change.
    for path in files:
        wanted = roles.get(path) or {"write"}
        if "write" in wanted:
            add(PropositionKind.FILE_CHANGED, path)
        if "verify" in wanted:
            if path in test_targets:
                for target in test_targets[path]:
                    add(PropositionKind.TEST_PASSED, target)
            elif path in outcome_verified:
                # "让 calc.py 通过测试": the source file is what must change.
                # No test receipt will ever be named ``calc.py``; demanding
                # one made the turn's debt impossible to discharge.
                add(PropositionKind.FILE_CHANGED, path)
            # A source file merely named beside a verify verb ("读 calc.py 并
            # 跑测试") gets no obligation: the runner check below covers it.

    runner = next(
        (m for m in _TEST_RUNNER.finditer(objective)
         if _request_context(objective, m.start())
         and (m.group(1).lower() != "pytest"
              or any(start == m.start() for start, _, _, _ in pytest_commands))
         and not any(start == m.start() and not requested
                     for start, _, requested, _ in pytest_commands)),
        None,
    )
    if _requests_suite(objective):
        add(PropositionKind.TEST_PASSED, "", whole_suite=True)
    elif runner and not test_targets:
        # Only a test being edited can supply an implicit runner target.
        test_file = next(
            (path for path in files if _looks_like_test(path) and "write" in roles[path]), ""
        )
        add(PropositionKind.TEST_PASSED, test_file or runner.group(1))

    return tuple(obligations)


def filter_obligations_for_scope(
    obligations: tuple[Obligation, ...], scope: Any
) -> tuple[Obligation, ...]:
    """Drop write obligations the user's own constraint made impossible.

    A turn that says "先不要改任何文件" or "只改 a.py" cannot be asked to
    ``file_changed`` anything else: the kernel would open debt for obeying the
    instruction.  Read/test obligations survive — they need no write.
    """

    if scope is None or getattr(scope, "is_open", True):
        return obligations
    kept: list[Obligation] = []
    for item in obligations:
        if item.kind in (PropositionKind.FILE_CHANGED, PropositionKind.FILE_CREATED):
            if not scope.permits(item.target):
                continue
        kept.append(item)
    return tuple(kept)
