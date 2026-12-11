"""Recorded test evidence after the last edit: the state, its status line, the card and delta line,
and `tabstop check`."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import contextlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import ClassVar
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import codexfake as cf
from fake import FakeSession
from linkkit import make_link
from tabstop.cli import help
from tabstop.cli import main as cli_main
from tabstop.core.testruns import clock as at_time
from tabstop.hooks import prompt as hooks_prompt
from tabstop.hooks import session as hooks_session
from tabstop.ingest import codex
from tabstop.store import actions, connection, reader, scope
from tabstop.store.schema import SCHEMA_VERSION
from test_cli import RECENT, ROOT, CliTest
from test_hook_imports import HEAVY
from test_runs import PYTEST_BAD, PYTEST_OK, call, result

OLD = datetime(2026, 10, 1, 9, 0, tzinfo=timezone.utc)
KEYS = {
    "version",
    "project",
    "state",
    "passed_after_edit",
    "edits_since_pass",
    "files",
    "more",
    "edited_at",
    "run_at",
    "passed_at",
    "covers",
    "failed",
    "docs_edits",
    "unnamed_edits",
}
CHILD = """
import io, json, os, runpy, sys
sys.argv = ['tabstop.py', 'hook']
sys.stdin = io.StringIO(json.dumps({'cwd': '/work/alpha', 'session_id': 'q'}))
real_exit = os._exit
def exiting(code=0):  # a hook ends by os._exit, so the marker is written there
    sys.stdout.flush()
    sys.stderr.write('@@' + json.dumps(sorted(m for m in sys.modules if m in HEAVY)))
    sys.stderr.flush()
    real_exit(code)
os._exit = exiting
try:
    runpy.run_path(SCRIPT, run_name='__main__')
except SystemExit:
    pass
exiting(0)  # a command that returned instead of exiting
"""
NO_EDITS = (
    "No edits are recorded for {0}, so no test run is needed.\n\nTo see it, run tabstop status {0}."
)
FINE = "passed after the last edit at {}"
BAD = "tests failed at {} in a"
UNRUN = "tests not run since 1 file changed (f.py)"


def stale(files: str, _when: str = "") -> str:
    """The sentence for edits no test run covers: 2 file names, then "and N more"."""
    more_found = re.fullmatch(r"(.*) \+(\d+) more", files)
    names = (more_found.group(1) if more_found else files).split(", ")
    total = len(names) + (int(more_found.group(2)) if more_found else 0)
    left = total - len(names[:2])
    tail = ", ".join(names[:2]) + (f" and {left} more" if left else "")
    return f"tests not run since {total} file{'s' if total != 1 else ''} changed ({tail})"


def card(files: str, _when: str = "") -> str:
    return f"! {stale(files)}. Run the tests before saying it is done."


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Proof(CliTest):
    """A project at /work/alpha, built from edits and test runs in fake sessions."""

    ids = 0

    def make(self, name="s", cwd="/work/alpha", at=RECENT, step=timedelta(minutes=1)):
        return FakeSession(self.root, name, cwd=cwd, at=at, step=step)

    def edit(self, s, name="f.py", tool="Edit"):
        """Edit a file in the project; return the call's time as the store shows it."""
        s.tool_edit(tool, f"/work/alpha/{name}")
        return iso(s.at - s.step)

    def run_tests(self, s, ok=True, text=None):
        """Run the tests; return (time of day, stored time) of the call."""
        self.ids += 1
        call(s, "pytest -q", f"p{self.ids}")
        found = (at_time(iso_z(s.at)), iso(s.at))
        result(s, f"p{self.ids}", text or (PYTEST_OK if ok else PYTEST_BAD), error=not ok)
        return found

    def proof_rows(self, *arguments):
        """The proof sentences `status` gives, in the lower case of `check`'s line: a point under
        Needs you, or for proof that is fine a sentence in the closing hints."""
        out = self.run_tabstop("status", "alpha", *(arguments or ("--all",))).stdout
        rows = []
        for item in re.findall(r"^(?:\d+\. )?((?:Tests|Passed after) .*)$", out, re.M):
            said = re.sub(r" Run (the tests|them again)\.$", "", item).rstrip(".")
            rows.append(said[0].lower() + said[1:])
        return rows

    def check(self, *arguments):
        return self.run_tabstop("check", *arguments)

    def verdict(self, code, text, project="alpha"):
        out = self.check(project)
        quiet = re.sub(
            r"(Reading your Claude Code transcripts on this computer for the first time\."
            r"|Read \d+ transcripts?\.)\n?",
            "",
            out.stderr,
        )
        if text == NO_EDITS:
            want = NO_EDITS.format(project) + "\n"
            self.assertEqual((out.returncode, out.stdout, quiet), (code, want, ""))
            return
        head = out.stdout.split("\n\n")[0].splitlines()
        rows = {line[:10].strip(): line[10:] for line in head[1:]}
        tests = rows.get("tests", "")
        if "test" in rows:  # a failed run names its test file on its own row
            tests += f" in {rows['test']}"
        state = "needs you" if code else "ok"
        self.assertEqual(
            (out.returncode, head[0], f"tests {tests}", rows.get("state"), quiet),
            (code, project, text if text.startswith("tests ") else f"tests {text}", state, ""),
        )

    def object(self, project="alpha"):
        out = self.check(project, "--json")
        return json.loads(out.stdout), out.returncode

    def repo(self, name):
        folder = self.dir / name
        folder.mkdir()
        subprocess.run(["git", "-C", str(folder), "init", "-q", "-b", "main"], check=True)
        return folder

    def in_process(self, command, data):
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env), redirect_stdout(out):
            command(json.dumps(data))
        return out.getvalue()

    def db(self):
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        return db

    def entry(self, s, uuid, text, *blocks):
        s._append(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": text}, *blocks],
                },
            },
            uuid,
        )

    @staticmethod
    def tool(number, path, name="Edit"):
        return {"type": "tool_use", "id": f"x{number}", "name": name, "input": {"file_path": path}}


