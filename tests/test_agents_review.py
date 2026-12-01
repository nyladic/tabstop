"""Agents after review: hooks, scope on erase, git per worktree, commits, results and time."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import sqlite3
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import codexfake as cf
import test_agents as base
from fake import spawn_result
from linkkit import make_link
from test_agents import AGENT_TABLES, utc
from test_runs import call, result

QUIET = (*AGENT_TABLES, "agent_replay", "agent_cursors", "agent_pending")


class Hooks(base.Agents):
    def agent_sums(self):
        sums = self.all_sums()
        return {name: sums[name] for name in QUIET if name in sums}

    def hook(self, main):
        self.reading = True
        data = {"cwd": "/work/alpha", "session_id": main.session, "transcript_path": str(main.path)}
        out = self.run_tabstop("hook", stdin=json.dumps(data))
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_a_hook_with_unread_input_writes_no_agent_row_and_still_ingests(self):
        main = self.main()
        self.agent(main, "known", [("edit", "a.py")])
        self.agents()
        before = self.agent_sums()
        main.typed("a new prompt the hook reads")
        self.agent(main, "unread", [("edit", "b.py")])
        self.hook(main)
        self.assertEqual(self.agent_sums(), before)
        texts = [r[0] for r in self.db().execute("SELECT text FROM events")]
        self.assertIn("a new prompt the hook reads", texts)

    def test_a_damaged_agent_table_never_stops_ordinary_ingestion(self):
        main = self.main()
        self.agents()
        raw = sqlite3.connect(self.db_path)
        for table in ("agent_runs", "agent_pending"):
            raw.execute(f"DROP TABLE {table}")
        raw.commit()
        raw.close()
        main.typed("typed while the table is gone")
        self.hook(main)
        texts = [r[0] for r in self.db().execute("SELECT text FROM events")]
        self.assertIn("typed while the table is gone", texts)

    def test_what_a_hook_read_still_reaches_the_agent_rows(self):
        main = self.main()
        self.agents()
        run = self.agent(main, "after the hook", [("edit", "h.py")])
        self.hook(main)
        self.assertEqual(self.entry(run)["edits"]["files"], ["h.py"])


class Erase(base.Agents):
    def source(self, name, cwd):
        """A main session that has been read, with its sources row asserted."""
        main = self.main(name, cwd=cwd)
        self.agents("--everywhere")
        found = self.db().execute("SELECT 1 FROM sources WHERE path = ?", (str(main.path),))
        self.assertIsNotNone(found.fetchone())
        return main

    def holds(self, ref):
        from tabstop.store import runs

        with base.Opened() as seen:
            found = runs.unread_holds(self.db(), ref)
        return found, seen.paths

    def test_an_allowed_source_is_opened_and_found(self):
        main = self.source("a", "/work/alpha")
        main.typed("later", uuid="seen-ref")
        found, paths = self.holds("seen-ref")
        self.assertTrue(found)
        self.assertIn(str(main.path), paths)

    def test_an_ignored_source_is_never_opened(self):
        secret = self.dir / "shut"
        secret.mkdir()
        other = self.source("b", str(secret))
        self.run_tabstop("ignore", str(secret))
        other.typed("later", uuid="hidden-ref")
        found, paths = self.holds("hidden-ref")
        self.assertFalse(found)
        self.assertNotIn(str(other.path), paths)

    def test_a_source_outside_the_scope_is_never_opened(self):
        far = self.source("c", "/work/alpha")
        far.typed("later", uuid="far-ref")
        self.only("/work/beta")
        found, paths = self.holds("far-ref")
        self.assertFalse(found)
        self.assertNotIn(str(far.path), paths)

    def test_a_linked_source_is_never_opened(self):
        main = self.source("d", "/work/alpha")
        main.typed("later", uuid="link-ref")
        elsewhere = self.dir / "elsewhere.jsonl"
        main.path.rename(elsewhere)
        make_link(main.path, elsewhere)
        found, paths = self.holds("link-ref")
        self.assertFalse(found)
        self.assertNotIn(str(main.path), paths)


class Git(base.Agents):
    def test_a_run_started_first_but_edited_last_does_not_hide_an_earlier_commit(self):
        repo = self.repo("shop")
        main = self.main("m2", cwd=str(repo))
        late = self.agent(
            main,
            "late",
            [("say", "x"), ("edit", "a.py")],
            at=utc() - timedelta(days=5),
            step=timedelta(days=1.2),
        )
        early = self.agent(main, "early", [("edit", "a.py")], at=utc() - timedelta(days=3.8))
        sha = self.commit_file(repo, "a.py", utc() - timedelta(days=2.5))
        since = ("--since", "2020-01-01")
        self.assertEqual(
            [c["sha"] for c in self.entry(early, *since)["changes"]["later_commits"]], [sha]
        )
        self.assertEqual(self.entry(late, *since)["changes"]["later_commits"], [])


class Evidence(base.Agents):
    def test_a_commit_call_and_its_result_in_different_batches_are_joined(self):
        run = self.agent(self.main(), "split", [("edit", "a.py")])
        call(run.sub, "git commit -am split", "gsplit")
        self.fill(run)
        self.agents()
        self.assertEqual(self.entry(run)["recorded_commits"], [])
        result(run.sub, "gsplit", "[main abc1234] split\n 1 file changed")
        self.assertEqual([c["sha"] for c in self.entry(run)["recorded_commits"]], ["abc1234"])

    def test_a_later_parent_result_never_undoes_a_finished_run(self):
        main = self.main()
        run = self.agent(main, "done once")
        self.assertEqual(self.entry(run)["state"], "done")
        spawn_result(main, run.tid, run.agent, "failed", True)
        found = self.entry(run)
        self.assertEqual((found["state"], found["reason"]), ("done", "result"))

    def test_an_async_agent_keeps_its_own_time_not_the_launch_acknowledgement(self):
        step = timedelta(minutes=15)
        run = self.agent(
            self.main(),
            "long",
            [("say", "x")] * 5,
            result_kind="async_launched",
            step=step,
            finished=True,
        )
        found = self.entry(run)
        self.assertEqual(found["state"], "done")
        self.assertGreater(found["duration_ms"], 60 * 60 * 1000)

    def test_a_queued_zero_byte_file_leaves_the_replay_list(self):
        empty = self.main().path.parent / "empty.jsonl"
        empty.write_bytes(b"")
        db = self.db()
        db.execute("INSERT INTO agent_replay (path, size) VALUES (?, 0)", (str(empty),))
        db.commit()
        self.agents()
        self.assertEqual(self.rows("agent_replay"), [])


class Cursor(base.Agents):
    """The agent cursor follows the file it stands in, and the replay queue follows the cursor."""

    def write(self, main, call_id, name, pad=0):
        entry = {"uuid": "u-fixed", "cwd": "/work/alpha", "timestamp": "2026-11-19T09:00:00Z"}
        use = {"type": "tool_use", "id": call_id, "name": "Edit", "input": {"file_path": name}}
        ask = {"type": "user", "message": {"role": "user", "content": "go"}, "turnOrigin": "human"}
        call = {"type": "assistant", "message": {"role": "assistant", "content": [use]}}
        done = {"type": "tool_result", "tool_use_id": call_id, "content": "ok"}
        back = {"type": "user", "message": {"role": "user", "content": [done]}}
        filler = {"type": "x", "pad": "p" * pad}
        parts = (ask, filler, call, back, filler) if pad else (ask, call, back)
        own = {"uuid": f"u-{call_id}"}  # only the two lines about the edit differ
        text = "".join(
            json.dumps({**entry, **(own if line in (call, back) else {}), **line}) + "\n"
            for line in parts
        )
        main.path.write_text(text)

    def edited(self):
        return sorted(r[0] for r in self.db().execute("SELECT path FROM agent_edits"))

    def test_an_in_place_rewrite_of_equal_length_is_read_again(self):
        main = self.main("rw")
        self.write(main, "k1", "/work/alpha/a.py")
        self.agents()
        self.assertEqual(self.edited(), ["a.py"])
        self.write(main, "k2", "/work/alpha/b.py")
        self.agents()
        self.assertIn("b.py", self.edited())

    def test_an_in_place_rewrite_to_a_longer_file_is_read_again(self):
        main = self.main("rw")
        self.write(main, "k1", "/work/alpha/a.py")
        self.agents()
        self.write(main, "k22", "/work/alpha/bb.py")
        self.agents()
        self.assertIn("bb.py", self.edited())

    def test_an_equal_length_rewrite_between_the_two_samples_is_read_again(self):
        main = self.main("mid")
        self.write(main, "k1", "/work/alpha/a.py", pad=200_000)
        self.agents()
        self.assertEqual(self.edited(), ["a.py"])
        self.write(main, "k2", "/work/alpha/b.py", pad=200_000)
        self.agents()
        self.assertIn("b.py", self.edited())

    def test_a_queued_empty_file_with_a_zero_cursor_leaves_the_replay_list(self):
        empty = self.main().path.parent / "empty.jsonl"
        empty.write_bytes(b"")
        db = self.db()
        db.execute(
            "INSERT INTO agent_cursors (path, inode, read_to) VALUES (?, ?, 0)",
            (str(empty), empty.stat().st_ino),
        )
        db.execute("INSERT INTO agent_replay (path, size) VALUES (?, 0)", (str(empty),))
        db.commit()
        self.agents()
        self.assertEqual(self.rows("agent_replay"), [])
        self.agents()  # a new process
        self.assertEqual(self.rows("agent_replay"), [])
        self.write(self.main("grown"), "k1", "/work/alpha/g.py")
        empty.write_bytes((self.main("grown").path).read_bytes())
        self.agents()
        self.assertEqual(self.rows("agent_replay"), [])
        self.assertIn("g.py", self.edited())

    def test_a_marker_survives_batches_and_a_restart_and_drains_at_its_boundary(self):
        from tabstop.store import connection, runpass

        main = self.main("batches")
        for _ in range(3):
            main.raw(b'{"type": "x", "pad": "' + b"y" * 2_500_000 + b'"}\n')
        boundary = main.path.stat().st_size
        db = self.db()
        db.execute(
            "INSERT INTO agent_replay (path, size) VALUES (?, ?)", (str(main.path), boundary)
        )
        db.commit()
        self.assertTrue(runpass.step(db, main.path, {}))
        marker = self.rows("agent_replay")
        cursor = self.db().execute("SELECT read_to FROM agent_cursors").fetchone()[0]
        self.assertEqual(marker, [(str(main.path), boundary, 1)])
        self.assertTrue(0 < cursor < boundary)
        again = connection.connect(self.db_path)
        self.addCleanup(again.close)
        self.assertFalse(runpass.step(again, main.path, {}))
        self.assertEqual(self.rows("agent_replay"), [])
        self.assertEqual(again.execute("SELECT read_to FROM agent_cursors").fetchone()[0], boundary)
        main.typed("grown after the boundary")
        runpass.read_runs(again, main.path)
        self.assertEqual(self.rows("agent_replay"), [])

    def test_a_growing_file_leaves_the_list_at_the_upgrade_boundary(self):
        from tabstop.store import runpass

        main = self.main("grow")
        boundary = main.path.stat().st_size
        for _ in range(3):
            main.raw(b'{"type": "x", "pad": "' + b"y" * 2_500_000 + b'"}\n')
        db = self.db()
        db.execute(
            "INSERT INTO agent_replay (path, size) VALUES (?, ?)", (str(main.path), boundary)
        )
        db.commit()
        self.assertTrue(runpass.step(db, main.path, {}))
        self.assertEqual(self.rows("agent_replay"), [])

    def test_a_file_that_shrank_below_the_boundary_leaves_the_list(self):
        from tabstop.store import runpass

        main = self.main("shrunk")
        db = self.db()
        size = main.path.stat().st_size
        db.execute(
            "INSERT INTO agent_replay (path, size) VALUES (?, ?)", (str(main.path), size + 500)
        )
        db.commit()
        runpass.read_runs(db, main.path)
        self.assertEqual(self.rows("agent_replay"), [])


class Hashing(base.Agents):
    def big(self, name, lines=5):
        main = self.main(name)
        for _ in range(lines):
            main.raw(b'{"type": "x", "pad": "' + b"y" * 2_500_000 + b'"}\n')
        return main

    def hashed(self, path):
        from tabstop.store import runpass

        total, real = [0], runpass.prefix_digest

        def counted(file, upto, digest=None, begin=0, *rest):
            total[0] += upto - begin
            return real(file, upto, digest, begin, *rest)

        with mock.patch.object(runpass, "prefix_digest", counted):
            runpass.read_runs(self.db(), path)
        return total[0]

    def test_catching_up_a_many_batch_file_hashes_it_once(self):
        main = self.big("catch")
        size = main.path.stat().st_size
        self.assertLessEqual(self.hashed(main.path), size)
        self.assertEqual(self.rows("agent_cursors")[0][2], size)

    def test_a_grown_file_is_checked_once_and_extended_not_hashed_again(self):
        main = self.big("grown", lines=2)
        self.hashed(main.path)
        for _ in range(3):
            main.raw(b'{"type": "x", "pad": "' + b"y" * 2_500_000 + b'"}\n')
        size = main.path.stat().st_size
        self.assertLessEqual(self.hashed(main.path), size)


class Carried(base.Agents):
    def test_a_rewrite_between_two_batches_restarts_the_file(self):
        from tabstop.store import runpass

        main = self.main("carry")
        for _ in range(4):
            main.raw(b'{"type": "x", "pad": "' + b"y" * 2_500_000 + b'"}\n')
        starts, kept = [], runpass.keep

        def watching(db, path, scan, seen, head, found):
            starts.append(scan.settled)
            stored = kept(db, path, scan, seen, head, found)
            if len(starts) == 1:  # rewritten in place, same length, once batch one is stored
                with open(path, "r+b") as file:
                    file.seek(10)
                    file.write(b"Z" * 20)
            return stored

        real_scan, begins = runpass.scan_claude, []

        def scanning(path, start, *rest):
            begins.append(start)
            return real_scan(path, start, *rest)

        with (
            mock.patch.object(runpass, "keep", watching),
            mock.patch.object(runpass, "scan_claude", scanning),
        ):
            runpass.read_runs(self.db(), main.path)
        self.assertGreater(begins.count(0), 1)


class Rollback(base.Agents):
    def test_a_failure_between_the_cursor_and_the_marker_rolls_both_back(self):
        from tabstop.store import connection, runpass

        main = self.main("roll")
        self.write_edit(main)
        db = self.db()
        db.execute("INSERT INTO agent_replay (path, size) VALUES (?, 1)", (str(main.path),))
        db.commit()
        before = {t: self.rows(t) for t in ("agent_cursors", "agent_replay", "agent_edits")}
        with (
            mock.patch.object(runpass, "replay_step", side_effect=RuntimeError("crash")),
            self.assertRaises(RuntimeError),
        ):
            runpass.step(db, main.path, {})
        again = connection.connect(self.db_path)
        self.addCleanup(again.close)
        self.assertEqual({t: self.rows(t) for t in before}, before)
        runpass.read_runs(again, main.path)
        self.assertEqual(self.rows("agent_replay"), [])
        self.assertEqual([r[1] for r in self.rows("agent_edits")], ["a.py"])
        self.assertEqual(self.rows("agent_cursors")[0][2], main.path.stat().st_size)
        runpass.read_runs(again, main.path)
        self.assertEqual(len(self.rows("agent_edits")), 1)

    def write_edit(self, main):
        main.tool_edit("Edit", "/work/alpha/a.py")


class CodexTime(base.Codex):
    def test_touching_an_old_rollout_does_not_move_its_reported_activity(self):
        self.codex_world([cf.task_started(), cf.task_complete(90_000)])
        os.utime(self.rollout, None)
        found = self.sub()
        self.assertTrue(found["last_active_at"].startswith("2026-11-01"))
        self.assertEqual(found["duration_ms"], 90_000)


if __name__ == "__main__":
    unittest.main()
