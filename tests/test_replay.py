import ctypes
import errno
import os
import tempfile
import threading
from pathlib import Path

import pytest

from irsync import dest_helper
from irsync.replay import (
    CrossDeviceMoveError,
    ReplayPlan,
    ReplayResult,
    apply_moves,
    plan_replay,
    tally,
)


@pytest.fixture
def other_filesystem(tmp_path):
    """Return a scratch directory on another filesystem than ``tmp_path``, or skip."""
    shm = Path("/dev/shm")
    if not shm.is_dir() or shm.stat().st_dev == tmp_path.stat().st_dev:
        pytest.skip("no second filesystem to test against")
    with tempfile.TemporaryDirectory(dir=shm) as scratch:
        yield Path(scratch)


class TestApplyMoves:
    def test_simple_file_rename(self, tmp_path):
        (tmp_path / "old.txt").write_text("data")
        result = apply_moves(
            dir_moves=[], file_moves=[("old.txt", "new.txt")], dest_root=tmp_path
        )
        assert (tmp_path / "new.txt").read_text() == "data"
        assert not (tmp_path / "old.txt").exists()
        assert isinstance(result, ReplayResult)
        assert result.files_moved == 1
        assert result.dirs_moved == 0

    def test_file_move_creates_parent_dirs(self, tmp_path):
        (tmp_path / "a.txt").write_text("x")
        apply_moves(
            dir_moves=[],
            file_moves=[("a.txt", "deep/nested/b.txt")],
            dest_root=tmp_path,
        )
        assert (tmp_path / "deep" / "nested" / "b.txt").read_text() == "x"

    def test_directory_rename_moves_contents(self, tmp_path):
        (tmp_path / "old").mkdir()
        (tmp_path / "old" / "f.txt").write_text("hi")
        result = apply_moves(
            dir_moves=[("old", "new")], file_moves=[], dest_root=tmp_path
        )
        assert (tmp_path / "new" / "f.txt").read_text() == "hi"
        assert not (tmp_path / "old").exists()
        assert result.dirs_moved == 1

    def test_directory_swap_uses_temp(self, tmp_path):
        (tmp_path / "a").mkdir()
        (tmp_path / "a" / "marker_a").write_text("A")
        (tmp_path / "b").mkdir()
        (tmp_path / "b" / "marker_b").write_text("B")
        apply_moves(
            dir_moves=[("a", "b"), ("b", "a")], file_moves=[], dest_root=tmp_path
        )
        assert (tmp_path / "a" / "marker_b").read_text() == "B"
        assert (tmp_path / "b" / "marker_a").read_text() == "A"

    def test_refuses_to_clobber_existing_destination(self, tmp_path):
        (tmp_path / "src.txt").write_text("src")
        (tmp_path / "dst.txt").write_text("preexisting")
        result = apply_moves(
            dir_moves=[],
            file_moves=[("src.txt", "dst.txt")],
            dest_root=tmp_path,
        )
        # Source is left in place; destination is untouched
        assert (tmp_path / "src.txt").read_text() == "src"
        assert (tmp_path / "dst.txt").read_text() == "preexisting"
        assert result.skipped == 1
        assert result.files_moved == 0

    def test_dir_moves_have_paths_rewritten_for_files(self, tmp_path):
        # When dir 'old' is renamed to 'new', a file move that referenced 'old/f.txt'
        # at the source must be looked up at 'new/f.txt' on the destination tree
        # because the dir move ran first.
        (tmp_path / "old").mkdir()
        (tmp_path / "old" / "f.txt").write_text("hi")
        apply_moves(
            dir_moves=[("old", "new")],
            file_moves=[("old/f.txt", "new/renamed.txt")],
            dest_root=tmp_path,
        )
        assert (tmp_path / "new" / "renamed.txt").read_text() == "hi"
        assert not (tmp_path / "new" / "f.txt").exists()

    def test_exdev_is_raised(self, tmp_path, monkeypatch):
        # Behavior: an EXDEV the check before the first rename did not
        # foresee reaches the caller as an OSError that names the step's
        # old path and its new one.
        # Bug caught: swallowing it would report a move that was not made;
        # an error without a path leaves the user guessing which file, and
        # one without the new path cannot say where it was going.
        (tmp_path / "src.txt").write_text("x")

        def cross_device(*_args):
            raise OSError(errno.EXDEV, "Invalid cross-device link")

        monkeypatch.setattr(dest_helper, "_rename", cross_device)

        with pytest.raises(OSError) as exc_info:
            apply_moves(
                dir_moves=[],
                file_moves=[("src.txt", "dst.txt")],
                dest_root=tmp_path,
            )
        assert exc_info.value.errno == errno.EXDEV
        assert exc_info.value.filename == str(tmp_path / "src.txt")
        assert exc_info.value.filename2 == str(tmp_path / "dst.txt")

    def test_5th_h2_preflight_refuses_crossing_devices_before_any_rename(
        self, tmp_path, monkeypatch
    ):
        # NEW-H2 (5th-pass): if ANY planned move would cross a filesystem
        # boundary inside dest_root, apply_moves must raise
        # CrossDeviceMoveError BEFORE any rename. The check protects against
        # the perpetual-retry trap where a mid-flight EXDEV leaves dest in
        # partial state and the next run hits the same EXDEV at the same
        # point forever.
        (tmp_path / "stay.txt").write_text("a")
        (tmp_path / "cross.txt").write_text("b")
        (tmp_path / "early.txt").write_text("c")

        # Pretend `cross.txt` lives on a different filesystem; everything
        # else is on the same fs as dest_root.
        cross_inode = (tmp_path / "cross.txt").stat().st_ino
        real_device = dest_helper._device

        def fake_device(st):
            return real_device(st) + (1 if st.st_ino == cross_inode else 0)

        monkeypatch.setattr(dest_helper, "_device", fake_device)

        with pytest.raises(CrossDeviceMoveError) as exc_info:
            apply_moves(
                dir_moves=[],
                file_moves=[
                    ("early.txt", "early-new.txt"),
                    ("stay.txt", "stay-new.txt"),
                    ("cross.txt", "cross-new.txt"),
                ],
                dest_root=tmp_path,
            )
        assert exc_info.value.errno == errno.EXDEV
        assert str(tmp_path / "cross.txt") in str(exc_info.value)
        # No partial state: all originals still in place, no new paths created.
        assert (tmp_path / "early.txt").exists(), (
            "pre-flight must refuse upfront — no rename should have happened"
        )
        assert (tmp_path / "stay.txt").exists()
        assert (tmp_path / "cross.txt").exists()
        assert not (tmp_path / "early-new.txt").exists()
        assert not (tmp_path / "stay-new.txt").exists()
        assert not (tmp_path / "cross-new.txt").exists()

    def test_the_cross_device_refusal_escapes_the_path(self, tmp_path, monkeypatch):
        # Behavior: the path the cross-device refusal names is escaped, as
        # a preview escapes it (AD-34).
        # Bug caught: the name of the entry on another filesystem comes
        # from the source tree, and an ESC in it reached the terminal raw.
        # Expected values: "cross" then ESC [ 2 J, shown with \x1b; the
        # root's own text has nothing to escape.
        name = "cross\x1b[2J"
        (tmp_path / name).write_text("b")
        cross_inode = (tmp_path / name).stat().st_ino
        real_device = dest_helper._device

        def fake_device(st):
            return real_device(st) + (1 if st.st_ino == cross_inode else 0)

        monkeypatch.setattr(dest_helper, "_device", fake_device)

        with pytest.raises(CrossDeviceMoveError) as exc_info:
            apply_moves(dir_moves=[], file_moves=[(name, "new")], dest_root=tmp_path)

        assert exc_info.value.strerror == (
            f"path {tmp_path}/cross\\x1b[2J is on a different filesystem than "
            f"dest_root {tmp_path}"
        )

    @pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
    def test_a_root_that_cannot_be_opened_is_an_error_naming_it(self, tmp_path):
        # Behavior: a destination root that exists but cannot be reached is
        # a PermissionError that names the root.
        # Bug caught: reporting the move as skipped, as for a root that
        # does not exist yet, and going on to rsync.
        root = tmp_path / "locked" / "root"
        root.mkdir(parents=True)
        (tmp_path / "locked").chmod(0)
        try:
            with pytest.raises(PermissionError) as exc_info:
                apply_moves(dir_moves=[], file_moves=[("a", "b")], dest_root=root)
        finally:
            (tmp_path / "locked").chmod(0o755)

        assert exc_info.value.filename == str(root)

    def test_5th_h2_preflight_passes_when_all_paths_share_dest_dev(self, tmp_path):
        # Sanity: when all source/dest paths are on the same filesystem (the
        # normal case), pre-flight is a no-op and apply_moves proceeds.
        (tmp_path / "a.txt").write_text("x")
        result = apply_moves(
            dir_moves=[],
            file_moves=[("a.txt", "b.txt")],
            dest_root=tmp_path,
        )
        assert result.files_moved == 1
        assert (tmp_path / "b.txt").read_text() == "x"

    def test_5th_partial_replay_recovers_idempotently_on_rerun(self, tmp_path):
        # Verifies the load-bearing self-healing claim from architectural
        # decision 9: if apply_moves was killed mid-flight on a previous
        # run, the dest now has SOME files at their new paths and the rest
        # at their old paths. The next run computes the same plan against
        # the unchanged source baseline; _move_no_clobber must skip the
        # already-moved files (target exists) and apply the rest, with no
        # error. Until this test, this behavior was claimed but unverified.
        for i in range(6):
            (tmp_path / f"old_{i}.txt").write_text(f"content {i}")
        # Simulate a prior killed run: pre-apply the first three moves.
        for i in range(3):
            (tmp_path / f"old_{i}.txt").rename(tmp_path / f"new_{i}.txt")
        # Sanity: dest is in mid-flight state.
        assert all((tmp_path / f"new_{i}.txt").exists() for i in range(3))
        assert all((tmp_path / f"old_{i}.txt").exists() for i in range(3, 6))

        result = apply_moves(
            dir_moves=[],
            file_moves=[(f"old_{i}.txt", f"new_{i}.txt") for i in range(6)],
            dest_root=tmp_path,
        )
        # First 3 already at destination → counted as skipped (target exists).
        assert result.skipped == 3, f"expected 3 already-moved skips, got {result}"
        # Remaining 3 still needed renaming → counted as moved.
        assert result.files_moved == 3, f"expected 3 fresh moves, got {result}"
        # Final state: all 6 at their new paths.
        for i in range(6):
            assert (tmp_path / f"new_{i}.txt").read_text() == f"content {i}"
            assert not (tmp_path / f"old_{i}.txt").exists()

    def test_missing_source_is_skipped_not_fatal(self, tmp_path):
        # If the dest tree is missing a path that the diff says was moved,
        # that means rsync hasn't put it there yet (first backup, or new file).
        # Replay should skip it gracefully.
        result = apply_moves(
            dir_moves=[],
            file_moves=[("never_existed.txt", "wont_exist.txt")],
            dest_root=tmp_path,
        )
        assert result.files_moved == 0
        assert result.skipped == 1