def iso_z(at: datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")


class Pairing(Proof):
    def test_check_gives_no_verdict_while_older_runs_wait(self):
        from tabstop.store import connection

        s = self.make()
        s.typed("go")
        self.edit(s)
        self.run_tests(s)
        self.proof_rows()
        db = connection.connect(self.db_path)
        db.execute("DELETE FROM meta WHERE key LIKE 'r10:%' OR key IN ('repair_10', 'parked_10')")
        db.close()  # as after an update from a Tabstop that filed runs under the start folder
        result = self.check("alpha")
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        said = " ".join(result.stderr.split())
        self.assertIn("still being checked, so alpha has no verdict yet", said)
        result = self.check("alpha", "--json")
        self.assertEqual(result.returncode, 2)
        body = json.loads(result.stdout)
        self.assertEqual((body["project"], body["state"]), ("alpha", "checking"))
        # a project that is on with nothing recorded may be where a waiting run belongs
        db = connection.connect(self.db_path)
        scope.add_scope(db, "/work/beta")
        db.commit()
        db.close()
        result = self.check("/work/beta")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("so beta has no verdict yet", " ".join(result.stderr.split()))
        result = self.check("/work/beta", "--json")
        self.assertEqual((result.returncode, json.loads(result.stdout)["state"]), (2, "checking"))
        rich = json.loads(self.run_tabstop("status", "alpha", "--json", "--rich").stdout)
        self.assertEqual(rich["proof"]["state"], "checking")

    def test_edit_then_pass_is_ok(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        when, _ = self.run_tests(s)
        self.assertEqual(self.proof_rows(), [FINE.format(when)])
        self.verdict(0, FINE.format(when))
        self.assertEqual(self.object()[0]["state"], "ok")

    def test_the_tests_flag_says_the_proof_of_an_edit_with_no_run(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        out = " ".join(self.run_tabstop("status", "alpha", "--tests").stdout.split())
        self.assertIn("Tests not run since 1 file changed (f.py).", out)

    def test_the_tests_flag_and_all_say_the_passing_proof_and_its_time(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        when, _ = self.run_tests(s)
        for flags in (("--tests",), ("--all",)):
            out = " ".join(self.run_tabstop("status", "alpha", *flags).stdout.split())
            self.assertIn(f"Passed after the last edit at {when}.", out, flags)

    def test_pass_then_edit_is_stale(self):
        s = self.make()
        s.typed("go")
        when, _ = self.run_tests(s)
        self.edit(s)
        self.assertEqual(self.proof_rows(), [stale("f.py", when)])
        self.verdict(1, stale("f.py", when))

    def test_edit_then_fail_is_failed(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        when, _ = self.run_tests(s, ok=False)
        self.assertEqual(self.proof_rows(), [BAD.format(when)])
        self.verdict(1, BAD.format(when))

    def test_edit_fail_edit_pass_is_ok(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        self.run_tests(s, ok=False)
        self.edit(s)
        when, _ = self.run_tests(s)
        self.assertEqual(self.proof_rows(), [FINE.format(when)])
        self.verdict(0, FINE.format(when))

    def test_pass_edit_fail_is_failed(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        self.edit(s)
        when, _ = self.run_tests(s, ok=False)
        self.assertEqual(self.proof_rows(), [BAD.format(when)])
        self.verdict(1, BAD.format(when))

    def test_failed_only_then_edit_is_stale_no_pass(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s, ok=False)
        self.edit(s)
        line = stale("f.py", "")
        self.assertEqual(self.proof_rows(), [line])
        self.verdict(1, line)

    def test_no_edits_is_none(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        self.assertEqual(self.proof_rows(), [])
        self.verdict(0, NO_EDITS)
        self.assertEqual(self.object()[0]["state"], "none")

    def test_edits_without_a_run_are_unrun(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        self.edit(s, "g.py")
        line = stale("g.py, f.py", "")
        self.assertEqual(self.proof_rows(), [line])
        self.verdict(1, line)

    def test_an_unclear_run_proves_nothing(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        call(s, "pytest", "u1")
        result(s, "u1", "no flag, no summary", error=None)
        self.verdict(1, UNRUN)

    def test_more_than_three_files_say_more(self):
        s = self.make()
        s.typed("go")
        when, _ = self.run_tests(s)
        for name in ("a.py", "b.py", "c.py", "d.py"):
            self.edit(s, name)
        self.verdict(1, stale("d.py, c.py, b.py +1 more", when))
        data, _ = self.object()
        self.assertEqual(
            (data["files"], data["more"], data["edits_since_pass"]),
            (["d.py", "c.py", "b.py"], 1, 4),
        )

    def test_one_file_edited_twice_is_named_once(self):
        s = self.make()
        s.typed("go")
        when, _ = self.run_tests(s)
        self.edit(s)
        self.edit(s)
        self.verdict(1, stale("f.py", when))
        data, _ = self.object()
        self.assertEqual((data["files"], data["more"], data["edits_since_pass"]), (["f.py"], 0, 2))


class Timeline(Proof):
    def test_two_sessions_share_one_timeline(self):
        a, b = self.make("a"), self.make("b")
        a.typed("go")
        self.edit(a, "one.py")
        b.at = a.at
        when, _ = self.run_tests(b)
        a.at = b.at
        self.edit(a, "two.py")
        self.verdict(1, stale("two.py", when))

    def test_a_pass_in_another_session_covers_the_edit(self):
        a, b = self.make("a"), self.make("b")
        a.typed("go")
        self.edit(a)
        b.at = a.at
        when, _ = self.run_tests(b)
        self.verdict(0, FINE.format(when))

    def other_first(self, edit_name, run_name):
        a, b = self.make(edit_name), self.make(run_name)
        a.typed("go")
        self.edit(a)
        b.at = a.at
        when, _ = self.run_tests(b)
        self.verdict(0, FINE.format(when))

    def test_ingest_order_does_not_change_the_answer_a_first(self):
        self.other_first("a", "z")

    def test_ingest_order_does_not_change_the_answer_z_first(self):
        self.other_first("z", "a")

    def test_equal_instants_across_sessions_are_unproven(self):
        a, b = self.make("a", step=timedelta(0)), self.make("b", step=timedelta(0))
        a.typed("go")
        self.edit(a)
        when, _ = self.run_tests(b)
        self.verdict(1, stale("f.py", when))

    def test_equal_instants_in_one_session_follow_file_order(self):
        s = self.make(step=timedelta(0))
        s.typed("go")
        self.edit(s)
        when, _ = self.run_tests(s)
        self.verdict(0, FINE.format(when))

    def test_fractional_seconds_order_runs(self):
        s = self.make(step=timedelta(0))
        s.typed("go")
        s.at = RECENT.replace(microsecond=900000)
        self.edit(s)
        s.at = RECENT.replace(microsecond=100000)
        when, _ = self.run_tests(s)
        self.verdict(1, stale("f.py", when))

    def test_a_call_before_an_edit_at_the_same_instant_does_not_cover_it(self):
        s = self.make(step=timedelta(0))
        s.typed("go")
        call(s, "pytest -q", "late")
        when = at_time(iso_z(s.at))
        self.edit(s)
        self.verdict(1, UNRUN)
        result(s, "late", PYTEST_OK)
        self.verdict(1, stale("f.py", when))

    def tied_runs(self, first, second):
        a, b, c = self.make(first), self.make(second), self.make("e")
        c.typed("go")
        self.edit(c)
        a.at = b.at = c.at
        a.step = b.step = timedelta(0)
        a.at += timedelta(minutes=1)
        b.at = a.at
        passed = self.run_tests(a)
        failed = self.run_tests(b, ok=False)
        self.assertEqual(passed[1], failed[1])
        self.verdict(1, BAD.format(failed[0]))

    def test_tied_runs_with_mixed_results_are_failed_in_both_orders(self):
        self.tied_runs("a", "b")

    def test_tied_runs_with_mixed_results_are_failed_when_read_the_other_way(self):
        self.tied_runs("b", "a")

    def tied_passes(self, first, second):
        x, y = self.make(first, step=timedelta(0)), self.make(second, step=timedelta(0))
        x.typed("go")
        self.edit(x)
        y.at = x.at
        when, _ = self.run_tests(x)  # same session, later in the file: covers the edit
        self.run_tests(y)  # another session at the same instant: does not
        self.verdict(1, stale("f.py", when))

    def test_one_tied_pass_that_does_not_cover_leaves_the_edit_uncovered(self):
        self.tied_passes("a", "b")

    def test_one_tied_pass_that_does_not_cover_leaves_the_edit_uncovered_other_order(self):
        self.tied_passes("b", "a")

    def test_a_run_started_before_the_edit_does_not_cover_it(self):
        s = self.make()
        s.typed("go")
        call(s, "pytest -q", "late")
        when = at_time(iso_z(s.at))
        self.edit(s)
        result(s, "late", PYTEST_OK)
        self.verdict(1, stale("f.py", when))

    def test_a_run_in_another_project_does_not_count(self):
        a, b = self.make("a"), self.make("b", cwd="/work/beta")
        a.typed("go")
        self.edit(a)
        b.typed("go")
        b.at = a.at
        self.run_tests(b)
        self.verdict(1, UNRUN)
        self.verdict(0, NO_EDITS, "beta")


class Paths(Proof):
    def stale_for(self, path, tool="Edit", name="alpha"):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        s.tool_edit(tool, path)
        return self.object(name)[0]

    def stored(self):
        return self.db().execute("SELECT path, outside FROM work ORDER BY at").fetchall()

    def test_an_outside_path_is_never_stored(self):
        data = self.stale_for("/etc/hosts")
        self.assertEqual((data["state"], data["files"]), ("none", []))  # not counted
        self.assertNotIn("hosts", self.check("alpha").stdout)
        self.assertEqual([tuple(r) for r in self.stored()], [("", 1)])
        raw = b"".join(path.read_bytes() for path in self.dir.glob("cli.db*"))
        self.assertNotIn(b"/etc/hosts", raw)

    def test_relative_and_dotdot_paths_are_normalized(self):
        data = self.stale_for("/work/alpha/sub/../sub/x.py")
        self.assertEqual(data["files"], ["sub/x.py"])
        self.assertEqual([tuple(r) for r in self.stored()], [("sub/x.py", 0)])

    def test_a_dotdot_that_leaves_the_project_is_outside(self):
        data = self.stale_for("/work/alpha/../beta/y.py")
        self.assertEqual((data["state"], data["files"]), ("none", []))  # not counted
        self.assertEqual([tuple(r) for r in self.stored()], [("", 1)])

    def test_a_symlink_is_not_resolved(self):
        real = self.repo("real")
        (self.dir / "elsewhere").mkdir()
        make_link(real / "link", self.dir / "elsewhere")
        s = self.make("r", cwd=str(real))
        s.typed("go")
        s.tool_edit(path=str(real / "link" / "x.py"))
        self.run_tabstop("check", cwd=real)  # reads it; runs under /tmp are skipped, so add one
        db = self.db()
        owner, edited = db.execute("SELECT project, at FROM work").fetchone()
        before = iso(datetime.fromisoformat(edited.replace("Z", "+00:00")) - timedelta(minutes=1))
        db.execute(
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, source, "
            "cwd, root, seq, changed_seq, call_byte) VALUES (?, 'r', 'q1', 'e', ?, 'pytest -q', "
            "'passed', 't', ?, ?, 99, 99, 0)",
            (owner, before, str(real), str(real)),
        )
        out = self.run_tabstop("check", "--json", cwd=real)
        self.assertEqual(json.loads(out.stdout)["files"], ["link/x.py"])

    def test_invalid_path_input_is_an_edit_with_no_name(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        bad = {"type": "tool_use", "id": "b1", "name": "Edit", "input": {"file_path": 5}}
        missing = {"type": "tool_use", "id": "b2", "name": "Write", "input": {}}
        self.entry(s, "ev-bad", "editing", bad, missing)
        data = self.object()[0]
        self.assertEqual(
            (data["files"], data["unnamed_edits"], data["edits_since_pass"]), ([], 2, 2)
        )

    def test_names_go_through_printable_before_they_are_compared(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        self.edit(s, "a\nb.py")
        self.edit(s, "a b.py")
        data = self.object()[0]
        self.assertEqual(
            (data["files"], data["edits_since_pass"], data["more"]), (["a b.py"], 2, 0)
        )

    def test_a_notebook_and_a_write_are_named(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        self.edit(s, "n.ipynb", tool="NotebookEdit")
        self.edit(s, "new.py", tool="Write")
        self.assertEqual(self.object()[0]["files"], ["new.py", "n.ipynb"])

    def test_long_names_are_whole_without_escapes_and_the_card_line_has_one_row(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        for letter in "abc":
            self.edit(s, letter * 90 + "\x1b[31m.py")
        s.ai("done")
        data, _ = self.object()
        self.assertTrue(all(len(name) > 90 and "\x1b" not in name for name in data["files"]))
        lines = [x for x in self.context().splitlines() if x.startswith("! tests ")]
        self.assertEqual(len(lines), 1)
        self.assertNotIn("…", lines[0])

    def test_an_edit_with_no_stored_path_is_named_plainly(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        self.edit(s)
        self.run_tabstop("status", "alpha", "--all")
        db = self.db()
        db.execute("UPDATE work SET path = '', outside = 0")
        db.commit()
        self.assertEqual((self.object()[0]["files"], self.object()[0]["unnamed_edits"]), ([], 1))
        out = " ".join(self.check("alpha").stdout.split())
        self.assertIn("1 edit since the last passing run (its file name wasn't recorded)", out)
        self.assertNotIn("1 file changed", out)

    def test_many_path_less_edits_are_counted_not_collapsed_into_one_file(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        for _ in range(3):
            self.edit(s)
        self.run_tabstop("status", "alpha", "--all")
        db = self.db()
        db.execute("UPDATE work SET path = '', outside = 0")
        db.commit()
        data = self.object()[0]
        self.assertEqual((data["files"], data["unnamed_edits"], data["more"]), ([], 3, 0))
        out = " ".join(self.check("alpha").stdout.split())
        self.assertIn("3 edits since the last passing run (file names weren't recorded)", out)
        overview = json.loads(self.run_tabstop("--json").stdout)
        row = next(r for r in overview["projects"] if r["project"] == "alpha")
        self.assertNotIn("an edited file", json.dumps(row))

    def test_unnamed_edits_are_counted_after_a_failed_run_too(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        self.edit(s)
        self.run_tests(s, ok=False)
        self.run_tabstop("status", "alpha", "--all")
        db = self.db()
        db.execute("UPDATE work SET path = '', outside = 0")
        db.commit()
        data = self.object()[0]
        self.assertEqual(
            (data["state"], data["edits_since_pass"], data["unnamed_edits"]), ("failed", 1, 1)
        )

    def test_named_and_unnamed_edits_are_both_said(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        self.edit(s, "a.py")
        self.edit(s, "b.py")
        self.run_tabstop("status", "alpha", "--all")
        db = self.db()
        db.execute("UPDATE work SET path = '' WHERE path LIKE '%b.py'")
        db.commit()
        data = self.object()[0]
        self.assertEqual((data["files"], data["unnamed_edits"]), (["a.py"], 1))
        out = " ".join(self.check("alpha").stdout.split())
        self.assertIn(
            "tests not run since 1 file changed (a.py) and 1 edit whose file name wasn't recorded",
            out,
        )

    def test_a_malformed_edit_time_is_never_none(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        when, ran = self.run_tests(s)
        self.run_tabstop("status", "alpha", "--all")
        db = self.db()
        db.execute("UPDATE work SET at = 'not a time'")
        db.commit()
        self.verdict(1, stale("f.py", when))
        data = {
            "version": 1,
            "project": "alpha",
            "state": "stale",
            "passed_after_edit": False,
            "edits_since_pass": 1,
            "files": ["f.py"],
            "more": 0,
            "edited_at": None,
            "run_at": ran,
            "passed_at": ran,
            "covers": "claude-code-edits",
            "failed": [],
            "docs_edits": 0,
            "unnamed_edits": 0,
        }
        self.assertEqual(self.object(), (data, 1))

    def test_a_failed_edit_call_is_still_recorded(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        block = self.tool(7, "/work/alpha/f.py")
        self.entry(s, "ev-fail", "editing", block)
        result(s, "x7", "String to replace not found", error=True)
        self.assertEqual(self.object()[0]["files"], ["f.py"])

    def files_in_order(self, first, second):
        base = self.make("p")
        base.typed("go")
        self.run_tests(base)
        one, two = self.make(first, step=timedelta(0)), self.make(second, step=timedelta(0))
        one.at = two.at = base.at + timedelta(minutes=5)
        one.typed("go")
        one.tool_edit(path="/work/alpha/z.py")
        two.tool_edit(path="/work/alpha/a.py")
        self.assertEqual(self.object()[0]["files"], ["a.py", "z.py"])

    def test_malformed_edits_sort_last_by_name_and_edited_at_is_the_newest_valid(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        valid = self.edit(s, "m.py")
        self.edit(s, "b.py")
        self.edit(s, "a.py")
        self.run_tabstop("status", "alpha", "--all")
        db = self.db()
        db.execute("UPDATE work SET at = 'garbled' WHERE path IN ('a.py', 'b.py')")
        db.commit()
        data = self.object()[0]
        self.assertEqual(
            (data["files"], data["edited_at"], data["edits_since_pass"]),
            (["m.py", "a.py", "b.py"], valid, 3),
        )

    def test_tied_runs_with_different_stored_strings_show_one_time(self):
        a, b = self.make("a", step=timedelta(0)), self.make("b", step=timedelta(0))
        a.typed("go")
        self.edit(a)
        b.at = a.at + timedelta(minutes=1)
        a.at = b.at
        when, ran = self.run_tests(a)
        self.run_tests(b)
        self.run_tabstop("status", "alpha", "--all")
        db = self.db()
        stamp = db.execute("SELECT at FROM test_runs WHERE session = 'b'").fetchone()[0]
        moved = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(
            timezone(timedelta(hours=2))
        )
        db.execute("UPDATE test_runs SET at = ? WHERE session = 'b'", (moved.isoformat(),))
        db.commit()
        data = self.object()[0]
        self.assertEqual((data["run_at"], data["passed_at"]), (ran, ran))
        self.verdict(0, FINE.format(when))

    def test_files_are_ordered_by_name_not_by_session_position(self):
        self.files_in_order("a", "b")

    def test_files_are_ordered_by_name_whichever_session_is_read_first(self):
        self.files_in_order("b", "a")

    def test_the_edit_path_is_recorded(self):
        s = self.make()
        s.typed("go")
        self.edit(s, "a.py")
        self.edit(s, "n.ipynb", tool="NotebookEdit")
        self.run_tabstop("status", "alpha", "--all")
        self.assertEqual([tuple(r) for r in self.stored()], [("a.py", 0), ("n.ipynb", 0)])
        events = self.db().execute("SELECT event_ref FROM work").fetchall()
        self.assertTrue(all(r[0] for r in events))


class Privacy(Proof):
    def test_an_ignored_folder_has_no_edits(self):
        kept = self.make("a")
        kept.typed("go")
        self.run_tests(kept)
        kept.typed("next")  # with a folder ignored, a turn counts once it has ended
        secret = self.dir / "secret"
        secret.mkdir()
        other = self.make("b", cwd=str(secret))
        other.typed("go")
        other.tool_edit(path=str(secret / "key.py"))
        self.run_tabstop("ignore", str(secret))
        out = self.check("alpha")
        self.assertEqual(out.returncode, 0)
        self.assertTrue(out.stdout.startswith(NO_EDITS.format("alpha")), out.stdout)
        self.assertIn("The turn under way is not counted until it ends", out.stdout)
        out = self.check("secret")
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertNotIn("key.py", self.run_tabstop("status", "alpha", "--all").stdout)

    def test_ignoring_later_hides_stored_edits(self):
        secret = self.repo("later")
        s = self.make("b", cwd=str(secret))
        s.typed("go")
        s.tool_edit(path=str(secret / "key.py"))
        here = self.run_tabstop("check", cwd=secret)
        self.assertEqual(
            (here.returncode, here.stdout),
            (
                1,
                "later\ntests     not run since 1 file changed (key.py)\nstate     needs you\n\n"
                "Needs you\n1. Run the tests before saying the work is done.\n",
            ),
        )
        self.run_tabstop("ignore", str(secret))
        out = self.run_tabstop("check", cwd=secret)
        self.assertEqual((out.returncode, out.stdout), (2, ""))

    def test_erasing_a_run_removes_the_proof(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        self.ids += 1
        block = {"type": "tool_use", "id": "x1", "name": "Bash", "input": {"command": "pytest -q"}}
        self.entry(s, "ev-1", "running it", block)
        result(s, "x1", PYTEST_OK)
        self.assertEqual(self.check("alpha").returncode, 0)
        actions.erase(self.db(), "ev-1")
        self.verdict(1, UNRUN)

    def test_erasing_an_edit_removes_it(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        self.entry(s, "ev-2", "editing", self.tool(1, "/work/alpha/z.py"))
        self.assertEqual(self.check("alpha").returncode, 1)
        actions.erase(self.db(), "ev-2")
        self.verdict(0, NO_EDITS)

    def test_erasing_an_entry_removes_all_its_edits_for_good(self):
        s = self.make()
        s.typed("go")
        self.entry(
            s, "ev-3", "editing", self.tool(1, "/work/alpha/a.py"), self.tool(2, "/work/alpha/b.py")
        )
        two = (
            f"alpha\ntests     {stale('a.py, b.py', '')[6:]}\nstate     needs you\n\n"
            "Needs you\n1. Run the tests before saying the work is done.\n"
        )
        self.assertEqual(self.check("alpha").stdout, two)
        db = self.db()
        actions.erase(db, "ev-3")
        self.verdict(0, NO_EDITS)
        db.execute("DELETE FROM sources")
        db.commit()
        self.verdict(0, NO_EDITS)
        reader.rebuild(db, self.root, force=True)
        self.verdict(0, NO_EDITS)

    def test_erase_falls_back_to_the_ref_prefix_for_old_rows(self):
        s = self.make()
        s.typed("go")
        self.entry(s, "ev-4", "editing", self.tool(1, "/work/alpha/a.py"))
        self.check("alpha")
        db = self.db()
        db.execute("UPDATE work SET event_ref = '', path = ''")
        db.commit()
        actions.erase(db, "ev-4")
        self.verdict(0, NO_EDITS)

    def test_narrowing_the_scope_hides_edits(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        self.assertEqual(self.check("alpha").returncode, 1)
        db = self.db()
        scope.remove_scope(db, None)
        scope.add_scope(db, "/work/beta")
        db.commit()
        out = self.check("alpha")
        self.assertEqual((out.returncode, out.stdout), (2, ""))

    def test_a_refused_snapshot_exits_two(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        self.run_tabstop("status", "alpha", "--all")  # so the patched snapshot is the check's own
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(os.environ, self.env),
            mock.patch.object(sys, "argv", ["tabstop", "check", "alpha"]),
            mock.patch("tabstop.core.readctx.read_surface", return_value=None),
            redirect_stdout(out),
            mock.patch.object(sys, "stderr", err),
            self.assertRaises(SystemExit) as stop,
        ):
            cli_main.main()
        self.assertEqual((stop.exception.code, out.getvalue()), (2, ""))
        self.assertIn("Something changed", err.getvalue())

    def test_forgetting_a_note_leaves_edits_and_runs(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        s.ai("tabstop decided: keep it simple, because small")
        before = self.check("alpha").stdout
        self.assertNotEqual(before, "")
        ref = self.db().execute("SELECT ref FROM notes").fetchone()[0]
        self.assertEqual(self.run_tabstop("forget", ref, stdin="y\n").returncode, 0)
        self.assertEqual(self.check("alpha").stdout, before)

    def test_the_first_check_ingests_exactly_what_status_does(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        self.run_tests(s, ok=False)
        twin = self.dir / "twin.db"
        twin.write_bytes(self.db_path.read_bytes())  # both stores are the empty seed, nothing read
        self.assertEqual(self.check("alpha").returncode, 1)
        saved = self.env
        self.env = {**self.env, "TABSTOP_DB": str(twin)}
        self.run_tabstop("status", "alpha", "--all")
        self.env = saved

        self.assertEqual(self.snapshot(self.db_path), self.snapshot(twin))

    # Each field two runs over the same input may differ in, and why. Nothing else is masked.
    NONDETERMINISTIC: ClassVar[dict] = {
        ("sources", "read_at"): "the wall-clock time the transcript was read",
        ("events_search_data", "*"): "FTS shadow table: page layout depends on insertion timing",
        ("events_search_idx", "*"): "FTS shadow table: segment layout depends on insertion timing",
        (
            "events_search_docsize",
            "*",
        ): "FTS shadow table: derived from event_rows, which is compared",
        ("events_search_config", "*"): "FTS shadow table: constant, derived from the schema",
    }

    def snapshot(self, path):
        """Every table, the meta keys (all of them), the schema objects and the pragmas."""
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        skipped = {table for (table, column) in self.NONDETERMINISTIC if column == "*"}
        masked = {pair for pair in self.NONDETERMINISTIC if pair[1] != "*"}
        found = {
            "user_version": db.execute("PRAGMA user_version").fetchone()[0],
            "application_id": db.execute("PRAGMA application_id").fetchone()[0],
            "journal_mode": db.execute("PRAGMA journal_mode").fetchone()[0],
            "objects": sorted(
                db.execute("SELECT type, name, tbl_name, sql FROM sqlite_master"), key=repr
            ),
        }
        names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        for name in sorted(set(names) - skipped):
            columns = [
                r[1] for r in db.execute(f"PRAGMA table_info({name})") if (name, r[1]) not in masked
            ]
            rows = db.execute(f"SELECT {','.join(columns)} FROM {name}").fetchall()
            if name == "meta":  # store_id is a random number each store draws once
                rows = [(k, "drawn" if k == "store_id" else v) for k, v in rows]
            found[name] = sorted(rows, key=repr)
        return found

    def test_a_second_check_writes_nothing(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        self.run_tests(s, ok=False)
        self.run_tabstop(
            "status", "alpha", "--all"
        )  # the store is read and settled before the baseline
        db = self.db()
        tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        snapshot = {
            t: db.execute(f"SELECT * FROM {t}").fetchall()
            for t in sorted(tables)
            if not t.startswith(("events_search", "sqlite_"))
        }
        meta_before = db.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(self.check("alpha").returncode, 1)
        self.assertEqual(self.check("alpha", "--json").returncode, 1)
        again = self.db()
        for table, rows in snapshot.items():
            self.assertEqual(again.execute(f"SELECT * FROM {table}").fetchall(), rows, table)
        self.assertEqual(again.execute("PRAGMA user_version").fetchone()[0], meta_before)


class Codex(Proof):
    def test_a_codex_only_project_is_none_with_the_scope_wording(self):
        home = cf.make_home(self.dir)
        self.env["TABSTOP_CODEX_HOME"] = str(home)
        cf.standard(home, 1, "/work/alpha")
        with mock.patch.dict(os.environ, self.env):
            codex.register_home(self.db(), str(home))
        self.verdict(0, NO_EDITS)
        data, code = self.object()
        self.assertEqual((data["state"], data["covers"], code), ("none", "claude-code-edits", 0))
        self.assertEqual(self.proof_rows(), [])


class Json(Proof):
    def expect(self, **fields):
        base = {
            "version": 1,
            "project": "alpha",
            "state": "none",
            "passed_after_edit": False,
            "edits_since_pass": 0,
            "files": [],
            "more": 0,
            "edited_at": None,
            "run_at": None,
            "passed_at": None,
            "covers": "claude-code-edits",
            "failed": [],
            "docs_edits": 0,
            "unnamed_edits": 0,
        }
        return {**base, **fields}

    def test_none(self):
        s = self.make()
        s.typed("go")
        self.assertEqual(self.object(), (self.expect(), 0))

    def test_ok(self):
        s = self.make()
        s.typed("go")
        edited = self.edit(s)
        _, ran = self.run_tests(s)
        want = self.expect(
            state="ok", passed_after_edit=True, edited_at=edited, run_at=ran, passed_at=ran
        )
        self.assertEqual(self.object(), (want, 0))

    def test_failed(self):
        s = self.make()
        s.typed("go")
        edited = self.edit(s)
        _, ran = self.run_tests(s, ok=False)
        want = self.expect(
            state="failed", edits_since_pass=1, edited_at=edited, run_at=ran, failed=["a"]
        )
        self.assertEqual(self.object(), (want, 1))

    def test_stale(self):
        s = self.make()
        s.typed("go")
        _, ran = self.run_tests(s)
        edited = self.edit(s)
        want = self.expect(
            state="stale",
            edits_since_pass=1,
            files=["f.py"],
            edited_at=edited,
            run_at=ran,
            passed_at=ran,
        )
        self.assertEqual(self.object(), (want, 1))

    def test_unrun(self):
        s = self.make()
        s.typed("go")
        edited = self.edit(s)
        want = self.expect(state="unrun", edits_since_pass=1, edited_at=edited)
        self.assertEqual(self.object(), (want, 1))

    def test_status_json_carries_the_proof(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        out = json.loads(self.run_tabstop("status", "alpha", "--json", "--rich").stdout)
        want = {k: v for k, v in self.object()[0].items() if k not in ("version", "project")}
        self.assertEqual(out["proof"], want)


class CheckCommand(Proof):
    def test_check_on_an_unknown_project_is_an_error(self):
        out = self.check("zebra")
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertIn("zebra", out.stderr)
        self.assertEqual(self.check("zebra", "--json").returncode, 2)

    def test_check_errors_exit_two(self):
        out = self.run_tabstop("check", cwd=self.dir)
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertIn("not a Tabstop project", out.stderr)
        self.assertEqual(self.check("--bogus").returncode, 2)
        for cwd in ("/one/api", "/two/api"):
            self.make(cwd.strip("/").replace("/", "-"), cwd=cwd).typed("go")
        out = self.check("api")
        self.assertEqual((out.returncode, out.stdout), (2, ""))

    def test_check_help_says_its_exits_and_its_scope(self):
        self.assertIn("check", help.COMMANDS)
        out = self.run_tabstop("check", "--help")
        self.assertEqual(out.returncode, 0)
        for words in ("Exits 0", "Claude Code", "evidence, not proof", "Codex"):
            self.assertIn(words, " ".join(out.stdout.split()))
        self.assertIn("check", self.run_tabstop("--help").stdout)


class OperationalErrors(Proof):
    """An error is exit 2, never the 1 that means unproven."""

    def run_main(self, *patches):
        s = self.make()
        s.typed("go")
        self.edit(s)
        self.run_tabstop("status", "alpha", "--all")
        err = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, self.env))
            stack.enter_context(mock.patch.object(sys, "argv", ["tabstop", "check", "alpha"]))
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(mock.patch.object(sys, "stderr", err))
            out = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            with self.assertRaises(SystemExit) as stop:
                cli_main.main()
        self.assertEqual((stop.exception.code, out.getvalue()), (2, ""))

    def test_a_sqlite_error_in_the_check_exits_two(self):
        self.run_main(
            mock.patch(
                "tabstop.cli.commands.check.check", side_effect=sqlite3.OperationalError("locked")
            )
        )

    def test_a_store_that_cannot_be_opened_exits_two(self):
        self.run_main(
            mock.patch("tabstop.store.connection.connect", side_effect=sqlite3.OperationalError)
        )

    def test_a_failing_pre_read_exits_two(self):
        self.run_main(mock.patch("tabstop.store.reader.read_all", side_effect=OSError("disk")))

    def test_a_newer_store_exits_two(self):
        s = self.make()
        s.typed("go")
        self.edit(s)
        self.run_tabstop("status", "alpha", "--all")
        raw = sqlite3.connect(self.db_path)
        raw.execute("PRAGMA user_version = 99")
        raw.close()
        out = self.check("alpha")
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertIn("schema 99", out.stderr)


class AProjectNamedCheck(Proof):
    def test_another_command_about_it_exits_two_on_an_error(self):
        s = self.make("c", cwd="/work/check")
        s.typed("go")
        self.run_tabstop("status", "check", "--all")
        err = io.StringIO()
        with (
            mock.patch.dict(os.environ, self.env),
            mock.patch.object(sys, "argv", ["tabstop", "status", "check"]),
            mock.patch("tabstop.store.reader.read_all", side_effect=OSError("disk")),
            mock.patch.object(sys, "stderr", err),
            self.assertRaises(SystemExit) as stop,
        ):
            cli_main.main()
        self.assertEqual(stop.exception.code, 2)


class Off(Proof):
    seeded = False

    def test_check_when_tabstop_is_off_is_an_error(self):
        out = self.check("alpha")
        self.assertEqual((out.returncode, out.stdout), (2, ""))
        self.assertIn("Tabstop is off", out.stderr)


class Schema(Proof):
    """Migration tests start from tests/fixtures/schema10.db, a store the base commit's own
    `connection.connect` made (user_version 10, no schema-11 column or index)."""

    FIXTURE = Path(__file__).resolve().parent / "fixtures" / "schema10.db"

    def old_store(self, step=timedelta(minutes=1)):
        """Put an edit and a pass, as today's code stores them, into a genuine schema-10 store."""
        s = self.make(step=step)
        s.typed("go")
        self.edit(s)
        self.run_tests(s)
        self.run_tabstop("status", "alpha", "--all")
        current = self.db()
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self.db_path}{suffix}").unlink(missing_ok=True)
        self.db_path.write_bytes(self.FIXTURE.read_bytes())
        old = sqlite3.connect(self.db_path)
        self.assertEqual(old.execute("PRAGMA user_version").fetchone()[0], 10)
        for table in ("work", "test_runs", "project_paths", "folders", "read_scope"):
            have = [r[1] for r in old.execute(f"PRAGMA table_info({table})")]
            marks = ",".join("?" * len(have))
            rows = current.execute(f"SELECT {','.join(have)} FROM {table}").fetchall()
            old.executemany(f"INSERT INTO {table} ({','.join(have)}) VALUES ({marks})", rows)
        old.commit()
        old.close()

    def version(self, db):
        return db.execute("PRAGMA user_version").fetchone()[0]

    def test_the_fixture_is_a_genuine_schema_ten_store(self):
        raw = sqlite3.connect(self.FIXTURE)
        self.addCleanup(raw.close)
        self.assertEqual(raw.execute("PRAGMA user_version").fetchone()[0], 10)
        columns = [r[1] for r in raw.execute("PRAGMA table_info(work)")]
        self.assertNotIn("path", columns)

    def test_schema_eleven_upgrades_in_place_and_repeats(self):
        self.old_store()
        for _ in range(2):
            db = connection.connect(self.db_path)
            self.addCleanup(db.close)
            self.assertEqual(self.version(db), SCHEMA_VERSION)
            rows = [tuple(r) for r in db.execute("SELECT path, outside, event_ref FROM work")]
            self.assertEqual(rows, [("", 0, "")])
            self.assertIsNone(db.execute("SELECT call_byte FROM test_runs").fetchone()[0])

    def test_old_rows_are_conservative_until_a_rebuild(self):
        self.old_store(step=timedelta(0))  # edit and pass at one instant, in file order
        self.assertEqual(self.check("alpha").returncode, 1)
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        reader.rebuild(db, self.root)
        self.assertEqual(self.check("alpha").returncode, 0)

    def test_an_interrupted_upgrade_rolls_back(self):
        self.old_store()
        with (
            mock.patch("tabstop.store.migrations.create_time_indexes", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            connection.connect(self.db_path)
        raw = sqlite3.connect(self.db_path)
        self.addCleanup(raw.close)
        self.assertEqual(self.version(raw), 10)
        columns = [r[1] for r in raw.execute("PRAGMA table_info(work)")]
        self.assertNotIn("path", columns)
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.assertEqual(self.version(db), SCHEMA_VERSION)

    def test_an_ordinary_reread_leaves_old_rows_blank_and_a_rebuild_fills_them(self):
        self.old_store()
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        db.execute("DELETE FROM sources")
        db.commit()
        self.check("alpha")
        self.assertEqual(db.execute("SELECT path FROM work").fetchone()[0], "")
        reader.rebuild(db, self.root)
        self.assertEqual(db.execute("SELECT path FROM work").fetchone()[0], "f.py")

    def test_a_rebuild_refuses_a_missing_transcript_and_a_forced_one_loses_the_rows(self):
        self.old_store()
        self.check("alpha")  # reads the transcripts, so the store knows its sources
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        for transcript in self.root.rglob("*.jsonl"):
            transcript.unlink()
        with self.assertRaises(Exception):  # noqa: B017 -- the refusal's type is not under test
            reader.rebuild(db, self.root)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM work").fetchone()[0], 1)
        reader.rebuild(db, self.root, force=True)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM work").fetchone()[0], 0)


class Cost(Proof):
    def plan(self, db, sql):
        return " ".join(r[3] for r in db.execute("EXPLAIN QUERY PLAN " + sql))

    def test_the_proof_queries_are_indexed(self):
        from tabstop.core import proof, testruns

        s = self.make()
        s.typed("go")
        self.run_tests(s)
        self.edit(s)
        self.run_tabstop("status", "alpha", "--all")
        db = self.db()
        owner = db.execute("SELECT project FROM work LIMIT 1").fetchone()[0]
        testruns.allow_folders(db)
        seen = []
        db.set_trace_callback(seen.append)
        proof.read(db, owner)
        db.set_trace_callback(None)
        queries = [q for q in seen if q.lstrip().upper().startswith(("SELECT", "WITH"))]
        self.assertTrue(
            any("work" in q for q in queries) and any("test_runs" in q for q in queries)
        )
        for query in queries:
            plan = self.plan(db, query)
            self.assertNotRegex(plan, r"SCAN (work|test_runs)\b", query)
        joined = " ".join(self.plan(db, q) for q in queries)
        self.assertIn("work_time", joined)
        self.assertIn("tests_time", joined)

    def test_tied_rows_are_decided_inside_the_deadline(self):
        from tabstop.core import proof, testruns
        from tabstop.hooks import guard

        s = self.make()
        s.typed("go")
        self.edit(s)
        self.run_tabstop("status", "alpha", "--all")
        db = self.db()
        owner = db.execute("SELECT project FROM work LIMIT 1").fetchone()[0]
        instant = "2026-11-01T10:00:00Z"
        edit = (
            "INSERT INTO work (session, ref, turn, project, cwd, at, byte, seq, path) "
            "VALUES ('x', ?, 1, ?, '/work/alpha', ?, ?, 0, ?)"
        )
        run = (
            "INSERT INTO test_runs (project, session, ref, event_ref, at, command, result, source, "
            "cwd, root, seq, changed_seq, call_byte) VALUES "
            "(?, 'x', ?, 'e', ?, 'pytest', 'passed', 't', '/work/alpha', '/work/alpha', 0, 0, "
            "1000000000)"
        )
        db.execute("BEGIN")
        db.executemany(edit, [(f"t:{n}", owner, instant, n, f"t{n}.py") for n in range(3000)])
        db.executemany(run, [(owner, f"r:{n}", instant) for n in range(3000)])
        db.execute("COMMIT")
        testruns.allow_folders(db)
        guard.limit_queries(db, time.monotonic() + 0.15)
        seen = []
        db.set_trace_callback(seen.append)
        began = time.monotonic()
        with contextlib.suppress(
            sqlite3.OperationalError
        ):  # past its deadline: the line is dropped
            proof.read(db, owner)
        self.assertLess(time.monotonic() - began, 0.6)
        db.set_trace_callback(None)
        tied = [q for q in seen if "GROUP BY" in q and "julianday(at) = " in q]
        self.assertTrue(tied)
        self.assertTrue(all("EXISTS" in q for q in tied), "the tie is decided in SQL, not Python")

    def test_a_large_store_stays_inside_the_budget(self):
        s = self.make("s1")
        s.typed("go")
        self.run_tests(s)
        self.edit(s)
        s.ai("done")
        self.run_tabstop("status", "alpha", "--all")
        db = self.db()
        owner = db.execute("SELECT project FROM work LIMIT 1").fetchone()[0]
        sql = (
            "INSERT INTO work (session, ref, turn, project, cwd, at, byte, seq, path, hidden) "
            "VALUES ('big', ?, 1, ?, ?, '2999-01-01T00:00:00Z', ?, ?, ?, ?)"
        )
        db.execute("BEGIN")
        for kind, folder, hidden in (
            ("v", "/work/alpha", 0),
            ("h", "/work/alpha", 1),
            ("u", "/elsewhere", 0),
        ):
            rows = [
                (f"{kind}:{n}", owner, folder, n, n, f"{kind}{n}.py", hidden) for n in range(50000)
            ]
            db.executemany(sql, rows)
        db.execute("COMMIT")
        work = self.measured_hook()
        # The yardstick is one grouped pass over the same 150,000 rows on the same store, the kind
        # of query the proof makes, counted in SQLite steps, so machine load moves neither side.
        # The hook may make a few such passes in SQL, never one query per edit or per file.
        db.set_progress_handler(lambda: self.tick("scan"), STEP)
        self.steps["scan"] = 0
        db.execute(
            "SELECT path, MAX(julianday(at)), COUNT(*) FROM work WHERE project = ? AND hidden = 0 "
            "GROUP BY path",
            (owner,),
        ).fetchall()
        db.set_progress_handler(None, 0)
        self.assertIn("! tests ", work["text"])
        self.assertIn("and 49999 more", work["text"])
        self.assertLess(work["steps"], SCANS * self.steps["scan"], work)
        self.assertLess(work["statements"], STATEMENTS, work)

    def tick(self, key: str) -> int:
        self.steps[key] = self.steps.get(key, 0) + 1
        return 0

    def measured_hook(self) -> dict:
        """Run the session hook in process with every query counted: SQLite steps (in blocks of
        STEP instructions) and statements. Counting replaces the hook's deadline, so a loaded
        machine changes neither the counts nor the card."""
        self.steps = {"hook": 0}
        statements = []

        def counted(db, _hard):
            db.set_progress_handler(lambda: self.tick("hook"), STEP)
            db.set_trace_callback(statements.append)

        with mock.patch.object(hooks_session, "limit_queries", counted):
            text = self.in_process(hooks_session.hook, {"cwd": "/work/alpha", "session_id": "big"})
        return {"text": text, "steps": self.steps["hook"], "statements": len(statements)}


STEP = 1000  # SQLite instructions per progress tick
SCANS = 10  # the hook's SQL work on a big store, in grouped passes (5.5 today)
STATEMENTS = 150  # a fixed number of queries (68 today), never one per edit or per file


class Hooks(Proof):
    def start(self, session="s1"):
        path = str(self.root / "proj" / f"{session}.jsonl")
        return {"cwd": "/work/alpha", "session_id": session, "transcript_path": path}

    def prompt(self, data):
        out = self.run_tabstop("prompt", stdin=json.dumps(data))
        self.assertEqual(out.returncode, 0, out.stderr)
        if not out.stdout:
            return ""
        return json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]

    def lines(self, text):
        return [line for line in text.splitlines() if line.startswith("! tests ")]

    def begun(self, name="s1"):
        s = self.make(name)
        s.typed("go")
        s.ai("started")
        data = self.start(name)
        self.context(json.dumps(data))
        return s, data

    def test_session_start_card_says_what_is_untested(self):
        s = self.make("s1")
        s.typed("go")
        when, _ = self.run_tests(s)
        self.edit(s)
        s.ai("done")
        got = self.lines(self.context(json.dumps(self.start())))
        self.assertEqual(got, [card("f.py", when)])

    def test_a_proven_or_unrun_project_adds_no_line_to_the_card(self):
        s = self.make("s1")
        s.typed("go")
        self.edit(s)
        s.ai("unrun")
        self.assertEqual(self.lines(self.context()), [])
        self.run_tests(s)
        s.ai("passed_after_edit")
        self.assertEqual(self.lines(self.context()), [])

    def test_delta_says_a_new_edit_once(self):
        s, data = self.begun()
        s.typed("next")
        when, _ = self.run_tests(s)
        self.edit(s)
        s.ai("edited")
        self.assertEqual(self.lines(self.prompt(data)), [card("f.py", when)])
        self.assertEqual(self.lines(self.prompt(data)), [])

    def test_delta_says_a_failure_once_and_a_pass_never(self):
        s, data = self.begun()
        s.typed("next")
        self.edit(s)
        s.ai("edited")
        self.prompt(data)
        s.typed("again")
        when, _ = self.run_tests(s, ok=False)
        s.ai("ran")
        want = f"! tests failed at {when} in a. Run the tests again before saying it is done."
        self.assertEqual(self.lines(self.prompt(data)), [want])
        self.assertEqual(self.prompt(data), "")
        s.typed("again")
        self.run_tests(s)
        s.ai("fixed")
        self.assertEqual(self.lines(self.prompt(data)), [])

    def test_a_settled_failure_notifies_in_a_later_prompt(self):
        s, data = self.begun()
        s.typed("next")
        self.edit(s)
        call(s, "pytest -q", "slow")
        s.ai("running")
        self.assertEqual(self.lines(self.prompt(data)), [])  # edits and a pending call: unrun
        s.typed("wait")
        result(s, "slow", PYTEST_BAD, error=True)
        s.ai("saw it")
        later = self.lines(self.prompt(data))
        self.assertEqual(len(later), 1)
        self.assertIn("! tests failed at", later[0])
        self.assertEqual(self.prompt(data), "")

    def stale_then_told(self):
        """A session that edited after its one pass, and has been told so once."""
        s, data = self.begun()
        s.typed("next")
        _, passed = self.run_tests(s)
        self.edit(s)
        s.ai("edited")
        self.assertEqual(len(self.lines(self.prompt(data))), 1)
        s.typed("again")
        s.ai("more")
        return s, data, datetime.fromisoformat(passed.replace("Z", "+00:00"))

    def test_a_late_edit_with_a_malformed_time_notifies(self):
        _, data, _ = self.stale_then_told()
        late = self.make("late")
        late.typed("go")
        block = self.tool(5, "/work/alpha/late.py")
        late._append(
            {
                "type": "assistant",
                "timestamp": "garbage",
                "message": {"role": "assistant", "content": [block]},
            }
        )
        self.assertEqual(len(self.lines(self.prompt(data))), 1)

    def test_a_late_run_that_leaves_the_state_stale_is_silent(self):
        _, data, passed = self.stale_then_told()
        late = self.make("late", at=passed + timedelta(seconds=5), step=timedelta(seconds=5))
        late.typed("go")
        self.run_tests(late, ok=False)  # after the pass, before the edit: still stale
        self.assertEqual(self.lines(self.prompt(data)), [])

    def test_a_corrected_run_that_leaves_the_state_stale_is_silent(self):
        s, data, _ = self.stale_then_told()
        db = self.db()
        db.execute("UPDATE meta SET value = value + 1 WHERE key = 'seq'")
        db.execute("UPDATE test_runs SET result = 'failed'")  # the pass before the edit now fails
        db.commit()
        s.typed("again")
        s.ai("more")
        self.assertEqual(self.lines(self.prompt(data)), [])

    def test_a_late_edit_older_than_the_pass_does_not_notify(self):
        s, data = self.begun()
        s.typed("next")
        self.edit(s)
        _, passed = self.run_tests(s)
        s.ai("passed")
        self.assertEqual(self.lines(self.prompt(data)), [])
        late = self.make(
            "late", at=datetime.fromisoformat(passed.replace("Z", "+00:00")) - timedelta(minutes=30)
        )
        late.typed("go")
        self.edit(late, "old.py")
        s.typed("again")
        s.ai("more")
        self.assertEqual(self.lines(self.prompt(data)), [])

    def test_a_corrected_result_notifies(self):
        s, data = self.begun()
        s.typed("next")
        self.edit(s)
        self.run_tests(s)
        s.ai("passed")
        self.assertEqual(self.lines(self.prompt(data)), [])
        db = self.db()
        before = db.execute("SELECT changed_seq FROM test_runs").fetchone()[0]
        db.execute("UPDATE meta SET value = value + 1 WHERE key = 'seq'")  # what a settle does
        db.execute("UPDATE test_runs SET result = 'failed'")  # the trigger advances changed_seq
        db.commit()
        self.assertGreater(db.execute("SELECT changed_seq FROM test_runs").fetchone()[0], before)
        s.typed("again")
        s.ai("anything")
        got = self.lines(self.prompt(data))
        self.assertEqual(len(got), 1)
        self.assertIn("! tests failed at", got[0])

    @contextlib.contextmanager
    def proof_cannot_import(self):
        """`from tabstop.core import proof` finds the loaded attribute first, so hide that too."""
        from tabstop import core

        kept = core.proof
        del core.proof
        try:
            with mock.patch.dict(sys.modules, {"tabstop.core.proof": None}):
                yield
        finally:
            core.proof = kept

    def failures(self):
        return {
            "import": self.proof_cannot_import(),
            "read": mock.patch("tabstop.core.proof.read", side_effect=RuntimeError("boom")),
            "locked": mock.patch(
                "tabstop.core.proof.read", side_effect=sqlite3.OperationalError("locked")
            ),
            "render": mock.patch("tabstop.core.proof.card_line", side_effect=ValueError("form")),
        }

    def crowd(self):
        """Give alpha 150,000 edits no test covers, so a proof query has real work to do."""
        db = self.db()
        owner = db.execute("SELECT project FROM work LIMIT 1").fetchone()[0]
        sql = (
            "INSERT INTO work (session, ref, turn, project, cwd, at, byte, seq, path) "
            "VALUES ('big', ?, 1, ?, '/work/alpha', ?, ?, 0, ?)"
        )
        passed = db.execute("SELECT MAX(at) FROM test_runs").fetchone()[0]
        just_after = iso(
            datetime.fromisoformat(passed.replace("Z", "+00:00")) + timedelta(seconds=1)
        )
        db.execute("BEGIN")
        db.executemany(sql, [(f"v:{n}", owner, just_after, n, f"v{n}.py") for n in range(150000)])
        db.execute("COMMIT")

    def real_deadline(self):
        """The proof read, run under the hooks' real `limit_queries` with a budget of 0.1 ms."""
        from tabstop.core import proof
        from tabstop.hooks import guard

        real = proof.read

        def tight(db, *args, **kwargs):
            guard.limit_queries(db, time.monotonic() + 0.0001)
            try:
                return real(db, *args, **kwargs)
            finally:
                db.set_progress_handler(None, 0)
                db.execute("PRAGMA busy_timeout = 5000")

        return mock.patch("tabstop.core.proof.read", side_effect=tight)

    def test_a_proof_query_past_the_real_deadline_keeps_the_session_context(self):
        s = self.make("s1")
        s.typed("go")
        s.ai("started\n\ntabstop decided: keep going, because it works")
        self.run_tests(s)
        self.edit(s)
        s.ai("edited")
        self.run_tabstop("status", "alpha", "--all")
        self.crowd()
        whole = self.in_process(hooks_session.hook, self.start("base"))
        self.assertIn("! tests ", whole)
        with self.real_deadline():
            text = self.in_process(hooks_session.hook, self.start("s8"))
        self.assertIn("keep going", text)
        self.assertNotIn("! tests ", text)

    def test_a_proof_query_past_the_real_deadline_keeps_the_prompt_context(self):
        base, data = self.begun("base")
        base.typed("next")
        self.run_tests(base)
        self.edit(base)
        base.ai("edited")
        s, mine = self.begun("m1")
        FakeSession(self.root, "o1", cwd="/work/alpha", at=s.at).ai("tabstop decided: use json 1")
        s.typed("next")
        self.run_tests(s)
        self.edit(s)
        s.ai("edited")
        self.run_tabstop("status", "alpha", "--all")
        self.crowd()
        with (
            mock.patch.object(hooks_prompt, "PROMPT_HARD_SECONDS", 600),
            mock.patch.object(hooks_prompt, "PROMPT_SECONDS", 600),
        ):  # the baseline is the whole answer on a slow machine, so it waits as long as it needs
            self.assertIn("! tests ", self.in_process(hooks_prompt.prompt, data))
        with self.real_deadline():
            text = self.in_process(hooks_prompt.prompt, mine)
        self.assertIn("use json 1", text)
        self.assertNotIn("! tests ", text)

    def test_a_failing_proof_keeps_the_rest_of_the_session_context(self):
        s = self.make("s1")
        s.typed("go")
        s.ai("started\n\ntabstop decided: keep going, because it works")
        self.run_tests(s)
        self.edit(s)
        s.ai("edited")
        self.run_tabstop("status", "alpha", "--all")
        whole = self.in_process(hooks_session.hook, self.start("base"))
        self.assertIn("! tests ", whole)
        self.assertIn("keep going", whole)
        for name, broken in self.failures().items():
            with self.subTest(name), broken:
                text = self.in_process(hooks_session.hook, self.start("s7"))
                self.assertIn("keep going", text)
                self.assertNotIn("! tests ", text)

    def test_a_failing_proof_keeps_the_rest_of_the_prompt_context(self):
        base, data = self.begun("base")
        FakeSession(self.root, "o0", cwd="/work/alpha", at=base.at).ai(
            "tabstop decided: use json 0"
        )
        base.typed("next")
        self.run_tests(base)
        self.edit(base)
        base.ai("edited")
        self.assertIn("! tests ", self.prompt(data))
        for number, (name, broken) in enumerate(self.failures().items(), 1):
            with self.subTest(name):
                s, data = self.begun(f"m{number}")
                other = FakeSession(self.root, f"o{number}", cwd="/work/alpha", at=s.at)
                other.ai(f"tabstop decided: use json {number}")
                s.typed("next")
                self.run_tests(s)
                self.edit(s)
                s.ai("edited")
                self.run_tabstop("status", "alpha", "--all")
                with broken:
                    text = self.in_process(hooks_prompt.prompt, data)
                self.assertIn(f"use json {number}", text)
                self.assertNotIn("! tests ", text)

    def test_a_stale_proof_adds_no_hook_imports(self):
        s, data = self.begun()
        s.typed("next")
        self.run_tests(s)
        self.edit(s)
        s.ai("edited")
        self.run_tabstop("status", "alpha", "--all")  # the hook itself reads only its own session
        code = (
            CHILD.replace("SCRIPT", repr(str(ROOT / "tabstop.py")))
            .replace("HEAVY", repr(list(HEAVY)))
            .replace("'hook'", "'prompt'")
            .replace("{'cwd': '/work/alpha', 'session_id': 'q'}", repr(data))
        )
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, env=self.env, timeout=60
        )
        self.assertIn("! tests ", out.stdout)
        self.assertEqual(json.loads(re.search(r"@@(.*)$", out.stderr).group(1)), [])


DOCS_FINE = "passed after the last code edit at {}, only docs changed since"
DOCS_ONLY = (
    "Only docs were edited in {0}, so no test run is needed.\n\nTo see it, run tabstop status {0}."
)


class DocsEdits(Proof):
    """The maintainer's rule (2026-11-25): an edit to a file ending in a documentation ending never
    needs a test run; edits to it still count as edits."""

    def docs_verdict(self, project="alpha"):
        out = self.check(project)
        quiet = re.sub(
            r"(Reading your Claude Code transcripts on this computer for the first time\."
            r"|Read \d+ transcripts?\.)\n?",
            "",
            out.stderr,
        )
        want = DOCS_ONLY.format(project) + "\n"
        self.assertEqual((out.returncode, out.stdout, quiet), (0, want, ""))

    def no_warning(self):
        """Neither status nor the overview raises a "!" for the project."""
        for out in (self.run_tabstop("status", "alpha", "--all").stdout, self.run_tabstop().stdout):
            self.assertNotIn("needs you", out)
            self.assertFalse([x for x in out.splitlines() if re.match(r"^ *! ", x)], out)

    def test_a_docs_edit_after_a_pass_needs_no_run(self):
        s = self.make()
        s.typed("go")
        edited = self.edit(s)
        when, ran = self.run_tests(s)
        self.edit(s, "README.md", tool="Write")
        self.assertEqual(self.proof_rows(), [DOCS_FINE.format(when)])
        self.verdict(0, DOCS_FINE.format(when))
        self.no_warning()
        want = {
            "state": "ok",
            "passed_after_edit": True,
            "edits_since_pass": 0,
            "files": [],
            "docs_edits": 1,
        }
        found, code = self.object()
        self.assertEqual(({k: found[k] for k in want}, code), (want, 0))
        self.assertEqual((found["edited_at"], found["passed_at"]), (edited, ran))

    def test_docs_then_code_after_a_pass_names_only_the_code(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        self.edit(s, "notes.md")
        edited = self.edit(s)
        self.assertEqual(self.proof_rows(), [stale("f.py")])
        self.verdict(1, stale("f.py"))
        found, code = self.object()
        self.assertEqual(
            (found["state"], found["edits_since_pass"], found["files"], found["edited_at"], code),
            ("stale", 1, ["f.py"], edited, 1),
        )
        self.assertEqual(found["docs_edits"], 1)

    def test_code_then_docs_after_a_pass_is_stale_on_the_code(self):
        s = self.make()
        s.typed("go")
        self.run_tests(s)
        edited = self.edit(s)
        self.edit(s, "guide.rst")
        self.assertEqual(self.proof_rows(), [stale("f.py")])
        self.verdict(1, stale("f.py"))
        found, code = self.object()
        self.assertEqual(
            (found["state"], found["edits_since_pass"], found["files"], found["edited_at"], code),
            ("stale", 1, ["f.py"], edited, 1),
        )
        self.assertEqual(found["docs_edits"], 1)

    def test_only_docs_ever_edited_needs_no_run(self):
        s = self.make()
        s.typed("go")
        self.edit(s, "a.md")
        self.edit(s, "b.txt")
        self.assertEqual(self.proof_rows(), [])
        self.docs_verdict()
        self.no_warning()
        found, code = self.object()
        self.assertEqual(
            (found["state"], found["edits_since_pass"], found["docs_edits"]), ("none", 0, 2)
        )
        self.assertEqual((found["edited_at"], code), (None, 0))

    def test_only_docs_count_the_ones_after_the_last_pass(self):
        """With only docs ever edited, `docs_edits` still counts those after the last pass, and
        check, the tests row and --json agree that only docs were edited."""
        s = self.make()
        s.typed("go")
        self.edit(s, "a.md")
        self.run_tests(s)
        self.assertEqual(self.proof_rows(), [])
        self.docs_verdict()
        self.no_warning()
        found, code = self.object()
        self.assertEqual(
            (found["state"], found["edits_since_pass"], found["docs_edits"]), ("none", 0, 0)
        )
        self.assertEqual(code, 0)
        self.edit(s, "b.md")
        self.docs_verdict()
        found, code = self.object()
        self.assertEqual((found["state"], found["docs_edits"], code), ("none", 1, 0))

    def test_an_upper_case_ending_is_docs(self):
        s = self.make()
        s.typed("go")
        self.edit(s, "SPEC.MD")
        self.assertEqual(self.proof_rows(), [])
        self.docs_verdict()
        found, code = self.object()
        self.assertEqual((found["state"], found["docs_edits"], code), ("none", 1, 0))

    def test_an_ending_inside_a_name_is_code(self):
        s = self.make()
        s.typed("go")
        self.edit(s, "readme.md.py")
        self.edit(s, "md")
        self.assertEqual(self.proof_rows(), [stale("md, readme.md.py")])

    def test_build_and_fixture_text_files_are_code(self):
        for name in (
            "requirements.txt",
            "requirements-dev.txt",
            "constraints.txt",
            "constraints-3.10.txt",
            "CMakeLists.txt",
            "sub/CMakeLists.txt",
            "tests/data/case.txt",
            "src/fixtures/a.txt",
            "pkg/testdata/in.txt",
        ):
            with self.subTest(name=name):
                s = self.make()
                s.typed("go")
                self.edit(s, name)
                self.assertEqual(len(self.proof_rows()), 1)

    def test_other_text_files_are_still_docs(self):
        for name in ("notes.txt", "my-requirements.txt", "LICENSE.txt"):
            with self.subTest(name=name):
                s = self.make()
                s.typed("go")
                self.edit(s, name)
                self.assertEqual(self.proof_rows(), [])

    def test_is_doc_and_the_query_agree_on_text_exceptions(self):
        from tabstop.core import proof

        for path, doc in (
            ("requirements.txt", False),
            ("Requirements-Dev.TXT", False),
            ("CMakeLists.txt", False),
            ("a/tests/x.txt", False),
            ("a/Fixtures/x.txt", False),
            ("testdata/x.txt", False),
            ("tests/x.md", True),
            ("notes.txt", True),
            ("contests/x.txt", True),
            ("README.md", True),
        ):
            with self.subTest(path=path):
                self.assertEqual(proof.is_doc(path), doc)
                db = sqlite3.connect(":memory:")
                got = db.execute(
                    f"SELECT {proof.IS_DOC} FROM (SELECT ? AS path)", (path,)
                ).fetchone()
                self.assertEqual(bool(got[0]), doc)

    def test_docs_edits_still_count_as_agent_edits(self):
        s = self.make()
        s.typed("go")
        self.edit(s, "README.md")
        out = json.loads(self.run_tabstop("agents", "alpha", "--json").stdout)
        self.assertEqual([run["edits"]["count"] for run in out["agents"]], [1])


if __name__ == "__main__":
    unittest.main()
