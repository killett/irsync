import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from irsync.paths import (
    check_remote,
    ensure_local_dir,
    is_rsync_remote,
    rsync_userhost,
    split_remote,
    with_trailing_slash,
)


class TestIsRsyncRemote:
    @pytest.mark.parametrize(
        "spec",
        [
            "host:/path",
            "host:relative/path",
            "user@host:/path",
            "user@host:path",
            "user.name@host-1.example.com:/srv/data",
        ],
    )
    def test_remote(self, spec):
        assert is_rsync_remote(spec) is True

    @pytest.mark.parametrize(
        "spec",
        [
            "/absolute/path",
            "relative/path",
            "./relative",
            "",
            "no-colon-here",
            "/path:with:colons",  # leading slash means it's a local path even with colons
        ],
    )
    def test_local(self, spec):
        assert is_rsync_remote(spec) is False

    def test_accepts_path_object(self):
        assert is_rsync_remote(Path("/local/path")) is False


class TestSplitRemote:
    @pytest.mark.parametrize(
        ("spec", "expected"),
        [
            ("host:/path", ("host", "/path")),
            ("user@host:relative/path", ("user@host", "relative/path")),
            ("host:/path:with:colons", ("host", "/path:with:colons")),
            ("host:~/x", ("host", "~/x")),
            ("host::module/x", ("host", ":module/x")),
        ],
    )
    def test_splits_at_the_first_colon(self, spec, expected):
        # Bug caught: splitting at the last colon would take part of a path
        # that contains one for the host.
        assert split_remote(spec) == expected


# Spellings run through the real rsync by TestCheckRemote. The names are
# harmless even if a real ssh were run: ".invalid" never resolves, and
# "-oX=y" names no ssh option.
_SPELLINGS_FOR_RSYNC = [
    # rsync reads a user or machine that begins with "-": it hands ssh the
    # name, or, where it has the check, turns such a machine away itself.
    "-oX=y:/x",
    "u@-oX=y:/x",
    "-luser@h.invalid:/x",
    "-:/x",
    "@-oX=y:/x",
    "a@b@-oX=y:/x",
    "-oX=y::mod",
    "[-oX=y]:/x",
    "u@[-oX=y]:/x",
    "[x:y@-z]:/p",
    "a@[b@-oX=y]:/x",
    "[-oX=y]::mod",
    "rsync://-oX=y/mod",
    "RSYNC://u@-oX=y/mod",
    "rSync://-oX=y:873/mod",
    "rsync://[-oX=y]/mod",
    "rsync://u@[-oX=y]:873/mod",
    "rsync://-u@h.invalid/mod",
    "rsync://a@b@-oX=y/mod",
    "rsync://@-oX=y/mod",
    # rsync hands ssh a clean user and machine.
    "h.invalid:/x",
    "u@h.invalid:/x",
    "my-h.invalid:/x",
    "a-b@h.invalid:/x",
    "u-1@h-2.invalid:/-x",
    "h.invalid:-x",
    "a@b@h.invalid:/x",
    "h.invalid::mod",
    "[::1]:/x",
    "u@[fe80::1]:/x",
    "[fe80::1%eth0]:/x",
    "u@[::1]::mod",
    "rsync://h.invalid/mod",
    "RSYNC://h.invalid/mod",
    "rsync://u@h.invalid:873/mod",
    "rsync://[::1]:873/mod",
    "rsync://-oX=y:abc/mod",  # not a port: rsync reads host "rsync"
    "[a@b.invalid]:/x",  # the brackets hold the user as well: -l a b.invalid
    "u@[a@b.invalid]:/x",  # -l u@a b.invalid
    "a]b.invalid:/x",
    "h.invalid:/x/[a]/y",
    # rsync reads a local path and starts no ssh.
    "x[-a]:/x",
    "[a]@-b:/x",
    "-[::1]:/x",
    "a[b:/x",
    "[a]@h.invalid:/x",
    "[ab:/x",
    "u@[h.invalid:/x",
    "[h.invalid]x:/x",
]

