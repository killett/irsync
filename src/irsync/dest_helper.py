"""What irsync does on a backup: look at paths, and carry out renames.

This one file holds every filesystem operation irsync performs on a backup.
A local destination calls its functions in the same process. For a remote
destination irsync sends this file's own source over ssh and runs it there
(see :mod:`irsync.remote`). So it has to stand alone:

- standard library only, and nothing imported from irsync;
- it runs on Python 3.9, the oldest a remote may have, though the rest of
  irsync needs 3.12 (ruff's pyupgrade rules are off for this file);
- paths are bytes, as the filesystem has them, so nothing depends on the
  remote's locale.

The rules (2026-11-28 design, section 2). Below the root it opens
directories, examines entries, creates directories and renames. It has no
code that deletes, that opens a file, or that writes one. It never hands the
kernel a path of several components below the root: each directory is
opened relative to the one before, with ``O_NOFOLLOW``, so a symlinked
directory is never followed, not even one put in place a moment after it
was examined.
"""

from __future__ import annotations

import errno
import os
import stat
import sys
from collections.abc import Callable, Iterator, Sequence
from typing import BinaryIO

try:
    import ctypes
except ImportError:  # a Python built without it: the fallback in _rename applies
    ctypes = None  # type: ignore[assignment]

FORMAT = 1
"""The version of the request and reply format (see :func:`serve`).

Both ends always come from the same irsync, since the helper is sent with
every request, so the format can change with any release.
"""

MIN_PYTHON = (3, 9)
"""The oldest Python this file runs on."""

_DIR_FLAGS: int = os.O_DIRECTORY | os.O_CLOEXEC | getattr(os, "O_PATH", os.O_RDONLY)
"""How a directory is opened: as a handle to walk through, never to list.

``O_PATH`` (Linux) needs no read permission on the directory, as looking a
path up needs none. Elsewhere a read-only open stands in.
"""

_NOT_A_REAL_DIRECTORY = frozenset({errno.ENOTDIR, errno.ELOOP, errno.EMLINK})
"""What ``O_DIRECTORY | O_NOFOLLOW`` fails with on a symlink or a
non-directory: ``ENOTDIR`` on Linux, ``ELOOP`` on macOS, ``EMLINK`` on
FreeBSD."""


class BadRequest(Exception):
    """A request was refused before anything was touched.

    It is not whole, is not this format's, or names a path that is not a
    plain relative one.
    """


class RootUnusable(Exception):
    """The root cannot be opened, for a reason other than its absence.

    Attributes:
        error: The operating system's error.
    """

    def __init__(self, error: OSError) -> None:
        """Keep the operating system's error."""
        super().__init__(str(error))
        self.error = error


class CrossDevice(Exception):
    """A path of a planned move is not on the root's filesystem; nothing was renamed.

    Attributes:
        index: The position of the path among the paths to check.
    """

    def __init__(self, index: int) -> None:
        """Keep the path's position."""
        super().__init__(f"check {index}")
        self.index = index


class Failed(Exception):
    """One item of a request could not be done; the items before it were.

    Attributes:
        index: The position of the item in the request.
        error: The operating system's error.
    """

    def __init__(self, index: int, error: OSError) -> None:
        """Keep the item's position and the operating system's error."""
        super().__init__(f"item {index}: {error}")
        self.index = index
        self.error = error


def type_of(mode: int) -> str:
    """Classify an ``lstat`` mode as a snapshot row type tag.

    Args:
        mode: ``st_mode`` of an entry, from ``lstat``.

    Returns:
        ``"l"`` for a symlink, ``"d"`` for a directory, ``"f"`` for a regular
        file, ``"o"`` for anything else.
    """
    if stat.S_ISLNK(mode):
        return "l"
    if stat.S_ISDIR(mode):
        return "d"
    if stat.S_ISREG(mode):
        return "f"
    return "o"


def _check_path(path: bytes) -> None:
    """Raise :class:`BadRequest` unless ``path`` is a plain relative path."""
    if b"\0" in path or any(part in (b"", b".", b"..") for part in path.split(b"/")):
        raise BadRequest(repr(path))


