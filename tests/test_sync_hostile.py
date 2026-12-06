"""A crafted or damaged bundle is refused with Refused, never a traceback, and an item dated far
ahead cannot win later local actions."""

try:  # pins the local zone; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import unittest
from datetime import datetime, timedelta, timezone

from tabstop.sync import bundle, importing
from tabstop.sync.bundle import Refused
from test_sync_import_scope import action_item, bring, memory_db


def hours_ahead(hours):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(timespec="seconds")


class HostileItems(unittest.TestCase):
    def test_every_hlc_field_must_have_its_type(self):
        for bad in ([1, "a", "x"], [1, 0, 5], ["1", 0, "x"], [True, 0, "x"], [1, True, "x"]):
            with self.subTest(hlc=bad):
                item = action_item("d" + "0" * 14, "done")
                item["hlc"] = bad
                with self.assertRaises(Refused):
                    importing.check_item(item)

    def test_a_time_that_cannot_be_dated_is_refused(self):
        for at in ("9999-12-31T23:59:59-14:00", "0001-01-01T00:00:00+14:00", "not a time"):
            with self.subTest(at=at):
                item = action_item("d" + "0" * 14, "done")
                item["at"] = at
                with self.assertRaises(Refused):
                    importing.check_item(item)

    def test_an_item_dated_over_a_day_ahead_is_refused(self):
        item = action_item("d" + "0" * 14, "done")
        item["at"] = "9999-12-31T23:59:59Z"
        with self.assertRaises(Refused):
            importing.check_item(item)
        item["at"] = hours_ahead(25)
        with self.assertRaises(Refused):
            importing.check_item(item)

    def test_an_item_a_little_ahead_is_kept(self):
        item = action_item("d" + "0" * 14, "done")
        item["at"] = hours_ahead(1)
        self.assertEqual(importing.check_item(item)["at"], item["at"])

    def test_a_bad_item_never_reaches_a_traceback_in_a_whole_import(self):
        db = memory_db()
        one, two = action_item("d" + "0" * 14, "done"), action_item("d" + "0" * 14, "reopen")
        one["hlc"], two["hlc"] = [1, "a", "x"], [1, 0, "x"]
        with self.assertRaises(Refused):
            bring(db, [one, two])


class DeepJson(unittest.TestCase):
    def test_deeply_nested_json_is_refused(self):
        with self.assertRaises(Refused):
            bundle.parse(b"[" * 100000 + b"]" * 100000)
        with self.assertRaises(Refused):
            bundle.parse(b'{"a":' * 100000 + b"1" + b"}" * 100000)


if __name__ == "__main__":
    unittest.main()
