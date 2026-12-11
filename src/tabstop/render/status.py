"""`tabstop status`: where a project stopped, what needs you, then its rows."""

import shlex
import sqlite3
from datetime import datetime
from pathlib import Path

from tabstop.core import agentproof, proof, textclean
from tabstop.core.clock import at_stamp
from tabstop.core.viewtypes import Status, View
from tabstop.store import todos
from tabstop.store.refs import allowed_loaded

from . import todo
from .facts import needs_you, problem_text, proof_item, verdict
from .git import changes_of, last_commit_of, latest_commits, repo_since
from .messages import recent_messages
from .notes import (
    HOUSEKEEPING,
    last_active,
    latest_states,
    older_line,
    project_seen,
    real_problems,
    session_ends,
    standing,
    trail,
)
from .prose import Doc, Fact, Point, with_stop
from .since import (
    IN_SCOPE,
    activity_line,
    after_sentence,
    cutoff,
    from_codex,
    typed_since,
    unnoted,
)
from .testview import count_sentence, every_run, proof_data, testruns
from .text import (
    counted,
    day_word,
    plain,
    printable,
    said,
)

DEFAULT_WIDTH = 80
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


def codex_line(db: sqlite3.Connection, project: str) -> str:
    """For a project with Codex sessions, count the messages from them and say what they lack."""
    found = db.execute(
        "SELECT COUNT(*) FROM events WHERE project = ? AND session LIKE 'codex:%'"
        + (IN_SCOPE if allowed_loaded(db) else ""),
        (project,),
    ).fetchone()[0]
    if not found:
        return ""
    return (
        f"{counted(found, 'message')} from Codex sessions. Their test runs and apply_patch edits "
        "count, and edits a shell command made do not."
    )


def since_sentence(messages: int, codex: str, anchor: str) -> str:
    """The messages typed after the note, as one sentence."""
    return f"{counted(messages, 'message')} from you{codex} came after {anchor}."