class TestMovesStayInsideTheDestination:
    """os.rename follows a symlinked directory in the backup out of it."""

    @staticmethod
    def _layout(tmp_path):
        """Return (dest, outside), with dest/link a symlink to ../outside."""
        dest, outside = tmp_path / "dest", tmp_path / "outside"
        dest.mkdir()
        outside.mkdir()
        os.symlink("../outside", dest / "link")
        return dest, outside

    def test_old_path_through_a_symlink_is_skipped(self, tmp_path):
        # Behavior: a move whose old path runs through a symlink in the
        # backup is skipped; the file the symlink reaches stays put.
        # Bug caught: os.rename followed dest/link and moved
        # outside/victim.txt into the backup. A tampered snapshot row
        # "link/victim.txt" did exactly that end to end, past the row path
        # check, because the path itself is normalized (reproduced
        # 2026-10-19).
        # Expected values: the fixture files written here.
        dest, outside = self._layout(tmp_path)
        (outside / "victim.txt").write_text("outside")

        result = apply_moves(
            dir_moves=[],
            file_moves=[("link/victim.txt", "new.txt")],
            dest_root=dest,
        )

        assert (outside / "victim.txt").read_text() == "outside"
        assert not (dest / "new.txt").exists()
        assert result == ReplayResult(dirs_moved=0, files_moved=0, skipped=1)

    @pytest.mark.parametrize("kind", ["file", "directory"])
    def test_new_path_through_a_symlink_is_skipped(self, tmp_path, kind):
        # Behavior: a move whose new path runs through a symlink in the
        # backup is skipped; nothing is written where the symlink points.
        # Bug caught: after a source symlink was replaced by a real
        # directory and a file moved into it, os.rename followed the
        # backup's stale symlink and wrote the file outside the backup, with
        # no tampering involved (reproduced 2026-10-19). The directory case
        # catches a check made only in the file-move loop.
        # Expected values: the fixture files written here.
        dest, outside = self._layout(tmp_path)
        if kind == "file":
            (dest / "a").write_text("a")
        else:
            (dest / "a").mkdir()
            (dest / "a" / "f.txt").write_text("a")
        moves = [("a", "link/a")]

        result = apply_moves(
            dir_moves=moves if kind == "directory" else [],
            file_moves=moves if kind == "file" else [],
            dest_root=dest,
        )

        assert list(outside.iterdir()) == []
        assert (dest / "a").exists()
        assert result.skipped == 1
        assert result.files_moved + result.dirs_moved == 0

    def test_destination_reached_through_a_symlink_still_replays(self, tmp_path):
        # Behavior: when dest_root itself is reached through a symlink (a
        # symlinked mount point, or macOS's /var), moves still apply.
        # Bug caught: comparing each parent's real path against the
        # unresolved dest_root would skip every move for such a backup, so
        # rsync would re-send every renamed file.
        # Expected values: the fixture files written here.
        real = tmp_path / "real_dest"
        (real / "sub").mkdir(parents=True)
        (real / "sub" / "a.txt").write_text("a")
        dest = tmp_path / "dest_link"
        os.symlink(real, dest)

        result = apply_moves(
            dir_moves=[], file_moves=[("sub/a.txt", "sub/b.txt")], dest_root=dest
        )

        assert (real / "sub" / "b.txt").read_text() == "a"
        assert not (real / "sub" / "a.txt").exists()
        assert result.files_moved == 1


