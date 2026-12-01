"""`tabstop status` in design v2: the header, the newest few rows of each section with "and N more",
and the section flags that filter which sections print."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tabstop.render import status
from tabstop.render import text as render_text
from tabstop.store import connection
from test_output import Screen
from v2kit import plain, row


class StatusScreen(Screen):
    def busy(self, opens=0, decisions=6, rules=5, commits=6):
        """A project with more of everything than a default view shows."""
        folder = self.repo(commits=commits)
        lines = (
            [f"tabstop decided: open number {n}" for n in range(opens)]
            + [f"tabstop decided: decision number {n}, because" for n in range(decisions)]
            + [f"tabstop rule: rule number {n}" for n in range(rules)]
            + ["tabstop state: here"]
        )
        self.session(cwd=str(folder)).ai("\n".join(lines))
        return folder

    def lines(self, *arguments):
        return self.run_tabstop("status", "shop", *arguments).stdout.splitlines()


class Header(StatusScreen):
    def test_the_header_is_one_line_then_a_blank_line_and_no_paths(self):
        folder = self.repo()
        (folder / "new.txt").write_text("x")
        self.session(cwd=str(folder)).ai("tabstop state: here")
        lines = self.lines("--all")
        self.assertEqual(
            lines[:3],
            [
                "Tabstop · status · shop",
                "",
                row(None, "now", "- here", date_="today", named=False)[0],
            ],
        )
        self.assertIn("changed     1 uncommitted file on main", lines)
        self.assertNotIn(str(folder), "\n".join(lines))
        self.assertNotIn(str(self.db_path), "\n".join(lines))

    def test_a_clean_checkout_says_so_on_the_changed_row(self):
        folder = self.repo()
        self.session(cwd=str(folder)).ai("tabstop state: here")
        self.assertIn("changed     no uncommitted files on main", self.lines("--all"))

    def test_the_store_line_is_gone_even_for_a_moved_store(self):
        folder = self.repo()
        self.session(cwd=str(folder)).ai("tabstop state: here")
        self.run_tabstop()
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        env = {key: value for key, value in os.environ.items() if key != "TABSTOP_DB"}
        with mock.patch.dict(os.environ, env, clear=True):
            out = status.status_view(db, "shop", datetime.now(timezone.utc))
        self.assertNotIn("Store", out)
        with mock.patch.dict(os.environ, {"TABSTOP_DB": str(self.db_path)}):
            moved = status.status_view(db, "shop", datetime.now(timezone.utc))
        self.assertNotIn(str(self.db_path), moved)

    def test_paths_use_a_tilde_for_the_home_folder(self):
        self.assertEqual(render_text.tilde(str(Path.home() / "projects" / "x")), "~/projects/x")


class Limits(StatusScreen):
    def test_decisions_and_rules_show_the_newest_five_like_commits(self):
        self.busy(decisions=8, rules=7)
        out = "\n".join(self.lines("--decisions", "--rules", "--commits"))
        self.assertEqual(
            (
                out.count("open number"),
                out.count("decision number"),
                out.count("rule number"),
                out.count("commit number"),
            ),
            (0, 5, 5, 5),
        )
        self.assertIn("and 3 more in tabstop status shop --decisions", out)
        self.assertIn("and 2 more in tabstop status shop --rules", out)

    def test_decisions_and_rules_list_newest_first(self):
        self.busy(decisions=6, rules=6)
        out = "\n".join(self.lines("--decisions", "--rules"))
        self.assertLess(out.index("decision number 5"), out.index("decision number 1"))
        self.assertNotIn("decision number 0", out)
        self.assertLess(out.index("rule number 5"), out.index("rule number 1"))
        full = "\n".join(self.lines("--decisions", "--all"))
        self.assertLess(full.index("decision number 5"), full.index("decision number 0"))

    def test_json_lists_decisions_and_rules_newest_first(self):
        import json

        self.busy(decisions=3, rules=3)
        data = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)
        self.assertEqual(
            [n["text"].split(",")[0] for n in data["decisions"]],
            ["decision number 2", "decision number 1", "decision number 0"],
        )
        self.assertEqual(
            [n["text"] for n in data["rules"]], ["rule number 2", "rule number 1", "rule number 0"]
        )

    def test_status_sections_stay_oldest_first_for_other_readers(self):
        self.busy(decisions=3)
        self.run_tabstop("status", "shop", "--all")
        db = connection.connect(self.db_path)
        self.addCleanup(db.close)
        from tabstop.core.view import view

        now = datetime.now(timezone.utc)
        seen = view(db, now)
        project = next(key for key, name in seen.names.items() if name == "shop")
        groups = {key: notes for _, key, notes in status.status_sections(db, seen, project, now)}
        self.assertEqual(
            [n.text.split(",")[0] for n in groups["decisions"]],
            ["decision number 0", "decision number 1", "decision number 2"],
        )

    def test_all_shows_every_row_and_no_more_line(self):
        self.busy()
        out = "\n".join(self.lines("--all"))
        self.assertEqual(out.count("open number"), 0)
        self.assertEqual(out.count("decision number"), 6)
        self.assertNotIn("more in", out)


class SectionFlags(StatusScreen):
    def test_a_flag_shows_the_header_and_only_that_section_in_full(self):
        self.busy()
        out = "\n".join(self.lines("--decisions", "--all"))
        self.assertTrue(out.startswith("Tabstop · status · shop"))
        self.assertIn("decided     ", out)
        self.assertEqual(out.count("decision number"), 6)
        for other in ("stopped at", "to do", "rule ", "commits", "more"):
            self.assertNotIn(other, out)

    def test_a_flag_works_without_the_project_name(self):
        folder = self.busy()
        out = self.run_tabstop("status", "--rules", cwd=folder).stdout
        self.assertIn("rule        ", out)
        self.assertNotIn("to do", out)

    def test_json_is_unchanged_by_flags(self):
        self.busy()
        import json

        keys = set(json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout))
        self.assertEqual(
            keys,
            set(
                json.loads(self.run_tabstop("status", "shop", "--rules", "--json", "--rich").stdout)
            ),
        )


class LongRows(StatusScreen):
    def test_the_decision_cap_is_the_same_whatever_the_terminal(self):
        self.busy()
        out = plain(self.run_tty("status", "shop", "--decisions", columns=60))
        self.assertEqual(out.count("decision number"), 5)


class NoteProblems(StatusScreen):
    def make_problems(self):
        folder = self.repo()
        self.session(cwd=str(folder)).ai("tabstop decided broken format\ntabstop state: here")
        self.session("s2", cwd=str(folder)).ai("tabstop rule broken too\ntabstop state: there")


class JsonNulls(StatusScreen):
    def test_a_project_with_no_notes_has_null_activity(self):
        import json

        folder = self.repo()
        self.session(cwd=str(folder)).typed("hello there")
        data = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)
        self.assertIsNone(data["activity"])

    def test_no_value_in_status_json_is_an_empty_string(self):
        import json

        folder = self.repo()
        self.session(cwd=str(folder)).ai("tabstop decided: use A, because B\ntabstop state: here")
        out = self.run_tabstop("status", "shop", "--json", "--rich").stdout
        ref = json.loads(out)["decisions"][0]["id"]
        self.session("s2", cwd=str(folder)).ai(f"tabstop done: {ref}")
        data = json.loads(self.run_tabstop("status", "shop", "--json", "--rich").stdout)

        def empties(value, path=""):
            if isinstance(value, dict):
                return [e for k, v in value.items() for e in empties(v, f"{path}.{k}")]
            if isinstance(value, list):
                return [e for v in value for e in empties(v, f"{path}[]")]
            return [path] if value == "" else []

        self.assertEqual(empties(data), [])


if __name__ == "__main__":
    unittest.main()
