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
import threading
from collections.abc import Callable, Iterator
from types import FrameType
from typing import Any

_Handler = Callable[[int, FrameType | None], Any] | int | signal.Handlers | None


@contextlib.contextmanager
def termination_interrupts(what: str) -> Iterator[None]:
    """Make SIGTERM and SIGHUP raise ``KeyboardInterrupt`` inside the block.

    SIGHUP is what a closed terminal sends. If it is ignored when the block
    is entered, as under ``nohup``, it stays ignored: a handler there would
    undo what the user asked for. The handlers are installed only on the
    main thread, the only one ``signal.signal`` works on, and the previous
    ones are put back however the block is left.

    Also usable as a decorator, which wraps each call of the function.

    Args:
        what: What is running, for the interrupt's message.
    """

    def interrupt(signum: int, _frame: FrameType | None) -> None:
        name = signal.Signals(signum).name
        raise KeyboardInterrupt(f"{what} interrupted by {name}")

    previous: list[tuple[signal.Signals, _Handler]] = []
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGTERM, signal.SIGHUP):
            if signum == signal.SIGHUP and signal.getsignal(signum) == signal.SIG_IGN:
                continue
            with contextlib.suppress(ValueError, OSError):
                previous.append((signum, signal.signal(signum, interrupt)))
    try:
        yield
    finally:
        for signum, handler in previous:
            with contextlib.suppress(Exception):
                signal.signal(signum, handler)
