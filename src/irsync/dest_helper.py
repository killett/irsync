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
from collections.abc import Iterator, Sequence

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
    """A path in a request is not a plain relative path; nothing was touched."""


class RootUnusable(Exception):
    """The root cannot be opened, for a reason other than its absence.

    Attributes:
        error: The operating system's error.
    """

    def __init__(self, error: OSError) -> None:
        """Keep the operating system's error."""
        super().__init__(str(error))
        self.error = error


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
    whenever it was put there. One descriptor is held at a time, however
    deep the path.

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
    is remembered, so nothing below it is examined again; callers that sort
    their paths also get one walk per directory.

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
            ``..`` component; raised before anything is examined.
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
