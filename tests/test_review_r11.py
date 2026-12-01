"""Round eleven of the 0.3.1 review. Erase of a line whose blocks are odd, links on Windows,
exact malformed-record outcomes, and the small fixes."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))


class Links(unittest.TestCase):
    def test_a_test_that_cannot_make_a_link_is_skipped_not_failed(self):
        import test_agents

        names = [
            "test_a_symlinked_subagents_folder_is_never_followed",
            "test_repair_and_the_other_walks_skip_a_linked_subagents_folder_with_a_cursor",
        ]
        suite = unittest.TestSuite()
        for name in names:
            owners = [
                value
                for value in vars(test_agents).values()
                if isinstance(value, type) and name in vars(value)
            ]
            self.assertEqual(len(owners), 1, name)
            suite.addTest(owners[0](name))
        result = unittest.TestResult()
        with mock.patch("os.symlink", side_effect=OSError("A required privilege is not held")):
            suite.run(result)
        self.assertEqual((result.errors, result.failures), ([], []))
        self.assertEqual(len(result.skipped), 2)
        self.assertIn("symbolic links", result.skipped[0][1])


def line_of(content, uuid="r11-1"):
    import json

    return json.dumps({"uuid": uuid, "type": "assistant", "message": {"content": content}})


class OddBlocks(unittest.TestCase):
    """An erased message loses every string whatever its content looks like."""

    def scrub(self, line, refs):
        from tabstop.store import importfiles

        return importfiles._scrub_line(line, set(refs))

    def test_a_null_text_block_does_not_keep_the_text_after_it(self):
        content = [
            {"type": "text", "text": None},
            {"type": "text", "text": "AFTER_secret"},
            {"type": "text", "text": 7},
            {"type": "text"},
        ]
        out = self.scrub(line_of(content), ["r11-1"])
        self.assertIsNotNone(out)
        self.assertNotIn("secret", out)

    def test_content_of_any_shape_is_blanked_by_the_message_id(self):
        shapes = (
            {"type": "text", "text": "ONE_secret"},
            [["TWO_secret"], {"a": [{"b": "THREE_secret"}]}, None, 5],
            [None, "FOUR_secret"],
            {"deep": {"deeper": ["FIVE_secret"]}},
        )
        for content in shapes:
            with self.subTest(content=content):
                out = self.scrub(line_of(content), ["r11-1"])
                self.assertIsNotNone(out)
                self.assertNotIn("secret", out)

    def test_a_message_without_content_is_blanked_by_the_id(self):
        import json

        line = json.dumps({"uuid": "r11-1", "message": "WHOLE_secret"})
        out = self.scrub(line, ["r11-1"])
        self.assertIsNotNone(out)
        self.assertNotIn("secret", out)

    def test_a_note_in_a_later_block_is_erased_past_a_null_block(self):
        from tabstop.core.notes import parse_reply

        content = [
            {"type": "text", "text": None},
            {"type": "text", "text": "tabstop decided: LATER_secret one"},
        ]
        notes = parse_reply(content[1]["text"], "r11-1")[0]
        self.assertTrue(notes)
        out = self.scrub(line_of(content), [notes[0].ref])
        self.assertIsNotNone(out)
        self.assertNotIn("secret", out)

    def test_an_unrelated_odd_message_is_kept(self):
        line = line_of([{"type": "text", "text": None}, {"type": "text", "text": "KEEP"}])
        self.assertIn(self.scrub(line, ["other"]), (None, line))  # None means kept


class SmallFixes(unittest.TestCase):
    def test_popitem_on_an_empty_journal_is_a_key_error(self):
        from tabstop.ingest.runscan import Journal

        with self.assertRaises(KeyError):
            Journal().popitem()
        journal = Journal()
        journal["a"] = 1
        self.assertEqual(journal.popitem(), ("a", 1))
        with self.assertRaises(KeyError):
            journal.popitem()

    def test_read_runs_catches_only_the_expected_faults(self):
        import sqlite3
        from pathlib import Path

        from tabstop.core import jsontext
        from tabstop.store import runpass

        for error in (OSError("gone"), sqlite3.OperationalError("locked"), jsontext.BadJSON("cut")):
            with (
                self.subTest(error=type(error).__name__),
                mock.patch.object(runpass, "step", side_effect=error),
            ):
                self.assertIsNone(runpass.read_runs(None, Path("x")))
        for error in (sqlite3.IntegrityError("x"), sqlite3.DatabaseError("x"), RuntimeError("x")):
            with (
                self.subTest(error=type(error).__name__),
                mock.patch.object(runpass, "step", side_effect=error),
                self.assertRaises(type(error)),
            ):
                runpass.read_runs(None, Path("x"))

    def test_the_two_clean_ups_have_their_own_backoff_stamps(self):
        import sqlite3
        import time

        from tabstop.store import actions, schema

        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL)")
        self.assertIsNotNone(schema)
        self.assertNotEqual(actions.NAMES_FAILED_AT, actions.FILES_FAILED_AT)
        db.execute("INSERT INTO meta VALUES (?, ?)", (actions.NAMES_FAILED_AT, int(time.time())))
        self.assertFalse(
            actions.backed_off(db), "a failed name clean-up does not hold back a retry"
        )
        self.assertTrue(actions.backed_off(db, actions.NAMES_FAILED_AT))
        db.execute("INSERT INTO meta VALUES (?, ?)", (actions.FILES_FAILED_AT, int(time.time())))
        self.assertTrue(actions.backed_off(db))


class HookLog(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"TABSTOP_DB": os.path.join(self.tmp.name, "t.db")})
        patch.start()
        self.addCleanup(patch.stop)
        self.log = Path(self.tmp.name) / "hook-errors.log"

    def fail(self, name):
        from tabstop.hooks import guard

        try:
            raise RuntimeError("x")
        except RuntimeError:
            guard.record_hook_failure(name)

    def test_the_log_is_opened_for_append(self):
        import os

        flags = []
        real = os.open

        def spy(path, flag, *rest):
            if str(path).endswith("hook-errors.log"):
                flags.append(flag)
            return real(path, flag, *rest)

        with mock.patch("os.open", spy):
            self.fail("prompt")
            self.log.write_text("x" * 200_000)  # over the limit, so the next failure starts over
            self.fail("prompt")
        self.assertEqual(len(flags), 2)
        for flag in flags:
            self.assertTrue(flag & os.O_APPEND, flag)

    def test_two_writers_never_lose_or_cut_a_line(self):
        import re
        import threading

        from tabstop.hooks import guard

        def writer(name):
            for _ in range(60):
                self.fail(name)

        with mock.patch.object(guard, "HOOK_LOG_LIMIT", 10**9):
            threads = [threading.Thread(target=writer, args=(name,)) for name in ("aa", "bb")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        lines = self.log.read_text().splitlines()
        self.assertEqual(len(lines), 120)
        self.assertTrue(all(re.search(r" (aa|bb) RuntimeError at ", line) for line in lines))

    def test_two_writers_over_the_limit_leave_only_whole_lines(self):
        import re
        import threading

        from tabstop.hooks import guard

        def writer(name):
            for _ in range(60):
                self.fail(name)

        with mock.patch.object(guard, "HOOK_LOG_LIMIT", 2000):
            threads = [threading.Thread(target=writer, args=(name,)) for name in ("aa", "bb")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        lines = self.log.read_text().splitlines()
        self.assertTrue(lines)
        self.assertTrue(all(re.search(r" (aa|bb) RuntimeError at ", line) for line in lines))
        self.assertLess(self.log.stat().st_size, 2000 + 200)


from linkkit import make_link
from test_cli import CliTest


class LinkedFolders(CliTest):
    def test_status_says_once_how_many_linked_folders_it_skipped(self):
        self.session().ai("tabstop decided: use sqlite")
        away = self.dir / "elsewhere"
        away.mkdir()
        before = self.run_tabstop("status", "alpha")
        self.assertNotIn("linked folder", before.stdout + before.stderr)
        make_link(self.root / "linked-one", away, target_is_directory=True)
        result = self.run_tabstop("status", "alpha")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("1 linked folder skipped"), 1, result.stdout)
        make_link(self.root / "linked-two", away, target_is_directory=True)
        again = self.run_tabstop("status", "alpha")
        self.assertEqual(again.stdout.count("2 linked folders skipped"), 1, again.stdout)

    def test_the_json_status_is_unchanged_by_a_linked_folder(self):
        import json

        self.session().ai("tabstop decided: use sqlite")
        away = self.dir / "elsewhere"
        away.mkdir()
        make_link(self.root / "linked-one", away, target_is_directory=True)
        result = self.run_tabstop("status", "alpha", "--json")
        json.loads(result.stdout)
