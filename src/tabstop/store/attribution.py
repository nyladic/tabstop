"""Ordered attribution, legacy associations and relation ownership for the schema 18 store."""

import sqlite3


def legacy_notes(db: sqlite3.Connection, rows: list[sqlite3.Row]) -> None:
    """File unerased rows using the old rules, inside the caller's write transaction.

    Keep the original named field and diagnostics. In particular, an unresolved name has no
    association even though the old renderer groups its diagnostic under the writer's project.
    """
    from tabstop.core.projects import ensure_allowed
    from tabstop.core.viewnotes import file_notes, note_key
    from tabstop.core.viewprojects import display_names, first_seen, project_table_all

    from .scope import scope_folders

    if not rows:
        return
    roots, colliding, shut = project_table_all(db)
    first = (
        first_seen(db, ensure_allowed(db, scope_folders(db)))
        if any(row["named"] for row in rows)
        else {}
    )
    _, destinations, unresolved = file_notes(
        db, rows, roots, display_names(roots), colliding, [], shut, first
    )
    for row in rows:
        key = note_key(row)
        inserted = db.execute(
            "INSERT OR IGNORE INTO note_attribution "
            "(session, event_ref, position, state, cross_project) VALUES (?, ?, ?, 'legacy', 0)",
            key,
        )
        if not inserted.rowcount:  # a reread must not overwrite accepted attribution
            continue
        project = destinations.get(key)
        if project and key not in unresolved:
            db.execute(
                "INSERT INTO note_projects (session, event_ref, position, project, provenance) "
                "VALUES (?, ?, ?, ?, 'legacy')",
                (*key, project),
            )


def ownership_triggers(db: sqlite3.Connection) -> None:
    """Enforce the declared foreign keys even on connections with foreign_keys disabled.

    Explicit deletes also cover the existing generic purge and rebuild writers. Ownership uses
    the full note key, never the display ref, which can collide.
    """
    columns = ("session", "event_ref", "position")
    for child, parent in (
        ("note_attribution", "note_rows"),
        ("note_projects", "note_attribution"),
        ("note_turns", "note_rows"),
    ):
        new = " AND ".join(f"{column} = NEW.{column}" for column in columns)
        old = " AND ".join(f"{column} = OLD.{column}" for column in columns)
        changed = " OR ".join(f"NEW.{column} != OLD.{column}" for column in columns)
        for operation in ("INSERT", "UPDATE"):
            db.execute(
                f"CREATE TRIGGER IF NOT EXISTS {child}_owner_{operation.lower()} "
                f"BEFORE {operation} ON {child} "
                f"WHEN NOT EXISTS (SELECT 1 FROM {parent} WHERE {new}) "
                "BEGIN SELECT RAISE(ABORT, 'Missing note owner'); END"
            )
        db.execute(
            f"CREATE TRIGGER IF NOT EXISTS {child}_owner_delete BEFORE DELETE ON {parent} "
            f"BEGIN DELETE FROM {child} WHERE {old}; END"
        )
        db.execute(
            f"CREATE TRIGGER IF NOT EXISTS {child}_owner_key "
            f"BEFORE UPDATE OF session, event_ref, position "
            f"ON {parent} WHEN ({changed}) AND EXISTS (SELECT 1 FROM {child} WHERE {old}) "
            "BEGIN SELECT RAISE(ABORT, 'Cannot change a note owner'); END"
        )


def remove_message(db: sqlite3.Connection, event_ref: str) -> None:
    """Remove an erased message's associations and mappings before its note fields are blanked."""
    keep_tombstones(db, event_ref)
    for table in ("note_projects", "note_attribution", "note_turns"):
        db.execute(
            f"DELETE FROM {table} WHERE (session, event_ref, position) IN "
            "(SELECT session, event_ref, position FROM note_rows WHERE ref = ? OR event_ref = ?)",
            (event_ref, event_ref),
        )


MOVED = "moved/"  # in erased_notes, a project a note has left, which an erase must still reach


def remember_projects(db: sqlite3.Connection, key: tuple, mark: str = MOVED) -> None:
    """Keep the ID of one note for each project it is filed under now, before that changes. A
    project's earlier export may hold the note, so a later erase leaves in that export too."""
    from tabstop.sync.items import millis, note_key

    for row in db.execute(
        "SELECT n.ref, n.at, p.project FROM note_rows n JOIN note_projects p "
        "USING (session, event_ref, position) "
        "WHERE n.session = ? AND n.event_ref = ? AND n.position = ? AND p.project != n.project",
        key,
    ).fetchall():
        source = db.execute(
            "SELECT tool FROM sources WHERE session = ? LIMIT 1", key[:1]
        ).fetchone()
        db.execute(
            "INSERT OR IGNORE INTO erased_notes VALUES (?, ?, ?, ?, ?, ?, '', ?, ?)",
            (
                f"{mark}{note_key(key[1], key[2])}#{row['project']}",
                row["ref"],
                key[1],
                key[2],
                row["project"],
                millis(row["at"]),
                source["tool"] if source else "unknown",
                key[0],
            ),
        )


