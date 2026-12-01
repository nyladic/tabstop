"""A write transaction rolls back when its COMMIT fails. Tags: see readlib."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sqlite3
import unittest

from readlib import new
from tabstop.store import transactions


class FailingCommit:
    """A connection whose COMMIT raises and leaves the transaction open, as a busy disk can."""

    def __init__(self, db):
        self.db = db
        self.rolled_back = False

    @property
    def in_transaction(self):
        return self.db.in_transaction

    def execute(self, sql, *rest):
        if sql == "COMMIT":
            raise sqlite3.OperationalError("disk I/O error")
        if sql == "ROLLBACK":
            self.rolled_back = True
        return self.db.execute(sql, *rest)


class Writing(unittest.TestCase):
    @new
    def test_a_failed_commit_rolls_back(self):
        db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE t (x)")
        wrapped = FailingCommit(db)
        with self.assertRaises(sqlite3.OperationalError), transactions.writing(wrapped):
            db.execute("INSERT INTO t VALUES (1)")
        self.assertTrue(wrapped.rolled_back)
        self.assertFalse(db.in_transaction)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM t").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
