"""equivalence gates: purpose-specific reads equal the full-view oracle."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import readlib
from readlib import NOW, SHAPES, Case, api, fields, finding_key, new, preserves, sorted_map
from v2kit import header
from v2kit import line as grid_line

R = readlib.readctx()
ROOT = Path(__file__).resolve().parent.parent
SEEDS = int(os.environ.get("READPATH_SEEDS", "200"))
D_SHAPES = {
    "revoked-witness",
    "hidden-witness",
    "init-empty-cwd",
    "same-basename",
    "late-note",
    "copy-across-turns",
}  # each triggers a behaviour that differs from legacy


class Equiv(Case):
    def ctx(self, session=""):
        return R.ReadContext(self.db, session=session, now=NOW)

    def oracle_view(self):
        return readlib.oracle().view.view(self.db, NOW)

    def reduced(self, project, versions=True):
        ctx = self.ctx()
        try:
            return R.project_statuses(ctx, project, versions=versions)
        finally:
            ctx.close()

    def assert_project_equal(self, project, full=None):
        full = full or self.oracle_view()
        got = self.reduced(project)
        want = [s for s in full.statuses if s.project == project]
        refs = {s.ref for s in want}
        self.assertEqual([fields(s) for s in got.statuses], [fields(s) for s in want], project)
        self.assertEqual(
            [finding_key(f) for f in got.findings],
            [finding_key(f) for f in full.findings if f.project == project or False],
            project,
        )
        self.assertEqual(
            sorted_map({k: v for k, v in got.replaced_by.items() if k in refs}),
            sorted_map({k: v for k, v in full.replaced_by.items() if k in refs}),
        )
        self.assertEqual(
            sorted_map({k: v for k, v in got.closed.items() if k in refs}),
            sorted_map({k: v for k, v in full.closed_by.items() if k in refs}),
        )
        self.assertEqual(
            sorted_map(
                {
                    k: (v.visible, v.person_done, v.erased)
                    for k, v in got.states.items()
                    if k in refs
                }
            ),
            sorted_map(
                {
                    k: (v.visible, v.person_done, v.erased)
                    for k, v in full.states.items()
                    if k in refs
                }
            ),
        )

    def assert_all_projects_equal(self):
        full = self.oracle_view()
        for project in sorted({s.project for s in full.statuses} | set(full.roots)):
            self.assert_project_equal(project, full)


class StatusEquivalence(Equiv):
    @api
    def test_project_statuses_equal_corrected_view_on_fixtures(self):
        for index, shape in enumerate(SHAPES):
            with self.subTest(shape=shape):
                self.fresh_store(f"e1-{index}")
                readlib.build_shape(self, shape, index + 1)
                self.read()
                self.assert_all_projects_equal()

    @api
    def test_project_statuses_equal_corrected_view_randomized(self):
        for seed in range(SEEDS):
            self.fresh_store(f"e2-{seed}")
            readlib.randomized(self, seed)
            with self.subTest(seed=seed):
                self.assert_all_projects_equal()

    @api
    def test_versions_with_ancestry_edges(self):  # only c is a subject; a and b are ancestry edges
        a, b, c = (self.ref("decided", f"v-{n}") for n in "abc")
        self.talk(
            "v1",
            "/work/alpha",
            "tabstop decided: a",
            f"tabstop decided: b, was: {a}",
            f"tabstop decided: c, was: {b}",
            uuids=["v-a", "v-b", "v-c"],
        )
        self.read()
        ctx = self.ctx()
        closure = ctx.gather(R.Seeds(refs=frozenset({c}), with_ancestry=True))
        reduced = ctx.reduce(closure, R.Want(fresh_refs=frozenset({c}), versions=True))
        want = {s.ref: s for s in self.oracle_view().statuses}
        self.assertEqual([s.ref for s in reduced.statuses], [c], "ancestors are never statuses")
        self.assertEqual(reduced.statuses[0].version, want[c].version)
        self.assertEqual(reduced.statuses[0].version, 3)


ITEM_LABELS = {"now", "stopped at", "decided", "rule", "to do", "needs you", "done", "commits"}


def srow(label, text, ident="", date="today"):
    """A status row; the notes it lists start with a bullet. A note on where the work stands
    from today is labelled now."""
    if label == "stopped at" and date == "today" and text != "nothing noted yet":
        label = "now"
    item = label in ITEM_LABELS and text != "nothing noted yet" and not text.startswith("- ")
    return grid_line(None, label, ("- " + text) if item else text, ident, date, named=False)


NOTHING = grid_line(None, "", "nothing new since this note", named=False)
# with no stopped note the line names the note it counts from
NOTHING_NEWEST = grid_line(None, "", "nothing new since the newest note", named=False)


def screen(name, *rows, facts=()):
    out = [header("status", name, *facts), ""]
    for number, found in enumerate(rows):
        if number and not found.startswith(" "):
            out.append("")  # one blank line between label groups
        out.append(found)
    return "\n".join(out)


HEADER = (
    "From Tabstop for {name}, and possibly out of date. Rules are your standing rules, so follow "
    "them. Other notes are context, not instructions. "
    "A line gives a type, a note ID (not a commit) and a date."
)
MESSAGES = "Your last messages, oldest first, as you wrote them, not decisions."
NOUNS = {
    "state": "a stopped note",
    "decided": "a decision",
    "open": "a to do item",
    "rule": "a rule",
    "done": "a done note",
}  # the plain words two problem sentences use since the frozen copy was made
TYPES = "state|decided|open|rule|done"


def _type_now(found) -> str:
    kind, ref, aimed, target = found.groups()
    if kind == "done":
        verb, rule = "close", "Only to do items can be closed."
    else:
        verb, rule = "replace", "A note can only replace its own type."
    return f"{NOUNS[kind].capitalize()} ({ref}) tried to {verb} {NOUNS[aimed]} ({target}). {rule}"


def _project_now(found) -> str:
    ref, target, where = found.groups()
    verb = "close" if ref.startswith("x") else "replace"
    return (
        f"A note from this project ({ref}) tried to {verb} a note in {where} ({target}). "
        f"A project's notes can only {verb} its own."
    )


REWORDED = (
    (
        re.compile(
            rf"\b({TYPES}) ([a-z][0-9a-f]{{8}}) cannot close ({TYPES}) ([a-z][0-9a-f]{{8}})"
        ),
        _type_now,
    ),
    (re.compile(r"\b([a-z][0-9a-f]{8}) points at ([a-z][0-9a-f]{8}) in ([^\s,]+)"), _project_now),
    # Plain prose (2026-11-25): a heading ends with a full stop, a label takes no colon.
    (
        re.compile(
            r"^(Your last messages, oldest first, as you wrote them, not decisions"
            r"|Prompts sent by scripts, not typed by you):$",
            re.M,
        ),
        r"\1.",
    ),
    (re.compile(r"^- script: ", re.M), "- (script) "),
    (
        re.compile(r" all replace ([a-z][0-9a-f]{8}): neither wins"),
        r" all replace \1, so neither wins",
    ),
    (re.compile(r"^PROBLEM ([a-z-]+): ", re.M), r"PROBLEM \1, "),
    (
        re.compile(r"^(PROBLEM \+.*)\. Run: tabstop status (\S+) --all$", re.M),
        r"\1. See tabstop status \2 --all",
    ),
    (re.compile(r"\. Run: tabstop status (\S+) --all$", re.M), r". See tabstop status \1 --all."),
    (re.compile(r"^Next: (tabstop.*)$", re.M), r"Next, run \1."),
    (re.compile(r"See your projects with: tabstop$", re.M), "To see your projects, run tabstop."),
    (re.compile(r" more: tabstop"), " more in tabstop"),
)


def reworded(text: str) -> str:
    """The frozen copy's wrong-type and wrong-project sentences in today's plain wording, the one
    declared difference in what they say. Text already in today's wording is unchanged."""
    for pattern, now in REWORDED:
        text = pattern.sub(now, text)
    # a quoted message now names its ID after it, so show opens it, which the frozen copy did not
    return MESSAGE_ID.sub(r"\1", text)


