"""Acceptance run for a sandbox backend (#430).

The default ``process`` backend is not a security boundary; ``docker`` and
``wsl`` exist so an operator can pick a real one.  This script proves — with
commands and output, not with claims — that a configured backend actually
isolates the way the docs say:

* the workspace is visible inside the backend and writes land on the host;
* the host tree outside the workspace is *not* visible;
* commands run as a non-root user (docker);
* the network is unavailable when ``network=False`` (docker);
* a read → write → test round trip works.

Run it on a machine that has the backend:

    python scripts/sandbox_acceptance.py --backend docker \
        --out docs/evidence/sandbox-backends/docker.md

Exit codes: 0 = every check passed, 1 = a check failed, 2 = the backend cannot
run here (reported, not raised — that is itself the fail-closed behaviour).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from xenon.sandbox.backends import (  # noqa: E402 - after sys.path setup
    SandboxSpec,
    build_runtime,
    describe,
)


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


def _run(runtime: object, command: str, *, workspace: Path) -> subprocess.CompletedProcess:
    """Run one command the way the tool layer would: prefix + shell."""

    prefix = list(getattr(runtime, "command_prefix", ()) or ())
    workdir = Path(workspace)
    if prefix:
        argv = [*prefix, "sh", "-lc", command]
    else:
        argv = ["sh", "-lc", command] if sys.platform != "win32" else ["cmd", "/c", command]
    try:
        return subprocess.run(
            argv,
            cwd=str(workdir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:  # pragma: no cover - env
        return subprocess.CompletedProcess(argv, 127, "", str(exc))


def _seed(workspace: Path) -> None:
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "hello.txt").write_text("hello from the host\n", encoding="utf-8")
    (workspace / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (workspace / "test_calc.py").write_text(
        "from calc import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )


def run_checks(backend: str, *, image: str = "") -> tuple[list[Check], dict, dict]:
    spec = SandboxSpec(backend=backend, image=image) if image else SandboxSpec(backend=backend)
    info = describe(spec)
    if not info.get("available"):
        return [], info, {"error": info.get("unavailable_reason", "unavailable")}

    workspace = Path(tempfile.mkdtemp(prefix=f"xenon-sandbox-{backend}-"))
    outside = workspace.parent / (workspace.name + "-outside")
    outside.mkdir(exist_ok=True)
    (outside / "marker.txt").write_text("must not be visible\n", encoding="utf-8")
    _seed(workspace)

    runtime = build_runtime(workspace, spec)
    prefix = list(getattr(runtime, "command_prefix", ()) or ())
    checks: list[Check] = []

    read = _run(runtime, "cat hello.txt", workspace=workspace)
    checks.append(
        Check("read a host file inside the backend", read.returncode == 0 and "hello from the host" in read.stdout,
              (read.stdout or read.stderr).strip()[:200])
    )

    write = _run(runtime, "printf 'written from inside\\n' > inside.txt", workspace=workspace)
    on_host = (workspace / "inside.txt")
    checks.append(
        Check("a write inside the backend lands on the host",
              write.returncode == 0 and on_host.is_file() and "written from inside" in on_host.read_text(encoding="utf-8", errors="replace"),
              f"host file exists: {on_host.is_file()}")
    )

    if backend == "process":
        # No isolation to prove; the remaining checks are isolation claims.
        return checks, info, {"note": "process backend: isolation checks do not apply"}

    tests = _run(runtime, "python3 -m pytest -q test_calc.py 2>&1 || python -m pytest -q test_calc.py", workspace=workspace)
    checks.append(
        Check("a test run works inside the backend", "1 passed" in tests.stdout,
              (tests.stdout or tests.stderr).strip().splitlines()[-1][:200] if (tests.stdout or tests.stderr).strip() else "")
    )

    escape = _run(runtime, f"cat {outside / 'marker.txt'}", workspace=workspace)
    checks.append(
        Check("the host tree outside the workspace is not visible",
              escape.returncode != 0, (escape.stdout or escape.stderr).strip()[:200])
    )

    if backend == "docker":
        uid = _run(runtime, "id -u", workspace=workspace)
        checks.append(Check("commands do not run as root", uid.stdout.strip() not in {"0", ""},
                            uid.stdout.strip() or uid.stderr.strip()[:200]))

        net = _run(
            runtime,
            "python3 - <<'PY'\nimport socket\nsocket.create_connection(('1.1.1.1', 53), 3)\nprint('connected')\nPY",
            workspace=workspace,
        )
        checks.append(
            Check("the network is unavailable (--network none)",
                  net.returncode != 0 and "connected" not in net.stdout,
                  (net.stdout or net.stderr).strip()[:200])
        )

        mounts = _run(runtime, "cat /proc/mounts | grep -c workspace || true", workspace=workspace)
        checks.append(
            Check("only the workspace is bind-mounted",
                  "workspace" in (mounts.stdout or ""),
                  (mounts.stdout or mounts.stderr).strip()[:200])
        )

    return checks, info, {"prefix": prefix, "workspace": str(workspace)}


def render(backend: str, checks: list[Check], info: dict, extra: dict) -> str:
    lines = [
        f"# Sandbox backend acceptance — {backend}",
        "",
        f"- backend: `{info.get('backend', backend)}`",
        f"- available: `{info.get('available')}`",
        f"- isolation: `{info.get('isolation', '')}`",
        f"- network: `{info.get('network')}`",
        f"- image: `{info.get('image', '')}`",
    ]
    if info.get("unavailable_reason"):
        lines.append(f"- unavailable reason: {info['unavailable_reason']}")
    lines += ["", "```json", json.dumps(extra, ensure_ascii=False, indent=2), "```", ""]
    if checks:
        lines += ["| check | result | detail |", "| --- | --- | --- |"]
        for check in checks:
            # ASCII on purpose: this prints to consoles that are not UTF-8.
            mark = "pass" if check.passed else "FAIL"
            detail = check.detail.replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {check.name} | {mark} | {detail} |")
        lines += ["", f"**verdict**: {'PASS' if all(c.passed for c in checks) else 'FAIL'}", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", default="docker", choices=["process", "docker", "wsl"])
    parser.add_argument("--image", default="", help="container image (docker only)")
    parser.add_argument("--out", default="", help="write the markdown record here")
    args = parser.parse_args(argv)

    checks, info, extra = run_checks(args.backend, image=args.image)
    markdown = render(args.backend, checks, info, extra)
    print(markdown)
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown, encoding="utf-8")
        print(f"\nwrote {target}", file=sys.stderr)

    if not info.get("available"):
        return 2
    return 0 if all(check.passed for check in checks) else 1


if __name__ == "__main__":  # pragma: no cover - CLI
    raise SystemExit(main())
