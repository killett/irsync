# Replay Over SSH Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers-extended-cc:subagent-driven-development (recommended) or superpowers-extended-cc:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** irsync replays moves on a remote backup, and asks it what it holds, through a small helper it sends over ssh with each run. The same helper code does that work for a local backup, and a remote that cannot run it refuses the run.

**Architecture:** One standard-library-only file, `dest_helper.py`, holds every filesystem operation irsync performs on a backup: looking at paths and carrying out renames, with each directory opened relative to the one before and never through a symlink. `LocalDestination` calls it in the same process. `RemoteDestination` starts ssh with one constant remote command, sends the helper's source and one request on standard input (`remote.py`), and checks the reply against a fixed grammar. The orchestrator asks a remote destination whether it is ready before it lists any move, and refuses the run when it is not, unless `--no-remote-helper` is given.

**Tech Stack:** Python 3.12+ (the helper file alone must run on 3.9+), pytest with the real rsync and a stand-in `ssh`, ruff, mypy (strict), pixi, drivecfg, the OpenSSH client.

**Spec:** `docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md`. Read it first: the "sections", "faults" and messages "(a)", "(b)", "(c)" named below are its.

## Global Constraints

- **Branch.** Work on the branch `replay-over-ssh`, which already exists in `/workspace` and holds the design and this plan. No worktree: the pixi environment lives per checkout, and the owner chose a branch in place for this repo. Do not push and do not merge; integrating the branch is the owner's call.
- **Do not push before the fix ships.** The design file describes a weakness in the released 0.2.0 (fault 3) that this branch fixes. The repository is public. Pushing is the owner's decision in any case; do not offer it as a routine step.
- **One task = one commit.** Conventional Commits, imperative mood. Every commit message ends with the trailer `Co-Authored-By: Claude <noreply@anthropic.com>`.
- **Gate before every commit**, and commit only if both are green: `pixi run pre-commit run --all-files` (ruff, ruff-format, mypy, file hooks) and `pixi run test-cov`. The ruff hooks rewrite files: re-stage what they touch and run the gate again until it is clean.
- **Stage files by name** (`git add <path> ...`), never `git add -A` or `git add .`; check `git status --short` before each commit. Never stage the user's scratch files (`irsync-plan.txt`, `irsync-transcript.txt`, `univ_defs.py`, the reference scripts).
- **Never `git checkout <sha>` in the working tree.** To look at another commit use `git show <sha>:<path>` or `git diff <sha> -- <path>`.
- **Red, then green.** In each task write the tests first, run them, and see them fail for the reason the task states; then implement and see them pass. A test marked **guard** passes before the change by design (it pins behaviour that must not regress): say so in your report instead of forcing it red.
- **The code blocks are complete and were run.** Every code block and diff in this plan was produced by building the whole change once in a scratch clone on 2026-11-28 (Linux, rsync 3.4.1, Python 3.13, OpenSSH 9.2), one commit per task: after each task ruff, ruff-format and mypy were clean and the suite gave the count the task states, and the final tree also passed with a real Python 3.9.23 playing the remote's `python3`. Copy them exactly. If a count differs, or a test from this plan fails after its implementation is in, stop and find out why; do not weaken an assertion or reword a string to get to green.
- **Diffs are against the file as the previous task left it.** `git apply` accepts each one (save the block to a file outside the repository, or pipe it in); making the same edits by hand is equally fine. Line numbers in a hunk header are a guide only: find the place by the quoted lines. A blank context line has lost its one leading space in this document; `git apply` takes it as it is.
- **Every user-visible string is fixed.** The refusals (a), (b), (c), the unfinished-replay refusal, the help sentence and the flag's help text come from the spec and are asserted verbatim by tests. Do not reword one.
- **Tests state their purpose.** Each test opens with `# Behavior:` / `# Bug caught:` / `# Expected values:` comments, the repo's convention (the `test-design` skill). Keep them when copying.
- **`src/irsync/dest_helper.py` is sent to remote machines.** It uses the standard library only, imports nothing from irsync, and must run on Python 3.9: no `match`, no `zip(strict=...)`, no `X | Y` evaluated at run time. ruff's pyupgrade rules are switched off for it in Task 1; do not "modernise" it. It may open directories, `lstat`, `mkdir` and rename, and nothing else: a test in Task 4 pins the list of `os` calls it makes.
- **Baseline.** `pixi run test -q` on the branch before Task 1 ends with `519 passed, 1 skipped`. The one skip is the kernel inode-reuse test in `tests/test_diff.py`, which skips when the kernel does not hand the freed inode back within its budget. When it runs instead, the count reads one higher with one skip fewer: `519 passed, 1 skipped` and `520 passed` are the same result, and so on for every count in this plan. From Task 4 on, three more tests skip on a machine without zsh, fish and tcsh (one test per login shell).
- **What a local run cannot show.** There is no ssh server here: every "remote" is this machine behind a stand-in `ssh` (`tests/conftest.py`, `remote_host`). CI also runs on macOS, where four things first run and are not verified by this plan: the directory-relative calls without `O_PATH`, the look-then-rename fallback as the only path, the errno a symlinked directory gives (`ELOOP` is expected and handled), and the zsh and tcsh cases of the login-shell test. The `helper-floor` CI job of Task 8 first runs when the branch is pushed. If CI disagrees on any of these, report it; do not patch around it.
- **Out of scope.** No version bump and no release (0.3.0 is the owner's step, after a merge). No first-backup check for a remote destination, no snapshot copy on the remote, no installed helper: each is recorded in `PROGRESS.md` under Open questions.
- **Running irsync by hand:** `PYTHONPATH=/workspace/src pixi run python -m irsync ...`.

**User decisions (already made):**
- The request: "design the replay over ssh. Make sure it's secure."
- The remote: "Linux box I control" (a server or second machine with a normal shell login and `python3`).
- When the helper cannot run: "Refuse, with an override (Recommended)".
- Scope: "Replay and look only (Recommended)".
- Approach: "I'm having trouble choosing between 1 and 2. I want a robust and flexible system with minimal technical debt." Then "yes" to sending the helper each run, built as one self-contained file whose reply opens with a version, so that an installed helper can be added later.
- Design parts 1 to 3: "y", "y", "looks right".
- The written spec: "approved".

---

## File Structure

| File | Task | Responsibility |
|---|---|---|
| `src/irsync/dest_helper.py` (create, extend) | 1, 2, 4 | Every filesystem operation on a backup: `look`, `run_steps`, and `serve` for one request on standard input. Standard library only, Python 3.9. |
| `src/irsync/replay.py` (rewrite) | 3 | The planning, which is pure: `plan_replay`, `tally`; `apply_moves` for a local root. |
| `src/irsync/destination.py` (modify) | 3, 6 | `LocalDestination` through the helper; `RemoteDestination`; `ready()` on the interface. |
| `src/irsync/remote.py` (create, extend) | 4, 6 | The remote command, what is sent to it, the reply grammar, and `call`, which runs ssh once. |
| `src/irsync/ssh.py` (create) | 5 | The one ssh command line, for rsync's `-e` and for the helper. |
| `src/irsync/paths.py`, `options.py`, `rsync_runner.py` (modify) | 5 | `split_remote`, `check_remote`; a host that reads as an option refused; `-e` from `ssh.py`. |
| `src/irsync/backup.py`, `cli.py` (modify) | 7 | The destination for a remote endpoint, the readiness check, the refusals, `--no-remote-helper`. |
| `pyproject.toml` (modify) | 1 | ruff's pyupgrade rules off for the helper. |
| `.github/workflows/test.yml` (modify) | 8 | The `helper-floor` job: the suite with a Python 3.9 as the remote's interpreter. |
| `tests/test_dest_helper.py` (create, extend) | 1, 2 | The helper's rules on real trees. |
| `tests/test_helper_wire.py` (create) | 4 | The helper as a remote runs it: a real interpreter, crafted bytes. |
| `tests/test_remote.py` (create) | 6 | The ssh command, the reply grammar, fake remotes. |
| `tests/test_ssh.py` (create) | 5 | `ssh_program`, `rsync_rsh`. |
| `tests/test_replay.py`, `test_destination.py`, `test_integration.py`, `test_backup.py` (modify) | 3, 6 | The plan and the tally; the four faults; local and remote destinations. |
| `tests/test_paths.py`, `test_options.py` (modify) | 5 | `split_remote`, `check_remote`, endpoints refused. |
| `tests/test_remote_destination.py`, `test_cli.py` (modify) | 5, 7 | End to end through the stand-in ssh; the flag and the help text. |
| `tests/conftest.py` (modify) | 4, 6, 7 | `HELPER_PYTHON`, `remote_python`, `ssh_calls`, the `no_remote_helper` default. |
| `docs/design/irsync-architecture.md`, `README.md`, `PROGRESS.md`, the spec (modify) | 9, 10 | AD-39 to AD-41 and what they amend; the security gate's results. |

The tasks run in order: each diff is against the tree the task before it left.

---
### Task 1: The helper looks at a backup

**Goal:** Add `irsync.dest_helper.look`, which reports what a backup root holds at given paths without ever following a symlinked directory, as a standard-library-only file that runs on Python 3.9.

**Files:**
- Create: `src/irsync/dest_helper.py`
- Create: `tests/test_dest_helper.py`
- Modify: `pyproject.toml`

**Acceptance Criteria:**
- [ ] `look(root, paths)` yields one answer per path in the order asked: `(type, size, mtime_ns)` from `lstat`, or None when the path is absent
- [ ] a path behind a symlinked directory below the root is absent at any depth, while a symlink on the way to the root is followed
- [ ] a path that is empty, absolute, or has an empty, `.` or `..` component raises `BadRequest` before anything is opened
- [ ] no paths means no filesystem access; a missing folder is tried once however many paths lie below it; three descriptors at most are held and none is left open
- [ ] `pixi run test -q tests/test_dest_helper.py` ends with `29 passed`
- [ ] `pixi run test -q` ends with `548 passed, 1 skipped`

**Verify:** `pixi run test -q tests/test_dest_helper.py` → `29 passed`

**Steps:**

- [ ] **Step 1: Write the failing tests**

Create `tests/test_dest_helper.py`:

```python
"""dest_helper: what irsync does on a backup, on real trees."""

import errno
import os
from pathlib import Path

import pytest

from irsync import dest_helper
from irsync.dest_helper import BadRequest, Failed, look

_T = 1_700_000_000_123_456_789

_NOT_ROOT = pytest.mark.skipif(
    os.geteuid() == 0, reason="root ignores directory permissions"
)


def _file(path: Path, content: bytes = b"data", mtime_ns: int = _T) -> Path:
    """Create ``path`` holding ``content`` with a known mtime."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


def _look(root: Path, *paths: str) -> list:
    """Ask the helper about ``paths`` under ``root``; return its answers."""
    return list(look(os.fsencode(root), [os.fsencode(p) for p in paths]))


def _no_access(*_args, **_kwargs):
    raise AssertionError("the backup was accessed")


class _Recorder:
    """Record every name the helper opens or examines relative to a directory."""

    def __init__(self, monkeypatch):
        self.names: list[bytes] = []
        real_open, real_stat = os.open, os.stat

        def recording_open(path, flags, mode=0o777, *, dir_fd=None):
            if dir_fd is not None:
                self.names.append(path)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        def recording_stat(path, *, dir_fd=None, follow_symlinks=True):
            if dir_fd is not None:
                self.names.append(path)
            return real_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

        monkeypatch.setattr(dest_helper.os, "open", recording_open)
        monkeypatch.setattr(dest_helper.os, "stat", recording_stat)


class _Descriptors:
    """Track the descriptors the helper holds: which are open, and the most at once."""

    def __init__(self, monkeypatch):
        self.live: set[int] = set()
        self.peak = 0
        real_close = os.close

        def tracking(real):
            def opener(*args, **kwargs):
                fd = real(*args, **kwargs)
                self.live.add(fd)
                self.peak = max(self.peak, len(self.live))
                return fd

            return opener

        def closing(fd):
            self.live.discard(fd)
            real_close(fd)

        monkeypatch.setattr(dest_helper.os, "open", tracking(os.open))
        monkeypatch.setattr(dest_helper.os, "dup", tracking(os.dup))
        monkeypatch.setattr(dest_helper.os, "close", closing)


class TestLook:
    def test_answers_come_in_the_order_asked(self, tmp_path):
        # Behavior: one answer per path, in the order of the request, each
        # the entry's own type, size and mtime.
        # Bug caught: a reply identifies an item by its position alone, so
        # answers given in sorted order would be attached to the wrong
        # paths; stat instead of lstat would report the symlink as the file
        # it points to.
        # Expected values: the 5-byte content and the mtime set by hand; a
        # FIFO stands for every entry that is none of the three types.
        _file(tmp_path / "f.bin", b"12345")
        (tmp_path / "d").mkdir()
        os.symlink("f.bin", tmp_path / "link")
        os.mkfifo(tmp_path / "pipe")

        answers = _look(tmp_path, "pipe", "f.bin", "nope", "link", "d")

        assert [a and a[0] for a in answers] == ["o", "f", None, "l", "d"]
        assert answers[1] == ("f", 5, _T)

    def test_nothing_there_is_an_answer(self, tmp_path):
        # Behavior: a missing path, a path under a missing folder, and a
        # path under a regular file are all absent.
        # Bug caught: letting ENOENT or ENOTDIR escape would refuse a run
        # over a backup that never received a folder.
        _file(tmp_path / "plain.txt")

        assert _look(tmp_path, "gone.txt", "gone/deep/file.txt", "plain.txt/child") == [
            None,
            None,
            None,
        ]

    @pytest.mark.parametrize("kind", ["missing", "a file"])
    def test_a_root_that_is_no_directory_holds_nothing(self, tmp_path, kind):
        # Behavior: a root that does not exist yet, or is not a directory,
        # holds nothing.
        # Bug caught: raising for a destination rsync is about to create.
        root = tmp_path / "root"
        if kind == "a file":
            root.write_text("not a directory")

        assert _look(root, "a", "b/c") == [None, None]

    def test_a_symlinked_folder_below_the_root_is_not_followed(self, tmp_path):
        # Behavior: a path that runs through a symlinked folder is absent,
        # at any depth; the symlink itself is reported as a symlink.
        # Bug caught: following the link would report a file outside the
        # backup as held there. link/sub catches a check of the immediate
        # parent alone, since "sub" is a real folder behind the link.
        # Expected values: both victims exist through the link, so only
        # "not followed" explains None.
        root = tmp_path / "backup"
        root.mkdir()
        outside = tmp_path / "outside"
        _file(outside / "victim.txt")
        _file(outside / "sub" / "victim.txt")
        os.symlink(outside, root / "link")
        assert (root / "link" / "sub" / "victim.txt").is_file()

        answers = _look(root, "link/victim.txt", "link/sub/victim.txt", "link")

        assert answers[:2] == [None, None]
        assert answers[2] is not None and answers[2][0] == "l"

    def test_a_symlink_on_the_way_to_the_root_is_followed(self, tmp_path):
        # Behavior: the root may be reached through a symlink (a symlinked
        # mount point).
        # Bug caught: refusing links in the root's own path would make every
        # file on such a backup look absent.
        real = tmp_path / "real-backup"
        _file(real / "f.bin", b"12345")
        os.symlink(real, tmp_path / "mount")

        assert _look(tmp_path / "mount", "f.bin") == [("f", 5, _T)]

    @_NOT_ROOT
    def test_a_folder_that_cannot_be_searched_fails_at_the_path_asked(self, tmp_path):
        # Behavior: a permission error is a failure, at the position of the
        # path that was asked about; the answers before it were given.
        # Bug caught: counting it as absent would list the backup's files
        # as created on the strength of an error; a wrong position would
        # name the wrong path in the refusal.
        # Expected values: position 1, the second path asked.
        _file(tmp_path / "ok.txt")
        locked = tmp_path / "locked"
        _file(locked / "f.bin")
        locked.chmod(0)
        answers = []
        try:
            with pytest.raises(Failed) as excinfo:
                for answer in look(os.fsencode(tmp_path), [b"ok.txt", b"locked/f.bin"]):
                    answers.append(answer)
        finally:
            locked.chmod(0o755)

        assert answers == [("f", 4, _T)]
        assert excinfo.value.index == 1
        assert excinfo.value.error.errno == errno.EACCES

    @_NOT_ROOT
    def test_a_folder_that_cannot_be_entered_fails_and_leaves_nothing_open(
        self, tmp_path, monkeypatch
    ):
        # Behavior: when a folder on the way cannot be entered for a reason
        # other than its absence, the look fails at the path asked about,
        # with every descriptor closed again.
        # Bug caught: counting the path as absent, on the strength of an
        # error; or leaving the walk's descriptor open when it raises.
        # Expected values: "sub" lies in a folder without search
        # permission, so entering it is EACCES; position 0.
        _file(tmp_path / "locked" / "sub" / "f.bin")
        (tmp_path / "locked").chmod(0)
        descriptors = _Descriptors(monkeypatch)
        try:
            with pytest.raises(Failed) as excinfo:
                _look(tmp_path, "locked/sub/f.bin")
        finally:
            (tmp_path / "locked").chmod(0o755)

        assert (excinfo.value.index, excinfo.value.error.errno) == (0, errno.EACCES)
        assert descriptors.live == set()

    @_NOT_ROOT
    def test_a_root_that_cannot_be_opened_is_not_an_empty_root(self, tmp_path):
        # Behavior: a root that exists but cannot be reached is an error of
        # its own, raised before any answer.
        # Bug caught: answering "absent" for every path under it would list
        # a whole backup as created.
        (tmp_path / "locked" / "root").mkdir(parents=True)
        (tmp_path / "locked").chmod(0)
        try:
            with pytest.raises(dest_helper.RootUnusable) as excinfo:
                _look(tmp_path / "locked" / "root", "a")
        finally:
            (tmp_path / "locked").chmod(0o755)

        assert excinfo.value.error.errno == errno.EACCES

    @_NOT_ROOT
    @pytest.mark.skipif(not hasattr(os, "O_PATH"), reason="needs O_PATH")
    def test_a_folder_that_can_be_searched_but_not_listed_is_looked_into(
        self, tmp_path
    ):
        # Behavior: a d--x--x--x folder is looked into, as a path lookup
        # would.
        # Bug caught: opening each directory for reading needs a permission
        # that lstat by path never needed, so a backup holding such a
        # folder would refuse every run that asks about it.
        _file(tmp_path / "xonly" / "sub" / "f.bin", b"12345")
        (tmp_path / "xonly").chmod(0o111)
        try:
            answers = _look(tmp_path, "xonly/sub/f.bin")
        finally:
            (tmp_path / "xonly").chmod(0o755)

        assert answers == [("f", 5, _T)]

    @pytest.mark.parametrize(
        "bad", [b"", b"/abs", b"a//b", b"a/../b", b"../a", b"./a", b"a/", b"a/."]
    )
    def test_a_bad_path_rejects_the_request_before_anything_is_examined(
        self, tmp_path, monkeypatch, bad
    ):
        # Behavior: an absolute path, or one with an empty, "." or ".."
        # component, rejects the whole request untouched, wherever it sits.
        # Bug caught: "../a" would be examined outside the backup; checking
        # paths one at a time would answer the good ones first.
        _file(tmp_path / "good")
        monkeypatch.setattr(dest_helper.os, "open", _no_access)

        with pytest.raises(BadRequest):
            list(look(os.fsencode(tmp_path), [b"good", bad]))

    def test_no_paths_means_no_access(self, tmp_path, monkeypatch):
        # Behavior: asking about nothing touches nothing.
        # Bug caught: opening the root first would wake the backup drive on
        # a run that has nothing to ask (AD-2).
        monkeypatch.setattr(dest_helper.os, "open", _no_access)

        assert list(look(os.fsencode(tmp_path), [])) == []

    def test_a_missing_folder_costs_one_lookup_whatever_lies_below(
        self, tmp_path, monkeypatch
    ):
        # Behavior: once a folder is known to be missing, nothing below it
        # is examined.
        # Bug caught: one lookup per row would examine every file of a
        # folder the backup does not have, on a first --no-exclude run over
        # a large cache tree.
        # Expected values: only "gone" itself is tried.
        recorder = _Recorder(monkeypatch)

        answers = _look(tmp_path, "gone/a", "gone/b", "gone/sub/deep/c")

        assert answers == [None, None, None]
        assert recorder.names == [b"gone"]

    def test_paths_in_one_folder_walk_to_it_once(self, tmp_path, monkeypatch):
        # Behavior: consecutive paths in the same folder share one walk.
        # Bug caught: walking from the root again for every path costs the
        # folder's depth in opens per file.
        # Expected values: "d" and "e" opened once each, then one lstat per
        # file.
        for name in ("a", "b", "c"):
            _file(tmp_path / "d" / "e" / name)
        recorder = _Recorder(monkeypatch)

        answers = _look(tmp_path, "d/e/a", "d/e/b", "d/e/c")

        assert [a and a[0] for a in answers] == ["f", "f", "f"]
        assert recorder.names == [b"d", b"e", b"a", b"b", b"c"]

    def test_a_deep_path_holds_three_descriptors_at_most(self, tmp_path, monkeypatch):
        # Behavior: the walk holds the root, the directory it is in, and
        # for a moment the next one, however deep the path.
        # Bug caught: one descriptor per level runs out of descriptors on a
        # deep tree (the default limit is 1024).
        # Expected values: 50 levels, 3 descriptors.
        deep = "/".join(["d"] * 50)
        _file(tmp_path / deep / "f.bin", b"12345")
        descriptors = _Descriptors(monkeypatch)

        answers = _look(tmp_path, f"{deep}/f.bin")

        assert answers == [("f", 5, _T)]
        assert descriptors.peak == 3
        assert descriptors.live == set()

    @pytest.mark.parametrize(
        "paths",
        [
            ["d/f.bin"],
            ["gone/f.bin"],
            ["d/gone/f.bin"],
            ["link/f.bin"],
            ["file/f.bin"],
            ["d/f.bin", "e/f.bin"],
        ],
    )
    def test_every_descriptor_is_closed_again(self, tmp_path, monkeypatch, paths):
        # Behavior: whatever stops a walk, and however many folders are
        # visited, nothing stays open afterwards.
        # Bug caught: a walk that ends at a missing or symlinked folder
        # returned without closing the directory it had reached, and moving
        # on to the next folder left the previous one open: one leak per
        # folder, on a request that names a million paths.
        _file(tmp_path / "d" / "f.bin")
        _file(tmp_path / "e" / "f.bin")
        _file(tmp_path / "file")
        os.symlink("d", tmp_path / "link")
        descriptors = _Descriptors(monkeypatch)

        _look(tmp_path, *paths)

        assert descriptors.live == set()

    def test_names_are_bytes(self, tmp_path):
        # Behavior: a name with a newline, a quote, or bytes that are not
        # UTF-8 is looked at like any other.
        # Bug caught: decoding names with the locale's encoding fails on a
        # remote whose locale is not the source's.
        names = [b"new\nline", b"it's", b"caf\xe9"]
        root = os.fsencode(tmp_path)
        try:
            for name in names:
                with open(os.path.join(root, name), "wb") as f:
                    f.write(b"12345")
        except OSError as e:
            pytest.skip(f"this filesystem refuses the name: {e}")

        answers = list(look(root, names))

        assert [a and a[:2] for a in answers] == [("f", 5)] * 3
```

- [ ] **Step 2: Run them and see them fail**

Run: `pixi run test -q tests/test_dest_helper.py`
Expected: an error during collection, `ImportError: cannot import name 'dest_helper' from 'irsync'`. The module does not exist yet.

- [ ] **Step 3: Switch pyupgrade off for the helper**

Change `pyproject.toml`:

```diff
diff --git a/pyproject.toml b/pyproject.toml
index 00425c5..42b162c 100644
--- a/pyproject.toml
+++ b/pyproject.toml
@@ -74,6 +74,9 @@ ignore = [

 [tool.ruff.lint.per-file-ignores]
 "tests/**" = ["ANN", "D", "S"]  # Otherwise Claude would either over-annotate every test or fight ruff constantly.
+# Sent to a remote backup and run there on Python 3.9 or later (see the
+# module's docstring), so pyupgrade must not rewrite it towards 3.12.
+"src/irsync/dest_helper.py" = ["UP"]

 [tool.ruff.lint.pydocstyle]
 convention = "google"
```

Without this, ruff rewrites the helper towards Python 3.12 and it stops running on the remotes it is sent to.

- [ ] **Step 4: Write the helper**

Create `src/irsync/dest_helper.py`:

```python
"""What irsync does on a backup: look at paths, and carry out renames.

This one file holds every filesystem operation irsync performs on a backup.
A local destination calls its functions in the same process. For a remote
destination irsync sends this file's own source over ssh and runs it there
(see :mod:`irsync.remote`). So it has to stand alone:

- standard library only, and nothing imported from irsync;
- it runs on Python 3.9, the oldest a remote may have, though the rest of
  irsync needs 3.12 (ruff's pyupgrade rules are off for this file);
- paths are bytes, as the filesystem has them, so nothing depends on the
  remote's locale.

The rules (2026-11-28 design, section 2). Below the root it opens
directories, examines entries, creates directories and renames. It has no
code that deletes, that opens a file, or that writes one. It never hands the
kernel a path of several components below the root: each directory is
opened relative to the one before, with ``O_NOFOLLOW``, so a symlinked
directory is never followed, not even one put in place a moment after it
was examined.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Iterator, Sequence

_DIR_FLAGS: int = os.O_DIRECTORY | os.O_CLOEXEC | getattr(os, "O_PATH", os.O_RDONLY)
"""How a directory is opened: as a handle to walk through, never to list.

``O_PATH`` (Linux) needs no read permission on the directory, as looking a
path up needs none. Elsewhere a read-only open stands in.
"""

_NOT_A_REAL_DIRECTORY = frozenset({errno.ENOTDIR, errno.ELOOP, errno.EMLINK})
"""What ``O_DIRECTORY | O_NOFOLLOW`` fails with on a symlink or a
non-directory: ``ENOTDIR`` on Linux, ``ELOOP`` on macOS, ``EMLINK`` on
FreeBSD."""


class BadRequest(Exception):
    """A path in a request is not a plain relative path; nothing was touched."""


class RootUnusable(Exception):
    """The root cannot be opened, for a reason other than its absence.

    Attributes:
        error: The operating system's error.
    """

    def __init__(self, error: OSError) -> None:
        """Keep the operating system's error."""
        super().__init__(str(error))
        self.error = error


class Failed(Exception):
    """One item of a request could not be done; the items before it were.

    Attributes:
        index: The position of the item in the request.
        error: The operating system's error.
    """

    def __init__(self, index: int, error: OSError) -> None:
        """Keep the item's position and the operating system's error."""
        super().__init__(f"item {index}: {error}")
        self.index = index
        self.error = error


def type_of(mode: int) -> str:
    """Classify an ``lstat`` mode as a snapshot row type tag.

    Args:
        mode: ``st_mode`` of an entry, from ``lstat``.

    Returns:
        ``"l"`` for a symlink, ``"d"`` for a directory, ``"f"`` for a regular
        file, ``"o"`` for anything else.
    """
    if stat.S_ISLNK(mode):
        return "l"
    if stat.S_ISDIR(mode):
        return "d"
    if stat.S_ISREG(mode):
        return "f"
    return "o"


def _check_path(path: bytes) -> None:
    """Raise :class:`BadRequest` unless ``path`` is a plain relative path."""
    if b"\0" in path or any(part in (b"", b".", b"..") for part in path.split(b"/")):
        raise BadRequest(repr(path))


def _open_root(root: bytes) -> int | None:
    """Open the root, following a symlink on the way to it.

    Returns:
        A descriptor the caller closes, or None when the root does not
        exist or is not a directory: such a root holds nothing.

    Raises:
        RootUnusable: If it cannot be opened for any other reason.
    """
    try:
        return os.open(root, _DIR_FLAGS)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as e:
        raise RootUnusable(e) from e


def _why_not_a_directory(dir_fd: int, name: bytes) -> str:
    """Say why ``name`` in ``dir_fd`` could not be entered: see :func:`_descend`."""
    try:
        mode = os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode
    except OSError:
        return "missing"
    return "symlink" if stat.S_ISLNK(mode) else "blocked"


def _descend(root_fd: int, parts: Sequence[bytes]) -> tuple[int, int, str]:
    """Walk from the root towards the directory ``parts`` name, as far as it goes.

    Each component is opened relative to the one before it and without
    following a symlink, so the kernel refuses a link wherever it sits and
    whenever it was put there. One descriptor is held at a time, however
    deep the path.

    Args:
        root_fd: A descriptor for the root.
        parts: The components below the root; empty for the root itself.

    Returns:
        ``(fd, depth, why)``. ``fd`` is a descriptor for the deepest
        directory reached, which the caller closes. ``depth`` is how many
        components were entered. ``why`` is empty when all of them were;
        otherwise it says what stopped the walk at ``parts[depth]``:
        ``"missing"`` when nothing is there, ``"symlink"`` when it is a
        symlink, ``"blocked"`` when it is anything else that is not a
        directory.

    Raises:
        OSError: If a component cannot be opened for any other reason.
    """
    fd = os.dup(root_fd)
    try:
        for depth, name in enumerate(parts):
            try:
                below = os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                return fd, depth, "missing"
            except OSError as e:
                if e.errno not in _NOT_A_REAL_DIRECTORY:
                    raise
                return fd, depth, _why_not_a_directory(fd, name)
            os.close(fd)
            fd = below
    except BaseException:
        os.close(fd)
        raise
    return fd, len(parts), ""


def _below_any(directory: bytes, known: set[bytes]) -> bool:
    """Tell whether ``directory`` is one of ``known`` or lies below one."""
    if not known:
        return False
    end = 0
    while True:
        end = directory.find(b"/", end)
        if (directory if end < 0 else directory[:end]) in known:
            return True
        if end < 0:
            return False
        end += 1


def look(root: bytes, paths: Sequence[bytes]) -> Iterator[tuple[str, int, int] | None]:
    """Report what the root holds at each path, in the order asked.

    A path is absent when nothing is there, when one of its parents is
    missing, or when one of its parents is not a real directory: a
    symlinked one is never followed. A directory found missing or not real
    is remembered, so nothing below it is examined again; callers that sort
    their paths also get one walk per directory.

    Nothing is touched until the first answer is asked for, and nothing at
    all when there are no paths.

    Args:
        root: The backup root.
        paths: Paths relative to the root, with ``/`` between components.

    Yields:
        Per path, ``(type, size, mtime_ns)`` as ``lstat`` reports them, with
        the type as :func:`type_of` tags it, or None when it is absent.

    Raises:
        BadRequest: If a path is empty, absolute, or has an empty, ``.`` or
            ``..`` component; raised before anything is examined.
        RootUnusable: If the root cannot be opened for a reason other than
            its absence.
        Failed: If a path cannot be examined for a reason other than its
            absence.
    """
    for path in paths:
        _check_path(path)
    if not paths:
        return
    root_fd = _open_root(root)
    if root_fd is None:
        for _ in paths:
            yield None
        return
    not_real: set[bytes] = set()
    held: tuple[bytes, int] | None = None
    try:
        for index, path in enumerate(paths):
            parent, _, name = path.rpartition(b"/")
            if held is None or held[0] != parent:
                if held is not None:
                    os.close(held[1])
                    held = None
                if _below_any(parent, not_real):
                    yield None
                    continue
                parts = parent.split(b"/") if parent else []
                try:
                    fd, depth, why = _descend(root_fd, parts)
                except OSError as e:
                    raise Failed(index, e) from e
                if why:
                    os.close(fd)
                    not_real.add(b"/".join(parts[: depth + 1]))
                    yield None
                    continue
                held = (parent, fd)
            try:
                st = os.stat(name, dir_fd=held[1], follow_symlinks=False)
            except (FileNotFoundError, NotADirectoryError):
                yield None
                continue
            except OSError as e:
                raise Failed(index, e) from e
            yield (type_of(st.st_mode), st.st_size, st.st_mtime_ns)
    finally:
        if held is not None:
            os.close(held[1])
        os.close(root_fd)
```

Three things here are deliberate:

- `_DIR_FLAGS` uses `O_PATH` where the platform has it. A plain `O_RDONLY` needs read permission on each directory, which looking a path up never needed; `test_a_folder_that_can_be_searched_but_not_listed_is_looked_into` fails with it.
- `_descend` holds one descriptor besides the root's and returns how far it got, so `look` can remember the first folder that is missing or not real.
- `look` is a generator. Nothing is opened until the first answer is asked for, and a `Failed` raised part-way leaves the answers before it with the caller.

- [ ] **Step 5: Run the tests and see them pass**

Run: `pixi run test -q tests/test_dest_helper.py`
Expected: `29 passed`.

Run: `pixi run test -q`
Expected: `548 passed, 1 skipped`.

- [ ] **Step 6: Gate, then commit**

Run: `pixi run pre-commit run --all-files`
Expected: every hook `Passed`. If ruff or ruff-format changed a file, stage it again and rerun.

Run: `pixi run test-cov`
Expected: ends with `548 passed, 1 skipped` (see the Baseline constraint for the one-higher form).

```bash
git add pyproject.toml \
  src/irsync/dest_helper.py \
  tests/test_dest_helper.py
git status --short
git commit -m "feat: add the helper that looks at a backup without following symlinks

Co-Authored-By: Claude <noreply@anthropic.com>"
```

`git status --short` must list exactly the files above as staged and nothing else staged.

**Guards checked on 2026-11-28** (each removal made the named test fail): `O_NOFOLLOW` in `_descend` (`test_a_symlinked_folder_below_the_root_is_not_followed`); the `_check_path` loop (`test_a_bad_path_rejects_the_request_before_anything_is_examined`); `not_real.add(...)` (`test_a_missing_folder_costs_one_lookup_whatever_lies_below`); `O_PATH` replaced by `O_RDONLY` (`test_a_folder_that_can_be_searched_but_not_listed_is_looked_into`); `follow_symlinks=False` in `look` (`test_answers_come_in_the_order_asked`); `if not paths: return` (`test_no_paths_means_no_access`); the held-directory reuse (`test_paths_in_one_folder_walk_to_it_once`); the `os.close` calls of the walk and of `look` (`test_a_deep_path_holds_three_descriptors_at_most`, `test_every_descriptor_is_closed_again`).

---

### Task 2: The helper carries out renames

**Goal:** Add `irsync.dest_helper.run_steps`, which carries out an ordered list of renames below a root, replaces nothing, never follows a symlinked directory even one put in place after it was examined, and refuses before the first rename when a path is on another filesystem.

**Files:**
- Modify: `src/irsync/dest_helper.py`
- Modify: `tests/test_dest_helper.py`

**Acceptance Criteria:**
- [ ] `run_steps(root, checks, steps)` yields one of `moved`, `missing`, `exists`, `symlink` per step, the first that applies in the order symlink, missing, exists
- [ ] nothing is overwritten: with `renameat2(RENAME_NOREPLACE)` a file created at the new name at the last moment survives, and with the fallback forced an existing name is left alone
- [ ] a symlink put in place of the new parent after it was opened, or where a parent is being created, is not followed
- [ ] a path in `checks` that is on another filesystem raises `CrossDevice` with its position before any rename; a symlink counts as where it lies; nothing behind a symlinked directory is checked
- [ ] one bad path among the steps or the checks raises `BadRequest` with nothing renamed; a failing step raises `Failed` at its position with the earlier renames kept
- [ ] `pixi run test -q tests/test_dest_helper.py` ends with `81 passed`
- [ ] `pixi run test -q` ends with `600 passed, 1 skipped`

**Verify:** `pixi run test -q tests/test_dest_helper.py` → `81 passed`

**Steps:**

- [ ] **Step 1: Write the failing tests**

Change `tests/test_dest_helper.py`:

```diff
diff --git a/tests/test_dest_helper.py b/tests/test_dest_helper.py
index 024848b..130e149 100644
--- a/tests/test_dest_helper.py
+++ b/tests/test_dest_helper.py
@@ -7,7 +7,7 @@ from pathlib import Path
 import pytest

 from irsync import dest_helper
-from irsync.dest_helper import BadRequest, Failed, look
+from irsync.dest_helper import BadRequest, CrossDevice, Failed, look, run_steps

 _T = 1_700_000_000_123_456_789

@@ -29,6 +29,17 @@ def _look(root: Path, *paths: str) -> list:
     return list(look(os.fsencode(root), [os.fsencode(p) for p in paths]))


+def _steps(root: Path, *steps: tuple[str, str], checks: tuple[str, ...] = ()) -> list:
+    """Have the helper carry out ``steps`` under ``root``; return the outcomes."""
+    return list(
+        run_steps(
+            os.fsencode(root),
+            [os.fsencode(p) for p in checks],
+            [(os.fsencode(old), os.fsencode(new)) for old, new in steps],
+        )
+    )
+
+
 def _no_access(*_args, **_kwargs):
     raise AssertionError("the backup was accessed")

@@ -354,3 +365,469 @@ class TestLook:
         answers = list(look(root, names))

         assert [a and a[:2] for a in answers] == [("f", 5)] * 3
+
+
+def _backup_with_a_link_out(tmp_path: Path) -> tuple[Path, Path]:
+    """Return (root, outside), with root/link a symlink to ../outside."""
+    root, outside = tmp_path / "backup", tmp_path / "outside"
+    root.mkdir()
+    outside.mkdir()
+    os.symlink("../outside", root / "link")
+    return root, outside
+
+
+@pytest.fixture(params=["kernel", "fallback"])
+def no_overwrite(request, monkeypatch):
+    """Run a test on both ways of not overwriting: renameat2, and look-then-rename."""
+    if request.param == "kernel":
+        if dest_helper._noreplace_rename() is None:
+            pytest.skip("no renameat2 on this platform")
+    else:
+        monkeypatch.setattr(dest_helper, "_noreplace_rename", lambda: None)
+    return request.param
+
+
+class TestSteps:
+    def test_a_file_is_renamed_and_missing_parents_are_created(
+        self, tmp_path, no_overwrite
+    ):
+        # Behavior: the entry itself moves (same inode), into parents that
+        # are created on the way.
+        # Bug caught: a copy would get a new inode; a rename without the
+        # parents would fail with ENOENT.
+        ino = _file(tmp_path / "a.txt", b"12345").stat().st_ino
+
+        assert _steps(tmp_path, ("a.txt", "deep/nested/b.txt")) == ["moved"]
+
+        moved = tmp_path / "deep" / "nested" / "b.txt"
+        assert (moved.stat().st_ino, moved.read_bytes()) == (ino, b"12345")
+        assert not (tmp_path / "a.txt").exists()
+
+    def test_steps_run_in_order_each_on_what_the_last_one_left(self, tmp_path):
+        # Behavior: a directory is renamed with its contents, and a later
+        # step finds a file at its new place.
+        # Bug caught: carrying the steps out in any other order, or against
+        # the tree as it was at the start, would miss new/f.txt.
+        _file(tmp_path / "old" / "f.txt", b"hi")
+
+        outcomes = _steps(tmp_path, ("old", "new"), ("new/f.txt", "new/g.txt"))
+
+        assert outcomes == ["moved", "moved"]
+        assert (tmp_path / "new" / "g.txt").read_bytes() == b"hi"
+        assert not (tmp_path / "old").exists()
+
+    @pytest.mark.parametrize(
+        "old", ["gone.txt", "gone/f.txt", "plain.txt/f.txt"], ids=str
+    )
+    def test_a_source_that_is_not_there_is_missing_and_creates_nothing(
+        self, tmp_path, no_overwrite, old
+    ):
+        # Behavior: when the old path, or a folder on the way to it, is not
+        # there, the step is skipped and no folder is created for it.
+        # Bug caught: creating the new path's parents first would leave
+        # empty folders on the backup for every move it never received.
+        _file(tmp_path / "plain.txt")
+
+        assert _steps(tmp_path, (old, "deep/nested/new.txt")) == ["missing"]
+        assert not (tmp_path / "deep").exists()
+
+    @pytest.mark.parametrize("target", ["file", "directory", "dangling symlink"])
+    def test_nothing_is_overwritten(self, tmp_path, no_overwrite, target):
+        # Behavior: a step onto a name that is taken is skipped, whatever
+        # holds the name; both entries stay as they were.
+        # Bug caught: a plain rename replaces a file, an empty directory and
+        # a dangling symlink without a word.
+        _file(tmp_path / "src.txt", b"src")
+        dst = tmp_path / "dst"
+        if target == "file":
+            dst.write_bytes(b"kept")
+        elif target == "directory":
+            dst.mkdir()
+        else:
+            os.symlink("nowhere", dst)
+        before = os.lstat(dst).st_ino
+
+        assert _steps(tmp_path, ("src.txt", "dst")) == ["exists"]
+
+        assert os.lstat(dst).st_ino == before
+        assert (tmp_path / "src.txt").read_bytes() == b"src"
+
+    def test_the_kernel_refuses_a_name_taken_after_any_look(
+        self, tmp_path, monkeypatch
+    ):
+        # Behavior: with renameat2 a file created at the new name at the
+        # last moment is still not replaced.
+        # Bug caught: looking first and renaming afterwards replaces what
+        # another process created in between.
+        # Expected values: the late file's own content survives.
+        if dest_helper._noreplace_rename() is None:
+            pytest.skip("no renameat2 on this platform")
+        _file(tmp_path / "src.txt", b"src")
+        real_rename = dest_helper._rename
+
+        def late_arrival(old_fd, old_name, new_fd, new_name):
+            (tmp_path / "dst.txt").write_bytes(b"late")
+            return real_rename(old_fd, old_name, new_fd, new_name)
+
+        monkeypatch.setattr(dest_helper, "_rename", late_arrival)
+
+        assert _steps(tmp_path, ("src.txt", "dst.txt")) == ["exists"]
+        assert (tmp_path / "dst.txt").read_bytes() == b"late"
+        assert (tmp_path / "src.txt").read_bytes() == b"src"
+
+    def test_a_source_that_vanishes_at_the_last_moment_is_missing(
+        self, tmp_path, monkeypatch, no_overwrite
+    ):
+        # Behavior: an entry removed by another process after it was looked
+        # at ends its step as "missing", like one that was never there.
+        # Bug caught: the rename's ENOENT escaped as an error and refused
+        # the run over a file that no longer needs moving.
+        _file(tmp_path / "src.txt")
+        real_rename = dest_helper._rename
+
+        def vanish_then_rename(old_fd, old_name, new_fd, new_name):
+            (tmp_path / "src.txt").unlink()
+            return real_rename(old_fd, old_name, new_fd, new_name)
+
+        monkeypatch.setattr(dest_helper, "_rename", vanish_then_rename)
+
+        assert _steps(tmp_path, ("src.txt", "dst.txt")) == ["missing"]
+        assert list(tmp_path.iterdir()) == []
+
+    def test_a_file_where_a_parent_should_be_is_in_the_way(
+        self, tmp_path, no_overwrite
+    ):
+        # Behavior: when a non-directory sits where a parent of the new
+        # path should be, the step is skipped.
+        # Bug caught: this raised NotADirectoryError and refused every run
+        # after a file was replaced by a folder of the same name with
+        # another file moved into it (reproduced 2026-11-28).
+        _file(tmp_path / "f", b"moved")
+        _file(tmp_path / "blocker", b"a file")
+
+        outcomes = _steps(tmp_path, ("f", "blocker/f"), checks=("f", "blocker/f"))
+
+        assert outcomes == ["exists"]
+        assert (tmp_path / "blocker").read_bytes() == b"a file"
+        assert (tmp_path / "f").read_bytes() == b"moved"
+
+    @pytest.mark.parametrize(
+        "step",
+        [("link/victim.txt", "new.txt"), ("a", "link/a"), ("a", "link/sub/a")],
+        ids=["old", "new", "new, deeper"],
+    )
+    def test_a_symlinked_folder_on_either_path_is_never_followed(
+        self, tmp_path, no_overwrite, step
+    ):
+        # Behavior: a step whose old or new path runs through a symlinked
+        # folder is skipped; nothing outside the backup is moved or made.
+        # Bug caught: os.rename follows the link, moving outside/victim.txt
+        # into the backup or writing the backup's file outside it (both
+        # reproduced 2026-10-19).
+        root, outside = _backup_with_a_link_out(tmp_path)
+        _file(outside / "victim.txt", b"outside")
+        _file(root / "a", b"a")
+
+        assert _steps(root, step) == ["symlink"]
+
+        assert sorted(p.name for p in outside.iterdir()) == ["victim.txt"]
+        assert (root / "a").read_bytes() == b"a"
+        assert not (root / "new.txt").exists()
+
+    def test_a_link_put_in_place_after_the_walk_is_not_followed(
+        self, tmp_path, monkeypatch
+    ):
+        # Behavior: the rename is made relative to the directory already
+        # open, so replacing that directory's name by a symlink afterwards
+        # changes nothing.
+        # Bug caught: checking the path for symlinks and then renaming by
+        # path follows a link put in place between the two, out of the
+        # backup.
+        # Expected values: the file lands in the real directory, wherever
+        # its name has gone, and nothing lands outside.
+        root, outside = _backup_with_a_link_out(tmp_path)
+        _file(root / "a", b"a")
+        (root / "slot").mkdir()
+        real_rename = dest_helper._rename
+
+        def swap_then_rename(old_fd, old_name, new_fd, new_name):
+            (root / "slot").rename(root / "slot.real")
+            os.symlink("../outside", root / "slot")
+            return real_rename(old_fd, old_name, new_fd, new_name)
+
+        monkeypatch.setattr(dest_helper, "_rename", swap_then_rename)
+
+        assert _steps(root, ("a", "slot/a")) == ["moved"]
+        assert list(outside.iterdir()) == []
+        assert (root / "slot.real" / "a").read_bytes() == b"a"
+
+    def test_a_link_that_appears_where_a_parent_is_being_made_is_not_followed(
+        self, tmp_path, monkeypatch
+    ):
+        # Behavior: if a symlink turns up at the name of a parent the step
+        # is about to create, the step is skipped.
+        # Bug caught: entering the new parent without O_NOFOLLOW would
+        # follow a link another process created first, and the file would
+        # be renamed out of the backup.
+        root, outside = _backup_with_a_link_out(tmp_path)
+        _file(root / "a", b"a")
+
+        def someone_was_first(name, mode=0o777, *, dir_fd=None):
+            os.symlink("../outside", root / os.fsdecode(name))
+            raise FileExistsError(errno.EEXIST, "File exists")
+
+        monkeypatch.setattr(dest_helper.os, "mkdir", someone_was_first)
+
+        assert _steps(root, ("a", "newdir/a")) == ["symlink"]
+        assert list(outside.iterdir()) == []
+        assert (root / "a").read_bytes() == b"a"
+
+    @pytest.mark.parametrize(
+        ("step", "outcome"),
+        [
+            (("gone", "link/x"), "symlink"),
+            (("link/gone", "taken"), "symlink"),
+            (("gone", "taken"), "missing"),
+            (("gone", "blocker/x"), "missing"),
+        ],
+        ids=str,
+    )
+    def test_the_first_outcome_that_applies_wins(self, tmp_path, step, outcome):
+        # Behavior: symlink before missing before exists, the order the
+        # replay has always had.
+        # Bug caught: reporting a step through a symlink as merely missing
+        # would drop the warning that says why rsync re-sends the file.
+        root, _outside = _backup_with_a_link_out(tmp_path)
+        _file(root / "taken")
+        _file(root / "blocker")
+
+        assert _steps(root, step) == [outcome]
+
+    def test_a_root_that_does_not_exist_holds_nothing_to_rename(self, tmp_path):
+        # Bug caught: raising for a destination rsync is about to create.
+        assert _steps(tmp_path / "not-yet", ("a", "b"), ("c", "d")) == [
+            "missing",
+            "missing",
+        ]
+
+    def test_no_steps_means_no_access(self, tmp_path, monkeypatch):
+        # Behavior: with nothing to rename, nothing is touched, whatever
+        # the checks list.
+        # Bug caught: opening the root first would wake the backup drive
+        # for a replay that has nothing to do.
+        monkeypatch.setattr(dest_helper.os, "open", _no_access)
+
+        assert _steps(tmp_path, checks=("a", "b")) == []
+
+    @pytest.mark.parametrize("where", ["old", "new", "check"])
+    def test_a_bad_path_rejects_the_request_before_anything_is_touched(
+        self, tmp_path, where
+    ):
+        # Behavior: one path with a ".." component, as an old path, a new
+        # path or a path to check, rejects the whole request; the good step
+        # before it is not carried out.
+        # Bug caught: "../x" as a new path would rename a backup file out
+        # of the backup; validating step by step would rename "a" first.
+        _file(tmp_path / "backup" / "a")
+        _file(tmp_path / "backup" / "b")
+        bad = "../escaped"
+        steps = [("a", "a2"), ("b", "b2")]
+        checks: tuple[str, ...] = ()
+        if where == "old":
+            steps[1] = (bad, "b2")
+        elif where == "new":
+            steps[1] = ("b", bad)
+        else:
+            checks = (bad,)
+
+        with pytest.raises(BadRequest):
+            _steps(tmp_path / "backup", *steps, checks=checks)
+
+        assert sorted(p.name for p in (tmp_path / "backup").iterdir()) == ["a", "b"]
+        assert not (tmp_path / "escaped").exists()
+
+    @_NOT_ROOT
+    def test_a_step_that_fails_stops_there_and_keeps_what_was_done(self, tmp_path):
+        # Behavior: an unexpected error is reported at its step; the steps
+        # before it stay, the steps after it are not tried.
+        # Bug caught: a wrong position names the wrong file in the refusal;
+        # carrying on past an error would leave a state no rerun expects.
+        # Expected values: step 1 fails with EACCES (its folder is
+        # read-only), step 0 was done, step 2 was not.
+        for name in ("a", "ro/b", "c"):
+            _file(tmp_path / name)
+        (tmp_path / "ro").chmod(0o555)
+        outcomes = []
+        try:
+            with pytest.raises(Failed) as excinfo:
+                for outcome in run_steps(
+                    os.fsencode(tmp_path),
+                    [],
+                    [(b"a", b"a2"), (b"ro/b", b"ro/b2"), (b"c", b"c2")],
+                ):
+                    outcomes.append(outcome)
+        finally:
+            (tmp_path / "ro").chmod(0o755)
+
+        assert outcomes == ["moved"]
+        assert (excinfo.value.index, excinfo.value.error.errno) == (1, errno.EACCES)
+        assert (tmp_path / "a2").exists() and (tmp_path / "c").exists()
+
+    @_NOT_ROOT
+    def test_a_path_that_cannot_be_examined_is_left_to_its_step(self, tmp_path):
+        # Behavior: the check before the first rename passes over a path it
+        # cannot examine; the step for that path then fails with the real
+        # error, at its own position.
+        # Bug caught: reporting a permission problem as a filesystem
+        # boundary, or letting it escape the check with no position at all.
+        # Expected values: step 1 fails with EACCES; step 0 was carried out.
+        _file(tmp_path / "a")
+        _file(tmp_path / "locked" / "b")
+        (tmp_path / "locked").chmod(0)
+        outcomes = []
+        try:
+            with pytest.raises(Failed) as excinfo:
+                for outcome in run_steps(
+                    os.fsencode(tmp_path),
+                    [b"a", b"a2", b"locked/b", b"b2"],
+                    [(b"a", b"a2"), (b"locked/b", b"b2")],
+                ):
+                    outcomes.append(outcome)
+        finally:
+            (tmp_path / "locked").chmod(0o755)
+
+        assert outcomes == ["moved"]
+        assert (excinfo.value.index, excinfo.value.error.errno) == (1, errno.EACCES)
+
+    @_NOT_ROOT
+    def test_a_root_that_cannot_be_opened_renames_nothing(self, tmp_path):
+        # Bug caught: treating a root that cannot be reached as one that
+        # does not exist would report every step as "missing" and let rsync
+        # go on to a backup irsync could not even open.
+        (tmp_path / "locked" / "root").mkdir(parents=True)
+        (tmp_path / "locked").chmod(0)
+        try:
+            with pytest.raises(dest_helper.RootUnusable) as excinfo:
+                _steps(tmp_path / "locked" / "root", ("a", "b"))
+        finally:
+            (tmp_path / "locked").chmod(0o755)
+
+        assert excinfo.value.error.errno == errno.EACCES
+
+    def test_names_are_bytes(self, tmp_path, no_overwrite):
+        # Bug caught: a name with a newline or bytes that are not UTF-8
+        # must be renamed like any other, whatever the locale.
+        root = os.fsencode(tmp_path)
+        old, new = b"new\nline", b"caf\xe9"
+        try:
+            with open(os.path.join(root, old), "wb") as f:
+                f.write(b"12345")
+            outcomes = list(run_steps(root, [old, new], [(old, new)]))
+        except OSError as e:
+            pytest.skip(f"this filesystem refuses the name: {e}")
+
+        assert outcomes == ["moved"]
+        assert os.listdir(root) == [new]
+
+    @pytest.mark.parametrize(
+        "steps",
+        [
+            [("a", "deep/nested/a")],
+            [("gone", "x")],
+            [("a", "taken")],
+            [("a", "link/a")],
+            [("link/a", "x")],
+            [("a", "blocker/a")],
+        ],
+        ids=str,
+    )
+    def test_every_descriptor_is_closed_again(self, tmp_path, monkeypatch, steps):
+        # Bug caught: a step that ends early, at any of its outcomes,
+        # returned without closing the two directories it had opened.
+        root, _outside = _backup_with_a_link_out(tmp_path)
+        for name in ("a", "taken", "blocker"):
+            _file(root / name)
+        descriptors = _Descriptors(monkeypatch)
+
+        _steps(root, *steps, checks=tuple(p for step in steps for p in step))
+
+        assert descriptors.live == set()
+
+
+class TestCrossFilesystemCheck:
+    """The check before the first rename. ``_device`` stands in a second filesystem."""
+
+    @staticmethod
+    def _elsewhere(monkeypatch, *paths):
+        """Make the helper see each of ``paths`` as being on another filesystem."""
+        inodes = {os.lstat(p).st_ino for p in paths}
+        real = dest_helper._device
+
+        def device(st):
+            return real(st) + 1 if st.st_ino in inodes else real(st)
+
+        monkeypatch.setattr(dest_helper, "_device", device)
+
+    @pytest.mark.parametrize(
+        ("elsewhere", "check"),
+        [("cross.txt", "cross.txt"), ("mnt", "mnt/new/cross.txt")],
+        ids=["the entry itself", "the deepest folder that exists"],
+    )
+    def test_a_path_on_another_filesystem_refuses_before_any_rename(
+        self, tmp_path, monkeypatch, elsewhere, check
+    ):
+        # Behavior: if any path to check is on another filesystem, as far
+        # as it exists, nothing is renamed, and the path's position is
+        # reported.
+        # Bug caught: a rename across filesystems fails part-way through
+        # the list, and every later run fails at the same place (NEW-H2).
+        # Expected values: position 2 in the checks; "early.txt" untouched.
+        _file(tmp_path / "early.txt")
+        _file(tmp_path / "cross.txt")
+        (tmp_path / "mnt").mkdir()
+        self._elsewhere(monkeypatch, tmp_path / elsewhere)
+
+        with pytest.raises(CrossDevice) as excinfo:
+            _steps(
+                tmp_path,
+                ("early.txt", "early2.txt"),
+                ("cross.txt", "mnt/new/cross.txt"),
+                checks=("early.txt", "early2.txt", check),
+            )
+
+        assert excinfo.value.index == 2
+        assert (tmp_path / "early.txt").exists()
+        assert not (tmp_path / "early2.txt").exists()
+
+    def test_a_symlink_counts_as_where_it_lies(self, tmp_path, monkeypatch):
+        # Behavior: a symlink that is itself renamed is judged by its own
+        # place, not by its target's.
+        # Bug caught: following the link refused, as a cross-device move,
+        # every run after a symlink to another filesystem was renamed
+        # (reproduced 2026-11-28).
+        target = _file(tmp_path / "elsewhere" / "t")
+        root = tmp_path / "backup"
+        root.mkdir()
+        os.symlink(target, root / "ln")
+        self._elsewhere(monkeypatch, target)
+
+        assert _steps(root, ("ln", "ln2"), checks=("ln", "ln2")) == ["moved"]
+        assert os.readlink(root / "ln2") == str(target)
+
+    def test_nothing_behind_a_symlinked_folder_is_checked(self, tmp_path, monkeypatch):
+        # Behavior: a path that runs through a symlinked folder is left out
+        # of the check; its step is skipped as "symlink".
+        # Bug caught: resolving the path through a stale symlink to another
+        # filesystem refused the run, every time (reproduced 2026-10-19),
+        # though the replay never follows that link.
+        # Expected values: outside/sub really is "elsewhere", so only not
+        # entering the link explains a check that passes.
+        root, outside = _backup_with_a_link_out(tmp_path)
+        _file(root / "a", b"a")
+        (outside / "sub").mkdir()
+        self._elsewhere(monkeypatch, outside / "sub")
+
+        outcomes = _steps(root, ("a", "link/sub/a"), checks=("a", "link/sub/a"))
+
+        assert outcomes == ["symlink"]
+        assert (root / "a").read_bytes() == b"a"
```

- [ ] **Step 2: Run them and see them fail**

Run: `pixi run test -q tests/test_dest_helper.py`
Expected: an error during collection, `ImportError: cannot import name 'CrossDevice' from 'irsync.dest_helper'`.

- [ ] **Step 3: Add the renames to the helper**

Change `src/irsync/dest_helper.py`:

```diff
diff --git a/src/irsync/dest_helper.py b/src/irsync/dest_helper.py
index 27f719f..4616cb0 100644
--- a/src/irsync/dest_helper.py
+++ b/src/irsync/dest_helper.py
@@ -25,7 +25,13 @@ from __future__ import annotations
 import errno
 import os
 import stat
-from collections.abc import Iterator, Sequence
+import sys
+from collections.abc import Callable, Iterator, Sequence
+
+try:
+    import ctypes
+except ImportError:  # a Python built without it: the fallback in _rename applies
+    ctypes = None  # type: ignore[assignment]

 _DIR_FLAGS: int = os.O_DIRECTORY | os.O_CLOEXEC | getattr(os, "O_PATH", os.O_RDONLY)
 """How a directory is opened: as a handle to walk through, never to list.
@@ -57,6 +63,19 @@ class RootUnusable(Exception):
         self.error = error


+class CrossDevice(Exception):
+    """A path of a planned move is not on the root's filesystem; nothing was renamed.
+
+    Attributes:
+        index: The position of the path among the paths to check.
+    """
+
+    def __init__(self, index: int) -> None:
+        """Keep the path's position."""
+        super().__init__(f"check {index}")
+        self.index = index
+
+
 class Failed(Exception):
     """One item of a request could not be done; the items before it were.

@@ -253,3 +272,240 @@ def look(root: bytes, paths: Sequence[bytes]) -> Iterator[tuple[str, int, int] |
         if held is not None:
             os.close(held[1])
         os.close(root_fd)
+
+
+_RENAME_NOREPLACE = 1
+"""``renameat2``'s flag: fail with ``EEXIST`` if the new name exists."""
+
+_RenameAt2 = Callable[[int, bytes, int, bytes, int], int]
+"""``renameat2(olddirfd, oldpath, newdirfd, newpath, flags)``."""
+
+_renameat2: _RenameAt2 | None = None
+_renameat2_looked_up = False
+
+
+def _noreplace_rename() -> _RenameAt2 | None:
+    """Return libc's ``renameat2``, or None where there is none.
+
+    Linux only: it is the one platform whose kernel takes
+    ``RENAME_NOREPLACE`` through this call. Looked up once.
+    """
+    global _renameat2, _renameat2_looked_up
+    if not _renameat2_looked_up:
+        _renameat2_looked_up = True
+        if ctypes is not None and sys.platform.startswith("linux"):
+            try:
+                function = ctypes.CDLL(None, use_errno=True).renameat2
+            except (OSError, AttributeError):
+                return None
+            function.argtypes = [
+                ctypes.c_int,
+                ctypes.c_char_p,
+                ctypes.c_int,
+                ctypes.c_char_p,
+                ctypes.c_uint,
+            ]
+            function.restype = ctypes.c_int
+            _renameat2 = function
+    return _renameat2
+
+
+def _exists(dir_fd: int, name: bytes) -> bool:
+    """Tell whether ``dir_fd`` has an entry called ``name``, a dangling symlink included."""
+    try:
+        os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
+    except FileNotFoundError:
+        return False
+    return True
+
+
+def _rename(old_fd: int, old_name: bytes, new_fd: int, new_name: bytes) -> str:
+    """Rename an entry from one open directory to another, replacing nothing.
+
+    With ``renameat2`` the kernel itself refuses an existing new name.
+    Where that call is missing, or the filesystem does not support the
+    flag, the new name is looked for first and the rename follows: a file
+    created at exactly that name in between could then be replaced. It
+    cannot leave the directory, which is already open.
+
+    Returns:
+        ``"moved"``, ``"exists"`` when the new name is taken, or
+        ``"missing"`` when the old name is gone.
+
+    Raises:
+        OSError: If the rename fails for any other reason.
+    """
+    noreplace = _noreplace_rename()
+    if noreplace is not None:
+        if noreplace(old_fd, old_name, new_fd, new_name, _RENAME_NOREPLACE) == 0:
+            return "moved"
+        error = ctypes.get_errno()
+        if error == errno.EEXIST:
+            return "exists"
+        if error == errno.ENOENT:
+            return "missing"
+        if error not in (errno.EINVAL, errno.ENOSYS):
+            raise OSError(error, os.strerror(error))
+    if _exists(new_fd, new_name):
+        return "exists"
+    try:
+        os.rename(old_name, new_name, src_dir_fd=old_fd, dst_dir_fd=new_fd)
+    except FileNotFoundError:
+        return "missing"
+    return "moved"
+
+
+def _device(st: os.stat_result) -> int:
+    """Return the filesystem an entry is on.
+
+    A function of its own so that a test can stand in a second filesystem,
+    which no test can mount.
+    """
+    return st.st_dev
+
+
+def _crosses(root_fd: int, root_dev: int, path: bytes) -> bool:
+    """Tell whether ``path``, as far as it exists, leaves the root's filesystem.
+
+    Every entry on the way is examined by ``lstat``, so a symlink counts as
+    where it lies, not as where it points. Nothing behind a symlinked
+    directory is examined: a step through one is skipped anyway. An entry
+    that cannot be examined is left to its step, which then fails with the
+    precise error.
+    """
+    parts = path.split(b"/")
+    fd = os.dup(root_fd)
+    try:
+        for depth, name in enumerate(parts):
+            try:
+                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
+            except OSError:
+                return False
+            if _device(st) != root_dev:
+                return True
+            if depth == len(parts) - 1:
+                return False
+            try:
+                below = os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=fd)
+            except OSError:
+                return False
+            os.close(fd)
+            fd = below
+        return False
+    finally:
+        os.close(fd)
+
+
+def _split(path: bytes) -> tuple[list[bytes], bytes]:
+    """Split a path into its parent's components and its own name."""
+    parent, _, name = path.rpartition(b"/")
+    return (parent.split(b"/") if parent else []), name
+
+
+def _step(root_fd: int, old: bytes, new: bytes) -> str:
+    """Rename ``old`` to ``new`` below the root; return how it ended.
+
+    The outcomes, the first that applies:
+
+    - ``"symlink"``: a directory on the way to ``old`` or to ``new`` is a
+      symlink;
+    - ``"missing"``: ``old``, or a directory on the way to it, is not there;
+    - ``"exists"``: something is at ``new`` already, or a non-directory sits
+      where one of its parents should be;
+    - ``"moved"``: the missing parents of ``new`` were created and the entry
+      renamed.
+    """
+    old_parts, old_name = _split(old)
+    new_parts, new_name = _split(new)
+    old_fd, _, old_why = _descend(root_fd, old_parts)
+    try:
+        new_fd, reached, new_why = _descend(root_fd, new_parts)
+        try:
+            if "symlink" in (old_why, new_why):
+                return "symlink"
+            if old_why or not _exists(old_fd, old_name):
+                return "missing"
+            for name in new_parts[reached:]:
+                try:
+                    os.mkdir(name, dir_fd=new_fd)
+                except FileExistsError:
+                    pass  # a non-directory in the way, or made since the walk
+                try:
+                    below = os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=new_fd)
+                except OSError as e:
+                    if e.errno not in _NOT_A_REAL_DIRECTORY | {errno.ENOENT}:
+                        raise
+                    blocked_by = _why_not_a_directory(new_fd, name)
+                    return "symlink" if blocked_by == "symlink" else "exists"
+                os.close(new_fd)
+                new_fd = below
+            return _rename(old_fd, old_name, new_fd, new_name)
+        finally:
+            os.close(new_fd)
+    finally:
+        os.close(old_fd)
+
+
+def run_steps(
+    root: bytes,
+    checks: Sequence[bytes],
+    steps: Sequence[tuple[bytes, bytes]],
+) -> Iterator[str]:
+    """Carry out renames below the root, in order, replacing nothing.
+
+    Before the first rename every path in ``checks`` is examined as far as
+    it exists: if one is on another filesystem than the root, nothing is
+    renamed. A rename across filesystems would fail part-way through the
+    list, and the next run would fail at the same place again.
+
+    Nothing is touched until the first outcome is asked for, and nothing at
+    all when there are no steps. A root that does not exist holds nothing,
+    so every step ends as ``"missing"``.
+
+    Args:
+        root: The backup root.
+        checks: The paths the planned moves start from and end at, relative
+            to the root, as they are before any rename.
+        steps: ``(old, new)`` pairs relative to the root, in the order to
+            carry them out.
+
+    Yields:
+        Per step ``"moved"``, ``"missing"``, ``"exists"`` or ``"symlink"``:
+        see :func:`_step`. Every outcome but ``"moved"`` leaves the backup
+        as it was.
+
+    Raises:
+        BadRequest: If a path is empty, absolute, or has an empty, ``.`` or
+            ``..`` component; raised before anything is examined.
+        RootUnusable: If the root cannot be opened for a reason other than
+            its absence.
+        CrossDevice: If a path in ``checks`` is on another filesystem;
+            raised before any rename.
+        Failed: If a step fails with an unexpected error. The steps before
+            it were carried out and stay.
+    """
+    for path in checks:
+        _check_path(path)
+    for old, new in steps:
+        _check_path(old)
+        _check_path(new)
+    if not steps:
+        return
+    root_fd = _open_root(root)
+    if root_fd is None:
+        for _ in steps:
+            yield "missing"
+        return
+    try:
+        root_dev = _device(os.fstat(root_fd))
+        for index, path in enumerate(checks):
+            if _crosses(root_fd, root_dev, path):
+                raise CrossDevice(index)
+        for index, (old, new) in enumerate(steps):
+            try:
+                outcome = _step(root_fd, old, new)
+            except OSError as e:
+                raise Failed(index, e) from e
+            yield outcome
+    finally:
+        os.close(root_fd)
```

Notes on the code:

- `_step` looks only at whether `old` exists before it creates the missing parents of `new`, so that a move the backup never received leaves no empty folders. Everything else is left to `_rename`: with `renameat2` the kernel answers "exists" and "missing" itself, and those two answers also cover an entry that appears or vanishes at the last moment.
- A non-directory where a parent of `new` should be needs no test of its own in `_step`: `mkdir` reports that the name is taken, entering it fails, and `_why_not_a_directory` says it is not a symlink, so the step ends as `exists`.
- `_crosses` examines by `lstat` and enters with `O_NOFOLLOW`, so it never looks behind a symlink. It treats an entry it cannot examine as not crossing; the step for that path then fails with the real error.
- `_device` exists so that a test can stand in a second filesystem. No test can mount one.
- `ctypes` is imported in a `try`: a Python built without it uses the fallback.

- [ ] **Step 4: Run the tests and see them pass**

Run: `pixi run test -q tests/test_dest_helper.py`
Expected: `81 passed`. On a platform without `renameat2` the `kernel` cases skip instead.

Run: `pixi run test -q`
Expected: `600 passed, 1 skipped`.

- [ ] **Step 5: Gate, then commit**

Run: `pixi run pre-commit run --all-files`
Expected: every hook `Passed`. If ruff or ruff-format changed a file, stage it again and rerun.

Run: `pixi run test-cov`
Expected: ends with `600 passed, 1 skipped` (see the Baseline constraint for the one-higher form).

```bash
git add src/irsync/dest_helper.py \
  tests/test_dest_helper.py
git status --short
git commit -m "feat: carry out renames in the helper, replacing nothing

Co-Authored-By: Claude <noreply@anthropic.com>"
```

`git status --short` must list exactly the files above as staged and nothing else staged.

**Guards checked on 2026-11-28** (each removal made a named test fail): the `symlink` test in `_step`; the `_exists(old_fd, old_name)` test (folders created for a missing source); `EEXIST` and `ENOENT` after `renameat2`; the fallback's `_exists` and its `FileNotFoundError`; both `_check_path` loops in `run_steps`; `if not steps: return`; the `_crosses` call; `follow_symlinks=False` and `O_NOFOLLOW` in `_crosses`; `O_NOFOLLOW` when entering a parent just made; the `FileExistsError` handler; the `symlink` versus `exists` answer for a blocked parent; `except OSError` around `_step`.

---

### Task 3: A local destination uses the helper

**Goal:** Make `apply_moves` and `LocalDestination` do their work through `dest_helper`, with the planning kept pure in `replay.py`, so that a local backup follows the helper's rules and the four faults of the design's Problem section are gone.

**Files:**
- Modify: `src/irsync/replay.py`
- Modify: `src/irsync/destination.py`
- Modify: `tests/test_replay.py`
- Modify: `tests/test_destination.py`
- Modify: `tests/test_integration.py`
- Modify: `tests/test_backup.py`

**Acceptance Criteria:**
- [ ] `plan_replay(dir_moves, file_moves)` returns the check paths (every original old and new path), the steps (directories first, then files with each old path rewritten for a renamed parent) and how many steps rename directories
- [ ] `apply_moves` returns the same `ReplayResult` as before for every existing test, raises `CrossDeviceMoveError` naming the checked path, and raises an `OSError` naming the step's old path when a rename fails
- [ ] `LocalDestination.look` gives the same answers as before, names the failing path in `DestinationUnreadable`, and hands the helper its paths sorted
- [ ] the four fault tests in `TestFaultsFixedByTheHelper` pass (each failed on the code before this task), and so does the end-to-end `test_a_file_replaced_by_a_folder_with_a_file_moved_into_it`
- [ ] `pixi run test -q` ends with `613 passed, 1 skipped`

**Verify:** `pixi run test -q tests/test_replay.py tests/test_destination.py tests/test_integration.py tests/test_backup.py` → `167 passed`

**Steps:**

- [ ] **Step 1: Write the failing tests, and move four tests' patch points**

Four existing tests patch internals that this task removes (`replay._dev_of`, `os.rename` inside `replay`, `os.lstat` inside `destination`). Their assertions stay; only where they reach in changes, to the helper. Everything else in these diffs is new.

Change `tests/test_replay.py`:

```diff
diff --git a/tests/test_replay.py b/tests/test_replay.py
index 878858d..07832fe 100644
--- a/tests/test_replay.py
+++ b/tests/test_replay.py
@@ -1,10 +1,31 @@
+import ctypes
 import errno
 import os
-from unittest.mock import patch
+import tempfile
+import threading
+from pathlib import Path

 import pytest

-from irsync.replay import CrossDeviceMoveError, ReplayResult, apply_moves
+from irsync import dest_helper
+from irsync.replay import (
+    CrossDeviceMoveError,
+    ReplayPlan,
+    ReplayResult,
+    apply_moves,
+    plan_replay,
+    tally,
+)
+
+
+@pytest.fixture
+def other_filesystem(tmp_path):
+    """Return a scratch directory on another filesystem than ``tmp_path``, or skip."""
+    shm = Path("/dev/shm")
+    if not shm.is_dir() or shm.stat().st_dev == tmp_path.stat().st_dev:
+        pytest.skip("no second filesystem to test against")
+    with tempfile.TemporaryDirectory(dir=shm) as scratch:
+        yield Path(scratch)


 class TestApplyMoves:
@@ -77,60 +98,62 @@ class TestApplyMoves:
         assert (tmp_path / "new" / "renamed.txt").read_text() == "hi"
         assert not (tmp_path / "new" / "f.txt").exists()

-    def test_exdev_is_raised(self, tmp_path):
+    def test_exdev_is_raised(self, tmp_path, monkeypatch):
+        # Behavior: an EXDEV the check before the first rename did not
+        # foresee reaches the caller as an OSError that names the path.
+        # Bug caught: swallowing it would report a move that was not made;
+        # an error without a path leaves the user guessing which file.
         (tmp_path / "src.txt").write_text("x")
-        real_rename = os.rename

-        def fake_rename(src, dst):
-            err = OSError(errno.EXDEV, "Invalid cross-device link")
-            err.errno = errno.EXDEV
-            raise err
+        def cross_device(*_args):
+            raise OSError(errno.EXDEV, "Invalid cross-device link")

-        with patch("irsync.replay.os.rename", side_effect=fake_rename):
-            with pytest.raises(OSError) as exc_info:
-                apply_moves(
-                    dir_moves=[],
-                    file_moves=[("src.txt", "dst.txt")],
-                    dest_root=tmp_path,
-                )
-            assert exc_info.value.errno == errno.EXDEV
-        # Ensure we didn't accidentally call the real rename
-        assert real_rename is os.rename
+        monkeypatch.setattr(dest_helper, "_rename", cross_device)
+
+        with pytest.raises(OSError) as exc_info:
+            apply_moves(
+                dir_moves=[],
+                file_moves=[("src.txt", "dst.txt")],
+                dest_root=tmp_path,
+            )
+        assert exc_info.value.errno == errno.EXDEV
+        assert exc_info.value.filename == str(tmp_path / "src.txt")

     def test_5th_h2_preflight_refuses_crossing_devices_before_any_rename(
-        self, tmp_path
+        self, tmp_path, monkeypatch
     ):
         # NEW-H2 (5th-pass): if ANY planned move would cross a filesystem
         # boundary inside dest_root, apply_moves must raise
-        # CrossDeviceMoveError BEFORE running os.rename on any move. The
-        # pre-flight protects against the perpetual-retry trap where a
-        # mid-flight EXDEV leaves dest in partial state and the next run
-        # hits the same EXDEV at the same point forever.
+        # CrossDeviceMoveError BEFORE any rename. The check protects against
+        # the perpetual-retry trap where a mid-flight EXDEV leaves dest in
+        # partial state and the next run hits the same EXDEV at the same
+        # point forever.
         (tmp_path / "stay.txt").write_text("a")
         (tmp_path / "cross.txt").write_text("b")
         (tmp_path / "early.txt").write_text("c")

-        real_dev = tmp_path.stat().st_dev
-        cross_path = (tmp_path / "cross.txt").resolve()
-
-        def fake_dev_of(path):
-            # Pretend `cross.txt` lives on a different filesystem; everything
-            # else is on the same fs as dest_root.
-            if path.resolve() == cross_path:
-                return real_dev + 1
-            return real_dev
-
-        with patch("irsync.replay._dev_of", side_effect=fake_dev_of):
-            with pytest.raises(CrossDeviceMoveError):
-                apply_moves(
-                    dir_moves=[],
-                    file_moves=[
-                        ("early.txt", "early-new.txt"),
-                        ("stay.txt", "stay-new.txt"),
-                        ("cross.txt", "cross-new.txt"),
-                    ],
-                    dest_root=tmp_path,
-                )
+        # Pretend `cross.txt` lives on a different filesystem; everything
+        # else is on the same fs as dest_root.
+        cross_inode = (tmp_path / "cross.txt").stat().st_ino
+        real_device = dest_helper._device
+
+        def fake_device(st):
+            return real_device(st) + (1 if st.st_ino == cross_inode else 0)
+
+        monkeypatch.setattr(dest_helper, "_device", fake_device)
+
+        with pytest.raises(CrossDeviceMoveError) as exc_info:
+            apply_moves(
+                dir_moves=[],
+                file_moves=[
+                    ("early.txt", "early-new.txt"),
+                    ("stay.txt", "stay-new.txt"),
+                    ("cross.txt", "cross-new.txt"),
+                ],
+                dest_root=tmp_path,
+            )
+        assert exc_info.value.errno == errno.EXDEV
+        assert str(tmp_path / "cross.txt") in str(exc_info.value)
         # No partial state: all originals still in place, no new paths created.
         assert (tmp_path / "early.txt").exists(), (
             "pre-flight must refuse upfront — no rename should have happened"
@@ -141,6 +164,23 @@ class TestApplyMoves:
         assert not (tmp_path / "stay-new.txt").exists()
         assert not (tmp_path / "cross-new.txt").exists()

+    @pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
+    def test_a_root_that_cannot_be_opened_is_an_error_naming_it(self, tmp_path):
+        # Behavior: a destination root that exists but cannot be reached is
+        # a PermissionError that names the root.
+        # Bug caught: reporting the move as skipped, as for a root that
+        # does not exist yet, and going on to rsync.
+        root = tmp_path / "locked" / "root"
+        root.mkdir(parents=True)
+        (tmp_path / "locked").chmod(0)
+        try:
+            with pytest.raises(PermissionError) as exc_info:
+                apply_moves(dir_moves=[], file_moves=[("a", "b")], dest_root=root)
+        finally:
+            (tmp_path / "locked").chmod(0o755)
+
+        assert exc_info.value.filename == str(root)
+
     def test_5th_h2_preflight_passes_when_all_paths_share_dest_dev(self, tmp_path):
         # Sanity: when all source/dest paths are on the same filesystem (the
         # normal case), pre-flight is a no-op and apply_moves proceeds.
@@ -280,3 +320,204 @@ class TestMovesStayInsideTheDestination:
         assert (real / "sub" / "b.txt").read_text() == "a"
         assert not (real / "sub" / "a.txt").exists()
         assert result.files_moved == 1
+
+
+class TestPlanReplay:
+    def test_file_steps_follow_directory_steps_and_start_where_those_left_them(self):
+        # Behavior: directories are renamed first, and a file's old path is
+        # rewritten for the directory renamed before it; the checks are the
+        # paths as the backup has them before any rename.
+        # Bug caught: a file step naming old/f.txt would find nothing once
+        # "old" is "new", so rsync would re-send the file; checks taken
+        # from the rewritten paths would examine names that do not exist
+        # yet and miss a filesystem boundary.
+        plan = plan_replay(
+            dir_moves=[("old", "new")],
+            file_moves=[("old/f.txt", "new/g.txt"), ("a", "b")],
+        )
+
+        assert plan == ReplayPlan(
+            checks=("old", "new", "old/f.txt", "new/g.txt", "a", "b"),
+            steps=(("old", "new"), ("new/f.txt", "new/g.txt"), ("a", "b")),
+            dir_steps=1,
+        )
+
+    def test_a_swap_goes_through_a_temporary_name_and_counts_as_directory_steps(self):
+        # Behavior: two directories that trade names take three renames,
+        # all of them directory steps, and none of the temporary names is
+        # among the checks.
+        # Bug caught: counting only the two moves as directory steps would
+        # tally the third rename as a file move.
+        # Expected values: a -> tmp is not needed; b -> tmp, a -> b,
+        # tmp -> a (or the mirror image), so 3 steps ending on both names.
+        plan = plan_replay(dir_moves=[("a", "b"), ("b", "a")], file_moves=[])
+
+        assert plan.dir_steps == len(plan.steps) == 3
+        assert {new for _old, new in plan.steps if "__mvtmp__" not in new} == {
+            "a",
+            "b",
+        }
+        assert plan.checks == ("a", "b")
+
+    def test_no_moves_is_an_empty_plan(self):
+        assert plan_replay([], []) == ReplayPlan(checks=(), steps=(), dir_steps=0)
+
+
+class TestTally:
+    def test_counts_by_kind_of_step_and_outcome(self, caplog):
+        # Behavior: a moved step counts as a directory or a file by its
+        # position; every other outcome counts as skipped, and the two that
+        # mean rsync re-sends data are logged as warnings.
+        # Bug caught: counting by outcome alone would report directory
+        # renames as file moves.
+        # Expected values: steps 0-1 are directories (1 moved, 1 skipped);
+        # steps 2-4 are files (1 moved, 2 skipped).
+        plan = ReplayPlan(
+            checks=(),
+            steps=(
+                ("d1", "e1"),
+                ("d2", "e2"),
+                ("f1", "g1"),
+                ("f2", "g2"),
+                ("f3", "g3"),
+            ),
+            dir_steps=2,
+        )
+
+        with caplog.at_level("WARNING"):
+            result = tally(
+                plan, ["moved", "symlink", "moved", "exists", "missing"], "/backup"
+            )
+
+        assert result == ReplayResult(dirs_moved=1, files_moved=1, skipped=3)
+        assert caplog.messages == [
+            "replay: d2 -> e2 runs through a symlink in the destination /backup, "
+            "skipping",
+            "replay: destination exists, skipping: g2 in /backup",
+        ]
+
+    def test_an_outcome_for_every_step_or_none(self):
+        # Bug caught: a short list of outcomes, from a reply cut off
+        # half-way, must not be tallied as if the rest had been skipped.
+        plan = ReplayPlan(checks=(), steps=(("a", "b"), ("c", "d")), dir_steps=0)
+
+        with pytest.raises(ValueError):
+            tally(plan, ["moved"], "/backup")
+
+
+def _exchange():
+    """Return a function that atomically swaps two names, or skip (Linux only)."""
+    try:
+        renameat2 = ctypes.CDLL(None, use_errno=True).renameat2
+    except (OSError, AttributeError):
+        pytest.skip("no renameat2 on this platform")
+    at_fdcwd, rename_exchange = -100, 2
+
+    def exchange(a: Path, b: Path) -> bool:
+        return (
+            renameat2(
+                at_fdcwd, os.fsencode(a), at_fdcwd, os.fsencode(b), rename_exchange
+            )
+            == 0
+        )
+
+    return exchange
+
+
+class TestFaultsFixedByTheHelper:
+    """Faults 3 to 6 of the 2026-11-28 design, each failing on the code before it."""
+
+    def test_a_link_swapped_in_during_the_replay_is_never_followed(self, tmp_path):
+        # Behavior: while another thread keeps swapping a folder of the
+        # backup for a symlink that leads out of it, no replayed file ever
+        # lands outside.
+        # Bug caught (fault 3): the replay checked the path for symlinks and
+        # then renamed by path; a link put in place between the two was
+        # followed, and the file left the backup.
+        # Expected values: nothing outside after 300 moves. On the old code
+        # a file landed outside within the first few.
+        exchange = _exchange()
+        dest, outside = tmp_path / "dest", tmp_path / "outside"
+        (dest / "slot").mkdir(parents=True)
+        outside.mkdir()
+        os.symlink("../outside", dest / "alt")
+        if not exchange(dest / "slot", dest / "alt"):
+            pytest.skip("this filesystem cannot swap two names atomically")
+        stop = threading.Event()
+
+        def keep_swapping():
+            while not stop.is_set():
+                exchange(dest / "slot", dest / "alt")
+
+        swapper = threading.Thread(target=keep_swapping, daemon=True)
+        swapper.start()
+        try:
+            for i in range(300):
+                (dest / f"f{i}").write_text("x")
+                apply_moves(
+                    dir_moves=[],
+                    file_moves=[(f"f{i}", f"slot/f{i}")],
+                    dest_root=dest,
+                )
+                if any(outside.iterdir()):
+                    break
+        finally:
+            stop.set()
+            swapper.join()
+
+        assert list(outside.iterdir()) == []
+
+    def test_a_file_where_a_parent_should_be_skips_the_move(self, tmp_path):
+        # Behavior: when the backup still has a file where the new path
+        # needs a folder, the move is skipped and rsync does the rest.
+        # Bug caught (fault 4): NotADirectoryError escaped and refused every
+        # run after a file was replaced by a folder of the same name with
+        # another file moved into it (reproduced end to end 2026-11-28).
+        (tmp_path / "f").write_text("moved")
+        (tmp_path / "blocker").write_text("a file")
+
+        result = apply_moves(
+            dir_moves=[], file_moves=[("f", "blocker/f")], dest_root=tmp_path
+        )
+
+        assert result == ReplayResult(dirs_moved=0, files_moved=0, skipped=1)
+        assert (tmp_path / "blocker").read_text() == "a file"
+        assert (tmp_path / "f").read_text() == "moved"
+
+    def test_a_renamed_symlink_to_another_filesystem_is_renamed(
+        self, tmp_path, other_filesystem
+    ):
+        # Behavior: a symlink is renamed like any entry, wherever it points.
+        # Bug caught (fault 5): the check before the first rename followed
+        # the link, saw the target's filesystem, and refused the run as a
+        # cross-device move, every time.
+        target = other_filesystem / "t"
+        target.write_text("t")
+        os.symlink(target, tmp_path / "ln")
+
+        result = apply_moves(
+            dir_moves=[], file_moves=[("ln", "ln2")], dest_root=tmp_path
+        )
+
+        assert result == ReplayResult(dirs_moved=0, files_moved=1, skipped=0)
+        assert os.readlink(tmp_path / "ln2") == str(target)
+
+    def test_a_stale_symlinked_folder_to_another_filesystem_skips_the_move(
+        self, tmp_path, other_filesystem
+    ):
+        # Behavior: a move into a folder that the backup still has as a
+        # symlink is skipped, wherever the link points; rsync then replaces
+        # the link with the folder.
+        # Bug caught (fault 6): the check resolved the new path through the
+        # stale link, saw another filesystem, and refused every run
+        # (reproduced 2026-10-19), though the replay never follows the link.
+        (tmp_path / "a").write_text("a")
+        os.symlink(other_filesystem, tmp_path / "link")
+
+        result = apply_moves(
+            dir_moves=[], file_moves=[("a", "link/a")], dest_root=tmp_path
+        )
+
+        assert result == ReplayResult(dirs_moved=0, files_moved=0, skipped=1)
+        assert list(other_filesystem.iterdir()) == []
+        assert (tmp_path / "a").read_text() == "a"
```

Change `tests/test_destination.py`:

```diff
diff --git a/tests/test_destination.py b/tests/test_destination.py
index 3a8b37c..4e74a9b 100644
--- a/tests/test_destination.py
+++ b/tests/test_destination.py
@@ -5,6 +5,7 @@ from pathlib import Path

 import pytest

+from irsync import dest_helper
 from irsync.destination import DestinationUnreadable, LocalDestination, Seen
 from irsync.replay import ReplayResult

@@ -116,20 +117,43 @@ class TestLook:
     def test_a_folder_that_cannot_be_read_raises(self, tmp_path):
         # Behavior: a permission error is a failure, named by its path.
         # Bug caught: treating it as absent would list the backup's files
-        # as created on the strength of an error.
-        # Expected values: the path asked about, under the locked folder.
+        # as created on the strength of an error; naming another of the
+        # paths asked about would send the user to the wrong folder.
+        # Expected values: the path asked about, under the locked folder,
+        # which is the second of the two in sorted order.
         locked = tmp_path / "locked"
         _file(locked / "f.bin")
+        _file(tmp_path / "a.txt")
         locked.chmod(0)
         try:
             with pytest.raises(DestinationUnreadable) as excinfo:
-                LocalDestination(tmp_path).look(["locked/f.bin"])
+                LocalDestination(tmp_path).look(["locked/f.bin", "a.txt"])
         finally:
             locked.chmod(0o755)

         assert excinfo.value.path == str(tmp_path.resolve() / "locked" / "f.bin")
         assert "ermission denied" in excinfo.value.reason

+    @pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
+    def test_a_root_that_cannot_be_opened_raises_naming_the_root(self, tmp_path):
+        # Behavior: a root that exists but cannot be reached is unreadable,
+        # named as the destination itself.
+        # Bug caught: taking it for a root that does not exist would list
+        # the whole backup as absent.
+        root = tmp_path / "locked" / "root"
+        root.mkdir(parents=True)
+        (tmp_path / "locked").chmod(0)
+        try:
+            with pytest.raises(DestinationUnreadable) as excinfo:
+                LocalDestination(root).look(["a"])
+        finally:
+            (tmp_path / "locked").chmod(0o755)
+
+        assert (excinfo.value.path, excinfo.value.reason) == (
+            str(root),
+            "Permission denied",
+        )
+
     def test_no_paths_means_no_filesystem_access(self, tmp_path, monkeypatch):
         # Behavior: asking about nothing touches nothing.
         # Bug caught: resolving the root first would wake the backup drive
@@ -137,37 +161,58 @@ class TestLook:
         def no_access(*_args, **_kwargs):
             raise AssertionError("the destination was accessed")

-        monkeypatch.setattr("irsync.destination.os.lstat", no_access)
+        monkeypatch.setattr(dest_helper.os, "open", no_access)
         monkeypatch.setattr(Path, "resolve", no_access)

         assert LocalDestination(tmp_path).look([]) == {}

+    @staticmethod
+    def _opened_below_the_root(monkeypatch):
+        """Record every name the helper opens relative to a directory."""
+        tried: list[bytes] = []
+        real_open = os.open
+
+        def recording_open(path, flags, mode=0o777, *, dir_fd=None):
+            if dir_fd is not None:
+                tried.append(path)
+            return real_open(path, flags, mode, dir_fd=dir_fd)
+
+        monkeypatch.setattr(dest_helper.os, "open", recording_open)
+        return tried
+
     def test_a_missing_folder_costs_one_lookup_whatever_lies_below(
         self, tmp_path, monkeypatch
     ):
         # Behavior: once a folder is known to be missing, nothing below it
-        # is examined.
-        # Bug caught: one lstat per row would make a first --no-exclude run
-        # over a large cache tree stat every file of a folder the backup
+        # is examined, however often a path is asked about.
+        # Bug caught: one lookup per row would make a first --no-exclude run
+        # over a large cache tree examine every file of a folder the backup
         # does not have.
-        # Expected values: only "gone" itself needs examining. Resolving
-        # the root also calls lstat, on the root and its parents, so only
-        # paths below the root are recorded.
-        examined: list[str] = []
-        real_lstat = os.lstat
-        root = tmp_path.resolve()
-
-        def recording_lstat(path):
-            if root in Path(path).parents:
-                examined.append(Path(path).relative_to(root).as_posix())
-            return real_lstat(path)
+        # Expected values: only "gone" itself is tried.
+        tried = self._opened_below_the_root(monkeypatch)

-        monkeypatch.setattr("irsync.destination.os.lstat", recording_lstat)
-
-        seen = LocalDestination(tmp_path).look(["gone/a", "gone/b", "gone/sub/deep/c"])
+        seen = LocalDestination(tmp_path).look(
+            ["gone/sub/deep/c", "gone/b", "gone/a", "gone/b"]
+        )

         assert seen == {"gone/a": None, "gone/b": None, "gone/sub/deep/c": None}
-        assert examined == ["gone"]
+        assert tried == [b"gone"]
+
+    def test_paths_are_asked_folder_by_folder(self, tmp_path, monkeypatch):
+        # Behavior: the helper gets the paths sorted, so each folder is
+        # walked to once even when the caller's rows interleave folders.
+        # Bug caught: passing the rows on in the caller's order costs a walk
+        # from the root every time the folder changes.
+        # Expected values: "d" and "e" opened once each.
+        for rel in ("d/a", "d/b", "e/x"):
+            _file(tmp_path / rel)
+        tried = self._opened_below_the_root(monkeypatch)
+
+        seen = LocalDestination(tmp_path).look(["d/b", "e/x", "d/a"])
+
+        assert sorted(seen) == ["d/a", "d/b", "e/x"]
+        assert all(there is not None for there in seen.values())
+        assert tried == [b"d", b"e"]


 class TestReplay:
```

Change `tests/test_integration.py`:

```diff
diff --git a/tests/test_integration.py b/tests/test_integration.py
index 19ac1ca..89177ff 100644
--- a/tests/test_integration.py
+++ b/tests/test_integration.py
@@ -613,16 +613,14 @@ class TestSeventhPassIntegrationCoverage:
         monkeypatch: pytest.MonkeyPatch,
     ) -> None:
         # The unit test at test_backup.py monkeypatches apply_moves directly,
-        # which bypasses the actual _preflight_check_xdev code. Here we
-        # patch one level deeper — _dev_of returns a different st_dev for
-        # one of the planned paths — so the real pre-flight runs and
-        # raises CrossDeviceMoveError. Confirms the orchestrator catches
+        # which bypasses the actual cross-filesystem check. Here we patch
+        # one level deeper — the helper's _device reports another
+        # filesystem for one of the planned paths — so the real check runs
+        # and raises CrossDeviceMoveError. Confirms the orchestrator catches
         # it, returns non-zero, doesn't run rsync, and leaves the source
         # snapshot at its old baseline so a corrected re-run still has a
         # clean diff.
-        from pathlib import Path as _Path
-
-        from irsync import replay as replay_mod
+        from irsync import dest_helper

         src = tmp_path / "src"
         dest = tmp_path / "dest"
@@ -644,17 +642,14 @@ class TestSeventhPassIntegrationCoverage:
         # Rename so the next run plans a file move and apply_moves runs.
         (src / "to_rename.bin").rename(src / "renamed.bin")

-        real_dev_of = replay_mod._dev_of
-        dest_root_dev = dest.stat().st_dev
+        # Simulate that the file to rename sits on another mount in dest.
+        moved_inode = (dest / "to_rename.bin").stat().st_ino
+        real_device = dest_helper._device

-        def fake_dev_of(p: _Path) -> int:
-            real = real_dev_of(p)
-            # Simulate that the renamed file's dest path is on another mount.
-            if "renamed.bin" in str(p):
-                return real + 9999  # different from dest_root_dev
-            return dest_root_dev if real == dest_root_dev else real
+        def fake_device(st: os.stat_result) -> int:
+            return real_device(st) + (9999 if st.st_ino == moved_inode else 0)

-        monkeypatch.setattr(replay_mod, "_dev_of", fake_dev_of)
+        monkeypatch.setattr(dest_helper, "_device", fake_device)

         rsync_calls: list[list[str]] = []

```

Change `tests/test_backup.py`:

```diff
diff --git a/tests/test_backup.py b/tests/test_backup.py
index 9376d18..5901974 100644
--- a/tests/test_backup.py
+++ b/tests/test_backup.py
@@ -3229,3 +3229,40 @@ class TestReplayStaysInsideTheDestination:
         assert not (dest / "link").is_symlink()
         assert (dest / "link" / "a.txt").read_text() == "source a"
         assert not (dest / "a.txt").exists()
+
+    def test_a_file_replaced_by_a_folder_with_a_file_moved_into_it(
+        self, tmp_path, basic_options
+    ):
+        # Behavior: when a file is replaced by a folder of the same name and
+        # another file is moved into that folder, the next backup succeeds:
+        # the move is skipped, since the backup still has the file where
+        # the folder must go, and rsync does the rest.
+        # Bug caught: the replay raised NotADirectoryError before rsync ran,
+        # so this run and every later one exited 2 and the backup went
+        # stale until someone intervened (reproduced 2026-11-28).
+        # Expected values: the fixture tree written here.
+        src, dest = tmp_path / "src", tmp_path / "dest"
+        src.mkdir()
+        dest.mkdir()
+        (src / "f").write_text("moved later")
+        (src / "blocker").write_text("a file, for now")
+        (src / "keep").write_text("keep")
+
+        def backup() -> int:
+            return run_backup(
+                source_arg=str(src),
+                destination_arg=str(dest),
+                options=basic_options,
+                args=_args(),
+            )
+
+        assert backup() == 0
+        (src / "blocker").unlink()
+        (src / "blocker").mkdir()
+        os.rename(src / "f", src / "blocker" / "f")
+
+        assert backup() == 0
+
+        assert (dest / "blocker" / "f").read_text() == "moved later"
+        assert not (dest / "f").exists()
+        assert backup() == 0
```

- [ ] **Step 2: Run them and see them fail**

Run: `pixi run test -q --continue-on-collection-errors tests/test_replay.py tests/test_destination.py tests/test_integration.py tests/test_backup.py`
Expected: `5 failed, 137 passed, 1 error`.

- The error: `tests/test_replay.py` cannot import `ReplayPlan` from `irsync.replay`.
- Failed, because the old code is still in place: `test_a_file_replaced_by_a_folder_with_a_file_moved_into_it` (exit 2, fault 4), `test_a_missing_folder_costs_one_lookup_whatever_lies_below` and `test_paths_are_asked_folder_by_folder` (nothing is opened relative to a directory yet), `test_a_root_that_cannot_be_opened_raises_naming_the_root` (the old code names the file, not the root), `test_7th_xdev_refused_via_real_preflight_no_snapshot_persisted` (the old check does not go through `_device`).
- The 137 that pass are **guards**: behaviour this task must keep.

The four fault tests are in `tests/test_replay.py` and cannot run until it imports. They were run against the old code on 2026-11-28 with the import narrowed: all four failed, the swap test because a file landed outside the backup (`outside/f0`).

- [ ] **Step 3: Rewrite `replay.py` around a plan**

Replace the whole of `src/irsync/replay.py` (the planning stays, the filesystem work goes to the helper) with:

```python
"""Plan the renames that replay detected moves on a backup, and tally how they ended."""

from __future__ import annotations

import errno
import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from irsync import dest_helper
from irsync.diff import make_parent_substituter, plan_directory_moves


class CrossDeviceMoveError(OSError):
    """Raised before any rename when a planned move would cross devices.

    Subclass of :class:`OSError` (with ``errno = EXDEV``) so callers that already
    handle generic OS errors keep working. The orchestrator catches this
    explicitly to surface a clear message and avoid the perpetual-retry trap
    where a mid-flight EXDEV would leave dest in partial state.
    """


@dataclass(frozen=True)
class ReplayResult:
    """Counts of operations performed during a replay pass."""

    dirs_moved: int
    files_moved: int
    skipped: int


@dataclass(frozen=True)
class ReplayPlan:
    """The renames that replay a diff's moves, in the order to carry them out.

    Attributes:
        checks: Every path a move starts from or ends at, as the backup has
            it before any rename. The destination examines these for a
            filesystem boundary before it renames anything.
        steps: ``(old, new)`` renames. The first :attr:`dir_steps` rename
            directories, by way of temporary names where two of them form a
            cycle; the rest rename files, each old path already rewritten
            for the directories renamed before it.
        dir_steps: How many of :attr:`steps` rename directories.
    """

    checks: tuple[str, ...]
    steps: tuple[tuple[str, str], ...]
    dir_steps: int


def plan_replay(
    dir_moves: list[tuple[str, str]], file_moves: list[tuple[str, str]]
) -> ReplayPlan:
    """Turn a diff's moves into the ordered renames a destination carries out.

    Pure: nothing is read or written. Directory moves are scheduled by
    :func:`~irsync.diff.plan_directory_moves`, so cycles are broken with
    temporary names (AD-10); file moves follow, each old path rewritten by
    :func:`~irsync.diff.make_parent_substituter` for the directories renamed
    before it.

    Args:
        dir_moves: ``(old, new)`` directory pairs from :class:`irsync.diff.Changes`.
        file_moves: ``(old, new)`` file pairs from :class:`irsync.diff.Changes`.

    Returns:
        The plan; empty when there are no moves.
    """
    dir_steps = plan_directory_moves(dir_moves)
    rewritten = make_parent_substituter(dir_moves)
    file_steps = [(rewritten(old), new) for old, new in file_moves]
    checks = dict.fromkeys(p for move in (*dir_moves, *file_moves) for p in move)
    return ReplayPlan(
        checks=tuple(checks),
        steps=(*dir_steps, *file_steps),
        dir_steps=len(dir_steps),
    )


def tally(plan: ReplayPlan, outcomes: Sequence[str], where: str) -> ReplayResult:
    """Count how a plan's steps ended, logging each one that was skipped.

    Args:
        plan: The plan that was carried out.
        outcomes: One outcome per step, as
            :func:`irsync.dest_helper.run_steps` yields them.
        where: The destination, as text for the log.

    Returns:
        How many directory and file renames were made, and how many steps
        were skipped.
    """
    dirs_moved = files_moved = skipped = 0
    for index, ((old, new), outcome) in enumerate(
        zip(plan.steps, outcomes, strict=True)
    ):
        if outcome == "moved":
            if index < plan.dir_steps:
                dirs_moved += 1
            else:
                files_moved += 1
            continue
        skipped += 1
        if outcome == "symlink":
            # The backup can hold a symlink where the source now has a
            # directory, and a tampered snapshot can name one. Following it
            # would leave the backup, so the step was skipped and rsync
            # transfers the data instead.
            logging.warning(
                "replay: %s -> %s runs through a symlink in the destination %s, "
                "skipping",
                old,
                new,
                where,
            )
        elif outcome == "exists":
            logging.warning(
                "replay: destination exists, skipping: %s in %s", new, where
            )
        else:
            logging.debug("replay: source missing, skipping: %s in %s", old, where)
    return ReplayResult(dirs_moved=dirs_moved, files_moved=files_moved, skipped=skipped)


def os_error(error: OSError, path: Path | str) -> OSError:
    """Return ``error`` again, naming ``path``.

    The helper works with open directories and reports an error without a
    path; a message needs one. Building the error from its number gives the
    matching subclass, such as :class:`PermissionError`.
    """
    number = error.errno or errno.EIO
    return OSError(number, os.strerror(number), str(path))


def apply_moves(
    *,
    dir_moves: list[tuple[str, str]],
    file_moves: list[tuple[str, str]],
    dest_root: Path,
) -> ReplayResult:
    """Apply directory and file moves to a local ``dest_root`` with atomic renames.

    The plan comes from :func:`plan_replay`; :mod:`irsync.dest_helper`
    carries it out and holds the rules: nothing is overwritten (an existing
    destination is left alone and counted as ``skipped``, which makes a
    rerun after a killed replay safe), and a symlinked directory in the
    backup is never followed.

    Args:
        dir_moves: ``(old, new)`` directory pairs from :class:`irsync.diff.Changes`.
        file_moves: ``(old, new)`` file pairs from :class:`irsync.diff.Changes`.
        dest_root: Root of the destination (backup) tree.

    Returns:
        A :class:`ReplayResult` summarizing the outcome.

    Raises:
        CrossDeviceMoveError: When any planned move would cross filesystems
            on the destination. Raised before any rename runs, so dest is
            left untouched.
        OSError: If a rename fails for another reason; it names the path.
            The renames before it were made and stay.
    """
    plan = plan_replay(dir_moves, file_moves)
    try:
        outcomes = list(
            dest_helper.run_steps(
                os.fsencode(dest_root),
                [os.fsencode(p) for p in plan.checks],
                [(os.fsencode(old), os.fsencode(new)) for old, new in plan.steps],
            )
        )
    except dest_helper.CrossDevice as e:
        raise CrossDeviceMoveError(
            errno.EXDEV,
            f"path {dest_root / plan.checks[e.index]} is on a different "
            f"filesystem than dest_root {dest_root}",
        ) from e
    except dest_helper.Failed as e:
        raise os_error(e.error, dest_root / plan.steps[e.index][0]) from e
    except dest_helper.RootUnusable as e:
        raise os_error(e.error, dest_root) from e
    return tally(plan, outcomes, str(dest_root))
```

`_dev_of`, `_preflight_check_xdev`, `_through_symlink` and `_move_no_clobber` are gone: the helper does their work. `CrossDeviceMoveError` and `ReplayResult` are unchanged.

- [ ] **Step 4: Make `LocalDestination` call the helper**

Change `src/irsync/destination.py`:

```diff
diff --git a/src/irsync/destination.py b/src/irsync/destination.py
index 2c27ee9..25b4d85 100644
--- a/src/irsync/destination.py
+++ b/src/irsync/destination.py
@@ -3,12 +3,12 @@
 from __future__ import annotations

 import os
-import stat
 from collections.abc import Iterable
 from dataclasses import dataclass
-from pathlib import Path, PurePosixPath
-from typing import Protocol
+from pathlib import Path
+from typing import Protocol, cast

+from irsync import dest_helper
 from irsync.replay import ReplayResult, apply_moves
 from irsync.snapshot import RowType

@@ -92,19 +92,20 @@ class Destination(Protocol):
         ...


-def _type_of(mode: int) -> RowType:
-    """Classify an ``lstat`` mode as a snapshot row type tag."""
-    if stat.S_ISLNK(mode):
-        return "l"
-    if stat.S_ISDIR(mode):
-        return "d"
-    if stat.S_ISREG(mode):
-        return "f"
-    return "o"
+def _seen(answer: tuple[str, int, int] | None) -> Seen | None:
+    """Turn one of the helper's answers into what :meth:`Destination.look` returns."""
+    if answer is None:
+        return None
+    kind, size, mtime_ns = answer
+    return Seen(type=cast(RowType, kind), size=size, mtime_ns=mtime_ns)


 class LocalDestination:
-    """A destination on a local filesystem, rooted at ``root``."""
+    """A destination on a local filesystem, rooted at ``root``.
+
+    The looking and the renaming are :mod:`irsync.dest_helper`'s, called in
+    this process: the same code a remote destination runs on its own side.
+    """

     def __init__(self, root: Path) -> None:
         """Remember the destination root; nothing is read until asked."""
@@ -116,9 +117,9 @@ class LocalDestination:
         A path is absent when nothing is there, when one of its parents is
         missing or is not a directory, or when one of its parents below the
         root is a symlink: a symlinked directory is never followed, the rule
-        :func:`~irsync.replay.apply_moves` has, since it can lead out of the
-        backup. Each directory on the way is examined once, so a folder the
-        destination lacks costs one ``lstat`` however many paths lie below
+        the replay has, since it can lead out of the backup. A symlink on
+        the way to the root (a symlinked mount point) is fine. A folder the
+        destination lacks is examined once, however many paths lie below
         it. No path means no filesystem access at all.

         Args:
@@ -128,58 +129,29 @@ class LocalDestination:
             One entry per distinct path: what is there, or None.

         Raises:
-            DestinationUnreadable: If an ``lstat`` fails for a reason other
-                than the path's absence, such as a permission or I/O error.
+            DestinationUnreadable: If a path cannot be examined for a reason
+                other than its absence, such as a permission or I/O error.
         """
         wanted = sorted(set(paths))
         if not wanted:
             return {}
-        # Resolved once, so a symlink on the way to the root (a symlinked
-        # mount point) is fine while one below it is not followed.
-        root = self._root.resolve()
-        # Only what the answer needs is kept per path, not the whole
-        # os.stat_result: a first --no-exclude run can ask about a million
-        # rows under a cache folder.
-        examined: dict[str, Seen | None] = {}
-        real_dir: dict[str, bool] = {"": True}
-
-        def lstat(rel: str) -> Seen | None:
-            if rel not in examined:
-                path = root / PurePosixPath(rel)
-                try:
-                    st = os.lstat(path)
-                except (FileNotFoundError, NotADirectoryError):
-                    examined[rel] = None
-                except OSError as e:
-                    raise DestinationUnreadable(str(path), e.strerror or str(e)) from e
-                else:
-                    examined[rel] = Seen(
-                        type=_type_of(st.st_mode),
-                        size=st.st_size,
-                        mtime_ns=st.st_mtime_ns,
-                    )
-            return examined[rel]
-
-        def is_real_dir(rel_dir: str) -> bool:
-            # Walk up to the nearest directory already judged, then judge
-            # each one on the way back down. Iterative, for trees deeper
-            # than the recursion limit (10th-F5).
-            pending: list[str] = []
-            d = rel_dir
-            while d not in real_dir:
-                pending.append(d)
-                d = d.rpartition("/")[0]
-            ok = real_dir[d]
-            for p in reversed(pending):
-                if ok:
-                    there = lstat(p)
-                    ok = there is not None and there.type == "d"
-                real_dir[p] = ok
-            return ok
-
+        try:
+            answers = list(
+                dest_helper.look(
+                    os.fsencode(self._root), [os.fsencode(p) for p in wanted]
+                )
+            )
+        except dest_helper.Failed as e:
+            raise DestinationUnreadable(
+                str(self._root.resolve() / wanted[e.index]),
+                os.strerror(e.error.errno or 0),
+            ) from e
+        except dest_helper.RootUnusable as e:
+            raise DestinationUnreadable(
+                str(self._root), os.strerror(e.error.errno or 0)
+            ) from e
         return {
-            rel: lstat(rel) if is_real_dir(rel.rpartition("/")[0]) else None
-            for rel in wanted
+            path: _seen(answer) for path, answer in zip(wanted, answers, strict=True)
         }

     def replay(
@@ -200,6 +172,7 @@ class LocalDestination:
         Raises:
             CrossDeviceMoveError: If a planned move would cross filesystems
                 on the destination; raised before any rename.
+            OSError: If a rename fails for another reason.
         """
         return apply_moves(
             dir_moves=dir_moves, file_moves=file_moves, dest_root=self._root
```

- [ ] **Step 5: Run the tests and see them pass**

Run: `pixi run test -q tests/test_replay.py tests/test_destination.py tests/test_integration.py tests/test_backup.py`
Expected: `167 passed`. The two fault tests that need a second filesystem use `/dev/shm` and skip where it is absent or on the same filesystem as the temporary directory.

Run: `pixi run test -q`
Expected: `613 passed, 1 skipped`.

Run the swap test ten times, since it races two threads: `for i in 1 2 3 4 5 6 7 8 9 10; do pixi run test -q tests/test_replay.py -k swapped_in | tail -1; done`
Expected: `1 passed` ten times.

- [ ] **Step 6: Gate, then commit**

Run: `pixi run pre-commit run --all-files`
Expected: every hook `Passed`. If ruff or ruff-format changed a file, stage it again and rerun.

Run: `pixi run test-cov`
Expected: ends with `613 passed, 1 skipped` (see the Baseline constraint for the one-higher form).

```bash
git add src/irsync/replay.py \
  src/irsync/destination.py \
  tests/test_replay.py \
  tests/test_destination.py \
  tests/test_integration.py \
  tests/test_backup.py
git status --short
git commit -m "fix: replay moves through the helper, so a symlink put in place mid-replay is never followed

Co-Authored-By: Claude <noreply@anthropic.com>"
```

`git status --short` must list exactly the files above as staged and nothing else staged.

**Guards checked on 2026-11-28:** `sorted(set(paths))` in `LocalDestination.look`; the failing path's index in `DestinationUnreadable`; `index < plan.dir_steps` and `strict=True` in `tally`; the rewritten old path and the original check paths in `plan_replay`; the check path's index in `CrossDeviceMoveError`; the step's path in the `OSError`; the skipped count.

---

### Task 4: The helper answers requests

**Goal:** Add `dest_helper.serve`, which reads one whole request from standard input and writes a reply of fixed words and numbers, and `irsync.remote` with the constant remote command, the preamble and the request encoder, tested by starting a real interpreter the way a remote would.

**Files:**
- Modify: `src/irsync/dest_helper.py`
- Create: `src/irsync/remote.py`
- Modify: `tests/conftest.py`
- Create: `tests/test_helper_wire.py`

**Acceptance Criteria:**
- [ ] `remote.REMOTE_COMMAND` is the constant `python3 -I -c '...'` pinned by `test_it_is_this_constant`, and runs unchanged under every login shell installed
- [ ] `hello`, `look` and `replay` requests get the replies of the design's section 4; names with a newline, a quote and non-UTF-8 bytes arrive intact
- [ ] a request cut short at any byte, a malformed header, an unknown operation and a bad path all end in `bad-request` with nothing renamed
- [ ] a `ctypes.py` planted where the command starts is not imported; a Python below the floor gets the first line and exit status 3 without the helper running
- [ ] the helper parses as Python 3.9, imports only the standard-library modules listed, and uses only the pinned `os` calls
- [ ] `pixi run test -q tests/test_helper_wire.py` ends with `34 passed, 3 skipped` (the skips are zsh, fish and tcsh where they are not installed)
- [ ] `pixi run test -q` ends with `647 passed, 4 skipped`

**Verify:** `pixi run test -q tests/test_helper_wire.py` → `34 passed, 3 skipped`

**Steps:**

- [ ] **Step 1: Name the interpreter that plays the remote's python3**

Change `tests/conftest.py`:

```diff
diff --git a/tests/conftest.py b/tests/conftest.py
index 39de469..7045b4e 100644
--- a/tests/conftest.py
+++ b/tests/conftest.py
@@ -4,6 +4,7 @@ import argparse
 import os
 import random
 import subprocess
+import sys
 from collections.abc import Sequence
 from pathlib import Path

@@ -21,6 +22,13 @@ DRIVE_IDS = ("A", "B", "C", "D")
 SOURCE_DRIVE = DRIVE_IDS[0]
 BACKUP_DRIVE = DRIVE_IDS[-1]

+# The interpreter that plays the remote's python3 wherever a test runs the
+# helper as a remote would. irsync itself needs Python 3.12, the helper only
+# 3.9 (irsync.dest_helper.MIN_PYTHON): point this variable at a 3.9 to prove
+# it, as CI's helper-floor job does. Locally:
+#   pixi exec --spec "python=3.9.*" python -c "import sys; print(sys.executable)"
+HELPER_PYTHON = os.environ.get("IRSYNC_TEST_HELPER_PYTHON") or sys.executable
+

 @pytest.fixture
 def make_tree(tmp_path):
```

- [ ] **Step 2: Write the failing tests**

Create `tests/test_helper_wire.py`:

```python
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
            (b"irsync-request 1 replay 4 2\n", b"irsync-request 1 replay 4 -2\n"),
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

    def test_it_uses_nothing_newer_than_python_3_0(self):
        # Bug caught: an f-string or a walrus in the preamble is a
        # SyntaxError on the very interpreters it exists to report.
        ast.parse(remote.preamble().decode(), feature_version=(3, 4))
        assert b'f"' not in remote.preamble() and b"f'" not in remote.preamble()

    def test_the_default_floor_is_the_helpers(self):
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
        # backup; this list has to be changed on purpose.
        os_names, builtins_called = set(), set()
        for node in ast.walk(_helper_tree()):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id == "os":
                    os_names.add(node.attr)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                builtins_called.add(node.func.id)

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
```

- [ ] **Step 3: Run them and see them fail**

Run: `pixi run test -q tests/test_helper_wire.py`
Expected: an error during collection, `ImportError: cannot import name 'remote' from 'irsync'`.

- [ ] **Step 4: Teach the helper to answer a request**

Change `src/irsync/dest_helper.py`:

```diff
diff --git a/src/irsync/dest_helper.py b/src/irsync/dest_helper.py
index 4616cb0..a9f56e7 100644
--- a/src/irsync/dest_helper.py
+++ b/src/irsync/dest_helper.py
@@ -27,12 +27,23 @@ import os
 import stat
 import sys
 from collections.abc import Callable, Iterator, Sequence
+from typing import BinaryIO

 try:
     import ctypes
 except ImportError:  # a Python built without it: the fallback in _rename applies
     ctypes = None  # type: ignore[assignment]

+FORMAT = 1
+"""The version of the request and reply format (see :func:`serve`).
+
+Both ends always come from the same irsync, since the helper is sent with
+every request, so the format can change with any release.
+"""
+
+MIN_PYTHON = (3, 9)
+"""The oldest Python this file runs on."""
+
 _DIR_FLAGS: int = os.O_DIRECTORY | os.O_CLOEXEC | getattr(os, "O_PATH", os.O_RDONLY)
 """How a directory is opened: as a handle to walk through, never to list.

@@ -509,3 +520,122 @@ def run_steps(
             yield outcome
     finally:
         os.close(root_fd)
+
+
+def resolve_root(text: bytes) -> bytes:
+    """Resolve a remote root as the remote shell resolves it for rsync.
+
+    Args:
+        text: The path as typed after ``host:``.
+
+    Returns:
+        The path to open: the home directory for ``~`` alone, the rest
+        below it for ``~/...``, and anything else unchanged, so that a
+        relative path counts from the directory this process started in,
+        which is where rsync's own remote side starts too.
+    """
+    if text == b"~" or text.startswith(b"~/"):
+        return os.path.expanduser(text)
+    return text
+
+
+def _parse(data: bytes) -> tuple[bytes, bytes, list[bytes], list[int]]:
+    """Take a request apart, refusing one that is not whole.
+
+    Returns:
+        ``(op, root, strings, counts)``: the operation, the root as sent,
+        the strings after the root, and the numbers from the header.
+
+    Raises:
+        BadRequest: If the header is not this format's, the end marker is
+            missing, or the strings are not as many as the header says. A
+            request cut short anywhere fails one of the three.
+    """
+    head, newline, rest = data.partition(b"\n")
+    fields = head.split(b" ")
+    if not newline or fields[:2] != [b"irsync-request", b"%d" % FORMAT]:
+        raise BadRequest("header")
+    if len(fields) < 3 or not all(field.isdigit() for field in fields[3:]):
+        raise BadRequest("header")
+    op, counts = fields[2], [int(field) for field in fields[3:]]
+    if (op, len(counts)) == (b"hello", 0):
+        expected = 0
+    elif (op, len(counts)) == (b"look", 1):
+        expected = counts[0]
+    elif (op, len(counts)) == (b"replay", 2):
+        expected = counts[0] + 2 * counts[1]
+    else:
+        raise BadRequest("operation")
+    if not rest.endswith(b"\0end\n"):
+        raise BadRequest("not whole")
+    root, *strings = rest[: -len(b"\0end\n")].split(b"\0")
+    if len(strings) != expected:
+        raise BadRequest("count")
+    return op, root, strings, counts
+
+
+def serve(stdin: BinaryIO, stdout: BinaryIO) -> None:
+    """Answer one request.
+
+    A request is a header line, the root and the other strings each ended
+    by a NUL, and a closing line::
+
+        irsync-request 1 <op> <counts>
+        <root>NUL <string>NUL ... end
+
+    ``hello`` has no counts and no strings. ``look <n>`` has ``n`` paths.
+    ``replay <c> <s>`` has ``c`` paths to check, then ``s`` steps of two
+    strings each, old and new.
+
+    The whole request is read and checked before anything is done, so one
+    that was cut short changes nothing. The reply is ASCII lines: one per
+    item, in the order asked (``-`` or ``<type> <size> <mtime_ns>`` for a
+    look; ``moved``, ``missing``, ``exists`` or ``symlink`` for a replay),
+    then one final line:
+
+    - ``ok``: every item was answered;
+    - ``failed <errno>``: the next item could not be done;
+    - ``xdev <index>``: before any step, that check path is on another
+      filesystem;
+    - ``root <errno>``: before any item, the root cannot be opened;
+    - ``bad-request``: before any item, the request was not whole or named
+      a path that is not a plain relative one.
+
+    No line carries a file name or free text. The line that opens a reply,
+    with the format and Python versions, is written by the caller's
+    preamble before this file is even read (see :mod:`irsync.remote`).
+
+    Args:
+        stdin: Where the request is read from, to its end.
+        stdout: Where the reply is written.
+    """
+
+    def say(line: str) -> None:
+        stdout.write(line.encode("ascii") + b"\n")
+
+    try:
+        op, root, strings, counts = _parse(stdin.read())
+        root = resolve_root(root)
+        if op == b"look":
+            for answer in look(root, strings):
+                say("-" if answer is None else "%s %d %d" % answer)
+        elif op == b"replay":
+            checks, flat = strings[: counts[0]], strings[counts[0] :]
+            steps = [(flat[i], flat[i + 1]) for i in range(0, len(flat), 2)]
+            for outcome in run_steps(root, checks, steps):
+                say(outcome)
+    except BadRequest:
+        say("bad-request")
+    except RootUnusable as e:
+        say("root %d" % (e.error.errno or 0))
+    except CrossDevice as e:
+        say("xdev %d" % e.index)
+    except Failed as e:
+        say("failed %d" % (e.error.errno or 0))
+    else:
+        say("ok")
+    stdout.flush()
+
+
+if __name__ == "__main__":
+    serve(sys.stdin.buffer, sys.stdout.buffer)
```

`serve` reads standard input to its end before it does anything, and `_parse` refuses a request whose strings do not match the header's counts or that lacks the closing `end` line. A request cut short anywhere fails one of those, so nothing is renamed. Do not pair the steps with `zip`: ruff then asks for `zip(strict=...)`, which is a `TypeError` on Python 3.9.

- [ ] **Step 5: Write what is sent to a remote**

Create `src/irsync/remote.py`:

```python
"""Reach a remote backup: what is sent to it over ssh, and how.

irsync runs one fixed command on the remote, :data:`REMOTE_COMMAND`. It is
the only text a remote shell ever parses. Everything else travels on that
command's standard input, each part exactly as long as the number before it
says:

1. the preamble, a few lines every Python 3 can run, which opens the reply
   with the format and Python versions and stops there on a Python too old
   for the helper;
2. the helper, the source of :mod:`irsync.dest_helper` as it is packaged;
3. one request, which the helper reads to its end.

So code and data never mix, nothing is written on the remote, and the
helper is always this irsync's own (2026-11-28 design, section 3).
"""

from __future__ import annotations

import functools
from collections.abc import Sequence
from importlib import resources

from irsync import dest_helper

LOADER = "import sys;exec(sys.stdin.buffer.read(int(sys.stdin.buffer.readline())))"
"""The Python the remote command runs: read a length, then run that much of stdin."""

REMOTE_COMMAND = f"python3 -I -c '{LOADER}'"
"""The command irsync runs on the remote. A constant: nothing is ever
interpolated into it. ``-I`` is isolated mode, which keeps the directory the
command starts in, the user's site directory and every ``PYTHON*`` variable
out of the interpreter, so a file planted in the login directory is not
imported in place of the standard library."""


def preamble(min_python: tuple[int, int] = dest_helper.MIN_PYTHON) -> bytes:
    """Return the first program sent to the remote.

    It must run on any Python 3, so it uses nothing newer than 3.0. It
    writes the reply's first line, exits with status 3 on a Python older
    than ``min_python``, and otherwise reads the helper and runs it.

    Args:
        min_python: The oldest ``(major, minor)`` that may run the helper.
            Only tests pass anything but the default.
    """
    return (
        "import sys\n"
        "o=sys.stdout.buffer\n"
        f"o.write(('irsync-helper {dest_helper.FORMAT} %d.%d\\n'"
        "%sys.version_info[:2]).encode('ascii'))\n"
        f"if sys.version_info<{min_python!r}:sys.exit(3)\n"
        "i=sys.stdin.buffer\n"
        "exec(compile(i.read(int(i.readline())),'irsync-dest-helper','exec'))\n"
    ).encode("ascii")


@functools.cache
def helper_source() -> bytes:
    """Return the helper's source, read from the installed package."""
    return resources.files("irsync").joinpath("dest_helper.py").read_bytes()


def _framed(part: bytes) -> bytes:
    """Put a part's length in front of it, as the loader and the preamble read it."""
    return b"%d\n" % len(part) + part


def program() -> bytes:
    """Return what precedes every request on the remote command's standard input."""
    return _framed(preamble()) + _framed(helper_source())


def encode_request(
    op: str, root: bytes, strings: Sequence[bytes] = (), counts: Sequence[int] = ()
) -> bytes:
    """Encode one request as :func:`irsync.dest_helper.serve` reads it.

    Args:
        op: ``"hello"``, ``"look"`` or ``"replay"``.
        root: The backup root, as typed after ``host:``.
        strings: The paths of the request, none containing a NUL.
        counts: The numbers of the header: none for ``hello``, the number
            of paths for ``look``, the numbers of check paths and of steps
            for ``replay``.

    Returns:
        The request's bytes.
    """
    head = " ".join(["irsync-request", str(dest_helper.FORMAT), op, *map(str, counts)])
    body = b"".join(string + b"\0" for string in (root, *strings))
    return head.encode("ascii") + b"\n" + body + b"end\n"
```

- [ ] **Step 6: Run the tests and see them pass**

Run: `pixi run test -q tests/test_helper_wire.py`
Expected: `34 passed, 3 skipped`.

Run: `pixi run test -q`
Expected: `647 passed, 4 skipped`.

Now with a real Python 3.9 as the remote's interpreter:

```bash
pixi exec --spec "python=3.9.*" python -c "import sys; print(sys.executable)"
```

It prints a path. Run `IRSYNC_TEST_HELPER_PYTHON=<that path> pixi run test -q tests/test_helper_wire.py`.
Expected: `34 passed, 3 skipped`. If `pixi exec` cannot fetch a 3.9 here, say so in your report; Task 8's CI job covers it.

- [ ] **Step 7: Gate, then commit**

Run: `pixi run pre-commit run --all-files`
Expected: every hook `Passed`. If ruff or ruff-format changed a file, stage it again and rerun.

Run: `pixi run test-cov`
Expected: ends with `647 passed, 4 skipped` (see the Baseline constraint for the one-higher form).

```bash
git add src/irsync/dest_helper.py \
  src/irsync/remote.py \
  tests/conftest.py \
  tests/test_helper_wire.py
git status --short
git commit -m "feat: let the helper answer one request on standard input

Co-Authored-By: Claude <noreply@anthropic.com>"
```

`git status --short` must list exactly the files above as staged and nothing else staged.

**Guards checked on 2026-11-28:** the end-marker test, the count test, the format number, the `isdigit` test and the unknown-operation branch in `_parse`; `resolve_root`; the check paths handed to `run_steps`; `say("bad-request")`; `-I` in the remote command; the version test in the preamble.

**Checked once by hand on 2026-11-28, not by the suite:** the remote command under zsh, fish and tcsh (`pixi exec --spec zsh ...`, and so on): each gave `irsync-helper 1 3.13` and `ok`. Real Python 3.8, 3.7 and 3.6 against the preamble: each printed its version line and exited with status 3.

---

### Task 5: One ssh command, and no host that reads as an option

**Goal:** Build ssh's argument list in one place (`irsync.ssh`) for rsync's `-e` and for the helper, and refuse a remote endpoint whose user or host begins with `-` when the endpoints are resolved.

**Files:**
- Create: `src/irsync/ssh.py`
- Modify: `src/irsync/paths.py`
- Modify: `src/irsync/options.py`
- Modify: `src/irsync/rsync_runner.py`
- Create: `tests/test_ssh.py`
- Modify: `tests/test_paths.py`
- Modify: `tests/test_options.py`
- Modify: `tests/test_remote_destination.py`

**Acceptance Criteria:**
- [ ] `ssh_program(port, key)` is `ssh` plus `-p` and `-i` only when given; `rsync_rsh` is the same list as one string that rsync splits back into it, equal to what 0.2.0 built
- [ ] `build_rsync_command` takes its `-e` value from `rsync_rsh`
- [ ] `check_remote` raises `ValueError` for a user or host beginning with `-` and accepts a dash anywhere else
- [ ] `resolve_endpoints` refuses such an endpoint as source or as destination, and `run_backup` raises before any process is started
- [ ] `pixi run test -q` ends with `670 passed, 4 skipped`

**Verify:** `pixi run test -q tests/test_ssh.py tests/test_paths.py tests/test_options.py tests/test_remote_destination.py` → `110 passed`

**Steps:**

- [ ] **Step 1: Write the failing tests**

Create `tests/test_ssh.py`:

```python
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
```

Change `tests/test_paths.py`:

```diff
diff --git a/tests/test_paths.py b/tests/test_paths.py
index 2a1a60d..db14613 100644
--- a/tests/test_paths.py
+++ b/tests/test_paths.py
@@ -2,7 +2,13 @@ from pathlib import Path

 import pytest

-from irsync.paths import ensure_local_dir, is_rsync_remote, with_trailing_slash
+from irsync.paths import (
+    check_remote,
+    ensure_local_dir,
+    is_rsync_remote,
+    split_remote,
+    with_trailing_slash,
+)


 class TestIsRsyncRemote:
@@ -37,6 +43,50 @@ class TestIsRsyncRemote:
         assert is_rsync_remote(Path("/local/path")) is False


+class TestSplitRemote:
+    @pytest.mark.parametrize(
+        ("spec", "expected"),
+        [
+            ("host:/path", ("host", "/path")),
+            ("user@host:relative/path", ("user@host", "relative/path")),
+            ("host:/path:with:colons", ("host", "/path:with:colons")),
+            ("host:~/x", ("host", "~/x")),
+            ("host::module/x", ("host", ":module/x")),
+        ],
+    )
+    def test_splits_at_the_first_colon(self, spec, expected):
+        # Bug caught: splitting at the last colon would take part of a path
+        # that contains one for the host.
+        assert split_remote(spec) == expected
+
+
+class TestCheckRemote:
+    @pytest.mark.parametrize(
+        "spec",
+        [
+            "-oProxyCommand=reboot:/x",
+            "user@-oProxyCommand=reboot:/x",
+            "-luser@host:/x",
+            "-:/x",
+        ],
+    )
+    def test_a_user_or_host_that_begins_with_a_dash_is_refused(self, spec):
+        # Behavior: ssh reads an argument beginning with "-" as an option
+        # wherever it stands, so such a user or host is refused.
+        # Bug caught: rsync 3.4.1 handed "-oProxyCommand=reboot" to ssh as
+        # an option (seen 2026-11-27), which runs a command on this machine.
+        assert is_rsync_remote(spec)
+        with pytest.raises(ValueError, match="must not begin with '-'"):
+            check_remote(spec)
+
+    @pytest.mark.parametrize(
+        "spec", ["host:/x", "user@host:/x", "my-host:/x", "u-1@h-2.example:/-x"]
+    )
+    def test_a_dash_anywhere_else_is_fine(self, spec):
+        # Bug caught: refusing every dash would refuse most real host names.
+        check_remote(spec)
+
+
 class TestWithTrailingSlash:
     def test_local_already_trailing(self):
         assert with_trailing_slash("/foo/bar/", remote=False) == "/foo/bar/"
```

Change `tests/test_options.py`:

```diff
diff --git a/tests/test_options.py b/tests/test_options.py
index 8468230..ac227d3 100644
--- a/tests/test_options.py
+++ b/tests/test_options.py
@@ -169,6 +169,23 @@ class TestResolveEndpoints:
         with pytest.raises(ValueError, match="emote-to-remote"):
             resolve_endpoints("u@h:/a", "u@h:/b", basic_options)

+    @pytest.mark.parametrize("side", ["source", "destination"])
+    def test_a_remote_whose_host_begins_with_a_dash_is_rejected(
+        self, basic_options, tmp_path, side
+    ):
+        # Behavior: a remote endpoint that ssh would read as an option is
+        # refused when the endpoints are resolved, on either side, before
+        # anything is started.
+        # Bug caught: checking only the destination would let a remote
+        # source through to rsync, which hands the host to ssh.
+        hostile = "-oProxyCommand=reboot:/x"
+        args = (
+            (hostile, str(tmp_path)) if side == "source" else (str(tmp_path), hostile)
+        )
+
+        with pytest.raises(ValueError, match="must not begin with '-'"):
+            resolve_endpoints(*args, basic_options)
+
     def test_source_inside_dest_rejected(self, basic_options, tmp_path):
         outer = tmp_path / "outer"
         outer.mkdir()
```

Change `tests/test_remote_destination.py`:

```diff
diff --git a/tests/test_remote_destination.py b/tests/test_remote_destination.py
index 5f01f98..42e4a33 100644
--- a/tests/test_remote_destination.py
+++ b/tests/test_remote_destination.py
@@ -9,6 +9,8 @@ sees a remote destination, which is the code path under test.
 import logging
 from pathlib import Path

+import pytest
+
 from irsync.backup import EXIT_REFUSED, run_backup
 from irsync.snapshot import LOCKFILE_NAME, SNAPSHOT_FILENAME

@@ -203,3 +205,28 @@ class TestRemoteDestinationClaimsNoMoves:
         listed = [ln for ln in lines if ln[:4] in ("  ~ ", "  + ", "  - ")]
         assert listed == ["  + docs/new.txt"]
         assert (dest / "unfinished_downloads" / "part").read_text() == "grown since"
+
+
+class TestAHostThatLooksLikeAnOption:
+    def test_it_is_refused_before_any_process_starts(
+        self, tmp_path, basic_options, monkeypatch
+    ):
+        # Behavior: a destination whose host begins with "-" is refused
+        # while the endpoints are resolved; neither rsync nor ssh is started.
+        # Bug caught: rsync hands such a host to ssh as an option
+        # (-oProxyCommand runs a command on this machine).
+        import subprocess
+
+        def no_process(*_args, **_kwargs):
+            raise AssertionError("a process was started")
+
+        monkeypatch.setattr(subprocess, "Popen", no_process)
+        src, _dest = _tree(tmp_path, "a")
+
+        with pytest.raises(ValueError, match="must not begin with '-'"):
+            run_backup(
+                source_arg=str(src),
+                destination_arg="-oProxyCommand=reboot:/tmp/x",
+                options=basic_options,
+                args=_args(),
+            )
```

- [ ] **Step 2: Run them and see them fail**

Run: `pixi run test -q --continue-on-collection-errors tests/test_ssh.py tests/test_paths.py tests/test_options.py tests/test_remote_destination.py`
Expected: `3 failed, 66 passed, 2 errors`.

- The errors: `No module named 'irsync.ssh'`, and `cannot import name 'check_remote' from 'irsync.paths'`.
- Failed: both cases of `test_a_remote_whose_host_begins_with_a_dash_is_rejected` (nothing is raised), and `test_it_is_refused_before_any_process_starts` (the run gets as far as starting a process).
- The 66 that pass are **guards**.

- [ ] **Step 3: Write the ssh module**

Create `src/irsync/ssh.py`:

```python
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
```

- [ ] **Step 4: Split and check a remote endpoint**

Change `src/irsync/paths.py`:

```diff
diff --git a/src/irsync/paths.py b/src/irsync/paths.py
index ef1c815..a35ecc2 100644
--- a/src/irsync/paths.py
+++ b/src/irsync/paths.py
@@ -21,6 +21,42 @@ def is_rsync_remote(spec: str | Path) -> bool:
     return bool(REMOTE_RSYNC_RE.match(os.fspath(spec)))


+def split_remote(spec: str | Path) -> tuple[str, str]:
+    """Split an rsync remote endpoint at its first colon.
+
+    Args:
+        spec: A remote endpoint, ``[user@]host:path``.
+
+    Returns:
+        ``(userhost, path)``: what names the machine, and the path on it as
+        typed.
+    """
+    userhost, _, path = os.fspath(spec).partition(":")
+    return userhost, path
+
+
+def check_remote(spec: str | Path) -> None:
+    """Refuse a remote endpoint whose user or host ssh would read as an option.
+
+    ssh takes an argument that begins with ``-`` as an option wherever it
+    stands, and rsync hands the host to ssh as it is. A host such as
+    ``-oProxyCommand=...`` would run a command on this machine.
+
+    Args:
+        spec: A remote endpoint, ``[user@]host:path``.
+
+    Raises:
+        ValueError: If the user or the host begins with ``-``.
+    """
+    userhost, _path = split_remote(spec)
+    host = userhost.rpartition("@")[2]
+    if userhost.startswith("-") or host.startswith("-"):
+        raise ValueError(
+            f"Refusing the remote endpoint {os.fspath(spec)!r}: a user or host "
+            "name must not begin with '-', which ssh would read as an option."
+        )
+
+
 def ensure_local_dir(pathlike: str | Path) -> Path:
     """Validate that a local path exists and is a directory; return its resolved form.

@@ -54,7 +90,7 @@ def with_trailing_slash(spec: str | Path, *, remote: bool) -> str:
     """
     s = os.fspath(spec)
     if remote:
-        userhost, path = s.split(":", 1)
+        userhost, path = split_remote(s)
         if not path.endswith("/"):
             path += "/"
         return f"{userhost}:{path}"
```

Change `src/irsync/options.py`:

```diff
diff --git a/src/irsync/options.py b/src/irsync/options.py
index 3025418..b7766b9 100644
--- a/src/irsync/options.py
+++ b/src/irsync/options.py
@@ -7,7 +7,7 @@ from pathlib import Path

 from drivecfg import Drive, DriveConfig, UnknownDriveError

-from irsync.paths import ensure_local_dir, is_rsync_remote
+from irsync.paths import check_remote, ensure_local_dir, is_rsync_remote

 ALL_ARG = "ALL"
 """Source argument meaning "every entry in the configured backup order"."""
@@ -327,8 +327,9 @@ def resolve_endpoints(

     Raises:
         ValueError: If the args are invalid (missing dest, unconfigured
-            drive or endpoint, no config loaded, remote-to-remote, recursive
-            paths, identical paths).
+            drive or endpoint, no config loaded, remote-to-remote, a remote
+            user or host that begins with ``-``, recursive paths, identical
+            paths).
         FileNotFoundError: If a local source/dest path does not exist.
         NotADirectoryError: If a local source/dest is not a directory.
     """
@@ -365,6 +366,9 @@ def resolve_endpoints(
             "Remote-to-remote rsync is not supported by this wrapper "
             "(exactly one side must be local)."
         )
+    for endpoint, is_remote in ((source, source_is_remote), (dest, dest_is_remote)):
+        if is_remote:
+            check_remote(endpoint)

     if not source_is_remote:
         source = ensure_local_dir(source)
```

Change `src/irsync/rsync_runner.py` (`shlex` is no longer used there):

```diff
diff --git a/src/irsync/rsync_runner.py b/src/irsync/rsync_runner.py
index d397295..611ef81 100644
--- a/src/irsync/rsync_runner.py
+++ b/src/irsync/rsync_runner.py
@@ -8,7 +8,6 @@ import fnmatch
 import logging
 import os
 import re
-import shlex
 import signal
 import subprocess  # noqa: S404 — invoking rsync is the whole point of this module
 import sys
@@ -21,6 +20,7 @@ from irsync.snapshot import (
     SNAPSHOT_FILENAME,
     SNAPSHOT_TEMPFILE_PREFIX,
 )
+from irsync.ssh import rsync_rsh


 def build_rsync_command(
@@ -72,12 +72,7 @@ def build_rsync_command(
     is_remote_source = ":" in source and not source.startswith("/")
     is_remote_dest = ":" in dest and not dest.startswith("/")
     if is_remote_source or is_remote_dest:
-        ssh_cmd = "ssh"
-        if ssh_port is not None:
-            ssh_cmd += f" -p {ssh_port}"
-        if ssh_key is not None:
-            ssh_cmd += f" -i {shlex.quote(os.fspath(ssh_key))}"
-        cmd.extend(["-e", ssh_cmd])
+        cmd.extend(["-e", rsync_rsh(ssh_port, ssh_key)])

     # Anchor each pattern with a leading "/" so only the file at the source
     # root is excluded; without the anchor, rsync's pattern matches the
```

- [ ] **Step 5: Run the tests and see them pass**

Run: `pixi run test -q tests/test_ssh.py tests/test_paths.py tests/test_options.py tests/test_remote_destination.py`
Expected: `110 passed`.

Run: `pixi run test -q`
Expected: `670 passed, 4 skipped`.

- [ ] **Step 6: Gate, then commit**

Run: `pixi run pre-commit run --all-files`
Expected: every hook `Passed`. If ruff or ruff-format changed a file, stage it again and rerun.

Run: `pixi run test-cov`
Expected: ends with `670 passed, 4 skipped` (see the Baseline constraint for the one-higher form).

```bash
git add src/irsync/ssh.py \
  src/irsync/paths.py \
  src/irsync/options.py \
  src/irsync/rsync_runner.py \
  tests/test_ssh.py \
  tests/test_paths.py \
  tests/test_options.py \
  tests/test_remote_destination.py
git status --short
git commit -m "feat: build the ssh command in one place and refuse a host that reads as an option

Co-Authored-By: Claude <noreply@anthropic.com>"
```

`git status --short` must list exactly the files above as staged and nothing else staged.

**Guards checked on 2026-11-28:** each half of the `-` test in `check_remote`; the `check_remote` call and its covering both endpoints in `resolve_endpoints`; `shlex.join` in `rsync_rsh`; `str(ssh_port)`.

**Why this is here:** rsync 3.4.1 hands a host operand that begins with `-` to ssh as an option (seen 2026-11-27 with an ssh that logs its arguments: `-oProxyCommand=reboot`). irsync 0.2.0 does not get that far in the one case tried, because rsync reads the argument as an option of its own and stops. The helper starts ssh itself, so the name is refused before either program sees it.

---

### Task 6: A remote destination over ssh

**Goal:** Add `remote.call`, which runs the helper once over ssh and checks its reply line by line, and `RemoteDestination`, the second implementation of the `Destination` interface, which now also has `ready()`.

**Files:**
- Modify: `src/irsync/remote.py`
- Modify: `src/irsync/destination.py`
- Modify: `tests/conftest.py`
- Create: `tests/test_remote.py`
- Modify: `tests/test_destination.py`

**Acceptance Criteria:**
- [ ] `helper_command(userhost, port, key)` is `ssh_program` plus `-T -x -a -o ClearAllForwardings=yes -- userhost` and the constant remote command as one argument
- [ ] `read_reply` accepts exactly the grammar of the design's section 4, reads at most 65 bytes of a line and no more items than asked, and stops at the first line that fails
- [ ] `call` raises `HelperUnavailable` when nothing comes back with a status other than 255 or the Python is older than 3.9, `Unreachable` when the output ends early with status 255, and `NotUnderstood` for anything else off the grammar, with the remote's text escaped; it returns within seconds from a remote that never stops talking and ends a remote that will not exit
- [ ] `RemoteDestination.look` and `.replay` give what `LocalDestination` gives on the same tree, start no ssh for nothing to ask or rename, and turn `failed`, `xdev` and `root` replies into `DestinationUnreadable`, `CrossDeviceMoveError` and path-naming `OSError`s
- [ ] `ready()` makes one connection, and none after a look that succeeded; `~name` paths and daemon syntax raise `HelperUnavailable` without a connection
- [ ] `pixi run test -q` ends with `740 passed, 4 skipped`

**Verify:** `pixi run test -q tests/test_remote.py tests/test_destination.py` → `81 passed`

**Steps:**

- [ ] **Step 1: Give the stand-in remote a python3, and a record of its calls**

Change `tests/conftest.py`:

```diff
diff --git a/tests/conftest.py b/tests/conftest.py
index 7045b4e..1d407d1 100644
--- a/tests/conftest.py
+++ b/tests/conftest.py
@@ -204,7 +204,9 @@ def inode_for(path: Path) -> int:

 _STAND_IN_SSH = """#!/bin/sh
 # Stand-in for ssh in tests: drop the options and the host name, then run
-# the remote command on this machine through a shell, as sshd would.
+# the remote command on this machine through a shell, as sshd would. With
+# IRSYNC_TEST_SSH_LOG set, each call is recorded there first, one line each.
+if [ -n "$IRSYNC_TEST_SSH_LOG" ]; then echo "$*" >> "$IRSYNC_TEST_SSH_LOG"; fi
 while [ $# -gt 0 ]; do
   case "$1" in
     -p|-i|-l|-o) shift 2 ;;
@@ -216,6 +218,23 @@ exec sh -c "$*"
 """


+REMOTE_BIN = "stand-in-bin"
+"""The directory, under a test's ``tmp_path``, that plays the remote's ``PATH``."""
+
+
+def remote_python(tmp_path: Path, body: str) -> None:
+    """Make the stand-in remote's ``python3`` a shell script with this body.
+
+    Args:
+        tmp_path: The test's ``tmp_path``, which holds the stand-in ``PATH``.
+        body: Shell commands; for example ``exit 127`` after a message on
+            standard error plays a remote that has no ``python3``.
+    """
+    python3 = tmp_path / REMOTE_BIN / "python3"
+    python3.write_text(f"#!/bin/sh\n{body}\n")
+    python3.chmod(0o755)
+
+
 @pytest.fixture
 def remote_host(tmp_path, monkeypatch):
     """Make ``<host>:/path`` reach this machine, and return the host name.
@@ -223,14 +242,17 @@ def remote_host(tmp_path, monkeypatch):
     Puts a stand-in ``ssh`` first on ``PATH``, so rsync treats the
     destination as remote while the "remote" rsync runs locally. irsync sees
     a remote destination (a string, never a ``Path``), which is the code
-    path under test. Skips when this rsync cannot be driven that way, rather
-    than failing for a reason that has nothing to do with irsync.
+    path under test. The "remote" also has a ``python3``, which is
+    ``HELPER_PYTHON``, for irsync's helper; :func:`remote_python` replaces
+    it. Skips when this rsync cannot be driven that way, rather than
+    failing for a reason that has nothing to do with irsync.
     """
-    bindir = tmp_path / "stand-in-bin"
+    bindir = tmp_path / REMOTE_BIN
     bindir.mkdir()
     ssh = bindir / "ssh"
     ssh.write_text(_STAND_IN_SSH)
     ssh.chmod(0o755)
+    remote_python(tmp_path, f'exec "{HELPER_PYTHON}" "$@"')
     monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
     probe_src = tmp_path / "ssh-probe-src"
     probe_src.mkdir()
@@ -248,3 +270,24 @@ def remote_host(tmp_path, monkeypatch):
             f"{result.stderr.strip()}"
         )
     return "standin"
+
+
+@pytest.fixture
+def ssh_calls(remote_host, tmp_path, monkeypatch):
+    """Return a function that lists what the stand-in ssh has been asked to run.
+
+    Each call is ``"helper"`` (irsync's remote command) or ``"rsync"``, in
+    order. The probe ``remote_host`` makes is not counted.
+    """
+    log = tmp_path / "ssh-calls.log"
+    monkeypatch.setenv("IRSYNC_TEST_SSH_LOG", str(log))
+
+    def calls() -> list[str]:
+        if not log.exists():
+            return []
+        return [
+            "helper" if "python3 -I -c" in line else "rsync"
+            for line in log.read_text().splitlines()
+        ]
+
+    return calls
```

`remote_python` rewrites the stand-in's `python3` as a shell script, which is how a test plays a remote that has no Python or that prints text at login. `ssh_calls` reads what the stand-in `ssh` logged: one line per call.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_remote.py`:

```python
"""irsync.remote: the ssh command, the reply grammar, and what a broken remote gets."""

import io
import os
import sys
import time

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

from .conftest import HELPER_PYTHON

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
                b"f 5 1700000000123456789\n-\nd 4096 -1\nl 3 0\no 0 7\nok\n",
                LOOK_ITEM,
                Reply(
                    (
                        b"f 5 1700000000123456789",
                        b"-",
                        b"d 4096 -1",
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
            (b"xdev 2\n", STEP_ITEM, Reply((), b"xdev", 2)),
            (b"root 13\n", LOOK_ITEM, Reply((), b"root", 13)),
            (b"bad-request\n", LOOK_ITEM, Reply((), b"bad-request", 0)),
        ],
    )
    def test_every_line_of_the_grammar(self, text, item, expected):
        # Behavior: item lines up to a final line; the final line's word
        # and number.
        # Bug caught: a parser that took "failed 13" for an item, or lost
        # the number, would report a failed replay as done.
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
```

Change `tests/test_destination.py`:

```diff
diff --git a/tests/test_destination.py b/tests/test_destination.py
index 4e74a9b..118d766 100644
--- a/tests/test_destination.py
+++ b/tests/test_destination.py
@@ -6,8 +6,16 @@ from pathlib import Path
 import pytest

 from irsync import dest_helper
-from irsync.destination import DestinationUnreadable, LocalDestination, Seen
-from irsync.replay import ReplayResult
+from irsync.destination import (
+    DestinationUnreadable,
+    LocalDestination,
+    RemoteDestination,
+    Seen,
+)
+from irsync.remote import HelperUnavailable, NotUnderstood, Reply
+from irsync.replay import CrossDeviceMoveError, ReplayResult
+
+from .conftest import remote_python, tree_signature

 _T = 1_700_000_000_123_456_789

@@ -229,3 +237,302 @@ class TestReplay:
         assert result == ReplayResult(dirs_moved=0, files_moved=1, skipped=0)
         assert (tmp_path / "new" / "f.bin").read_bytes() == b"payload"
         assert not (tmp_path / "old" / "f.bin").exists()
+
+
+def _both_trees(tmp_path: Path) -> tuple[Path, Path]:
+    """Create two identical backups, one to be used locally and one "remotely"."""
+    roots = tmp_path / "local", tmp_path / "remote"
+    for root in roots:
+        _file(root / "old" / "f.bin", b"payload")
+        _file(root / "a" / "movie.mkv", b"12345")
+        _file(root / "taken", b"kept")
+        (root / "b").mkdir()
+        os.symlink("a", root / "link")
+    return roots
+
+
+class TestRemoteDestination:
+    """Through the stand-in ssh: the helper really runs, as a remote would run it."""
+
+    def test_look_answers_as_a_local_destination_does(self, tmp_path, remote_host):
+        # Behavior: the same paths get the same answers from a remote
+        # destination as from a local one looking at the same tree.
+        # Bug caught: a size and mtime swapped on the way back, or answers
+        # attached to the wrong paths, would make irsync describe a remote
+        # backup wrongly while every local test passes.
+        # Expected values: the 5-byte file and the mtime set by hand; a
+        # path behind the symlinked folder is absent.
+        _local, far = _both_trees(tmp_path)
+        paths = ["a/movie.mkv", "old", "link", "link/movie.mkv", "nope", "taken"]
+
+        seen = RemoteDestination(f"{remote_host}:{far}").look(reversed(paths))
+
+        assert seen == LocalDestination(far).look(paths)
+        assert seen["a/movie.mkv"] == Seen(type="f", size=5, mtime_ns=_T)
+        assert seen["link/movie.mkv"] is None and seen["nope"] is None
+        assert seen["link"] is not None and seen["link"].type == "l"
+
+    def test_replay_does_what_a_local_destination_does(self, tmp_path, remote_host):
+        # Behavior: the same moves give the same counts and the same tree,
+        # with the same inode kept (a rename, not a copy).
+        # Bug caught: the check paths sent where the steps belong (the file
+        # in the renamed folder would then be looked for at its old path
+        # and skipped), steps sent out of order, or old and new swapped.
+        # Expected values: one directory rename, two file renames (one of
+        # them inside the renamed folder), and one skipped (its target is
+        # taken).
+        local, far = _both_trees(tmp_path)
+        inode = (far / "a" / "movie.mkv").stat().st_ino
+        moves = dict(
+            dir_moves=[("old", "new")],
+            file_moves=[
+                ("a/movie.mkv", "b/movie.mkv"),
+                ("old/f.bin", "new/g.bin"),
+                ("link", "taken"),
+            ],
+        )
+
+        result = RemoteDestination(f"{remote_host}:{far}").replay(**moves)
+
+        assert result == LocalDestination(local).replay(**moves)
+        assert result == ReplayResult(dirs_moved=1, files_moved=2, skipped=1)
+        assert (far / "new" / "g.bin").read_bytes() == b"payload"
+        assert tree_signature(far) == tree_signature(local)
+        assert (far / "b" / "movie.mkv").stat().st_ino == inode
+
+    def test_a_relative_destination_is_where_the_remote_command_starts(
+        self, tmp_path, remote_host, monkeypatch
+    ):
+        # Behavior: host:backups/x is looked at relative to the directory
+        # the remote command starts in, where rsync writes it.
+        # Bug caught: sending an absolute path made up locally would look
+        # at a path that means something else on the remote.
+        _file(tmp_path / "login" / "backups" / "x" / "f.bin", b"12345")
+        monkeypatch.chdir(tmp_path / "login")
+
+        seen = RemoteDestination(f"{remote_host}:backups/x").look(["f.bin"])
+
+        assert seen == {"f.bin": Seen(type="f", size=5, mtime_ns=_T)}
+
+    @pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
+    def test_a_folder_that_cannot_be_read_names_the_remote_path(
+        self, tmp_path, remote_host
+    ):
+        # Behavior: the failure names the path as the user would type it,
+        # host and all, with the reason worded locally from its number.
+        # Bug caught: a wrong position would name another path; a reason
+        # taken from the remote's own text could carry anything.
+        _file(tmp_path / "far" / "a.txt")
+        locked = tmp_path / "far" / "locked"
+        _file(locked / "f.bin")
+        locked.chmod(0)
+        try:
+            with pytest.raises(DestinationUnreadable) as excinfo:
+                RemoteDestination(f"{remote_host}:{tmp_path / 'far'}/").look(
+                    ["locked/f.bin", "a.txt"]
+                )
+        finally:
+            locked.chmod(0o755)
+
+        assert excinfo.value.path == f"{remote_host}:{tmp_path / 'far'}/locked/f.bin"
+        assert excinfo.value.reason == "Permission denied"
+
+    @pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
+    def test_a_root_that_cannot_be_opened_is_unreadable_not_empty(
+        self, tmp_path, remote_host
+    ):
+        # Behavior: a root that exists but cannot be opened fails the look,
+        # naming the destination.
+        # Bug caught: answering "absent" for every path under it would list
+        # a whole remote backup as created.
+        (tmp_path / "locked" / "root").mkdir(parents=True)
+        (tmp_path / "locked").chmod(0)
+        spec = f"{remote_host}:{tmp_path / 'locked' / 'root'}"
+        try:
+            with pytest.raises(DestinationUnreadable) as excinfo:
+                RemoteDestination(spec).look(["a"])
+        finally:
+            (tmp_path / "locked").chmod(0o755)
+
+        assert (excinfo.value.path, excinfo.value.reason) == (spec, "Permission denied")
+
+    def test_nothing_to_ask_or_rename_starts_no_ssh(
+        self, tmp_path, remote_host, ssh_calls
+    ):
+        # Behavior: no paths and no moves mean no connection.
+        # Bug caught: connecting first would contact the remote on a run
+        # that has nothing to do there (AD-2).
+        far = RemoteDestination(f"{remote_host}:{tmp_path}")
+
+        assert far.look([]) == {}
+        assert far.replay(dir_moves=[], file_moves=[]) == ReplayResult(0, 0, 0)
+        assert ssh_calls() == []
+
+    def test_ready_connects_once_and_not_at_all_after_a_look(
+        self, tmp_path, remote_host, ssh_calls
+    ):
+        # Behavior: ready() proves the helper runs with one connection, and
+        # needs none when a look has already proved it.
+        # Bug caught: a hello on every call doubles the connections of
+        # every run that looks and then replays.
+        first = RemoteDestination(f"{remote_host}:{tmp_path}")
+        first.ready()
+        first.ready()
+        assert ssh_calls() == ["helper"]
+
+        second = RemoteDestination(f"{remote_host}:{tmp_path}")
+        second.look(["a"])
+        second.ready()
+        assert ssh_calls() == ["helper", "helper"]
+
+    def test_a_remote_without_python_is_not_ready(self, tmp_path, remote_host):
+        # Behavior: when the remote shell cannot find python3, every use of
+        # the destination says the helper cannot run, with the shell's
+        # words.
+        remote_python(tmp_path, 'echo "sh: 1: python3: not found" >&2; exit 127')
+        far = RemoteDestination(f"{remote_host}:{tmp_path}")
+
+        for use in (far.ready, lambda: far.look(["a"])):
+            with pytest.raises(HelperUnavailable) as excinfo:
+                use()
+            assert excinfo.value.reason == "sh: 1: python3: not found"
+            assert excinfo.value.host == remote_host
+
+    @pytest.mark.parametrize(
+        ("spec", "reason"),
+        [
+            ("nas::module/x", "an rsync daemon destination has no shell to run it in"),
+            ("rsync://nas/module/x", "an rsync daemon destination has no shell"),
+            ("nas:~other/x", "its path begins with ~name"),
+        ],
+    )
+    def test_an_endpoint_the_helper_cannot_serve_starts_no_ssh(
+        self, remote_host, ssh_calls, spec, reason
+    ):
+        # Behavior: a daemon destination has no shell, and "~name" is not a
+        # path the helper resolves: both fail like a helper that cannot
+        # run, without a connection.
+        # Bug caught: opening "~other/x" as a folder named "~other" would
+        # rename in a tree rsync never syncs.
+        far = RemoteDestination(spec)
+
+        for use in (far.ready, lambda: far.look(["a"])):
+            with pytest.raises(HelperUnavailable) as excinfo:
+                use()
+            assert reason in excinfo.value.reason
+        assert ssh_calls() == []
+
+    @pytest.mark.parametrize("spec", ["nas:~", "nas:~/x", "nas:/x", "nas:x/~y"])
+    def test_a_tilde_that_means_home_or_is_just_a_name_is_served(self, spec):
+        # Bug caught: refusing every "~" would refuse host:~/backup, the
+        # commonest way to write a remote path.
+        assert RemoteDestination(spec)._no_helper is None
+
+
+class TestRemoteRepliesMappedToWhatLocalRaises:
+    """What only a crafted reply can produce: no test can mount a second filesystem."""
+
+    @staticmethod
+    def _answering(monkeypatch, reply):
+        monkeypatch.setattr("irsync.remote.call", lambda *_args, **_kwargs: reply)
+        return RemoteDestination("nas:/backup/")
+
+    def test_xdev_is_a_cross_device_refusal_naming_the_checked_path(self, monkeypatch):
+        # Behavior: "xdev 2" is the CrossDeviceMoveError a local replay
+        # raises, for the third path that was checked.
+        # Bug caught: indexing the steps instead of the check paths names
+        # the wrong file.
+        # Expected values: checks are a, b, c, d; index 2 is c.
+        far = self._answering(monkeypatch, Reply((), b"xdev", 2))
+
+        with pytest.raises(CrossDeviceMoveError) as excinfo:
+            far.replay(dir_moves=[], file_moves=[("a", "b"), ("c", "d")])
+
+        assert "path nas:/backup/c is on a different filesystem" in str(excinfo.value)
+
+    def test_failed_is_the_oserror_of_that_number_at_the_step_that_did_not_run(
+        self, monkeypatch
+    ):
+        # Behavior: "failed 13" after one outcome is a PermissionError
+        # naming the second step's old path.
+        # Bug caught: naming the first step, which was carried out.
+        far = self._answering(monkeypatch, Reply((b"moved",), b"failed", 13))
+
+        with pytest.raises(PermissionError) as excinfo:
+            far.replay(dir_moves=[], file_moves=[("a", "b"), ("c", "d")])
+
+        assert excinfo.value.filename == "nas:/backup/c"
+
+    @pytest.mark.parametrize(
+        "reply",
+        [
+            Reply((b"moved",), b"ok", 0),
+            Reply((b"moved", b"moved"), b"failed", 13),
+            Reply((b"moved",), b"xdev", 0),
+            Reply((), b"xdev", 9),
+            Reply((b"moved",), b"root", 13),
+        ],
+        ids=repr,
+    )
+    def test_a_well_formed_reply_that_cannot_be_the_answer_is_not_understood(
+        self, monkeypatch, reply
+    ):
+        # Behavior: "ok" with fewer outcomes than steps, a failure after
+        # every step ran, an "xdev" after a step or for a path that was
+        # not sent, and a "root" after an item cannot be answers to this
+        # request.
+        # Bug caught: tallying one outcome for two steps would report a
+        # replay as done with a rename missing.
+        far = self._answering(monkeypatch, reply)
+
+        with pytest.raises(NotUnderstood):
+            far.replay(dir_moves=[], file_moves=[("a", "b"), ("c", "d")])
+
+    def test_a_root_that_cannot_be_opened_fails_a_replay_naming_it(self, monkeypatch):
+        # Behavior: "root 13" before any step is a PermissionError that
+        # names the destination.
+        far = self._answering(monkeypatch, Reply((), b"root", 13))
+
+        with pytest.raises(PermissionError) as excinfo:
+            far.replay(dir_moves=[], file_moves=[("a", "b")])
+
+        assert excinfo.value.filename == "nas:/backup"
+
+    @pytest.mark.parametrize(
+        "reply",
+        [
+            Reply((b"-",), b"ok", 0),
+            Reply((b"-", b"-"), b"failed", 13),
+            Reply((b"-",), b"root", 13),
+            Reply((), b"xdev", 0),
+        ],
+        ids=repr,
+    )
+    def test_a_look_reply_that_cannot_be_the_answer_is_not_understood(
+        self, monkeypatch, reply
+    ):
+        # Behavior: "ok" with fewer answers than paths, a failure after
+        # every path was answered, a "root" after an answer, and an "xdev"
+        # cannot answer a look for two paths.
+        # Bug caught: pairing one answer with two paths would leave the
+        # second path out of what the backup is said to hold.
+        far = self._answering(monkeypatch, reply)
+
+        with pytest.raises(NotUnderstood):
+            far.look(["a", "b"])
+
+    def test_a_hello_answered_with_anything_but_ok_is_not_ready(self, monkeypatch):
+        # Bug caught: taking any well-formed reply for "ready" would list
+        # moves for a remote that reported its root unusable.
+        far = self._answering(monkeypatch, Reply((), b"root", 13))
+
+        with pytest.raises(NotUnderstood):
+            far.ready()
+
+    def test_a_refused_request_is_a_bug_in_irsync(self, monkeypatch):
+        # Bug caught: treating "bad-request" as a remote fault would hide a
+        # bug in what irsync sends.
+        far = self._answering(monkeypatch, Reply((), b"bad-request", 0))
+
+        with pytest.raises(RuntimeError, match="bug in irsync"):
+            far.look(["a"])
```

- [ ] **Step 3: Run them and see them fail**

Run: `pixi run test -q tests/test_remote.py tests/test_destination.py`
Expected: two errors during collection: `cannot import name 'LOOK_ITEM' from 'irsync.remote'` and `cannot import name 'RemoteDestination' from 'irsync.destination'`.

- [ ] **Step 4: Run ssh once and check what comes back**

Change `src/irsync/remote.py`:

```diff
diff --git a/src/irsync/remote.py b/src/irsync/remote.py
index 0aba226..8dd5f2c 100644
--- a/src/irsync/remote.py
+++ b/src/irsync/remote.py
@@ -13,15 +13,30 @@ says:

 So code and data never mix, nothing is written on the remote, and the
 helper is always this irsync's own (2026-11-28 design, section 3).
+
+What comes back is checked against a fixed grammar (section 4). A reply has
+no file name and no free text in it, so whatever a remote sends, it cannot
+name a local path, run anything here, or write to the terminal.
 """

 from __future__ import annotations

+import contextlib
 import functools
+import os
+import re
+import signal
+import subprocess  # noqa: S404 — starting ssh is the point of this module
+import threading
 from collections.abc import Sequence
+from dataclasses import dataclass
 from importlib import resources
+from pathlib import Path
+from typing import IO

 from irsync import dest_helper
+from irsync.display import display_name
+from irsync.ssh import ssh_program

 LOADER = "import sys;exec(sys.stdin.buffer.read(int(sys.stdin.buffer.readline())))"
 """The Python the remote command runs: read a length, then run that much of stdin."""
@@ -91,3 +106,305 @@ def encode_request(
     head = " ".join(["irsync-request", str(dest_helper.FORMAT), op, *map(str, counts)])
     body = b"".join(string + b"\0" for string in (root, *strings))
     return head.encode("ascii") + b"\n" + body + b"end\n"
+
+
+def helper_command(
+    userhost: str, ssh_port: int | None = None, ssh_key: str | Path | None = None
+) -> list[str]:
+    """Return the argument list that runs the helper on ``userhost``.
+
+    It starts from :func:`~irsync.ssh.ssh_program`, the list rsync's ``-e``
+    is built from. Added for this connection only: no terminal (``-T``), no
+    X11 (``-x``), agent (``-a``) or port forwarding. ``--`` ends the
+    options; :func:`~irsync.paths.check_remote` has refused a ``userhost``
+    that begins with ``-`` long before.
+
+    Args:
+        userhost: ``[user@]host``.
+        ssh_port: The port the user chose, or None.
+        ssh_key: The identity file the user chose, or None.
+
+    Returns:
+        The command, for ``subprocess`` without a shell.
+    """
+    return [
+        *ssh_program(ssh_port, ssh_key),
+        "-T",
+        "-x",
+        "-a",
+        "-o",
+        "ClearAllForwardings=yes",
+        "--",
+        userhost,
+        REMOTE_COMMAND,
+    ]
+
+
+class RemoteFailure(Exception):
+    """A remote backup could not be asked or renamed on.
+
+    Attributes:
+        host: The machine, as the user named it.
+        reason: What happened, safe to print: anything the remote wrote has
+            been through :func:`~irsync.display.display_name`.
+    """
+
+    def __init__(self, host: str, reason: str) -> None:
+        """Keep the host and the reason."""
+        super().__init__(f"{host}: {reason}")
+        self.host = host
+        self.reason = reason
+
+
+class HelperUnavailable(RemoteFailure):
+    """The helper cannot run on the remote: no usable ``python3``, or no shell."""
+
+
+class Unreachable(RemoteFailure):
+    """ssh could not connect, or lost the connection."""
+
+
+class NotUnderstood(RemoteFailure):
+    """What came back is not a reply the helper sends."""
+
+
+@dataclass(frozen=True)
+class Reply:
+    """A reply that matched the grammar.
+
+    Attributes:
+        items: The item lines, in the order of the request.
+        final: The word of the final line: ``b"ok"``, ``b"failed"``,
+            ``b"xdev"``, ``b"root"`` or ``b"bad-request"``.
+        number: The final line's number, or 0 when it has none.
+    """
+
+    items: tuple[bytes, ...]
+    final: bytes
+    number: int
+
+
+LOOK_ITEM = re.compile(rb"-|[dflo] \d{1,20} -?\d{1,20}")
+"""A look's item line: nothing there, or type, size and mtime in nanoseconds."""
+
+STEP_ITEM = re.compile(rb"moved|missing|exists|symlink")
+"""A replay's item line: how one step ended."""
+
+NO_ITEM = re.compile(rb"(?!)")
+"""Matches nothing: a ``hello`` has no item lines."""
+
+_FIRST_LINE = re.compile(rb"irsync-helper (\d{1,3}) (\d{1,3})\.(\d{1,3})")
+_FINAL_LINE = re.compile(rb"(ok|bad-request)|(failed|xdev|root) (\d{1,10})")
+
+_MAX_LINE = 64
+"""No line of a reply is longer; the longest is a look's item, under 50 bytes."""
+
+_STDERR_KEPT = 4096
+_SHOWN = 200
+"""How much of what the remote wrote is ever shown, after escaping."""
+
+_EXIT_WAIT = 10.0
+"""Seconds given to ssh to exit by itself once its output has ended."""
+
+_KILL_WAIT = 5.0
+"""Seconds given to ssh to end after SIGTERM, before SIGKILL."""
+
+
+class _Garbled(Exception):
+    """A line broke the grammar. ``args[0]`` is the line, or its first bytes."""
+
+
+class _Ended(Exception):
+    """The output ended before the final line."""
+
+
+def _read_line(stream: IO[bytes]) -> bytes:
+    """Read one line of a reply, without its newline.
+
+    Raises:
+        _Ended: If the output has ended, or ends in the middle of a line.
+        _Garbled: If the line is longer than any line of a reply.
+    """
+    raw = stream.readline(_MAX_LINE + 1)
+    if raw.endswith(b"\n"):
+        return raw[:-1]
+    if len(raw) > _MAX_LINE:
+        raise _Garbled(raw)
+    raise _Ended
+
+
+def read_reply(stream: IO[bytes], item: re.Pattern[bytes], max_items: int) -> Reply:
+    """Read a reply's item lines and its final line, checking each.
+
+    Reads no further than the first line that breaks the grammar, so a
+    remote cannot make irsync hold more than it asked for.
+
+    Args:
+        stream: The helper's output, after its first line.
+        item: What an item line of this request must match in full.
+        max_items: How many items were asked for.
+
+    Returns:
+        The reply.
+
+    Raises:
+        _Garbled: If a line is neither an item nor a final line, or there
+            are more items than were asked for.
+        _Ended: If the output ends before a final line.
+    """
+    items: list[bytes] = []
+    while True:
+        line = _read_line(stream)
+        final = _FINAL_LINE.fullmatch(line)
+        if final is not None:
+            word = final.group(1) or final.group(2)
+            return Reply(tuple(items), word, int(final.group(3) or 0))
+        if len(items) >= max_items or item.fullmatch(line) is None:
+            raise _Garbled(line)
+        items.append(line)
+
+
+def _shown(raw: bytes) -> str:
+    """Make bytes a remote wrote safe to print: decoded, cut short, escaped."""
+    return display_name(os.fsdecode(raw[:_SHOWN]))
+
+
+def _last_line(raw: bytes) -> str:
+    """Return the last non-empty line of what a remote wrote, safe to print."""
+    lines = [line for line in raw.splitlines() if line.strip()]
+    return _shown(lines[-1].strip()) if lines else ""
+
+
+def _feed(stream: IO[bytes], data: bytes) -> None:
+    """Write ``data`` and close; a remote that has stopped reading is not an error."""
+    with contextlib.suppress(OSError, ValueError):
+        stream.write(data)
+    with contextlib.suppress(OSError, ValueError):
+        stream.close()
+
+
+def _keep_tail(stream: IO[bytes], kept: bytearray) -> None:
+    """Read ``stream`` to its end, keeping only its last bytes in ``kept``."""
+    with contextlib.suppress(OSError, ValueError):
+        while chunk := stream.read(65536):
+            kept += chunk
+            del kept[:-_STDERR_KEPT]
+
+
+def _stop(proc: subprocess.Popen[bytes]) -> None:
+    """End ssh and whatever it started, if it is still running (as AD-16 does for rsync)."""
+    if proc.poll() is not None:
+        return
+    with contextlib.suppress(ProcessLookupError, OSError):
+        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
+    try:
+        proc.wait(timeout=_KILL_WAIT)
+    except subprocess.TimeoutExpired:
+        with contextlib.suppress(ProcessLookupError, OSError):
+            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
+        with contextlib.suppress(subprocess.TimeoutExpired):
+            proc.wait(timeout=2)
+
+
+def call(
+    command: Sequence[str],
+    request: bytes,
+    *,
+    host: str,
+    item: re.Pattern[bytes] = NO_ITEM,
+    max_items: int = 0,
+) -> Reply:
+    """Run the helper once on the remote and return its reply, checked.
+
+    ssh is started in its own session, as rsync is (AD-16), and is ended
+    with everything it started whenever this function is left, however it
+    is left. A process in its own session has no terminal, so ssh cannot
+    ask for a passphrase or password there; rsync's ssh in a real run is in
+    the same position.
+
+    Args:
+        command: The ssh command, from :func:`helper_command`.
+        request: One request, from :func:`encode_request`.
+        host: The machine, for messages.
+        item: What an item line of the reply must match.
+        max_items: How many items the request asks for.
+
+    Returns:
+        The reply, when it ends with a final line and every line matched.
+        What ssh exits with afterwards no longer matters.
+
+    Raises:
+        Unreachable: If ssh exits with status 255, its own failure status,
+            before a whole reply arrived: it could not connect, or the
+            connection was lost.
+        HelperUnavailable: If nothing came back and the status is not 255
+            (no ``python3``, or a key that may only run rsync), or the
+            remote Python is older than the helper needs.
+        NotUnderstood: If what came back breaks the grammar, such as text
+            a remote shell prints at login.
+    """
+    proc = subprocess.Popen(  # noqa: S603 — an argument list built here, no shell
+        list(command),
+        stdin=subprocess.PIPE,
+        stdout=subprocess.PIPE,
+        stderr=subprocess.PIPE,
+        start_new_session=True,
+    )
+    if proc.stdin is None or proc.stdout is None or proc.stderr is None:
+        raise RuntimeError("ssh was started without its pipes")
+    wrote = bytearray()
+    threads = [
+        threading.Thread(
+            target=_feed, args=(proc.stdin, program() + request), daemon=True
+        ),
+        threading.Thread(target=_keep_tail, args=(proc.stderr, wrote), daemon=True),
+    ]
+    got_a_line = False
+    try:
+        for thread in threads:
+            thread.start()
+        try:
+            line = _read_line(proc.stdout)
+            got_a_line = True
+            first = _FIRST_LINE.fullmatch(line)
+            if first is None or int(first.group(1)) != dest_helper.FORMAT:
+                raise _Garbled(line)
+            python = (int(first.group(2)), int(first.group(3)))
+            if python < dest_helper.MIN_PYTHON:
+                needed = dest_helper.MIN_PYTHON
+                raise HelperUnavailable(
+                    host,
+                    f"python3 there is {python[0]}.{python[1]}; "
+                    f"{needed[0]}.{needed[1]} or later is needed",
+                )
+            reply = read_reply(proc.stdout, item, max_items)
+            with contextlib.suppress(subprocess.TimeoutExpired):
+                proc.wait(timeout=_EXIT_WAIT)
+            return reply
+        except _Garbled as garbled:
+            raise NotUnderstood(host, f'got "{_shown(garbled.args[0])}"') from None
+        except _Ended:
+            pass
+        # The output ended early. What ssh exits with says why: 255 is its
+        # own failure status, which the helper never uses.
+        try:
+            status: int | None = proc.wait(timeout=_EXIT_WAIT)
+        except subprocess.TimeoutExpired:
+            status = None
+        threads[1].join(timeout=5)
+        said = _last_line(bytes(wrote))
+        if status == 255:
+            raise Unreachable(host, said or "exit status 255")
+        if not got_a_line:
+            ended = "ssh did not exit" if status is None else f"exit status {status}"
+            raise HelperUnavailable(host, said or ended)
+        raise NotUnderstood(
+            host, "the reply ended early" + (f": {said}" if said else "")
+        )
+    finally:
+        _stop(proc)
+        for thread in threads:
+            thread.join(timeout=5)
+        for stream in (proc.stdout, proc.stderr):
+            with contextlib.suppress(OSError, ValueError):
+                stream.close()
```

Read `call` closely before moving on:

- `start_new_session=True` is what makes `_stop` safe. `_stop` ends ssh by its process group; without a session of its own that group is irsync's. `test_ssh_runs_in_a_session_of_its_own` is first in its class so that it fails before any test that ends a process.
- A line that breaks the grammar raises `NotUnderstood` at once and `_stop` ends ssh; nothing more is read. Output that merely ends early is different: ssh is given `_EXIT_WAIT` seconds to exit, and its status decides between "unreachable" (255) and the rest.
- A whole reply is returned whatever ssh exits with afterwards.
- The request is written from a thread and standard error is drained from another, so a large request and a talkative remote cannot block each other.

- [ ] **Step 5: Add the remote destination**

Change `src/irsync/destination.py`:

```diff
diff --git a/src/irsync/destination.py b/src/irsync/destination.py
index 25b4d85..6b3b1cc 100644
--- a/src/irsync/destination.py
+++ b/src/irsync/destination.py
@@ -2,14 +2,24 @@

 from __future__ import annotations

+import errno
 import os
+import re
 from collections.abc import Iterable
 from dataclasses import dataclass
 from pathlib import Path
 from typing import Protocol, cast

-from irsync import dest_helper
-from irsync.replay import ReplayResult, apply_moves
+from irsync import dest_helper, remote
+from irsync.paths import split_remote
+from irsync.replay import (
+    CrossDeviceMoveError,
+    ReplayResult,
+    apply_moves,
+    os_error,
+    plan_replay,
+    tally,
+)
 from irsync.snapshot import RowType


@@ -50,11 +60,25 @@ class Seen:
 class Destination(Protocol):
     """A backup destination irsync can examine and rename entries on.

-    The local filesystem implements it today (:class:`LocalDestination`). A
-    remote destination has no implementation yet, so the orchestrator holds
-    ``None`` for one and neither looks nor replays there.
+    :class:`LocalDestination` implements it on a local filesystem and
+    :class:`RemoteDestination` over ssh. Both run the same code,
+    :mod:`irsync.dest_helper`, so the same rules hold on either. The
+    orchestrator holds ``None`` only for a remote destination it was told
+    not to run the helper on (``--no-remote-helper``).
     """

+    def ready(self) -> None:
+        """Make sure the destination can be looked at and renamed on.
+
+        Called before the preview when the diff has moves, so that a move
+        is listed only where it can be replayed.
+
+        Raises:
+            RemoteFailure: If a remote destination cannot run the helper,
+                cannot be reached, or does not answer as the helper does.
+        """
+        ...
+
     def look(self, paths: Iterable[str]) -> dict[str, Seen | None]:
         """Report what the destination holds at each path.

@@ -111,6 +135,9 @@ class LocalDestination:
         """Remember the destination root; nothing is read until asked."""
         self._root = root

+    def ready(self) -> None:
+        """Do nothing: a local destination has nothing to start."""
+
     def look(self, paths: Iterable[str]) -> dict[str, Seen | None]:
         """Report what the destination holds at each path, by ``lstat``.

@@ -177,3 +204,209 @@ class LocalDestination:
         return apply_moves(
             dir_moves=dir_moves, file_moves=file_moves, dest_root=self._root
         )
+
+
+def _why_no_helper(spec: str, path: str) -> str | None:
+    """Say why the helper cannot serve this remote endpoint, or None if it can.
+
+    Args:
+        spec: The endpoint as the user gave it.
+        path: Its path part, after the first colon.
+    """
+    if spec.startswith("rsync://") or path.startswith(":"):
+        return "an rsync daemon destination has no shell to run it in"
+    if path.startswith("~") and path != "~" and not path.startswith("~/"):
+        return "its path begins with ~name, which the helper does not resolve"
+    return None
+
+
+class RemoteDestination:
+    """A destination reached over ssh, ``[user@]host:path``.
+
+    Each call that needs the remote starts ssh once, sends the helper and
+    one request, and checks the reply (:mod:`irsync.remote`). Nothing is
+    started until a call needs it, and a call with nothing to ask or to
+    rename starts nothing.
+    """
+
+    def __init__(
+        self,
+        spec: str,
+        *,
+        ssh_port: int | None = None,
+        ssh_key: str | Path | None = None,
+    ) -> None:
+        """Remember the endpoint and how to reach it; nothing is started.
+
+        Args:
+            spec: The endpoint, ``[user@]host:path``, already through
+                :func:`~irsync.paths.check_remote`.
+            ssh_port: The ssh port the user chose, or None.
+            ssh_key: The ssh identity file the user chose, or None.
+        """
+        self._host, path = split_remote(spec)
+        self._where = spec.rstrip("/") or spec
+        self._root = os.fsencode(path)
+        self._command = remote.helper_command(self._host, ssh_port, ssh_key)
+        self._no_helper = _why_no_helper(spec, path)
+        self._answered = False
+
+    def _call(
+        self,
+        op: str,
+        strings: list[bytes],
+        counts: list[int],
+        item: re.Pattern[bytes] = remote.NO_ITEM,
+        max_items: int = 0,
+    ) -> remote.Reply:
+        """Send one request and return the checked reply.
+
+        Raises:
+            RemoteFailure: See :func:`irsync.remote.call`. Also
+                :class:`~irsync.remote.HelperUnavailable`, before anything
+                is started, for an endpoint the helper cannot serve.
+            RuntimeError: If the helper refused the request as malformed,
+                which only a bug in irsync can cause.
+        """
+        if self._no_helper is not None:
+            raise remote.HelperUnavailable(self._host, self._no_helper)
+        request = remote.encode_request(op, self._root, strings, counts)
+        reply = remote.call(
+            self._command, request, host=self._host, item=item, max_items=max_items
+        )
+        if reply.final == b"bad-request":
+            raise RuntimeError(
+                f"irsync's helper on {self._host} refused the {op} request as "
+                "malformed; this is a bug in irsync"
+            )
+        self._answered = True
+        return reply
+
+    def _unexpected(self, reply: remote.Reply) -> remote.NotUnderstood:
+        """Build the error for a reply that is well-formed but answers another question."""
+        final = reply.final.decode("ascii")
+        return remote.NotUnderstood(
+            self._host, f'got "{final}" after {len(reply.items)} item(s)'
+        )
+
+    def ready(self) -> None:
+        """Make sure the helper runs on the remote, with one ``hello`` if nothing proved it yet.
+
+        Raises:
+            RemoteFailure: If it cannot run, the remote cannot be reached,
+                or the reply is not the helper's.
+        """
+        if self._answered:
+            return
+        reply = self._call("hello", [], [])
+        if reply.final != b"ok":
+            raise self._unexpected(reply)
+
+    def look(self, paths: Iterable[str]) -> dict[str, Seen | None]:
+        """Report what the remote holds at each path, in one round trip.
+
+        The answers are :meth:`LocalDestination.look`'s: the same code
+        produces them on the remote.
+
+        Args:
+            paths: POSIX paths relative to the destination root.
+
+        Returns:
+            One entry per distinct path: what is there, or None.
+
+        Raises:
+            DestinationUnreadable: If a path, or the root, cannot be
+                examined for a reason other than its absence.
+            RemoteFailure: If the helper cannot run, the remote cannot be
+                reached, or the reply is not the helper's.
+        """
+        wanted = sorted(set(paths))
+        if not wanted:
+            return {}
+        reply = self._call(
+            "look",
+            [os.fsencode(p) for p in wanted],
+            [len(wanted)],
+            item=remote.LOOK_ITEM,
+            max_items=len(wanted),
+        )
+        answered = len(reply.items)
+        if reply.final == b"ok" and answered == len(wanted):
+            return {
+                path: _seen_line(line)
+                for path, line in zip(wanted, reply.items, strict=True)
+            }
+        if reply.final == b"failed" and answered < len(wanted):
+            raise DestinationUnreadable(
+                f"{self._where}/{wanted[answered]}", os.strerror(reply.number)
+            )
+        if reply.final == b"root" and not answered:
+            raise DestinationUnreadable(self._where, os.strerror(reply.number))
+        raise self._unexpected(reply)
+
+    def replay(
+        self,
+        *,
+        dir_moves: list[tuple[str, str]],
+        file_moves: list[tuple[str, str]],
+    ) -> ReplayResult:
+        """Rename entries on the remote, in one round trip.
+
+        The plan is :func:`~irsync.replay.plan_replay`'s, the one a local
+        destination carries out, and the same code carries it out on the
+        remote.
+
+        Args:
+            dir_moves: ``(old, new)`` directory pairs.
+            file_moves: ``(old, new)`` file pairs.
+
+        Returns:
+            Counts of what was moved and skipped.
+
+        Raises:
+            CrossDeviceMoveError: If a planned move would cross filesystems
+                on the remote; nothing was renamed.
+            OSError: If a rename fails for another reason; it names the
+                path. The renames before it were made and stay.
+            RemoteFailure: If the helper cannot run, the remote cannot be
+                reached, or the reply is not the helper's. Renames may have
+                been made; the next run skips them.
+        """
+        plan = plan_replay(dir_moves, file_moves)
+        if not plan.steps:
+            return ReplayResult(dirs_moved=0, files_moved=0, skipped=0)
+        strings = [os.fsencode(p) for p in plan.checks]
+        strings += [os.fsencode(p) for step in plan.steps for p in step]
+        reply = self._call(
+            "replay",
+            strings,
+            [len(plan.checks), len(plan.steps)],
+            item=remote.STEP_ITEM,
+            max_items=len(plan.steps),
+        )
+        done = len(reply.items)
+        if reply.final == b"ok" and done == len(plan.steps):
+            outcomes = [line.decode("ascii") for line in reply.items]
+            return tally(plan, outcomes, self._where)
+        if reply.final == b"xdev" and not done and reply.number < len(plan.checks):
+            raise CrossDeviceMoveError(
+                errno.EXDEV,
+                f"path {self._where}/{plan.checks[reply.number]} is on a "
+                f"different filesystem than {self._where}",
+            )
+        if reply.final == b"failed" and done < len(plan.steps):
+            failed = OSError(reply.number, os.strerror(reply.number))
+            raise os_error(failed, f"{self._where}/{plan.steps[done][0]}")
+        if reply.final == b"root" and not done:
+            raise os_error(
+                OSError(reply.number, os.strerror(reply.number)), self._where
+            )
+        raise self._unexpected(reply)
+
+
+def _seen_line(line: bytes) -> Seen | None:
+    """Turn a look's item line, already checked against the grammar, into a :class:`Seen`."""
+    if line == b"-":
+        return None
+    kind, size, mtime_ns = line.decode("ascii").split(" ")
+    return Seen(type=cast(RowType, kind), size=int(size), mtime_ns=int(mtime_ns))
```

- [ ] **Step 6: Run the tests and see them pass**

Run: `pixi run test -q tests/test_remote.py tests/test_destination.py`
Expected: `81 passed`.

Run: `pixi run test -q`
Expected: `740 passed, 4 skipped`.

- [ ] **Step 7: Gate, then commit**

Run: `pixi run pre-commit run --all-files`
Expected: every hook `Passed`. If ruff or ruff-format changed a file, stage it again and rerun.

Run: `pixi run test-cov`
Expected: ends with `740 passed, 4 skipped` (see the Baseline constraint for the one-higher form).

```bash
git add src/irsync/remote.py \
  src/irsync/destination.py \
  tests/conftest.py \
  tests/test_remote.py \
  tests/test_destination.py
git status --short
git commit -m "feat: add a remote destination that runs the helper over ssh

Co-Authored-By: Claude <noreply@anthropic.com>"
```

`git status --short` must list exactly the files above as staged and nothing else staged.

**Guards checked on 2026-11-28:** `--` in `helper_command`; the `readline` limit and the over-long-line test; the item count and `fullmatch` for items and for the final line; the format number and the Python floor in the first line; the status-255 branch and the nothing-came-back branch; `display_name` in `_shown`; `start_new_session`; in `RemoteDestination`: the `_no_helper` refusal, `_answered`, the two "nothing to do" returns, each condition on `ok`, `xdev`, `failed` and `root`, the order of the strings in a replay request, the `~` rule, the failing path's index.

---

### Task 7: The run uses the helper, and refuses when it cannot

**Goal:** Give a run to a remote destination a `RemoteDestination`, check that it is ready before the preview lists a move, word the three refusals and the unfinished-replay refusal, and add `--no-remote-helper`, which keeps 0.2.0's behaviour.

**Files:**
- Modify: `src/irsync/backup.py`
- Modify: `src/irsync/cli.py`
- Modify: `tests/conftest.py`
- Modify: `tests/test_cli.py`
- Modify: `tests/test_remote_destination.py`

**Acceptance Criteria:**
- [ ] a renamed folder and a moved file are listed as moves and renamed on the remote with their inodes kept, in three ssh calls after the first backup's one: helper, helper, rsync
- [ ] a run with nothing to do starts no ssh; a run without moves or hints starts only rsync; `--dry-run` asks and renames nothing
- [ ] `--no-exclude` lists what the remote backup holds under the excluded names, with the note that the lists were checked
- [ ] a remote without `python3` refuses with message (a) verbatim before the preview, backup and snapshot unchanged; an unreachable remote with (b); text before the first line with (c), escaped; a replay that does not finish stops before rsync with the snapshot kept
- [ ] `--no-remote-helper` starts no helper and gives 0.2.0's lists, note, warning and refusal: the four tests of `TestWithoutTheHelperNoMovesAreClaimed` are the 0.2.0 tests with the flag added and their assertions unchanged
- [ ] `--help` says what the replay needs on a remote destination and documents the flag, in ASCII
- [ ] `pixi run test -q` ends with `757 passed, 4 skipped`

**Verify:** `pixi run test -q tests/test_remote_destination.py tests/test_cli.py` → `54 passed`

**Steps:**

- [ ] **Step 1: Write the failing tests**

`cli_args` gains the new flag's default, so that every existing test's namespace has it.

Change `tests/conftest.py`:

```diff
diff --git a/tests/conftest.py b/tests/conftest.py
index 1d407d1..1cfede1 100644
--- a/tests/conftest.py
+++ b/tests/conftest.py
@@ -93,6 +93,7 @@ def cli_args(**overrides: object) -> argparse.Namespace:
     defaults: dict[str, object] = dict(
         ssh_port=None,
         ssh_key=None,
+        no_remote_helper=False,
         no_exclude=False,
         yes=True,
         force=False,
@@ -277,17 +278,16 @@ def ssh_calls(remote_host, tmp_path, monkeypatch):
     """Return a function that lists what the stand-in ssh has been asked to run.

     Each call is ``"helper"`` (irsync's remote command) or ``"rsync"``, in
-    order. The probe ``remote_host`` makes is not counted.
+    order; with ``raw=True`` each is the stand-in's whole argument list as
+    one string. The probe ``remote_host`` makes is not counted.
     """
     log = tmp_path / "ssh-calls.log"
     monkeypatch.setenv("IRSYNC_TEST_SSH_LOG", str(log))

-    def calls() -> list[str]:
-        if not log.exists():
-            return []
-        return [
-            "helper" if "python3 -I -c" in line else "rsync"
-            for line in log.read_text().splitlines()
-        ]
+    def calls(raw: bool = False) -> list[str]:
+        lines = log.read_text().splitlines() if log.exists() else []
+        if raw:
+            return lines
+        return ["helper" if "python3 -I -c" in line else "rsync" for line in lines]

     return calls
```

Change `tests/test_cli.py`:

```diff
diff --git a/tests/test_cli.py b/tests/test_cli.py
index 0f43c65..b54f4e0 100644
--- a/tests/test_cli.py
+++ b/tests/test_cli.py
@@ -569,17 +569,36 @@ def test_help_renders_on_an_ascii_only_stdout():
     assert _build_parser().format_help().isascii()


-def test_help_says_the_replay_needs_a_local_destination():
-    # Behavior: the description says where moves are replayed and what
-    # happens to a moved file where they are not.
-    # Bug caught: the help promised the replay for every destination, but
-    # a remote one never gets it: a renamed file is deleted there and sent
-    # again (2026-11-25 design, case 5).
+def test_help_says_what_the_replay_needs_on_a_remote_destination():
+    # Behavior: the description says how moves are replayed on a remote
+    # destination and what that needs there, and no longer says that a
+    # remote destination gets no replay.
+    # Bug caught: help that still sends the user to a local destination for
+    # a feature that now works over ssh, or that promises it with no word
+    # about the Python it needs on the remote.
     from irsync.cli import _build_parser

     description = " ".join(str(_build_parser().description).split())
     assert (
-        "The replay needs a local destination: a remote destination "
-        "(host:/path) cannot be renamed on yet, so a moved file is deleted "
-        "there and sent again."
+        "On a remote destination (host:/path) the replay runs a small helper "
+        "over ssh, which needs Python 3.9 or later there."
     ) in description
+    assert "needs a local destination" not in description
+
+
+def test_no_remote_helper_is_a_flag_that_is_off_by_default():
+    # Behavior: --no-remote-helper parses to no_remote_helper, False unless
+    # given, and its help says what the run then does and when to use it.
+    # Bug caught: a flag the orchestrator reads under another name raises
+    # AttributeError on every run to a remote destination.
+    from irsync.cli import _build_parser
+
+    parser = _build_parser()
+    assert parser.parse_args(["src", "h:/dst"]).no_remote_helper is False
+    assert parser.parse_args(["src", "h:/dst", "--no-remote-helper"]).no_remote_helper
+    assert (
+        "For a remote destination, run nothing there but rsync: a moved entry "
+        "is deleted on the backup and sent again, and the lists leave out the "
+        "default-excluded names. For a remote without Python 3.9 or whose ssh "
+        "key allows only rsync."
+    ) in " ".join(parser.format_help().split())
```

Change `tests/test_remote_destination.py`:

```diff
diff --git a/tests/test_remote_destination.py b/tests/test_remote_destination.py
index 42e4a33..2132ffd 100644
--- a/tests/test_remote_destination.py
+++ b/tests/test_remote_destination.py
@@ -1,9 +1,11 @@
-"""End to end: a remote destination claims no moves (2026-11-25 design, section 3).
-
-irsync can neither look at a remote backup nor rename on it, so a run must
-list what rsync does there. The ``remote_host`` fixture makes
-``<host>:/path`` reach this machine through a stand-in ``ssh``; irsync still
-sees a remote destination, which is the code path under test.
+"""End to end to a remote destination, through a stand-in ``ssh``.
+
+The ``remote_host`` fixture makes ``<host>:/path`` reach this machine;
+irsync still sees a remote destination, which is the code path under test.
+With its helper irsync looks at a remote backup and renames on it as on a
+local one (2026-11-28 design). With ``--no-remote-helper`` it can do
+neither, and a run lists what rsync does there (2026-11-25 design,
+section 3).
 """

 import logging
@@ -15,7 +17,7 @@ from irsync.backup import EXIT_REFUSED, run_backup
 from irsync.snapshot import LOCKFILE_NAME, SNAPSHOT_FILENAME

 from .conftest import cli_args as _args
-from .conftest import tree_signature
+from .conftest import remote_python, tree_signature

 _INTERNAL_FILES = {SNAPSHOT_FILENAME, LOCKFILE_NAME}

@@ -42,6 +44,10 @@ def _backup(src, dest, host, options, caplog, **flags):
     return rc, [m for m in caplog.messages if m.startswith("Diff:")]


+_BARE = {"no_remote_helper": True}
+"""The flag for a run that starts nothing on the remote but rsync."""
+
+
 def _user_files(root: Path) -> dict[str, tuple[int, bytes]]:
     """Return the tree's files, irsync's own left out."""
     return {
@@ -51,7 +57,9 @@ def _user_files(root: Path) -> dict[str, tuple[int, bytes]]:
     }


-class TestRemoteDestinationClaimsNoMoves:
+class TestWithoutTheHelperNoMovesAreClaimed:
+    """``--no-remote-helper``: what a run to a remote destination did in 0.2.0."""
+
     def test_moves_are_listed_as_deleted_and_created(
         self, tmp_path, basic_options, caplog, capsys, remote_host
     ):
@@ -68,13 +76,13 @@ class TestRemoteDestinationClaimsNoMoves:
         src, dest = _tree(
             tmp_path, "big/f1", "big/f2", "big/f3", "a/movie.mkv", "b/other", *keep
         )
-        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+        assert _backup(src, dest, remote_host, basic_options, caplog, **_BARE)[0] == 0
         assert _user_files(dest) == _user_files(src)
         (src / "big").rename(src / "big2")
         (src / "a" / "movie.mkv").rename(src / "b" / "movie.mkv")
         capsys.readouterr()

-        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog)
+        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog, **_BARE)

         assert rc == 0
         assert diffs == [
@@ -112,11 +120,11 @@ class TestRemoteDestinationClaimsNoMoves:
         # files, k1, k2) is 70%.
         files = [f"big/f{i}" for i in range(1, 7)]
         src, dest = _tree(tmp_path, *files, "k1", "k2")
-        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+        assert _backup(src, dest, remote_host, basic_options, caplog, **_BARE)[0] == 0
         before = _user_files(dest)
         (src / "big").rename(src / "big2")

-        rc, _diffs = _backup(src, dest, remote_host, basic_options, caplog)
+        rc, _diffs = _backup(src, dest, remote_host, basic_options, caplog, **_BARE)

         assert rc == EXIT_REFUSED
         refusals = [m for m in caplog.messages if m.startswith("Refusing:")]
@@ -130,7 +138,13 @@ class TestRemoteDestinationClaimsNoMoves:
         assert _user_files(dest) == before

         rc, _diffs = _backup(
-            src, dest, remote_host, basic_options, caplog, allow_massive_delete=True
+            src,
+            dest,
+            remote_host,
+            basic_options,
+            caplog,
+            allow_massive_delete=True,
+            **_BARE,
         )

         assert rc == 0
@@ -151,13 +165,13 @@ class TestRemoteDestinationClaimsNoMoves:
         parts = [f"unfinished_downloads/part{i}" for i in range(1, 7)]
         docs = ["docs/real1", "docs/real2", "docs/real3"]
         src, dest = _tree(tmp_path, *parts, *docs)
-        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+        assert _backup(src, dest, remote_host, basic_options, caplog, **_BARE)[0] == 0
         assert not (dest / "unfinished_downloads").exists()
         before = _user_files(dest)
         for rel in docs:
             (src / rel).unlink()

-        rc, _diffs = _backup(src, dest, remote_host, basic_options, caplog)
+        rc, _diffs = _backup(src, dest, remote_host, basic_options, caplog, **_BARE)

         assert rc == EXIT_REFUSED
         assert [m for m in caplog.messages if m.startswith("Refusing:")] == [
@@ -180,14 +194,14 @@ class TestRemoteDestinationClaimsNoMoves:
         # never received it.
         # Expected values: hand count. Created: docs/new.txt only.
         src, dest = _tree(tmp_path, "unfinished_downloads/part", "docs/keep")
-        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+        assert _backup(src, dest, remote_host, basic_options, caplog, **_BARE)[0] == 0
         assert not (dest / "unfinished_downloads").exists()
         (src / "unfinished_downloads" / "part").write_text("grown since")
         (src / "docs" / "new.txt").write_text("new")
         capsys.readouterr()

         rc, diffs = _backup(
-            src, dest, remote_host, basic_options, caplog, no_exclude=True
+            src, dest, remote_host, basic_options, caplog, no_exclude=True, **_BARE
         )

         assert rc == 0
@@ -207,6 +221,424 @@ class TestRemoteDestinationClaimsNoMoves:
         assert (dest / "unfinished_downloads" / "part").read_text() == "grown since"


+def _refusals(caplog):
+    return [m for m in caplog.messages if m.startswith("Refusing")]
+
+
+class TestReplayOverSsh:
+    def test_a_renamed_folder_and_a_moved_file_are_renamed_on_the_remote(
+        self, tmp_path, basic_options, caplog, capsys, remote_host, ssh_calls
+    ):
+        # Behavior: moves are listed as moves and renamed on the remote
+        # backup before rsync runs, which then has nothing to send.
+        # Bug caught: a remote destination got no replay, so rsync deleted
+        # everything that had moved and sent it again (5 deletions and 5
+        # creations for this tree under --no-remote-helper).
+        # Expected values: the inodes on the backup before the run: only a
+        # rename keeps one. Three connections: the readiness check, the
+        # replay, rsync.
+        keep = [f"keep{i}" for i in range(8)]
+        src, dest = _tree(
+            tmp_path, "big/f1", "big/f2", "big/f3", "a/movie.mkv", "b/other", *keep
+        )
+        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+        inodes = {
+            new: (dest / old).stat().st_ino
+            for old, new in (("big/f1", "big2/f1"), ("a/movie.mkv", "b/movie.mkv"))
+        }
+        (src / "big").rename(src / "big2")
+        (src / "a" / "movie.mkv").rename(src / "b" / "movie.mkv")
+        capsys.readouterr()
+        assert ssh_calls() == ["rsync"]
+
+        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog)
+
+        assert rc == 0
+        assert diffs == [
+            "Diff: 1 dir moves, 1 file moves, 0 modified, 0 created, 0 deleted."
+        ]
+        assert "Replay: 1 dir moves applied, 1 file moves applied, 0 skipped." in (
+            caplog.messages
+        )
+        lines = capsys.readouterr().out.splitlines()
+        assert "  big  ->  big2" in lines and "  a/movie.mkv  ->  b/movie.mkv" in lines
+        assert not any(line.startswith("=== Remote destination") for line in lines)
+        assert {new: (dest / new).stat().st_ino for new in inodes} == inodes
+        assert _user_files(dest) == _user_files(src)
+        assert ssh_calls() == ["rsync", "helper", "helper", "rsync"]
+
+    def test_the_helper_connects_with_the_port_and_key_rsync_gets(
+        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
+    ):
+        # Behavior: --ssh-port and --ssh-key reach the helper's connection
+        # as they reach rsync's.
+        # Bug caught: a helper connecting on the default port with the
+        # default key would rename on another machine than rsync syncs, or
+        # fail where rsync succeeds.
+        # Expected values: both kinds of call carry "-p 2222 -i <key>".
+        key = tmp_path / "id_test"
+        key.write_text("not a real key; the stand-in ssh ignores it")
+        src, dest = _tree(tmp_path, "a/movie.mkv", "b/other")
+        flags = {"ssh_port": 2222, "ssh_key": str(key)}
+        assert _backup(src, dest, remote_host, basic_options, caplog, **flags)[0] == 0
+        (src / "a" / "movie.mkv").rename(src / "b" / "movie.mkv")
+
+        assert _backup(src, dest, remote_host, basic_options, caplog, **flags)[0] == 0
+
+        calls = ssh_calls(raw=True)
+        assert ssh_calls() == ["rsync", "helper", "helper", "rsync"]
+        assert all(call.startswith(f"-p 2222 -i {key} ") for call in calls)
+
+    def test_a_large_rename_is_replayed_not_refused(
+        self, tmp_path, basic_options, caplog, remote_host
+    ):
+        # Behavior: with the helper a renamed folder is a move, so it does
+        # not count toward the >50% guard.
+        # Bug caught: counting it as 7 of 10 entries deleted refused the
+        # run, as it must without the helper.
+        files = [f"big/f{i}" for i in range(1, 7)]
+        src, dest = _tree(tmp_path, *files, "k1", "k2")
+        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+        (src / "big").rename(src / "big2")
+
+        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog)
+
+        assert rc == 0
+        assert diffs == [
+            "Diff: 1 dir moves, 0 file moves, 0 modified, 0 created, 0 deleted."
+        ]
+        assert _user_files(dest) == _user_files(src)
+
+    def test_no_exclude_lists_what_the_remote_backup_holds(
+        self, tmp_path, basic_options, caplog, capsys, remote_host, ssh_calls
+    ):
+        # Behavior: under --no-exclude the remote backup is asked what it
+        # holds under the excluded names, so the lists cover them: a
+        # partial download the backup never received is listed as created,
+        # and the note says the lists were checked.
+        # Bug caught: without the look the lists left those names out (one
+        # creation listed, as under --no-remote-helper) and the note said
+        # the lists show only what changed on the source.
+        # Expected values: created are the folder, its file, and
+        # docs/new.txt. Two connections: the look, rsync; no move, so no
+        # readiness check.
+        src, dest = _tree(tmp_path, "unfinished_downloads/part", "docs/keep")
+        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+        assert not (dest / "unfinished_downloads").exists()
+        (src / "unfinished_downloads" / "part").write_text("grown since")
+        (src / "docs" / "new.txt").write_text("new")
+        capsys.readouterr()
+
+        rc, diffs = _backup(
+            src, dest, remote_host, basic_options, caplog, no_exclude=True
+        )
+
+        assert rc == 0
+        assert diffs == [
+            "Diff: 0 dir moves, 0 file moves, 0 modified, 3 created, 0 deleted."
+        ]
+        lines = capsys.readouterr().out.splitlines()
+        assert (
+            "The lists below cover these names too, checked against the backup. They"
+        ) in lines
+        assert [ln for ln in lines if ln[:4] in ("  ~ ", "  + ", "  - ")] == [
+            "  + docs/new.txt",
+            "  + unfinished_downloads",
+            "  + unfinished_downloads/part",
+        ]
+        assert (dest / "unfinished_downloads" / "part").read_text() == "grown since"
+        assert ssh_calls() == ["rsync", "helper", "rsync"]
+
+    def test_a_file_moved_out_of_an_excluded_folder_is_renamed_when_the_remote_holds_it(
+        self, tmp_path, basic_options, caplog, remote_host
+    ):
+        # Behavior (AD-36, now for a remote backup): in a run with the
+        # excludes, a file moved out of an excluded folder is a move when
+        # the backup holds it there, and is renamed, not sent.
+        # Bug caught: without the look it was copied in full and the old
+        # copy stayed, so the backup held the file twice.
+        # Expected values: the backup's inode for the file, kept.
+        src, dest = _tree(tmp_path, "unfinished_downloads/ep.mkv", "finished/other")
+        assert (
+            _backup(src, dest, remote_host, basic_options, caplog, no_exclude=True)[0]
+            == 0
+        )
+        inode = (dest / "unfinished_downloads" / "ep.mkv").stat().st_ino
+        (src / "unfinished_downloads" / "ep.mkv").rename(src / "finished" / "ep.mkv")
+
+        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog)
+
+        assert rc == 0
+        assert diffs == [
+            "Diff: 0 dir moves, 1 file moves, 0 modified, 0 created, 0 deleted."
+        ]
+        assert (dest / "finished" / "ep.mkv").stat().st_ino == inode
+        assert not (dest / "unfinished_downloads" / "ep.mkv").exists()
+
+    def test_a_run_with_nothing_to_do_starts_no_ssh(
+        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
+    ):
+        # Behavior: when nothing changed, the remote is not contacted at
+        # all, as a local backup drive is not touched (AD-2).
+        # Bug caught: a readiness check on every run would wake the remote
+        # and fail an unchanged source's cron run whenever it is offline.
+        src, dest = _tree(tmp_path, "a", "b")
+        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+        assert ssh_calls() == ["rsync"]
+
+        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+
+        assert "No source changes since last backup; backup drive untouched." in (
+            caplog.messages
+        )
+        assert ssh_calls() == ["rsync"]
+
+    def test_a_run_without_moves_starts_only_rsync(
+        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
+    ):
+        # Behavior: a created and an edited file need no rename and no
+        # look, so the helper is not started.
+        # Bug caught: starting the helper whenever the destination is
+        # remote would make every such run depend on the remote's Python.
+        src, dest = _tree(tmp_path, "a", "b")
+        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+        remote_python(tmp_path, "exit 127")
+        (src / "new").write_text("new")
+        (src / "a").write_text("edited, and longer")
+
+        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+
+        assert _user_files(dest) == _user_files(src)
+        assert ssh_calls() == ["rsync", "rsync"]
+
+    def test_a_dry_run_asks_but_renames_nothing(
+        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
+    ):
+        # Behavior: --dry-run lists the move, having checked that the
+        # remote can make it, and changes nothing there.
+        # Bug caught: replaying under --dry-run would rename on the backup
+        # in a run that promises to apply nothing.
+        src, dest = _tree(tmp_path, "a/movie.mkv", "b/other")
+        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+        before = _user_files(dest)
+        (src / "a" / "movie.mkv").rename(src / "b" / "movie.mkv")
+
+        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog, dry_run=True)
+
+        assert rc == 0
+        assert diffs == [
+            "Diff: 0 dir moves, 1 file moves, 0 modified, 0 created, 0 deleted."
+        ]
+        assert _user_files(dest) == before
+        assert ssh_calls() == ["rsync", "helper", "rsync"]
+
+    @pytest.mark.parametrize("typed", ["backups/x", "~/backups/x"])
+    def test_a_relative_and_a_home_destination_are_renamed_where_rsync_wrote_them(
+        self, tmp_path, basic_options, caplog, remote_host, monkeypatch, typed
+    ):
+        # Behavior: host:backups/x and host:~/backups/x are resolved by the
+        # helper as rsync's remote side resolves them, so the rename
+        # happens in the tree rsync syncs.
+        # Bug caught: a helper looking anywhere else would find nothing to
+        # rename (the file would be sent again), or rename in another tree.
+        # Expected values: the stand-in remote starts in "login", which is
+        # also its home; the backup's inode for the file is kept.
+        login = tmp_path / "login"
+        login.mkdir()
+        monkeypatch.chdir(login)
+        monkeypatch.setenv("HOME", str(login))
+        src, _unused = _tree(tmp_path, "a/movie.mkv", "b/other")
+        dest = login / "backups" / "x"
+        dest.parent.mkdir()
+
+        def backup():
+            caplog.clear()
+            with caplog.at_level(logging.INFO):
+                return run_backup(
+                    source_arg=str(src),
+                    destination_arg=f"{remote_host}:{typed}",
+                    options=basic_options,
+                    args=_args(),
+                )
+
+        assert backup() == 0
+        inode = (dest / "a" / "movie.mkv").stat().st_ino
+        (src / "a" / "movie.mkv").rename(src / "b" / "movie.mkv")
+
+        assert backup() == 0
+
+        assert "Replay: 0 dir moves applied, 1 file moves applied, 0 skipped." in (
+            caplog.messages
+        )
+        assert (dest / "b" / "movie.mkv").stat().st_ino == inode
+
+
+class TestARemoteThatIsNotReady:
+    """Before the preview: exit 2, one refusal, nothing written anywhere."""
+
+    @staticmethod
+    def _renamed(tmp_path, remote_host, basic_options, caplog):
+        """Back up a tree, then rename a file; return (src, dest, backup files, snapshot)."""
+        src, dest = _tree(tmp_path, "a/movie.mkv", "b/other")
+        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+        (src / "a" / "movie.mkv").rename(src / "b" / "movie.mkv")
+        return src, dest, _user_files(dest), (src / SNAPSHOT_FILENAME).read_bytes()
+
+    def test_no_python_refuses_and_names_the_flag(
+        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
+    ):
+        # Behavior: when the diff has a move and the remote cannot run the
+        # helper, the run is refused before the preview, saying why, what
+        # it needed the helper for, and which flag goes on without it.
+        # Bug caught: going on without the replay would delete the moved
+        # file on the backup and send it again, unannounced under --yes.
+        # Expected values: the message of the design's section 5, (a).
+        src, dest, before, snapshot = self._renamed(
+            tmp_path, remote_host, basic_options, caplog
+        )
+        remote_python(tmp_path, 'echo "sh: 1: python3: not found" >&2; exit 127')
+
+        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog)
+
+        assert rc == EXIT_REFUSED
+        assert _refusals(caplog) == [
+            "Refusing: irsync's helper cannot run on standin (sh: 1: python3: not "
+            "found). This run needs it to replay 1 file move; nothing has been "
+            "written. Pass --no-remote-helper to run without it: rsync then "
+            "deletes moved entries on the backup and sends them again."
+        ]
+        assert diffs == []
+        assert _user_files(dest) == before
+        assert (src / SNAPSHOT_FILENAME).read_bytes() == snapshot
+        assert ssh_calls() == ["rsync", "helper"]
+
+    def test_the_flag_then_runs_as_0_2_0_did(
+        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
+    ):
+        # Behavior: with --no-remote-helper the same run goes through
+        # without starting the helper: the move is listed as deleted and
+        # created, and rsync sends the file again.
+        # Bug caught: a flag that still tried the helper first would fail
+        # the same way on a remote that cannot run it.
+        src, dest, _before, _snapshot = self._renamed(
+            tmp_path, remote_host, basic_options, caplog
+        )
+        remote_python(tmp_path, "exit 127")
+
+        rc, diffs = _backup(src, dest, remote_host, basic_options, caplog, **_BARE)
+
+        assert rc == 0
+        assert diffs == [
+            "Diff: 0 dir moves, 0 file moves, 0 modified, 1 created, 1 deleted."
+        ]
+        assert _user_files(dest) == _user_files(src)
+        assert ssh_calls() == ["rsync", "rsync"]
+
+    def test_no_python_refuses_a_no_exclude_run_that_has_to_look(
+        self, tmp_path, basic_options, caplog, remote_host
+    ):
+        # Behavior: a --no-exclude run that must ask what the backup holds
+        # is refused the same way, naming the look as what it needed.
+        # Bug caught: describing the excluded names without having looked.
+        src, dest = _tree(tmp_path, "unfinished_downloads/part", "docs/keep")
+        assert _backup(src, dest, remote_host, basic_options, caplog)[0] == 0
+        remote_python(tmp_path, "exit 127")
+
+        rc, _diffs = _backup(
+            src, dest, remote_host, basic_options, caplog, no_exclude=True
+        )
+
+        assert rc == EXIT_REFUSED
+        assert _refusals(caplog) == [
+            "Refusing: irsync's helper cannot run on standin (exit status 127). "
+            "This run needs it to check what the backup holds under .Trash-*, "
+            ".cache, unfinished_downloads; nothing has been written. Pass "
+            "--no-remote-helper to run without it: rsync then deletes moved "
+            "entries on the backup and sends them again."
+        ]
+
+    def test_a_remote_that_cannot_be_reached_is_refused_without_the_flag(
+        self, tmp_path, basic_options, caplog, remote_host
+    ):
+        # Behavior: ssh's own failure (status 255) is reported as such, and
+        # no flag is offered: rsync could not reach the remote either.
+        # Expected values: the message of section 5, (b).
+        src, dest, before, _snapshot = self._renamed(
+            tmp_path, remote_host, basic_options, caplog
+        )
+        remote_python(
+            tmp_path,
+            'echo "ssh: connect to host nas: Connection refused" >&2; exit 255',
+        )
+
+        rc, _diffs = _backup(src, dest, remote_host, basic_options, caplog)
+
+        assert rc == EXIT_REFUSED
+        assert _refusals(caplog) == [
+            "Refusing: cannot reach standin over ssh (ssh: connect to host nas: "
+            "Connection refused); nothing has been written."
+        ]
+        assert _user_files(dest) == before
+
+    def test_a_remote_shell_that_prints_at_login_is_refused_and_escaped(
+        self, tmp_path, basic_options, caplog, remote_host
+    ):
+        # Behavior: text in front of the helper's first line is not a
+        # reply; it is shown escaped, with the likely cause.
+        # Bug caught: printing it raw would let a remote restyle the
+        # terminal; skipping it would let a remote put anything in front.
+        # Expected values: the message of section 5, (c); the ESC byte the
+        # "remote" printed appears as \x1b.
+        src, dest, before, _snapshot = self._renamed(
+            tmp_path, remote_host, basic_options, caplog
+        )
+        remote_python(tmp_path, "printf 'Welcome to \\033[31mnas\\n'; exit 0")
+
+        rc, _diffs = _backup(src, dest, remote_host, basic_options, caplog)
+
+        assert rc == EXIT_REFUSED
+        assert _refusals(caplog) == [
+            "Refusing: standin did not answer as irsync's helper does (got "
+            '"Welcome to \\x1b[31mnas"). A remote shell that prints text at login '
+            "does this, and it stops rsync as well; nothing has been written."
+        ]
+        assert _user_files(dest) == before
+
+    def test_a_replay_that_does_not_finish_stops_before_rsync(
+        self, tmp_path, basic_options, caplog, remote_host, ssh_calls
+    ):
+        # Behavior: if the remote stops answering between the readiness
+        # check and the replay, the run stops before rsync and keeps the
+        # snapshot, so the next run plans the same moves.
+        # Bug caught: going on to rsync would delete the moved file on the
+        # backup and send it again; saving the snapshot would lose the move.
+        # Expected values: the stand-in python3 works once (the check),
+        # then is gone (the replay).
+        src, dest, before, snapshot = self._renamed(
+            tmp_path, remote_host, basic_options, caplog
+        )
+        real = (tmp_path / "stand-in-bin" / "python3").read_text().splitlines()[1]
+        used = tmp_path / "python3-was-used-once"
+        remote_python(
+            tmp_path,
+            f'if [ -e "{used}" ]; then echo "python3: gone" >&2; exit 127; fi\n'
+            f': > "{used}"\n{real}',
+        )
+
+        rc, _diffs = _backup(src, dest, remote_host, basic_options, caplog)
+
+        assert rc == EXIT_REFUSED
+        assert _refusals(caplog) == [
+            "Refusing to continue: the replay on standin did not finish (irsync's "
+            "helper could not run there: python3: gone). Renames already made "
+            "stay, and the next run skips them; rsync has not run and the "
+            "snapshot is unchanged."
+        ]
+        assert _user_files(dest) == before
+        assert (src / SNAPSHOT_FILENAME).read_bytes() == snapshot
+        assert ssh_calls() == ["rsync", "helper", "helper"]
+
+
 class TestAHostThatLooksLikeAnOption:
     def test_it_is_refused_before_any_process_starts(
         self, tmp_path, basic_options, monkeypatch
```

The four tests that 0.2.0 had for a remote destination keep every assertion. They move into `TestWithoutTheHelperNoMovesAreClaimed` and pass `**_BARE` (`no_remote_helper=True`) to each run, because that is now the only way to get that behaviour.

- [ ] **Step 2: Run them and see them fail**

Run: `pixi run test -q tests/test_remote_destination.py tests/test_cli.py`
Expected: `15 failed, 39 passed`.

- Failed: the two new tests in `tests/test_cli.py`; all five of `TestARemoteThatIsNotReady` that expect a refusal; eight of `TestReplayOverSsh` (the old code lists no moves and starts no helper).
- Among the 39 that pass, these are **guards** and pass before the change by design: the four tests of `TestWithoutTheHelperNoMovesAreClaimed` (the old code behaves that way with or without the flag), `test_a_run_with_nothing_to_do_starts_no_ssh`, `test_a_run_without_moves_starts_only_rsync`, `test_the_flag_then_runs_as_0_2_0_did`, and `TestAHostThatLooksLikeAnOption`.

- [ ] **Step 3: Wire the orchestrator**

Change `src/irsync/backup.py`:

```diff
diff --git a/src/irsync/backup.py b/src/irsync/backup.py
index 33734a1..6c84e02 100644
--- a/src/irsync/backup.py
+++ b/src/irsync/backup.py
@@ -14,7 +14,12 @@ from collections.abc import Iterator, Sequence
 from pathlib import Path

 from irsync.baseline import checked_rows, holds, moved_out_candidates, split_hints
-from irsync.destination import Destination, DestinationUnreadable, LocalDestination
+from irsync.destination import (
+    Destination,
+    DestinationUnreadable,
+    LocalDestination,
+    RemoteDestination,
+)
 from irsync.diff import Changes, compute_changes
 from irsync.display import display_name
 from irsync.options import Endpoints, Options, resolve_endpoints, resolve_source
@@ -33,6 +38,7 @@ from irsync.preflight import (
     split_top_level,
     top_level_names,
 )
+from irsync.remote import HelperUnavailable, RemoteFailure, Unreachable
 from irsync.replay import CrossDeviceMoveError
 from irsync.rsync_runner import (
     build_rsync_command,
@@ -168,6 +174,59 @@ _REMOTE_RENAME_COUNTS = (
 """Added to the >50% refusal when a remote destination turned moves into deletions."""


+def _refuse_not_ready(e: RemoteFailure, need: str) -> int:
+    """Log why a remote destination cannot be used, and return the exit code.
+
+    For a failure before the preview: nothing has been written anywhere.
+    Only a helper that cannot run is offered ``--no-remote-helper``; a
+    remote that cannot be reached, or that answers with something else,
+    stops rsync as well.
+
+    Args:
+        e: What went wrong.
+        need: What this run needs the helper for, to complete "This run
+            needs it to ...".
+
+    Returns:
+        :data:`EXIT_REFUSED`.
+    """
+    host = display_name(e.host)
+    if isinstance(e, HelperUnavailable):
+        logging.error(
+            "Refusing: irsync's helper cannot run on %s (%s). This run needs it "
+            "to %s; nothing has been written. Pass --no-remote-helper to run "
+            "without it: rsync then deletes moved entries on the backup and "
+            "sends them again.",
+            host,
+            e.reason,
+            need,
+        )
+    elif isinstance(e, Unreachable):
+        logging.error(
+            "Refusing: cannot reach %s over ssh (%s); nothing has been written.",
+            host,
+            e.reason,
+        )
+    else:
+        logging.error(
+            "Refusing: %s did not answer as irsync's helper does (%s). A remote "
+            "shell that prints text at login does this, and it stops rsync as "
+            "well; nothing has been written.",
+            host,
+            e.reason,
+        )
+    return EXIT_REFUSED
+
+
+def _why_unfinished(e: RemoteFailure) -> str:
+    """Say what stopped a replay on a remote destination, for the refusal."""
+    if isinstance(e, HelperUnavailable):
+        return f"irsync's helper could not run there: {e.reason}"
+    if isinstance(e, Unreachable):
+        return f"ssh could not reach it or lost the connection: {e.reason}"
+    return f"it did not answer as irsync's helper does: {e.reason}"
+
+
 def _moves_text(dir_moves: int, file_moves: int) -> str:
     """Name a number of directory and file moves, leaving out a count of zero.

@@ -501,25 +560,29 @@ def _plan_changes(
       the backup holds that file, which makes it a file move;
     - a ``--no-exclude`` run syncs those names, so it asks about every such
       row and diffs against what the backup holds;
-    - a remote destination can be neither examined nor renamed on (AD-37):
-      the lists leave those names to rsync and claim no moves, so an entry
-      whose path changed is listed as deleted and created.
+    - a remote destination that runs without the helper
+      (``--no-remote-helper``) can be neither examined nor renamed on
+      (AD-37): the lists leave those names to rsync and claim no moves, so
+      an entry whose path changed is listed as deleted and created.

     Args:
         before_rows: The baseline's rows.
         fresh_rows: The source's fresh snapshot rows.
         exclude_dirs: The default exclude patterns.
         no_exclude: Whether rsync syncs the excluded names in this run.
-        destination: Where to look, or None for a remote destination.
+        destination: Where to look, or None for a remote destination that
+            runs without the helper.

     Returns:
         ``(changes, before, unreplayed)``: the diff; the baseline rows it
         was computed against, which the >50% guard counts deletions
-        against; and how many directory and file moves a remote destination
-        cannot replay (``(0, 0)`` for a local one).
+        against; and how many directory and file moves cannot be replayed
+        (``(0, 0)`` whenever there is a destination to replay on).

     Raises:
         DestinationUnreadable: If the destination cannot be examined.
+        RemoteFailure: If a remote destination cannot run the helper,
+            cannot be reached, or does not answer as the helper does.
     """
     skipped = exclude_matcher([] if no_exclude else exclude_dirs)
     unvouched = exclude_matcher(exclude_dirs)
@@ -922,18 +985,28 @@ def _run_backup_for_endpoints(
     # copied these, so the backup can lack them however unchanged the source
     # is, and rsync syncs them without the diff showing it.
     unexcluded = options.exclude_dirs if args.no_exclude else []
-    # Where the backup can be examined and renamed on; None for a remote one.
-    destination: Destination | None = (
-        LocalDestination(dest_root) if dest_root is not None else None
-    )
+    # Where the backup can be examined and renamed on. A remote one runs
+    # irsync's helper over ssh; with --no-remote-helper there is none, and
+    # the run says what rsync then does (AD-37). Nothing is contacted here:
+    # a destination starts ssh only when it is asked or told something.
+    destination: Destination | None
+    if dest_root is not None:
+        destination = LocalDestination(dest_root)
+    elif args.no_remote_helper:
+        destination = None
+    else:
+        destination = RemoteDestination(
+            os.fspath(endpoints.dest), ssh_port=args.ssh_port, ssh_key=args.ssh_key
+        )
     unreplayed = (0, 0)
     if have_before:
         # Diff only what rsync transfers. A move into an excluded directory,
         # such as a file sent to the desktop trash, is then a deletion from
         # the backup instead of a move replayed where --delete-before never
-        # reaches it. Under an excluded name a local backup is asked what it
-        # holds (AD-36); a remote one can be neither asked nor renamed on,
-        # so the lists leave those names out and claim no moves (AD-37).
+        # reaches it. Under an excluded name the backup is asked what it
+        # holds (AD-36); a remote one without the helper can be neither
+        # asked nor renamed on, so the lists leave those names out and claim
+        # no moves (AD-37).
         # before_rows becomes the rows the diff was computed against, so the
         # >50% guard below counts deletions against the same tree.
         try:
@@ -953,6 +1026,23 @@ def _run_backup_for_endpoints(
                 e.reason,
             )
             return EXIT_REFUSED
+        except RemoteFailure as e:
+            return _refuse_not_ready(
+                e,
+                "check what the backup holds under " + ", ".join(options.exclude_dirs),
+            )
+        # A move is listed only where it can be replayed: before the preview
+        # claims one, make sure the destination can rename. A look in this
+        # run has already proved it; otherwise a remote one is asked now.
+        if destination is not None and (changes.dir_moves or changes.file_moves):
+            try:
+                destination.ready()
+            except RemoteFailure as e:
+                return _refuse_not_ready(
+                    e,
+                    "replay "
+                    + _moves_text(len(changes.dir_moves), len(changes.file_moves)),
+                )
         if any(unreplayed):
             logging.warning(
                 "The destination is remote, so %s cannot be replayed there: "
@@ -1116,7 +1206,8 @@ def _run_backup_for_endpoints(
     if dest_root is not None:
         _cleanup_orphan_tempfiles(dest_root)

-    # Apply moves on dest tree first (only if we have a local dest and a diff).
+    # Apply moves on the dest tree first (only with a diff, and a destination
+    # that can rename).
     if changes is not None and destination is not None:
         try:
             result = destination.replay(
@@ -1136,6 +1227,18 @@ def _run_backup_for_endpoints(
                 e,
             )
             return EXIT_REFUSED
+        except RemoteFailure as e:
+            # The same reasoning: rsync has not run, so nothing was deleted,
+            # and the baseline stays, so the next run plans the same moves
+            # and skips the ones already made.
+            logging.error(
+                "Refusing to continue: the replay on %s did not finish (%s). "
+                "Renames already made stay, and the next run skips them; rsync "
+                "has not run and the snapshot is unchanged.",
+                display_name(e.host),
+                _why_unfinished(e),
+            )
+            return EXIT_REFUSED
         logging.info(
             "Replay: %d dir moves applied, %d file moves applied, %d skipped.",
             result.dirs_moved,
```

- [ ] **Step 4: Add the flag and the help sentence**

Change `src/irsync/cli.py`:

```diff
diff --git a/src/irsync/cli.py b/src/irsync/cli.py
index 0d9ed85..b1f0673 100644
--- a/src/irsync/cli.py
+++ b/src/irsync/cli.py
@@ -25,10 +25,9 @@ def _build_parser() -> argparse.ArgumentParser:
             "rsync. Before each backup, irsync compares an inode snapshot of the source tree "
             "against the previous snapshot to detect moves/renames; those moves are replayed "
             "atomically on the backup tree before rsync runs, so renamed multi-GB files are "
-            "not retransferred. The replay needs a local destination: a remote destination "
-            "(host:/path) cannot be renamed on yet, so a moved file is deleted there and sent "
-            "again. If nothing changed since the last backup, the backup drive is never "
-            "accessed."
+            "not retransferred. On a remote destination (host:/path) the replay runs a small "
+            "helper over ssh, which needs Python 3.9 or later there. If nothing changed since "
+            "the last backup, the backup drive is never accessed."
         ),
     )
     parser.add_argument(
@@ -66,6 +65,16 @@ def _build_parser() -> argparse.ArgumentParser:
         metavar="PATH",
         help="SSH identity file for remote endpoints.",
     )
+    parser.add_argument(
+        "--no-remote-helper",
+        action="store_true",
+        help=(
+            "For a remote destination, run nothing there but rsync: a moved "
+            "entry is deleted on the backup and sent again, and the lists "
+            "leave out the default-excluded names. For a remote without "
+            "Python 3.9 or whose ssh key allows only rsync."
+        ),
+    )
     parser.add_argument(
         "--config",
         metavar="PATH",
```

- [ ] **Step 5: Run the tests and see them pass**

Run: `pixi run test -q tests/test_remote_destination.py tests/test_cli.py`
Expected: `54 passed`.

Run: `pixi run test -q`
Expected: `757 passed, 4 skipped`.

Run the remote tests three more times, since they start processes: `for i in 1 2 3; do pixi run test -q tests/test_remote_destination.py tests/test_destination.py tests/test_remote.py | tail -1; done`
Expected: `102 passed` three times.

- [ ] **Step 6: See it once by hand**

```bash
D=$(mktemp -d)
mkdir -p "$D/bin" "$D/src/a" "$D/src/b"
printf '#!/bin/sh\nwhile [ $# -gt 0 ]; do case "$1" in -p|-i|-l|-o) shift 2 ;; -*) shift ;; *) shift; break ;; esac; done\nexec sh -c "$*"\n' > "$D/bin/ssh"
chmod +x "$D/bin/ssh"
echo film > "$D/src/a/movie.mkv"
echo other > "$D/src/b/other"
export PATH="$D/bin:$PATH" PYTHONPATH=/workspace/src
pixi run python -m irsync "$D/src" "standin:$D/dest" --yes
mv "$D/src/a/movie.mkv" "$D/src/b/movie.mkv"
pixi run python -m irsync "$D/src" "standin:$D/dest" --yes
```

Expected in the second run: `Diff: 0 dir moves, 1 file moves, 0 modified, 0 created, 0 deleted.`, a preview with `a/movie.mkv  ->  b/movie.mkv` and no `=== Remote destination` note, and `Replay: 0 dir moves applied, 1 file moves applied, 0 skipped.` The stand-in `ssh` runs the remote side on this machine; no network is involved. Remove `$D` afterwards.

- [ ] **Step 7: Gate, then commit**

Run: `pixi run pre-commit run --all-files`
Expected: every hook `Passed`. If ruff or ruff-format changed a file, stage it again and rerun.

Run: `pixi run test-cov`
Expected: ends with `757 passed, 4 skipped` (see the Baseline constraint for the one-higher form).

```bash
git add src/irsync/backup.py \
  src/irsync/cli.py \
  tests/conftest.py \
  tests/test_cli.py \
  tests/test_remote_destination.py
git status --short
git commit -m "feat: replay moves on a remote destination, and refuse when its helper cannot run

Co-Authored-By: Claude <noreply@anthropic.com>"
```

`git status --short` must list exactly the files above as staged and nothing else staged.

**Guards checked on 2026-11-28:** `args.no_remote_helper` choosing no destination; the `ready()` call and its condition on moves; both `except RemoteFailure` handlers before the preview and the one around the replay; the `HelperUnavailable` and `Unreachable` branches of `_refuse_not_ready`; `ssh_port` and `ssh_key` handed to `RemoteDestination`.

---

### Task 8: CI proves the helper on Python 3.9

**Goal:** Add a CI job that runs the suite with a real Python 3.9 as the interpreter wherever a test runs the helper as a remote would, and fails if that interpreter is not a 3.9.

**Files:**
- Modify: `.github/workflows/test.yml`

**Acceptance Criteria:**
- [ ] `.github/workflows/test.yml` has a job `helper-floor` that installs Python 3.9 and 3.14, checks that `IRSYNC_TEST_HELPER_PYTHON` is a 3.9, and runs `pytest` with it set
- [ ] the `check yaml` hook passes
- [ ] locally, `IRSYNC_TEST_HELPER_PYTHON=<a 3.9> pixi run test -q` ends with `757 passed, 4 skipped`

**Verify:** `pixi run pre-commit run --all-files` → `check yaml ... Passed`; `IRSYNC_TEST_HELPER_PYTHON=<a 3.9> pixi run test -q` → `757 passed, 4 skipped`

**Steps:**

- [ ] **Step 1: Add the job**

Change `.github/workflows/test.yml`:

```diff
diff --git a/.github/workflows/test.yml b/.github/workflows/test.yml
index ba189cc..c3f8034 100644
--- a/.github/workflows/test.yml
+++ b/.github/workflows/test.yml
@@ -36,3 +36,31 @@ jobs:
       - run: python -m pip install --upgrade pip
       - run: pip install .[dev]
       - run: pytest
+
+  # irsync needs Python 3.12, but the helper it sends to a remote backup must
+  # run on whatever python3 that machine has, down to 3.9
+  # (irsync.dest_helper.MIN_PYTHON). Here the suite runs as usual and a 3.9
+  # plays the remote's python3 wherever a test runs the helper as a remote
+  # would (tests/conftest.py, HELPER_PYTHON).
+  helper-floor:
+    runs-on: ubuntu-latest
+    steps:
+      - uses: actions/checkout@v7
+      - uses: actions/setup-python@v7
+        id: floor
+        with:
+          python-version: "3.9"
+      - uses: actions/setup-python@v7
+        with:
+          python-version: "3.14"
+      - run: python -m pip install --upgrade pip
+      - run: pip install .[dev]
+      # An empty or wrong path would fall back to the suite's own interpreter
+      # and prove nothing, so fail here unless it really is a 3.9.
+      - name: Check that the helper's interpreter is Python 3.9
+        run: test "$("$IRSYNC_TEST_HELPER_PYTHON" -c 'import sys; print("%d.%d" % sys.version_info[:2])')" = "3.9"
+        env:
+          IRSYNC_TEST_HELPER_PYTHON: ${{ steps.floor.outputs.python-path }}
+      - run: pytest
+        env:
+          IRSYNC_TEST_HELPER_PYTHON: ${{ steps.floor.outputs.python-path }}
```

- [ ] **Step 2: Run what the job runs, locally**

```bash
pixi exec --spec "python=3.9.*" python -c "import sys; print(sys.executable)"
```

With the path it prints as `<py39>`:

Run: `test "$(<py39> -c 'import sys; print("%d.%d" % sys.version_info[:2])')" = "3.9"; echo $?`
Expected: `0`. With the workspace's own Python in place of `<py39>` it prints `1`: that is the job's guard against an empty or wrong path, which would otherwise fall back to the suite's interpreter and prove nothing.

Run: `IRSYNC_TEST_HELPER_PYTHON=<py39> pixi run test -q`
Expected: `757 passed, 4 skipped`.

The job itself first runs when the branch is pushed, which is the owner's step. Pushing a change to `.github/workflows/` needs the `workflow` scope on the token; `PROGRESS.md` has the gotcha and its workaround.

- [ ] **Step 3: Gate, then commit**

Run: `pixi run pre-commit run --all-files`
Expected: every hook `Passed`, `check yaml` included.

```bash
git add .github/workflows/test.yml
git status --short
git commit -m "ci: run the suite with Python 3.9 as the remote helper's interpreter

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 9: Record the decisions in the docs

**Goal:** Record AD-39, AD-40 and AD-41 and what they amend in the architecture document, describe remote destinations in the README, and bring `PROGRESS.md` and the design's status line up to date.

**Files:**
- Modify: `docs/design/irsync-architecture.md`
- Modify: `README.md`
- Modify: `PROGRESS.md`
- Modify: `docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md`

**Acceptance Criteria:**
- [ ] the architecture document has sections 39, 40 and 41, dated amendments under 9, 14, 16, 37 and 38, rows for `ssh.py`, `dest_helper.py`, `remote.py` and the four new test files, and the total of 761 tests
- [ ] `README.md` has a Remote destinations section, the rewritten Safety bullet, the three new files in the structure, and the note on running the helper's tests under Python 3.9
- [ ] `PROGRESS.md` says the work is implemented on the branch and not merged, lists AD-39 to AD-41, has the three new gotchas and the open question about a real ssh server, and counts 41 decisions
- [ ] the design's Status line says implemented on the branch
- [ ] `pixi run pre-commit run --all-files` passes and `pixi run test -q` still ends with `757 passed, 4 skipped`

**Verify:** `pixi run pre-commit run --all-files` → every hook `Passed`; `rg -c '^### (39|40|41)\.' docs/design/irsync-architecture.md` → `3`

**Steps:**

- [ ] **Step 1: The architecture document**

Change `docs/design/irsync-architecture.md`:

```diff
diff --git a/docs/design/irsync-architecture.md b/docs/design/irsync-architecture.md
index ed01a43..f77ad52 100644
--- a/docs/design/irsync-architecture.md
+++ b/docs/design/irsync-architecture.md
@@ -16,8 +16,9 @@ brutally expensive.
 snapshots the source tree's per-inode metadata
 `(dev, ino, type, nlink, size, mtime_ns, btime_ns, path)`, diffs that against the
 previous snapshot stored at `<src>/.irsync_snapshot.jsonl`, and **replays the
-detected moves on the dest tree using `os.rename` before invoking rsync**. rsync
-then only has to move new/changed bytes, not re-copy renamed files.
+detected moves on the dest tree with renames before invoking rsync**, on a
+local backup in the same process and on a remote one through a helper run over
+ssh. rsync then only has to move new/changed bytes, not re-copy renamed files.

 ## Algorithm / data flow

@@ -31,15 +32,19 @@ A single run proceeds as follows:
    creations, and deletions. Rows under a path rsync's exclude list skips are
    dropped from both snapshots first, so the diff covers exactly what rsync
    transfers (AD-32).
-   A baseline row under a default-excluded name is a hint: the local backup is
-   asked what it holds there before the diff (AD-36). A remote destination
+   A baseline row under a default-excluded name is a hint: the backup is
+   asked what it holds there before the diff (AD-36), a remote one through
+   the helper (AD-39). A remote destination run with `--no-remote-helper`
    cannot be asked, and its diff reports no moves (AD-37).
-3. **Replay detected moves on the dest.** `apply_moves` performs the dir/file
-   renames on the dest tree with `os.rename` (no-clobber guard, cross-device
-   pre-flight refusal) **before** rsync runs, so rsync sees files already in
-   their new locations.
-   The orchestrator reaches it through `LocalDestination.replay` (AD-38); a
-   remote destination gets no replay.
+3. **Replay detected moves on the dest.** The renames are planned locally
+   (`plan_replay`) and carried out on the dest tree by `dest_helper` (nothing
+   overwritten, no symlinked directory followed, a cross-filesystem check
+   before the first rename; AD-40) **before** rsync runs, so rsync sees files
+   already in their new locations.
+   The orchestrator reaches it through `Destination.replay` (AD-38): in this
+   process for a local destination, over ssh for a remote one (AD-39). When
+   the diff has moves, a remote destination is first asked whether it can
+   replay them, before the preview lists any (AD-41).
 4. **Invoke rsync.** rsync transfers the remaining new/changed content, with the
    three reserved-namespace files anchored-excluded.
 5. **Persist a fresh snapshot.** After a successful rsync, the new snapshot is
@@ -51,7 +56,8 @@ changes at all, the run short-circuits before any dest access. This invariant is
 AD-2, and AD-22 closed a pass-10 hole (early dest tempfile cleanup) that was
 secretly waking the backup drive on every run. The one exception is a
 `--no-exclude` run, which always reaches rsync (AD-35).
-Looking at the backup (AD-36) happens only on a run that reaches it anyway.
+Looking at the backup (AD-36) happens only on a run that reaches it anyway,
+and a run with nothing to do starts no ssh to a remote one.

 ## Package layout

@@ -59,49 +65,58 @@ Looking at the backup (AD-36) happens only on a run that reaches it anyway.

 | Module | Responsibility |
 |---|---|
-| `__init__.py` | `__version__ = "0.1.3"` |
+| `__init__.py` | `__version__` |
 | `__main__.py` | `python -m irsync` entry; calls `cli.main()` |
-| `cli.py` | `_build_parser` (argparse: positional `SOURCE` / `DESTINATION`, the safety overrides `--allow-unmounted`, `--require-mount`, `--allow-nonempty-dest`, `--allow-empty-source`, `--allow-massive-delete`, `--force`, the modes `--no-snapshot`, `--snapshot-only`, `--dry-run`, `--yes`, and `--config`, `--ssh-port`, `--ssh-key`, `--no-exclude`, `--debug`, `--version`) and `main`. Rejects `--force` + `--no-snapshot` and `--allow-massive-delete` + `--no-snapshot` at parse time (each flag is a no-op there), and a bad `--ssh-port` / `--ssh-key`. Loads the drive config lazily: only when `needs_drive_config` says the arguments need one, or `--config` is given, or the run is `--snapshot-only` with no destination (the config is consulted in case it names the source, and a discovery that finds none is tolerated); once a load is attempted, a config the arguments require that discovery cannot find, a missing explicit config (`--config`, `$DRIVECFG_CONFIG`) and any broken config are all refused with exit 2, and a plain `irsync SRC DEST` never attempts discovery. Dispatches `ALL` to `run_all_backups`, anything else to `run_backup`, and turns the refusal exceptions into exit 2 |
-| `options.py` | `Options` dataclass (`base_dir`, the mount-gate root, defaulting to `/media/<home-directory name>`; `drive_config`; `exclude_dirs`, defaulting to `.Trash-*`, `.cache`, `unfinished_downloads`; `max_errors`). The layout is never hardcoded: drive ids, named endpoints and the `ALL` order come from a `drivecfg.DriveConfig` via `Options.from_drive_config` (`Options.all_backups` is its `backup_order`), or `Options.without_drive_config` for a plain-path run. `ALL_ARG`; `needs_drive_config` (decides from the argument text alone whether a config is required); `resolve_source` (a source with no destination, for `--snapshot-only`: a configured name wins, otherwise a literal directory); `resolve_endpoints` maps raw CLI args to an `Endpoints` `(source, dest, source_is_remote, dest_is_remote)`. Every shorthand fails closed with `ValueError` when no loaded config defines it |
-| `paths.py` | `is_rsync_remote`, `ensure_local_dir`, `with_trailing_slash` |
+| `cli.py` | `_build_parser` (argparse: positional `SOURCE` / `DESTINATION`, the safety overrides `--allow-unmounted`, `--require-mount`, `--allow-nonempty-dest`, `--allow-empty-source`, `--allow-massive-delete`, `--force`, the modes `--no-snapshot`, `--snapshot-only`, `--dry-run`, `--yes`, and `--config`, `--ssh-port`, `--ssh-key`, `--no-remote-helper`, `--no-exclude`, `--debug`, `--version`) and `main`. Rejects `--force` + `--no-snapshot` and `--allow-massive-delete` + `--no-snapshot` at parse time (each flag is a no-op there), and a bad `--ssh-port` / `--ssh-key`. Loads the drive config lazily: only when `needs_drive_config` says the arguments need one, or `--config` is given, or the run is `--snapshot-only` with no destination (the config is consulted in case it names the source, and a discovery that finds none is tolerated); once a load is attempted, a config the arguments require that discovery cannot find, a missing explicit config (`--config`, `$DRIVECFG_CONFIG`) and any broken config are all refused with exit 2, and a plain `irsync SRC DEST` never attempts discovery. Dispatches `ALL` to `run_all_backups`, anything else to `run_backup`, and turns the refusal exceptions into exit 2 |
+| `options.py` | `Options` dataclass (`base_dir`, the mount-gate root, defaulting to `/media/<home-directory name>`; `drive_config`; `exclude_dirs`, defaulting to `.Trash-*`, `.cache`, `unfinished_downloads`; `max_errors`). The layout is never hardcoded: drive ids, named endpoints and the `ALL` order come from a `drivecfg.DriveConfig` via `Options.from_drive_config` (`Options.all_backups` is its `backup_order`), or `Options.without_drive_config` for a plain-path run. `ALL_ARG`; `needs_drive_config` (decides from the argument text alone whether a config is required); `resolve_source` (a source with no destination, for `--snapshot-only`: a configured name wins, otherwise a literal directory); `resolve_endpoints` maps raw CLI args to an `Endpoints` `(source, dest, source_is_remote, dest_is_remote)` and refuses a remote endpoint whose user or host begins with `-` (`paths.check_remote`, AD-39). Every shorthand fails closed with `ValueError` when no loaded config defines it |
+| `paths.py` | `is_rsync_remote`, `split_remote` (`[user@]host` and the path as typed), `check_remote` (refuses a user or host that ssh would read as an option), `ensure_local_dir`, `with_trailing_slash` |
+| `ssh.py` | How irsync starts ssh, in one place: `ssh_program` (`ssh` with the user's `-p` and `-i`, nothing else) and `rsync_rsh` (the same as the string for rsync's `-e`), so rsync's connection and the helper's cannot differ (AD-39) |
 | `display.py` | `display_name`: renders a file name or path so it is safe to print and unambiguous, escaping undecodable bytes, controls, format and separator characters, and backslashes (AD-34) |
 | `snapshot.py` | `snapshot_tree` (iterative walk, `lstat`-based, xdev-aware; raises `FileNotFoundError` / `NotADirectoryError` for a bad root); `Row` TypedDict `(dev, ino, type, nlink, size, mtime_ns, btime_ns, path)` and `Header`; `RowType` / `ROW_TYPES`, the one definition of the row type tags (`f`, `d`, `l`, `o`), used by row validation and by the diff; `write_snapshot`/`read_snapshot` (provenance header + row validation, streaming read, `surrogateescape` encoding; `read_snapshot` still parses the legacy headerless format, whose writer `write_jsonl` and reader `read_jsonl` were removed unused in the 2026-08-01 hygiene pass); shared `_validate_row` helper; `SnapshotMismatch` (the header names a different source root) and `SnapshotCorrupt` (a `ValueError` subclass: a path that is not a regular file, no rows, a malformed or non-object line, a missing key, an unknown type tag, a wrongly typed value, or a malformed path — the whole snapshot is refused rather than partially trusted); reserved-namespace constants `SNAPSHOT_FILENAME = ".irsync_snapshot.jsonl"`, `LOCKFILE_NAME = ".irsync.lock"`, `SNAPSHOT_TEMPFILE_PREFIX = ".irsync-snap-"` and `is_reserved_root_name`, the predicate over them that the snapshot walk and `preflight.py` share |
 | `statx.py` | ctypes wrapper around Linux `statx(2)` for `btime_ns`; returns `-1` when unavailable (non-Linux, no statx, FS without btime, dangling path) so the caller falls back to the size+mtime gate |
 | `diff.py` | `NodeInfo`, `index_by_inode`, `compute_moves` (returns `(dir_moves, file_moves, consumed_keys)`), `prune_redundant_dir_moves`, `plan_directory_moves` (cycle-safe via random temp suffix), `Changes` dataclass `(dir_moves, file_moves, modified, created, deleted)`, `compute_changes` (public API). Move gate: require size + `mtime_ns` match; if both sides have `btime_ns >= 0`, also require `btime_ns` match. `created`/`deleted` filter includes types `l` and `o`; type-change at same path is emitted as both deleted+created. `same_file` is the one identity check (AD-3, AD-13), shared with `baseline.py`; `compute_changes(detect_moves=False)` reports a path change as deleted and created (AD-37). |
-| `replay.py` | `apply_moves(dir_moves, file_moves, dest_root) -> ReplayResult`; pure `os.rename`, no-clobber guard, skips a move through a symlinked directory in the backup (`_through_symlink`, AD-9), refuses EXDEV; `CrossDeviceMoveError` + `_preflight_check_xdev` stats every planned src/dst path against `dest_root.st_dev` before any rename runs |
-| `destination.py` | What irsync may ask of a backup (AD-38): the `Destination` protocol (`look(paths)`, `replay(dir_moves, file_moves)`); `LocalDestination` (`look` by `lstat` under the resolved root, never following a symlinked directory below it, one `lstat` per directory on the way, no access for no paths; `replay` through `apply_moves`); `Seen` (type, size, mtime of one entry); `DestinationUnreadable` (a lookup failed for a reason other than absence) |
+| `replay.py` | The planning, which is pure: `plan_replay(dir_moves, file_moves) -> ReplayPlan` (the paths to check, then the renames in order: directories first, by way of temporary names for a cycle, then files with each old path rewritten for a renamed parent) and `tally` (counts and logs how the steps ended, as a `ReplayResult`). `apply_moves(dir_moves, file_moves, dest_root)` plans and has `dest_helper.run_steps` carry the plan out on a local root, turning its errors into `CrossDeviceMoveError` and path-naming `OSError`s (`os_error`) |
+| `dest_helper.py` | Every filesystem operation irsync performs on a backup (AD-40): `look` and `run_steps`, on paths as bytes, opening each directory relative to the one before with `O_NOFOLLOW`, renaming with `renameat2(RENAME_NOREPLACE)` where the kernel has it; `serve` reads one request and writes one reply. Standard library only, nothing imported from irsync, runs on Python 3.9 (`MIN_PYTHON`): a local destination calls it in this process and a remote one is sent its source |
+| `remote.py` | Reaching a remote backup (AD-39): `REMOTE_COMMAND` (the one constant a remote shell parses), `preamble` and `program` (what precedes every request on standard input), `encode_request`, `helper_command` (ssh's argument list), `call` (starts ssh in its own session, feeds it, checks the reply line by line against the grammar and stops at the first that fails), `Reply`, and the failures `HelperUnavailable`, `Unreachable` and `NotUnderstood` (all `RemoteFailure`) |
+| `destination.py` | What irsync may ask of a backup (AD-38): the `Destination` protocol (`ready()`, `look(paths)`, `replay(dir_moves, file_moves)`); `LocalDestination` (through `dest_helper` in this process; `look` never follows a symlinked directory below the root, examines a missing folder once, and touches nothing for no paths; `replay` through `apply_moves`); `RemoteDestination` (the same answers and the same plan through `remote.call`, one ssh per call that needs the remote, none for nothing to ask or rename; a `hello` for `ready()` unless a look already proved the helper); `Seen` (type, size, mtime of one entry); `DestinationUnreadable` (a lookup failed for a reason other than absence) |
 | `baseline.py` | What a baseline may say about the backup under the default-excluded names (AD-36), with no I/O: `split_hints`, `holds` (rsync's quick check: size and whole-second mtime), `checked_rows` (hints replaced by what the destination holds), `moved_out_candidates` (the hints a run with the excludes asks about) |
-| `rsync_runner.py` | `build_rsync_command` (anchored excludes for the three reserved-namespace files), `exclude_matcher` (the same exclude list as a path predicate, so the diff leaves out what rsync skips; AD-32), `run_dry_run`, `run_real_sync` (streams stderr live; `start_new_session=True`; routes cancellation through `os.killpg(getpgid(pid), SIGTERM/SIGKILL)` so ssh children die with rsync; installs a scoped SIGTERM handler that raises `KeyboardInterrupt` so cleanup fires on cron timeout) |
-| `backup.py` | Orchestrator: `run_backup` checks that rsync is available (unless `--snapshot-only`), resolves endpoints, runs the mount gates (AD-24, AD-29), acquires `_source_lock` for a local source (AD-8), and dispatches `_run_backup_for_endpoints` / `_run_snapshot_only`; `_run_backup_for_endpoints` runs the snapshot, diff, replay, rsync, persist pipeline and hosts the refusal guards — a corrupt snapshot (`SnapshotCorrupt`, refused per drive with exit 2 — AD-4), the catastrophic-delete ratio (AD-6, `CATASTROPHIC_DELETE_RATIO`), a non-empty destination with no baseline (AD-25), and an empty source with no baseline (AD-28) — skips the no-change short-circuit under `--no-exclude` and opens that run's preview with a note (AD-35), and hands `--no-snapshot` or a remote source to `_run_rsync_only`, which always runs the dry-run (so `--no-snapshot --yes` prints to stdout for cron auditability) and honors `--dry-run` (AD-30). Exit codes `EXIT_REFUSED` (2), `EXIT_LOCK_HELD` (75), `EXIT_ABORTED` (130). Previews: `_emit_preview` is the one place that pages when interactive and prints under `--yes` (AD-7), with `_show_preview` / `_format_preview` for a `Changes`, `_format_first_run_preview`, `_dry_run_preview`, and `_page_output` (`less` with `start_new_session=True`); `_confirm_or_abort`. Also `_atomic_write_snapshot` (fsyncs tempfile before `os.replace`), `_persist_snapshots` (dest first, then src — AD-15), `_cleanup_orphan_tempfiles` (scans both src and dest; dest call deferred until `apply_moves` — AD-22), and `run_all_backups` (an unmounted source is a skip; a failing drive, including one refused by a guard such as a corrupt snapshot, counts as one error and the batch carries on, until `max_errors` errors stop it; any other exception from one drive is logged with its traceback and counted the same way, except `RsyncUnavailable` — AD-33). Catches `CrossDeviceMoveError` around `apply_moves`. `_plan_changes` builds the diff's inputs: it asks the destination about baseline rows under the default-excluded names (AD-36) and, for a remote destination, turns moves into deletions and creations (AD-37). |
+| `rsync_runner.py` | `build_rsync_command` (anchored excludes for the three reserved-namespace files; `-e` from `ssh.rsync_rsh`), `exclude_matcher` (the same exclude list as a path predicate, so the diff leaves out what rsync skips; AD-32), `run_dry_run`, `run_real_sync` (streams stderr live; `start_new_session=True`; routes cancellation through `os.killpg(getpgid(pid), SIGTERM/SIGKILL)` so ssh children die with rsync; installs a scoped SIGTERM handler that raises `KeyboardInterrupt` so cleanup fires on cron timeout) |
+| `backup.py` | Orchestrator: `run_backup` checks that rsync is available (unless `--snapshot-only`), resolves endpoints, runs the mount gates (AD-24, AD-29), acquires `_source_lock` for a local source (AD-8), and dispatches `_run_backup_for_endpoints` / `_run_snapshot_only`; `_run_backup_for_endpoints` runs the snapshot, diff, replay, rsync, persist pipeline and hosts the refusal guards — a corrupt snapshot (`SnapshotCorrupt`, refused per drive with exit 2 — AD-4), the catastrophic-delete ratio (AD-6, `CATASTROPHIC_DELETE_RATIO`), a non-empty destination with no baseline (AD-25), and an empty source with no baseline (AD-28) — skips the no-change short-circuit under `--no-exclude` and opens that run's preview with a note (AD-35), and hands `--no-snapshot` or a remote source to `_run_rsync_only`, which always runs the dry-run (so `--no-snapshot --yes` prints to stdout for cron auditability) and honors `--dry-run` (AD-30). Exit codes `EXIT_REFUSED` (2), `EXIT_LOCK_HELD` (75), `EXIT_ABORTED` (130). Previews: `_emit_preview` is the one place that pages when interactive and prints under `--yes` (AD-7), with `_show_preview` / `_format_preview` for a `Changes`, `_format_first_run_preview`, `_dry_run_preview`, and `_page_output` (`less` with `start_new_session=True`); `_confirm_or_abort`. Also `_atomic_write_snapshot` (fsyncs tempfile before `os.replace`), `_persist_snapshots` (dest first, then src — AD-15), `_cleanup_orphan_tempfiles` (scans both src and dest; dest call deferred until `apply_moves` — AD-22), and `run_all_backups` (an unmounted source is a skip; a failing drive, including one refused by a guard such as a corrupt snapshot, counts as one error and the batch carries on, until `max_errors` errors stop it; any other exception from one drive is logged with its traceback and counted the same way, except `RsyncUnavailable` — AD-33). Catches `CrossDeviceMoveError` around the replay. `_plan_changes` builds the diff's inputs: it asks the destination about baseline rows under the default-excluded names (AD-36) and, for a remote destination run with `--no-remote-helper`, turns moves into deletions and creations (AD-37). A remote destination is otherwise a `RemoteDestination`: before the preview its `ready()` is called when the diff has moves, and `_refuse_not_ready` words the three refusals (AD-41); a replay that does not finish stops the run before rsync. |
 | `preflight.py` | Identity checks that run before irsync writes anything: `mount_gate_root` and `check_mounted` (the mountpoint gate under `base_dir`, with a `role` that raises `SourceNotMounted` or `DestinationNotMounted`, both subclasses of `EndpointNotMounted`; remotes and `base_dir` itself are exempt — AD-24, AD-29); `top_level_names` (a root's names, irsync's own left out); `foreign_dest_entries` (destination-root entries that are not irsync's own, `UnsafeDestination` when the destination cannot be listed — AD-25); `split_top_level` / `TopLevelSplit` (a destination's top-level names grouped as kept by rsync's excludes, also on the source, or deleted by a real run — AD-25); `source_root_is_empty` and `fresh_snapshot_is_empty` (the empty-source guard on the `--no-snapshot` and snapshot paths — AD-28); `check_rsync_available` (`RsyncUnavailable`). Reserved-name filtering goes through `snapshot.is_reserved_root_name` |

 ### `tests/`

 | File | Contents |
 |---|---|
-| `conftest.py` | Shared fixtures and helpers: `make_tree` (random trees with unique file sizes), `make_options` (factory building `Options` from a tmp_path-rooted drive config), `basic_options` (that factory's defaults), `write_drive_config` (writes a `drives.toml` of invented drive ids under a root), `cli_args` (the argparse `Namespace` the orchestrator expects, with overrides), `subprocess_pythonpath` (the `PYTHONPATH` a `python -m irsync` subprocess needs), `tree_signature`, `inode_for`; the invented ids `DRIVE_IDS`, `SOURCE_DRIVE`, `BACKUP_DRIVE`. `remote_host` puts a stand-in `ssh` first on `PATH` so that `host:/path` reaches this machine, and skips where rsync cannot be driven that way. |
-| `test_paths.py` | path-helper coverage |
+| `conftest.py` | Shared fixtures and helpers: `make_tree` (random trees with unique file sizes), `make_options` (factory building `Options` from a tmp_path-rooted drive config), `basic_options` (that factory's defaults), `write_drive_config` (writes a `drives.toml` of invented drive ids under a root), `cli_args` (the argparse `Namespace` the orchestrator expects, with overrides), `subprocess_pythonpath` (the `PYTHONPATH` a `python -m irsync` subprocess needs), `tree_signature`, `inode_for`; the invented ids `DRIVE_IDS`, `SOURCE_DRIVE`, `BACKUP_DRIVE`. `remote_host` puts a stand-in `ssh` first on `PATH` so that `host:/path` reaches this machine, with a `python3` for the helper, and skips where rsync cannot be driven that way; `remote_python` replaces that `python3` (a remote without Python, one that prints at login); `ssh_calls` lists what the stand-in was asked to run. `HELPER_PYTHON` is the interpreter that plays the remote's `python3`, from `IRSYNC_TEST_HELPER_PYTHON` (a 3.9 in CI's `helper-floor` job). |
+| `test_paths.py` | path-helper coverage, incl. `split_remote` and `check_remote` (a user or host beginning with `-`) |
+| `test_ssh.py` | `ssh_program` and `rsync_rsh`: the user's port and key and nothing else, the string rsync splits back into the same arguments, and `build_rsync_command` using it |
 | `test_display.py` | `display_name`: undecodable bytes, ASCII and other controls, format and separator characters, backslash doubling, ordinary names unchanged |
 | `test_snapshot.py` | snapshot round-trip (incl. `SnapshotCorrupt` for malformed or non-object lines, missing keys and invalid types, a file with no rows, wrongly typed values, paths irsync could not have written, a snapshot path that is a directory or FIFO; dotted names still valid; non-UTF-8 round-trip, streaming read, depth-1500 walk) |
 | `test_diff.py` | diff/move detection (incl. symlink add/delete/replace, NFS-sim via real `snapshot_tree` + forged row, real rename, type-"o" add/delete, type-change at same path, real-syscall kernel inode reuse — skips where btime collapses to mtime) |
-| `test_replay.py` | `apply_moves` behavior (incl. moves through a symlinked directory skipped, a symlinked destination root still replayed) |
-| `test_destination.py` | `LocalDestination` on real files: types, absence, a missing root, a symlinked folder not followed, a symlinked root followed, an unreadable folder, no access for no paths, one lookup for a missing folder, replay |
+| `test_replay.py` | `apply_moves` behavior (incl. moves through a symlinked directory skipped, a symlinked destination root still replayed), `plan_replay` and `tally`, and the four faults the helper fixed, each failing on the code before it: a folder swapped for a symlink during the replay, a file where a parent should be, a renamed symlink to another filesystem, a stale symlinked folder to another filesystem |
+| `test_dest_helper.py` | The helper's rules on real trees (AD-40): `look` (order, absence, symlinked folders, a folder that can be searched but not listed, bad paths, one lookup for a missing folder, one walk per folder, three descriptors at most, none left open) and `run_steps` (every outcome and their order, nothing overwritten by the kernel or by the fallback, a link put in place after the walk or where a parent is being made, a source that vanishes, the cross-filesystem check through `_device`, a failing step) |
+| `test_helper_wire.py` | The helper as a remote runs it, by starting `HELPER_PYTHON` with the loader and crafted bytes: each request and its reply, names as bytes, the root as typed (relative, `~`), a request cut short at every byte and malformed ones changing nothing, the remote command through each login shell installed (sh, bash, dash, zsh, fish, tcsh), a module planted where the command starts, a Python too old, and the helper standing alone (parses as 3.9, imports only the standard library, uses only the pinned `os` calls) |
+| `test_remote.py` | `helper_command`; the reply grammar (`read_reply`: every line, lines outside it, too many items, an over-long line left unread, output that ends early); `call` against the real helper and against fake remotes: no Python, a Python too old, ssh failing, a whole reply before a bad exit, text before the first line escaped, a reply that ends early, a remote that never stops talking, one that never reads |
+| `test_destination.py` | `LocalDestination` on real files: types, absence, a missing root, a symlinked folder not followed, a symlinked root followed, an unreadable folder, no access for no paths, one lookup for a missing folder, paths asked folder by folder, replay. `RemoteDestination` through the stand-in ssh: the same answers and the same replay as a local destination, a relative root, an unreadable folder or root naming the remote path, no ssh for nothing to do, `ready()` connecting once, a remote without Python, endpoints the helper cannot serve; and crafted replies mapped to what a local destination raises |
 | `test_baseline.py` | `split_hints`, `holds` (both edges of the whole second), the 2026-11-25 design's section 1 table through `compute_changes`, `moved_out_candidates`, and the invariant that a run with the excludes lists nothing under an excluded name |
 | `test_excluded_names.py` | end to end with the real rsync and a local destination (AD-36): the reproduced cases 1 to 4, folders moved out, the whole-second rule against rsync itself, a backup that cannot be read, the note, and no lookup without a file moved out |
-| `test_remote_destination.py` | end to end to a remote destination through `remote_host` (AD-37): moves listed as deleted and created, the note and the warning, the >50% guard and its added sentence, `--no-exclude` leaving the excluded names out of the lists |
+| `test_remote_destination.py` | end to end to a remote destination through `remote_host`. With the helper (AD-39): a renamed folder and a moved file renamed on the remote with their inodes kept, the helper using the user's port and key, a large rename replayed, `--no-exclude` listing what the remote holds, a file moved out of an excluded folder renamed, no ssh for a run with nothing to do, only rsync for a run without moves, `--dry-run`, relative and `~/` destinations. Not ready (AD-41): no Python (with a move, and under `--no-exclude`), unreachable, a shell that prints at login, a replay that does not finish. With `--no-remote-helper` (AD-37): moves listed as deleted and created, the note and the warning, the >50% guard and its added sentence, `--no-exclude` leaving the excluded names out of the lists. A host that looks like an option refused before any process starts |
 | `test_rsync_runner.py` | rsync invocation + subprocess isolation (incl. `start_new_session`, KeyboardInterrupt-during-stream, killpg-on-cancel, SIGTERM handler installed/restored/raises), and `exclude_matcher` checked against what real rsync copies |
 | `test_options.py` | config-backed endpoint resolution (drive ids and named endpoints from an invented-id `drivecfg` config, plain paths, remotes), `Options` without a config, `all_backups` from `backup_order`, `needs_drive_config`'s rules, `resolve_source` |
 | `test_preflight.py` | pre-flight identity checks: `mount_gate_root`, `check_mounted` (exemptions, `role`-specific exceptions), `foreign_dest_entries`, `split_top_level` (exclude-first grouping, `--no-exclude`, exact name matching), `source_root_is_empty`, `fresh_snapshot_is_empty`, `check_rsync_available` |
 | `test_cli.py` | end-to-end `python -m irsync` runs plus in-process `main` calls: flag validation (incl. parse-time rejection of `--force --no-snapshot` and `--allow-massive-delete --no-snapshot`), lazy config loading (no config for plain paths, `--config`, `--snapshot-only` fallbacks, broken-config refusals), and help text |
 | `test_main.py` | `python -m irsync` exit-code propagation: a stubbed `main` return value becomes the process exit status, and an unstubbed held-lock run exits 75 |
-| `test_backup.py` | orchestrator coverage (incl. persist ordering, dest orphan cleanup, pager session detachment, dest-untouched-on-no-change, fsync-before-replace ordering, a corrupt snapshot refusing only its own drive, a snapshot path outside the tree refused with files outside the backup untouched, a source symlink replaced by a directory writing nothing outside the backup, an `ALL` run surviving a bad snapshot or an unexpected per-drive error while missing rsync still stops it, excluded paths left out of the diff: trash moves, restores, an emptied trash, `--no-exclude`; `--no-exclude` reaching rsync on an unchanged source, its preview note, and the short-circuit kept for an empty exclude list) |
+| `test_backup.py` | orchestrator coverage (incl. persist ordering, dest orphan cleanup, pager session detachment, dest-untouched-on-no-change, fsync-before-replace ordering, a corrupt snapshot refusing only its own drive, a snapshot path outside the tree refused with files outside the backup untouched, a source symlink replaced by a directory writing nothing outside the backup, an `ALL` run surviving a bad snapshot or an unexpected per-drive error while missing rsync still stops it, excluded paths left out of the diff: trash moves, restores, an emptied trash, `--no-exclude`; `--no-exclude` reaching rsync on an unchanged source, its preview note, and the short-circuit kept for an empty exclude list; a file replaced by a folder of the same name with a file moved into it) |
 | `test_integration.py` | 4 end-to-end tests: umbrella exercising every reproducible bug from passes 1-7 + symlink add/delete + 8 random fuzz moves; cross-device refusal via real preflight; isolated H1 symlink add/delete regression net; `--no-snapshot --yes` audit-trail invariant. Pickers use the 10-attempt no-op retry loops from `make_random_moves.py` |

-Total: 520 tests as of 2026-11-26 (432 on 2026-11-23, 425 on 2026-11-22, 381 on
-2026-10-19, 337 at the 2026-10-18 hygiene pass, 168 at the pass-10 migration).
-One of them, the kernel inode-reuse btime test, skips where btime collapses to
-mtime (e.g. tmpfs), so a run reports either 520 passed or 519 passed, 1
-skipped.
+Total: 761 tests with the replay over ssh (design of 2026-11-28); 520 on
+2026-11-26, 432 on 2026-11-23, 425 on 2026-11-22, 381 on 2026-10-19, 337 at the
+2026-10-18 hygiene pass, 168 at the pass-10 migration. Some skip by design: the
+kernel inode-reuse btime test where btime collapses to mtime (e.g. tmpfs), and
+one test per login shell that is not installed (zsh, fish and tcsh on a plain
+Linux machine), so such a run reports 757 passed, 4 skipped, or 758 passed, 3
+skipped when the inode-reuse test runs.

 ## Architectural decisions

@@ -259,8 +274,17 @@ symlink pointed), and a tampered snapshot can name one (`link/victim.txt`).
 Rsync then transfers the skipped data. Paths are built on the resolved
 `dest_root`, so a destination reached through a symlinked mount point still
 replays.
-The orchestrator reaches it through `LocalDestination.replay` (AD-38). A remote
-destination gets no replay, and its run says so (AD-37).
+The orchestrator reaches it through `LocalDestination.replay` (AD-38).
+
+**Amended 2026-11-28 (AD-40).** `apply_moves` now plans the renames
+(`plan_replay`) and `dest_helper.run_steps` carries them out, for a local
+destination in this process and for a remote one over ssh (AD-39). The symlink
+rule is no longer a check before a rename by path, which a symlink put in place
+between the two defeated: each directory is opened without following links and
+the rename is made relative to the open directories. "Skips a move when the
+destination already exists" is enforced by the kernel on Linux
+(`RENAME_NOREPLACE`). A non-directory where a parent of the new path should be
+is a skipped move, where it used to raise and refuse every run.

 ### 10. Cycle-breaking temp names use random suffixes

@@ -326,6 +350,15 @@ catches it, logs a clear message, returns code 2, and intentionally does NOT
 persist the snapshot, so a re-run with corrected dest config still uses the
 right baseline.

+**Amended 2026-11-28 (AD-40).** The check is `dest_helper`'s, made before the
+first rename on every original path of every planned move, by `lstat` and
+without following a symlink: the entry itself, if it exists, and each directory
+on the way must be on the root's filesystem. So a renamed symlink counts as
+where it lies, not where it points, and a path behind a symlinked directory is
+left out, since its step is skipped anyway; both used to refuse the run, every
+time. A remote destination reports the same refusal (`xdev`). An entry that
+cannot be examined is left to its step, which fails with the precise error.
+
 ### 15. Snapshot persist order: dest first, src second

 `_persist_snapshots` writes the **dest snapshot first**, then the source
@@ -360,6 +393,12 @@ earlier isolation incomplete on cron timeout / `systemctl stop`. The handler is
 restored on exit via try/finally, and installation is skipped on non-main
 threads (`signal.signal` would raise `ValueError` there — defensive).

+The helper's ssh (`remote.call`, AD-39) is started the same way, in its own
+session, and its group is ended whenever `call` is left, a reply that breaks the
+grammar included. One consequence holds for both: a process in its own session
+has no terminal, so ssh cannot ask for a passphrase or a password there, and a
+remote endpoint needs a key that works without a terminal prompt.
+
 ### 17. Pager subprocess detachment

 `_page_output`'s `less` subprocess is also spawned with `start_new_session=True`
@@ -786,6 +825,11 @@ AD-36 does not apply: a `--no-exclude` run leaves the excluded names out of the
 lists on both sides and keeps AD-35's original note. What rsync transfers is
 unchanged.

+**Amended 2026-11-28 (AD-39, AD-41).** The helper exists. All of the above now
+describes a remote destination run with `--no-remote-helper`, and only that:
+without the flag a remote destination is looked at and renamed on like a local
+one, and a run that needs the helper where it cannot run is refused.
+
 ### 38. One interface for the destination

 `destination.Destination` is what irsync may ask of a backup: `look(paths)`,
@@ -800,6 +844,141 @@ behind one is reported as absent. Each directory on the way is examined once,
 so a folder the backup lacks costs one `lstat` whatever lies below it, and
 asking about no path touches nothing.

+**Amended 2026-11-28.** `RemoteDestination` is the second implementation
+(AD-39), and both run the same code (AD-40). The interface gained `ready()`,
+which raises unless the destination can be looked at and renamed on: nothing
+for a local one, one `hello` over ssh for a remote one unless a look in the
+same run already proved the helper. The orchestrator holds `None` only under
+`--no-remote-helper`.
+
+### 39. A remote backup is reached by a helper sent over ssh
+
+For a remote destination (`host:/path`) irsync runs one fixed command over
+ssh, `remote.REMOTE_COMMAND` (`python3 -I -c '<loader>'`), and sends
+everything else on its standard input, each part as long as the number before
+it says: a preamble that any Python 3 runs, the source of `dest_helper.py`,
+and one request. The preamble opens the reply with the format and Python
+versions and stops there on a Python older than 3.9.
+
+- **Nothing to keep in step.** Nothing is installed or written on the remote,
+  and the helper is always this irsync's own. So the request and reply format
+  carries no promise of compatibility and may change with any release.
+- **No file name reaches a shell.** The remote command is a constant, the only
+  text a remote shell parses (run through sh, bash, dash, zsh, fish and tcsh).
+  The root and every path travel as bytes ended by a NUL.
+- **Isolated mode.** `-I` keeps the directory the command starts in and every
+  `PYTHON*` variable out of the interpreter. Without it a `ctypes.py` planted
+  in the login directory ran in place of the standard library.
+- **A reply cannot carry anything.** It is ASCII lines of fixed words and
+  numbers, with no file name and no free text. `remote.call` checks each line
+  against the grammar, reads at most 65 bytes of a line and no more items than
+  it asked for, and stops at the first line that fails. An item is known by
+  its position and an error by its number, which irsync words itself. What the
+  remote wrote to standard error is shown only on failure: its last line, cut
+  to 200 bytes and escaped (AD-34). A broken or hostile remote can refuse a
+  run or answer a look wrongly about a backup it controls anyway; it cannot
+  name a local path, run anything locally, or write to the terminal.
+- **One ssh command.** `ssh.ssh_program` builds it for rsync's `-e` and for
+  the helper, so both use the same program, port and key; irsync passes no
+  option that relaxes host-key checking. The helper's connection adds `-T -x
+  -a -o ClearAllForwardings=yes` and `--`. A user or host that begins with `-`
+  is refused when the endpoints are resolved, on either side
+  (`paths.check_remote`): rsync 3.4.1 hands such a host to ssh as an option.
+- **Its own session**, ended with its whole group (AD-16).
+- **The root** is the text after `host:` as typed: absolute, relative to the
+  directory the remote command starts in (where rsync resolves it too), or
+  below the home directory for `~` and `~/`. `~name` and rsync's daemon syntax
+  are not served; AD-41 applies to them.
+- **Only when needed.** A look when hints must be checked (AD-36), a `hello`
+  before the preview when the diff has moves and no look has proved the helper
+  yet, and the replay: up to three ssh connections in a run where 0.2.0 made
+  one, and none besides rsync's in a run without moves or hints. A run with
+  nothing to do starts no ssh at all (AD-2).
+
+Set aside: irsync installed on the remote, as rsync does with `rsync
+--server` (a second install to keep in step, and a format that must stay
+compatible across versions), and `sftp` or shell tools (OpenSSH's sftp rename
+overwrites, neither can refuse a symlinked directory, and shell commands mean
+quoting every name). An installed helper, for an ssh key locked to one
+command, can be added without a redesign: the helper is one self-contained
+file whose reply opens with a version.
+
+No real ssh server, network or macOS remote had been tried when this was
+written; the design (`docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md`)
+lists what was run and what was not.
+
+### 40. One implementation of what irsync does on a backup
+
+`dest_helper.py` holds every filesystem operation irsync performs on a backup,
+`look` and `run_steps`. `LocalDestination` calls them in this process and
+`RemoteDestination` sends the file's source (AD-39), so a local and a remote
+backup follow the same rules and cannot drift apart. The file is standard
+library only, imports nothing from irsync, takes paths as bytes, and runs on
+Python 3.9 (`MIN_PYTHON`), though irsync itself needs 3.12: ruff's pyupgrade
+rules are off for it, and CI's `helper-floor` job runs the suite with a 3.9 as
+the remote's `python3`.
+
+- **Operations.** Below the root it opens directories, examines entries
+  (`lstat`), creates directories and renames. It has no code that deletes,
+  opens a file, or writes one; a test pins the `os` calls it uses. rsync stays
+  the only thing that deletes or changes a file on a backup.
+- **Paths.** Relative, with no empty, `.` or `..` component. One bad path
+  rejects a whole request before anything is touched, whatever `read_snapshot`
+  already refused (AD-4).
+- **Walking.** Each directory is opened relative to the one before it with
+  `O_DIRECTORY | O_NOFOLLOW` (as `O_PATH` on Linux, so a directory that can be
+  searched but not listed still works), three descriptors at most however
+  deep. The kernel refuses a symlink at every step, so one put in place after
+  an earlier look redirects nothing. The check-then-rename this replaced was
+  defeated by a thread swapping a folder for a symlink: the replayed file
+  landed outside the backup, usually on the first move (reproduced
+  2026-11-28).
+- **Outcomes.** A step ends, the first that applies, as `symlink` (a symlinked
+  directory on the way to the old or the new path), `missing` (the old path,
+  or a directory on the way to it, is not there), `exists` (something is at
+  the new path, or a non-directory sits where one of its parents should be),
+  or `moved`. All but `moved` leave the backup as it was and count as skipped.
+- **No overwrite.** On Linux the rename is `renameat2` with
+  `RENAME_NOREPLACE`, through `ctypes`. Where that is missing or the
+  filesystem lacks it (a local macOS backup, a very old kernel), the helper
+  looks and then renames; a file created at exactly the new name in between
+  could then be replaced, inside the already open directory.
+- **Cross-filesystem check** before the first rename (AD-14).
+- **All or nothing to start.** A request is read whole and checked (header,
+  counts, end marker, every path) before anything is done, so one cut short
+  changes nothing. Once started, a step that fails stops the helper there; the
+  renames made stay, and the next run skips them (AD-9).
+
+Three faults of the earlier `apply_moves` went with it, each reproduced on
+2026-11-28 or before: a file replaced by a folder of the same name, with a file
+moved into it, refused every run (`NotADirectoryError`); a renamed symlink to
+another filesystem, and a move behind a stale symlinked folder to another
+filesystem (an open question since 2026-10-19), were each refused as
+cross-device moves, every time.
+
+### 41. A remote that cannot run the helper refuses the run
+
+When a run needs the helper, for a look or for moves, and it cannot run on the
+remote (no `python3`, one older than 3.9, a key that may only run rsync, a
+`~name` path, daemon syntax), the run exits 2 before the preview with nothing
+written. The message names the reason, what the helper was needed for, and
+`--no-remote-helper`. With that flag the helper is never tried and the run is
+AD-37's in every respect.
+
+Two other failures are refused without offering the flag, since rsync fails
+there as well: ssh exiting with 255, its own failure status, before a whole
+reply arrived (it could not connect, or lost the connection), and a reply that
+breaks the grammar (a remote shell that prints text at login). When the replay
+does not finish after the confirmation, the run stops before rsync and keeps
+the snapshot: nothing was deleted, and the next run plans the same moves and
+skips those already made.
+
+Refusing, and not falling back to AD-37 on its own, is the owner's decision
+(2026-11-28): under `--yes` nobody reads the note, and deleting and re-sending
+a moved tree opens the window in which a transfer cut off part-way leaves the
+backup with neither copy. Behaviour change in 0.3.0: a run to a remote
+destination that has moves now needs Python 3.9 there, or the flag.
+
 ## Appendix A — bug catalog

 28 bugs fixed across 10 review passes (passes 1-8 plus pass 10; pass 9 was
```

- [ ] **Step 2: The README**

Change `README.md`:

````diff
diff --git a/README.md b/README.md
index 40a41f4..ce96f2b 100644
--- a/README.md
+++ b/README.md
@@ -5,10 +5,10 @@ the source drive, the original `rsync` deletes the old path on the backup drive
 and re-transfers the (often huge) file from scratch. `irsync` avoids that by
 keeping an inode snapshot at the root of the source tree, comparing it against
 a fresh snapshot on each run, and replaying just the moves/renames atomically
-on the backup tree before invoking `rsync` for the actual content delta. The
-replay needs a local backup: on a remote destination (`host:/path`) a moved
-file is deleted and sent again, and the preview says so. When no source
-changes are detected at all, the backup drive is never accessed.
+on the backup tree before invoking `rsync` for the actual content delta. On a
+remote destination (`host:/path`) the replay runs a small helper over ssh,
+which needs Python 3.9 or later there. When no source changes are detected at
+all, the backup drive is never accessed.

 ## Installation

@@ -41,6 +41,11 @@ irsync /mnt/data /mnt/data_backup --yes
 # Force a full rsync run even when the snapshot says nothing changed.
 irsync /mnt/data /mnt/data_backup --yes --force

+# Back up to another machine over ssh. Renames are replayed there by a small
+# helper that irsync sends with each run: the remote needs Python 3.9 or
+# later, and nothing is installed on it.
+irsync /mnt/data backup@nas:/srv/backups/data --yes
+
 # Also back up what is normally skipped (.Trash-*, .cache,
 # unfinished_downloads). This always runs rsync, changed or not. To a
 # local backup the preview lists those names too, checked against the
@@ -57,6 +62,34 @@ irsync /mnt/data /mnt/data_backup --no-snapshot

 Everything above works on plain paths and needs no configuration at all.

+## Remote destinations
+
+With `host:/path` or `user@host:/path` as the destination, irsync replays
+moves on the remote backup through a small helper. A run that needs it starts
+`python3` on the remote over ssh and sends the helper on standard input.
+Nothing is installed on the remote and nothing is left there.
+
+- **What the remote needs.** Python 3.9 or later as `python3`, and an ssh
+  login that may run it. irsync uses your `ssh` with your config, keys and
+  known hosts, plus `--ssh-port` and `--ssh-key` if you pass them; the helper
+  and rsync connect the same way. ssh gets no terminal from irsync, so the key
+  has to work without a passphrase prompt (an agent, or a key without one).
+- **What the helper can do.** Inside the backup it looks at entries, creates
+  folders and renames. It cannot delete, cannot overwrite, and cannot read or
+  write file contents; it never follows a symlinked folder. No file name is
+  ever passed to a remote shell, and nothing the remote sends back is printed
+  unescaped.
+- **When it runs.** Only when a run has moves to replay, or has to check what
+  the backup holds under the names irsync normally skips. A run with nothing
+  to do does not contact the remote at all.
+- **When it cannot run.** The run stops with exit code 2 before changing
+  anything, and says why. `--no-remote-helper` goes on without it; see
+  [Safety](#safety).
+
+The destination path is used as you type it: absolute, relative to the remote
+login directory, or `~/...`. A path beginning with `~otheruser` and rsync's
+daemon syntax (`host::module`) get no helper.
+
 ## Configuration

 irsync can also take shorthands — a drive id, a named endpoint such as `~` or
@@ -234,13 +267,19 @@ the destination, and irsync would exit 0 and call it a successful backup.
   and copied (under `--no-exclude`, a stale copy at the old path is also
   listed as deleted). If that look fails for any reason other than the file
   not being there (permission denied, an I/O error), the run refuses with
-  exit code 2 before writing anything.
-- **A remote destination gets no renames.** Moves are replayed only on a
-  local destination. With `host:/path` as the destination, anything moved or
-  renamed is listed as deleted and created, because rsync deletes it there
-  and sends it again, and a note in the preview says so. Those entries count
-  toward the more-than-half check above, so a large rename to a remote
-  destination is refused until you pass `--allow-massive-delete`.
+  exit code 2 before writing anything. A remote backup is looked at the same
+  way, through the helper.
+- **A remote destination cannot run irsync's helper.** When a run to
+  `host:/path` has moves to replay, or has to look at the backup, and the
+  remote cannot run the helper (no `python3`, one older than 3.9, an ssh key
+  that only permits rsync), irsync refuses with exit code 2 before writing
+  anything. `--no-remote-helper` runs without it: anything moved or renamed
+  is then listed as deleted and created, because rsync deletes it there and
+  sends it again, and a note in the preview says so. Those entries count
+  toward the more-than-half check above, so a large rename is refused until
+  you also pass `--allow-massive-delete`. A remote that cannot be reached, or
+  whose login shell prints text before the helper answers, is refused too;
+  rsync does not work there either.
 - **`--dry-run` changes nothing.** Honored on both the normal (snapshot)
   path and `--no-snapshot`: irsync shows what rsync would do and exits 0
   without touching the destination or persisting a snapshot, on either
@@ -279,14 +318,17 @@ the prompt (130).

 ```
 src/irsync/
-  paths.py          # is_rsync_remote, ensure_local_dir, with_trailing_slash
+  paths.py          # is_rsync_remote, split_remote, check_remote, ensure_local_dir
+  ssh.py            # the one ssh command line, for rsync's -e and for the helper
   display.py        # display_name — file names made safe to print in previews
   snapshot.py       # snapshot_tree, write_snapshot, read_snapshot, SNAPSHOT_FILENAME
   statx.py          # ctypes statx(2) wrapper — inode birth time (btime)
   preflight.py      # mount / empty-source / nonempty-dest / rsync-present guards
   diff.py           # compute_changes, plan_directory_moves (cycle-safe)
-  replay.py         # apply_moves — atomic os.rename on the dest tree
-  destination.py    # Destination, LocalDestination — look at the backup, rename on it
+  replay.py         # plan_replay, tally, apply_moves — the renames, planned and counted
+  dest_helper.py    # every filesystem operation on a backup; also sent to a remote one
+  remote.py         # the remote command, what is sent to it, and the reply grammar
+  destination.py    # Destination, LocalDestination, RemoteDestination
   baseline.py       # what a baseline may claim about the backup under excluded names
   rsync_runner.py   # build_rsync_command, run_dry_run, run_real_sync
   options.py        # Options dataclass, drivecfg-backed resolve_endpoints/resolve_source
@@ -308,6 +350,17 @@ pixi run typecheck    # mypy --strict
 pixi run pre-commit run --all-files
 ```

+irsync needs Python 3.12, but the helper it sends to a remote backup
+(`src/irsync/dest_helper.py`) has to run on Python 3.9. The tests that run the
+helper as a remote would use the interpreter named by
+`IRSYNC_TEST_HELPER_PYTHON`, by default their own. CI's `helper-floor` job
+sets it to a 3.9; locally:
+
+```bash
+pixi exec --spec "python=3.9.*" python -c "import sys; print(sys.executable)"
+IRSYNC_TEST_HELPER_PYTHON=<the path it printed> pixi run test
+```
+
 ### `drivecfg` on PyPI

 `pyproject.toml` declares `drivecfg>=0.1,<1` as a real runtime dependency.
````

- [ ] **Step 3: PROGRESS.md and the design's status**

Change `PROGRESS.md`:

```diff
diff --git a/PROGRESS.md b/PROGRESS.md
index 5e93a0c..9edda96 100644
--- a/PROGRESS.md
+++ b/PROGRESS.md
@@ -4,13 +4,13 @@ This file is the session-resume entry point mandated by `CLAUDE.md` — read it

 ## Current work

-- **Status:** Replay over ssh is designed and planned, not yet built. Design, approved by the owner on 2026-11-28: [`docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md`](docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md). Plan and task tracker: [`docs/superpowers/plans/2026-11-28-replay-over-ssh.md`](docs/superpowers/plans/2026-11-28-replay-over-ssh.md) and its `.tasks.json`. Both are on the local branch `replay-over-ssh`, which is not pushed. For a remote destination irsync runs one fixed command over ssh and sends a small helper and one request on standard input; the helper looks at paths and renames, and the same file does that work for a local destination, so both follow one set of rules. A remote that cannot run it refuses the run unless `--no-remote-helper` is given, which keeps 0.2.0's behaviour. The design also fixes four faults in the local replay, listed under its Problem heading; all four are reproduced, three of them on 2026-11-28.
+- **Status:** Replay over ssh is implemented on the local branch `replay-over-ssh`: not merged, not pushed, not released (design: [`docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md`](docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md); plan and task tracker: [`docs/superpowers/plans/2026-11-28-replay-over-ssh.md`](docs/superpowers/plans/2026-11-28-replay-over-ssh.md) and its `.tasks.json`). For a remote destination irsync runs one fixed command over ssh and sends a small helper and one request on standard input; the helper looks at paths and renames (AD-39). The same file does that work for a local destination, so both follow one set of rules, and four faults of the earlier local replay went with it (AD-40). A remote that cannot run the helper refuses the run unless `--no-remote-helper` is given, which keeps 0.2.0's behaviour (AD-41). 761 tests (757 passed, 4 skipped on a plain Linux machine). It has not met a real ssh server yet: see Open questions.
 - **Before that (2026-11-25 to 2026-11-27):** "Ask the backup" (design: [`docs/superpowers/specs/2026-11-25-excluded-names-backup-truth-design.md`](docs/superpowers/specs/2026-11-25-excluded-names-backup-truth-design.md); plan and task tracker: [`docs/superpowers/plans/2026-11-25-ask-the-backup.md`](docs/superpowers/plans/2026-11-25-ask-the-backup.md) and its `.tasks.json`) is merged into `main` (fast-forward, 2026-11-26, branch `ask-the-backup` deleted), pushed, and released as 0.2.0 on 2026-11-27. Under a default-excluded name the local backup is asked what it holds before the diff, so a file is listed as a move only when the backup holds it and copied only when it does not (AD-36); a remote destination claims no moves (AD-37); both go through one destination interface (AD-38). The final whole-branch review (2026-11-26) and its one fix pass were merged with it (520 tests: 519 passed, 1 skipped); what it left for the owner is in Open questions. One of those is settled: the local `--no-exclude` note said the lists cannot show a file "no earlier run recorded", which was false for a file an earlier `--no-exclude` run copied and a later run's baseline dropped; with the owner's approval it now says "the last run did not record" (`1a5ca9e`, merged into local `main` by fast-forward on 2026-11-26, branch deleted).
 - **Earlier (2026-11-23):** `--no-exclude` always reaching rsync (design: [`docs/superpowers/specs/2026-11-23-no-exclude-runs-rsync-design.md`](docs/superpowers/specs/2026-11-23-no-exclude-runs-rsync-design.md); bounded work, no plan document) is merged (fast-forward, 2026-11-23, branch deleted; fix `bebea76`), pushed, and released as 0.1.3: with a baseline, `--no-exclude` skips the no-change short-circuit, and its preview opens with a note that rsync also syncs the excluded names (AD-35).
 - **Earlier (2026-11-22/23):** The first-backup summary fix (design: [`docs/superpowers/specs/2026-11-22-first-run-preview-design.md`](docs/superpowers/specs/2026-11-22-first-run-preview-design.md); bounded work, no plan document) is merged, pushed, and released as 0.1.2: the summary and the `--allow-nonempty-dest` refusal count both sides at their top level and split the destination's names (Rule 1 `dc1fa59`, `4d47d3b`; Rule 2 `0c1a4c2`; AD-25), and every name in a preview goes through `display_name` after a reproduced crash on a non-UTF-8 file name (Rule 3 `7f81ad1`, `e59f8ba`; AD-34). Dependabot #4 (`pypa/gh-action-pypi-publish` 1.14.2 → 1.14.3, the pinned SHA checked against the signed `v1.14.3` tag) was merged locally with `--no-ff` (`f66a97c`) plus its pin comment (`c210d81`); `main` now pushes over HTTPS, since the injected token carries `workflow` scope. The first CI run of that push failed only on `macos-latest` (APFS refuses the non-UTF-8 test fixture; see Gotchas), fixed in `35b91ef`.
 - **Earlier (2026-10-19):** the 2026-10-18 hygiene pass and the fixes for its three reproduced hazards are merged into local `main`, each a fast-forward on 2026-10-19 with its branch deleted: the empty baseline (`d1bf4c6`), the trash replay (`cd277ea`, AD-32), and one bad drive killing an `ALL` run (`139db1a`, `32e5faf`, AD-33), together with a path escape found while fixing it (`0d32b46`, AD-4; `ec7ab83`, AD-9). All of it is pushed and released as 0.1.1.
-- **Pointer:** the completed plan and task tracker: [`docs/superpowers/plans/2026-10-18-hygiene-pass.md`](docs/superpowers/plans/2026-10-18-hygiene-pass.md) and its `.tasks.json`; what was applied (with commit hashes), found, kept, and counted: the 2026-10-18 entry in [`docs/hygiene-notes.md`](docs/hygiene-notes.md). Architecture, algorithm, all 38 decisions, bug catalog, and invoke examples live in [`docs/design/irsync-architecture.md`](docs/design/irsync-architecture.md).
-- **Next action:** Execute the replay-over-ssh plan on the branch `replay-over-ssh`, task by task from its `.tasks.json`. What the 2026-11-26 final review left for the owner is in Open questions.
+- **Pointer:** the completed plan and task tracker: [`docs/superpowers/plans/2026-10-18-hygiene-pass.md`](docs/superpowers/plans/2026-10-18-hygiene-pass.md) and its `.tasks.json`; what was applied (with commit hashes), found, kept, and counted: the 2026-10-18 entry in [`docs/hygiene-notes.md`](docs/hygiene-notes.md). Architecture, algorithm, all 41 decisions, bug catalog, and invoke examples live in [`docs/design/irsync-architecture.md`](docs/design/irsync-architecture.md).
+- **Next action:** The owner decides how to integrate the branch `replay-over-ssh`. After a merge, and when the owner says so: push (the branch touches `.github/workflows/test.yml`, so the token-scope gotcha below applies) and release as 0.3.0 per `RELEASING.md`, since a run can now refuse where it did not before. What the 2026-11-26 final review left for the owner is in Open questions.
 - **Release state:** irsync 0.2.0 (ask the backup, AD-36 to AD-38) was published on 2026-11-27 — tag `v0.2.0` (annotated) on `674e24d`, CI green on all five jobs first. On `macos-latest` the end-to-end tests through the stand-in `ssh` and the whole-second test ran and passed against openrsync, which no local run could show (512 passed, 8 skipped there: the non-UTF-8-name, inode-reuse and deep-tree tests, as before). The release workflow's build and publish jobs were green, and `pip install irsync==0.2.0` was verified in a clean venv on scratch trees: a baseline written by the published 0.1.3 is read as it is and a rename made after upgrading is replayed from it (the backup's copy keeps its inode); a file moved out of `unfinished_downloads` that the backup never got is listed as created under `--no-exclude`, below the corrected note; one the backup holds is renamed with nothing sent; a file hard-linked out is listed as created and the backup's copy stays. GitHub Release created the same day with hand-written notes. irsync 0.1.3 (`--no-exclude` always reaching rsync, AD-35) was published on 2026-11-23 — tag `v0.1.3` (annotated) on `2a8dc26`, CI green on all five jobs first (the first push, `b88fffd`, failed only on `macos-latest`: a test hard-coded rsync 3's itemize flags, fixed in `2a8dc26`; see Gotchas), the release workflow's build and publish jobs green, and `pip install irsync==0.1.3` verified in a clean venv on the owner's upgrade path: a baseline written by the published 0.1.2, on which 0.1.2's `--no-exclude` still short-circuits, then 0.1.3's `--no-exclude` lists the excluded files under `--dry-run`, copies them (deleting a stale one) for real, and a normal run afterwards short-circuits. GitHub Release created the same day with hand-written notes. irsync 0.1.2 (the first-backup summary and non-UTF-8 name fixes) was published on 2026-11-23 — tag `v0.1.2` (annotated, like `v0.1.1`) on `a266a7d`, CI green on all five jobs first, the release workflow's build and publish jobs green, and `pip install irsync==0.1.2` verified in a clean venv: it prints the new summary and refusal, and reads a snapshot written by the published 0.1.1 and replays a rename from it (snapshot code unchanged since 0.1.1). GitHub Release created the same day with hand-written notes. irsync 0.1.1 (the one-bad-drive and path-escape fixes) was published on 2026-10-22 — tag `v0.1.1` on `74aa092`, CI green on `main` first, the release workflow's build and publish jobs green, and `pip install irsync==0.1.1` verified in a clean venv; a snapshot written by the published 0.1.0 reads cleanly with it. GitHub Release created on 2026-10-23 with hand-written notes describing the path escape (`--generate-notes` had no pull requests to draw on, since these commits went straight to `main`). irsync 0.1.0 was published on 2026-09-06 — tag `v0.1.0` on `724ff49`, PyPI via Trusted Publishing (live, so later releases need no PyPI-side setup), GitHub Release created, and `pip install irsync==0.1.0` verified in a clean venv (it pulls `drivecfg` 0.1.0 from PyPI). conda-forge was deliberately declined: `drivecfg` has no conda-forge package, so submitting irsync would mean writing and co-maintaining a `drivecfg` recipe too; revisit once `drivecfg` is on conda-forge. When this pass started, `main` was at `eed5237` with CI green and no open PRs.
 - **Earlier passes:** what each hygiene pass changed, kept, and reported is recorded per date in [`docs/hygiene-notes.md`](docs/hygiene-notes.md) (2026-07-30, 07-31, 08-01, 09-04, and now 10-18). The broad correctness bug-well looked dry after pass 10, yet audits keep paying: pass 10 found 5 real fixes after pass 9 declared empty; the 2026-10-18 whole-repo audit found 4 bugs, and fixing them surfaced 4 more findings (three reproduced hazards and one observation; see Open questions). All three reproduced hazards among them were fixed on 2026-10-19, and fixing the last one surfaced a fifth finding, a path escape, fixed the same day; see the same hygiene-notes entry.

@@ -26,12 +26,12 @@ One line per architectural decision. The full rationale for every AD lives in [`
 - **AD-6** — Refuse when deleted/before-rows > 0.5 unless `--allow-massive-delete` (AD-26; `--force` does not override it).
 - **AD-7** — `--yes` prints the preview to stdout (cron audit trail), never pages.
 - **AD-8** — Lockfile via `fcntl.flock` on an fd, not file existence; conflict keys on inode.
-- **AD-9** — `apply_moves` renames in-process with an EXDEV pre-flight; idempotent when dest exists; skips a move through a symlinked directory in the backup, and relies on AD-4's row path check, so no rename leaves the destination.
+- **AD-9** — `apply_moves` renames in-process with an EXDEV pre-flight; idempotent when dest exists; skips a move through a symlinked directory in the backup, and relies on AD-4's row path check, so no rename leaves the destination. Amended by AD-40: the renames are `dest_helper`'s, made relative to directories opened without following links, so the symlink rule no longer depends on a check made before the rename.
 - **AD-10** — Cycle-break temp names use `secrets.token_hex(4)` random suffixes.
 - **AD-11** — `Changes` has 5 lists; any content/layout change must make ≥1 non-empty (the any_changes() invariant).
 - **AD-12** — `compute_moves` returns `consumed_keys` so rename+edit stays visible.
 - **AD-13** — btime (statx) not ctime is the inode-reuse tiebreaker; falls back to size+mtime when btime unavailable.
-- **AD-14** — EXDEV pre-flight raises `CrossDeviceMoveError` before any rename; backup returns 2 without persisting.
+- **AD-14** — EXDEV pre-flight raises `CrossDeviceMoveError` before any rename; backup returns 2 without persisting. Amended by AD-40: the check is made by `lstat` without following a symlink, so a renamed symlink and a path behind a symlinked directory no longer refuse the run.
 - **AD-15** — Persist order: dest snapshot first, then src, so a dest-write failure leaves src at the old baseline.
 - **AD-16** — rsync runs in its own session; cancellation kills the whole process group (incl. ssh) + SIGTERM→KeyboardInterrupt handler.
 - **AD-17** — Pager `less` subprocess is session-detached too.
@@ -54,8 +54,11 @@ One line per architectural decision. The full rationale for every AD lives in [`
 - **AD-34** — Every name or path placed in preview text goes through `display.display_name` (undecodable bytes as `\xNN`, controls and invisible characters escaped, backslash doubled), so a file name can neither crash the print or the pager nor fake a line.
 - **AD-35** — `--no-exclude` always reaches rsync: with a baseline it skips the no-change short-circuit, since runs with the excludes never copied the excluded names, and its preview opens with a note that rsync also syncs them (copying and deleting there) beyond the listed diff. For a local destination the lists now cover those names, checked against the backup, and the note names what they cannot show (AD-36).
 - **AD-36** — Under a default-excluded name a baseline row is a hint: before the diff the local backup is asked what it holds (an `lstat`, rsync's own size-and-whole-second-mtime test), about every such row under `--no-exclude` and only about a file moved out of one in a run with the excludes; a lookup that fails refuses the run. A file hard-linked out of one, with a link left behind, is not moved out: where the design's section 2 would admit it and its section 5 forbids it, section 5 holds (final review, 2026-11-26).
-- **AD-37** — A remote destination claims no moves: its diff runs without move detection, so a moved entry is listed as deleted and created and counts toward the >50% guard, with a note, a warning, and a sentence in the refusal; replay over ssh is the next design.
-- **AD-38** — One `Destination` interface (`look(paths)`, `replay(moves)`) with a local implementation; `look` takes every path at once, never follows a symlinked directory below the root, and touches nothing when asked nothing.
+- **AD-37** — A remote destination claims no moves: its diff runs without move detection, so a moved entry is listed as deleted and created and counts toward the >50% guard, with a note, a warning, and a sentence in the refusal. Since AD-39 this describes only a run with `--no-remote-helper`.
+- **AD-38** — One `Destination` interface (`ready()`, `look(paths)`, `replay(moves)`) with a local and a remote implementation; `look` takes every path at once, never follows a symlinked directory below the root, and touches nothing when asked nothing.
+- **AD-39** — A remote backup is reached by a helper sent over ssh each run: one constant remote command (`python3 -I -c ...`), the helper's source and one request on standard input, a reply of fixed words and numbers checked line by line. Nothing is installed on the remote, no file name reaches a shell, and one function builds ssh's arguments for rsync and for the helper; a user or host beginning with `-` is refused.
+- **AD-40** — `dest_helper.py` is the one implementation of what irsync does on a backup, for local and remote alike: standard library only, Python 3.9, paths as bytes; it can look, make a directory and rename, never delete or overwrite, and never follows a symlinked directory because each one is opened relative to the last with `O_NOFOLLOW`.
+- **AD-41** — A remote that cannot run the helper refuses the run before the preview (exit 2), naming `--no-remote-helper`, which gives AD-37's behaviour; an unreachable remote and a reply that is not the helper's are refused without that offer; a replay that does not finish stops the run before rsync.

 ## Gotchas

@@ -79,6 +82,9 @@ One line per architectural decision. The full rationale for every AD lives in [`
 - **An inode number proves a rename, never a copy.** A test may assert that a backup file kept its inode: only a rename does that, since a file rsync re-sends is written while the old one still holds the number. It must not assert that a re-sent file got a different inode: the filesystem can hand a just-deleted file's number to the next file rsync writes (seen 2026-11-25).
 - **A child started with `start_new_session=True` has no terminal,** so it cannot open `/dev/tty` (checked with a pty, 2026-11-28). `run_real_sync` starts rsync that way (AD-16), so rsync's ssh cannot ask for a passphrase or password on the terminal during a real run: a remote endpoint needs an agent, an unprotected key, or an askpass program. Not checked against a real ssh server.
 - **`pixi exec --spec "python=3.9.*" python` supplies an older interpreter** without touching `pixi.toml` (3.9.23 on 2026-11-28); it prints its own path as `sys.executable`. Use it for anything that must run on an older Python than the workspace's.
+- **`dest_helper.py` must run on Python 3.9, and the linters pull the other way.** ruff's pyupgrade rules are off for that file; its bugbear rule B905 still asks for `zip(strict=...)`, which is a `TypeError` on 3.9, so do not use `zip` there. Newer syntax fails `test_it_parses_as_python_3_9`; a newer library call fails only when the suite runs with `IRSYNC_TEST_HELPER_PYTHON` set to a 3.9, as CI's `helper-floor` job does. Run that locally before trusting a change to the helper.
+- **`remote.call` ends ssh by its process group, which is safe only because ssh is started in a session of its own.** Remove `start_new_session=True` and the group is irsync's own: a test run that did this killed pytest and the shell around it. `test_ssh_runs_in_a_session_of_its_own` is first in its class so that it fails before any test that ends a process.
+- **A test cannot mount a second filesystem.** The helper's `_device` exists so that tests can make one inode look as if it were elsewhere; the tests that need a real one use `/dev/shm` and skip where it is absent or on the same filesystem (macOS).
 - **`monkeypatch.setattr("irsync.<module>.os.lstat", ...)` patches the one global `os` module,** so `Path.resolve()` and everything else that calls `os.lstat` goes through the patch too; a recording wrapper has to ignore the paths it is not about.

 ## Deferred items
@@ -90,6 +96,7 @@ One line per architectural decision. The full rationale for every AD lives in [`

 ## Open questions

+- **The replay over ssh has not met a real ssh server (as built, 2026-11-28 design):** every test reaches the "remote" through a stand-in `ssh` on this machine. Not run: a real sshd and network, how ssh reports a connection lost mid-request, a remote login shell that prints text or changes directory at start-up, a key restricted to rsync (`rrsync`), and macOS, where the directory-relative calls, the fallback for no overwrite and the errno a symlinked directory gives (`ELOOP` is expected) first run in CI. The first run to the owner's remote is the first real test; do it with `--dry-run` first, then with one small rename.
 - **The first-backup check for a remote destination (set aside by the owner, 2026-11-28):** a remote destination with no baseline is reported as "not checked" and gets no refusal (AD-25), so a first run to a wrong host or path deletes whatever is there that the source lacks, after the confirmation or at once under `--yes`. The helper of the 2026-11-28 replay-over-ssh design could list the remote's top-level names with one read-only operation, and the refusal would then apply as it does to a local destination. It is that helper's next use.
 - **Left out of the replay-over-ssh design (owner's scope, 2026-11-28), each needing its own design if wanted:** a snapshot copy on the remote (the helper would have to write a file, which it cannot do by design); an installed helper for an ssh key locked to one command; a way to name the remote interpreter when it is not `python3`.
 - **Two lines said to a remote destination under `--no-exclude` (owner's decision; found in the 2026-11-26 final review of `ask-the-backup`; under the 2026-11-28 design they would remain only with `--no-remote-helper`, since a remote destination with the helper is checked like a local one):** there the lists leave the excluded names out (AD-37), yet the kept note's "The lists below show only what changed on the source since the last backup" and the log line "No source changes since last backup, but --no-exclude: ..." are said even when the source changed under an excluded name (reproduced: a grown file and a new file there, a `Diff:` line of zeros, and rsync sends both). Both strings are the 2026-11-25 design's, so they were left as approved. A cheap fix for the log line: for a remote destination say "No changes outside the excluded names since last backup, but --no-exclude: ...".
```

Change `docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md`:

```diff
diff --git a/docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md b/docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md
index 0f4f957..ecbccbe 100644
--- a/docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md
+++ b/docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md
@@ -1,10 +1,11 @@
 # Design: replay moves on a remote backup over ssh

 Date: 2026-11-28
-Status: approved by the owner on 2026-11-28 ("approved"). Plan:
-`docs/superpowers/plans/2026-11-28-replay-over-ssh.md`. Amended the same day
-with what writing the plan turned up; each change is listed under "Amended
-while planning" at the end.
+Status: implemented on the branch `replay-over-ssh` (plan:
+`docs/superpowers/plans/2026-11-28-replay-over-ssh.md`); not merged or
+released yet. Approved by the owner on 2026-11-28 ("approved"), and amended
+the same day with what writing the plan turned up; each change is listed
+under "Amended while planning" at the end.

 ## Problem

```

`PROGRESS.md` is public: nothing in these edits names a real host, a credential or a machine-specific path, and nothing you add may either.

- [ ] **Step 4: Check, then commit**

Run: `rg -c '^### (39|40|41)\.' docs/design/irsync-architecture.md`
Expected: `3`.

Run: `pixi run test -q --collect-only | tail -1`
Expected: `761 tests collected`, the number the two documents now state.

Run: `pixi run pre-commit run --all-files` and `pixi run test-cov`
Expected: every hook `Passed`; `757 passed, 4 skipped`.

```bash
git add docs/design/irsync-architecture.md README.md PROGRESS.md \
  docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md
git status --short
git commit -m "docs: record the replay over ssh (AD-39 to AD-41)

Co-Authored-By: Claude <noreply@anthropic.com>"
```

---

### Task 10: Security gate

**Goal:** Show, with captured output, that each of the twelve named guards makes a named test fail when it is removed, that the suite passes (`757 passed, 4 skipped`) with a real Python 3.9 as the remote's interpreter, that every row of the design's section 7 has a passing test, and that a security review of `git diff main...HEAD -- src/` reports no open Critical or Important finding.

> **USER-ORDERED GATE — NON-SKIPPABLE.** This task was requested by the user in the current conversation. It MUST NOT be closed by walking around it, by declaring it "verified inline", or by substituting a cheaper check. Close only after every item in `acceptanceCriteria` has been re-validated independently, with output captured.

**Files:**
- Modify: `docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md`

**Acceptance Criteria:**
- [ ] the guard script prints `12 of 12 guards caught; src is clean` and exits 0
- [ ] `IRSYNC_TEST_HELPER_PYTHON=<a 3.9> pixi run test -q` ends with `757 passed, 4 skipped`, and the interpreter's own `--version` output shows 3.9
- [ ] each test named in the section 7 table below is listed as PASSED by `pixi run test -q -rA` output filtered to those names: 14 of 14
- [ ] a fresh reviewer, given the checklist below and `git diff main...HEAD -- src/`, reports no Critical and no Important finding, or each one it reports is fixed with a failing-then-passing test and re-reviewed
- [ ] the design file has a dated section, Verified after implementation, with these four results, committed

**Verify:** the guard script → `12 of 12 guards caught; src is clean`; `IRSYNC_TEST_HELPER_PYTHON=<a 3.9> pixi run test -q` → `757 passed, 4 skipped`

The user asked for this design with the words "Make sure it's secure." The tasks before this one built the guards and their tests. This task proves, once more and all together, that the guards are load-bearing, on the tree as it now is.

**Steps:**

- [ ] **Step 1: Remove each guard in turn and watch a test fail**

The tree must be clean (`git status --short` prints nothing). Run this as one command from `/workspace`; it writes nothing but the source file it is mutating, and puts that back even if it is interrupted:

```bash
pixi run python - <<'GUARDS'
"""Remove each security guard in turn, run the tests that must notice, put it back.

Run from the repository root, on a clean tree:  pixi run python - < this file
Each guard is one exact piece of source text and what to put in its place.
The tests run in a session of their own with a time limit, and the file is
put back even if this script is terminated, so nothing is left changed.
"""

import os
import signal
import subprocess
import sys

GUARDS = [
    (
        "a symlinked folder is never followed (the walk)",
        "src/irsync/dest_helper.py",
        "            try:\n                below = os.open(name, _DIR_FLAGS | os.O_NOFOLLOW, dir_fd=fd)\n            except FileNotFoundError:\n",
        "            try:\n                below = os.open(name, _DIR_FLAGS, dir_fd=fd)\n            except FileNotFoundError:\n",
        ["tests/test_dest_helper.py", "tests/test_replay.py"],
    ),
    (
        "a path with '..' rejects a whole replay request",
        "src/irsync/dest_helper.py",
        "    for old, new in steps:\n        _check_path(old)\n        _check_path(new)\n",
        "",
        ["tests/test_dest_helper.py", "tests/test_helper_wire.py"],
    ),
    (
        "the kernel's refusal to overwrite is honoured",
        "src/irsync/dest_helper.py",
        '        if error == errno.EEXIST:\n            return "exists"\n',
        "",
        ["tests/test_dest_helper.py"],
    ),
    (
        "the fallback looks before it renames",
        "src/irsync/dest_helper.py",
        '    if _exists(new_fd, new_name):\n        return "exists"\n    try:\n',
        "    try:\n",
        ["tests/test_dest_helper.py"],
    ),
    (
        "a request is acted on only when it is whole",
        "src/irsync/dest_helper.py",
        '    if not rest.endswith(b"\\0end\\n"):\n        raise BadRequest("not whole")\n',
        "",
        ["tests/test_helper_wire.py"],
    ),
    (
        "the remote Python runs in isolated mode",
        "src/irsync/remote.py",
        "REMOTE_COMMAND = f\"python3 -I -c '{LOADER}'\"",
        "REMOTE_COMMAND = f\"python3 -c '{LOADER}'\"",
        ["tests/test_helper_wire.py"],
    ),
    (
        "'--' ends ssh's options before the host",
        "src/irsync/remote.py",
        '        "--",\n        userhost,\n',
        "        userhost,\n",
        ["tests/test_remote.py"],
    ),
    (
        "a host that begins with '-' is refused",
        "src/irsync/options.py",
        "        if is_remote:\n            check_remote(endpoint)\n",
        "        pass\n",
        ["tests/test_options.py", "tests/test_remote_destination.py"],
    ),
    (
        "no more than 65 bytes of a reply line are read",
        "src/irsync/remote.py",
        "    raw = stream.readline(_MAX_LINE + 1)\n",
        "    raw = stream.readline()\n",
        ["tests/test_remote.py"],
    ),
    (
        "a reply line must match the grammar in full",
        "src/irsync/remote.py",
        "        if len(items) >= max_items or item.fullmatch(line) is None:\n",
        "        if len(items) >= max_items or item.match(line) is None:\n",
        ["tests/test_remote.py"],
    ),
    (
        "what a remote wrote is escaped before it is shown",
        "src/irsync/remote.py",
        "    return display_name(os.fsdecode(raw[:_SHOWN]))\n",
        "    return os.fsdecode(raw[:_SHOWN])\n",
        ["tests/test_remote.py"],
    ),
    (
        "a move is listed only after the remote proved it can replay",
        "src/irsync/backup.py",
        "        if destination is not None and (changes.dir_moves or changes.file_moves):\n            try:\n                destination.ready()\n",
        "        if False:\n            try:\n                destination.ready()\n",
        ["tests/test_remote_destination.py"],
    ),
]


def check(what: str, path: str, old: str, new: str, tests: list[str]) -> bool:
    """Remove one guard, run its tests, restore the file; return whether a test failed."""
    with open(path) as f:
        source = f.read()
    if source.count(old) != 1:
        print(f"NOT FOUND ({source.count(old)} matches) | {what}", flush=True)
        return False

    def restore(*_: object) -> None:
        with open(path, "w") as f:
            f.write(source)

    signal.signal(signal.SIGTERM, lambda *_: (restore(), os._exit(1)))
    try:
        with open(path, "w") as f:
            f.write(source.replace(old, new))
        proc = subprocess.Popen(
            [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", *tests],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        try:
            out, _ = proc.communicate(timeout=300)
            caught = proc.returncode != 0
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            out, _ = proc.communicate()
            caught = True
    finally:
        restore()
    failed = [line for line in out.splitlines() if line.startswith("FAILED")]
    print(f"{'CAUGHT' if caught else 'SURVIVED'} | {what}", flush=True)
    print(f"    {failed[0][:150] if failed else out.strip().splitlines()[-1][:150]}", flush=True)
    return caught


results = [check(*guard) for guard in GUARDS]
dirty = subprocess.run(
    ["git", "status", "--porcelain", "--", "src"], capture_output=True, text=True
).stdout
print(f"{sum(results)} of {len(GUARDS)} guards caught; src is {'clean' if not dirty else 'CHANGED: ' + dirty}")
sys.exit(0 if all(results) and not dirty else 1)
GUARDS
```

Expected, as its last line: `12 of 12 guards caught; src is clean`, exit status 0. Each guard prints `CAUGHT` and the test that failed. Capture the whole output for your report.

If a guard prints `SURVIVED`, a test is missing: write one that fails with the guard removed and passes with it in place, commit it (`test: ...`), and run the script again. If one prints `NOT FOUND`, the source text has drifted from this plan: find the guard in the file, correct the entry in your copy of the script, and say so in your report. Do not delete an entry.

- [ ] **Step 2: Run the suite with a real Python 3.9 as the remote's interpreter**

```bash
pixi exec --spec "python=3.9.*" python -c "import sys; print(sys.executable)"
```

With the path it prints as `<py39>`:

Run: `<py39> --version`
Expected: `Python 3.9.` followed by a patch number.

Run: `IRSYNC_TEST_HELPER_PYTHON=<py39> pixi run test -q`
Expected: `757 passed, 4 skipped`. Capture both outputs.

- [ ] **Step 3: Tie every row of the design's section 7 to a passing test**

| Who (design, section 7) | Tests that hold the line |
|---|---|
| A file name on the source | `tests/test_helper_wire.py::TestRequests::test_names_travel_as_bytes`, `tests/test_helper_wire.py::TestTheRemoteCommand::test_it_is_this_constant` |
| A tampered snapshot, or a bug in irsync | `tests/test_helper_wire.py::TestARequestThatIsNotWhole::test_a_bad_path_refuses_the_whole_request`, `tests/test_helper_wire.py::TestTheHelperStandsAlone::test_it_can_only_look_make_a_directory_and_rename`, `tests/test_dest_helper.py::TestSteps::test_nothing_is_overwritten` |
| Another account on the remote | `tests/test_replay.py::TestFaultsFixedByTheHelper::test_a_link_swapped_in_during_the_replay_is_never_followed`, `tests/test_dest_helper.py::TestSteps::test_a_link_put_in_place_after_the_walk_is_not_followed`, `tests/test_dest_helper.py::TestSteps::test_the_kernel_refuses_a_name_taken_after_any_look` |
| Someone who can put files in the login directory | `tests/test_helper_wire.py::TestTheRemoteCommand::test_a_module_planted_where_the_command_starts_is_not_imported` |
| A broken or hostile remote | `tests/test_remote.py::TestReadReply::test_a_line_outside_the_grammar_is_refused`, `tests/test_remote.py::TestCall::test_a_remote_that_never_stops_talking_is_cut_off`, `tests/test_remote_destination.py::TestARemoteThatIsNotReady::test_a_remote_shell_that_prints_at_login_is_refused_and_escaped` |
| Whoever writes the destination argument | `tests/test_remote_destination.py::TestAHostThatLooksLikeAnOption::test_it_is_refused_before_any_process_starts`, `tests/test_remote.py::TestHelperCommand::test_it_is_ssh_with_the_users_options_then_the_fixed_command` |

The last row of the design's table, the network, is ssh's own work: irsync adds no test for it, and `test_it_is_ssh_with_the_users_options_then_the_fixed_command` pins that no option weakens it.

Run:

```bash
pixi run test -q -rA tests/test_helper_wire.py tests/test_dest_helper.py \
  tests/test_replay.py tests/test_remote.py tests/test_remote_destination.py \
  | rg "^PASSED .*(test_names_travel_as_bytes|test_it_is_this_constant|test_a_bad_path_refuses_the_whole_request|test_it_can_only_look_make_a_directory_and_rename|test_nothing_is_overwritten|test_a_link_swapped_in_during_the_replay_is_never_followed|test_a_link_put_in_place_after_the_walk_is_not_followed|test_the_kernel_refuses_a_name_taken_after_any_look|test_a_module_planted_where_the_command_starts_is_not_imported|test_a_line_outside_the_grammar_is_refused|test_a_remote_that_never_stops_talking_is_cut_off|test_a_remote_shell_that_prints_at_login_is_refused_and_escaped|test_it_is_refused_before_any_process_starts|test_it_is_ssh_with_the_users_options_then_the_fixed_command)" \
  | sed -E 's/\[.*//' | sort -u | wc -l
```

Expected: `14`. (Parametrized tests print one line per case; the `sed` and `sort -u` count each test once.) A lower number means a named test did not pass or no longer exists: find out which and why.

- [ ] **Step 4: Have the diff reviewed for security, by someone who did not write it**

Dispatch a fresh reviewer (a subagent with no part in Tasks 1 to 9, on the most capable model available) with this brief, verbatim:

```text
You are reviewing a security-sensitive change to irsync, a backup tool. Read `docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md` (sections 2 to 4 and 7), then the diff `git diff main...HEAD -- src/`. Report findings as Critical, Important or Minor, each with file and line and a concrete way it goes wrong. Look for exactly these:

1. Any place where a file name, a path, the remote root, the host or anything else that is data reaches a shell: a string built for `sh -c`, `shell=True`, or text added to `REMOTE_COMMAND`.
2. Any place where something a remote sent is printed, logged, used as a path, or used to choose what runs, without having matched the reply grammar or been through `display_name`.
3. Any call in `src/irsync/dest_helper.py` that deletes, opens a file, writes a file, or follows a symlink below the root; any path handed to the kernel with more than one component below the root.
4. Any way a request that is not whole, or has a path with `..`, an empty component or a leading `/`, leads to a rename.
5. Any option passed to ssh that weakens it (host-key checking, forwarding), and any difference between how rsync and the helper reach the host.
6. Any way a remote can make irsync wait for ever, hold unbounded memory, or leave an ssh process behind.
7. Anything in the helper that would not run on Python 3.9.

Do not report style. If you find nothing in a category, say so for that category.
```

Act on what comes back. A Critical or Important finding is fixed here, test first (a test that fails because of it, then the fix), committed as `fix: ...`, and the finding re-reviewed. A finding you believe is wrong is answered with a test or a run that shows it, not with an argument. Minor findings go into your report. Keep the reviewer's report.

- [ ] **Step 5: Record the results in the design, and commit**

Append to `docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md`, with today's date and the real numbers and names from Steps 1 to 4:

```markdown

## Verified after implementation (YYYY-MM-DD)

- Each of twelve guards, removed in turn, made a test fail (`12 of 12 guards
  caught`): the walk's `O_NOFOLLOW`, the path check on a replay, both ways
  of not overwriting, the whole-request rule, isolated mode, `--` before the
  host, the refusal of a host beginning with `-`, the reply's line limit and
  its grammar, the escaping of what a remote wrote, and the readiness check
  before a move is listed.
- The suite passed with Python 3.9.N as the remote's `python3`: 757 passed,
  4 skipped.
- Every row of section 7 has at least one passing test; the plan's Task 10
  lists them.
- A security review of the source diff by a reviewer who did not write it
  found no Critical or Important problem. [Or: found N, each fixed in commit
  ..., with its test.]
```

Run: `pixi run pre-commit run --all-files` and `pixi run test-cov`
Expected: every hook `Passed`; `757 passed, 4 skipped` (higher by the tests any fix added).

```bash
git add docs/superpowers/specs/2026-11-28-replay-over-ssh-design.md
git status --short
git commit -m "docs: record the security gate's results

Co-Authored-By: Claude <noreply@anthropic.com>"
```
