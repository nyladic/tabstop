"""`tabstop show` opens every message a screen excerpts, and the commands it offers for
copying run as shown."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import re
import shlex
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import codexfake as cf
import textcanary
from tabstop.ingest import codex
from test_codex import CodexCase
from textcanary import CANARIES

ROOT = Path(__file__).resolve().parent.parent
HOSTILE_HOMES = ("it's a home", 'two "quoted" words', "x $(touch pwned) y;z|w&v", "tab\there")


class ResumeCommand(CodexCase):
    def sessions(self) -> dict[str, str]:
        self.register()
        found = {}
        for number, name in enumerate(HOSTILE_HOMES, start=2):
            home = cf.make_home(self.tmp, name)
            cf.standard(home, number, self.cwd)
            self.register(home)
            found[str(home)] = cf.uid(number)
        self.read()
        return found

    def session_of(self, ident: str) -> str:
        return self.db.execute(
            "SELECT session FROM event_rows WHERE session LIKE ?", ("%" + ident,)
        ).fetchone()[0]

    def test_resume_command_copies_and_runs(self):
        """Each offered command splits back to the exact words, and a shell runs it with the
        exact home, so nothing in a path is run or lost."""
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "codex"
        fake.write_text('#!/bin/sh\nprintf "%s\\n" "$CODEX_HOME" "$@"\n')
        fake.chmod(0o755)
        for home, ident in self.sessions().items():
            with self.subTest(home):
                line = codex.resume_hint(self.db, self.session_of(ident))
                self.assertEqual(
                    shlex.split(line), [f"CODEX_HOME={home}", "codex", "resume", ident]
                )
                done = subprocess.run(
                    ["sh", "-c", line],
                    capture_output=True,
                    text=True,
                    cwd=self.tmp,
                    env={**os.environ, "PATH": f"{bin_dir}:/usr/bin:/bin"},
                    timeout=10,
                )
                self.assertEqual(done.stdout.split("\n")[:3], [home, "resume", ident])
                self.assertFalse((self.tmp / "pwned").exists())
        self.assertEqual(
            shlex.split(codex.resume_hint(self.db, "a b'c")), ["claude", "--resume", "a b'c"]
        )

    def test_show_prints_the_command_whole_on_its_own_line(self):
        homes = self.sessions()
        ident = next(iter(homes.values()))
        ref = self.db.execute(
            "SELECT ref FROM event_rows WHERE session = ? LIMIT 1", (self.session_of(ident),)
        ).fetchone()[0]
        self.db.commit()
        done = subprocess.run(
            [sys.executable, str(ROOT / "tabstop.py"), "show", ref],
            capture_output=True,
            text=True,
            env={**os.environ, "COLUMNS": "40", "NO_COLOR": "1"},
            timeout=60,
        )
        lines = done.stdout.rstrip("\n").split("\n")
        self.assertEqual(lines[-2], "To resume it, run this command.")
        offered = [[f"CODEX_HOME={one}", "codex", "resume", uid] for one, uid in homes.items()]
        self.assertIn(shlex.split(lines[-1].strip()), offered)

    def test_offered_command_is_masked_and_safe_on_every_surface(self):
        """A Codex home holding a keyed secret and an escape sequence never reaches the screen
        or the JSON as is, and both surfaces offer the same command."""
        import json

        self.register()
        home = cf.make_home(self.tmp, "password=hunter2/\x1b[31mfolder")
        cf.standard(home, 9, self.cwd)
        self.register(home)
        self.read()
        session = self.session_of(cf.uid(9))
        ref = self.db.execute(
            "SELECT ref FROM event_rows WHERE session = ? LIMIT 1", (session,)
        ).fetchone()[0]
        self.db.commit()
        env = {**os.environ, "COLUMNS": "200", "NO_COLOR": "1"}

        def show(*extra: str) -> str:
            return subprocess.run(
                [sys.executable, str(ROOT / "tabstop.py"), "show", ref, *extra],
                capture_output=True,
                text=True,
                env=env,
                timeout=60,
            ).stdout

        screen = show()
        offered = json.loads(show("--json", "--rich"))["resume"]
        for surface, text in (("screen", screen), ("json", offered)):
            with self.subTest(surface):
                self.assertNotIn("hunter2", text)
                self.assertNotIn("\x1b", text)
                self.assertIn("codex resume " + cf.uid(9), text)
        self.assertEqual(screen.rstrip("\n").split("\n")[-1].strip(), offered)


class ExcerptsOpen(textcanary.TextCase):
    def excerpt_ids(self) -> dict[str, str]:
        """The ID each excerpt surface names beside the typed message's first canary."""
        first = f"cnry{CANARIES['typed'][0]:02d}"
        found = {}
        search = self.run_route(["search", first, "--full"])
        row = next(line for line in search.splitlines() if re.search(rf"asked\s+{first}", line))
        found["search"] = re.search(r"\bcnry-s1-\d+\b", row).group(0)
        return found

    def test_status_and_card_quotes_open_their_message(self):
        """status and the card quote a person's latest messages as excerpts with their ID, and
        each ID opens its whole message in show, and says it was erased after an erase."""
        from datetime import timedelta

        from fake import START

        self.build_text_store()
        later = self.session("cnry-s2", self.folder, at=START + timedelta(hours=2))
        later.typed("Ship the quiet build tonight. Then tell the team what changed.")
        self.read()
        from datetime import datetime, timezone

        from tabstop.core import view as tabstop_view
        from tabstop.render import card, status

        now = datetime.now(timezone.utc)
        project = self.project(self.folder)
        seen = tabstop_view.view(self.db, now)
        data = status.status_data(self.db, seen, project, now)
        quoted = [m for m in data["messages"] if m.startswith("Ship the quiet build")]
        lines = card.card(self.db, project, now, limit=10**6).split("\n")  # room for every line
        quoted += [line[2:] for line in lines if line.startswith("- Ship the quiet")]
        self.assertEqual(len(quoted), 2, quoted)
        for line in quoted:
            with self.subTest(line):
                self.assertEqual(line, "Ship the quiet build tonight\u2026 (cnry-s2-1)")
                ident = re.search(r"\((\S+)\)$", line).group(1)
                shown = self.run_route(["show", ident])
                self.assertIn("Then tell the team what changed.", shown)
        self.E.store_actions.erase(self.db, "cnry-s2-1")
        self.assertIn("erased", self.run_route(["show", "cnry-s2-1"]))


    def test_every_excerpt_opens_its_message(self):
        self.build_text_store()
        first = f"cnry{CANARIES['typed'][0]:02d}"
        ids = self.excerpt_ids()
        for surface, ident in ids.items():
            with self.subTest(surface):
                shown = self.run_route(["show", ident])
                self.assertIn(textcanary.full(CANARIES["typed"][0]), " ".join(shown.split()))
        # an erased message is still named by its ID, and show says it was erased
        full_id = self.db.execute(
            "SELECT ref FROM event_rows WHERE text LIKE ?", (first + "%",)
        ).fetchone()[0]
        self.E.store_actions.erase(self.db, full_id)
        gone = self.run_route(["show", ids["search"]])
        self.assertNotIn(first, gone)
        self.assertIn("is erased, so there is nothing to show", gone)


if __name__ == "__main__":
    unittest.main()
