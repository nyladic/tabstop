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


class OneDefinitionOfATimeFromTranscriptToBundle(unittest.TestCase):
    """A time a transcript gives must survive the export and the import exactly: the reader of the
    transcript, the export's clock (items.millis) and the import's check (importing._dated) are the
    one isotime reader, so none of them takes a form another refuses."""

    FORMS = (
        "20261206T100000.5Z",
        "20261206T100000Z",
        "2026-12-06T10:00:00,5Z",
        "2026-W49-7T10:00:00.5+00:00",
        "2026W497T100000.5Z",
        "2026-12-06 10:00:00.1234567Z",
    )

    def test_every_form_a_transcript_reads_is_exported_exactly_and_imported(self):
        from tabstop.core import viewtypes
        from tabstop.sync import importing, items

        for text in self.FORMS:
            with self.subTest(text):
                read = viewtypes.parse_time(text)
                self.assertIsNotNone(read)
                self.assertEqual(read, isotime.parse(text).replace(tzinfo=timezone.utc))
                self.assertEqual(items.millis(text), int(read.timestamp() * 1000))
                self.assertGreater(items.millis(text), 0)
                self.assertEqual(importing._dated(text), text)

    def test_a_year_before_1000_keeps_its_four_digits(self):
        self.assertEqual(isotime.parse("0999-06-01T12:00:00Z").year, 999)
        self.assertEqual(isotime.parse("09990601T120000Z").year, 999)

    def test_the_forms_read_the_same_whichever_python_runs_them(self):
        self.assertEqual(
            isotime.parse("20261206T100000.5Z"),
            datetime(2026, 12, 6, 10, 0, 0, 500000, timezone.utc),
        )
        self.assertEqual(
            isotime.parse("2026-12-06T10:00:00,5Z"), isotime.parse("2026-12-06T10:00:00.5Z")
        )
        self.assertEqual(
            isotime.parse("2026-W49-7T10:00:00Z"), isotime.parse("2026-12-06T10:00:00Z")
        )

    def test_no_second_reader_of_a_time_is_in_the_source(self):
        import re
        from pathlib import Path

        source = Path(__file__).resolve().parent.parent / "src"
        for path in source.rglob("*.py"):
            if path.name == "isotime.py":
                continue
            found = re.search(
                r"datetime\.fromisoformat\(|\.strptime\(|\bdate\.fromisoformat\(", path.read_text()
            )
            self.assertIsNone(found, f"{path} reads a time itself, use core.isotime")

    def test_a_typed_date_is_read_the_same_on_every_python(self):
        from tabstop.cli.commands.agents import parse_since

        now = datetime(2026, 12, 9, 12, 0).astimezone()
        for word in ("20261206", "2026-W49-7", "2026-12-6", "2026-12-06T10:00", " 2026-12-06"):
            with self.subTest(word=word), self.assertRaises(SystemExit):
                parse_since(word, now)
        self.assertEqual(parse_since("2026-12-06", now)[1], "2026-12-06")