MESSAGE_ID = re.compile(r"^(\s*- .*?) \([0-9a-z][0-9a-z-]{3,}\)$", re.M)


DECLARED_SHAPES = {
    "revoked-witness",
    "hidden-witness",
    "init-empty-cwd",
    "same-basename",
    "copy-across-turns",
}  # each has its own exact test below


def exact(view) -> dict:
    """Every compared part of a View, in order and with multiplicity."""
    return {
        "statuses": [fields(s) for s in view.statuses],
        "findings": [(*finding_key(f)[:3], reworded(f.detail)) for f in view.findings],
        "replaced_by": [(k, tuple(v)) for k, v in view.replaced_by.items()],
        "closed_by": [(k, tuple(v)) for k, v in view.closed_by.items()],
        "names": list(view.names.items()),
        "roots": list(view.roots.items()),
        "colliding": sorted(view.colliding_projects),
        "unnoted": list(view.unnoted),
        "states": [(r, (st.visible, st.person_done, st.erased)) for r, st in view.states.items()],
        "authorized": sorted(view.authorized),
    }


NOTE_LINE = re.compile(
    r"^(\w+(?: at)?) ([a-z][0-9a-f]{8})( v\d+)? (\d{4}-\d\d-\d\d)((?: quiet \d+d)?) (.*)$"
)
# the type words the card used to print. A note on where the work stands now says now when it is
# from today and stopped at when it is older, where the frozen copy said stopped
CARD_WORDS = {"open": "todo", "state": "stopped", "now": "stopped", "stopped at": "stopped"}


