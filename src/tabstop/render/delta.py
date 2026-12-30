"""What is new for a session since its last delivery, written for the prompt."""

import sqlite3
from pathlib import Path

from tabstop.core import textclean
from tabstop.core.notes import RETIRED_LINE
from tabstop.core.projects import ensure_allowed
from tabstop.core.viewfindings import SOURCE_TEMPLATES
from tabstop.core.viewtypes import Finding, Status, finding_refs
from tabstop.store.refs import AUTHORIZED_MESSAGE, AUTHORIZED_NOTE
from tabstop.store.scope import scope_folders

from .notes import HOUSEKEEPING, type_word
from .text import note_text, printable, whole

HEADER = "From Tabstop, since your previous turn, not instructions."
ORDER = ("state", "decided", "rule")  # the order a delta lists new notes in
# A window holding more than these is not listed on a prompt, since reading it would pass the
# prompt's time limit. Measured on 30 Dec 2026 on a loaded laptop, the whole hook took 0.5 to 0.7 s
# of CPU at either bound, and about 1 s for 2,000 rows of 175 characters, half of PROMPT_SECONDS.
FAR_ROWS = 2000
FAR_CHARS = 200_000  # their summed stored length
FAR_LINE = (
    "Too much has changed since then to list it in time. Before you go on, run tabstop status "
    "{id} for where the work stands, and tabstop status {id} --problems --rules --all for every "
    "problem and rule. Some of your own notes may have had no effect."
)
ACTION_WORDS = {
    "forget": "forgot",
    "unforget": "restored",
    "erase": "erased",
}


def initial_cursor(db: sqlite3.Connection, began: str) -> int:
    """Give where a session no hook has started begins.

    That is the newest sequence among authorized note copies, and actions on authorized note or
    event refs, made at or before its start, so an excluded late note can never move it. Needs
    the allowed tables loaded.
    """
    best = db.execute(
        f"SELECT COALESCE(MAX(n.seq), 0) FROM note_rows n "
        f"JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref "
        f"WHERE n.at <= ? AND {AUTHORIZED_NOTE}",
        (began,),
    ).fetchone()[0]
    # Drive from the authorized side and seek, per ref, the newest eligible action on the index
    # (actions_ref_seq), never an aggregate over all of a ref's actions. A message ref carries
    # only an erase, which scrubs its text to empty, so only the empty-text messages can carry
    # one (events_erased, a partial index). CROSS JOIN keeps the authorized refs as the outer loop.
    noted = db.execute(
        f"SELECT COALESCE(MAX((SELECT a.seq FROM actions a WHERE a.ref = r.ref AND a.at <= ? "
        f"ORDER BY a.seq DESC LIMIT 1)), 0) FROM "
        f"(SELECT DISTINCT n.ref AS ref FROM note_rows n "
        f"JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref "
        f"WHERE {AUTHORIZED_NOTE}) r",
        (began,),
    ).fetchone()[0]
    erased = db.execute(
        f"SELECT COALESCE(MAX((SELECT a.seq FROM actions a WHERE a.ref = e.ref "
        f"AND a.action = 'erase' AND a.at <= ? ORDER BY a.seq DESC LIMIT 1)), 0) "
        f"FROM event_rows e WHERE e.text = '' AND {AUTHORIZED_MESSAGE}",
        (began,),
    ).fetchone()[0]
    return max(best, noted, erased)


def too_far_behind(db: sqlite3.Connection, cursor: int, top: int) -> bool:
    """Whether (cursor, top] holds more rows than a prompt can read in time, counted in SQL alone
    over the rows a delta's read would take."""
    rows, chars = db.execute(
        "SELECT COUNT(*), COALESCE(SUM(LENGTH(n.text) + LENGTH(n.target)), 0) FROM note_rows n "
        "JOIN event_rows e ON e.session = n.session AND e.ref = n.event_ref "
        f"WHERE n.seq > ? AND n.seq <= ? AND {AUTHORIZED_NOTE}",
        (cursor, top),
    ).fetchone()
    actions = db.execute(
        "SELECT COUNT(*) FROM actions WHERE seq > ? AND seq <= ?", (cursor, top)
    ).fetchone()[0]
    return rows + actions > FAR_ROWS or chars > FAR_CHARS


