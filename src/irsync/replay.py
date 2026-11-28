"""Plan the renames that replay detected moves on a backup, and tally how they ended."""

from __future__ import annotations

import errno
import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from irsync import dest_helper
from irsync.diff import make_parent_substituter, plan_directory_moves
from irsync.display import display_name


class CrossDeviceMoveError(OSError):
    """Raised before any rename when a planned move would cross devices.

    Subclass of :class:`OSError` (with ``errno = EXDEV``) so callers that already
    handle generic OS errors keep working. The orchestrator catches this
    explicitly to surface a clear message and avoid the perpetual-retry trap
    where a mid-flight EXDEV would leave dest in partial state.
    """


@dataclass(frozen=True)
class ReplayResult:
    """Counts of operations performed during a replay pass."""

    dirs_moved: int
    files_moved: int
    skipped: int


@dataclass(frozen=True)
class ReplayPlan:
    """The renames that replay a diff's moves, in the order to carry them out.

    Attributes:
        checks: Every path a move starts from or ends at, as the backup has
            it before any rename. The destination examines these for a
            filesystem boundary before it renames anything.
        steps: ``(old, new)`` renames. The first :attr:`dir_steps` rename
            directories, by way of temporary names where two of them form a
            cycle; the rest rename files, each old path already rewritten
            for the directories renamed before it.
        dir_steps: How many of :attr:`steps` rename directories.
    """

    checks: tuple[str, ...]
    steps: tuple[tuple[str, str], ...]
    dir_steps: int


def plan_replay(
    dir_moves: list[tuple[str, str]], file_moves: list[tuple[str, str]]
) -> ReplayPlan:
    """Turn a diff's moves into the ordered renames a destination carries out.

    Pure: nothing is read or written. Directory moves are scheduled by
    :func:`~irsync.diff.plan_directory_moves`, so cycles are broken with
    temporary names (AD-10); file moves follow, each old path rewritten by
    :func:`~irsync.diff.make_parent_substituter` for the directories renamed
    before it.

    Args:
        dir_moves: ``(old, new)`` directory pairs from :class:`irsync.diff.Changes`.
        file_moves: ``(old, new)`` file pairs from :class:`irsync.diff.Changes`.

    Returns:
        The plan; empty when there are no moves.
    """
    dir_steps = plan_directory_moves(dir_moves)
    rewritten = make_parent_substituter(dir_moves)
    file_steps = [(rewritten(old), new) for old, new in file_moves]
    checks = dict.fromkeys(p for move in (*dir_moves, *file_moves) for p in move)
    return ReplayPlan(
        checks=tuple(checks),
        steps=(*dir_steps, *file_steps),
        dir_steps=len(dir_steps),
    )


def tally(plan: ReplayPlan, outcomes: Sequence[str], where: str) -> ReplayResult:
    """Count how a plan's steps ended, logging each one that was skipped.

    Args:
        plan: The plan that was carried out.
        outcomes: One outcome per step, as
            :func:`irsync.dest_helper.run_steps` yields them.
        where: The destination, as text for the log.

    Returns:
        How many directory and file renames were made, and how many steps
        were skipped.
    """
    dirs_moved = files_moved = skipped = 0
    for index, ((old, new), outcome) in enumerate(
        zip(plan.steps, outcomes, strict=True)
    ):
        if outcome == "moved":
            if index < plan.dir_steps:
                dirs_moved += 1
            else:
                files_moved += 1
            continue
        skipped += 1
        if outcome == "symlink":
            # The backup can hold a symlink where the source now has a
            # directory, and a tampered snapshot can name one. Following it
            # would leave the backup, so the step was skipped and rsync
            # transfers the data instead.
            logging.warning(
                "replay: %s -> %s runs through a symlink in the destination %s, "
                "skipping",
                display_name(old),
                display_name(new),
                where,
            )
        elif outcome == "exists":
            logging.warning(
                "replay: destination exists, skipping: %s in %s",
                display_name(new),
                where,
            )
        else:
            logging.debug(
                "replay: source missing, skipping: %s in %s", display_name(old), where
            )
    return ReplayResult(dirs_moved=dirs_moved, files_moved=files_moved, skipped=skipped)


def os_error(
    error: OSError, path: Path | str, new: Path | str | None = None
) -> OSError:
    """Return ``error`` again, naming ``path``, and ``new`` for a failed step.

    The helper works with open directories and reports an error without a
    path; a message needs one. Building the error from its number gives the
    matching subclass, such as :class:`PermissionError`. A step's old path
    becomes ``filename`` and its new path ``filename2``.
    """
    number = error.errno or errno.EIO
    return OSError(
        number, os.strerror(number), str(path), None, None if new is None else str(new)
    )


def apply_moves(
    *,
    dir_moves: list[tuple[str, str]],
    file_moves: list[tuple[str, str]],
    dest_root: Path,
) -> ReplayResult:
    """Apply directory and file moves to a local ``dest_root`` with atomic renames.

    The plan comes from :func:`plan_replay`; :mod:`irsync.dest_helper`
    carries it out and holds the rules: nothing is overwritten (an existing
    destination is left alone and counted as ``skipped``, which makes a
    rerun after a killed replay safe), and a symlinked directory in the
    backup is never followed.

    Args:
        dir_moves: ``(old, new)`` directory pairs from :class:`irsync.diff.Changes`.
        file_moves: ``(old, new)`` file pairs from :class:`irsync.diff.Changes`.
        dest_root: Root of the destination (backup) tree.

    Returns:
        A :class:`ReplayResult` summarizing the outcome.

    Raises:
        CrossDeviceMoveError: When any planned move would cross filesystems
            on the destination. Raised before any rename runs, so dest is
            left untouched.
        OSError: If a rename fails for another reason; it names the step's
            old and new paths, or the root. The renames before it were made
            and stay.
    """
    plan = plan_replay(dir_moves, file_moves)
    try:
        outcomes = list(
            dest_helper.run_steps(
                os.fsencode(dest_root),
                [os.fsencode(p) for p in plan.checks],
                [(os.fsencode(old), os.fsencode(new)) for old, new in plan.steps],
            )
        )
    except dest_helper.CrossDevice as e:
        raise CrossDeviceMoveError(
            errno.EXDEV,
            f"path {display_name(str(dest_root / plan.checks[e.index]))} is on a "
            f"different filesystem than dest_root {dest_root}",
        ) from e
    except dest_helper.Failed as e:
        old, new = plan.steps[e.index]
        raise os_error(e.error, dest_root / old, dest_root / new) from e
    except dest_helper.RootUnusable as e:
        raise os_error(e.error, dest_root) from e
    return tally(plan, outcomes, str(dest_root))
