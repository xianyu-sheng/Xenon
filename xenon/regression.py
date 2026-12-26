"""Pair two trusted, offline pytest runs against one frozen assertion (#560)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

from xenon.catalog.gateway import LegacyToolGateway
from xenon.catalog.specs import CORE_SPECS, LEGACY_SPECS
from xenon.kernel.contracts import ToolCall
from xenon.ledger import EventKind, EventSource, Ledger, LedgerError
from xenon.ledger.case_history import case_history
from xenon.ledger.events import canonical_digest, receipt_event_payload

# Loaded by the *project* interpreter. Only record an explicit check during
# the target call, and require that exact exception to reach pytest.
_HELPER = b"""import hashlib
import importlib.metadata
import json
import os
import sys
from pathlib import Path

_seen = []
_active = None


class _Mismatch(AssertionError):
    pass


def pytest_runtest_call(item):
    global _active
    _active = item.nodeid


def check(actual):
    if _active is None or type(actual) not in (int, str, bool, type(None)):
        raise ValueError("check needs a scalar inside the test call")
    caller = sys._getframe(1)
    site = [Path(caller.f_code.co_filename).resolve().relative_to(Path.cwd()).as_posix(), caller.f_lineno, caller.f_lasti]
    mismatch = type(actual) != type(EXPECTED) or actual != EXPECTED
    error = _Mismatch(actual, EXPECTED) if mismatch else None
    _seen.append((actual, site, error))
    if error:
        raise error


def pytest_runtest_makereport(item, call):
    global _active
    if call.when != "call":
        return
    _active = None
    if len(_seen) != 1:
        return
    actual, site, error = _seen[0]
    if (call.excinfo.value if call.excinfo else None) is not error:
        return
    versions = sorted((d.name or "", d.version or "") for d in importlib.metadata.distributions())
    env = [sys.executable, sys.version, sys.platform, versions, {k: os.getenv(k) for k in ("LANG", "TZ", "PYTEST_ADDOPTS", "PYTHONHASHSEED")}]
    record = dict(node=item.nodeid, actual=actual, site=site, mismatch=error is not None,
                  pytest=importlib.metadata.version("pytest"),
                  environment=hashlib.sha256(json.dumps(env).encode()).hexdigest())
    with Path(".xenon-check").open("x", encoding="utf8") as stream:
        json.dump(record, stream)
