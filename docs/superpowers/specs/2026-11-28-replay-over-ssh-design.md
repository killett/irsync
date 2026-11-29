# Design: replay moves on a remote backup over ssh

Date: 2026-11-28
Status: implemented and merged into local `main` on 2026-11-28 (plan:
`docs/superpowers/plans/2026-11-28-replay-over-ssh.md`); not pushed or
released yet. Approved by the owner on 2026-11-28 ("approved"), and amended
the same day with what writing the plan turned up; each change is listed
under "Amended while planning" at the end.

## Problem

1. A remote destination (`host:/path`) gets no replay. Since 0.2.0 such a run
   says so (AD-37): an entry whose path changed is listed as deleted and
   created, and rsync deletes it on the backup and sends it again. For a
   renamed folder of 12 files plus one moved file that was 14 deletions and
   6.8 MB sent again, where a local destination sends nothing, and a transfer
   cut off part-way left the backup with neither copy (case 5 of the
   2026-11-25 design).
2. A remote backup cannot be asked what it holds. Under `--no-exclude` its
   lists therefore leave the default-excluded names out (AD-37), where a
   local destination's lists cover them (AD-36).

Designing this turned up faults in the replay a local destination already
has. This design fixes them, because it replaces the code they are in.

3. The local replay checks that no folder on a path is a symlink and then
   renames by path (`_move_no_clobber`). A symlink put in place between the
   check and the rename is followed, out of the backup. Reproduced on
   2026-11-28: with a second thread swapping a folder of the backup for a
   symlink, a replayed file landed outside the backup, usually on the first
   move (5 runs of 5). It matters when another account can write inside the
   backup tree, most of all when the replay runs as root.
4. A file replaced by a folder of the same name, with another file moved into
   that folder, refuses every run. Reproduced end to end on scratch trees on
   2026-11-28 (`main` at 0.2.0): runs 2 and 3 both exit 2 with
   `[Errno 20] Not a directory`, and nothing is synced. The replay runs
   before rsync has replaced the backup's file with the folder.
5. A renamed symlink whose target is on another filesystem refuses the run as
   a cross-device move, every time. Reproduced on 2026-11-28 by calling
   `apply_moves` on a scratch tree; the pre-flight follows the link.
6. The same pre-flight follows a stale symlinked folder in the backup
   (reproduced 2026-10-19, an open question in `PROGRESS.md` until now).

One more observation, not a fault today: rsync 3.4.1 hands a host name that
begins with `-` to ssh as an option (seen with a stand-in ssh that logs its
arguments). irsync 0.2.0 does not get that far in the one case run: it
passes such a destination where rsync reads it as one of its own options and
stops. The helper starts ssh itself, so this design refuses such a name.

## Requirement (owner)

- 2026-11-27: "design the replay over ssh. Make sure it's secure."
- 2026-11-28: "a robust and flexible system with minimal technical debt."

## Decisions (owner, 2026-11-28)

- **The remote is a Linux machine the owner controls, with `python3`.**
- **Send a helper each run.** irsync runs one fixed command on the remote
  and sends a small helper, then one request, over ssh's standard input.
  Nothing is installed or written on the remote, and the helper is always
  the local version's.
- **When the helper cannot run, refuse.** The run exits 2 before anything is
  written and names an override, `--no-remote-helper`, which gives 0.2.0's
  behaviour.
- **Scope: replay and look.** The helper renames, and reports what the
  backup holds at given paths. Nothing else is added.

Considered and set aside:

- *irsync installed on the remote*, as rsync does with `rsync --server`. It
  can be pinned to an ssh key as the only command allowed. It is also a
  second install to keep in step, on Python 3.12 or later, on the
  non-interactive `PATH`, and it needs a wire format that stays compatible
  across versions or refuses on any mismatch. The helper here is one
  self-contained file whose reply opens with a version, so "run the
  installed helper" can be added later without a redesign.
- *No helper: `sftp`, or `stat` and `mv` in a remote shell.* OpenSSH's sftp
  rename overwrites an existing file, neither can refuse a symlinked folder
  safely, `mv` copies across filesystems where it should fail, and shell
  commands mean quoting every file name for whatever shell the remote runs.

## Design

### 1. The pieces

