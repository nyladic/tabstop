"""The store guard: a test never touches a real store, and every test module pins the clock."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))


from linkkit import make_link
from tabstop.store import connection, errors


def snapshot(*folders):
    """Every entry under the folders with its mtime, so any create, delete or write shows."""
    seen = {}
    for folder in folders:
        for here, dirs, files in os.walk(folder):
            for name in [*dirs, *files, "."]:
                path = os.path.join(here, name)
                if os.path.lexists(path):
                    seen[path] = os.lstat(path).st_mtime_ns
    return seen


class Fake(unittest.TestCase):
    def setUp(self):
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-guard-")))
        self.addCleanup(self.rmtree)
        self.home = self.dir / "home"
        self.share = self.home / ".local" / "share"
        self.new = self.share / "tabstop"
        self.stand_in = (
            self.dir / "real-home"
        )  # stands in for the real home, which no test ever needs
        self.stand_in.mkdir()
        self.env = {key: value for key, value in os.environ.items() if key != "TABSTOP_DB"}
        self.env.update(
            {
                "HOME": str(self.home),
                "TABSTOP_TEST_REAL_HOME": str(self.stand_in),
                "TABSTOP_TEST_GUARD": "1",
                "TABSTOP_READER": "off",
                "TABSTOP_TRANSCRIPTS": str(self.dir / "empty"),
            }
        )

    def rmtree(self):
        subprocess.run(["chmod", "-R", "u+rwx", str(self.dir)])
        subprocess.run(["rm", "-rf", str(self.dir)])

    def tabstop(self, *arguments, stdin="", env=None):
        return subprocess.run(
            [sys.executable, str(ROOT / "tabstop.py"), *arguments],
            input=stdin,
            text=True,
            capture_output=True,
            env=env or self.env,
            timeout=60,
        )


class Guard(Fake):
    def setUp(self):
        super().setUp()
        self.protected = self.stand_in / ".local" / "share" / "tabstop"
        self.alias = self.dir / "alias"
        # a symlinked route to the protected folders
        make_link(self.alias, self.stand_in / ".local" / "share")

    def spied(self, call):
        names = (
            ("os.open", os.open),
            ("os.mkdir", os.mkdir),
            ("os.makedirs", os.makedirs),
            ("os.chmod", os.chmod),
            ("os.rename", os.rename),
            ("os.replace", os.replace),
            ("builtins.open", open),
            ("sqlite3.connect", sqlite3.connect),
        )
        spies = {name: mock.patch(name, wraps=real) for name, real in names}
        started = {name: spy.start() for name, spy in spies.items()}
        try:
            with self.assertRaises(errors.RealStoreInTest):
                call()
        finally:
            for spy in spies.values():
                spy.stop()
        self.assertEqual(
            {name: spy.call_count for name, spy in started.items() if spy.call_count}, {}
        )

    def test_guard_refuses_real_paths_before_any_fs_access(self):
        env = {**self.env, "HOME": str(self.stand_in)}
        before = snapshot(self.stand_in)
        with mock.patch.dict(os.environ, env, clear=True):
            self.spied(connection.connect)  # the default path
            self.spied(lambda: connection.connect(self.protected / "x.db"))  # an explicit path
            self.spied(
                lambda: connection.connect(self.alias / "tabstop" / "x.db")
            )  # a symlink alias
        self.assertEqual(snapshot(self.stand_in), before)
        self.assertFalse((self.stand_in / ".local").exists())

    def test_guard_is_off_without_the_guard_variable(self):
        env = {key: value for key, value in self.env.items() if key != "TABSTOP_TEST_GUARD"}
        with mock.patch.dict(os.environ, env, clear=True):
            db = connection.connect(self.stand_in / ".local" / "share" / "tabstop" / "x.db")
            db.close()


class Helpers(unittest.TestCase):
    def modules(self):
        return sorted((ROOT / "tests").glob("test_*.py"))

    def test_subprocess_helpers_carry_guard(self):
        self.assertEqual(os.environ.get("TABSTOP_TEST_GUARD"), "1")
        self.assertTrue(os.environ.get("TABSTOP_TEST_REAL_HOME"))
        self.assertTrue(os.environ.get("TABSTOP_DB"))
        loose = []
        for module in self.modules():
            text = module.read_text()
            lines = text.splitlines()
            for number, line in enumerate(lines, 1):
                built = re.match(r"\s*(?:self\.env|env)\s*=\s*(.*)", line)
                if built and built.group(1).startswith(("{", "dict(")):
                    statement = built.group(1)  # the formatter may spread it over several lines
                    follow = number
                    while statement.count("(") + statement.count("{") > statement.count(
                        ")"
                    ) + statement.count("}") and follow < len(lines):
                        statement += " " + lines[follow].strip()
                        follow += 1
                if (
                    built
                    and built.group(1).startswith(("{", "dict("))
                    and not re.search(r"os\.environ|self\.env|\.items\(\)", statement)
                    # a hand-built environment is only fine when it is patched onto os.environ,
                    # never handed whole to a child
                    and "mock.patch.dict(os.environ, env" not in text
                ):
                    loose.append(f"{module.name}:{number}: {line.strip()}")
        self.assertEqual(loose, [])

    def test_every_test_module_imports_clock_first(self):
        for module in self.modules():
            text = module.read_text()
            clock_at = re.search(r"^\s*(?:import clock|from tests import clock)", text, re.M)
            product = re.search(r"^(?:import tabstop|from tabstop)", text, re.M)
            self.assertTrue(clock_at, module.name)
            if product:
                self.assertLess(clock_at.start(), product.start(), module.name)


if __name__ == "__main__":
    unittest.main()


class ReaderLockGuard(unittest.TestCase):
    """The reader lock sits beside the store, so taking it must be refused under the guard before
    anything is created or opened there."""

    def test_reader_lock_refuses_a_real_store_path_before_opening(self):
        import tempfile
        from unittest import mock

        from tabstop.ingest import reader as tabstop_reader

        with tempfile.TemporaryDirectory() as home:
            real = Path(home) / ".local" / "share" / "tabstop"
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "TABSTOP_TEST_GUARD": "1",
                        "TABSTOP_TEST_REAL_HOME": home,
                        "TABSTOP_DB": str(real / "tabstop.db"),
                    },
                ),
                mock.patch("os.open", side_effect=AssertionError("opened")) as opened,
                mock.patch.object(Path, "mkdir", side_effect=AssertionError("made")) as made,
            ):
                with self.assertRaises(errors.RealStoreInTest):
                    tabstop_reader.try_lock()
                opened.assert_not_called()
                made.assert_not_called()
            self.assertFalse(real.exists())


class ClockPin(unittest.TestCase):
    """The test clock keeps local time between 04:00 and 21:00 with the smallest shift, so relative
    fixtures stay on today and
    fixed 09:00Z fixtures stay on their own day."""

    def test_every_minute_of_the_day_lands_in_the_window_with_a_small_shift(self):
        try:
            import clock
        except ModuleNotFoundError:
            from tests import clock
        for minute in range(24 * 60):
            shift = clock.shift_for(minute)
            local = minute + shift
            self.assertTrue(clock.EARLIEST <= local <= clock.LATEST, (minute, shift))
            self.assertGreaterEqual(
                local - 9 * 60, 0, minute
            )  # fixtures nine hours back are still today
            noon = 12 * 60 - minute  # the shift the old pin chose
            noon = noon - 24 * 60 if noon > 14 * 60 else noon + 24 * 60 if noon < -12 * 60 else noon
            self.assertLessEqual(
                abs(shift), abs(noon), minute
            )  # never a bigger move for fixed-time fixtures
            self.assertTrue(shift == 0 or (shift > 0) == (noon > 0), minute)

    def test_the_pin_sets_tz_from_the_clock(self):
        try:
            import clock
        except ModuleNotFoundError:
            from tests import clock
        from datetime import datetime

        clock.pin_noon()
        local = datetime.now().astimezone()
        minute = local.hour * 60 + local.minute
        self.assertTrue(clock.EARLIEST - 1 <= minute <= clock.LATEST + 1, local)