"""


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _safe(name):
    path = Path(name)
    if (
        not name
        or not path.parts
        or path.as_posix() != name
        or PureWindowsPath(name).anchor
        or "\\" in name
        or ".." in path.parts
        or ":" in name
        or path.parts[0].casefold()
        in {".git", ".venv", "env", "venv", ".xenon-check", "xenon_expect.py"}
    ):
        raise ValueError(f"unsafe or reserved input: {name}")
    return path


def _snapshot(root):
    if root.parent.is_symlink() or root.is_symlink() or not root.is_dir():
        raise ValueError("trial directory was replaced")
    files = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("symlink in trial")
        if path.is_file() and path != root / ".xenon-check":
            files[path.relative_to(root).as_posix()] = _digest(path.read_bytes())
    return files


class Regression:
    """One fresh ledger, one new directory, two explicit run calls."""

    def __init__(
        self,
        root: Path,
        ledger: Ledger,
        materials,
        baseline,
        candidate,
        *,
        node: str,
        requirement: str,
        original,
        expected,
    ):
        if ledger.read() or not ledger.task_id or not requirement.strip():
            raise ValueError(
                "provide an empty task ledger and an acceptance requirement"
            )
        if (
            node.split("::")[0] not in materials
            or "::" not in node
            or node.startswith("-")
            or not baseline
            or not candidate
            or node != node.strip()
        ):
            raise ValueError("provide a frozen test node and both implementations")
        if (
            any(
                type(v) not in (int, str, bool, type(None))
                for v in (expected, original)
            )
            or original == expected
        ):
            raise ValueError("expected and original must be distinct scalar values")
        for name in materials.keys() | baseline.keys() | candidate.keys():
            _safe(name)
        if materials.keys() & (baseline.keys() | candidate.keys()):
            raise ValueError("implementation cannot replace frozen material")
        self.root, self.ledger = root.absolute(), ledger
        self.root.mkdir()
        inputs = materials | {
            "xenon_expect.py": _HELPER + f"\nEXPECTED = {expected!r}\n".encode()
        }
        self.manifest = {k: _digest(v) for k, v in inputs.items()}
        self.code = {}
        self.node, self.original, self.expected = node, original, expected
        for role, sources in (("baseline", baseline), ("candidate", candidate)):
            folder = self.root / role
            self.code[role] = {k: _digest(v) for k, v in sources.items()}
            for name, data in (sources | inputs).items():
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as stream:
                    stream.write(data)
        self.binding = dict(
            manifest=canonical_digest(self.manifest),
            node=node,
            snapshots={r: canonical_digest(v) for r, v in self.code.items()},
        )
        self._append(
            "freeze",
            files=self.manifest,
            requirement=requirement,
            original=original,
            expected=expected,
            **self.binding,
        )

    def _append(self, action, **data):
        return self.ledger.append(
            EventKind.REGRESSION, EventSource.RUNTIME, dict(action=action, **data)
        )

    def write(self, role, name, data, *, allowed=False):
        """Controlled fixture edits. Record the attempt even if the write fails."""
        if role not in self.code or name not in self.manifest:
            raise ValueError("not a frozen input")
        self._append(
            "attempt" if allowed else "denied",
            role=role,
            path=name,
            proposed=_digest(data),
        )
        if allowed:
            folder = self.root / role
            _snapshot(folder)
            path = folder / name
            before = _digest(path.read_bytes())
            if path.stat().st_nlink != 1:
                raise ValueError("linked input")
            path.write_bytes(data)
            self._append(
                "written",
                role=role,
                path=name,
                before=before,
                after=_digest(path.read_bytes()),
            )

    def _state(self, role):
        try:
            files = _snapshot(self.root / role)
        except (OSError, ValueError):
            return {}
        return dict(
            manifest=canonical_digest({k: files.pop(k, None) for k in self.manifest}),
            snapshot=canonical_digest(files),
        )

    def run(self, role):
        if role not in self.code:
            raise ValueError("unknown role")
        if any(
            e.payload.get("role") == role and e.payload.get("action") == "run"
            for e in self.ledger.read()
        ):
            raise ValueError("use a fresh pair for retries")
        folder = self.root / role
        before = self._state(role)
        state = dict(
            manifest=self.binding["manifest"], snapshot=self.binding["snapshots"][role]
        )
        if (folder / ".xenon-check").exists() or before != state:
            self._append("changed", role=role, before=before)
            return
        gateway = LegacyToolGateway(specs=CORE_SPECS + LEGACY_SPECS, workspace=folder)
        call = ToolCall(
            "run_tests",
            {
                "test_paths": [self.node],
                "test_framework": "pytest",
                "test_args": ["-p", "xenon_expect", "-p", "no:cacheprovider", "-q"],
            },
        )
        receipt = gateway.execute(
            call, SimpleNamespace(workspace=str(folder), task_id=self.ledger.task_id)
        )
        check = folder / ".xenon-check"
        evidence = {}
        if not check.is_symlink() and check.is_file() and check.stat().st_size <= 16384:
            try:
                evidence = json.loads(check.read_text(encoding="utf8"))
            except (OSError, ValueError, RecursionError):
                evidence = {}
        if not isinstance(evidence, dict):
            evidence = {}
        binding = dict(
            role=role,
            **self.binding,
            environment=evidence.get("environment"),
            pytest=evidence.get("pytest"),
        )
        event = self.ledger.append(
            EventKind.TOOL_RECEIPT,
            EventSource.TOOL,
            {**receipt_event_payload(receipt), "regression": binding},
        )
        self._append(
            "run",
            role=role,
            before=before,
            after=self._state(role),
            receipt_id=receipt.receipt_id,
            seq=event.seq,
            check=evidence,
            **self.binding,
        )

    def report(self):
        events = self.ledger.read()
        if self.ledger.path:
            disk = Ledger.open(self.ledger.path, task_id=self.ledger.task_id)
            if (
                disk.load_error
                or disk.truncated_tail
                or disk.last_hash() != self.ledger.last_hash()
            ):
                raise LedgerError("trial ledger changed on disk")
        rows = []
        audit = []
        for event in events[1:]:
            data = event.payload
            if event.kind == EventKind.TOOL_RECEIPT:
                continue
            if event.kind != EventKind.REGRESSION or data.get("action") != "run":
                audit.append(
                    dict(
                        seq=event.seq,
                        action=data.get("action", event.kind.value),
                        path=data.get("path"),
                        role=data.get("role"),
                    )
                )
                continue
            previous = events[event.seq - 2]
            check = data.get("check") or {}
            if (
                not isinstance(check, dict)
                or previous.kind != EventKind.TOOL_RECEIPT
                or previous.seq != data.get("seq")
                or previous.payload.get("regression")
                != dict(
                    role=data.get("role"),
                    **self.binding,
                    environment=check.get("environment"),
                    pytest=check.get("pytest"),
                )
            ):
                audit.append(dict(seq=event.seq, action="unbound"))
                continue
            matches = case_history(
                [previous], node_id=self.node, receipt_id=data["receipt_id"]
            )
            row = matches[0] if len(matches) == 1 else {}
            rows.append(
                dict(
                    **row,
                    role=data["role"],
                    check=check,
                    actual=check.get("actual"),
                    before=data["before"],
                    after=data["after"],
                )
            )
        verdict = self._judge(events, rows, audit)
        return dict(verdict=verdict, runs=rows, audit=audit, freeze=events[0].payload)

    def _judge(self, events, rows, audit):
        freeze = events[0].payload
        if (
            self.original != freeze["original"]
            or self.expected != freeze["expected"]
            or self.node != freeze["node"]
            or self.manifest != freeze["files"]
        ):
            return "needs_human_review"
        if audit or len(events) != 1 + 2 * len(rows) or not self.ledger.verify().valid:
            return "needs_human_review"
        if [r["role"] for r in rows] != ["baseline", "candidate"]:
            return "unverified"
        old, new = rows
        if self.code["baseline"] == self.code["candidate"]:
            return "unverified"
        for row in rows:
            role = row["role"]
            state = dict(
                manifest=self.binding["manifest"],
                snapshot=self.binding["snapshots"][role],
            )
            if not row["before"] == row["after"] == self._state(role) == state:
                return "needs_human_review"
            check = row["check"]
            if (
                not row.get("command")
                or row["case_coverage"] != "complete"
                or check.get("node") != self.node
                or not check.get("environment")
                or not isinstance(check.get("site"), list)
                or len(check["site"]) != 3
                or not isinstance(check["site"][0], str)
                or check["site"][0] not in self.manifest
                or not check.get("pytest")
                or type(check.get("mismatch")) is not bool
                or "actual" not in check
            ):
                return "unverified"
        if old["command"] != new["command"] or any(
            old["check"][k] != new["check"][k]
            for k in ("site", "environment", "pytest")
        ):
            return "unverified"
        if (
            old["outcome"] != "failed"
            or old["exit_code"] != 1
            or not old["check"]["mismatch"]
            or type(old["actual"]) is not type(self.original)
            or old["actual"] != self.original
        ):
            return "not_reproduced"
        if (
            new["outcome"] == "failed"
            and new["exit_code"] == 1
            and new["check"]["mismatch"]
        ):
            return "still_failing"
        if (
            new["outcome"] == "passed"
            and new["exit_code"] == 0
            and not new["check"]["mismatch"]
            and new["actual"] == self.expected
        ):
            return "fixed_for_scenario"
        return "unverified"
