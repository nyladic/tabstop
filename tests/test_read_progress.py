"""A long read shows how far it has got, on a real terminal only, and leaves no trace when done."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from tabstop.cli import output
from tabstop.store import reader as store_reader
from tabstop.store import scope
from test_scope import ScopeTest

GB = 1024**3


class Screen(io.StringIO):
    def __init__(self, terminal=True):
        super().__init__()
        self.terminal = terminal

    def isatty(self):
        return self.terminal


class Line(unittest.TestCase):
    def test_a_long_read_says_how_far_it_has_got_and_clears_the_line(self):
        screen = Screen()
        progress = output.ReadProgress(screen)
        progress(int(1.2 * GB), int(3.3 * GB))
        self.assertEqual(screen.getvalue(), "\rReading past sessions (1.2 of 3.3 GB)")
        progress.close()
        self.assertTrue(screen.getvalue().endswith("\r" + " " * 37 + "\r"))

    def test_below_a_gigabyte_it_counts_megabytes(self):
        self.assertEqual(output.read_amount(310 * 1024**2, 900 * 1024**2), "310 of 900 MB")

    def test_a_short_read_shows_nothing(self):
        screen = Screen()
        progress = output.ReadProgress(screen)
        progress(1, output.ReadProgress.SHOWN_FROM - 1)
        progress.close()
        self.assertEqual(screen.getvalue(), "")

    def test_a_pipe_shows_nothing(self):
        screen = Screen(terminal=False)
        output.ReadProgress(screen)(GB, 2 * GB)
        self.assertEqual(screen.getvalue(), "")

    def test_json_shows_nothing(self):
        screen = Screen()
        output.set_json_mode(True)
        self.addCleanup(output.set_json_mode, False)
        output.ReadProgress(screen)(GB, 2 * GB)
        self.assertEqual(screen.getvalue(), "")

    def test_a_narrow_terminal_keeps_only_the_amount(self):
        screen = Screen()
        with mock.patch.object(
            output.shutil, "get_terminal_size", return_value=os.terminal_size((30, 24))
        ):
            output.ReadProgress(screen)(GB, 2 * GB)
        self.assertEqual(screen.getvalue(), "\r1.0 of 2.0 GB")

    def test_after_the_terminal_narrows_no_line_is_wider_than_it(self):
        screen = Screen()
        progress = output.ReadProgress(screen)
        wide, narrow = os.terminal_size((80, 24)), os.terminal_size((10, 24))
        with mock.patch.object(output.shutil, "get_terminal_size", return_value=wide):
            progress(GB, 2 * GB)
        with mock.patch.object(output.shutil, "get_terminal_size", return_value=narrow):
            progress(int(1.5 * GB), 2 * GB)
            progress.close()
        frames = screen.getvalue().split("\r")[2:]
        self.assertTrue(frames and all(len(frame) < 10 for frame in frames), frames)

    def test_stopping_with_ctrl_c_clears_the_line(self):
        from tabstop.cli import main

        screen = Screen()

        def read_then_stop(*_args, on_progress=None, **_kwargs):
            if on_progress:
                on_progress(GB, 2 * GB)
                raise KeyboardInterrupt

        with (
            mock.patch.object(main.sys, "stderr", screen),
            mock.patch.object(output.sys, "stderr", screen),
            mock.patch.object(main.scope, "scope_folders", return_value=["/somewhere"]),
            mock.patch.object(main.store_reader, "read_all", side_effect=read_then_stop),
            self.assertRaises(KeyboardInterrupt),
        ):
            main.run_with_store("overview", None, False)
        self.assertIn("Reading past sessions", screen.getvalue())
        self.assertTrue(screen.getvalue().endswith(" \r"))


class Counting(ScopeTest):
    def setUp(self):
        super().setUp()
        from tabstop.store import connection

        self.db = connection.connect(self.dir / "unit.db")
        self.db.execute("DELETE FROM read_scope")
        self.addCleanup(self.db.close)

    def test_the_count_climbs_to_every_byte_of_both_passes(self):
        sizes = []
        for name in ("s1", "s2"):
            fake = self.talk(self.shop, name, f"{name} word")
            sizes.append(fake.path.stat().st_size)
        scope.add_scope(self.db, str(self.shop))
        told = []
        store_reader.read_all(self.db, self.root, on_progress=lambda *at: told.append(at))
        self.assertEqual(told[-1], (2 * sum(sizes), 2 * sum(sizes)))
        self.assertEqual([done for done, _ in told], sorted(done for done, _ in told))

    def test_a_long_transcript_is_counted_while_it_is_read(self):
        fake = self.talk(self.shop, "s1", *[f"word{number} " * 40 for number in range(400)])
        size = fake.path.stat().st_size
        scope.add_scope(self.db, str(self.shop))
        told = []
        with (
            mock.patch.object(store_reader, "BATCH_BYTES", size // 4),
            mock.patch("tabstop.store.batch.BATCH_BYTES", size // 4),
        ):
            store_reader.read_all(self.db, self.root, on_progress=lambda *at: told.append(at))
        during_notes = [done for done, _ in told if 0 < done < size]
        self.assertGreater(len(during_notes), 1, told[:8])

    def test_a_second_read_has_nothing_to_count(self):
        self.talk(self.shop, "s1", "alpha")
        scope.add_scope(self.db, str(self.shop))
        store_reader.read_all(self.db, self.root)
        told = []
        store_reader.read_all(self.db, self.root, on_progress=lambda *at: told.append(at))
        self.assertEqual(told, [])

    def test_a_subagent_file_queued_by_an_upgrade_counts_from_its_start(self):
        fake = self.talk(self.shop, "s1", "alpha")
        deeper = fake.path.parent / "s1" / "subagents" / "agent-a.jsonl"
        deeper.parent.mkdir(parents=True)
        deeper.write_text(fake.path.read_text())
        scope.add_scope(self.db, str(self.shop))
        store_reader.read_all(self.db, self.root, subagents=True)
        self.db.execute(
            "INSERT INTO agent_replay (path, size) VALUES (?, ?)",
            (str(deeper), deeper.stat().st_size),
        )
        self.db.commit()
        told = []
        store_reader.read_all(
            self.db, self.root, subagents=True, on_progress=lambda *at: told.append(at)
        )
        self.assertEqual(told[-1], (deeper.stat().st_size, deeper.stat().st_size))


if __name__ == "__main__":
    unittest.main()