def keep_tombstones(db: sqlite3.Connection, event_ref: str) -> None:
    """The erase of a message's notes leaves in the export of every project they were ever filed
    under. Only IDs are kept."""
    for row in db.execute(
        "SELECT session, event_ref, position FROM note_rows WHERE ref = ? OR event_ref = ?",
        (event_ref, event_ref),
    ).fetchall():
        remember_projects(db, tuple(row), mark="")
        db.execute(
            "UPDATE OR IGNORE erased_notes SET key = substr(key, ?) "
            "WHERE event_ref = ? AND position = ? AND key LIKE ?",
            (len(MOVED) + 1, row["event_ref"], row["position"], MOVED + "%"),
        )


def settle(db: sqlite3.Connection, session: str, event_ref: str, turn: int, start: str) -> None:
    """Attribute new notes after all settled evidence has been stored, in the same transaction.

    Only the batch's new events reach here. Migrated notes and existing mappings are immutable
    during an ordinary read. The note's text, ID, original project and state remain untouched.
    """
    from . import resolution
    from .ingest import record_problem

    aliases = resolution.aliases(db)
    authorized = set(resolution.visible_paths(db).values())
    paths = {
        row[0]
        for row in db.execute(
            "SELECT DISTINCT project FROM turn_evidence WHERE session = ? AND turn = ?",
            (session, turn),
        )
    } & authorized
    db.execute(
        "DELETE FROM problems WHERE session = ? AND event_ref = ? "
        "AND kind IN ('tag-unknown', 'tag-ambiguous', 'no-project')",
        (session, event_ref),
    )  # what an earlier filing said no longer holds
    for row in db.execute(
        "SELECT n.* FROM note_rows n JOIN note_turns t USING (session, event_ref, position) "
        "WHERE n.session = ? AND n.event_ref = ? AND t.turn = ?",
        (session, event_ref, turn),
    ).fetchall():
        # the folder the line itself ran in stands in for a start folder that is not known
        begun = start if start in authorized else row["project"]
        projects, provenance, problem = choose(row["named"], aliases, authorized, paths, begun)
        key = (session, event_ref, row["position"])
        remember_projects(db, key)
        db.execute(
            "DELETE FROM note_projects WHERE session = ? AND event_ref = ? AND position = ?", key
        )
        db.execute(
            "UPDATE note_attribution SET state = ?, cross_project = ? "
            "WHERE session = ? AND event_ref = ? AND position = ?",
            ("resolved" if projects else "unresolved", int(len(projects) > 1), *key),
        )
        db.executemany(
            "INSERT INTO note_projects VALUES (?, ?, ?, ?, ?)",
            [(*key, project, provenance) for project in sorted(projects)],
        )
        if problem:
            record_problem(db, session, *problem, row["at"], event_ref)


def settle_known(db: sqlite3.Connection) -> None:
    """File again the notes that named a project Tabstop did not know yet and now does, as when a
    first read meets one project's conversations before another's."""
    waiting = db.execute(
        "SELECT DISTINCT n.session, n.event_ref, n.named, t.turn, a.start_project "
        "FROM note_attribution f JOIN note_rows n USING (session, event_ref, position) "
        "JOIN note_turns t USING (session, event_ref, position) "
        "JOIN attribution_turns a ON a.session = t.session AND a.turn = t.turn "
        "WHERE f.state = 'unresolved' AND n.named NOT IN ('', '[')"
    ).fetchall()
    if not waiting:
        return
    from . import resolution

    aliases = resolution.aliases(db)
    authorized = set(resolution.visible_paths(db).values())
    for row in waiting:
        if choose(row["named"], aliases, authorized, set(), "")[0]:
            settle(db, row["session"], row["event_ref"], row["turn"], row["start_project"])


def choose(
    named: str, aliases: dict[str, set[str]], authorized: set[str], paths: set[str], start: str
) -> tuple[set[str], str, tuple[str, str] | None]:
    """Apply rules two through six. A failed explicit name never falls through."""
    if named == "[":  # the parser already reported this recoverable malformed line
        return set(), "", None
    if named:
        projects = set()
        for name in named.split(","):
            matches = {name} if name in authorized else aliases.get(name.casefold(), set())
            if len(matches) != 1:
                return set(), "", ("tag-ambiguous" if matches else "tag-unknown", name)
            projects.update(matches)
        return projects, "tag", None
    if paths:
        return paths, "path", None
    if start in authorized:
        return {start}, "start_folder", None
    return set(), "", ("no-project", "no project could be determined")


def associations(db: sqlite3.Connection, key: tuple) -> tuple[str, list[tuple[str, str]], int]:
    """Read one note's retained destinations. Peer notes have no owned attribution row."""
    row = db.execute(
        "SELECT state, cross_project FROM note_attribution "
        "WHERE session = ? AND event_ref = ? AND position = ?",
        key,
    ).fetchone()
    if row is None:
        return "", [], 0
    projects = [
        tuple(p)
        for p in db.execute(
            "SELECT project, provenance FROM note_projects "
            "WHERE session = ? AND event_ref = ? AND position = ? ORDER BY project",
            key,
        )
    ]
    return row["state"], projects, row["cross_project"]
