"""Reach a remote backup: what is sent to it over ssh, and how.

irsync runs one fixed command on the remote, :data:`REMOTE_COMMAND`. It is
the only text a remote shell ever parses. Everything else travels on that
command's standard input, each part exactly as long as the number before it
says:

1. the preamble, a few lines that any Python from 3.4 can run (the first
   with ``-I``, which the remote command passes), which opens the reply with
   the format and Python versions and stops there on a Python too old for
   the helper;
2. the helper, the source of :mod:`irsync.dest_helper` as it is packaged;
3. one request, which the helper reads to its end.

So code and data never mix, nothing is written on the remote, and the
helper is always this irsync's own (2026-11-28 design, section 3).

What comes back is checked against a fixed grammar (section 4). A reply has
no file name and no free text in it, so whatever a remote sends, it cannot
name a local path, run anything here, or write to the terminal.
"""

from __future__ import annotations

import contextlib
import functools
import os
import re
import signal
import subprocess  # noqa: S404 — starting ssh is the point of this module
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import IO

from irsync import dest_helper
from irsync.display import display_name
from irsync.ssh import ssh_program

LOADER = "import sys;exec(sys.stdin.buffer.read(int(sys.stdin.buffer.readline())))"
"""The Python the remote command runs: read a length, then run that much of stdin."""

REMOTE_COMMAND = f"python3 -I -c '{LOADER}'"
"""The command irsync runs on the remote. A constant: nothing is ever
interpolated into it. ``-I`` is isolated mode, which keeps the directory the
command starts in, the user's site directory and every ``PYTHON*`` variable
out of the interpreter, so a file planted in the login directory is not
imported in place of the standard library."""


def preamble(min_python: tuple[int, int] = dest_helper.MIN_PYTHON) -> bytes:
    """Return the first program sent to the remote.

    It must run on any Python the remote command can start, 3.4 or later
    since the command passes ``-I``, so it uses nothing newer than 3.4. It
    writes the reply's first line, exits with status 3 on a Python older
    than ``min_python``, and otherwise reads the helper and runs it.

    Args:
        min_python: The oldest ``(major, minor)`` that may run the helper.
            Only tests pass anything but the default.
    """
    return (
        "import sys\n"
        "o=sys.stdout.buffer\n"
        f"o.write(('irsync-helper {dest_helper.FORMAT} %d.%d\\n'"
        "%sys.version_info[:2]).encode('ascii'))\n"
        f"if sys.version_info<{min_python!r}:sys.exit(3)\n"
        "i=sys.stdin.buffer\n"
        "exec(compile(i.read(int(i.readline())),'irsync-dest-helper','exec'))\n"
    ).encode("ascii")


@functools.cache
def helper_source() -> bytes:
    """Return the helper's source, read from the installed package."""
    return resources.files("irsync").joinpath("dest_helper.py").read_bytes()


def _framed(part: bytes) -> bytes:
    """Put a part's length in front of it, as the loader and the preamble read it."""
    return b"%d\n" % len(part) + part


def program() -> bytes:
    """Return what precedes every request on the remote command's standard input."""
    return _framed(preamble()) + _framed(helper_source())


def encode_request(
    op: str, root: bytes, strings: Sequence[bytes] = (), counts: Sequence[int] = ()
) -> bytes:
    """Encode one request as :func:`irsync.dest_helper.serve` reads it.

    Args:
        op: ``"hello"``, ``"look"`` or ``"replay"``.
        root: The backup root, as typed after ``host:``.
        strings: The paths of the request, none containing a NUL.
        counts: The numbers of the header: none for ``hello``, the number
            of paths for ``look``, the numbers of check paths and of steps
            for ``replay``.

    Returns:
        The request's bytes.
    """
    head = " ".join(["irsync-request", str(dest_helper.FORMAT), op, *map(str, counts)])
    body = b"".join(string + b"\0" for string in (root, *strings))
    return head.encode("ascii") + b"\n" + body + b"end\n"


def helper_command(
    userhost: str, ssh_port: int | None = None, ssh_key: str | Path | None = None
) -> list[str]:
    """Return the argument list that runs the helper on ``userhost``.

    It starts from :func:`~irsync.ssh.ssh_program`, the list rsync's ``-e``
    is built from. Added for this connection only: no terminal (``-T``), no
    X11 (``-x``), agent (``-a``) or port forwarding. ``--`` ends the
    options; :func:`~irsync.paths.check_remote` has refused a ``userhost``
    that begins with ``-`` long before.

    Args:
        userhost: ``[user@]host``.
        ssh_port: The port the user chose, or None.
        ssh_key: The identity file the user chose, or None.

    Returns:
        The command, for ``subprocess`` without a shell.
    """
    return [
        *ssh_program(ssh_port, ssh_key),
        "-T",
        "-x",
        "-a",
        "-o",
        "ClearAllForwardings=yes",
        "--",
        userhost,
        REMOTE_COMMAND,
    ]


