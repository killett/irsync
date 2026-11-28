"""Reach a remote backup: what is sent to it over ssh, and how.

irsync runs one fixed command on the remote, :data:`REMOTE_COMMAND`. It is
the only text a remote shell ever parses. Everything else travels on that
command's standard input, each part exactly as long as the number before it
says:

1. the preamble, a few lines every Python 3 can run, which opens the reply
   with the format and Python versions and stops there on a Python too old
   for the helper;
2. the helper, the source of :mod:`irsync.dest_helper` as it is packaged;
3. one request, which the helper reads to its end.

So code and data never mix, nothing is written on the remote, and the
helper is always this irsync's own (2026-11-28 design, section 3).
"""

from __future__ import annotations

import functools
from collections.abc import Sequence
from importlib import resources

from irsync import dest_helper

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

    It must run on any Python 3, so it uses nothing newer than 3.0. It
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
