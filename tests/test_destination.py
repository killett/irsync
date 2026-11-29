"""LocalDestination: what a local backup holds at a path, and renaming on it."""

import os
from pathlib import Path

import pytest

from irsync import dest_helper
from irsync.destination import (
    DestinationUnreadable,
    LocalDestination,
    RemoteDestination,
    Seen,
)
from irsync.remote import HelperUnavailable, NotUnderstood, Reply
from irsync.replay import CrossDeviceMoveError, ReplayResult

from .conftest import remote_python, tree_signature

_T = 1_700_000_000_123_456_789


def _file(path: Path, content: bytes = b"data", mtime_ns: int = _T) -> Path:
    """Create ``path`` holding ``content`` with a known mtime."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


class TestLook:
    def test_reports_type_size_and_mtime_of_each_kind_of_entry(self, tmp_path):
        # Behavior: look answers with the entry's own type, size and mtime.
        # Bug caught: stat instead of lstat would report the symlink as the
        # file it points to; a swapped size/mtime would make every copy
        # look stale.
        # Expected values: the 5-byte content and the mtime set by hand. A
        # directory's size and a symlink's mtime are the filesystem's own
        # business, so only their types are asserted; a FIFO stands for
        # every entry that is none of the three.
        _file(tmp_path / "f.bin", b"12345")
        (tmp_path / "d").mkdir()
        os.symlink("f.bin", tmp_path / "link")
        os.mkfifo(tmp_path / "pipe")

        seen = LocalDestination(tmp_path).look(["f.bin", "d", "link", "pipe"])

        assert seen["f.bin"] == Seen(type="f", size=5, mtime_ns=_T)
        assert {path: there.type for path, there in seen.items() if there} == {
            "f.bin": "f",
            "d": "d",
            "link": "l",
            "pipe": "o",
        }

    def test_nothing_there_is_an_answer_not_an_error(self, tmp_path):
        # Behavior: a missing path, a path under a missing folder, and a
        # path under a regular file are all absent.
        # Bug caught: letting ENOTDIR or ENOENT escape would refuse a run
        # over the most ordinary case there is, a backup that never
        # received the folder.
        # Expected values: None for each, by the design's section 5.
        _file(tmp_path / "plain.txt")

        seen = LocalDestination(tmp_path).look(
            ["gone.txt", "gone/deep/file.txt", "plain.txt/child"]
        )

        assert seen == {
            "gone.txt": None,
            "gone/deep/file.txt": None,
            "plain.txt/child": None,
        }

    def test_a_root_that_does_not_exist_yet_holds_nothing(self, tmp_path):
        # Bug caught: resolving or listing a missing root would raise on a
        # destination rsync is about to create.
        seen = LocalDestination(tmp_path / "not-yet").look(["a", "b/c"])

        assert seen == {"a": None, "b/c": None}

    def test_a_symlinked_folder_below_the_root_is_not_followed(self, tmp_path):
        # Behavior: a path that runs through a symlinked folder is absent,
        # while the symlink itself is reported as a symlink.
        # Bug caught: following the link would report a file outside the
        # backup as held there, and a move would be planned from a place
        # the replay refuses to touch (AD-9).
        # A real folder behind the link (link/sub) catches a check of the
        # immediate parent alone: lstat follows a symlink anywhere but in
        # the last component, so "sub" looks like a real folder.
        # Expected values: both victims really exist through the link, so
        # only "not followed" can explain None.
        root = tmp_path / "backup"
        root.mkdir()
        outside = tmp_path / "outside"
        _file(outside / "victim.txt")
        _file(outside / "sub" / "victim.txt")
        os.symlink(outside, root / "link")
        assert (root / "link" / "victim.txt").is_file()
        assert (root / "link" / "sub" / "victim.txt").is_file()

        seen = LocalDestination(root).look(
            ["link/victim.txt", "link/sub/victim.txt", "link"]
        )

        assert seen["link/victim.txt"] is None
        assert seen["link/sub/victim.txt"] is None
        there = seen["link"]
        assert there is not None and there.type == "l"

    def test_a_symlink_on_the_way_to_the_root_is_followed(self, tmp_path):
        # Behavior: the root may itself be reached through a symlink (a
        # symlinked mount point).
        # Bug caught: applying the no-symlink rule to the root's own path
        # would make every file on such a backup look absent.
        real = tmp_path / "real-backup"
        _file(real / "f.bin", b"12345")
        os.symlink(real, tmp_path / "mount")

        seen = LocalDestination(tmp_path / "mount").look(["f.bin"])

        assert seen == {"f.bin": Seen(type="f", size=5, mtime_ns=_T)}

    @pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
    def test_a_folder_that_cannot_be_read_raises(self, tmp_path):
        # Behavior: a permission error is a failure, named by its path.
        # Bug caught: treating it as absent would list the backup's files
        # as created on the strength of an error; naming another of the
        # paths asked about would send the user to the wrong folder.
        # Expected values: the path asked about, under the locked folder,
        # which is the second of the two in sorted order.
        locked = tmp_path / "locked"
        _file(locked / "f.bin")
        _file(tmp_path / "a.txt")
        locked.chmod(0)
        try:
            with pytest.raises(DestinationUnreadable) as excinfo:
                LocalDestination(tmp_path).look(["locked/f.bin", "a.txt"])
        finally:
            locked.chmod(0o755)

        assert excinfo.value.path == str(tmp_path.resolve() / "locked" / "f.bin")
        assert "ermission denied" in excinfo.value.reason

    @pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
    def test_a_root_that_cannot_be_opened_raises_naming_the_root(self, tmp_path):
        # Behavior: a root that exists but cannot be reached is unreadable,
        # named as the destination itself.
        # Bug caught: taking it for a root that does not exist would list
        # the whole backup as absent.
        root = tmp_path / "locked" / "root"
        root.mkdir(parents=True)
        (tmp_path / "locked").chmod(0)
        try:
            with pytest.raises(DestinationUnreadable) as excinfo:
                LocalDestination(root).look(["a"])
        finally:
            (tmp_path / "locked").chmod(0o755)

        assert (excinfo.value.path, excinfo.value.reason) == (
            str(root),
            "Permission denied",
        )

    def test_no_paths_means_no_filesystem_access(self, tmp_path, monkeypatch):
        # Behavior: asking about nothing touches nothing.
        # Bug caught: resolving the root first would wake the backup drive
        # on a run that has nothing to ask (AD-2).
        def no_access(*_args, **_kwargs):
            raise AssertionError("the destination was accessed")

        monkeypatch.setattr(dest_helper.os, "open", no_access)
        monkeypatch.setattr(Path, "resolve", no_access)

        assert LocalDestination(tmp_path).look([]) == {}

    @staticmethod
    def _opened_below_the_root(monkeypatch):
        """Record every name the helper opens relative to a directory."""
        tried: list[bytes] = []
        real_open = os.open

        def recording_open(path, flags, mode=0o777, *, dir_fd=None):
            if dir_fd is not None:
                tried.append(path)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        monkeypatch.setattr(dest_helper.os, "open", recording_open)
        return tried

    def test_a_missing_folder_costs_one_lookup_whatever_lies_below(
        self, tmp_path, monkeypatch
    ):
        # Behavior: once a folder is known to be missing, nothing below it
        # is examined, however often a path is asked about.
        # Bug caught: one lookup per row would make a first --no-exclude run
        # over a large cache tree examine every file of a folder the backup
        # does not have.
        # Expected values: only "gone" itself is tried.
        tried = self._opened_below_the_root(monkeypatch)

        seen = LocalDestination(tmp_path).look(
            ["gone/sub/deep/c", "gone/b", "gone/a", "gone/b"]
        )

        assert seen == {"gone/a": None, "gone/b": None, "gone/sub/deep/c": None}
        assert tried == [b"gone"]

    def test_paths_are_asked_folder_by_folder(self, tmp_path, monkeypatch):
        # Behavior: the helper gets the paths sorted, so each folder is
        # walked to once even when the caller's rows interleave folders.
        # Bug caught: passing the rows on in the caller's order, or in a
        # set's order, costs a walk from the root every time the folder
        # changes.
        # Expected values: "d", "e", "f" and "g" opened once each, in that
        # order. Eight rows that alternate between four folders are almost
        # never grouped so by a set, whatever the hash seed.
        rows = ["d/b", "e/a", "f/b", "g/a", "d/a", "e/b", "f/a", "g/b"]
        for rel in rows:
            _file(tmp_path / rel)
        tried = self._opened_below_the_root(monkeypatch)

        seen = LocalDestination(tmp_path).look(rows)

        assert sorted(seen) == sorted(rows)
        assert all(there is not None for there in seen.values())
        assert tried == [b"d", b"e", b"f", b"g"]


class TestReplay:
    def test_renames_under_the_root(self, tmp_path):
        # Behavior: replay performs the moves on this destination's root.
        # Bug caught: a replay wired to another root, or with the move
        # lists swapped, would rename nothing here.
        _file(tmp_path / "old" / "f.bin", b"payload")

        result = LocalDestination(tmp_path).replay(
            dir_moves=[], file_moves=[("old/f.bin", "new/f.bin")]
        )

        assert result == ReplayResult(dirs_moved=0, files_moved=1, skipped=0)
        assert (tmp_path / "new" / "f.bin").read_bytes() == b"payload"
        assert not (tmp_path / "old" / "f.bin").exists()


def _both_trees(tmp_path: Path) -> tuple[Path, Path]:
    """Create two identical backups, one to be used locally and one "remotely"."""
    roots = tmp_path / "local", tmp_path / "remote"
    for root in roots:
        _file(root / "old" / "f.bin", b"payload")
        _file(root / "a" / "movie.mkv", b"12345")
        _file(root / "taken", b"kept")
        (root / "b").mkdir()
        os.symlink("a", root / "link")
    return roots


class TestRemoteDestination:
    """Through the stand-in ssh: the helper really runs, as a remote would run it."""

    def test_look_answers_as_a_local_destination_does(self, tmp_path, remote_host):
        # Behavior: the same paths get the same answers from a remote
        # destination as from a local one looking at the same tree.
        # Bug caught: a size and mtime swapped on the way back, or answers
        # attached to the wrong paths, would make irsync describe a remote
        # backup wrongly while every local test passes.
        # Expected values: the 5-byte file and the mtime set by hand; a
        # path behind the symlinked folder is absent.
        _local, far = _both_trees(tmp_path)
        paths = ["a/movie.mkv", "old", "link", "link/movie.mkv", "nope", "taken"]

        seen = RemoteDestination(f"{remote_host}:{far}").look(reversed(paths))

        assert seen == LocalDestination(far).look(paths)
        assert seen["a/movie.mkv"] == Seen(type="f", size=5, mtime_ns=_T)
        assert seen["link/movie.mkv"] is None and seen["nope"] is None
        assert seen["link"] is not None and seen["link"].type == "l"

    def test_replay_does_what_a_local_destination_does(self, tmp_path, remote_host):
        # Behavior: the same moves give the same counts and the same tree,
        # with the same inode kept (a rename, not a copy).
        # Bug caught: the check paths sent where the steps belong (the file
        # in the renamed folder would then be looked for at its old path
        # and skipped), steps sent out of order, or old and new swapped.
        # Expected values: one directory rename, two file renames (one of
        # them inside the renamed folder), and one skipped (its target is
        # taken).
        local, far = _both_trees(tmp_path)
        inode = (far / "a" / "movie.mkv").stat().st_ino
        moves = dict(
            dir_moves=[("old", "new")],
            file_moves=[
                ("a/movie.mkv", "b/movie.mkv"),
                ("old/f.bin", "new/g.bin"),
                ("link", "taken"),
            ],
        )

        result = RemoteDestination(f"{remote_host}:{far}").replay(**moves)

        assert result == LocalDestination(local).replay(**moves)
        assert result == ReplayResult(dirs_moved=1, files_moved=2, skipped=1)
        assert (far / "new" / "g.bin").read_bytes() == b"payload"
        assert tree_signature(far) == tree_signature(local)
        assert (far / "b" / "movie.mkv").stat().st_ino == inode

    def test_a_relative_destination_is_where_the_remote_command_starts(
        self, tmp_path, remote_host, monkeypatch
    ):
        # Behavior: host:backups/x is looked at relative to the directory
        # the remote command starts in, where rsync writes it.
        # Bug caught: sending an absolute path made up locally would look
        # at a path that means something else on the remote.
        _file(tmp_path / "login" / "backups" / "x" / "f.bin", b"12345")
        monkeypatch.chdir(tmp_path / "login")

        seen = RemoteDestination(f"{remote_host}:backups/x").look(["f.bin"])

        assert seen == {"f.bin": Seen(type="f", size=5, mtime_ns=_T)}

    @pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
    def test_a_folder_that_cannot_be_read_names_the_remote_path(
        self, tmp_path, remote_host
    ):
        # Behavior: the failure names the path as the user would type it,
        # host and all, with the reason worded locally from its number.
        # Bug caught: a wrong position would name another path; a reason
        # taken from the remote's own text could carry anything.
        _file(tmp_path / "far" / "a.txt")
        locked = tmp_path / "far" / "locked"
        _file(locked / "f.bin")
        locked.chmod(0)
        try:
            with pytest.raises(DestinationUnreadable) as excinfo:
                RemoteDestination(f"{remote_host}:{tmp_path / 'far'}/").look(
                    ["locked/f.bin", "a.txt"]
                )
        finally:
            locked.chmod(0o755)

        assert excinfo.value.path == f"{remote_host}:{tmp_path / 'far'}/locked/f.bin"
        assert excinfo.value.reason == "Permission denied"

    @pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
    def test_a_root_that_cannot_be_opened_is_unreadable_not_empty(
        self, tmp_path, remote_host
    ):
        # Behavior: a root that exists but cannot be opened fails the look,
        # naming the destination.
        # Bug caught: answering "absent" for every path under it would list
        # a whole remote backup as created.
        (tmp_path / "locked" / "root").mkdir(parents=True)
        (tmp_path / "locked").chmod(0)
        spec = f"{remote_host}:{tmp_path / 'locked' / 'root'}"
        try:
            with pytest.raises(DestinationUnreadable) as excinfo:
                RemoteDestination(spec).look(["a"])
        finally:
            (tmp_path / "locked").chmod(0o755)

        assert (excinfo.value.path, excinfo.value.reason) == (spec, "Permission denied")

    def test_nothing_to_ask_or_rename_starts_no_ssh(
        self, tmp_path, remote_host, ssh_calls
    ):
        # Behavior: no paths and no moves mean no connection.
        # Bug caught: connecting first would contact the remote on a run
        # that has nothing to do there (AD-2).
        far = RemoteDestination(f"{remote_host}:{tmp_path}")

        assert far.look([]) == {}
        assert far.replay(dir_moves=[], file_moves=[]) == ReplayResult(0, 0, 0)
        assert ssh_calls() == []

    def test_ready_connects_once_and_not_at_all_after_a_look(
        self, tmp_path, remote_host, ssh_calls
    ):
        # Behavior: ready() proves the helper runs with one connection, and
        # needs none when a look has already proved it.
        # Bug caught: a hello on every call doubles the connections of
        # every run that looks and then replays.
        first = RemoteDestination(f"{remote_host}:{tmp_path}")
        first.ready()
        first.ready()
        assert ssh_calls() == ["helper"]

        second = RemoteDestination(f"{remote_host}:{tmp_path}")
        second.look(["a"])
        second.ready()
        assert ssh_calls() == ["helper", "helper"]

    def test_a_remote_without_python_is_not_ready(self, tmp_path, remote_host):
        # Behavior: when the remote shell cannot find python3, every use of
        # the destination says the helper cannot run, with the shell's
        # words.
        remote_python(tmp_path, 'echo "sh: 1: python3: not found" >&2; exit 127')
        far = RemoteDestination(f"{remote_host}:{tmp_path}")

        for use in (far.ready, lambda: far.look(["a"])):
            with pytest.raises(HelperUnavailable) as excinfo:
                use()
            assert excinfo.value.reason == "sh: 1: python3: not found"
            assert excinfo.value.host == remote_host

    @pytest.mark.parametrize(
        ("spec", "reason"),
        [
            ("nas::module/x", "an rsync daemon destination has no shell to run it in"),
            ("rsync://nas/module/x", "an rsync daemon destination has no shell"),
            ("RSYNC://nas/module/x", "an rsync daemon destination has no shell"),
            ("nas:~other/x", "its path begins with ~name"),
            ("[::1]:/x", "a host in brackets is not served by the helper yet"),
            ("[2001:db8::1]:/x", "a host in brackets is not served by the helper yet"),
            (
                "u@[2001:db8::1]:/x",
                "a host in brackets is not served by the helper yet",
            ),
            ("[a@b]:/x", "a host in brackets is not served by the helper yet"),
            ("u@[a@b]:/x", "a host in brackets is not served by the helper yet"),
            ("[a@b]::module", "a host in brackets is not served by the helper yet"),
            ("a[b:/x", "rsync reads it as a local path"),
        ],
    )
    def test_an_endpoint_the_helper_cannot_serve_starts_no_ssh(
        self, remote_host, ssh_calls, spec, reason
    ):
        # Behavior: a daemon destination has no shell, "~name" is not a
        # path the helper resolves, and a host in brackets (an IPv6
        # address) is split at its first colon: all fail like a helper
        # that cannot run, without a connection. So does any other
        # endpoint whose user and host rsync reads otherwise than the
        # helper's ssh would be given them.
        # Bug caught: opening "~other/x" as a folder named "~other" would
        # rename in a tree rsync never syncs; "[2001:db8::1]:/x" started
        # ssh for a host named "[2001" and got refusal (b), which does not
        # name --no-remote-helper, and "[::1]:/x" was given the daemon
        # reason. A rule that looks for "[" after the last "@" before the
        # first colon sees "b]" in "[a@b]:/x" and serves it: the helper's
        # ssh is given "[a@b]" while rsync hands its own "-l a b" (rsync
        # 3.4.1 and 3.5.2, 2026-11-28), so the helper would look and rename
        # on another machine than rsync writes to. "a[b:/x" rsync reads as
        # a local path and starts no ssh at all.
        far = RemoteDestination(spec)

        for use in (far.ready, lambda: far.look(["a"])):
            with pytest.raises(HelperUnavailable) as excinfo:
                use()
            assert reason in excinfo.value.reason
        assert ssh_calls() == []

    @pytest.mark.parametrize("spec", ["nas:~", "nas:~/x", "nas:/x", "nas:x/~y"])
    def test_a_tilde_that_means_home_or_is_just_a_name_is_served(self, spec):
        # Bug caught: refusing every "~" would refuse host:~/backup, the
        # commonest way to write a remote path.
        assert RemoteDestination(spec)._no_helper is None

    @pytest.mark.parametrize(
        "spec", ["nas:/x/[a]/y", "u@nas:/a@b", "nas:[x]", "a]b:/x", "a@b@nas:/x"]
    )
    def test_a_bracket_or_an_at_sign_that_rsync_reads_as_the_helper_does_is_served(
        self, spec
    ):
        # Behavior: an endpoint is served when rsync hands its ssh the very
        # user and host that precede the first colon, whatever the path
        # holds.
        # Bug caught: an over-broad fix (refusing any "[", "]" or second
        # "@" in the endpoint) would turn away a path with brackets in it.
        # Expected values: for each spelling rsync 3.5.2 handed a stand-in
        # ssh what precedes the first colon (2026-11-28).
        assert RemoteDestination(spec)._no_helper is None


class TestRemoteRepliesMappedToWhatLocalRaises:
    """What only a crafted reply can produce: no test can mount a second filesystem."""

    @staticmethod
    def _answering(monkeypatch, reply):
        monkeypatch.setattr("irsync.remote.call", lambda *_args, **_kwargs: reply)
        return RemoteDestination("nas:/backup/")

    def test_xdev_is_a_cross_device_refusal_naming_the_checked_path(self, monkeypatch):
        # Behavior: "xdev 2" is the CrossDeviceMoveError a local replay
        # raises, for the third path that was checked.
        # Bug caught: indexing the steps instead of the check paths names
        # the wrong file.
        # Expected values: checks are a, b, c, d; index 2 is c.
        far = self._answering(monkeypatch, Reply((), b"xdev", 2))

        with pytest.raises(CrossDeviceMoveError) as excinfo:
            far.replay(dir_moves=[], file_moves=[("a", "b"), ("c", "d")])

        assert "path nas:/backup/c is on a different filesystem" in str(excinfo.value)

    def test_the_cross_device_refusal_escapes_the_path(self, monkeypatch):
        # Behavior: the path an "xdev" refusal names is escaped, as a
        # preview escapes it (AD-34).
        # Bug caught: the check path is a name from the source tree, and an
        # ESC in it reached the terminal raw.
        # Expected values: the one check path, "a" then ESC [ 2 J, shown
        # with \x1b, under the destination as typed.
        far = self._answering(monkeypatch, Reply((), b"xdev", 0))

        with pytest.raises(CrossDeviceMoveError) as excinfo:
            far.replay(dir_moves=[], file_moves=[("a\x1b[2J", "b")])

        assert excinfo.value.strerror == (
            "path nas:/backup/a\\x1b[2J is on a different filesystem than nas:/backup"
        )

    def test_failed_is_the_oserror_of_that_number_at_the_step_that_did_not_run(
        self, monkeypatch
    ):
        # Behavior: "failed 13" after one outcome is a PermissionError
        # naming the second step's old path, and its new one.
        # Bug caught: naming the first step, which was carried out; or the
        # old path alone, which leaves the refusal unable to say where the
        # entry was going.
        far = self._answering(monkeypatch, Reply((b"moved",), b"failed", 13))

        with pytest.raises(PermissionError) as excinfo:
            far.replay(dir_moves=[], file_moves=[("a", "b"), ("c", "d")])

        assert excinfo.value.filename == "nas:/backup/c"
        assert excinfo.value.filename2 == "nas:/backup/d"

    @pytest.mark.parametrize(
        "reply",
        [
            Reply((b"moved",), b"ok", 0),
            Reply((b"moved", b"moved"), b"failed", 13),
            Reply((b"moved",), b"xdev", 0),
            Reply((), b"xdev", 9),
            Reply((b"moved",), b"root", 13),
        ],
        ids=repr,
    )
    def test_a_well_formed_reply_that_cannot_be_the_answer_is_not_understood(
        self, monkeypatch, reply
    ):
        # Behavior: "ok" with fewer outcomes than steps, a failure after
        # every step ran, an "xdev" after a step or for a path that was
        # not sent, and a "root" after an item cannot be answers to this
        # request.
        # Bug caught: tallying one outcome for two steps would report a
        # replay as done with a rename missing.
        far = self._answering(monkeypatch, reply)

        with pytest.raises(NotUnderstood):
            far.replay(dir_moves=[], file_moves=[("a", "b"), ("c", "d")])

    def test_a_root_that_cannot_be_opened_fails_a_replay_naming_it(self, monkeypatch):
        # Behavior: "root 13" before any step is a PermissionError that
        # names the destination.
        far = self._answering(monkeypatch, Reply((), b"root", 13))

        with pytest.raises(PermissionError) as excinfo:
            far.replay(dir_moves=[], file_moves=[("a", "b")])

        assert excinfo.value.filename == "nas:/backup"

    @pytest.mark.parametrize(
        "reply",
        [
            Reply((b"-",), b"ok", 0),
            Reply((b"-", b"-"), b"failed", 13),
            Reply((b"-",), b"root", 13),
            Reply((), b"xdev", 0),
        ],
        ids=repr,
    )
    def test_a_look_reply_that_cannot_be_the_answer_is_not_understood(
        self, monkeypatch, reply
    ):
        # Behavior: "ok" with fewer answers than paths, a failure after
        # every path was answered, a "root" after an answer, and an "xdev"
        # cannot answer a look for two paths.
        # Bug caught: pairing one answer with two paths would leave the
        # second path out of what the backup is said to hold.
        far = self._answering(monkeypatch, reply)

        with pytest.raises(NotUnderstood):
            far.look(["a", "b"])

    def test_a_hello_answered_with_anything_but_ok_is_not_ready(self, monkeypatch):
        # Bug caught: taking any well-formed reply for "ready" would list
        # moves for a remote that reported its root unusable.
        far = self._answering(monkeypatch, Reply((), b"root", 13))

        with pytest.raises(NotUnderstood):
            far.ready()

    def test_a_refused_request_is_a_bug_in_irsync(self, monkeypatch):
        # Bug caught: treating "bad-request" as a remote fault would hide a
        # bug in what irsync sends.
        far = self._answering(monkeypatch, Reply((), b"bad-request", 0))

        with pytest.raises(RuntimeError, match="bug in irsync"):
            far.look(["a"])