class RemoteFailure(Exception):
    """A remote backup could not be asked or renamed on.

    Attributes:
        host: The machine, as the user named it.
        reason: What happened, safe to print: anything the remote wrote has
            been through :func:`~irsync.display.display_name`.
    """

    def __init__(self, host: str, reason: str) -> None:
        """Keep the host and the reason."""
        super().__init__(f"{host}: {reason}")
        self.host = host
        self.reason = reason


class HelperUnavailable(RemoteFailure):
    """The helper cannot run on the remote: no usable ``python3``, or no shell."""


class Unreachable(RemoteFailure):
    """ssh could not connect, or lost the connection."""


class NotUnderstood(RemoteFailure):
    """What came back is not a reply the helper sends."""


@dataclass(frozen=True)
class Reply:
    """A reply that matched the grammar.

    Attributes:
        items: The item lines, in the order of the request.
        final: The word of the final line: ``b"ok"``, ``b"failed"``,
            ``b"xdev"``, ``b"root"`` or ``b"bad-request"``.
        number: The final line's number, or 0 when it has none.
    """

    items: tuple[bytes, ...]
    final: bytes
    number: int


LOOK_ITEM = re.compile(rb"-|[dflo] \d{1,20} -?\d{1,28}")
"""A look's item line: nothing there, or type, size and mtime in nanoseconds.

The size is a 64-bit count, at most 20 digits; the mtime a 64-bit count of
seconds in nanoseconds, at most 28, as ``lstat`` gives a local destination."""

STEP_ITEM = re.compile(rb"moved|missing|exists|symlink")
"""A replay's item line: how one step ended."""

NO_ITEM = re.compile(rb"(?!)")
"""Matches nothing: a ``hello`` has no item lines."""

_FIRST_LINE = re.compile(rb"irsync-helper (\d{1,3}) (\d{1,3})\.(\d{1,3})")
_FINAL_LINE = re.compile(rb"(ok|bad-request)|(failed|xdev|root) (\d{1,9})")

_MAX_LINE = 64
"""No line of a reply is longer; the longest is a look's item, 52 bytes."""

_STDERR_KEPT = 4096
_SHOWN = 200
"""How much of what the remote wrote is ever shown, after escaping."""

_EXIT_WAIT = 10.0
"""Seconds given to ssh to exit by itself once its output has ended."""

_KILL_WAIT = 5.0
"""Seconds given to ssh to end after SIGTERM, before SIGKILL."""


class _Garbled(Exception):
    """A line broke the grammar. ``args[0]`` is the line, or its first bytes."""


class _Ended(Exception):
    """The output ended before the final line."""


def _read_line(stream: IO[bytes]) -> bytes:
    """Read one line of a reply, without its newline.

    Raises:
        _Ended: If the output has ended, or ends in the middle of a line.
        _Garbled: If the line is longer than any line of a reply.
    """
    raw = stream.readline(_MAX_LINE + 1)
    if raw.endswith(b"\n"):
        return raw[:-1]
    if len(raw) > _MAX_LINE:
        raise _Garbled(raw)
    raise _Ended


def read_reply(stream: IO[bytes], item: re.Pattern[bytes], max_items: int) -> Reply:
    """Read a reply's item lines and its final line, checking each.

    Reads no further than the first line that breaks the grammar, so a
    remote cannot make irsync hold more than it asked for.

    Args:
        stream: The helper's output, after its first line.
        item: What an item line of this request must match in full.
        max_items: How many items were asked for.

    Returns:
        The reply.

    Raises:
        _Garbled: If a line is neither an item nor a final line, or there
            are more items than were asked for.
        _Ended: If the output ends before a final line.
    """
    items: list[bytes] = []
    while True:
        line = _read_line(stream)
        final = _FINAL_LINE.fullmatch(line)
        if final is not None:
            word = final.group(1) or final.group(2)
            return Reply(tuple(items), word, int(final.group(3) or 0))
        if len(items) >= max_items or item.fullmatch(line) is None:
            raise _Garbled(line)
        items.append(line)


def _shown(raw: bytes) -> str:
    """Make bytes a remote wrote safe to print: decoded, cut short, escaped."""
    return display_name(os.fsdecode(raw[:_SHOWN]))


def _last_line(raw: bytes) -> str:
    """Return the last non-empty line of what a remote wrote, safe to print."""
    lines = [line for line in raw.splitlines() if line.strip()]
    return _shown(lines[-1].strip()) if lines else ""


def _feed(stream: IO[bytes], data: bytes) -> None:
    """Write ``data`` and close; a remote that has stopped reading is not an error."""
    with contextlib.suppress(OSError, ValueError):
        stream.write(data)
    with contextlib.suppress(OSError, ValueError):
        stream.close()


def _keep_tail(stream: IO[bytes], kept: bytearray) -> None:
    """Read ``stream`` to its end, keeping only its last bytes in ``kept``."""
    with contextlib.suppress(OSError, ValueError):
        while chunk := stream.read(65536):
            kept += chunk
            del kept[:-_STDERR_KEPT]


def _stop(proc: subprocess.Popen[bytes]) -> None:
    """End ssh and whatever it started, if it is still running (as AD-16 does for rsync)."""
    if proc.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError, OSError):
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    try:
        proc.wait(timeout=_KILL_WAIT)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError, OSError):
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=2)


