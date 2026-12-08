"""The one ISO time reader reads a fraction of any length and a trailing Z on every Python."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import unittest
from datetime import datetime, timezone

from tabstop.core import isotime


class TheReaderIsTheSameOnEveryPython(unittest.TestCase):
    def test_a_fraction_of_any_length_reads_as_microseconds(self):
        for text, micro in (("2026-12-06T10:00:00.5Z", 500000), ("10:00:00.12Z", 120000)):
            stamp = text if "T" in text else "2026-12-06T" + text
            self.assertEqual(isotime.parse(stamp).microsecond, micro, text)
        self.assertEqual(isotime.parse("2026-12-06T10:00:00.1234567+00:00").microsecond, 123456)

    def test_z_and_an_offset_and_a_missing_zone_keep_their_meaning(self):
        self.assertEqual(
            isotime.parse("2026-12-06T10:00:00Z"), datetime(2026, 12, 6, 10, tzinfo=timezone.utc)
        )
        self.assertEqual(
            isotime.parse("2026-12-06T21:50:24.498465+05:30").isoformat(),
            "2026-12-06T21:50:24.498465+05:30",
        )
        self.assertIsNone(isotime.parse("2026-12-06T10:00:00").tzinfo)

    def test_text_that_is_not_a_time_is_a_value_error(self):
        with self.assertRaises(ValueError):
            isotime.parse("not a time")


class EveryOtherReaderOfATimeUsesIt(unittest.TestCase):
    def test_a_transcript_time_with_a_short_fraction_is_read(self):
        from tabstop.core import viewtypes

        got = viewtypes.parse_time("2026-12-06T10:00:00.5Z")
        self.assertIsNotNone(got)
        self.assertEqual(got.microsecond, 500000)

    def test_a_test_run_time_with_a_z_is_put_in_utc(self):
        from tabstop.core import testruns

        self.assertEqual(testruns.utc("2026-12-06T10:00:00.5Z"), "2026-12-06T10:00:00")

    def test_a_commit_listing_bound_with_a_z_is_read(self):
        import subprocess
        import tempfile

        from tabstop.render import git

        with tempfile.TemporaryDirectory() as folder:
            subprocess.run(["git", "init", "-q", folder], check=True)
            self.assertEqual(
                git.commit_rows(folder, "2026-01-01T00:00:00Z", "2026-12-06T10:00:00.5Z"), []
            )


if __name__ == "__main__":
    unittest.main()
