"""What irsync may ask of a backup destination: look at paths, and replay moves."""

from __future__ import annotations

import errno
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from irsync import dest_helper, remote
from irsync.display import display_name
from irsync.paths import rsync_userhost, split_remote
from irsync.replay import (
    CrossDeviceMoveError,
    ReplayResult,
    apply_moves,
    os_error,
    plan_replay,
    tally,
)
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

    :class:`LocalDestination` implements it on a local filesystem and
    :class:`RemoteDestination` over ssh. Both run the same code,
    :mod:`irsync.dest_helper`, so the same rules hold on either. The
    orchestrator holds ``None`` only for a remote destination it was told
    not to run the helper on (``--no-remote-helper``).
    """

    def ready(self) -> None:
        """Make sure the helper runs where the destination is.

        Called before the preview when the diff has moves, so that a move
        is listed only where the helper can replay it. A look that
        succeeded in this run already proves it; otherwise a remote
        destination is asked with one ``hello``. The root itself is not
        opened: a root that cannot be used is reported by the look or the
        replay, which still comes before rsync.

        Raises:
            RemoteFailure: If a remote destination cannot run the helper,
                cannot be reached, or does not answer as the helper does.
        """
        ...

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

    def ready(self) -> None:
        """Do nothing: a local destination has nothing to start."""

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


def _why_no_helper(spec: str, path: str) -> str | None:
    """Say why the helper cannot serve this remote endpoint, or None if it can.

    Args:
        spec: The endpoint as the user gave it.
        path: Its path part, after the first colon.
    """
    if spec[:8].lower() == "rsync://":
        return "an rsync daemon destination has no shell to run it in"
    # The helper's ssh is given what precedes the first colon. It may run
    # only where rsync hands its own ssh the same user and host, or the
    # helper would look and rename on another machine than rsync writes to.
    as_rsync_reads = rsync_userhost(spec)
    if as_rsync_reads is None:
        return "rsync reads it as a local path, not as a remote one"
    if as_rsync_reads != split_remote(spec)[0]:
        # A host in brackets (an IPv6 address, or a name with the user
        # inside them), which rsync takes out of its brackets; split at
        # the first colon it gives no host the helper could reach.
        return "a host in brackets is not served by the helper yet"
    if path.startswith(":"):
        return "an rsync daemon destination has no shell to run it in"
    if path.startswith("~") and path != "~" and not path.startswith("~/"):
        return "its path begins with ~name, which the helper does not resolve"
    return None


class RemoteDestination:
    """A destination reached over ssh, ``[user@]host:path``.

    Each call that needs the remote starts ssh once, sends the helper and
    one request, and checks the reply (:mod:`irsync.remote`). Nothing is
    started until a call needs it, and a call with nothing to ask or to
    rename starts nothing.
    """

    def __init__(
        self,
        spec: str,
        *,
        ssh_port: int | None = None,
        ssh_key: str | Path | None = None,
    ) -> None:
        """Remember the endpoint and how to reach it; nothing is started.

        Args:
            spec: The endpoint, ``[user@]host:path``, already through
                :func:`~irsync.paths.check_remote`.
            ssh_port: The ssh port the user chose, or None.
            ssh_key: The ssh identity file the user chose, or None.
        """
        self._host, path = split_remote(spec)
        self._where = spec.rstrip("/") or spec
        self._root = os.fsencode(path)
        self._command = remote.helper_command(self._host, ssh_port, ssh_key)
        self._no_helper = _why_no_helper(spec, path)
        self._answered = False

    def _call(
        self,
        op: str,
        strings: list[bytes],
        counts: list[int],
        item: re.Pattern[bytes] = remote.NO_ITEM,
        max_items: int = 0,
    ) -> remote.Reply:
        """Send one request and return the checked reply.

        Raises:
            RemoteFailure: See :func:`irsync.remote.call`. Also
                :class:`~irsync.remote.HelperUnavailable`, before anything
                is started, for an endpoint the helper cannot serve.
            RuntimeError: If the helper refused the request as malformed,
                which only a bug in irsync can cause.
        """
        if self._no_helper is not None:
            raise remote.HelperUnavailable(self._host, self._no_helper)
        request = remote.encode_request(op, self._root, strings, counts)
        reply = remote.call(
            self._command, request, host=self._host, item=item, max_items=max_items
        )
        if reply.final == b"bad-request":
            raise RuntimeError(
                f"irsync's helper on {self._host} refused the {op} request as "
                "malformed; this is a bug in irsync"
            )
        self._answered = True
        return reply

    def _unexpected(self, reply: remote.Reply) -> remote.NotUnderstood:
        """Build the error for a reply that is well-formed but answers another question."""
        final = reply.final.decode("ascii")
        return remote.NotUnderstood(
            self._host, f'got "{final}" after {len(reply.items)} item(s)'
        )

    def ready(self) -> None:
        """Make sure the helper runs on the remote, with one ``hello`` if nothing proved it yet.

        Raises:
            RemoteFailure: If it cannot run, the remote cannot be reached,
                or the reply is not the helper's.
        """
        if self._answered:
            return
        reply = self._call("hello", [], [])
        if reply.final != b"ok":
            raise self._unexpected(reply)

    def look(self, paths: Iterable[str]) -> dict[str, Seen | None]:
        """Report what the remote holds at each path, in one round trip.

        The answers are :meth:`LocalDestination.look`'s: the same code
        produces them on the remote.

        Args:
            paths: POSIX paths relative to the destination root.

        Returns:
            One entry per distinct path: what is there, or None.

        Raises:
            DestinationUnreadable: If a path, or the root, cannot be
                examined for a reason other than its absence.
            RemoteFailure: If the helper cannot run, the remote cannot be
                reached, or the reply is not the helper's.
        """
        wanted = sorted(set(paths))
        if not wanted:
            return {}
        reply = self._call(
            "look",
            [os.fsencode(p) for p in wanted],
            [len(wanted)],
            item=remote.LOOK_ITEM,
            max_items=len(wanted),
        )
        answered = len(reply.items)
        if reply.final == b"ok" and answered == len(wanted):
            return {
                path: _seen_line(line)
                for path, line in zip(wanted, reply.items, strict=True)
            }
        if reply.final == b"failed" and answered < len(wanted):
            raise DestinationUnreadable(
                f"{self._where}/{wanted[answered]}", os.strerror(reply.number)
            )
        if reply.final == b"root" and not answered:
            raise DestinationUnreadable(self._where, os.strerror(reply.number))
        raise self._unexpected(reply)

    def replay(
        self,
        *,
        dir_moves: list[tuple[str, str]],
        file_moves: list[tuple[str, str]],
    ) -> ReplayResult:
        """Rename entries on the remote, in one round trip.

        The plan is :func:`~irsync.replay.plan_replay`'s, the one a local
        destination carries out, and the same code carries it out on the
        remote.

        Args:
            dir_moves: ``(old, new)`` directory pairs.
            file_moves: ``(old, new)`` file pairs.

        Returns:
            Counts of what was moved and skipped.

        Raises:
            CrossDeviceMoveError: If a planned move would cross filesystems
                on the remote; nothing was renamed.
            OSError: If a rename fails for another reason; it names the
                step's old and new paths, or the root. The renames before it
                were made and stay.
            RemoteFailure: If the helper cannot run, the remote cannot be
                reached, or the reply is not the helper's. Renames may have
                been made; the next run skips them.
        """
        plan = plan_replay(dir_moves, file_moves)
        if not plan.steps:
            return ReplayResult(dirs_moved=0, files_moved=0, skipped=0)
        strings = [os.fsencode(p) for p in plan.checks]
        strings += [os.fsencode(p) for step in plan.steps for p in step]
        reply = self._call(
            "replay",
            strings,
            [len(plan.checks), len(plan.steps)],
            item=remote.STEP_ITEM,
            max_items=len(plan.steps),
        )
        done = len(reply.items)
        if reply.final == b"ok" and done == len(plan.steps):
            outcomes = [line.decode("ascii") for line in reply.items]
            return tally(plan, outcomes, self._where)
        if reply.final == b"xdev" and not done and reply.number < len(plan.checks):
            checked = display_name(f"{self._where}/{plan.checks[reply.number]}")
            raise CrossDeviceMoveError(
                errno.EXDEV,
                f"path {checked} is on a different filesystem than {self._where}",
            )
        if reply.final == b"failed" and done < len(plan.steps):
            failed = OSError(reply.number, os.strerror(reply.number))
            old, new = plan.steps[done]
            raise os_error(failed, f"{self._where}/{old}", f"{self._where}/{new}")
        if reply.final == b"root" and not done:
            raise os_error(
                OSError(reply.number, os.strerror(reply.number)), self._where
            )
        raise self._unexpected(reply)


def _seen_line(line: bytes) -> Seen | None:
    """Turn a look's item line, already checked against the grammar, into a :class:`Seen`."""
    if line == b"-":
        return None
    kind, size, mtime_ns = line.decode("ascii").split(" ")
    return Seen(type=cast(RowType, kind), size=int(size), mtime_ns=int(mtime_ns))
