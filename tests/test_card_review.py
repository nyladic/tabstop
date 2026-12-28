"""Cases the review of the two start card lines found (cards S1 and S2)."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import shutil
import sqlite3
import subprocess
import sys
import time
import tracemalloc
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake import FakeSession
from smalllib import GIT_START, RUN_START, Small, git
from tabstop.core import gitrun, projects, readctx
from tabstop.hooks import session as hooks_session
from tabstop.render import delta
from tabstop.store import connection, refs, scope
from test_card_git import matches
from test_runs import result

FAILED_OUTPUT = (
    "FAILED t.py::test_zz_secret_name\n"
    "=========================== 1 failed, 2 passed in 0.12s ============================\n"
)
LONG_PATH = Path("/opt" + "/a-very-long-folder-name" * 12 + "/tabstop.py")


class Review(Small):
    def rewriting(self):
        """As on a machine with no `tabstop` on the path: the hook writes this program's path."""
        real = shutil.which

        def which(name, *args, **kwargs):
            return None if name == "tabstop" else real(name, *args, **kwargs)

        return (
            mock.patch.object(hooks_session, "SELF", LONG_PATH),
            mock.patch.object(shutil, "which", which),
        )

    def rewritten_hook(self, folder, session="s-card"):
        first, second = self.rewriting()
        with first, second:
            return self.hook(folder, session=session, as_typed=False)


class Checkout(Review):
    def test_both_git_reads_use_the_session_checkout(self):
        main = self.repo()
        tree = self.work / "tree"
        git(main, "worktree", "add", "-q", "-b", "topic", str(tree))
        self.commit(main, "a.txt")
        self.commit(main, "b.txt")
        self.note(main, "decided", "the export is a csv")
        self.fake_git()
        card = self.hook(tree)
        self.assertIn("1 commit since", card)
        self.assertNotIn("3 commits since", card)
        asked = {c["argv"][c["argv"].index("-C") + 1] for c in self.calls() if "-C" in c["argv"]}
        self.assertEqual(asked, {str(tree)})