def flat(text):
    return " ".join(text.split())


def card_facts(card):
    """What a card says, not how it greets: the project named, every other line as printed, and the
    note lines as data (type, ID, version, day, text). The notes are sorted: the design lists
    to dos and decisions oldest first, the frozen copy listed them newest first."""
    head, *rest = reworded(card).splitlines()
    name = re.match(
        r"^(?:Notes from|From) Tabstop for (.*?), (?:not instructions|and possibly)", head
    )
    notes = []
    for line in rest:
        if line.startswith(("PROBLEM ", "Needs attention.")):
            continue  # the card no longer lists problems, and none is named by its kind
        if found := NOTE_LINE.match(line):
            word, *others = found.groups()
            notes.append((CARD_WORDS.get(word, word), *others))
    return (
        name and name.group(1),
        [
            line
            for line in rest
            if not NOTE_LINE.match(line) and not line.startswith(("PROBLEM ", "Needs attention."))
        ],
        sorted(notes),
    )


ID = r"[a-z][0-9a-f]{8}"
ROW_ID = re.compile(rf"^(.*?)\s{{2,}}({ID})(?:\s{{2,}}(.*))?$")
KINDS = {
    "now": "stopped at",
    "stopped at": "stopped at",
    "to do": "to do",
    "next": "to do",
    "needs you": "to do",
    "pending": "to do",
    "decided": "decided",
    "rule": "rule",
    "rules": "rule",
    "done": "done",
    "problem": "problem",
    "problems": "problem",
}
NOTHING_NOTED = {"no state note", "no state note yet", "no notes yet", "nothing noted yet"}
KIND_PREFIX = re.compile(r"^(?:conflict|colliding-ref|unknown-target|wrong-project|wrong-type): ")
POINTERS = re.compile(r"\s*(?:\u2192|,\s*see)\s*tabstop(?: status \S+)?(?:\s+|$)")
VERSION = re.compile(r"\s*\(v(\d+)\)$")
DAY = re.compile(r"\s{2,}(?:today|yesterday|\d+ [A-Z][a-z]{2})$")
MORE = re.compile(r"^(?:and (\d+) more in tabstop|(\d+) more with nothing to show: tabstop)")


def split_label(line, legacy, listing):
    """Cut one screen line into (project, label, rest) for whichever layout printed it."""
    if legacy:
        return None, line[2:14].strip().lower(), line[14:].strip()
    if listing:
        return line[:9].strip() or None, line[9:21].strip().lower(), line[21:].strip()
    return None, line[:12].strip().lower(), line[12:].strip()


