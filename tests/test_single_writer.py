"""The single-writer rulepen question 3): the store has no per-row insert triggers for sequence
numbers or the folders
inventory, so every product write into a stamped table goes through a named writer that stamps its
rows. A static scan fails on any
other INSERT, and the batch writer checks at run time that no row it wrote has seq 0."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import ast
import re
import unittest
from pathlib import Path

from readlib import Case, new

SRC = Path(__file__).resolve().parent.parent / "src" / "tabstop"
# table -> the functions allowed to INSERT into it. A new writer is added here on purpose, after it
# stamps.
WRITERS = {
    "event_rows": {"insert_event"},  # store_event's insert, moved by the split
    "work": {"store_work"},
    "test_runs": {"_settle"},  # keep()'s insert, moved by the split
    "actions": {"record_action"},
    "note_rows": {"add_notes"},
    "sources": {
        "save_source",  # commit_batch's insert, moved into store/batch.py by the split
        "record_failure",
        "store_rejection",  # codex_store.commit's inserts, moved by the split
        "store_scan",
    },
}


def inserts():
    found = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for function in [
            n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]:
            for node in ast.walk(function):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    for table in re.findall(
                        r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+(\w+)", node.value, re.I
                    ):
                        found.append(
                            (
                                table,
                                function.name,
                                f"{path.relative_to(SRC.parent.parent)}:{node.lineno}",
                            )
                        )
    return found


class SingleWriter(Case):
    legacy = False

    @new
    def test_only_the_named_writers_insert_into_stamped_tables(self):
        offenders = [
            f"{where} {function} inserts into {table}"
            for table, function, where in inserts()
            if table in WRITERS and function not in WRITERS[table]
        ]
        self.assertEqual(offenders, [])

    @new
    def test_every_named_writer_still_exists(self):
        seen = {(table, function) for table, function, _ in inserts()}
        missing = [
            (table, function)
            for table, names in WRITERS.items()
            for function in names
            if (table, function) not in seen
        ]
        self.assertEqual(missing, [], "a named writer no longer inserts: remove it from WRITERS")

    @new
    def test_no_insert_trigger_stamps_rows(self):
        names = [
            r[0]
            for r in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name IN "
                "('event_rows', 'work', 'test_runs', 'actions') AND sql LIKE '%AFTER INSERT%'"
            )
        ]
        self.assertEqual(names, [])

    @new
    def test_every_product_write_path_stamps(self):
        self.talk("s1", "/work/alpha", "tabstop open: one")
        fake = self.sessions[0]
        fake.tool_edit()
        self.read()
        self.act(self.sql("SELECT ref FROM note_rows")[0][0], "forget")
        for table in ("event_rows", "work", "actions"):
            values = [r[0] for r in self.sql(f"SELECT seq FROM {table}")]
            self.assertTrue(
                values and all(values) and len(set(values)) == len(values),
                f"{table}: stamped, unique",
            )
        self.assertTrue(
            {r[0] for r in self.sql("SELECT cwd FROM event_rows")}
            <= {r[0] for r in self.sql("SELECT cwd FROM folders")}
        )

    @new
    def test_the_batch_writer_refuses_an_unstamped_row(self):
        stamp = self.E.store_sources.Stamp(self.db, 1)
        self.db.execute(
            "INSERT INTO event_rows (ref, session, project, root, cwd, turn, at, who, how, text, "
            "byte) VALUES ('u','s','p','/r','/w',1,'2026-11-01T10:00:00+00:00','ai','reply','x',0)"
        )  # seq stays 0
        self.db.execute("UPDATE event_rows SET seq = 0")
        with self.assertRaises(RuntimeError):
            stamp.flush()


if __name__ == "__main__":
    unittest.main()
