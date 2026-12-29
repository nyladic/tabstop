"""The start card warns about uncommitted files, unpushed commits and a detached HEAD (card S2)."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import re
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smalllib import GIT_START, ROOT, RUN_START, Small, alive, git
from tabstop.core import gitrun, projects, readctx, safeopen
from tabstop.store import scope

ALL = "! Git shows 1 uncommitted file, 1 commit on no remote branch and a detached HEAD."
NOTHING = "! Git state unknown, so check for uncommitted and unpushed work."
NO_UNCOMMITTED = (
    "! Git shows 1 commit on no remote branch and a detached HEAD. Uncommitted files unknown."
)
NO_DETACHED = (
    "! Git shows 1 uncommitted file and 1 commit on no remote branch. Detached HEAD unknown."
)
NO_UNPUSHED = "! Git shows 1 uncommitted file and a detached HEAD. Unpushed commits unknown."
FAILURES = {
    "toplevel": NOTHING,
    "config": NO_UNCOMMITTED,
    "status": NO_UNCOMMITTED,
    "symbolic-ref": NO_DETACHED,
    "rev-list": NO_UNPUSHED,
}
# `tabstop status alpha` on the fixture below, as base v0.7.0 prints it
STATUS_AT_BASE = """\
alpha
stopped   today
branch    main
changes   2 files not committed

Nothing noted yet. The last commit is <id>, first.

Every decision, rule, commit and test run with --all.
"""


def matches(args, name) -> bool:
    """Whether a command line is git's `name` call."""
    if not isinstance(args, list) or "-C" not in args:
        return False
    at = args.index("-C") + 2
    while at < len(args) and args[at] == "-c":
        at += 2
    if name == "toplevel":
        return "--show-toplevel" in args
    return at < len(args) and args[at] == name and "--show-toplevel" not in args


class Warned(Small):
    def git_lines(self, folder, session="s-card"):
        return self.lines(self.hook(folder, session=session), GIT_START)

    def timed_hook(self, folder):
        """Run the hook noting each git process's timeout and how long it was waited for."""
        given, spent = [], []
        real = subprocess.Popen.communicate

        def noted(process, input=None, timeout=None):
            args = process.args
            if not (isinstance(args, list) and "-C" in args):
                return real(process, input, timeout)
            given.append(timeout)
            began = time.monotonic()
            try:
                return real(process, input, timeout)
            finally:
                spent.append(time.monotonic() - began)

        with mock.patch.object(subprocess.Popen, "communicate", noted):
            card = self.hook(folder)
        return card, given, spent

    def deadline_constant(self):
        found = [
            module.CARD_GIT_SECONDS
            for name, module in list(sys.modules.items())
            if name.startswith("tabstop.") and hasattr(module, "CARD_GIT_SECONDS")
        ]
        self.assertTrue(found, "CARD_GIT_SECONDS is not defined")
        return found[0]


class Short:
    """An open file that gives at most 3 bytes for each read."""

    def __init__(self, file):
        self.file = file

    def read(self, size=-1):
        return self.file.read(3 if size is None or size < 0 else min(size, 3))

    read1 = read

    def readinto(self, buffer):
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)

    def fileno(self):
        return self.file.fileno()

    def close(self):
        self.file.close()

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.file.close()


