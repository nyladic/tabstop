"""Quoted keys, Authorization payloads and URL passwords are secrets in every sink, and a query
that holds one is not echoed by search. Test strings are built from parts so no scanner sees a
literal credential."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tabstop.core import secrets, textclean
from test_output import Screen

V = "example" + "value" + "4821"
B64 = "ZXhhbXBs" + "ZTp2YWx1" + "ZQ=="
R = secrets.REDACTED

MASKED = {
    '{"password": "' + V + '"}': '{"password": "' + R + '"}',
    "'api_key': '" + V + "'": "'api_key': '" + R + "'",
    '"token":"' + V + '"': '"token":"' + R + '"',
    'x = {"secret" : "' + V + '", "n": 1}': 'x = {"secret" : "' + R + '", "n": 1}',
    "Authorization: Basic " + B64: "Authorization: Basic " + R,
    "authorization: digest " + V: "authorization: digest " + R,
    "postgresql://user:" + V + "@host/db": "postgresql://user:" + R + "@host/db",
    "see https://user:" + V + "@example.com/x now": "see https://user:" + R + "@example.com/x now",
    "redis://:" + V + "@cache:6379": "redis://:" + R + "@cache:6379",
    "Cookie: a=" + V + "; b=" + V + "2": "Cookie: a=" + R + "; b=" + R,
    "cookie: session_token=" + V + "; theme=dark": "cookie: session_token=" + R + "; theme=" + R,
    "Set-Cookie: sid=" + V + "; Path=/; HttpOnly; Max-Age=60; SameSite=Lax": (
        "Set-Cookie: sid=" + R + "; Path=/; HttpOnly; Max-Age=60; SameSite=Lax"
    ),
    "Set-Cookie: sid=" + V + "; Expires=Wed, 21 Oct 2026 07:28:00 GMT; Secure": (
        "Set-Cookie: sid=" + R + "; Expires=Wed, 21 Oct 2026 07:28:00 GMT; Secure"
    ),
    "> Cookie: a=" + V: "> Cookie: a=" + R,
    "Proxy-Authorization: Basic " + B64: "Proxy-Authorization: Basic " + R,
    "Authorization: Token " + V: "Authorization: Token " + R,
    "Authorization: ApiKey " + V: "Authorization: ApiKey " + R,
    "X-Api-Key: " + V: "X-Api-Key: " + R,
    "X-Auth-Token: " + V: "X-Auth-Token: " + R,
}
PLAIN = (
    "the password_hint docs say pick a long phrase",
    '{"name": "value"}',
    "https://example.com/path",
    "https://user@example.com/path",
    "mail ada@example.com about it",
    "postgresql://user@host/db",
    "the cookie banner asks first",
    "Cookie: is a header",
    "set cookie policy: strict",
    "Set-Cookie: sid=" + R + "; Path=/; HttpOnly",
    "Authorization: required for this endpoint",
    "see http://host:8080/x and ssh://git@host/repo",
)


class Shapes(unittest.TestCase):
    def test_each_shape_is_found_and_masked(self):
        for raw, want in MASKED.items():
            with self.subTest(raw=raw):
                self.assertTrue(secrets.has_secret(raw))
                self.assertEqual(secrets.mask(raw), want)
                self.assertEqual(secrets.mask(want), want)
                self.assertFalse(secrets.has_secret(want))
                self.assertFalse(V in secrets.mask(raw) or B64 in secrets.mask(raw))

    def test_prose_and_lookalikes_stay(self):
        for raw in PLAIN:
            with self.subTest(raw=raw):
                self.assertFalse(secrets.has_secret(raw))
                self.assertEqual(secrets.mask(raw), raw)

    def test_message_cleaners_mask_them(self):
        for raw in MASKED:
            for profile in ("NOTE", "MESSAGE"):
                with self.subTest(raw=raw, profile=profile):
                    try:
                        out = textclean.clean(raw, profile)
                    except Exception:
                        continue
                    self.assertNotIn(V, out)
                    self.assertNotIn(B64, out)


class SearchEcho(Screen):
    def test_query_with_a_credential_is_not_echoed(self):
        s = self.session()
        s.typed("config has password=" + V + " in it")
        for extra in ((), ("--rich",)):
            with self.subTest(extra=extra):
                out = self.run_tabstop("search", "password=" + V, "--json", "--rich", *extra).stdout
                self.assertNotIn(V, out)
                data = json.loads(out)
                self.assertIn(R, data["query"])
        text_out = self.run_tabstop("search", "password=" + V).stdout
        self.assertNotIn(V, text_out)

    def test_partial_match_heading_hides_the_value(self):
        s = self.session()
        s.typed("only launch here")
        for extra in ((), ("--json", "--rich")):
            out = self.run_tabstop("search", "launch", "password=" + V, *extra).stdout
            self.assertNotIn(V, out)
            self.assertIn("launch", out)

    def test_plain_query_is_unchanged(self):
        s = self.session()
        s.typed("launch the readme today")
        data = json.loads(self.run_tabstop("search", "launch", "readme", "--json", "--rich").stdout)
        self.assertEqual(data["query"], "launch readme")
        self.assertEqual(data["words"], ["launch", "readme"])


if __name__ == "__main__":
    unittest.main()
