# irsync — architecture & design

This is the durable architecture-and-design reference for `irsync`. It stands
alone as the canonical description of the design.

## Overview

`irsync` is a rename-aware Python wrapper around `rsync`, living at
`src/irsync/`. It exists to solve a specific pain point with the user's previous
tool, `srsync` (a thin `rsync --delete-before` wrapper): when files were renamed or moved
on the source drive, plain rsync would **delete-and-retransfer** the data
instead of just renaming the file on the destination. On multi-TB drives that is
brutally expensive.

`irsync` adds an **inode-snapshot diff layer** in front of rsync. On each run it
snapshots the source tree's per-inode metadata
`(dev, ino, type, nlink, size, mtime_ns, btime_ns, path)`, diffs that against the
previous snapshot stored at `<src>/.irsync_snapshot.jsonl`, and **replays the
detected moves on the dest tree with renames before invoking rsync**, on a
local backup in the same process and on a remote one through a helper run over
ssh. rsync then only has to move new/changed bytes, not re-copy renamed files.

## Algorithm / data flow

A single run proceeds as follows:

1. **Snapshot the source tree.** `snapshot_tree` walks the source (iterative,
   `lstat`-based, cross-device aware) and records one `Row` per inode.
2. **Diff against the baseline.** The new snapshot is diffed against
   `<src>/.irsync_snapshot.jsonl` (the previous snapshot) via `compute_changes`,
   producing a `Changes` dataclass of dir moves, file moves, modifications,
   creations, and deletions. Rows under a path rsync's exclude list skips are
   dropped from both snapshots first, so the diff covers exactly what rsync
   transfers (AD-32).
   A baseline row under a default-excluded name is a hint: the backup is
   asked what it holds there before the diff (AD-36), a remote one through
   the helper (AD-39). A remote destination run with `--no-remote-helper`
   cannot be asked, and its diff reports no moves (AD-37).
3. **Replay detected moves on the dest.** The renames are planned locally
   (`plan_replay`) and carried out on the dest tree by `dest_helper` (nothing
   overwritten: the kernel refuses where Linux has `renameat2` and the
   filesystem takes its no-replace flag, everywhere else the helper looks
   first; no symlinked directory followed; a cross-filesystem check before the
   first rename; AD-40) **before** rsync runs, so rsync sees files
   already in their new locations.
   The orchestrator reaches it through `Destination.replay` (AD-38): in this
   process for a local destination, over ssh for a remote one (AD-39). When
   the diff has moves, a remote destination is first asked whether it can
   replay them, before the preview lists any (AD-41).
4. **Invoke rsync.** rsync transfers the remaining new/changed content, with the
   three reserved-namespace files anchored-excluded.
5. **Persist a fresh snapshot.** After a successful rsync, the new snapshot is
   written to `<dest>/.irsync_snapshot.jsonl` **first**, then to
   `<src>/.irsync_snapshot.jsonl` (dest-first ordering — see AD-15).

**No-change runs never touch the backup drive.** If the diff detects no source
changes at all, the run short-circuits before any dest access. This invariant is
AD-2, and AD-22 closed a pass-10 hole (early dest tempfile cleanup) that was
secretly waking the backup drive on every run. The one exception is a
`--no-exclude` run, which always reaches rsync (AD-35).
Looking at the backup (AD-36) happens only on a run that reaches it anyway,
and a run with nothing to do starts no ssh to a remote one.

## Package layout

### `src/irsync/`

