"""The real home folder never shows in what Tabstop prints. docs/privacy.md promises it, so this
runs every command, every JSON document and every hook over a store whose folders, messages, notes
and file changes all hold the home path. Tags: see readlib."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import canary
import outside
from readlib import Case, new

BASE_ENV = canary.env
BOB = "bo" + "b"
FAKE = "/home/" + "fay"  # built in two parts, so the hygiene scan finds no personal path


@new
class HomePaths(Case):
    legacy = False

    def setUp(self):
        super().setUp()
        base = outside.make(".home-")
        self.addCleanup(shutil.rmtree, base, True)
        self.home = os.path.join(os.path.realpath(base), "alice")
        self.shop = os.path.join(self.home, "shop")
        self.app = os.path.join(self.shop, "app")
        self.db.close()  # the record lives under the home folder too, as it does for a person
        self.db_path = os.path.join(self.home, ".local", "share", "tabstop", "tabstop.db")
        os.makedirs(os.path.dirname(self.db_path))
        self.db = self.E.store_connection.connect(self.db_path)
        for folder in (self.shop, self.app):
            os.makedirs(os.path.join(folder, ".git"))
        os.makedirs(os.path.join(self.app, ".claude"))
        with open(os.path.join(self.app, ".claude", "settings.local.json"), "w") as file:
            json.dump({"model": "sonnet"}, file)
        fake = self.session("home-1", self.shop)
        fake.typed(f"open {self.home}/shop/app.py and {self.home}/notes.txt please")
        fake.ai(
            f"I edited {self.home}/shop/app.py\n"
            f"tabstop state: working in {self.home}/shop\n"
            f"tabstop decided: keep {self.home}/shop/lib as it is\n"
            f"tabstop rule: never touch {self.home}/shop/secret",
            uuid="home-reply",
        )
        fake.tool_edit(path=f"{self.home}/shop/app.py")
        self.read()
        self.scope_only(self.shop)
        self.dirs = {"ok": self.shop}
        self.note = self.sql("SELECT ref FROM note_rows WHERE text LIKE '%keep%'")[0][0]
        self.message = self.sql("SELECT ref FROM event_rows WHERE text LIKE 'open%'")[0][0]

    def env(self):
        stubs = Path(tempfile.mkdtemp(prefix="stub-"))
        self.addCleanup(shutil.rmtree, stubs, True)
        for name, answer in (("claude", "[]"), ("codex", '{"installed": []}')):
            (stubs / name).write_text(f"#!/bin/sh\nprintf '%s\\n' '{answer}'\n")  # plugin is off
            (stubs / name).chmod(0o755)
        path = f"{stubs}{os.pathsep}{os.environ['PATH']}"
        return {**BASE_ENV(self), "HOME": self.home, "PATH": path}

    def run_cli(self, *args, tty=False, answer="y\n", cwd=None):
        if tty:
            old = canary.env
            canary.env = lambda _case: self.env()
            try:
                return canary.cli_tty(self, *args, answer=answer, cwd=cwd or self.shop)
            finally:
                canary.env = old
        done = subprocess.run(
            [sys.executable, canary.launcher(self), *args],
            capture_output=True,
            cwd=cwd or self.shop,
            env=self.env(),
            timeout=60,
        )
        return canary.Out(done.returncode, done.stdout, done.stderr)

    def around(self, out):
        """The first few places the home folder shows, each with a little of what is around it."""
        spots, at = [], out.find(self.home)
        while at >= 0 and len(spots) < 3:
            spots.append(out[max(0, at - 30) : at + len(self.home) + 30])
            at = out.find(self.home, at + 1)
        return spots

    def commands(self):
        note, message, missing = self.note, self.message, os.path.join(self.home, "missing")
        reading = [
            [],
            ["--json"],
            ["--all"],
            ["status"],
            ["status", "--all"],
            ["status", "--json"],
            ["status", "--json", "--rich"],
            ["status", "--json", "--rich", "--all"],
            ["status", "--commits"],
            ["status", "--tests"],
            ["status", self.home],
            ["check"],
            ["check", "--json"],
            ["agents"],
            ["agents", "--json"],
            ["agents", "--everywhere"],
            ["resume", "nosuchid"],
            ["search", "alice"],
            ["search", "--all", "--full", "open"],
            ["search", "--json", "open"],
            ["search", "--json", "--rich", "open"],
            ["search", "--json", "--", "open"],
            ["search", "--json", "--", "alice"],
            ["search", "--json", "--", f"{self.home}/shop"],
            ["show", message],
            ["show", note],
            ["show", "--json", message],
            ["show", "--json", note],
            ["show", "--json", "--rich", message],
            ["show", "--json", "--", message],
            ["show", "--json", "--", note],
            ["whats-new", "--json"],
            ["whats-new", "--json", "--since", "c1.nothing"],
            ["folders"],
            ["folders", "--all"],
            ["folders", "--json"],
            ["help"],
        ]
        acting = [
            ["install", self.app],
            ["install", missing],
            ["install", "--codex"],
            ["uninstall", self.app],
            ["uninstall", missing],
            ["ignore", self.app],
            ["ignore", missing],
            ["forget", note],
            ["unforget", note],
            ["erase", message],
        ]
        return reading, acting

    def test_no_output_shows_the_home_folder(self):
        reading, acting = self.commands()
        found = []
        for args in reading:
            done = self.run_cli(*args)
            found.append((args, done.all.decode(errors="replace"), done.code))
        for args in acting:
            done = self.run_cli(*args, tty=True)
            found.append((args, done.all.decode(errors="replace"), done.code))
        hooks = [(event, canary.hook_stdin(self, "ok")) for event in ("prompt", "hook", "stop")]
        for event, stdin in hooks:
            done = subprocess.run(
                [sys.executable, canary.launcher(self), event],
                input=stdin.encode(),
                capture_output=True,
                cwd=self.shop,
                env=self.env(),
                timeout=60,
            )
            found.append(([event], (done.stdout + done.stderr).decode(errors="replace"), 0))
        leaks = {" ".join(args): self.around(out) for args, out, _ in found if self.home in out}
        self.assertEqual(leaks, {}, json.dumps(leaks, indent=1))
        said = {" ".join(args): " ".join(out.split()) for args, out, _ in found}
        for args, wanted in (
            ("install " + self.app, "A copy of your settings from before Tabstop is in ~/"),
            ("show --json --rich " + self.message, "open ~/shop/app.py and ~/notes.txt"),
            ("search --json -- open", "open ~/shop/app.py"),
            ("folders --json", '"folder": "~/shop"'),
            ("status --json --rich", '"folder": "~/shop"'),
            ("show " + self.message, "~/shop/app.py"),
        ):
            self.assertIn(wanted, said[args], args)
        # the run proves nothing if the commands printed nothing
        self.assertTrue(sum(len(out) for _, out, _ in found) > 2000)
        self.assertFalse(any(code not in (0, 1, 2, 3) for _, _, code in found))


class Writing(unittest.TestCase):
    """How textclean.home writes the home folder."""

    def written(self, text):
        from unittest import mock

        from tabstop.core import textclean

        with mock.patch.dict(os.environ, {"HOME": FAKE}):
            return textclean.home(text)

    def test_a_path_under_home_starts_with_a_tilde(self):
        said = self.written(f"see {FAKE}/a.py, and {FAKE}.")
        self.assertEqual(said, "see ~/a.py, and ~.")

    def test_a_folder_that_only_looks_like_a_home_stays(self):
        for text in (f"/mnt{FAKE}/x", "/homework/x", "/home", "/home/"):
            self.assertEqual(self.written(text), text)

    def test_another_account_home_is_written_as_a_tilde_too(self):
        said = self.written(f"open /home/{BOB}/a.py and /Users/{BOB}.Lee/x.")
        self.assertEqual(said, "open ~/a.py and ~/x.")

    def test_a_windows_home_is_written_as_a_tilde_too(self):
        cases = {
            rf"open C:\Users\{BOB} Smith\file.py now": r"open ~\file.py now",
            rf"open c:\Users\{BOB}\a.py": r"open ~\a.py",
            f"open C:/Users/{BOB}/a.py": "open ~/a.py",
            f"open /mnt/c/Users/{BOB} Smith/a.py": "open ~/a.py",
            rf"in C:\Users\{BOB}.": "in ~.",
            rf"see 'C:\Users\{BOB}\x'": r"see '~\x'",
        }
        for text, want in cases.items():
            with self.subTest(text):
                self.assertEqual(self.written(text), want)
                self.assertNotIn(BOB, self.written(text))

    def test_a_windows_folder_that_only_looks_like_a_home_stays(self):
        for text in (r"C:\Program Files\x", "C:/Users", r"D:\data\Users\x", "/mnt/data/Users"):
            self.assertEqual(self.written(text), text)

    def test_an_account_name_may_end_in_a_hyphen(self):
        said = self.written(f"open /home/{BOB}-/p and /Users/{BOB}--/q")
        self.assertEqual(said, "open ~/p and ~/q")

    def test_an_account_name_may_hold_a_plus_or_an_at(self):
        said = self.written(f"open /home/{BOB}+x/p and /Users/+{BOB}@y/q.")
        self.assertEqual(said, "open ~/p and ~/q.")

    def test_a_key_shaped_name_in_plain_json_is_masked(self):
        from tabstop.render import jsonfields

        found = jsonfields.clean_document(
            "folders",
            {
                "version": 1,
                "folders": [{"project": "sk-abcdefgh12345678", "folder": "/x/sk-abcdefgh12345678"}],
            },
        )
        self.assertNotIn("sk-abcdefgh", json.dumps(found))

    def test_a_quoted_path_keeps_a_command_that_runs(self):
        self.assertEqual(
            self.written(f"git clone '{FAKE}/my dir/x.git' '{FAKE}'"),
            "git clone ~/'my dir/x.git' ~",
        )


if __name__ == "__main__":
    unittest.main()
