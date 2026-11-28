"""The stale check: open items nobody has touched in two weeks in a project that is otherwise moving, and the problems a person can fix.
It reads and writes nothing but the view. Only `--conflicts` asks a model, and only about what status could already show."""

import json
import sqlite3
from datetime import datetime, timedelta

from tabstop_legacy.ask.ask import CONFLICT_SYSTEM, build_record, conflict_message, run_claude, unreadable
from tabstop_legacy.core.projects import event_in_scope
from tabstop_legacy.core.report import Changed, check, marker
from tabstop_legacy.core.view import View, parse_time, shut_out, view
from tabstop_legacy.render.output import (Row, at_stop, blocks, counted, local_day, meta_cols, meta_of, one_line, plain, printable, problem_line,
                                   project_line, shown, short_day)
from tabstop_legacy.store.db import ActionState, ignored_paths, scope_folders

QUIET_DAYS = 14
MAX_PAIRS = 10
REASON_CHARS = 200
PROBLEM_KINDS = ("unknown-target", "wrong-type", "wrong-project", "colliding-ref", "colliding-project", "conflict")


def visible_projects(db: sqlite3.Connection, seen: View) -> set[str]:
    """The projects whose words may show: every one the user did not shut out."""
    ignored, scope = ignored_paths(db), scope_folders(db)
    return {key for key, root in seen.roots.items() if not shut_out(root, ignored, scope) and key not in seen.colliding_projects}


def moving_projects(db: sqlite3.Connection, seen: View, now: datetime, only: str | None = None) -> set[str]:
    """Projects with an authorized message in the last two weeks, ends included. Imported history is not activity. For one project the
    newest rows are tried first and the scan stops at the first that counts."""
    scope, shown_projects = scope_folders(db), visible_projects(db, seen)
    low = now - timedelta(days=QUIET_DAYS)
    allowed: dict[str, bool] = {}
    query = "SELECT project, cwd, at FROM events WHERE text != '' AND ref NOT LIKE 'init-%'"
    rows = db.execute(query + " AND project = ? ORDER BY at DESC", (only,)) if only else db.execute(query)
    found = set()
    for row in rows:
        if row["project"] not in shown_projects or not ((at := parse_time(row["at"])) and low <= at <= now):
            continue
        if row["cwd"] not in allowed:
            allowed[row["cwd"]] = event_in_scope(row["cwd"], scope)
        if allowed[row["cwd"]]:
            found.add(row["project"])
            if only:
                break
    return found


def activity_index(seen: View) -> tuple[dict, dict]:
    """What last_activity looks things up in, built once for a view: the usable notes by ID, and each note's earlier versions."""
    by_ref = {one.ref: one for one in seen.statuses if one.ref in seen.authorized}
    earlier: dict[str, list[str]] = {}
    for target, replacers in seen.replaced_by.items():
        for replacer in replacers:
            earlier.setdefault(replacer, []).append(target)
    return by_ref, earlier


def last_activity(note, seen: View, now: datetime, index: tuple[dict, dict] | None = None) -> datetime | None:
    """When an item last moved: its own creation, the notes that replaced it or its eligible earlier versions, the notes that closed
    any of them, and the person's actions on it. Only references the view accepted count, and no text is searched for a mention."""
    by_ref, earlier = index or activity_index(seen)
    family, queue = {note.ref}, [note.ref]
    while queue:
        for target in earlier.get(queue.pop(), []):
            if target not in family and target in by_ref and (seen.states.get(target) or ActionState()).visible:
                family.add(target)
                queue.append(target)
    stamps = [parse_time(note.at)]
    stamps += [parse_time(by_ref[one].at) for member in family for one in seen.replaced_by.get(member, []) + seen.closed_by.get(member, []) if one in by_ref]
    stamps += [parse_time(at) for _, at, _ in (seen.states.get(note.ref) or ActionState()).events]
    valid = [stamp for stamp in stamps if stamp is not None and stamp <= now]
    return max(valid) if valid and stamps[0] is not None else None


