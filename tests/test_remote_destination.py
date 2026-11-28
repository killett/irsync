"""End to end to a remote destination, through a stand-in ``ssh``.

The ``remote_host`` fixture makes ``<host>:/path`` reach this machine;
irsync still sees a remote destination, which is the code path under test.
With its helper irsync looks at a remote backup and renames on it as on a
local one (2026-11-28 design). With ``--no-remote-helper`` it can do
neither, and a run lists what rsync does there (2026-11-25 design,
section 3).
"""

import logging
from pathlib import Path

import pytest

from irsync.backup import EXIT_REFUSED, run_backup
from irsync.snapshot import LOCKFILE_NAME, SNAPSHOT_FILENAME

from .conftest import cli_args as _args
from .conftest import remote_python, tree_signature

_INTERNAL_FILES = {SNAPSHOT_FILENAME, LOCKFILE_NAME}


def _tree(tmp_path: Path, *files: str) -> tuple[Path, Path]:
    """Create src holding ``files`` (each file's content is its path); dest does not exist yet."""
    src, dest = tmp_path / "src", tmp_path / "dest"
    for rel in files:
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(rel)
    return src, dest


def _backup(src, dest, host, options, caplog, **flags):
    """Back up to ``host:dest``; return the exit code and the "Diff:" log lines."""
    caplog.clear()
    with caplog.at_level(logging.INFO):
        rc = run_backup(
            source_arg=str(src),
            destination_arg=f"{host}:{dest}",
            options=options,
            args=_args(**flags),
        )
    return rc, [m for m in caplog.messages if m.startswith("Diff:")]


_BARE = {"no_remote_helper": True}
"""The flag for a run that starts nothing on the remote but rsync."""


def _user_files(root: Path) -> dict[str, tuple[int, bytes]]:
    """Return the tree's files, irsync's own left out."""
    return {
        path: sig
        for path, sig in tree_signature(root).items()
        if path not in _INTERNAL_FILES
    }


