"""Backward-compatible imports for the shared file lock."""

from xenon.utils.locking import InterProcessFileLock, MemoryLockTimeoutError

__all__ = ["InterProcessFileLock", "MemoryLockTimeoutError"]