class Lines(Warned):
    def test_modified_and_staged_files_count_as_uncommitted(self):
        folder = self.repo()
        (folder / "staged.txt").write_text("x\n")
        git(folder, "add", "staged.txt")
        (folder / "tracked.txt").write_text("changed\n")
        (folder / "untracked.txt").write_text("x\n")
        self.assertEqual(self.git_lines(folder), ["! Git shows 3 uncommitted files."])

    def test_untracked_files_count_when_config_hides_them(self):
        folder = self.repo()
        git(folder, "config", "status.showUntrackedFiles", "no")
        (folder / "untracked.txt").write_text("x\n")
        self.assertEqual(self.git_lines(folder), ["! Git shows 1 uncommitted file."])

    def test_files_in_a_new_folder_each_count(self):
        folder = self.repo()
        (folder / "new").mkdir()
        for name in ("one.txt", "two.txt", "three.txt"):
            (folder / "new" / name).write_text("x\n")
        self.assertEqual(self.git_lines(folder), ["! Git shows 3 uncommitted files."])

    def test_every_unpushed_commit_is_counted(self):
        folder = self.repo()
        self.commit(folder, "a.txt")
        self.commit(folder, "b.txt")
        self.assertEqual(self.git_lines(folder), ["! Git shows 2 commits on no remote branch."])

    def test_uncommitted_and_detached_are_said_once(self):
        folder = self.repo()
        git(folder, "checkout", "-q", "--detach")
        (folder / "one.txt").write_text("x\n")
        (folder / "two.txt").write_text("x\n")
        self.note(folder)
        card = self.hook(folder)
        self.assertIn("detached HEAD", card)
        self.assertIn("2 uncommitted files", card)
        self.assertEqual(self.card_part(card).count("uncommitted"), 1)

    def test_no_git_outside_a_repo_or_in_an_excluded_checkout(self):
        allowed = self.messy("allowed")
        self.assertEqual(self.git_lines(allowed), [ALL])
        plain = self.work / "plain"
        plain.mkdir()
        ignored = self.messy("ignored")
        tree = self.work / "tree"
        git(allowed, "worktree", "add", "-q", "--detach", str(tree))
        scope.ignore(self.db, str(ignored))
        scope.ignore(self.db, str(tree))
        for name, folder in (("plain", plain), ("ignored", ignored), ("worktree", tree)):
            with self.subTest(where=name):
                self.fake_git()
                self.assertEqual(self.git_lines(folder, session=name), [])
                self.assertEqual(self.calls(), [])

    def test_attached_clean_pushed_repo_has_no_warning(self):
        folder = self.repo()
        self.assertEqual(self.git_lines(folder, "clean"), [])
        self.commit(folder)
        self.assertIn("1 commit on no remote", self.hook(folder, session="ahead"))

    def test_unpushed_count_edges(self):
        branch = self.repo("branch")
        git(branch, "checkout", "-q", "-b", "topic")
        self.commit(branch)
        other = self.repo("other")
        git(other, "checkout", "-q", "-b", "side")
        self.commit(other)
        git(other, "push", "-q", "origin", "side")
        alone = self.repo("alone", pushed=False)
        (alone / "dirty.txt").write_text("x\n")
        unborn = self.work / "unborn"
        unborn.mkdir()
        git(unborn, "init", "-q")
        (unborn / "dirty.txt").write_text("x\n")
        one_dirty = "! Git shows 1 uncommitted file."
        cases = (
            ("branch with no upstream", branch, ["! Git shows 1 commit on no remote branch."]),
            ("on another remote branch", other, []),
            ("no remote refs", alone, [one_dirty]),
            ("unborn HEAD", unborn, [one_dirty]),
        )
        for name, folder, expected in cases:
            with self.subTest(name):
                self.assertEqual(self.git_lines(folder, session=name), expected)

    def test_worktree_session_shows_the_worktree_state(self):
        main = self.repo()
        tree = self.work / "tree"
        git(main, "worktree", "add", "-q", "-b", "topic", str(tree))
        (tree / "dirty.txt").write_text("x\n")
        self.assertEqual(self.git_lines(tree, "tree"), ["! Git shows 1 uncommitted file."])
        self.assertEqual(self.git_lines(main, "main"), [])

    def test_nested_repo_of_another_project_is_not_read(self):
        parent = self.repo("parent")
        (parent / ".gitignore").write_text("nested/\n")
        git(parent, "add", ".gitignore")
        git(parent, "commit", "-q", "-m", "ignore")
        git(parent, "push", "-q", "origin", "main")
        (parent / "dirty.txt").write_text("x\n")
        nested = parent / "nested"
        nested.mkdir()
        git(nested, "init", "-q")
        for number in range(3):
            (nested / f"n{number}.txt").write_text("x\n")
        self.fake_git()
        card = self.hook(parent, session="parent")
        asked = [c["argv"][c["argv"].index("-C") + 1] for c in self.calls() if "-C" in c["argv"]]
        self.assertEqual([one for one in asked if one.startswith(str(nested))], [])
        self.assertEqual(self.lines(card, GIT_START), ["! Git shows 1 uncommitted file."])
        self.assertNotIn("3 uncommitted", card)


