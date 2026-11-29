import contextlib
import io
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from irsync import rsync_runner
from irsync.options import Options
from irsync.rsync_runner import build_rsync_command, exclude_matcher, run_real_sync
from irsync.snapshot import snapshot_tree

from .conftest import (
    DEFAULT_SIGNALS,
    alive,
    end_group,
    pid_when_up,
    waiting_stand_in,
)


class TestBuildRsyncCommand:
    def test_canonical_flags_present(self):
        cmd = build_rsync_command(source="/src/", dest="/dst/", dry_run=False)
        for flag in (
            "--sparse",
            "-a",
            "-h",
            "-P",
            "-i",
            "--stats",
            "--one-file-system",
            "--delete-before",
        ):
            assert flag in cmd

    def test_endpoints_at_end(self):
        cmd = build_rsync_command(source="/src/", dest="/dst/", dry_run=False)
        assert cmd[-2] == "/src/"
        assert cmd[-1] == "/dst/"

    def test_dry_run_flag(self):
        cmd = build_rsync_command(source="/src/", dest="/dst/", dry_run=True)
        assert "--dry-run" in cmd

    def test_no_dry_run_by_default(self):
        cmd = build_rsync_command(source="/src/", dest="/dst/", dry_run=False)
        assert "--dry-run" not in cmd

    def test_excludes_snapshot_file_anchored_to_root(self):
        # The exclude pattern MUST be anchored with a leading slash so that
        # a user file named .irsync_snapshot.jsonl in a subdirectory still
        # gets backed up. Without the anchor, rsync matches the basename
        # at every level.
        cmd = build_rsync_command(source="/src/", dest="/dst/", dry_run=False)
        excluded = [cmd[j + 1] for j, x in enumerate(cmd[:-1]) if x == "--exclude"]
        assert "/.irsync_snapshot.jsonl" in excluded, (
            f"snapshot exclude must be anchored to root; got {excluded!r}"
        )
        assert ".irsync_snapshot.jsonl" not in excluded, (
            "unanchored .irsync_snapshot.jsonl exclude would skip subdir files of that name"
        )

    def test_excludes_lockfile_anchored_to_root(self):
        # NEW-H2: the lockfile is created by irsync at the source root and
        # must not be transferred to the dest tree. Anchored so a user file
        # at <src>/sub/.irsync.lock still gets backed up.
        cmd = build_rsync_command(source="/src/", dest="/dst/", dry_run=False)
        excluded = [cmd[j + 1] for j, x in enumerate(cmd[:-1]) if x == "--exclude"]
        assert "/.irsync.lock" in excluded, (
            f"lockfile exclude must be anchored to root; got {excluded!r}"
        )

    def test_excludes_snapshot_tempfile_pattern(self):
        # NEW-M1: orphan .irsync-snap-* tempfiles from a killed _atomic_write_snapshot
        # must not be transferred. Anchored to the source root.
        cmd = build_rsync_command(source="/src/", dest="/dst/", dry_run=False)
        excluded = [cmd[j + 1] for j, x in enumerate(cmd[:-1]) if x == "--exclude"]
        assert "/.irsync-snap-*" in excluded, (
            f"snap-tempfile exclude must be anchored to root; got {excluded!r}"
        )

    def test_user_excludes_added(self):
        cmd = build_rsync_command(
            source="/src/",
            dest="/dst/",
            dry_run=False,
            exclude_dirs=[".cache", "tmp"],
        )
        # Each user-supplied dir paired with --exclude
        for ex in (".cache", "tmp"):
            assert ex in cmd

    def test_ssh_port_and_key_for_remote(self):
        cmd = build_rsync_command(
            source="user@host:/src/",
            dest="/dst/",
            dry_run=False,
            ssh_port=2222,
            ssh_key="/home/u/.ssh/id_ed25519",
        )
        assert "-e" in cmd
        i = cmd.index("-e")
        ssh_cmd = cmd[i + 1]
        assert "ssh" in ssh_cmd
        assert "-p 2222" in ssh_cmd
        assert "/home/u/.ssh/id_ed25519" in ssh_cmd

    def test_no_ssh_options_for_local(self):
        cmd = build_rsync_command(source="/src/", dest="/dst/", dry_run=False)
        assert "-e" not in cmd


