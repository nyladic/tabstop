"""`tabstop status`: where a project stopped, what needs you, then its rows."""

import shlex
import sqlite3
from datetime import datetime
from pathlib import Path

from tabstop.core import proof, textclean
from tabstop.core.viewtypes import Status, View
from tabstop.store.refs import allowed_loaded

from .facts import needs_you, problem_items, problem_text, proof_item
from .git import changed_text, last_commit_of, latest_commits
from .grid import MAX_WIDTH, Grid, blocks, point, title
from .messages import recent_messages
from .notes import (
    HOUSEKEEPING,
    last_active,
    latest_states,
    project_seen,
    real_problems,
    session_ends,
    standing,
    trail,
)
from .since import IN_SCOPE, activity_line, cutoff, from_codex, since_note, since_then, typed_since
from .testview import count_sentence, every_run, proof_data, testruns
from .text import (
    cells,
    counted,
    day_word,
    from_init,
    plain,
    printable,
    said,
    state_label,
)

MAX_STATUS_MESSAGES = 5
COMMITS_SHOWN = 5
NOTES_SHOWN = 5  # the newest decisions and rules shown before "and N more"
SECTION_FLAGS = ("progress", "problems", "decisions", "rules", "commits", "tests")  # as shown


def database_path() -> Path:
    from tabstop.store.paths import default_db_path

    return default_db_path()


def status_sections(
    db: sqlite3.Connection, seen: View, project: str, now: datetime
) -> list[tuple[str, str, list[Status]]]:
    """Give a project's notes by section: a label, a key for --json, and the notes, rules,
    decisions oldest first (other readers rely on this order; see newest_sections)."""
    notes = [n for n in seen.statuses if n.project == project]
    return [
        ("stopped at", "state", latest_states(notes, session_ends(db, project), now)),
        ("rule", "rules", standing(notes, "rule", False)),
        ("decided", "decisions", standing(notes, "decided", False)),
    ]


NEWEST_FIRST = ("rules", "decisions")


def newest_sections(
    db: sqlite3.Connection, seen: View, project: str, now: datetime
) -> list[tuple[str, str, list[Status]]]:
    """status_sections with rules and decisions newest first, as status shows them."""
    return [
        (label, key, notes[::-1] if key in NEWEST_FIRST else notes)
        for label, key, notes in status_sections(db, seen, project, now)
    ]


def status_data(db: sqlite3.Connection, seen: View, project: str, now: datetime) -> dict:
    """Give what `tabstop status` shows, as data, for the text view and --json alike."""
    notes = [n for n in seen.statuses if n.project == project]
    sections = newest_sections(db, seen, project, now)
    return {
        "project": seen.names.get(project, project),
        "folder": seen.roots.get(project) or None,
        "store": str(database_path()),
        "problems": [
            {
                "kind": f.kind,
                "detail": textclean.clean(f.detail, "DETAIL"),
                "refs": list(f.refs),
                "at": f.at or None,
            }
            for f in seen.findings
            if f.project == project
        ],
        "activity": activity_line(db, seen, project, notes, sections[0][2]),
        "messages": recent_messages(db, project, MAX_STATUS_MESSAGES),
        "commits": printed_commits(latest_commits(seen.roots.get(project, ""), None)[0]),
        "last_commit": None
        if sections[0][2]
        else printed_commit(last_commit_of(db, seen.roots.get(project, ""))),
        "tests": [
            {key: run[key] for key in ("at", "result", "command")}
            for run in testruns.history(db, project)
        ],
        "proof": proof_data(db, project),
        "sections": sections,
    }


def printed_commit(commit: dict | None) -> dict | None:
    """A commit as a screen or JSON shows it, with its subject cleaned by the COMMIT profile."""
    if not commit:
        return commit
    return {**commit, "subject": textclean.clean(commit["subject"], "COMMIT")}


def printed_commits(commits: list[dict]) -> list[dict]:
    return [printed_commit(commit) or commit for commit in commits]


def note_item(label: str, note: Status, today, marked: bool = False) -> tuple:
    """A note's row: its text, then ID and day at the right."""
    text = printable(said(note.text, note.session))
    text += ", from init" if marked and from_init(note.text, note.session) else ""
    return (label, point(text), note.ref, day_word(note.at, today))


