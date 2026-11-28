"""A time from another day says its day, so an old result never reads as today; today's times stay
bare."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tabstop.core import proof
from tabstop.render import agents
from tabstop.render.text import short_day

NOW = datetime.now().astimezone()
TODAY = NOW.date()
OLD = (NOW - timedelta(days=2)).replace(hour=13, minute=37, second=0, microsecond=0)
DAY = short_day(OLD.isoformat(), TODAY)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hm(moment: datetime) -> str:
    return moment.strftime("%H:%M")


HOUR_AGO = NOW - timedelta(hours=1)  # clock.py keeps local time after 10:00, so this is today


class Proof(unittest.TestCase):
    def test_an_old_failure_says_its_day(self):
        found = proof.Proof(state="failed", run_at=iso(OLD), failed=["test_a"])
        self.assertEqual(proof.sentence(found), f"tests failed on {DAY} at 13:37 in test_a")

    def test_an_old_pass_says_its_day(self):
        found = proof.Proof(state="ok", run_at=iso(OLD))
        self.assertEqual(proof.sentence(found), f"passed after the last edit on {DAY} at 13:37")

    def test_todays_results_keep_the_bare_time(self):
        failed = proof.Proof(state="failed", run_at=iso(HOUR_AGO), failed=["test_a"])
        passed = proof.Proof(state="ok", run_at=iso(HOUR_AGO))
        self.assertEqual(proof.sentence(failed), f"tests failed at {hm(HOUR_AGO)} in test_a")
        self.assertEqual(proof.sentence(passed), f"passed after the last edit at {hm(HOUR_AGO)}")

    def test_the_assistants_card_line_says_the_day_too(self):
        found = proof.Proof(state="failed", run_at=iso(OLD), failed=["test_a"])
        self.assertTrue(
            proof.card_line(found).startswith(f"! tests failed on {DAY} at 13:37 in test_a."),
            proof.card_line(found),
        )


def quiet(started: datetime, active: datetime) -> dict:
    return {
        "tool": "codex",
        "state": "no-result",
        "duration_ms": None,
        "started_at": iso(started),
        "ended_at": None,
        "last_active_at": iso(active),
    }


class Agents(unittest.TestCase):
    def test_an_old_quiet_run_says_the_day_it_was_last_active(self):
        entry = quiet(OLD - timedelta(minutes=30), OLD)
        self.assertEqual(agents.facts_of(entry), f"last active {DAY} 13:37")

    def test_a_quiet_run_from_today_keeps_the_bare_time(self):
        entry = quiet(HOUR_AGO - timedelta(minutes=5), HOUR_AGO)
        self.assertEqual(agents.facts_of(entry), f"last active {hm(HOUR_AGO)}")

    def test_old_tests_in_the_detail_say_their_day(self):
        entry = {"tests": {"known": True, "run_at": iso(OLD), "state": "stale"}}
        want = f"run on {DAY} at 13:37, older than its last edit"
        self.assertEqual(agents.tests_line(entry), want)

    def test_todays_tests_in_the_detail_keep_the_bare_time(self):
        entry = {"tests": {"known": True, "run_at": iso(HOUR_AGO), "state": "ok"}}
        self.assertEqual(agents.tests_line(entry), f"passed after its last edit at {hm(HOUR_AGO)}")

    def test_the_ran_line_names_the_start_day_once(self):
        entry = quiet(OLD - timedelta(minutes=30), OLD)
        self.assertEqual(agents.ran_line(entry, TODAY), f"{DAY} 13:07 · last active 13:37")

    def test_the_ran_line_names_a_later_last_active_day(self):
        started = (OLD - timedelta(days=1)).replace(hour=22, minute=0)
        active = OLD.replace(hour=1, minute=15)  # three hours on, so not a spread
        self.assertEqual(
            agents.ran_line(quiet(started, active), TODAY),
            f"{short_day(started.isoformat(), TODAY)} 22:00 · last active {DAY} 01:15",
        )

    def test_the_status_line_of_an_old_quiet_run_says_its_day(self):
        self.assertEqual(
            agents.quiet_status(quiet(OLD - timedelta(minutes=30), OLD)),
            f"no result recorded, last active {DAY} 13:37",
        )

    def test_the_later_pass_note_says_its_day(self):
        self.assertEqual(
            agents.after_note((iso(OLD), None)),
            f"Project tests after this run passed on {DAY} at 13:37 (main session).",
        )

    def test_a_later_pass_today_keeps_the_bare_time(self):
        self.assertEqual(
            agents.after_note((iso(HOUR_AGO), "worker-xyzwxyz")),
            f"Project tests after this run passed at {hm(HOUR_AGO)} (agent xyzwxyz).",
        )


if __name__ == "__main__":
    unittest.main()
