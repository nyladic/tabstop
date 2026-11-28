"""Problems stored beside the notes (bad events, bad sources, changed refs), as findings."""

import sqlite3
from pathlib import Path

from tabstop.core.notes import RETIRED_LINE
from tabstop.core.projects import ensure_allowed
from tabstop.core.viewprojects import allowed_pairs
from tabstop.core.viewtypes import REPLY_WARNINGS, Finding
from tabstop.store.scope import scope_folders

SOURCE_TEMPLATES = {
    "rewritten": (
        "{name} was rewritten before the point already read, so it is read again from the start"
    ),
    "session-mismatch": (
        "the hook named a different session than the transcript {name}, "
        "and the file name is the identity"
    ),
}


def _only(projects: frozenset | None):
    """A SQL filter on a project column, for the wanted projects when there are some."""
    names = ",".join(repr(str(p)) for p in sorted(projects or ()))

    def only(column: str) -> str:
        return "" if projects is None else f" AND {column} IN ({names})"

    return only


# Until 2026-11-22 a note line that could not count was stored as its first 120 characters, with
# no mark. A row of exactly that length whose own message goes on past it on the same line can only
# have been stored that way, since every later version keeps the line whole up to 2,000 characters.
# Such a row is shown with the "…" a cut has now. The stored row is left as it is.
OLD_CUT = 120
OLD_CUT_SQL = (
    f"(p.kind IN ({', '.join(repr(kind) for kind in REPLY_WARNINGS)}) "
    f"AND length(p.detail) = {OLD_CUT} "
    "AND substr(p.detail, -1) != '…' AND instr(e.text, p.detail) > 0 "
    f"AND substr(e.text, instr(e.text, p.detail) + {OLD_CUT}, 1) NOT IN ('', char(10), char(13)))"
)


def _event_problems(db: sqlite3.Connection, only) -> list[Finding]:
    allowed = "(SELECT cwd FROM allowed_folders)"
    found = [
        Finding(
            row["project"],
            row["kind"],
            row["detail"] + ("…" if row["old_cut"] else ""),
            at=row["at"] if row["kind"] in REPLY_WARNINGS else "",
        )
        for row in db.execute(
            f"SELECT p.kind, p.detail, p.at, e.project AS project, {OLD_CUT_SQL} AS old_cut "
            "FROM problems p "
            "JOIN event_rows e ON e.session = p.session AND e.ref = p.event_ref "
            f"WHERE p.event_ref != '' AND p.prov = 1 AND e.hidden = 0 AND p.cwd IN {allowed} "
            f"AND e.cwd IN {allowed}{only('e.project')} "
            "AND NOT EXISTS (SELECT 1 FROM problem_folders f WHERE f.problem = p.id "
            f"AND f.cwd NOT IN {allowed}) ORDER BY p.at, p.detail"
        )
    ]
    return [
        f for f in found if not RETIRED_LINE.match(f.detail)
    ]  # a retired tag is never asked for


def _source_detail(row: sqlite3.Row) -> str | None:
    """The line for a problem about a whole transcript, or None when it does not count."""
    name = Path(row["src_path"]).name
    if row["kind"] != "unreadable":
        template = SOURCE_TEMPLATES.get(row["kind"], "Tabstop found a problem while reading {name}")
        return template.format(name=name)
    if not row["session"].startswith("codex:"):
        return f"{name} could not be read"
    # A Codex rollout's file name says nothing; its session ID does.
    from tabstop.ingest import codex

    outcome = codex.outcome(row["error"], False, 0, 0)
    if outcome not in ("unsupported", "unreadable"):
        return None
    which = row["session"].rsplit(":", 1)[1][:8]
    return f"Codex session {which} " + (
        "is not supported by this Tabstop" if outcome == "unsupported" else "could not be read"
    )


def _source_problems(db: sqlite3.Connection, only) -> list[Finding]:
    """Problems with no event: the project is the one the source was read for.

    One prints only when every folder recorded for it is allowed and its exact source is still
    stored; an unreadable one only while the source still has the error.
    """
    findings = []
    allowed = "(SELECT cwd FROM allowed_folders)"
    for row in db.execute(
        "SELECT p.id, p.kind, p.detail, p.at, p.src_path, s.project AS project, "
        "s.session AS session, s.error AS error FROM problems p "
        "JOIN sources s ON s.path = p.src_path AND s.session = p.session "
        f"WHERE p.event_ref = '' AND p.prov = 1 AND s.project != ''{only('s.project')} "
        "AND EXISTS (SELECT 1 FROM problem_folders f WHERE f.problem = p.id) "
        "AND NOT EXISTS (SELECT 1 FROM problem_folders f WHERE f.problem = p.id "
        f"AND f.cwd NOT IN {allowed}) "
        "AND (p.kind != 'unreadable' OR p.detail = s.path || '|' || s.error) "
        "ORDER BY p.at, p.detail"
    ):
        detail = _source_detail(row)
        if detail is not None:
            findings.append(Finding(row["project"], row["kind"], detail))
    return findings


def _changed_refs(db: sqlite3.Connection, projects: frozenset | None, only) -> list[dict]:
    """Refs whose message has different text in two sessions."""
    if projects is not None:
        # Only refs some wanted project wrote, by that project's index; a repeated message needs two
        # texts, so the global repeat count is implied.
        return [
            row
            for row in db.execute(
                "SELECT ref, MIN(project) AS project FROM events WHERE text != '' "
                "AND cwd IN (SELECT cwd FROM allowed_folders) AND ref IN "
                f"(SELECT ref FROM event_rows WHERE project != ''{only('project')}) "
                "GROUP BY ref HAVING COUNT(DISTINCT text) > 1 ORDER BY ref"
            )
            if row["project"] in projects
        ]
    # Every authorized pair's messages, by index seek: an excluded folder's rows are never visited.
    texts: dict[str, set] = {}
    owner: dict[str, str] = {}
    for project, cwd in allowed_pairs(db):
        for ref, text in db.execute(
            "SELECT ref, text FROM event_rows INDEXED BY events_first_seen "
            "WHERE hidden = 0 AND project = ? AND cwd = ? AND text != ''",
            (project, cwd),
        ):
            texts.setdefault(ref, set()).add(text)
            owner[ref] = min(owner.get(ref, project), project)
    return [{"ref": ref, "project": owner[ref]} for ref in sorted(texts) if len(texts[ref]) > 1]


def stored_findings(
    db: sqlite3.Connection, allowed: frozenset | None = None, projects: frozenset | None = None
) -> list[Finding]:
    """Collect what reading found, and what can only be seen by comparing records now.

    Every line is authorized by the provenance stored with it: an event-level problem by its event's
    folder, a source-level one by every folder recorded for it, a repeated message by its unhidden
    authorized copies only. A problem without provenance, and a lost event, never show.
    """
    if allowed is None:
        ensure_allowed(db, scope_folders(db))
    only = _only(projects)
    findings = _event_problems(db, only) + _source_problems(db, only)
    for row in _changed_refs(db, projects, only):
        text = f"{row['ref']} has different text in two sessions"
        findings.append(Finding(row["project"], "changed-text", text))
    return findings
