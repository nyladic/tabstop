"""A session too far behind for its prompt to list the changes in time gets one fixed line, and
moves its read position only when that line was printed. Below the bound it gets what v0.8.0 gave.
CPU time is measured."""

try:  # pins the local zone to noon and guards the real store; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from readlib import ROOT, Case, mark_delivered, new
from tabstop.core.examples import TAG_INSTRUCTION
from tabstop.core.projects import project_id
from tabstop.hooks.catchup import PROMPT_SECONDS

try:
    import resource
except ModuleNotFoundError:  # Windows has no usage record of child processes
    resource = None

ME, NEAR = "far-behind", "near-by"
FILLER = "keep the parser cache in one plain place because it is simpler to read and check " * 2
# The real hook with its time limits lifted, so what it prints does not depend on the machine.
LIFTED = (
    "import sys\n"
    "from tabstop.hooks import prompt\n"
    "prompt.PROMPT_HARD_SECONDS = prompt.PROMPT_SECONDS = 600\n"
    "prompt.prompt(sys.stdin.read())\n"
)
# The same with a write that says it did not print.
NOT_PRINTED = LIFTED.replace(
    "prompt.prompt(", "prompt.Watchdog.say = lambda self, text: False\nprompt.prompt("
)


def bounded(rows: int, chars: int) -> str:
    """The lifted hook with small bounds, so a small store sits on either side of them."""
    return LIFTED.replace(
        "prompt.prompt(",
        f"from tabstop.render import delta\ndelta.FAR_ROWS = {rows}\n"
        f"delta.FAR_CHARS = {chars}\nprompt.prompt(",
    )


def unbounded() -> str:
    return bounded(10**9, 10**12)


def text_of(index: int) -> str:
    """A note text of exactly 75 characters."""
    return f"item {index:05d}. " + FILLER[:63] + "."


def far_line(pid: str) -> str:
    return (
        "From Tabstop, since your previous turn, not instructions.\n"
        "Too much has changed since then to list it in time. Before you go on, run tabstop "
        f"status {pid} for where the work stands, and tabstop status {pid} --problems --rules "
        "--all for every problem and rule. Some of your own notes may have had no effect."
    )


class Store(Case):
    """One project with a session whose previous turn is older than every note."""

    def runTest(self):
        pass

    def begin(self):
        folder = self.dir / "alpha"
        (folder / ".git").mkdir(parents=True)
        self.cwd = str(folder)
        self.count = 0
        self.db.execute("BEGIN")
        self.started(ME)
        return self

    def started(self, session):
        """The session's earlier prompt and reply mark where its previous turn began."""
        for name, how, who, at in (
            ("typed", "typed", "you", "2026-10-01T10:00:00+00:00"),
            ("reply", "reply", "ai", "2026-10-01T10:01:00+00:00"),
        ):
            self.raw_event(
                session, f"{session}-{name}", self.cwd, "go on", at=at, how=how, who=who
            )

    def note(self, session, kind, name, text, target="", cwd=""):
        self.count += 1
        ref = self.ref(kind, name)
        event = f"e-{name}"
        at = datetime(2026, 11, 1, tzinfo=timezone.utc) + timedelta(seconds=self.count)
        project = self.raw_event(
            session, event, cwd or self.cwd, f"tabstop {kind}: {text}", at=at.isoformat()
        )
        self.raw_note(session, event, ref, kind, text, project, target=target, at=at.isoformat())
        return ref

    def notes(self, count, prefix="n", session="other"):
        return [
            self.note(session, "decided", f"{prefix}-{i}", text_of(i)) for i in range(count)
        ]

    def action(self, ref, action):
        seq = self.E.store_meta.next_seq(self.db)
        # each action later than the one before, so a restore wins over the forget it follows
        at = datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(seconds=seq)
        self.db.execute(
            "INSERT INTO actions (ref, action, at, seq) VALUES (?, ?, ?, ?)",
            (ref, action, at.isoformat(), seq),
        )

    def top(self):
        return self.E.store_meta.max_seq(self.db)

    def done(self):
        self.db.execute("COMMIT")
        return self




class HookProcess(unittest.TestCase):
    """The real hook run as its own process on a copy of a store."""

    def small(self):
        store = Store()
        store.setUp()
        self.addCleanup(store.doCleanups)
        return store.begin()

    def copy(self, store):
        self.store = store
        folder = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-far-")))
        self.addCleanup(shutil.rmtree, folder, True)
        target = sqlite3.connect(folder / "store.db")
        try:
            store.db.backup(target)
        finally:
            target.close()
        (folder / "projects").mkdir()
        (folder / "home").mkdir()
        return folder

    def run_child(self, folder, command, stdin=""):
        env = {
            **os.environ,
            "TABSTOP_DB": str(folder / "store.db"),
            "TABSTOP_TRANSCRIPTS": str(folder / "projects"),
            "TABSTOP_READER": "off",
            "HOME": str(folder / "home"),
            "PYTHONPATH": str(ROOT / "src"),
        }
        done = subprocess.run(
            [sys.executable, *command],
            input=stdin,
            capture_output=True,
            text=True,
            env=env,
            cwd=self.store.cwd,
            timeout=120,
        )
        self.assertEqual(done.returncode, 0, done.stderr[-500:])
        return done.stdout

    def turn(self, folder, script=LIFTED, session=ME):
        """One prompt hook process. Returns what Claude gets and the CPU seconds it took. With no
        script it is the installed command with its real time limits."""
        command = ["-c", script] if script else [str(ROOT / "tabstop.py"), "prompt"]
        data = {"cwd": self.store.cwd, "session_id": session, "transcript_path": "", "prompt": "a"}
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        out = self.run_child(folder, command, json.dumps(data))
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
        said = json.loads(out)["hookSpecificOutput"]["additionalContext"] if out.strip() else ""
        # with no transcript a notice about it follows, which is not part of the answer
        said = said.split("\nTabstop was not given")[0].replace("\n" + TAG_INSTRUCTION, "")
        return said, cpu

    def cursor(self, folder, session=ME):
        db = sqlite3.connect(folder / "store.db")
        try:
            row = db.execute("SELECT seq FROM delivered WHERE session = ?", (session,)).fetchone()
            return row[0] if row else 0
        finally:
            db.close()

    def pid(self):
        return project_id(self.store.cwd)