class TestWithoutTheHelperNoMovesAreClaimed:
    """``--no-remote-helper``: what a run to a remote destination did in 0.2.0."""

    def test_moves_are_listed_as_deleted_and_created(
        self, tmp_path, basic_options, caplog, capsys, remote_host
    ):
        # Behavior: a renamed folder and a moved file are listed entry by
        # entry as deleted and created, with a note and a warning saying
        # why, because that is what rsync does on a remote backup.
        # Bug caught: the preview listed "Directory moves (1)" and "File
        # moves (1)", nothing was renamed, and rsync deleted and re-sent
        # everything that had moved.
        # Expected values: hand count. Deleted: big and its 3 files, and
        # a/movie.mkv (5). Created: big2 and its 3 files, and b/movie.mkv
        # (5). 5 of the 17 recorded entries is under the >50% guard.
        keep = [f"keep{i}" for i in range(8)]
        src, dest = _tree(
            tmp_path, "big/f1", "big/f2", "big/f3", "a/movie.mkv", "b/other", *keep
        )
        assert _backup(src, dest, remote_host, basic_options, caplog, **_BARE)[0] == 0
        assert _user_files(dest) == _user_files(src)
        (src / "big").rename(src / "big2")
        (src / "a" / "movie.mkv").rename(src / "b" / "movie.mkv")
        capsys.readouterr()

        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog, **_BARE)

        assert rc == 0
        assert diffs == [
            "Diff: 0 dir moves, 0 file moves, 0 modified, 5 created, 5 deleted."
        ]
        lines = capsys.readouterr().out.splitlines()
        start = lines.index(
            "=== Remote destination: 1 directory move and 1 file move "
            "cannot be replayed ==="
        )
        assert lines[start + 1 : start + 4] == [
            "They are listed below as deleted and created: rsync deletes them on the",
            "backup and sends them again.",
            "=== Directory moves (0) ===",
        ]
        for line in ("  - big", "  - big/f1", "  - a/movie.mkv", "  + big2/f1"):
            assert line in lines
        assert (
            "The destination is remote, so 1 directory move and 1 file move "
            "cannot be replayed there: rsync deletes them on the backup and "
            "sends them again."
        ) in caplog.messages
        assert _user_files(dest) == _user_files(src)

    def test_a_large_rename_is_refused_and_says_why(
        self, tmp_path, basic_options, caplog, remote_host
    ):
        # Behavior: a rename that makes rsync delete most of a remote
        # backup trips the >50% guard, and the refusal explains that a
        # rename counts there; --allow-massive-delete lets it through.
        # Bug caught: the diff reported 0 deleted, so the guard stayed
        # silent while rsync deleted 7 of the backup's entries before
        # sending them again.
        # Expected values: 7 of 10 recorded rows (the root, big and its 6
        # files, k1, k2) is 70%.
        files = [f"big/f{i}" for i in range(1, 7)]
        src, dest = _tree(tmp_path, *files, "k1", "k2")
        assert _backup(src, dest, remote_host, basic_options, caplog, **_BARE)[0] == 0
        before = _user_files(dest)
        (src / "big").rename(src / "big2")

        rc, _diffs = _backup(src, dest, remote_host, basic_options, caplog, **_BARE)

        assert rc == EXIT_REFUSED
        refusals = [m for m in caplog.messages if m.startswith("Refusing:")]
        assert len(refusals) == 1
        assert "would delete 7 of 10 previously-recorded entries (70%)" in refusals[0]
        assert (
            "args were reversed. On a remote destination a moved or renamed "
            "entry counts, because rsync deletes it there and sends it again. "
            "Pass --allow-massive-delete to override."
        ) in refusals[0]
        assert _user_files(dest) == before

        rc, _diffs = _backup(
            src,
            dest,
            remote_host,
            basic_options,
            caplog,
            allow_massive_delete=True,
            **_BARE,
        )

        assert rc == 0
        assert _user_files(dest) == _user_files(src)

    def test_the_guard_counts_only_rows_the_backup_holds(
        self, tmp_path, basic_options, caplog, remote_host
    ):
        # Behavior (design section 1): the >50% guard counts deletions
        # against a "before" that holds only rows the backup has; here,
        # the rows outside the excluded names, which the lists cover.
        # Bug caught: dividing by the whole baseline let six partial
        # downloads the remote backup never received dilute the guard to 3
        # of 12 (25%), and rsync deleted every real file in docs unrefused.
        # Expected values: hand count. The backup holds the root, docs and
        # its 3 files (5 rows); deleting the 3 files is 3 of 5, 60%. No
        # move is involved, so the refusal has no remote sentence.
        parts = [f"unfinished_downloads/part{i}" for i in range(1, 7)]
        docs = ["docs/real1", "docs/real2", "docs/real3"]
        src, dest = _tree(tmp_path, *parts, *docs)
        assert _backup(src, dest, remote_host, basic_options, caplog, **_BARE)[0] == 0
        assert not (dest / "unfinished_downloads").exists()
        before = _user_files(dest)
        for rel in docs:
            (src / rel).unlink()

        rc, _diffs = _backup(src, dest, remote_host, basic_options, caplog, **_BARE)

        assert rc == EXIT_REFUSED
        assert [m for m in caplog.messages if m.startswith("Refusing:")] == [
            "Refusing: diff would delete 3 of 5 previously-recorded entries (60%). "
            "This usually means the source tree has been swapped, the snapshot is "
            "from a different tree, or args were reversed. Pass "
            "--allow-massive-delete to override."
        ]
        assert _user_files(dest) == before
        assert sorted(before) == docs

    def test_no_exclude_leaves_the_excluded_names_out_of_the_lists(
        self, tmp_path, basic_options, caplog, capsys, remote_host
    ):
        # Behavior: irsync cannot look at a remote backup, so under
        # --no-exclude its lists make no claim about the excluded names
        # and the note keeps saying so; rsync still syncs them.
        # Bug caught: the edited partial download was listed as "Modified
        # in place, will be re-transferred", though the remote backup had
        # never received it.
        # Expected values: hand count. Created: docs/new.txt only.
        src, dest = _tree(tmp_path, "unfinished_downloads/part", "docs/keep")
        assert _backup(src, dest, remote_host, basic_options, caplog, **_BARE)[0] == 0
        assert not (dest / "unfinished_downloads").exists()
        (src / "unfinished_downloads" / "part").write_text("grown since")
        (src / "docs" / "new.txt").write_text("new")
        capsys.readouterr()

        rc, diffs = _backup(
            src, dest, remote_host, basic_options, caplog, no_exclude=True, **_BARE
        )

        assert rc == 0
        assert diffs == [
            "Diff: 0 dir moves, 0 file moves, 0 modified, 1 created, 0 deleted."
        ]
        lines = capsys.readouterr().out.splitlines()
        start = lines.index(
            "=== --no-exclude: rsync also syncs .Trash-*, .cache, "
            "unfinished_downloads ==="
        )
        assert lines[start + 1] == (
            "On the backup, rsync makes these match the source, copying and DELETING"
        )
        listed = [ln for ln in lines if ln[:4] in ("  ~ ", "  + ", "  - ")]
        assert listed == ["  + docs/new.txt"]
        assert (dest / "unfinished_downloads" / "part").read_text() == "grown since"


