"""Lexical file identity for evidence. Never consult the replay host's filesystem."""

import shlex
from pathlib import PurePosixPath, PureWindowsPath


def path_key(value: str, workspace: str = "") -> str:
    """Keep Git spelling, including case and leading dots. Anchor only to a known root."""
    if not value:
        return ""
    windows = PureWindowsPath(workspace or value)
    flavor = PureWindowsPath if windows.drive else PurePosixPath
    return (flavor(workspace) / value).as_posix()


def python_test_selectors(command: str) -> tuple[str, ...]:
    """Recover explicit Python files/nodes, including legacy first-file receipts."""
    try:
        tokens = shlex.split(command.replace("\\", "/"))
    except ValueError:
        return ()
    return tuple(
        token for token in tokens
        if not token.startswith("-") and token.partition("::")[0].endswith(".py")
    )
