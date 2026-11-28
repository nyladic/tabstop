"""Escapes and boundaries in the secret masker. Each case gives the exact text the masker must
return. Secrets are built from parts at run time, and the backslash is BS, so no scanner and no
hygiene check reads a literal credential here."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tabstop.core import secrets

BS = chr(92)
V = "example" + "value" + "4821"
W = "second" + "value" + "7733"
R = secrets.REDACTED


class BackslashBeforeKey(unittest.TestCase):
    # Item 21. A backslash then t, n or r is an escape only when a key follows it.
    def test_a_key_after_a_backslash_is_masked(self):
        self.assertEqual(secrets.mask(BS + "token=" + V), BS + "token=" + R)
        self.assertEqual(secrets.mask("path " + BS + "token=" + V), "path " + BS + "token=" + R)

    def test_repeated_and_mixed_after_a_backslash(self):
        got = secrets.mask(BS + "token=" + V + " " + BS + "token=" + W + " password=" + V)
        self.assertEqual(got, BS + "token=" + R + " " + BS + "token=" + R + " password=" + R)

    def test_an_escape_before_a_key_still_reads_the_key(self):
        self.assertEqual(secrets.mask("a=1" + BS + "ntoken=" + V), "a=1" + BS + "ntoken=" + R)
        self.assertEqual(secrets.mask("a=1" + BS + "tpassword=" + V), "a=1" + BS + "tpassword=" + R)

    def test_lookalikes_after_a_backslash_stay(self):
        for text in (
            "C:" + BS + "new" + BS + "token.txt",
            "C:" + BS + "new" + BS + "folder" + BS + "notes=3",
            BS + "tokens=3",
            BS + "name=" + V,
            BS + "token_count=3",
        ):
            with self.subTest(text=text):
                self.assertEqual(secrets.mask(text), text)


class BearerKeyName(unittest.TestCase):
    # Item 22. A key name where the payload should be hides its own value too.
    def test_a_key_after_bearer_in_a_header(self):
        self.assertEqual(
            secrets.mask("Authorization: Bearer X-Api-Key: " + V),
            "Authorization: Bearer " + R + ": " + R,
        )

    def test_a_key_after_bearer_on_its_own(self):
        self.assertEqual(secrets.mask("Bearer X-Api-Key: " + V), "Bearer X-Api-Key: " + R)

    def test_a_plain_bearer_is_unchanged_in_shape(self):
        self.assertEqual(secrets.mask("Authorization: Bearer " + V), "Authorization: Bearer " + R)
        self.assertEqual(
            secrets.mask("Authorization: Bearer " + V + " X-Api-Key: " + W),
            "Authorization: Bearer " + R + " X-Api-Key: " + R,
        )


class EscapedSpaceHeader(unittest.TestCase):
    # Item 16. A scheme and its payload joined by an escaped space, as a shell reads them.
    def test_a_custom_scheme_with_an_escaped_space(self):
        self.assertEqual(
            secrets.mask("curl -H Authorization:Custom" + BS + " abc"),
            "curl -H Authorization:Custom" + BS + " " + R,
        )

    def test_a_known_scheme_with_an_escaped_space(self):
        self.assertEqual(
            secrets.mask("curl -H Authorization:Bearer" + BS + " " + V),
            "curl -H Authorization:Bearer" + BS + " " + R,
        )

    def test_a_plain_space_header_is_as_before(self):
        self.assertEqual(secrets.mask("Authorization: Custom " + V), "Authorization: Custom " + R)


class EscapedTabThenSpace(unittest.TestCase):
    # Item 24. An escaped tab and a space before a value are spacing, and the value is read.
    def test_plain_text(self):
        self.assertEqual(secrets.mask("password=" + BS + "t " + V), "password=" + R)

    def test_inside_a_json_string(self):
        text = '{"m":"password=' + BS + "t " + V + '"}'
        self.assertEqual(secrets.mask(text), '{"m":"password=' + R + '"}')

    def test_a_spaced_key_after_a_tab_inside_a_value(self):
        # An escaped tab between a value and a spaced key ends the value, so both are masked.
        text = "password=" + BS + "t " + V + BS + "tapi key=" + W
        self.assertEqual(secrets.mask(text), "password=" + R + BS + "tapi key=" + R)

    def test_a_spaced_key_right_after_a_leading_tab(self):
        # The word after the tab is read as the value and also as the start of a spaced key.
        text = "password=" + BS + "t API Key=" + W
        self.assertNotIn(W, secrets.mask(text))
        self.assertNotIn(V, secrets.mask("password=" + BS + "t " + V + " api key=" + W))

    def test_a_spaced_key_after_a_tab_in_an_authorization_header(self):
        # A word the header leaves visible may start a key, so the key after it is still read.
        for gap in (BS + "t ", BS + "t"):
            with self.subTest(gap=gap):
                text = "Authorization: " + gap + "access key=" + W
                self.assertEqual(secrets.mask(text), "Authorization: " + gap + "access key=" + R)

    def test_repeated(self):
        text = "password=" + BS + "t " + V + " token=" + BS + "t " + W
        self.assertEqual(secrets.mask(text), "password=" + R + " token=" + R)


class BreakThenKeyWithSpace(unittest.TestCase):
    # Item 25. After an escaped break, a key of two or three words is a key.
    def test_api_key_after_a_break(self):
        text = "password=" + V + BS + "nAPI Key: " + W
        self.assertEqual(secrets.mask(text), "password=" + R + BS + "nAPI Key: " + R)

    def test_client_secret_after_a_break(self):
        text = "password=" + V + BS + "nClient Secret: " + W
        self.assertEqual(secrets.mask(text), "password=" + R + BS + "nClient Secret: " + R)

    def test_prose_after_a_break_is_not_read_as_a_key(self):
        text = "password=" + V + BS + "nplease read the docs"
        self.assertEqual(secrets.mask(text), "password=" + R + " read the docs")


class DocsSayWhatIsNotCovered(unittest.TestCase):
    # Item 23. A password that holds an escaped break and then key=value is cut there.
    def test_privacy_doc_says_so(self):
        text = (Path(__file__).resolve().parent.parent / "docs" / "privacy.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("holds an escaped line break", text)
        self.assertIn("is cut at that break", text)


if __name__ == "__main__":
    unittest.main()