class Failures(Warned):
    def test_each_git_failure_names_its_unknown_part(self):
        folder = self.messy()
        self.note(folder)
        real = subprocess.Popen.communicate
        for name, expected in FAILURES.items():
            for how in ("exit128", "garbage", "timeout"):
                with self.subTest(call=name, how=how):
                    self.fake_git(fail={} if how == "timeout" else {name: how})
                    hit = []

                    def timed_out(process, input=None, timeout=None, name=name, hit=hit):
                        if matches(process.args, name) and not getattr(process, "_hit", False):
                            process._hit = True
                            hit.append(1)
                            raise subprocess.TimeoutExpired(process.args, timeout or 0)
                        return real(process, input, timeout)

                    patched = timed_out if how == "timeout" else real
                    with mock.patch.object(subprocess.Popen, "communicate", patched):
                        card = self.hook(folder, session=f"{name}-{how}")
                    self.assertEqual(self.lines(card, GIT_START), [expected])
                    if how == "timeout":
                        self.assertTrue(hit, f"git {name} was never asked")

    def test_git_runs_with_safe_settings_and_refusals(self):
        folder = self.messy()
        self.fake_git()
        planted = {"GIT_INDEX_FILE": str(self.dir / "planted"), "GIT_TABSTOP_PLANTED": "1"}
        with mock.patch.dict(os.environ, planted):
            self.assertEqual(self.git_lines(folder, "safe"), [ALL])
        self.assertTrue(self.calls())
        for call in self.calls():
            for name in planted:
                self.assertNotIn(name, call["env"])
            self.assertEqual(call["env"].get("GIT_OPTIONAL_LOCKS"), "0")
            for setting in gitrun.SETTINGS:
                self.assertIn(setting, call["argv"])

        with self.subTest("home repository"):
            home = self.messy("home")
            inside = home / "inside"
            inside.mkdir()
            self.fake_git()
            with mock.patch.dict(os.environ, {"HOME": str(home)}):
                self.assertEqual(self.git_lines(inside, "home"), [])
            self.assertEqual([c for c in self.calls() if c["name"] == "status"], [])

        with self.subTest("filter"):
            filtered = self.messy("filtered")
            marker = self.dir / "filter-ran"
            git(filtered, "config", "filter.x.clean", f"touch {marker}; cat")
            (filtered / ".git" / "info" / "attributes").write_text("* filter=x\n")
            (filtered / "tracked.txt").write_text("changed\n")
            self.assertEqual(self.git_lines(filtered, "filtered"), [NO_UNCOMMITTED])
            self.assertFalse(marker.exists(), "the filter program ran")