def _open_root(root: bytes) -> int | None:
    """Open the root, following a symlink on the way to it.

    Returns:
        A descriptor the caller closes, or None when the root does not
        exist or is not a directory: such a root holds nothing.

    Raises:
        RootUnusable: If it cannot be opened for any other reason.
    """
    try:
        return os.open(root, _DIR_FLAGS)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as e:
        raise RootUnusable(e) from e


def _why_not_a_directory(dir_fd: int, name: bytes) -> str:
    """Say why ``name`` in ``dir_fd`` could not be entered: see :func:`_descend`."""
    try:
        mode = os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode
    except OSError:
        return "missing"
    return "symlink" if stat.S_ISLNK(mode) else "blocked"


def _descend(root_fd: int, parts: Sequence[bytes]) -> tuple[int, int, str]:
    """Walk from the root towards the directory ``parts`` name, as far as it goes.

    Each component is opened relative to the one before it and without
    following a symlink, so the kernel refuses a link wherever it sits and
    whenever it was put there. At most two descriptors are held at a time,
    the second only while stepping down, however deep the path.

    Args:
        root_fd: A descriptor for the root.
        parts: The components below the root; empty for the root itself.

    Returns:
        ``(fd, depth, why)``. ``fd`` is a descriptor for the deepest
        directory reached, which the caller closes. ``depth`` is how many
        components were entered. ``why`` is empty when all of them were;
        otherwise it says what stopped the walk at ``parts[depth]``:
        ``"missing"`` when nothing is there, ``"symlink"`` when it is a
        symlink, ``"blocked"`` when it is anything else that is not a
        directory.

    Raises:
        OSError: If a component cannot be opened for any other reason.
    """
    fd = os.dup(root_fd)
    try:
        for depth, name in enumerate(parts):
            try:
                below = os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                return fd, depth, "missing"
            except OSError as e:
                if e.errno not in _NOT_A_REAL_DIRECTORY:
                    raise
                return fd, depth, _why_not_a_directory(fd, name)
            os.close(fd)
            fd = below
    except BaseException:
        os.close(fd)
        raise
    return fd, len(parts), ""


def _below_any(directory: bytes, known: set[bytes]) -> bool:
    """Tell whether ``directory`` is one of ``known`` or lies below one."""
    if not known:
        return False
    end = 0
    while True:
        end = directory.find(b"/", end)
        if (directory if end < 0 else directory[:end]) in known:
            return True
        if end < 0:
            return False
        end += 1


def look(root: bytes, paths: Sequence[bytes]) -> Iterator[tuple[str, int, int] | None]:
    """Report what the root holds at each path, in the order asked.

    A path is absent when nothing is there, when one of its parents is
    missing, or when one of its parents is not a real directory: a
    symlinked one is never followed. A directory found missing or not real
    is remembered, so nothing below it is examined again. Consecutive paths
    in the same directory share one walk to it, which sorting the paths
    makes the usual case.

    Nothing is touched until the first answer is asked for, and nothing at
    all when there are no paths.

    Args:
        root: The backup root.
        paths: Paths relative to the root, with ``/`` between components.

    Yields:
        Per path, ``(type, size, mtime_ns)`` as ``lstat`` reports them, with
        the type as :func:`type_of` tags it, or None when it is absent.

    Raises:
        BadRequest: If a path is empty, absolute, or has an empty, ``.`` or
            ``..`` component, or contains a NUL; raised before anything is
            examined.
        RootUnusable: If the root cannot be opened for a reason other than
            its absence.
        Failed: If a path cannot be examined for a reason other than its
            absence.
    """
    for path in paths:
        _check_path(path)
    if not paths:
        return
    root_fd = _open_root(root)
    if root_fd is None:
        for _ in paths:
            yield None
        return
    not_real: set[bytes] = set()
    held: tuple[bytes, int] | None = None
    try:
        for index, path in enumerate(paths):
            parent, _, name = path.rpartition(b"/")
            if held is None or held[0] != parent:
                if held is not None:
                    os.close(held[1])
                    held = None
                if _below_any(parent, not_real):
                    yield None
                    continue
                parts = parent.split(b"/") if parent else []
                try:
                    fd, depth, why = _descend(root_fd, parts)
                except OSError as e:
                    raise Failed(index, e) from e
                if why:
                    os.close(fd)
                    not_real.add(b"/".join(parts[: depth + 1]))
                    yield None
                    continue
                held = (parent, fd)
            try:
                st = os.stat(name, dir_fd=held[1], follow_symlinks=False)
            except (FileNotFoundError, NotADirectoryError):
                yield None
                continue
            except OSError as e:
                raise Failed(index, e) from e
            yield (type_of(st.st_mode), st.st_size, st.st_mtime_ns)
    finally:
        if held is not None:
            os.close(held[1])
        os.close(root_fd)