def _refusals(caplog):
    return [m for m in caplog.messages if m.startswith("Refusing")]


class TestReplayOverSsh:
    def test_a_renamed_folder_and_a_moved_file_are_renamed_on_the_remote(
        self, tmp_path, basic_options, caplog, capsys, remote_host, ssh_calls
    ):
        # Behavior: moves are listed as moves and renamed on the remote
        # backup before rsync runs, which then has nothing to send.
        # Bug caught: a remote destination got no replay, so rsync deleted
        # everything that had moved and sent it again (5 deletions and 5
        # creations for this tree under --no-remote-helper).
        # Expected values: the inodes on the backup before the run: only a
        # rename keeps one. Three connections: the readiness check, the
        # replay, rsync.
        keep = [f"keep{i}" for i in range(8)]
        src, dest = _tree(
            tmp_path, "big/f1", "big/f2", "big/f3", "a/movie.mkv", "b/other", *keep
        )
        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
        inodes = {
            new: (dest / old).stat().st_ino
            for old, new in (("big/f1", "big2/f1"), ("a/movie.mkv", "b/movie.mkv"))
        }
        (src / "big").rename(src / "big2")
        (src / "a" / "movie.mkv").rename(src / "b" / "movie.mkv")
        capsys.readouterr()
        assert ssh_calls() == ["rsync"]

        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog)

        assert rc == 0
        assert diffs == [
            "Diff: 1 dir moves, 1 file moves, 0 modified, 0 created, 0 deleted."
        ]
        assert "Replay: 1 dir moves applied, 1 file moves applied, 0 skipped." in (
            caplog.messages
        )
        lines = capsys.readouterr().out.splitlines()
        assert "  big  ->  big2" in lines and "  a/movie.mkv  ->  b/movie.mkv" in lines
        assert not any(line.startswith("=== Remote destination") for line in lines)
        assert {new: (dest / new).stat().st_ino for new in inodes} == inodes
        assert _user_files(dest) == _user_files(src)
        assert ssh_calls() == ["rsync", "helper", "helper", "rsync"]

    def test_the_helper_connects_with_the_port_and_key_rsync_gets(
        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
    ):
        # Behavior: --ssh-port and --ssh-key reach the helper's connection
        # as they reach rsync's.
        # Bug caught: a helper connecting on the default port with the
        # default key would rename on another machine than rsync syncs, or
        # fail where rsync succeeds.
        # Expected values: both kinds of call carry "-p 2222 -i <key>".
        key = tmp_path / "id_test"
        key.write_text("not a real key; the stand-in ssh ignores it")
        src, dest = _tree(tmp_path, "a/movie.mkv", "b/other")
        flags = {"ssh_port": 2222, "ssh_key": str(key)}
        assert _backup(src, dest, remote_host, basic_options, caplog, **flags)[0] == 0
        (src / "a" / "movie.mkv").rename(src / "b" / "movie.mkv")

        assert _backup(src, dest, remote_host, basic_options, caplog, **flags)[0] == 0

        calls = ssh_calls(raw=True)
        assert ssh_calls() == ["rsync", "helper", "helper", "rsync"]
        assert all(call.startswith(f"-p 2222 -i {key} ") for call in calls)

    def test_a_large_rename_is_replayed_not_refused(
        self, tmp_path, basic_options, caplog, remote_host
    ):
        # Behavior: with the helper a renamed folder is a move, so it does
        # not count toward the >50% guard.
        # Bug caught: counting it as 7 of 10 entries deleted refused the
        # run, as it must without the helper.
        files = [f"big/f{i}" for i in range(1, 7)]
        src, dest = _tree(tmp_path, *files, "k1", "k2")
        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
        (src / "big").rename(src / "big2")

        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog)

        assert rc == 0
        assert diffs == [
            "Diff: 1 dir moves, 0 file moves, 0 modified, 0 created, 0 deleted."
        ]
        assert _user_files(dest) == _user_files(src)

    def test_no_exclude_lists_what_the_remote_backup_holds(
        self, tmp_path, basic_options, caplog, capsys, remote_host, ssh_calls
    ):
        # Behavior: under --no-exclude the remote backup is asked what it
        # holds under the excluded names, so the lists cover them: a
        # partial download the backup never received is listed as created,
        # and the note says the lists were checked.
        # Bug caught: without the look the lists left those names out (one
        # creation listed, as under --no-remote-helper) and the note said
        # the lists show only what changed on the source.
        # Expected values: created are the folder, its file, and
        # docs/new.txt. Two connections: the look, rsync; no move, so no
        # readiness check.
        src, dest = _tree(tmp_path, "unfinished_downloads/part", "docs/keep")
        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
        assert not (dest / "unfinished_downloads").exists()
        (src / "unfinished_downloads" / "part").write_text("grown since")
        (src / "docs" / "new.txt").write_text("new")
        capsys.readouterr()

        rc, diffs = _backup(
            src, dest, remote_host, basic_options, caplog, no_exclude=True
        )

        assert rc == 0
        assert diffs == [
            "Diff: 0 dir moves, 0 file moves, 0 modified, 3 created, 0 deleted."
        ]
        lines = capsys.readouterr().out.splitlines()
        assert (
            "The lists below cover these names too, checked against the backup. They"
        ) in lines
        assert [ln for ln in lines if ln[:4] in ("  ~ ", "  + ", "  - ")] == [
            "  + docs/new.txt",
            "  + unfinished_downloads",
            "  + unfinished_downloads/part",
        ]
        assert (dest / "unfinished_downloads" / "part").read_text() == "grown since"
        assert ssh_calls() == ["rsync", "helper", "rsync"]

    def test_a_file_moved_out_of_an_excluded_folder_is_renamed_when_the_remote_holds_it(
        self, tmp_path, basic_options, caplog, remote_host
    ):
        # Behavior (AD-36, now for a remote backup): in a run with the
        # excludes, a file moved out of an excluded folder is a move when
        # the backup holds it there, and is renamed, not sent.
        # Bug caught: without the look it was copied in full and the old
        # copy stayed, so the backup held the file twice.
        # Expected values: the backup's inode for the file, kept.
        src, dest = _tree(tmp_path, "unfinished_downloads/ep.mkv", "finished/other")
        assert (
            _backup(src, dest, remote_host, basic_options, caplog, no_exclude=True)[0]
            == 0
        )
        inode = (dest / "unfinished_downloads" / "ep.mkv").stat().st_ino
        (src / "unfinished_downloads" / "ep.mkv").rename(src / "finished" / "ep.mkv")

        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog)

        assert rc == 0
        assert diffs == [
            "Diff: 0 dir moves, 1 file moves, 0 modified, 0 created, 0 deleted."
        ]
        assert (dest / "finished" / "ep.mkv").stat().st_ino == inode
        assert not (dest / "unfinished_downloads" / "ep.mkv").exists()

    def test_a_run_with_nothing_to_do_starts_no_ssh(
        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
    ):
        # Behavior: when nothing changed, the remote is not contacted at
        # all, as a local backup drive is not touched (AD-2).
        # Bug caught: a readiness check on every run would wake the remote
        # and fail an unchanged source's cron run whenever it is offline.
        src, dest = _tree(tmp_path, "a", "b")
        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
        assert ssh_calls() == ["rsync"]

        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0

        assert "No source changes since last backup; backup drive untouched." in (
            caplog.messages
        )
        assert ssh_calls() == ["rsync"]

    def test_a_run_without_moves_starts_only_rsync(
        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
    ):
        # Behavior: a created and an edited file need no rename and no
        # look, so the helper is not started.
        # Bug caught: starting the helper whenever the destination is
        # remote would make every such run depend on the remote's Python.
        src, dest = _tree(tmp_path, "a", "b")
        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
        remote_python(tmp_path, "exit 127")
        (src / "new").write_text("new")
        (src / "a").write_text("edited, and longer")

        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0

        assert _user_files(dest) == _user_files(src)
        assert ssh_calls() == ["rsync", "rsync"]

    def test_a_dry_run_asks_but_renames_nothing(
        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
    ):
        # Behavior: --dry-run lists the move, having checked that the
        # remote can make it, and changes nothing there.
        # Bug caught: replaying under --dry-run would rename on the backup
        # in a run that promises to apply nothing.
        src, dest = _tree(tmp_path, "a/movie.mkv", "b/other")
        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
        before = _user_files(dest)
        (src / "a" / "movie.mkv").rename(src / "b" / "movie.mkv")

        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog, dry_run=True)

        assert rc == 0
        assert diffs == [
            "Diff: 0 dir moves, 1 file moves, 0 modified, 0 created, 0 deleted."
        ]
        assert _user_files(dest) == before
        assert ssh_calls() == ["rsync", "helper", "rsync"]

    @pytest.mark.parametrize("typed", ["backups/x", "~/backups/x"])
    def test_a_relative_and_a_home_destination_are_renamed_where_rsync_wrote_them(
        self, tmp_path, basic_options, caplog, remote_host, monkeypatch, typed
    ):
        # Behavior: host:backups/x and host:~/backups/x are resolved by the
        # helper as rsync's remote side resolves them, so the rename
        # happens in the tree rsync syncs.
        # Bug caught: a helper looking anywhere else would find nothing to
        # rename (the file would be sent again), or rename in another tree.
        # Expected values: the stand-in remote starts in "login", which is
        # also its home; the backup's inode for the file is kept.
        login = tmp_path / "login"
        login.mkdir()
        monkeypatch.chdir(login)
        monkeypatch.setenv("HOME", str(login))
        src, _unused = _tree(tmp_path, "a/movie.mkv", "b/other")
        dest = login / "backups" / "x"
        dest.parent.mkdir()

        def backup():
            caplog.clear()
            with caplog.at_level(logging.INFO):
                return run_backup(
                    source_arg=str(src),
                    destination_arg=f"{remote_host}:{typed}",
                    options=basic_options,
                    args=_args(),
                )

        assert backup() == 0
        inode = (dest / "a" / "movie.mkv").stat().st_ino
        (src / "a" / "movie.mkv").rename(src / "b" / "movie.mkv")

        assert backup() == 0

        assert "Replay: 0 dir moves applied, 1 file moves applied, 0 skipped." in (
            caplog.messages
        )
        assert (dest / "b" / "movie.mkv").stat().st_ino == inode


