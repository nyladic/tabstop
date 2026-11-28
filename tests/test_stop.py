"""The Stop hook: it saves this session's new bytes when a reply ends, and says nothing."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import io
import json
import os
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake as helpers
import tabstop.hooks.catchup as tabstop_catchup
import tabstop.store.batch as tabstop_batch
from tabstop.hooks import catchup, prompt
from tabstop.store import scope
from test_reader import ROOT, ReaderTest, chat, tabstop_reader


class Stop(ReaderTest):
    def stop(self, **data):
        out = io.StringIO()
        with redirect_stdout(out):
            catchup.stop(json.dumps(data))
        return out.getvalue()

    def data(self, fake, session=None):
        return {
            "cwd": "/work/alpha",
            "session_id": session or fake.session,
            "transcript_path": str(fake.path),
        }

    def test_it_prints_nothing_and_exits_zero_even_as_a_real_process(self):
        fake = self.fake("s1")
        chat(fake, 2)
        for stdin in (
            json.dumps(self.data(fake)),
            "not json",
            "",
            json.dumps({"transcript_path": "/no/such/file.jsonl"}),
        ):
            result = subprocess.run(
                [sys.executable, str(ROOT / "tabstop.py"), "stop"],
                input=stdin,
                text=True,
                capture_output=True,
                env=os.environ.copy(),
            )
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertEqual(self.store().execute("SELECT COUNT(*) FROM event_rows").fetchone()[0], 4)

    def test_it_starts_no_reader_and_acknowledges_nothing(self):
        fake = self.fake("s1")
        chat(fake, 2)
        with (
            mock.patch.dict(os.environ, {"TABSTOP_READER": "on"}),
            mock.patch.object(tabstop_reader.subprocess, "Popen") as popen,
        ):
            self.assertEqual(self.stop(**self.data(fake)), "")
        popen.assert_not_called()
        self.assertEqual(self.store().execute("SELECT COUNT(*) FROM delivered").fetchone()[0], 0)

    def test_stop_then_the_next_prompt_hook_never_double_a_row(self):
        fake = self.fake("s1")
        chat(fake, 3)
        self.stop(**self.data(fake))
        db = self.store()
        prompt.prompt_context(db, self.data(fake))
        chat(fake, 1)
        self.stop(**self.data(fake))
        prompt.prompt_context(db, self.data(fake))
        whole = self.full_dump("whole.db")
        self.assertEqual(helpers.dump(db)["events"], whole["events"])
        self.assertEqual(helpers.dump(db)["notes"], whole["notes"])

    def test_a_note_saved_at_stop_reaches_the_ai_at_the_next_prompt_once(self):
        fake = self.fake("s1")
        fake.typed("go")
        fake.ai("Ok.")
        db = self.store()
        prompt.prompt_context(db, self.data(fake))
        fake.typed("next")
        fake.ai("Done.\ntabstop decided: stop saved this, because the reply ended.")
        self.stop(**self.data(fake))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM note_rows").fetchone()[0], 1)
        self.assertIn("stop saved this", prompt.prompt_context(db, self.data(fake)))
        self.assertNotIn("stop saved this", prompt.prompt_context(db, self.data(fake)))

    def test_an_ignored_folder_stays_ignored(self):
        (self.dir / "private").mkdir()
        fake = self.fake("s1", cwd=str(self.dir / "private"))
        chat(fake, 2)
        db = self.store()
        scope.ignore(db, str(self.dir / "private"))
        self.stop(**self.data(fake))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0], 0)

    def test_a_locked_store_gives_up_inside_the_deadline_leaves_nothing_half_written_and_the_next_hook_saves_it(  # noqa: E501
        self,
    ):
        fake = self.fake("s1")
        chat(fake, 3)
        holder = self.store()
        holder.execute("BEGIN IMMEDIATE")
        asked = []
        real_begin = tabstop_batch.begin

        def recording_begin(db, *args, **kwargs):
            try:
                return real_begin(db, *args, **kwargs)
            finally:
                asked.append(db.execute("PRAGMA busy_timeout").fetchone()[0])

        began = time.monotonic()
        with (
            mock.patch("tabstop.store.transactions.LOCK_WAIT_MS", 3000),
            mock.patch("tabstop.store.connection.LOCK_WAIT_MS", 3000),
            mock.patch.object(tabstop_catchup, "PROMPT_SECONDS", 0.4),
            mock.patch.object(tabstop_batch, "begin", recording_begin),
        ):
            self.stop(**self.data(fake))
        # The contract is the wait asked of SQLite: the time left, never the 3 s default.
        # Wall-clock time only has to stay clear of that default (see test_reader.Deadlines).
        self.assertTrue(asked and all(0 < ms <= 400 for ms in asked), asked)
        self.assertLess(time.monotonic() - began, 2.5)
        holder.execute("ROLLBACK")
        db = self.store()
        self.assertEqual(
            [
                db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("event_rows", "note_rows", "sources", "source_ranges")
            ],
            [0, 0, 0, 0],
        )
        prompt.prompt_context(db, self.data(fake))
        self.assertEqual(db.execute("SELECT COUNT(*) FROM event_rows").fetchone()[0], 6)

    def test_a_missing_or_bad_transcript_path_does_nothing(self):
        for data in (
            {"cwd": "/work/alpha", "session_id": "s1"},
            {"transcript_path": "/no/such.jsonl", "session_id": "no"},
            {"transcript_path": str(self.dir), "session_id": self.dir.name},
            {"transcript_path": 5},
        ):
            self.assertEqual(self.stop(**data), "")
        self.assertEqual(self.store().execute("SELECT COUNT(*) FROM sources").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