def note_items(label: str, notes: list[Status], today) -> list[tuple]:
    return [note_item("" if number else label, note, today) for number, note in enumerate(notes)]


def codex_item(db: sqlite3.Connection, project: str) -> list[tuple]:
    """For a project with Codex sessions, count the messages from them and say what they lack."""
    found = db.execute(
        "SELECT COUNT(*) FROM events WHERE project = ? AND session LIKE 'codex:%'"
        + (IN_SCOPE if allowed_loaded(db) else ""),
        (project,),
    ).fetchone()[0]
    if not found:
        return []
    text = (
        f"{counted(found, 'message')} from Codex sessions, tests and file changes come from Claude"
    )
    return [("codex", text + " sessions only")]


class _Screen:
    """One project's status rows, in the order every view keeps."""

    def __init__(self, db, seen, project, now, grid, everything, sections, with_unclear):
        self.db, self.seen, self.project, self.grid = db, seen, project, grid
        self.everything, self.with_unclear = everything, with_unclear
        self.notes = [n for n in seen.statuses if n.project == project]
        self.name = printable(seen.names.get(project, project))
        self.have = {key: group for _, key, group in newest_sections(db, seen, project, now)}
        self.root = seen.roots.get(project, "")
        self.now, self.today = now, now.astimezone().date()
        self.chosen = tuple(key for key in SECTION_FLAGS if key in sections)
        self.found = proof.read(db, project)
        self.history = testruns.history_summary(db, project)

    def wanted(self, key: str) -> bool:
        return not self.chosen or key in self.chosen

    def wanted_flag(self, key: str) -> bool:
        """Whether a flag that --all alone does not list was named."""
        return key in self.chosen

    def full(self) -> bool:
        """Whether every row shows, which only --all asks for. A section flag shows the newest 5."""
        return self.everything

    def short(self) -> bool:
        """Whether this is the short first view: no section flag and no --all."""
        return not self.chosen and not self.everything

    def capped(self, label: str, key: str) -> list[tuple]:
        """A note section's newest rows, then "and N more" with the flag that lists it in full."""
        notes = self.have[key]
        shown_ = notes if self.full() else notes[:NOTES_SHOWN]
        items = note_items(label, shown_, self.today)
        if len(notes) > len(shown_):
            more = f"and {len(notes) - len(shown_)} more in {self.command('--' + key, True)}"
            items.append(("", more))
        return items

    def empty(self) -> bool:
        return not (
            self.notes
            or self.history["total"]
            or self.found.state != "none"
            or self.problems()
            or self.root_changes()
            or self.last_commit()
        )

    def own_findings(self) -> list:
        return [f for f in self.seen.findings if f.project == self.project]

    def problems(self) -> list[str]:
        mine = self.own_findings()
        shown_ = real_problems(mine) + (
            [f for f in mine if f.kind in HOUSEKEEPING] * self.everything
        )
        # newest first, so the cap keeps the latest; a finding without a time sorts last
        return [problem_text(f) for f in sorted(shown_, key=lambda f: f.at, reverse=True)]

    def problem_rows(self, quoted: str) -> list[tuple]:
        """Tabstop's own note problems as one counted line, in full only with --all. They are
        about the notes' format, not the project, so --all is where they are read."""
        found = self.problems()
        if self.everything or not found:
            return problem_items(found, quoted, None, point=False)
        word = "note problem" if len(found) == 1 else "note problems"
        return [("problem", f"{len(found)} {word}, listed by {self.command('--all')}")]

    def last_commit(self) -> dict | None:
        """The newest commit, for a project with no stopped note; None when git cannot say."""
        if "last" not in self.__dict__:
            self.last = (
                None if self.have["state"] or not self.root else last_commit_of(self.db, self.root)
            )
        return self.last

    def root_changes(self) -> str:
        return changed_text(self.root) if self.root else ""

    def stopped(self) -> list[tuple]:
        states = self.have["state"]
        items: list[tuple]
        if states:
            items = [
                (
                    "" if number else state_label(states[0].at, self.today),
                    point(printable(said(note.text, note.session))),
                    "",
                    self._day(note.at),
                )
                for number, note in enumerate(states)
            ]
        elif commit := self.last_commit():
            items = [
                (
                    "last commit",
                    point(textclean.clean(commit["subject"], "COMMIT")),
                    commit["sha"],
                    self._day(commit["at"]),
                )
            ]
        else:
            when = self._day(last_active(self.db, self.project))
            items = [("stopped at", "nothing noted yet", "", when)]
        since = since_then(self.db, self.seen, self.project, self.notes, states)
        return items + ([("", since)] if since else [])

    def _day(self, moment: str) -> str:
        return day_word(moment, self.today) if moment else ""

    def tests(self) -> list[tuple]:
        first = proof_item(self.db, self.project)
        items = [first] if first else []
        label = "" if first else "tests"
        if self.history["total"] == 0:
            return items
        every = testruns.history(self.db, self.project)
        items.append((label, count_sentence(every, self.with_unclear)))
        rows = every_run(every, self.today, self.with_unclear)
        if self.full():
            return items + rows
        if len(rows) <= NOTES_SHOWN:
            return items + rows
        more = f"and {len(rows) - NOTES_SHOWN} more in {self.command('--tests', True)}"
        return items + rows[:NOTES_SHOWN] + [("", more)]

    def command(self, flag: str, full: bool = False) -> str:
        """The command that lists one section, in full with `full`; a name with a leading dash
        follows `--`. A tests command keeps --with-unclear, or the full list would show no rows."""
        flags = flag
        if full:
            flags += " --with-unclear" * (self.with_unclear and flag == "--tests") + " --all"
        if self.name.startswith("-"):
            return f"tabstop status {flags} -- {shlex.quote(self.name)}"
        return f"tabstop status {shlex.quote(self.name)} {flags}"

    def commits(self) -> list[tuple]:
        if not self.root:
            return []
        rows, total = latest_commits(self.root, None if self.full() else COMMITS_SHOWN)
        items: list[tuple] = [
            (
                "" if number else "commits",
                point(textclean.clean(row["subject"], "COMMIT")),
                row["sha"],
                self._day(row["at"]),
            )
            for number, row in enumerate(rows)
        ]
        if total > len(rows):
            items.append(("", f"and {total - len(rows)} more in {self.command('--commits', True)}"))
        return items

    def progress(self, skip_stopped: bool = False) -> list[tuple]:
        """Every standing now note, newest first, the newest 5 unless --all. With --all alone the
        stopped rows already show the newest, so they are left out here."""
        notes = self.all_states()
        if skip_stopped:
            held = {n.ref for n in self.have["state"]}
            notes = [n for n in notes if n.ref not in held]
        shown_ = notes if self.full() else notes[:NOTES_SHOWN]
        items = note_items("now", shown_, self.today)
        if len(notes) > len(shown_):
            left = len(notes) - len(shown_)
            items.append(("", f"and {left} more in {self.command('--progress', True)}"))
        return items

    def all_states(self) -> list[Status]:
        found = [n for n in self.notes if n.type == "state" and n.status == "standing"]
        return found[::-1]  # the reducer's order is time, then position in the reply

    def problem_list(self) -> list[tuple]:
        """The --problems rows, the newest 5 unless --all."""
        found = self.problems()
        shown_ = found if self.full() else found[:NOTES_SHOWN]
        items = self.needs_row() + problem_items(shown_, shlex.quote(self.name), None, point=False)
        if len(found) > len(shown_):
            left = len(found) - len(shown_)
            items.append(("", f"and {left} more in {self.command('--problems', True)}"))
        return items

    def trail_rows(self) -> tuple[list[tuple], list[Status], list[Status]]:
        shown_, other = trail(self.notes, self.now)
        if not shown_:
            return self.stopped(), [], []
        rows = [
            (
                "" if number else state_label(shown_[0].at, self.today),
                point(printable(said(note.text, note.session))),
                "",
                self._day(note.at),
            )
            for number, note in enumerate(shown_)
        ]
        return rows, shown_, other

    def needs_row(self) -> list[tuple]:
        if not needs_you(self.db, self.project, self.now, self.found):
            return []
        what = proof.sentence(self.found)
        when = self._day(self.found.run_at or self.found.edited_at or "")
        return [("needs you", f"{self.name}, {what}", "", when)] if what else []

    def more_row(self, shown_: list[Status], other: list[Status]) -> list[tuple]:
        """One line of what the short view leaves out, each count with the flag that lists it."""
        states = len(self.all_states())
        commits = latest_commits(self.root, COMMITS_SHOWN)[1] if self.root else 0
        counts = [
            ("--progress", max(states - len(shown_), 0)),
            ("--decisions", len(self.have["decisions"])),
            ("--rules", len(self.have["rules"])),
            ("--commits", commits),
            ("--tests", self.history["total"]),
            ("--problems", len(real_problems(self.own_findings()))),
        ]
        parts = [f"{number} {flag}" for flag, number in counts if number]
        if other:
            word = counted(len(other), "note")
            parts.insert(0, f"{word} from another session today in --progress")
        if not parts:
            return []
        # one unit per count and one for the way to everything, so a line break never splits one
        units = [f"{part}," for part in parts] + ["and --all for everything"]
        room = max(self.grid.width - self.grid.start, 1)
        lines: list[str] = []
        for unit in units:
            if lines and cells(lines[-1]) + 1 + cells(unit) <= room:
                lines[-1] += " " + unit
            else:
                lines.append(unit)
        return [("more" if number == 0 else "", line) for number, line in enumerate(lines)]

    def since_row(self) -> list[tuple]:
        """The messages typed after the newest note, as 0.3.1 said it, only when there are some."""
        found = cutoff(self.notes, self.have["state"])
        if found is None:
            return []
        since, anchor = found
        typed = typed_since(self.db, self.project, since)
        if not typed:
            return []
        return [
            ("", since_note(typed, codex=from_codex(self.db, self.project, since), anchor=anchor))
        ]

    def changed_row(self) -> list[tuple]:
        """Uncommitted files and their branch, only when there are some."""
        text = self.root_changes()
        return [("changed", text)] if text and not text.startswith("no uncommitted") else []

    def short_groups(self) -> list[list[tuple]]:
        rows, shown_, other = self.trail_rows()
        if shown_:
            rows = rows + self.since_row()
        out = [rows, self.needs_row(), self.changed_row(), self.more_row(shown_, other)]
        return [group for group in out if group]

    def groups(self) -> list[list[tuple]]:
        if self.short():
            return self.short_groups()
        quoted = shlex.quote(self.name)
        sections: list[tuple[str, list]] = [
            (
                "progress",
                self.progress(skip_stopped=not self.chosen)
                if self.wanted_flag("progress") or not self.chosen
                else [],
            ),
            ("stopped", self.stopped() if not self.chosen else []),
            ("tests", self.tests() if self.wanted("tests") else []),
            ("problem", self.problem_rows(quoted) if not self.chosen else []),
            ("problems", self.problem_list() if self.wanted_flag("problems") else []),
            ("decisions", self.capped("decided", "decisions") if self.wanted("decisions") else []),
            ("rules", self.capped("rule", "rules") if self.wanted("rules") else []),
            (
                "changed",
                [("changed", self.root_changes())]
                if self.root_changes() and not self.chosen
                else [],
            ),
            ("commits", self.commits() if self.wanted("commits") else []),
            ("codex", codex_item(self.db, self.project) if not self.chosen else []),
        ]
        out: list[list[tuple]] = []
        for _, items in sections:
            if items:
                out.append(items)
        return out

    def facts(self) -> list[str]:
        facts = [self.name]
        if self.chosen:
            return facts
        if needs_you(self.db, self.project, self.now, self.found):
            facts.append("needs you")
        return facts

    def render(self, style) -> str:
        if self.empty():
            return f"Nothing recorded for {self.name} yet. To see your projects, run tabstop."
        top = title("status", self.facts(), self.grid.width, style)
        return "\n".join(blocks(top, *(self.grid.block("", group) for group in self.groups())))


def status_view(
    db: sqlite3.Connection,
    project: str,
    now: datetime,
    style=plain,
    width: int | None = None,
    everything: bool = False,
    sections: tuple = (),
    with_unclear: bool = False,
    ctx=None,
) -> str:
    """Show a project for a person: where it stopped, what needs you, then every row it has.

    `everything` also lists Tabstop's own housekeeping notes; `sections` names the only sections
    to print.
    """
    seen, project = project_seen(db, project, now, ctx)
    grid = Grid(width or MAX_WIDTH, 0, style)
    screen = _Screen(db, seen, project, now, grid, everything, sections, with_unclear)
    return screen.render(style)