class TestARemoteThatIsNotReady:
    """Before the preview: exit 2, one refusal, nothing written anywhere."""

    @staticmethod
    def _renamed(tmp_path, remote_host, basic_options, caplog):
        """Back up a tree, then rename a file; return (src, dest, backup files, snapshot)."""
        src, dest = _tree(tmp_path, "a/movie.mkv", "b/other")
        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
        (src / "a" / "movie.mkv").rename(src / "b" / "movie.mkv")
        return src, dest, _user_files(dest), (src / SNAPSHOT_FILENAME).read_bytes()

    def test_no_python_refuses_and_names_the_flag(
        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
    ):
        # Behavior: when the diff has a move and the remote cannot run the
        # helper, the run is refused before the preview, saying why, what
        # it needed the helper for, and which flag goes on without it.
        # Bug caught: going on without the replay would delete the moved
        # file on the backup and send it again, unannounced under --yes.
        # Expected values: the message of the design's section 5, (a).
        src, dest, before, snapshot = self._renamed(
            tmp_path, remote_host, basic_options, caplog
        )
        remote_python(tmp_path, 'echo "sh: 1: python3: not found" >&2; exit 127')

        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog)

        assert rc == EXIT_REFUSED
        assert _refusals(caplog) == [
            "Refusing: irsync's helper cannot run on standin (sh: 1: python3: not "
            "found). This run needs it to replay 1 file move; nothing has been "
            "written. Pass --no-remote-helper to run without it: rsync then "
            "deletes moved entries on the backup and sends them again."
        ]
        assert diffs == []
        assert _user_files(dest) == before
        assert (src / SNAPSHOT_FILENAME).read_bytes() == snapshot
        assert ssh_calls() == ["rsync", "helper"]

    def test_the_flag_then_runs_as_0_2_0_did(
        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
    ):
        # Behavior: with --no-remote-helper the same run goes through
        # without starting the helper: the move is listed as deleted and
        # created, and rsync sends the file again.
        # Bug caught: a flag that still tried the helper first would fail
        # the same way on a remote that cannot run it.
        src, dest, _before, _snapshot = self._renamed(
            tmp_path, remote_host, basic_options, caplog
        )
        remote_python(tmp_path, "exit 127")

        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog, **_BARE)

        assert rc == 0
        assert diffs == [
            "Diff: 0 dir moves, 0 file moves, 0 modified, 1 created, 1 deleted."
        ]
        assert _user_files(dest) == _user_files(src)
        assert ssh_calls() == ["rsync", "rsync"]

    def test_no_python_refuses_a_no_exclude_run_that_has_to_look(
        self, tmp_path, basic_options, caplog, remote_host
    ):
        # Behavior: a --no-exclude run that must ask what the backup holds
        # is refused the same way, naming the look as what it needed.
        # Bug caught: describing the excluded names without having looked.
        src, dest = _tree(tmp_path, "unfinished_downloads/part", "docs/keep")
        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
        remote_python(tmp_path, "exit 127")

        rc, _diffs = _backup(
            src, dest, remote_host, basic_options, caplog, no_exclude=True
        )

        assert rc == EXIT_REFUSED
        assert _refusals(caplog) == [
            "Refusing: irsync's helper cannot run on standin (exit status 127). "
            "This run needs it to check what the backup holds under .Trash-*, "
            ".cache, unfinished_downloads; nothing has been written. Pass "
            "--no-remote-helper to run without it: rsync then deletes moved "
            "entries on the backup and sends them again."
        ]

    def test_a_remote_that_cannot_be_reached_is_refused_without_the_flag(
        self, tmp_path, basic_options, caplog, remote_host
    ):
        # Behavior: ssh's own failure (status 255) is reported as such, and
        # no flag is offered: rsync could not reach the remote either.
        # Bug caught: offering --no-remote-helper when ssh itself failed
        # sends the user to a run that rsync fails in the same way.
        # Expected values: the message of section 5, (b).
        src, dest, before, _snapshot = self._renamed(
            tmp_path, remote_host, basic_options, caplog
        )
        remote_python(
            tmp_path,
            'echo "ssh: connect to host nas: Connection refused" >&2; exit 255',
        )

        rc, _diffs = _backup(src, dest, remote_host, basic_options, caplog)

        assert rc == EXIT_REFUSED
        assert _refusals(caplog) == [
            "Refusing: cannot reach standin over ssh (ssh: connect to host nas: "
            "Connection refused); nothing has been written."
        ]
        assert _user_files(dest) == before

    def test_a_remote_shell_that_prints_at_login_is_refused_and_escaped(
        self, tmp_path, basic_options, caplog, remote_host
    ):
        # Behavior: text in front of the helper's first line is not a
        # reply; it is shown escaped, with the likely cause.
        # Bug caught: printing it raw would let a remote restyle the
        # terminal; skipping it would let a remote put anything in front.
        # Expected values: the message of section 5, (c); the ESC byte the
        # "remote" printed appears as \x1b.
        src, dest, before, _snapshot = self._renamed(
            tmp_path, remote_host, basic_options, caplog
        )
        remote_python(tmp_path, "printf 'Welcome to \\033[31mnas\\n'; exit 0")

        rc, _diffs = _backup(src, dest, remote_host, basic_options, caplog)

        assert rc == EXIT_REFUSED
        assert _refusals(caplog) == [
            "Refusing: standin did not answer as irsync's helper does (got "
            '"Welcome to \\x1b[31mnas"). A remote shell that prints text at login '
            "does this, and it stops rsync as well; nothing has been written."
        ]
        assert _user_files(dest) == before

    @pytest.mark.parametrize(
        ("then", "why"),
        [
            (
                'echo "python3: gone" >&2; exit 127',
                "irsync's helper could not run there: python3: gone",
            ),
            (
                'echo "Connection to nas closed by remote host." >&2; exit 255',
                "ssh could not reach it or lost the connection: Connection to "
                "nas closed by remote host.",
            ),
            (
                "echo garbage; exit 0",
                'it did not answer as irsync\'s helper does: got "garbage"',
            ),
        ],
        ids=["the helper is gone", "the connection is lost", "not the helper's reply"],
    )
    def test_a_replay_that_does_not_finish_stops_before_rsync(
        self, tmp_path, basic_options, caplog, remote_host, ssh_calls, then, why
    ):
        # Behavior: if the remote stops answering as the helper does
        # between the readiness check and the replay, the run stops before
        # rsync and keeps the snapshot, so the next run plans the same
        # moves; the refusal says which of the three things happened.
        # Bug caught: going on to rsync would delete the moved file on the
        # backup and send it again; saving the snapshot would lose the move;
        # wording a lost connection as a helper that cannot run sends the
        # user to the wrong remedy.
        # Expected values: the stand-in python3 works once (the check),
        # then (the replay) is gone, plays ssh losing the connection (exit
        # 255), or prints a line that is no reply.
        src, dest, before, snapshot = self._renamed(
            tmp_path, remote_host, basic_options, caplog
        )
        real = (tmp_path / "stand-in-bin" / "python3").read_text().splitlines()[1]
        used = tmp_path / "python3-was-used-once"
        remote_python(
            tmp_path,
            f'if [ -e "{used}" ]; then {then}; fi\n: > "{used}"\n{real}',
        )

        rc, _diffs = _backup(src, dest, remote_host, basic_options, caplog)

        assert rc == EXIT_REFUSED
        assert _refusals(caplog) == [
            f"Refusing to continue: the replay on standin did not finish ({why}). "
            "Renames already made stay, and the next run skips them; rsync has "
            "not run and the snapshot is unchanged."
        ]
        assert _user_files(dest) == before
        assert (src / SNAPSHOT_FILENAME).read_bytes() == snapshot
        assert ssh_calls() == ["rsync", "helper", "helper"]

    def test_a_replay_step_that_fails_on_the_remote_stops_before_rsync(
        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
    ):
        # Behavior: a step that fails on the remote ("failed 2") is refused
        # with the step's two paths and the error, worded locally; rsync
        # does not run and the snapshot is kept.
        # Bug caught: the error came back as a bare FileNotFoundError that
        # left run_backup; under ALL that reads as a missing drive, a skip
        # with exit status 0, for a drive whose replay stopped part-way.
        # Expected values: the stand-in python3 works once (the readiness
        # check), then answers the replay with errno 2 (ENOENT) before its
        # first step, a/movie.mkv -> b/movie.mkv.
        src, dest, before, snapshot = self._renamed(
            tmp_path, remote_host, basic_options, caplog
        )
        real = (tmp_path / "stand-in-bin" / "python3").read_text().splitlines()[1]
        used = tmp_path / "python3-was-used-once"
        remote_python(
            tmp_path,
            f'if [ -e "{used}" ]; then cat >/dev/null; '
            "printf 'irsync-helper 1 3.11\\nfailed 2\\n'; exit 0; fi\n"
            f': > "{used}"\n{real}',
        )

        rc, _diffs = _backup(src, dest, remote_host, basic_options, caplog)

        assert rc == EXIT_REFUSED
        assert _refusals(caplog) == [
            f"Refusing to continue: the replay failed at {remote_host}:{dest}/a/movie.mkv"
            f" -> {remote_host}:{dest}/b/movie.mkv (No such file or directory). "
            "Renames already made stay, and the next run skips them; rsync has not "
            "run and the snapshot is unchanged."
        ]
        assert _user_files(dest) == before
        assert (src / SNAPSHOT_FILENAME).read_bytes() == snapshot
        assert ssh_calls() == ["rsync", "helper", "helper"]


class TestAHostThatLooksLikeAnOption:
    def test_it_is_refused_before_any_process_starts(
        self, tmp_path, basic_options, monkeypatch
    ):
        # Behavior: a destination whose host begins with "-" is refused
        # while the endpoints are resolved; neither rsync nor ssh is started.
        # Bug caught: rsync hands such a host to ssh as an option
        # (-oProxyCommand runs a command on this machine).
        import subprocess

        def no_process(*_args, **_kwargs):
            raise AssertionError("a process was started")

        monkeypatch.setattr(subprocess, "Popen", no_process)
        src, _dest = _tree(tmp_path, "a")

        with pytest.raises(ValueError, match="must not begin with '-'"):
            run_backup(
                source_arg=str(src),
                destination_arg="-oProxyCommand=reboot:/tmp/x",
                options=basic_options,
                args=_args(),
            )
