"""The one ISO time reader owns one grammar, the same on every Python."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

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


class OneGrammarOnEveryPython(unittest.TestCase):
    """One table, run on whatever Python runs the suite, so the CI matrix proves every version
    reads and refuses the same texts."""

    UTC = timezone.utc
    ACCEPT = (
        ("2026-12-06T10:00:00", datetime(2026, 12, 6, 10)),
        ("2026-12-06T10:00:00Z", datetime(2026, 12, 6, 10, tzinfo=UTC)),
        ("2026-12-06T10:00:00.5Z", datetime(2026, 12, 6, 10, 0, 0, 500000, UTC)),
        ("2026-12-06T10:00:00.123Z", datetime(2026, 12, 6, 10, 0, 0, 123000, UTC)),
        ("2026-12-06T10:00:00.123456", datetime(2026, 12, 6, 10, 0, 0, 123456)),
        ("2026-12-06T10:00:00.1234567+00:00", datetime(2026, 12, 6, 10, 0, 0, 123456, UTC)),
        ("2026-12-06T10:00:00+00:00", datetime(2026, 12, 6, 10, tzinfo=UTC)),
        (
            "2026-12-06T21:50:24.498465+05:30",
            datetime(2026, 12, 6, 21, 50, 24, 498465, timezone(timedelta(hours=5, minutes=30))),
        ),
        (
            "2026-12-06T10:00:00-08:00",
            datetime(2026, 12, 6, 10, tzinfo=timezone(-timedelta(hours=8))),
        ),
        ("0999-06-01T12:00:00Z", datetime(999, 6, 1, 12, tzinfo=UTC)),
    )
    REFUSE = (
        "20261206T1000Z",
        "20261206T100000Z",
        "20261206T100000.5Z",
        "2026-W49-7T10:00Z",
        "2026-W49-7T10:00:00Z",
        "2026W497T100000Z",
        "2026-12-06T10:00:00+0000",
        "2026-12-06T10:00:00+00",
        "2026-12-06T10:00Z",
        "2026-12-06T10:00",
        "2026-12-06T10",
        "2026-12-06",
        "2026-12-06 10:00:00Z",
        "2026-12-06t10:00:00z",
        "2026-12-06T10:00:00,5Z",
        "2026-12-06T10:00:00.Z",
        "2026-12-06T100000Z",
        "2026-12-06T10:00:00ZZ",
        "2026-12-06T10:00:00Z\n",
        " 2026-12-06T10:00:00Z",
        "2026-13-06T10:00:00Z",
        "2026-02-30T10:00:00Z",
        "2026-12-06T24:00:00Z",
        "2026-12-06T10:60:00Z",
        "2026-12-06T10:00:60Z",
        "2026-12-06T10:00:00+24:00",
        "2026-12-06T10:00:00+05:60",
        "\u0662\u0660\u0662\u0666-12-06T10:00:00Z",
        "10:00:00.5Z",
        "not a time",
        "",
    )

    def test_every_accepted_form_has_its_exact_value(self):
        for text, want in self.ACCEPT:
            with self.subTest(text):
                got = isotime.parse(text)
                self.assertEqual(got, want)
                self.assertEqual(got.isoformat(), want.isoformat())

    def test_every_other_form_is_refused_on_every_python(self):
        for text in self.REFUSE:
            with self.subTest(text), self.assertRaises(ValueError):
                isotime.parse(text)

    def test_the_three_forms_of_the_finding_are_refused_everywhere(self):
        for text in ("20261206T1000Z", "2026-W49-7T10:00Z", "2026-12-06T10:00:00+0000"):
            with self.subTest(text), self.assertRaises(ValueError):
                isotime.parse(text)

    def test_a_date_is_only_year_month_day(self):
        self.assertEqual(isotime.parse_date("2026-12-06"), date(2026, 12, 6))
        for text in (
            "20261206",
            "2026-W49-7",
            "2026-12-6",
            "2026-12-06T10:00",
            " 2026-12-06",
            "2026-12-06\n",
            "2026-02-30",
            "\u0662\u0660\u0662\u0666-12-06",
        ):
            with self.subTest(text), self.assertRaises(ValueError):
                isotime.parse_date(text)

    def test_every_accepted_form_survives_export_then_import_exactly(self):
        from tabstop.core import viewtypes
        from tabstop.sync import importing, items

        for text, want in self.ACCEPT:
            if want.year < 1970:  # the import refuses a time before the epoch, by its own rule
                continue
            with self.subTest(text):
                read = viewtypes.parse_time(text)
                self.assertIsNotNone(read)
                self.assertEqual(read, want if want.tzinfo else want.replace(tzinfo=self.UTC))
                self.assertEqual(items.millis(text), int(read.timestamp() * 1000))
                self.assertEqual(importing._dated(text), text)

    def test_no_source_file_calls_fromisoformat(self):
        source = Path(__file__).resolve().parent.parent / "src"
        for path in source.rglob("*.py"):
            self.assertNotIn("fromisoformat(", path.read_text(), f"{path} parses time itself")
            self.assertNotIn(".strptime(", path.read_text(), f"{path} parses time itself")

    def test_a_typed_date_is_read_the_same_on_every_python(self):
        from tabstop.cli.commands.agents import parse_since

        now = datetime(2026, 12, 9, 12, 0).astimezone()
        for word in ("20261206", "2026-W49-7", "2026-12-6", "2026-12-06T10:00", " 2026-12-06"):
            with self.subTest(word=word), self.assertRaises(SystemExit):
                parse_since(word, now)
        self.assertEqual(parse_since("2026-12-06", now)[1], "2026-12-06")


if __name__ == "__main__":
    unittest.main()
