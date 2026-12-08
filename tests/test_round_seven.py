"""Small findings of the round-seven pre-check: Codex answers of an odd shape, trust left behind,
which program a hook line starts, and what a Codex hook with no or a wrong session says."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tabstop.cli import codex_trust, settings
from tabstop.hooks import catchup

THREAD = "01234567-89ab-cdef-0123-456789abcdef"


class Shapes(unittest.TestCase):
    def test_a_list_of_an_odd_shape_is_no_hook_and_never_a_crash(self):
        for answer in ({"data": 5}, {"data": [{"hooks": 7}]}, {"data": [3, {"hooks": [4]}]}):
            with (
                self.subTest(answer=answer),
                mock.patch.object(codex_trust, "talk", return_value=[answer]),
            ):
                self.assertEqual(codex_trust.listed("/h"), [])

    def test_an_answer_that_lists_none_of_ours_is_not_listed_not_unknown(self):
        with mock.patch.object(codex_trust, "listed", return_value=[]):
            self.assertEqual(codex_trust.state("/h"), codex_trust.NOT_LISTED)
        with mock.patch.object(codex_trust, "listed", side_effect=codex_trust.Unavailable("x")):
            self.assertEqual(codex_trust.state("/h"), codex_trust.UNKNOWN)

    def test_untrust_says_none_when_codex_could_not_be_asked(self):
        with mock.patch.object(codex_trust, "listed", side_effect=codex_trust.Unavailable("x")):
            self.assertIsNone(codex_trust.untrust("/h"))
        with mock.patch.object(codex_trust, "listed", return_value=[]):
            self.assertEqual(codex_trust.untrust("/h"), 0)


class Programs(unittest.TestCase):
    def test_a_hook_line_is_compared_by_real_path_not_by_spelling(self):
        tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="rs")))
        script = tmp / "tabstop.py"
        script.write_text("")
        link = tmp / "alias.py"
        os.symlink(script, link)
        mine = f"{sys.executable} {script}"
        self.assertTrue(settings.runs_by(f"{sys.executable} {link} session-start x", mine))
        self.assertTrue(settings.runs_by(f"'{sys.executable}' '{script}' stop x", mine))
        self.assertFalse(settings.runs_by(f"{sys.executable} {tmp}/other.py stop x", mine))
        self.assertFalse(settings.runs_by("python -m tabstop stop x", mine))


class CodexHooks(unittest.TestCase):
    def read(self, data):
        with (
            mock.patch.object(catchup, "_record_mismatch") as record,
            mock.patch.object(catchup, "read_codex", return_value="") as read,
            mock.patch.object(catchup.codex_input, "adapt"),
        ):
            return catchup.read_own(None, data, 1e12), record, read

    def test_a_codex_hook_with_no_rollout_says_nothing(self):
        said, _, _ = self.read({"session_id": THREAD, "turn_id": "t1"})
        self.assertEqual(said, "")
        said, _, _ = self.read({"session_id": THREAD})
        self.assertIn("was not given", said)  # a Claude hook with none still says so

    def test_a_codex_hook_naming_another_thread_is_recorded_and_still_read(self):
        path = f"/h/sessions/rollout-2026-11-01T10-00-00-{THREAD}.jsonl"
        _, record, read = self.read({"session_id": "other", "transcript_path": path})
        record.assert_called_once()
        read.assert_called_once()
        _, record, _ = self.read({"session_id": THREAD, "transcript_path": path})
        record.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class Costs(unittest.TestCase):
    def test_finding_what_an_erase_reaches_scans_no_table(self):
        from tabstop.store import codex_store
        from test_sync_import_scope import memory_db

        db = memory_db()
        plan = " ".join(
            row[3]
            for row in db.execute("EXPLAIN QUERY PLAN " + codex_store.DOOMED_ROWS, ("a", "b"))
        )
        self.assertNotIn("SCAN event_rows", plan)  # a guard, the OR form plans the same way
        self.assertEqual(codex_store.doomed_for(db, "a"), ([], {}))


class Quoting(unittest.TestCase):
    def test_a_printed_folder_reads_back_as_that_one_folder(self):
        import shlex

        from tabstop.cli.output import command_path

        for folder in (
            "/srv/my shop",
            "/srv/it's",
            "/srv/a$b",
            "/srv/a`b`",
            "/srv/a;b",
            "/srv/a&b",
        ):
            with self.subTest(folder=folder):
                self.assertEqual(shlex.split(command_path(folder)), [folder])
