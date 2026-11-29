"""irsync.interrupts: SIGTERM and SIGHUP as an interrupt, once, and kept to the main thread."""

import os
import signal
import threading
import time

import pytest

from irsync import interrupts
from irsync.interrupts import signals_kept_from_new_threads, termination_interrupts

_BOTH = (signal.SIGTERM, signal.SIGHUP)


class _Before(Exception):
    """Raised by the test's own handler, if that handler is ever called."""


def _own_handler(_signum: int, _frame: object) -> None:
    """Stand for a handler installed before the block."""
    raise _Before


@pytest.fixture(autouse=True)
def own_handlers():
    """Give both signals the test's own handler, whatever the test run inherited.

    A run under ``nohup`` inherits an ignored SIGHUP, which the block would
    leave alone; and with the default action, a block that failed to install
    its handler would end the whole test run instead of failing one test.
    """
    before = {signum: signal.signal(signum, _own_handler) for signum in _BOTH}
    yield
    for signum, handler in before.items():
        signal.signal(signum, handler)


def _deliver(signum: int, wait: float = 0.3) -> None:
    """Send this process ``signum`` and give its Python handler time to run."""
    os.kill(os.getpid(), signum)
    end = time.monotonic() + wait
    while time.monotonic() < end:
        time.sleep(0.01)


class TestTerminationInterrupts:
    @pytest.mark.parametrize(
        ("first", "second"),
        [
            (signal.SIGHUP, signal.SIGHUP),
            (signal.SIGHUP, signal.SIGTERM),
            (signal.SIGTERM, signal.SIGHUP),
            (signal.SIGTERM, signal.SIGTERM),
        ],
        ids=["HUP-HUP", "HUP-TERM", "TERM-HUP", "TERM-TERM"],
    )
    def test_only_the_first_signal_interrupts(self, first, second):
        # Behavior: inside the block the first SIGTERM or SIGHUP raises
        # KeyboardInterrupt; one that arrives afterwards, while the block is
        # being left, raises nothing.
        # Bug caught: a handler that raises on every delivery interrupts the
        # clean-up the first one started, so the child being ended is left
        # running. A closed terminal sends a foreground job SIGHUP twice
        # (seen on a pty, 2026-11-28), and a second one 0.5 s after the
        # first left a stand-in rsync running every time.
        # Expected values: the clean-up, a finally here, runs to its end.
        cleaned_up = False
        with pytest.raises(KeyboardInterrupt) as excinfo:  # noqa: PT012
            with termination_interrupts("job"):
                try:
                    _deliver(first)
                finally:
                    _deliver(second)
                    cleaned_up = True

        assert cleaned_up
        assert str(excinfo.value) == f"job interrupted by {first.name}"

    def test_each_block_interrupts_anew(self):
        # Behavior: "once" is per block: a later block is interrupted by
        # its own first signal.
        # Bug caught: remembering the first signal for the life of the
        # process would leave every later rsync or ssh deaf to SIGTERM.
        for _ in range(2):
            with pytest.raises(KeyboardInterrupt), termination_interrupts("job"):
                _deliver(signal.SIGTERM)

    @pytest.mark.parametrize("signum", _BOTH)
    def test_the_handlers_before_are_back_after_an_interrupt(self, signum):
        # Behavior: after a block left by an interrupt, both signals have
        # the handlers they had before it.
        # Bug caught: restoring only the signal that fired, or only on a
        # clean exit, leaves this module's handler installed, and a later
        # signal raises an interrupt where irsync expects none.
        # Expected values: the test's own handler, by identity.
        with pytest.raises(KeyboardInterrupt), termination_interrupts("job"):
            _deliver(signum)

        assert [signal.getsignal(s) for s in _BOTH] == [_own_handler, _own_handler]

    @pytest.mark.parametrize("signum", _BOTH)
    @pytest.mark.parametrize("installed", [False, True], ids=["before", "after"])
    def test_an_interrupt_while_installing_leaves_no_handler_behind(
        self, monkeypatch, signum, installed
    ):
        # Behavior: if an interrupt is raised while the handlers are being
        # installed, just before or just after either one is in place, both
        # signals end with the handlers they had.
        # Bug caught: installing before the try, or noting a handler for
        # putting back only after it is installed, leaves this module's
        # handler in place for the rest of the process when the block is
        # never entered (446 of 1,170 interrupted entries under stress,
        # 2026-11-29).
        # Expected values: the test's own handlers, by identity.
        real = signal.signal

        def interrupted(s, handler):
            ours = s == signum and handler is not _own_handler
            if ours and not installed:
                raise KeyboardInterrupt
            result = real(s, handler)
            if ours:
                raise KeyboardInterrupt
            return result

        monkeypatch.setattr(interrupts.signal, "signal", interrupted)
        with pytest.raises(KeyboardInterrupt), termination_interrupts("job"):
            pytest.fail("the block was entered")
        monkeypatch.undo()

        assert [signal.getsignal(s) for s in _BOTH] == [_own_handler, _own_handler]

    @pytest.mark.parametrize("signum", _BOTH)
    def test_an_interrupt_while_putting_one_handler_back_still_puts_back_the_other(
        self, monkeypatch, signum
    ):
        # Behavior: if an interrupt is raised as one signal's handler is put
        # back, the other signal's is put back all the same.
        # Bug caught: a loop over the two that the interrupt leaves half
        # done keeps this module's handler installed for one of them.
        # Expected values: the test's own handlers, by identity.
        real = signal.signal

        def interrupted(s, handler):
            result = real(s, handler)
            if s == signum and handler is _own_handler:
                raise KeyboardInterrupt
            return result

        with pytest.raises(KeyboardInterrupt), termination_interrupts("job"):
            monkeypatch.setattr(interrupts.signal, "signal", interrupted)
        monkeypatch.undo()

        assert [signal.getsignal(s) for s in _BOTH] == [_own_handler, _own_handler]

    def test_off_the_main_thread_the_block_runs_and_installs_nothing(self):
        # Behavior: on another thread the block runs with the handlers
        # untouched.
        # Bug caught: signal.signal raises ValueError off the main thread,
        # which would make every such call fail before it started anything.
        # Expected values: inside the block, the test's own handler.
        got: list[object] = []

        def worker() -> None:
            try:
                with termination_interrupts("job"):
                    got.append(signal.getsignal(signal.SIGTERM))
            except Exception as e:  # noqa: BLE001 — reported by the assertion
                got.append(e)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        thread.join(timeout=30)

        assert got == [_own_handler]


