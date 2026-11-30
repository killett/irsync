# Design: the 0.3.1 hardening pass

Date: 2026-11-28
Status: approved by the owner (2026-11-28) and implemented the same day on
branch `hardening-0.3.1`; bounded work, no plan document. Merged into `main`
on 2026-11-30, and every entry of "Amended while implementing" confirmed by
the owner the same day; released as 0.3.1. See "Verified after
implementation" at the end.

## What this is

Seven of the eleven Minor findings that the security review and the final
review of the replay over ssh left (2026-11-28), plus the pixi environment's
rsync. The owner chose the scope and, on approving this design, the two
choices marked "owner's choice" below. Each change is made test first. The
findings keep the numbers they had in `PROGRESS.md`'s Open questions, where
numbers 3, 4, 10 and 11 remain. In the reviews' own numbering, finding 1 is
security 5-1 and the final re-review's N2, finding 2 is 5-2, finding 5 is 6-4
and the re-review's window, finding 7 is N1 and finding 8 is N3.

Two things must stay true throughout: `dest_helper.py` runs on Python 3.9,
and each of the twelve guards listed in "Verified after implementation" of
the [replay-over-ssh design](2026-11-28-replay-over-ssh-design.md) still
fails a test when removed.

## The changes, in the order they are made

### 1. The pixi environment's rsync moves to 3.5.x

`pixi.toml` pins `rsync >=3.4.1,<4` and the lock file holds conda-forge's
3.4.1, which lacks the May 2026 security patches and still hands ssh a host
beginning with `-`. CI's Ubuntu images run patched builds that refuse such a
host themselves, and that difference failed the first CI run of 0.3.0.

The pin becomes `>=3.5,<4`. conda-forge has 3.5.2 for the workspace's three
platforms (checked 2026-11-28); the workspace's 7-day cooldown decides which
build the lock takes. The whole suite is run against it before anything else changes,
so that every later change is tested against the rsync CI has. A test that
fails because of an assumption about 3.4.1 is corrected; a difference in what
irsync itself does with the newer rsync is reported, not papered over.
`pixi exec --spec "rsync=3.4.1" rsync` still supplies the old one for a
comparison.

### 2. A parent folder the helper creates is `0700` (finding 9)

`dest_helper._step` makes the missing parent directories of a move's new
path with `os.mkdir`'s default mode, so the remote's umask decides: a file
moved into a new directory that is `0700` on the source sits, on the backup,
in one of mode `0755` (umask 022) until rsync sets the mode, and for good if
rsync then fails or the run is stopped, until the next successful run. On a
backup others can read that shows a name the source hides.

The helper passes `0o700`. rsync runs with `-a` and sets the directory's real
mode afterwards.

Tests: with the umask cleared, every directory a step creates has mode
`0700` exactly; and end to end, a file moved into a new directory whose
source mode is `0750` ends, after a real run, in a backup directory of mode
`0750` with the file's inode kept (so the helper did create the directory and
rsync did correct it).

### 3. `remote.call` starts ssh last, and SIGHUP ends a child as SIGTERM does (findings 5 and 6)

**Finding 5.** `call` starts ssh, then builds the bytes to send
(`program() + request`) and the two threads, and only then enters the `try`
whose `finally` stops ssh. If reading the helper's source raises, or an
interrupt arrives while the bytes are built, ssh is left running. The bytes
are now built before ssh is started, and everything after the start is
inside that `try`.

Not closed: an interrupt delivered while `subprocess.Popen` itself runs, or
in the instructions between its return and the `try`. Closing it means
holding signals back across the start, and a blocked signal mask is inherited
by ssh, which could then not be ended by SIGTERM.

