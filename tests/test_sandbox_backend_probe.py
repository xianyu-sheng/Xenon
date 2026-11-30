"""A configured backend that cannot run must fail closed, with a reason (#430).

The old check asked one question — "is the executable on PATH?" — which is the
wrong question twice over: a stopped Docker daemon has an executable, and
``wsl.exe`` ships with Windows whether or not a distro exists.  Both made the
backend look available and then fail somewhere deep in a task instead of at the
boundary, where the operator can act on it.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from xenon.sandbox import backends
from xenon.sandbox.backends import (
    SandboxSpec,
    SandboxUnavailable,
    build_runtime,
    describe,
)


@pytest.fixture(autouse=True)
def _clear_probe_cache():
    backends._probe_cache.clear()
    yield
    backends._probe_cache.clear()


def _run_stub(returncode: int = 0, stdout: bytes = b"", stderr: bytes = b""):
    def fake(cmd, **kwargs):  # noqa: ANN001 - test double
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    return fake


def test_docker_missing_from_path_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(backends.shutil, "which", lambda name: None)

    ok, reason = backends._docker_probe()

    assert ok is False
    assert "not on PATH" in reason


def test_a_stopped_docker_daemon_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(backends.shutil, "which", lambda name: "C:/docker.exe")
    monkeypatch.setattr(
        backends.subprocess, "run", _run_stub(1, stderr=b"cannot connect to the daemon")
    )

    ok, reason = backends._docker_probe()

    assert ok is False
    assert "daemon is not reachable" in reason
    assert "cannot connect" in reason


def test_a_reachable_docker_daemon_is_available(monkeypatch) -> None:
    monkeypatch.setattr(backends.shutil, "which", lambda name: "C:/docker.exe")
    monkeypatch.setattr(backends.subprocess, "run", _run_stub(0, stdout=b"27.1.0\n"))

    assert backends._docker_probe() == (True, "")


def test_wsl_without_a_distro_is_unavailable(monkeypatch) -> None:
    """``wsl.exe`` is always on Windows; an empty distro list is the real answer."""

    monkeypatch.setattr(backends.shutil, "which", lambda name: "C:/wsl.exe")
    # No distro: the list is empty (wsl prints its banner on stderr).
    monkeypatch.setattr(backends.subprocess, "run", _run_stub(0, stdout=b"\xff\xfe"))

    ok, reason = backends._wsl_probe()

    assert ok is False
    assert "no WSL distribution" in reason


def test_wsl_with_a_distro_is_available(monkeypatch) -> None:
    monkeypatch.setattr(backends.shutil, "which", lambda name: "C:/wsl.exe")
    monkeypatch.setattr(
        backends.subprocess,
        "run",
        # UTF-16 with BOM, as wsl.exe writes it.
        _run_stub(0, stdout=b"\xff\xfe" + "Ubuntu\r\n".encode("utf-16-le")),
    )

    assert backends._wsl_probe() == (True, "")


def test_wsl_probe_timeout_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(backends.shutil, "which", lambda name: "C:/wsl.exe")

    def boom(cmd, **kwargs):  # noqa: ANN001 - test double
        raise subprocess.TimeoutExpired(cmd, 10)

    monkeypatch.setattr(backends.subprocess, "run", boom)

    ok, reason = backends._wsl_probe()
    assert ok is False
    assert "probe failed" in reason


def test_describe_names_why_a_backend_cannot_run(monkeypatch) -> None:
    monkeypatch.setattr(backends.shutil, "which", lambda name: "C:/wsl.exe")
    monkeypatch.setattr(backends.subprocess, "run", _run_stub(0, stdout=b""))

    info = describe(SandboxSpec(backend="wsl"))

    assert info["available"] is False
    assert "no WSL distribution" in info["unavailable_reason"]
    assert info["isolation"] == "external"


def test_build_runtime_fails_closed_with_the_sandbox_envelope(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(backends.shutil, "which", lambda name: None)

    for backend in ("docker", "wsl"):
        with pytest.raises(SandboxUnavailable) as excinfo:
            build_runtime(tmp_path, SandboxSpec(backend=backend))
        assert excinfo.value.kind == "sandbox"
        assert backend in str(excinfo.value)


def test_the_process_backend_is_still_described_as_no_isolation() -> None:
    info = describe(SandboxSpec(backend="process"))

    assert info["available"] is True
    assert info["isolation"] == "none"
    assert "not a security boundary" in info["note"]


def test_wsl_output_decoding_handles_every_shape() -> None:
    # UTF-16 without a BOM: detectable by the NUL bytes ASCII text produces.
    assert backends._decode_wsl("Ubuntu".encode("utf-16-le")) == "Ubuntu"
    # Invalid UTF-8 falls back to UTF-16LE rather than raising.
    assert backends._decode_wsl("分发".encode("utf-16-le")) == "分发"
    # Plain UTF-8 (a test double, or a future wsl build) still decodes.
    assert backends._decode_wsl(b"Ubuntu\n") == "Ubuntu\n"


def test_probe_results_are_cached_briefly(monkeypatch) -> None:
    calls: list[int] = []

    def probe() -> tuple[bool, str]:
        calls.append(1)
        return True, ""

    assert backends._cached_probe("k", probe) == (True, "")
    assert backends._cached_probe("k", probe) == (True, "")
    assert len(calls) == 1, "a task must not pay `docker info` per command"


def test_a_docker_probe_that_cannot_spawn_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(backends.shutil, "which", lambda name: "C:/docker.exe")

    def boom(cmd, **kwargs):  # noqa: ANN001 - test double
        raise OSError("no such file")

    monkeypatch.setattr(backends.subprocess, "run", boom)

    ok, reason = backends._docker_probe()
    assert ok is False
    assert "probe failed" in reason


def test_wsl_list_failure_is_unavailable_with_its_message(monkeypatch) -> None:
    monkeypatch.setattr(backends.shutil, "which", lambda name: "C:/wsl.exe")
    monkeypatch.setattr(
        backends.subprocess,
        "run",
        _run_stub(1, stderr=b"\xff\xfe" + "WSL_E_DISTRO_NOT_FOUND".encode("utf-16-le")),
    )

    ok, reason = backends._wsl_probe()
    assert ok is False
    assert "wsl --list failed" in reason
    assert "WSL_E_DISTRO_NOT_FOUND" in reason