class Deadline(Warned):
    def test_every_git_call_on_the_card_path_has_the_shared_deadline(self):
        folder = self.messy()
        self.note(folder)
        self.assertEqual(self.deadline_constant(), 1.0)
        for name, control in (("slow", {"sleep": 0.4}), ("grandchild", {"grandchild": True})):
            with self.subTest(name):
                self.fake_git(**control)
                _, given, _ = self.timed_hook(folder)
                ended = time.monotonic()
                calls = self.calls()
                self.assertTrue(calls)
                self.assertNotIn(None, given)
                self.assertEqual(given, sorted(given, reverse=True))
                self.assertLessEqual(max(given), 1.0)
                first = calls[0]["t"]
                for call in calls:
                    self.assertLess(call["t"] - first, 1.05, "a git started after the deadline")
                    self.assertEqual(call["sid"], call["pid"], "not its own session")
                self.assertLessEqual(ended - first, 1.3)
                time.sleep(0.1)  # a killed process takes a moment to leave
                self.assertEqual([pid for pid in self.pids() if alive(pid)], [])

    def test_later_git_calls_share_what_discovery_left(self):
        folder = self.messy()
        self.note(folder)
        slow = dict.fromkeys(("status", "symbolic-ref", "rev-list", "log", "rev-parse"), 0.4)
        self.fake_git(sleep_on=slow)
        card, given, spent = self.timed_hook(folder)
        self.assertIn("unknown", self.only_line(card, GIT_START))
        self.assertEqual(given, sorted(given, reverse=True))
        self.assertLessEqual(sum(spent), 1.3)

    def test_spent_deadline_starts_no_git_and_says_unknown(self):
        folder = self.messy()
        self.note(folder)
        self.fake_git(sleep=30)
        card = self.hook(folder)
        self.assertEqual(self.lines(card, GIT_START), [NOTHING])
        self.assertEqual(len(self.calls()), 1)

    def test_cleanup_never_waits_for_a_child_that_left_the_group(self):
        folder = self.messy()
        self.note(folder)
        every = ["toplevel", "config", "status", "symbolic-ref", "rev-list", "log", "rev-parse"]
        self.fake_git(escape_on=every)

        def reap():
            for pid in self.pids():
                if alive(pid):
                    os.kill(pid, signal.SIGKILL)  # only what this test's stand-in started

        self.addCleanup(reap)
        began = time.monotonic()
        card = self.hook(folder)
        self.assertLess(time.monotonic() - began, 3, "the hook waited on a pipe left open")
        self.assertIn("unknown", self.only_line(card, GIT_START))

    def test_retry_shares_the_git_deadline(self):
        folder = self.messy()
        self.note(folder)
        elsewhere = self.work / "elsewhere"
        elsewhere.mkdir()
        self.fake_git(sleep=0.4)
        renders = []

        def revoke_once(stage):
            if stage == "rendered":
                renders.append(1)
                if len(renders) == 1:
                    scope.ignore(self.db, str(elsewhere))

        with mock.patch.object(readctx, "on_render", revoke_once):
            card, _, spent = self.timed_hook(folder)
        self.assertEqual(len(renders), 2)
        self.assertIn("From Tabstop for", card)
        self.assertEqual(self.lines(card, GIT_START), [NOTHING])
        self.assertTrue(spent)
        self.assertLessEqual(sum(spent), 1.3)

    def test_hung_git_adds_at_most_the_budget(self):
        folder = self.messy()
        self.note(folder)
        began = time.monotonic()
        self.hook_process(folder, session="fast")
        fast = time.monotonic() - began
        self.fake_git(sleep=30)
        began = time.monotonic()
        _, card = self.hook_process(folder, session="slow")
        slow = time.monotonic() - began
        self.assertIn("From Tabstop for", card)
        self.assertLess(slow - fast, 1.3)


# runs one pointer reader in its own process, noting every file it opens
SPY = """
import json, os, resource, sys
if sys.platform != "darwin":  # macOS refuses this limit, and the run has its own timeout there
    resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))  # /dev/zero must not fill memory
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from tabstop.core import projects
opened = []
def hook(event, args):
    if event == "open" and not isinstance(args[0], int):
        opened.append(os.fsdecode(os.fspath(args[0])))
sys.addaudithook(hook)
reader, given = sys.argv[2], sys.argv[3]
found = projects.git_file_root(given) if reader == "root" else projects.pointed_tree(Path(given))
print(json.dumps([found, opened]))
"""