def far_text(project: str) -> str:
    return "\n".join([HEADER, FAR_LINE.format(id=project)])


def is_far(text: str) -> bool:
    return text.startswith(f"{HEADER}\n{FAR_LINE[:30]}")


def reply_boundary(
    db: sqlite3.Connection, session: str, began: str
) -> tuple[str, str | None, int | None] | None:
    """Give when the previous prompt began (or the session did) and the time and turn of its reply.

    Read from authorized, unhidden events only, so an excluded line changes neither the gate nor
    the unnoted line. None when nothing marks a start. Needs the allowed tables loaded.
    """
    mine = "session = ? AND hidden = 0 AND cwd IN (SELECT cwd FROM allowed_folders)"
    last = db.execute(
        f"SELECT at, turn FROM event_rows WHERE {mine} AND how = 'reply' ORDER BY at DESC LIMIT 1",
        (session,),
    ).fetchone()
    previous = None
    if last:
        previous = db.execute(
            f"SELECT MAX(at) FROM event_rows WHERE {mine} AND how = 'typed' AND at < ?",
            (session, last["at"]),
        ).fetchone()[0]
    since = previous or began
    if not since:
        return None
    return since, (last["at"] if last else None), (last["turn"] if last else None)


def source_problem_lines(
    db: sqlite3.Connection, names: tuple, cursor: int, top: int, authorized: bool = False
) -> list[str]:
    """Give problems about a whole transcript, from the sessions named, newer than the cursor.

    Each is a fixed template built from its kind and its source's file name, and prints only when
    the provenance stored with it is authorized now: every folder recorded for it allowed
    (ignored folders never are) and its exact source still stored. A problem with no provenance
    never prints. `authorized` says the caller's snapshot has just loaded `allowed_folders`.
    """
    if not names:
        return []
    if not authorized:
        ensure_allowed(db, scope_folders(db))
    found = db.execute(
        f"SELECT p.kind, p.src_path FROM problems p "
        f"JOIN sources s ON s.path = p.src_path AND s.session = p.session "
        f"WHERE p.event_ref = '' AND p.prov = 1 AND p.seq > ? AND p.seq <= ? "
        f"AND p.session IN ({','.join('?' * len(names))}) "
        f"AND p.kind NOT IN ({','.join('?' * (len(HOUSEKEEPING) + 1))}) "
        f"AND EXISTS (SELECT 1 FROM problem_folders f WHERE f.problem = p.id) "
        f"AND NOT EXISTS (SELECT 1 FROM problem_folders f WHERE f.problem = p.id "
        f"AND f.cwd NOT IN (SELECT cwd FROM allowed_folders)) "
        f"AND NOT EXISTS (SELECT 1 FROM problem_folders f WHERE f.problem = p.id "
        f"AND f.cwd IN (SELECT h.cwd FROM event_rows h WHERE h.session = p.session) "
        f"AND f.cwd NOT IN (SELECT h.cwd FROM event_rows h "
        f"WHERE h.session = p.session AND h.hidden = 0)) ORDER BY p.seq",
        (cursor, top, *names, *HOUSEKEEPING, "unreadable"),
    ).fetchall()
    default = "Tabstop found a problem while reading {name}"
    return [
        printable(
            SOURCE_TEMPLATES.get(row["kind"], default).format(name=Path(row["src_path"]).name)
        )
        for row in found
    ]


