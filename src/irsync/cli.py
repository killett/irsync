"""Command-line interface for irsync."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from irsync import __version__


def _build_parser() -> argparse.ArgumentParser:
    """Build the irsync argument parser.

    Returns:
        The parser :func:`main` uses; built separately so tests can inspect
        its help text without running a backup.
    """
    parser = argparse.ArgumentParser(
        prog="irsync",
        description=(
            f'"Intelligent rsync" version {__version__}. A rename-aware Python wrapper around '
            "rsync. Before each backup, irsync compares an inode snapshot of the source tree "
            "against the previous snapshot to detect moves/renames; those moves are replayed "
            "atomically on the backup tree before rsync runs, so renamed multi-GB files are "
            "not retransferred. On a remote destination (host:/path) the replay runs a small "
            "helper over ssh, which needs Python 3.9 or later there. If nothing changed since "
            "the last backup, the backup drive is never accessed."
        ),
    )
    parser.add_argument(
        "source_arg",
        nargs="?",
        type=str,
        help=(
            "Source: a full path, a configured drive id (usually a drive "
            "letter), a configured endpoint name such as '~' for the home "
            "directory or 'mypython' for the Python directory, 'ALL' to back "
            "up every entry in the configured backup order, or an rsync "
            "remote like host:/path. Every shorthand needs a drive config, "
            "and so does a bare path given without a DESTINATION (it must "
            "be checked against the config before it can be treated as a "
            "plain path), except under --snapshot-only, which uses a config "
            "if one exists and otherwise treats the path literally. A path "
            "given together with a DESTINATION never needs one."
        ),
    )
    parser.add_argument(
        "destination_arg",
        nargs="?",
        type=str,
        help=(
            "Destination. Optional when SOURCE is a configured drive id or "
            "endpoint name; in those cases it comes from the drive config."
        ),
    )
    parser.add_argument(
        "--ssh-port", type=int, metavar="PORT", help="SSH port for remote endpoints."
    )
    parser.add_argument(
        "--ssh-key",
        type=str,
        metavar="PATH",
        help="SSH identity file for remote endpoints.",
    )
    parser.add_argument(
        "--no-remote-helper",
        action="store_true",
        help=(
            "For a remote destination, run nothing there but rsync: a moved "
            "entry is deleted on the backup and sent again, and the lists "
            "leave out the default-excluded names. For a remote without "
            "Python 3.9 or whose ssh key allows only rsync."
        ),
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        help=(
            "Drive config file to use instead of the discovered one "
            "($DRIVECFG_CONFIG, then $XDG_CONFIG_HOME/drivecfg/drives.toml)."
        ),
    )
    parser.add_argument(
        "--no-exclude",
        action="store_true",
        help=(
            "Do not apply the default exclude list (.Trash-*, .cache, "
            "unfinished_downloads). Runs rsync even when nothing changed on "
            "the source, since runs with the excludes never copied those."
        ),
    )
    parser.add_argument(
        "--allow-unmounted",
        action="store_true",
        help=(
            "Proceed even when a drive under the media base directory is not "
            "mounted. Without this, irsync refuses, because an unmounted drive "
            "looks like an empty tree and would wipe its own backup."
        ),
    )
    parser.add_argument(
        "--require-mount",
        action="store_true",
        help=(
            "Apply the mountpoint check to endpoints outside the media base "
            "directory too."
        ),
    )
    parser.add_argument(
        "--allow-nonempty-dest",
        action="store_true",
        help=(
            "Allow a first backup (no prior snapshot) into a destination that "
            "already contains files. Without this, irsync refuses, because "
            "rsync --delete-before would remove them."
        ),
    )
    parser.add_argument(
        "--allow-empty-source",
        action="store_true",
        help=(
            "Allow a backup with no prior snapshot to proceed even though the "
            "source is empty. Without this, irsync refuses, because an empty "
            "source with no baseline is the signature of an unmounted or "
            "mistyped source, and rsync --delete-before would erase the "
            "destination."
        ),
    )
    parser.add_argument(
        "-y", "--yes", action="store_true", help="Skip the confirmation prompt."
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Run rsync even when the source snapshot shows no changes.",
    )
    parser.add_argument(
        "--allow-massive-delete",
        action="store_true",
        help=(
            "Bypass the refusal when the diff would delete more than half of "
            "the previously-recorded entries."
        ),
    )
    parser.add_argument(
        "--no-snapshot",
        action="store_true",
        help="Skip the snapshot/diff/replay layer and run rsync directly against the source and destination.",
    )
    parser.add_argument(
        "--snapshot-only",
        action="store_true",
        help="Take a snapshot of SOURCE, write it next to the source, and exit. No backup.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be moved and rsync's --dry-run output, but apply nothing.",
    )
    parser.add_argument(
        "-d", "--debug", action="store_true", help="Enable debug logging."
    )
    parser.add_argument(
        "-v", "--version", action="version", version=f"%(prog)s {__version__}"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns the process exit code.

    Args:
        argv: Arguments to parse; defaults to ``sys.argv[1:]``.

    Returns:
        0 on success or when only help was shown;
        :data:`~irsync.backup.EXIT_REFUSED` (2) for a refused
        invocation; :data:`~irsync.backup.EXIT_LOCK_HELD` (75) when another
        run holds the lock; :data:`~irsync.backup.EXIT_ABORTED` (130) when
        the user declines; 1 when an ``ALL`` run had a failing drive;
        otherwise rsync's own exit code.

    Raises:
        SystemExit: From argparse, for ``--help``, ``--version`` and invalid
            flags, and from :func:`main`'s own ``parser.error`` calls for
            rejected flag combinations (e.g. ``--force`` with
            ``--no-snapshot``, or ``ALL`` with a destination); all but
            help/version exit 2.
    """
    from irsync.backup import EXIT_REFUSED, run_all_backups, run_backup
    from irsync.options import ALL_ARG, Options, needs_drive_config

    parser = _build_parser()

    if argv is None:
        argv = sys.argv[1:]

    if not argv:
        parser.print_help()
        return 0

    args = parser.parse_args(argv)

    if args.ssh_port is not None and not (1 <= args.ssh_port <= 65535):
        parser.error("--ssh-port must be in 1..65535")
    if args.ssh_key is not None and not Path(args.ssh_key).expanduser().is_file():
        parser.error(f"--ssh-key file does not exist: {args.ssh_key}")
    # NEW-M2 (5th-pass). --force only takes effect inside the snapshot diff
    # branch (the no-changes short-circuit). Combined with --no-snapshot it
    # does nothing; reject upfront so the user notices rather than running
    # with one of their flags silently ignored. --allow-massive-delete has
    # its own, identical conflict check just below.
    if args.force and args.no_snapshot:
        parser.error(
            "--force has no effect with --no-snapshot (the snapshot diff is "
            "what --force overrides). Drop one of --force or --no-snapshot."
        )
    if args.allow_massive_delete and args.no_snapshot:
        parser.error(
            "--allow-massive-delete has no effect with --no-snapshot (the "
            "snapshot diff is what it overrides). Drop one of them."
        )

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    if not args.source_arg:
        parser.print_help()
        return 0

    from irsync.preflight import (
        EndpointNotMounted,
        RsyncUnavailable,
        UnsafeDestination,
    )

    # The config is loaded lazily, and only when the arguments actually need
    # it: `irsync SRC DEST` on plain paths must keep working on a machine that
    # has no drives.toml, so it must not even attempt discovery. Everything
    # that cannot be resolved without a config fails closed instead.
    #
    # --snapshot-only sits between the two. It takes no destination, so its
    # source could equally be a configured name or an ordinary directory, and
    # only the config can say which. So consult the config when there is one
    # (resolve_source prefers a configured name), but treat a config that is
    # simply absent as "there is no configured name", not as a refusal — any
    # OTHER config error (unreadable, malformed, invalid) still refuses, since
    # silently ignoring a broken config is how a run ends up somewhere the
    # user did not intend.
    required = needs_drive_config(
        args.source_arg, args.destination_arg, snapshot_only=args.snapshot_only
    )
    optional = (
        not required
        and args.snapshot_only
        and not args.destination_arg
        and bool(args.source_arg.strip())
    )
    if args.config or required or optional:
        from drivecfg import ConfigError, ConfigNotFoundError, load_config

        # ENV_VAR is not re-exported from the package root, so take it from
        # the module that owns it rather than hardcoding the variable name.
        from drivecfg.discovery import ENV_VAR

        # "Not found" is only tolerable when it was *discovery* that came up
        # empty. A config named explicitly (--config, or $DRIVECFG_CONFIG)
        # that isn't there is a typo, and quietly carrying on would run
        # against a different layout than the one the user named.
        #
        # Presence, not truthiness: drivecfg treats a set-but-EMPTY
        # DRIVECFG_CONFIG as a broken explicit path (it is what a shell
        # template interpolating an unset variable produces) and refuses it.
        # Stripping the value before asking would make irsync disagree,
        # swallow that refusal, and fall back to a literal path.
        explicit = args.config is not None or ENV_VAR in os.environ
        try:
            options = Options.from_drive_config(load_config(args.config))
        except ConfigNotFoundError as exc:
            if explicit or required:
                logging.error("%s", exc)
                return EXIT_REFUSED
            options = Options.without_drive_config()
        except ConfigError as exc:
            logging.error("%s", exc)
            return EXIT_REFUSED
    else:
        options = Options.without_drive_config()

    try:
        if args.source_arg.strip().upper() == ALL_ARG:
            if args.destination_arg:
                parser.error("Destination is not allowed when SOURCE is 'ALL'.")
            return run_all_backups(options=options, args=args)
        return run_backup(
            source_arg=args.source_arg,
            destination_arg=args.destination_arg,
            options=options,
            args=args,
        )
    except (
        EndpointNotMounted,
        UnsafeDestination,
        RsyncUnavailable,
        FileNotFoundError,
        NotADirectoryError,
        PermissionError,
        ValueError,
    ) as e:
        logging.error("%s", e)
        return EXIT_REFUSED