@unittest.skipUnless(hasattr(os, "mkfifo"), "no FIFOs here")
class Pointers(Warned):
    def bad(self, path: Path, kind: str, good: str):
        """Put a bad file of one kind where a good pointer holding `good` would be."""
        if path.exists():
            path.unlink()
        if kind == "fifo":
            os.mkfifo(path)
        elif kind == "symlink":
            real = path.with_name(path.name + ".real")
            real.write_text(good + "\n")
            path.symlink_to(real)
        elif kind == "devzero":
            path.symlink_to("/dev/zero")
        else:  # a good first line, then far past 4 KB
            path.write_text(good + "\n" + " " * 8000)

    def test_fifo_pointer_files(self):
        for target in ("dotgit", "commondir", "worktree"):
            for kind in ("fifo", "symlink", "devzero", "oversized"):
                with self.subTest(target=target, kind=kind):
                    name = f"{target}-{kind}"
                    main = self.repo(name)
                    tree = self.work / f"{name}-tree"
                    git(main, "worktree", "add", "-q", "-b", "topic", str(tree))
                    session = self.repo(f"{name}-session")
                    self.run_row(session, "pytest s1")
                    self.run_row(tree, "pytest other")
                    admin = main / ".git" / "worktrees" / tree.name
                    path, good = {
                        "dotgit": (tree / ".git", f"gitdir: {admin}"),
                        "commondir": (admin / "commondir", "../.."),
                        "worktree": (admin / "gitdir", f"{tree}/.git"),
                    }[target]
                    self.bad(path, kind, good)
                    reader, given = (
                        ("tree", str(path)) if target == "worktree" else ("root", str(tree))
                    )
                    try:
                        done = subprocess.run(
                            [sys.executable, "-c", SPY, str(ROOT / "src"), reader, given],
                            capture_output=True,
                            text=True,
                            timeout=5,
                        )
                    except subprocess.TimeoutExpired:
                        self.fail(f"reading a {kind} at {target} waited")
                    self.assertEqual(done.returncode, 0, done.stderr[-300:])
                    found, opened = json.loads(done.stdout)
                    self.assertIn(str(path), opened)
                    self.assertEqual(found, "")
                    _, card = self.hook_process(session, session=name, timeout=5)
                    self.assertIn(RUN_START, card)

    def test_strict_resolution_does_not_wait_on_a_fifo(self):
        folder = self.work / "piped"
        folder.mkdir()
        os.mkfifo(folder / ".git")
        # registered first, so visible_paths reads this folder
        self.db.execute(
            "INSERT INTO project_paths (path, project) VALUES (?, ?)",
            (str(folder), projects.project_id(str(folder))),
        )
        code = (
            "import json, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from tabstop.store import privacy, resolution\n"
            "from tabstop.store import connection\n"
            "folder = sys.argv[2]\n"
            "root, main = resolution.roots_of(folder)\n"
            "db = connection.connect(sys.argv[3])\n"
            "resolution.visible_paths(db)\n"
            "privacy.Exclusions(('/nowhere',), frozenset()).covers(folder + '/a')\n"
            "print(json.dumps(main))\n"
        )
        try:
            done = subprocess.run(
                [sys.executable, "-c", code, str(ROOT / "src"), str(folder), str(self.path)],
                capture_output=True,
                text=True,
                timeout=2,
            )
        except subprocess.TimeoutExpired:
            self.fail("strict resolution waited on a FIFO at .git")
        self.assertEqual(done.returncode, 0, done.stderr[-300:])
        self.assertEqual(json.loads(done.stdout), "")

    def test_short_reads_give_the_whole_pointer(self):
        main = self.repo()
        tree = self.work / "tree"
        git(main, "worktree", "add", "-q", "-b", "topic", str(tree))
        real = safeopen.open_regular
        short = []

        def opened(path):
            short.append(str(path))
            return Short(real(path))

        with mock.patch.object(safeopen, "open_regular", opened):
            if hasattr(projects, "open_regular"):
                patcher = mock.patch.object(projects, "open_regular", opened)
                patcher.start()
                self.addCleanup(patcher.stop)
            found = projects.git_file_root(str(tree))
        self.assertIn(str(tree / ".git"), short, "the pointer is not read by open_regular")
        self.assertEqual(found, str(main))

    def test_short_reads_give_the_whole_worktree_pointer(self):
        main = self.repo()
        tree = self.work / "tree"
        git(main, "worktree", "add", "-q", "-b", "topic", str(tree))
        pointer = main / ".git" / "worktrees" / "tree" / "gitdir"
        real = safeopen.open_regular
        short = []

        def opened(path):
            short.append(str(path))
            return Short(real(path))

        with mock.patch.object(safeopen, "open_regular", opened):
            if hasattr(projects, "open_regular"):
                patcher = mock.patch.object(projects, "open_regular", opened)
                patcher.start()
                self.addCleanup(patcher.stop)
            found = projects.pointed_tree(pointer)
        self.assertIn(str(pointer), short, "the pointer is not read by open_regular")
        self.assertEqual(found, str(tree))

    def test_fifo_inside_git_is_bounded(self):
        for name in (".git/HEAD", ".git/config", ".git/index", ".gitignore", "tracked.txt"):
            with self.subTest(fifo=name):
                folder = self.messy(name.replace("/", "-").strip("."))
                self.note(folder, text=f"note for {name}")
                self.run_row(folder, "pytest a")
                path = folder / name
                if path.exists():
                    path.unlink()
                os.mkfifo(path)
                self.fake_git()
                began = time.monotonic()
                code, card = self.hook_process(folder, session=name, timeout=15)
                took = time.monotonic() - began
                self.assertEqual(code, 0)
                self.assertIn("From Tabstop for", card)
                self.assertIn(RUN_START, card)
                self.assertLess(took, 3)
                self.assertEqual([pid for pid in self.pids() if alive(pid)], [])


