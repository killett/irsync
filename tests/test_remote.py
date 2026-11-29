"""irsync.remote: the ssh command, the reply grammar, and what a broken remote gets."""

import contextlib
import io
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from irsync import remote
from irsync.remote import (
    LOOK_ITEM,
    STEP_ITEM,
    HelperUnavailable,
    NotUnderstood,
    Reply,
    Unreachable,
    helper_command,
    read_reply,
)

from .conftest import DEFAULT_SIGNALS, HELPER_PYTHON
from .conftest import alive as _alive
from .conftest import end_group as _end_group
from .conftest import pid_when_up as _pid_when_up
from .conftest import waiting_stand_in as _waits

_HELLO = remote.encode_request("hello", b"/backup")


def _fake(code: str) -> list[str]:
    """Return a command that plays ssh: a Python that does what ``code`` says."""
    return [sys.executable, "-c", code]


def _says(*lines: str, status: int = 0, stderr: str = "") -> list[str]:
    """Return a command that prints ``lines``, writes ``stderr`` and exits with ``status``."""
    return _fake(
        "import sys\n"
        f"sys.stdout.write({''.join(line + chr(10) for line in lines)!r})\n"
        "sys.stdout.flush()\n"
        f"sys.stderr.write({stderr!r})\n"
        f"sys.exit({status})\n"
    )


class _Terminated(Exception):
    """Raised by the test's own signal handler, if that handler is ever called."""


def _test_handler(_signum: int, _frame: object) -> None:
    """Stand for a signal handler installed before ``call``."""
    raise _Terminated


@pytest.fixture
def started(monkeypatch):
    """Record each process ``remote.call`` starts; end any it left running."""
    procs: list[subprocess.Popen[bytes]] = []
    real = subprocess.Popen

    def recording(*args, **kwargs):
        proc = real(*args, **kwargs)
        procs.append(proc)
        return proc

    monkeypatch.setattr(remote.subprocess, "Popen", recording)
    yield procs
    for proc in procs:
        proc.kill()
        proc.wait(timeout=5)


class TestHelperCommand:
    def test_it_is_ssh_with_the_users_options_then_the_fixed_command(self):
        # Behavior: the user's port and key, the options that turn off the
        # terminal and every forwarding, "--", the host, and the constant
        # remote command as ONE argument.
        # Bug caught: without "--" a host could be read as an option;
        # an option such as StrictHostKeyChecking=no here would weaken
        # every connection; splitting the remote command into several
        # arguments would let the local side re-join it differently.
        assert helper_command("u@nas", 2222, "/k/id") == [
            "ssh",
            "-p",
            "2222",
            "-i",
            "/k/id",
            "-T",
            "-x",
            "-a",
            "-o",
            "ClearAllForwardings=yes",
            "--",
            "u@nas",
            remote.REMOTE_COMMAND,
        ]