- **`src/irsync/dest_helper.py`** (new). Every filesystem operation irsync
  performs on a backup: looking at paths, and carrying out renames. Standard
  library only, no import from irsync, runs on Python 3.9 or later, works
  with paths as bytes. The local destination calls its functions in the same
  process. The remote destination sends the file's own source over ssh. So
  the rules of section 2 have one implementation, and a local and a remote
  backup cannot come to be treated differently.
- **`RemoteDestination`** (in `destination.py`). The second implementation
  of the `Destination` interface (AD-38). It starts ssh, sends the helper
  and one request, and checks the reply against the grammar of section 4.
- **`replay.py`** keeps the planning, which is pure and stays local: the
  order of directory renames, the temporary names that break a cycle
  (AD-10), and file paths rewritten for a parent that was renamed first. It
  produces an ordered list of steps, each one rename `(old, new)`, plus the
  original paths for the cross-filesystem check. `apply_moves` remains as
  the function a local destination calls.
- **One function builds ssh's arguments**, for rsync's `-e` and for the
  helper alike, so both connections use the same program, port and key.
- **`Destination` gains `ready()`**, which raises unless the destination can
  be looked at and renamed on. For a local destination it does nothing.

### 2. What the helper may do, and how it stays inside the root

**Operations.** Inside the backup root the helper opens directories as
handles to walk through, examines an entry (`lstat`), creates a missing
directory, and renames. It has no code that deletes, that opens a file, or
that writes one. rsync stays the only thing that deletes or changes a file
on a backup.

**Paths.** A path in a request is relative to the root. It must be non-empty
and have no empty, `.` or `..` component. One path that breaks this rejects
the whole request before anything is touched. (`read_snapshot` already
refuses such rows, AD-4; the helper does not rely on that.)

**The root** is the text after `host:` exactly as typed, sent as bytes:

| It begins with | The helper uses |
|---|---|
| `/` | that path |
| `~/`, or is `~` alone | the remote account's home directory, then the rest |
| anything else | that path relative to the directory the remote command starts in, which is where rsync resolves it too |

A path beginning with `~name`, and rsync's daemon syntax (`host::module`,
`rsync://`), are not resolved by the helper: the first because nothing here
could test that the helper and the remote shell agree on it, the second
because a daemon has no shell. For these irsync starts no connection, and
every use of the destination fails the way a helper that cannot run does
(section 5). A symlink on the way *to* the root
is followed, as now (a symlinked mount point). A root that does not exist
holds nothing: every look answers "absent" and every step "missing".

**Walking.** The helper never hands the kernel a path of several components
below the root. It opens each directory in turn, relative to the one before,
with `O_DIRECTORY | O_NOFOLLOW`, and holds only a handful open at a time
however deep the tree. On Linux the handle is an `O_PATH` one, which needs
no read permission on the directory, as looking a path up needs none; a
plain read-only open would refuse a folder that can be searched but not
listed (probed). The kernel refuses a symlink at each step, so a link
swapped in a moment after an earlier look cannot redirect anything. This
replaces the check-then-use of fault 3.

**Looking.** For each path asked about, the answer is what `lstat` in its
parent directory reports (type, size, mtime in nanoseconds), or "absent".
Absent means: nothing is there, a parent is missing, or a parent is not a
real directory (a symlinked one included, AD-38). A directory already found
missing or not real is remembered, so everything below it costs nothing
more. Any other error fails the look at that path.

**Renaming.** A step `(old, new)` ends in one of four ways:

| Outcome | When | Counted as |
|---|---|---|
| `symlink` | a directory on the way to `old` or to `new` is a symlink | skipped, with today's warning |
| `missing` | `old`, or a directory on the way to it, is not there | skipped |
| `exists` | something is already at `new`, or a non-directory sits where one of `new`'s parents should be | skipped, with today's warning |
| `moved` | otherwise: missing parents of `new` are created, then one rename | moved |

When more than one applies, the first in the table wins, which is today's
order. The third row's second half is new: today that case raises
(fault 4); afterwards rsync replaces the file with the folder and sends the
moved file.

**No overwrite.** On Linux the rename is `renameat2` with
`RENAME_NOREPLACE`, reached through `ctypes`: the kernel refuses a rename
onto any existing name. Where that call is missing or the filesystem does
not support it (a local macOS backup, a very old kernel), the helper looks
first and then renames. In that case a file created at exactly `new` in the
same instant by another process could be replaced; it cannot leave the
root.

