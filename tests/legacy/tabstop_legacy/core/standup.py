"""A standup update to paste anywhere: what got done on the last working day, what is next, and what is blocked.
It is built from the same scoped data as report, status and pending, and is plain text with no colours or layout."""

from datetime import date, datetime, timedelta
import shutil
import subprocess
import sqlite3

from tabstop_legacy.core import report as day_report
from tabstop_legacy.render.output import current_findings, from_init, later_groups, one_line, printable, shown
from tabstop_legacy.store.db import action_states, ignored_paths, scope_folders
from tabstop_legacy.core.view import active_projects, view

MAX_DONE = 5
MAX_NEXT = 3
LINE_CHARS = 200
CLIPBOARD_TOOLS = (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"], ["pbcopy"], ["clip.exe"])


def plain_line(text: str) -> str:
    """One line of plain text: no layout, no leading bullet, no control characters."""
    line = one_line(printable(shown(text)), LINE_CHARS).strip()
    return line[2:].strip() if line.startswith(("- ", "* ")) else line


def clean_name(name: str) -> str:
    """A project name as one safe line: no control characters, no line break, however the folder was named."""
    return one_line(printable(shown(name)), LINE_CHARS).strip()


def candidate_days(db: sqlite3.Connection, today: date) -> list[date]:
    """Every day before today that has events, test runs or a saved report, latest first. Read with one query per table, and padded by a
    day each side because the stored times are UTC and a day is the local one; the checks that follow decide which days really count."""
    stored = set()
    for query in ("SELECT DISTINCT substr(at, 1, 10) FROM events WHERE ref NOT LIKE 'init-%'", "SELECT DISTINCT substr(at, 1, 10) FROM test_runs",
                  "SELECT DISTINCT day FROM reports", "SELECT DISTINCT substr(at, 1, 10) FROM actions WHERE action = 'done'"):
        for (text,) in db.execute(query):
            try:
                day = date.fromisoformat(text)
            except (TypeError, ValueError):
                continue
            stored.update(day + timedelta(days=step) for step in (-1, 0, 1))
    return sorted((day for day in stored if day < today), reverse=True)


def last_active_day(db: sqlite3.Connection, now: datetime) -> date | None:
    """The most recent day before today with anything in scope: Monday finds Friday, and there is no cutoff, so a long break still finds
    its last day. Days come from the stored dates, latest first, and each goes through collect (which applies the scope) or is a saved
    report that report would show; the first that counts wins."""
    today = now.astimezone().date()
    seen = view(db, now)
    states = action_states(db)
    ignored, scope = ignored_paths(db), scope_folders(db)
    for day in candidate_days(db, today):
        if day_report.collect(db, seen, day, day, {}):
            return day
        for row in db.execute("SELECT * FROM reports WHERE day = ?", (day.isoformat(),)).fetchall():
            if (row["final"] or day_report.is_frozen(db, row)) and not day_report.is_hidden(db, row, states, ignored, scope):
                return day
    return None


def done_lines(entry: dict) -> list[str]:
    """Claude's points when the day has them, otherwise the items closed that day and the commit subjects."""
    if entry["points"]:
        return [plain_line(point["text"]) for point in entry["points"]]
    closed = [plain_line(day_report.plain_text(note)) for note in entry["notes"]
              if note["type"] == "open" and note["status"] == "done" and not note["from_init"]]
    return closed + [plain_line(row["subject"]) for row in entry["commits"]]


def unique(lines: list[str]) -> list[str]:
    seen, kept = set(), []
    for line in lines:
        if line and line.lower() not in seen:
            seen.add(line.lower())
            kept.append(line)
    return kept


def capped(lines: list[str], cap: int) -> tuple[list[str], int]:
    return (lines[:cap], len(lines) - cap) if len(lines) > cap else (lines, 0)


def build(db: sqlite3.Connection, now: datetime, words: list[str], model: bool = True, ask=day_report.claude, confirm=None,
          progress=None) -> dict:
    """The standup as data. ValueError says what is wrong with the range."""
    today = now.astimezone().date()
    if words:
        first, last = day_report.parse_range(words, today)
    else:
        first = last = last_active_day(db, now)
    seen = view(db, now)
    if first is None:
        done, blocked, more = {}, {}, {"done": 0, "next": 0}
        first = last = None
    else:
        data = day_report.run(db, first, last, now, ask=ask, model=model, confirm=confirm, progress=progress, as_data=True, persist=False)
        seen = view(db, now)
        done, blocked, more = {}, {}, {"done": 0, "next": 0}
        for day in data["days"]:
            name = clean_name(day["project"])
            lines = done_lines(day)
            done.setdefault(name, []).extend(lines)
            for command in day["tests"]["ended_failing"]:
                blocked.setdefault(name, []).append(f"{plain_line(command)} ended the day failing")
    active = set(active_projects(db, seen))
    for finding in current_findings(seen.findings, now):
        if finding.project in active and not from_init(finding.detail):
            blocked.setdefault(clean_name(seen.names[finding.project]), []).append(plain_line(finding.detail))
    upcoming = {}
    for project, notes in later_groups(db, seen):
        if project in active:
            upcoming[clean_name(seen.names[project])] = unique([plain_line(note.text) for note in notes if not from_init(note.text)])
    out_done, out_next, out_blocked = [], [], []
    span = "" if first is None else (first.isoformat() if first == last else f"{first.isoformat()} {last.isoformat()}")
    for name, lines in done.items():
        kept, extra = capped(unique(lines), MAX_DONE)
        out_done += [{"project": name, "text": text} for text in kept]
        more["done"] += extra
        if extra:
            out_done.append({"project": name, "text": f"…and {extra} more (tabstop report {span})"})
    for name, lines in upcoming.items():
        kept, extra = capped(lines, MAX_NEXT)
        out_next += [{"project": name, "text": text} for text in kept]
        more["next"] += extra
        if extra:
            out_next.append({"project": name, "text": f"…and {extra} more (tabstop pending)"})
    for name, lines in blocked.items():
        out_blocked += [{"project": name, "text": text} for text in unique(lines)]
    return {"version": 1, "day": None if first is None else first.isoformat(), "to": None if first is None or first == last else last.isoformat(),
            "label": label(first, last, today), "done": out_done, "next": out_next, "blocked": out_blocked, "more": more}


def label(first: date | None, last: date | None, today: date) -> str:
    if first is None:
        return "the last few weeks"
    if first == last:
        return day_report.weekday_name(first, today)
    return f"{day_report.weekday_name(first, today)} - {day_report.weekday_name(last, today)}"


def render(data: dict) -> str:
    """The text to paste: only `- ` bullets, project names as prefixes when more than one project has anything."""
    projects = {item["project"] for key in ("done", "next", "blocked") for item in data[key]}
    single = next(iter(projects)) if len(projects) == 1 else ""
    title = "Standup · " + (f"{single} · " if single else "") + data["label"]
    lines = [title]

    def section(name: str, items: list[dict]) -> None:
        lines.extend(["", name] + [f"- {item['text']}" if single else f"- {item['project']}: {item['text']}" for item in items])

    if data["done"]:
        section("Done", data["done"])
    else:
        lines.extend(["", f"Nothing recorded for {data['label']}."])
    for name, key in (("Next", "next"), ("Blocked", "blocked")):
        if data[key]:
            section(name, data[key])
    return "\n".join(lines)


def copy(text: str, which=None, run=None) -> bool:
    """Put text on the clipboard with the first tool found, text on stdin and no shell. False when none is found or none works."""
    which, run = which or shutil.which, run or subprocess.run
    for command in CLIPBOARD_TOOLS:
        if not which(command[0]):
            continue
        try:
            if run(command, input=text, text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5).returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False