class TestReadReply:
    @pytest.mark.parametrize(
        ("text", "item", "expected"),
        [
            (b"ok\n", LOOK_ITEM, Reply((), b"ok", 0)),
            (
                b"f 5 1700000000123456789\n-\nd 4096 -9223372036854775808000000000\n"
                b"l 3 0\no 0 7\nok\n",
                LOOK_ITEM,
                Reply(
                    (
                        b"f 5 1700000000123456789",
                        b"-",
                        b"d 4096 -9223372036854775808000000000",
                        b"l 3 0",
                        b"o 0 7",
                    ),
                    b"ok",
                    0,
                ),
            ),
            (
                b"moved\nmissing\nexists\nsymlink\nok\n",
                STEP_ITEM,
                Reply((b"moved", b"missing", b"exists", b"symlink"), b"ok", 0),
            ),
            (b"moved\nfailed 13\n", STEP_ITEM, Reply((b"moved",), b"failed", 13)),
            (b"xdev 999999999\n", STEP_ITEM, Reply((), b"xdev", 999999999)),
            (b"root 122\n", LOOK_ITEM, Reply((), b"root", 122)),
            (b"bad-request\n", LOOK_ITEM, Reply((), b"bad-request", 0)),
        ],
    )
    def test_every_line_of_the_grammar(self, text, item, expected):
        # Behavior: item lines up to a final line; the final line's word
        # and number.
        # Bug caught: a parser that took "failed 13" for an item, or lost
        # the number, would report a failed replay as done; a number bound
        # tighter than nine digits would refuse a three-digit errno or a
        # large check index as garbage.
        # A look's mtime may have 28 digits, as lstat can give a local
        # destination: a 64-bit count of seconds, in nanoseconds.
        # Expected values: 122 is EDQUOT on Linux; 999999999 is the largest
        # number of nine digits; -9223372036854775808000000000 is -2**63
        # seconds in nanoseconds, 28 digits.
        assert read_reply(io.BytesIO(text), item, 5) == expected

    @pytest.mark.parametrize(
        ("text", "item"),
        [
            (b"moved\n", LOOK_ITEM),
            (b"f 5\nok\n", LOOK_ITEM),
            (b"f 5 12 extra\nok\n", LOOK_ITEM),
            (b"x 5 12\nok\n", LOOK_ITEM),
            (b"f five 12\nok\n", LOOK_ITEM),
            (b"-\n", STEP_ITEM),
            (b"moved \nok\n", STEP_ITEM),
            (b"MOVED\nok\n", STEP_ITEM),
            (b"renamed /etc/passwd\nok\n", STEP_ITEM),
            (b"failed\n", STEP_ITEM),
            (b"failed -1\n", STEP_ITEM),
            (b"ok 1\n", STEP_ITEM),
            (b"\x1b[31mmoved\nok\n", STEP_ITEM),
            (b"\n", STEP_ITEM),
        ],
        ids=repr,
    )
    def test_a_line_outside_the_grammar_is_refused(self, text, item):
        # Behavior: anything that is not exactly an item of this request or
        # a final line stops the reading.
        # Bug caught: a lenient parser would let a remote put a path, text
        # or terminal escapes into what irsync goes on to print.
        with pytest.raises(remote._Garbled):
            read_reply(io.BytesIO(text), item, 5)

    def test_more_items_than_were_asked_for_are_refused(self):
        # Bug caught: a remote could otherwise make irsync hold as many
        # lines as it cares to send.
        with pytest.raises(remote._Garbled):
            read_reply(io.BytesIO(b"moved\nmoved\nmoved\nok\n"), STEP_ITEM, 2)

    def test_a_line_longer_than_any_reply_line_is_refused_unread(self):
        # Behavior: no more than 65 bytes of a line are ever read.
        # Bug caught: readline() without a limit would read a gigabyte
        # "line" into memory before looking at it.
        stream = io.BytesIO(b"m" * 10_000 + b"\nok\n")

        with pytest.raises(remote._Garbled):
            read_reply(stream, STEP_ITEM, 5)
        assert stream.tell() == 65

    @pytest.mark.parametrize("text", [b"failed 2147483648\n", b"root 9999999999\n"])
    def test_a_number_too_large_to_be_an_errno_is_refused(self, text):
        # Behavior: the number of a final line stays within what a C int
        # holds, so that no number the grammar accepts can break what is
        # done with it.
        # Bug caught: a number of ten digits is accepted, reaches
        # os.strerror, which raises OverflowError, an exception nothing
        # above expects: a hostile remote would turn a refusal into a
        # traceback, after renames were made in the middle of a replay.
        # Expected values: 2147483648 is one more than the largest C int,
        # and 9999999999 is ten digits; both are outside the grammar.
        with pytest.raises(remote._Garbled):
            read_reply(io.BytesIO(text), STEP_ITEM, 5)

    @pytest.mark.parametrize("text", [b"", b"moved\n", b"moved\nmo"])
    def test_output_that_ends_before_the_final_line_is_not_a_reply(self, text):
        # Bug caught: taking a reply cut off by a lost connection for a
        # complete one would tally the steps that never ran as done.
        with pytest.raises(remote._Ended):
            read_reply(io.BytesIO(text), STEP_ITEM, 5)


