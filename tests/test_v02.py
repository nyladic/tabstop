"""v0.2: the forget preview and its chain rules. No real model calls."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import pty
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import tabstop.core.projects as tabstop_projects
from fake import START, FakeSession
from fake import seed as fake_seed
from tabstop.core import notes as notes_module
from tabstop.core import view as tabstop_view
from tabstop.core.notes import note_ref
from tabstop.store import actions, connection, errors, reader
from test_cli import tool_path

NOW = START + timedelta(hours=2)
ALPHA = tabstop_projects.project_id("/work/alpha")


class Store(unittest.TestCase):
    def setUp(self):
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-v02-")))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root = self.dir / "projects"
        self.root.mkdir()
        self.db = connection.connect(self.dir / "store.db")
        self.addCleanup(self.db.close)

    def read(self):
        reader.read_all(self.db, self.root, NOW)

    def statuses(self):
        return {n.ref: n.status for n in tabstop_view.view(self.db, NOW).statuses}

    def snapshot(self):
        seen = tabstop_view.view(self.db, NOW)
        return sorted((n.ref, n.project, n.status) for n in seen.statuses), sorted(
            map(str, seen.findings)
        )


class ForgetChains(Store):
    def chain(self, c_also_replaces_a=False):
        fake = FakeSession(self.root, "s", cwd="/work/alpha")
        a = note_ref("decided", fake.ai("tabstop decided: version A"), 0)
        b = note_ref("decided", fake.ai(f"tabstop decided: version B, was: {a}"), 0)
        if c_also_replaces_a:
            c = note_ref(
                "decided",
                fake.ai(
                    f"tabstop decided: version C, was: {b}\ntabstop decided: version C again, was: "
                    f"{a}"
                ),
                0,
            )
        else:
            c = note_ref("decided", fake.ai(f"tabstop decided: version C, was: {b}"), 0)
        self.read()
        return a, b, c

    def test_a_chain_before_anything_is_forgotten(self):
        a, b, c = self.chain()
        self.assertEqual(
            [self.statuses()[x] for x in (a, b, c)], ["replaced", "replaced", "standing"]
        )

    def test_forgetting_the_newest_replacement_brings_the_middle_back(self):
        a, b, c = self.chain()
        actions.forget(self.db, c, NOW)
        self.assertEqual(
            [self.statuses()[x] for x in (a, b, c)], ["replaced", "standing", "forgotten"]
        )

    def test_forgetting_the_middle_undoes_only_what_the_middle_did(self):
        a, b, c = self.chain()
        actions.forget(self.db, b, NOW)
        self.assertEqual(
            [self.statuses()[x] for x in (a, b, c)], ["standing", "forgotten", "standing"]
        )

    def test_forgetting_the_middle_when_the_newest_also_replaces_the_first(self):
        a, b, c = self.chain(c_also_replaces_a=True)
        actions.forget(self.db, b, NOW)
        self.assertEqual(
            [self.statuses()[x] for x in (a, b, c)], ["replaced", "forgotten", "standing"]
        )

    def test_forget_then_unforget_gives_the_same_view(self):
        a, b, c = self.chain()
        before = self.snapshot()
        for ref in (a, b, c):
            actions.forget(self.db, ref, NOW)
            actions.unforget(self.db, ref, NOW)
            self.assertEqual(self.snapshot(), before, ref)


class Preview(Store):
    def test_unforget_previews_the_reverse(self):
        fake = FakeSession(self.root, "s", cwd="/work/alpha")
        ref = note_ref("decided", fake.ai("tabstop decided: keep"), 0)
        self.read()
        actions.forget(self.db, ref, NOW)
        changes = tabstop_view.preview(self.db, ref, "unforget", NOW)
        self.assertEqual(
            [(note.ref, note.status, after) for note, after in changes],
            [(ref, "forgotten", "standing")],
        )

    @mock.patch.object(notes_module, "REF_HEX", 8)  # the pair collides on the old 8 hex only
    def test_an_unknown_or_shared_id_is_refused_before_any_preview(self):
        A, B = "collision-fixture-16606", "collision-fixture-63509"
        fake = FakeSession(self.root, "s", cwd="/work/alpha")
        fake.ai("tabstop open: first", uuid=A)
        fake.ai("tabstop open: second", uuid=B)
        self.read()
        for ref in ("o00000000", note_ref("open", A, 0)):
            with self.assertRaises(errors.UnknownRef):
                tabstop_view.preview(self.db, ref, "forget", NOW)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)


class Commands(unittest.TestCase):
    def setUp(self):
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-v02-cli-")))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root = self.dir / "projects"
        self.env = {
            **os.environ,
            "TABSTOP_DB": str(self.dir / "cli.db"),
            "TABSTOP_TRANSCRIPTS": str(self.root),
            "PATH": tool_path(self.dir / "bin", False),
        }
        fake_seed(self.dir / "cli.db")
        fake = FakeSession(self.root, "a", cwd="/work/alpha")
        self.item = note_ref("open", fake.ai("tabstop open: write docs"), 0)
        self.closing = note_ref("done", fake.ai(f"tabstop done: {self.item}"), 0)

    def run_tabstop(self, *arguments, answer=""):
        leader, follower = pty.openpty()
        self.addCleanup(os.close, leader)
        if answer:
            os.write(leader, answer.encode())
        try:
            return subprocess.run(
                [sys.executable, str(ROOT / "tabstop.py"), *arguments],
                stdin=follower,
                text=True,
                capture_output=True,
                env=self.env,
                cwd=self.dir,
                timeout=60,
            )
        finally:
            os.close(follower)

    def actions(self):
        db = connection.connect(self.dir / "cli.db")
        self.addCleanup(db.close)
        return db.execute("SELECT COUNT(*) FROM actions").fetchone()[0]


if __name__ == "__main__":
    unittest.main()
