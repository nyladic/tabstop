"""Where `check` and a project's test line are blind: subagent edits, which `proof` never counts."""

NOTE = ", not counting subagent edits"
SINCE = {"ok": "run_at", "failed": "run_at", "stale": "passed_at"}


def disclose(db, project: str, found) -> str:
    """The note to add to a project's test line: a successful subagent edit of the project is later
    than the result the line rests on, or the line rests on no result at all.
    """
    reference = getattr(found, SINCE.get(found.state, ""), None) if found.state in SINCE else None
    later = " AND julianday(e.at) > julianday(?)" if reference else ""
    row = db.execute(
        "SELECT 1 FROM agent_edits e JOIN agent_runs r ON r.run_id = e.run_id WHERE "
        "r.kind = 'subagent' AND r.hidden = 0 AND r.project = ? AND e.result_state = 'ok' "
        "AND e.outside = 0 "
        f"AND r.cwd IN (SELECT cwd FROM allowed_folders){later} LIMIT 1",
        (project, reference) if reference else (project,),
    ).fetchone()
    return NOTE if row else ""