class Gone(Review):
    """A failed run with a named test, gone between the render and the print."""

    def failed(self, name, notes, newer, output=FAILED_OUTPUT):
        folder = self.repo(name)
        if notes:
            self.note(folder, text=f"keep {name} small")
        work = FakeSession(
            self.root, f"w-{name}", cwd=str(folder), folder=name, at=self.now - timedelta(hours=1)
        )
        work.typed("go")
        work.tool_edit("Edit", str(folder / "f.py"))
        block = {"type": "tool_use", "id": name, "name": "Bash", "input": {"command": "pytest -q"}}
        content = [{"type": "text", "text": "running it"}, block]
        work._append(
            {"type": "assistant", "message": {"role": "assistant", "content": content}},
            f"ev-{name}",
        )
        result(work, name, "Exit code 1\n" + output, error=True)
        self.read()
        if newer:  # the latest run is another one, so only the proof line holds the failed run
            self.run_row(folder, "pytest later", "unclear", self.at(1))
        return folder

    def test_a_gone_run_leaves_nothing_on_the_card(self):
        other = connection.connect(self.path)
        self.addCleanup(other.close)
        for how in ("erase", "hidden"):
            for notes, newer in ((True, False), (False, False), (True, True)):
                for seam in ("rendered", "print"):
                    name = f"{how}-{int(notes)}{int(newer)}-{seam}"
                    with self.subTest(how=how, notes=notes, newer_run=newer, seam=seam):
                        folder = self.failed(name, notes, newer)
                        before = self.hook(folder, session=f"{name}-a")
                        self.assertIn("tests failed", before)
                        self.assertIn("zz_secret_name", before)
                        out = self.gone(folder, name, how, seam, other)
                        self.assertNotIn("zz_secret_name", out)
                        self.assertNotIn("tests failed", out)
                        self.assertIn("Tabstop", out)

    def reassign(self, db, column, value):
        """As `ingest.repair` files a run again: another project and folder, the same ref."""
        elsewhere = self.work / "elsewhere"
        elsewhere.mkdir(exist_ok=True)
        db.execute(
            f"UPDATE test_runs SET project = ?, cwd = ?, root = ? WHERE {column} = ?",
            (projects.project_id(str(elsewhere)), str(elsewhere), str(elsewhere), value),
        )

    def test_a_cut_proof_line_of_a_gone_run_is_dropped_too(self):
        other = connection.connect(self.path)
        self.addCleanup(other.close)
        long_name = "test_zz_secret_name_" + "n" * 2500
        output = FAILED_OUTPUT.replace("test_zz_secret_name", long_name)
        # the no-notes card, the branch that cuts a long evidence line to fit
        with mock.patch.object(refs, "has_project", lambda *_a: False):
            for how in ("erase", "hidden"):
                for seam in ("rendered", "print"):
                    name = f"cut-{how}-{seam}"
                    with self.subTest(how=how, seam=seam):
                        folder = self.failed(name, False, False, output=output)
                        before = self.hook(folder, session=f"{name}-a")
                        self.assertIn("tests failed", before)
                        self.assertIn("zz_secret_name", before)
                        self.assertNotIn("before saying it is done", before, "the line was not cut")
                        out = self.gone(folder, name, how, seam, other)
                        self.assertNotIn("zz_secret_name", out)
                        self.assertNotIn("tests failed", out)
                        self.assertIn("Tabstop", out)

    def test_a_run_filed_elsewhere_before_the_print_leaves_the_card(self):
        other = connection.connect(self.path)
        self.addCleanup(other.close)
        for seam in ("rendered", "print"):
            for line in ("run", "proof"):
                name = f"move-{line}-{seam}"
                with self.subTest(line=line, seam=seam):
                    # with a newer run, only the proof line holds the failed one
                    folder = self.failed(name, True, line == "proof", output=FAILED_OUTPUT)
                    before = self.hook(folder, session=f"{name}-a")
                    wanted = "tests failed" if line == "proof" else "from `pytest -q`"
                    self.assertIn(wanted, before)
                    out = self.gone(folder, name, "move", seam, other)
                    self.assertNotIn(wanted, out)

    def gone(self, folder, name, how, seam, other):
        from tabstop.store import actions

        done = []

        def once():
            if done:
                return
            done.append(1)
            if how == "erase":
                actions.erase(other, f"ev-{name}")
            elif how == "move":
                self.reassign(other, "event_ref", f"ev-{name}")
            else:
                other.execute(
                    "UPDATE test_runs SET hidden = 1 WHERE event_ref = ?", (f"ev-{name}",)
                )

        real = readctx.fresh_generations

        def checked(db):
            found = real(db)
            once()
            return found

        patch = (
            mock.patch.object(readctx, "on_render", lambda s: once() if s == "rendered" else None)
            if seam == "rendered"
            else mock.patch.object(readctx, "fresh_generations", checked)
        )
        with patch:
            out = self.hook(folder, session=f"{name}-b")
        self.assertEqual(done, [1], "the seam did not run")
        return out


class Revoked(Review):
    def test_a_revocation_before_the_last_row_read_releases_nothing(self):
        other = connection.connect(self.path)
        self.addCleanup(other.close)
        for which in ("own", "elsewhere"):
            with self.subTest(ignored=which):
                folder = self.repo(which)
                self.note(folder, text=f"keep {which} small")
                self.run_row(folder, "pytest a", "passed")
                elsewhere = self.work / f"spare-{which}"
                elsewhere.mkdir()
                target = str(folder if which == "own" else elsewhere)
                out, done = self.revoked_at_row_read(folder, other, target, which)
                self.assertEqual(done, [1], "the last read of the run did not happen")
                self.assertEqual(out, "")

    def revoked_at_row_read(self, folder, other, target, session):
        """Ignore `target` just as the first query after the render reads the run's row."""
        armed, done = [], []
        real_connect, real_surface = sqlite3.connect, readctx.read_surface

        def seen(statement):
            if armed and not done and "test_runs" in statement:
                done.append(1)
                scope.ignore(other, target)

        def traced(*args, **kwargs):
            db = real_connect(*args, **kwargs)
            db.set_trace_callback(seen)
            return db

        def surface(*args, **kwargs):
            found = real_surface(*args, **kwargs)
            armed.append(1)
            return found

        with (
            mock.patch.object(sqlite3, "connect", traced),
            mock.patch.object(readctx, "read_surface", surface),
        ):
            out = self.hook(folder, session=session)
        return out, done


