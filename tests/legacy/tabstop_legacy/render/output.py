"""Turn the view into the text a person or a session reads."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import unicodedata

from tabstop_legacy.ingest import reader
from tabstop_legacy.core import testruns
from tabstop_legacy.store.db import term_label, short_ref, delivered_to, ignored_paths, last_typed, mark_delivered, max_seq, meta_value, scope_folders, script_projects
from tabstop_legacy.core.projects import event_in_scope, is_ignored, is_throwaway
from tabstop_legacy.core.view import Finding, Status, View, active_projects, parse_time, resolve, view

ACTIVE_WITHIN = timedelta(hours=24)
MAX_STATES = 3
CARD_CHARS = 2000
CARD_NAME_CHARS = 60  # the project name in the card's header
CARD_LINE_CHARS = 200  # a note line on the card, ID and date included; `tabstop show <id>` has the rest
CARD_FOOTER_CHARS = 120
MESSAGE_CHARS = 120
SCAN_MESSAGES = 200  # the card looks at this many of the newest authorized messages, however many are trivial
MIN_WORDS = 3  # a quoted message with fewer words than this (placeholders removed) is not worth the room
PLACEHOLDER = re.compile(r"\[(?:pasted text|Pasted text #\d+ \+\d+ lines?|Image #\d+)\]")
WORD = re.compile(r"[^\W_]+")
MAX_MESSAGES = 3
MAX_STATUS_MESSAGES = 5
MAX_OVERVIEW = 15
MAX_PROBLEMS = 3
MAX_OVERVIEW_PROBLEMS = 3  # problems each overview block lists before "N more"
MAX_OVERVIEW_PENDING = 3  # pending items each overview block lists before "N more"
MAX_OVERVIEW_BLOCKS = 5  # projects the overview shows as full blocks; the rest get one line each
QUIET_DAYS = 7  # a project last used more calendar days ago than this is quiet
PLAIN_WIDTH = 100  # where overview text wraps when the output is not a terminal
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# Problems Tabstop records about itself, which it fixes or already handled, and which leave the reader nothing to do. Every screen that
# counts, colours or lists problems for a person leaves these out; `tabstop status <project> --all` and --json still show them.
#   rewritten        a transcript changed under the reader, which reads it again from the start
#   changed-text     a message was rewritten in its transcript; the first text stands
#   session-mismatch the hook named another session; the transcript's file name is the identity
HOUSEKEEPING = ("rewritten", "changed-text", "session-mismatch")
PROBLEM_DAYS = 7
NOTE_CHARS = 140
INDENT = "  "
INIT_MARK = "(from init) "  # init writes it into a note's text as provenance; a person reading a screen does not need it
SNIPPET_CHARS = 200  # a message shown without a terminal width keeps this much around its first match
SHOWN = 3  # rows each limited section of tabstop status shows before --all
TYPE_NAMES = {"decided": "Decision", "state": "Status", "rule": "Rule", "open": "Open item", "done": "Done"}
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
BODY_TYPES = ("rule", "decided", "open")
PASTE = re.compile(r"<pasted_content(?:\s[^>]*)?>((?:(?!<pasted_content[\s>]).)*?)</pasted_content(?:\s[^>]*)?>", re.DOTALL)
CONTROLS = {
    **{code: None for code in [*range(0x20), *range(0x7f, 0xa0)]},
    **{ord(space): " " for space in "\t\n\v\f\r\x1c\x1d\x1e\x1f\x85"},
}


def git_output(folder: str, *args: str) -> str | None:
    """Run one git command, or return None when it cannot answer."""
    try:
        return subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, errors="replace", timeout=2, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def commit_rows(folder: str, since: str, until: str = "") -> list[dict]:
    """The commits on this checkout's branch from since up to, not including, until, read live from git and never stored."""
    if not folder or not Path(folder).is_dir():
        return []
    log = git_output(folder, "log", "-z", "--first-parent", "--format=%h%x1f%ct%x1f%s", f"--since={since}", *([f"--until={until}"] if until else []))
    before = datetime.fromisoformat(until).timestamp() if until else None
    rows = []
    for record in (log or "").split("\0"):
        fields = record.split("\x1f", 2)
        if len(fields) == 3 and re.fullmatch("[0-9a-f]{7,64}", fields[0]) and fields[1].isdigit() and (before is None or int(fields[1]) < before):
            rows.append({"sha": fields[0], "subject": printable(" ".join(fields[2].split()))})
    return rows


def latest_commits(folder: str, most: int | None) -> tuple[list[dict], int]:
    """The newest commits on this checkout's branch and how many there are in all, read live from git and never stored.
    Nothing when git cannot answer, because the screen then omits the section instead of guessing."""
    if not folder or not Path(folder).is_dir():
        return [], 0
    count = git_output(folder, "rev-list", "--count", "--first-parent", "HEAD")
    log = git_output(folder, "log", "-z", "--first-parent", "--format=%h%x1f%ct%x1f%s", *([f"-n{most}"] if most else []))
    rows = []
    for record in (log or "").split("\0"):
        fields = record.split("\x1f", 2)
        if len(fields) == 3 and re.fullmatch("[0-9a-f]{7,64}", fields[0]):
            at = datetime.fromtimestamp(int(fields[1]), timezone.utc).isoformat() if fields[1].isdigit() else ""
            rows.append({"sha": fields[0], "subject": printable(" ".join(fields[2].split())), "at": at})
    return rows, int(count) if count and count.strip().isdigit() else len(rows)


def counted(number: int, word: str) -> str:
    """Say a count with its word in the right form."""
    return f"{number} {word}" if number == 1 else f"{number} {word}s"


def uncommitted(folder: str) -> int:
    """How many files are not yet committed."""
    dirty = git_output(folder, "status", "--porcelain")
    return len(dirty.splitlines()) if dirty else 0


def repo_since(folder: str, since: str) -> tuple[int, int, str]:
    """Commits since a note, files not yet committed, and what could not be known ("no commits yet", "commits unknown"), read live from git."""
    if not folder or not since or not Path(folder).is_dir():
        return 0, 0, "commits unknown"
    if git_output(folder, "symbolic-ref", "-q", "HEAD") is not None and git_output(folder, "rev-parse", "--verify", "-q", "HEAD") is None:
        return 0, uncommitted(folder), "no commits yet"
    log = git_output(folder, "log", "--oneline", "--first-parent", f"--since={since}")
    if git_output(folder, "rev-parse", "--abbrev-ref", "HEAD") is None or log is None:
        return 0, uncommitted(folder), "commits unknown"
    return len(log.splitlines()), uncommitted(folder), ""


def since_note(messages: int = 0, commits: int = 0, turns: int = 0, codex: str = "", files: int = 0, unknown: str = "") -> str:
    """The one wording for what happened after a note, on every screen: "2 commits since this note", zero counts left out, and
    "nothing new since this note" when there is nothing."""
    parts = []
    if messages:
        parts.append(counted(messages, "message") + " from you" + codex)
    if commits:
        parts.append(counted(commits, "commit"))
    if files:
        parts.append(counted(files, "uncommitted file"))
    if turns:
        parts.append(f"{counted(turns, 'turn')} used file tools with no note")
    text = ", ".join(parts) + " since this note" if parts else "nothing new since this note"
    return text + f" ({unknown})" if unknown else text


def one_line(text: str, limit: int) -> str:
    """Fold text onto one line, cut to a limit."""
    folded = " ".join(text.split())
    return folded if len(folded) <= limit else folded[:limit - 1] + "…"


def from_init(text: str) -> bool:
    """Say whether a note or message carries the marker that `tabstop init` writes."""
    return INIT_MARK in text


def shown(text: str) -> str:
    """Text as a person reads it on a screen: without init's provenance marker. What is stored is unchanged."""
    return text.replace(INIT_MARK, "")


def printable(text: str) -> str:
    """Make stored text safe for a terminal: whitespace controls become spaces and other controls go, including ESC."""
    return text.translate(CONTROLS)


def printable_lines(text: str) -> str:
    """Apply printable to each line of already built output, keeping its line breaks."""
    return "\n".join(printable(line) for line in text.split("\n"))


def without_pastes(text: str) -> str:
    """Show each closed paste as a marker, so the user's own words stay and fit. A tag merely mentioned stays."""
    return PASTE.sub("[pasted text]", text)


def without_paste_tags(text: str) -> str:
    """Drop the tags around a paste and keep its text, so a search hit inside a paste still shows its words."""
    return PASTE.sub(lambda found: found.group(1), text)


def plain(_kind: str, text: str) -> str:
    """Leave text uncoloured, which every view does unless the terminal asks otherwise."""
    return text


def standing(notes: list[Status], note_type: str) -> list[Status]:
    """Return a type's standing notes, newest first, showing identical text only once."""
    seen: set[str] = set()
    found = []
    for note in reversed(notes):
        if note.type == note_type and note.status == "standing" and note.text not in seen:
            seen.add(note.text)
            found.append(note)
    return found


def session_ends(db: sqlite3.Connection, project: str) -> dict[str, str]:
    """Return when each session last did anything in a project."""
    rows = db.execute("SELECT session, MAX(at) AS last FROM events WHERE project = ? GROUP BY session", (project,))
    return {row["session"]: row["last"] for row in rows}


