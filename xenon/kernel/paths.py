"""Lexical file identity for evidence. Never consult the replay host's filesystem."""

from pathlib import PurePosixPath, PureWindowsPath


def path_key(value: str, workspace: str = "") -> str:
    """Keep Git spelling, including case and leading dots. Anchor only to a known root."""
    if not value:
        return ""
    windows = PureWindowsPath(workspace or value)
    flavor = PureWindowsPath if windows.drive else PurePosixPath
    return (flavor(workspace) / value).as_posix()
