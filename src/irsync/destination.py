"""What irsync may ask of a backup destination: look at paths, and replay moves."""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from irsync import dest_helper
from irsync.replay import ReplayResult, apply_moves
from irsync.snapshot import RowType


class DestinationUnreadable(Exception):
    """Raised by :meth:`Destination.look` when a path cannot be examined.

    Not raised for a path that is simply not there: that is an answer, not a
    failure. The orchestrator refuses the run, because a backup that cannot
    be read must not be described as if it held nothing.

    Attributes:
        path: The destination path that could not be examined.
        reason: The operating system's reason, as text.
    """

    def __init__(self, path: str, reason: str) -> None:
        """Record the path and the reason, and build the message from them."""
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


@dataclass(frozen=True)
class Seen:
    """What a destination holds at one path.

    Attributes:
        type: The entry's type tag, as in a snapshot row.
        size: Its size in bytes.
        mtime_ns: Its modification time in nanoseconds since the epoch.
    """

    type: RowType
    size: int
    mtime_ns: int


class Destination(Protocol):
    """A backup destination irsync can examine and rename entries on.

    The local filesystem implements it today (:class:`LocalDestination`). A
    remote destination has no implementation yet, so the orchestrator holds
    ``None`` for one and neither looks nor replays there.
    """

    def look(self, paths: Iterable[str]) -> dict[str, Seen | None]:
        """Report what the destination holds at each path.

        Takes every path in one call so that an implementation working over
        a network needs a single round trip.

        Args:
            paths: POSIX paths relative to the destination root.

        Returns:
            One entry per distinct path: what is there, or None if nothing
            is.

        Raises:
            DestinationUnreadable: If a path cannot be examined for a reason
                other than its absence.
        """
        ...

    def replay(
        self,
        *,
        dir_moves: list[tuple[str, str]],
        file_moves: list[tuple[str, str]],
    ) -> ReplayResult:
        """Rename entries on the destination, as :func:`~irsync.replay.apply_moves` does.

        Args:
            dir_moves: ``(old, new)`` directory pairs.
            file_moves: ``(old, new)`` file pairs.

        Returns:
            Counts of what was moved and skipped.
        """
        ...


def _seen(answer: tuple[str, int, int] | None) -> Seen | None:
    """Turn one of the helper's answers into what :meth:`Destination.look` returns."""
    if answer is None:
        return None
    kind, size, mtime_ns = answer
    return Seen(type=cast(RowType, kind), size=size, mtime_ns=mtime_ns)


class LocalDestination:
    """A destination on a local filesystem, rooted at ``root``.

    The looking and the renaming are :mod:`irsync.dest_helper`'s, called in
    this process: the same code a remote destination runs on its own side.
    """

    def __init__(self, root: Path) -> None:
        """Remember the destination root; nothing is read until asked."""
        self._root = root

    def look(self, paths: Iterable[str]) -> dict[str, Seen | None]:
        """Report what the destination holds at each path, by ``lstat``.

        A path is absent when nothing is there, when one of its parents is
        missing or is not a directory, or when one of its parents below the
        root is a symlink: a symlinked directory is never followed, the rule
        the replay has, since it can lead out of the backup. A symlink on
        the way to the root (a symlinked mount point) is fine. A folder the
        destination lacks is examined once, however many paths lie below
        it. No path means no filesystem access at all.

        Args:
            paths: POSIX paths relative to the destination root.

        Returns:
            One entry per distinct path: what is there, or None.

        Raises:
            DestinationUnreadable: If a path cannot be examined for a reason
                other than its absence, such as a permission or I/O error.
        """
        wanted = sorted(set(paths))
        if not wanted:
            return {}
        try:
            answers = list(
                dest_helper.look(
                    os.fsencode(self._root), [os.fsencode(p) for p in wanted]
                )
            )
        except dest_helper.Failed as e:
            raise DestinationUnreadable(
                str(self._root.resolve() / wanted[e.index]),
                os.strerror(e.error.errno or 0),
            ) from e
        except dest_helper.RootUnusable as e:
            raise DestinationUnreadable(
                str(self._root), os.strerror(e.error.errno or 0)
            ) from e
        return {
            path: _seen(answer) for path, answer in zip(wanted, answers, strict=True)
        }

    def replay(
        self,
        *,
        dir_moves: list[tuple[str, str]],
        file_moves: list[tuple[str, str]],
    ) -> ReplayResult:
        """Rename entries under the root with :func:`~irsync.replay.apply_moves`.

        Args:
            dir_moves: ``(old, new)`` directory pairs.
            file_moves: ``(old, new)`` file pairs.

        Returns:
            Counts of what was moved and skipped.

        Raises:
            CrossDeviceMoveError: If a planned move would cross filesystems
                on the destination; raised before any rename.
            OSError: If a rename fails for another reason.
        """
        return apply_moves(
            dir_moves=dir_moves, file_moves=file_moves, dest_root=self._root
        )