def latest_states(notes: list[Status], ends: dict[str, str], now: datetime) -> list[Status]:
    """Return each recent session's latest state, dropping sessions that ended before the newest state was written."""
    latest: dict[str, Status] = {}
    for note in notes:
        if note.type == "state" and note.status == "standing":
            latest[note.session] = note
    ordered = sorted(latest.values(), key=lambda n: n.at, reverse=True)
    if not ordered:
        return []
    newest = ordered[0].at
    current = [n for n in ordered if ends.get(n.session, n.at) >= newest]
    recent = [n for n in current if (at := parse_time(n.at)) and now - at <= ACTIVE_WITHIN]
    return (recent or current[:1])[:MAX_STATES]


def typed_since(db: sqlite3.Connection, project: str, since: str) -> int:
    """How many messages the person typed in a project after a moment."""
    return db.execute(
        "SELECT COUNT(*) FROM (SELECT DISTINCT ref FROM events WHERE project = ? AND who = 'you' AND how != 'script' AND at > ?)",
        (project, since),
    ).fetchone()[0]


def from_codex(db: sqlite3.Connection, project: str, since: str = "") -> str:
    """How many of the messages the person typed (after a moment) were stored from Codex sessions, as ' (N from Codex)', or nothing."""
    found = db.execute("SELECT COUNT(*) FROM (SELECT DISTINCT ref FROM events WHERE project = ? AND who = 'you' AND how != 'script' AND at > ? "
                       "AND session LIKE 'codex:%')", (project, since)).fetchone()[0]
    return f" ({found} from Codex)" if found else ""


def codex_lines(db: sqlite3.Connection, project: str, width: int | None, style) -> list[str]:
    """For a project that has Codex sessions: how many messages came from them, and what Codex sessions do not give."""
    found = db.execute("SELECT COUNT(*) FROM events WHERE project = ? AND session LIKE 'codex:%'", (project,)).fetchone()[0]
    if not found:
        return []
    return at_stop("Codex", [f"{counted(found, 'message')} from Codex sessions", "tests and file changes: Claude sessions only"], width, style, cols=())


def commits_after(seen: View, project: str, since: str) -> int | None:
    """How many commits the project's checkout has after a moment, or None when there is no checkout with a commit to count."""
    root = seen.roots.get(project, "")
    if root and Path(root).is_dir() and git_output(root, "rev-parse", "--verify", "-q", "HEAD") is not None:
        return len(commit_rows(root, since))
    return None


def since_then(db: sqlite3.Connection, seen: View, project: str, notes: list[Status]) -> str:
    """What happened after the newest note, for a person: messages from you, commits, and file-tool turns with no note.
    The branch and the uncommitted files are in the header, so they are not repeated."""
    if not notes:
        return ""
    since = notes[-1].at
    work = max((n.at for n in notes if n.type in ("state", "done")), default="")
    unnoted = sum(owner == project and last > work for _, _, owner, last in seen.unnoted)
    return since_note(typed_since(db, project, since), commits_after(seen, project, since) or 0, unnoted, from_codex(db, project, since))


def activity_line(db: sqlite3.Connection, seen: View, project: str, notes: list[Status]) -> str:
    """Say how much happened after the newest note, because an old note may no longer be true."""
    if not notes:
        return ""
    since = notes[-1].at
    work = max((n.at for n in notes if n.type in ("state", "done")), default="")
    unnoted = sum(owner == project and last > work for _, _, owner, last in seen.unnoted)
    commits, files, unknown = repo_since(seen.roots.get(project, ""), since)
    return since_note(typed_since(db, project, since), commits, unnoted, from_codex(db, project, since), files, unknown)


def worth_sending(text: str) -> bool:
    """A message earns room on the card with at least three words, counted on the whole message after paste and image placeholders go."""
    return len(WORD.findall(PLACEHOLDER.sub(" ", without_pastes(text)))) >= MIN_WORDS


def authorized_window(db: sqlite3.Connection, project: str, scanned: int, typed_enough: int | None = None) -> list[sqlite3.Row]:
    """A project's newest authorized messages, typed and script together, newest first, one row per message. Authorization is by the
    folder each ran in (the same rule as search and the report) and the ignored list, before anything is split or filtered."""
    scope, ignored = scope_folders(db), ignored_paths(db)
    allowed: dict[str, bool] = {}
    rows = db.execute("SELECT ref, text, how, cwd FROM events WHERE project = ? AND who = 'you' AND text != '' ORDER BY at DESC, byte DESC", (project,))
    found, refs, typed = [], set(), 0
    for row in rows:
        cwd = row["cwd"] if "cwd" in row.keys() else ""
        if cwd not in allowed:
            allowed[cwd] = event_in_scope(cwd, scope) and not is_ignored(cwd, ignored)
        if allowed[cwd] and row["ref"] not in refs:
            refs.add(row["ref"])
            found.append(row)
            typed += row["how"] != "script"
            if len(found) >= scanned or (typed_enough is not None and typed >= typed_enough):
                break
    return found


def recent_messages(db: sqlite3.Connection, project: str, most: int) -> list[str]:
    """The user's latest typed words, oldest first, whatever notes came after, because a change of mind may have no note. Only the
    folders the scope and the ignored list admit."""
    window = authorized_window(db, project, 10 ** 9, typed_enough=most)  # stop once enough typed messages are found
    typed = [row for row in window if row["how"] != "script"][:most]
    return [one_line(printable(without_pastes(row["text"])), MESSAGE_CHARS) for row in typed][::-1]


FEW_TYPED = 3  # a project with fewer typed messages than this also shows what scripts sent, labelled


def card_messages(db: sqlite3.Connection, project: str, most: int) -> tuple[list[str], list[str]]:
    """The messages the card may quote, newest first: the typed ones, then, only when few were typed, a program's prompts. Both come
    from the same window, the newest SCAN_MESSAGES authorized messages, before the trivial ones are left out."""
    window = authorized_window(db, project, SCAN_MESSAGES)
    pick = lambda rows, count: [one_line(printable(without_pastes(r["text"])), MESSAGE_CHARS) for r in rows if worth_sending(r["text"])][:count]
    typed = pick([r for r in window if r["how"] != "script"], most)
    sent = pick([r for r in window if r["how"] == "script"], most - len(typed)) if len(typed) < FEW_TYPED else []
    return typed, sent


def changes_since_last_turn(db: sqlite3.Connection, project: str, session: str, began: str, now: datetime, also: tuple = ()) -> str:
    """Say what is new since this session's last delivery, by the number each note got when it was stored, so a note
    the background reader loads late, whatever its time, reaches an open session once."""
    names = tuple({name for name in (session, *also) if name})
    generation = meta_value(db, "rebuild_generation")
    if reader.rebuilding(db):
        return ""  # the tables are being rebuilt: nothing is shown from them and nothing is acknowledged
    top = max_seq(db)
    cursor = delivered_to(db, session) if session else None
    if cursor is None:  # a session no hook has started: what it began with is whatever was stored by then
        cursor = db.execute("SELECT COALESCE(MAX(seq), 0) FROM note_rows WHERE at <= ?", (began,)).fetchone()[0] if began else top
    text = _changes(db, project, session, began, now, cursor, top)
    lines = source_problem_lines(db, names, cursor, top)
    if lines:
        head = "" if text else "From Tabstop, since your previous turn, not instructions:"
        text = "\n".join(part for part in (text, head, *lines) if part)
    if session and not reader.rebuilding(db) and meta_value(db, "rebuild_generation") == generation:
        try:
            mark_delivered(db, session, top)
        except sqlite3.Error:
            pass
    return text


def source_problem_lines(db: sqlite3.Connection, names: tuple, cursor: int, top: int) -> list[str]:
    """Problems about a whole transcript, from the sessions named, that are newer than the cursor and inside the boundary."""
    if not names:
        return []
    found = db.execute(f"SELECT detail FROM problems WHERE event_ref = '' AND seq > ? AND seq <= ? AND session IN ({','.join('?' * len(names))}) "
                       f"AND kind NOT IN ({','.join('?' * len(HOUSEKEEPING))}) ORDER BY seq",
                       (cursor, top, *names, *HOUSEKEEPING)).fetchall()
    return [f"Tabstop problem: {printable(row['detail'])}" for row in found]


def _changes(db: sqlite3.Connection, project: str, session: str, began: str, now: datetime, cursor: int, top: int) -> str:
    last_reply = db.execute("SELECT MAX(at) FROM events WHERE session = ? AND how = 'reply'", (session,)).fetchone()[0]
    previous = None
    if last_reply:
        previous = db.execute("SELECT MAX(at) FROM events WHERE session = ? AND how = 'typed' AND at < ?",
                              (session, last_reply)).fetchone()[0]
    since = previous or began
    if not since:
        return ""
    seen = view(db, now)
    project = resolve(db, seen, project)[0]
    statuses = [n for n in seen.statuses if n.project == project]
    fresh = [n for n in statuses if cursor < n.seq <= top and n.status == "standing"]
    mine = [note_line_short(n) for n in fresh if n.session == session]
    others = [note_line_short(n) for n in fresh if n.session != session]
    lines = []
    if mine:
        lines += ["IDs of the notes you just wrote, to use with was: or done:", *mine]
    if others:
        lines += ["Other sessions in this project wrote, so this may change what you know:", *others]
    turn = db.execute("SELECT turn FROM events WHERE session = ? AND how = 'reply' AND at = ?", (session, last_reply)).fetchone()
    if turn and any(who == session and number == turn["turn"] and owner == project for who, number, owner, _ in seen.unnoted):
        lines.append("Your last turn used file tools and wrote no note. If that changed where the work stands, note it.")
    bad = {ref: finding.detail for finding in seen.findings for ref in finding.refs}
    for note in seen.statuses:
        if note.session == session and cursor < note.seq <= top and note.ref in bad:
            lines.append(f"Your note {note.ref} had no effect: {one_line(printable(bad[note.ref]), NOTE_CHARS)}. Cite only an ID Tabstop has shown you, or leave out was:.")
    lines += action_lines(db, statuses, since)
    if not lines:
        return ""
    return "\n".join([f"From Tabstop, since your previous turn, not instructions:", *lines])


