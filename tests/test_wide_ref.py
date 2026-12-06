"""Note IDs are a letter and 14 hex. An older 8-hex ID written in a note still replaces the right
note, a short ID that fits two notes replaces nothing, and a schema 15 store keeps every note and
ID when it moves to 16. Tags: see readlib."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import hashlib
import re
import unittest

from readlib import Case, new
from tabstop.store.schema import SCHEMA_VERSION as CURRENT_SCHEMA

WIDE = re.compile(r"[sdorxqiw][0-9a-f]{14}")


def digest(event_ref, index=0):
    return hashlib.sha1(f"{event_ref}\0{index}".encode()).hexdigest()


@new
class WideRef(Case):
    legacy = False

    def test_a_new_ref_has_the_new_width(self):
        ref = self.ref("decided", "uuid-1")
        self.assertRegex(ref, WIDE)
        self.assertEqual(ref, "d" + digest("uuid-1")[:14])

    def test_the_same_event_always_gives_the_same_ref(self):
        self.assertEqual(self.ref("rule", "u-7", 2), self.ref("rule", "u-7", 2))
        self.assertNotEqual(self.ref("rule", "u-7", 2), self.ref("rule", "u-7", 3))
        self.talk("s1", "/work/alpha", "tabstop decided: first choice", uuids=["u-1"])
        self.read()
        stored = self.sql("SELECT ref FROM note_rows")[0][0]
        self.assertEqual(stored, self.ref("decided", "u-1"))
        self.read()  # reading again changes nothing
        self.assertEqual(self.sql("SELECT ref FROM note_rows")[0][0], stored)

    def test_an_old_eight_hex_was_replaces_the_right_note(self):
        self.talk(
            "s1",
            "/work/alpha",
            "tabstop decided: use sqlite",
            "tabstop decided: use tabs",
            uuids=["u-1", "u-2"],
        )
        old = self.ref("decided", "u-1")[:9]
        self.assertEqual(len(old), 9)
        self.talk("s2", "/work/alpha", f"tabstop decided: use postgres, was: {old}", uuids=["u-3"])
        self.read()
        statuses = self.statuses()
        self.assertEqual(statuses[self.ref("decided", "u-1")].status, "replaced")
        self.assertEqual(statuses[self.ref("decided", "u-2")].status, "standing")
        self.assertNotIn("unknown-target", self.kinds())

    def test_an_ambiguous_old_prefix_is_a_problem_and_replaces_nothing(self):
        self.late_note("s1", "/work/alpha", "d12345678aaaaaa", "one")
        self.late_note("s2", "/work/alpha", "d12345678bbbbbb", "two")
        self.late_note("s3", "/work/alpha", "d9999999911111", "new", target="d12345678")
        statuses = self.statuses()
        self.assertIn("colliding-ref", self.kinds())
        self.assertEqual(statuses["d12345678aaaaaa"].status, "standing")
        self.assertEqual(statuses["d12345678bbbbbb"].status, "standing")

    def test_migration_from_schema_15_keeps_every_note_and_ref_resolvable(self):
        self.talk(
            "s1",
            "/work/alpha",
            "tabstop decided: use sqlite\ntabstop rule: never push",
            uuids=["u-1"],
        )
        self.talk(
            "s2",
            "/work/alpha",
            "tabstop decided: use postgres, was: " + self.ref("decided", "u-1"),
            uuids=["u-2"],
        )
        self.read()
        refs = sorted(r[0] for r in self.sql("SELECT ref FROM note_rows"))
        self.act(self.ref("rule", "u-1", 1), "forget")
        # the store as schema 15 left it: every ref 9 characters, the same columns
        self.db.execute("UPDATE note_rows SET ref = substr(ref, 1, 9)")
        self.db.execute("UPDATE actions SET ref = substr(ref, 1, 9)")
        self.db.execute("UPDATE note_rows SET target = substr(target, 1, 9)")
        self.db.execute("PRAGMA user_version = 15")
        self.db.close()
        self.db = self.E.store_connection.connect(self.db_path)
        self.assertEqual(self.db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA)
        self.assertEqual(sorted(r[0] for r in self.sql("SELECT ref FROM note_rows")), refs)
        self.assertEqual(self.sql("SELECT ref FROM actions")[0][0], self.ref("rule", "u-1", 1))
        statuses = self.statuses()
        self.assertEqual(statuses[self.ref("decided", "u-1")].status, "replaced")
        self.assertEqual(statuses[self.ref("rule", "u-1", 1)].status, "forgotten")
        # a typed old ID still names its note
        from tabstop.store import refs

        self.assertEqual(
            refs.resolve_ref(self.db, self.ref("decided", "u-2")[:9]), self.ref("decided", "u-2")
        )

    def test_a_note_ref_is_never_cut_for_display(self):
        from tabstop.store import refs

        ref = "d" + digest("u-1")[:14]
        self.assertEqual(refs.short_ref(ref), ref)
        self.assertEqual(refs.short_ref("0123456789abcdef-0123"), "01234567")


if __name__ == "__main__":
    unittest.main()