class Limit(Review):
    def test_every_branch_stays_within_2000(self):
        """One property over every branch of the hook, whatever the notices and the path."""
        notices = {
            "none": [],
            "many": [f"Tabstop found a problem {n} " + "in a file " * 8 for n in range(40)],
            "one-large": ["Tabstop found a problem " + "in a file " * 165],
        }
        for branch in ("notes", "bare", "not-a-project"):
            for stress, found in notices.items():
                for rewrite in (False, True):
                    if branch != "notes" and stress == "none":
                        continue  # nothing to push these past the limit
                    name = f"{branch}-{stress}-{int(rewrite)}"
                    with self.subTest(branch=branch, notices=stress, rewrite=rewrite):
                        self.within(branch, name, found, rewrite)

    def within(self, branch, name, found, rewrite):
        if branch == "not-a-project":
            folder = Path.home()
        else:
            folder = self.messy(name)
            self.run_row(folder, "pytest a")
        if branch == "notes":
            for number in range(40):
                self.turn(
                    f"tabstop rule: rule {number} " + "padded to be long " * 5,
                    cwd=str(folder),
                    folder=name,
                    days_ago=2,
                )
            self.read()
        with mock.patch.object(delta, "source_problem_lines", lambda *_a, **_k: list(found)):
            if rewrite:
                context = self.rewritten_hook(folder, session=name)
            else:
                context = self.hook(folder, session=name)
        card = self.card_part(context)
        self.assertTrue(card)
        self.assertLessEqual(len(card), 2000)
        if branch != "not-a-project":
            self.assertEqual(len(self.lines(card, RUN_START)), 1)
            self.assertEqual(len(self.lines(card, GIT_START)), 1)


class Command(Review):
    def test_the_recorded_command_is_never_rewritten(self):
        command = "pytest -q -k 'tabstop status or tabstop search' " + "tests/t.py " * 5
        command = command.strip()
        self.assertLessEqual(len(command), 120)
        for name, notes in (("notes", True), ("bare", False)):
            with self.subTest(branch=name):
                folder = self.repo(name)
                if notes:
                    self.note(folder, text=f"keep {name} small")
                at = self.run_row(folder, command)
                line = self.only_line(self.rewritten_hook(folder, session=name), RUN_START)
                self.assertEqual(line, self.expected_run(command, at=at))


class Head(Review):
    def test_a_head_check_that_fails_is_unknown_not_unborn(self):
        folder = self.repo()  # attached, so HEAD is verified
        self.note(folder, "decided", "the export is a csv")
        unborn = self.work / "unborn"
        unborn.mkdir()
        git(unborn, "init", "-q")
        self.note(unborn, "decided", "the export is a tsv")
        self.assertIn("no commits yet", self.hook(unborn, session="unborn"))
        real = subprocess.Popen.communicate
        for how in ("timeout", "exit128"):
            with self.subTest(how=how):
                self.fake_git(fail={} if how == "timeout" else {"rev-parse": "exit128"})
                hit = []

                def checked(process, input=None, timeout=None, how=how, hit=hit):
                    if matches(process.args, "rev-parse") and "--verify" in process.args:
                        hit.append(1)
                        if how == "timeout" and len(hit) == 1:
                            raise subprocess.TimeoutExpired(process.args, timeout or 0)
                    return real(process, input, timeout)

                with mock.patch.object(subprocess.Popen, "communicate", checked):
                    card = self.card_part(self.hook(folder, session=how))
                self.assertTrue(hit, "HEAD was never verified")
                self.assertNotIn("no commits yet", card)
                self.assertIn("unknown", card)