class TestExcludeMatcher:
    """The diff must leave out exactly the paths rsync's --exclude skips."""

    # Names chosen to tell rsync's per-component matching apart from the
    # likely wrong ones: excluded dirs at the root and nested, a file named
    # like an excluded dir, and near-misses by prefix, substring and case.
    TREE = (
        "keep.txt",
        ".Trash-1000/files/a.txt",
        "sub/.Trash-1001/files/b.txt",
        "my.Trash-notes.txt",
        ".TRASH-1000/c.txt",
        ".cache/d.txt",
        ".cache2/e.txt",
        "sub/.cache",
        "unfinished_downloads/f.part",
        "docs/unfinished_downloads_old/g.txt",
    )

    @pytest.mark.parametrize(
        "patterns",
        [Options.without_drive_config().exclude_dirs, []],
        ids=["default-excludes", "no-excludes"],
    )
    def test_agrees_with_rsync(self, tmp_path, patterns):
        # Behavior: the paths the matcher keeps are exactly the paths rsync
        # copies with the same excludes.
        # Bug caught: testing only the final name would keep the contents of
        # an excluded dir in the diff (.Trash-1000/files/a.txt); prefix or
        # substring matching would drop .cache2 or my.Trash-notes.txt; an
        # empty pattern list compiled to a match-everything regex would drop
        # the whole tree.
        # Expected values: real rsync is the oracle.
        src, dest = tmp_path / "src", tmp_path / "dest"
        for rel in self.TREE:
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            (src / rel).write_text(rel)
        dest.mkdir()
        cmd = build_rsync_command(
            source=f"{src}/", dest=f"{dest}/", dry_run=False, exclude_dirs=patterns
        )
        subprocess.run(cmd, check=True, capture_output=True)  # noqa: S603
        copied = {
            (Path(d) / n).relative_to(dest).as_posix()
            for d, dirs, files in os.walk(dest)
            for n in dirs + files
        }

        excluded = exclude_matcher(patterns)
        kept = {
            r["path"]
            for r in snapshot_tree(src)
            if r["path"] != "." and not excluded(r["path"])
        }

        assert kept == copied

    @pytest.mark.parametrize("pattern", ["docs/tmp", "/.cache", "cache/", "tmp**"])
    def test_rejects_patterns_rsync_matches_against_the_whole_path(self, pattern):
        # Behavior: a pattern with "/" or "**" is refused.
        # Bug caught: rsync matches such a pattern against the whole path
        # (man rsync, INCLUDE/EXCLUDE PATTERN RULES), so accepting it would
        # let the diff silently disagree with what rsync transfers, which is
        # how a move into an excluded dir got replayed onto the backup.
        with pytest.raises(ValueError, match=re.escape(repr(pattern))):
            exclude_matcher([pattern])


