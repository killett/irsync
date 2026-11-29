"""Path utilities shared across irsync: rsync remote detection and local dir validation."""

from __future__ import annotations

import os
import re
from pathlib import Path

REMOTE_RSYNC_RE: re.Pattern[str] = re.compile(r"^(?:[^@\s:/]+@)?[^:\s/]+:.+")


def is_rsync_remote(spec: str | Path) -> bool:
    """Return True for rsync SSH-style endpoints like ``host:/path`` or ``user@host:/path``.

    Args:
        spec: A path or rsync endpoint string.

    Returns:
        True if ``spec`` matches rsync's remote endpoint syntax, False otherwise.
    """
    return bool(REMOTE_RSYNC_RE.match(os.fspath(spec)))


def split_remote(spec: str | Path) -> tuple[str, str]:
    """Split an rsync remote endpoint at its first colon.

    Args:
        spec: A remote endpoint, ``[user@]host:path``.

    Returns:
        ``(userhost, path)``: what names the machine, and the path on it as
        typed.
    """
    userhost, _, path = os.fspath(spec).partition(":")
    return userhost, path


# How rsync reads the user and host of an endpoint (rsync 3.4.1, probed with
# a stand-in ssh that logs its arguments): any number of "user@" parts, then
# a host that is either in brackets, which rsync strips and inside which ":"
# and "@" are plain characters, or runs to the next ":", "/", "@" or "[".
_RSYNC_HOSTSPEC = r"((?:[^:/@\[]*@)*)(?:\[([^\]/]+)\]|([^:/@\[]*))"
# "rsync://" in any letter case begins a URL, whose host ends at a ":port"
# of digits, at "/" or at the end. A URL that does not read so is read the
# other way, as the host "rsync" before the first colon.
_RSYNC_URL_RE: re.Pattern[str] = re.compile(
    "rsync://" + _RSYNC_HOSTSPEC + r"(?::[0-9]*)?(?:/|\Z)", re.ASCII | re.IGNORECASE
)
# Otherwise the host ends at a colon. With no colon there, or a "/" first,
# the endpoint is a local path.
_RSYNC_SHELL_RE: re.Pattern[str] = re.compile(_RSYNC_HOSTSPEC + ":")


def rsync_userhost(spec: str) -> str | None:
    """Return the ``[user@]host`` that rsync reads from an endpoint.

    It differs from :func:`split_remote`'s for a host in brackets and for an
    ``rsync://`` URL; see the patterns above. An endpoint with a ``[`` that
    does not open a bracketed host, such as ``a[b:/x``, rsync reads as a
    local path although :func:`is_rsync_remote` takes it for remote.

    Args:
        spec: An endpoint as typed.

    Returns:
        The user and the machine that rsync hands ssh, joined by ``@`` (rsync
        splits them at the last one), without brackets; None if rsync reads
        ``spec`` as a local path.
    """
    match = _RSYNC_URL_RE.match(spec) or _RSYNC_SHELL_RE.match(spec)
    if match is None:
        return None
    users: str = match[1]
    bracketed: str | None = match[2]
    return users + (match[3] if bracketed is None else bracketed)


def check_remote(spec: str | Path) -> None:
    """Refuse a remote endpoint that ssh or rsync would read another way.

    First, one whose user or host ssh would read as an option.
    ssh takes an argument that begins with ``-`` as an option wherever it
    stands, so a host such as ``-oProxyCommand=...`` would run a command on
    this machine. The endpoint reaches ssh read in two ways, and both are
    checked:

    - irsync's own ssh is handed the ``[user@]host`` before the first colon,
      as :func:`split_remote` gives it;
    - rsync reads the endpoint its own way: it strips the brackets of a host
      such as ``[::1]`` and reads what they hold, takes ``rsync://`` in any
      letter case for a URL whose host follows it, and, given ``-e`` as irsync
      always gives it, runs ssh for a URL and for ``host::module`` too.

    In both, the user is what precedes the last ``@`` (rsync hands it to ssh
    after ``-l``) and the host what follows it.

    Second, one that rsync does not read as remote at all: irsync would skip
    its checks of a local endpoint and ask a machine about the backup while
    rsync reads or writes a folder below the current directory.

    Args:
        spec: A remote endpoint: ``[user@]host:path``, ``[user@]host::module``
            (the host may be in brackets), or
            ``rsync://[user@]host[:port]/module``.

    Raises:
        ValueError: If, in either reading, the user or the host begins with
            ``-``; or if rsync reads ``spec`` as a local path.
    """
    text = os.fspath(spec)
    as_rsync_reads = rsync_userhost(text)
    for userhost in (split_remote(text)[0], as_rsync_reads):
        if userhost is None:
            continue
        user, _, host = userhost.rpartition("@")
        if user.startswith("-") or host.startswith("-"):
            raise ValueError(
                f"Refusing the remote endpoint {text!r}: a user or host "
                "name must not begin with '-', which ssh would read as an option."
            )
    if as_rsync_reads is None:
        as_local = f"./{text}"
        raise ValueError(
            f"Refusing the endpoint {text!r}: irsync would take it for a "
            "remote one, but rsync reads it as a local path, because of the "
            "'[' before its first colon. For a local folder of that name, "
            f"write {as_local!r}."
        )


def ensure_local_dir(pathlike: str | Path) -> Path:
    """Validate that a local path exists and is a directory; return its resolved form.

    Args:
        pathlike: A filesystem path (``~`` is expanded).

    Returns:
        The resolved absolute :class:`pathlib.Path` to the directory.

    Raises:
        FileNotFoundError: If the path does not exist.
        NotADirectoryError: If the path exists but is not a directory.
    """
    p = Path(pathlike).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"Path '{p}' does not exist.")
    if not p.is_dir():
        raise NotADirectoryError(f"Path '{p}' is not a directory.")
    return p


def with_trailing_slash(spec: str | Path, *, remote: bool) -> str:
    """Append a trailing slash to ``spec`` while preserving rsync remote syntax.

    Args:
        spec: Either a local path or a remote rsync endpoint.
        remote: True if ``spec`` is a remote endpoint (``host:/path``).

    Returns:
        The endpoint string guaranteed to end with ``/``.
    """
    s = os.fspath(spec)
    if remote:
        userhost, path = split_remote(s)
        if not path.endswith("/"):
            path += "/"
        return f"{userhost}:{path}"
    return s if s.endswith(os.sep) else (s + os.sep)