_RENAME_NOREPLACE = 1
"""``renameat2``'s flag: fail with ``EEXIST`` if the new name exists."""

_RenameAt2 = Callable[[int, bytes, int, bytes, int], int]
"""``renameat2(olddirfd, oldpath, newdirfd, newpath, flags)``."""

_renameat2: _RenameAt2 | None = None
_renameat2_looked_up = False


def _noreplace_rename() -> _RenameAt2 | None:
    """Return libc's ``renameat2``, or None where there is none.

    Linux only: it is the one platform whose kernel takes
    ``RENAME_NOREPLACE`` through this call. Looked up once.
    """
    global _renameat2, _renameat2_looked_up
    if not _renameat2_looked_up:
        _renameat2_looked_up = True
        if ctypes is not None and sys.platform.startswith("linux"):
            try:
                function = ctypes.CDLL(None, use_errno=True).renameat2
            except (OSError, AttributeError):
                return None
            function.argtypes = [
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_int,
                ctypes.c_char_p,
                ctypes.c_uint,
            ]
            function.restype = ctypes.c_int
            _renameat2 = function
    return _renameat2


def _exists(dir_fd: int, name: bytes) -> bool:
    """Tell whether ``dir_fd`` has an entry called ``name``, a dangling symlink included."""
    try:
        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _rename(old_fd: int, old_name: bytes, new_fd: int, new_name: bytes) -> str:
    """Rename an entry from one open directory to another, replacing nothing.

    With ``renameat2`` the kernel itself refuses an existing new name.
    Where that call is missing, or the filesystem does not support the
    flag, the new name is looked for first and the rename follows: a file
    created at exactly that name in between could then be replaced. It
    cannot leave the directory, which is already open.

    Returns:
        ``"moved"``, ``"exists"`` when the new name is taken, or
        ``"missing"`` when the old name is gone.

    Raises:
        OSError: If the rename fails for any other reason.
    """
    noreplace = _noreplace_rename()
    if noreplace is not None:
        if noreplace(old_fd, old_name, new_fd, new_name, _RENAME_NOREPLACE) == 0:
            return "moved"
        error = ctypes.get_errno()
        if error == errno.EEXIST:
            return "exists"
        if error == errno.ENOENT:
            return "missing"
        if error not in (errno.EINVAL, errno.ENOSYS):
            raise OSError(error, os.strerror(error))
    if _exists(new_fd, new_name):
        return "exists"
    try:
        os.rename(old_name, new_name, src_dir_fd=old_fd, dst_dir_fd=new_fd)
    except FileNotFoundError:
        return "missing"
    return "moved"


def _device(st: os.stat_result) -> int:
    """Return the filesystem an entry is on.

    A function of its own so that a test can stand in a second filesystem,
    which no test can mount.
    """
    return st.st_dev


def _crosses(root_fd: int, root_dev: int, path: bytes) -> bool:
    """Tell whether ``path``, as far as it exists, leaves the root's filesystem.

    Every entry on the way is examined by ``lstat``, so a symlink counts as
    where it lies, not as where it points. Nothing behind a symlinked
    directory is examined: a step through one is skipped anyway. An entry
    that cannot be examined is left to its step, which then fails with the
    precise error.
    """
    parts = path.split(b"/")
    fd = os.dup(root_fd)
    try:
        for depth, name in enumerate(parts):
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except OSError:
                return False
            if _device(st) != root_dev:
                return True
            if depth == len(parts) - 1:
                return False
            try:
                below = os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=fd)
            except OSError:
                return False
            os.close(fd)
            fd = below
        return False
    finally:
        os.close(fd)