# rsync starts no ssh for these, but irsync's own ssh is handed what precedes
# the first colon: "[a]@-b", whose host is "-b", and "-[".
_REFUSED_FOR_IRSYNCS_OWN_SSH = {"[a]@-b:/x", "-[::1]:/x"}

_LOGGING_SSH = """#!/bin/sh
trap '' HUP INT TERM USR1 PIPE
printf '%s\\0' "$@" > {log}
exit 255
"""

# What rsync says when it turns a machine away itself and starts no ssh. It
# does since 3.5.0, and so do 3.2.7 and 3.4.1 as Ubuntu patched them in May
# 2026 (CI's Ubuntu images); conda-forge's 3.4.1 and Debian 12's 3.2.7 still
# hand the name to ssh.
_RSYNC_REFUSES_THE_HOST = b"hostnames may not start with '-'"
_HOST_REFUSED_BY_RSYNC = "refused by rsync itself"


def _rsync_3_or_later() -> str | None:
    """Return the rsync on PATH if its ``--version`` says 3 or later, else None."""
    rsync = shutil.which("rsync")
    if rsync is None:
        return None
    version = subprocess.run(
        [rsync, "--version"], capture_output=True, text=True, check=False
    ).stdout
    found = re.match(r"rsync\s+version\s+v?(\d+)\.", version)
    return rsync if found is not None and int(found[1]) >= 3 else None


def _what_rsync_hands_ssh(
    rsync: str, spec: str, role: str, tmp_path: Path
) -> tuple[str, str] | str | None:
    """Run rsync with ``spec`` as source or destination; return ssh's user and machine.

    The ``ssh`` first on PATH logs its arguments to ``tmp_path/ssh-argv`` and
    exits. ``--`` keeps rsync from taking a spelling that begins with ``-``
    for an option of its own, so each spelling is read as an endpoint.

    Returns:
        ``(user, machine)``, the user ``""`` when rsync passes no ``-l``;
        ``_HOST_REFUSED_BY_RSYNC`` when rsync started no ssh because it
        turned the machine away itself for beginning with ``-``; or None
        when rsync started no ssh for any other reason.
    """
    log = tmp_path / "ssh-argv"
    log.unlink(missing_ok=True)
    if role == "destination":
        operands = [f"{tmp_path / 'src'}/", spec]
    else:
        operands = [spec, f"{tmp_path / 'out'}/"]
    done = subprocess.run(
        [rsync, "-a", "-e", "ssh", "--", *operands],
        cwd=tmp_path / "cwd",
        capture_output=True,
        timeout=60,
        check=False,
    )
    if not log.exists():
        if _RSYNC_REFUSES_THE_HOST in done.stderr:
            return _HOST_REFUSED_BY_RSYNC
        return None
    argv = log.read_text().split("\0")[:-1]
    # ssh is handed ["-l", user,] machine, then rsync's remote command.
    command = next(
        (i for i in range(len(argv)) if argv[i : i + 2] == ["rsync", "--server"]),
        None,
    )
    assert command is not None, f"no remote command in ssh's arguments {argv!r}"
    head = argv[:command]
    if len(head) == 3 and head[0] == "-l":
        return head[1], head[2]
    assert len(head) == 1, f"unexpected ssh arguments {argv!r}"
    return "", head[0]


