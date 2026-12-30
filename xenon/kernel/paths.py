"""Lexical file identity for evidence. Never consult the replay host's filesystem."""

import shlex
from pathlib import PurePosixPath, PureWindowsPath

PYTEST_OPTIONS_WITH_VALUE = frozenset({
    "-c", "-k", "-m", "-o", "-p", "-r", "-W", "-n", "--override-ini",
    "--rootdir", "--confcutdir", "--basetemp", "--ignore", "--ignore-glob",
    "--deselect", "--junitxml", "--junit-xml", "--log-file", "--maxfail",
    "--tb", "--color", "--capture", "--durations", "--import-mode",
})


def path_key(value: str, workspace: str = "") -> str:
    """Keep Git spelling, including case and leading dots. Anchor only to a known root."""
    if not value:
        return ""
    windows = PureWindowsPath(workspace or value)
    flavor = PureWindowsPath if windows.drive else PurePosixPath
    return (flavor(workspace) / value).as_posix()


def python_test_selectors(command: str, fallback: str = "") -> tuple[str, ...] | None:
    """Return positional targets. None means pytest options make the scope uncertain."""
    try:
        tokens = shlex.split(command.replace("\\", "/"))
    except ValueError:
        return None
    if tokens[1:3] == ["-m", "pytest"]:
        args = iter(tokens[3:])
    elif tokens and tokens[0].rsplit("/", 1)[-1].lower() in {"pytest", "pytest.exe", "py.test"}:
        args = iter(tokens[1:])
    else:
        # Preserve structured targets for other runners.
        if fallback and fallback != command:
            return (fallback,)
        return tuple(
            token for token in tokens
            if not token.startswith("-") and token.partition("::")[0].endswith(".py")
        )

    paths = []
    for token in args:
        if token == "--":
            paths.extend(args)
            break
        if not token.startswith("-"):
            paths.append(token)
        elif token in PYTEST_OPTIONS_WITH_VALUE:
            if next(args, None) is None:
                return None
        elif "=" not in token and token not in {
            "-q", "-qq", "-v", "-vv", "-x", "-s", "--quiet", "--verbose",
            "--disable-warnings", "--no-header", "--no-summary", "--lf",
            "--last-failed", "--stepwise", "--sw", "--strict-markers", "--strict-config",
        } and not token.startswith(("-k", "-m", "-r")):
            # An unknown option may consume the next token. Never promote
            # its value to a test file just because it ends in .py.
            return None
    return tuple(paths)