class Stdin(Review):
    def test_git_given_input_does_not_wait_for_the_deadline(self):
        folder = self.repo()
        began = time.monotonic()
        try:
            with gitrun.bounded(gitrun.Budget(2.0)):
                done = gitrun.run(str(folder), "hash-object", "--stdin", stdin="one\n")
        except subprocess.TimeoutExpired:
            self.fail(f"git never got its input, {time.monotonic() - began:.1f} s")
        self.assertLess(time.monotonic() - began, 1.0, "git waited before it got its input")
        self.assertEqual(len(done.stdout.strip()), 40)


class Huge(Review):
    def test_huge_git_output_is_not_held_in_memory(self):
        folder = self.messy()
        self.note(folder, "decided", "the export is a csv")
        self.hook(folder, session="warm")
        rows = {"status": "?? some-file-name.txt", "log": "abc1234 " + "subject " * 8}
        for number, (name, row) in enumerate(rows.items()):
            with self.subTest(call=name):

                def peak(session):
                    tracemalloc.start()
                    try:
                        began = time.monotonic()
                        card = self.hook(folder, session=session)
                        return tracemalloc.get_traced_memory()[1], time.monotonic() - began, card
                    finally:
                        tracemalloc.stop()

                self.fake_git()
                small, _, _ = peak(f"small-{number}")
                self.fake_git(big={name: [row, 500_000]})
                large, took, card = peak(f"large-{number}")
                self.assertIn("From Tabstop for", card)
                self.assertLess(large - small, 8_000_000, f"git {name} output was all captured")
                self.assertLess(took, 3)


class Pointer(Review):
    def nul(self, path: Path, text: str):
        path.write_bytes(text.encode() + b"\0x\n")

    def linked(self, name):
        main = self.repo(name)
        tree = self.work / f"{name}-tree"
        git(main, "worktree", "add", "-q", "-b", "topic", str(tree))
        return main, tree, main / ".git" / "worktrees" / tree.name

    def read_or_fail(self, reader, given):
        try:
            return reader(given)
        except Exception as error:
            self.fail(f"reading a pointer with a NUL raised {type(error).__name__}")

    def test_a_nul_in_a_pointer_file_is_unreadable_not_an_error(self):
        for target in ("dotgit", "commondir", "worktree"):
            with self.subTest(target=target):
                _, tree, admin = self.linked(target)
                if target == "dotgit":
                    self.nul(tree / ".git", f"gitdir: {admin}")
                    self.assertEqual(self.read_or_fail(projects.git_file_root, str(tree)), "")
                elif target == "commondir":
                    self.nul(admin / "commondir", "../..")
                    self.assertEqual(self.read_or_fail(projects.git_file_root, str(tree)), "")
                else:
                    (admin / "gitdir").write_bytes(f"{tree}".encode() + b"\0x/.git\n")
                    self.assertEqual(self.read_or_fail(projects.pointed_tree, admin / "gitdir"), "")

    def test_the_card_says_unknown_for_a_nul_pointer(self):
        for target in ("dotgit", "commondir"):
            with self.subTest(target=target):
                if target == "dotgit":
                    folder = self.repo("plain")
                    self.run_row(folder, "pytest a")
                    shutil.rmtree(folder / ".git")
                    self.nul(folder / ".git", "gitdir: /nowhere")
                else:
                    _, folder, admin = self.linked("shared")
                    self.run_row(folder, "pytest a")
                    self.nul(admin / "commondir", "../..")
                context = self.hook(folder, session=target)
                found = [line for line in self.lines(context, GIT_START) if "unknown" in line]
                self.assertEqual(len(found), 1, context[:300])


if __name__ == "__main__":
    unittest.main()