class TestCheckRemote:
    @pytest.mark.parametrize(
        "spec",
        [
            "-oProxyCommand=reboot:/x",
            "user@-oProxyCommand=reboot:/x",
            "-luser@host:/x",
            "-:/x",
        ],
    )
    def test_a_user_or_host_that_begins_with_a_dash_is_refused(self, spec):
        # Behavior: ssh reads an argument beginning with "-" as an option
        # wherever it stands, so such a user or host is refused.
        # Bug caught: rsync 3.4.1 handed "-oProxyCommand=reboot" to ssh as
        # an option (seen 2026-11-27), which runs a command on this machine.
        assert is_rsync_remote(spec)
        with pytest.raises(ValueError, match="must not begin with '-'"):
            check_remote(spec)

    @pytest.mark.parametrize(
        "spec", ["host:/x", "user@host:/x", "my-host:/x", "u-1@h-2.example:/-x"]
    )
    def test_a_dash_anywhere_else_is_fine(self, spec):
        # Bug caught: refusing every dash would refuse most real host names.
        check_remote(spec)

    @pytest.mark.parametrize(
        "spec",
        [
            "[-oProxyCommand=reboot]:/x",  # ssh got: -oProxyCommand=reboot
            "user@[-oProxyCommand=reboot]:/x",  # -l user -oProxyCommand=reboot
            "rsync://-oProxyCommand=reboot/mod",  # -oProxyCommand=reboot
            "RSYNC://u@-oX=y/mod",  # -l u -oX=y
            "[x:y@-z]:/p",  # -l x:y -z
            "rsync://-oProxyCommand=reboot:873/mod",  # -oProxyCommand=reboot
            "rsync://[-oProxyCommand=reboot]/mod",  # -oProxyCommand=reboot
            "rsync://-u@host/mod",  # -l -u host
            "a@[b@-oProxyCommand=reboot]:/x",  # -l a@b -oProxyCommand=reboot
        ],
    )
    def test_a_dash_name_that_rsync_finds_past_the_first_colon_is_refused(self, spec):
        # Behavior: rsync strips the brackets of a bracketed host and reads
        # "rsync://" (any letter case) as a URL whose host follows it; with
        # -e it runs ssh for both. A user or machine it finds that way and
        # that begins with "-" is refused.
        # Bug caught: reading only what precedes the first colon ("[-o...]",
        # "user@[-o...]", "rsync", "RSYNC", "[x") lets every one through,
        # and ssh reads the name as an option.
        # Expected values: what rsync 3.4.1 handed a stand-in ssh for each
        # spelling (2026-11-28), in the comment beside it.
        assert is_rsync_remote(spec)
        with pytest.raises(ValueError, match="must not begin with '-'"):
            check_remote(spec)

    @pytest.mark.parametrize(
        "spec",
        [
            "a@b@-oProxyCommand=reboot:/x",  # ssh got: -l a@b -oProxyCommand=...
            "rsync://a@b@-oProxyCommand=reboot/mod",  # the same, as a URL
        ],
    )
    def test_the_user_ends_at_the_last_at_sign(self, spec):
        # Behavior: rsync takes the user up to the LAST "@", so the machine
        # is what follows it.
        # Bug caught: splitting at the first "@" makes the machine
        # "b@-oProxyCommand=reboot", which does not begin with "-".
        # Expected values: rsync 3.4.1 handed a stand-in ssh "-l a@b
        # -oProxyCommand=reboot" for both (2026-11-28).
        with pytest.raises(ValueError, match="must not begin with '-'"):
            check_remote(spec)

    @pytest.mark.parametrize(
        ("spec", "userhost"), [("[a]@-b:/x", "[a]@-b"), ("-[::1]:/x", "-[")]
    )
    def test_a_dash_host_irsyncs_own_ssh_would_get_is_refused(self, spec, userhost):
        # Behavior: irsync's own ssh (the helper) is handed what precedes the
        # first colon, so a user or host beginning with "-" there is refused
        # even where rsync would read the endpoint another way.
        # Bug caught: checking only rsync's reading would pass both: rsync
        # reads each as a local path and starts no ssh (seen 2026-11-28),
        # while the helper would hand ssh "[a]@-b" (host "-b") and "-[".
        # Expected values: the text before the first colon, by hand.
        assert is_rsync_remote(spec)
        assert split_remote(spec)[0] == userhost
        with pytest.raises(ValueError, match="must not begin with '-'"):
            check_remote(spec)

    @pytest.mark.parametrize(
        "spec",
        [
            "[::1]:/x",  # ssh got: ::1
            "user@[fe80::1]:/x",  # -l user fe80::1
            "[fe80::1%eth0]:/x",  # fe80::1%eth0
            "u@[::1]::mod",  # -l u ::1
            "rsync://host/mod",  # host
            "RSYNC://host/mod",  # host
            "rsync://user@host:873/mod",  # -l user host
            "rsync://[::1]:873/mod",  # ::1
            "host::mod",  # host
            "user@my-host:/x",  # -l user my-host
            "a-b@host:/x",  # -l a-b host
            "host:-x",  # host, and the path ./-x
        ],
    )
    def test_bracketed_url_and_daemon_spellings_of_a_real_host_are_accepted(self, spec):
        # Behavior: an endpoint whose user and machine begin with no "-", as
        # rsync reads them, passes.
        # Bug caught: an over-broad fix (refusing a "-" after "[", "//" or a
        # colon, in the path, or anywhere in a user; or refusing a bracketed
        # host or a port) would turn away an endpoint that works.
        # Expected values: what rsync 3.4.1 handed a stand-in ssh, beside
        # each spelling (2026-11-28).
        assert check_remote(spec) is None

    @pytest.mark.parametrize(
        "spec",
        [
            "a[b:/x",
            "[a]@host:/x",
            "x[-a]:/x",
            "[ab:/x",  # a bracket that is never closed
            "u@[host:/x",
            "[host]x:/x",  # text between the bracket and the colon
        ],
    )
    def test_an_endpoint_rsync_reads_as_a_local_path_is_refused(self, spec):
        # Behavior: an endpoint that irsync takes for remote and rsync reads
        # as a local path is refused, and the refusal says how to write a
        # local folder of that name.
        # Bug caught: irsync treats such a destination as remote (no
        # first-backup check, the helper asking a machine named "a[b")
        # while rsync copies into a folder below the current directory.
        # Expected values: rsync 3.4.1 and 3.5.2 started no ssh for any of
        # these (2026-11-28); "./" in front keeps both from reading a host.
        assert is_rsync_remote(spec)
        with pytest.raises(ValueError, match="reads it as a local path") as excinfo:
            check_remote(spec)

        assert f"'./{spec}'" in str(excinfo.value)
        assert not is_rsync_remote(f"./{spec}")

    def test_the_local_path_refusal_shows_no_control_character(self):
        # Behavior: the refusal shows the endpoint, both times, with a
        # control character escaped.
        # Bug caught: the suggested "./NAME" put in the message as it is
        # would write an ESC typed in the endpoint to the terminal.
        # Expected values: Python's repr of each, by hand: ESC as \x1b.
        with pytest.raises(ValueError, match="reads it as a local path") as excinfo:
            check_remote("a[\x1b[31m:/x")

        assert "\x1b" not in str(excinfo.value)
        assert "'a[\\x1b[31m:/x'" in str(excinfo.value)
        assert "'./a[\\x1b[31m:/x'" in str(excinfo.value)

    def test_the_rule_agrees_with_the_real_rsync(self, tmp_path, monkeypatch):
        # Behavior: for every spelling in _SPELLINGS_FOR_RSYNC, check_remote
        # refuses exactly when the real rsync reads a user or machine
        # beginning with "-", as source or as destination, or when the
        # spelling is one irsync's own ssh would be handed so; otherwise it
        # refuses a spelling as a local path exactly when the real rsync
        # starts no ssh for it; and where rsync does start ssh, the user and
        # machine it hands over are the ones rsync_userhost reads. An rsync
        # shows what it read in one of two ways: it hands ssh the name, or
        # (3.5.0, and patched 3.2.7 and 3.4.1) it turns the machine away
        # itself and says so.
        # Bug caught: any disagreement between the rule and rsync's parsing,
        # now or after an rsync upgrade: one direction is the hole this rule
        # closes, the other turns away an endpoint that works. Reading only
        # ssh's arguments made every dash machine a disagreement on an rsync
        # that refuses them itself (CI's Ubuntu images, 2026-11-28).
        # Expected values: read off the arguments the real rsync gives a
        # stand-in ssh and off rsync's own refusal, never derived from the
        # rule.
        rsync = _rsync_3_or_later()
        if rsync is None:
            pytest.skip(
                "needs rsync 3 or later: the rule models how rsync 3 reads an "
                "endpoint, and openrsync (macOS) may read one another way"
            )
        bindir = tmp_path / "bin"
        bindir.mkdir()
        (bindir / "ssh").write_text(
            _LOGGING_SSH.format(log=shlex.quote(str(tmp_path / "ssh-argv")))
        )
        (bindir / "ssh").chmod(0o755)
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "f").write_text("f")
        (tmp_path / "cwd").mkdir()
        monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
        for name in [n for n in os.environ if n.startswith("RSYNC_")]:
            monkeypatch.delenv(name)
        # The stand-in is the ssh rsync runs, or nothing below means anything.
        assert _what_rsync_hands_ssh(
            rsync, "u@h.invalid:/x", "destination", tmp_path
        ) == ("u", "h.invalid")

        disagreements = []
        for spec in _SPELLINGS_FOR_RSYNC:
            assert is_rsync_remote(spec), spec
            handed = {
                role: _what_rsync_hands_ssh(rsync, spec, role, tmp_path)
                for role in ("source", "destination")
            }
            dash = spec in _REFUSED_FOR_IRSYNCS_OWN_SSH or any(
                names == _HOST_REFUSED_BY_RSYNC
                or (names is not None and any(n.startswith("-") for n in names))
                for names in handed.values()
            )
            if dash:
                expected = "dash"
            elif handed["destination"] is None:
                # No ssh was started: rsync read a local path. (It starts
                # none for a daemon endpoint without a module either, such
                # as "host::/x"; no spelling in the list is one.)
                expected = "local path"
            else:
                expected = "accepted"
            try:
                check_remote(spec)
            except ValueError as refusal:
                if "must not begin with '-'" in str(refusal):
                    refused = "dash"
                elif "reads it as a local path" in str(refusal):
                    refused = "local path"
                else:
                    refused = str(refusal)
            else:
                refused = "accepted"
            if refused != expected or handed["source"] != handed["destination"]:
                disagreements.append((spec, handed, f"refused={refused}"))
            names = handed["destination"]
            read = rsync_userhost(spec)
            if isinstance(names, tuple):
                # rsync splits the user from the machine at the last "@".
                user, _, machine = (read or "").rpartition("@")
                if read is None or (user, machine) != names:
                    disagreements.append((spec, handed, f"read={read!r}"))
            elif names is None and read is not None:
                disagreements.append((spec, handed, f"read={read!r}"))

        assert disagreements == []