**Finding 6 (owner's choice: handle it).** SIGHUP, which a closed terminal
sends, ends irsync by Python's default action without running any `finally`.
The helper's ssh is in a session of its own, never gets the signal, and is
left behind (ran, 2026-11-28); rsync in a real run is started the same way
(AD-16) and is believed to be left the same way.

While `remote.call` and `run_real_sync` run, SIGHUP now does what SIGTERM
does: it raises `KeyboardInterrupt`, so the child's process group is ended
before irsync exits. If SIGHUP is ignored when the function is entered, as
under `nohup`, it stays ignored: installing a handler there would undo what
the user asked for. The handlers are installed and put back by one context
manager in a new module, `irsync/interrupts.py`, which replaces the two
copies of the SIGTERM code. As before, nothing is installed off the main
thread.

What this changes for the owner: closing the terminal during a real run
stops rsync, where it used to leave rsync running with no irsync to record
the snapshot. `nohup irsync ...` and a cron run are not affected.

Tests: `call` starts no ssh when the helper's source cannot be read, and none
when an interrupt arrives while the bytes are built; SIGHUP sent to a process
inside `call` ends the stand-in ssh, and inside `run_real_sync` ends the
stand-in rsync; with SIGHUP ignored beforehand, a SIGHUP during `call` does
not interrupt it and the reply is returned; the handler that was there before
is back afterwards.

### 4. The helper's ssh is given the host rsync reads (findings 1 and 2)

**Finding 1.** `destination._why_no_helper` takes a host to be in brackets
when the text after the last `@` before the first colon begins with `[`. For
`[a@b]:/x` and `u@[a@b]:/x` that text is `b]`, so the rule does not fire:
rsync hands ssh `-l a b` (or `-l u@a b`) while the helper's ssh is given
`[a@b]` (or `u@[a@b]`), another user and host. The run is then refused as
unreachable where rsync alone works, or the helper looks and renames on a
machine rsync does not write to. Reproduced on 0.3.0's code on 2026-11-28.

The rule now reads the endpoint as rsync does, with the patterns
`paths._rsync_userhost` already has: a host that rsync takes out of brackets
gets the existing refusal ("a host in brackets is not served by the helper
yet"), which names `--no-remote-helper`.

**Finding 2 (owner's choice: refuse).** An endpoint with a stray `[`, such as
`a[b:/x` or `[a]@host:/x`, is read by rsync as a local path below the current
directory and by irsync (`REMOTE_RSYNC_RE`) as remote. irsync then treats the
destination as remote (no first-backup check, the helper asked on some
machine) while rsync copies into a local folder.

`check_remote` now refuses, with exit status 2, any endpoint that irsync
takes for remote and rsync reads as a local path, as source or as
destination, with or without the helper. The message says to write `./NAME`
if a local folder is meant. The refusal for a user or host beginning with `-`
is checked first and keeps its own message.

Tests: the two bracketed spellings with `@` are refused before any connection
with the bracketed-host reason, while `u@host:/x` is still served; each
stray-`[` spelling is refused with the local-path message, through
`check_remote` and through the command line; and the comparison with the
real rsync is extended so that the local-path refusal is given exactly when
the real rsync starts no ssh and does not turn the host away itself.

### 5. A test for the escaped path, and one sentence corrected (findings 7 and 8)

**Finding 7.** No test holds the escaping of the path in the "replay failed"
refusal: `backup._failed_at` calls `display_name`, and a mutant that drops
the call survives. A unit test of `_failed_at` with an ESC and a newline in
both paths closes it; it is checked by removing each `display_name` call in
turn and seeing the test fail.

**Finding 8.** "On Linux the kernel refuses" (README, the AD-40 line of
`PROGRESS.md`, and the architecture document) is broader than the code: on
Linux too the helper looks first when libc has no `renameat2` or the
filesystem lacks the flag. The three texts are made to say what section 40 of
the architecture document already says exactly.

## Not in this pass

Findings 3 (wildcards in a remote root), 4 (a remote that says nothing), 10
(bytes that are not UTF-8 in rsync's standard error, and rsync's standard
error reaching the terminal unescaped) and 11 (a newline in a remote root)
stay in `PROGRESS.md`'s Open questions. The pager's `less` (AD-17), also in a
session of its own, is not looked at here.

## Release

A version bump, a push and the release as 0.3.1 per `RELEASING.md` happen
only when the owner says so.

## Amended while implementing

Each entry is a place where what was done differs from the text above. The
owner confirmed all of them on 2026-11-30.

- **Change 1 needed a second line in `pixi.toml`.** conda-forge's rsync 3.5
  builds for macOS declare `__osx >=13.3`, and pixi assumes macOS 13.0 unless
  told otherwise, so with the new pin alone the two macOS platforms did not
  solve. `[system-requirements] macos = "13.3"` was added: on a Mac older
  than 13.3, `pixi install` now refuses. The alternative, pinning 3.5 for
  Linux only, would leave a Mac's environment on the unpatched 3.4.1. The lock
  took rsync 3.5.2 (build `_1`; build `_2`, three days old, is inside the
  cooldown) with three new libraries it needs (`libidn2`, `libunistring`, and
  `libintl` or `libgcc-ng`) and `lz4-c` 1.11.1. The suite passed unchanged
  against it: 818 passed, 4 skipped.
- **Change 3: the SIGTERM case of the rsync phase got a real test too.** The
  design asked for SIGHUP; the new test in `test_rsync_runner.py` sends each
  signal to a real process inside `run_real_sync`, where SIGTERM had only
  been tested with fakes. SIGHUP did leave the stand-in rsync running before
  the change, which had been believed and not run.
- **Change 4: the rule is "the two readings agree", and it reaches a little
  further than the two findings.** `_why_no_helper` serves an endpoint only
  where `paths.rsync_userhost` (renamed from `_rsync_userhost`, now used
  outside `paths.py`) returns exactly what precedes the first colon. Two
  consequences beyond the design's text: `[a@b]::module` is now refused with
  the bracketed-host reason, where it was given the daemon reason; and a
  `RemoteDestination` made for a stray-`[` endpoint without going through
  `check_remote` refuses with "rsync reads it as a local path". The message
  of the `check_remote` refusal names the `[` before the first colon as the
  cause. A first backup to a bracketed host still runs without the helper,
  as before: with no baseline there is nothing to look at or replay, so the
  helper is never asked (seen on scratch folders, 2026-11-28).
- **Change 4: the refusal shows the endpoint through `repr`, both times.**
  The `./NAME` it suggests was first put in the message as typed, so an ESC
  typed in an endpoint reached the terminal; a test now holds the escaping.
- **A README line that the design did not ask for.** The Safety section says
  what a hangup or SIGTERM does to a run, and that `nohup` lets a run outlive
  its terminal.
- **Change 3, after the review of the branch: only the first signal
  interrupts.** The design assumed one signal. A terminal that is really
  closed sends a foreground job SIGHUP twice, 150 to 400 µs apart (counted on
  a pty under an interactive bash, by the reviewer and again afterwards), and
  the second interrupt landed in the clean-up the first had started: with a
  second SIGHUP 0.5 s after the first, irsync exited at once and a stand-in
  that ignores SIGTERM stayed, for rsync and for ssh alike. Under load a real
  hangup left the stand-in rsync running in 2 of 150 runs. 0.3.0 does the
  same for two SIGTERMs. Inside the block the handler now raises once and
  drops what follows until the block is left; the clean-up is bounded (5 s,
  then SIGKILL, then 2 s). The cost: where the first interrupt is lost
  (raised inside a finalizer, whose exceptions Python ignores), the block
  runs on deaf to SIGTERM and SIGHUP; Ctrl-C and SIGKILL still work.
- **Change 3, after the review: signals are kept from the two threads of
  `remote.call`.** With SIGHUP and SIGTERM 100 µs apart, irsync was still
  waiting on the remote 3 s later in 10 of 200 runs: a signal the kernel
  hands to the feeding or the draining thread does not interrupt the main
  thread's read, though the handler is to run there. The threads are now
  started with SIGTERM, SIGHUP and SIGINT blocked
  (`interrupts.signals_kept_from_new_threads`), so each goes to the main
  thread; 0 of 200 afterwards. SIGINT is in the set because the mechanism is
  the same; only the other two were run.
- **Change 3, after the review: smaller things.** The handlers are installed
  inside the `try` that restores them, so an interrupt between the two
  installs leaves none behind. The explicit main-thread test is gone: off
  the main thread `signal.signal` raises `ValueError`, which was caught
  already, and a test now fails without that. The tests that send a child
  process a signal give it the default actions first, so they pass when the
  suite itself runs with SIGHUP ignored (`nohup`, some CI runners); two of
  them timed out there. `tests/test_interrupts.py` is new.
- **Declined from the review, with the reason.** (a) Installing the handlers
  before rsync is started in `run_real_sync`: the window that matters is
  inside `subprocess.Popen`, which waits for the child's `exec`, and an
  interrupt raised there leaves the child whichever comes first; what the
  reordering would close is a few instructions. (b) A test that an ignored
  SIGTERM is still taken over: 0.3.0 did so and this pass keeps it, but no
  realistic fault would be caught by holding it. (c) A previous handler that
  `signal.signal` reports as `None` (installed from C) is not put back; it
  was not in 0.3.0 either, and irsync is not embedded anywhere.
- **Found on the way, not changed: Ctrl-C twice.** SIGINT is not one of the
  signals this pass handles, and a second SIGINT during the clean-up stops
  it exactly as a second SIGHUP did (ran: 0.5 s apart, a stand-in that
  ignores SIGTERM stayed, for rsync and for ssh). So does a SIGHUP or a
  SIGTERM that follows a Ctrl-C (the reviewer ran that). It is in
  `PROGRESS.md`'s Open questions for the owner.
- **Change 3, after the second review (2026-11-29): the signals are taken
  over only around ssh.** `remote.call` built what it sends inside the block,
  and the first build imports a dozen modules: an interrupt raised inside a
  callback of the import system is ignored by Python, and since only the
  first signal interrupts, the block then dropped every later one until
  `call` returned (one signal in the first 12 ms had no effect in 4 of 600
  runs). The bytes are now built first and the block is entered just before
  ssh is started, as a `with` in the function, no longer as a decorator; 0
  of 600 afterwards. This is the cost named above ("raised inside a
  finalizer") made concrete, and smaller.
- **Change 3, after the second review: the handlers and the mask are put
  back in more cases.** What to put back is noted before each handler is
  installed, and each is put back even if an interrupt is raised while the
  other is (under stress the block's handlers had stayed installed in 446 of
  1,170 interrupted entries; harmless then, since the interrupt was already
  ending irsync). `signals_kept_from_new_threads` reads the mask first and
  blocks inside its `try`: CPython runs a pending handler inside the very
  call that changes the mask, and an interrupt raised there skipped the
  restore. A test now has a caller that had blocked a signal itself; putting
  back "unblocked" instead of the caller's own mask had passed every test.
- **Measured, not changed: a signal while ssh or rsync is being started.**
  This is the window named under change 3 as not closed. One signal at a
  random moment in the first 12 ms of a `remote.call` left the stand-in
  running in 13 of 600 runs, each time with the interrupt raised inside
  `subprocess.Popen`, after the child existed and before `call` held it. For
  rsync the handlers are installed after the start, so a signal there takes
  the default action, with the same result, as in 0.3.0. The window is about
  a quarter of a millisecond per start. A helper's ssh left this way has
  been sent no whole request and does nothing; an rsync left this way runs
  on. Holding the signals while the child is started, and raising a held one
  once the clean-up is in place, would close it; it is in `PROGRESS.md`'s
  Open questions.

## Verified after implementation (2026-11-28 and 2026-11-29)

On the branch as it stands (Linux, rsync 3.5.2, Python 3.13; every "remote"
is this machine behind a stand-in ssh):

- The suite: 872 passed, 4 skipped, with coverage of 95% (`interrupts.py`,
  `paths.py` and `destination.py` at 100%). One of the skips comes and goes
  with the clock (two files created within one tick of the birth-time
  clock), so some runs report one more passed and one fewer skipped.
- With Python 3.9.23 as the remote's `python3`: 872 passed, 4 skipped.
- With SIGHUP ignored by the shell that runs them, the three files of signal
  tests pass (105 tests).
- A review of the whole branch by a reviewer who did not write it found no
  Critical problem, one Important and five Minor; see "Amended while
  implementing" for what each led to. The reviewer ran about 17,900
  spellings of an endpoint through rsync 3.5.2 and found none on which
  `rsync_userhost`, `check_remote` and `_why_no_helper` disagreed with it.
  Its second pass, over the fixes, found the Important problem closed (a
  real hangup under load left the stand-in rsync in 0 of 300 runs, against
  10 of 300 before; two signals 100 µs apart, in five pairings, 0 of 850)
  and six more Minor ones, all dealt with since (four in the code and its
  tests, two in the documents); it judged the branch ready to merge.
- A terminal that is really closed (a pty under an interactive bash, the
  job in the foreground, the master closed; the reviewer's script), run
  again on the final tree with every CPU busy: the stand-in outlived irsync
  in 0 of 150 runs for rsync and 0 of 150 for ssh, where the commit before
  the first review's fixes gave 2 of 150 for rsync in the same conditions.
- Two signals 100 µs apart on the final tree: SIGHUP then SIGTERM inside
  `remote.call`, 0 of 200 runs left irsync waiting and 0 of 200 left the
  stand-in (before the fixes: 10 and 92); SIGHUP twice inside
  `run_real_sync`, 0 of 100.
- The comparison with the real rsync, as extended in change 4, passes
  against rsync 3.5.2 and, with it first on `PATH`, against conda-forge's
  3.4.1, which still hands ssh a host beginning with `-`.
- Each guard, removed in turn on a copy of the tree with the whole suite run
  against the copy, made a test fail: the twelve of the replay-over-ssh
  design, the seven added while implementing it, and six of this pass (the
  mode `0700`, SIGHUP as an interrupt, SIGTERM as an interrupt, the ignored
  SIGHUP, the local-path refusal in `check_remote`, and the same reading in
  `_why_no_helper`): 25 of 25. With the ignored-SIGHUP rule removed the
  interrupt at first ended the whole pytest run instead of failing a test;
  the test now catches it and fails by itself. That run was on the tree
  before the reviews' fixes. On the final tree all of them were removed
  again, with ten more: the bytes sent to ssh; five for what the first
  review led to (only the first signal interrupts, the signals kept from new
  threads, the caller's mask put back, ssh's input closed when no thread was
  started, nothing installed off the main thread); and four for the second
  (the caller's own mask restored and not merely unblocked, the signals
  blocked inside the `try`, what to put back noted before the install, what
  is sent built before the signals are taken over): 35 of 35.
- Whole runs on scratch folders, with a stand-in rsync that waits during the
  real transfer: after SIGHUP, and after SIGTERM, irsync and the stand-in
  were both gone and no snapshot had been written; under `nohup`, SIGHUP
  stopped neither. Before the change SIGHUP left the stand-in rsync running
  (the new test, before the fix).
- Whole runs on scratch folders through a stand-in ssh: with a rename to
  replay, `[u@host]:/path` was refused with exit status 2, the bracketed-host
  reason and `--no-remote-helper` named, no ssh started and the backup
  untouched; with `--no-remote-helper` rsync alone ran, handing ssh `-l u
  host`; `a[b:/x` was refused with exit status 2 and nothing was created in
  the working directory, where before rsync ran and failed with its own
  status 11.

Not verified, because nothing here can run it: everything the
replay-over-ssh design lists as not verified (a real ssh server, macOS, a
key restricted by `rrsync`); a real terminal emulator or a dropped ssh
session, as opposed to a pty closed by a script; and CI, which first runs
these changes on a push to `main` or a pull request.