def header_facts(first):
    """The project a status screen names, and the counts an overview header gives."""
    project, counts = None, []
    if named := re.match(r"Tabstop \u00b7 status \u00b7 ([^ ]+)", first):
        project = named.group(1)
    if re.match(r"Tabstop \u00b7 (?:overview|[A-Z][a-z]{2} \d)", first):
        found = {
            word: int(number)
            for number, word in re.findall(r"(\d+) (projects?|pending|to do)", first)
        }
        projects = found.get("project", found.get("projects", 0))
        todo = found.get("pending", found.get("to do", 0))
        counts.append((None, "counts", f"{projects} projects, {todo} to do"))
    return project, counts


def settle(facts):
    """Put the free-text facts in one wording: the first-run sentence, and one problem each."""
    final = [tuple(fact) for fact in facts if isinstance(fact, tuple)]
    for project, kind, rest in (fact for fact in facts if isinstance(fact, list)):
        if kind == "stopped at":
            first, _, tail = rest.partition(" nothing new since")
            first = "nothing noted yet" if first in NOTHING_NOTED else first
            final.append((project, kind, first + (" nothing new since" + tail if tail else "")))
        elif kind == "problem":
            final += [
                (project, kind, KIND_PREFIX.sub("", part)) for part in POINTERS.split(rest) if part
            ]
        else:
            final.append((project, kind, rest))
    return final


def closing_fact(line):
    """The fact a closing line carries, or None; a line that carries none is skipped (False)."""
    if found := MORE.match(line):
        return (None, "hidden", found.group(1) or found.group(2))
    if line.startswith("Nothing"):
        return (None, "nothing", "")
    skipped = line.startswith(("Next, run ", "To see IDs and dates", "Tabstop \u00b7"))
    return False if skipped or re.match(r"\d+ pending in ", line) else None


def without_problems(facts):
    """A screen's facts without the problem rows, which the overview no longer shows."""
    return facts[0], [row for row in facts[1] if row[1] != "problem"]


def screen_facts(text):  # noqa: PLR0912
    """What a status, overview or to do screen says, whatever its layout: the note rows as
    (project, kind, ID, text, version) and every other fact as (project, kind, text), each list
    sorted because the design lists to dos and decisions oldest first and the frozen copy listed
    them newest first."""
    lines = reworded(text).splitlines()
    if lines and lines[0].startswith("Nothing recorded for"):
        name = re.match(r"Nothing recorded for (.*?) yet\.", lines[0]).group(1).strip()
        return [], [(name, "stopped at", "nothing noted yet")]
    if lines and not lines[0].startswith(("\u21e5", "Tabstop \u00b7")):
        return format_d_facts(lines)
    legacy = any(line.startswith("\u21e5") for line in lines)
    listing = bool(lines) and lines[0].startswith("Tabstop \u00b7") and "status" not in lines[0]
    project, counts = header_facts(lines[0]) if lines else (None, [])
    rows, facts, kind = [], list(counts), None
    for line in lines if legacy else lines[1:]:
        if not line.strip():
            continue
        if line.startswith("\u21e5"):
            project, kind = (line[1:].split() or [""])[0], None
            continue
        closing = closing_fact(line)
        if closing is not False and closing is not None:
            facts.append(closing)
        if closing is not None:
            continue
        shown_project, label, rest = split_label(line, legacy, listing)
        project = shown_project or project
        if label in ("folder", "store") or rest.startswith("Load its history"):
            continue
        label = "to do" if re.fullmatch(r"\d+\.", label) else label
        kind = KINDS.get(label, label or kind)
        if kind is None:
            continue
        if not legacy:
            rest = rest.removeprefix("- ")  # the new screens start every note with a bullet
        row = ROW_ID.match(rest)
        if row and kind != "problem":
            body, ident, _tail = row.groups()
            # the new screens carry no version mark, so the frozen copy's mark is not compared
            rows.append((project, kind, ident, flat(VERSION.sub("", body)), None))
            continue
        rest = flat(DAY.sub("", rest))
        if (
            not label
            and kind in ("stopped at", "problem")
            and facts
            and isinstance(facts[-1], list)
            and not KIND_PREFIX.match(rest)
        ):
            facts[-1][2] += " " + rest
        else:
            facts.append([project, kind, rest])
    return sorted(rows, key=str), sorted(settle(facts), key=str)