def quiet_notes(db: sqlite3.Connection, seen: View, now: datetime, only: str | None = None) -> list[tuple]:
    """The one rule for a quiet open item, shared by the review and the session card: (note, last activity) for each standing open item
    whose project is moving and whose last activity is 14 or more days before `now`."""
    moving, index = moving_projects(db, seen, now, only), activity_index(seen)
    cutoff = now - timedelta(days=QUIET_DAYS)
    found = []
    for note in seen.statuses:
        if note.type != "open" or note.status != "standing" or note.ref not in seen.authorized or note.project not in moving \
                or (only and note.project != only):
            continue
        last = last_activity(note, seen, now, index)
        if last is not None and last <= cutoff:
            found.append((note, last))
    return found


def review(db: sqlite3.Connection, seen: View, now: datetime, only: str | None = None) -> dict:
    """The stale check as data: quiet open items and the problems with the notes, for every project or one."""
    visible = visible_projects(db, seen)
    quiet = [{"id": note.ref, "project": seen.names[note.project], "key": note.project, "text": shown(note.text),
              "day": local_day(note.at), "at": note.at, "version": note.version, "last_activity": last.isoformat()}
             for note, last in quiet_notes(db, seen, now, only)]
    quiet.sort(key=lambda row: (row["project"], row["last_activity"], row["id"]))
    problems = [{"project": seen.names[finding.project], "key": finding.project, "kind": finding.kind, "detail": finding.detail, "refs": list(finding.refs)}
                for finding in seen.findings
                if finding.kind in PROBLEM_KINDS and finding.project in visible and (not only or finding.project == only)
                and all(ref in seen.authorized for ref in finding.refs)]
    return {"quiet": quiet, "problems": problems}


def conflict_schema(record) -> str:
    refs = [note.ref for note in record.notes]
    return json.dumps({
        "$schema": "http://json-schema.org/draft-07/schema#", "type": "object", "additionalProperties": False, "required": ["pairs"],
        "properties": {"pairs": {"type": "array", "maxItems": MAX_PAIRS, "items": {
            "type": "object", "additionalProperties": False, "required": ["a", "b", "reason"],
            "properties": {"a": {"type": "string", "enum": refs}, "b": {"type": "string", "enum": refs},
                           "reason": {"type": "string", "minLength": 1, "maxLength": REASON_CHARS}}}}}})


def checked_pairs(reply, record) -> list[dict]:
    """Check the reply's exact shape. One violation rejects the whole reply, and code never repairs one."""
    sent = {note.ref for note in record.notes}
    if not isinstance(reply, dict) or set(reply) != {"pairs"} or not isinstance(reply["pairs"], list) or len(reply["pairs"]) > MAX_PAIRS:
        raise unreadable()
    pairs, seen = [], set()
    for pair in reply["pairs"]:
        if not isinstance(pair, dict) or set(pair) != {"a", "b", "reason"} or not all(isinstance(pair[key], str) for key in ("a", "b", "reason")):
            raise unreadable()
        a, b, reason = pair["a"], pair["b"], one_line(printable(pair["reason"]), 10 ** 6)
        if a == b or a not in sent or b not in sent or frozenset((a, b)) in seen or not 1 <= len(reason) <= REASON_CHARS:
            raise unreadable()
        seen.add(frozenset((a, b)))
        pairs.append({"a": a, "b": b, "reason": reason})
    return pairs


