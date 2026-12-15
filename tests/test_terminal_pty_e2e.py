"""Real pseudo-terminal coverage for Xenon's interactive control paths."""

from __future__ import annotations

import os
import re
import select
import struct
from pathlib import Path

import pytest

# Windows 无 POSIX pty/fcntl：跳过整个模块（CI/本机测试收集不再中断）。
pty = pytest.importorskip("pty")
fcntl = pytest.importorskip("fcntl")
import subprocess  # noqa: E402
import sys  # noqa: E402
import termios  # noqa: E402
import time  # noqa: E402

pytestmark = pytest.mark.e2e
_REPO_ROOT = Path(__file__).resolve().parents[1]


def _plain_terminal_text(value: str) -> str:
    value = re.sub(r"\x1b\][^\x07]*(?:\x07|\x1b\\)", "", value)
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)


class _PtyProcess:
    def __init__(self, script: str, home: Path) -> None:
        master, slave = pty.openpty()
        fcntl.ioctl(
            slave,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", 42, 120, 0, 0),
        )
        env = os.environ.copy()
        env.pop("XENON_ASSUME_YES", None)
        env.update(
            {
                "HOME": str(home),
                "TERM": "xterm-256color",
                "COLUMNS": "120",
                "LINES": "42",
                "PYTHONUNBUFFERED": "1",
            }
        )
        self.master = master
        self.output = bytearray()
        self.process = subprocess.Popen(
            [sys.executable, "-c", script],
            cwd=_REPO_ROOT,
            env=env,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            close_fds=True,
        )
        os.close(slave)
        os.set_blocking(master, False)

    def send(self, data: bytes) -> None:
        # A nonblocking PTY may accept only a prefix, even inside a UTF-8
        # sequence. Retry the exact remaining bytes, including the paste end.
        remaining = memoryview(data)
        deadline = time.monotonic() + 5
        while remaining:
            timeout = deadline - time.monotonic()
            if timeout <= 0 or not select.select([], [self.master], [], timeout)[1]:
                raise AssertionError(f"PTY write timed out with {len(remaining)} bytes left")
            try:
                written = os.write(self.master, remaining)
            except BlockingIOError:
                continue
            if not written:
                raise AssertionError("PTY write made no progress")
            remaining = remaining[written:]

    def wait_for(self, needle: str, timeout: float = 5.0, *, after: bytes = b"") -> str:
        start = self.output.index(after) + len(after)
        target = needle.encode()
        deadline = time.monotonic() + timeout
        while self.output.find(target, start) < 0 and time.monotonic() < deadline:
            readable, _, _ = select.select([self.master], [], [], 0.05)
            if readable:
                try:
                    chunk = os.read(self.master, 65536)
                except OSError:
                    chunk = b""
                self.output.extend(chunk)
            elif self.process.poll() is not None:
                break
        rendered = self.output.decode("utf-8", errors="replace")
        assert self.output.find(target, start) >= 0, (
            f"PTY output did not contain {needle!r}; "
            f"exit={self.process.poll()}, tail={rendered[-1200:]!r}"
        )
        return rendered

    def finish(self, timeout: float = 5.0) -> str:
        deadline = time.monotonic() + timeout
        while self.process.poll() is None and time.monotonic() < deadline:
            self._drain(0.05)
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=2)
            raise AssertionError("PTY child did not exit before timeout")
        self._drain(0)
        rendered = self.output.decode("utf-8", errors="replace")
        assert self.process.returncode == 0, rendered[-2000:]
        return rendered

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=1)
        try:
            os.close(self.master)
        except OSError:
            pass

    def _drain(self, timeout: float) -> None:
        readable, _, _ = select.select([self.master], [], [], timeout)
        if not readable:
            return
        while True:
            try:
                chunk = os.read(self.master, 65536)
            except (BlockingIOError, OSError):
                break
            if not chunk:
                break
            self.output.extend(chunk)


@pytest.fixture
def pty_child(tmp_path):
    children: list[_PtyProcess] = []

    def start(script: str) -> _PtyProcess:
        child = _PtyProcess(script, tmp_path)
        children.append(child)
        return child

    yield start
    for child in children:
        child.close()


@pytest.mark.parametrize(
    ("answer", "expected"),
    [(b"a\n", "RESULT=(True, '')"), (b"q\n", "RESULT=(False, '用户取消任务')")],
)
def test_permission_prompt_shows_keys_and_accepts_real_tty_input(
    pty_child,
    answer,
    expected,
):
    child = pty_child(
        "from xenon.repl.repl import REPL\n"
        "repl = REPL(streaming=False)\n"
        "result = repl._confirm_tool(\n"
        "    'command', {'action': 'find /tmp -type f'}, 'CRITICAL'\n"
        ")\n"
        "print(f'RESULT={result!r}', flush=True)\n"
    )

    prompt = _plain_terminal_text(child.wait_for("选择"))
    assert "命令: find /tmp -type f" in prompt
    assert "模型请求执行 command" in prompt
    assert "[y/t/a/n/q]" in prompt
    child.send(answer)
    output = child.finish()

    assert expected in output
    assert "Traceback" not in output