class TestPlanReplay:
    def test_file_steps_follow_directory_steps_and_start_where_those_left_them(self):
        # Behavior: directories are renamed first, and a file's old path is
        # rewritten for the directory renamed before it; the checks are the
        # paths as the backup has them before any rename.
        # Bug caught: a file step naming old/f.txt would find nothing once
        # "old" is "new", so rsync would re-send the file; checks taken
        # from the rewritten paths would examine names that do not exist
        # yet and miss a filesystem boundary.
        plan = plan_replay(
            dir_moves=[("old", "new")],
            file_moves=[("old/f.txt", "new/g.txt"), ("a", "b")],
        )

        assert plan == ReplayPlan(
            checks=("old", "new", "old/f.txt", "new/g.txt", "a", "b"),
            steps=(("old", "new"), ("new/f.txt", "new/g.txt"), ("a", "b")),
            dir_steps=1,
        )

    def test_a_swap_goes_through_a_temporary_name_and_counts_as_directory_steps(self):
        # Behavior: two directories that trade names take three renames,
        # all of them directory steps, and none of the temporary names is
        # among the checks.
        # Bug caught: counting only the two moves as directory steps would
        # tally the third rename as a file move.
        # Expected values: a -> tmp is not needed; b -> tmp, a -> b,
        # tmp -> a (or the mirror image), so 3 steps ending on both names.
        plan = plan_replay(dir_moves=[("a", "b"), ("b", "a")], file_moves=[])

        assert plan.dir_steps == len(plan.steps) == 3
        assert {new for _old, new in plan.steps if "__mvtmp__" not in new} == {
            "a",
            "b",
        }
        assert plan.checks == ("a", "b")

    def test_no_moves_is_an_empty_plan(self):
        # Behavior: with nothing to move there is nothing to check and
        # nothing to rename.
        # Bug caught: planning that assumes at least one move (an index
        # into an empty list, a temporary name made for nothing) raises, or
        # invents a step, on a run that has none.
        assert plan_replay([], []) == ReplayPlan(checks=(), steps=(), dir_steps=0)


