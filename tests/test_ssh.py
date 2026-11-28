"""How irsync starts ssh: one argument list for rsync and for the helper."""

import shlex
from pathlib import Path

import pytest

from irsync.rsync_runner import build_rsync_command
from irsync.ssh import rsync_rsh, ssh_program


class TestSshProgram:
    @pytest.mark.parametrize(
        ("port", "key", "expected"),
        [
            (None, None, ["ssh"]),
            (2222, None, ["ssh", "-p", "2222"]),
            (None, "/k/id", ["ssh", "-i", "/k/id"]),
            (2222, Path("/k/id"), ["ssh", "-p", "2222", "-i", "/k/id"]),
        ],
    )
    def test_the_users_port_and_key_and_nothing_else(self, port, key, expected):
        # Behavior: ssh, then -p and -i only when the user gave them.
        # Bug caught: an option added here (to relax host-key checking, say)
        # would apply to every connection irsync makes; a port passed as an
        # int would make subprocess raise.
        assert ssh_program(port, key) == expected


class TestRsyncRsh:
    def test_it_is_the_same_program_as_one_string(self):
        # Behavior: what rsync is told to run is what the helper's
        # connection starts from, argument for argument.
        # Bug caught: two builders drifting apart would send the renames
        # to one port or key and the transfer to another.
        # Expected values: the string 0.2.0 built for these arguments.
        assert rsync_rsh(2222, "/home/u/.ssh/id_ed25519") == (
            "ssh -p 2222 -i /home/u/.ssh/id_ed25519"
        )
        assert rsync_rsh() == "ssh"

    def test_a_key_path_with_a_space_survives_rsyncs_splitting(self):
        # Bug caught: unquoted, rsync would split the path at the space and
        # hand ssh two arguments.
        key = "/home/u/my keys/id"

        assert shlex.split(rsync_rsh(None, key)) == ssh_program(None, key)
        assert rsync_rsh(None, key) == "ssh -i '/home/u/my keys/id'"

    def test_build_rsync_command_uses_it(self):
        # Bug caught: a second copy of the ssh command in rsync_runner.
        cmd = build_rsync_command(
            source="/src/", dest="h:/dst/", dry_run=False, ssh_port=2222, ssh_key="/k"
        )

        assert cmd[cmd.index("-e") + 1] == rsync_rsh(2222, "/k") == "ssh -p 2222 -i /k"