class TestRunRealSyncIsolation:
    def test_7th_h2_starts_child_in_new_session(self, monkeypatch):
        # 7th-NEW-H2: without start_new_session=True, an irsync parent
        # killed by SIGKILL leaves the rsync child running in the parent's
        # process group. The kernel releases the lockfile fd on parent
        # death, so the very next irsync invocation can acquire the lock
        # and start a SECOND rsync that races the orphan on the same dest
        # — overlapping writes and --delete-before sweeps. Putting the
        # child in its own session/pgrp also detaches it from the
        # controlling tty so a Ctrl+C delivered via the terminal doesn't
        # double-deliver to both processes.
        captured: dict[str, object] = {}

        class _FakeProc:
            stderr = io.StringIO("")
            returncode = 0

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        def _fake_popen(cmd, **kwargs):
            captured.update(kwargs)
            return _FakeProc()

        monkeypatch.setattr("irsync.rsync_runner.subprocess.Popen", _fake_popen)
        rc = run_real_sync(["rsync", "/a/", "/b/"])
        assert rc == 0
        assert captured.get("start_new_session") is True, (
            "rsync child must run in its own session/pgrp so a parent "
            "SIGKILL doesn't leave the child as an orphan racing future runs"
        )

    def test_8th_h3_run_real_sync_installs_sigterm_handler_during_run(
        self, monkeypatch
    ):
        # 8th-NEW-H3: Python's default SIGTERM handler kills the process
        # without raising, so the new try/except BaseException cleanup
        # never runs and rsync orphans on cron timeout / systemctl stop —
        # exactly the case 7th-NEW-H2's start_new_session was supposed to
        # mitigate. Install a SIGTERM handler in run_real_sync so the
        # signal reaches the cleanup path. Restore the original handler
        # on exit so this doesn't leak global state into other tests.
        import signal as _signal

        signal_calls: list[tuple] = []
        original_signal = _signal.signal

        def _record_signal(signum, handler):
            signal_calls.append((signum, handler))
            return original_signal(signum, handler)

        monkeypatch.setattr("irsync.rsync_runner.signal.signal", _record_signal)

        class _FakeProc:
            stderr = io.StringIO("")
            returncode = 0
            pid = 1234

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        monkeypatch.setattr(
            "irsync.rsync_runner.subprocess.Popen", lambda *a, **k: _FakeProc()
        )

        run_real_sync(["rsync", "/a/", "/b/"])

        sigterm_sets = [c for c in signal_calls if c[0] == _signal.SIGTERM]
        assert len(sigterm_sets) >= 2, (
            f"expected SIGTERM to be installed then restored; "
            f"got {len(sigterm_sets)} signal.signal(SIGTERM, ...) calls: "
            f"{sigterm_sets!r}"
        )
        # The first call installs our handler (callable, not the default).
        installed_handler = sigterm_sets[0][1]
        assert callable(installed_handler), (
            f"installed SIGTERM handler must be callable; got {installed_handler!r}"
        )
        # The last call restores something (could be the previous handler,
        # SIG_DFL, SIG_IGN, or None — the exact value depends on the env).
        # We just want to confirm restoration happened.
        assert sigterm_sets[-1][1] != installed_handler, (
            "SIGTERM handler must be restored on run_real_sync exit; "
            "the last signal.signal call should not still be our handler"
        )

    def test_8th_h3_sigterm_handler_raises_keyboardinterrupt(self, monkeypatch):
        # The installed SIGTERM handler must raise so the BaseException
        # cleanup fires. KeyboardInterrupt is the natural choice — already
        # caught by the existing except BaseException block.
        import signal as _signal

        captured: dict[str, object] = {}

        def _capture(signum, handler):
            if signum == _signal.SIGTERM and callable(handler):
                captured.setdefault("handler", handler)
            return _signal.SIG_DFL

        monkeypatch.setattr("irsync.rsync_runner.signal.signal", _capture)

        class _FakeProc:
            stderr = io.StringIO("")
            returncode = 0
            pid = 5555

            def wait(self, timeout=None):
                return 0

            def terminate(self):
                pass

            def kill(self):
                pass

        monkeypatch.setattr(
            "irsync.rsync_runner.subprocess.Popen", lambda *a, **k: _FakeProc()
        )

        run_real_sync(["rsync", "/a/", "/b/"])

        handler = captured.get("handler")
        assert handler is not None, "SIGTERM handler was never installed"
        with pytest.raises(KeyboardInterrupt):
            handler(_signal.SIGTERM, None)

    def test_8th_h2_cancel_sends_sigterm_to_process_group_not_just_leader(
        self, monkeypatch
    ):
        # 8th-NEW-H2: with start_new_session=True, the rsync child is the
        # leader of its own process group. proc.terminate() targets only
        # the leader — when rsync has spawned ssh for a remote endpoint,
        # ssh inherits the new pgrp but doesn't get the signal and keeps
        # writing to dest. The cleanup must signal the whole pgrp via
        # os.killpg so the ssh child dies with rsync.
        import signal as _signal

        events: dict[str, object] = {"killpg_calls": []}

        class _RaisingStderr:
            def __iter__(self):
                return self

            def __next__(self):
                raise KeyboardInterrupt

            def close(self):
                pass

        class _FakeProc:
            stderr = _RaisingStderr()
            pid = 12345

            def wait(self, timeout=None):
                return -2

            def terminate(self):
                events["plain_terminate_called"] = True

            def kill(self):
                events["plain_kill_called"] = True

        monkeypatch.setattr(
            "irsync.rsync_runner.subprocess.Popen", lambda *a, **k: _FakeProc()
        )
        monkeypatch.setattr("irsync.rsync_runner.os.getpgid", lambda pid: 99999)

        def _record_killpg(pgid, sig):
            events["killpg_calls"].append((pgid, sig))

        monkeypatch.setattr("irsync.rsync_runner.os.killpg", _record_killpg)

        with pytest.raises(KeyboardInterrupt):
            run_real_sync(["rsync", "/a/", "/b/"])

        calls = events["killpg_calls"]
        assert calls, (
            "cleanup must call os.killpg to signal the whole process group "
            "(rsync + any forked ssh), not just the rsync leader"
        )
        first_pgid, first_sig = calls[0]
        assert first_pgid == 99999, (
            f"killpg must target the rsync child's pgid; got {first_pgid!r}"
        )
        assert first_sig == _signal.SIGTERM, (
            f"first killpg must be SIGTERM, escalating to SIGKILL only after "
            f"timeout; got {first_sig!r}"
        )

    def test_7th_h2_keyboardinterrupt_during_stream_terminates_child(self, monkeypatch):
        # 7th-NEW-H2: when the stderr-streaming loop is interrupted (Ctrl+C
        # → KeyboardInterrupt, or any other BaseException), the rsync
        # child must be terminated before the exception propagates.
        # Otherwise the child keeps writing to dest while the parent's
        # cleanup runs, and the next irsync run can race it. The 8th pass
        # routes the kill through os.killpg (whole process group, so ssh
        # forks die too); accept either signaling path here.
        events: dict[str, object] = {
            "terminated": False,
            "killed": False,
            "killpg_calls": [],
        }

        class _RaisingStderr:
            closed = False

            def __iter__(self):
                return self

            def __next__(self):
                raise KeyboardInterrupt

            def close(self):
                self.closed = True

        class _FakeProc:
            stderr = _RaisingStderr()
            returncode = -2
            pid = 4242

            def wait(self, timeout=None):
                return -2

            def terminate(self):
                events["terminated"] = True

            def kill(self):
                events["killed"] = True

        monkeypatch.setattr(
            "irsync.rsync_runner.subprocess.Popen", lambda *a, **k: _FakeProc()
        )
        monkeypatch.setattr("irsync.rsync_runner.os.getpgid", lambda pid: 7777)
        monkeypatch.setattr(
            "irsync.rsync_runner.os.killpg",
            lambda pgid, sig: events["killpg_calls"].append((pgid, sig)),
        )
        with pytest.raises(KeyboardInterrupt):
            run_real_sync(["rsync", "/a/", "/b/"])
        assert events["terminated"] or events["killpg_calls"], (
            "rsync child must be signaled when the stderr loop is "
            "interrupted, so it can't continue writing to dest after the "
            "parent has aborted"
        )

    @pytest.mark.parametrize(
        "signum", [signal.SIGTERM, signal.SIGHUP], ids=["SIGTERM", "SIGHUP"]
    )
    def test_a_signal_that_ends_irsync_ends_rsync(self, tmp_path, signum):
        # Behavior: irsync is sent SIGTERM, or SIGHUP as a closed terminal
        # sends it, during a real run; once irsync has exited, rsync is gone
        # too (AD-16).
        # Bug caught: Python's default action for the signal ends irsync
        # without running the clean-up, and rsync, in a session of its own,
        # never gets the signal: it goes on writing to the backup with no
        # irsync to record the snapshot, and can race the next run.
        # Expected values: the stand-in would wait 60 s by itself; it must
        # be gone within 5 s of irsync's exit. Real processes, no fakes.
        pidfile = tmp_path / "pid"
        src = str(Path(rsync_runner.__file__).parents[1])
        script = (
            DEFAULT_SIGNALS + "import sys\n"
            f"sys.path.insert(0, {src!r})\n"
            "from irsync.rsync_runner import run_real_sync\n"
            f"run_real_sync({waiting_stand_in(pidfile)!r})\n"
        )
        irsync = subprocess.Popen([sys.executable, "-I", "-c", script])
        try:
            pid = pid_when_up(pidfile)
            irsync.send_signal(signum)
            irsync.wait(timeout=20)
            deadline = time.monotonic() + 5
            while alive(pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            assert not alive(pid), "rsync outlived irsync"
        finally:
            irsync.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                irsync.wait(timeout=5)
            end_group(pidfile)

    def test_a_second_signal_does_not_stop_the_ending_of_rsync(self, tmp_path):
        # Behavior: a second SIGHUP that arrives while irsync is ending
        # rsync changes nothing: irsync still waits for rsync and kills it
        # when it will not go.
        # Bug caught: a handler that raises on every delivery interrupts
        # the wait between SIGTERM and SIGKILL, irsync exits at once and an
        # rsync that has not ended yet stays, writing to the backup
        # (reproduced 2026-11-28). A closed terminal sends a foreground job
        # SIGHUP twice, a fraction of a millisecond apart.
        # Expected values: the stand-in ignores SIGTERM, so only the
        # SIGKILL that follows the 5 s wait ends it; the second signal
        # lands 0.5 s into that wait. It is gone once irsync has exited.
        pidfile = tmp_path / "pid"
        src = str(Path(rsync_runner.__file__).parents[1])
        stubborn = waiting_stand_in(pidfile, ignores_sigterm=True)
        script = (
            DEFAULT_SIGNALS + "import sys\n"
            f"sys.path.insert(0, {src!r})\n"
            "from irsync.rsync_runner import run_real_sync\n"
            f"run_real_sync({stubborn!r})\n"
        )
        irsync = subprocess.Popen([sys.executable, "-I", "-c", script])
        try:
            pid = pid_when_up(pidfile)
            time.sleep(0.2)  # the stand-in is ignoring SIGTERM by now
            irsync.send_signal(signal.SIGHUP)
            time.sleep(0.5)
            irsync.send_signal(signal.SIGHUP)
            irsync.wait(timeout=20)
            assert not alive(pid), "rsync outlived irsync"
        finally:
            irsync.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                irsync.wait(timeout=5)
            end_group(pidfile)