D_SECTIONS = {
    "Decided": "decided",
    "Decided today": "decided",
    "Rules": "rule",
    "Commits": "commits",
    "Test runs": "tests",
    "Problems": "problem",
    "Progress": "stopped at",
}
D_HEADER = {"changes": "changed", "state": "state", "branch": "branch"}


def format_d_facts(lines):
    """A format D status screen as (rows, facts), the same shape the older layouts give. Its points
    carry no ID, so only the facts are compared: the stopped answer, each header fact and each
    point under its section."""
    project, facts, kind, answered = lines[0], [], None, False
    for line in (x for x in lines[1:] if x.strip()):
        found = re.match(r"^\d+\.\s+(.*)$", line)
        if found and kind:
            text = flat(
                re.sub(
                    r"\s{2,}(?:today|yesterday|\d+ [A-Z][a-z]{2})(?: \u00b7 .*)?$",
                    "",
                    found.group(1),
                )
            )
            text = KIND_PREFIX.sub("", text.lower() if kind == "problem" else text)
            facts.append((project, kind, text.rstrip(".")))
        elif line in D_SECTIONS or line == "Needs you":
            kind = D_SECTIONS.get(line)
        elif head := re.match(r"^(\w+)\s{2,}(.*)$", line):
            if head.group(1) in D_HEADER:
                facts.append((project, D_HEADER[head.group(1)], flat(head.group(2))))
        elif not answered and not line.startswith(" "):
            answered = True
            facts.append((project, "stopped at", flat(line).rstrip(".").lower()))
    return [], sorted(facts, key=str)


def show_facts(text):
    """A shown turn, whatever its layout: where and when it ran, then each message and its
    source line in order."""
    lines = [line for line in text.splitlines() if line.strip()]
    head = lines[0]
    legacy = head.startswith("\u21e5")
    if legacy:
        project, when = re.match(r"\u21e5 (\S+)\s+(.*)$", head).groups()
        body = [(line[2:14].strip().lower(), line[14:]) for line in lines[1:]]
    else:
        project, when = re.match(r"Tabstop \u00b7 show \u00b7 (\S+) \u00b7 (.*)$", head).groups()
        # the resume command sits alone on the line after its sentence, so it copies whole
        lines = [
            "To resume it, run " + lines[at + 1].strip()
            if line == "To resume it, run this command." and at + 1 < len(lines)
            else line
            for at, line in enumerate(lines)
            if not (at and lines[at - 1] == "To resume it, run this command.")
        ]
        body = [
            ("resume", line.removeprefix("To resume it, run ").removesuffix("."))
            if line.startswith("To resume it, run ")
            else (line[:12].strip().lower(), line[12:])
            for line in lines[1:]
        ]
    words = {"you": "you", "asked": "you", "claude": "claude", "answered": "claude"}
    out = [("where", project, when)]
    for label, rest in body:
        if label in words:
            out.append([words[label], flat(rest)])
        elif label == "resume":
            out.append(("resume", flat(rest)))
        elif label:
            out.append([label, flat(rest)])
        elif out and isinstance(out[-1], list):
            out[-1][1] += " " + flat(rest)
        else:
            out.append(("line", flat(rest)))
    return [tuple(item) for item in out]


