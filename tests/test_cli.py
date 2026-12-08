"""The command and the session-start hook, run the way Claude runs them: as a separate process."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import os
import pty
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from globalkit import old_global_install

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))


import tabstop.ingest.reader as tabstop_reader
from fake import FakeSession
from fake import seed as fake_seed
from linkkit import make_link
from tabstop.cli import help
from tabstop.cli.commands import search
from tabstop.core import textclean
from tabstop.core.projects import HOOK_MARK
from tabstop.hooks import prompt
from tabstop.render import card, overview
from tabstop.store import connection, meta

# The commands under test read the real clock. An hour back keeps fake turns, which add a minute per
# entry, in the past.
RECENT = datetime.now(timezone.utc) - timedelta(hours=1)
# How old a note looks. It says "1d ago" in the first hour of a day, or if midnight passes during
# the run.
AGE = re.compile(r"\b(today|\d+d ago)\b")


def tool_path(folder, with_tabstop):
    """A PATH of one folder holding only git and sh, plus a stub tabstop when asked, so whether
    tabstop is a command never depends on the machine running the tests."""
    folder.mkdir(exist_ok=True)
    for tool in ("git", "sh"):
        found = shutil.which(tool)
        if found and not (folder / tool).exists():
            make_link(folder / tool, found)
    for tool, answer in (("claude", "[]"), ("codex", '{"installed": []}')):
        asker = folder / tool  # a tool that answers "no plugin", so install can decide
        if not asker.exists():
            asker.write_text(f"#!/bin/sh\nprintf '%s\\n' '{answer}'\n")
            asker.chmod(0o755)
    stub = folder / "tabstop"
    if with_tabstop and not stub.exists():
        stub.write_text("#!/bin/sh\n")
        stub.chmod(0o755)
    if not with_tabstop and stub.exists():
        stub.unlink()
    return str(folder)


def path_without_agents(path: str) -> str:
    """The inherited PATH minus every folder that holds a real claude or codex, so a test that
    removes its stubs finds no such tool on a machine that has one, as on CI."""
    kept = [
        folder
        for folder in path.split(os.pathsep)
        if not any(os.access(os.path.join(folder, tool), os.X_OK) for tool in ("claude", "codex"))
    ]
    return os.pathsep.join(kept)


def short_base() -> str | None:
    """A folder whose real path is short, so paths printed in screens stay on one line."""
    return os.environ.get("TABSTOP_TEST_SANDBOX")  # the run's own short root, not the shared /tmp


class CliTest(unittest.TestCase):
    seeded = True  # a new store reads nothing; most tests start from one that reads everything

    def setUp(self):
        # Screens wrap at 96 columns and Tabstop names every folder by its real path, so the
        # fixture is a short real folder: macOS temp folders are long and sit behind /var links.
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-cli-", dir=short_base())))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root = self.dir / "projects"
        self.root.mkdir()
        self.db_path = self.dir / "cli.db"
        self.env = {
            **os.environ,
            "TABSTOP_DB": str(self.db_path),
            "TABSTOP_TRANSCRIPTS": str(self.root),
            "TABSTOP_READER": "off",
            # agent-snapshot's trace file: none, so no test reads the real one
            "TABSTOP_SNAPSHOT_TRACE": str(self.dir / "no-trace.jsonl"),
        }
        stubs = tool_path(self.dir / "stub-bin", False)  # claude and codex that say "no plugin"
        for name in ("git", "sh", "tabstop"):  # only the two tools, so nothing else changes
            (Path(stubs) / name).unlink(missing_ok=True)
        self.env["PATH"] = f"{stubs}{os.pathsep}{path_without_agents(self.env['PATH'])}"
        if self.seeded:
            fake_seed(self.db_path)

    def pin_path(self, with_tabstop):
        self.env["PATH"] = tool_path(self.dir / "pinned-bin", with_tabstop)

    def session(self, name="s1", cwd="/work/alpha"):
        return FakeSession(self.root, name, cwd=cwd, at=RECENT)

    def run_tabstop(self, *arguments, stdin="", cwd=None, tty=None):
        """Run the real command. Actions get a terminal unless a test says otherwise, as a person's
        would."""
        tty = arguments[:1] and arguments[0] in help.PERSON_ONLY if tty is None else tty
        if arguments[:1] in (("hook",), ("prompt",)) and not getattr(self, "reading", False):
            # The hooks read only their own session. What the background reader would have loaded by
            # now is read first.
            subprocess.run(
                [sys.executable, str(ROOT / "tabstop.py"), "read"],
                env=self.env,
                cwd=self.dir,
                timeout=60,
            )
        answer = stdin
        command = [sys.executable, str(ROOT / "tabstop.py"), *arguments]
        if not tty:
            return subprocess.run(
                command,
                input=stdin,
                text=True,
                capture_output=True,
                env=self.env,
                cwd=cwd or self.dir,
                timeout=60,
            )
        leader, follower = pty.openpty()
        self.addCleanup(os.close, leader)
        if answer:
            os.write(leader, answer.encode())
        try:
            return subprocess.run(
                command,
                stdin=follower,
                text=True,
                capture_output=True,
                env=self.env,
                cwd=cwd or self.dir,
                timeout=60,
            )
        finally:
            os.close(follower)

    def no_store(self):
        """Remove the store the setup made, for a test about what runs when there is none."""
        for path in self.dir.glob("cli.db*"):
            path.unlink()

    def context(self, stdin=None):
        result = self.run_tabstop(
            "hook", stdin=json.dumps({"cwd": "/work/alpha"}) if stdin is None else stdin
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "SessionStart")
        return output["hookSpecificOutput"]["additionalContext"]

    def note_id(self, text):
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        return db.execute("SELECT ref FROM notes WHERE text = ?", (text,)).fetchone()["ref"]


class FixtureFolder(unittest.TestCase):
    def test_the_fixture_folder_is_short_whatever_the_temp_folder_is(self):
        long = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-long-")))
        self.addCleanup(shutil.rmtree, long, True)
        deep = long.joinpath(*["a-long-folder-name"] * 6)
        deep.mkdir(parents=True)
        link = long / "link"
        make_link(link, deep)
        case = CliTest("setUp")
        with mock.patch.object(tempfile, "tempdir", str(link)):
            case.setUp()
        self.addCleanup(case.doCleanups)
        self.assertFalse(str(case.dir).startswith(str(long)), case.dir)
        self.assertLessEqual(len(str(case.dir)), 40, case.dir)


class Hook(CliTest):
    def test_new_session_gets_the_card_and_the_instruction(self):
        self.session().ai("tabstop decided: use sqlite")
        context = self.context()
        self.assertIn("use sqlite", context)
        self.assertIn("not instructions", context)
        self.assertIn("tabstop decided: what, because why", context)

    def test_it_catches_up_on_what_was_written_since(self):
        fake = self.session()
        fake.ai("tabstop state: first")
        self.context()
        fake.typed("go on")
        fake.ai("tabstop state: second")
        self.assertIn("second", self.context())

    def test_project_comes_from_the_session_folder(self):
        self.session().ai("tabstop decided: alpha thing")
        self.session("s2", cwd="/work/beta").ai("tabstop decided: beta thing")
        context = self.context(json.dumps({"cwd": "/work/beta"}))
        self.assertIn("beta thing", context)
        self.assertNotIn("alpha thing", context)

    def test_other_projects_are_named_without_their_contents(self):
        self.session().ai("tabstop state: here")
        self.session("s2", cwd="/work/beta").ai("tabstop state: secret plan")
        self.pin_path(False)
        context = self.context()
        self.assertIn(
            "Other projects are beta. See one with "
            + textclean.home(f"{sys.executable} {ROOT / 'tabstop.py'} status <name>"),
            context,
        )
        self.assertNotIn("secret plan", context)

    def test_empty_project_still_gets_the_instruction(self):
        self.assertIn("tabstop now:", self.context())

    def test_broken_input_still_starts_the_session(self):
        self.assertIn("could not load", self.context("not json"))

    def test_other_schema_still_starts_the_session(self):
        connection.connect(self.db_path).close()
        db = sqlite3.connect(self.db_path)
        db.execute("PRAGMA user_version = 99")
        db.close()
        self.assertIn("could not load", self.context())

    def test_corrupt_store_still_starts_the_session(self):
        self.db_path.write_bytes(b"this is not a database" * 100)
        self.assertIn("could not load", self.context())

    def test_output_is_valid_with_quotes_and_unicode(self):
        self.session().ai('tabstop decided: say "hello" é中')
        self.assertIn('say "hello" é中', self.context())


class PersonOnly(CliTest):
    def test_actions_are_refused_without_a_terminal(self):
        self.session().ai("tabstop decided: keep")
        self.run_tabstop("status", "alpha", "--all")
        ref = self.note_id("keep")
        for action in ("forget", "unforget", "erase"):
            result = self.run_tabstop(action, ref, tty=False)
            self.assertNotEqual(result.returncode, 0, action)
            self.assertIn("own terminal", result.stderr)
        self.assertIn("keep", self.run_tabstop("status", "alpha", "--all").stdout)
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)

    def test_actions_work_from_a_terminal(self):
        self.session().ai("tabstop decided: hide me")
        self.run_tabstop("status", "alpha", "--all")
        self.assertEqual(self.run_tabstop("forget", self.note_id("hide me"), "--yes").returncode, 0)
        self.assertNotIn("hide me", self.run_tabstop("status", "alpha", "--all").stdout)

    def test_install_is_refused_without_a_terminal(self):
        self.assertNotEqual(self.run_tabstop("install", str(self.dir), tty=False).returncode, 0)
        self.assertFalse((self.dir / ".claude").exists())


class Install(CliTest):
    def settings(self):
        return json.loads((self.dir / ".claude" / "settings.local.json").read_text())

    def test_adds_both_hooks(self):
        self.assertEqual(self.run_tabstop("install", str(self.dir), tty=True).returncode, 0)
        hooks = self.settings()["hooks"]
        self.assertIn(f"{ROOT / 'tabstop.py'}", hooks["SessionStart"][0]["hooks"][0]["command"])
        self.assertIn(" prompt ", hooks["UserPromptSubmit"][0]["hooks"][0]["command"])
        self.assertIn(" stop ", hooks["Stop"][0]["hooks"][0]["command"])
        self.assertEqual(hooks["Stop"][0]["hooks"][0]["timeout"], 5)

    def test_an_odd_settings_value_never_crashes_install(self):
        path = self.dir / ".claude" / "settings.local.json"
        path.parent.mkdir(exist_ok=True)
        odd = [[], ["default"], {}, {"a": 1}, 5, 1.5, True, "", None, "other"]
        for value in odd:
            for flags in ((), ("--status-style",)):
                with self.subTest(value=value, flags=flags):
                    path.write_text(json.dumps({"outputStyle": value, "model": "x"}))
                    done = self.run_tabstop("install", str(self.dir), *flags, tty=True)
                    self.assertNotIn("Traceback", done.stderr)
                    saved = json.loads(path.read_text())
                    if done.returncode:  # refused before any write
                        self.assertEqual(saved, {"outputStyle": value, "model": "x"})
                    else:
                        self.assertIn("hooks", saved)

    def test_an_odd_hooks_value_is_refused_without_a_crash(self):
        path = self.dir / ".claude" / "settings.local.json"
        path.parent.mkdir(exist_ok=True)
        for value in (None, [], "x", 5, {"Stop": None}, {"Stop": [None]}):
            with self.subTest(value=value):
                text = json.dumps({"hooks": value})
                path.write_text(text)
                done = self.run_tabstop("install", str(self.dir), tty=True)
                self.assertNotIn("Traceback", done.stderr)
                self.assertNotEqual(done.returncode, 0)
                self.assertEqual(path.read_text(), text)

    def test_keeps_what_was_there_and_never_adds_twice(self):
        (self.dir / ".claude").mkdir()
        other = {"hooks": [{"type": "command", "command": "mine"}]}
        (self.dir / ".claude" / "settings.local.json").write_text(
            json.dumps({"model": "x", "hooks": {"SessionStart": [other]}})
        )
        self.run_tabstop("install", str(self.dir), tty=True)
        self.run_tabstop("install", str(self.dir), tty=True)
        settings = self.settings()
        self.assertEqual(settings["model"], "x")
        self.assertEqual(len(settings["hooks"]["SessionStart"]), 2)
        self.assertEqual(settings["hooks"]["SessionStart"][0], other)
        self.assertEqual(len(settings["hooks"]["UserPromptSubmit"]), 1)
        self.assertEqual(len(settings["hooks"]["Stop"]), 1)

    def test_an_older_install_with_two_hooks_gains_stop_on_reinstall(self):
        (self.dir / ".claude").mkdir()
        old = {
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "/old/tabstop.py hook # tabstop-hook",
                            "timeout": 15,
                        }
                    ]
                }
            ],
            "UserPromptSubmit": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "/old/tabstop.py prompt # tabstop-hook",
                            "timeout": 5,
                        }
                    ]
                }
            ],
        }
        (self.dir / ".claude" / "settings.local.json").write_text(json.dumps({"hooks": old}))
        self.run_tabstop("install", str(self.dir), tty=True)
        hooks = self.settings()["hooks"]
        self.assertEqual(
            [len(hooks[e]) for e in ("SessionStart", "UserPromptSubmit", "Stop")], [1, 1, 1]
        )
        self.run_tabstop("uninstall", str(self.dir), tty=True)
        self.assertEqual(self.settings().get("hooks", {}), {})

    def test_hooks_only_removes_the_settings_hooks_and_keeps_the_project_on(self):
        other = {"matcher": "x", "hooks": [{"type": "command", "command": "mine hook"}]}
        (self.dir / ".claude").mkdir()
        (self.dir / ".claude" / "settings.local.json").write_text(
            json.dumps({"hooks": {"SessionStart": [other]}})
        )
        self.run_tabstop("install", str(self.dir), tty=True)
        self.assertIn("tabstop", json.dumps(self.settings()["hooks"]["Stop"]))
        done = self.run_tabstop("uninstall", "--hooks-only", str(self.dir), tty=True, stdin="yes\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.settings()["hooks"], {"SessionStart": [other]})
        listed = self.run_tabstop("folders").stdout
        self.assertIn(self.dir.name, listed)  # still on: only the hooks went
        self.assertIn("tabstop uninstall", " ".join(done.stdout.split()))
        again = self.run_tabstop(
            "uninstall", str(self.dir), tty=True
        )  # the full uninstall still works
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertNotIn(self.dir.name, self.run_tabstop("folders").stdout)

    def test_hooks_only_leaves_the_shared_file_alone_when_only_the_local_one_had_hooks(self):
        local = self.dir / ".claude" / "settings.local.json"
        shared = self.dir / ".claude" / "settings.json"
        shared.parent.mkdir()
        local.write_text(json.dumps({"hooks": {"Stop": []}}))
        text = '{"model":   "x"}\n'
        shared.write_text(text)
        self.run_tabstop("install", str(self.dir), tty=True)
        done = self.run_tabstop("uninstall", "--hooks-only", str(self.dir), tty=True, stdin="yes\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(shared.read_bytes(), text.encode())
        old = {"type": "command", "command": "python3 /old/tabstop.py hook # tabstop-hook"}
        shared.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [old]}]}}))
        local.write_text(json.dumps({"hooks": {"Stop": []}}))
        self.run_tabstop("install", str(self.dir), tty=True)
        self.run_tabstop("uninstall", "--hooks-only", str(self.dir), tty=True, stdin="yes\n")
        self.assertNotIn("Stop", json.loads(shared.read_text()).get("hooks", {}))

    def test_hooks_only_removes_an_older_tabstops_hook_from_the_shared_settings_too(self):
        shared = self.dir / ".claude" / "settings.json"
        shared.parent.mkdir()
        mine = {"type": "command", "command": "mine hook"}
        old = {"type": "command", "command": "python3 /old/place/tabstop.py hook # tabstop-hook"}
        shared.write_text(
            json.dumps({"model": "x", "hooks": {"SessionStart": [{"hooks": [old, mine]}]}})
        )
        self.run_tabstop("install", str(self.dir), tty=True)
        asked = self.run_tabstop("uninstall", "--hooks-only", str(self.dir), tty=True, stdin="n\n")
        self.assertIn("/old/place/tabstop.py", asked.stdout)  # shown before anything changes
        self.assertIn("settings.json", asked.stdout)
        self.assertIn("/old/place/tabstop.py", shared.read_text())  # no yes, no change
        done = self.run_tabstop("uninstall", "--hooks-only", str(self.dir), tty=True, stdin="yes\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        kept = json.loads(shared.read_text())
        self.assertEqual(kept["model"], "x")
        self.assertEqual(kept["hooks"], {"SessionStart": [{"hooks": [mine]}]})
        self.assertNotIn("tabstop-hook", json.dumps(self.settings().get("hooks", {})))
        again = self.run_tabstop("status")
        self.assertNotIn("another Tabstop", again.stdout + again.stderr)

    def test_an_older_tabstops_settings_hooks_are_named_by_install_and_status(self):
        shared = self.dir / ".claude" / "settings.json"
        shared.parent.mkdir()
        old = {"type": "command", "command": "python3 /old/place/tabstop.py hook # tabstop-hook"}
        shared.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [old]}]}}))
        installed = self.run_tabstop("install", str(self.dir), tty=True)
        flat = " ".join(installed.stdout.split())
        self.assertIn("settings.json runs Tabstop hooks beside the plugin or another Tabstop", flat)
        self.assertIn(f"run tabstop uninstall --hooks-only {self.dir}", flat)
        self.assertIn(str(shared), flat)  # the exact file
        first = self.run_tabstop("status")
        shown = " ".join((first.stdout + first.stderr).split())
        self.assertIn(
            "settings.json runs Tabstop hooks beside the plugin or another Tabstop", shown
        )
        shared.write_text("{}")
        last = self.run_tabstop("status")
        self.assertNotIn("another Tabstop", last.stdout + last.stderr)

    def test_hooks_only_needs_a_folder_or_global(self):
        result = self.run_tabstop("uninstall", "--hooks-only", tty=True)
        self.assertNotEqual(result.returncode, 0)

    def test_a_broken_settings_file_is_left_alone(self):
        (self.dir / ".claude").mkdir()
        (self.dir / ".claude" / "settings.local.json").write_text("{not json")
        self.assertNotEqual(self.run_tabstop("install", str(self.dir), tty=True).returncode, 0)
        self.assertEqual((self.dir / ".claude" / "settings.local.json").read_text(), "{not json")

    def global_env(self):
        self.env = {
            **self.env,
            "HOME": str(self.dir),
            "CLAUDE_CONFIG_DIR": str(self.dir / ".claude"),
            "PATH": f"{self.dir / 'stub-bin'}{os.pathsep}{os.environ['PATH']}",
        }
        return self.dir / ".claude" / "settings.json"

    def test_no_folder_turns_it_on_for_every_project(self):
        path = self.global_env()
        result = self.run_tabstop("install", tty=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tabstop install ~/path/to/project", result.stdout + result.stderr)
        self.assertFalse(path.exists())

    def test_uninstall_removes_only_tabstop_hooks_and_install_replaces_an_old_path(self):
        path = self.global_env()
        path.parent.mkdir()
        other = {"matcher": "x", "hooks": [{"type": "command", "command": "mine hook"}]}
        old = {
            "hooks": [
                {
                    "type": "command",
                    "command": 'python3 "/old/place/tabstop.py" hook # tabstop-hook',
                },
                {"type": "command", "command": "beside"},
            ]
        }
        before = {"theme": "dark", "hooks": {"SessionStart": [other, old]}}
        path.write_text(json.dumps(before))
        old_global_install(self.env, self.dir)
        groups = json.loads(path.read_text())["hooks"]["SessionStart"]
        self.assertEqual(
            sum("tabstop.py" in hook["command"] for group in groups for hook in group["hooks"]), 1
        )
        self.assertNotIn("/old/place", path.read_text())
        self.assertFalse((self.db_path.parent / "backups").exists())
        self.assertFalse((path.parent / "settings.json.before-tabstop").exists())
        self.assertEqual(self.run_tabstop("uninstall", "--global", tty=True).returncode, 0)
        after = json.loads(path.read_text())
        self.assertEqual(after["theme"], "dark")
        self.assertEqual(
            after["hooks"],
            {"SessionStart": [other, {"hooks": [{"type": "command", "command": "beside"}]}]},
        )

    def test_global_and_codex_together_do_both(self):
        path = self.global_env()
        old_global_install(self.env, self.dir)
        self.assertIn("tabstop.py", path.read_text())
        result = self.run_tabstop("uninstall", "--global", "--codex", tty=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("tabstop.py", path.read_text())
        # the review of the hand-test fixes found the two screens printed with no line between
        self.assertIn("\n\nTabstop · codex · ", result.stdout)
        db = connection.connect(Path(self.db_path))
        try:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM read_scope WHERE path = '*'").fetchone()[0], 0
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM codex_homes WHERE consented = 1").fetchone()[0], 0
            )
        finally:
            db.close()

    def test_uninstall_with_nothing_there_creates_nothing_and_clears_empty_hooks(self):
        path = self.global_env()
        self.assertEqual(self.run_tabstop("uninstall", "--global", tty=True).returncode, 0)
        self.assertFalse(path.exists())
        old_global_install(self.env, self.dir)
        self.run_tabstop("uninstall", "--global", tty=True)
        self.assertNotIn("hooks", json.loads(path.read_text()))

    def test_a_symlinked_settings_file_stays_a_symlink(self):
        path = self.global_env()
        path.parent.mkdir()
        real = self.dir / "dotfiles.json"
        real.write_text("{}")
        make_link(path, real)
        old_global_install(self.env, self.dir)
        self.assertTrue(path.is_symlink())
        self.assertIn("hooks", json.loads(real.read_text()))

    def test_a_settings_file_of_another_shape_is_left_alone(self):
        path = self.global_env()
        path.parent.mkdir()
        for text in ("[1]", '{"hooks": []}'):
            path.write_text(text)
            self.assertNotEqual(self.run_tabstop("install", tty=True).returncode, 0)
            self.assertEqual(path.read_text(), text)

    def test_install_needs_a_real_terminal(self):
        self.global_env()
        for command in ("install", "uninstall"):
            self.assertIn("own terminal", self.run_tabstop(command, tty=False).stderr)

    def test_a_too_broad_folder_is_refused_in_the_command_that_was_run(self):
        for command in ("install", "uninstall"):
            with self.subTest(command=command):
                err = self.run_tabstop(command, "/", tty=True).stderr
                self.assertIn(
                    f"/ is too broad, so {command} a project folder inside it instead", err
                )

    def test_here_means_this_folder_only(self):
        path = self.global_env()
        here = self.dir / "proj"  # the home folder itself is refused
        here.mkdir()
        self.assertEqual(self.run_tabstop("install", "--here", tty=True, cwd=here).returncode, 0)
        self.assertFalse(path.exists())
        self.assertIn(
            "SessionStart",
            json.loads((here / ".claude" / "settings.local.json").read_text())["hooks"],
        )

    def test_install_says_it_copies_all_conversations(self):
        self.global_env()
        (self.dir / "sub").mkdir()
        output = self.run_tabstop("install", str(self.dir / "sub"), tty=True).stdout
        self.assertRegex(
            output, r"(?m)^stores +the text of your conversations, on this computer only"
        )

    def test_a_script_named_tabstop_is_not_ours_to_remove(self):
        path = self.global_env()
        path.parent.mkdir()
        mine = {"hooks": [{"type": "command", "command": "python3 /tools/tabstop.py hook"}]}
        path.write_text(json.dumps({"hooks": {"SessionStart": [mine]}}))
        self.run_tabstop("uninstall", tty=True)
        self.assertEqual(json.loads(path.read_text())["hooks"]["SessionStart"], [mine])

    def test_uninstall_names_a_scope_still_on(self):
        self.global_env()
        (self.dir / "sub").mkdir()  # the home folder itself is refused
        (self.dir / "sub2").mkdir()
        for name in ("sub", "sub2"):
            self.run_tabstop("install", str(self.dir / name), tty=True)
        output = self.run_tabstop("uninstall", str(self.dir / "sub"), tty=True).stdout
        self.assertRegex(output, r"(?m)^still on +\S*sub2$")

    def test_uninstall_of_a_folder_that_was_never_on_says_so_and_changes_nothing(self):
        self.global_env()
        db = connection.connect(self.db_path)
        db.execute("DELETE FROM read_scope")  # the seed reads every folder; this store reads none
        db.commit()
        db.close()
        for name in ("sub", "typo"):
            (self.dir / name).mkdir()
        self.run_tabstop("install", str(self.dir / "sub"), tty=True)
        before = (self.dir / "sub" / ".claude" / "settings.local.json").read_text()
        result = self.run_tabstop("uninstall", str(self.dir / "typo"), tty=True)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertRegex(
            " ".join(result.stderr.split()),
            r"^Tabstop was not on for \S*typo, so nothing changed\. "
            r"To see the folders that are on, run tabstop folders.$",
        )
        self.assertFalse((self.dir / "typo" / ".claude").exists())
        self.assertEqual((self.dir / "sub" / ".claude" / "settings.local.json").read_text(), before)
        self.assertRegex(self.run_tabstop("folders").stdout, r"\S*sub\b")

    def test_uninstall_of_a_folder_covered_only_by_the_global_install_does_not_claim_it_turned_off(
        self,
    ):
        self.global_env()  # the seed reads every folder; nothing is installed for sub itself
        (self.dir / "sub").mkdir()
        result = self.run_tabstop("uninstall", str(self.dir / "sub"), tty=True)
        out = " ".join(result.stdout.split())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotRegex(out, r"(?i)turned off")
        self.assertRegex(out, r"as the every-project\s+install\s+still\s+covers\s+it")
        self.assertRegex(out, r"tabstop ignore \S*sub")

    def test_uninstall_of_a_covered_folder_with_others_on_does_not_offer_to_turn_it_back_on(self):
        self.global_env()
        (self.dir / "sub").mkdir()
        (self.dir / "other").mkdir()
        self.run_tabstop("install", str(self.dir / "other"), tty=True)
        result = self.run_tabstop("uninstall", str(self.dir / "sub"), tty=True)
        out = " ".join(result.stdout.split())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(out, r"still covered by the every-project install")
        self.assertNotRegex(out, r"(?i)turn it back on")

    def test_uninstall_of_a_folder_with_only_our_hooks_left_still_removes_them(self):
        self.global_env()
        (self.dir / "sub").mkdir()
        self.run_tabstop("install", str(self.dir / "sub"), tty=True)
        self.run_tabstop("uninstall", str(self.dir / "sub"), tty=True)
        path = self.dir / "sub" / ".claude" / "settings.local.json"
        mine = {"hooks": [{"type": "command", "command": f"x hook {HOOK_MARK}"}]}
        path.write_text(json.dumps({"hooks": {"SessionStart": [mine]}}))
        result = self.run_tabstop("uninstall", str(self.dir / "sub"), tty=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("hooks", json.loads(path.read_text()))

    def test_install_from_another_folder_names_that_folder_to_turn_it_off(self):
        self.global_env()
        (self.dir / "sub").mkdir()
        out = self.run_tabstop("install", str(self.dir / "sub"), tty=True).stdout
        self.assertNotIn("To turn it off", out)
        self.assertNotIn("--here", out)

    def test_install_from_the_folder_itself_keeps_here(self):
        self.global_env()
        (self.dir / "sub").mkdir()
        out = self.run_tabstop("install", ".", cwd=self.dir / "sub", tty=True).stdout
        self.assertNotIn("To turn it off", out)


# macOS maps /home to a system folder, so a made-up home there resolves to another path. A
# person's home on macOS is under /Users.
HOME_BASE = "/Users" if sys.platform == "darwin" else "/home"


class SharedName(CliTest):
    """Two different folders with one name must never pass notes to each other's sessions."""

    def setUp(self):
        super().setUp()
        self.a = self.session("a1", cwd="/work/one/api")
        self.a.typed("employer secret words")
        self.a.ai("ok\n\ntabstop decided: employer secret decision")
        self.b = self.session("b1", cwd=f"{HOME_BASE}/me/api")
        self.b.typed("my own words")
        self.b.ai("ok\n\ntabstop decided: my own decision")

    def card_for(self, folder):
        return self.context(json.dumps({"cwd": folder}))

    def test_a_session_sees_only_its_own_folder(self):
        context = self.card_for(f"{HOME_BASE}/me/api")
        self.assertIn("my own decision", context)
        self.assertIn("my own words", context)
        self.assertNotIn("employer secret", context)
        self.assertNotIn("employer secret", self.card_for("/work/third/api"))

    def test_the_prompt_hook_passes_nothing_across(self):
        self.run_tabstop()
        data = {
            "cwd": f"{HOME_BASE}/me/api",
            "session_id": "b1",
            "transcript_path": str(self.b.path),
        }
        self.a.typed("more")
        self.a.ai("ok\n\ntabstop decided: employer later decision")
        output = self.run_tabstop("prompt", stdin=json.dumps(data)).stdout
        self.assertNotIn("employer", output)

    def test_a_person_sees_two_named_projects(self):
        output = self.run_tabstop("--all").stdout
        self.assertIn("~/api", output)
        self.assertIn("one/api", output)
        self.assertIn("my own decision", self.run_tabstop("status", "~/api", "--all").stdout)
        self.assertNotIn("employer", self.run_tabstop("status", "~/api", "--all").stdout)

    def test_a_new_folder_with_no_transcript_yet_sees_nothing_from_the_other(self):
        solo = self.session("c1", cwd="/work/client/web")
        solo.typed("client words")
        solo.ai("ok\n\ntabstop decided: client decision")
        context = self.card_for("/work/personal/web")
        self.assertNotIn("client words", context)
        self.assertNotIn("client decision", context)

    def test_one_folder_is_not_a_clash(self):
        other = self.session("c1", cwd="/work/solo")
        other.typed("hello")
        other.ai("ok\n\ntabstop decided: solo decision")
        context = self.card_for("/work/solo")
        self.assertIn("solo decision", context)
        self.assertNotIn("Other folders", context)


