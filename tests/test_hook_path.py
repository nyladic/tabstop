"""Hook path : the exact ownership walk, one safe folder per install, and a prompt hook that does no
ingest
work Stop already did. Every test is @new."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import itertools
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
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(HERE))

import fake as helpers
import test_cli as tc
import test_reader as tr
from linkkit import make_link
from readlib import new
from tabstop.cli import target as cli_target
from tabstop.core import projects
from tabstop.core import projects as core_projects
from tabstop.hooks import catchup, prompt
from tabstop.hooks import catchup as hooks_catchup
from tabstop.ingest import transcript
from tabstop.store import actions, connection, meta, migrations, scope, sources
from tabstop.store import batch as store_batch
from tabstop.store import reader as store_reader
from tabstop.store import transactions as store_transactions

# ----------------------------------------------------------------------------------------- the walk


def listing(folder):
    try:
        with os.scandir(folder) as entries:
            return sorted(entry.name for entry in entries if entry.is_dir(follow_symlinks=False))
    except OSError:
        return []


def old_real_owners(name):
    """The earlier listing walk, kept as the reference."""
    found = []

    def walk(folder):
        for child in listing(folder):
            path = os.path.join(folder, child)
            made = projects.slug(path)
            if made == name:
                found.append(path)
            if made == name or name.startswith(made + "-"):
                walk(path)

    walk("/")
    return found


@contextmanager
def listed():
    """Record every directory listing (scandir/listdir); forward to the real call."""
    seen = []
    real_scandir, real_listdir = os.scandir, os.listdir

    def scandir(path=".", *a, **k):
        seen.append(str(path))
        return real_scandir(path, *a, **k)

    def listdir(path=".", *a, **k):
        seen.append(str(path))
        return real_listdir(path, *a, **k)

    with mock.patch.object(os, "scandir", scandir), mock.patch.object(os, "listdir", listdir):
        yield seen


class Tree(unittest.TestCase):
    def setUp(self):
        self.base = (
            Path(os.path.realpath(tempfile.gettempdir())) / f"tabstop-hp-{os.urandom(4).hex()}"
        )  # hex only: no mixed separators in the root
        self.base.mkdir()
        self.addCleanup(shutil.rmtree, self.base, True)

    def mk(self, *parts):
        path = self.base.joinpath(*parts)
        path.mkdir(parents=True, exist_ok=True)
        return str(path)


@new
class ListingWalk(Tree):
    def owners(self, path):
        return sorted(projects.real_owners(projects.slug(path)))

    def test_mixed_separator_collision_beyond_five_dashes_is_ambiguous(self):
        inside = self.mk("w", "a-b-c-d-e-f-g-h")
        outside = self.mk("w", "a-b.c_d-e.f_g-h")
        self.assertEqual(self.owners(inside), sorted([inside, outside]))
        owners = projects.hold_owners(projects.slug(inside), [inside])
        self.assertEqual(owners, frozenset({inside, outside}))
        self.assertFalse(projects.maybe_holds(projects.slug(inside), [inside]))

    def test_in_scope_folder_with_a_long_mixed_name_is_found(self):
        mixed = self.mk("w", "a-b.c_d-e.f_g-h")
        self.assertEqual(self.owners(mixed), [mixed])
        self.assertTrue(projects.maybe_holds(projects.slug(mixed), [mixed]))
        spaced = self.mk("w", "x y", "z")  # a separator outside - . _ is found too
        self.assertEqual(self.owners(spaced), [spaced])

    def test_a_non_matching_sibling_is_never_listed(self):
        want = self.mk("w", "shop", "private")
        self.mk("w", "other", "deep", "deeper")
        self.mk("w", "shopping", "x")
        for name in ("a1", "b2"):
            self.mk("w", name, "inner")
        with listed() as seen:
            self.assertEqual(self.owners(want), [want])
        name = projects.slug(want)
        for folder in seen:
            self.assertTrue(
                folder == "/"
                or name == projects.slug(folder)
                or name.startswith(projects.slug(folder) + "-"),
                folder,
            )
        self.assertIn(str(self.base / "w" / "shop"), seen)
        self.assertNotIn(str(self.base / "w" / "other"), seen)
        self.assertNotIn(str(self.base / "w" / "shopping"), seen)

    def test_ten_thousand_siblings_cost_one_listing_of_their_parent(self):
        want = self.mk("w", "shop-private")
        for number in range(10_000):
            os.mkdir(self.base / "w" / f"sibling-{number}")
        with listed() as seen:
            self.assertEqual(self.owners(want), [want])
        self.assertEqual(seen.count(str(self.base / "w")), 1)
        self.assertEqual(len(seen), len(set(seen)))
        self.assertFalse([one for one in seen if "sibling-" in one])

    def test_collision_inside_scope_is_found(self):
        a, b = self.mk("work", "shop-private"), self.mk("work", "shop", "private")
        self.assertEqual(self.owners(a), sorted([a, b]))
        self.assertFalse(projects.maybe_holds(projects.slug(a), [a]))

    def test_collision_outside_scope_closes_the_name(self):
        inside, outside = self.mk("work", "app-one"), self.mk("work", "app", "one")
        self.assertEqual(self.owners(inside), sorted([inside, outside]))
        owners = projects.hold_owners(projects.slug(inside), [inside])
        self.assertEqual(owners, frozenset({inside, outside}))
        self.assertFalse(projects.owners_in_scope(owners, [inside]))
        self.assertFalse(projects.maybe_holds(projects.slug(inside), [inside]))
        alone = self.mk("work2", "solo-app")
        self.assertTrue(projects.maybe_holds(projects.slug(alone), [alone]))

    def test_collision_across_scope_with_dot_and_underscore_separators(self):
        base = self.mk("work", "shop-private")
        others = [
            self.mk("work", "shop.private"),
            self.mk("work", "shop_private"),
            self.mk("work", "shop", "private"),
        ]
        self.assertEqual(self.owners(base), sorted([base, *others]))
        hidden = self.mk("work", "x", ".shop-y")
        twin = self.mk("work", "x", "-shop-y")
        self.assertEqual(self.owners(hidden), sorted([hidden, twin]))

    def test_names_with_dashes_and_dots_are_found(self):
        for parts in (
            ("tool-exec", "a"),
            (".cache", "tool-exec"),
            ("a.b-c_d",),
            (
                "one",
                "two",
                "three",
                "four",
                "five",
                "six",
                "seven",
                "eight",
                "nine",
                "ten",
                "eleven",
                "twelve",
            ),
        ):
            path = self.mk(*parts)
            self.assertEqual(self.owners(path), [path], parts)

    def test_symlinks_loops_and_files_are_not_owners_and_never_loop(self):
        real = self.mk("real")
        make_link(self.base / "loop", self.base)
        make_link(self.base / "linked-dir", real)
        (self.base / "a-file").write_text("x")
        self.assertEqual(self.owners(str(self.base / "linked-dir")), [])
        self.assertEqual(self.owners(str(self.base / "a-file")), [])
        self.assertEqual(self.owners(str(self.base / "loop" / "loop" / "real")), [])
        self.assertEqual(self.owners(real), [real])

    @unittest.skipIf(os.geteuid() == 0, "root ignores modes")
    def test_unreadable_folders_do_not_break_the_walk(self):
        locked = self.mk("locked")
        inner = self.mk("locked", "inner")
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o700)
        self.assertEqual(self.owners(inner), [])

    def test_walk_equals_the_old_listing_walk_on_alphabet_trees(self):
        names = ["x-y", "x", "y", "x.y", "x_y", ".x-y", "x-y.z", "x-y-z"]
        for combo in itertools.chain([("x-y",)], itertools.product(names[:5], names[:5])):
            path = self.mk("t", *combo)
            self.assertEqual(
                sorted(projects.real_owners(projects.slug(path))),
                sorted(old_real_owners(projects.slug(path))),
                combo,
            )
        for name in ("x-y-z", "x-y", "x"):
            wanted = projects.slug(str(self.base / "t" / name))
            self.assertEqual(sorted(projects.real_owners(wanted)), sorted(old_real_owners(wanted)))

    def test_holds_slug_matches_the_listing(self):
        root = self.mk("proj")
        self.mk("proj", "src", "pkg-one")
        self.mk("proj", "node_modules", "dep")
        self.mk("proj", ".hidden", "x")
        for sub, want in (
            (("src",), True),
            (("src", "pkg-one"), True),
            (("node_modules", "dep"), False),
            ((".hidden", "x"), False),
            (("nope",), False),
        ):
            name = projects.slug(os.path.join(root, *sub))
            self.assertEqual(projects.holds_slug(root, name), want, sub)


# --------------------------------------------------------------------------------------- one folder


def tty_run(script, args, env, cwd):
    leader, follower = pty.openpty()
    try:
        return subprocess.run(
            [sys.executable, str(script), *args],
            stdin=follower,
            text=True,
            capture_output=True,
            env=env,
            cwd=cwd,
            timeout=60,
        )
    finally:
        os.close(leader)
        os.close(follower)


@new
class OneFolder(tc.CliTest):
    seeded = False  # the seed installs "every project"; these tests start unscoped

    def setUp(self):
        patch = mock.patch.object(
            helpers, "READ_EVERYTHING", False
        )  # a fresh store must start unscoped
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()
        self.home = self.dir / "home"
        self.home.mkdir()
        self.env["HOME"] = str(self.home)
        self.env["CLAUDE_CONFIG_DIR"] = str(self.home / ".claude")
        self.proj = self.dir / "proj"
        (self.proj / ".git").mkdir(parents=True)
        self.other = self.dir / "other"
        (self.other / ".git").mkdir(parents=True)

    def scope(self):
        db = connection.connect(self.db_path)
        try:
            return sorted(r[0] for r in db.execute("SELECT path FROM read_scope"))
        finally:
            db.close()

    def settings(self, folder):
        return Path(folder) / ".claude" / "settings.local.json"

    def test_two_arguments_are_refused_with_one_line(self):
        before = self.scope()
        result = self.run_tabstop("install", str(self.proj), str(self.other), tty=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("one folder at a time", result.stdout + result.stderr)
        self.assertEqual(len((result.stdout + result.stderr).strip().splitlines()), 1)
        self.assertFalse(self.settings(self.proj).exists() or self.settings(self.other).exists())
        self.assertEqual(self.scope(), before)
        self.assertNotEqual(
            self.run_tabstop("uninstall", str(self.proj), str(self.other), tty=True).returncode, 0
        )

    def test_the_system_temporary_folder_is_allowed_with_a_development_store(self):
        """On macOS the temporary folder is under /var/folders, which is inside a system folder; a
        development store still accepts it."""
        folder = self.dir / "folders" / "T" / "inside"
        folder.mkdir(parents=True)
        from tabstop.cli import target

        refuse = cli_target.refuse_target
        with (
            mock.patch.object(target, "SYSTEM_FOLDERS", (str(self.dir / "folders"),)),
            mock.patch.object(target, "TEMP_FOLDERS", ()),
        ):
            with mock.patch.dict(
                os.environ, {"HOME": str(self.home), "TMPDIR": str(self.dir / "folders" / "T")}
            ):
                self.assertEqual(refuse(str(folder), True), "")
                self.assertTrue(
                    refuse(str(folder), False), "a real store still refuses a temporary folder"
                )
            with mock.patch.dict(os.environ, {"HOME": str(self.home), "TMPDIR": "/nowhere"}):
                self.assertIn("system folder", refuse(str(folder), True))

    def test_macos_system_folders_are_listed_under_their_real_path(self):
        """On macOS /etc and /var are links into /private, so a symlink to /etc resolves to
        /private/etc; that must be refused too."""
        listed = cli_target.SYSTEM_FOLDERS
        for real in ("/private/etc", "/private/var", "/System", "/Library"):
            self.assertIn(real, listed)
        for link in ("/etc", "/var"):
            self.assertIn("/private" + link, listed)
        from tabstop.cli import target

        folder = self.dir / "to-private-etc"
        folder.mkdir()
        with (
            mock.patch.object(target, "SYSTEM_FOLDERS", ("/private/etc",)),
            mock.patch.object(
                os.path, "realpath", lambda p: "/private/etc" if str(p) == str(folder) else p
            ),
        ):
            self.assertIn("system folder", cli_target.refuse_target(str(folder), True))

    def test_unsafe_targets_are_refused(self):
        file = self.dir / "afile"
        file.write_text("x")
        refuse = cli_target.refuse_target
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}):
            for bad in (
                "/",
                str(self.home),
                "/etc",
                "/etc/ssh",
                "/usr",
                "/usr/lib",
                "/proc",
                "/sys",
                "/dev",
                "/var",
                "/var/lib",
                str(self.dir / "missing"),
                str(file),
            ):
                self.assertTrue(refuse(bad, True), bad)
            for bad in ("/tmp", "/tmp/x", "/var/tmp", "/var/tmp/x", str(self.proj)):
                self.assertTrue(
                    refuse(bad, False), bad
                )  # temp folders are refused with a real store
            self.assertEqual(refuse(str(self.proj), True), "")
        for bad in (
            "/",
            "/etc",
            "/usr",
            "/proc",
            "/var",
            str(self.home),
            str(self.dir / "missing"),
            str(file),
        ):
            result = self.run_tabstop("install", bad, tty=True)
            self.assertNotEqual(result.returncode, 0, bad)
        self.assertEqual(self.scope(), [])
        self.assertFalse((self.home / ".claude").exists())
        alias = self.dir / "alias"
        make_link(alias, "/etc")
        self.assertTrue(refuse(str(alias), True))
        tmp_alias = Path(tempfile.mkdtemp(prefix="tabstop-alias-")) / "to-tmp"
        self.addCleanup(shutil.rmtree, tmp_alias.parent, True)
        make_link(tmp_alias, "/tmp")
        self.assertTrue(refuse(str(tmp_alias), False))
        (self.proj / "sub").mkdir()
        with mock.patch.dict(os.environ, {"TMPDIR": str(self.proj)}):
            self.assertTrue(refuse(str(self.proj / "sub"), False))
            self.assertEqual(refuse(str(self.proj / "sub"), True), "")
        self.assertTrue(refuse("/var/lib", True))  # a system folder is never relaxed

    def test_dotdot_after_a_symlink_and_a_temp_dir_variable_do_not_bypass(self):
        refuse = cli_target.refuse_target
        alias = self.dir / "alias"
        make_link(alias, "/usr")
        self.assertTrue(refuse(f"{alias}/..", True))  # lexically the temp dir, really "/"
        with mock.patch.dict(os.environ, {"TMPDIR": "/var"}):
            self.assertTrue(refuse("/var/lib", True))

    def test_uninstall_checks_the_real_target_of_a_symlink_dotdot(self):
        child = self.home / "child"
        child.mkdir()
        alias = self.dir / "alias"
        make_link(alias, child)
        settings = self.settings(self.home)
        settings.parent.mkdir(parents=True)
        settings.write_text(
            json.dumps(
                {
                    "hooks": {
                        "Stop": [
                            {
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": (
                                            "python3 /x/tabstop.py hook stop  # tabstop-hook"
                                        ),
                                    }
                                ]
                            }
                        ]
                    }
                }
            )
        )
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}):
            self.assertEqual(
                cli_target.refuse_target(f"{alias}/..", True, uninstalling=True), ""
            )  # really the home, which holds an install
            self.assertIn("too broad", cli_target.refuse_target(f"{alias}/..", True))
            self.assertIn(
                "no folder",
                cli_target.refuse_target(f"{alias}/../nope", True, uninstalling=True),
            )

    def test_uninstall_removes_an_install_made_in_a_now_refused_place(self):
        self.run_tabstop("install", str(self.proj), tty=True)
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}):
            self.assertEqual(cli_target.refuse_target(str(self.proj), False, uninstalling=True), "")
        self.assertEqual(self.run_tabstop("uninstall", str(self.proj), tty=True).returncode, 0)
        self.assertEqual(self.scope(), [])

    def test_the_cli_refuses_temp_folders_without_a_dev_store(self):
        env = {k: v for k, v in self.env.items() if k != "TABSTOP_DB"}
        env["XDG_DATA_HOME"] = str(self.home / "xdg")
        for command in ("install", "uninstall"):
            result = tty_run(ROOT / "tabstop.py", [command, str(self.proj)], env, self.dir)
            self.assertNotEqual(result.returncode, 0, command)
            self.assertIn("temporary", result.stdout + result.stderr)
        self.assertFalse(self.settings(self.proj).exists())
        self.assertEqual(list(self.home.rglob("*.db")), [])  # refused before any store was opened

    def test_temp_rule_is_off_only_with_a_dev_store(self):
        refuse = cli_target.refuse_target
        self.assertTrue(refuse(str(self.proj), False))
        self.assertEqual(refuse(str(self.proj), True), "")
        self.assertTrue(refuse("/etc", True))  # no other rule is relaxed

    def test_dot_and_a_path_work(self):
        self.assertEqual(
            tty_run(ROOT / "tabstop.py", ["install", "."], self.env, self.proj).returncode, 0
        )
        self.assertEqual(self.run_tabstop("install", str(self.other), tty=True).returncode, 0)
        self.assertEqual(
            self.scope(), sorted([os.path.realpath(self.proj), os.path.realpath(self.other)])
        )
        self.assertTrue(self.settings(self.proj).exists())

    def test_uninstall_is_the_same(self):
        self.run_tabstop("install", str(self.proj), tty=True)
        self.assertEqual(
            tty_run(ROOT / "tabstop.py", ["uninstall", "."], self.env, self.proj).returncode, 0
        )
        self.assertEqual(self.scope(), [])
        self.assertNotEqual(self.run_tabstop("uninstall", "/etc", tty=True).returncode, 0)

    def test_no_argument_prints_usage_and_changes_nothing(self):
        for command in ("install", "uninstall"):
            result = self.run_tabstop(command, tty=True)
            self.assertNotEqual(result.returncode, 0, command)
            text = result.stdout + result.stderr
            self.assertIn(f"tabstop {command} .", text)
            self.assertIn(f"tabstop {command} ~/path/to/project", text)
        self.assertFalse((self.home / ".claude").exists())
        self.assertEqual(self.scope(), [])

    def test_uninstall_global_removes_the_old_global_install(self):
        db = connection.connect(self.db_path)
        scope.add_scope(db, None)
        db.close()
        (self.home / ".claude").mkdir()
        line = f"{sys.executable} {ROOT / 'tabstop.py'} hook {core_projects.HOOK_MARK}"
        (self.home / ".claude" / "settings.json").write_text(
            json.dumps(
                {
                    "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": line}]}]},
                    "model": "x",
                }
            )
        )
        self.assertEqual(self.run_tabstop("uninstall", "--global", tty=True).returncode, 0)
        self.assertEqual(
            json.loads((self.home / ".claude" / "settings.json").read_text()), {"model": "x"}
        )
        self.assertEqual(self.scope(), [])
        self.assertNotEqual(self.run_tabstop("install", "--global", tty=True).returncode, 0)


# ---------------------------------------------------------------------------------- the prompt hook

WRITE = re.compile(
    r"^\s*(?:INSERT(?:\s+OR\s+\w+)?\s+INTO|REPLACE\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM)\s+[\"`]?(\w+)",
    re.I,
)
USER_TABLES = {"actions", "read_scope", "ignored", "delivered"}


def transactions(log):
    """Replay a SQL trace: [(synchronous level at commit, set of tables written)], autocommit writes
    counting as their own transaction."""
    level, open_, tables, done = 2, False, set(), []
    for sql in log:
        text = sql.strip()
        pragma = re.match(r"PRAGMA\s+synchronous\s*=\s*(\w+)", text, re.I)
        if pragma:
            level = {"FULL": 2, "NORMAL": 1, "OFF": 0, "2": 2, "1": 1, "0": 0}[
                pragma.group(1).upper()
            ]
        elif re.match(r"BEGIN", text, re.I):
            open_, tables = True, set()
        elif re.match(r"(COMMIT|END)", text, re.I):
            done.append((level, tables))
            open_, tables = False, set()
        elif re.match(r"ROLLBACK", text, re.I):
            open_, tables = False, set()
        elif found := WRITE.match(text):
            if open_:
                tables.add(found.group(1).lower())
            else:
                done.append((level, {found.group(1).lower()}))
    return done


class HookBase(tr.ReaderTest):
    def data(self, fake):
        return {"cwd": "/work/alpha", "session_id": fake.session, "transcript_path": str(fake.path)}

    def stop(self, fake, store=None):
        with mock.patch.dict(os.environ, {"TABSTOP_DB": str(store or self.dir / "a.db")}):
            hooks_catchup.stop(json.dumps(self.data(fake)))

    def prompt(self, db, fake):
        return prompt.prompt_context(db, self.data(fake))

    def traced(self, db):
        log = []
        db.set_trace_callback(log.append)
        self.addCleanup(db.set_trace_callback, None)
        return log

    def writes(self, log):
        return [s for s in log if WRITE.match(s)]

    def primed(self, name="s1"):
        """A session that has had one prompt (so it has a delivery cursor) and a Stop that read its
        reply."""
        fake = self.fake(name)
        fake.typed("go")
        fake.ai("Ok.\ntabstop decided: first, because a.")
        db = self.store()
        self.prompt(db, fake)
        fake.typed("next")
        fake.ai("Done.\ntabstop decided: second, because b.")
        self.stop(fake)
        return fake, db


@new
class PromptIngest(HookBase):
    def test_stop_ran_then_prompt_does_no_ingest_write(self):
        fake, db = self.primed()
        fake.typed("third")  # what Claude Code appends before the hook runs
        log = self.traced(db)
        with mock.patch.object(store_reader, "read_batch", side_effect=AssertionError("ingested")):
            text = self.prompt(db, fake)
        writes = self.writes(log)
        self.assertEqual(len(writes), 1, writes)
        self.assertIn("INTO delivered", writes[0])
        self.assertFalse([s for s in log if s.strip().upper().startswith("BEGIN IMMEDIATE")])
        self.assertIn("second", text)
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM event_rows WHERE text = 'third'").fetchone()[0], 0
        )

    def test_nothing_unread_opens_nothing(self):
        fake, db = self.primed()
        fake.typed("third")
        self.stop(fake)
        opened = []
        real = open

        def spy(file, *a, **k):
            opened.append(str(file))
            return real(file, *a, **k)

        log = self.traced(db)
        with (
            mock.patch("builtins.open", spy),
            mock.patch.object(store_reader, "read_batch", side_effect=AssertionError("ingested")),
        ):
            self.prompt(db, fake)
        self.assertNotIn(str(fake.path), opened)
        self.assertEqual(len(self.writes(log)), 1)

    def test_stop_did_not_run_prompt_ingests_and_delivers_as_before(self):
        fake = self.fake("s1")
        fake.typed("go")
        fake.ai("Ok.")
        db = self.store()
        self.prompt(db, fake)
        fake.typed("next")
        fake.ai("Done.\ntabstop decided: lost stop, because x.")  # an interrupt: Stop never ran
        fake.typed("third")
        text = self.prompt(db, fake)
        self.assertIn("lost stop", text)
        self.assertNotIn("lost stop", self.prompt(db, fake))
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM event_rows WHERE text = 'third'").fetchone()[0], 1
        )

    def test_no_tail_is_read_for_an_unadmitted_transcript(self):
        for how in (
            "admission",
            "scope",
        ):  # the scope case changes the store for everyone, so it runs last
            fake, db = self.primed(f"revoked_{how}")
            fake.typed("third")
            self.assertIsNotNone(meta.delivered_to(db, fake.session))
            self.assertEqual(
                hooks_catchup.tail_state(db, fake.path, fake.session), "prompt"
            )  # admitted, the same tail would be skipped
            opened = []
            real = open

            def spy(file, *a, opened=opened, real=real, **k):
                opened.append(str(file))
                return real(file, *a, **k)

            with (
                mock.patch("builtins.open", spy),
                mock.patch.object(
                    store_reader, "read_batch", side_effect=AssertionError("ingested")
                ),
            ):
                if how == "scope":
                    scope.remove_scope(db, None)
                    (self.dir / f"elsewhere_{how}").mkdir()
                    scope.add_scope(db, str(self.dir / f"elsewhere_{how}"))
                    self.assertEqual(hooks_catchup.tail_state(db, fake.path, fake.session), "read")
                else:
                    refused = scope.Admission(
                        str(fake.path),
                        meta.meta_value(db, "scope_generation"),
                        tuple(scope.scope_folders(db)),
                        tuple(scope.ignored_paths(db)),
                        None,
                        None,
                        False,
                    )
                    self.assertEqual(
                        hooks_catchup.tail_state(db, fake.path, fake.session, refused), "read"
                    )
            self.assertNotIn(str(fake.path), opened, how)

    def test_a_skipped_prompt_line_is_stored_by_stop(self):
        fake, db = self.primed()
        fake.typed("third")
        self.prompt(db, fake)
        self.stop(fake)
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM event_rows WHERE text = 'third'").fetchone()[0], 1
        )
        self.assertEqual(
            db.execute("SELECT read_to FROM sources WHERE path = ?", (str(fake.path),)).fetchone()[
                0
            ],
            fake.path.stat().st_size,
        )

    def test_the_check_never_fails_a_hook(self):
        fake, db = self.primed()
        fake.typed("third")
        with mock.patch.object(sources, "source_file", side_effect=OSError("denied")):
            self.assertEqual(hooks_catchup.tail_state(db, fake.path, fake.session), "read")
        broken = mock.Mock()
        broken.execute.side_effect = sqlite3.OperationalError("locked")
        self.assertEqual(hooks_catchup.tail_state(broken, fake.path, fake.session), "read")
        fake.ai("Pending.\ntabstop decided: pending note, because p.")
        fake.raw(b"not json\n")  # an unparsable tail is read, and the note before it is delivered
        self.assertIn("pending note", self.prompt(db, fake))

    def test_scripted_session_equals_always_read(self):
        def run(name, force):
            helpers.seed(self.dir / name)
            db = self.store(name)
            self.seen = seen = []
            real_state = hooks_catchup.tail_state

            def recording(*a, **k):
                seen.append(real_state(*a, **k))
                return seen[-1]

            fakes = [self.fake("s1", folder=f"p{name}"), self.fake("s2", folder=f"p{name}")]
            out, patch = (
                [],
                mock.patch.object(catchup, "tail_state", lambda *_a, **_k: "read")
                if force
                else mock.patch.object(catchup, "tail_state", recording),
            )
            with patch:
                one, two = fakes
                for number in range(3):
                    one.typed(f"q{number}")
                    out.append(self.prompt(db, one))
                    out.append(self.prompt(db, one))  # nothing new at all: the unchanged-file path
                    one.ai(f"R{number}\ntabstop decided: choice {number}, because r{number}.")
                    self.stop(one, self.dir / name)
                one.typed("q3")  # interrupt: the reply below is never stopped
                out.append(self.prompt(db, one))
                one.ai("R3\ntabstop decided: unstopped, because i.")
                one.typed("q4")
                out.append(self.prompt(db, one))
                ref = db.execute("SELECT ref FROM note_rows ORDER BY seq LIMIT 1").fetchone()[0]
                actions.record_action(db, ref, "done")
                two.typed("t0")
                out.append(self.prompt(db, two))
                two.ai("T0\ntabstop decided: other session, because t.")
                self.stop(two, self.dir / name)
                one.typed("q5")
                out.append(self.prompt(db, one))
                self.stop(one, self.dir / name)
                self.stop(two, self.dir / name)
            cursor = {r[0]: r[1] for r in db.execute("SELECT session, seq FROM delivered")}

            def window(lo):
                return (
                    [r[0] for r in db.execute("SELECT ref FROM note_rows WHERE seq > ?", (lo,))],
                    [r[0] for r in db.execute("SELECT ref FROM actions WHERE seq > ?", (lo,))],
                )

            return out, helpers.dump(db), cursor, window, list(seen)

        old = run("always.db", True)
        skip = run("skip.db", False)
        self.assertIn("prompt", skip[4])  # the optimised run really skipped
        self.assertIn("none", skip[4])
        self.assertEqual(skip[0], old[0])
        self.assertEqual(skip[1]["events"], old[1]["events"])
        self.assertEqual(skip[1]["notes"], old[1]["notes"])
        self.assertEqual(sorted(skip[2]), sorted(old[2]))
        for session in old[2]:
            self.assertLessEqual(skip[2][session], old[2][session])
            self.assertEqual(
                skip[3](skip[2][session]), old[3](old[2][session])
            )  # the same notes and actions are still undelivered


@new
class TailState(HookBase):
    def state(self, fake, db):
        return hooks_catchup.tail_state(db, fake.path, fake.session)

    def test_none_when_the_file_is_unchanged(self):
        fake, db = self.primed()
        self.assertEqual(self.state(fake, db), "none")

    def test_tail_rules(self):
        later = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")

        def raw(fake, entry, ts=None):
            fake.raw(
                (
                    json.dumps({"uuid": "r", "cwd": fake.cwd, "timestamp": ts or later, **entry})
                    + "\n"
                ).encode()
            )

        def user(content, **extra):
            return lambda f: raw(
                f,
                {
                    "type": "user",
                    "turnOrigin": "human",
                    "message": {"role": "user", "content": content},
                    **extra,
                },
            )

        cases = {
            "one human prompt": (lambda f: f.typed("p"), "prompt"),
            "a text-block prompt": (user([{"type": "text", "text": "p"}]), "prompt"),
            "a text and image prompt": (
                user([{"type": "text", "text": "p"}, {"type": "image", "source": {}}]),
                "prompt",
            ),
            "two prompts": (lambda f: (f.typed("p"), f.typed("q")), "read"),
            "a reply": (lambda f: f.ai("hello"), "read"),
            "a tool result": (
                user([{"type": "tool_result", "tool_use_id": "x", "content": "ok"}]),
                "read",
            ),
            "a tool use block": (
                user(
                    [
                        {"type": "text", "text": "p"},
                        {"type": "tool_use", "id": "x", "name": "Bash", "input": {}},
                    ]
                ),
                "read",
            ),
            "an unknown block": (user([{"type": "mystery"}]), "read"),
            "empty text": (user(""), "read"),
            "no content": (
                lambda f: raw(
                    f, {"type": "user", "turnOrigin": "human", "message": {"role": "user"}}
                ),
                "read",
            ),
            "message not an object": (
                lambda f: raw(f, {"type": "user", "turnOrigin": "human", "message": "p"}),
                "read",
            ),
            "a sidechain prompt": (user("p", isSidechain=True), "read"),
            "a compact summary": (user("p", isCompactSummary=True), "read"),
            "a meta prompt": (user("p", isMeta=True), "read"),
            "a tool use result field": (user("p", toolUseResult={"answers": {"q": "a"}}), "read"),
            "an automated prompt": (lambda f: f.typed("<system-reminder>x"), "read"),
            "a script prompt": (lambda f: f.typed("p", origin="sdk"), "read"),
            "no origin": (lambda f: f.typed("p", origin=None), "read"),
            "a partial line": (lambda f: f.raw(b'{"type":"user"'), "read"),
            "a different folder": (
                lambda f: (setattr(f, "cwd", "/work/beta"), f.typed("p")),
                "read",
            ),
            "a backdated prompt": (
                lambda f: raw(
                    f,
                    {
                        "type": "user",
                        "turnOrigin": "human",
                        "message": {"role": "user", "content": "p"},
                    },
                    "2001-01-01T00:00:00Z",
                ),
                "read",
            ),
            "no timestamp": (
                lambda f: f.raw(
                    json.dumps(
                        {
                            "type": "user",
                            "cwd": f.cwd,
                            "turnOrigin": "human",
                            "message": {"role": "user", "content": "p"},
                        }
                    ).encode()
                    + b"\n"
                ),
                "read",
            ),
            "an oversized tail": (lambda f: f.typed("x" * 70_000), "read"),
            "not json": (lambda f: f.raw(b"not json\n"), "read"),
        }
        for label, (append, want) in cases.items():
            with self.subTest(label):
                fake, db = self.primed(label.replace(" ", "_"))
                append(fake)
                self.assertEqual(self.state(fake, db), want)

    def test_a_backdated_prompt_reads(self):
        fake, db = self.primed("backdated")
        fake.raw(
            (
                json.dumps(
                    {
                        "uuid": "b",
                        "cwd": fake.cwd,
                        "timestamp": "2001-01-01T00:00:00Z",
                        "type": "user",
                        "turnOrigin": "human",
                        "message": {"role": "user", "content": "p"},
                    }
                )
                + "\n"
            ).encode()
        )
        self.assertEqual(self.state(fake, db), "read")

    def test_a_prompt_that_would_lower_a_projects_first_seen_reads(self):
        fake, db = self.primed("firstseen")
        stored = "2026-11-13T10:00:00+05:30"  # 04:30 UTC
        db.execute(
            "UPDATE event_rows SET at = ?, at_key = ? WHERE session = ?",
            (stored, migrations.time_key(stored), fake.session),
        )
        db.commit()
        fake.raw(
            (
                json.dumps(
                    {
                        "uuid": "lower",
                        "cwd": fake.cwd,
                        "timestamp": "2026-11-13T05:00:00Z",
                        "type": "user",
                        "turnOrigin": "human",
                        "message": {"role": "user", "content": "p"},
                    }
                )
                + "\n"
            ).encode()
        )  # later in UTC, but "05:00" sorts below "10:00": ingesting it would lower MIN(at)
        self.assertEqual(self.state(fake, db), "read")
        fake2, db2 = self.primed("firstseen2")
        stored2 = "2026-11-13T04:00:00Z"
        db2.execute(
            "UPDATE event_rows SET at = ?, at_key = ? WHERE session = ?",
            (stored2, migrations.time_key(stored2), fake2.session),
        )
        db2.commit()
        fake2.raw(
            (
                json.dumps(
                    {
                        "uuid": "higher",
                        "cwd": fake2.cwd,
                        "timestamp": "2026-11-13T05:00:00Z",
                        "type": "user",
                        "turnOrigin": "human",
                        "message": {"role": "user", "content": "p"},
                    }
                )
                + "\n"
            ).encode()
        )
        self.assertEqual(
            self.state(fake2, db2), "prompt"
        )  # the raw time is not lower than what is stored: the skip still applies

    def test_the_freshness_lookup_is_an_index_seek_within_the_session(self):
        fake, db = self.primed("seek")
        fake.typed("p")
        log = self.traced(db)
        self.assertEqual(self.state(fake, db), "prompt")
        lookups = [
            q
            for q in log
            if "FROM event_rows" in q
            and "at_key" in q
            and "session" in q
            and q.lstrip().upper().startswith("SELECT")
        ]
        self.assertTrue(lookups)
        for query in lookups:
            plan = " ".join(str(r[3]) for r in db.execute("EXPLAIN QUERY PLAN " + query))
            self.assertNotIn("TEMP B-TREE", plan, query)
            match = re.search(r"INDEX (\w+) \(session=\?", plan)
            self.assertTrue(match, plan)
            columns = [r[2] for r in db.execute(f"PRAGMA index_info({match.group(1)})")]
            self.assertEqual(columns[:2], ["session", "at_key"], plan)

    def test_an_existing_store_gets_the_session_index_on_connect(self):
        path = self.dir / "old.db"
        db = connection.connect(path)
        db.execute("DROP INDEX events_session_time")
        db.commit()
        db.close()
        db = connection.connect(path)
        self.addCleanup(db.close)
        self.assertTrue(
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'events_session_time'"
            ).fetchone()
        )

    def test_two_sources_for_one_session_read(self):
        fake, db = self.primed("twice")
        fake.typed("p")
        self.assertEqual(self.state(fake, db), "prompt")
        db.execute(
            "INSERT INTO sources (path, tool, session, folder, project, current_root, "
            "current_cwd, turn, inode, head, read_to, seen_size, seen_mtime, read_at, error) "
            "SELECT path || '.other', tool, session, folder, project, current_root, current_cwd, "
            "turn, inode, head, read_to, seen_size, seen_mtime, '9999-01-01', '' "
            "FROM sources WHERE path = ?",
            (str(fake.path),),
        )
        self.assertEqual(self.state(fake, db), "read")
        tied, db2 = self.primed("tied")
        tied.typed("p")
        db2.execute(
            "INSERT INTO sources (path, tool, session, folder, project, current_root, "
            "current_cwd, turn, inode, head, read_to, seen_size, seen_mtime, read_at, error) "
            "SELECT path || '.other', tool, session, folder, project, '/elsewhere', current_cwd, "
            "turn, inode, head, read_to, seen_size, seen_mtime, read_at, '' "
            "FROM sources WHERE path = ?",
            (str(tied.path),),
        )  # same read_at, another root: attribution could pick either
        self.assertEqual(self.state(tied, db2), "read")

    def test_a_rewritten_prefix_reads(self):
        fake, db = self.primed("rewritten")
        data = bytearray(fake.path.read_bytes())
        data[40:44] = b"ZZZZ"  # same length, same inode: only the stored samples can tell
        fake.path.write_bytes(bytes(data))
        fake.typed("p")
        self.assertEqual(self.state(fake, db), "read")

    def test_a_reused_prompt_ref_reads(self):
        fake, db = self.primed("reused")
        fake.typed("different text", uuid=f"{fake.session}-1")  # the ref of an event already stored
        self.assertEqual(self.state(fake, db), "read")

    def test_a_session_without_a_cursor_reads(self):
        fake = self.fake("fresh")
        fake.typed("a")
        fake.ai("b")
        self.stop(fake)
        fake.typed("c")
        self.assertEqual(self.state(fake, self.store()), "read")

    def test_a_shrunken_or_replaced_file_reads(self):
        fake, db = self.primed("shrunk")
        fake.typed("p")
        with fake.path.open("r+b") as file:
            file.truncate(file.seek(0, 2) - 5)  # a partial last line
        self.assertEqual(self.state(fake, db), "read")
        cut, db3 = self.primed("cut")
        with cut.path.open("r+b") as file:
            file.truncate(
                db3.execute(
                    "SELECT read_to FROM sources WHERE path = ?", (str(cut.path),)
                ).fetchone()[0]
                - 10
            )  # below the stored offset
        self.assertEqual(self.state(cut, db3), "read")
        other, db2 = self.primed("replaced")
        other.typed("p")
        copy = other.path.with_suffix(".copy")
        copy.write_bytes(other.path.read_bytes())
        os.replace(copy, other.path)  # a new inode
        self.assertEqual(self.state(other, db2), "read")


@new
class Durability(HookBase):
    def traced_connections(self, log):
        real = connection.connect

        def connect(*a, **k):
            conn = real(*a, **k)
            conn.set_trace_callback(log.append)
            return conn

        return mock.patch.object(connection, "connect", connect)

    def test_normal_is_used_for_ingest_only(self):
        log = []
        with self.traced_connections(log):
            db = self.store()
            self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)
            fake = self.fake("d1")
            fake.typed("go")
            fake.ai("Ok.\ntabstop decided: x, because y.")
            self.prompt(db, fake)
            fake.typed("next")
            fake.ai("Done.")
            self.stop(fake)  # Stop opens its own connection: traced too
        done = transactions(log)
        normal = [tables for level, tables in done if level == 1]
        self.assertGreaterEqual(
            len(normal), 2, "both the prompt's and Stop's ingest should run under NORMAL"
        )
        for tables in normal:
            self.assertIn("sources", tables)
            self.assertFalse(tables & USER_TABLES, tables)
        self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)

    def test_synchronous_is_restored_after_a_failed_ingest(self):
        db = self.store()

        def level():
            return db.execute("PRAGMA synchronous").fetchone()[0]

        fake = self.fake("f1")
        fake.typed("go")
        fake.ai("Ok.")
        with mock.patch.object(store_batch, "store_event", side_effect=RuntimeError("boom")):
            store_reader.read_batch(db, fake.path)
        self.assertEqual(level(), 2)
        with mock.patch.object(store_batch, "begin", side_effect=transcript.OutOfTime):
            store_reader.read_batch(db, fake.path)
        self.assertEqual(level(), 2)
        from tabstop.store import reader

        real = reader.prepare_batch

        def stale(*a, **k):
            prepared = real(*a, **k)
            db.execute(
                "UPDATE meta SET value = value + 1 WHERE key = 'rebuild_generation'"
            )  # the store moved on: the commit rolls back
            return prepared

        with mock.patch.object(reader, "prepare_batch", stale):
            store_reader.read_batch(db, fake.path)
        self.assertEqual(level(), 2)

    def test_a_connection_that_cannot_return_to_full_is_closed(self):
        class Fake:
            in_transaction = False
            closed = False

            def execute(self, sql):
                if "FULL" in sql:
                    raise sqlite3.OperationalError("boom")

            def close(self):
                self.closed = True

        fake = Fake()
        with (
            self.assertRaises(sqlite3.OperationalError),
            store_transactions.ingest_durability(fake),
        ):
            pass
        self.assertTrue(fake.closed)

    def test_user_actions_commit_under_full(self):
        _fake, db = self.primed("u1")
        log = self.traced(db)
        ref = db.execute("SELECT ref FROM note_rows ORDER BY seq LIMIT 1").fetchone()[0]
        refs = [r[0] for r in db.execute("SELECT ref FROM note_rows ORDER BY seq")]
        actions.record_action(db, ref, "done")
        actions.record_action(db, ref, "reopen")
        actions.forget(db, refs[-1])
        actions.erase(db, refs[0])
        scope.ignore(db, str(self.dir / "private"))
        scope.add_scope(db, str(self.dir))
        scope.remove_scope(db, str(self.dir))
        meta.deliver(db, "u1", 10**6, meta.meta_value(db, "rebuild_generation"))
        touched = [(level, tables) for level, tables in transactions(log) if tables & USER_TABLES]
        self.assertTrue(touched)
        for level, tables in touched:
            self.assertEqual(level, 2, tables)
        self.assertEqual(db.execute("PRAGMA synchronous").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
