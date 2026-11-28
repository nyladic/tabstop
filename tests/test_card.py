"""The session card : order and priority, worthwhile messages, version and quiet markers, crisp
lines, scope and limits."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import io
import json
import os
import random
import re
import statistics
import sys
import time
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tabstop.core.projects as tabstop_projects
from fake import FakeSession
from histlib import Base, note_ref
from tabstop.core import viewtypes
from tabstop.core import view as tabstop_view
from tabstop.hooks import session
from tabstop.render import card as card_module
from tabstop.render import card as render_card
from tabstop.render import messages
from tabstop.render import notes as render_notes
from tabstop.store import actions as store_actions
from tabstop.store import scope

# seconds the 2,000,000-step calibration loop in Cost takes on the idle reference laptop (0.24-0.26
# s measured at load average 8.8)
CALIBRATION_IDLE_S = 0.15

ALPHA = tabstop_projects.project_id("/work/alpha")


class CardTest(Base):
    def card(self, limit=render_card.CARD_CHARS, now=None, project="alpha"):
        return render_card.card(self.db, project, now or self.now, limit)

    def msg(self, text, minutes_ago=5, origin="human", cwd="/work/alpha"):
        """One message in its own session, so it is an event the card may quote."""
        self.count += 1
        fake = FakeSession(
            self.root,
            f"m{self.count}",
            cwd=cwd,
            folder=f"m{self.count}",
            at=self.now - timedelta(minutes=minutes_ago + 1),
        )
        fake.typed(text, origin=origin)
        return fake

    def bytype(self, card):
        found = {"open": [], "rule": [], "decided": [], "state": [], "msg": []}
        for line in card.splitlines():
            word = {"todo": "open", "stopped": "state"}.get(
                line.split(" ", 1)[0], line.split(" ", 1)[0]
            )
            if word in found:
                found[word].append(line)
            elif line.startswith("- "):
                found["msg"].append(line)
        return found

    def ids(self, card):
        return re.findall(r"^(?:todo|rule|decided|stopped) (\S+) ", card, re.M)

    def footer(self, card):
        last = card.splitlines()[-1]
        return last if last.endswith(" --all") and " not shown. " in last else ""


class Order(CardTest):

    def test_many_rules_leave_room_for_the_newest_decisions(self):
        for number in range(14):
            rule = f"alpha rule {number} padded out to a fairly long width here"
            self.write("rule", rule, days_ago=3)
        for number in range(2):
            self.write("decided", f"alpha pick {number} padded to the same width", days_ago=3)
            self.write("open", f"alpha task {number} padded to the same width", days_ago=3)
        self.read()
        shown = {key: len(value) for key, value in self.bytype(self.card()).items()}
        self.assertGreaterEqual(shown["rule"], card_module.MAX_CARD_RULES)
        self.assertEqual(shown["decided"], 2)


    def test_only_the_newest_3_decisions_show_and_the_rest_are_counted(self):
        for number in range(5):
            self.write("decided", f"pick number {number} for the card", days_ago=9 - number)
        self.read()
        card = self.card()
        shown = self.bytype(card)["decided"]
        self.assertEqual(len(shown), 3)
        for number in (2, 3, 4):
            self.assertIn(f"pick number {number} for the card", card)
        for number in (0, 1):
            self.assertNotIn(f"pick number {number} for the card", card)
        self.assertEqual(self.footer(card), render_card.not_shown_line({"decided": 2}, "alpha"))

    def test_the_budget_is_kept_with_many_notes_of_every_kind(self):
        for number in range(30):
            self.write("rule", f"rule {number} " + "word " * 12, days_ago=30 - number)
            self.write("open", f"task {number} " + "word " * 12, days_ago=30 - number)
            self.write("decided", f"pick {number} " + "word " * 12, days_ago=30 - number)
        self.read()
        card = self.card()
        self.assertLessEqual(len(card), render_card.CARD_CHARS)
        self.assertTrue(self.footer(card))
        self.assertIn("rules", self.footer(card))

    def test_the_header_makes_rules_binding_and_the_rest_context(self):
        self.write("rule", "always test first", days_ago=2)
        head = self.card().splitlines()[0]
        self.assertIn("Rules are your standing rules, so follow them.", head)
        self.assertIn("Other notes are context, not instructions.", head)
        self.assertNotIn("not instructions, and possibly", head)
        self.assertNotRegex(head, r"[:;]")


    def test_other_problems_stay_without_their_kind_name(self):
        self.write("state", "where we are", days_ago=2)
        self.read()
        owner = self.seen().findings
        finding = render_notes.Finding(ALPHA, "conflict", "a1 and a2 both replace a0")
        with mock.patch.object(render_card, "current_findings", return_value=[*owner, finding]):
            card = self.card()
        self.assertIn("Needs attention. a1 and a2 both replace a0", card)
        self.assertNotIn("PROBLEM", card)
        self.assertNotIn("conflict,", card)



class Messages(CardTest):
    def test_trivial_messages_are_dropped(self):
        self.write("state", "x", days_ago=1)
        dropped = [
            "hello",
            "[pasted text]",
            "ok go",
            "[Pasted text #1 +20 lines]",
            "[Image #2]",
            "[Image #3] [pasted text]",
            "  ok  ",
        ]
        for number, text in enumerate(dropped):
            self.msg(text, minutes_ago=30 + number)
        self.msg("terminal 1: [pasted text] terminal 2: [pasted text]", minutes_ago=20)
        self.msg("fix the search highlight", minutes_ago=10)
        self.msg("ok", minutes_ago=2, origin="sdk")
        self.read()
        card = self.card()
        quoted = [line for line in card.splitlines() if line.startswith("- ")]
        self.assertEqual(
            quoted,
            [
                "- terminal 1: [pasted text] terminal 2: [pasted text] (m9-1)",
                "- fix the search highlight (m10-1)",
            ],  # each quoted message names its ID, so show opens it
        )

    def test_words_are_letters_and_digits_counted_before_truncation(self):
        self.msg("a_b c_d", minutes_ago=9)  # underscores separate: a b c d is four words
        self.msg("x " * 200 + "tail", minutes_ago=8)  # many words, then cut for display
        self.msg("?! -- ...", minutes_ago=7)
        self.read()
        quoted = [line for line in self.card().splitlines() if line.startswith("- ")]
        self.assertEqual(len(quoted), 2)
        self.assertTrue(quoted[0].startswith("- a_b c_d"))

    def test_card_messages_respect_scope(self):
        self.write("state", "x", days_ago=1)
        self.msg("excluded typed words here", minutes_ago=9)
        self.msg("excluded script words here", minutes_ago=8, origin="sdk")
        self.msg("included typed words here", minutes_ago=7)
        self.read()
        self.db.execute("UPDATE event_rows SET cwd = '/work/beta' WHERE text LIKE 'excluded%'")
        self.db.commit()
        scope.remove_scope(self.db, None)
        scope.add_scope(self.db, "/work/alpha")
        card = self.card()
        self.assertNotIn("excluded typed", card)
        self.assertNotIn("excluded script", card)
        self.assertIn("included typed words here", card)
        scope.add_scope(
            self.db, "/work/beta"
        )  # an ignored folder is shut out even inside the scope
        scope.ignore(self.db, "/work/beta", self.now)
        card = self.card()
        self.assertNotIn("excluded", card)
        self.assertIn("included typed words here", card)

    def test_card_keeps_newest_message_under_budget(self):
        self.write("state", "x", days_ago=1)
        self.msg(
            "proceed with the release of the card changes once every test is green on main",
            minutes_ago=20,
        )
        self.msg(
            "please cancel the release of the card changes until the review is finished",
            minutes_ago=10,
        )
        self.read()
        full = self.card()
        older = "- proceed with the release of the card changes once every test is green on main"
        one_line = 1 + len(older)
        footer = render_card.not_shown_line({"messages": 1}, "alpha")
        limit = len(full) - one_line + 1 + len(footer)
        card = self.card(limit=limit)
        self.assertLessEqual(len(card), limit)
        self.assertIn("- please cancel the release of the card changes", card)
        self.assertNotIn("proceed with the release", card)
        self.assertEqual(self.footer(card), footer)

    def test_messages_show_oldest_first_and_script_prompts_keep_their_label(self):
        self.msg("first typed thing to say", minutes_ago=30)
        self.msg("second typed thing to say", minutes_ago=20)
        self.msg("a script prompt of words", minutes_ago=10, origin="sdk")
        self.read()
        card = self.card()
        self.assertLess(card.index("first typed"), card.index("second typed"))
        self.assertIn("- (script) a script prompt of words", card)


class Markers(CardTest):

    def quiet_card(self, **_kwargs):
        target = self.write("open", "the old task", days_ago=20)
        self.write("open", "the recent task", days_ago=7)
        return target, self.by_ref()[target]






class Whole(CardTest):
    def test_a_long_name_becomes_its_id_and_nothing_is_cut_at_a_small_limit(self):
        name = "n" * 75
        self.write("open", "first task to do", cwd=f"/work/{name}", days_ago=2)
        self.write("decided", "x " * 150, cwd=f"/work/{name}", days_ago=2)
        self.write("open", "tabstop decided broken format " * 6, cwd=f"/work/{name}", days_ago=1)
        self.read()
        for limit in (150, 300, 600):
            card = self.card(limit=limit, project=name)
            lines = card.splitlines()
            self.assertNotIn(name, lines[0])
            self.assertRegex(lines[0], r"^From Tabstop for p[0-9a-f]{8},")
            self.assertTrue(self.footer(card) or limit == 600, card)
            self.assertFalse(any(line.endswith("…") for line in lines), lines)


class Lines(CardTest):
    def test_a_long_prompt_is_whole_in_the_card(self):
        prompt = " ".join(f"prompt{n:02d}" for n in range(35))  # 279 characters
        self.msg(prompt)
        self.read()
        card = self.card(limit=100_000)
        self.assertIn(prompt, card)
        self.assertNotIn("…", card)


    def test_not_shown_counts_notes_and_messages(self):
        for number in range(4):
            self.write("open", f"open task number {number} " + "padding " * 8, days_ago=3 + number)
            self.write("rule", f"rule number {number} " + "padding " * 8, days_ago=3 + number)
            self.write(
                "decided", f"decision number {number} " + "padding " * 8, days_ago=3 + number
            )
        for number in range(3):
            self.msg(f"a message that is long enough number {number}", minutes_ago=10 + number)
        self.read()
        full = self.card(limit=100_000)
        total = {key: len(value) for key, value in self.bytype(full).items()}
        total["decided"] = 4  # the card shows the newest 3 and counts the rest
        names = {
            "open": ("to do item", "to do items"),
            "rule": ("rule", "rules"),
            "decided": ("decision", "decisions"),
            "msg": ("message", "messages"),
        }
        seen_message_drop = False
        for limit in range(340, len(full), 53):
            card = self.card(limit=limit)
            shown = {key: len(value) for key, value in self.bytype(card).items()}
            left = {key: total[key] - shown[key] for key in names}
            expect = ", ".join(
                f"{left[key]} {names[key][left[key] != 1]}"
                for key in ("open", "rule", "decided", "msg")
                if left[key]
            )
            footer = self.footer(card)
            self.assertRegex(
                footer.replace(" and ", ", "),
                rf"^{re.escape(expect)}(, \d+ other lines?)? not shown\. "
                r"See tabstop status alpha --all$",
                f"limit {limit}: {footer!r} vs {expect!r}",
            )
            seen_message_drop = seen_message_drop or "message" in footer
        self.assertTrue(seen_message_drop)
        self.assertEqual(
            self.footer(self.card(limit=len(full))),
            render_card.not_shown_line({"decided": 1}, "alpha"),
        )



class Never(CardTest):

    def test_card_never_shows_notes_from_out_of_scope_or_ignored_folders(self):
        self.write("open", "in scope task", days_ago=2)
        self.write("open", "beta scoped task", days_ago=2, cwd="/work/beta")
        self.narrow("/work/alpha")
        self.assertNotIn("beta scoped", self.card())
        self.assertNotIn(
            "beta scoped", self.card(project=tabstop_projects.project_id("/work/beta"))
        )
        scope.ignore(self.db, "/work/alpha", self.now)
        self.assertNotIn("in scope task", self.card())


class Limits(CardTest):
    def adversarial(self, name_chars=500):
        cwd = "/work/" + "n" * name_chars
        for number in range(20):
            self.turn(
                f"tabstop decided: bad {number}, was: missing{number:04d} " + "z" * 150,
                cwd=cwd,
                days_ago=1,
                folder="adv",
            )
        sessions = [
            FakeSession(
                self.root,
                f"st{number}",
                cwd=cwd,
                folder=f"st{number}",
                at=self.now - timedelta(hours=2),
            )
            for number in range(3)
        ]
        for number, fake in enumerate(sessions):
            fake.ai(f"tabstop state: long state {number} " + "s" * 400)
        for number in range(6):
            self.turn(
                f"tabstop decided: padded open {number} " + "o" * 150,
                cwd=cwd,
                days_ago=1,
                folder="adv",
            )
        self.read()
        return tabstop_projects.project_id(cwd)

    def test_card_stays_within_limit(self):
        project = self.adversarial()
        for limit in (300, 600, 2000):
            card = self.card(limit=limit, project=project)
            lines = card.splitlines()
            self.assertLessEqual(len(card), limit)
            self.assertTrue(lines[0].startswith("From Tabstop for "))
            self.assertLessEqual(len(lines[0]), 60 + 200)
            footer = self.footer(card)
            self.assertTrue(footer, card)
            self.assertLessEqual(len(footer), 120)
            command = re.search(r"tabstop status (\S+) --all", footer).group(1)
            self.assertEqual(
                tabstop_view.resolve(self.db, tabstop_view.view(self.db, self.now), command)[0],
                project,
            )
            self.assertFalse([x for x in lines if x.startswith(("PROBLEM", "Needs attention"))])
            self.assertNotIn("unknown-target", card)  # the writer hears of it in the next prompt
            if limit == 300:
                self.assertIn("other line", footer)

    def test_a_cramped_card_never_ends_a_line_in_a_stub(self):
        project = self.adversarial()
        for limit in range(280, 340):
            card = self.card(limit=limit, project=project)
            self.assertLessEqual(len(card), limit)
            for line in card.splitlines()[1:]:
                if line.endswith("…"):
                    self.assertGreaterEqual(len(line), 20, f"limit {limit}: {line!r}")


    def test_random_fixtures_stay_within_limit(self):
        rand = random.Random(7)
        for seed in range(6):
            cwd = f"/work/rand{seed}"
            lines = []
            for _ in range(rand.randint(0, 30)):
                kind = rand.choice(["open", "rule", "decided", "state"])
                lines.append(
                    f"tabstop {kind}: "
                    + " ".join("w" * rand.randint(1, 12) for _ in range(rand.randint(1, 60)))
                )
            self.turn(*lines, cwd=cwd, days_ago=1, folder="adv") if lines else None
            for _ in range(rand.randint(0, 6)):
                self.msg(
                    "message " + "m" * rand.randint(1, 300) + " words more",
                    minutes_ago=rand.randint(1, 500),
                    cwd=cwd,
                )
            self.read()
            project = tabstop_projects.project_id(cwd)
            for limit in sorted(rand.sample(range(300, 2600), 8)):
                card = (
                    self.card(limit=limit, project=project)
                    if self.db.execute(
                        "SELECT 1 FROM event_rows WHERE project = ?", (project,)
                    ).fetchone()
                    else ""
                )
                self.assertLessEqual(len(card), limit, f"seed {seed} limit {limit}")

    def test_card_escape_safety(self):
        self.write("decided", "red \x1b[31mtext\x1b[0m and \x07bell \x00nul", days_ago=2)
        self.write("state", "state \x1b]0;title\x07 here", days_ago=1)
        self.turn("tabstop decided: bad, was: nothing\x1b[1mhere", days_ago=1)
        self.msg("typed \x1b[2J words \x08 more", minutes_ago=3)
        self.read()
        card = self.card()
        self.assertIn("red", card)
        self.assertIsNone(re.search(r"[\x00-\x09\x0b-\x1f\x7f]", card), repr(card))
        self.write("decided", "name check", days_ago=1, cwd="/work/al\x1bpha")
        card = self.card(project=tabstop_projects.project_id("/work/al\x1bpha"))
        self.assertIsNone(re.search(r"[\x00-\x09\x0b-\x1f\x7f]", card), repr(card))




class Cost(CardTest):
    pass

    def test_card_large_history_within_hook_budget(self):
        fake = FakeSession(
            self.root, "big", cwd="/work/alpha", folder="big", at=self.now - timedelta(days=3)
        )
        for number in range(10_000):
            fake.typed("ok" if number % 5 else f"a real message number {number}")
        fake.ai(
            "\n".join(f"tabstop decided: lone item {number}" for number in range(300)), uuid="lone-1"
        )
        lines, uuid = [], "chain-1"
        for number in range(500):
            lines.append(
                f"tabstop decided: chain step {number}"
                + (f", was: {note_ref('decided', uuid, number - 1)}" if number else "")
            )
        fake.ai("\n".join(lines), uuid=uuid)
        self.read()
        env = {
            "TABSTOP_DB": str(self.path),
            "TABSTOP_TRANSCRIPTS": str(self.root),
            "TABSTOP_READER": "off",
        }
        nightly = bool(os.environ.get("READPATH_NIGHTLY"))
        runs = 9 if nightly else 2

        def calibrate():
            began = time.perf_counter()
            sum(i * i for i in range(2_000_000))
            return time.perf_counter() - began

        built, elapsed, calibration = [], [], []
        for _ in range(runs):
            if nightly:
                calibration.append(
                    calibrate()
                    # calibrate, time, calibrate, time: the load during each timing is sampled right
                    # next to it
                )
            out = io.StringIO()
            began, wall = (
                time.process_time(),
                time.monotonic(),
            )  # CPU time for the day budget (load-robust); elapsed time for the nightly gate
            with mock.patch.dict(os.environ, env), redirect_stdout(out):
                session.hook(json.dumps({"cwd": "/work/alpha", "session_id": "hook"}))
            built.append(time.process_time() - began)
            elapsed.append(time.monotonic() - wall)
            if nightly:
                calibration.append(calibrate())
        context = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn("ran out of time", context)
        # the chain's newest step is the one that stands, and no older step of the chain shows
        self.assertNotRegex(context, r"chain step (?!499\b)\d+")
        everything = self.card(limit=100_000)
        self.assertIn("chain step 499", everything)
        self.assertNotIn("chain step 498", everything)
        # Budgets. 0.3 s is the laptop-idle target; it was measured at 0.34-0.41 s inside the full
        # suite under load, so one observation cannot gate it.
        # Day: CPU time, best of two, below 1.0 s (a gross-regression guard). Nightly
        # (READPATH_NIGHTLY=1): nine runs, each with a calibration loop immediately
        # BEFORE and AFTER it; the run's budget is 0.3 s x (the larger of the two calibrations /
        # CALIBRATION_IDLE_S, at least 1), so sustained or changing load scales
        # exactly the sample it affected. The gate is the MEDIAN of the nine (elapsed / budget)
        # ratios, which must be below 1: a majority of runs over budget fails.
        self.assertLess(min(built), 1.0, built)
        if nightly:
            ratios = [
                elapsed[i]
                / (
                    0.3
                    * max(1.0, max(calibration[2 * i], calibration[2 * i + 1]) / CALIBRATION_IDLE_S)
                )
                for i in range(runs)
            ]
            self.assertLess(
                statistics.median(ratios),
                1.0,
                f"nightly: median of elapsed/budget over {runs} runs; elapsed "
                f"{[round(e, 3) for e in elapsed]}, calibrations "
                f"{[round(c, 3) for c in calibration]}",
            )



class CardEdges(CardTest):
    def fill(self, cwd, per_type, words, message=True):
        lines = [
            f"tabstop {kind}: {kind} number {number} " + "w" * words
            for kind in ("open", "rule", "decided")
            for number in range(per_type)
        ]
        self.turn(*lines, cwd=cwd, days_ago=1, folder="fill")
        if message:
            self.msg("one message with enough words", minutes_ago=3, cwd=cwd)
        self.read()
        return tabstop_projects.project_id(cwd)

    def test_footer_cost_is_real_at_a_plain_forty_character_name(self):
        project = self.fill("/work/" + "n" * 40, 30, 120)
        card = self.card(project=project)
        self.assertLessEqual(len(card), render_card.CARD_CHARS)
        self.assertTrue(self.footer(card))

    def test_card_never_passes_its_limit_over_names_and_counts(self):
        rand = random.Random(11)
        for length in (1, 12, 40, 59, 60, 61, 75):
            for per_type in (2, 7, 30):
                cwd = f"/work/{'n' * length}{per_type}"
                project = self.fill(
                    cwd, per_type, rand.randint(10, 160), message=bool(per_type % 2)
                )
                for limit in (420, 700, 1200, 2000):
                    card = self.card(limit=limit, project=project)
                    self.assertLessEqual(
                        len(card), limit, f"name {length} count {per_type} limit {limit}"
                    )

    def test_one_window_of_the_newest_200_authorized_messages(self):
        old = FakeSession(
            self.root,
            "oldscript",
            cwd="/work/alpha",
            folder="oldscript",
            at=self.now - timedelta(minutes=2000),
        )
        old.typed("run the nightly job now", origin="sdk")
        useful = FakeSession(
            self.root,
            "useful",
            cwd="/work/alpha",
            folder="useful",
            at=self.now - timedelta(minutes=1500),
        )
        for number in range(3):
            useful.typed(f"useful words here {number}")
        busy = FakeSession(
            self.root,
            "busy",
            cwd="/work/alpha",
            folder="busy",
            at=self.now - timedelta(minutes=600),
        )
        for _ in range(200):
            busy.typed("ok")
        self.read()
        card = self.card()
        self.assertNotIn("useful words", card)
        self.assertNotIn("script:", card)
        self.assertNotIn("nightly", card)




class StatusWindow(CardTest):
    """Status quotes a few typed messages; it reads only as many authorized rows as it needs, not
    the whole history."""

    def test_recent_messages_stops_after_enough_typed(self):
        for number in range(40):
            self.msg(f"typed message number {number}", minutes_ago=100 + number)
        self.read()
        consumed = []
        real = self.db

        class Counting:
            def __getattr__(self, name):
                return getattr(real, name)

            def execute(self, sql, *args):
                cursor = real.execute(sql, *args)
                if "FROM events" not in sql:
                    return cursor

                def rows():
                    for row in cursor:
                        consumed.append(row)
                        yield row

                return rows()

        project = next(iter(tabstop_view.view(self.db, self.now).names))
        found = messages.recent_messages(Counting(), project, 5)
        self.assertEqual(len(found), 5)
        self.assertEqual(found[-1], "typed message number 0 (m1-1)")
        self.assertLessEqual(len(consumed), 5, len(consumed))