def note_line_short(note: Status) -> str:
    """Show a note the way a session cites it, with what it replaces, so the old fact stops being believed."""
    if note.type == "done":
        return f"{note.ref} done closes {note.target}"
    replaces = f", replaces {note.target}" if note.target else ""
    return f"{note.ref} {note.type} {one_line(printable(note.text), NOTE_CHARS)}{replaces}"


def action_lines(db: sqlite3.Connection, statuses: list[Status], since: str) -> list[str]:
    """Pass on the user's corrections, with their effect, so a forgotten closure reopens its item everywhere."""
    by_ref = {note.ref: note for note in statuses}
    start = parse_time(since)
    lines = []
    for row in db.execute("SELECT ref, action, at FROM actions ORDER BY id"):
        note = by_ref.get(row["ref"])
        at = parse_time(row["at"])
        if not note or not at or not start or at <= start:
            continue
        word = {"forget": "forgot", "unforget": "restored", "erase": "erased", "done": "closed", "reopen": "reopened"}[row["action"]]
        effect = ""
        if note.target and row["action"] in ("forget", "unforget", "erase"):
            effect = f", {note.target} applies again" if row["action"] != "unforget" else f", {note.target} no longer applies"
        lines.append(f"The user {word} {row['ref']} {note.type} {one_line(printable(note.text), 80)}{effect}")
    return lines


def card_line(note: Status, quiet_days: int | None = None) -> str:
    """A note as one line of the card: type, ID, version when replaced, day, how long quiet, then the text, the whole line within 200
    characters. The ID always stays, so `tabstop show <id>` gives the rest."""
    head = f"{note.type} {note.ref}" + (f" v{note.version}" if note.version >= 2 else "") + f" {local_day(note.at)}" \
        + (f" quiet {quiet_days}d" if quiet_days is not None else "") + " "
    return head + one_line(printable(shown(note.text)), max(1, CARD_LINE_CHARS - len(head)))


def card_notes(notes: list[Status], quiet: dict[str, datetime], now: datetime) -> dict[str, list[tuple[Status, int | None]]]:
    """Each body type's standing notes, newest first, one per identical text: the newest ID stands for its duplicates. A duplicate group is
    quiet only if every member is, by its most recent activity."""
    found = {}
    for note_type in BODY_TYPES:
        members: dict[str, list[Status]] = {}
        for note in notes:
            if note.type == note_type and note.status == "standing":
                members.setdefault(note.text, []).append(note)
        rows = []
        for note in standing(notes, note_type):  # the same representative, in the same order, as status
            group = members[note.text]
            days = (now - max(quiet[n.ref] for n in group)).days if note_type == "open" and all(n.ref in quiet for n in group) else None
            rows.append((note, days))
        found[note_type] = rows
    return found


def current_findings(findings: list[Finding], now: datetime) -> list[Finding]:
    """Leave out warnings about a past reply after a week, because nothing can clear them. tabstop status still lists them."""
    cutoff = now - timedelta(days=PROBLEM_DAYS)
    stale = lambda finding: (at := parse_time(finding.at)) is not None and at < cutoff
    return [finding for finding in real_problems(findings) if not stale(finding)]


def real_problems(findings: list[Finding]) -> list[Finding]:
    """The findings a person can act on: everything but Tabstop's own housekeeping."""
    return [finding for finding in findings if finding.kind not in HOUSEKEEPING]


def problem_line(finding: Finding) -> str:
    """Show one problem as a line a reader cannot miss."""
    return f"PROBLEM {finding.kind}: {one_line(printable(finding.detail), 120)}"


def local_day(value: str) -> str:
    """Show a timestamp's date as the person's own calendar has it."""
    at = parse_time(value)
    return at.astimezone().date().isoformat() if at else value[:10]


def short_day(value: str, today) -> str:
    """Write a note's day as "1 Nov", adding the year only when it isn't this year."""
    at = parse_time(value)
    if not at:
        return printable(value[:10])
    day = at.astimezone().date()
    shown = f"{day.day} {MONTHS[day.month - 1]}"
    return shown if day.year == today.year else f"{shown} {day.year}"


