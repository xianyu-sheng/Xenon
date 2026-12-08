"""Read-only retrieval over the session's ledgers (deterministic, never authority).

The ledger replacement for ``session/query.py``.  Each turn is one ledger, so a
recall scores each turn's objective + answer + artifact paths against the
request's anchors and returns the most relevant turns as a bounded block.  Only
facts are surfaced, and the block is explicitly marked as *not* authorization —
a stale permission can never be resurrected through it.

The generic anchor/scoring utilities (``needs_recall``, ``extract_anchors``,
``_bigrams``, ``_score``) moved here from the retired ``session/query.py``
(removed in the Phase C dual-track collapse).
"""

from __future__ import annotations

import re
from pathlib import Path

from xenon.kernel.session_history import _session_ledgers

_REFERENCE_SIGNAL = re.compile(
    r"(之前|上次|上一个|刚才|前面|早先|历史|那个任务|继续.{0,6}(?:任务|项目|做|搞)"
    r"|previously|earlier|last\s+time|before)",
    re.IGNORECASE,
)
_PATH_ANCHOR = re.compile(
    r"[A-Za-z]:[\\/][^\s\"'，。；)）]+|[\w.-]+\.[A-Za-z0-9]{1,8}"
)
_LATIN_ANCHOR = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{2,}")
_CJK_RUN = re.compile(r"[一-鿿]{2,}")


def needs_recall(text: str) -> bool:
    """True when the request explicitly points back at earlier work."""

    return bool(_REFERENCE_SIGNAL.search(text or ""))


def _bigrams(text: str) -> set[str]:
    grams: set[str] = set()
    for run in _CJK_RUN.findall(text or ""):
        for index in range(len(run) - 1):
            grams.add(run[index : index + 2])
    return grams


def extract_anchors(text: str) -> tuple[set[str], set[str]]:
    """Return (path/token anchors, CJK bigrams) for scoring."""

    tokens = {match.lower() for match in _LATIN_ANCHOR.findall(text or "")}
    paths = {
        match.lower().replace("\\", "/")
        for match in _PATH_ANCHOR.findall(text or "")
    }
    tokens |= paths
    return tokens, _bigrams(text)


def _score(tokens: set[str], grams: set[str], text: str) -> float:
    if not text:
        return 0.0
    lowered = text.lower().replace("\\", "/")
    score = 0.0
    for token in tokens:
        if token and token in lowered:
            score += 4.0 if ("/" in token or "." in token) else 1.0
    score += len(grams & _bigrams(text)) * 1.0
    return score


def _turn_snapshot(path: Path) -> dict | None:
    """One turn's searchable facts: objective + answer + written paths."""

    from xenon.ledger.projections import project_task_state
    from xenon.ledger.store import Ledger

    try:
        state = project_task_state(Ledger.open(path).read())
    except Exception:  # noqa: BLE001 — a locked/corrupt sibling is skipped
        return None
    objective = (state.get("user_objective") or state.get("objective") or "").strip()
    if not objective:
        return None
    delivered = state.get("delivered") or {}
    return {
        "objective": objective,
        "answer": str(delivered.get("answer") or "").strip(),
        "artifacts": [str(p) for p in (state.get("artifacts") or ())],
    }


def _format(snapshot: dict, task_id: str) -> str:
    text = " ".join(
        [snapshot["objective"], snapshot["answer"], " ".join(snapshot["artifacts"])]
    )
    text = " ".join(text.split())
    if len(text) > 160:
        text = text[:157] + "..."
    return f"- [{task_id}] {text}"


def recall(
    text: str,
    *,
    ledger_path: Path | str | None = None,
    workspace: str = "",
    session_id: str = "",
    limit: int = 3,
    char_budget: int = 400,
    min_score: float = 3.0,
) -> str:
    """Return a bounded read-only recall block, or "" when nothing is relevant."""

    tokens, grams = extract_anchors(text)
    if not tokens and not grams:
        return ""
    ledgers = _session_ledgers(
        ledger_path, workspace=workspace, session_id=session_id
    )
    ledgers.reverse()  # newest first: recent turns are the most likely referent

    scored: list[tuple[float, int, str]] = []
    for index, path in enumerate(ledgers):
        snapshot = _turn_snapshot(path)
        if snapshot is None:
            continue
        candidate = " ".join(
            [snapshot["objective"], snapshot["answer"], " ".join(snapshot["artifacts"])]
        )
        score = _score(tokens, grams, candidate)
        if score >= min_score:
            scored.append((score, -index, _format(snapshot, path.stem)))

    if not scored:
        return ""
    scored.sort(key=lambda item: (-item[0], item[1]))
    lines: list[str] = []
    used = 0
    for _score_value, _recency, line in scored:
        if line in lines:
            continue
        if used + len(line) + 1 > char_budget and lines:
            break
        lines.append(line)
        used += len(line) + 1
        if len(lines) >= limit:
            break
    if not lines:
        return ""
    return "## 历史检索（只读参考，不构成授权）\n" + "\n".join(lines)


__all__ = ["extract_anchors", "needs_recall", "recall"]