**Cross-filesystem check.** Before the first step, for every original path
of every planned move: the entry itself if it exists (by `lstat`, so a
symlink counts as where it lies, fault 5) and the deepest real directory on
the way must be on the root's filesystem. If one is not, nothing is renamed
and the run is refused as now (AD-14). A path behind a symlinked directory
is left out of the check, since its step ends as `symlink` anyway
(fault 6). An entry that cannot be examined at all (permission denied) is
left to its step, which then fails with the precise error.

**All or nothing to start.** The helper reads its whole request, checks the
counts and the closing marker, validates every path, and only then acts. A
connection cut while sending changes nothing on the backup. Once it has
started, a step that fails with an unexpected error stops it there; the
renames already made stay, and the next run skips them (AD-9).

### 3. How a request travels

**The remote command** is a constant. It is the only text a remote shell
ever parses:

```
python3 -I -c 'import sys;exec(sys.stdin.buffer.read(int(sys.stdin.buffer.readline())))'
```

`-I` is Python's isolated mode: it ignores `PYTHON*` environment variables
and keeps the starting directory and the user's site directory off the
import path. Without it a file named `json.py` in the login directory ran in
place of the standard library (probed).

**Standard input** then carries three things, each exactly as long as the
count before it says:

1. A preamble of a few lines that every Python 3 can run. It writes the
   reply's first line, which states the Python version; exits if that is
   older than 3.9; otherwise reads and runs part 2.
2. The helper: the bytes of `dest_helper.py` as packaged.
3. One request.

Code and data are never mixed: the root and every path travel as bytes in
part 3, each ended by a NUL, which no path can contain. A file name with
newlines, quotes or bytes that are not UTF-8 is just bytes. rsync copies
names byte for byte, so the backup's names are the source's.

**A request:**

```
irsync-request 1 <op> <counts>\n
<root>\0
<string>\0 ...
end\n
```

| `<op> <counts>` | Strings after the root |
|---|---|
| `hello` | none |
| `look <n>` | `n` paths |
| `replay <c> <s>` | `c` paths for the cross-filesystem check, then `s` steps of two strings each, `old` and `new` |

The `1` is the format's version. Both ends always come from the same
release, so the format may change with any release and carries no promise
of compatibility.

**The ssh command line** is built as an argument list, never through a
local shell:

```
ssh [-p PORT] [-i KEY] -T -x -a -o ClearAllForwardings=yes -- [user@]host <the remote command>
```

- `ssh`, `-p` and `-i` come from the function that also builds rsync's `-e`.
- `-T`, `-x`, `-a` and `ClearAllForwardings` turn off the terminal, X11,
  agent forwarding and port forwarding for this connection.
- The user's `~/.ssh/config`, known hosts and agent apply. irsync passes no
  option that relaxes host-key checking.
- `--` ends the options, and a user or host that begins with `-` is refused
  when the endpoints are resolved, for a source or a destination, with or
  without the helper.
- The process is started as rsync is (AD-16): in its own session, and its
  whole group is killed if irsync is interrupted. A process in its own
  session has no terminal (checked with a pty), so this ssh cannot ask for
  a passphrase or a password there. rsync's ssh in a real run is started
  the same way today, so a remote destination already needs a key that
  works without a terminal prompt: an agent, an unprotected key, or an
  askpass program. (The mechanism was checked; no real ssh server was.)

### 4. The reply, and what a remote can make irsync do

A reply is ASCII lines. The first is the preamble's; item lines follow in
the order of the request; one final line ends it.

| Line | Meaning |
|---|---|
| `irsync-helper 1 <major>.<minor>` | first line: format version and the remote Python |
| `-` | look: nothing at this path |
| `d`, `f`, `l` or `o`, then `<size> <mtime_ns>` | look: what is at this path |
| `moved`, `missing`, `exists`, `symlink` | replay: the outcome of this step |
| `ok` | final: every item was answered |
| `failed <errno>` | final: the next item could not be done, for this reason |
| `xdev <index>` | final, before any step: this check path is on another filesystem |
| `root <errno>` | final, before any item: the root cannot be opened, for a reason other than its absence |
| `bad-request` | final, before any item: the request was malformed |

A reply carries no file name and no free text. An item is known by its
position, which irsync maps back to the path it sent, and an error by its
number, which irsync words itself. irsync checks every line against this
grammar, accepts no line longer than 64 bytes and no more item lines than
it asked for, and reads no further once a line fails. What the remote wrote
to standard error is thrown away on success; on failure its last line is
shown, cut to 200 bytes and passed through `display_name` (AD-34).

