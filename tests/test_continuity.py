"""Moving a project to another machine keeps the work where it stopped.

Two parts. The clock rules a move depends on are table tests on one store: a person's own action
always counts where it is made, a received time is kept in UTC, and a file that changes nothing says
so every time. The proof is scripts/prove-continuity.sh, run here as a child: two scratch homes, the
real commands and hooks, byte for byte, and it must fail when a step is skipped."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import synckit
from tabstop.core.projects import project_id
from tabstop.store import actions, addnote
from tabstop.store.states import action_states, at_moment, moment
from tabstop.sync import importing
from test_sync_import_scope import HERE_ROOT, RECEIVED, action_item, bring, column, memory_db

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "prove-continuity.sh"
NOW = datetime.now(timezone.utc).replace(microsecond=123456)
HOUR = timedelta(hours=1)


def own_note(db):
    return addnote.record(db, HERE_ROOT, "decided", "The delivery fee is 40", "tester", NOW)


def received(db, ref, action, at):
    item = {**action_item(ref, action), "at": at.isoformat()}
    return bring(db, [item])


def state(db, ref):
    return action_states(db)[ref]


class AnActionOfYoursAlwaysCounts(unittest.TestCase):
    """H-1. A local action is stamped after the register's winner, so a received action stamped
    ahead of this clock, or a clock that stepped back, cannot swallow it."""

    def test_done_then_a_received_done_from_the_future_then_reopen(self):
        db = memory_db()
        ref = own_note(db)
        received(db, ref, "done", NOW + HOUR)
        self.assertTrue(state(db, ref).person_done)
        self.assertTrue(actions.record_action(db, ref, "reopen"))
        self.assertFalse(state(db, ref).person_done)

    def test_forget_after_a_received_unforget_from_the_future_hides_the_note(self):
        db = memory_db()
        ref = own_note(db)
        actions.record_action(db, ref, "forget", NOW - HOUR)
        received(db, ref, "unforget", NOW + HOUR)
        self.assertTrue(state(db, ref).visible)
        self.assertTrue(actions.record_action(db, ref, "forget"))
        self.assertFalse(state(db, ref).visible)

    def test_a_clock_that_stepped_back_still_wins_over_your_own_earlier_action(self):
        db = memory_db()
        ref = own_note(db)
        actions.record_action(db, ref, "done", NOW)
        self.assertTrue(actions.record_action(db, ref, "reopen", NOW - HOUR))
        self.assertFalse(state(db, ref).person_done)

    def test_the_stamp_is_one_microsecond_after_the_winner_and_never_earlier_than_now(self):
        db = memory_db()
        ref = own_note(db)
        ahead = NOW + HOUR
        received(db, ref, "done", ahead)
        actions.record_action(db, ref, "reopen", NOW)
        stamp = column(db, "SELECT at FROM actions WHERE action = 'reopen'")[0]
        self.assertEqual(moment(stamp), moment(ahead.isoformat()) + 1)
        db2 = memory_db()
        ref2 = own_note(db2)
        actions.record_action(db2, ref2, "done", NOW - HOUR)
        actions.record_action(db2, ref2, "reopen", NOW)
        self.assertEqual(
            column(db2, "SELECT at FROM actions WHERE action = 'reopen'"), [NOW.isoformat()]
        )

    def test_a_time_with_no_offset_is_read_as_utc_and_still_wins(self):
        db = memory_db()
        ref = own_note(db)
        received(db, ref, "done", NOW + HOUR)
        self.assertTrue(actions.record_action(db, ref, "reopen", datetime(2020, 1, 1)))
        self.assertFalse(state(db, ref).person_done)

    def test_a_winner_at_the_end_of_time_does_not_break_a_local_action(self):
        db = memory_db()
        ref = own_note(db)
        db.execute(
            "INSERT INTO actions (ref, action, at, seq) VALUES (?, 'done', ?, 1)",
            (ref, "9999-12-31T23:59:59.999999+00:00"),
        )
        self.assertTrue(actions.record_action(db, ref, "reopen", NOW))

    def test_another_register_is_not_pushed_by_this_one(self):
        db = memory_db()
        ref = own_note(db)
        received(db, ref, "done", NOW + HOUR)
        actions.record_action(db, ref, "forget", NOW)
        self.assertEqual(
            column(db, "SELECT at FROM actions WHERE action = 'forget'"), [NOW.isoformat()]
        )

    def test_microseconds_survive_the_round_trip_exactly(self):
        at = "2026-12-06T10:00:00.999999+00:00"
        self.assertEqual(at_moment(moment(at)).isoformat(), at)
        self.assertEqual(
            moment("2026-12-06T10:00:00.5Z"), moment("2026-12-06T10:00:00.500000+00:00")
        )
        self.assertEqual(moment("not a time"), 0)


class AReceivedTimeIsStoredInUtc(unittest.TestCase):
    """H-2."""

    def test_an_offset_time_is_stored_as_the_same_instant_in_utc(self):
        db = memory_db()
        ref = own_note(db)
        item = {**action_item(ref, "done"), "at": "2026-12-06T21:50:24.498465+05:30"}
        bring(db, [item])
        self.assertEqual(column(db, "SELECT at FROM actions"), ["2026-12-06T16:20:24.498465+00:00"])

    def test_a_time_with_no_offset_is_read_as_utc(self):
        db = memory_db()
        ref = own_note(db)
        bring(db, [{**action_item(ref, "done"), "at": "2026-12-06T10:00:00"}])
        self.assertEqual(column(db, "SELECT at FROM actions"), ["2026-12-06T10:00:00+00:00"])


class AFileThatChangesNothingSaysSoEveryTime(unittest.TestCase):
    """H-3."""

    def test_an_action_matching_the_state_is_held_then_never_listed_again(self):
        db = memory_db()
        ref = own_note(db)
        actions.record_action(db, ref, "done", NOW - 2 * HOUR)
        first = received(db, ref, "done", NOW - HOUR)
        self.assertEqual(len(first.actions), 1)  # a later time than the one held
        self.assertEqual(column(db, "SELECT COUNT(*) FROM actions"), [2])  # held although no change
        again = importing.plan_import(
            db,
            {"items": [{**action_item(ref, "done"), "at": (NOW - HOUR).isoformat()}]},
            project_id(HERE_ROOT),
        )
        self.assertEqual(again.actions, [])
        self.assertTrue(state(db, ref).person_done)

    def test_a_local_no_op_still_writes_nothing(self):
        db = memory_db()
        ref = own_note(db)
        self.assertFalse(actions.record_action(db, ref, "reopen"))
        self.assertEqual(column(db, "SELECT COUNT(*) FROM actions"), [0])


class VisibilityFollowsTheOneOrderToo(unittest.TestCase):
    """H-4. Forget and unforget, in both orders, on one machine and across two."""

    T = "2026-12-06T10:00:00.000500+00:00"
    EARLIER = "2026-12-06T09:00:00.000000+00:00"

    def machine(self, *events):
        db = memory_db()
        for at, action in events:
            db.execute(
                "INSERT INTO actions (ref, action, at, seq) VALUES ('r', ?, ?, 1)", (action, at)
            )
        return db

    def shown(self, db):
        return action_states(db)["r"].visible

    def test_forget_then_an_earlier_unforget_stays_hidden(self):
        self.assertFalse(self.shown(self.machine((self.T, "forget"), (self.EARLIER, "unforget"))))

    def test_unforget_then_an_earlier_forget_stays_visible(self):
        self.assertTrue(self.shown(self.machine((self.T, "unforget"), (self.EARLIER, "forget"))))

    def test_two_actions_in_one_moment_forget_wins_on_every_machine(self):
        a = self.machine((self.T, "forget"), (self.T, "unforget"))
        b = self.machine((self.T, "unforget"))
        for source, target in ((a, b), (b, a)):
            for _id, at, action in action_states(source)["r"].events:
                item = {"ref": "r", "action": action, "at": at}
                if importing._later(item, action_states(target)):
                    target.execute(
                        "INSERT INTO actions (ref, action, at, seq) VALUES ('r', ?, ?, 1)",
                        (action, at),
                    )
        self.assertEqual((self.shown(a), self.shown(b)), (False, False))

    def test_a_clock_that_steps_back_cannot_split_two_machines(self):
        a = self.machine((self.T, "forget"), (self.EARLIER, "unforget"))
        b = self.machine((self.EARLIER, "unforget"))
        for source, target in ((a, b), (b, a)):
            for _id, at, action in action_states(source)["r"].events:
                item = {"ref": "r", "action": action, "at": at}
                if importing._later(item, action_states(target)):
                    target.execute(
                        "INSERT INTO actions (ref, action, at, seq) VALUES ('r', ?, ?, 1)",
                        (action, at),
                    )
        self.assertEqual((self.shown(a), self.shown(b)), (False, False))


class TheCommandsNeverFormatAnException(unittest.TestCase):
    """H-5. The refusal and the race come back as values, so no handler in the command line reads an
    exception."""

    def test_an_invalid_item_comes_back_as_a_value(self):
        from tabstop.sync import bundle

        refusal = bundle.Invalid("note x", "tabstop erase x", "why")
        with mock.patch.object(bundle, "encode", side_effect=refusal):
            got = bundle.encode_or_invalid([], {}, None, "p")
        self.assertIs(got, refusal)

    def test_a_duplicate_is_a_race_and_any_other_error_is_raised(self):
        db = memory_db()
        for name in ("todos.id", "peer_notes.key", "peer_todos.id"):
            error = sqlite3.IntegrityError("UNIQUE constraint failed: " + name)
            with mock.patch.object(importing, "apply_import", side_effect=error):
                self.assertFalse(importing.apply_unless_raced(db, None, "/x", RECEIVED, None))
        other = sqlite3.IntegrityError("UNIQUE constraint failed: todos.id_x")
        with (
            mock.patch.object(importing, "apply_import", side_effect=other),
            self.assertRaises(sqlite3.IntegrityError),
        ):
            importing.apply_unless_raced(db, None, "/x", RECEIVED, None)
        with mock.patch.object(importing, "apply_import", return_value=None):
            self.assertTrue(importing.apply_unless_raced(db, None, "/x", RECEIVED, None))


class AnAcceptedRuleKeepsItsDate(unittest.TestCase):
    def test_the_written_time_is_kept_never_later_than_now(self):
        from tabstop.cli.commands import transfer

        past = "2026-12-01T10:00:00+00:00"
        self.assertEqual(transfer.written_at(past), datetime.fromisoformat(past))
        self.assertLessEqual(
            transfer.written_at("2999-01-01T00:00:00+00:00"), datetime.now(timezone.utc)
        )
        self.assertLessEqual(transfer.written_at("garbage"), datetime.now(timezone.utc))
        self.assertEqual(transfer.written_at("2026-12-01T10:00:00").tzinfo, timezone.utc)


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "needs git and bash")
class AskingAgainNeedsANewSession(unittest.TestCase):
    """The proof asks for a start card again when a busy machine runs a hook out of time. A hook
    answers one call once for WINDOW seconds, and the answer it gave on running out of time counts,
    so an ask that repeats a session id inside the window gets silence and the proof saw no card."""

    def call(self, session):
        return json.dumps({"session_id": session, "cwd": "/x", "hook_event_name": "SessionStart"})

    def test_the_same_session_is_silent_inside_the_window_and_a_new_one_is_not(self):
        from tabstop.hooks import once

        with tempfile.TemporaryDirectory() as folder:
            where = Path(folder)
            first, other = self.call("s1"), self.call("s2")
            self.assertFalse(once.duplicate("hook", first, where, now=1000.0))
            self.assertTrue(once.duplicate("hook", first, where, now=1002.0))
            self.assertFalse(once.duplicate("hook", other, where, now=1002.0))

    def test_two_resumes_of_one_session_ten_seconds_apart_both_print(self):
        from tabstop.hooks import once

        resume = json.dumps({"session_id": "s1", "source": "resume", "hook_event_name": "x"})
        with tempfile.TemporaryDirectory() as folder:
            where = Path(folder)
            self.assertFalse(once.duplicate("hook", resume, where, now=1000.0))
            self.assertFalse(once.duplicate("hook", resume, where, now=1010.0))
            self.assertTrue(once.duplicate("hook", resume, where, now=1010.2))  # its second copy

    def test_two_copies_of_one_event_print_once_even_across_a_window_boundary(self):
        from tabstop.hooks import once

        resume = json.dumps({"session_id": "s1", "source": "resume", "hook_event_name": "x"})
        for first in (1000.0, 1004.9, 1009.99):  # the 5 second buckets end at 1005 and 1010
            with tempfile.TemporaryDirectory() as folder:
                where = Path(folder)
                self.assertFalse(once.duplicate("hook", resume, where, now=first))
                self.assertTrue(once.duplicate("hook", resume, where, now=first + 0.2))
                self.assertTrue(once.duplicate("hook", resume, where, now=first + 0.4))

    def test_two_stops_of_one_prompt_are_both_taken_and_a_copy_of_one_is_not(self):
        from tabstop.hooks import once

        def stop(last, again):
            return json.dumps(
                {
                    "session_id": "s1",
                    "turn_id": "t1",
                    "cwd": "/x",
                    "hook_event_name": "Stop",
                    "last_assistant_message": last,
                    "stop_hook_active": again,
                }
            )

        with tempfile.TemporaryDirectory() as folder:
            where = Path(folder)
            self.assertFalse(once.duplicate("stop", stop("first reply", False), where, now=1000.0))
            self.assertTrue(once.duplicate("stop", stop("first reply", False), where, now=1001.0))
            again = stop("the continued reply", True)
            self.assertFalse(once.duplicate("stop", again, where, now=1002.0))

    def test_the_proof_waits_on_the_stored_facts_and_says_which_one_is_missing(self):
        script = SCRIPT.read_text()
        for fact in ("the Claude reply's decision", "the Codex session's decision"):
            self.assertIn(f'"{fact}"', script)
        self.assertIn("never reached machine A's store", script)
        self.assertIn(" read >/dev/null", script)  # the reader that has no hook deadline
        self.assertNotIn(
            "for try in 1 2 3 4 5; do\n  hook a", script
        )  # not a bare retry of the hook

    def test_each_ask_of_the_proof_names_a_session_of_its_own(self):
        script = SCRIPT.read_text()
        asks = [line for line in script.splitlines() if "sess-fresh" in line]
        self.assertTrue(asks)
        for line in asks:
            self.assertIn("$try", line)
            self.assertIn("$BASHPID", line)


@unittest.skipUnless(
    synckit.have_cryptography(), "the proof moves a real encrypted file, so it needs cryptography"
)
class TheProofScript(unittest.TestCase):
    def run_script(self, **env):
        scratch = tempfile.mkdtemp(prefix="ts_prove.")
        self.addCleanup(shutil.rmtree, scratch, True)
        done = subprocess.run(
            ["bash", str(SCRIPT)],
            env={**os.environ, "TMPDIR": scratch, **env},
            capture_output=True,
            text=True,
            timeout=300,
        )
        self.assertEqual(os.listdir(scratch), [], "the script removes its scratch folder")
        return done

    def test_it_proves_the_move_and_leaves_nothing_behind(self):
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("PROVED", done.stdout)
        for label in (
            "first move",
            "second import",
            "newer file",
            "older file over newer",
            "other name, no remote",
        ):
            for what in ("card", "status", "all"):
                self.assertIn(f"same  {label}, {what}", done.stdout)
        self.assertIn(
            "same  export holds no project path, no user name and no planted key", done.stdout
        )

    def test_a_codex_on_the_path_that_makes_its_own_session_list_changes_nothing(self):
        bin_dir = tempfile.mkdtemp(prefix="ts-codexbin-")
        self.addCleanup(shutil.rmtree, bin_dir, True)
        fake = Path(bin_dir) / "codex"
        fake.write_text(
            '#!/bin/sh\npython3 -c "import os, sqlite3; '
            "c = sqlite3.connect(os.environ['CODEX_HOME']"
            " + '/state_5.sqlite'); c.execute('CREATE TABLE IF NOT EXISTS threads (id TEXT PRIMARY "
            "KEY, rollout_path TEXT NOT NULL, created_at INTEGER NOT NULL, cwd TEXT NOT NULL)'); "
            'c.commit()"\nexit 1\n'
        )
        fake.chmod(0o755)
        done = self.run_script(PATH=bin_dir + os.pathsep + os.environ["PATH"])
        self.assertEqual(done.returncode, 0, done.stdout[-800:] + done.stderr[-800:])

    def test_it_fails_when_machine_b_never_imports(self):
        done = self.run_script(PROVE_BREAK="import")
        self.assertNotEqual(done.returncode, 0)
        self.assertNotIn("PROVED", done.stdout)

    def test_it_fails_when_the_rule_is_never_accepted(self):
        done = self.run_script(PROVE_BREAK="accept")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("DIFFERENT", done.stderr)


if __name__ == "__main__":
    unittest.main()