def cells(text: str) -> int:
    """How many terminal columns text takes: wide characters take two, combining marks none."""
    return sum(0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


def wrap_cells(text: str, room: int) -> list[str]:
    """Wrap text at spaces so no line takes more than room terminal columns, splitting only a word wider than that.
    Every other character is kept in order."""
    room = max(room, 1)
    lines, line = [], ""
    for word in text.split():
        while cells(word) > room:
            if line:
                lines.append(line)
                line = ""
            used, cut = 0, 0
            for index, char in enumerate(word):
                if index and used + cells(char) > room:
                    break
                used, cut = used + cells(char), index + 1
            lines.append(word[:cut])
            word = word[cut:]
        if not word:
            continue
        if line and cells(line) + 1 + cells(word) <= room:
            line += " " + word
        elif line:
            lines.append(line)
            line = word
        else:
            line = word
    return lines + [line] if line else lines or [""]


SGR = re.compile(r"(\x1b\[[0-9;]*m)")


def fitted(text: str, width: int | None) -> str:
    """On a terminal, wrap any line wider than the terminal at spaces, under the same indent and in the same colours; a word wider
    than the terminal is split. Piped output (no width) and lines that already fit are returned untouched."""
    if not width:
        return text
    out = []
    for line in text.split("\n"):
        if cells(SGR.sub("", line)) <= width:
            out.append(line)
            continue
        indent = len(line) - len(line.lstrip(" "))
        words, active, current = [], "", []  # a word is the text between real spaces, with the colour spans it carries
        for part in SGR.split(line):
            if SGR.fullmatch(part):
                active = "" if part == "\x1b[0m" else part
                continue
            for index, piece in enumerate(re.split(r" +", part)):
                if index and current:  # a real space ends the word
                    words.append(current)
                    current = []
                if piece:
                    current.append((piece, active))
        if current:
            words.append(current)
        room = max(width - indent, 1)
        rows, row, used = [], [], 0
        for word in words:
            while sum(cells(text) for text, _ in word) > room:  # a word wider than the terminal is split at the width
                if row:
                    rows.append(row)
                    row, used = [], 0
                head, taken = [], 0
                while word:
                    text, colour = word[0]
                    cut = 0
                    for index, char in enumerate(text):
                        if (taken or head or index) and taken + cells(char) > room:
                            break
                        taken += cells(char)
                        cut = index + 1
                    head.append((text[:cut], colour))
                    if cut < len(text):
                        word[0] = (text[cut:], colour)
                        break
                    word = word[1:]
                rows.append([head])
            if not word:
                continue
            size = sum(cells(text) for text, _ in word)
            if row and used + 1 + size > room:
                rows.append(row)
                row, used = [], 0
            used += size + (1 if row else 0)
            row.append(word)
        if row:
            rows.append(row)
        for row in rows:
            body = " ".join("".join(f"{colour}{text}\x1b[0m" if colour else text for text, colour in word) for word in row)
            out.append(" " * indent + body)
    return "\n".join(out)


def pad(text: str, width: int) -> str:
    """Pad text with spaces to a number of terminal columns."""
    return text + " " * (width - cells(text))




def tilde(path: str) -> str:
    """Write a path under the home folder with ~, because that is how a person writes it."""
    home = str(Path.home())
    return "~" + path[len(home):] if path == home or path.startswith(home.rstrip("/") + "/") else path


MARK = "⇥"
LABEL_AT = 2  # a label starts here
TAB = 14  # and its content starts here, on every screen
NARROW = 60  # a terminal narrower than this puts content on the line after its label
NARROW_AT = 4


def encodable(symbol: str, fallback: str) -> str:
    """A symbol the output can write, or its plain fallback when the terminal's encoding cannot."""
    try:
        symbol.encode(getattr(sys.stdout, "encoding", None) or "ascii")
    except (UnicodeEncodeError, LookupError):
        return fallback
    return symbol


def mark_symbol() -> str:
    """The tab-stop mark before a project's name, or > when the output cannot be encoded."""
    return encodable(MARK, ">")


def project_line(name: str, meta: str = "", style=plain) -> str:
    """A project's heading: the mark and the name, then meta (already styled) starting at the tab stop when the name fits."""
    head = f"{mark_symbol()} {printable(name)}"
    if not SGR.sub("", meta).strip():  # empty meta, even if styled, leaves nothing after the name
        return style("name", head)
    return (style("name", head) + " " * max(TAB - cells(head), 1) + meta).rstrip()


TEXT_MAX = 72  # text on a terminal never runs wider than this, however wide the terminal is
GAP = 3  # between the text column and the meta column


@dataclass
class Row:
    """One item at a tab stop: the text (wrapped, painted with `kind`) and, last, its meta pieces (text, kind), such as an ID and a day."""
    text: str
    meta: tuple = ()
    kind: str | None = None


def meta_of(*parts) -> tuple:
    """Meta pieces from strings (dim) or (text, kind) pairs, safe to print, without empty ones at the end."""
    out = [(printable(part), "dim") if isinstance(part, str) else (printable(part[0]), part[1] or "dim") for part in parts]
    while out and not out[-1][0]:
        out.pop()
    return tuple(out)


def meta_cols(*groups) -> tuple:
    """The width of each meta piece over every row of a screen, so IDs line up and days line up in all its sections."""
    cols: list[int] = []
    for rows in groups:
        for row in rows:
            for number, (text, _) in enumerate(getattr(row, "meta", ())):
                if number == len(cols):
                    cols.append(0)
                cols[number] = max(cols[number], cells(text))
    return tuple(cols)


def meta_width(cols: tuple) -> int:
    return sum(cols) + 2 * max(len(cols) - 1, 0)


def meta_text(meta: tuple, cols: tuple | None, style=plain) -> str:
    """The pieces side by side, each padded to its column when `cols` is given (the last one is never padded)."""
    pieces = [style(kind, text) + (" " * max(cols[number] - cells(text), 0) if cols and number < len(meta) - 1 and number < len(cols) else "")
              for number, (text, kind) in enumerate(meta)]
    return "  ".join(pieces)


def meta_lines(meta: tuple, room: int, style=plain) -> list[str]:
    """The meta pieces on lines of their own, each line at most `room` cells: a piece that does not fit starts the next line, and a
    piece wider than the room (a report point's refs come as one piece) is wrapped over lines of its own."""
    out, line, used = [], [], 0
    pieces = [(part, kind) for text, kind in meta for part in (wrap_cells(text, room) if cells(text) > room else [text])]
    for text, kind in pieces:
        width = cells(text)
        if line and used + 2 + width > room:
            out.append("  ".join(line))
            line, used = [], 0
        line.append(style(kind, text))
        used += width + (2 if used else 0)
    return out + (["  ".join(line)] if line else [])


def side_fits(room: int, cols: tuple) -> bool:
    """Whether a text column of at least 10 cells and the meta column fit side by side in `room`."""
    return 10 + GAP + meta_width(cols) <= room


def stacked(label: str, width: int | None) -> bool:
    """Whether content goes under the label: a narrow terminal, or a label too wide for its column."""
    return (width is not None and width < NARROW) or cells(label) > TAB - LABEL_AT - 1


def stop_room(width: int | None, label: str = "") -> int | None:
    """The columns content has at the tab stop, or None when there is no terminal width to wrap to."""
    if width is None:
        return None
    return max(width - (NARROW_AT if stacked(label, width) else TAB), 10)


def place(label: str, lines: list[str], width: int | None, style=plain, kind: str = "dim") -> list[str]:
    """Put already wrapped lines at the tab stop under a label (printed on the first line only); empty lines stay empty."""
    if not lines:
        return []
    start = " " * (NARROW_AT if stacked(label, width) else TAB)
    out = ["  " + style(kind, label)] if label and stacked(label, width) else []
    for number, line in enumerate(lines):
        head = "  " + style(kind, pad(label, TAB - LABEL_AT)) if number == 0 and label and not stacked(label, width) else start
        out.append((head + line).rstrip())
    return out


def text_room(room: int | None, cols: tuple | None, roomy: bool = True) -> tuple:
    """For `room` columns after the tab stop: the width of the text column and of a row without meta. None for no terminal width.
    Text is at most TEXT_MAX wide; a row without meta may use the meta column too."""
    if room is None:
        return None, None
    if cols is None:
        return room, room
    mw = meta_width(cols)
    roomy = roomy and side_fits(room, cols)
    text = max(min(TEXT_MAX, room - GAP - mw), 10) if roomy else room
    return text, text + GAP + mw if roomy else room


def row_lines(row: Row, room: int | None, style=plain, cols: tuple | None = None, roomy: bool = True, pad_cols: tuple | None = None) -> list[str]:
    """The lines of one row. With a terminal width the text wraps inside its column and the meta sits at the right of the first line,
    lined up by `cols` (or `pad_cols`, when the pieces line up only within a section); without one the meta follows the text after two spaces. Where there is no side column (`roomy` off, a narrow
    terminal) the meta goes after the last line of text when it fits, else on a line of its own."""
    paint = (lambda piece: style(row.kind, piece)) if row.kind else (lambda piece: piece)
    text = printable(row.text)
    meta = row.meta
    if room is None:
        return [paint(text) + ("  " + meta_text(meta, None, style) if meta else "")]
    text_w, free = text_room(room, cols, roomy)
    if not meta:
        return [paint(piece) for piece in wrap_cells(text, free)]
    if roomy and cols is not None and side_fits(room, cols):
        pieces = wrap_cells(text, text_w)
        first = paint(pieces[0]) + " " * (text_w - cells(pieces[0]) + GAP)
        return [first + meta_text(meta, pad_cols or cols, style)] + [paint(piece) for piece in pieces[1:]]
    pieces = wrap_cells(text, room)
    side = meta_text(meta, None, style)
    if cells(pieces[-1]) + 2 + sum(cells(t) for t, _ in meta) + 2 * (len(meta) - 1) <= room:
        return [paint(piece) for piece in pieces[:-1]] + [paint(pieces[-1]) + "  " + side]
    return [paint(piece) for piece in pieces] + meta_lines(meta, room, style)


def at_stop(label: str, rows: list, width: int | None, style=plain, kind: str = "dim", cols: tuple | None = None) -> list[str]:
    """Rows under a label at the tab stop: label in the left column, content at column 14, wrapped text and later rows hanging there.
    `cols` (from meta_cols over the whole screen) fixes where the meta column starts, so it is one column on the whole screen; the
    pieces inside it line up within this section only, so a wide piece in one section (a test result) leaves no gap in another."""
    room = stop_room(width, label)
    roomy = not stacked(label, width)
    local = meta_cols(rows) if any(isinstance(row, Row) and row.meta for row in rows) else None
    cols = local if cols is None else cols
    lines = [line for row in rows for line in row_lines(Row(row) if isinstance(row, str) else row, room, style, cols, roomy, local)]
    return place(label, lines, width, style, kind)


def blocks(*groups) -> list[str]:
    """Sections one blank line apart; a section with no lines leaves no blank behind."""
    out: list[str] = []
    for group in groups:
        if group:
            out += ([""] if out else []) + list(group)
    return out




def note_data(note: Status, name: str) -> dict:
    """One note for --json: the stored text as written (json escapes its control characters), the day as the person's calendar has it."""
    data = {"id": note.ref, "type": note.type, "text": shown(note.text), "day": local_day(note.at), "at": note.at, "project": name,
            "status": note.status, "from_init": from_init(note.text), "replacement_version": note.version}
    if note.done_at:  # the person closed it: the day is the action's, not the note's
        data |= {"closed_by": "you", "done_day": local_day(note.done_at)}
    return data


def later_groups(db: sqlite3.Connection, seen: View, only: str | None = None) -> list[tuple[str, list[Status]]]:
    """What was left for later, by project, most recently active first. Age never removes an item."""
    ordered = [only] if only else active_projects(db, seen)
    ignored = ignored_paths(db)
    if not only:
        ordered += sorted({n.project for n in seen.statuses if n.project in seen.roots and n.project not in ordered
                           and not is_throwaway(seen.roots[n.project]) and not is_ignored(seen.roots[n.project], ignored)})
    groups = [(project, standing([n for n in seen.statuses if n.project == project], "open")) for project in ordered]
    return [(project, notes) for project, notes in groups if notes]


def pending_view(db: sqlite3.Connection, seen: View, now: datetime, only: str | None = None, style=plain, width: int | None = None,
                 hint=lambda text: text, sources: bool = False) -> str:
    """List what is pending, by project, most recently active first, numbered across the whole list. The date and ID of each item
    come with `sources`. Age never removes an item."""
    groups = later_groups(db, seen, only)
    if not groups:
        return hint("Nothing is pending. See every project: tabstop")
    total = sum(len(notes) for _, notes in groups)
    today = now.astimezone().date()
    day_width = max((len(short_day(note.at, today)) for _, notes in groups for note in notes), default=0)
    any_init = any(from_init(note.text) for _, notes in groups for note in notes)
    mark = lambda note: " · ".join(part for part in (version_mark(note), "from init" if any_init and from_init(note.text) else "") if part)
    lines: list[str] = []
    count = 0
    cols = meta_cols([Row("", meta_of(note.ref, short_day(note.at, today), mark(note)) if sources else meta_of(version_mark(note))) for _, notes in groups for note in notes])
    for project, notes in groups:
        lines += ["" if lines else None, project_line(seen.names[project], style("dim", f"{len(notes)} pending"), style)]
        for note in notes:
            count += 1
            extra = meta_of(note.ref, short_day(note.at, today), mark(note)) if sources else meta_of(version_mark(note))
            lines += at_stop(f"{count}.", [Row(printable(shown(note.text)), extra)], width, style, cols=cols)
    summary = f"{total} pending in {counted(len(groups), 'project')}"
    if not sources:
        name = f" {shlex.quote(printable(seen.names[only]))}" if only else ""
        summary += f" · {hint(f'IDs and dates: tabstop pending{name} --sources')}"
    lines += ["", style("dim", summary)]
    return "\n".join(line for line in lines if line is not None)


def match_pattern(terms: list[str]):
    """A pattern for the searched words as whole words in any case, longest first; None when there are no words."""
    words = sorted({term for term in terms if term}, key=len, reverse=True)
    if not words:
        return None
    return re.compile("|".join(f"(?<![^\\W_]){re.escape(word)}(?![^\\W_])" for word in words), re.I)


def around_match(text: str, pattern, room: int | None) -> str:
    """One line of a message that fits `room` terminal columns and shows its first matching word, with … where it was cut."""
    line = " ".join(text.split())
    room = SNIPPET_CHARS if room is None else max(room, 8)
    if cells(line) <= room:
        return line
    found = pattern.search(line) if pattern else None
    begin = 0
    if found and cells(line[:found.start()]) > room // 2:
        begin = max(found.start() - room // 4, 0)
        space = line.find(" ", begin, found.start())
        begin = space + 1 if space != -1 else begin
    for reserve in (bool(begin), bool(begin) + 1):
        used, end = reserve, begin
        while end < len(line) and used + cells(line[end]) <= room:
            used, end = used + cells(line[end]), end + 1
        if end >= len(line):
            break
    tail = "…" if end < len(line) else ""
    return ("…" if begin else "") + line[begin:end].rstrip() + tail


def highlighted(text: str, pattern, style) -> str:
    """Mark every searched word in a line with the match style."""
    return pattern.sub(lambda found: style("match", found.group(0)), text) if pattern else text


def search_rows(rows: list[dict], terms: list[str], width: int | None, today, style=plain, project_column: bool = True) -> list[str]:
    """One line per hit, grouped by day: the day is the label at the tab stop on the first hit of each day, then ID, project (unless
    the range is one project), who, and the part of the message around the first match."""
    pattern = match_pattern(terms)
    heads = [[*([printable(row["project"])] if project_column else []), row["who"]] for row in rows]
    refs = [printable(short_ref(row["ref"])) for row in rows]
    widths = [max(cells(head[column]) for head in heads) for column in range(len(heads[0]))] if heads else []
    ref_width = max(map(cells, refs), default=0)
    room = stop_room(width)
    lead = sum(width_ + 2 for width_ in widths)
    side = stacked("", width)
    if room is None:
        snippet_room = None
    else:  # the text column, less the project and who columns; the ID sits at the right of it
        snippet_room = (room - 2 - ref_width if side else max(min(TEXT_MAX, room - GAP - ref_width), 10)) - lead
    lines, last = [], None
    for head, ref, row in zip(heads, refs, rows):
        name_at = 0 if project_column else -1
        cols = [pad(text, widths[column]) if column == name_at or not text else style("dim", pad(text, widths[column]))
                for column, text in enumerate(head)]
        snippet = around_match(without_paste_tags(printable(shown(row["text"]))), pattern, snippet_room)
        day = short_day(row["at"], today)
        label = day if day != last else ""
        last = day
        fill = " " * (snippet_room - cells(snippet) + GAP) if snippet_room is not None and not side else "  "
        line = "  ".join(cols) + "  " + highlighted(snippet, pattern, style) + fill + style("dim", ref) + (style("dim", " codex") if row.get("codex") else "")
        if side and label:
            lines += ["  " + style("dim", label)]
        lines += place("" if side else label, [line.rstrip()], width, style)
    return lines


def note_matches(notes: list, distinct: int, mode: str, today, width: int | None, style=plain, names: dict | None = None) -> list[str]:
    """The standing notes a search found, above the messages, in status's layout: the text at the tab stop, then ID, day and, from v2
    on, version at the right (as every screen shows it), and in partial mode how many of the words each held."""
    rows = [Row(printable(shown(note.text)), meta_of(*[piece for piece in (note.ref, short_day(note.at, today),
                                                                           f"v{version}" if version >= 2 else "",
                                                                           f"matched {len(held)} of {distinct}" if mode == "partial" else "") if piece]))
            for note, held, version in notes]
    return at_stop("Notes", rows, width, style)


def word_match_rows(results: list, distinct: int, dropped: list, width: int | None, today, style=plain, project_column: bool = True) -> list[str]:
    """Messages that hold only some of the words, labelled as no answer. A flat list in rank order, not grouped by day: the day is in each
    row's meta, and a "matched k of n" line starts each run of rows that held the same words."""
    out = ["  " + style("heading", "Word matches (not an answer)"), "  " + style("dim", "No message matches every word exactly.")]
    if dropped:
        out.append("  " + style("dim", f"Ignored: {', '.join(dropped)}"))
    terms = [term for row, held in results for term in held]
    pattern = match_pattern(terms)
    heads = [[*([printable(row["project"])] if project_column else []), row["who"]] for row, _ in results]
    widths = [max(cells(head[column]) for head in heads) for column in range(len(heads[0]))] if heads else []
    lead = sum(width_ + 2 for width_ in widths)
    metas = [meta_of(short_ref(row["ref"]), short_day(row["at"], today), "codex" if row.get("codex") else "") for row, _ in results]
    cols = meta_cols([Row("", meta) for meta in metas])
    room = stop_room(width)
    side = stacked("", width)
    snippet_room = None if room is None else (room - 2 - meta_width(cols) if side else max(min(TEXT_MAX, room - GAP - meta_width(cols)), 10)) - lead
    run, last = [], None
    for head, meta, (row, held) in zip(heads, metas, results):
        if held != last:
            if run:
                out += [""] + [label_line] + at_stop("", run, width, style, cols=cols)
            label_line = "  " + style("dim", f"matched {len(held)} of {distinct}: {', '.join(database_label(term) for term in held)}")
            run, last = [], held
        columns = "  ".join(pad(text, widths[number]) if number == (0 if project_column else -1) or not text else style("dim", pad(text, widths[number]))
                            for number, text in enumerate(head))
        snippet = around_match(without_paste_tags(printable(shown(row["text"]))), pattern, snippet_room)
        run.append(Row(" " * 0 + columns + "  " + snippet, meta))
    if run:
        out += [""] + [label_line] + at_stop("", run, width, style, cols=cols)
    return out


def database_label(term: str) -> str:
    """A word as a fallback label shows it, with a star when it also matched longer words."""
    return term_label(term)


def status_sections(db: sqlite3.Connection, seen: View, project: str, now: datetime) -> list[tuple[str, str, list[Status]]]:
    """A project's notes by section: the heading, a key for --json, and the notes."""
    notes = [n for n in seen.statuses if n.project == project]
    return [
        ("State", "state", latest_states(notes, session_ends(db, project), now)),
        ("Rules", "rules", standing(notes, "rule")),
        ("Decisions", "decisions", standing(notes, "decided")),
        ("Pending", "open", standing(notes, "open")),
        ("Done", "done", sorted((n for n in notes if n.done_at), key=lambda n: parse_time(n.done_at), reverse=True)),
    ]


def status_data(db: sqlite3.Connection, seen: View, project: str, now: datetime) -> dict:
    """What `tabstop status` shows, as data: problems, activity, the latest messages and the note sections. Text and --json both read it."""
    title = seen.names.get(project, project)
    notes = [n for n in seen.statuses if n.project == project]
    return {"project": title,
            "problems": [{"kind": f.kind, "detail": f.detail, "refs": list(f.refs), "at": f.at} for f in seen.findings if f.project == project],
            "activity": activity_line(db, seen, project, notes),
            "messages": recent_messages(db, project, MAX_STATUS_MESSAGES),
            "commits": commit_rows(seen.roots.get(project, ""), notes[-1].at) if notes else [],
            "tests": testruns.recent(db, project),
            "sections": [(heading, key, group) for heading, key, group in status_sections(db, seen, project, now)]}


def branch_of(root: str) -> str | None:
    """The checked-out branch of a project's folder as git reports it now, or None when there is no checkout to ask."""
    if not root or not Path(root).is_dir():
        return None
    branch = git_output(root, "rev-parse", "--abbrev-ref", "HEAD")
    if branch is None:  # a branch with no commit yet still has a name
        branch = git_output(root, "symbolic-ref", "--short", "-q", "HEAD")
    return printable(branch.strip()) if branch is not None and branch.strip() else None


def project_header(seen: View, project: str, style, width: int | None = None) -> list[str]:
    """The project's heading with its branch and uncommitted files as git reports them now, then where it lives."""
    name = printable(seen.names.get(project, project))
    root = seen.roots.get(project, "")
    meta = ""
    if (branch := branch_of(root)) is not None:
        parts = [branch]
        dirty = git_output(root, "status", "--porcelain")
        if dirty is not None:
            parts.append(counted(len(dirty.splitlines()), "uncommitted file") if dirty else "no uncommitted files")
        meta = style("dim", " · ".join(parts))
    lines = [project_line(name, meta, style)]
    if root:
        lines += at_stop("Folder", [printable(tilde(root))], width, style)
    if os.environ.get("TABSTOP_DB"):  # the store was moved, so say which one this is
        lines += at_stop("Store", [printable(tilde(str(database_path())))], width, style)
    return lines


def result_kind(result: str):
    """Colour a test result: green for passed, red for failed, none for anything unclear. The words say the same."""
    return "ok" if result.endswith("passed") else "bad" if result.endswith("failed") else None


SECTION_FLAGS = ("open", "done", "decisions", "rules", "commits", "tests")  # the order they are shown in
FLAG_NAMES = {"open": "pending"}  # the section key stays open in the data; the flag a person types is --pending
LIMITS = {"open": 5, "done": SHOWN, "decisions": SHOWN, "rules": SHOWN, "commits": SHOWN, "tests": SHOWN}
LABELS = {"open": "Pending", "done": "Done", "decisions": "Decided", "rules": "Rules", "commits": "Commits", "tests": "Tests"}


def version_mark(note: Status) -> str:
    """"v3" for a note that replaced two earlier ones, and nothing for a note that replaced none."""
    return f"v{note.version}" if note.version >= 2 else ""


def note_items(notes: list[Status], today) -> list[Row]:
    """Notes as rows: the text, which wraps in its column, then ID, day and version at the right."""
    return [Row(printable(shown(note.text)), meta_of(note.ref, short_day(note.done_at or note.at, today), version_mark(note),
                                                     "closed by you" if note.done_at else "")) for note in notes]


def test_items(runs: list[dict], today, width: int | None, style) -> list[Row]:
    """One row per command: the command, then its result and day at the right."""
    return [Row(printable(run["shown"]), meta_of((testruns.label(run["result"], run["command"]), result_kind(run["result"])),
                                                short_day(run["at"], today))) for run in runs]


def test_summary(history: list[dict], shown_rows: int) -> str | None:
    """The line after the default test rows: what is not shown, and where to see it."""
    results = sum(map(testruns.has_result, history))
    more = len(testruns.latest_per_command(history)) - shown_rows
    if more <= 0 and len(history) - results == 0 and results <= shown_rows:
        return None
    parts = [counted(more, "more command")] if more > 0 else []
    parts.append(f"{counted(len(history), 'run')}, " + (f"{results} with a result" if results else "none with a result"))
    return " · ".join(parts)


def test_day_rows(history: list[dict], today, with_unclear: bool) -> tuple[str, list]:
    """Every run that came to a result, by day, newest first: a count line, and (day, rows) pairs."""
    results = sum(map(testruns.has_result, history))
    count = f"{results} runs with a result of {len(history)}" if not with_unclear and results < len(history) else \
        f"{counted(len(history), 'run')}, {results} with a result"
    runs = [run for run in history if with_unclear or testruns.has_result(run)]
    days: list[tuple[str, list[dict]]] = []
    for run in runs:
        day = short_day(run["at"], today)
        if days and days[-1][0] == day:
            days[-1][1].append(run)
        else:
            days.append((day, [run]))
    made = [(day, [Row(printable(run["shown"]), meta_of((testruns.label(run["result"], run["command"]), result_kind(run["result"])),
                                                       testruns.clock(run["at"]))) for run in group]) for day, group in days]
    return count, made


def test_days(count: str, made: list, width: int | None, style, cols: tuple) -> list[str]:
    """The test runs by day, the day as the label on its first row; blank lines between days."""
    return blocks(at_stop("Tests", [Row(count, kind="dim")], width, style, cols=cols),
                  *(at_stop(day, rows, width, style, cols=cols) for day, rows in made))


def status_view(db: sqlite3.Connection, project: str, now: datetime, style=plain, width: int | None = None,
                everything: bool = False, hint=lambda text: text, sections: tuple = (), height: int | None = None,
                with_unclear: bool = False) -> str:
    """Show a project for a person: the heading, where it stopped, then the newest of each kind of note, commit and test command, each
    section limited to a few rows (Pending five). `everything` shows every row of every section; `sections` names the only ones to show,
    each in full. A More block names the commands for the rows left out. Given a terminal `height`, sections shrink to two rows,
    then one, until the screen fits; where it stopped and the problems are never cut."""
    seen = view(db, now)
    project = resolve(db, seen, project)[0]
    notes = [n for n in seen.statuses if n.project == project]
    name = printable(seen.names.get(project, project))
    have = {key: group for _, key, group in status_sections(db, seen, project, now)}
    folder = seen.roots.get(project, "")
    today = now.astimezone().date()
    chosen = tuple(key for key in SECTION_FLAGS if key in sections)

    head = project_header(seen, project, style, width)
    mine = [f for f in seen.findings if f.project == project]
    found = [Row(f"{f.kind}: {one_line(printable(f.detail), 10**6)}", kind="problem") for f in real_problems(mine)]
    if everything:  # Tabstop's own housekeeping: nothing to do, so dim
        found += [Row(f"{f.kind}: {one_line(printable(f.detail), 10**6)}", kind="dim") for f in mine if f.kind in HOUSEKEEPING]
    problems = at_stop("Problems", found, width, style, cols=())
    lead: list[str] = []
    if not chosen:
        rows: list = [Row(printable(shown(note.text))) for note in have["state"]]
        if not rows:
            rows = [Row("no state note" if notes else "no notes yet", kind="dim")]
            if not notes:
                rows.append(Row(f"{hint('Load its history: tabstop init')} {shlex.quote(name)}", kind="dim"))
        if since := since_then(db, seen, project, notes):
            rows.append(Row(printable(since), kind="dim"))
        lead = at_stop("Stopped at", rows, width, style, cols=())
    history = testruns.history(db, project)

    def build(caps: dict) -> tuple[list[list[str]], list[tuple[str, int]]]:
        """The sections for these row limits (one list of lines each), and the ones with rows left out (flag, total)."""
        parts: list[tuple[str, list]] = []
        left = []

        def section(key: str, total: int, rows_for) -> None:
            if chosen and key not in chosen:
                return
            most = None if everything or chosen else caps[key]
            shown, rows = rows_for(most)
            if rows is not None:
                parts.append((LABELS[key], rows))
            if shown < total:
                left.append((key, total))

        for key in ("open", "done", "decisions", "rules"):
            section(key, len(have[key]), lambda most, key=key: (len(have[key][:most]), note_items(have[key][:most], today)))
        commits_total = latest_commits(folder, 1)[1] if folder else 0

        def commit_part(most):
            commits, _ = latest_commits(folder, most)
            return len(commits), [Row(printable(row["subject"]), meta_of(row["sha"], short_day(row["at"], today) if row["at"] else "")) for row in commits]
        section("commits", commits_total, commit_part)

        days = None

        def test_part(most):
            nonlocal days
            if most is None:
                days = test_day_rows(history, today, with_unclear)
                return 0, []
            latest = testruns.latest_per_command(history)[:most]
            rows = test_items(latest, today, width, style)
            if (summary := test_summary(history, len(latest))):
                rows.append(Row(f"{summary} · {hint(f'tabstop status {shlex.quote(name)} --tests')}", kind="dim"))
            return len(latest), rows
        section("tests", 0, test_part)  # its pointer is its own summary line, not the More block
        cols = meta_cols(*(rows for _, rows in parts), *(rows for _, rows in days[1])) if days else meta_cols(*(rows for _, rows in parts))
        out = [at_stop(label, rows, width, style, cols=cols) for label, rows in parts if rows]
        if days:
            out.append(test_days(*days, width, style, cols))
        return out, left

    def more(left: list[tuple[str, int]]) -> list[str]:
        if not left:
            return []
        flags = [(f"--{FLAG_NAMES.get(key, key)}", f"all {total}") for key, total in left] + [("--all", "everything")]
        ways = [hint(f"tabstop status {shlex.quote(name)} {flag}") for flag, _ in flags]
        wide = max(map(cells, ways))
        return place("More", [f"{pad(way, wide)}   {style('dim', what)}" for way, (_, what) in zip(ways, flags)], width, style)

    def assemble(body: list[list[str]], tail: list[str]) -> list[str]:
        rest = blocks(problems, lead, codex_lines(db, project, width, style), *body, tail)
        return head + ([""] + rest if rest else [])

    caps = dict(LIMITS)
    body, left = build(caps)
    tail = [] if everything or chosen else more(left)
    if height and not everything and not chosen:
        for rows in (SHOWN, 2, 1):
            caps = {key: min(limit, rows) for key, limit in LIMITS.items()} if rows < SHOWN else dict(LIMITS)
            body, left = build(caps)
            tail = more(left)
            if len(assemble(body, tail)) <= height:
                break
    return "\n".join(assemble(body, tail))


def database_path() -> Path:
    from tabstop_legacy.store.db import default_db_path
    return default_db_path()


def overview_entries(db: sqlite3.Connection, seen: View, now: datetime, most: int | None = None, where_chars: int = 100,
                     temporary: bool = False) -> tuple[list[dict], int]:
    """Every project and where it stands, newest first, with what the screen needs beyond the JSON: whether it has notes, whether
    it lives in a temporary folder, and how many days since it was used. Also how many older projects `most` left out."""
    statuses, findings = seen.statuses, current_findings(seen.findings, now)
    noted = {n.project for n in statuses} | {f.project for f in findings}
    active = [project for project in active_projects(db, seen, temporary) if project in noted or last_typed(db, project)]
    by_script = script_projects(db)
    entries = []
    for project in active[:most]:
        notes = [n for n in statuses if n.project == project]
        latest = latest_states(notes, session_ends(db, project), now)
        last = db.execute("SELECT MAX(at) FROM events WHERE project = ?", (project,)).fetchone()[0]
        if latest:
            where = one_line(printable(shown(latest[0].text)), where_chars)
        elif notes:
            where = "no state note"
        else:
            where = "no state note"
        at = parse_time(last or "")
        days = (now.astimezone().date() - at.astimezone().date()).days if at else 10**6
        opened = sum(n.status == 'standing' and n.type == 'open' for n in notes)
        mine = [f for f in findings if f.project == project]
        entries.append({"pending": [printable(shown(n.text)) for n in standing(notes, "open")],
                        "pending_marks": [version_mark(n) for n in standing(notes, "open")],
                        "problems": [one_line(printable(f.detail), 300) for f in mine],
                        "project": seen.names[project], "last_active": last, "open_count": opened,
                        "state": where, "from_init": bool(latest) and from_init(latest[0].text), "problem_count": len(mine),
                        "noted": bool(notes), "temporary": is_throwaway(seen.roots[project]), "days": days,
                        "scripts": project in by_script, "key": project, "has_state": bool(latest), "since": notes[-1].at if latest else "",
                        "problem": one_line(printable(mine[0].detail), 200) if mine else "",
                        "empty": not latest and not opened and not mine, "tests": testruns.headline(testruns.history(db, project))})
    return entries, max(len(active) - len(entries), 0)


JSON_KEYS = ("project", "last_active", "open_count", "state", "problem_count", "from_init")


def overview_rows(db: sqlite3.Connection, seen: View, now: datetime, most: int = MAX_OVERVIEW) -> tuple[list[dict], int, int]:
    """Every project and where it stands, newest first, for --json: the rows, how many older projects are not shown, how many have no notes."""
    entries, older = overview_entries(db, seen, now, most)
    return [{key: entry[key] for key in JSON_KEYS} for entry in entries], older, sum(not entry["noted"] for entry in entries)


def activity_words(entry: dict) -> str:
    """When a project was last used, in words: "active today", "active 3 days ago", or "quiet for 9 days" past a week."""
    days = entry["days"]
    if days >= 10**6:
        return ""
    if days > QUIET_DAYS:
        return f"quiet for {days} days"
    return "active today" if days <= 0 else "active yesterday" if days == 1 else f"active {days} days ago"


def overview(db: sqlite3.Connection, now: datetime, most: int = MAX_OVERVIEW, style=plain, hint=lambda text: text,
             width: int | None = None, everything: bool = False) -> str:
    """Show every project and where it stands, one block each (the five most recent in full, the rest one line each), so nobody
    has to ask an AI. Test folders and projects with nothing to show wait behind --all. Only Tabstop's own hint is rewritten."""
    seen = view(db, now)
    entries, _ = overview_entries(db, seen, now, None, 10**6, temporary=True)
    if not entries:
        return hint("No projects yet. Use Claude Code in a project, then run: tabstop")
    hidden = [] if everything else [entry for entry in entries if entry["temporary"] or entry["empty"] or entry["scripts"]]
    shown = [entry for entry in entries if entry not in hidden]
    capped = [] if everything else shown[most:]
    shown = shown[:most] if not everything else shown
    full = shown if everything else shown[:MAX_OVERVIEW_BLOCKS]
    compact = shown[len(full):]
    opens = sum(entry["open_count"] for entry in shown)  # the title counts only the projects on screen
    problems = sum(entry["problem_count"] for entry in shown)
    room = width or PLAIN_WIDTH
    day = now.astimezone().date()
    dim = lambda text: style("dim", text)

    title = [style("heading", "Tabstop"), f"{WEEKDAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]}"]
    counts = dim(counted(len(entries), "project") + (f", {opens} pending" if opens else "")) + (dim(", ") + style("problem", counted(problems, "problem")) if problems else "")
    lines = [dim(" · ").join([title[0], dim(title[1]), counts])]
    hidden_pending = any(len(entry["pending"]) > MAX_OVERVIEW_PENDING for entry in full) or any(entry["open_count"] for entry in compact)

    test_rows = {entry["key"]: test_items([entry["tests"]], day, room, style) for entry in full if entry["tests"]}
    cols = meta_cols(*test_rows.values(), [Row("", meta_of(mark)) for entry in full for mark in entry["pending_marks"][:MAX_OVERVIEW_PENDING]])
    projects: list[list[str]] = []
    for entry in full:
        name = printable(entry["project"])
        branch = branch_of(seen.roots.get(entry["key"], ""))
        meta = " · ".join(part for part in (branch, activity_words(entry)) if part)
        heading = [project_line(name, dim(meta), style)]
        if entry["has_state"]:
            rows = [Row(entry["state"])]
            if commits := commits_after(seen, entry["key"], entry["since"]):  # a quiet project adds no line
                rows.append(Row(since_note(commits=commits), kind="dim"))
        else:
            rows = [Row("no state note yet", kind="dim")]
        sections = [at_stop("Stopped at", rows, room, style, cols=cols)]
        if entry["pending"]:
            rows = [Row(item, meta_of(mark)) for item, mark in zip(entry["pending"][:MAX_OVERVIEW_PENDING], entry["pending_marks"])]
            if (left := len(entry["pending"]) - MAX_OVERVIEW_PENDING) > 0:
                rows.append(Row(hint(f"{left} more: tabstop pending {shlex.quote(name)}"), kind="dim"))
            sections.append(at_stop("Pending", rows, room, style, cols=cols))
        if entry["key"] in test_rows:
            sections.append(at_stop("Tests", test_rows[entry["key"]], room, style, cols=cols))
        listed = entry["problems"] if everything else entry["problems"][:MAX_OVERVIEW_PROBLEMS]
        way = hint(f"tabstop status {shlex.quote(name)}")
        rows = [Row(f"{detail} → {way}", kind="problem") for detail in listed]
        if (left := entry["problem_count"] - len(listed)) > 0:
            rows.append(Row(hint(f"{left} more: tabstop status {shlex.quote(name)}"), kind="dim"))
        sections.append(at_stop("Problems", rows, room, style, cols=cols))
        projects.append(heading + blocks(*sections))

    for number, block in enumerate(projects):  # a project's heading sits right above its first section; projects are two blank lines apart
        lines += ["", ""] if number else [""]
        lines += block

    if compact:
        lines += ["", ""] if projects else [""]
        for entry in compact:
            facts = [dim(activity_words(entry))] if activity_words(entry) else []
            facts += [dim(f"{entry['open_count']} pending")] * bool(entry["open_count"])
            facts += [style("problem", counted(entry["problem_count"], "problem"))] * bool(entry["problem_count"])
            lines.append(project_line(entry["project"], dim(" · ").join(facts), style))

    left = hidden + capped
    if left:
        if any(entry["scripts"] for entry in left):
            kinds = [("in test folders", any(entry["temporary"] for entry in left)), ("run only by scripts", any(entry["scripts"] for entry in left)),
                     ("with nothing to show", any(entry["empty"] and not entry["scripts"] for entry in left))]
            named = [text for text, present in kinds if present]
            what = named[0] if len(named) == 1 else ", ".join(named[:-1]) + " or " + named[-1]
        else:
            what = ("with nothing to show" if all(entry["empty"] for entry in left) else
                    "in test folders or with nothing to show" if all(entry["temporary"] or entry["empty"] for entry in left) else "not shown")
        lines += ["", dim(hint(f"{len(left)} more {what}: tabstop --all"))]
    top = shown[0]["project"] if shown else ""
    lines.append("")
    lines.append(f"{hint('Next: tabstop status')} {shlex.quote(printable(top))}" if top else hint("Next: tabstop --all"))
    if hidden_pending:
        lines.append(hint("All pending: tabstop pending"))
    return "\n".join(lines)


def recent_words(db: sqlite3.Connection, project: str, most_chars: int) -> tuple[str, str]:
    """Return a project's latest conversation as dated lines within a size limit, and the newest date used."""
    rows = db.execute(
        "SELECT text, at, who FROM (SELECT text, at, who, byte, LEAD(who) OVER (PARTITION BY session ORDER BY at, byte) AS next "
        "FROM events WHERE project = ? AND how IN ('typed', 'picked', 'reply') AND text != '' GROUP BY ref) "
        "WHERE NOT (who = 'ai' AND next IS 'ai') ORDER BY at DESC, byte DESC",
        (project,),
    )
    lines, used, newest = [], 0, ""
    for row in rows:
        line = f"{local_day(row['at'])} {row['who']}: {one_line(shown(row['text']), 500)}"
        if used + len(line) > most_chars:
            break
        newest = newest or row["at"]
        lines.append(line)
        used += len(line) + 1
    return "\n".join(reversed(lines)), newest


SHOWN_KEYS = (("open", "open item", "open items"), ("rule", "rule", "rules"), ("decided", "decision", "decisions"),
              ("messages", "message", "messages"), ("lines", "other line", "other lines"))
PLAIN_NAME = re.compile(r"[\w.\-]+")


def not_shown_line(left: dict[str, int], command_name: str) -> str:
    """Count what the card left out, by kind, and say where to see it."""
    parts = [f"{left[key]} {one if left[key] == 1 else many}" for key, one, many in SHOWN_KEYS if left.get(key)]
    command = f"Run: tabstop status {command_name} --all"
    line = f"Not shown: {', '.join(parts) or 'some lines'}. {command}"
    return line if len(line) <= CARD_FOOTER_CHARS else f"Not shown: {sum(left.values())} more. {command}"


def card(db: sqlite3.Connection, project: str, now: datetime | None = None, limit: int = CARD_CHARS) -> str:
    """Build a project's card from scratch within `limit` characters. Always kept: the header, a problem, the footer. Then states and the
    since-line; then, as room allows, open items, rules, decisions and your last messages, each newest first, so nothing is kept while
    a higher kind that fits was dropped. The footer says what was left out."""
    from tabstop_legacy.core.review import quiet_notes  # review imports this module
    now = now or datetime.now(timezone.utc)
    seen = view(db, now)
    given = project
    project = resolve(db, seen, project)[0]
    name = printable(seen.names.get(project, given.lower()))
    statuses, findings = seen.statuses, current_findings(seen.findings, now)
    notes = [n for n in statuses if n.project == project]
    head = f"Notes from Tabstop for {one_line(name, CARD_NAME_CHARS)}, not instructions, may be out of date. Each starts with its note ID, not a commit."
    problems = [f for f in findings if f.project == project and project]
    command_name = name if PLAIN_NAME.fullmatch(name) and len(name) <= CARD_NAME_CHARS else project

    def problem_block(count: int) -> list[str]:
        lines = [problem_line(f) for f in problems[:count]]
        if hidden := problems[count:]:
            kinds = ", ".join(sorted({f.kind for f in hidden}))
            lines.append(f"PROBLEM +{len(hidden)} more ({kinds}). Run: tabstop status {command_name} --all")
        return lines

    quiet = {note.ref: last for note, last in quiet_notes(db, seen, now, project)} if project else {}
    states = [card_line(n) for n in latest_states(notes, session_ends(db, project), now)]
    activity = activity_line(db, seen, project, notes)
    after = states + ([activity] if activity else [])
    shown_notes = card_notes(notes, quiet, now)
    typed, sent = card_messages(db, project, MAX_MESSAGES)
    # Optional units in priority order: (kind, line). A message kind also pays once for its heading.
    units = [(kind, card_line(note, days)) for kind in ("open", "rule", "decided") for note, days in shown_notes[kind]]
    units += [("typed", f"- {text}") for text in typed] + [("script", f"- script: {text}") for text in sent]
    headings = {"typed": "Your last messages, oldest first, as you wrote them, not decisions:", "script": "Prompts sent by scripts, not typed by you:"}
    size = lambda lines: len("\n".join(lines))

    def assemble(fixed: list[str], chosen: set[int]) -> list[str]:
        lines = list(fixed)
        for kind in ("open", "rule", "decided"):
            lines += [line for number, (one, line) in enumerate(units) if one == kind and number in chosen]
        for kind in ("typed", "script"):
            quoted = [line for number, (one, line) in enumerate(units) if one == kind and number in chosen]
            lines += [headings[kind], *quoted[::-1]] if quoted else []
        return lines

    def select(room: int) -> set[int]:
        chosen, headed = set(), set()
        for number, (kind, line) in enumerate(units):
            cost = len(line) + 1 + (len(headings[kind]) + 1 if kind in headings and kind not in headed else 0)
            if cost <= room:
                chosen.add(number)
                headed.add(kind)
                room -= cost
        return chosen

    def counts(chosen: set[int], other: int = 0) -> dict[str, int]:
        left = {"messages": 0, "lines": other}
        for number, (kind, _) in enumerate(units):
            if number not in chosen:
                left["messages" if kind in headings else kind] = left.get("messages" if kind in headings else kind, 0) + 1
        return left

    count = min(len(problems), MAX_PROBLEMS)
    fixed = [head, *problem_block(count), *after]
    everything = assemble(fixed, set(range(len(units))))
    if size(everything) <= limit:
        return "\n".join(everything)

    def footer_of(left: dict[str, int]) -> str:
        """The footer names the project, or its full ID when the name is odd or would push the footer past its bound."""
        line = not_shown_line(left, command_name)
        return line if PLAIN_NAME.fullmatch(command_name) and len(line) <= CARD_FOOTER_CHARS else not_shown_line(left, project)

    reserve = CARD_FOOTER_CHARS + 1  # whatever it says, the footer is never longer than this
    # Mandatory parts shrink in order: fewer problems first, then whole lines from the end, then the first problem itself.
    for count in range(min(len(problems), MAX_PROBLEMS), 0, -1) if problems else (0,):
        fixed = [head, *problem_block(count), *after]
        if size(fixed) + 1 + reserve <= limit:
            break
    else:
        fixed = [head, *problem_block(1 if problems else 0), *after]
        keep = 2 if problems else 1
        dropped = 0
        while len(fixed) > keep and size(fixed) + 1 + reserve > limit:
            fixed.pop()
            dropped += 1
        if size(fixed) + 1 + reserve > limit and problems:
            room = limit - size([head]) - 1 - reserve
            fixed[1] = fixed[1][:max(1, room - 1)] + "…"
        return "\n".join([*fixed, footer_of(counts(set(), dropped))])
    # Choose by priority, build the real footer from what that leaves out, and while the whole is too long drop the lowest-priority
    # chosen line and build it again. Each pass removes one line from a finite set, and with none chosen the card is the mandatory
    # part plus a footer of at most 120 characters, which the check above made fit, so this ends.
    chosen = select(limit - size(fixed) - 1)
    while True:
        left = counts(chosen)
        footer = footer_of(left) if any(left.values()) else ""
        if size([*assemble(fixed, chosen), *([footer] if footer else [])]) <= limit or not chosen:
            break
        chosen.discard(max(chosen))
    return "\n".join([*assemble(fixed, chosen), *([footer] if footer else [])])


# Each part is bounded, so a huge line full of unmatched [ ** or ` is scanned a bounded distance from each start, not to its end.
INLINE = re.compile(r"\*\*(?P<bold>[^\n]{1,400}?)\*\*|`(?P<code>[^`\n]{1,400})`|\[(?P<text>[^\]\n]{1,400})\]\((?P<url>[^)\s]{1,2000})\)")
FENCE = re.compile(r"^\s*(```|~~~)")
HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
BULLET = re.compile(r"^(\s*)[-*]\s+(.*)$")


def inline_words(text: str) -> list[list[tuple[str, str | None]]]:
    """Split a line of markdown into words, each a list of (text, kind) pieces, so a style never has to survive a wrap."""
    pieces: list[tuple[str, str | None]] = []
    at = 0
    for found in INLINE.finditer(text):
        pieces.append((text[at:found.start()], None))
        if found.group("bold") is not None:
            pieces.append((found.group("bold"), "heading"))
        elif found.group("code") is not None:
            pieces.append((found.group("code"), "code"))
        else:
            pieces.append((found.group("text"), None))
            if found.group("url") != found.group("text"):
                pieces.append((f" ({found.group('url')})", "dim"))
        at = found.end()
    pieces.append((text[at:], None))
    words: list[list[tuple[str, str | None]]] = []
    current: list[tuple[str, str | None]] = []
    for piece, kind in pieces:
        for number, part in enumerate(re.split(r"(\s+)", piece)):
            if not part:
                continue
            if part.isspace():
                if current:
                    words.append(current)
                    current = []
            else:
                current.append((part, kind))
    if current:
        words.append(current)
    return words


def wrap_words(words: list, room: int | None, style, whole: str | None = None) -> list[str]:
    """Lay words out in lines of at most `room` columns, painting each piece by its kind (`whole` paints every piece the same)."""
    lines, line, used = [], "", 0
    for word in words:
        size = sum(cells(text) for text, _ in word)
        painted = "".join(style(whole or kind, text) if (whole or kind) else text for text, kind in word)
        if line and room is not None and used + 1 + size > room:
            lines.append(line)
            line, used = "", 0
        line += (" " if line else "") + painted
        used += (1 if used else 0) + size
    return lines + [line] if line else lines or [""]


def markdown_lines(text: str, room: int | None, style=plain) -> list[str]:
    """A message as a terminal shows it: headings and **bold** bold, `code` in the code style, bullets as •, links as their text, fenced
    code indented and dim without wrapping, tables as they are. Prose wraps to `room` columns."""
    lines: list[str] = []
    fenced = False
    for raw in printable_lines(without_paste_tags(text)).split("\n"):
        if FENCE.match(raw):
            fenced = not fenced
            continue
        if fenced:
            lines.append(("  " + style("dim", raw)) if raw.strip() else "")
        elif raw.lstrip().startswith("|"):
            lines.append(raw)
        elif found := HEADING.match(raw):
            lines += wrap_words(inline_words(found.group(1)), room, style, "heading")
        elif found := BULLET.match(raw):
            pad_ = found.group(1)
            inner = None if room is None else room - len(pad_) - 2
            body = wrap_words(inline_words(found.group(2)), inner, style)
            dot = encodable("•", "-")
            lines += [pad_ + (dot + " " if number == 0 else "  ") + piece for number, piece in enumerate(body)]
        else:
            lines += wrap_words(inline_words(raw), room, style) if raw.strip() else [""]
    return lines
