"""Append gate evidence without changing the identity of a project or branch."""

from datetime import datetime

from .transactions import writing

GATES = (
    "contract",
    "red",
    "green",
    "review",
    "risk",
    "localci",
    "stanch",
    "ci",
    "merged",
    "released",
)
STATES = ("waiting", "running", "pass", "fail", "skipped")
NO_SKIP = "risk"  # a risk check cannot be skipped


def states_for(gate: str) -> tuple[str, ...]:
    return STATES[:-1] if gate == NO_SKIP else STATES


def record(
    db,
    project: str,
    root: str,
    branch: str,
    gate: str,
    state: str,
    sha: str,
    link: str,
    note: str,
    now: datetime,
) -> int:
    """Record evidence inside the caller's authorized write transaction."""
    with writing(db):
        if root:
            db.execute(
                "INSERT OR IGNORE INTO project_paths (path, project) VALUES (?, ?)",
                (root, project),
            )
        row = db.execute(
            "INSERT INTO gate_events (project, branch, gate, state, sha, link, note, at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (project, branch, gate, state, sha, link, note, now.isoformat()),
        )
        assert row.lastrowid is not None
        return row.lastrowid


def events(db):
    """Event order is independent of wall clock order, including equal timestamps."""
    return db.execute("SELECT * FROM gate_events ORDER BY id").fetchall()
