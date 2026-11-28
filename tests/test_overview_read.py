"""overview/status test summaries and the initial cursor pairing."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import unittest
from datetime import timedelta
from unittest import mock

from readlib import NOW, START, Case, latest_per_command, new, preserves


def run(shown, result, at):
    return {"shown": shown, "result": result, "at": at}


class Summaries(Case):
    @preserves
    def test_summary_groups_by_displayed_command(self):
        runs = [
            run("unittest", "failed", "3"),
            run("unittest", "passed", "2"),
            run("pytest", "passed", "1"),
        ]
        kept = latest_per_command(runs)
        self.assertEqual(
            [(r["shown"], r["result"]) for r in kept],
            [("unittest", "failed"), ("pytest", "passed")],
            "newest run of each displayed command, newest first",
        )

    @preserves
    def test_summary_skips_unclear(self):
        runs = [run("unittest", "unclear", "3"), run("unittest", "passed", "2")]
        self.assertEqual([r["result"] for r in latest_per_command(runs)], ["passed"])

    @new
    def test_overview_does_not_load_full_test_history(self):
        self.talk("s1", "/work/alpha", "tabstop open: pending thing")
        self.read()
        with mock.patch.object(self.E.testruns, "history", wraps=self.E.testruns.history) as spy:
            self.E.render_overview.overview(self.db, NOW)
        self.assertEqual(
            spy.call_count,
            0,
            "test summaries come from SQL; the full history is read only for --history",
        )


class InitialCursor(Case):
    def first_prompt(self, name, excluded):
        self.fresh_store(name)
        self.talk(
            "old",
            "/work/alpha",
            "tabstop decided: authorized before began",
            at=START - timedelta(days=5),
        )
        self.read()
        self.talk(
            "ok",
            "/work/alpha",
            "tabstop decided: authorized after began",
            at=START + timedelta(days=1),
        )
        self.read()
        if excluded:
            self.late_note(
                "late",
                "/work/excluded",
                "d0000dead",
                "excluded late",
                at="2026-10-15T00:00:00+00:00",
            )
            self.sql(
                "INSERT INTO actions (ref, at, action) VALUES ('d0000dead', "
                "'2026-10-16T00:00:00+00:00', 'forget')"
            )
            self.scope_only("/work/alpha")
        began = START.isoformat().replace("+00:00", "Z")
        return self.changes("/work/alpha", "brand-new", began)

    @new
    def test_initial_cursor_ignores_excluded_late_note_and_old_action(self):
        self.assertEqual(
            self.first_prompt("v9e-with", True),
            self.first_prompt("v9e-without", False),
            "complete first-prompt output is byte-identical",
        )


if __name__ == "__main__":
    unittest.main()