def _split(path: bytes) -> tuple[list[bytes], bytes]:
    """Split a path into its parent's components and its own name."""
    parent, _, name = path.rpartition(b"/")
    return (parent.split(b"/") if parent else []), name


def _step(root_fd: int, old: bytes, new: bytes) -> str:
    """Rename ``old`` to ``new`` below the root; return how it ended.

    The outcomes, the first that applies:

    - ``"symlink"``: a directory on the way to ``old`` or to ``new`` is a
      symlink;
    - ``"missing"``: ``old``, or a directory on the way to it, is not there;
    - ``"exists"``: something is at ``new`` already, or a non-directory sits
      where one of its parents should be;
    - ``"moved"``: the missing parents of ``new`` were created and the entry
      renamed.
    """
    old_parts, old_name = _split(old)
    new_parts, new_name = _split(new)
    old_fd, _, old_why = _descend(root_fd, old_parts)
    try:
        new_fd, reached, new_why = _descend(root_fd, new_parts)
        try:
            if "symlink" in (old_why, new_why):
                return "symlink"
            if old_why or not _exists(old_fd, old_name):
                return "missing"
            for name in new_parts[reached:]:
                try:
                    # For the owner only: rsync sets the real mode afterwards,
                    # and until it has, the umask must not open what the
                    # source may keep private.
                    os.mkdir(name, 0o700, dir_fd=new_fd)
                except FileExistsError:
                    pass  # a non-directory in the way, or made since the walk
                try:
                    below = os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=new_fd)
                except OSError as e:
                    if e.errno not in _NOT_A_REAL_DIRECTORY | {errno.ENOENT}:
                        raise
                    blocked_by = _why_not_a_directory(new_fd, name)
                    return "symlink" if blocked_by == "symlink" else "exists"
                os.close(new_fd)
                new_fd = below
            return _rename(old_fd, old_name, new_fd, new_name)
        finally:
            os.close(new_fd)
    finally:
        os.close(old_fd)


def run_steps(
    root: bytes,
    checks: Sequence[bytes],
    steps: Sequence[tuple[bytes, bytes]],
) -> Iterator[str]:
    """Carry out renames below the root, in order, replacing nothing.

    Before the first rename every path in ``checks`` is examined as far as
    it exists: if one is on another filesystem than the root, nothing is
    renamed. A rename across filesystems would fail part-way through the
    list, and the next run would fail at the same place again.

    Nothing is touched until the first outcome is asked for, and nothing at
    all when there are no steps. A root that does not exist holds nothing,
    so every step ends as ``"missing"``.

    Args:
        root: The backup root.
        checks: The paths the planned moves start from and end at, relative
            to the root, as they are before any rename.
        steps: ``(old, new)`` pairs relative to the root, in the order to
            carry them out.

    Yields:
        Per step ``"moved"``, ``"missing"``, ``"exists"`` or ``"symlink"``:
        see :func:`_step`. Every outcome but ``"moved"`` renames nothing;
        parents made for a new path stay, though, when the rename then
        finds the name taken or the entry gone, or fails.

    Raises:
        BadRequest: If a path is empty, absolute, or has an empty, ``.`` or
            ``..`` component; raised before anything is examined.
        RootUnusable: If the root cannot be opened for a reason other than
            its absence.
        CrossDevice: If a path in ``checks`` is on another filesystem;
            raised before any rename.
        Failed: If a step fails with an unexpected error. The steps before
            it were carried out and stay.
    """
    for path in checks:
        _check_path(path)
    for old, new in steps:
        _check_path(old)
        _check_path(new)
    if not steps:
        return
    root_fd = _open_root(root)
    if root_fd is None:
        for _ in steps:
            yield "missing"
        return
    try:
        root_dev = _device(os.fstat(root_fd))
        for index, path in enumerate(checks):
            if _crosses(root_fd, root_dev, path):
                raise CrossDevice(index)
        for index, (old, new) in enumerate(steps):
            try:
                outcome = _step(root_fd, old, new)
            except OSError as e:
                raise Failed(index, e) from e
            yield outcome
    finally:
        os.close(root_fd)