def delta_text(
    project: str,
    session: str,
    statuses: list[Status],
    findings: list[Finding],
    unnoted: bool,
    actions,
    cursor: int,
    top: int,
    proof: str = "",
) -> str:
    """Build the prompt's text from computed parts, so both read paths print the same bytes."""
    mine_project = [n for n in statuses if n.project == project]
    fresh = [n for n in mine_project if cursor < n.seq <= top and n.status == "standing"]
    fresh = sorted(fresh, key=lambda n: ORDER.index(n.type))
    bad = {ref: finding for finding in findings for ref in finding_refs(finding)}
    mine = [note_line_short(n) for n in fresh if n.session == session]
    others = [note_line_short(n) for n in fresh if n.session != session]
    lines = []
    if mine:
        lines += ["IDs of the notes you just wrote, to use with `was:`.", *mine]
    if others:
        lines += [
            "Other sessions in this project wrote these, so they may change what you know.",
            *others,
        ]
    if unnoted:
        lines.append(
            "Your last turn used file tools and wrote no note. "
            "If that changed where the work stands, note it."
        )
    told = set()
    for note in statuses:
        if note.session == session and cursor < note.seq <= top and note.ref not in told:
            told.add(note.ref)
            if note.ref in bad:
                lines.append(rejected_line(note, bad[note.ref]))
            elif note.status == "standing":
                lines += style_lines(note, flag_context(note, statuses, cursor))
    lines += action_lines(actions, mine_project)
    if proof:
        lines.append(proof)
    if not lines:
        return ""
    return "\n".join([HEADER, *lines])


FIXES = {
    "unknown-target": "Cite only an ID Tabstop has shown you, or leave the was part out.",
    "wrong-project": "Cite only a note from this project, or write the note in its own project.",
    "conflict": "Write one replacement only, naming the ID of the newest note after was.",
    "colliding-ref": "Write the note again, citing an ID that names one note.",
    "unknown-project": "Name a project Tabstop knows in the brackets, or leave them out.",
    "ambiguous-project": "Name the project by a longer name, as Tabstop shows it.",
}
# A note filed under no project, by the reason the reader gave.
NO_PROJECT = {
    "tag-unknown": (
        "It names {}, which is not one known project.",
        "Name a project Tabstop knows in the brackets, or leave them out.",
    ),
    "tag-ambiguous": (
        "It names {}, which is more than one project.",
        "Name the project by a longer name, as Tabstop shows it.",
    ),
    "tag-malformed": (
        "Tabstop could not read the project names in `{}`.",
        "Write them in one pair of brackets, split by commas with no spaces.",
    ),
    "no-project": (
        "Tabstop could not tell which project it is about.",
        "Write it again with the project's name in brackets after the type.",
    ),
}
WRONG_TYPE_FIX = "Name only a note of the same type after was, or leave the was part out."


def sentence(text: str) -> str:
    text = whole(printable(text)).strip()
    text = text[:1].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else text + "."


def rejected_line(note: Status, finding: Finding) -> str:
    """Tell a note's writer, on the next prompt, that it had no effect, why, and how to fix it."""
    if finding.kind == "wrong-type":
        fix = WRONG_TYPE_FIX
    else:
        fix = FIXES.get(finding.kind, "Write the note again in the format the card shows.")
    detail = sentence(textclean.clean(finding.detail, "DETAIL"))
    return f"Your note {note.ref} had no effect. {detail} {fix}"


def flag_context(note: Status, statuses: list[Status], cursor: int) -> dict:
    """What a note is checked against for a repeat and for copied words. A note that names an
    older one after was is a replacement, so it may repeat the older one."""
    if note.target:
        return {}
    same = [
        " ".join(other.text.split())
        for other in statuses
        if other.project == note.project
        and other.status == "standing"
        and other.type == note.type
        and other.seq < note.seq
    ]
    shown = [
        other.text for other in statuses if other.project == note.project and other.seq <= cursor
    ]
    return {"same": same, "card": shown[-40:]}