class TestTally:
    def test_counts_by_kind_of_step_and_outcome(self, caplog):
        # Behavior: a moved step counts as a directory or a file by its
        # position; every other outcome counts as skipped, and the two that
        # mean rsync re-sends data are logged as warnings.
        # Bug caught: counting by outcome alone would report directory
        # renames as file moves.
        # Expected values: steps 0-1 are directories (1 moved, 1 skipped);
        # steps 2-4 are files (1 moved, 2 skipped).
        plan = ReplayPlan(
            checks=(),
            steps=(
                ("d1", "e1"),
                ("d2", "e2"),
                ("f1", "g1"),
                ("f2", "g2"),
                ("f3", "g3"),
            ),
            dir_steps=2,
        )

        with caplog.at_level("WARNING"):
            result = tally(
                plan, ["moved", "symlink", "moved", "exists", "missing"], "/backup"
            )

        assert result == ReplayResult(dirs_moved=1, files_moved=1, skipped=3)
        assert caplog.messages == [
            "replay: d2 -> e2 runs through a symlink in the destination /backup, "
            "skipping",
            "replay: destination exists, skipping: g2 in /backup",
        ]

    def test_the_names_in_its_log_lines_are_escaped(self, caplog):
        # Behavior: the paths in the replay's warnings, and in its debug
        # line for a missing source, are escaped as a preview escapes them
        # (AD-34).
        # Bug caught: the names come from the source tree (a downloaded
        # archive, say); a name holding an ESC and a newline went into the
        # log raw, where it could restyle the terminal or fake a log line.
        # Expected values: by display_name's rules, ESC is \x1b and a
        # newline \n; the destination is not a name from the source.
        plan = ReplayPlan(
            checks=(),
            steps=(
                ("a\x1b[2J\nINFO fake line", "b\x1b[2J"),
                ("c", "taken\n"),
                ("gone\x1b", "x"),
            ),
            dir_steps=0,
        )

        with caplog.at_level("DEBUG"):
            tally(plan, ["symlink", "exists", "missing"], "/backup")

        assert caplog.messages == [
            "replay: a\\x1b[2J\\nINFO fake line -> b\\x1b[2J runs through a "
            "symlink in the destination /backup, skipping",
            "replay: destination exists, skipping: taken\\n in /backup",
            "replay: source missing, skipping: gone\\x1b in /backup",
        ]

    def test_an_outcome_for_every_step_or_none(self):
        # Bug caught: a short list of outcomes, from a reply cut off
        # half-way, must not be tallied as if the rest had been skipped.
        plan = ReplayPlan(checks=(), steps=(("a", "b"), ("c", "d")), dir_steps=0)

        with pytest.raises(ValueError):
            tally(plan, ["moved"], "/backup")