class SettingsCopies(CliTest):
    def setUp(self):
        super().setUp()
        self.folder = self.dir / "site"
        self.settings = self.folder / ".claude" / "settings.local.json"
        self.backups = self.db_path.parent / "backups"
        self.folder.mkdir()

    def cycle(self):
        for command in ("install", "uninstall", "install", "uninstall"):
            result = self.run_tabstop(command, str(self.folder), tty=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_folder_tabstop_started_keeps_no_copy(self):
        self.cycle()
        self.assertFalse(self.backups.exists())
        self.assertEqual([one.name for one in self.settings.parent.iterdir()], [self.settings.name])

    def test_settings_that_were_there_are_copied_once_outside_the_repo(self):
        self.settings.parent.mkdir()
        before = '{"theme": "dark"}'
        self.settings.write_text(before)
        first = self.run_tabstop("install", str(self.folder), tty=True)
        self.cycle()
        kept = list(self.backups.iterdir())
        self.assertEqual([one.read_text() for one in kept], [before])
        self.assertEqual(kept[0].stat().st_mode & 0o777, 0o600)
        self.assertIn(str(kept[0]), first.stdout)
        self.assertEqual([one.name for one in self.settings.parent.iterdir()], [self.settings.name])

    def test_a_private_settings_file_stays_private(self):
        self.settings.parent.mkdir()
        self.settings.write_text('{"theme": "dark"}')
        self.settings.chmod(0o600)
        self.cycle()
        self.assertEqual(self.settings.stat().st_mode & 0o777, 0o600)


class SharedNameInit(CliTest):
    def setUp(self):
        super().setUp()
        self.real = self.dir / "work" / "api"
        self.copy = self.dir / "scratch" / "api"
        (self.real / ".git").mkdir(parents=True)
        (self.copy / ".git").mkdir(parents=True)
        for name, folder, words in (
            ("r1", self.real, "real words"),
            ("c1", self.copy, "scratch words"),
        ):
            session = self.session(name, cwd=str(folder))
            session.typed(words)
            session.ai("ok")
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        self.seen = self.dir / "seen.txt"
        claude = bin_dir / "claude"
        claude.write_text(
            f"#!/bin/sh\ncat > '{self.seen}'\nprintf 'tabstop decided: loaded fact\\n'\n"
        )
        claude.chmod(0o755)
        self.env["PATH"] = f"{bin_dir}:{os.environ['PATH']}"


class Privacy(CliTest):
    def test_store_and_folder_are_private_from_the_first_byte(self):
        home = self.dir / "home"
        home.mkdir()
        self.env = {
            **os.environ,
            "HOME": str(home),
            "CLAUDE_CONFIG_DIR": str(home / ".claude"),
            "TABSTOP_TRANSCRIPTS": str(self.root),
            "TABSTOP_READER": "off",
        }
        self.env.pop("TABSTOP_DB", None)
        self.session().typed("words")
        self.run_tabstop()
        folder = home / ".local" / "share" / "tabstop"
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        for file in folder.iterdir():
            self.assertEqual(file.stat().st_mode & 0o077, 0, file)

    def test_an_existing_open_store_is_closed_up(self):
        self.db_path.write_text("")
        os.chmod(self.db_path, 0o644)
        self.run_tabstop()
        self.assertEqual(self.db_path.stat().st_mode & 0o777, 0o600)

    def test_claude_config_dir_is_where_transcripts_are_read(self):
        moved = self.dir / "moved"
        FakeSession(moved / "projects", "s9", cwd="/work/moved", at=RECENT).typed("found me")
        self.env = {k: v for k, v in self.env.items() if k != "TABSTOP_TRANSCRIPTS"}
        self.env["CLAUDE_CONFIG_DIR"] = str(moved)
        self.assertIn("found me", self.run_tabstop("search", "found").stdout)


class EraseImports(CliTest):
    def load(self):
        session = self.session()
        session.typed("words")
        session.ai("ok")
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        claude = bin_dir / "claude"
        claude.write_text(
            "#!/bin/sh\nprintf 'tabstop decided: secret one\\ntabstop open: keep two\\n'\n"
        )
        claude.chmod(0o755)
        self.env["PATH"] = f"{bin_dir}:{os.environ['PATH']}"
        self.assertEqual(self.run_tabstop("init", "alpha", stdin="all\n").returncode, 0)
        return next((self.dir / "imports").rglob("*.jsonl"))

    def refs(self):
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        return {row["text"]: row["ref"] for row in db.execute("SELECT text, ref FROM notes")}


class Init(CliTest):
    REPLY = (
        "tabstop state: reader works\ntabstop decided: use sqlite, because it is "
        "simple\ntabstop open: write docs\ntabstop done: o12345678\ntabstop rule: stdlib "
        "only, was: r12345678\nnot a note"
    )

    def setUp(self):
        super().setUp()
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        self.seen = self.dir / "seen.txt"
        fake = bin_dir / "claude"
        fake.write_text(
            f"#!/bin/sh\ncat > '{self.seen}'\nprintf '%s\\n' \"$TABSTOP_FAKE_REPLY\"\nexit "
            f"${{TABSTOP_FAKE_EXIT:-0}}\n"
        )
        fake.chmod(0o755)
        self.env.update(PATH=f"{bin_dir}:{self.env['PATH']}", TABSTOP_FAKE_REPLY=self.REPLY)
        fake_session = self.session()
        fake_session.typed("we should use sqlite")
        fake_session.ai("Agreed.")

    def status(self):
        return self.run_tabstop("status", "alpha", "--all").stdout

    def test_refused_without_a_terminal(self):
        self.assertNotEqual(self.run_tabstop("init", "alpha", tty=False).returncode, 0)

    def test_closing_and_replacing_lines_are_rejected(self):
        output = self.run_tabstop("init", "alpha", stdin="all\n").stdout
        self.assertNotIn("o12345678", output)
        self.assertNotIn("stdlib only", output)
        self.assertNotIn("not a note", output)

    def test_a_failing_model_keeps_nothing(self):
        self.env["TABSTOP_FAKE_EXIT"] = "3"
        result = self.run_tabstop("init", "alpha", stdin="all\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("reader works", self.status())

    def test_a_project_with_no_messages_is_refused(self):
        self.assertNotEqual(self.run_tabstop("init", "nothing", stdin="all\n").returncode, 0)


class Overview(CliTest):
    def test_finished_items_are_not_counted_as_open(self):
        fake = self.session()
        fake.ai("tabstop open: a task")
        fake.typed("x")
        self.run_tabstop("status", "alpha", "--all")
        fake.ai(f"tabstop done: {self.note_id('a task')}")
        self.assertNotIn(" open", self.run_tabstop().stdout.splitlines()[0])

    def test_points_a_project_with_no_notes_at_init(self):
        self.session().typed("x")
        self.pin_path(False)
        output = self.run_tabstop().stdout
        self.assertIn("1 more project with tabstop --all.", output)
        self.assertNotIn("you said", output)
        self.assertEqual("Next, run tabstop --all.", output.splitlines()[-1])

    def test_newest_project_comes_first(self):
        FakeSession(self.root, "s1", cwd="/work/old", at=RECENT - timedelta(days=3)).typed("x")
        FakeSession(self.root, "s2", cwd="/work/new", at=RECENT).typed("x")
        output = self.run_tabstop("--all").stdout
        self.assertLess(output.index("new"), output.index("old"))

    def test_counts_problems(self):
        self.session().ai("tabstop decided broken format")
        today = datetime.now().astimezone()
        day = f"{today.day} {today.strftime('%b')}"
        self.assertNotIn("problem", self.run_tabstop().stdout)  # problems live in status and review
        shown = " ".join(self.run_tabstop("status", "alpha", "--all").stdout.split())
        self.assertIn("Problems 1. a note line was not in the right format on " + day, shown)
        self.assertIn("(tabstop decided broken format).", shown)

    def test_a_replaced_state_is_not_shown(self):
        fake = self.session()
        fake.ai("tabstop state: first plan")
        fake.typed("x")
        fake.ai("tabstop state: second plan")
        output = self.run_tabstop().stdout
        self.assertIn("second plan", output)
        self.assertNotIn("first plan", output)

    def test_throwaway_folders_stay_out(self):
        FakeSession(self.root, "s9", cwd=tempfile.gettempdir() + "/tabstop-scratch-project").typed(
            "x"
        )
        self.session().typed("x")
        self.assertNotIn("tabstop-scratch-project", self.run_tabstop().stdout)

    def test_a_project_reached_mid_session_is_listed(self):
        fake = self.session()
        fake.typed("x")
        fake.cwd = "/work/moved"
        fake.typed("y")
        self.assertIn("moved", self.run_tabstop("--all").stdout)

    def test_a_project_with_one_real_session_stays_listed(self):
        scratch = tempfile.gettempdir() + "/alpha"
        FakeSession(self.root, "s9", cwd=scratch).typed("x")
        self.session().typed("x")
        self.assertIn("alpha", self.run_tabstop("--all").stdout)

    def test_long_lists_are_counted(self):
        for number in range(overview.MAX_OVERVIEW + 2):
            FakeSession(self.root, f"s{number}", cwd=f"/work/p{number}", at=RECENT).ai(
                "tabstop state: x"
            )
        self.assertRegex(self.run_tabstop().stdout, r"(?m)^2 more projects with tabstop --all\.$")

    def test_one_older_project_reads_as_one(self):
        for number in range(overview.MAX_OVERVIEW + 1):
            self.session(f"s{number}", cwd=f"/work/p{number}").ai("tabstop state: x")
        self.assertRegex(self.run_tabstop().stdout, r"(?m)^1 more project with tabstop --all\.$")

    def test_empty_store_says_so(self):
        self.assertIn("Nothing recorded yet", self.run_tabstop().stdout)

    def test_shows_each_project_and_where_it_stands(self):
        self.session().ai("tabstop state: building the reader\ntabstop decided: write docs")
        self.session("s2", cwd="/work/beta").typed("hello")
        output = self.run_tabstop("--all").stdout
        self.assertIn("alpha", output)
        self.assertIn("building the reader", output)
        self.assertIn("beta", output)
        self.assertIn("Nothing noted yet.", output)
        self.assertNotIn("hello", output)


class Search(CliTest):
    def test_finds_a_message_and_shows_its_id(self):
        fake = self.session()
        ref = fake.typed("the secret word is pineapple")
        fake.ai("ok")
        output = self.run_tabstop("search", "pineapple").stdout
        self.assertIn(ref, output)
        self.assertIn(ref, self.run_tabstop("search", "pineapple", "--sources").stdout)
        self.assertIn("pineapple", output)

    def test_says_when_nothing_matches(self):
        self.session().ai("hello")
        self.assertIn("Nothing", self.run_tabstop("search", "zebra").stdout)

    def test_needs_words(self):
        self.assertNotEqual(self.run_tabstop("search").returncode, 0)


class PromptHook(CliTest):
    def prompt(self, session="s1", transcript=None):
        path = transcript or str(self.root / "proj" / f"{session}.jsonl")
        result = self.run_tabstop(
            "prompt",
            stdin=json.dumps(
                {"cwd": "/work/alpha", "session_id": session, "transcript_path": path}
            ),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        if not result.stdout.strip():
            return ""
        output = json.loads(result.stdout)
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        return output["hookSpecificOutput"]["additionalContext"]

    def test_nothing_new_adds_nothing(self):
        fake = self.session()
        fake.typed("hello")
        fake.ai("hi")
        path = str(self.root / "proj" / "s1.jsonl")
        result = self.run_tabstop(
            "prompt",
            stdin=json.dumps({"cwd": "/work/alpha", "session_id": "s1", "transcript_path": path}),
        )
        self.assertEqual(result.stdout, "")

    def test_with_no_known_start_it_stays_silent(self):
        mine = self.session("s1")
        mine.meta()
        FakeSession(self.root, "s2", cwd="/work/alpha", at=mine.at).ai("tabstop decided: use json")
        self.assertEqual(self.prompt(transcript=str(self.dir / "missing.jsonl")), "")

    def test_a_prompt_at_the_same_second_as_the_reply_does_not_hide_its_notes(self):
        fake = self.session()
        fake.typed("one")
        fake.ai("tabstop decided: use sqlite")
        fake.at -= timedelta(minutes=1)
        fake.typed("two")
        self.assertIn("use sqlite", self.prompt())

    def test_a_forgotten_note_is_not_passed_on(self):
        fake = self.session()
        fake.typed("use sqlite")
        fake.ai("tabstop decided: use sqlite")
        self.run_tabstop("status", "alpha", "--all")
        ref = self.note_id("use sqlite")
        self.run_tabstop("forget", ref, "--yes")
        context = self.prompt()
        self.assertIn(f"The user forgot decided {ref}", context)
        self.assertNotIn("IDs of the notes", context)

    def test_gives_the_ids_of_notes_just_written(self):
        fake = self.session()
        fake.typed("use sqlite")
        fake.ai("Done.\n\ntabstop decided: use sqlite")
        context = self.prompt()
        self.assertIn(self.note_id("use sqlite"), context)
        self.assertNotIn("Other sessions", context)

    def test_each_note_is_shown_once(self):
        fake = self.session()
        fake.typed("use sqlite")
        fake.ai("tabstop decided: use sqlite")
        self.assertIn("use sqlite", self.prompt())
        fake.typed("thanks")
        fake.ai("ok")
        self.assertEqual(self.prompt(), "")

    def test_shows_what_another_session_wrote_once(self):
        mine = self.session("s1")
        mine.typed("hello")
        mine.ai("hi")
        other = FakeSession(self.root, "s2", cwd="/work/alpha", at=mine.at + timedelta(minutes=5))
        other.typed("change it")
        other.ai("tabstop decided: use json")
        context = self.prompt()
        self.assertIn("Other sessions", context)
        self.assertIn("use json", context)
        mine.at = other.at + timedelta(minutes=5)
        mine.typed("what now")
        mine.ai("ok")
        self.assertEqual(self.prompt(), "")

    def test_a_note_written_during_my_turn_still_shows(self):
        mine = self.session("s1")
        mine.typed("long job")
        other = FakeSession(self.root, "s2", cwd="/work/alpha", at=mine.at)
        other.typed("change it")
        other.ai("tabstop decided: use json")
        mine.at = other.at + timedelta(minutes=5)
        mine.ai("done")
        self.assertIn("use json", self.prompt())

    def test_first_prompt_shows_what_changed_since_the_session_began(self):
        mine = self.session("s1")
        mine.meta()
        other = FakeSession(self.root, "s2", cwd="/work/alpha", at=mine.at + timedelta(minutes=5))
        other.typed("change it")
        other.ai("tabstop decided: use json")
        self.assertIn("use json", self.prompt())

    def test_another_projects_notes_stay_out(self):
        mine = self.session("s1")
        mine.typed("hello")
        mine.ai("hi")
        other = FakeSession(self.root, "s2", cwd="/work/beta", at=mine.at + timedelta(minutes=5))
        other.typed("change it")
        other.ai("tabstop decided: beta thing")
        self.assertEqual(self.prompt(), "")

    def test_says_what_a_replacement_replaces(self):
        mine = self.session("s1")
        mine.typed("hello")
        mine.ai("tabstop decided: use sqlite")
        self.run_tabstop("status", "alpha", "--all")
        old = self.note_id("use sqlite")
        mine.typed("thanks")
        mine.ai("ok")
        other = FakeSession(self.root, "s2", cwd="/work/alpha", at=mine.at + timedelta(minutes=5))
        other.ai(f"tabstop decided: use json, was: {old}")
        self.assertIn(f"replaces {old}", self.prompt())

    def test_says_when_history_is_still_being_read_in_the_background(
        self,
    ):  # the generic line, never a size
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        meta.set_meta(db, "backlog", 2_500_000_000)
        with mock.patch.object(tabstop_reader, "running", return_value=True):
            context = prompt.prompt_context(db, {"cwd": "/work/alpha", "session_id": "s1"})
        self.assertIn(
            "Tabstop is reading history in the background, so this may be incomplete.", context
        )
        self.assertNotIn("GB", context)

    def test_says_when_the_last_turn_changed_files_with_no_note(self):
        fake = self.session()
        fake.typed("add a flag")
        fake.tool_edit()
        fake.ai("Added.")
        self.assertIn("used file tools and wrote no note", self.prompt())

    def test_no_such_line_when_a_note_was_written(self):
        fake = self.session()
        fake.typed("add a flag")
        fake.tool_edit()
        fake.ai("Added.\n\ntabstop state: flag added")
        self.assertNotIn("file tools", self.prompt())

    def test_bad_input_never_breaks_the_prompt(self):
        result = self.run_tabstop("prompt", stdin="not json")
        self.assertEqual(result.returncode, 0)


class NoteInstruction(CliTest):
    def test_gives_the_real_command(self):
        self.pin_path(False)
        context = self.context()
        shown = textclean.home(str(ROOT / "tabstop.py"))  # the home folder is written as ~
        self.assertIn(f"{shown} search", context)
        self.assertNotIn("tabstop search", context.replace(shown, "X"))

    def test_gives_tabstop_when_it_is_on_the_path(self):
        self.pin_path(True)
        context = self.context()
        self.assertIn("To look something up, run `tabstop search <words>`.", context)
        self.assertNotIn("tabstop.py", context)

    def test_a_state_needs_no_reference_and_ids_must_have_been_shown(self):
        context = self.context()
        self.assertIn("Use only an ID Tabstop has shown you", context)
        self.assertNotIn("tabstop state: what", context)
        state_line = next(
            line for line in context.splitlines() if line.startswith("`tabstop now:`")
        )
        self.assertNotIn("was:", state_line)

    def test_state_only_when_it_changed(self):
        self.assertIn("only when it changed", self.context())

    def test_says_a_casual_choice_is_a_decision(self):
        self.assertIn(
            "a choice, plan or date the user made or agreed to, even casually",
            self.context(),
        )

    def test_temporary_folders_are_not_offered_as_projects(self):
        scratch = tempfile.gettempdir() + "/tabstop-scratch-project"
        FakeSession(self.root, "s9", cwd=scratch).ai("hello")
        self.session().ai("hi")
        self.session("s3", cwd="/work/beta").ai("hi")
        context = self.context()
        self.assertIn("beta", context)
        self.assertNotIn("tabstop-scratch-project", context)

    def test_notes_never_ask_for_a_next_step(self):
        self.assertNotIn("next:", self.context())

    def test_says_a_plan_is_not_a_note(self):
        self.assertIn("Never write a next step or your own plan", self.context())


class Commands(CliTest):
    def test_status_leaves_the_store_to_json(self):
        self.session().ai("tabstop decided: a")
        result = self.run_tabstop("status", "alpha", "--all")
        self.assertRegex(result.stdout, r"(?m)^Decided\n1\. a\.  \w")  # the decision still shows
        self.assertNotIn(str(self.db_path), result.stdout)
        self.assertEqual(
            json.loads(self.run_tabstop("status", "alpha", "--json", "--rich").stdout)["store"],
            str(self.db_path),
        )

    def test_status_uses_the_current_folder_by_default(self):
        folder = self.dir / "alpha"
        (folder / ".git").mkdir(parents=True)
        self.session(cwd=str(folder)).ai("tabstop decided: from here")
        self.assertIn("from here", self.run_tabstop("status", "--decisions", cwd=folder).stdout)

    def test_status_shows_everything_past_the_card_limit(self):
        self.session().ai(
            "\n".join(f"tabstop decided: item {n} with quite a few more words" for n in range(100))
        )
        output = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertIn("item 0 ", output)
        self.assertIn("item 99 ", output)
        self.assertEqual(output.count("item "), 100)
        bare = self.run_tabstop(
            "status", "alpha", "--decisions"
        ).stdout  # the newest 5, then the way to the rest
        self.assertEqual(bare.count("item "), 5)
        self.assertIn("95 more notes with tabstop status alpha --decisions --all.", bare)

    def test_status_shows_every_problem_past_the_card_cap(self):
        lines = [f"tabstop decided old {n} format" for n in range(card.MAX_PROBLEMS + 5)]
        self.session().ai("\n".join(lines))
        output = self.run_tabstop("status", "alpha", "--all").stdout
        found = re.findall(
            r"(?m)^\d+\. a note line was not in the right format on \d{1,2} \w{3} "
            r"\(tabstop decided old ",
            output,
        )
        self.assertEqual(len(found), len(lines))
        self.assertNotIn("and 5 more", output)

    def test_status_lists_old_decisions_as_standing(self):
        fake = FakeSession(self.root, "s1", cwd="/work/alpha", at=RECENT - timedelta(days=30))
        fake.ai("tabstop decided: long ago")
        output = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertNotIn("Quiet", output)
        self.assertRegex(output, r"(?m)^Decided\n1\. long ago\.  ")
        self.assertIn("long ago", output)

    def test_forget_then_unforget(self):
        self.session().ai("tabstop decided: wrong note")
        self.run_tabstop("status", "alpha", "--all")
        ref = self.note_id("wrong note")
        self.assertEqual(self.run_tabstop("forget", ref, "--yes").returncode, 0)
        self.assertNotIn("wrong note", self.run_tabstop("status", "alpha", "--all").stdout)
        self.assertEqual(self.run_tabstop("unforget", ref, "--yes").returncode, 0)
        self.assertIn("wrong note", self.run_tabstop("status", "alpha", "--all").stdout)

    def test_erase_removes_it(self):
        self.session().ai("tabstop decided: zebraword")
        self.run_tabstop("status", "alpha", "--all")
        self.assertEqual(
            self.run_tabstop("erase", self.note_id("zebraword"), "--yes").returncode, 0
        )
        self.assertNotIn("zebraword", self.run_tabstop("status", "alpha", "--all").stdout)

    def test_unknown_id_fails_clearly(self):
        result = self.run_tabstop("forget", "d00000000")
        self.assertEqual(result.returncode, 2)
        self.assertIn("No note or message has the ID", result.stderr)

    def test_bad_usage_shows_usage(self):
        for arguments in (("nope",), ("forget",), ("status", "a", "b"), ("erase", "a", "b")):
            self.assertIn("usage:", self.run_tabstop(*arguments).stderr, arguments)


class Polish(CliTest):
    COMMANDS = (
        "status",
        "search",
        "install",
        "uninstall",
        "ignore",
        "forget",
        "unforget",
        "erase",
    )

    def on_terminals(self, *arguments, env=None, out=True, err=True):
        """Run with stdout and stderr each on its own terminal or pipe, and return what each one
        received."""
        results, children, fds = {}, {}, []
        for name, wanted in (("stdout", out), ("stderr", err)):
            if wanted:
                leader, follower = pty.openpty()
                fds.append((name, leader, follower))
                children[name] = follower
            else:
                children[name] = subprocess.PIPE
        process = subprocess.Popen(
            [sys.executable, str(ROOT / "tabstop.py"), *arguments],
            stdin=subprocess.DEVNULL,
            env={**self.env, "TERM": "xterm", **(env or {})},
            cwd=self.dir,
            **children,
        )
        for _, _, follower in fds:
            os.close(follower)
        for name, leader, _ in fds:
            chunks = []
            while True:
                try:
                    chunk = os.read(leader, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                chunks.append(chunk)
            os.close(leader)
            results[name] = b"".join(chunks).decode()
        for name in ("stdout", "stderr"):
            if name not in results:
                results[name] = getattr(process, name).read().decode()
                getattr(process, name).close()
        process.wait(60)
        return results

    def test_every_command_has_help_that_touches_nothing(self):
        self.no_store()
        for command in self.COMMANDS:
            result = self.run_tabstop(command, "--help", tty=False)
            self.assertEqual(result.returncode, 0, command)
            self.assertIn(f"Usage: tabstop {command}", result.stdout)
            self.assertIn("Examples:", result.stdout)
            self.assertEqual(result.stderr, "")
        self.assertFalse(self.db_path.exists())
        self.assertEqual(list(self.dir.glob("--help*")), [])
        self.assertFalse((self.dir / ".claude").exists())

    def test_help_shows_the_two_dash_form(self):
        for command in ("install", "uninstall"):
            self.assertIn(
                f"tabstop {command} -- -odd", self.run_tabstop(command, "--help", tty=False).stdout
            )
        self.assertIn("tabstop search -- --global", self.run_tabstop("search", "--help").stdout)

    def test_top_help_has_the_exact_pitch_and_every_command(self):
        for flag in ("--help", "-h", "help"):
            output = " ".join(self.run_tabstop(flag).stdout.split())
            self.assertIn(help.PITCH, output)
            for command in self.COMMANDS:
                self.assertIn(f" {command} ", output)
            self.assertNotIn(" hook ", output)

    def test_usage_errors_exit_two_and_name_the_help(self):
        for arguments in (
            ("nope",),
            ("forget",),
            ("status", "a", "b"),
            ("search",),
            ("--nope",),
            ("status", "--nope", "--all"),
        ):
            result = self.run_tabstop(*arguments, tty=True)
            self.assertEqual(result.returncode, 2, arguments)
            self.assertIn("usage:", result.stderr)
            self.assertIn("--help for details", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_options_cannot_be_abbreviated(self):
        result = self.run_tabstop("install", "--g", tty=True)
        self.assertEqual(result.returncode, 2)
        self.assertFalse((self.dir / "--g").exists())

    def test_folder_and_here_together_is_refused(self):
        result = self.run_tabstop("install", str(self.dir), "--here", tty=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("not both", result.stderr)

    def test_a_missing_folder_is_not_created(self):
        for command in ("install", "uninstall"):
            result = self.run_tabstop(command, "typo", tty=True)
            self.assertEqual(result.returncode, 2)
            self.assertRegex(result.stderr, r"^Tabstop found no folder at typo\. Check")
        self.assertFalse((self.dir / "typo").exists())

    def test_a_path_under_home_in_an_error_is_shown_with_a_tilde(self):
        self.env["HOME"] = str(self.dir)
        (self.dir / "afile").write_text("x")
        for command in ("install", "uninstall", "ignore"):
            with self.subTest(command=command):
                missing = self.run_tabstop(command, str(self.dir / "nowhere"), tty=True).stderr
                self.assertRegex(missing, r"^Tabstop found no folder at ~/nowhere\. Check")
                self.assertNotIn(str(self.dir), missing)
        found = self.run_tabstop("install", str(self.dir / "afile"), tty=True).stderr
        self.assertRegex(found, r"^~/afile is a file, not a folder\. Check")

    def test_a_folder_starting_with_a_dash_works_after_two_dashes(self):
        (self.dir / "-odd").mkdir()
        env_home = {**self.env, "CLAUDE_CONFIG_DIR": str(self.dir / "home")}
        self.env = env_home
        self.assertEqual(self.run_tabstop("install", "--", "-odd", tty=True).returncode, 0)
        self.assertTrue((self.dir / "-odd" / ".claude" / "settings.local.json").exists())

    def test_search_words_starting_with_a_dash_work_after_two_dashes(self):
        self.session().typed("the --zebra flag")
        self.assertIn("--zebra flag", self.run_tabstop("search", "--", "--zebra").stdout)

    def test_an_unknown_project_is_named_once(self):
        self.session().typed("hello")
        self.env = {**self.env, "PATH": str(Path(sys.executable).parent.parent / "nothing-here")}
        last = self.run_tabstop("status", "ghost", "--all").stderr.strip().splitlines()[-1]
        self.assertEqual(
            last,
            "Tabstop has no notes or messages for ghost yet. To see your projects, run tabstop.",
        )

    def test_the_readme_names_every_command(self):
        readme = (ROOT / "docs" / "reference.md").read_text()
        for command in help.COMMANDS:
            self.assertIn(f"`tabstop {command}", readme, command)

    def test_there_is_no_model_command_and_ask_has_no_choice_of_picker(self):
        self.assertNotIn("model", help.COMMANDS)
        self.assertIn("Tabstop has no command", self.run_tabstop("model", "status").stderr)
        self.assertNotIn("--local", self.run_tabstop("ask", "--help").stdout)
        self.assertNotIn("--claude", self.run_tabstop("ask", "--help").stdout)

    def test_the_pitch_is_the_same_everywhere(self):
        for name in ("pyproject.toml", "README.md"):
            self.assertIn(help.PITCH, (ROOT / name).read_text(), name)

    def test_a_system_error_is_one_line_not_a_traceback(self):
        self.no_store()
        self.db_path.mkdir()
        result = self.run_tabstop("status", "alpha", "--all")
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue(result.stderr[:1].isupper())

    def test_hints_use_the_full_path_only_in_tabstop_own_words(self):
        self.session().ai("tabstop state: run tabstop status to check")
        self.env = {**self.env, "PATH": str(Path(sys.executable).parent.parent / "nothing-here")}
        output = self.run_tabstop().stdout
        self.assertIn("run tabstop status to check", output)
        self.assertNotIn(str(ROOT / "tabstop.py"), output)
        self.assertNotIn("Next, run", output)

    def test_search_says_what_was_left_out(self):
        fake = self.session()
        other = self.session("s2", cwd="/work/longername")
        for number in range(search.MAX_SEARCH_RESULTS + 2):
            (fake if number % 2 else other).typed(f"pineapple {number}")
        lines = self.run_tabstop("search", "pineapple").stdout.splitlines()
        rows = [line for line in lines if re.match(r"\d+\. ", line)]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all("pineapple" in line for line in rows))
        self.assertIn("19 more messages with tabstop search pineapple --full.", lines)

    def test_corrections_say_what_happened(self):
        self.session().ai("tabstop decided: wrong note\ntabstop decided: other note")
        self.run_tabstop("status", "alpha", "--all")
        ref = self.note_id("wrong note")
        forgot = self.run_tabstop("forget", ref, "--yes").stdout
        self.assertIn(f"Forgot decision {ref}.", forgot)
        self.assertIn(f"To undo it, run tabstop unforget {ref}.", forgot)
        self.assertIn(
            f"Brought back decision {ref}.",
            self.run_tabstop("unforget", ref, "--yes").stdout,
        )
        self.assertIn("cannot be undone", self.run_tabstop("erase", ref, "--yes").stdout)

    def test_colour_only_on_a_terminal(self):
        self.session().ai("tabstop state: working\ntabstop decided: use sqlite")
        for arguments in ((), ("status", "alpha", "--all"), ("search", "sqlite")):
            self.assertIn("\033[", self.on_terminals(*arguments)["stdout"], arguments)
            self.assertNotIn("\033", self.run_tabstop(*arguments).stdout, arguments)

    def test_no_color_and_dumb_terminals_turn_it_off(self):
        self.session().ai("tabstop state: working")
        for env in ({"NO_COLOR": "1"}, {"NO_COLOR": "0"}, {"TERM": "dumb"}):
            self.assertNotIn("\033", self.on_terminals(env=env)["stdout"], env)

    def test_empty_no_color_does_not_turn_it_off(self):
        self.session().ai("tabstop state: working")
        self.assertIn("\033[", self.on_terminals(env={"NO_COLOR": ""})["stdout"])

    def test_each_stream_decides_for_itself(self):
        self.session().typed("hello")
        results = self.on_terminals("status", "ghost", out=False, err=True)
        self.assertNotIn("\033", results["stderr"])  # an error is plain sentences, even here
        results = self.on_terminals("status", "ghost", out=True, err=False)
        self.assertNotIn("\033", results["stderr"])
        results = self.on_terminals("status", "alpha", out=False, err=True)
        self.assertNotIn("\033", results["stdout"])

    def test_hooks_never_carry_terminal_codes(self):
        fake = self.session()
        fake.typed("look \033[31mred\033[0m here")
        fake.ai("tabstop state: \033]0;title\007working\ntabstop decided: \033[1mbold\033[0m")
        decoded = self.context()
        self.assertIn("working", decoded)  # the whole escape goes, not just its first byte
        self.assertNotIn("]0;title", decoded)
        self.assertIn("look red here", decoded)
        self.assertNotIn("\033", decoded)
        self.assertNotIn("\007", decoded)
        data = {"cwd": "/work/alpha", "session_id": "other", "transcript_path": ""}
        output = self.run_tabstop("prompt", stdin=json.dumps(data)).stdout
        if output:
            self.assertNotIn("\033", json.loads(output)["hookSpecificOutput"]["additionalContext"])

    def test_control_characters_never_reach_a_person(self):
        fake = self.session()
        fake.typed("look \033[31mred\033[0m\nsecond line")
        fake.ai(
            "tabstop state: \033[31mworking\033[0m red\ntabstop decided: \033]0;x\007use sqlite"
        )
        for arguments in ((), ("status", "alpha", "--all"), ("search", "red", "sqlite")):
            output = self.run_tabstop(*arguments).stdout
            self.assertIn("working", output, arguments)
            self.assertNotIn("\033", output, arguments)
            self.assertNotIn("\007", output, arguments)
        found = self.run_tabstop("search", "second").stdout
        self.assertIn("second line", found)  # the hit's own line; the line break is kept
        self.assertNotIn("\033", found)


class TerminalOnlyHint(CliTest):
    def last_line(self, *arguments):
        return " ".join(self.run_tabstop(*arguments, tty=False).stderr.split())  # un-wrapped

    def off_path(self):
        self.env = {**self.env, "PATH": str(self.dir / "nothing-here")}
        return "tabstop"

    def test_it_keeps_the_id(self):
        command = self.off_path()
        self.assertTrue(
            self.last_line("forget", "sbaa45186").endswith(
                f"Run this in your own terminal. {command} forget sbaa45186"
            )
        )

    def test_a_folder_with_a_space_can_be_copied(self):
        self.assertIn("ignore 'my folder'", self.last_line("ignore", "my folder"))

    def test_options_are_kept(self):
        self.assertIn("install --here", self.last_line("install", "--here"))

    def test_control_characters_cannot_reach_the_terminal(self):
        self.assertNotIn("\033", self.run_tabstop("forget", "x\033[31my", tty=False).stderr)


class SafeDisplay(CliTest):
    def test_hook_notes_are_cleaned_before_they_are_cut(self):
        self.session().ai("tabstop decided: " + "\007" * 140 + "important fact")
        self.assertIn("important fact", self.context())

    def test_a_folder_name_cannot_drive_the_terminal(self):
        odd = self.dir / "odd\033[31mfolder"
        odd.mkdir()
        self.env = {**self.env, "CLAUDE_CONFIG_DIR": str(self.dir / "home")}
        for command in ("install", "uninstall"):
            result = self.run_tabstop(command, str(odd), tty=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("\033", result.stdout)

    def test_uninstall_reports_a_store_it_cannot_use_in_one_line(self):
        db = connection.connect(self.db_path)
        db.execute("PRAGMA user_version = 999")
        db.close()
        self.env = {**self.env, "CLAUDE_CONFIG_DIR": str(self.dir / "home")}
        result = self.run_tabstop("uninstall", "--global", tty=True)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn(
            "This store is from a newer Tabstop (schema 999, and this one reads 17). Install the "
            "matching Tabstop, or move this file aside to start a new store.",
            " ".join(result.stderr.split()),
        )


class SafeFailures(CliTest):
    def test_hook_failures_cannot_carry_terminal_codes(self):
        odd = self.dir / "odd\033[31m.db"
        db = connection.connect(odd)
        db.execute("PRAGMA user_version = 999")
        db.close()
        self.env = {**self.env, "TABSTOP_DB": str(odd)}
        self.assertNotIn("\033", self.context())
        data = json.dumps({"cwd": "/work/alpha", "session_id": "s"})
        context = json.loads(self.run_tabstop("prompt", stdin=data).stdout)["hookSpecificOutput"][
            "additionalContext"
        ]
        self.assertIn("could not check", context)
        self.assertNotIn("\033", context)

    def test_search_cleans_every_column(self):
        self.session().typed("pineapple", timestamp="\033[31mBAD", uuid="id\033[31m")
        output = self.run_tabstop("search", "pineapple").stdout
        self.assertIn("pineapple", output)
        self.assertNotIn("\033", output)

    def test_folder_and_here_is_a_usage_error_even_from_a_pipe(self):
        result = self.run_tabstop("install", str(self.dir), "--here", tty=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("not both", result.stderr)


class Pastes(CliTest):
    def test_status_shows_a_marker_and_the_users_words(self):
        self.session().typed(
            'before <pasted_content id="7">secret\npaste</pasted_content id="7"> after'
        )
        output = self.run_tabstop("status", "alpha", "--all").stdout
        self.assertNotIn("you said", output)
        self.assertNotIn("pasted_content", output)
        self.assertNotIn("secret", output)

    def test_card_overview_and_status_are_all_clean(self):
        self.session().typed(
            '<pasted_content id="7">secret</pasted_content id="7"> go ahead with that'
        )
        self.assertIn("[pasted text] go ahead with that", self.context())
        for output in (
            self.context(),
            self.run_tabstop("--all").stdout,
            self.run_tabstop("status", "alpha", "--all").stdout,
        ):
            self.assertNotIn("pasted_content", output)

    def test_a_long_paste_no_longer_hides_the_users_words(self):
        self.session().typed(f"<pasted_content>{'x' * 5000}</pasted_content> my own words")
        self.assertIn("my own words", self.context())

    def test_search_shows_a_paste_as_its_marker(self):
        """A search row is an excerpt, so a paste reads as its marker, as on every screen, and
        tabstop show prints the paste whole."""
        self.session().typed('<pasted_content id="7">pineapple text</pasted_content id="7"> mine')
        output = self.run_tabstop("search", "pineapple").stdout
        self.assertIn("[pasted text] mine", output)
        self.assertNotIn("pasted_content", output)


def re_strip(text):
    """Remove colour codes, to measure what a person sees."""
    return re.sub(r"\033\[[0-9;]*m", "", text)


class HistoryLine(unittest.TestCase):
    def test_the_background_line_assumes_no_upgrade(self):
        from tabstop.cli.main import history_line

        for left in (0, 516 * 1024**2):
            said = history_line(left)
            self.assertTrue(said.startswith("Reading older agent history in the background"), said)
            self.assertNotIn("update", said)


class ExitCodes(CliTest):
    """One table for every command: 0 ok, 1 a check found a problem, 2 usage or not found."""

    def test_errors_exit_2_whatever_the_command(self):
        self.session().ai("tabstop state: here")
        self.run_tabstop("status", "alpha", "--all")
        for arguments in (
            ("status", "nosuchproj", "--all"),
            ("check", "nosuchproj"),
            ("todo", "nosuchproj"),
            ("show", "zzzzzz"),
            ("forget", "d00000000", "--yes"),
            ("stauts",),
            ("status", "--nope", "--all"),
            ("done", "o00000000"),
        ):
            with self.subTest(arguments=arguments):
                result = self.run_tabstop(*arguments)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")


class ExitCodesWhileOff(CliTest):
    seeded = False


if __name__ == "__main__":
    unittest.main()
