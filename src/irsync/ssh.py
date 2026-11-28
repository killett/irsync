"""How irsync starts ssh: built in one place, for rsync and for the helper alike."""

from __future__ import annotations

import os
import shlex
from pathlib import Path


def ssh_program(
    ssh_port: int | None = None, ssh_key: str | Path | None = None
) -> list[str]:
    """Return ``ssh`` with the options the user chose, as an argument list.

    rsync's ``-e`` (:func:`rsync_rsh`) and the helper's own connection
    (:func:`irsync.remote.helper_command`) both start from this list, so the
    two always reach the same host with the same program, port and key.
    Nothing here weakens ssh: the user's ``~/.ssh/config``, known hosts and
    agent apply as they do to any ``ssh`` the user types.

    Args:
        ssh_port: The port for ``-p``, or None for ssh's own choice.
        ssh_key: The identity file for ``-i``, or None for ssh's own choice.

    Returns:
        ``["ssh"]`` followed by the options.
    """
    program = ["ssh"]
    if ssh_port is not None:
        program += ["-p", str(ssh_port)]
    if ssh_key is not None:
        program += ["-i", os.fspath(ssh_key)]
    return program


def rsync_rsh(ssh_port: int | None = None, ssh_key: str | Path | None = None) -> str:
    """Return :func:`ssh_program` as the one string rsync's ``-e`` takes.

    rsync splits the string on spaces and honours quotes, so an argument
    with a space in it is quoted.
    """
    return shlex.join(ssh_program(ssh_port, ssh_key))