class TestSignalsKeptFromNewThreads:
    def test_a_thread_started_inside_has_them_blocked_and_the_caller_does_not(self):
        # Behavior: a thread started inside the block has SIGTERM, SIGHUP
        # and SIGINT blocked for its whole life; the caller's mask is as it
        # was once the block is left, and a thread started afterwards
        # blocks nothing.
        # Bug caught: leaving the caller's mask changed would make irsync
        # deaf to all three for good; blocking nothing leaves the kernel
        # free to hand a signal to the helper thread, whose owner is then
        # not interrupted in its read.
        # Expected values: each thread's mask, read inside that thread.
        wanted = {signal.SIGTERM, signal.SIGHUP, signal.SIGINT}
        masks: dict[str, set[int | signal.Signals]] = {}

        def record(name: str) -> None:
            masks[name] = signal.pthread_sigmask(signal.SIG_BLOCK, [])

        before = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        with signals_kept_from_new_threads():
            inside = threading.Thread(target=record, args=("inside",))
            inside.start()
        after = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        outside = threading.Thread(target=record, args=("outside",))
        outside.start()
        inside.join(timeout=30)
        outside.join(timeout=30)

        assert not before & wanted
        assert after == before
        assert {name: mask & wanted for name, mask in masks.items()} == {
            "inside": wanted,
            "outside": set(),
        }

    def test_a_signal_the_caller_had_blocked_stays_blocked(self):
        # Behavior: leaving the block puts back the caller's own mask.
        # Bug caught: unblocking the three signals on the way out, instead
        # of restoring what was there, would unblock one the caller had
        # blocked for reasons of its own.
        # Expected values: a thread that blocked SIGHUP beforehand still
        # blocks SIGHUP, and only that, afterwards.
        wanted = {signal.SIGTERM, signal.SIGHUP, signal.SIGINT}
        got: list[set[int | signal.Signals]] = []

        def worker() -> None:
            signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGHUP])
            with signals_kept_from_new_threads():
                pass
            got.append(signal.pthread_sigmask(signal.SIG_BLOCK, []) & wanted)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        thread.join(timeout=30)

        assert got == [{signal.SIGHUP}]

    def test_an_interrupt_as_the_signals_are_blocked_leaves_the_mask_as_it_was(
        self, monkeypatch
    ):
        # Behavior: if an interrupt is raised inside the call that blocks
        # the signals, the caller's mask is put back all the same.
        # Bug caught: CPython changes the mask and then runs a pending
        # handler inside that same call; blocking before the try, an
        # interrupt raised there skips the restore and leaves the main
        # thread with all three blocked (reproduced by injection,
        # 2026-11-29).
        # Expected values: the mask from before, read after the block.
        real = signal.pthread_sigmask

        def interrupted_once_blocked(how, mask):
            result = real(how, mask)
            if how == signal.SIG_BLOCK and mask:
                raise KeyboardInterrupt
            return result

        before = real(signal.SIG_BLOCK, [])
        monkeypatch.setattr(
            interrupts.signal, "pthread_sigmask", interrupted_once_blocked
        )
        try:
            with pytest.raises(KeyboardInterrupt), signals_kept_from_new_threads():
                pytest.fail("the block was entered")
        finally:
            monkeypatch.undo()
            after = real(signal.SIG_BLOCK, [])
            real(signal.SIG_SETMASK, before)  # whatever happened, for later tests

        assert after == before
