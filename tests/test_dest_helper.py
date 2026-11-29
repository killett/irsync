"""dest_helper: what irsync does on a backup, on real trees."""

import errno
import io
import os
import stat
from pathlib import Path

import pytest

from irsync import dest_helper, remote
from irsync.dest_helper import BadRequest, CrossDevice, Failed, look, run_steps

_T = 1_700_000_000_123_456_789

_NOT_ROOT = pytest.mark.skipif(
    os.geteuid() == 0, reason="root ignores directory permissions"
)


def _file(path: Path, content: bytes = b"data", mtime_ns: int = _T) -> Path:
    """Create ``path`` holding ``content`` with a known mtime."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


def _look(root: Path, *paths: str) -> list:
    """Ask the helper about ``paths`` under ``root``; return its answers."""
    return list(look(os.fsencode(root), [os.fsencode(p) for p in paths]))


def _steps(root: Path, *steps: tuple[str, str], checks: tuple[str, ...] = ()) -> list:
    """Have the helper carry out ``steps`` under ``root``; return the outcomes."""
    return list(
        run_steps(
            os.fsencode(root),
            [os.fsencode(p) for p in checks],
            [(os.fsencode(old), os.fsencode(new)) for old, new in steps],
        )
    )


def _no_access(*_args, **_kwargs):
    raise AssertionError("the backup was accessed")


class _Recorder:
    """Record every name the helper opens or examines relative to a directory."""

    def __init__(self, monkeypatch):
        self.names: list[bytes] = []
        real_open, real_stat = os.open, os.stat

        def recording_open(path, flags, mode=0o777, *, dir_fd=None):
            if dir_fd is not None:
                self.names.append(path)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        def recording_stat(path, *, dir_fd=None, follow_symlinks=True):
            if dir_fd is not None:
                self.names.append(path)
            return real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

        monkeypatch.setattr(dest_helper.os, "open", recording_open)
        monkeypatch.setattr(dest_helper.os, "stat", recording_stat)


class _Descriptors:
    """Track the descriptors the helper holds: which are open, and the most at once."""

    def __init__(self, monkeypatch):
        self.live: set[int] = set()
        self.peak = 0
        real_close = os.close

        def tracking(real):
            def opener(*args, **kwargs):
                fd = real(*args, **kwargs)
                self.live.add(fd)
                self.peak = max(self.peak, len(self.live))
                return fd

            return opener

        def closing(fd):
            self.live.discard(fd)
            real_close(fd)

        monkeypatch.setattr(dest_helper.os, "open", tracking(os.open))
        monkeypatch.setattr(dest_helper.os, "dup", tracking(os.dup))
        monkeypatch.setattr(dest_helper.os, "close", closing)


class TestLook:
    def test_answers_come_in_the_order_asked(self, tmp_path):
        # Behavior: one answer per path, in the order of the request, each
        # the entry's own type, size and mtime.
        # Bug caught: a reply identifies an item by its position alone, so
        # answers given in sorted order would be attached to the wrong
        # paths; stat instead of lstat would report the symlink as the file
        # it points to.
        # Expected values: the 5-byte content and the mtime set by hand; a
        # FIFO stands for every entry that is none of the three types.
        _file(tmp_path / "f.bin", b"12345")
        (tmp_path / "d").mkdir()
        os.symlink("f.bin", tmp_path / "link")
        os.mkfifo(tmp_path / "pipe")

        answers = _look(tmp_path, "pipe", "f.bin", "nope", "link", "d")

        assert [a and a[0] for a in answers] == ["o", "f", None, "l", "d"]
        assert answers[1] == ("f", 5, _T)

    def test_nothing_there_is_an_answer(self, tmp_path):
        # Behavior: a missing path, a path under a missing folder, and a
        # path under a regular file are all absent.
        # Bug caught: letting ENOENT or ENOTDIR escape would refuse a run
        # over a backup that never received a folder.
        _file(tmp_path / "plain.txt")

        assert _look(tmp_path, "gone.txt", "gone/deep/file.txt", "plain.txt/child") == [
            None,
            None,
            None,
        ]

    @pytest.mark.parametrize("kind", ["missing", "a file"])
    def test_a_root_that_is_no_directory_holds_nothing(self, tmp_path, kind):
        # Behavior: a root that does not exist yet, or is not a directory,
        # holds nothing.
        # Bug caught: raising for a destination rsync is about to create.
        root = tmp_path / "root"
        if kind == "a file":
            root.write_text("not a directory")

        assert _look(root, "a", "b/c") == [None, None]

    def test_a_symlinked_folder_below_the_root_is_not_followed(self, tmp_path):
        # Behavior: a path that runs through a symlinked folder is absent,
        # at any depth; the symlink itself is reported as a symlink.
        # Bug caught: following the link would report a file outside the
        # backup as held there. link/sub catches a check of the immediate
        # parent alone, since "sub" is a real folder behind the link.
        # d/link, a link inside a real folder, catches a walk that refuses
        # a link only at the first level below the root.
        # Expected values: every victim exists through its link, so only
        # "not followed" explains None.
        root = tmp_path / "backup"
        root.mkdir()
        outside = tmp_path / "outside"
        _file(outside / "victim.txt")
        _file(outside / "sub" / "victim.txt")
        os.symlink(outside, root / "link")
        (root / "d").mkdir()
        os.symlink(outside, root / "d" / "link")
        assert (root / "link" / "sub" / "victim.txt").is_file()
        assert (root / "d" / "link" / "victim.txt").is_file()

        answers = _look(
            root, "link/victim.txt", "link/sub/victim.txt", "d/link/victim.txt", "link"
        )

        assert answers[:3] == [None, None, None]
        assert answers[3] is not None and answers[3][0] == "l"

    def test_a_symlink_on_the_way_to_the_root_is_followed(self, tmp_path):
        # Behavior: the root may be reached through a symlink (a symlinked
        # mount point).
        # Bug caught: refusing links in the root's own path would make every
        # file on such a backup look absent.
        real = tmp_path / "real-backup"
        _file(real / "f.bin", b"12345")
        os.symlink(real, tmp_path / "mount")

        assert _look(tmp_path / "mount", "f.bin") == [("f", 5, _T)]

    @_NOT_ROOT
    def test_a_folder_that_cannot_be_searched_fails_at_the_path_asked(self, tmp_path):
        # Behavior: a permission error is a failure, at the position of the
        # path that was asked about; the answers before it were given.
        # Bug caught: counting it as absent would list the backup's files
        # as created on the strength of an error; a wrong position would
        # name the wrong path in the refusal.
        # Expected values: position 1, the second path asked.
        _file(tmp_path / "ok.txt")
        locked = tmp_path / "locked"
        _file(locked / "f.bin")
        locked.chmod(0)
        answers = []
        try:
            with pytest.raises(Failed) as excinfo:
                for answer in look(os.fsencode(tmp_path), [b"ok.txt", b"locked/f.bin"]):
                    answers.append(answer)
        finally:
            locked.chmod(0o755)

        assert answers == [("f", 4, _T)]
        assert excinfo.value.index == 1
        assert excinfo.value.error.errno == errno.EACCES

    @_NOT_ROOT
    def test_a_folder_that_cannot_be_entered_fails_and_leaves_nothing_open(
        self, tmp_path, monkeypatch
    ):
        # Behavior: when a folder on the way cannot be entered for a reason
        # other than its absence, the look fails at the path asked about,
        # with every descriptor closed again.
        # Bug caught: counting the path as absent, on the strength of an
        # error; or leaving the walk's descriptor open when it raises.
        # Expected values: "sub" lies in a folder without search
        # permission, so entering it is EACCES; position 0.
        _file(tmp_path / "locked" / "sub" / "f.bin")
        (tmp_path / "locked").chmod(0)
        descriptors = _Descriptors(monkeypatch)
        try:
            with pytest.raises(Failed) as excinfo:
                _look(tmp_path, "locked/sub/f.bin")
        finally:
            (tmp_path / "locked").chmod(0o755)

        assert (excinfo.value.index, excinfo.value.error.errno) == (0, errno.EACCES)
        assert descriptors.live == set()

    @_NOT_ROOT
    def test_a_root_that_cannot_be_opened_is_not_an_empty_root(self, tmp_path):
        # Behavior: a root that exists but cannot be reached is an error of
        # its own, raised before any answer.
        # Bug caught: answering "absent" for every path under it would list
        # a whole backup as created.
        (tmp_path / "locked" / "root").mkdir(parents=True)
        (tmp_path / "locked").chmod(0)
        try:
            with pytest.raises(dest_helper.RootUnusable) as excinfo:
                _look(tmp_path / "locked" / "root", "a")
        finally:
            (tmp_path / "locked").chmod(0o755)

        assert excinfo.value.error.errno == errno.EACCES

    @_NOT_ROOT
    @pytest.mark.skipif(not hasattr(os, "O_PATH"), reason="needs O_PATH")
    def test_a_folder_that_can_be_searched_but_not_listed_is_looked_into(
        self, tmp_path
    ):
        # Behavior: a d--x--x--x folder is looked into, as a path lookup
        # would.
        # Bug caught: opening each directory for reading needs a permission
        # that lstat by path never needed, so a backup holding such a
        # folder would refuse every run that asks about it.
        _file(tmp_path / "xonly" / "sub" / "f.bin", b"12345")
        (tmp_path / "xonly").chmod(0o111)
        try:
            answers = _look(tmp_path, "xonly/sub/f.bin")
        finally:
            (tmp_path / "xonly").chmod(0o755)

        assert answers == [("f", 5, _T)]

    @pytest.mark.parametrize(
        "bad", [b"", b"/abs", b"a//b", b"a/../b", b"../a", b"./a", b"a/", b"a/."]
    )
    def test_a_bad_path_rejects_the_request_before_anything_is_examined(
        self, tmp_path, monkeypatch, bad
    ):
        # Behavior: an absolute path, or one with an empty, "." or ".."
        # component, rejects the whole request untouched, wherever it sits.
        # Bug caught: "../a" would be examined outside the backup; checking
        # paths one at a time would answer the good ones first.
        _file(tmp_path / "good")
        monkeypatch.setattr(dest_helper.os, "open", _no_access)

        with pytest.raises(BadRequest):
            list(look(os.fsencode(tmp_path), [b"good", bad]))

    def test_no_paths_means_no_access(self, tmp_path, monkeypatch):
        # Behavior: asking about nothing touches nothing.
        # Bug caught: opening the root first would wake the backup drive on
        # a run that has nothing to ask (AD-2).
        monkeypatch.setattr(dest_helper.os, "open", _no_access)

        assert list(look(os.fsencode(tmp_path), [])) == []

    def test_a_missing_folder_costs_one_lookup_whatever_lies_below(
        self, tmp_path, monkeypatch
    ):
        # Behavior: once a folder is known to be missing, nothing below it
        # is examined.
        # Bug caught: one lookup per row would examine every file of a
        # folder the backup does not have, on a first --no-exclude run over
        # a large cache tree.
        # Expected values: only "gone" itself is tried.
        recorder = _Recorder(monkeypatch)

        answers = _look(tmp_path, "gone/a", "gone/b", "gone/sub/deep/c")

        assert answers == [None, None, None]
        assert recorder.names == [b"gone"]

    def test_a_folder_found_missing_hides_only_what_lies_below_it(self, tmp_path):
        # Behavior: a folder remembered as missing makes the paths below it
        # absent, and no other path: not one in a folder whose name only
        # begins the same way, nor one beside it in the same parent.
        # Bug caught: matching a remembered folder as a prefix of the text,
        # without the "/" boundary, answers gone2/f as absent once "gone"
        # is known missing; remembering the parent ("d") instead of the
        # folder that is missing ("d/gone") does the same to d/other/f.
        # Rsync would then be said to create files the backup holds.
        # Expected values: d/other/f and gone2/f exist (4 bytes, the mtime
        # set by hand); d/gone and gone do not.
        _file(tmp_path / "d" / "other" / "f")
        _file(tmp_path / "gone2" / "f")

        answers = _look(tmp_path, "d/gone/a", "d/other/f", "gone/f", "gone2/f")

        assert answers == [None, ("f", 4, _T), None, ("f", 4, _T)]

    def test_paths_in_one_folder_walk_to_it_once(self, tmp_path, monkeypatch):
        # Behavior: consecutive paths in the same folder share one walk.
        # Bug caught: walking from the root again for every path costs the
        # folder's depth in opens per file.
        # Expected values: "d" and "e" opened once each, then one lstat per
        # file.
        for name in ("a", "b", "c"):
            _file(tmp_path / "d" / "e" / name)
        recorder = _Recorder(monkeypatch)

        answers = _look(tmp_path, "d/e/a", "d/e/b", "d/e/c")

        assert [a and a[0] for a in answers] == ["f", "f", "f"]
        assert recorder.names == [b"d", b"e", b"a", b"b", b"c"]

    def test_a_deep_path_holds_three_descriptors_at_most(self, tmp_path, monkeypatch):
        # Behavior: the walk holds the root, the directory it is in, and
        # for a moment the next one, however deep the path.
        # Bug caught: one descriptor per level runs out of descriptors on a
        # deep tree (the default limit is 1024).
        # Expected values: 50 levels, 3 descriptors.
        deep = "/".join(["d"] * 50)
        _file(tmp_path / deep / "f.bin", b"12345")
        descriptors = _Descriptors(monkeypatch)

        answers = _look(tmp_path, f"{deep}/f.bin")

        assert answers == [("f", 5, _T)]
        assert descriptors.peak == 3
        assert descriptors.live == set()

    @pytest.mark.parametrize(
        "paths",
        [
            ["d/f.bin"],
            ["gone/f.bin"],
            ["d/gone/f.bin"],
            ["link/f.bin"],
            ["file/f.bin"],
            ["d/f.bin", "e/f.bin"],
        ],
    )
    def test_every_descriptor_is_closed_again(self, tmp_path, monkeypatch, paths):
        # Behavior: whatever stops a walk, and however many folders are
        # visited, nothing stays open afterwards.
        # Bug caught: a walk that ends at a missing or symlinked folder
        # returned without closing the directory it had reached, and moving
        # on to the next folder left the previous one open: one leak per
        # folder, on a request that names a million paths.
        _file(tmp_path / "d" / "f.bin")
        _file(tmp_path / "e" / "f.bin")
        _file(tmp_path / "file")
        os.symlink("d", tmp_path / "link")
        descriptors = _Descriptors(monkeypatch)

        _look(tmp_path, *paths)

        assert descriptors.live == set()

    def test_names_are_bytes(self, tmp_path):
        # Behavior: a name with a newline, a quote, or bytes that are not
        # UTF-8 is looked at like any other.
        # Bug caught: decoding names with the locale's encoding fails on a
        # remote whose locale is not the source's.
        names = [b"new\nline", b"it's", b"caf\xe9"]
        root = os.fsencode(tmp_path)
        try:
            for name in names:
                with open(os.path.join(root, name), "wb") as f:
                    f.write(b"12345")
        except OSError as e:
            pytest.skip(f"this filesystem refuses the name: {e}")

        answers = list(look(root, names))

        assert [a and a[:2] for a in answers] == [("f", 5)] * 3


def _backup_with_a_link_out(tmp_path: Path) -> tuple[Path, Path]:
    """Return (root, outside), with root/link a symlink to ../outside."""
    root, outside = tmp_path / "backup", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    os.symlink("../outside", root / "link")
    return root, outside


@pytest.fixture(params=["kernel", "fallback"])
def no_overwrite(request, monkeypatch):
    """Run a test on both ways of not overwriting: renameat2, and look-then-rename."""
    if request.param == "kernel":
        if dest_helper._noreplace_rename() is None:
            pytest.skip("no renameat2 on this platform")
    else:
        monkeypatch.setattr(dest_helper, "_noreplace_rename", lambda: None)
    return request.param


class TestSteps:
    def test_a_file_is_renamed_and_missing_parents_are_created(
        self, tmp_path, no_overwrite
    ):
        # Behavior: the entry itself moves (same inode), into parents that
        # are created on the way.
        # Bug caught: a copy would get a new inode; a rename without the
        # parents would fail with ENOENT.
        ino = _file(tmp_path / "a.txt", b"12345").stat().st_ino

        assert _steps(tmp_path, ("a.txt", "deep/nested/b.txt")) == ["moved"]

        moved = tmp_path / "deep" / "nested" / "b.txt"
        assert (moved.stat().st_ino, moved.read_bytes()) == (ino, b"12345")
        assert not (tmp_path / "a.txt").exists()

    def test_parents_made_on_the_way_are_for_the_owner_only(self, tmp_path):
        # Behavior: every directory a step creates has mode 0700, whatever
        # the umask would allow; rsync sets its real mode afterwards.
        # Bug caught: os.mkdir's default mode leaves the choice to the
        # umask (0755 under 022), so a directory that is private on the
        # source can be listed on the backup until rsync has corrected it,
        # and for good if rsync then fails.
        # Expected values: 0700 from the design; the umask is cleared, so a
        # directory has exactly the mode the helper asked for (0777 before).
        _file(tmp_path / "a.txt")
        before = os.umask(0)
        try:
            assert _steps(tmp_path, ("a.txt", "deep/nested/b.txt")) == ["moved"]
        finally:
            os.umask(before)

        modes = [
            stat.S_IMODE((tmp_path / made).stat().st_mode)
            for made in ("deep", "deep/nested")
        ]
        assert modes == [0o700, 0o700]

    def test_steps_run_in_order_each_on_what_the_last_one_left(self, tmp_path):
        # Behavior: a directory is renamed with its contents, and a later
        # step finds a file at its new place.
        # Bug caught: carrying the steps out in any other order, or against
        # the tree as it was at the start, would miss new/f.txt.
        _file(tmp_path / "old" / "f.txt", b"hi")

        outcomes = _steps(tmp_path, ("old", "new"), ("new/f.txt", "new/g.txt"))

        assert outcomes == ["moved", "moved"]
        assert (tmp_path / "new" / "g.txt").read_bytes() == b"hi"
        assert not (tmp_path / "old").exists()

    @pytest.mark.parametrize(
        "old", ["gone.txt", "gone/f.txt", "plain.txt/f.txt"], ids=str
    )
    def test_a_source_that_is_not_there_is_missing_and_creates_nothing(
        self, tmp_path, no_overwrite, old
    ):
        # Behavior: when the old path, or a folder on the way to it, is not
        # there, the step is skipped and no folder is created for it.
        # Bug caught: creating the new path's parents first would leave
        # empty folders on the backup for every move it never received.
        _file(tmp_path / "plain.txt")

        assert _steps(tmp_path, (old, "deep/nested/new.txt")) == ["missing"]
        assert not (tmp_path / "deep").exists()

    @pytest.mark.parametrize("target", ["file", "directory", "dangling symlink"])
    def test_nothing_is_overwritten(self, tmp_path, no_overwrite, target):
        # Behavior: a step onto a name that is taken is skipped, whatever
        # holds the name; both entries stay as they were.
        # Bug caught: a plain rename replaces a file, an empty directory and
        # a dangling symlink without a word.
        _file(tmp_path / "src.txt", b"src")
        dst = tmp_path / "dst"
        if target == "file":
            dst.write_bytes(b"kept")
        elif target == "directory":
            dst.mkdir()
        else:
            os.symlink("nowhere", dst)
        before = os.lstat(dst).st_ino

        assert _steps(tmp_path, ("src.txt", "dst")) == ["exists"]

        assert os.lstat(dst).st_ino == before
        assert (tmp_path / "src.txt").read_bytes() == b"src"

    def test_the_kernel_refuses_a_name_taken_after_any_look(
        self, tmp_path, monkeypatch
    ):
        # Behavior: with renameat2 a file created at the new name at the
        # last moment is still not replaced.
        # Bug caught: looking first and renaming afterwards replaces what
        # another process created in between, and so does a renameat2
        # called without RENAME_NOREPLACE.
        # Expected values: the late file's own content survives.
        real_renameat2 = dest_helper._noreplace_rename()
        if real_renameat2 is None:
            pytest.skip("no renameat2 on this platform")
        _file(tmp_path / "src.txt", b"src")

        def late_arrival(old_fd, old_name, new_fd, new_name, flags):
            # Nothing the helper does comes between this and the kernel's
            # own rename, so no look of its own can have seen the file.
            (tmp_path / "dst.txt").write_bytes(b"late")
            return real_renameat2(old_fd, old_name, new_fd, new_name, flags)

        monkeypatch.setattr(dest_helper, "_noreplace_rename", lambda: late_arrival)

        assert _steps(tmp_path, ("src.txt", "dst.txt")) == ["exists"]
        assert (tmp_path / "dst.txt").read_bytes() == b"late"
        assert (tmp_path / "src.txt").read_bytes() == b"src"

    @pytest.mark.parametrize(
        "refusal", [errno.EINVAL, errno.ENOSYS], ids=errno.errorcode.get
    )
    def test_a_kernel_that_refuses_the_flag_falls_back_to_looking_first(
        self, tmp_path, monkeypatch, refusal
    ):
        # Behavior: when renameat2 is there but answers EINVAL (a
        # filesystem without RENAME_NOREPLACE) or ENOSYS (a kernel without
        # the call), the step looks first and then renames: a free name is
        # renamed to, a taken one is left alone.
        # Bug caught: raising that errno as a failure would stop every
        # replay on such a backup at its first step (the fixture
        # "no_overwrite" reaches the fallback only with no renameat2 at
        # all, so it cannot see this).
        # Expected values: the stand-in answers as such a kernel does, -1
        # with the errno set, and both steps reach it.
        ctypes = pytest.importorskip("ctypes")
        asked = []

        def refusing(old_fd, old_name, new_fd, new_name, flags):
            asked.append(new_name)
            ctypes.set_errno(refusal)
            return -1

        monkeypatch.setattr(dest_helper, "_noreplace_rename", lambda: refusing)
        _file(tmp_path / "a", b"a")
        _file(tmp_path / "c", b"c")
        _file(tmp_path / "taken", b"kept")

        assert _steps(tmp_path, ("a", "b"), ("c", "taken")) == ["moved", "exists"]

        assert asked == [b"b", b"taken"]
        assert (tmp_path / "b").read_bytes() == b"a"
        assert not (tmp_path / "a").exists()
        assert (tmp_path / "taken").read_bytes() == b"kept"
        assert (tmp_path / "c").read_bytes() == b"c"

    def test_a_source_that_vanishes_at_the_last_moment_is_missing(
        self, tmp_path, monkeypatch, no_overwrite
    ):
        # Behavior: an entry removed by another process after it was looked
        # at ends its step as "missing", like one that was never there.
        # Bug caught: the rename's ENOENT escaped as an error and refused
        # the run over a file that no longer needs moving.
        _file(tmp_path / "src.txt")
        real_rename = dest_helper._rename

        def vanish_then_rename(old_fd, old_name, new_fd, new_name):
            (tmp_path / "src.txt").unlink()
            return real_rename(old_fd, old_name, new_fd, new_name)

        monkeypatch.setattr(dest_helper, "_rename", vanish_then_rename)

        assert _steps(tmp_path, ("src.txt", "dst.txt")) == ["missing"]
        assert list(tmp_path.iterdir()) == []

    def test_a_file_where_a_parent_should_be_is_in_the_way(
        self, tmp_path, no_overwrite
    ):
        # Behavior: when a non-directory sits where a parent of the new
        # path should be, the step is skipped.
        # Bug caught: this raised NotADirectoryError and refused every run
        # after a file was replaced by a folder of the same name with
        # another file moved into it (reproduced 2026-11-28).
        _file(tmp_path / "f", b"moved")
        _file(tmp_path / "blocker", b"a file")

        outcomes = _steps(tmp_path, ("f", "blocker/f"), checks=("f", "blocker/f"))

        assert outcomes == ["exists"]
        assert (tmp_path / "blocker").read_bytes() == b"a file"
        assert (tmp_path / "f").read_bytes() == b"moved"

    @pytest.mark.parametrize(
        "step",
        [("link/victim.txt", "new.txt"), ("a", "link/a"), ("a", "link/sub/a")],
        ids=["old", "new", "new, deeper"],
    )
    def test_a_symlinked_folder_on_either_path_is_never_followed(
        self, tmp_path, no_overwrite, step
    ):
        # Behavior: a step whose old or new path runs through a symlinked
        # folder is skipped; nothing outside the backup is moved or made.
        # Bug caught: os.rename follows the link, moving outside/victim.txt
        # into the backup or writing the backup's file outside it (both
        # reproduced 2026-10-19).
        root, outside = _backup_with_a_link_out(tmp_path)
        _file(outside / "victim.txt", b"outside")
        _file(root / "a", b"a")

        assert _steps(root, step) == ["symlink"]

        assert sorted(p.name for p in outside.iterdir()) == ["victim.txt"]
        assert (root / "a").read_bytes() == b"a"
        assert not (root / "new.txt").exists()

    def test_a_link_put_in_place_after_the_walk_is_not_followed(
        self, tmp_path, monkeypatch
    ):
        # Behavior: the rename is made relative to the directory already
        # open, so replacing that directory's name by a symlink afterwards
        # changes nothing.
        # Bug caught: checking the path for symlinks and then renaming by
        # path follows a link put in place between the two, out of the
        # backup.
        # Expected values: the file lands in the real directory, wherever
        # its name has gone, and nothing lands outside.
        root, outside = _backup_with_a_link_out(tmp_path)
        _file(root / "a", b"a")
        (root / "slot").mkdir()
        real_rename = dest_helper._rename

        def swap_then_rename(old_fd, old_name, new_fd, new_name):
            (root / "slot").rename(root / "slot.real")
            os.symlink("../outside", root / "slot")
            return real_rename(old_fd, old_name, new_fd, new_name)

        monkeypatch.setattr(dest_helper, "_rename", swap_then_rename)

        assert _steps(root, ("a", "slot/a")) == ["moved"]
        assert list(outside.iterdir()) == []
        assert (root / "slot.real" / "a").read_bytes() == b"a"

    def test_a_link_that_appears_where_a_parent_is_being_made_is_not_followed(
        self, tmp_path, monkeypatch
    ):
        # Behavior: if a symlink turns up at the name of a parent the step
        # is about to create, the step is skipped.
        # Bug caught: entering the new parent without O_NOFOLLOW would
        # follow a link another process created first, and the file would
        # be renamed out of the backup.
        root, outside = _backup_with_a_link_out(tmp_path)
        _file(root / "a", b"a")

        def someone_was_first(name, mode=0o777, *, dir_fd=None):
            os.symlink("../outside", root / os.fsdecode(name))
            raise FileExistsError(errno.EEXIST, "File exists")

        monkeypatch.setattr(dest_helper.os, "mkdir", someone_was_first)

        assert _steps(root, ("a", "newdir/a")) == ["symlink"]
        assert list(outside.iterdir()) == []
        assert (root / "a").read_bytes() == b"a"

    @pytest.mark.parametrize(
        ("step", "outcome"),
        [
            (("gone", "link/x"), "symlink"),
            (("link/gone", "taken"), "symlink"),
            (("gone", "taken"), "missing"),
            (("gone", "blocker/x"), "missing"),
        ],
        ids=str,
    )
    def test_the_first_outcome_that_applies_wins(self, tmp_path, step, outcome):
        # Behavior: symlink before missing before exists, the order the
        # replay has always had.
        # Bug caught: reporting a step through a symlink as merely missing
        # would drop the warning that says why rsync re-sends the file.
        root, _outside = _backup_with_a_link_out(tmp_path)
        _file(root / "taken")
        _file(root / "blocker")

        assert _steps(root, step) == [outcome]

    def test_a_root_that_does_not_exist_holds_nothing_to_rename(self, tmp_path):
        # Bug caught: raising for a destination rsync is about to create.
        assert _steps(tmp_path / "not-yet", ("a", "b"), ("c", "d")) == [
            "missing",
            "missing",
        ]

    def test_no_steps_means_no_access(self, tmp_path, monkeypatch):
        # Behavior: with nothing to rename, nothing is touched, whatever
        # the checks list.
        # Bug caught: opening the root first would wake the backup drive
        # for a replay that has nothing to do.
        monkeypatch.setattr(dest_helper.os, "open", _no_access)

        assert _steps(tmp_path, checks=("a", "b")) == []

    @pytest.mark.parametrize("where", ["old", "new", "check"])
    def test_a_bad_path_rejects_the_request_before_anything_is_touched(
        self, tmp_path, where
    ):
        # Behavior: one path with a ".." component, as an old path, a new
        # path or a path to check, rejects the whole request; the good step
        # before it is not carried out.
        # Bug caught: "../x" as a new path would rename a backup file out
        # of the backup; validating step by step would rename "a" first.
        _file(tmp_path / "backup" / "a")
        _file(tmp_path / "backup" / "b")
        bad = "../escaped"
        steps = [("a", "a2"), ("b", "b2")]
        checks: tuple[str, ...] = ()
        if where == "old":
            steps[1] = (bad, "b2")
        elif where == "new":
            steps[1] = ("b", bad)
        else:
            checks = (bad,)

        with pytest.raises(BadRequest):
            _steps(tmp_path / "backup", *steps, checks=checks)

        assert sorted(p.name for p in (tmp_path / "backup").iterdir()) == ["a", "b"]
        assert not (tmp_path / "escaped").exists()

    @_NOT_ROOT
    def test_a_step_that_fails_stops_there_and_keeps_what_was_done(self, tmp_path):
        # Behavior: an unexpected error is reported at its step; the steps
        # before it stay, the steps after it are not tried.
        # Bug caught: a wrong position names the wrong file in the refusal;
        # carrying on past an error would leave a state no rerun expects.
        # Expected values: step 1 fails with EACCES (its folder is
        # read-only), step 0 was done, step 2 was not.
        for name in ("a", "ro/b", "c"):
            _file(tmp_path / name)
        (tmp_path / "ro").chmod(0o555)
        outcomes = []
        try:
            with pytest.raises(Failed) as excinfo:
                for outcome in run_steps(
                    os.fsencode(tmp_path),
                    [],
                    [(b"a", b"a2"), (b"ro/b", b"ro/b2"), (b"c", b"c2")],
                ):
                    outcomes.append(outcome)
        finally:
            (tmp_path / "ro").chmod(0o755)

        assert outcomes == ["moved"]
        assert (excinfo.value.index, excinfo.value.error.errno) == (1, errno.EACCES)
        assert (tmp_path / "a2").exists() and (tmp_path / "c").exists()

    @_NOT_ROOT
    def test_a_path_that_cannot_be_examined_is_left_to_its_step(self, tmp_path):
        # Behavior: the check before the first rename passes over a path it
        # cannot examine; the step for that path then fails with the real
        # error, at its own position.
        # Bug caught: reporting a permission problem as a filesystem
        # boundary, or letting it escape the check with no position at all.
        # Expected values: step 1 fails with EACCES; step 0 was carried out.
        _file(tmp_path / "a")
        _file(tmp_path / "locked" / "b")
        (tmp_path / "locked").chmod(0)
        outcomes = []
        try:
            with pytest.raises(Failed) as excinfo:
                for outcome in run_steps(
                    os.fsencode(tmp_path),
                    [b"a", b"a2", b"locked/b", b"b2"],
                    [(b"a", b"a2"), (b"locked/b", b"b2")],
                ):
                    outcomes.append(outcome)
        finally:
            (tmp_path / "locked").chmod(0o755)

        assert outcomes == ["moved"]
        assert (excinfo.value.index, excinfo.value.error.errno) == (1, errno.EACCES)

    @_NOT_ROOT
    def test_a_root_that_cannot_be_opened_renames_nothing(self, tmp_path):
        # Bug caught: treating a root that cannot be reached as one that
        # does not exist would report every step as "missing" and let rsync
        # go on to a backup irsync could not even open.
        (tmp_path / "locked" / "root").mkdir(parents=True)
        (tmp_path / "locked").chmod(0)
        try:
            with pytest.raises(dest_helper.RootUnusable) as excinfo:
                _steps(tmp_path / "locked" / "root", ("a", "b"))
        finally:
            (tmp_path / "locked").chmod(0o755)

        assert excinfo.value.error.errno == errno.EACCES

    def test_names_are_bytes(self, tmp_path, no_overwrite):
        # Bug caught: a name with a newline or bytes that are not UTF-8
        # must be renamed like any other, whatever the locale.
        root = os.fsencode(tmp_path)
        old, new = b"new\nline", b"caf\xe9"
        try:
            # Both names are made here, so that a filesystem refusing one
            # of them skips the test; the step runs outside the try, where
            # an error of its own fails the test.
            for name in (new, old):
                with open(os.path.join(root, name), "wb") as f:
                    f.write(b"12345")
            os.unlink(os.path.join(root, new))
        except OSError as e:
            pytest.skip(f"this filesystem refuses the name: {e}")

        outcomes = list(run_steps(root, [old, new], [(old, new)]))

        assert outcomes == ["moved"]
        assert os.listdir(root) == [new]

    @pytest.mark.parametrize(
        "steps",
        [
            [("a", "deep/nested/a")],
            [("gone", "x")],
            [("a", "taken")],
            [("a", "link/a")],
            [("link/a", "x")],
            [("a", "blocker/a")],
            [("d/f", "d/g")],
        ],
        ids=str,
    )
    def test_every_descriptor_is_closed_again(self, tmp_path, monkeypatch, steps):
        # Bug caught: a step that ends early, at any of its outcomes,
        # returned without closing the two directories it had opened; the
        # check before the first rename, entering "d" for d/f, left the
        # directory it came from open.
        root, _outside = _backup_with_a_link_out(tmp_path)
        for name in ("a", "taken", "blocker", "d/f"):
            _file(root / name)
        descriptors = _Descriptors(monkeypatch)

        _steps(root, *steps, checks=tuple(p for step in steps for p in step))

        assert descriptors.live == set()


class TestCrossFilesystemCheck:
    """The check before the first rename. ``_device`` stands in a second filesystem."""

    @staticmethod
    def _elsewhere(monkeypatch, *paths):
        """Make the helper see each of ``paths`` as being on another filesystem."""
        inodes = {os.lstat(p).st_ino for p in paths}
        real = dest_helper._device

        def device(st):
            return real(st) + 1 if st.st_ino in inodes else real(st)

        monkeypatch.setattr(dest_helper, "_device", device)

    @pytest.mark.parametrize(
        ("elsewhere", "check"),
        [("cross.txt", "cross.txt"), ("mnt", "mnt/new/cross.txt")],
        ids=["the entry itself", "the deepest folder that exists"],
    )
    def test_a_path_on_another_filesystem_refuses_before_any_rename(
        self, tmp_path, monkeypatch, elsewhere, check
    ):
        # Behavior: if any path to check is on another filesystem, as far
        # as it exists, nothing is renamed, and the path's position is
        # reported.
        # Bug caught: a rename across filesystems fails part-way through
        # the list, and every later run fails at the same place (NEW-H2).
        # Expected values: position 2 in the checks; "early.txt" untouched.
        _file(tmp_path / "early.txt")
        _file(tmp_path / "cross.txt")
        (tmp_path / "mnt").mkdir()
        self._elsewhere(monkeypatch, tmp_path / elsewhere)

        with pytest.raises(CrossDevice) as excinfo:
            _steps(
                tmp_path,
                ("early.txt", "early2.txt"),
                ("cross.txt", "mnt/new/cross.txt"),
                checks=("early.txt", "early2.txt", check),
            )

        assert excinfo.value.index == 2
        assert (tmp_path / "early.txt").exists()
        assert not (tmp_path / "early2.txt").exists()

    def test_a_symlink_counts_as_where_it_lies(self, tmp_path, monkeypatch):
        # Behavior: a symlink that is itself renamed is judged by its own
        # place, not by its target's.
        # Bug caught: following the link refused, as a cross-device move,
        # every run after a symlink to another filesystem was renamed
        # (reproduced 2026-11-28).
        target = _file(tmp_path / "elsewhere" / "t")
        root = tmp_path / "backup"
        root.mkdir()
        os.symlink(target, root / "ln")
        self._elsewhere(monkeypatch, target)

        assert _steps(root, ("ln", "ln2"), checks=("ln", "ln2")) == ["moved"]
        assert os.readlink(root / "ln2") == str(target)

    def test_nothing_behind_a_symlinked_folder_is_checked(self, tmp_path, monkeypatch):
        # Behavior: a path that runs through a symlinked folder is left out
        # of the check; its step is skipped as "symlink".
        # Bug caught: resolving the path through a stale symlink to another
        # filesystem refused the run, every time (reproduced 2026-10-19),
        # though the replay never follows that link.
        # Expected values: outside/sub really is "elsewhere", so only not
        # entering the link explains a check that passes.
        root, outside = _backup_with_a_link_out(tmp_path)
        _file(root / "a", b"a")
        (outside / "sub").mkdir()
        self._elsewhere(monkeypatch, outside / "sub")

        outcomes = _steps(root, ("a", "link/sub/a"), checks=("a", "link/sub/a"))

        assert outcomes == ["symlink"]
        assert (root / "a").read_bytes() == b"a"

    def test_serve_answers_a_path_on_another_filesystem_with_its_index(
        self, tmp_path, monkeypatch
    ):
        # Behavior: the reply to a replay whose third check path is on
        # another filesystem is "xdev 2", with no outcome before it: no
        # step was carried out.
        # Bug caught: answering "failed 2", the final line of a step that
        # failed, reads on the client as ENOENT at the first step instead
        # of the cross-device refusal; no other test makes serve write
        # "xdev", since none can mount a second filesystem.
        # Expected values: the checks are a, a2, cross; cross is index 2.
        _file(tmp_path / "a")
        _file(tmp_path / "cross")
        self._elsewhere(monkeypatch, tmp_path / "cross")
        request = remote.encode_request(
            "replay",
            os.fsencode(tmp_path),
            [b"a", b"a2", b"cross", b"a", b"a2", b"cross", b"cross2"],
            [3, 2],
        )
        reply = io.BytesIO()

        dest_helper.serve(io.BytesIO(request), reply)

        assert reply.getvalue() == b"xdev 2\n"
        assert (tmp_path / "a").exists() and not (tmp_path / "a2").exists()
