"""Standalone pytest plugin loaded by the selected project interpreter.

Keep this module independent of Xenon and of third-party packages. Only
node IDs and outcomes cross the boundary, never captured output or locals.
"""
import json
import os
from pathlib import Path

_cases = {}
_partial = False
_destination = os.environ.get("XENON_CASE_REPORT", "")
if _destination:
    # A nested pytest process must not overwrite its parent's report.
    os.environ.pop("XENON_CASE_REPORT")
    os.environ["PYTEST_PLUGINS"] = ",".join(
        p for p in os.environ.get("PYTEST_PLUGINS", "").split(",") if p != __name__
    )


def _record(node, outcome):
    global _partial
    if len(node.encode("utf-8", "replace")) > 768 or (node not in _cases and len(_cases) >= 4096):
        _partial = True
        return
    _cases[node] = outcome


def pytest_collection_finish(session):
    global _partial
    for item in session.items:
        if item.nodeid in _cases:
            _partial = True
        _record(item.nodeid, "not_run")


def pytest_runtest_logreport(report):
    if report.when == "teardown" and not report.failed:
        return
    if report.failed:
        _record(report.nodeid, "failed" if report.when == "call" else "error")
    elif report.skipped:
        _record(report.nodeid, "xfailed" if hasattr(report, "wasxfail") else "skipped")
    elif report.when == "call" and report.passed:
        _record(report.nodeid, "xpassed" if hasattr(report, "wasxfail") else "passed")


def pytest_sessionfinish(session, exitstatus):
    if not _destination or hasattr(session.config, "workerinput"):
        return
    payload = {
        "cases": list(_cases.items()),
        "partial": _partial or exitstatus in (2, 3, 4) or session.testscollected != len(_cases),
    }
    try:
        Path(_destination).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except (OSError, UnicodeError):
        pass  # Missing evidence must not change the test exit status.