def test_ctrl_o_long_output_redraws_prompt_and_ctrl_c_remains_responsive(
    pty_child,
):
    child = pty_child(
        "from xenon.repl.repl import REPL\n"
        "repl = REPL(streaming=False)\n"
        "repl._last_mode_line = 'PTY-MODE-SENTINEL'\n"
        "repl._captured_log = '\\n'.join(\n"
        "    f'PTY-LOG-{i:03d} ' + '星' * 100 for i in range(120)\n"
        ")\n"
        "try:\n"
        "    first = repl._read_input()\n"
        "    print(f'FIRST={first}', flush=True)\n"
        "    print('SECOND-PROMPT-READY', flush=True)\n"
        "    repl._read_input()\n"
        "except KeyboardInterrupt:\n"
        "    print('CTRL-C-INTERRUPTED', flush=True)\n"
    )

    child.wait_for("You")
    child.send(b"\x0f")  # Send only after the PTY has switched to raw mode.
    expanded = child.wait_for("思考过程已展开", timeout=8)
    assert "PTY-MODE-SENTINEL" in expanded
    assert "思考过程已展开" in expanded

    child.send(b"done\n")
    child.wait_for("FIRST=done")
    child.wait_for("SECOND-PROMPT-READY")
    child.wait_for("You", after=b"SECOND-PROMPT-READY")
    child.send(b"\x03")  # Ctrl+C on the next real prompt.
    output = child.finish()

    assert "CTRL-C-INTERRUPTED" in output
    assert "Traceback" not in output


def test_ctrl_o_opens_the_execution_details(pty_child):
    """Ctrl+O toggles the last execution trace in the built-in editor."""
    child = pty_child(
        "import os\n"
        "from xenon.repl.repl import REPL\n"
        "repl = REPL(streaming=False)\n"
        "repl._last_mode_line = 'RAW-MODE-SENTINEL'\n"
        "repl._captured_log = 'RAW-DETAIL-SENTINEL'\n"
        "print('RAW-READY', flush=True)\n"
        "value = repl._read_input()\n"
        "print(f'RAW-RESULT={value}', flush=True)\n"
    )

    child.wait_for("RAW-READY")
    child.wait_for("You")
    child.send(b"\x0f")
    expanded = child.wait_for("思考过程已展开", timeout=8)
    assert "RAW-MODE-SENTINEL" in expanded
    assert "RAW-DETAIL-SENTINEL" in expanded
    child.send(b"done\r")
    output = child.finish()
    assert "RAW-RESULT=done" in output
    assert "Traceback" not in output


@pytest.mark.parametrize(
    "newline_key",
    [b"\x1b[13;2u", b"\x1b[27;2;13~", b"\x1b\r"],
    ids=["kitty-shift-enter", "xterm-shift-enter", "alt-enter"],
)
def test_unix_modified_enter_inserts_newline_and_enter_submits(
    pty_child,
    newline_key,
):
    child = pty_child(
        "from xenon.repl.repl import REPL\n"
        "value = REPL(streaming=False)._read_input()\n"
        "print(f'RESULT={value!r}', flush=True)\n"
    )

    child.wait_for("You")
    child.send(b"first" + newline_key + b"second\r")
    output = child.finish()

    assert "RESULT='first\\nsecond'" in output
    assert "Traceback" not in output


def test_pty_retries_partial_utf8_writes(pty_child, monkeypatch):
    child = pty_child(
        "print('ready', flush=True)\n"
        "print('RESULT=' + input(), flush=True)\n"
    )
    child.wait_for("ready")
    write = os.write
    blocked = False

    def limited_write(fd, data):
        nonlocal blocked
        if fd != child.master:
            return write(fd, data)
        if not blocked:
            blocked = True
            raise BlockingIOError
        return write(fd, data[:2])

    with monkeypatch.context() as patch:
        patch.setattr(os, "write", limited_write)
        child.send("中文tail\n".encode())
    assert "RESULT=中文tail" in child.finish()


def test_unix_long_paste_is_folded_but_returns_full_text(pty_child):
    child = pty_child(
        "import hashlib\n"
        "from xenon.repl.repl import REPL\n"
        "value = REPL(streaming=False)._read_input()\n"
        "digest = hashlib.sha256(value.encode()).hexdigest()\n"
        "print(f'RESULT={len(value)}:{value.count(chr(10))}:{digest}', flush=True)\n"
    )
    payload = ("BEGIN\r\n" + "x" * 1200 + "\rEND").encode()
    expected = "BEGIN\n" + "x" * 1200 + "\nEND"
    expected_digest = __import__("hashlib").sha256(expected.encode()).hexdigest()

    child.wait_for("You")
    child.send(b"\x1b[200~" + payload + b"\x1b[201~")
    visible = child.wait_for("[Pasted #1 +1,210 chars]")
    assert "BEGIN" not in _plain_terminal_text(visible)
    child.send(b"\r")
    output = child.finish()

    assert f"RESULT=1210:2:{expected_digest}" in output
    assert "Traceback" not in output


def test_unix_multibyte_long_paste_and_xterm_shift_enter(pty_child):
    child = pty_child(
        "import hashlib, os\n"
        "from xenon.repl.repl import REPL\n"
        "value = REPL(streaming=False)._read_input()\n"
        "digest = hashlib.sha256(value.encode()).hexdigest()\n"
        "print(f'RESULT={value.count(chr(10))}:{len(value)}:{digest}', flush=True)\n"
    )
    # Multibyte input exercises the fd-level incremental decoder as well as
    # the paste compactor.
    pasted = "中" * 1100
    expected = f"first\n{pasted}tail\nlast"
    expected_digest = __import__("hashlib").sha256(expected.encode()).hexdigest()

    child.wait_for("You")
    child.send(b"first\x1b[13;2u")
    child.send(b"\x1b[200~" + pasted.encode() + b"\x1b[201~")
    child.wait_for("[Pasted #1 +1,100 chars]")
    child.send(b"tail\x1b[27;2;13~last\r")
    output = child.finish()

    assert f"RESULT=2:{len(expected)}:{expected_digest}" in output
    assert "Traceback" not in output