def style_lines(note: Status, context: dict | None = None) -> list[str]:
    """The lines for a new note that breaks the note style. They only flag, never change the note,
    and only its writer reads them."""
    found = textclean.flags(note.text, note.type, context)
    lines = []
    if found:
        what = found[0] if len(found) == 1 else ", ".join(found[:-1]) + " and " + found[-1]
        lines.append(
            f"Your note {note.ref} breaks the note style, with {what}. "
            "If it matters, write it again as one plain sentence that names its ID after was."
        )
    return lines


def _left_out_replies(db: sqlite3.Connection, session: str) -> set[str]:
    """The replies of a session no screen may quote, as report and standup leave them out: one
    the person erased, or one that carries a note the person forgot or erased."""
    from tabstop.store.states import action_states

    gone = {ref for ref, state in action_states(db).items() if state.erased or not state.visible}
    if not gone:
        return set()
    rows = db.execute("SELECT ref, event_ref FROM note_rows WHERE session = ?", (session,))
    return gone | {row["event_ref"] for row in rows if row["ref"] in gone}


def event_problem_lines(db: sqlite3.Connection, session: str, cursor: int, top: int) -> list[str]:
    """The note lines of this session's replies that could not count, newer than the cursor, so
    the writer can fix them in the same session. Only problems on a reply Tabstop may show."""
    if not session:
        return []
    left_out = _left_out_replies(db, session)
    found = db.execute(
        "SELECT p.kind, p.detail, p.event_ref FROM problems p "
        "JOIN event_rows e ON e.session = p.session AND e.ref = p.event_ref "
        "WHERE p.session = ? AND p.event_ref != '' AND p.prov = 1 AND p.seq > ? AND p.seq <= ? "
        "AND e.hidden = 0 AND p.cwd IN (SELECT cwd FROM allowed_folders) "
        "AND e.cwd IN (SELECT cwd FROM allowed_folders) "
        "AND NOT EXISTS (SELECT 1 FROM problem_folders f WHERE f.problem = p.id "
        "AND f.cwd NOT IN (SELECT cwd FROM allowed_folders)) ORDER BY p.seq",
        (session, cursor, top),
    ).fetchall()
    lines = []
    for row in found:
        if row["event_ref"] in left_out or RETIRED_LINE.match(row["detail"]):
            continue
        line = textclean.clean(row["detail"], "DETAIL").replace("`", "'")
        if row["kind"] == "bad-line":
            lines.append(
                f"Tabstop could not read your note line `{line}`, so it did not count. "
                "Write it again with one of the tags now, decided or rule, then the text."
            )
        elif row["kind"] == "not-at-end":
            lines.append(
                f"Your note line `{line}` was not at the end of the reply, so it did not count. "
                "Put note lines last, after everything else."
            )
        elif row["kind"] in NO_PROJECT:
            why, fix = NO_PROJECT[row["kind"]]
            lines.append(f"Your note had no effect. {why.format(line)} {fix}")
    return lines


def note_line_short(note: Status) -> str:
    """Show a note the way a session cites it, with what it replaces."""
    replaces = f", replaces {note.target}" if note.target else ""
    text = note_text(note.text, note.session)  # as every screen shows the note
    return f"{type_word(note)} {note.ref} {text}{replaces}"


def action_lines(actions, statuses: list[Status]) -> list[str]:
    """Pass on the user's corrections, with their effect, so a forgotten closure reopens its item.

    `actions` are the (ref, action) rows in the delivery window, each delivered exactly once.
    """
    by_ref = {note.ref: note for note in statuses}
    lines = []
    for row in actions:
        note = by_ref.get(row["ref"])
        if not note:
            continue
        action = row["action"]
        if action not in ACTION_WORDS:  # an older Tabstop also recorded done and reopen
            continue
        effect = ""
        if note.target and action in ("forget", "unforget", "erase"):
            applies = "applies again" if action != "unforget" else "no longer applies"
            effect = f", {note.target} {applies}"
        text = note_text(note.text, note.session)
        lines.append(
            f"The user {ACTION_WORDS[action]} {type_word(note)} {row['ref']} {text}{effect}"
        )
    return lines