So a broken or hostile remote can do two things: make a run refuse, and
give wrong answers to a look, which makes the lists wrong about a backup it
controls anyway. It cannot name a path on the local machine, cause anything
to run there, or put a byte on the terminal that irsync did not escape.

irsync turns a reply into what a local destination raises today, so the
orchestrator's handling is shared:

| Reply | Raised | The run |
|---|---|---|
| `failed` during a look | `DestinationUnreadable(path, reason)` | refuses: "cannot read the backup at ..." (AD-36) |
| `xdev` | `CrossDeviceMoveError` | refuses before any rename (AD-14) |
| `failed` during a replay | `OSError` with that number and path | as a local rename error today |
| `root` | `DestinationUnreadable` for a look, `OSError` for a replay | as the two rows above |
| `bad-request` | an internal error: irsync sent what its own helper rejects | as any bug: reported with its traceback, nothing renamed |

### 5. The run, step by step

Which destination object a run holds:

| Destination | Object | Behaviour |
|---|---|---|
| a local path | `LocalDestination` | as now, with section 6's changes |
| remote | `RemoteDestination` | this design |
| remote, with `--no-remote-helper` | none | exactly 0.2.0's (AD-37) |

For a remote destination with the helper:

1. **Nothing changed.** The run ends at the no-change short-circuit. The
   remote is not contacted (AD-2).
2. **Looking.** When the diff needs to know what the backup holds under a
   default-excluded name, by the same rule as for a local destination
   (AD-36), one connection carries one `look`.
3. **Ready.** When the diff has directory or file moves, irsync calls
   `ready()` before the preview. A look that succeeded in this run already
   proves the helper runs; otherwise this is one connection carrying
   `hello`. Moves are listed only after it.
4. **Preview and confirmation**, as for a local destination, including the
   `--no-exclude` note that says the lists were checked against the backup.
5. **`--dry-run`** stops here as now: it looks, it never renames.
6. **Replay.** One connection carries every step. The log line with the
   counts is today's.
7. **rsync**, then the snapshot, as now. No snapshot is written to a remote
   destination, as now.

A run with moves therefore makes up to three ssh connections where 0.2.0
made one. A first backup (no baseline) makes none beyond rsync's, and its
summary still reports a remote destination as "not checked".

**When the destination is not ready.** Everything here happens before the
preview, exits 2, and has written nothing:

| What happened | How irsync knows | Message |
|---|---|---|
| ssh could not connect, or lost the connection | the output ends before a whole reply and ssh's exit status is 255, which the helper itself never uses | (b) |
| The helper cannot run | nothing at all on standard output, and an exit status other than 255; a first line with a Python older than 3.9; a `~name` path or daemon syntax | (a) |
| The reply is not the helper's | a line that breaks the grammar, the first included (text a remote shell prints at login); or output that ends early with another exit status | (c) |

A whole reply that matched the grammar counts, whatever ssh exits with
afterwards.

(a) `Refusing: irsync's helper cannot run on HOST (REASON). This run needs
it to WHAT; nothing has been written. Pass --no-remote-helper to run
without it: rsync then deletes moved entries on the backup and sends them
again.`

(b) `Refusing: cannot reach HOST over ssh (REASON); nothing has been
written.`

(c) `Refusing: HOST did not answer as irsync's helper does (got START). A
remote shell that prints text at login does this, and it stops rsync as
well; nothing has been written.`

