"""The same ownership protocol is used by checkpoints and memory."""

import json

import pytest

from xenon.utils import locking
from xenon.utils.locking import InterProcessFileLock, MemoryLockTimeoutError


@pytest.mark.parametrize(
    "stale", ["{", json.dumps(dict(created_at=0, pid=-1, token="old"))]
)
def test_stale_lock_recovery_preserves_new_owner(tmp_path, stale):
    path = tmp_path / "session.lock"
    path.write_text(stale)
    lock = InterProcessFileLock(path, stale_after=0, poll_interval=0)
    with lock:
        path.write_text('{"token":"another"}')
    lock.release()
    assert path.exists()


@pytest.mark.parametrize("error", [None, PermissionError, ProcessLookupError, OSError])
def test_stale_lock_checks_owner(tmp_path, monkeypatch, error):
    def probe(pid, sig):
        assert (pid, sig) == (12, 0)
        if error:
            raise error

    monkeypatch.setattr(locking.os, "kill", probe)
    path = tmp_path / "session.lock"
    path.write_text(json.dumps(dict(created_at=0, pid=12, token="old")))
    lock = InterProcessFileLock(path, stale_after=0, poll_interval=0, timeout=0.1)
    if error in (None, PermissionError):
        with pytest.raises(MemoryLockTimeoutError):
            lock.acquire()
        assert path.exists()
    else:
        with lock:
            path.write_text("{")
        assert path.exists()


def test_transient_unlink_error(tmp_path, monkeypatch):
    path = tmp_path / "session.lock"
    original = type(path).unlink
    attempts = []

    def unlink(self, **kwargs):
        attempts.append(self)
        if len(attempts) == 1:
            raise PermissionError
        original(self, **kwargs)

    monkeypatch.setattr(type(path), "unlink", unlink)
    with InterProcessFileLock(path):
        pass
    assert attempts == [path, path] and not path.exists()