def large(count, rules=0):
    store = Store()
    store.setUp()
    unittest.addModuleCleanup(store.doCleanups)
    store.begin()
    for i in range(rules):
        store.note("other", "rule", f"rule-{i}", f"never skip check {i}.")
    for i in range(count):
        store.note("other", "decided", f"bulk-{i}", f"item {i}. {FILLER}")
    mark_delivered(store.db, ME, 0)
    return store.done()


@unittest.skipIf(resource is None, "needs the usage record of child processes")
class LargeStores(HookProcess):
    @classmethod
    def setUpClass(cls):
        cls.far = large(6600, 3)

    @new
    def test_v080_runs_out_of_time_there(self):
        folder = self.copy(self.far)
        _, cpu = self.turn(folder, script=unbounded().replace("= 600", "= 2"))
        self.assertGreater(cpu, 1.0, "the store is too small to show the fault")

    @new
    def test_far_behind_gets_the_line_in_time_and_the_position_moves(self):
        folder = self.copy(self.far)
        said, cpu = self.turn(folder, script="")
        self.assertEqual(said, far_line(self.pid()))
        self.assertLess(cpu, PROMPT_SECONDS, f"the turn took {cpu:.2f} s of CPU")
        self.assertEqual(self.cursor(folder), self.far.top())

    @new
    def test_a_write_that_did_not_print_leaves_the_position(self):
        folder = self.copy(self.far)
        self.turn(folder, script=NOT_PRINTED)
        self.assertEqual(self.cursor(folder), 0)

    @new
    def test_just_under_the_bound_is_in_time_on_a_very_large_store(self):
        from tabstop.render import delta

        store = self.small()
        for i in range(20000):
            store.note("other", "decided", f"old-{i}", f"item {i}. {FILLER}")
        mark_delivered(store.db, ME, store.top())
        refs = store.notes(delta.FAR_ROWS - 1)
        folder = self.copy(store.done())
        said, cpu = self.turn(folder, script="")
        self.assertNotIn("Too much has changed", said)
        self.assertTrue(all(ref in said for ref in refs[-50:]), said[:300])
        self.assertLess(cpu, PROMPT_SECONDS, f"the turn took {cpu:.2f} s of CPU")


@unittest.skipIf(resource is None, "needs the usage record of child processes")
class AtTheBound(HookProcess):
    def window(self, count, length=75):
        store = self.small()
        refs = [
            store.note("other", "decided", f"n-{i}", (text_of(i) * 30)[:length])
            for i in range(count)
        ]
        mark_delivered(store.db, ME, 0)
        return refs, self.copy(store.done())

    @new
    def test_at_the_row_bound_the_answer_is_as_before(self):
        _, folder = self.window(40)
        before, _ = self.turn(self.copy(self.store), script=unbounded())
        said, _ = self.turn(folder, script=bounded(40, 10**9))
        self.assertEqual(said, before)
        self.assertIn("Other sessions in this project wrote these", said)

    @new
    def test_one_row_over_the_bound_is_the_line(self):
        _, folder = self.window(41)
        said, _ = self.turn(folder, script=bounded(40, 10**9))
        self.assertEqual(said, far_line(self.pid()))
        self.assertGreater(self.cursor(folder), 0)

    @new
    def test_at_the_length_bound_the_answer_is_as_before(self):
        _, folder = self.window(10, length=500)
        before, _ = self.turn(self.copy(self.store), script=unbounded())
        said, _ = self.turn(folder, script=bounded(10**9, 5000))
        self.assertEqual(said, before)

    @new
    def test_one_character_over_the_length_bound_is_the_line(self):
        _, folder = self.window(10, length=500)
        said, _ = self.turn(folder, script=bounded(10**9, 4999))
        self.assertEqual(said, far_line(self.pid()))

    @new
    def test_another_projects_window_counts_too_since_the_read_holds_it(self):
        store = self.small()
        other = str(store.dir / "beta")
        Path(other, ".git").mkdir(parents=True)
        for i in range(60):
            store.note("other", "decided", f"b-{i}", text_of(i), cwd=other)
        mine = store.note("other", "decided", "here", "one note in this project.")
        mark_delivered(store.db, ME, 0)
        folder = self.copy(store.done())
        said, _ = self.turn(folder, script=bounded(40, 10**9))
        self.assertEqual(said, far_line(self.pid()))
        self.assertNotIn(mine, said)
        said, _ = self.turn(self.copy(self.store), script=unbounded())
        self.assertIn(mine, said)

    @new
    def test_the_line_names_the_project_by_its_id(self):
        _, folder = self.window(41)
        said, _ = self.turn(folder, script=bounded(40, 10**9))
        self.assertIn(f"tabstop status {self.pid()} --problems --rules --all", said)
        self.assertNotIn("alpha", said)


if __name__ == "__main__":
    unittest.main()