class TestWithTrailingSlash:
    def test_local_already_trailing(self):
        assert with_trailing_slash("/foo/bar/", remote=False) == "/foo/bar/"

    def test_local_adds_slash(self):
        assert with_trailing_slash("/foo/bar", remote=False) == "/foo/bar/"

    def test_local_accepts_path(self):
        assert with_trailing_slash(Path("/foo/bar"), remote=False) == "/foo/bar/"

    def test_remote_adds_slash_to_path(self):
        assert with_trailing_slash("host:/foo/bar", remote=True) == "host:/foo/bar/"

    def test_remote_already_trailing(self):
        assert with_trailing_slash("user@host:/x/", remote=True) == "user@host:/x/"


class TestEnsureLocalDir:
    def test_resolves_existing_dir(self, tmp_path):
        result = ensure_local_dir(tmp_path)
        assert result == tmp_path.resolve()

    def test_missing_raises_filenotfound(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            ensure_local_dir(tmp_path / "does_not_exist")

    def test_file_raises_notadirectory(self, tmp_path):
        f = tmp_path / "afile"
        f.write_text("x")
        with pytest.raises(NotADirectoryError):
            ensure_local_dir(f)

    def test_expands_user(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        result = ensure_local_dir("~")
        assert result == tmp_path.resolve()
