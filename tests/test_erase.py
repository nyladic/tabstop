"""Erase must read the result of its checkpoint and keep a mark until the journal is clean. Tags:
see readlib."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import pty
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

from readlib import Case, new

ROOT = Path(__file__).resolve().parent.parent
SECRET = "PRIVATE_TEXT_9f3c"
DEAD_CHECKPOINT = (
    "import os, sys\n"
    "sys.path.insert(0, %r)\n"
    "from tabstop.store import actions, checkpoint, connection\n"
    "db = connection.connect(%r)\n"
    "checkpoint.settle = lambda *a, **k: os._exit(9)\n"
    "actions.erase(db, %r)\n"
)


class Erase(Case):
    legacy = False

    def stored(self):
        """A store holding one note whose text is still in the journal, and the note's ID."""
        self.talk("s1", "/work/alpha", f"tabstop open: {SECRET}")
        self.read()
        return self.sql("SELECT ref FROM note_rows")[0][0]

    def bytes_left(self) -> bool:
        # another process reads the files, since closing a file here would drop this process's locks
        code = (
            "import sys, pathlib\n"
            "p = sys.argv[1]\n"
            "files = [pathlib.Path(p), pathlib.Path(p + '-wal')]\n"
            "sys.exit(0 if any(sys.argv[2].encode() in f.read_bytes() for f in files "
            "if f.exists()) else 1)\n"
        )
        run = subprocess.run([sys.executable, "-c", code, str(self.db_path), SECRET])
        return run.returncode == 0

    def owed(self, db=None) -> int:
        return self.E.store_meta.meta_value(db or self.db, "checkpoint_owed") or 0

    def hold_reader(self):
        holder = self.E.store_connection.connect(self.db_path)
        self.addCleanup(holder.close)
        holder.execute("BEGIN")
        holder.execute("SELECT count(*) FROM event_rows").fetchall()
        return holder

    def cli_erase(self, ref):
        env = dict(os.environ, TABSTOP_DB=str(self.db_path), TABSTOP_TRANSCRIPTS=str(self.root))
        master, slave = pty.openpty()  # erase runs only from a terminal
        try:
            run = subprocess.run(
                [sys.executable, str(ROOT / "tabstop.py"), "erase", ref, "--yes"],
                capture_output=True,
                text=True,
                env=env,
                cwd=str(self.dir),
                stdin=slave,
            )
        finally:
            os.close(master)
            os.close(slave)
        return run.stdout + run.stderr

    @new
    def test_busy_checkpoint_warns_and_retries(self):
        ref = self.stored()
        self.assertTrue(self.bytes_left(), "the premise: the text is in the journal before erase")
        holder = self.hold_reader()
        said = self.cli_erase(ref)
        self.assertIn("gone from the record", said)
        self.assertIn("old bytes stay in the store's journal", said)
        self.assertIn("other Tabstop commands finish", said)
        self.assertGreater(self.owed(), 0, "the mark stays while the journal holds the text")
        self.assertTrue(self.bytes_left(), "a reader keeps the old bytes in the journal")
        holder.execute("ROLLBACK")
        holder.close()
        fresh = self.E.store_connection.connect(self.db_path)  # the next command opens the store
        self.addCleanup(fresh.close)
        self.assertEqual(self.owed(fresh), 0, "the retry clears the mark")
        self.assertFalse(self.bytes_left(), "and the old bytes are gone")

    @new
    def test_kill_after_commit_still_checkpoints(self):
        ref = self.stored()
        code = DEAD_CHECKPOINT % (str(ROOT / "src"), str(self.db_path), ref)
        run = subprocess.run([sys.executable, "-c", code], env=dict(os.environ), cwd=str(self.dir))
        self.assertEqual(run.returncode, 9, "the process died between commit and checkpoint")
        raw = sqlite3.connect(str(self.db_path))
        self.addCleanup(raw.close)
        owed = raw.execute("SELECT value FROM meta WHERE key = 'checkpoint_owed'").fetchone()
        self.assertTrue(owed and owed[0] > 0, "the mark survived the kill")
        raw.close()
        fresh = self.E.store_connection.connect(self.db_path)
        self.addCleanup(fresh.close)
        self.assertEqual(self.owed(fresh), 0)
        self.assertFalse(self.bytes_left())

    @new
    def test_erase_during_retry_keeps_its_checkpoint(self):
        ref = self.stored()
        checkpoint = self.E.store_checkpoint
        self.E.store_actions.erase(self.db, ref)
        self.assertEqual(self.owed(), 0)
        other = self.E.store_connection.connect(self.db_path)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        checkpoint.owe(other)
        other.execute("COMMIT")
        real, landed = checkpoint.run, []

        def between(db, wait):
            result = real(db, wait)
            if not landed:  # an erase commits after the checkpoint and before the mark is cleared
                landed.append(1)
                other.execute("BEGIN IMMEDIATE")
                checkpoint.owe(other)
                other.execute("COMMIT")
            return result

        checkpoint.run = between
        self.addCleanup(setattr, checkpoint, "run", real)
        self.assertTrue(checkpoint.settle(self.db), "the checkpoint it ran was full")
        self.assertEqual(self.owed(), 2, "the erase that landed in between keeps its own mark")
        checkpoint.run = real
        self.assertTrue(checkpoint.settle(self.db))
        self.assertEqual(self.owed(), 0)


if __name__ == "__main__":
    unittest.main()
