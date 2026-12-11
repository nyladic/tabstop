"""The name is Tabstop, the command is tabstop and the headline is "Know where every project
stands.": the package, both scripts, note lines, hook mark, store and pitch are pinned here."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))


from tabstop.cli import help, main
from tabstop.core import projects
from tabstop.core.notes import parse_line
from tabstop.hooks import guard, session
from tabstop.store import paths

try:
    import tomllib
except ImportError:
    tomllib = None

HEADLINE = "Press Tab, see where you stopped."
LOGO = (
    "<h1>\n"
    "  <picture>\n"
    '    <source media="(prefers-color-scheme: dark)" srcset="docs/logo-dark.svg">\n'
    '    <img src="docs/logo-light.svg" alt="Tabstop" height="48">\n'
    "  </picture>\n"
    "</h1>"
)
WHY = (
    "You come back to a project and can't remember where you stopped. Neither can your AI. "
    "Tabstop remembers for both of you."
)
PITCH = (
    "Tabstop keeps track of where each of your projects stopped, and new Claude Code sessions "
    "start knowing it. It is for developers who use Claude Code and Codex, and it shows tests and "
    "commits with no model call. It is in alpha, and the context it adds to a Claude Code session "
    "uses that session's tokens."
)


class Name(unittest.TestCase):
    @unittest.skipIf(tomllib is None, "tomllib needs Python 3.11")
    def test_the_package_and_both_commands(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text())
        self.assertEqual(project["project"]["name"], "tabstop")
        self.assertEqual(project["project"]["scripts"], {"tabstop": "tabstop.hooks.entry:main"})
        self.assertEqual(project["tool"]["setuptools"]["packages"], {"find": {"where": ["src"]}})

    def test_the_launcher_and_program_name(self):
        self.assertTrue((ROOT / "tabstop.py").is_file())
        self.assertEqual(guard.LAUNCHER.name, "tabstop.py")
        self.assertEqual(main.build_parser()[0].prog, "tabstop")

    def test_note_lines_and_the_hook_mark(self):
        self.assertEqual(parse_line("tabstop decided: Use sqlite", "e1", 0).type, "decided")
        self.assertIn("tabstop decided:", session.NOTE_INSTRUCTION)
        self.assertEqual(projects.HOOK_MARK, "# tabstop-hook")

    def test_the_store_path_and_settings(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("TABSTOP_DB", None)
            self.assertEqual(
                paths.default_db_path(),
                Path.home() / ".local" / "share" / "tabstop" / "tabstop.db",
            )

    def test_the_readme_opens_with_the_name_and_why_you_would_want_it(self):
        readme = (ROOT / "README.md").read_text()
        self.assertTrue(readme.startswith(LOGO + "\n"))  # the logo's alt text is the name
        lines = readme[len(LOGO) :].splitlines()
        text = [line for line in lines[:10] if line and not line.startswith(("[![", "!["))]
        self.assertEqual(text[:2], [HEADLINE, WHY])  # badges may sit between

    def test_a_blank_line_ends_the_logo_html_block(self):
        # GitHub keeps every line up to the next blank one inside an HTML block, so without it the
        # tagline and badges after </h1> showed as raw text (5 December 2026).
        readme = (ROOT / "README.md").read_text()
        self.assertTrue(readme.startswith(LOGO + "\n\n" + HEADLINE + "\n\n[!["))

    def test_the_logo_files_name_the_product(self):
        for name in ("logo-light.svg", "logo-dark.svg"):
            svg = (ROOT / "docs" / name).read_text()
            self.assertIn("aria-label='Tabstop'", svg, name)
            self.assertIn("<title>Tabstop</title>", svg, name)

    def test_the_pitch_is_verbatim_everywhere(self):
        self.assertEqual(help.PITCH, PITCH)
        self.assertIn(PITCH, (ROOT / "pyproject.toml").read_text())


class Licence(unittest.TestCase):
    def test_licence_is_apache_and_matches_pyproject(self):
        self.assertIn("Apache License", (ROOT / "LICENSE").read_text()[:200])
        self.assertIn("Version 2.0", (ROOT / "LICENSE").read_text()[:200])
        self.assertEqual((ROOT / "NOTICE").read_text(), "Tabstop\nCopyright 2026 Yateesh R\n")
        if tomllib:
            meta = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
            self.assertEqual(meta["license"], "Apache-2.0")
            self.assertIn("NOTICE", meta["license-files"])


if __name__ == "__main__":
    unittest.main()