def _exchange():
    """Return a function that atomically swaps two names, or skip (Linux only)."""
    try:
        renameat2 = ctypes.CDLL(None, use_errno=True).renameat2
    except (OSError, AttributeError):
        pytest.skip("no renameat2 on this platform")
    at_fdcwd, rename_exchange = -100, 2

    def exchange(a: Path, b: Path) -> bool:
        return (
            renameat2(
                at_fdcwd, os.fsencode(a), at_fdcwd, os.fsencode(b), rename_exchange
            )
            == 0
        )

    return exchange


class TestFaultsFixedByTheHelper:
    """Faults 3 to 6 of the 2026-11-28 design, each failing on the code before it."""

    def test_a_link_swapped_in_during_the_replay_is_never_followed(self, tmp_path):
        # Behavior: while another thread keeps swapping a folder of the
        # backup for a symlink that leads out of it, no replayed file ever
        # lands outside.
        # Bug caught (fault 3): the replay checked the path for symlinks and
        # then renamed by path; a link put in place between the two was
        # followed, and the file left the backup.
        # Expected values: nothing outside after 300 moves. On the old code
        # a file landed outside within the first few.
        exchange = _exchange()
        dest, outside = tmp_path / "dest", tmp_path / "outside"
        (dest / "slot").mkdir(parents=True)
        outside.mkdir()
        os.symlink("../outside", dest / "alt")
        if not exchange(dest / "slot", dest / "alt"):
            pytest.skip("this filesystem cannot swap two names atomically")
        stop = threading.Event()

        def keep_swapping():
            while not stop.is_set():
                exchange(dest / "slot", dest / "alt")

        swapper = threading.Thread(target=keep_swapping, daemon=True)
        swapper.start()
        try:
            for i in range(300):
                (dest / f"f{i}").write_text("x")
                apply_moves(
                    dir_moves=[],
                    file_moves=[(f"f{i}", f"slot/f{i}")],
                    dest_root=dest,
                )
                if any(outside.iterdir()):
                    break
        finally:
            stop.set()
            swapper.join()

        assert list(outside.iterdir()) == []

    def test_a_file_where_a_parent_should_be_skips_the_move(self, tmp_path):
        # Behavior: when the backup still has a file where the new path
        # needs a folder, the move is skipped and rsync does the rest.
        # Bug caught (fault 4): NotADirectoryError escaped and refused every
        # run after a file was replaced by a folder of the same name with
        # another file moved into it (reproduced end to end 2026-11-28).
        (tmp_path / "f").write_text("moved")
        (tmp_path / "blocker").write_text("a file")

        result = apply_moves(
            dir_moves=[], file_moves=[("f", "blocker/f")], dest_root=tmp_path
        )

        assert result == ReplayResult(dirs_moved=0, files_moved=0, skipped=1)
        assert (tmp_path / "blocker").read_text() == "a file"
        assert (tmp_path / "f").read_text() == "moved"

    def test_a_renamed_symlink_to_another_filesystem_is_renamed(
        self, tmp_path, other_filesystem
    ):
        # Behavior: a symlink is renamed like any entry, wherever it points.
        # Bug caught (fault 5): the check before the first rename followed
        # the link, saw the target's filesystem, and refused the run as a
        # cross-device move, every time.
        target = other_filesystem / "t"
        target.write_text("t")
        os.symlink(target, tmp_path / "ln")

        result = apply_moves(
            dir_moves=[], file_moves=[("ln", "ln2")], dest_root=tmp_path
        )

        assert result == ReplayResult(dirs_moved=0, files_moved=1, skipped=0)
        assert os.readlink(tmp_path / "ln2") == str(target)

    def test_a_stale_symlinked_folder_to_another_filesystem_skips_the_move(
        self, tmp_path, other_filesystem
    ):
        # Behavior: a move into a folder that the backup still has as a
        # symlink is skipped, wherever the link points; rsync then replaces
        # the link with the folder.
        # Bug caught (fault 6): the check resolved the new path through the
        # stale link, saw another filesystem, and refused every run
        # (reproduced 2026-10-19), though the replay never follows the link.
        (tmp_path / "a").write_text("a")
        os.symlink(other_filesystem, tmp_path / "link")

        result = apply_moves(
            dir_moves=[], file_moves=[("a", "link/a")], dest_root=tmp_path
        )

        assert result == ReplayResult(dirs_moved=0, files_moved=0, skipped=1)
        assert list(other_filesystem.iterdir()) == []
        assert (tmp_path / "a").read_text() == "a"