def _sigterm_to_keyboardinterrupt(_signum: int, _frame: object) -> None:
    """Turn SIGTERM into an interrupt, so that clean-up code runs.

    Raises:
        KeyboardInterrupt: Always.
    """
    raise KeyboardInterrupt("remote helper interrupted by SIGTERM")


def _sigterm_interrupts[**P, R](func: Callable[P, R]) -> Callable[P, R]:
    """Make SIGTERM raise KeyboardInterrupt while ``func`` runs.

    Python's default SIGTERM action ends the process without running any
    ``finally``, so ssh, in a session of its own, would be left behind.
    The same few lines as in :func:`irsync.rsync_runner.run_real_sync`
    (AD-16): the handler is installed only on the main thread, the only
    one ``signal.signal`` works on, and the previous one is put back
    however ``func`` is left.

    Args:
        func: The function to run with the handler installed.

    Returns:
        ``func``, wrapped.
    """

    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        installed = False
        previous = None
        if threading.current_thread() is threading.main_thread():
            try:
                previous = signal.signal(signal.SIGTERM, _sigterm_to_keyboardinterrupt)
                installed = True
            except (ValueError, OSError):
                installed = False
        try:
            return func(*args, **kwargs)
        finally:
            if installed:
                with contextlib.suppress(Exception):
                    signal.signal(signal.SIGTERM, previous)

    return wrapper


@_sigterm_interrupts
def call(
    command: Sequence[str],
    request: bytes,
    *,
    host: str,
    item: re.Pattern[bytes] = NO_ITEM,
    max_items: int = 0,
) -> Reply:
    """Run the helper once on the remote and return its reply, checked.

    ssh is started in its own session, as rsync is (AD-16), and is ended
    with everything it started whenever this function is left, however it
    is left, SIGTERM included: while this function runs, SIGTERM raises
    KeyboardInterrupt. A process in its own session has no terminal, so ssh cannot
    ask for a passphrase or password there; rsync's ssh in a real run is in
    the same position.

    Args:
        command: The ssh command, from :func:`helper_command`.
        request: One request, from :func:`encode_request`.
        host: The machine, for messages.
        item: What an item line of the reply must match.
        max_items: How many items the request asks for.

    Returns:
        The reply, when it ends with a final line and every line matched.
        What ssh exits with afterwards no longer matters.

    Raises:
        Unreachable: If ssh cannot be started at all (not on ``PATH``, or
            not executable), or exits with status 255, its own failure
            status, before a whole reply arrived: it could not connect, or
            the connection was lost.
        HelperUnavailable: If nothing came back and the status is not 255
            (no ``python3``, or a key that may only run rsync), or the
            remote Python is older than the helper needs.
        NotUnderstood: If what came back breaks the grammar, such as text
            a remote shell prints at login.
    """
    try:
        proc = subprocess.Popen(  # noqa: S603 — an argument list built here, no shell
            list(command),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as e:
        raise Unreachable(host, f"cannot start ssh: {e.strerror}") from e
    if proc.stdin is None or proc.stdout is None or proc.stderr is None:
        raise RuntimeError("ssh was started without its pipes")
    wrote = bytearray()
    threads = [
        threading.Thread(
            target=_feed, args=(proc.stdin, program() + request), daemon=True
        ),
        threading.Thread(target=_keep_tail, args=(proc.stderr, wrote), daemon=True),
    ]
    got_a_line = False
    try:
        for thread in threads:
            thread.start()
        try:
            line = _read_line(proc.stdout)
            got_a_line = True
            first = _FIRST_LINE.fullmatch(line)
            if first is None or int(first.group(1)) != dest_helper.FORMAT:
                raise _Garbled(line)
            python = (int(first.group(2)), int(first.group(3)))
            if python < dest_helper.MIN_PYTHON:
                needed = dest_helper.MIN_PYTHON
                raise HelperUnavailable(
                    host,
                    f"python3 there is {python[0]}.{python[1]}; "
                    f"{needed[0]}.{needed[1]} or later is needed",
                )
            reply = read_reply(proc.stdout, item, max_items)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=_EXIT_WAIT)
            return reply
        except _Garbled as garbled:
            raise NotUnderstood(host, f'got "{_shown(garbled.args[0])}"') from None
        except _Ended:
            pass
        # The output ended early. What ssh exits with says why: 255 is its
        # own failure status, which the helper never uses.
        try:
            status: int | None = proc.wait(timeout=_EXIT_WAIT)
        except subprocess.TimeoutExpired:
            status = None
        threads[1].join(timeout=5)
        said = _last_line(bytes(wrote))
        if status == 255:
            raise Unreachable(host, said or "exit status 255")
        if not got_a_line:
            ended = "ssh did not exit" if status is None else f"exit status {status}"
            raise HelperUnavailable(host, said or ended)
        raise NotUnderstood(
            host, "the reply ended early" + (f": {said}" if said else "")
        )
    finally:
        _stop(proc)
        for thread in threads:
            thread.join(timeout=5)
        for stream in (proc.stdout, proc.stderr):
            with contextlib.suppress(OSError, ValueError):
                stream.close()