class _Screen:
    """One project's status as format D, built from the same facts every view keeps."""

    def __init__(self, db, seen, project, now, doc, everything, sections, with_unclear):
        self.db, self.seen, self.project, self.doc = db, seen, project, doc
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

    def day(self, moment: str) -> str:
        return day_word(moment, self.today) if moment else ""

    def command(self, flag: str) -> str:
        """The command that lists one section in full; a name with a leading dash follows `--`."""
        if self.name.startswith("-"):
            return f"tabstop status {flag} -- {shlex.quote(self.name)}"
        return f"tabstop status {shlex.quote(self.name)} {flag}"

    def empty(self) -> bool:
        return not (
            self.notes
            or self.history["total"]
            or self.found.state != "none"
            or self.problems()
            or self.root_changes()[0]
            or self.last_commit()
        )

    def own_findings(self) -> list:
        return [f for f in self.seen.findings if f.project == self.project]

    def problems(self) -> list[str]:
        mine = self.own_findings()
        shown_ = real_problems(mine) + (
            [f for f in mine if f.kind in HOUSEKEEPING] * self.everything
        )
        # newest first, so a cap keeps the latest; a finding without a time sorts last
        return [problem_text(f) for f in sorted(shown_, key=lambda f: f.at, reverse=True)]

    def last_commit(self) -> dict | None:
        """The newest commit, for a project with no stopped note; None when git cannot say."""
        if "last" not in self.__dict__:
            self.last = (
                None if self.have["state"] or not self.root else last_commit_of(self.db, self.root)
            )
        return self.last

    def root_changes(self) -> tuple[str, str]:
        if "changes" not in self.__dict__:
            self.changes = changes_of(self.root) if self.root else ("", "")
        return self.changes

    def all_states(self) -> list[Status]:
        found = [n for n in self.notes if n.type == "state" and n.status == "standing"]
        return found[::-1]  # the reducer's order is time, then position in the reply

    def trail_notes(self) -> list[Status]:
        """The notes of the session that noted last, newest first, else the stopped note."""
        shown_, _ = trail(self.notes, self.now)
        return shown_ or list(self.have["state"])

    def other_sessions(self) -> str:
        """The notes another session wrote today, which the short view leaves out, as a hint."""
        _, other = trail(self.notes, self.now)
        if not other:
            return ""
        return (
            f"{counted(len(other), 'note')} from another session today. "
            f"To read {'it' if len(other) == 1 else 'them'}, run {self.command('--progress')}."
        )

    def needs(self) -> bool:
        return needs_you(self.db, self.project, self.now, self.found)

    # sections -----------------------------------------------------------------------------

    def text(self, note: Status) -> str:
        return with_stop(printable(said(note.text, note.session)))

    def points(self, notes: list[Status], dated: bool) -> list[Point]:
        return [Point(self.text(n), tail=self.day(n.at) if dated else "") for n in notes]

    def capped(self, notes: list, flag: str) -> tuple[list, str]:
        """The notes a list shows and the hint for those it leaves out."""
        shown_ = notes if self.full() else notes[:NOTES_SHOWN]
        left = len(notes) - len(shown_)
        return (
            shown_,
            f"{counted(left, 'more note')} with {self.command(flag + ' --all')}." if left else "",
        )

    def header(self, answer: Status | None, commit: dict | None) -> None:
        facts: list[Fact] = []
        if answer:
            facts.append(Fact("stopped", self.day(answer.at)))
        elif commit:
            facts.append(Fact("stopped", self.day(commit["at"])))
        else:
            when = self.day(last_active(self.db, self.project))
            facts += [Fact("stopped", when)] if when else []
        branch, dirty = self.root_changes()
        facts += [Fact("branch", branch)] if branch else []
        facts += [Fact("changes", dirty)] if dirty else []
        if not self.chosen and not self.needs() and proof.needs_you(self.found):
            facts.append(self.quiet_tests())
        if self.needs() and not self.chosen:
            facts.append(Fact("state", "needs you", red="needs you"))
        self.doc.header(self.name, facts)

    def quiet_tests(self) -> Fact:
        """What the tests say about a quiet project. It asks nothing of you yet, so it is a header
        row and not a point under Needs you, but the old warning is never lost."""
        found = self.found
        if found.state == "failed" and found.run_at:
            return Fact("tests", f"failed {at_stamp(found.run_at)}", red="failed")
        line = proof.sentence(found)
        return Fact("tests", line.removeprefix("tests "))

    def answer(self, answer: Status | None, commit: dict | None, shown_: list[Status]) -> None:
        if answer:
            line = self.text(answer)
        elif commit:
            subject = textclean.clean(commit["subject"], "COMMIT")
            line = f"Nothing noted yet. The last commit is {commit['sha']}, {with_stop(subject)}"
        else:
            line = "Nothing noted yet."
        under = ""
        found = cutoff(self.notes, shown_)
        if found is not None:
            since, anchor = found
            typed = typed_since(self.db, self.project, since)
            codex = from_codex(self.db, self.project, since)
            if self.short():  # the short view says only what you typed, under a stopped note
                under = since_sentence(typed, codex, anchor) if typed and answer else ""
            else:
                commits = repo_since(self.root, since)[0]
                turns = unnoted(self.seen, self.project, since if shown_ else "")
                under = after_sentence(typed, commits, turns, codex, anchor)
        self.doc.paragraph(line, dim_under=under)

    def earlier(self, shown_: list[Status]) -> None:
        if len(shown_) < 2:
            return
        today = all(self.day(n.at) == "today" for n in shown_[1:])
        heading = "Earlier today" if today else "Earlier in that session"
        self.doc.section(heading, self.points(shown_[1:], dated=not today))

    def decisions(self) -> str:
        """The decisions section, today's alone in the short view. Returns the hint for the rest."""
        notes = self.have["decisions"]
        if self.short():
            todays = [n for n in notes if self.day(n.at) == "today"]
            self.doc.section("Decided today", self.points(todays[:NOTES_SHOWN], dated=False))
            return ""
        shown_, more = self.capped(notes, "--decisions")
        self.doc.section("Decided", self.points(shown_, dated=True))
        return more

    def listing(self, heading: str, key: str, flag: str) -> str:
        shown_, more = self.capped(self.have[key], flag)
        self.doc.section(heading, self.points(shown_, dated=True))
        return more

    def progress(self) -> str:
        notes = self.all_states()
        shown_, more = self.capped(notes, "--progress")
        self.doc.section("Progress", self.points(shown_, dated=True))
        return more

    def more_progress(self, shown_: list[Status]) -> None:
        """With --all alone, every standing now note the answer and Earlier do not already show."""
        held = {n.ref for n in shown_}
        rest = [n for n in self.all_states() if n.ref not in held]
        self.doc.section("Progress", self.points(rest, dated=True))

    def commits(self) -> str:
        if not self.root:
            return ""
        rows, total = latest_commits(self.root, None if self.full() else COMMITS_SHOWN)
        points = [
            Point(
                with_stop(textclean.clean(row["subject"], "COMMIT")),
                tail=f"{self.day(row['at'])} \u00b7 {row['sha']}",
            )
            for row in rows
        ]
        self.doc.section("Commits", points)
        left = total - len(rows)
        return (
            f"{counted(left, 'more commit')} with {self.command('--commits --all')}."
            if left
            else ""
        )

    def tests(self) -> str:
        if not self.history["total"]:
            return ""
        every = testruns.history(self.db, self.project)
        rows = every_run(every, self.today, self.with_unclear)
        shown_ = rows if self.full() or len(rows) <= NOTES_SHOWN else rows[:NOTES_SHOWN]
        points = [
            Point(
                run[1],
                tail=f"{run[2]} \u00b7 {run[3]}",
            )
            for run in shown_
        ]
        self.doc.section("Test runs", points)
        again = "--tests --with-unclear --all" if self.with_unclear else "--tests --all"
        more = (
            f"{counted(len(rows) - len(shown_), 'more run')} with {self.command(again)}. "
            if len(shown_) < len(rows)
            else ""
        )
        return more + with_stop(count_sentence(every, self.with_unclear))

    def todo_section(self) -> str:
        """The To do section, the newest 3 unless --all. Returns the hint for the rest."""
        items = todos.listing(self.db, self.project)
        points, more = todo.status_points(items, self.now, self.today, None if self.full() else 3)
        self.doc.section("To do", points)
        return more

    def problems_section(self) -> str:
        found = self.problems()
        shown_ = found if self.full() else found[:NOTES_SHOWN]
        self.doc.section("Problems", [Point(with_stop(text)) for text in shown_])
        left = len(found) - len(shown_)
        if not left:
            return ""
        return f"{counted(left, 'more problem')} with {self.command('--problems --all')}."

    def problems_hint(self) -> str:
        return self.problems_section()

    def proof_hint(self) -> str:
        """The tests proof as a sentence, which a view that lists tests says whether or not it
        asks anything of you. A view with a Needs you section says a failing proof there instead."""
        shown = proof_item(self.db, self.project)
        if not shown or ((self.short() or not self.chosen) and proof.needs_you(self.found)):
            return ""
        return with_stop(shown[1][:1].upper() + shown[1][1:])

    def needs_section(self, problems: bool) -> None:
        points: list[Point] = []
        if self.needs():
            red, line = verdict(self.found)
            points.append(Point(line, red=red))
        found = self.problems() if problems else []
        if found:
            word = "note has a problem" if len(found) == 1 else "notes have problems"
            more = f"See {self.command('--all')}."
            points.append(Point(f"{len(found)} {word}. {more}"))
        self.doc.section("Needs you", points, needs=True)

    def render(self) -> str:
        if self.empty():
            return f"Nothing recorded for {self.name} yet. To see your projects, run tabstop."
        hints: list[str] = []
        if self.chosen:
            self.header(None, None)
            for key, put in (
                ("progress", self.progress),
                ("problems", self.problems_hint),
                ("decisions", self.decisions),
                ("rules", lambda: self.listing("Rules", "rules", "--rules")),
                ("commits", self.commits),
                ("tests", self.tests),
            ):
                if key in self.chosen:
                    hints.append(self.proof_hint() if key == "tests" else "")
                    hints.append(put())
            if "problems" in self.chosen:
                self.needs_section(problems=False)
            self.doc.hint(*[h for h in hints if h])
            return self.doc.render()
        shown_ = self.trail_notes()
        answer = shown_[0] if shown_ else None
        commit = None if answer else self.last_commit()
        self.header(answer, commit)
        self.answer(answer, commit, shown_)
        self.earlier(shown_)
        if not self.short():
            self.more_progress(shown_)
        hints.append(self.decisions())
        if self.short():
            hints.append(self.other_sessions())
            hints.append("Every decision, rule, commit and test run with --all.")
        else:
            hints.append(self.listing("Rules", "rules", "--rules"))
            hints += [self.commits(), self.tests()]
            hints.append(self.problems_section())
            hints.append(self.proof_hint())
            hints.append(codex_line(self.db, self.project))
        hints.append(self.todo_section())
        if not self.short():
            read = {row[0] for row in self.db.execute("SELECT session FROM sources")}
            hints.append(older_line([n for n in self.notes if n.session in read]))
        self.needs_section(problems=bool(self.problems()) and self.short())
        if agentproof.disclose(self.db, self.project, self.found):
            hints.append("Edits made by subagents are not counted here.")
        self.doc.hint(*[h for h in hints if h])
        return self.doc.render()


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
    """Show a project for a person: where it stopped, what else happened, then what needs you.

    `everything` also lists Tabstop's own housekeeping notes and every row; `sections` names the
    only sections to print.
    """
    seen, project = project_seen(db, project, now, ctx)
    doc = Doc(width or DEFAULT_WIDTH, style)
    screen = _Screen(db, seen, project, now, doc, everything, sections, with_unclear)
    return screen.render()
