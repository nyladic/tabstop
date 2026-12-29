"""One fact, one function: the test verdicts every screen reads.

No other module computes a test verdict. The hooks import this module through `proof`, so it loads
nothing heavy at the top.

A verdict rests on the runs of one project, or one folder window of it. The newest run with a
result decides, runs at the same instant decide together and fail if one fails, and a run with no
result (unclear) says nothing. Only a later pass clears a failure. Runs are ordered by their start
time, then session, then call byte, and a run belongs to the day window it started in. The rule is
the same for the tests line and for Blocked, and it is by project and folder, never by command, so
many narrow test commands still give one verdict.
"""

import sqlite3

from tabstop.core import jsontext

PASSED = ("passed", "output says passed")
FAILED = ("failed", "output says failed")
ALLOWED = "cwd IN (SELECT cwd FROM allowed_folders)"


def visible(alias: str = "") -> str:
    """The one rule for a stored run or edit a screen may rest on: not hidden, and in a folder
    that may be read. An erased one is deleted, so no query finds it."""
    return f"{alias}hidden = 0 AND {alias}{ALLOWED}"


HIDDEN = f"project = ? AND {visible()}"

# ---------------------------------------------------------------------------------- test verdicts


def names_of(rows) -> list[str]:
    """The failing test names of a set of runs, in order and without repeats."""
    found: dict[str, None] = {}
    for row in rows:
        found.update(dict.fromkeys(jsontext.loads(row["failed_tests"] or "[]")))
    return list(found)


def tied_runs(
    db: sqlite3.Connection, project: str, results: tuple, window: tuple[int, int] | None = None
) -> dict | None:
    """The newest runs of a project with one of these results, all that share the newest instant.

    Ties across sessions stay together: a pass in one session and a failure in another at the same
    instant are one set, which fails. With results PASSED and FAILED this is the project's verdict.
    """
    marks = ",".join("?" * len(results))
    newest = []
    for result in results:  # one seek each, so runs with no verdict are never walked past
        found = db.execute(
            f"SELECT julianday(at) AS jd FROM test_runs WHERE {HIDDEN} AND result = ? "
            "AND julianday(at) IS NOT NULL ORDER BY julianday(at) DESC LIMIT 1",
            (project, result),
        ).fetchone()
        if found:
            newest.append(found["jd"])
    if not newest:
        return None
    jd = max(newest)
    rows = db.execute(
        "SELECT strftime('%Y-%m-%dT%H:%M:%SZ', at) AS iso, ref, result, seq, changed_seq, "
        "failed_tests "
        f"FROM test_runs WHERE {HIDDEN} AND result IN ({marks}) AND julianday(at) = ? "
        "ORDER BY at, id",
        (project, *results, jd),
    ).fetchall()
    low, high = window or (0, 0)
    return {
        "jd": jd,
        "at": rows[0]["iso"],
        "failed": any(r["result"] in FAILED for r in rows),
        "names": names_of(rows),
        "moved": any(low < max(r["seq"], r["changed_seq"]) <= high for r in rows),
        "results": results,
        "refs": [r["ref"] for r in rows],
    }
