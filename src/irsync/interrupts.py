"""Signals that would end irsync at once, turned into an interrupt.

Python's default action for SIGTERM and for SIGHUP ends the process without
running any ``finally``. While irsync has a child in a session of its own
(rsync, AD-16; the helper's ssh, AD-39) that would leave the child behind:
neither a closed terminal nor whoever signalled irsync reaches it. Raising
``KeyboardInterrupt`` instead lets the clean-up that ends the child run, as
it does for Ctrl-C.
"""

from __future__ import annotations

import contextlib
import signal
from collections.abc import Callable, Iterator
from types import FrameType
from typing import Any

_Handler = Callable[[int, FrameType | None], Any] | int | signal.Handlers | None

_FOR_THE_MAIN_THREAD = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
"""The signals whose Python handler has to interrupt the main thread."""


@contextlib.contextmanager
def termination_interrupts(what: str) -> Iterator[None]:
    """Make SIGTERM and SIGHUP raise ``KeyboardInterrupt`` inside the block.

    Only the first of them does. A closed terminal sends a foreground job
    SIGHUP twice, a fraction of a millisecond apart, and an impatient user
    sends SIGTERM again: a second interrupt would land in the clean-up the
    first one started and stop it before the child was ended. So once one
    signal has raised, the others are taken and dropped until the block is
    left; the clean-up is bounded, and SIGKILL remains.

    SIGHUP is what a closed terminal sends. If it is ignored when the block
    is entered, as under ``nohup``, it stays ignored: a handler there would
    undo what the user asked for. A handler can be installed only from the
    main thread; on any other the block runs with the handlers untouched.
    The previous handlers are put back however the block is left.

    Also usable as a decorator, which wraps each call of the function.

    Args:
        what: What is running, for the interrupt's message.
    """
    interrupted = False

    def interrupt(signum: int, _frame: FrameType | None) -> None:
        nonlocal interrupted
        if interrupted:
            return
        interrupted = True
        name = signal.Signals(signum).name
        raise KeyboardInterrupt(f"{what} interrupted by {name}")

    previous: list[tuple[signal.Signals, _Handler]] = []
    try:
        for signum in (signal.SIGTERM, signal.SIGHUP):
            if signum == signal.SIGHUP and signal.getsignal(signum) == signal.SIG_IGN:
                continue
            # ValueError is what signal.signal raises off the main thread.
            with contextlib.suppress(ValueError, OSError):
                previous.append((signum, signal.signal(signum, interrupt)))
        yield
    finally:
        for signum, handler in previous:
            with contextlib.suppress(Exception):
                signal.signal(signum, handler)


@contextlib.contextmanager
def signals_kept_from_new_threads() -> Iterator[None]:
    """Start threads inside the block so that no signal is delivered to them.

    The kernel hands a signal to any thread that has not blocked it. Python
    runs the handler on the main thread whichever thread that was, but only
    the thread that took the signal has its system call interrupted: taken
    by a helper thread, a SIGTERM leaves the main thread in its ``read``
    until data arrives, with the interrupt waiting.

    A thread inherits the signal mask of the thread that starts it. Inside
    the block SIGTERM, SIGHUP and SIGINT are blocked in the calling thread,
    so a thread started there has them blocked from its first instruction;
    on leaving, the caller's mask is put back, and a signal that arrived in
    between is delivered to it then.

    Start no process inside the block: it would inherit the mask too, and
    could then not be ended with SIGTERM.
    """
    before = signal.pthread_sigmask(signal.SIG_BLOCK, _FOR_THE_MAIN_THREAD)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)