| Module | Responsibility |
|---|---|
| `__init__.py` | `__version__` |
| `__main__.py` | `python -m irsync` entry; calls `cli.main()` |
| `cli.py` | `_build_parser` (argparse: positional `SOURCE` / `DESTINATION`, the safety overrides `--allow-unmounted`, `--require-mount`, `--allow-nonempty-dest`, `--allow-empty-source`, `--allow-massive-delete`, `--force`, the modes `--no-snapshot`, `--snapshot-only`, `--dry-run`, `--yes`, and `--config`, `--ssh-port`, `--ssh-key`, `--no-remote-helper`, `--no-exclude`, `--debug`, `--version`) and `main`. Rejects `--force` + `--no-snapshot` and `--allow-massive-delete` + `--no-snapshot` at parse time (each flag is a no-op there), and a bad `--ssh-port` / `--ssh-key`. Loads the drive config lazily: only when `needs_drive_config` says the arguments need one, or `--config` is given, or the run is `--snapshot-only` with no destination (the config is consulted in case it names the source, and a discovery that finds none is tolerated); once a load is attempted, a config the arguments require that discovery cannot find, a missing explicit config (`--config`, `$DRIVECFG_CONFIG`) and any broken config are all refused with exit 2, and a plain `irsync SRC DEST` never attempts discovery. Dispatches `ALL` to `run_all_backups`, anything else to `run_backup`, and turns the refusal exceptions into exit 2 |
| `options.py` | `Options` dataclass (`base_dir`, the mount-gate root, defaulting to `/media/<home-directory name>`; `drive_config`; `exclude_dirs`, defaulting to `.Trash-*`, `.cache`, `unfinished_downloads`; `max_errors`). The layout is never hardcoded: drive ids, named endpoints and the `ALL` order come from a `drivecfg.DriveConfig` via `Options.from_drive_config` (`Options.all_backups` is its `backup_order`), or `Options.without_drive_config` for a plain-path run. `ALL_ARG`; `needs_drive_config` (decides from the argument text alone whether a config is required); `resolve_source` (a source with no destination, for `--snapshot-only`: a configured name wins, otherwise a literal directory); `resolve_endpoints` maps raw CLI args to an `Endpoints` `(source, dest, source_is_remote, dest_is_remote)` and refuses a remote endpoint whose user or host begins with `-` (`paths.check_remote`, AD-39). Every shorthand fails closed with `ValueError` when no loaded config defines it |
| `paths.py` | `is_rsync_remote`, `split_remote` (`[user@]host` and the path as typed), `rsync_userhost` (the user and host rsync itself reads from an endpoint, or None where it reads a local path), `check_remote` (refuses a user or host that ssh would read as an option, and an endpoint rsync reads as a local path), `ensure_local_dir`, `with_trailing_slash` |
| `ssh.py` | How irsync starts ssh, in one place: `ssh_program` (`ssh` with the user's `-p` and `-i`, nothing else) and `rsync_rsh` (the same as the string for rsync's `-e`), so rsync's connection and the helper's cannot differ (AD-39) |
| `display.py` | `display_name`: renders a file name or path so it is safe to print and unambiguous, escaping undecodable bytes, controls, format and separator characters, and backslashes (AD-34) |
| `snapshot.py` | `snapshot_tree` (iterative walk, `lstat`-based, xdev-aware; raises `FileNotFoundError` / `NotADirectoryError` for a bad root); `Row` TypedDict `(dev, ino, type, nlink, size, mtime_ns, btime_ns, path)` and `Header`; `RowType` / `ROW_TYPES`, the one definition of the row type tags (`f`, `d`, `l`, `o`), used by row validation and by the diff; `write_snapshot`/`read_snapshot` (provenance header + row validation, streaming read, `surrogateescape` encoding; `read_snapshot` still parses the legacy headerless format, whose writer `write_jsonl` and reader `read_jsonl` were removed unused in the 2026-08-01 hygiene pass); shared `_validate_row` helper; `SnapshotMismatch` (the header names a different source root) and `SnapshotCorrupt` (a `ValueError` subclass: a path that is not a regular file, no rows, a malformed or non-object line, a missing key, an unknown type tag, a wrongly typed value, or a malformed path — the whole snapshot is refused rather than partially trusted); reserved-namespace constants `SNAPSHOT_FILENAME = ".irsync_snapshot.jsonl"`, `LOCKFILE_NAME = ".irsync.lock"`, `SNAPSHOT_TEMPFILE_PREFIX = ".irsync-snap-"` and `is_reserved_root_name`, the predicate over them that the snapshot walk and `preflight.py` share |
| `statx.py` | ctypes wrapper around Linux `statx(2)` for `btime_ns`; returns `-1` when unavailable (non-Linux, no statx, FS without btime, dangling path) so the caller falls back to the size+mtime gate |
| `diff.py` | `NodeInfo`, `index_by_inode`, `compute_moves` (returns `(dir_moves, file_moves, consumed_keys)`), `prune_redundant_dir_moves`, `plan_directory_moves` (cycle-safe via random temp suffix), `Changes` dataclass `(dir_moves, file_moves, modified, created, deleted)`, `compute_changes` (public API). Move gate: require size + `mtime_ns` match; if both sides have `btime_ns >= 0`, also require `btime_ns` match. `created`/`deleted` filter includes types `l` and `o`; type-change at same path is emitted as both deleted+created. `same_file` is the one identity check (AD-3, AD-13), shared with `baseline.py`; `compute_changes(detect_moves=False)` reports a path change as deleted and created (AD-37). |
| `replay.py` | The planning, which is pure: `plan_replay(dir_moves, file_moves) -> ReplayPlan` (the paths to check, then the renames in order: directories first, by way of temporary names for a cycle, then files with each old path rewritten for a renamed parent) and `tally` (counts and logs how the steps ended, as a `ReplayResult`). `apply_moves(dir_moves, file_moves, dest_root)` plans and has `dest_helper.run_steps` carry the plan out on a local root, turning its errors into `CrossDeviceMoveError` and path-naming `OSError`s (`os_error`) |
| `dest_helper.py` | Every filesystem operation irsync performs on a backup (AD-40): `look` and `run_steps`, on paths as bytes, opening each directory relative to the one before with `O_NOFOLLOW`, renaming with `renameat2(RENAME_NOREPLACE)` where the kernel has it; `serve` reads one request and writes one reply. Standard library only, nothing imported from irsync, runs on Python 3.9 (`MIN_PYTHON`): a local destination calls it in this process and a remote one is sent its source |
| `remote.py` | Reaching a remote backup (AD-39): `REMOTE_COMMAND` (the one constant a remote shell parses), `preamble` and `program` (what precedes every request on standard input), `encode_request`, `helper_command` (ssh's argument list), `call` (starts ssh in its own session, feeds it, checks the reply line by line against the grammar and stops at the first that fails), `Reply`, and the failures `HelperUnavailable`, `Unreachable` and `NotUnderstood` (all `RemoteFailure`) |
| `destination.py` | What irsync may ask of a backup (AD-38): the `Destination` protocol (`ready()`, `look(paths)`, `replay(dir_moves, file_moves)`); `LocalDestination` (through `dest_helper` in this process; `look` never follows a symlinked directory below the root, examines a missing folder once, and touches nothing for no paths; `replay` through `apply_moves`); `RemoteDestination` (the same answers and the same plan through `remote.call`, one ssh per call that needs the remote, none for nothing to ask or rename; a `hello` for `ready()` unless a look already proved the helper); `Seen` (type, size, mtime of one entry); `DestinationUnreadable` (a lookup failed for a reason other than absence) |
| `baseline.py` | What a baseline may say about the backup under the default-excluded names (AD-36), with no I/O: `split_hints`, `holds` (rsync's quick check: size and whole-second mtime), `checked_rows` (hints replaced by what the destination holds), `moved_out_candidates` (the hints a run with the excludes asks about) |
| `interrupts.py` | `termination_interrupts`, a context manager: inside it the first SIGTERM or SIGHUP raises `KeyboardInterrupt`, so the clean-up that ends a child in its own session runs (AD-16), and later ones are dropped so that they cannot stop that clean-up; a SIGHUP that is already ignored (`nohup`) stays ignored; nothing installed off the main thread, previous handlers put back. `signals_kept_from_new_threads`, a context manager: threads started inside it have SIGTERM, SIGHUP and SIGINT blocked, so the kernel hands each to the main thread |
| `rsync_runner.py` | `build_rsync_command` (anchored excludes for the three reserved-namespace files; `-e` from `ssh.rsync_rsh`), `exclude_matcher` (the same exclude list as a path predicate, so the diff leaves out what rsync skips; AD-32), `run_dry_run`, `run_real_sync` (streams stderr live; `start_new_session=True`; routes cancellation through `os.killpg(getpgid(pid), SIGTERM/SIGKILL)` so ssh children die with rsync; runs inside `termination_interrupts`, so SIGTERM and SIGHUP raise `KeyboardInterrupt` so cleanup fires on cron timeout) |
| `backup.py` | Orchestrator: `run_backup` checks that rsync is available (unless `--snapshot-only`), resolves endpoints, runs the mount gates (AD-24, AD-29), acquires `_source_lock` for a local source (AD-8), and dispatches `_run_backup_for_endpoints` / `_run_snapshot_only`; `_run_backup_for_endpoints` runs the snapshot, diff, replay, rsync, persist pipeline and hosts the refusal guards — a corrupt snapshot (`SnapshotCorrupt`, refused per drive with exit 2 — AD-4), the catastrophic-delete ratio (AD-6, `CATASTROPHIC_DELETE_RATIO`), a non-empty destination with no baseline (AD-25), and an empty source with no baseline (AD-28) — skips the no-change short-circuit under `--no-exclude` and opens that run's preview with a note (AD-35), and hands `--no-snapshot` or a remote source to `_run_rsync_only`, which always runs the dry-run (so `--no-snapshot --yes` prints to stdout for cron auditability) and honors `--dry-run` (AD-30). Exit codes `EXIT_REFUSED` (2), `EXIT_LOCK_HELD` (75), `EXIT_ABORTED` (130). Previews: `_emit_preview` is the one place that pages when interactive and prints under `--yes` (AD-7), with `_show_preview` / `_format_preview` for a `Changes`, `_format_first_run_preview`, `_dry_run_preview`, and `_page_output` (`less` with `start_new_session=True`); `_confirm_or_abort`. Also `_atomic_write_snapshot` (fsyncs tempfile before `os.replace`), `_persist_snapshots` (dest first, then src — AD-15), `_cleanup_orphan_tempfiles` (scans both src and dest; dest call deferred until `apply_moves` — AD-22), and `run_all_backups` (an unmounted source is a skip; a failing drive, including one refused by a guard such as a corrupt snapshot, counts as one error and the batch carries on, until `max_errors` errors stop it; any other exception from one drive is logged with its traceback and counted the same way, except `RsyncUnavailable` — AD-33). Catches `CrossDeviceMoveError` around the replay. `_plan_changes` builds the diff's inputs: it asks the destination about baseline rows under the default-excluded names (AD-36) and, for a remote destination run with `--no-remote-helper`, turns moves into deletions and creations (AD-37). A remote destination is otherwise a `RemoteDestination`: before the preview its `ready()` is called when the diff has moves, and `_refuse_not_ready` words the three refusals (AD-41); a replay that does not finish stops the run before rsync. |
| `preflight.py` | Identity checks that run before irsync writes anything: `mount_gate_root` and `check_mounted` (the mountpoint gate under `base_dir`, with a `role` that raises `SourceNotMounted` or `DestinationNotMounted`, both subclasses of `EndpointNotMounted`; remotes and `base_dir` itself are exempt — AD-24, AD-29); `top_level_names` (a root's names, irsync's own left out); `foreign_dest_entries` (destination-root entries that are not irsync's own, `UnsafeDestination` when the destination cannot be listed — AD-25); `split_top_level` / `TopLevelSplit` (a destination's top-level names grouped as kept by rsync's excludes, also on the source, or deleted by a real run — AD-25); `source_root_is_empty` and `fresh_snapshot_is_empty` (the empty-source guard on the `--no-snapshot` and snapshot paths — AD-28); `check_rsync_available` (`RsyncUnavailable`). Reserved-name filtering goes through `snapshot.is_reserved_root_name` |

### `tests/`

| File | Contents |
|---|---|
| `conftest.py` | Shared fixtures and helpers: `make_tree` (random trees with unique file sizes), `make_options` (factory building `Options` from a tmp_path-rooted drive config), `basic_options` (that factory's defaults), `write_drive_config` (writes a `drives.toml` of invented drive ids under a root), `cli_args` (the argparse `Namespace` the orchestrator expects, with overrides), `subprocess_pythonpath` (the `PYTHONPATH` a `python -m irsync` subprocess needs), `tree_signature`, `inode_for`; the invented ids `DRIVE_IDS`, `SOURCE_DRIVE`, `BACKUP_DRIVE`. `remote_host` puts a stand-in `ssh` first on `PATH` so that `host:/path` reaches this machine, with a `python3` for the helper, and skips where rsync cannot be driven that way; `remote_python` replaces that `python3` (a remote without Python, one that prints at login); `ssh_calls` lists what the stand-in was asked to run. `HELPER_PYTHON` is the interpreter that plays the remote's `python3`, from `IRSYNC_TEST_HELPER_PYTHON` (a 3.9 in CI's `helper-floor` job). |
| `test_paths.py` | path-helper coverage, incl. `split_remote` and `check_remote`: a user or host beginning with `-` is refused in the reading irsync's own ssh is given (before the first colon) and in rsync's (a host in brackets, an `rsync://` URL in any letter case, the user at the last `@`), legitimate spellings stay accepted, an endpoint with a stray `[` that rsync reads as a local path is refused, and the rule and `rsync_userhost` are compared with what the real rsync hands a stand-in `ssh`, or with its starting none |
| `test_ssh.py` | `ssh_program` and `rsync_rsh`: the user's port and key and nothing else, the string rsync splits back into the same arguments, and `build_rsync_command` using it |
| `test_display.py` | `display_name`: undecodable bytes, ASCII and other controls, format and separator characters, backslash doubling, ordinary names unchanged |
| `test_snapshot.py` | snapshot round-trip (incl. `SnapshotCorrupt` for malformed or non-object lines, missing keys and invalid types, a file with no rows, wrongly typed values, paths irsync could not have written, a snapshot path that is a directory or FIFO; dotted names still valid; non-UTF-8 round-trip, streaming read, depth-1500 walk) |
| `test_diff.py` | diff/move detection (incl. symlink add/delete/replace, NFS-sim via real `snapshot_tree` + forged row, real rename, type-"o" add/delete, type-change at same path, real-syscall kernel inode reuse — skips where btime collapses to mtime) |
| `test_replay.py` | `apply_moves` behavior (incl. moves through a symlinked directory skipped, a symlinked destination root still replayed, a failed step naming its old and new paths, the cross-device refusal's path escaped), `plan_replay` and `tally` (the names in its log lines escaped), and the four faults the helper fixed, each failing on the code before it: a folder swapped for a symlink during the replay, a file where a parent should be, a renamed symlink to another filesystem, a stale symlinked folder to another filesystem |
| `test_dest_helper.py` | The helper's rules on real trees (AD-40): `look` (order, absence, symlinked folders at the root and inside a real one, a folder that can be searched but not listed, bad paths, one lookup for a missing folder and nothing hidden beside it, one walk per folder, three descriptors at most, none left open) and `run_steps` (every outcome and their order, nothing overwritten by the kernel or by the fallback, the fallback when `renameat2` answers `EINVAL` or `ENOSYS`, a link put in place after the walk or where a parent is being made, a source that vanishes, the cross-filesystem check through `_device` and `serve`'s `xdev` reply, a failing step) |
| `test_helper_wire.py` | The helper as a remote runs it, by starting `HELPER_PYTHON` with the loader and crafted bytes: each request and its reply, names as bytes, the root as typed (relative, `~`), a request cut short at every byte and malformed ones changing nothing, the remote command through each login shell installed (sh, bash, dash, zsh, fish, tcsh), a module planted where the command starts, a Python too old, and the helper standing alone (parses as 3.9, imports only the standard library, uses only the pinned `os` calls) |
| `test_remote.py` | `helper_command`; the reply grammar (`read_reply`: every line, lines outside it, too many items, an over-long line left unread, a number too large to be an errno, output that ends early); `call` against the real helper and against fake remotes: ssh that cannot be started, no Python, the remote's last error line cut and escaped and only the tail of its error output kept, a Python too old, ssh failing, a whole reply before a bad exit, text before the first line escaped, a reply that ends early, bytes that never make a line (what a key whose forced command is `rsync --server` sends), a remote that never stops talking, one that never reads; no ssh started when what is sent cannot be built, the signals still with their earlier handlers while it is built, and ssh ended when `call` fails right after starting it; SIGTERM or SIGHUP during `call` ending the helper's ssh (in a child process), a second signal not stopping that, the two threads started with the signals blocked, an ignored SIGHUP staying ignored, and the previous handler put back however `call` ends, and `call` off the main thread |
| `test_destination.py` | `LocalDestination` on real files: types, absence, a missing root, a symlinked folder not followed, a symlinked root followed, an unreadable folder, no access for no paths, one lookup for a missing folder, paths asked folder by folder, replay. `RemoteDestination` through the stand-in ssh: the same answers and the same replay as a local destination, a relative root, an unreadable folder or root naming the remote path, no ssh for nothing to do, `ready()` connecting once, a remote without Python, endpoints the helper cannot serve (a host in brackets among them, also one whose brackets hold the user), a bracket or an `@` in the path still served; and crafted replies mapped to what a local destination raises (a failed step naming both paths, the cross-device path escaped) |
| `test_baseline.py` | `split_hints`, `holds` (both edges of the whole second), the 2026-11-25 design's section 1 table through `compute_changes`, `moved_out_candidates`, and the invariant that a run with the excludes lists nothing under an excluded name |
| `test_excluded_names.py` | end to end with the real rsync and a local destination (AD-36): the reproduced cases 1 to 4, folders moved out, the whole-second rule against rsync itself, a backup that cannot be read, the note, and no lookup without a file moved out |
| `test_remote_destination.py` | end to end to a remote destination through `remote_host`. With the helper (AD-39): a renamed folder and a moved file renamed on the remote with their inodes kept, the helper using the user's port and key, a large rename replayed, `--no-exclude` listing what the remote holds, a file moved out of an excluded folder renamed, no ssh for a run with nothing to do, only rsync for a run without moves, `--dry-run`, relative and `~/` destinations. Not ready (AD-41): no Python (with a move, and under `--no-exclude`), unreachable, a shell that prints at login, a replay that does not finish (the helper gone, the connection lost, a reply not the helper's), a step that fails on the remote. With `--no-remote-helper` (AD-37): moves listed as deleted and created, the note and the warning, the >50% guard and its added sentence, `--no-exclude` leaving the excluded names out of the lists. A host that looks like an option refused before any process starts |
| `test_interrupts.py` | `termination_interrupts` in this process: only the first of two signals interrupts (each pair of SIGTERM and SIGHUP), each block anew, the handlers before put back after an interrupt, after one raised just before or just after either install, and after one raised while the other is put back, nothing installed off the main thread; `signals_kept_from_new_threads`: a thread started inside has the three signals blocked, one started after has not, the caller's mask unchanged, a signal the caller had blocked itself still blocked, the mask put back when an interrupt is raised as the signals are blocked |
| `test_rsync_runner.py` | rsync invocation + subprocess isolation (incl. `start_new_session`, KeyboardInterrupt-during-stream, killpg-on-cancel, SIGTERM handler installed/restored/raises, a real SIGTERM or SIGHUP to a process inside `run_real_sync` ending a stand-in rsync, a second SIGHUP during that not leaving one that ignores SIGTERM), and `exclude_matcher` checked against what real rsync copies |
| `test_options.py` | config-backed endpoint resolution (drive ids and named endpoints from an invented-id `drivecfg` config, plain paths, remotes), `Options` without a config, `all_backups` from `backup_order`, `needs_drive_config`'s rules, `resolve_source` |
| `test_preflight.py` | pre-flight identity checks: `mount_gate_root`, `check_mounted` (exemptions, `role`-specific exceptions), `foreign_dest_entries`, `split_top_level` (exclude-first grouping, `--no-exclude`, exact name matching), `source_root_is_empty`, `fresh_snapshot_is_empty`, `check_rsync_available` |
| `test_cli.py` | end-to-end `python -m irsync` runs plus in-process `main` calls: flag validation (incl. parse-time rejection of `--force --no-snapshot` and `--allow-massive-delete --no-snapshot`), lazy config loading (no config for plain paths, `--config`, `--snapshot-only` fallbacks, broken-config refusals), and help text |
| `test_main.py` | `python -m irsync` exit-code propagation: a stubbed `main` return value becomes the process exit status, and an unstubbed held-lock run exits 75 |
| `test_backup.py` | orchestrator coverage (incl. persist ordering, dest orphan cleanup, pager session detachment, dest-untouched-on-no-change, fsync-before-replace ordering, a corrupt snapshot refusing only its own drive, a snapshot path outside the tree refused with files outside the backup untouched, a source symlink replaced by a directory writing nothing outside the backup, an `ALL` run surviving a bad snapshot or an unexpected per-drive error while missing rsync still stops it, excluded paths left out of the diff: trash moves, restores, an emptied trash, `--no-exclude`; `--no-exclude` reaching rsync on an unchanged source, its preview note, and the short-circuit kept for an empty exclude list; a file replaced by a folder of the same name with a file moved into it; a failed local replay step refused naming both paths; `--no-remote-helper` leaving a local destination's replay alone) |
| `test_integration.py` | 4 end-to-end tests: umbrella exercising every reproducible bug from passes 1-7 + symlink add/delete + 8 random fuzz moves; cross-device refusal via real preflight; isolated H1 symlink add/delete regression net; `--no-snapshot --yes` audit-trail invariant. Pickers use the 10-attempt no-op retry loops from `make_random_moves.py` |

Total: 822 tests with the replay over ssh (design of 2026-11-28) and the fixes
of its final review; 520 on 2026-11-26, 432 on 2026-11-23, 425 on 2026-11-22,
381 on 2026-10-19, 337 at the 2026-10-18 hygiene pass, 168 at the pass-10
migration. Some skip by design: the kernel inode-reuse btime test where btime
collapses to mtime (e.g. tmpfs), and one test per login shell that is not
installed (zsh, fish and tcsh on a plain Linux machine), so such a run reports
818 passed, 4 skipped, or 819 passed, 3 skipped when the inode-reuse test runs.

## Architectural decisions

The AD numbers below are **stable anchors** referenced throughout the project's
history; they are preserved exactly.

### 1. Unified replacement for srsync, not a wrapper or pre-step

irsync subsumes srsync entirely; it is a standalone package with no dependency
on the original `srsync` script. Everything the tool needs lives under
`src/irsync/`.

### 2. Source-side snapshot is the source of truth; dest-side is a recovery aid

The diff baseline is always `<src>/.irsync_snapshot.jsonl`. When a backup
completes successfully a copy is written to `<dest>/.irsync_snapshot.jsonl` too,
but that copy is never read by the algorithm. It exists so that if the source
drive dies and the user restores from backup, they get the snapshot back
automatically. Rationale: this lets the cheap "anything changed?" check work
without spinning up the backup drive. See AD-22 for the pass-10 closure of a
hole that was secretly violating this invariant.
Since AD-36 the backup's own files can be examined before the preview (an
`lstat` of paths under the default-excluded names), but only on a run that
reaches the backup anyway.

### 3. Inode-based move detection only; no content hashing

An inode is treated as a "move" only when:

- It has exactly one path on each side (no hardlinks).
- The paths differ.
- `size` matches **and** `mtime_ns` matches (defends against inode reuse).
- If both sides have `btime_ns >= 0`, `btime_ns` must also match (the NFS
  inode-reuse defense, pass 6).
- It is not a symlink (default; `include_symlinks=False`).
- The type did not change between snapshots.

Rejected alternative: content hashing (rclone-style `--track-renames`). Hashing
every file on multi-TB drives defeats the whole optimization. Inode + size +
mtime + btime is the right balance for the user's use case (single drive per
backup pair, ext4/btrfs).

### 4. Provenance header on snapshots

Every snapshot file starts with a JSONL header line:

```json
{"_meta": {"source_root": "/abs/resolved/path", "irsync_version": "0.1.0", "created_at_utc": "..."}}
```

On read, `read_snapshot` validates that `source_root` matches the current source
root. If it does not (user copied a snapshot from another tree, restored from
elsewhere, or mounted the drive at a different point), `SnapshotMismatch` is
raised and the orchestrator treats the run as a first backup — a line of defense
against using the wrong baseline. `read_snapshot` also validates that
each row's `type` is one of `("f", "d", "l", "o")`; a corrupted row with an
unknown type — or any line that is not valid JSON, is not a JSON object, or
lacks a required key — raises `SnapshotCorrupt` instead of being silently
dropped, and the orchestrator refuses that run (exit 2; an `ALL` batch counts
it as one drive's error and moves on, until `max_errors` errors stop the
batch). The corrupt file is left in place for inspection. Validation lives in
a `_validate_row(obj, file, lineno)` helper applied to every row on both the
headered and the legacy headerless branch; the reader streams line by line and
reports **actual file line numbers** so `sed -n <N>p <file>` lands on the bad
row. A file with no rows at all (zero-length, blank, or a header alone) also
raises `SnapshotCorrupt`: every snapshot irsync writes has at least the root
row (`path == "."`), and an empty baseline would otherwise skip the
destination gate (AD-25), the empty-source guard (AD-28) and the >50% guard
(AD-6): a 2026-10-18 probe showed rsync then deleting the destination.

Rows are also checked for what `snapshot_tree` could have written (fixed
2026-10-19). Every integer field must hold a JSON integer (`true`/`false`
are refused, though Python loads them as `int`), and `path` must be a string
that is either `"."` or a normalized relative path: not absolute, no empty,
`.` or `..` component, no NUL. A wrongly typed value used to crash the diff
with a `TypeError` or `AttributeError` that aborted an `ALL` batch, or was
diffed as if valid. The path rule is half of the containment guarantee that
`apply_moves` relies on (AD-9): a row naming `../outside/x`, or its absolute path, with the
inode of a real source file made replay move that file from outside the
backup into it. Before opening the file, `read_snapshot` also refuses a
snapshot path that is not a regular file, since a directory raised
`IsADirectoryError` and a FIFO blocked `open()` forever. The checks add about
a second of CPU per million rows, against roughly ten seconds to parse them.

### 5. Reserved-namespace pattern at the source root

Three filenames at the root of the source tree are owned by irsync and excluded
from both `snapshot_tree` and rsync transfer. **All three excludes are anchored
with a leading `/`** so subdirectory files that happen to share these names ARE
backed up:

| File / pattern | Lives where | Excluded from |
|---|---|---|
| `.irsync_snapshot.jsonl` | source root **and** dest root | `snapshot_tree` (root only); rsync (anchored) |
| `.irsync.lock` | source root only | `snapshot_tree` (root only); rsync (anchored) |
| `.irsync-snap-*` | source root **and** dest root (orphan tempfiles; dest added in pass 8) | `snapshot_tree` (root only); rsync (anchored); also actively cleaned up at startup at both roots, with **dest cleanup deferred per AD-22** |

This pattern is critical: **if you add another irsync internal file at the
source root, it MUST be added to BOTH `snapshot.py` (the walk-time skip) AND
`rsync_runner.py` (the rsync exclude), with the leading-slash anchor.** Don't
repeat the H1 mistake. (Bug IDs like H1 / NEW-H3 / F-numbers refer to fixes
catalogued in Appendix A.)

### 6. Sanity-threshold for catastrophic diffs

`backup.py` refuses to proceed when `len(deleted) / len(before_rows) > 0.5`
unless `--allow-massive-delete`. This is a last line of defense against snapshot mismatches
that slipped past provenance checks, swapped source/dest arguments, or partial
source-tree availability (e.g., a network mount went stale). The threshold is on
`deleted` only — not `modified` or `created` — because deletions are the
irreversible operation.
`before_rows` is what the diff was computed against: the rows rsync syncs
(AD-32), with rows under a default-excluded name only as far as the backup
holds them (AD-36). On a remote destination run with `--no-remote-helper` a
moved or renamed entry counts as deleted, because rsync deletes it there
(AD-37); with the helper it is replayed and counts nowhere (AD-39).

### 7. Cron-friendly: --yes preserves preview as stdout

`--yes` skips the confirmation prompt **and** switches `_show_preview` from
"page through `less`" to "print to stdout". A cron job running `irsync --yes`
therefore gets the full audit trail (every move, modification, creation,
deletion path) in its log without needing a TTY. The `--no-snapshot` path was
fixed in pass 5 to honor this too. This behavior is load-bearing — don't break
it.

### 8. Lockfile uses fcntl.flock, not file existence

The lock at `<src>/.irsync.lock` is held via
`fcntl.flock(fd, LOCK_EX | LOCK_NB)`. The file itself persists between runs (a
0-byte sentinel); the lock is on the open fd. It is non-blocking by design — a
contended run exits with code 75 (`EX_TEMPFAIL`) immediately rather than
waiting. SIGKILL releases the lock automatically (the kernel closes the fd). The
lock is robust against symlink/hardlink/bind-mount indirection because Linux
flock conflict checks happen at the **inode** level, not the path level: two
processes opening the same file via different paths contend on the same lock
correctly.

### 9. apply_moves is in-process, not a generated script

`irsync.replay.apply_moves` does the renames directly in the same Python
process, atomically via `os.rename`. A **pre-flight check refuses cross-device
moves upfront**: it walks every planned source/dest, stats each against
`dest_root.st_dev`, and raises `CrossDeviceMoveError` before any rename runs.
`backup.py` catches this and returns 2 without persisting the snapshot, so a
corrected re-run still has the right baseline. `apply_moves` skips a move when
the destination already exists, so partially-applied replays from a killed
previous run are idempotent. Two checks keep every rename inside the
destination (fixed 2026-10-19). `read_snapshot` refuses any row path that is
absolute or has a `..` component (AD-4). And `_move_no_clobber` skips a move,
with a warning, when its old or new path runs through a symlinked directory in
the backup, because `os.rename` would follow it out: the backup can still hold
a symlink where the source now has a directory (replacing a symlink with a
real directory and moving a file into it used to write that file where the
symlink pointed), and a tampered snapshot can name one (`link/victim.txt`).
Rsync then transfers the skipped data. Paths are built on the resolved
`dest_root`, so a destination reached through a symlinked mount point still
replays.
The orchestrator reaches it through `LocalDestination.replay` (AD-38).

**Amended 2026-11-28 (AD-40).** `apply_moves` now plans the renames
(`plan_replay`) and `dest_helper.run_steps` carries them out, for a local
destination in this process and for a remote one over ssh (AD-39). The symlink
rule is no longer a check before a rename by path, which a symlink put in place
between the two defeated: each directory is opened without following links and
the rename is made relative to the open directories. "Skips a move when the
destination already exists" is enforced by the kernel on Linux
(`RENAME_NOREPLACE`). A non-directory where a parent of the new path should be
is a skipped move, where it used to raise and refuse every run.

### 10. Cycle-breaking temp names use random suffixes

`plan_directory_moves` generates `<dir>.__mvtmp__<8-hex-chars>` for cycle
intermediaries (e.g., swapping two directory names). The hex suffix comes from
`secrets.token_hex(4)`, so collisions with real files at the dest are
vanishingly unlikely. `--delete-before` sweeps any cycle-temp stragglers from
prior killed runs (they exist on dest only, never on src).

### 11. Changes dataclass and the any_changes() invariant

`Changes` has five lists: `dir_moves`, `file_moves`, `modified`, `created`,
`deleted`. The orchestrator's "no changes since last backup" short-circuit
checks `changes.any_changes()`. **Critical invariant:** if any change to the
source tree's content or layout occurred, at least one of those five lists must
be non-empty. Multiple review passes have uncovered ways this invariant was
violated; the current code holds it. The path through is: `created`/`deleted`
accept inode types in `{d, f, l, o}` — every type `snapshot_tree` records — and
the type-change defensive branch in `compute_changes` adds the path to both
lists when an inode's type differs between snapshots. If you add a new kind of
change-detection (e.g., permission changes), it MUST plumb through to
`any_changes()` or backups will silently get skipped.

### 12. compute_moves returns consumed_keys

`compute_moves` returns `(dir_moves, file_moves, consumed_keys)`.
`compute_changes` uses `consumed_keys` to identify shared inodes that are NOT
moves and to reflect their path-set differences in `deleted`/`created`/
`modified`. This closes the rename+edit invisibility hole. If you refactor
`compute_moves`, you must keep returning a set of consumed inode keys or the
rename+edit defense (NEW-H3) will regress.

### 13. btime via statx, not ctime, for the inode-reuse tiebreaker

The pass-5 inode-reuse tiebreaker used `ctime_ns`. It was wrong on both ends:
Linux's `rename(2)` updates ctime on both same-dir and cross-dir renames, so the
gate refused legitimate renames whenever the wall clock had advanced; and on a
truly second-granular FS, ctime is also second-granular and would collide for
the false-move case anyway. The test only passed by luck — its rename happened
within the same nanosecond clock tick.

Pass 6 replaced ctime with `btime` (statx's `stx_btime`, "birth time"). btime is
set when the inode is allocated and never updated by rename or write, so a real
rename preserves it while an inode-reuse event always gets a fresh value. The
gate becomes: require size + `mtime_ns` match; **if both sides have
`btime_ns >= 0`, also require `btime_ns` match**. When btime is unavailable
(statx missing, non-Linux, FS without btime, legacy snapshot), the gate falls
back to size+mtime alone — correct for nanosecond-precision local FS. Note:
tmpfs reports btime equal to mtime, defeating the gate's distinction in some CI
environments; the pass-8 real-syscall reuse test detects this and skips.
`src/irsync/statx.py` is a small ctypes wrapper around `libc.statx` (no new
dependencies) that returns `-1` when btime is unknown.

### 14. EXDEV pre-flight in apply_moves

Originally `os.rename` raised `OSError(EXDEV)` mid-flight if the dest spanned a
mount boundary, escaping uncaught past the snapshot-persist step. The next run
re-issued the same plan and hit the same EXDEV at the same point — a perpetual
retry loop. The pre-flight in `_preflight_check_xdev` walks all planned
source/dest paths against `dest_root.st_dev` before any rename runs and raises
`CrossDeviceMoveError` (an `OSError` subclass) if any would cross. `backup.py`
catches it, logs a clear message, returns code 2, and intentionally does NOT
persist the snapshot, so a re-run with corrected dest config still uses the
right baseline.

**Amended 2026-11-28 (AD-40).** The check is `dest_helper`'s, made before the
first rename on every original path of every planned move, by `lstat` and
without following a symlink: the entry itself, if it exists, and each directory
on the way must be on the root's filesystem. So a renamed symlink counts as
where it lies, not where it points, and a path behind a symlinked directory is
left out, since its step is skipped anyway; both used to refuse the run, every
time. A remote destination reports the same refusal (`xdev`). An entry that
cannot be examined is left to its step, which fails with the precise error.

### 15. Snapshot persist order: dest first, src second

`_persist_snapshots` writes the **dest snapshot first**, then the source
snapshot. Reasoning: if the dest write fails, src stays at the old baseline and
the next run reconciles cleanly. If the src write fails after dest succeeded, the
dest has the new snapshot but it is never read in the normal flow — only on DR
restore, where having the newer snapshot on the restore-source is the safer
asymmetry. Gotcha for future fixes: because dest is written first, a kill
mid-dest-write strands a `.irsync-snap-*` tempfile at dest root, so
`_cleanup_orphan_tempfiles` MUST run for both src and dest (rsync's anchored
exclude prevents both transfer and `--delete-before` sweep, so without explicit
cleanup the orphan accumulates forever).

### 16. rsync subprocess isolation

`run_real_sync` runs rsync in its own session/pgrp via `start_new_session=True`.
On any exception leaving the function — `KeyboardInterrupt`, `SystemExit`, or
the SIGTERM-as-`KeyboardInterrupt` the handler raises — the cleanup path:

1. Calls `os.killpg(os.getpgid(proc.pid), signal.SIGTERM)` so the **whole
   process group** dies, including any ssh subprocess rsync forked for remote
   endpoints (plain `proc.terminate()` only signals the rsync leader).
2. Waits up to 5 seconds, then escalates with `os.killpg(pgid, signal.SIGKILL)`
   and waits another 2 seconds.
3. Best-effort: `ProcessLookupError` / `OSError` on already-exited children is
   suppressed.

While rsync runs, `run_real_sync` also has a SIGTERM handler installed that
raises `KeyboardInterrupt`. Without this, Python's default SIGTERM handler kills
the process without raising and the cleanup never runs — exactly what left the
earlier isolation incomplete on cron timeout / `systemctl stop`. The handler is
restored on exit, and installation is skipped on non-main threads
(`signal.signal` would raise `ValueError` there — defensive).

Since 0.3.1 SIGHUP, which a closed terminal sends, is handled the same way: its
default action also ends the process with no cleanup, and rsync, in a session
of its own, was left running with no irsync to record the snapshot (reproduced
2026-11-28, for rsync and for the helper's ssh). A SIGHUP that is ignored when
rsync is started, as under `nohup`, stays ignored. Both handlers come from one
context manager, `interrupts.termination_interrupts`, which `remote.call` uses
too.

Only the first of these signals interrupts. A terminal that is really closed
sends a foreground job SIGHUP twice, 150 to 400 µs apart (counted on a pty,
2026-11-28), and a second interrupt landed in the cleanup above and stopped it:
with a second SIGHUP 0.5 s after the first, irsync exited at once and a child
that ignores SIGTERM stayed. So once one signal has raised, the handler drops
the others until the block is left; the cleanup is bounded by its two waits.
The block is entered only around the child: an interrupt raised where Python
ignores exceptions (a finalizer, a callback of the import system) is lost, and
the block would then drop what follows, so `remote.call` builds what it sends,
which imports modules the first time, before it enters.
Ctrl-C is not covered: a second SIGINT during the cleanup still stops it (an
open question in `PROGRESS.md`).

`remote.call` has two helper threads, and a signal the kernel hands to one of
them does not interrupt the main thread's `read`, although the Python handler
is to run there: irsync then waits on the remote as if nothing had been sent
(10 of 200 runs with two signals 100 µs apart). The threads are started inside
`interrupts.signals_kept_from_new_threads`, which blocks SIGTERM, SIGHUP and
SIGINT in the starting thread for that moment, so the new threads inherit the
mask and every such signal goes to the main thread. `run_real_sync` has no
second thread. No process may be started inside that block: it would inherit
the mask and could not be ended with SIGTERM.

The helper's ssh (`remote.call`, AD-39) is started the same way, in its own
session, and its group is ended whenever `call` is left, a reply that breaks the
grammar included. One consequence holds for both: a process in its own session
has no terminal, so ssh cannot ask for a passphrase or a password there, and a
remote endpoint needs a key that works without a terminal prompt.

### 17. Pager subprocess detachment

`_page_output`'s `less` subprocess is also spawned with `start_new_session=True`
for parity with rsync. Same reasoning: a parent SIGKILL while paging shouldn't
leave `less` zombied on the controlling tty.

### 18. Type filter consistency in compute_changes

The `created` and `deleted` comprehensions in `compute_changes` accept every
type that `snapshot_tree` records: `{d, f, l, o}`. Without `l` (closed in pass
7), an isolated symlink add / delete / replace silently short-circuited the
backup. Without `o` (closed in pass 8), the same silent-skip pattern was latent
for sockets / FIFOs / devices when `include_other=True`. **Rule:** any type
added to `snapshot_tree`'s output must also be in `compute_changes`' filter.

### 19. Type-change defensive branch

When the same inode key has a different `type` in before vs after (physically
impossible in real life — changing inode type requires unlink+creat, which gets
a new inode — but the code has a defensive `continue` in `compute_moves`),
`compute_changes` now adds the shared path to **both** `deleted` and `created`
so rsync re-syncs it. Previously the modification gate was skipped whenever
either side was a directory, leaving the path silently invisible.

### 20. surrogateescape for arbitrary-byte filenames

Linux filenames are arbitrary byte sequences (any byte except `/` and `\0`).
`os.listdir` / `Path.iterdir` surface non-UTF-8 names as **surrogate-escaped**
Python strs (codepoints `\udc80–\udcff`). Without `errors="surrogateescape"` on
the writer's `open()`, `f.write(...)` of any path containing such a surrogate
raises `UnicodeEncodeError` mid-snapshot — the user can't even baseline a tree
containing arbitrary-byte names. Every file `open()` in `snapshot.py`
(`write_snapshot` and `read_snapshot`; also the `write_jsonl`/`read_jsonl` pair
that this pass added it to and the 2026-08-01 hygiene pass later removed as
unused) passes `errors="surrogateescape"`, round-tripping arbitrary bytes
losslessly.
`json.dumps`/`json.loads` operate at the str level and accept lone surrogates.
The provenance header's `source_root` field goes through the same encoder, so
non-UTF-8 source-root paths also round-trip.

### 21. fsync before os.replace in atomic snapshot writes

`_atomic_write_snapshot` writes via `tempfile.mkstemp` + Python text I/O, then
`os.replace(tmp, target)`. `os.replace` is atomic at the directory-entry level
(one VFS operation), but the tempfile's data blocks may still be in the kernel
page cache when replace runs. A power loss between rename and the kernel's
delayed writeback leaves a directory entry pointing at empty/partial content;
a file cut off mid-line then makes every snapshot-path run refuse
(`SnapshotCorrupt`) until the user moves the snapshot out of the source tree,
costing one run's rename optimization; a zero-length or header-only file
is refused the same way (AD-4). A file cut at a line boundary, by contrast,
still reads as a shorter baseline rather than as corrupt. The fix opens
the tempfile read-only and `os.fsync`s its fd between `write_snapshot` and
`os.replace`. Parent-directory fsync is deliberately skipped — the user's
filesystems (ext4/btrfs/xfs) handle the dirent flush implicitly under the
journal, and explicit dir-fsync adds filesystem-specific complexity for a
vanishingly rare crash window.

### 22. Dest cleanup deferred to preserve the no-change-no-touch invariant

AD-2 requires that a no-change run never accesses the backup drive. Through pass
9, `_run_backup_for_endpoints` called `_cleanup_orphan_tempfiles(dest_root)`
early — before `snapshot_tree`, before the `any_changes()` short-circuit. A
sleeping backup drive therefore got woken on every run just to scan for dest
orphans, even when nothing had changed. The fix moves the dest-cleanup call to
**just before `apply_moves`** (after the `any_changes()` early return AND after
the catastrophic-delete guard). The src-cleanup call stays early because src is
always touched anyway by `snapshot_tree`. The dest-orphan recovery invariant
(orphan-on-dest from a killed mid-dest-write must be reaped before the next dest
write) is preserved: every run that reaches `apply_moves` also runs the cleanup.

### 23. Iterative explicit-stack walk in snapshot_tree

`snapshot_tree`'s inner `walk(dir_path)` was recursive, adding one Python stack
frame per directory level. The default `sys.getrecursionlimit()` is 1000; trees
deeper than that (artificial but legal — bazel/make namespace simulators
routinely produce them) raised `RecursionError` mid-walk and left the user with
no snapshot. The fix replaces the recursive walk with an explicit-stack DFS
loop. Order changes from "DFS in-order" to "DFS reverse-order", which doesn't
matter — snapshot rows aren't sorted at write time and `compute_moves` keys by
inode, not row position. Verified with a depth-1500 test (under PATH_MAX with
single-char dir names) and 10/10 deterministic integration runs.

### 24. Mount gate: base_dir is exempt, and the gate runs before any write

`check_mounted` (`src/irsync/preflight.py`) doesn't test the endpoint itself —
it tests the first path component below `base_dir` (`mount_gate_root`), because
the drive-letter shorthand destinations (`mypython`, `~`) are subdirectories of
a mounted drive rather than mountpoints themselves. `base_dir` (e.g.
`/media/<home-directory name>`) is always exempt, even under
`--require-mount`: it is by definition the ordinary directory that *contains*
mountpoints, never one itself. The gate runs in `run_backup` **before**
`_source_lock`, which `mkdir`s the source root and opens `.irsync.lock` for
writing — gating after the lock would let an unmounted source get files
created on it by the very check meant to protect it. `--snapshot-only` runs
the same gate on its (source-only) endpoint; an earlier version of this task
omitted that and was corrected. Remote endpoints (strings, not `Path`) are
always exempt — there is no local mount to check.

### 25. Destination gate is baseline-driven, not mount-driven, and remote-aware

`_run_backup_for_endpoints` calls `foreign_dest_entries` only when there is no
usable baseline (no snapshot, or one rejected by the provenance check), and
only for a **local** destination — a remote one is never scanned. The
first-run summary (`_format_first_run_preview`) reports a remote destination
as "not checked (remote)", with no counts: it was never scanned, and
presenting an unchecked 0 as fact would be worse than saying so.

Since 2026-11-22 the summary counts both sides the same way, at their top
level (`top_level_names`, irsync's reserved names left out), and splits the
destination's top-level names with `split_top_level` into those also on the
source, those matching rsync's excludes (kept: rsync never deletes an
excluded name on the receiving side, as irsync passes no
`--delete-excluded`), and those a real run deletes. It used to set the
source's every snapshot row beside the destination's top-level count, so an
up-to-date backup of the right drive read "70,995 entries" against "12
existing entries" and looked nearly empty. The refusal before
`--allow-nonempty-dest` reports the same split. No tree is scanned for
either beyond the two root listings; the gate's condition is unchanged, and
still refuses on any non-reserved name, an excluded one included.
`run_all_backups` treats `EndpointNotMounted` as a skip (exit 0
still possible) but `UnsafeDestination` (destination exists but can't be read)
as a real error: counted, batch continues to the remaining drives, run exits 1.
These are deliberately different outcomes for deliberately different failure
shapes.

### 26. `--force` overrides one guard; `--allow-massive-delete` overrides the other

`--force` means only "run rsync despite the snapshot diff finding no changes."
Bypassing the >50% deletion guard (AD-6) requires the separate
`--allow-massive-delete`. One override per guard, so a cron line that adds
`--force` for routine reason 1 cannot silently disarm the catastrophic-delete
protection too. Both flags are rejected at parse time when combined with
`--no-snapshot`, since neither has an effect there (there is no snapshot diff
to override).

### 27. Nested-mount warning is aggregated, not per-path, and walk-only

`snapshot_tree` logs one `logging.warning` per walk when `xdev=True` causes it
to skip a directory on another filesystem, naming the count and the first five
skipped paths (`(and N more)` beyond that) rather than staying silent or
logging per-path noise. The boundary decision itself is extracted into the
pure `_crosses_boundary(entry_dev, root_dev, xdev)` helper specifically so it
is unit-testable without root: creating a real nested mount to exercise the
warning end to end requires privileges neither the suite nor CI has. The
warning never fires for `--no-snapshot` runs, which skip the snapshot/diff
layer entirely and never call `snapshot_tree`.

### 28. Empty-source-with-no-baseline guard, independent of the destination gate

A baseline-less run (AD-25) from an empty source is refused even when the
destination is also empty, because the destination gate (AD-25) never fires
in that case and would otherwise miss it: an unmounted or mistyped source is
exactly what an empty source with no baseline looks like. `snapshot_tree`
always emits the root as a row with `path == "."`, so the check is
`len(rows) == 1 and rows[0]["path"] == "."`, not `len(rows) == 0`, which
would never fire. `--no-snapshot` never walks the tree and so has no rows to
check; `preflight.source_root_is_empty` performs the same reserved-namespace
filtering directly against the filesystem instead, sharing the constant list
with `foreign_dest_entries` via a new `_non_reserved_names` helper rather
than duplicating it a third time. The guard only runs when `not have_before`,
so a baseline that already exists routes a 100%-deletion source instead
through the existing >50% guard (AD-6) — deliberately not through this one,
to avoid two guards firing on the same event. Override: `--allow-empty-source`,
one flag for this guard alone (AD-26's one-override-per-guard rule).
Unlike the destination gate (AD-25), this guard is deliberately **not**
`--dry-run`-exempt, and because it runs first, it pre-empts the destination
gate's `--dry-run` carve-out whenever the source itself is empty. This is
intentional, not an oversight: a dry-run preview of an empty source is a
wall of deletions that conveys less than the refusal message does.

### 29. `check_mounted` takes a `role`; an unmounted destination is an ALL error, not a skip

`EndpointNotMounted` (AD-24) was one type for both endpoints, so
`run_all_backups` could not tell "source absent" (expected — most of
`Options.all_backups` is unattached on any given day) from "destination
absent" (never expected: it means the run would back up nothing while still
looking like success). `check_mounted` gained a keyword-only `role:
Literal["source", "destination"]` (default `"source"`) that selects between
two new sibling subclasses, `SourceNotMounted` and `DestinationNotMounted`,
both still `EndpointNotMounted` so every existing `except EndpointNotMounted`
site (`cli.main`, `run_backup`'s `--allow-unmounted` handler) keeps working
unchanged. `run_all_backups` catches `(DestinationNotMounted,
UnsafeDestination)` **before** the broader `(FileNotFoundError,
NotADirectoryError, EndpointNotMounted)` clause — required ordering, since a
subclass caught after its parent is dead code — and handles it exactly like
`UnsafeDestination` (AD-25): counted in `total_errors`, batch continues, run
exits 1. Single-drive runs are unaffected: both subclasses still reach
`cli.main`'s refusal boundary as exit 2.

### 30. `--no-snapshot --dry-run` honors `--dry-run` (hazard H)

Pre-existing bug, found in a post-merge review of `_run_rsync_only`, not
introduced by this branch: it built a dry-run command for the preview and
then unconditionally built a second, real (`dry_run=False`) command and
called `run_real_sync` — `args.dry_run` was never consulted, so
`--no-snapshot --dry-run` ran a real `rsync --delete-before`. The snapshot
path already got this right at its own `--dry-run` check (the
`if args.dry_run:` block in `_run_backup_for_endpoints`):
show the preview, confirm, then return 0 without touching dest or
persisting a snapshot. `_run_rsync_only` now checks `args.dry_run` right
after showing the same preview (which, on this path,
already *is* rsync's `--dry-run` output — there is no separate diff view to
show twice) and returns 0 before building the real command, so both paths
share the same contract: preview shown, nothing touched, exit 0.

### 31. The drive layout comes from drivecfg, loaded only when the arguments need it

irsync ships no machine's storage layout. Drive ids, named endpoints (`~`,
`mypython`, …) and the `ALL` backup order come from a `drivecfg.DriveConfig`
(`Options.from_drive_config`; `Options.all_backups` is the config's
`backup_order`). The config is loaded lazily, and `needs_drive_config`
(`options.py`) decides from the argument text alone — never from what exists
in the working directory, so the same command always means the same thing —
whether an invocation needs one: `ALL` and a single-letter drive id always
do; any other source paired with a destination never does, which keeps
`irsync SRC DEST` (and `irsync '~' /backup`, expanded by `Path.expanduser`)
working on a machine with no `drives.toml`; a source with no destination
does, because it can only be a configured name; and `--snapshot-only` relaxes
that last rule, consulting a config that exists but otherwise treating the
argument as a literal path (`resolve_source`). Every shorthand fails closed
with exit 2 — an unconfigured drive id is refused, never guessed under
`/media/<home-directory name>`. `base_dir` keeps its
`/media/<home-directory name>` default only because it is the mount-gate root
(AD-24): it can refuse a run but never redirect one. A config named
explicitly — `--config`, or `$DRIVECFG_CONFIG`, decided on presence rather
than truthiness so a set-but-empty variable is refused as drivecfg intends —
must exist whenever a config is loaded; only *discovery* coming up empty is
tolerated, and only under `--snapshot-only`. A config that exists but is
broken always refuses. Known wart: `cli.main` computes a second, inline
predicate for the `--snapshot-only` "consult if present" case (see
`PROGRESS.md`, Open questions).

### 32. The diff covers only what rsync transfers

Before `compute_changes` runs, `run_backup` drops every row that rsync's
`--exclude` list skips from both the baseline and the fresh snapshot
(`exclude_matcher`, `rsync_runner.py`; under `--no-exclude` nothing is
dropped). An excluded path is outside the backup, so a change involving one
is judged by what the backup holds: a file or folder moved into an excluded
directory, such as a desktop trash (`.Trash-<uid>`), is a deletion, and one
moved out of it is a creation. Before this, such a move was replayed on the
destination, and the copy then sat under an excluded name that
`--delete-before` never reaches, so data deleted on the source stayed on the
backup for good (reproduced 2026-10-18, fixed 2026-10-19). The same
narrowing keeps the >50% guard (AD-6) from counting an emptied trash as a
mass deletion, and keeps a change confined to excluded paths from waking the
backup drive (AD-2). Both sides of the guard's ratio use the narrowed
baseline, so a large excluded tree cannot dilute it.

Snapshots on disk still record every row: the format is unchanged, and a
`--no-exclude` run sees the whole tree. `exclude_matcher` models rsync's rule
for a pattern with no `/` (matched against every path component, because
rsync does not descend into an excluded directory), caching its answer per
directory so a million-row tree costs about a second and a half. It raises
`ValueError` for a pattern containing `/` or `**`, which rsync matches against
the whole path; every default pattern is a bare name, and no CLI flag or
config key can add others today. Two consequences: sending more than half of
a source's recorded entries to the trash trips the >50% guard like any other
mass deletion, and copies that older versions already replayed into a
destination's `.Trash-*` stay there, since rsync never touches excluded paths
on the receiving side. Because a run with the excludes never copies the
excluded names, a `--no-exclude` run cannot trust an empty diff (AD-35).

Amended 2026-11-25 (AD-36): a baseline row under a default-excluded name is no
longer dropped or trusted wholesale. The local backup is asked what it holds
there, so a file moved out of an excluded name is a creation only when the
backup lacks it and a move when the backup holds it, and under `--no-exclude`
the diff is taken against what the backup holds rather than against "nothing
is dropped".

### 33. An ALL run survives any one drive's exception

`run_all_backups` catches the exception types it expects per drive (AD-25,
AD-29), and anything else used to escape and abort the whole batch. A
directory where the destination's snapshot copy belongs is one case:
persisting the snapshot then raises `IsADirectoryError` after rsync
(reproduced 2026-10-19). A final `except Exception` now logs the exception
with `logging.exception`, so its traceback stays in the log, and counts it as
one error like a refused drive; `max_errors` still stops the batch.
`KeyboardInterrupt` and `SystemExit` are not `Exception`s and still stop the
run. `RsyncUnavailable` is re-raised ahead of the catch-all: a missing rsync
is the run's problem, not one drive's, so `cli.main` reports it once with
exit 2 rather than a traceback per drive. The catch-all is a backstop, not
the place to handle a known failure: a known one still gets its own clean
refusal, as corrupt snapshots do (AD-4).

### 34. Every name or path in preview text goes through `display_name`

A file name is arbitrary bytes. `os.fsdecode` turns a byte that is not valid
UTF-8 into a lone surrogate, which a strict UTF-8 stdout (`--yes`) and the
text pipe to `less` (interactive) both refuse to encode. Reproduced
2026-11-22: once a file whose name held the byte 0xff was moved, every later
`--yes` run of that source logged "surrogates not allowed" and exited 2
before rsync. A name can also hold a newline or a terminal escape that fakes
or restyles a preview line. `display.display_name` renders a name so neither
can happen: the original byte as `\xNN`, a control, format, surrogate, or
line/paragraph-separator code point as `\xNN` (below U+0080), `\uXXXX`, or
`\UXXXXXXXX`, and a backslash as `\\`, so an escape in the output can only
have come from it. Every other character, accented and non-Latin text
included, is printed as is. `_format_preview`, the first-run summary, and the
`--allow-nonempty-dest` refusal all use it; new preview text must too.

### 35. `--no-exclude` always reaches rsync, and its preview says why

The no-change short-circuit (AD-2) assumes the backup already holds what this
run would copy. Runs with the default excludes never copied the excluded
names, so the first `--no-exclude` run after them cannot trust an empty diff.
Reproduced 2026-11-23: on an unchanged source, `--no-exclude` logged "No
source changes since last backup; backup drive untouched." and copied
nothing, under `--dry-run` too, unless `--force` was added; if anything at all
had changed, it copied everything. With a baseline and a non-empty exclude
list, `--no-exclude` now skips the short-circuit and logs why. `--force` stays
valid and is redundant with it. An empty exclude list (no flag or config key
can produce one today) keeps the short-circuit, since nothing was ever
skipped.

The change preview lists only the diff, but under `--no-exclude` rsync also
copies every excluded file the backup lacks and deletes excluded content on
the backup that is gone from the source. So that run's preview opens with a
note naming the excluded patterns and pointing to `--dry-run` for every file
(`_format_preview(..., unexcluded=...)`), whether or not the diff is empty.
The first-run summary needs none: it already says rsync deletes whatever on
the destination is not on the source, and under `--no-exclude` counts nothing
as kept.

Rejected: recording in the snapshot which exclude list the last run used, so
that a second `--no-exclude` run in a row could still short-circuit. It
changes the snapshot format for an occasional flag. Consequence: every
`--no-exclude` run wakes the backup drive. Copies a `--no-exclude` run makes
stay frozen on the backup during later runs with the excludes (see
`PROGRESS.md`, Open questions). Design:
`docs/superpowers/specs/2026-11-23-no-exclude-runs-rsync-design.md`.

Amended 2026-11-25 (AD-36): for a local destination the lists of a
`--no-exclude` run now cover the excluded names, checked against the backup,
so on an unchanged source whose backup lacks them they are listed as created
and the "No source changes ... but --no-exclude" line is logged only when the
backup already holds every recorded row. The note there keeps its first line
and now names the one thing the lists cannot show: a file under those names
that only the backup has and the last run did not record, which rsync deletes.
That includes a file an earlier `--no-exclude` run copied and that has since
left the source, since the runs in between rewrote the baseline without it
(the note first said "no earlier run recorded"; corrected 2026-11-26). The
original note stays for a remote destination run with `--no-remote-helper`
(AD-37); with the helper a remote destination is checked like a local one and
gets the same note (AD-39).

### 36. Under an excluded name, the backup is asked

A snapshot records every row of the source, but a run with the default
excludes never copies the excluded names, so a baseline row under one of them
says what the source had, not what the backup holds. Taking such a row as a
fact went wrong in both directions (reproduced 2026-11-25). After runs with
the excludes, `--no-exclude` previewed a file moved out of
`unfinished_downloads` as a move though the backup had no copy, and listed
deletions the backup never held, counting them toward the >50% guard (AD-6),
which refused a run that deleted nothing. After a `--no-exclude` run, a run
with the excludes copied such a file in full though the backup held an
identical copy at the old path, which then stayed.

Such a row is now a hint (`baseline.split_hints`), and before the diff the
local destination is asked what it holds there (`Destination.look`, an `lstat`,
never a read of file contents; AD-38):

- A `--no-exclude` run asks about every hint (`baseline.checked_rows`). Nothing
  there: the hint is dropped, so the path is created if the source still has
  it. A matching entry: the hint is kept and can become a move. Anything else:
  the hint is kept with the destination's type, size and mtime, so the path is
  modified, or deleted and created.
- A run with the excludes changes nothing under those names, so it asks only
  about a file that has moved out of one (`baseline.moved_out_candidates`: a
  regular file with one path in the baseline and one path on the source, that
  one in the synced tree, the same file by `diff.same_file`; a hard link left
  under the excluded name disqualifies it, since renaming the backup's copy
  would take it from a path the source still has), and keeps the hint only
  when the backup holds it, which makes it a file move. A folder moved out is handled file by file:
  renamed whole, it would carry along whatever else the backup has in it, and
  rsync would delete that without the preview having listed it.

"Holds", for a regular file, is rsync's own quick check: the same size, and the
same mtime to the whole second (`baseline.holds`; checked on rsync 3.4.1, which
leaves alone a copy whose mtime differs only in nanoseconds and re-sends one a
second apart). irsync then never lists a move that rsync follows with a
transfer, and never refuses one rsync would have left alone. The identity check
between baseline and source (AD-3, AD-13) is untouched: the lookup is a further
condition. `compute_changes` is unchanged apart from the `detect_moves` switch
(AD-37); its "before" side now describes the backup. A lookup happens only on a
run that reaches the backup anyway: a `--no-exclude` run (AD-35), or a run in
which a file has appeared in the synced tree (AD-2); a `--dry-run` of either,
and a run the >50% guard then refuses, read the backup and write nothing. A
lookup that fails for any reason but absence refuses the run
with exit 2 before anything is written (`DestinationUnreadable`). The snapshot
format is unchanged, and a row elsewhere stays trusted: it is what the last
successful run synced.

Not covered: a file renamed inside the excluded folder after the backup got it
(one unneeded copy), and what the backup holds under those names that the
baseline has no row for (rsync deletes it under `--no-exclude`; the preview's
note says so, AD-35). Rejected: diffing with the default excludes on both sides
whatever the flags (it copies what the backup already holds), recording the
exclude list in the snapshot header (lost at the next run with the excludes),
and carrying rows forward in the snapshot (a format change that cannot see
what irsync did not record itself). Design:
`docs/superpowers/specs/2026-11-25-excluded-names-backup-truth-design.md`.

### 37. A remote destination claims no moves

`apply_moves` renames with `os.rename` (AD-9), so a remote destination
(`host:/path`) never got the replay, from 0.1.0 on: the preview listed moves,
nothing logged the skip, and rsync's `--delete-before` deleted everything that
had moved and sent it again, unseen by the >50% guard. Reproduced 2026-11-25
with a stand-in ssh: for a renamed folder of 12 files and one moved file, 14
deletions and 6.8 MB sent, and a transfer cut off part-way left the backup with
neither copy of what was not yet sent.

Until a helper run over ssh exists (the next design), a run to a remote
destination says what happens. The diff is computed without move detection
(`compute_changes(detect_moves=False)`), so an entry whose path changed is
listed as deleted and created, entry by entry. When moves were found, a note
at the top of the preview says so, after the `--no-exclude` note when both
apply, and a warning is logged. The >50% guard counts those entries,
so a large rename is refused until `--allow-massive-delete`, and the refusal
says that a rename counts there. The destination cannot be examined either, so
AD-36 does not apply: a `--no-exclude` run leaves the excluded names out of the
lists on both sides and keeps AD-35's original note. What rsync transfers is
unchanged.

**Amended 2026-11-28 (AD-39, AD-41).** The helper exists. All of the above now
describes a remote destination run with `--no-remote-helper`, and only that:
without the flag a remote destination is looked at and renamed on like a local
one, and a run that needs the helper where it cannot run is refused.

### 38. One interface for the destination

`destination.Destination` is what irsync may ask of a backup: `look(paths)`,
which reports per path what is there (`Seen`: type, size, mtime) or nothing,
and `replay(dir_moves, file_moves)`. `LocalDestination` implements it with
`lstat` and `apply_moves`; the orchestrator holds `None` for a remote
destination (AD-37), and a helper run over ssh can become the second
implementation without changing the callers. `look` takes every path in one
call, so that such an implementation needs one round trip. It never follows a
symlinked directory below the root, the rule the replay has (AD-9): a path
behind one is reported as absent. Each directory on the way is examined once,
so a folder the backup lacks costs one `lstat` whatever lies below it, and
asking about no path touches nothing.

**Amended 2026-11-28.** `RemoteDestination` is the second implementation
(AD-39), and both run the same code (AD-40). The interface gained `ready()`,
which raises unless the destination can be looked at and renamed on: nothing
for a local one, one `hello` over ssh for a remote one unless a look in the
same run already proved the helper. The orchestrator holds `None` only under
`--no-remote-helper`.

### 39. A remote backup is reached by a helper sent over ssh

For a remote destination (`host:/path`) irsync runs one fixed command over
ssh, `remote.REMOTE_COMMAND` (`python3 -I -c '<loader>'`), and sends
everything else on its standard input: a preamble that any Python 3 runs and
the source of `dest_helper.py`, each as long as the number before it says,
and then one request, which the helper reads to the end of its input. The
preamble opens the reply with the format and Python versions and stops there
on a Python older than 3.9.

- **Nothing to keep in step.** Nothing is installed or written on the remote,
  and the helper is always this irsync's own. So the request and reply format
  carries no promise of compatibility and may change with any release.
- **No file name reaches a shell.** The remote command is a constant, the only
  text a remote shell parses (run through sh, bash, dash, zsh, fish and tcsh).
  The root and every path travel as bytes ended by a NUL.
- **Isolated mode.** `-I` keeps the directory the command starts in and every
  `PYTHON*` variable out of the interpreter. Without it a `ctypes.py` planted
  in the login directory ran in place of the standard library.
- **A reply cannot carry anything.** It is ASCII lines of fixed words and
  numbers, with no file name and no free text. `remote.call` checks each line
  against the grammar, reads at most 65 bytes of a line and no more items than
  it asked for, and stops at the first line that fails. The number after
  `failed`, `xdev` and `root` has at most nine digits, so each fits what
  `os.strerror` takes. An item is known by its position and an error by its
  number, which irsync words itself. What the remote wrote to standard error
  is shown only on failure: its last line, cut to 200 bytes and escaped
  (AD-34). A broken or hostile remote can refuse a run or answer a look
  wrongly about a backup it controls anyway; it cannot name a local path, run
  anything locally, or write to the terminal.
- **One ssh command.** `ssh.ssh_program` builds it for rsync's `-e` and for
  the helper, so both use the same program, port and key; irsync passes no
  option that relaxes host-key checking. The helper's connection adds `-T -x
  -a -o ClearAllForwardings=yes` and `--`. A user or host that begins with `-`
  is refused when the endpoints are resolved, on either side
  (`paths.check_remote`): rsync 3.4.1 hands such a host to ssh as an option.
  (rsync 3.5.0, and 3.2.7 and 3.4.1 as Ubuntu patched them in May 2026, turn
  such a host away themselves; an unpatched build, conda-forge's 3.4.1 among
  them, still does not.) The check reads the endpoint both ways it
  reaches ssh: before the first colon, as irsync's own ssh is given it, and as
  rsync reads it, which strips the brackets of a host such as `[::1]`, takes
  `rsync://` in any letter case for a URL, and, given `-e`, runs ssh for the
  daemon forms too. A test compares the rule with what the real rsync reads:
  the name it hands a stand-in `ssh`, or its own refusal of the host. Since
  0.3.1 `check_remote` also refuses an endpoint that irsync takes for remote
  and rsync reads as a local path, which a `[` that opens no bracketed host
  does (`a[b:/x`, `[a]@host:/x`): irsync would skip its local checks and ask a
  machine about the backup while rsync wrote to a folder below the current
  directory (rsync 3.4.1 and 3.5.2 start no ssh for these; the same test holds
  it). The refusal says to write `./NAME` for a local folder of that name.
- **Its own session**, ended with its whole group (AD-16).
- **The root** is the text after `host:` as typed: absolute, relative to the
  directory the remote command starts in (where rsync resolves it too), or
  below the home directory for `~` and `~/`. `~name`, rsync's daemon syntax
  and a host in brackets (an IPv6 address, which split at its first colon
  names no host the helper could reach) are not served; AD-41 applies to
  them, with no connection made. Since 0.3.1 the rule for brackets is rsync's
  own reading: the helper is served only where rsync hands its ssh the very
  user and host that precede the first colon (`paths.rsync_userhost`). The
  earlier rule looked for a `[` after the last `@` before the first colon and
  so served `[a@b]:/x`, giving the helper's ssh `[a@b]` where rsync hands its
  own `-l a b`: another user and host.
- **Only when needed.** A look when hints must be checked (AD-36), a `hello`
  before the preview when the diff has moves and no look has proved the helper
  yet, and the replay: up to three ssh connections in a run where 0.2.0 made
  one, and none besides rsync's in a run without moves or hints. A run with
  nothing to do starts no ssh at all (AD-2).

Set aside: irsync installed on the remote, as rsync does with `rsync
--server` (a second install to keep in step, and a format that must stay
compatible across versions), and `sftp` or shell tools (OpenSSH's sftp rename
overwrites, neither can refuse a symlinked directory, and shell commands mean
quoting every name). An installed helper, for an ssh key locked to one
command, can be added without a redesign: the helper is one self-contained
file whose reply opens with a version.

No real ssh server, network or macOS remote had been tried when this was
written; the design (`docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md`)
lists what was run and what was not.

### 40. One implementation of what irsync does on a backup

`dest_helper.py` holds every filesystem operation irsync performs on a backup,
`look` and `run_steps`. `LocalDestination` calls them in this process and
`RemoteDestination` sends the file's source (AD-39), so a local and a remote
backup follow the same rules and cannot drift apart. The file is standard
library only, imports nothing from irsync, takes paths as bytes, and runs on
Python 3.9 (`MIN_PYTHON`), though irsync itself needs 3.12: ruff's pyupgrade
rules are off for it, and CI's `helper-floor` job runs the suite with a 3.9 as
the remote's `python3`.

- **Operations.** Below the root it opens directories, examines entries
  (`lstat`), creates directories and renames. It has no code that deletes,
  opens a file, or writes one; a test pins the `os` calls it uses. rsync stays
  the only thing that deletes or changes a file on a backup. A directory it
  creates has mode `0700`, whatever the umask would allow, so that a folder
  the source keeps private is not open on the backup in the meantime; rsync
  sets its real mode afterwards (0.3.1).
- **Paths.** Relative, with no empty, `.` or `..` component. One bad path
  rejects a whole request before anything is touched, whatever `read_snapshot`
  already refused (AD-4).
- **Walking.** Each directory is opened relative to the one before it with
  `O_DIRECTORY | O_NOFOLLOW` (as `O_PATH` on Linux, so a directory that can be
  searched but not listed still works), three descriptors at most however
  deep. The kernel refuses a symlink at every step, so one put in place after
  an earlier look redirects nothing. The check-then-rename this replaced was
  defeated by a thread swapping a folder for a symlink: the replayed file
  landed outside the backup, usually on the first move (reproduced
  2026-11-28).
- **Outcomes.** A step ends, the first that applies, as `symlink` (a symlinked
  directory on the way to the old or the new path), `missing` (the old path,
  or a directory on the way to it, is not there), `exists` (something is at
  the new path, or a non-directory sits where one of its parents should be),
  or `moved`. All but `moved` leave the backup as it was and count as skipped.
- **No overwrite.** On Linux the rename is `renameat2` with
  `RENAME_NOREPLACE`, through `ctypes`. Where that is missing or the
  filesystem lacks it (a local macOS backup, a very old kernel), the helper
  looks and then renames; a file created at exactly the new name in between
  could then be replaced, inside the already open directory.
- **Cross-filesystem check** before the first rename (AD-14).
- **All or nothing to start.** A request is read whole and checked (header,
  counts, end marker, every path) before anything is done, so one cut short
  changes nothing. Once started, a step that fails stops the helper there; the
  renames made stay, and the next run skips them (AD-9).

Three faults of the earlier `apply_moves` went with it, each reproduced on
2026-11-28 or before: a file replaced by a folder of the same name, with a file
moved into it, refused every run (`NotADirectoryError`); a renamed symlink to
another filesystem, and a move behind a stale symlinked folder to another
filesystem (an open question since 2026-10-19), were each refused as
cross-device moves, every time.

### 41. A remote that cannot run the helper refuses the run

When a run needs the helper, for a look or for moves, and it cannot run on the
remote (no `python3`, one older than 3.9, a key that may only run rsync, a
`~name` path, daemon syntax, a host in brackets), the run exits 2 before the
preview with nothing written. The message names the reason, what the helper was needed for, and
`--no-remote-helper`. With that flag the helper is never tried and the run is
AD-37's in every respect.

Apart from a Python that answers with a version older than 3.9, irsync takes
"the helper cannot run" from two signs together: no whole line arrived on
standard output, and ssh's exit status is not 255. A key whose forced command
is `rsync --server` answers with rsync's four-byte greeting, which is no line,
and status 2, and is refused this way (probed with rsync 3.4.1 on 2026-11-28;
`rrsync` itself was not run).

Two other failures are refused without offering the flag, since rsync fails
there as well: ssh that cannot be started at all (not on `PATH`, or not
executable) or that exits with 255, its own failure status, before a whole
reply arrived (it could not connect, or lost the connection), and a reply that
breaks the grammar (a remote shell that prints text at login). When the replay
does not finish after the confirmation, the run stops before rsync and keeps
the snapshot: nothing was deleted, and the next run plans the same moves and
skips those already made. A step that fails, a local rename's error or a
remote's `failed N`, stops the run the same way with a refusal of its own that
names the step's old and new paths and the error. It replaces what such an
error gave before, for a local destination as for a remote one: a traceback,
a generic permission refusal, or under `ALL` a skip as a missing drive with
exit status 0.

Refusing, and not falling back to AD-37 on its own, is the owner's decision
(2026-11-28): under `--yes` nobody reads the note, and deleting and re-sending
a moved tree opens the window in which a transfer cut off part-way leaves the
backup with neither copy. Behaviour change in 0.3.0: a run to a remote
destination that has moves now needs Python 3.9 there, or the flag.

## Appendix A — bug catalog

28 bugs fixed across 10 review passes (passes 1-8 plus pass 10; pass 9 was
test-density tightening only, with no source bug). Listed roughly by severity
within each pass.

### Pass 1 — initial implementation (commit 2e81995)

- **Cycle-emitter bug** in `inode_compare.py:543-558` that lost a chain when its
  tail was a visited node. Fixed in `src/irsync/diff.py`'s
  `plan_directory_moves`. Still latent in `inode_compare.py` itself (not fixed
  there because that file is reference-only).

### Pass 2 — first review (commit 0cfcaef, 8 fixes)

- **H1**: rsync `--exclude .irsync_snapshot.jsonl` was unanchored, matched at
  every depth.
- **H2**: inode reuse made unrelated files look like renames; gated moves on
  size + `mtime_ns`.
- **H3**: snapshots had no provenance, so a stale snapshot from another tree
  could become the diff baseline. Added header + verification.
- **H4**: preview only showed counts, not deletion paths. Added paged per-path
  preview.
- **H5**: cycle-temp names were deterministic and could collide with real files.
  Randomized with `secrets.token_hex(4)`.
- **M1**: `--snapshot-only` required a destination it didn't use. Routed past
  `resolve_endpoints`.
- **M2**: no protection against concurrent runs. Added `fcntl.flock` at
  `<src>/.irsync.lock`.
- **M3**: no sanity check for catastrophic diffs. Added 50% deletion threshold +
  `--force` override.

### Pass 3 — second review (commit afa5137, 3 fixes)

- **NEW-H1**: in-place file modifications were invisible to `compute_changes`
  (same path, same inode, different content). Backup got silently skipped. Added
  `Changes.modified`.
- **NEW-H2**: the lockfile from pass 2 was being included in snapshots and
  transferred by rsync. Added to the reserved-namespace exclusions.
- **NEW-M1**: orphan `.irsync-snap-*` tempfiles from killed runs accumulated at
  source root. Added to reserved namespace + startup cleanup.

### Pass 4 — third review (commit fad0890, 2 fixes)

- **NEW-H3**: a file simultaneously renamed AND edited fell through three
  defenses and was invisible. Restructured `compute_moves` to return
  `consumed_keys` so `compute_changes` can backfill unaccounted path-set
  differences into `deleted`/`created`/`modified`.
- **NEW-H4** (same fix as H3): the same invisibility for renamed symlinks,
  hardlinks with one path dropped, and type-change inodes.
- **NEW-M1 (4th-pass)**: `_run_snapshot_only` didn't acquire the source lock, so
  a concurrent regular run's tempfile cleanup could delete its mid-write
  tempfile. Now wrapped in `_source_lock`.

### Pass 5 — fourth review (commit 62b3415, 4 fixes + 3 verification tests)

- **NEW-H1 (5th — broken, fixed in pass 6)**: NFS-style silent data loss with
  second-granular mtime + same-second inode reuse. Original fix added a
  `ctime_ns` tiebreaker; wrong, because rename also ticks ctime (see pass 6).
- **NEW-H2**: `apply_moves` raised uncaught `OSError(EXDEV)` mid-flight if dest
  spanned a mount boundary. Added `_preflight_check_xdev` +
  `CrossDeviceMoveError`; backup catches and returns 2 without persisting the
  snapshot.
- **NEW-M1**: `--no-snapshot --yes` silently ran without producing a dry-run
  preview, breaking AD-7's cron-auditability invariant. `_run_rsync_only` now
  always runs the dry-run; routes to stdout under `--yes`, through `less`
  interactively.
- **NEW-M2**: `--force` was silently inert when paired with `--no-snapshot`.
  Reject the combination at parse time.
- **3 verification tests** for previously-claimed-but-untested self-healing
  properties.

### Pass 6 — corrective + integration (commit 9a980b1, 1 fix + integration test)

- **NEW-H1 (5th-pass take 2)**: replaced the broken `ctime_ns` gate with
  `btime_ns` via a new `src/irsync/statx.py` ctypes wrapper. Gate requires btime
  equality only when both sides have it (`>= 0`); falls back to size+mtime alone
  when statx is unavailable, the FS doesn't expose btime, or the snapshot is
  legacy.
- **`tests/test_integration.py`**: end-to-end test building a deterministic
  30-file random tree, baselining, then applying one labeled mutation per
  reproducible bug from passes 1-5 (anchored excludes, in-place edit,
  lockfile-not-on-dest, orphan tempfile cleanup, rename+edit, symlink rename,
  hardlink path drop, cycle swap, plus a genuine rename for the new btime gate),
  layering 8 random fuzz moves on top, running irsync again, and asserting both
  global tree convergence and each bug's specific outcome.

### Pass 7 — symlink + subprocess + persistence (commit 69db124, 4 fixes + 4 integration tests)

- **NEW-H1 (HIGH)**: `compute_changes` filtered `created`/`deleted` to `{d, f}`,
  so an isolated symlink add / delete / replace left `any_changes()` False and
  the dest silently went stale. Extended the filter to include `l`.
- **NEW-H2 (MEDIUM)**: `subprocess.Popen` lacked `start_new_session=True`, so on
  parent SIGKILL rsync orphaned and a next run could race it. Added session
  isolation + `try/except BaseException` that terminates the child before
  propagating.
- **M1 (MEDIUM-LOW)**: `_persist_snapshots` wrote src first; flipped to
  dest-first so a dest-write failure leaves src at the old baseline (DR-restore
  safety).
- **M2 (LOW)**: `read_snapshot` / `read_jsonl` accepted unknown row types and
  let `compute_changes` drop them silently. Now rejects up front.
- **+4 integration tests**: cross-device replay refusal via real preflight;
  `--no-snapshot --yes` audit invariant end-to-end; real-syscall NFS-sim via
  real `snapshot_tree` + surgical row mutation; standalone H1 isolation test
  that fails closed if `"l"` is dropped.

### Pass 8 — subprocess hardening + consistency (commit 3b6c96d, 3 MEDIUM + 2 LOW + 1 defensive)

- **NEW-H1 (MEDIUM)**: pass-7's persist-flip wrote dest first, so a kill
  mid-dest-write left an orphan `.irsync-snap-*` tempfile at the backup drive
  that the anchored rsync exclude refused to sweep. Extended
  `_cleanup_orphan_tempfiles` to scan both roots.
- **NEW-H2 (MEDIUM)**: `proc.terminate()` only signaled the rsync leader; with
  `start_new_session=True` and rsync forking ssh for remote endpoints, ssh kept
  writing to dest after cancellation. Replaced terminate/kill with
  `os.killpg(os.getpgid(proc.pid), SIGTERM/SIGKILL)`.
- **NEW-H3 (MEDIUM)**: Python's default SIGTERM handler killed the process
  without raising, so pass-7's `try/except BaseException` cleanup never ran on
  cron timeout / `systemctl stop`. Installed a scoped SIGTERM-→-
  `KeyboardInterrupt` handler in `run_real_sync`, restored on exit, main-thread
  only.
- **M1 (LOW)**: `_page_output`'s less subprocess inherited the parent's session.
  Added `start_new_session=True` for parity with rsync.
- **M2 (LOW)**: pass-7 added `"l"` to the `{d, f}` whitelist; type `"o"` was
  still excluded. Latent today (`include_other=False` by default) but same
  silent-skip class. Extended filter to all types `snapshot_tree` records.
- **Defensive type-change fix**: `compute_changes`' shared loop silently lost a
  path if an inode's type differed between snapshots. Now treats it as both
  deleted AND created.
- **+5 new tests**: dest orphan tempfile cleanup; killpg on cancel; SIGTERM
  handler installed/restored; SIGTERM handler raises `KeyboardInterrupt`; pager
  `start_new_session=True`. Plus a real-syscall kernel-inode-reuse test (skips
  where btime collapses to mtime, like tmpfs).

### Pass 9 — fuzz density + diminishing returns (commit 890a2a9, no source changes)

- **Bug audit returned empty** for the first time. A strict-mode agent with hard
  rules confirmed no genuine remaining bugs justified a fix. Findings considered
  and rejected were documented so they aren't re-litigated.
- **Test-density tightening**: the integration test's `_pick_file_move` and
  `_pick_dir_move` now use the 10-attempt no-op retry loops from
  `make_random_moves.py:135-148, 169-178`. Pure test-code change;
  sort-before-choice determinism preserved; 10/10 deterministic runs confirmed.

### Pass 10 — encoding + invariants + durability + scalability (commit a889673, 5 fixes + 10 new tests)

The user asked specifically about parallelism/threading, encoding/locale-
specific paths, very-deep-tree behavior, and extremely-large-snapshot memory
pressure. Three Explore agents flagged 6 candidate bugs; **3 were false
positives** caught only by reading the source.

- **F1 (HIGH for affected users)**: `snapshot.py` opened its 4 file I/O
  endpoints with default `errors="strict"`. Linux-legal arbitrary-byte
  filenames surface as surrogate-escaped strs (`\udc80–\udcff`); `f.write(...)`
  on these raised `UnicodeEncodeError` mid-snapshot. Added
  `errors="surrogateescape"` to all 4 `open()`s for lossless round-trip.
- **F2 (MEDIUM, AD-2 invariant)**: `_cleanup_orphan_tempfiles(dest_root)` was
  called before the no-changes short-circuit, waking the backup drive every run.
  Deferred the dest cleanup to just before `apply_moves`; src cleanup stays
  early. Pass-8 dest-orphan recovery preserved.
- **F3 (LOW, durability)**: `_atomic_write_snapshot` did `write_snapshot` then
  `os.replace` with no `fsync` between them. Power loss in that window leaves
  the live snapshot pointing at empty/partial content. Added explicit
  `os.fsync(tmp_fd)` before `os.replace`.
- **F4 (MEDIUM, performance)**: `read_snapshot` did
  `text = file.read_text(...); lines = text.split("\n")`, peaking at ~2× file
  size in RAM. Switched to streaming line-by-line read mirroring `read_jsonl`.
  Extracted shared `_validate_row(obj, file, lineno)` helper; both readers use
  it; error messages now reference real file line numbers.
- **F5 (LOW-MEDIUM, scalability)**: `snapshot_tree`'s inner `walk(dir_path)` was
  recursive — one Python frame per directory level. Trees deeper than
  `sys.getrecursionlimit()` (~1000) raised `RecursionError` mid-walk. Replaced
  with explicit-stack DFS. Order flipped from in-order to reverse-order
  (downstream is sort-stable by inode, not row order). Verified depth-1500 and
  10/10 deterministic integration runs.

**Rejected after source verification**: symlink lock race (flock keys on inode,
not path); literal-newline JSONL corruption (`json.dumps` escapes per RFC 8259);
rsync exit 23/24 persisting snapshot (code returns `rc != 0` before persist).

## Appendix B — review-pass workflow

The workflow that produced the ten passes, condensed to "how to add a new fix":

1. **Dispatch parallel Explore agents AND do your own walk-through.** For each
   pass, run one or more Explore agents in parallel with detailed prompting
   about what to look at, while also doing your own read of the source.
   **Cross-check every claimed bug against the actual source at the cited
   file:line BEFORE adding it to the plan** — agents invent plausible-sounding
   bugs (3 of 6 findings in pass 10 were false positives). The verification step
   is fast (read 20-30 lines) and saves implementing a fix for a non-bug. When
   broad sweeps return empty, switch to dimension-targeted sweeps (parallelism,
   encoding, deep-tree, memory, data loss) — different question shapes find
   different bugs. Document rejected findings with WHY, so the next pass doesn't
   re-litigate them.
2. **AskUserQuestion to scope (1-3 focused questions) before exiting plan
   mode.** Offer "(Recommended)" on the option you'd pick but make the
   alternatives genuine; include a "stop here" option when returns are
   diminishing. A good question reshapes the plan; a bad one is a survey. Don't
   ask plan-approval questions — that's ExitPlanMode.
3. **TDD red/green per fix, with bug-ID test names.** Write a failing test whose
   name includes the bug ID (`test_<pass>_<fid>_<descriptor>`, e.g.
   `test_5th_h2_preflight_refuses_crossing_devices_before_any_rename`), run it,
   confirm RED, write the minimum implementation, run it, confirm GREEN, and keep
   the test as a regression marker. For any fix involving filesystem semantics
   (mtime/ctime/btime/dev), back the unit test with a **real-syscall** test
   before trusting it — synthesized rows demonstrate the intended defense, not
   the actual one (the pass-5 ctime trap).
4. **Verify the round.** `pixi run test` (all green), `pixi run lint`,
   `pixi run typecheck`, stage only irsync files (never user scratchpads),
   `pre-commit run --all-files`, commit with a Conventional Commits message.
5. **Run the integration test 5× to catch flakiness — 10× after any change that
   affects the fuzz-seed trajectory or the snapshot walk order** (e.g., the
   pass-9 picker changes, the pass-10 F5 walk flip). The integration test pulls
   triple duty — it caught the pass-6 broken-ctime discovery and three harness
   determinism bugs the unit tests missed.
6. **Report honestly, including diminishing returns.** Calibrated honesty beats
   apparent productivity.

## Appendix C — how to invoke

```bash
# First backup of a drive (creates snapshots on both sides):
pixi run python -m irsync /path/to/source /path/to/dest --yes

# Subsequent backup with no changes: backup drive never accessed.
pixi run python -m irsync /path/to/source /path/to/dest --yes

# Drive-letter shortcuts (drive ids and their paths come from the drivecfg config):
pixi run python -m irsync G --yes

# Backup all configured drives in one go:
pixi run python -m irsync ALL --yes

# Snapshot-only baseline (no destination needed):
pixi run python -m irsync /any/local/path --snapshot-only

# Force backup even when "no changes":
pixi run python -m irsync /src /dest --yes --force

# Also back up the trash, caches and partial downloads (always runs rsync):
pixi run python -m irsync /src /dest --yes --no-exclude

# Skip the inode logic entirely (behave like srsync):
pixi run python -m irsync /src /dest --yes --no-snapshot
```
