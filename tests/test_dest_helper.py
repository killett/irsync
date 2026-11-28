"""dest_helper: what irsync does on a backup, on real trees."""

import errno
import os
from pathlib import Path

import pytest

from irsync import dest_helper
from irsync.dest_helper import BadRequest, Failed, look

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
        # Expected values: both victims exist through the link, so only
        # "not followed" explains None.
        root = tmp_path / "backup"
        root.mkdir()
        outside = tmp_path / "outside"
        _file(outside / "victim.txt")
        _file(outside / "sub" / "victim.txt")
        os.symlink(outside, root / "link")
        assert (root / "link" / "sub" / "victim.txt").is_file()

        answers = _look(root, "link/victim.txt", "link/sub/victim.txt", "link")

        assert answers[:2] == [None, None]
        assert answers[2] is not None and answers[2][0] == "l"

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