class TestCall:
    def test_ssh_runs_in_a_session_of_its_own(self):
        # Behavior: the command is started as the leader of a new session,
        # as rsync is (AD-16), so that ending it ends everything it started
        # and nothing else.
        # Bug caught: started in irsync's own process group, the group kill
        # that ends a stuck ssh would end irsync itself.
        # Expected values: the fake answers "ok" only as a session leader.
        leader = _fake(
            "import os\n"
            "print('irsync-helper 1 3.11')\n"
            "print('ok' if os.getsid(0) == os.getpid() else 'bad-request')\n"
        )

        assert remote.call(leader, _HELLO, host="nas").final == b"ok"

    def test_the_real_helper_answers(self, tmp_path):
        # Behavior: the program and the request go in, a checked reply
        # comes out. HELPER_PYTHON stands for the remote's python3.
        (tmp_path / "a").write_bytes(b"12345")
        request = remote.encode_request("look", bytes(tmp_path), [b"a", b"x"], [2])

        reply = remote.call(
            [HELPER_PYTHON, "-I", "-c", remote.LOADER],
            request,
            host="nas",
            item=LOOK_ITEM,
            max_items=2,
        )

        assert reply.final == b"ok"
        assert reply.items[0].startswith(b"f 5 ") and reply.items[1] == b"-"

    def test_no_python_on_the_remote(self):
        # Behavior: nothing on standard output and a status other than 255
        # means the helper could not run; the reason is the remote shell's
        # own last line.
        # Bug caught: reporting it as a lost connection would send the user
        # to their network instead of to the missing interpreter.
        command = _says(status=127, stderr="motd\nsh: 1: python3: not found\n")

        with pytest.raises(HelperUnavailable) as excinfo:
            remote.call(command, _HELLO, host="nas")

        assert (excinfo.value.host, excinfo.value.reason) == (
            "nas",
            "sh: 1: python3: not found",
        )

    def test_nothing_at_all_names_the_exit_status(self):
        # Bug caught: an empty reason, when a key restricted to rsync says
        # nothing at all.
        with pytest.raises(HelperUnavailable) as excinfo:
            remote.call(_says(status=1), _HELLO, host="nas")

        assert excinfo.value.reason == "exit status 1"

    def test_the_remotes_last_error_line_is_cut_short_and_escaped(self):
        # Behavior: of what the remote wrote to standard error, the last
        # line is shown, cut to 200 bytes, with its control characters
        # escaped (design section 4).
        # Bug caught: standard error is the one place a remote can put free
        # text; shown raw it could clear or restyle the terminal, and shown
        # whole a line could be as long as the remote likes.
        # Expected values: a 300-byte line that opens with the 4-byte
        # sequence ESC [ 2 J; its first 200 bytes are that sequence and 196
        # "x", with the ESC shown as \x1b.
        line = "\x1b[2J" + "x" * 296
        command = _says(status=127, stderr=f"motd\n{line}\n")

        with pytest.raises(HelperUnavailable) as excinfo:
            remote.call(command, _HELLO, host="nas")

        assert excinfo.value.reason == "\\x1b[2J" + "x" * 196

    def test_only_the_tail_of_the_remotes_error_output_is_kept(self):
        # Behavior: of the remote's standard error only the last 4096 bytes
        # are kept, so a line written before them is never shown.
        # Bug caught: keeping all of it lets a remote make irsync hold as
        # much as it cares to write.
        # Expected values: a marker line, then 5000 newlines; the kept tail
        # is newlines only, so the reason falls back to the exit status.
        command = _says(status=127, stderr="marker\n" + "\n" * 5000)

        with pytest.raises(HelperUnavailable) as excinfo:
            remote.call(command, _HELLO, host="nas")

        assert excinfo.value.reason == "exit status 127"

    def test_a_python_too_old(self):
        # Behavior: the first line names a Python older than 3.9.
        # Expected values: what a real 3.6 answered on 2026-11-28.
        with pytest.raises(HelperUnavailable) as excinfo:
            remote.call(_says("irsync-helper 1 3.6", status=3), _HELLO, host="nas")

        assert excinfo.value.reason == "python3 there is 3.6; 3.9 or later is needed"

    @pytest.mark.parametrize("lines", [[], ["irsync-helper 1 3.11", "moved"]])
    def test_ssh_failing_is_unreachable(self, lines):
        # Behavior: status 255 is ssh's own, before a whole reply: it could
        # not connect, or the connection was lost part-way.
        # Bug caught: calling a lost connection "the helper cannot run"
        # would offer --no-remote-helper for a network fault.
        command = _says(
            *lines, status=255, stderr="ssh: connect to host nas: Connection refused\n"
        )

        with pytest.raises(Unreachable) as excinfo:
            remote.call(command, _HELLO, host="nas", item=STEP_ITEM, max_items=2)

        assert excinfo.value.reason == "ssh: connect to host nas: Connection refused"

    @pytest.mark.parametrize(
        ("mode", "reason"),
        [
            (None, "cannot start ssh: No such file or directory"),
            (0o644, "cannot start ssh: Permission denied"),
        ],
        ids=["not there", "not executable"],
    )
    def test_an_ssh_that_cannot_be_started_is_unreachable(self, tmp_path, mode, reason):
        # Behavior: when the ssh program cannot be started at all (not on
        # PATH, or not executable), the remote cannot be reached, and the
        # reason says so in the operating system's words.
        # Bug caught: the bare FileNotFoundError from starting ssh left
        # call, so no refusal caught it; under ALL the drive was then
        # "skipped (missing/unmounted drive)" and the run exited 0 without
        # backing it up.
        # Expected values: the C library's text for ENOENT and EACCES,
        # which Linux and macOS share.
        ssh = tmp_path / "ssh"
        if mode is not None:
            ssh.write_text("#!/bin/sh\nexit 0\n")
            ssh.chmod(mode)

        with pytest.raises(Unreachable) as excinfo:
            remote.call([str(ssh), "nas", remote.REMOTE_COMMAND], _HELLO, host="nas")

        assert (excinfo.value.host, excinfo.value.reason) == ("nas", reason)

    def test_a_whole_reply_counts_whatever_ssh_exits_with_afterwards(self):
        # Bug caught: discarding a complete reply because the connection
        # dropped during teardown would report a finished replay as lost.
        command = _says("irsync-helper 1 3.11", "moved", "ok", status=255)

        reply = remote.call(command, _HELLO, host="nas", item=STEP_ITEM, max_items=1)

        assert reply == Reply((b"moved",), b"ok", 0)

    def test_text_before_the_first_line_is_not_understood_and_is_escaped(self):
        # Behavior: a remote shell that prints at login is reported with
        # what it printed, escaped.
        # Bug caught: skipping lines until one fits would let a remote hide
        # anything in front; printing them raw would let it restyle the
        # terminal.
        command = _says("Welcome to \x1b[31mnas", "irsync-helper 1 3.11", "ok")

        with pytest.raises(NotUnderstood) as excinfo:
            remote.call(command, _HELLO, host="nas")

        assert excinfo.value.reason == 'got "Welcome to \\x1b[31mnas"'

    def test_a_reply_that_ends_early_without_ssh_failing(self):
        # Behavior: the helper died part-way (status 1, not 255): the reply
        # is not understood, and the remote's last error line is shown.
        command = _says(
            "irsync-helper 1 3.11",
            "moved",
            status=1,
            stderr="Traceback (most recent call last):\nValueError: boom\n",
        )

        with pytest.raises(NotUnderstood) as excinfo:
            remote.call(command, _HELLO, host="nas", item=STEP_ITEM, max_items=2)

        assert excinfo.value.reason == "the reply ended early: ValueError: boom"

    def test_bytes_that_never_make_a_line_mean_the_helper_did_not_run(self):
        # Behavior: output that ends before one whole line, with a status
        # other than 255, means the helper never answered; the reason is
        # the remote's own last error line. A key whose forced command is
        # "rsync --server" does this: rsync writes its 4-byte greeting and
        # exits with status 2 (probed with rsync 3.4.1 on 2026-11-28).
        # Bug caught: counting those bytes as a reply that ended early
        # gives the refusal that blames a login banner, says rsync is
        # stopped as well, and never names --no-remote-helper, which is
        # the remedy for such a key.
        # Expected values: HelperUnavailable with rsync's last error line.
        said = "rsync error: protocol incompatibility (code 2) at compat.c(622)"
        command = _fake(
            "import sys\n"
            "sys.stdout.buffer.write(b' \\x00\\x00\\x00')\n"
            "sys.stdout.flush()\n"
            f"sys.stderr.write({said + chr(10)!r})\n"
            "sys.exit(2)\n"
        )

        with pytest.raises(HelperUnavailable) as excinfo:
            remote.call(command, _HELLO, host="nas")

        assert (excinfo.value.host, excinfo.value.reason) == ("nas", said)

    def test_another_format_version_is_not_understood(self):
        # Bug caught: reading a reply in a format this irsync does not know.
        with pytest.raises(NotUnderstood):
            remote.call(_says("irsync-helper 2 3.11", "ok"), _HELLO, host="nas")

    def test_a_remote_that_never_stops_talking_is_cut_off(self):
        # Behavior: once a line breaks the grammar irsync stops reading and
        # ends ssh; it does not wait for the remote to finish.
        # Bug caught: waiting for the process, or reading to the end, hangs
        # the backup on a remote that writes forever.
        # Expected values: well under the 10 s an orderly exit is given.
        endless = _fake("import sys\nwhile True:\n    sys.stdout.write('x' * 4096)\n")
        started = time.monotonic()

        with pytest.raises(NotUnderstood) as excinfo:
            remote.call(endless, _HELLO, host="nas")

        assert time.monotonic() - started < 5
        assert excinfo.value.reason == f'got "{"x" * 65}"'

    def test_a_remote_that_does_not_read_a_large_request(self):
        # Behavior: a remote that exits without reading does not make
        # irsync fail on its own write, or wait on it.
        # Bug caught: BrokenPipeError out of the writer, or a deadlock
        # between writing the request and reading the reply.
        # Expected values: a 2 MB request, more than any pipe buffers.
        request = remote.encode_request("look", b"/r", [b"p" * 100] * 20_000, [20_000])

        with pytest.raises(HelperUnavailable) as excinfo:
            remote.call(_says(status=127), request, host="nas")

        assert excinfo.value.reason == "exit status 127"

    def test_a_remote_that_goes_quiet_without_exiting_is_ended(
        self, tmp_path, monkeypatch
    ):
        # Behavior: when the output ends but ssh does not exit, irsync
        # waits a bounded time, reports that, and ends the process even if
        # it ignores the polite signal.
        # Bug caught: waiting for ever on a remote that closed its output
        # and hung; or leaving such an ssh behind when the run moves on.
        # Expected values: the waits are shortened for the test; the fake
        # records its pid, which must be gone afterwards.
        monkeypatch.setattr(remote, "_EXIT_WAIT", 0.3)
        monkeypatch.setattr(remote, "_KILL_WAIT", 0.3)
        pidfile = tmp_path / "pid"
        stubborn = _fake(
            "import os, signal, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            f"open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
            "os.close(1)\n"
            "os.close(2)\n"
            "time.sleep(60)\n"
        )
        started = time.monotonic()

        with pytest.raises(HelperUnavailable) as excinfo:
            remote.call(stubborn, _HELLO, host="nas")

        assert excinfo.value.reason == "ssh did not exit"
        assert time.monotonic() - started < 10
        with pytest.raises(ProcessLookupError):
            os.kill(int(pidfile.read_text()), 0)

    @pytest.mark.parametrize(
        "error",
        [OSError("unreadable"), KeyboardInterrupt()],
        ids=["error", "interrupt"],
    )
    def test_no_ssh_is_started_unless_what_is_sent_could_be_built(
        self, tmp_path, monkeypatch, started, error
    ):
        # Behavior: what is sent is built before ssh is started, so when
        # reading the helper's source raises, or an interrupt arrives while
        # it is read, call raises that and no ssh was ever started.
        # Bug caught: starting ssh first leaves it running, in a session of
        # its own with nothing to stop it, for as long as the remote keeps
        # the connection (security review 6-4, 2026-11-28).
        # Expected values: the very error raised, and no process started.
        def unreadable() -> bytes:
            raise error

        monkeypatch.setattr(remote, "helper_source", unreadable)

        with pytest.raises(type(error)) as excinfo:
            remote.call(_waits(tmp_path / "pid"), _HELLO, host="nas")

        assert excinfo.value is error
        assert started == []

    def test_what_is_sent_is_built_before_the_signals_are_taken_over(self, monkeypatch):
        # Behavior: while call builds what it sends, SIGTERM and SIGHUP
        # still have the handlers from before; call's own are in place
        # only around ssh.
        # Bug caught: the first build imports a dozen modules. With call's
        # handlers already installed, an interrupt raised inside the import
        # machinery is ignored by Python, and since only the first signal
        # interrupts, every later one is then dropped until call returns:
        # one SIGTERM in the first 12 ms had no effect in 4 of 600 runs
        # (2026-11-29). Nothing is running yet at that point, so the
        # default action, or whatever handler was there, is the right one.
        # Expected values: the test's own handler, by identity, for both.
        both = (signal.SIGTERM, signal.SIGHUP)
        seen: list[list[object]] = []
        real = remote.helper_source

        def recording() -> bytes:
            seen.append([signal.getsignal(signum) for signum in both])
            return real()

        monkeypatch.setattr(remote, "helper_source", recording)
        before = {signum: signal.signal(signum, _test_handler) for signum in both}
        try:
            reply = remote.call(_says("irsync-helper 1 3.11", "ok"), _HELLO, host="nas")
        finally:
            for signum, handler in before.items():
                signal.signal(signum, handler)

        assert reply == Reply((), b"ok", 0)
        assert seen == [[_test_handler, _test_handler]]

    def test_ssh_is_ended_when_call_fails_right_after_starting_it(
        self, tmp_path, monkeypatch, started
    ):
        # Behavior: everything call does after starting ssh is covered by
        # the clean-up that ends ssh: when the threads that feed and drain
        # it cannot be made, call raises and ssh has ended.
        # Bug caught: work done between the start and the try leaves ssh
        # running when it fails, as "can't start new thread" does at a
        # process limit.
        # Expected values: the stand-in waits a minute by itself; it must
        # have ended by the time call has raised.
        def no_thread(*_args: object, **_kwargs: object) -> None:
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr(remote.threading, "Thread", no_thread)

        with pytest.raises(RuntimeError, match="can't start new thread"):
            remote.call(_waits(tmp_path / "pid"), _HELLO, host="nas")

        assert [proc.poll() is not None for proc in started] == [True]
        # No thread was started to close ssh's input, so call closed it.
        assert [proc.stdin.closed for proc in started] == [True]

    @pytest.mark.parametrize(
        "signum", [signal.SIGTERM, signal.SIGHUP], ids=["SIGTERM", "SIGHUP"]
    )
    def test_a_signal_that_ends_irsync_ends_the_helpers_ssh(self, tmp_path, signum):
        # Behavior: irsync is sent SIGTERM, or SIGHUP as a closed terminal
        # sends it, while call waits on the helper's ssh; once irsync has
        # exited, that ssh is gone too (AD-16, design section 3), as it is
        # for rsync.
        # Bug caught: Python's default action for either signal ends irsync
        # without running call's finally, and ssh, in a session of its own,
        # never gets the signal: it stays for as long as the remote keeps
        # the connection (security review 6-1; SIGHUP ran so on 2026-11-28).
        # Expected values: the stand-in would wait 60 s by itself; it must
        # be gone within 5 s of irsync's exit.
        pidfile = tmp_path / "pid"
        src = str(Path(remote.__file__).parents[1])
        script = (
            DEFAULT_SIGNALS + "import sys\n"
            f"sys.path.insert(0, {src!r})\n"
            "from irsync import remote\n"
            f"remote.call({_waits(pidfile)!r}, remote.encode_request('hello', b'/b'),"
            " host='nas')\n"
        )
        irsync = subprocess.Popen([sys.executable, "-I", "-c", script])
        try:
            pid = _pid_when_up(pidfile)
            irsync.send_signal(signum)
            irsync.wait(timeout=20)
            deadline = time.monotonic() + 5
            while _alive(pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            assert not _alive(pid), "the helper's ssh outlived irsync"
        finally:
            irsync.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                irsync.wait(timeout=5)
            _end_group(pidfile)

    def test_a_second_signal_does_not_stop_the_ending_of_ssh(self, tmp_path):
        # Behavior: a second signal that arrives while call is ending ssh
        # changes nothing: call still waits for ssh and kills it when it
        # will not go.
        # Bug caught: a handler that raises on every delivery interrupts
        # the wait between SIGTERM and SIGKILL, irsync exits at once and
        # the ssh that ignored SIGTERM stays (reproduced 2026-11-28: SIGHUP
        # twice, 0.5 s apart). A closed terminal sends SIGHUP twice.
        # Expected values: the stand-in ignores SIGTERM, so only the
        # SIGKILL that follows the wait (1 s here) ends it; the second
        # signal lands 0.3 s into that wait. It is gone once irsync exited.
        pidfile = tmp_path / "pid"
        src = str(Path(remote.__file__).parents[1])
        stubborn = _waits(pidfile, ignores_sigterm=True)
        script = (
            DEFAULT_SIGNALS + "import sys\n"
            f"sys.path.insert(0, {src!r})\n"
            "from irsync import remote\n"
            "remote._KILL_WAIT = 1.0\n"
            f"remote.call({stubborn!r}, remote.encode_request('hello', b'/b'),"
            " host='nas')\n"
        )
        irsync = subprocess.Popen([sys.executable, "-I", "-c", script])
        try:
            pid = _pid_when_up(pidfile)
            time.sleep(0.2)  # the stand-in is ignoring SIGTERM by now
            irsync.send_signal(signal.SIGHUP)
            time.sleep(0.3)
            irsync.send_signal(signal.SIGTERM)
            irsync.wait(timeout=20)
            assert not _alive(pid), "the helper's ssh outlived irsync"
        finally:
            irsync.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                irsync.wait(timeout=5)
            _end_group(pidfile)

    def test_the_threads_leave_the_signals_to_the_main_thread(self, monkeypatch):
        # Behavior: the two threads call starts have SIGTERM, SIGHUP and
        # SIGINT blocked, so the kernel hands each to the main thread and
        # its read is interrupted; the main thread's own mask is unchanged.
        # Bug caught: a signal the kernel hands to one of those threads
        # does not interrupt the main thread's read, and irsync waits on
        # the remote as if nothing had been sent (10 of 200 runs with
        # SIGHUP and SIGTERM 100 µs apart, 2026-11-28). Blocking them in
        # the main thread instead would make irsync deaf to them for good.
        # Expected values: each thread's signal mask, read inside it.
        wanted = {signal.SIGTERM, signal.SIGHUP, signal.SIGINT}
        masks: dict[str, set[int | signal.Signals]] = {}
        feed, keep_tail = remote._feed, remote._keep_tail

        def recording(name, func):
            def target(*args):
                masks[name] = signal.pthread_sigmask(signal.SIG_BLOCK, [])
                return func(*args)

            return target

        monkeypatch.setattr(remote, "_feed", recording("feeder", feed))
        monkeypatch.setattr(remote, "_keep_tail", recording("drainer", keep_tail))
        before = signal.pthread_sigmask(signal.SIG_BLOCK, [])

        reply = remote.call(_says("irsync-helper 1 3.11", "ok"), _HELLO, host="nas")

        assert reply == Reply((), b"ok", 0)
        assert {name: mask & wanted for name, mask in masks.items()} == {
            "feeder": wanted,
            "drainer": wanted,
        }
        assert signal.pthread_sigmask(signal.SIG_BLOCK, []) == before
        assert not before & wanted

    @pytest.mark.parametrize(
        "signum", [signal.SIGTERM, signal.SIGHUP], ids=["SIGTERM", "SIGHUP"]
    )
    def test_a_signal_during_call_interrupts_and_the_handler_is_put_back(
        self, tmp_path, signum
    ):
        # Behavior: while call runs, SIGTERM or SIGHUP raises
        # KeyboardInterrupt out of it (so its finally ends ssh); afterwards
        # the handler that was there before is in place again.
        # Bug caught: no handler of call's own (the signal goes to the old
        # handler, _Terminated); or call's handler left installed, so a
        # later signal, outside any clean-up, is turned into an interrupt
        # irsync does not expect.
        # Expected values: KeyboardInterrupt, then the test's own handler.
        pidfile = tmp_path / "pid"

        def signal_when_up() -> None:
            with contextlib.suppress(AssertionError):
                _pid_when_up(pidfile)
                os.kill(os.getpid(), signum)

        killer = threading.Thread(target=signal_when_up, daemon=True)
        before = signal.signal(signum, _test_handler)
        try:
            killer.start()
            with pytest.raises(KeyboardInterrupt):
                remote.call(_waits(pidfile), _HELLO, host="nas")
            assert signal.getsignal(signum) is _test_handler
        finally:
            signal.signal(signum, before)
            killer.join(timeout=15)
            _end_group(pidfile)

    def test_a_sighup_that_is_ignored_stays_ignored(self, tmp_path):
        # Behavior: with SIGHUP ignored before call, as under nohup, a
        # SIGHUP during call interrupts nothing: call returns the reply and
        # the signal is still ignored afterwards.
        # Bug caught: installing call's handler whatever was there turns a
        # hangup into an interrupt, so "nohup irsync ..." would stop when
        # the terminal closes, the one thing nohup is for.
        # Expected values: the stand-in answers only once the signal has
        # been sent (it waits for the "sent" file), so the reply can only
        # be returned if the signal did not interrupt: Reply((), b"ok", 0).
        pidfile, sent = tmp_path / "pid", tmp_path / "sent"
        answers_once_signalled = _fake(
            "import os, time\n"
            f"open({str(pidfile)!r} + '.tmp', 'w').write(str(os.getpid()))\n"
            f"os.replace({str(pidfile)!r} + '.tmp', {str(pidfile)!r})\n"
            f"while not os.path.exists({str(sent)!r}):\n"
            "    time.sleep(0.02)\n"
            "print('irsync-helper 1 3.11')\n"
            "print('ok')\n"
        )

        def hang_up_when_up() -> None:
            with contextlib.suppress(AssertionError):
                _pid_when_up(pidfile)
                os.kill(os.getpid(), signal.SIGHUP)
            sent.write_text("")

        killer = threading.Thread(target=hang_up_when_up, daemon=True)
        before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            killer.start()
            try:
                reply = remote.call(answers_once_signalled, _HELLO, host="nas")
            except KeyboardInterrupt:
                # Caught here so that it fails this test, not the whole run.
                pytest.fail("a hangup interrupted call although SIGHUP was ignored")
            assert reply == Reply((), b"ok", 0)
            assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
        finally:
            signal.signal(signal.SIGHUP, before)
            killer.join(timeout=15)
            _end_group(pidfile)

    @pytest.mark.parametrize(
        ("make", "outcome"),
        [
            (lambda _: _says("irsync-helper 1 3.11", "ok"), None),
            (lambda tmp: [str(tmp / "no-ssh"), "nas"], Unreachable),
            (lambda _: _says(status=127), HelperUnavailable),
            (lambda _: _says("Welcome"), NotUnderstood),
        ],
        ids=["reply", "unreachable", "helper unavailable", "not understood"],
    )
    def test_the_previous_sigterm_handler_is_back_however_call_ends(
        self,
        tmp_path: Path,
        make: Callable[[Path], list[str]],
        outcome: type[Exception] | None,
    ) -> None:
        # Behavior: on a reply and on each of call's three exceptions, the
        # SIGTERM handler that was there before call is there after it.
        # Bug caught: restoring only on the way out of the main try, so the
        # ssh that cannot be started (raised before it) leaves call's
        # handler installed; or restoring on success only.
        # Expected values: the test's own handler, by identity.
        before = signal.signal(signal.SIGTERM, _test_handler)
        try:
            if outcome is None:
                assert remote.call(make(tmp_path), _HELLO, host="nas").final == b"ok"
            else:
                with pytest.raises(outcome):
                    remote.call(make(tmp_path), _HELLO, host="nas")
            assert signal.getsignal(signal.SIGTERM) is _test_handler
        finally:
            signal.signal(signal.SIGTERM, before)

    def test_call_works_off_the_main_thread(self):
        # Behavior: call made from a thread other than the main one still
        # returns the reply, with the SIGTERM handler left alone.
        # Bug caught: signal.signal raises ValueError off the main thread;
        # installing the handler unconditionally would make every call from
        # a worker thread fail before ssh is started.
        # Expected values: the reply the stand-in sends, Reply((), b"ok", 0).
        got: list[object] = []

        def worker() -> None:
            try:
                got.append(
                    remote.call(_says("irsync-helper 1 3.11", "ok"), _HELLO, host="nas")
                )
            except Exception as e:  # noqa: BLE001 — reported by the assertion
                got.append(e)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        thread.join(timeout=30)

        assert got == [Reply((), b"ok", 0)]
