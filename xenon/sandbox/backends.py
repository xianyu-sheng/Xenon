"""Where a model-issued command runs.

The default ``process`` backend executes on the host with only the in-process
fences (path validation, command policy).  That is **not** a security boundary
and must not be described as one.  The other backends wrap the command in an
external runtime (Docker / WSL); they exist so an operator can choose a real
isolation boundary without Xenon pretending to provide one itself.

The seam is already built: ``ToolRuntime.command_prefix / command_prelude /
backend_workdir`` is consumed by ``ToolNode.bind_command_runtime`` and by the
git/test helpers.  A backend only produces that configuration.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from xenon.engine.tool_runtime import ToolRuntime

DEFAULT_IMAGE = "debian:stable-slim"
DEFAULT_CONTAINER_WORKDIR = "/workspace"


class SandboxUnavailable(RuntimeError):
    """The configured backend cannot run here; execution must fail closed."""

    kind = "sandbox"
    retryable = False


@dataclass(frozen=True, slots=True)
class SandboxSpec:
    backend: str = "process"
    image: str = DEFAULT_IMAGE
    network: bool = False
    workdir: str = DEFAULT_CONTAINER_WORKDIR

    def normalized(self) -> "SandboxSpec":
        return SandboxSpec(
            backend=(self.backend or "process").strip().lower(),
            image=(self.image or DEFAULT_IMAGE).strip(),
            network=bool(self.network),
            workdir=(self.workdir or DEFAULT_CONTAINER_WORKDIR).strip(),
        )


def spec_from_config(config: Any) -> SandboxSpec:
    """Map ``SystemConfig.sandbox`` onto a spec; missing config means process."""

    if config is None:
        return SandboxSpec()
    return SandboxSpec(
        backend=str(getattr(config, "backend", "process") or "process"),
        image=str(getattr(config, "image", DEFAULT_IMAGE) or DEFAULT_IMAGE),
        network=bool(getattr(config, "network", False)),
        workdir=str(
            getattr(config, "workdir", DEFAULT_CONTAINER_WORKDIR)
            or DEFAULT_CONTAINER_WORKDIR
        ),
    ).normalized()


def spec_from_env() -> SandboxSpec:
    """The headless entry has no config object; the env is its only input."""

    return SandboxSpec(
        backend=os.environ.get("XENON_SANDBOX", "process"),
        image=os.environ.get("XENON_SANDBOX_IMAGE", DEFAULT_IMAGE),
        network=os.environ.get("XENON_SANDBOX_NETWORK", "").strip().lower()
        in {"1", "true", "yes", "on"},
        workdir=os.environ.get(
            "XENON_SANDBOX_WORKDIR", DEFAULT_CONTAINER_WORKDIR
        ),
    ).normalized()


def _decode_wsl(output: bytes) -> str:
    """``wsl.exe`` answers in UTF-16 on Windows; accept UTF-8 too."""

    if output[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return output.decode("utf-16", errors="replace")
    if b"\x00" in output[:80]:
        return output.decode("utf-16-le", errors="replace")
    try:
        return output.decode("utf-8")
    except UnicodeDecodeError:
        return output.decode("utf-16-le", errors="replace")


#: A probe result is cached briefly: ``docker info`` costs a round trip, and a
#: task must not pay it per command.  Short enough that starting the daemon or
#: installing a distro is picked up without restarting Xenon.
_PROBE_TTL_SECONDS = 15.0
_probe_cache: dict[str, tuple[float, tuple[bool, str]]] = {}


def _cached_probe(key: str, probe: Any) -> tuple[bool, str]:
    now = time.monotonic()
    cached = _probe_cache.get(key)
    if cached is not None and now - cached[0] < _PROBE_TTL_SECONDS:
        return cached[1]
    result = probe()
    _probe_cache[key] = (now, result)
    return result


def _docker_probe() -> tuple[bool, str]:
    """PATH is not enough: a stopped daemon is a backend that cannot run."""

    executable = shutil.which("docker")
    if executable is None:
        return False, "docker is not on PATH"
    try:
        proc = subprocess.run(
            [executable, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"docker probe failed: {exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        return False, f"docker daemon is not reachable: {detail[:200] or 'info failed'}"
    return True, ""


def _wsl_probe() -> tuple[bool, str]:
    """``wsl.exe`` ships with Windows; a *distro* is the real question."""

    executable = shutil.which("wsl") or shutil.which("wsl.exe")
    if executable is None:
        return False, "wsl is not on PATH"
    try:
        proc = subprocess.run(
            [executable, "--list", "--quiet"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"wsl probe failed: {exc}"
    if proc.returncode != 0:
        detail = _decode_wsl(proc.stderr or b"").strip()
        return False, f"wsl --list failed: {detail[:200] or proc.returncode}"
    names = [
        line.strip().strip("\ufeff")
        for line in _decode_wsl(proc.stdout or b"").replace("\x00", "").splitlines()
        if line.strip().strip("\ufeff")
    ]
    if not names:
        return False, "no WSL distribution is installed (run `wsl --install -d Ubuntu`)"
    return True, ""


def _docker_runtime(workspace: Path, spec: SandboxSpec) -> ToolRuntime:
    ok, reason = _cached_probe("docker", _docker_probe)
    if not ok:
        raise SandboxUnavailable(
            f"sandbox backend 'docker' cannot run here: {reason}"
        )
    prefix = [
        "docker",
        "run",
        "--rm",
        "-i",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "-v",
        f"{workspace}:{spec.workdir}",
        "-w",
        spec.workdir,
    ]
    if not spec.network:
        prefix += ["--network", "none"]
    prefix.append(spec.image)
    return ToolRuntime(
        workspace_root=workspace,
        command_prefix=tuple(prefix),
        backend_workdir=spec.workdir,
    )


def _wsl_runtime(workspace: Path, _spec: SandboxSpec) -> ToolRuntime:
    ok, reason = _cached_probe("wsl", _wsl_probe)
    if not ok:
        raise SandboxUnavailable(
            f"sandbox backend 'wsl' cannot run here: {reason}"
        )
    return ToolRuntime(
        workspace_root=workspace,
        command_prefix=("wsl.exe", "--cd", str(workspace), "-e"),
    )


def build_runtime(
    workspace: str | Path, spec: SandboxSpec | None = None
) -> ToolRuntime:
    """The ToolRuntime for the configured backend (process by default)."""

    root = Path(workspace).resolve()
    chosen = (spec or SandboxSpec()).normalized()
    if chosen.backend == "process":
        return ToolRuntime(workspace_root=root)
    if chosen.backend == "docker":
        return _docker_runtime(root, chosen)
    if chosen.backend == "wsl":
        return _wsl_runtime(root, chosen)
    raise SandboxUnavailable(f"unknown sandbox backend: {chosen.backend!r}")


def describe(spec: SandboxSpec | None = None) -> dict[str, Any]:
    """Honest capability report for the current backend."""

    chosen = (spec or SandboxSpec()).normalized()
    if chosen.backend == "process":
        return {
            "backend": "process",
            "available": True,
            "isolation": "none",
            "note": "in-process fences only; not a security boundary",
            "network": True,
        }
    probe = _docker_probe if chosen.backend == "docker" else _wsl_probe
    ok, reason = _cached_probe(chosen.backend, probe)
    executable = shutil.which("docker" if chosen.backend == "docker" else "wsl")
    return {
        "backend": chosen.backend,
        "available": ok,
        "isolation": "external",
        "image": chosen.image if chosen.backend == "docker" else "",
        "network": chosen.network,
        "executable": executable or "",
        # PATH is not availability: say *why* a configured backend cannot run,
        # so the failure is diagnosable instead of looking like a broken task.
        "unavailable_reason": "" if ok else reason,
    }


__all__ = [
    "DEFAULT_CONTAINER_WORKDIR",
    "DEFAULT_IMAGE",
    "SandboxSpec",
    "SandboxUnavailable",
    "build_runtime",
    "describe",
    "spec_from_config",
    "spec_from_env",
]