def find_conflicts(db: sqlite3.Connection, project: str, now: datetime) -> dict:
    """Ask the user's Claude which of one project's notes contradict each other. It is sent exactly what ask would send, answers only with
    IDs it was sent, and nothing is shown if anything was forgotten, erased, ignored, closed or turned off while it thought."""
    mark = marker(db)
    seen = view(db, now)
    record = build_record(db, seen, project, now)
    result = {"name": seen.names[project], "pairs": [], "left_out": record.left_out, "sent": len(record.notes)}
    if not record.notes:
        return result
    pairs = checked_pairs(run_claude(CONFLICT_SYSTEM, conflict_message(record), conflict_schema(record))["structured_output"], record)
    check(db, mark)
    later = view(db, now)
    standing = {note.ref for note in later.statuses if note.project == project and note.status == "standing" and note.ref in later.authorized}
    if project not in visible_projects(db, later) or any(pair[key] not in standing for pair in pairs for key in ("a", "b")):
        raise Changed
    texts = {note.ref: shown(note.text) for note in later.statuses}
    return {**result, "pairs": pairs, "texts": {ref: texts[ref] for pair in pairs for ref in (pair["a"], pair["b"])}}


def review_json(data: dict, conflicts: dict | None) -> dict:
    """The review for --json: what the text shows, with project names and no internal keys."""
    strip = lambda rows: [{key: value for key, value in row.items() if key != "key"} for row in rows]
    return {"version": 1, "quiet": strip(data["quiet"]), "problems": strip(data["problems"]),
            "conflicts": None if conflicts is None else {"project": conflicts["name"], "pairs": conflicts["pairs"], "left_out": conflicts["left_out"]}}


def review_lines(data: dict, now: datetime, style=plain, width: int | None = None, hint=lambda text: text, conflicts: dict | None = None) -> str:
    """The review screen in the layout every screen has: a project heading, labels at the left, text first and ID, day and version at the right."""
    today = now.astimezone().date()
    names = sorted({row["project"] for key in ("quiet", "problems") for row in data[key]})
    cols = meta_cols([Row("", meta_of(row["id"], short_day(row["at"], today), f"v{row['version']}" if row["version"] >= 2 else "")) for row in data["quiet"]])
    lines: list[str] = []
    for number, name in enumerate(names):
        quiet = [row for row in data["quiet"] if row["project"] == name]
        found = [Row(problem_line(type("F", (), {"kind": row["kind"], "detail": row["detail"]}))) for row in data["problems"] if row["project"] == name]
        rows = [Row(printable(row["text"]), meta_of(row["id"], short_day(row["at"], today), f"v{row['version']}" if row["version"] >= 2 else "")) for row in quiet]
        lines += ["", ""] if number else []
        lines += [project_line(name, style("dim", counted(len(quiet), "quiet item") if quiet else ""), lambda kind, text: style("name", text))]
        lines += blocks(at_stop("Quiet", rows, width, style, cols=cols), at_stop("Problems", [Row(row.text, kind="problem") for row in found], width, style))
    if not names and conflicts is None:
        lines.append(hint(f"Nothing to review: no open item has been quiet for {QUIET_DAYS} days, and no note has a problem."))
    if conflicts is not None:
        rows = []
        for pair in conflicts["pairs"]:
            texts = [one_line(printable(conflicts["texts"][pair[key]]), 60) for key in ("a", "b")]
            rows += [Row(f"{texts[0]}  |  {texts[1]}", meta_of(pair["a"], pair["b"])), Row(pair["reason"], kind="dim")]
        if not rows:
            rows = [Row(f"Claude found no pair that contradicts among the {conflicts['sent']} notes sent.", kind="dim")]
        lines += [""] * bool(lines) + at_stop("Possible conflicts", rows, width, style)
        lines += ["", style("dim", "Claude's reading; nothing was changed.")]
        if conflicts["left_out"]:
            lines.append(f"{counted(conflicts['left_out'], 'older note')} {'was' if conflicts['left_out'] == 1 else 'were'} not sent: "
                         f"{hint('tabstop status')} {printable(conflicts['name'])} --all lists them all.")
    if names or conflicts is not None:
        lines += ["", style("dim", hint("Close one:  tabstop done <id>")), style("dim", hint("Drop one:   tabstop forget <id>")),
                  style("dim", hint("Read one:   tabstop show <id>"))]
    return "\n".join(lines).lstrip("\n")