`WHAT` is "replay 1 directory move and 2 file moves" (`_moves_text`) or
"check what the backup holds under .Trash-*, .cache, unfinished_downloads".
`REASON` is worded by irsync ("python3 there is 3.6; 3.9 or later is
needed", "its path begins with ~name", "an rsync daemon destination has no
shell") or is the escaped tail of the remote's error output
("sh: 1: python3: not found"), or "exit status N" when there is none.
`START` is the offending line, at most 65 bytes of it, escaped and in
double quotes; when the output simply ended early, the text reads "the
reply ended early", followed by the last line of the remote's error output
if there is one.

**When the replay does not finish** (the connection drops, or the reply
breaks the grammar, after the confirmation): `Refusing to continue: the
replay on HOST did not finish (REASON). Renames already made stay, and the
next run skips them; rsync has not run and the snapshot is unchanged.` Exit
2.

**`--no-remote-helper`.** Help text: "For a remote destination, run nothing
there but rsync: a moved entry is deleted on the backup and sent again, and
the lists leave out the default-excluded names. For a remote without
Python 3.9 or whose ssh key allows only rsync." With it the helper is never
tried, so the run is 0.2.0's in every respect, the more-than-half check
counting moved entries included. For a local destination the flag does
nothing.

### 6. What changes for a local destination

`LocalDestination` calls the helper's functions in the same process, on the
same rules. What it looks at, renames, skips, counts and logs is what it
does today, with these differences:

- A symlink put in place during the replay is no longer followed (fault 3).
- A non-directory where a parent of the new path should be is a skipped
  step, not an error that refuses every run (fault 4).
- A renamed symlink pointing to another filesystem is renamed (fault 5).
- A move behind a stale symlinked folder no longer refuses the run as
  cross-device; the step is skipped with the usual warning and rsync
  replaces the symlink (fault 6).
- On Linux the kernel, not a check beforehand, refuses to overwrite.

An unexpected error from a rename reaches the orchestrator as the same
exception as today.

### 7. Who can do what

| Who | What they control | What stops them |
|---|---|---|
| A file name on the source (a downloaded archive, say) | bytes in a path | Paths travel as NUL-ended bytes on standard input and never reach a shell; previews escape them already (AD-34); replies carry no names. |
| A tampered snapshot, or a bug in irsync | which paths are sent | The helper rejects absolute and `..` paths, never follows a symlink below the root, and can only look, make a directory and rename. It cannot delete or overwrite. |
| Another account on the remote that can write in the backup tree | symlinks and files there, timed against the replay | Each directory is opened without following links and renames are made relative to the open directories; the kernel refuses to overwrite (Linux). |
| Someone who can put files in the remote login directory | `json.py` and the like, `PYTHON*` variables | Isolated mode. Nothing is written to the remote disk, so there is no temporary file to plant or to leave behind. |
| A broken or hostile remote | everything it sends back | The reply grammar of section 4. |
| Whoever writes the destination argument or the drive config | the host text | A user or host beginning with `-` is refused; ssh's arguments are a list with `--`. |
| The network | traffic | ssh, with the user's host-key checking untouched. |

Not defended: someone who already controls the local account, the remote
account or root on the remote (they hold the data); and a remote that
hangs, where irsync waits as rsync does.

## Testing

Each test below names the fault it would catch in its plan entry
(`test-design`), and each guard test is shown to fail with its guard
removed.

1. **The helper's rules on real temporary trees**, no mocks: every row of
   the outcome table and their order; a symlinked directory refused,
   including one swapped in after its parent was opened; no overwrite on
   the `RENAME_NOREPLACE` path and on the fallback (forced); the
   cross-filesystem check refusing before any rename, and leaving out a
   path behind a symlink; one bad path rejecting a whole request; a missing
   root; a tree deeper than the open-file limit.
2. **The four faults**, each as a test that fails on today's code.
3. **The wire format**, by running the loader and helper as a subprocess
   with crafted bytes: a request cut short at several points changes
   nothing; wrong counts and a missing end marker are `bad-request`; names
   with a newline, a quote and non-UTF-8 bytes come through.
4. **The reply parser**, on bytes a test writes: every line of the grammar;
   garbage; an over-long line; too many items; text before the first line;
   exit 127 and exit 255 without a first line; an old version in the first
   line. Each gives the exception and message of section 5, and escape
   sequences in the error output come out escaped.
5. **End to end through the stand-in ssh** (`remote_host`):
   - a renamed file and a renamed folder keep their inodes on the "remote"
     and rsync sends nothing;
   - a `--no-exclude` run lists what the helper reported;
   - with no `python3` on the stand-in's `PATH` the run exits 2 with
     message (a), and the backup and the snapshot are unchanged;
   - `--no-remote-helper` gives 0.2.0's lists, note, warning and refusal
     (today's `test_remote_destination.py` cases, under the flag);
   - a planted `json.py` in the directory the remote command starts in does
     not run;
   - a relative and a `~/` destination are looked at where rsync wrote
     them;
   - a no-change run starts no ssh at all.
6. **A host or user beginning with `-`** is refused before any process
   starts, for a source and for a destination.
7. **Python 3.9.** The suite runs the helper under the interpreter named by
   `IRSYNC_TEST_HELPER_PYTHON`, by default its own. A CI job installs 3.9
   and sets it; locally `pixi exec --spec "python=3.9.*"` supplies one. A test
   that needs no second interpreter parses the helper with
   `ast.parse(feature_version=(3, 9))`, which catches newer syntax though
   not newer library calls.
8. **Existing tests.** Those that assert behaviour keep their assertions.
   The few that patch the replay's internals (`replay._dev_of`,
   `os.rename`, `destination.os.lstat`) move their patch point to the
   helper.

`ruff`'s `UP` rules are turned off for `dest_helper.py`, since they rewrite
towards Python 3.12.

## Documentation

- Architecture doc: new decisions for the helper over ssh, for the one
  implementation and its rules, and for the refusal and its override;
  amendments to AD-9, AD-14, AD-16, AD-37 and AD-38; the module and test
  tables.
- `README.md`: the replay on a remote destination and what it needs there;
  `--no-remote-helper`; the Safety bullets; the structure.
- `--help`: the description's sentence about a remote destination, and the
  new flag.
- `PROGRESS.md`: the decisions, the gotchas this work teaches, and the open
  questions it settles or changes.
- Release 0.3.0, since a run can refuse where it did not before. Its notes
  say that the first run to a real remote is the first test against a real
  ssh server.

## Verified while designing

On scratch files only, 2026-11-27 and 2026-11-28, Linux, rsync 3.4.1,
OpenSSH 9.2:

- The loader runs through the repo's stand-in ssh and receives the helper
  and then bytes including NUL and newline, intact (Python 3.13 and 3.9.23).
- The fixed remote command runs unchanged as `<shell> -c <command>`, the way
  sshd starts it, under sh, bash, dash, zsh, fish and tcsh.
- Real Python 3.8, 3.7 and 3.6 answer the preamble with their version and
  exit with status 3, without running the helper.
- A directory opened with `O_PATH | O_DIRECTORY | O_NOFOLLOW` refuses a
  symlink, serves `lstat`, `mkdir`, `rename` and `renameat2` relative to it,
  and needs no read permission on the directory.
- The whole implementation was built once in a scratch clone while the plan
  was written: 757 tests passed and 4 skipped, with Python 3.13 and with
  3.9.23 playing the remote's `python3`.
- A planted `json.py` runs without `-I` and does not with it; `PYTHONPATH`
  and `PYTHONSTARTUP` are ignored with it.
- Opening a symlinked directory with `O_DIRECTORY | O_NOFOLLOW` fails; a
  rename relative to a directory opened before a symlink was swapped in
  lands in the real directory (3.13 and 3.9.23).
- `renameat2` with `RENAME_NOREPLACE` refuses an existing file and a
  dangling symlink; a plain rename replaces a file and an empty directory.
- A missing `python3` gives exit status 127 and "not found".
- `ssh -- -oProxyCommand=...` is refused by OpenSSH; without `--` the
  option is taken.
- rsync writes `host:rel dir/` under the directory the remote command
  starts in and `host:~/x/` under the home directory.
- A child started in its own session cannot open `/dev/tty`.
- `pixi exec` supplies a Python 3.9.23.
- Faults 3, 4 and 5, as described under Problem.

Not verified, because nothing here can run it:

- A real ssh server, a real network, and how ssh reports a connection lost
  mid-request.
- A remote login shell that prints text or changes directory at start-up,
  beyond what the stand-in plays.
- macOS, where the directory-relative calls and the fallback for no
  overwrite will first run in CI.
- A filesystem that lacks `RENAME_NOREPLACE` on Linux.
- What a key restricted to rsync (`rrsync`) answers.

## Out of scope

Recorded in `PROGRESS.md` under Open questions:

- The first-backup check for a remote destination, which is "not checked"
  today. It is the helper's next use and needs one read-only operation.
- A snapshot copy on the remote. It would give the helper the ability to
  write a file.
- An installed helper, for an ssh key locked to one command.
- A way to name the remote interpreter when it is not `python3`.
- One shared ssh connection per run. The user's own `ControlMaster` setting
  already gives it.
- A remote source, which stays rsync only.
- The two lines said to a remote destination under `--no-exclude`: with
  the helper such a run is checked like a local one, so they remain only
  under `--no-remote-helper`.

## Amended while planning (2026-11-28)

Writing the plan meant building the whole change once in a scratch clone.
It changed nothing the owner decided. It did sharpen this file:

- Fault 3 is reproduced, not only read in the code (Problem).
- Directories are opened as `O_PATH` handles on Linux, so a folder that can
  be searched but not listed keeps working (section 2, Walking).
- The cross-filesystem check leaves an entry it cannot examine to its step
  (section 2).
- Which failure gets which message is stated exactly: nothing at all on
  standard output is "the helper cannot run"; a line that breaks the
  grammar, text before the first line included, is "did not answer as the
  helper does"; a whole reply counts whatever ssh exits with afterwards
  (section 5).
- Of what a remote wrote to standard error, the last line is shown, not the
  last 200 bytes of all of it (section 4).
- zsh, fish and tcsh were run, and real Python 3.6 to 3.8 against the
  preamble (Verified while designing).

## Amended while implementing (2026-11-28)

Executing the plan turned up places where the code as built differs from
the text above. Each was decided by the session that executed the plan,
without the owner, and is listed here for the owner to confirm or reverse.
The text above is left as approved.

- **Which failure gets message (a)** (section 5, and "Amended while
  planning"): the code's rule is "no whole line on standard output, and an
  exit status other than 255", not "nothing at all on standard output". A
  key whose forced command is `rsync --server` answers with rsync's
  four-byte greeting, which is no line, and exits with status 2 (probed
  with rsync 3.4.1). Under the stricter wording it would get message (c),
  which blames a login banner and does not name `--no-remote-helper`.
- **A host that begins with `-`** (sections 3 and 7): the refusal reads
  the endpoint both ways it reaches ssh. rsync strips the brackets of a
  host such as `[::1]`, takes `rsync://` in any letter case for a URL and,
  given `-e`, runs ssh for the daemon forms too. The plan's check looked
  only before the first colon, so `[-oProxyCommand=...]:/x` and
  `rsync://-oProxyCommand=.../m` reached ssh as an option (reproduced with
  rsync 3.4.1 and a stand-in ssh that logs its arguments).
- **Daemon syntax** (section 2): `rsync://` counts in any letter case, as
  rsync reads it.
- **The reply grammar** (section 4): the number after `failed`, `xdev` and
  `root` has at most nine digits. A longer one reached `os.strerror` and
  raised `OverflowError`.
- **`REASON`** (section 5): two of the worded reasons are longer than
  quoted there: "an rsync daemon destination has no shell to run it in"
  and "its path begins with ~name, which the helper does not resolve".
- **The replay's warnings** (sections 2 and 6, "today's warning"): both
  are reworded. An outcome does not say which of a step's two paths runs
  through the symlink, and a remote path is relative, so they name the
  step's relative paths and the destination: "replay: OLD -> NEW runs
  through a symlink in the destination WHERE, skipping" and "replay:
  destination exists, skipping: NEW in WHERE".
- **Standard input** (section 3): only the preamble and the helper are
  preceded by their length. The request is read to the end of the input
  and checked by its counts and closing marker, as section 2 says.
- **Testing 1**, "a tree deeper than the open-file limit": the test builds
  50 levels and asserts that three descriptors at most are held, which is
  the property that makes any depth work.
- **Testing 5**, the planted `json.py`: the test plants `ctypes.py`, a
  module the helper does import, and runs at the wire level, not end to
  end.
- **Not served yet:** a host in brackets, whatever the address
  (`[::1]:/x`, `[2001:db8::1]:/x`, `user@[...]:/x`), is refused with message
  (a) and the reason "a host in brackets is not served by the helper yet",
  with no connection made: split at its first colon for the helper, such an
  endpoint names no host the helper could reach. rsync itself reaches such a
  host, and `--no-remote-helper` works. (Corrected after the final review:
  before, only an address beginning with `::` was refused, with the daemon
  reason, and `[2001:db8::1]:/x` started ssh for a host named `[2001`.)
  Recorded in `PROGRESS.md` under Open questions.
- **A replay step that fails** (sections 4 and 6, "the same exception as
  today"; found in the final review): an error at a step, a local rename's
  or a remote's `failed N`, is a refusal of its own, exit 2: `Refusing to
  continue: the replay failed at PATH (REASON). Renames already made stay,
  and the next run skips them; rsync has not run and the snapshot is
  unchanged.` `PATH` is the step's old and new paths, escaped, as `OLD ->
  NEW`; `REASON` is the error's text, worded locally. The orchestrator's
  outer handlers read `FileNotFoundError` and `NotADirectoryError` as a
  missing drive, so an `ALL` run skipped the drive with exit status 0 after
  a replay that stopped part-way, and any other errno was a traceback. For a
  local destination this replaces a traceback (a full or read-only backup),
  the generic "permission denied during the backup" refusal, and that
  missing-drive skip.
- **ssh that cannot be started** (not on `PATH`, or not executable) is an
  unreachable remote, with the reason "cannot start ssh: " and the system's
  text, so it gets message (b); section 5's table has no row for it. It used
  to escape as a bare `OSError`, which an `ALL` run took for a missing drive
  and skipped with exit status 0.
- **The cross-device refusal** (section 6, "as now"): it no longer shows the
  two device numbers, and it names the path as given below the destination,
  not resolved through symlinks as 0.2.0 did; the path is escaped, as are the
  names in the replay's warnings (AD-34). A remote destination has no local
  device numbers to show.
- **A local backup folder that can be searched but not read, on macOS**
  (section 6 lists the differences for a local destination; this is one
  more): without `O_PATH` the helper opens each directory for reading, so a
  look or a replay at a path below such a folder (mode 0311, say) refuses
  the run, where 0.2.0 renamed by path. Simulated on Linux by taking
  `O_PATH` away; not run on macOS. Recorded in `PROGRESS.md` under Open
  questions.
- **A look's mtime may have up to 28 digits** (section 4's grammar): a
  64-bit count of seconds in nanoseconds, as `lstat` gives a local
  destination, so a remote one answers the same file. The longest reply
  line is then 52 bytes, inside the 64-byte bound.

## Verified after implementation (2026-11-28)

On the branch as it stands after the final review's fixes and the fix below
(Linux, rsync 3.4.1, Python 3.13; every "remote" is this machine behind a
stand-in ssh):

- Each of twelve guards, removed in turn, made a test fail (`12 of 12 guards
  caught`): the walk's `O_NOFOLLOW`, the path check on a replay, both ways
  of not overwriting, the whole-request rule, isolated mode, `--` before the
  host, the refusal of a host beginning with `-`, the reply's line limit and
  its grammar, the escaping of what a remote wrote, and the readiness check
  before a move is listed. Seven more guards, for what was added while
  implementing, were removed in the same way and each made a test fail: the
  endpoint read as rsync reads it, the nine-digit bound on a reply's number,
  `rsync://` in any letter case, an ssh that cannot be started, a failed
  replay step, a host in brackets, and the step from a refused
  `RENAME_NOREPLACE` to looking first. The twelve were removed on the final
  tree; the seven one commit earlier (`8aeb5fc`), and the lines they guard
  are unchanged since.
- The suite passed with Python 3.9.23 as the remote's `python3`: 818 passed,
  4 skipped. This run was on the final tree (`0f79430`).
- Every row of section 7 has at least one passing test; the plan's Task 10
  lists them (14 of 14 passed).
- A security review of the source diff by a reviewer who did not write it
  found no Critical problem, one Important and six Minor. The Important one:
  when irsync was sent SIGTERM while the helper's ssh was running, that ssh
  was left behind, because only the rsync phase turned SIGTERM into an
  interrupt (AD-16). Fixed in commit `0f79430`, with a test that sends the
  signal to a real process and finds the stand-in gone; the reviewer then
  confirmed it. The Minor ones are left as they are and recorded in
  `PROGRESS.md`, five under Open questions and the fifth listed here under
  Gotchas: a host in brackets that holds an `@` is not refused; an endpoint
  with a stray `[` is a local path to rsync and a remote one to irsync;
  rsync lets the remote shell expand `*`, `?` and `[` in a remote root,
  which the helper takes literally; a remote that says nothing keeps irsync
  waiting, as section 7 accepts; a local process that holds ssh's standard
  error keeps `call` waiting; and ssh is started a moment before the bytes
  to send are built.

Still not verified, because nothing here can run it: a real ssh server and
network, macOS (the calls without `O_PATH`, the fallback as the only path),
a key restricted by `rrsync`, and the `helper-floor` CI job, which first
runs on a pull request or a push to `main`.