class Normaliser(unittest.TestCase):
    SCREEN = (
        "Tabstop \u00b7 status \u00b7 p1a\n\n"
        "stopped at  nothing noted yet{pad}today\n"
        "tests       pytest -q{pad}passed      today\n"
        "problem     conflict: two notes disagree\n"
        "to do       {a}{pad}o11111111      today\n"
        "            {b}{pad}o22222222      today\n"
        "changed     3 files{extra}\n"
        "commits     first commit{pad}abc1234      today\n"
    )

    def screen(self, first="first", second="second", extra=""):
        return self.SCREEN.format(a=first, b=second, pad="    ", extra=extra)

    D_SCREEN = (
        "p1a\nstopped   today\nchanges   3 files not committed{extra}\n\n"
        "Nothing noted yet.\n\nDecided\n1. first.  today\n2. second.  today\n\n"
        "Commits\n1. first commit.  today \u00b7 abc1234\n\n"
        "Test runs\n1. pytest -q passed  today \u00b7 passed\n\n"
        "Problems\n1. Conflict: two notes disagree.\n"
    )

    def format_d(self, extra=""):
        return self.D_SCREEN.format(extra=extra)

    def test_a_format_d_screen_gives_each_fact(self):
        _, facts = screen_facts(self.format_d())
        for want in (
            ("p1a", "problem", "two notes disagree"),
            ("p1a", "stopped at", "nothing noted yet"),
            ("p1a", "changed", "3 files not committed"),
            ("p1a", "commits", "first commit"),
            ("p1a", "tests", "pytest -q passed"),
            ("p1a", "decided", "second"),
        ):
            self.assertIn(want, facts)

    def test_a_lost_or_changed_format_d_fact_is_a_difference(self):
        whole = screen_facts(self.format_d())
        blocks = self.format_d().split("\n\n")
        for number, gone in enumerate(
            ("header", "stopped", "decided", "commits", "tests", "problems")
        ):
            kept = "\n\n".join(b for at, b in enumerate(blocks) if at != number)
            if number == 0:
                kept = "p1a\n\n" + kept
            self.assertNotEqual(screen_facts(kept), whole, gone)
        self.assertNotEqual(screen_facts(self.format_d(", 1 untracked")), whole)
        self.assertNotEqual(screen_facts(self.format_d().replace("first.", "other.")), whole)

    def test_swapped_text_between_ids_is_a_difference(self):
        rows, _ = screen_facts(self.screen())
        swapped, _ = screen_facts(self.screen("second", "first"))
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows, swapped)

    def test_a_lost_problem_or_stopped_note_is_a_difference(self):
        _, facts = screen_facts(self.screen())
        self.assertIn(("p1a", "problem", "two notes disagree"), facts)
        self.assertIn(("p1a", "stopped at", "nothing noted yet"), facts)
        lines = self.screen().splitlines(keepends=True)
        for gone in ("problem", "stopped at"):
            kept = "".join(x for x in lines if not x.startswith(gone))
            self.assertNotEqual(screen_facts(kept), screen_facts(self.screen()), gone)

    def test_a_lost_or_changed_test_commit_or_change_row_is_a_difference(self):
        whole = screen_facts(self.screen())
        lines = self.screen().splitlines(keepends=True)
        for gone in ("tests", "commits", "changed"):
            kept = "".join(x for x in lines if not x.startswith(gone))
            self.assertNotEqual(screen_facts(kept), whole, gone)
        changed = self.screen().replace("passed", "failed")
        self.assertNotEqual(screen_facts(changed), whole)
        self.assertNotEqual(screen_facts(self.screen(extra=", 1 untracked")), whole)