class Unchanged(Warned):
    def snapshot_of(self, folder):
        """Every file of the checkout and its git directory, by inode, time and bytes."""
        return {
            str(p): (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
            for p in folder.rglob("*")
            if p.is_file()
        }

    def status_text(self):
        code, out, err = self.cli("status", "alpha")
        self.assertEqual(code, 0, err)
        out = out.replace(str(self.work), "<work>").replace(str(Path.home()), "~")
        out = re.sub(r"\b\d{1,2} (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b", "<day>", out)
        out = re.sub(r"\b\d\d:\d\d\b", "<time>", out)
        out = re.sub(r"work-[\w-]{8}", "work-X", out)
        return re.sub(r"\b(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b|\b[a-z][0-9a-f]{14}\b", "<id>", out)

    def test_status_output_is_unchanged(self):
        folder = self.repo()
        self.note(folder, "decided", "the export is a csv", days_ago=1)
        (folder / "one.txt").write_text("x\n")
        (folder / "two.txt").write_text("x\n")
        self.assertEqual(self.status_text(), STATUS_AT_BASE)

    def test_card_git_read_takes_no_lock_and_stores_nothing(self):
        folder = self.repo("alpha", pushed=False)
        remote = self.dir / "zz-remote-unique.git"
        git(self.dir, "init", "-q", "--bare", str(remote))
        git(folder, "remote", "add", "zz-remote-unique", str(remote))
        git(folder, "checkout", "-q", "-b", "zz-branch-unique")
        git(folder, "push", "-q", "zz-remote-unique", "zz-branch-unique")
        (folder / "zz-file-unique.txt").write_text("x\n")
        os.utime(folder / "tracked.txt", (1, 1))  # a stale index that a plain status rewrites
        before = self.snapshot_of(folder)
        self.fake_git()
        card = self.hook(folder)
        self.assertEqual(self.lines(card, GIT_START), ["! Git shows 1 uncommitted file."])
        self.assertEqual(self.snapshot_of(folder), before, "the repository was written to")
        for call in self.calls():
            self.assertEqual(call["env"].get("GIT_OPTIONAL_LOCKS"), "0")
        stored = b"".join(p.read_bytes() for p in self.path.parent.rglob("*") if p.is_file())
        for name in ("zz-branch-unique", "zz-file-unique", "zz-remote-unique"):
            self.assertNotIn(name.encode(), stored)
            self.assertNotIn(name, card)


class Full(Warned):
    def test_full_card_keeps_both_lines_in_both_branches(self):
        command = "pytest -q " + " ".join(f"t{n}.py" for n in range(60))
        for name, notes in (("notes", 40), ("bare", 0)):
            with self.subTest(branch=name):
                folder = self.messy(name)
                for number in range(notes):
                    self.turn(
                        f"tabstop rule: rule {number} " + "padded to be long " * 5,
                        cwd=str(folder),
                        folder=name,
                        days_ago=2,
                    )
                self.read()
                at = self.run_row(folder, command)
                card = self.card_part(self.hook(folder, session=name))
                run = self.expected_run(command[:119] + "…", at=at)
                self.assertEqual(self.lines(card, RUN_START), [run])
                self.assertEqual(self.lines(card, GIT_START), [ALL])
                self.assertLess(card.index(RUN_START), card.index(GIT_START))
                self.assertLessEqual(len(card), 2000)


if __name__ == "__main__":
    unittest.main()
