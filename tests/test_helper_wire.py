"""The helper as a remote runs it: the loader, the preamble, one request, one reply.

Every test starts a real interpreter the way the remote command does and
feeds it bytes. The interpreter is ``HELPER_PYTHON`` (see ``conftest.py``),
so the same tests prove the helper on the oldest Python it supports.
"""

import ast
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from irsync import dest_helper, remote

from .conftest import HELPER_PYTHON

_T = 1_700_000_000_123_456_789

_NOT_ROOT = pytest.mark.skipif(
    os.geteuid() == 0, reason="root ignores directory permissions"
)


def _version(python: str) -> str:
    """Return ``major.minor`` of the interpreter at ``python``."""
    code = "import sys; print('%d.%d' % sys.version_info[:2])"
    return subprocess.run(
        [python, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()


_FIRST = f"irsync-helper 1 {_version(HELPER_PYTHON)}".encode()


def _send(data, **popen):
    """Run the loader with ``data`` on its standard input, as the remote command does."""
    return subprocess.run(
        [HELPER_PYTHON, "-I", "-c", remote.LOADER],
        input=data,
        capture_output=True,
        check=False,
        **popen,
    )


def _ask(request, **popen):
    """Send the program and one request; return the reply's lines after a clean exit."""
    done = _send(remote.program() + request, **popen)
    assert (done.returncode, done.stderr) == (0, b"")
    assert done.stdout.endswith(b"\n")
    return done.stdout[:-1].split(b"\n")


def _root(path: Path) -> bytes:
    return os.fsencode(path)


def _file(path: Path, content: bytes = b"data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(_T, _T))
    return path


class TestRequests:
    def test_hello_answers_with_the_versions_and_ok(self, tmp_path):
        # Behavior: the reply opens with the format and Python versions and
        # ends with "ok".
        # Bug caught: a helper that needs a request body to answer could not
        # be probed before the preview.
        assert _ask(remote.encode_request("hello", _root(tmp_path))) == [_FIRST, b"ok"]

    def test_look_answers_each_path_on_its_own_line(self, tmp_path):
        # Behavior: one line per path in the order asked: type, size and
        # mtime in nanoseconds, or "-".
        # Bug caught: a size and mtime swapped on the wire would make every
        # copy on a remote backup look stale.
        # Expected values: 5 bytes, the mtime set by hand.
        _file(tmp_path / "sub" / "f.bin", b"12345")
        request = remote.encode_request(
            "look", _root(tmp_path), [b"sub/f.bin", b"nope", b"sub"], [3]
        )

        reply = _ask(request)

        assert reply[:3] == [_FIRST, b"f 5 %d" % _T, b"-"]
        assert reply[3].startswith(b"d ") and reply[4:] == [b"ok"]

    def test_replay_checks_then_renames_and_answers_each_step(self, tmp_path):
        # Behavior: the strings after the root are the check paths, then
        # the steps two by two; one outcome line per step.
        # Bug caught: reading the check paths as steps would rename "a" to
        # "sub/b" twice over, or pair an old path with the wrong new one.
        _file(tmp_path / "a", b"12345")
        request = remote.encode_request(
            "replay",
            _root(tmp_path),
            [b"a", b"sub/b", b"a", b"sub/b", b"gone", b"x"],
            [2, 2],
        )

        assert _ask(request) == [_FIRST, b"moved", b"missing", b"ok"]
        assert (tmp_path / "sub" / "b").read_bytes() == b"12345"
        assert not (tmp_path / "a").exists()

    def test_names_travel_as_bytes(self, tmp_path):
        # Behavior: a name with a newline, a quote, a space and bytes that
        # are not UTF-8 arrives as it was sent.
        # Bug caught: a name passed through a shell or a text decoder would
        # be split, unquoted or rejected.
        old, new = b"it's a\nname", b"caf\xe9 $(reboot)"
        try:
            with open(os.path.join(_root(tmp_path), old), "wb") as f:
                f.write(b"12345")
            (tmp_path / "probe").touch()
            os.rename(_root(tmp_path / "probe"), os.path.join(_root(tmp_path), new))
            os.unlink(os.path.join(_root(tmp_path), new))
        except OSError as e:
            pytest.skip(f"this filesystem refuses the name: {e}")
        request = remote.encode_request(
            "replay", _root(tmp_path), [old, new, old, new], [2, 1]
        )

        assert _ask(request) == [_FIRST, b"moved", b"ok"]
        assert os.listdir(_root(tmp_path)) == [new]

    @_NOT_ROOT
    def test_a_path_that_cannot_be_examined_ends_the_reply_with_its_errno(
        self, tmp_path
    ):
        # Behavior: the answers up to the failure, then "failed" and the
        # error number; no path and no text.
        # Bug caught: a reply that named the path could carry terminal
        # escapes from a hostile file name back to the local terminal.
        # Expected values: errno 13, EACCES.
        _file(tmp_path / "ok.txt")
        _file(tmp_path / "locked" / "f.bin")
        (tmp_path / "locked").chmod(0)
        request = remote.encode_request(
            "look", _root(tmp_path), [b"ok.txt", b"locked/f.bin"], [2]
        )
        try:
            reply = _ask(request)
        finally:
            (tmp_path / "locked").chmod(0o755)

        assert reply == [_FIRST, b"f 4 %d" % _T, b"failed 13"]

    @_NOT_ROOT
    def test_a_root_that_cannot_be_opened_is_reported_before_any_item(self, tmp_path):
        # Bug caught: answering "-" for every path under a root that could
        # not be opened would list a whole backup as absent.
        # Expected values: errno 13, EACCES.
        (tmp_path / "locked" / "root").mkdir(parents=True)
        (tmp_path / "locked").chmod(0)
        request = remote.encode_request(
            "look", _root(tmp_path / "locked" / "root"), [b"a"], [1]
        )
        try:
            reply = _ask(request)
        finally:
            (tmp_path / "locked").chmod(0o755)

        assert reply == [_FIRST, b"root 13"]


class TestTheRootAsTyped:
    def test_a_relative_root_counts_from_where_the_command_starts(self, tmp_path):
        # Behavior: host:backups/x is resolved against the directory the
        # remote command starts in, as rsync resolves it.
        # Bug caught: resolving it anywhere else would rename in one tree
        # while rsync syncs another.
        _file(tmp_path / "login" / "backups" / "x" / "f.bin", b"12345")
        request = remote.encode_request("look", b"backups/x", [b"f.bin"], [1])

        reply = _ask(request, cwd=tmp_path / "login")

        assert reply == [_FIRST, b"f 5 %d" % _T, b"ok"]

    @pytest.mark.parametrize(
        ("root", "path"), [(b"~/backups", b"f.bin"), (b"~", b"backups/f.bin")]
    )
    def test_a_tilde_is_the_home_directory(self, tmp_path, root, path):
        # Behavior: host:~/x and host:~ are resolved against the home
        # directory, as the remote shell does for rsync.
        # Bug caught: taking "~" literally would look in a folder named "~".
        _file(tmp_path / "home" / "backups" / "f.bin", b"12345")
        request = remote.encode_request("look", root, [path], [1])

        reply = _ask(request, cwd=tmp_path, env={"HOME": str(tmp_path / "home")})

        assert reply == [_FIRST, b"f 5 %d" % _T, b"ok"]


def _two_renames(tmp_path: Path) -> bytes:
    """Create a and b under tmp_path; return a request that renames both."""
    _file(tmp_path / "a")
    _file(tmp_path / "b")
    return remote.encode_request(
        "replay",
        _root(tmp_path),
        [b"a", b"a2", b"b", b"b2", b"a", b"a2", b"b", b"b2"],
        [4, 2],
    )


class TestARequestThatIsNotWhole:
    def test_cut_short_anywhere_it_changes_nothing(self, tmp_path):
        # Behavior: a request that ends early, at any byte, is refused whole
        # and nothing is renamed.
        # Bug caught: acting on the steps read so far when the connection
        # drops would leave a replay half done with no one to tell.
        # Expected values: every proper prefix, one run each.
        request = _two_renames(tmp_path)

        for cut in range(len(request)):
            done = _send(remote.program() + request[:cut])
            assert done.stdout == _FIRST + b"\nbad-request\n", cut
            assert sorted(p.name for p in tmp_path.iterdir()) == ["a", "b"], cut

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            (b"irsync-request 1 replay 4 2\n", b"irsync-request 1 replay 4 1\n"),
            (b"irsync-request 1 replay 4 2\n", b"irsync-request 1 replay 2 4\n"),
            (b"irsync-request 1 replay 4 2\n", b"irsync-request 1 replay 4\n"),
            (b"irsync-request 1 replay 4 2\n", b"irsync-request 1 replay -4 6\n"),
            (b"irsync-request 1 replay 4 2\n", b"irsync-request 1 replay 4 x\n"),
            (b"irsync-request 1 replay 4 2\n", b"irsync-request 2 replay 4 2\n"),
            (b"irsync-request 1 replay 4 2\n", b"irsync-request 1 remove 4 2\n"),
            (b"\0end\n", b"\0\n"),
            (b"\0end\n", b"\0end\nend\n"),
        ],
        ids=[
            "fewer steps than strings",
            "counts that do not add up",
            "a count missing",
            "a negative count",
            "a count that is not a number",
            "another format",
            "an unknown operation",
            "no end marker",
            "bytes after the end marker",
        ],
    )
    def test_a_malformed_request_changes_nothing(self, tmp_path, old, new):
        # Behavior: a header that does not match the strings, an unknown
        # format or operation, and a missing or misplaced end marker are
        # all refused whole.
        # Bug caught: trusting the header's counts over what arrived, or
        # the reverse, lets a damaged request rename the wrong pairs.
        # Expected values: "replay -4 6" adds up to the eight strings
        # (-4 + 2 * 6), so only the check that a count is digits refuses it.
        request = _two_renames(tmp_path)
        assert request.count(old) == 1

        done = _send(remote.program() + request.replace(old, new))

        assert done.stdout == _FIRST + b"\nbad-request\n"
        assert sorted(p.name for p in tmp_path.iterdir()) == ["a", "b"]

    def test_an_unknown_operation_is_refused_even_when_it_is_whole(self, tmp_path):
        # Bug caught: answering "ok" to an operation the helper does not
        # know would tell the caller that something was done.
        request = remote.encode_request("remove", _root(tmp_path))

        assert _ask(request) == [_FIRST, b"bad-request"]

    @pytest.mark.parametrize(
        ("strings", "counts"),
        [
            ([b"a", b"a2", b"a2", b"../x"], [0, 2]),
            ([b"../x", b"a", b"a2"], [1, 1]),
        ],
        ids=["as a new path", "as a path to check"],
    )
    def test_a_bad_path_refuses_the_whole_request(self, tmp_path, strings, counts):
        # Behavior: one path with "..", as a step's path or a path to
        # check, refuses all of the request; the good step is not carried
        # out.
        # Bug caught: a tampered snapshot naming "../x" would rename a
        # backup file out of the backup; a server that dropped the check
        # paths would never examine them for a filesystem boundary either.
        _file(tmp_path / "backup" / "a")
        request = remote.encode_request(
            "replay", _root(tmp_path / "backup"), strings, counts
        )

        assert _ask(request) == [_FIRST, b"bad-request"]
        assert [p.name for p in (tmp_path / "backup").iterdir()] == ["a"]
        assert not (tmp_path / "x").exists()


def _as_a_login_shell(shell, tmp_path, request, **env):
    """Run the remote command as sshd does: ``<login shell> -c <command>``.

    ``python3`` is found on PATH, as on a remote; here it is ``HELPER_PYTHON``.
    """
    bindir = tmp_path / "remote-bin"
    bindir.mkdir()
    (bindir / "python3").write_text(f'#!/bin/sh\nexec "{HELPER_PYTHON}" "$@"\n')
    (bindir / "python3").chmod(0o755)
    return subprocess.run(
        [shutil.which(shell), "-c", remote.REMOTE_COMMAND],
        input=remote.program() + request,
        capture_output=True,
        check=False,
        cwd=tmp_path,
        env={"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path), **env},
    )


class TestTheRemoteCommand:
    @pytest.mark.parametrize("shell", ["sh", "bash", "dash", "zsh", "fish", "tcsh"])
    def test_a_login_shell_runs_it_unchanged(self, tmp_path, shell):
        # Behavior: the command is the one string a remote shell parses,
        # and each of these shells hands Python the same program.
        # Bug caught: a character that one shell expands (a "!" for csh, a
        # "$" inside double quotes) would break the loader on remotes whose
        # login shell is not sh.
        # Expected values: zsh, fish and tcsh gave the same on 2026-11-28;
        # they are skipped where they are not installed.
        if shutil.which(shell) is None:
            pytest.skip(f"{shell} is not installed")

        done = _as_a_login_shell(
            shell, tmp_path, remote.encode_request("hello", _root(tmp_path))
        )

        assert (done.returncode, done.stdout) == (0, _FIRST + b"\nok\n")

    def test_it_is_this_constant(self):
        # Bug caught: anything interpolated into the command, or a quote
        # inside it, would let data reach the remote shell. The text is
        # pinned here so that changing it is a decision, not a side effect.
        assert remote.REMOTE_COMMAND == (
            "python3 -I -c 'import sys;"
            "exec(sys.stdin.buffer.read(int(sys.stdin.buffer.readline())))'"
        )

    def test_a_module_planted_where_the_command_starts_is_not_imported(self, tmp_path):
        # Behavior: isolated mode keeps the starting directory and
        # PYTHONPATH off the import path, so the helper gets the standard
        # library's ctypes, not a file an intruder left in the login
        # directory.
        # Bug caught: without -I, "import ctypes" ran the planted file.
        # Expected values: the control run (no -I) proves the plant works.
        marker = tmp_path / "planted-code-ran"
        (tmp_path / "ctypes.py").write_text(
            f"open({str(marker)!r}, 'w').close()\nraise ImportError('planted')\n"
        )
        env = {"PYTHONPATH": str(tmp_path), "HOME": str(tmp_path)}
        subprocess.run(
            [HELPER_PYTHON, "-c", "import ctypes"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            check=False,
        )
        assert marker.exists(), "the control run did not import the planted module"
        marker.unlink()
        _file(tmp_path / "a")
        request = remote.encode_request(
            "replay", _root(tmp_path), [b"a", b"b", b"a", b"b"], [2, 1]
        )

        done = _as_a_login_shell("sh", tmp_path, request, **env)

        assert (done.returncode, done.stdout) == (0, _FIRST + b"\nmoved\nok\n")
        assert not marker.exists()


class TestThePreamble:
    def test_a_python_too_old_gets_the_first_line_and_nothing_else(self, tmp_path):
        # Behavior: on a Python older than the helper needs, the preamble
        # says which Python it is and exits with status 3; the helper is
        # never run.
        # Bug caught: running the helper there fails with a traceback from
        # whatever construct that Python lacks, which tells the user
        # nothing; a preamble that itself needed a new Python could not
        # say even that.
        # Expected values: a floor no interpreter meets stands in for an
        # old interpreter; real 3.6, 3.7 and 3.8 gave the same on 2026-11-28.
        marker = tmp_path / "helper-ran"
        fake_helper = f"open({str(marker)!r}, 'w').close()\n".encode()
        early = remote.preamble((99, 0))
        data = b"%d\n%s%d\n%s" % (len(early), early, len(fake_helper), fake_helper)

        done = _send(data)

        assert (done.returncode, done.stdout) == (3, _FIRST + b"\n")
        assert not marker.exists()

    def test_it_uses_nothing_newer_than_python_3_4(self):
        # Bug caught: an f-string or a walrus in the preamble is a
        # SyntaxError on the very interpreters it exists to report.
        # 3.4 is the floor because the remote command's -I is 3.4's; ast
        # lets f-strings through at that feature version, so they are
        # looked for by hand.
        ast.parse(remote.preamble().decode(), feature_version=(3, 4))
        assert b'f"' not in remote.preamble() and b"f'" not in remote.preamble()

    def test_the_default_floor_is_the_helpers(self):
        # Behavior: the preamble irsync sends by default refuses a Python
        # older than the helper's own floor.
        # Bug caught: the test above passes a made-up floor, so a default
        # that named another version than MIN_PYTHON, or none, would go
        # unnoticed and let the helper start on a Python that cannot run it.
        # Expected values: the floor is 3.9, in the preamble's one comparison.
        assert b"if sys.version_info<(3, 9):sys.exit(3)" in remote.preamble()
        assert dest_helper.MIN_PYTHON == (3, 9)


def _helper_tree() -> ast.Module:
    return ast.parse(remote.helper_source().decode(), feature_version=(3, 9))


class TestTheHelperStandsAlone:
    def test_what_is_sent_is_the_packaged_file(self):
        # Bug caught: sending a stale or different copy than the one the
        # local destination runs would give the two different rules.
        assert remote.helper_source() == Path(dest_helper.__file__).read_bytes()

    def test_it_parses_as_python_3_9(self):
        # Behavior: the helper's syntax is no newer than its floor.
        # Bug caught: a match statement or a PEP 695 alias passes every
        # test on 3.12 and is a SyntaxError on the remote. (Library calls
        # newer than 3.9 are caught only by running these tests under a
        # 3.9, as CI does.)
        _helper_tree()

    def test_it_imports_only_the_standard_library_it_names(self):
        # Behavior: nothing from irsync, nothing third-party.
        # Bug caught: "from irsync.x import y" works in the local process
        # and is a ModuleNotFoundError on the remote.
        imported = set()
        for node in ast.walk(_helper_tree()):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module)

        assert imported == {
            "__future__",
            "collections.abc",
            "ctypes",
            "errno",
            "os",
            "stat",
            "sys",
            "typing",
        }

    def test_it_can_only_look_make_a_directory_and_rename(self):
        # Behavior: the operating-system calls in the helper are exactly
        # these. It has no call that deletes, opens a file, or writes one.
        # Bug caught: a later edit that adds os.unlink, os.replace or
        # open() widens what a tampered request or a bug can do on a
        # backup; this list has to be changed on purpose. "from os import
        # unlink" would hide such a call from the attribute check, so no
        # name may be imported from os.
        os_names, builtins_called, from_os = set(), set(), []
        for node in ast.walk(_helper_tree()):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id == "os":
                    os_names.add(node.attr)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                builtins_called.add(node.func.id)
            if isinstance(node, ast.ImportFrom) and node.module == "os":
                from_os.extend(alias.name for alias in node.names)

        assert {name for name in os_names if not name.startswith("O_")} == {
            "close",
            "dup",
            "fstat",
            "mkdir",
            "open",
            "path",
            "rename",
            "stat",
            "stat_result",
            "strerror",
        }
        assert {name for name in os_names if name.startswith("O_")} == {
            "O_CLOEXEC",
            "O_DIRECTORY",
            "O_NOFOLLOW",
            "O_RDONLY",
        }
        assert not {"open", "exec", "eval", "compile", "__import__"} & builtins_called
        assert from_os == []