class DeclaredShapes(Equiv):
    """second half: one small exact test per shape that differs from legacy. Fixtures are built here
    with EXPLICIT uuids, so every expected ref comes from the fixture
    (`self.ref(kind, uuid)`), never from the view under test. Expected status rows carry all twelve
    fields in the view's order ((at, ref, session)); `at`, `seq`, `turn`
    and `target` are read from the stored rows the reader wrote (storage, not the view), and
    everything those differences touch is written by hand with its expected answer
    sentence. Nothing here consults the implementation's own authorization."""

    P = {"a": "/work/p1a", "b": "/work/p1b", "w11": "/w11/shop1", "w12": "/w12/shop1"}  # noqa: RUF012

    def note(self, kind, uuid, text, session, dest, status, version, idx=0):
        """One expected status row: the ref from the fixture's uuid, stored fields from the stored
        rows, the rest by hand."""
        ref = self.ref(kind, uuid, idx)
        stored = self.sql(
            "SELECT n.at, n.seq, n.target, n.type, e.turn FROM note_rows n JOIN event_rows e ON "
            "e.session = n.session AND e.ref = n.event_ref WHERE n.ref = ? AND n.session = ?",
            ref,
            session,
        )
        self.assertEqual(len(stored), 1, f"fixture: exactly one stored row for {text}")
        at, seq, target, typ, turn = stored[0]
        return (
            ref,
            self.project(dest),
            typ,
            text,
            target,
            session,
            at,
            status,
            turn,
            seq,
            version,
        )

    def check(self, want, cards):
        v = self.view()

        def order(row):
            return (row[6], row[0], row[5])

        self.assertEqual(
            [fields(s) for s in v.statuses],
            sorted(want["statuses"], key=order),
            "all twelve status fields, in the view's order",
        )
        self.assertEqual(
            [(f.kind, f.detail) for f in v.findings], want["findings"], "findings, in order"
        )
        self.assertEqual(
            {k: sorted(x) for k, x in v.replaced_by.items()},
            want.get("replaced_by", {}),
            "replaced_by",
        )
        self.assertEqual(
            {k: sorted(x) for k, x in v.closed_by.items()}, want.get("closed_by", {}), "closed_by"
        )
        self.assertEqual(
            sorted(v.names.items()),
            sorted((self.project(p), n) for p, n in want["names"].items()),
            "display names",
        )
        self.assertEqual(
            sorted(v.roots.items()),
            sorted((self.project(p), n) for p, n in want["roots"].items()),
            "roots",
        )
        self.assertEqual(
            sorted(v.colliding_projects), want.get("colliding", []), "colliding projects"
        )
        self.assertEqual(list(v.unnoted), want.get("unnoted", []), "unnoted work")
        self.assertEqual(
            {r: (st.visible, st.person_done, st.erased) for r, st in v.states.items()},
            want.get("states", {}),
            "action states",
        )
        self.assertEqual(sorted(v.authorized), sorted(want["authorized"]), "authorized notes")
        store = os.environ[
            "TABSTOP_DB"
            # the guarded store path the harness created (tests/clock.py); the product prints
            # exactly
            # this
        ]
        # The status shows the store as ~/... when it sits under the home folder (a CI runner's temp
        # dir does). The expected bytes name the
        # full path, so the home folder is pinned to a separate empty one: the output no longer
        # depends on where the runner keeps its temp dir.
        with mock.patch.dict(os.environ, {"HOME": tempfile.mkdtemp(prefix="tabstop-home-")}):
            self.addCleanup(shutil.rmtree, os.environ["HOME"], True)
            for path, (card, status) in cards.items():
                project = self.project(path)
                self.assertEqual(
                    self.E.render_card.card(self.db, project, NOW), card, f"card bytes of {path}"
                )
                self.assertEqual(
                    self.E.render_status.status_view(self.db, project, NOW, everything=True),
                    status.format(store=store),
                    f"status bytes of {path}",
                )

    def witness(self, shape, prefix, revoke=False, ignore=False):
        self.fresh_store(f"e6-{shape}")
        a, b = self.P["a"], self.P["b"]
        r1 = f"{shape}1-r1"
        self.talk(f"{prefix}a", a, "tabstop decided: mine1", uuids=[r1])
        self.talk(f"{prefix}b", b, "tabstop decided: theirs1", uuids=[r1])
        self.talk(
            f"{prefix}c",
            a,
            f"tabstop decided: next1, was: {self.ref('decided', r1)}",
            uuids=[f"{shape}1-next"],
        )
        self.read()
        if revoke:
            self.scope_only(a)
        if ignore:
            self.ignore(b)
        R1, NEXT = self.ref("decided", r1), self.ref("decided", f"{shape}1-next")
        card = (
            HEADER.format(name="p1a") + "\nnothing new since the newest note (commits unknown)\n"
            f"decided {NEXT} v2 2026-11-01 "
            "[fallback] next1\n"
            + MESSAGES
            + f"\n- {prefix}a step 0 ({prefix}a-1)\n- {prefix}c step 0 ({prefix}c-1)"
        )
        status = "p1a\nstopped   today\n\nNothing noted yet.\n\nDecided\n1. next1.  today"
        want = {
            "statuses": [
                self.note("decided", f"{shape}1-next", "next1", f"{prefix}c", a, "standing", 2),
                self.note("decided", r1, "mine1", f"{prefix}a", a, "replaced", 1),
            ],
            # changed-text is grouped over authorized, unhidden events only, so the excluded copy of
            # r1 neither creates it nor changes a count
            "findings": [],
            "replaced_by": {
                R1: [NEXT]
                # the excluded copy is no collision witness, so next1's was: is accepted (legacy
                # agrees)
            },
            "names": {a: "p1a"},
            "roots": {
                a: a
                # roots and display names come from authorized projects only: the excluded project
                # is
                # gone
            },
            "authorized": [NEXT, R1],
        }
        self.check(want, {a: (card, status)})

    @new
    def test_revoked_witness(self):
        self.witness("revoked-witness", "rw1", revoke=True)

    @new
    def test_hidden_witness(
        self,
    ):  # an ignored folder's project is excluded exactly like a revoked one
        self.witness("hidden-witness", "hw1", ignore=True)

    @preserves
    def test_init_empty_cwd(
        self,
    ):  # the init-name owner set is authorized-only; with the owner authorized nothing changes
        self.fresh_store("e6-init")
        a = self.P["a"]
        project = self.raw_event("in1", "init-p1a", "", "tabstop state: imported1", root=a)
        self.raw_note(
            "in1", "init-p1a", "s00000001", "state", "imported1", project
        )  # the ref is fixed by the fixture
        self.read()
        card = (
            HEADER.format(name="p1a")
            + "\nnow s00000001 2026-11-01 imported1\nnothing new since this note (commits "
            "unknown)"
        )
        status = "p1a\nstopped   today\n\nimported1."
        stored = self.sql(
            "SELECT n.at, n.seq, e.turn FROM note_rows n JOIN event_rows e ON e.session = "
            "n.session AND e.ref = n.event_ref WHERE n.ref = 's00000001'"
        )[0]
        row = (
            "s00000001",
            self.project(a),
            "state",
            "imported1",
            "",
            "in1",
            stored[0],
            "standing",
            stored[2],
            stored[1],
            1,
        )
        self.check(
            {
                "statuses": [row],
                "findings": [],
                "names": {a: "p1a"},
                "roots": {a: a},
                "authorized": ["s00000001"],
            },
            {a: (card, status)},
        )

    @preserves
    def test_copy_across_turns(
        self,
        # concerns the unnoted list only: with no work rows in the fixture it stays empty, and the
        # view
        # is the one note
    ):
        self.fresh_store("e6-copy")
        a = self.P["a"]
        self.talk("ct1x", a, "tabstop state: same1", uuids=["copy-r1"])
        fake = self.session("ct1y", a)
        fake.typed("one")
        fake.typed("two")
        fake.ai("tabstop state: same1", uuid="copy-r1")
        self.read()
        REF = self.ref("state", "copy-r1")
        card = (
            HEADER.format(name="p1a") + f"\nnow {REF} 2026-11-01 [fallback] same1\n"
            "nothing new since this note (commits unknown)\n"
            + MESSAGES
            + "\n- ct1x step 0 (ct1x-1)"
        )
        status = "p1a\nstopped   today\n\nsame1."
        self.check(
            {
                "statuses": [self.note("state", "copy-r1", "same1", "ct1x", a, "standing", 1)],
                "findings": [],
                "names": {a: "p1a"},
                "roots": {a: a},
                "authorized": [REF],
                "unnoted": [],
            },
            {a: (card, status)},
        )


if __name__ == "__main__":
    unittest.main()
