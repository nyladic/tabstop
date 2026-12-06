"""How long an agent ran: the sum of its turns, never the idle gaps between them.

Spec: products/tabstop/specs/agents-active-time.md. A turn starts at a prompt to the agent and
ends at its last recorded event before the next prompt. No gap length decides anything.
"""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tabstop.store.schema import SCHEMA_VERSION as CURRENT_SCHEMA

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import codexfake as cf
import test_agents as base
from tabstop.core import proof, testruns
from tabstop.store import connection, meta, migrations
from test_runs import PYTEST_OK, call, result

MINUTE = timedelta(minutes=1)
FIELDS = ("session", "agent", "result", "at", "event_ref", "seq", "changed_seq", "cwd", "hidden")


def detail_ran(out: str) -> str:
    return next(line for line in out.splitlines() if line.startswith("ran "))


class Active(base.Agents):
    def resume(self, run, gap, says):
        """A resume message `gap` after the agent's last event, then `says` steps a minute apart."""
        run.sub.step = gap
        run.sub.typed("go on with the next part", origin=None)
        run.sub.step = MINUTE
        for word in range(says):
            run.sub.ai(f"step {word}")

    def test_a_single_turn_run_shows_its_span_as_its_time(self):
        run = self.agent(
            self.main(), "short", [("say", "x")] * 4, result_kind="async_launched", finished=True
        )
        found = self.entry(run)
        self.assertEqual((found["active_ms"], found["span_ms"]), (240_000, 240_000))
        self.assertEqual(found["duration_ms"], 240_000)
        self.assertRegex(self.line(run), r"ran\s+4 min$")
        shown = detail_ran(self.agents(run.id).stdout)
        self.assertRegex(shown, r"· 4 min$")
        self.assertNotIn("over", shown)

    def test_a_resumed_run_counts_its_turns_not_its_idle_gaps(self):
        run = self.agent(
            self.main(), "long", [("say", "x")] * 3, result_kind="async_launched", finished=True
        )
        self.agents()  # the first turn is read before the agent is resumed
        self.resume(run, timedelta(minutes=69), 2)
        self.agents()
        self.resume(run, timedelta(minutes=57), 1)
        found = self.entry(run)
        self.assertEqual(found["state"], "done")
        self.assertEqual(found["active_ms"], 6 * 60_000)  # 3 + 2 + 1 minutes
        self.assertEqual(found["span_ms"], 132 * 60_000)
        self.assertEqual(found["duration_ms"], 6 * 60_000)
        self.assertRegex(self.line(run), r"ran\s+6 min$")
        self.assertNotIn("last active", self.line(run))
        shown = detail_ran(self.agents(run.id).stdout)
        self.assertRegex(shown, r"· active 6 min over 2 h 12 min$")

    def test_a_long_tool_call_inside_a_turn_counts_as_active(self):
        run = self.agent(self.main(), "slow", [], result_kind="async_launched", finished=True)
        call = {"type": "tool_use", "id": "slow1", "name": "Bash", "input": {"command": "make"}}
        run.sub._append({"type": "assistant", "message": {"role": "assistant", "content": [call]}})
        run.sub.step = timedelta(minutes=40)
        done = {"type": "tool_result", "tool_use_id": "slow1", "content": "built"}
        run.sub._append({"type": "user", "message": {"role": "user", "content": [done]}})
        run.sub.step = MINUTE
        run.sub.ai("built it")
        found = self.entry(run)
        self.assertEqual((found["active_ms"], found["span_ms"]), (42 * 60_000, 42 * 60_000))
        self.assertRegex(self.line(run), r"ran\s+42 min$")

    def test_a_user_entry_with_no_text_inside_a_turn_does_not_split_it(self):
        """Only a text message to the agent starts a turn: an image or another block with no text,
        arriving while a long tool call runs, leaves the turn whole."""
        run = self.agent(self.main(), "slow", [], result_kind="async_launched", finished=True)
        call = {"type": "tool_use", "id": "slow1", "name": "Bash", "input": {"command": "make"}}
        run.sub._append({"type": "assistant", "message": {"role": "assistant", "content": [call]}})
        run.sub.step = timedelta(minutes=20)
        for blocks in (
            [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/png", "data": ""},
                }
            ],
            [{"type": "text", "text": "  "}],
            [{"type": "document"}],
        ):
            run.sub._append({"type": "user", "message": {"role": "user", "content": blocks}})
            run.sub.step = MINUTE
        run.sub.step = timedelta(minutes=18)
        done = {"type": "tool_result", "tool_use_id": "slow1", "content": "built"}
        run.sub._append({"type": "user", "message": {"role": "user", "content": [done]}})
        run.sub.step = MINUTE
        run.sub.ai("built it")
        found = self.entry(run)
        self.assertEqual((found["active_ms"], found["span_ms"]), (42 * 60_000, 42 * 60_000))
        self.assertRegex(self.line(run), r"ran\s+42 min$")

    def test_a_running_run_shows_its_last_activity_not_a_duration(self):
        at = datetime.now(timezone.utc) - timedelta(minutes=20)
        run = self.agent(
            self.main(at=at), "busy", [("say", "x")], at=at, result_kind=None, finished=False
        )
        self.resume(run, timedelta(minutes=10), 1)
        found = self.entry(run)
        self.assertEqual(found["state"], "running")
        self.assertEqual((found["duration_ms"], found["span_ms"]), (None, None))
        self.assertEqual(found["active_ms"], 2 * 60_000)
        self.assertRegex(self.line(run), r"active\s+\d\d:\d\d$")
        self.assertNotRegex(self.line(run), r"\bran\s")

    def test_a_schema_13_store_reads_its_agent_files_again(self):
        run = self.agent(
            self.main(), "long", [("say", "x")] * 3, result_kind="async_launched", finished=True
        )
        self.resume(run, timedelta(minutes=69), 2)
        self.agents()
        before = self.all_counts()
        raw = sqlite3.connect(self.db_path)
        for column in ("active_ms", "turn_at", "turn_last"):
            raw.execute(f"ALTER TABLE agent_runs DROP COLUMN {column}")
        raw.execute("PRAGMA user_version = 13")
        raw.commit()
        raw.close()
        found = self.entry(run)
        self.assertEqual(found["active_ms"], 5 * 60_000)  # counted once, from the first byte
        self.assertEqual(self.rows("agent_replay"), [])
        self.assertEqual(self.all_counts(), before)

    def test_reading_agent_files_again_keeps_each_test_run_and_the_project_proof(self):
        """The re-read after the upgrade parks every call again (testruns.keep), which may move a
        run the main session held to the subagent that also ran it. Every other field of every run
        stays, and the project's tests-after-the-last-edit answer, which never asks which agent
        ran a test, is the same before, under the older store and after."""
        main = self.main()
        main.tool_edit("Edit", "/work/alpha/app.py")
        run = self.agent(main, "check it", [("test", True)], result_kind="async_launched")
        call(main, "pytest -q", "mine")
        result(main, "mine", PYTEST_OK, error=False)
        for session in (run.sub, main):  # one call both transcripts hold, the project's newest
            call(session, "pytest -q", "shared")
            result(session, "shared", PYTEST_OK, error=False)
        self.agents()
        before = self.held_state()
        self.assertEqual(
            {ref: fields[1] for ref, fields in before["runs"].items()},
            {"p0": run.agent, "shared": run.agent, "mine": ""},
        )
        self.assertEqual(before["proof"]["state"], "ok")
        self.to_schema_13()
        raw = sqlite3.connect(self.db_path)
        raw.execute("UPDATE test_runs SET agent = '' WHERE ref = 'shared'")  # as an older read left
        raw.commit()
        raw.close()
        older = self.held_state(raw=True)
        self.assertEqual(older["runs"]["shared"][1], "")
        self.assertEqual(older["proof"], before["proof"])
        self.agents()  # upgrades, lists the subagent file and reads it again from its first byte
        after = self.held_state()
        self.assertEqual(after["runs"], before["runs"])
        self.assertEqual(after["proof"], before["proof"])
        self.assertEqual(after["tests"], before["tests"])

    def held_state(self, raw=False):
        """Every test run's fields, the project's proof, and each run's own tests line."""
        db = sqlite3.connect(self.db_path) if raw else self.db()
        db.row_factory = sqlite3.Row
        runs = {
            row["ref"]: tuple(row[name] for name in FIELDS)
            for row in db.execute("SELECT * FROM test_runs")
        }
        testruns.allow_folders(db)
        project = db.execute("SELECT project FROM work LIMIT 1").fetchone()[0]
        found = proof.as_json(proof.read(db, project))
        if raw:
            db.close()
            return {"runs": runs, "proof": found}
        tests = {a["kind"]: a["tests"] for a in self.data()["agents"]}
        return {"runs": runs, "proof": found, "tests": tests}

    def to_schema_13(self):
        raw = sqlite3.connect(self.db_path)
        for column in ("active_ms", "turn_at", "turn_last"):
            raw.execute(f"ALTER TABLE agent_runs DROP COLUMN {column}")
        raw.execute("DELETE FROM meta WHERE key = ?", (migrations.RELIST,))
        raw.execute("PRAGMA user_version = 13")
        raw.commit()
        raw.close()

    def test_the_schema_14_upgrade_lists_no_files(self):
        """The upgrade runs inside whichever hook opens the store first, so it only adds the columns
        and a mark: listing the history's agent files is left to the background reader."""
        run = self.agent(
            self.main(), "long", [("say", "x")] * 3, result_kind="async_launched", finished=True
        )
        self.resume(run, timedelta(minutes=69), 2)
        self.agents()
        self.to_schema_13()
        with (
            mock.patch.object(Path, "glob", side_effect=AssertionError("listed")),
            mock.patch.object(Path, "lstat", side_effect=AssertionError("looked")),
        ):
            db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA)
        self.assertEqual(self.rows("agent_replay"), [])
        self.assertEqual(meta.meta_value(db, migrations.RELIST), 1)

    def test_the_listing_goes_in_batches_that_each_commit(self):
        """A kill between batches loses no listed file and lists none twice."""
        first = self.agent(self.main("m1"), "one", [("say", "x")], result_kind="async_launched")
        second = self.agent(self.main("m2"), "two", [("say", "x")], result_kind="async_launched")
        self.agents()
        self.to_schema_13()
        db = self.db()
        self.assertTrue(migrations.relist_step(db, limit=1))
        listed = [Path(r[0]).name for r in db.execute("SELECT path FROM agent_replay")]
        self.assertEqual(len(listed), 1)
        db.close()
        again = self.db()  # a later reader goes on from the cursor the first batch committed
        while migrations.relist_step(again, limit=1):
            pass
        self.assertFalse(migrations.relist_owed(again))
        queued = sorted(Path(r[0]).name for r in again.execute("SELECT path FROM agent_replay"))
        self.assertEqual(queued, sorted(r.sub.path.name for r in (first, second)))

    def test_a_time_not_read_again_yet_says_so(self):
        """Until every agent file an update queued is read again, a run's time may still be its
        first-to-last span: the list and the run's detail say so, and --json carries it."""
        run = self.agent(
            self.main(), "long", [("say", "x")] * 3, result_kind="async_launched", finished=True
        )
        self.resume(run, timedelta(minutes=69), 2)
        self.agents()
        self.to_schema_13()
        run.sub.path.chmod(0)  # it cannot be read again, so it stays queued
        self.addCleanup(run.sub.path.chmod, 0o600)
        data = self.data()
        self.assertIs(data["rereading"], True)
        self.assertIsNone(self.entry(run)["active_ms"])
        said = "Agent times from before this update are still being read again"
        self.assertIn(said, self.agents().stdout)
        self.assertIn(said, self.agents(run.id).stdout)
        run.sub.path.chmod(0o600)
        self.assertIs(self.data()["rereading"], False)
        self.assertEqual(self.entry(run)["active_ms"], 5 * 60_000)
        self.assertNotIn(said, self.agents().stdout)


class CodexActive(base.Codex):
    def test_a_codex_run_keeps_its_recorded_duration(self):
        self.codex_world([cf.task_started(), cf.token_count(4200), cf.task_complete(90_000)])
        found = self.sub()
        self.assertEqual((found["duration_ms"], found["active_ms"]), (90_000, None))
        # the list shows only "edits  not read for Codex" for it (render/agents.py run_facts)
        self.assertRegex(detail_ran(self.agents(found["id"]).stdout), r"ran\s*.*1 min")


if __name__ == "__main__":
    unittest.main()