def resolve_root(text: bytes) -> bytes:
    """Resolve a remote root as the remote shell resolves it for rsync.

    Args:
        text: The path as typed after ``host:``.

    Returns:
        The path to open: the home directory for ``~`` alone, the rest
        below it for ``~/...``, and anything else unchanged, so that a
        relative path counts from the directory this process started in,
        which is where rsync's own remote side starts too.
    """
    if text == b"~" or text.startswith(b"~/"):
        return os.path.expanduser(text)
    return text


def _parse(data: bytes) -> tuple[bytes, bytes, list[bytes], list[int]]:
    """Take a request apart, refusing one that is not whole.

    Returns:
        ``(op, root, strings, counts)``: the operation, the root as sent,
        the strings after the root, and the numbers from the header.

    Raises:
        BadRequest: If the header is not this format's, the end marker is
            missing, or the strings are not as many as the header says. A
            request cut short anywhere fails one of the three.
    """
    head, newline, rest = data.partition(b"\n")
    fields = head.split(b" ")
    if not newline or fields[:2] != [b"irsync-request", b"%d" % FORMAT]:
        raise BadRequest("header")
    if len(fields) < 3 or not all(field.isdigit() for field in fields[3:]):
        raise BadRequest("header")
    op, counts = fields[2], [int(field) for field in fields[3:]]
    if (op, len(counts)) == (b"hello", 0):
        expected = 0
    elif (op, len(counts)) == (b"look", 1):
        expected = counts[0]
    elif (op, len(counts)) == (b"replay", 2):
        expected = counts[0] + 2 * counts[1]
    else:
        raise BadRequest("operation")
    if not rest.endswith(b"\0end\n"):
        raise BadRequest("not whole")
    root, *strings = rest[: -len(b"\0end\n")].split(b"\0")
    if len(strings) != expected:
        raise BadRequest("count")
    return op, root, strings, counts


def serve(stdin: BinaryIO, stdout: BinaryIO) -> None:
    """Answer one request.

    A request is a header line, the root and the other strings each ended
    by a NUL, and a closing line::

        irsync-request 1 <op> <counts>
        <root>NUL <string>NUL ... end

    ``hello`` has no counts and no strings. ``look <n>`` has ``n`` paths.
    ``replay <c> <s>`` has ``c`` paths to check, then ``s`` steps of two
    strings each, old and new.

    The whole request is read and checked before anything is done, so one
    that was cut short changes nothing. The reply is ASCII lines: one per
    item, in the order asked (``-`` or ``<type> <size> <mtime_ns>`` for a
    look; ``moved``, ``missing``, ``exists`` or ``symlink`` for a replay),
    then one final line:

    - ``ok``: every item was answered;
    - ``failed <errno>``: the next item could not be done;
    - ``xdev <index>``: before any step, that check path is on another
      filesystem;
    - ``root <errno>``: before any item, the root cannot be opened;
    - ``bad-request``: before any item, the request was not whole or named
      a path that is not a plain relative one.

    No line carries a file name or free text. The line that opens a reply,
    with the format and Python versions, is written by the caller's
    preamble before this file is even read (see :mod:`irsync.remote`).

    Args:
        stdin: Where the request is read from, to its end.
        stdout: Where the reply is written.
    """

    def say(line: str) -> None:
        stdout.write(line.encode("ascii") + b"\n")

    try:
        op, root, strings, counts = _parse(stdin.read())
        root = resolve_root(root)
        if op == b"look":
            for answer in look(root, strings):
                say("-" if answer is None else "%s %d %d" % answer)
        elif op == b"replay":
            checks, flat = strings[: counts[0]], strings[counts[0] :]
            steps = [(flat[i], flat[i + 1]) for i in range(0, len(flat), 2)]
            for outcome in run_steps(root, checks, steps):
                say(outcome)
    except BadRequest:
        say("bad-request")
    except RootUnusable as e:
        say("root %d" % (e.error.errno or 0))
    except CrossDevice as e:
        say("xdev %d" % e.index)
    except Failed as e:
        say("failed %d" % (e.error.errno or 0))
    else:
        say("ok")
    stdout.flush()


if __name__ == "__main__":
    serve(sys.stdin.buffer, sys.stdout.buffer)
