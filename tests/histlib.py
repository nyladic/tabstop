"""Shared fixtures for the history, done and review tests: notes written through fake sessions, and
the CLI run in-process."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))


from tabstop.core import view as tabstop_view


from fake import FakeSession
from tabstop.core.notes import note_ref
from tabstop.store import connection
from tabstop.store import reader
from tabstop.store import scope
from tabstop.cli import main

REAL_RUN = subprocess.run


class Base(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="tabstop-hist-")))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.root = self.dir / "projects"
        self.root.mkdir()
        self.path = self.dir / "store.db"
        self.db = connection.connect(self.path)
        self.addCleanup(self.db.close)
        self.count = 0
        self.model_calls = []

    # building notes
    def read(self):
        reader.read_all(self.db, self.root, self.now)

    def turn(
        self,
        *lines,
        days_ago=0.0,
        cwd="/work/alpha",
        folder=None,
        uuid=None,
        reply="Done.",
        session=None,
        say="work",
    ):
        self.count += 1
        fake = FakeSession(
            self.root,
            session or f"s{self.count}",
            cwd=cwd,
            folder=folder or cwd.replace("/", "_"),
            at=self.now - timedelta(days=days_ago, minutes=30),
        )
        fake.typed(say)
        return fake.ai("\n".join([reply, *lines]), uuid=uuid)

    def write(self, kind, text="", was=None, **kwargs):
        """Write one note in its own turn, read it, and return its ID."""
        project = kwargs.pop("project", None)
        head = f"tabstop[{project}] {kind}:" if project else f"tabstop {kind}:"
        line = (
            f"{head} {was}"
            if kind == "done"
            else f"{head} {text}" + (f", was: {was}" if was else "")
        )
        uuid = self.turn(line, **kwargs)
        self.read()
        return note_ref(kind, uuid, 0)

    # reading the result
    def seen(self, now=None):
        return tabstop_view.view(self.db, now or self.now)

    def by_ref(self, now=None):
        return {note.ref: note for note in self.seen(now).statuses}

    def versions(self):
        return {ref: note.version for ref, note in self.by_ref().items()}

    def kinds(self):
        return [finding.kind for finding in self.seen().findings]

    def narrow(self, keep="/work/alpha"):
        """Read everything first, then shut every other folder out: its rows stay in the store and
        must not show."""
        scope.remove_scope(self.db, None)
        scope.add_scope(self.db, keep)

    def cli(self, *arguments, tty=False, path=None, claude=None):
        """Run the real entry point in this process. Returns (exit code, stdout, stderr). Model
        calls go to `claude` or fail the test."""
        out, err, stdin = io.StringIO(), io.StringIO(), io.StringIO("")
        out.isatty = err.isatty = lambda: False
        stdin.isatty = lambda: tty
        env = {
            "TABSTOP_DB": str(path or self.path),
            "TABSTOP_TRANSCRIPTS": str(self.root),
            "TABSTOP_READER": "off",
        }
        code = 0
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(sys, "argv", ["tabstop", *arguments]),
            mock.patch.object(sys, "stdout", out),
            mock.patch.object(sys, "stderr", err),
            mock.patch.object(sys, "stdin", stdin),
            mock.patch("subprocess.run", self.fake_run(claude)),
        ):
            try:
                main.run()
            except SystemExit as stop:
                code = stop.code or 0
        return code, out.getvalue(), err.getvalue()

    def fake_run(self, claude=None):
        def run(command, *args, **kwargs):
            if command and command[0] == "claude":
                self.model_calls.append(kwargs.get("input"))
                if claude is None:
                    raise AssertionError("a model call was made")
                reply = claude(kwargs.get("input"))
                stdout = json.dumps(
                    {"subtype": "success", "is_error": False, "structured_output": reply}
                )
                return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")
            return REAL_RUN(command, *args, **kwargs)

        return run

    def dump(self, db=None):
        """Every row of every table, for comparing two stores."""
        db = db or self.db
        out = {}
        for (name,) in db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE "
            "'events_search%' ORDER BY name"
        ).fetchall():
            rows = [tuple(row) for row in db.execute(f"SELECT * FROM {name}")]
            if name == "meta":  # store_id is a random number each store draws once
                rows = [(k, "drawn" if k == "store_id" else v, *rest) for k, v, *rest in rows]
            out[name] = rows
        return out
