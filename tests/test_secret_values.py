"""How a braced or fallback value after a credential key is read, as a literal secret or as a
placeholder. Test strings are built from parts so no scanner sees a literal credential."""

try:  # pins the local zone to noon, see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tabstop.core import secrets

SEMI = chr(59)
R = secrets.REDACTED
ALPHA, BETA = "al" + "pha", "be" + "ta"
DOUBLED = "{{" + ALPHA + SEMI + BETA + "}}}"


class DoubledBraces(unittest.TestCase):
    def test_an_odbc_value_with_a_doubled_closing_brace_is_masked(self):
        cases = {
            "Server=db" + SEMI + "Password=" + DOUBLED + SEMI + "Database=app": "Server=db"
            + SEMI
            + "Password="
            + R
            + SEMI
            + "Database=app",
            "Pwd=" + DOUBLED: "Pwd=" + R,
            "Server=db" + SEMI + "Pwd=" + DOUBLED + SEMI + "Password=" + DOUBLED: "Server=db"
            + SEMI
            + "Pwd="
            + R
            + SEMI
            + "Password="
            + R,
            "Data Source=db"
            + SEMI
            + "Password={{"
            + ALPHA
            + "}}"
            + BETA
            + "}"
            + SEMI
            + "x=1": "Data Source=db" + SEMI + "Password=" + R + SEMI + "x=1",
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                once = secrets.mask(raw)
                self.assertEqual(once, want)
                self.assertEqual(secrets.mask(once), once)
                self.assertTrue(secrets.has_secret(raw))
                self.assertNotIn(ALPHA, once)

    def test_templates_stay_visible(self):
        for raw in (
            "password={{ db_password }}",
            "Server=db" + SEMI + "Password={{ db_password }}" + SEMI + "Database=app",
            "Server=db"
            + SEMI
            + "Password={{ vault.pw }}"
            + SEMI
            + "Pwd={x}"
            + SEMI
            + "Database=app",
            "password={{ secrets.db }}",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(secrets.mask(raw), raw)


class FormatPlaceholders(unittest.TestCase):
    def test_a_name_with_digits_in_an_f_string_stays_visible(self):
        for raw in (
            'f"Server=db' + SEMI + 'Password={db2_password}"',
            'f"Server=db' + SEMI + "Password={db2_password}" + SEMI + 'Database=app"',
            "f'Server=db" + SEMI + "Pwd={pw2fa_value}'",
            'rf"Server=db' + SEMI + 'Password={db2_password}"',
            'x = f"""Server=db' + SEMI + 'Password={db2_password}"""',
            'f"a={a}' + SEMI + " Password={db2_password}" + SEMI + ' b={b}"',
        ):
            with self.subTest(raw=raw):
                self.assertEqual(secrets.mask(raw), raw)

    def test_a_format_string_and_a_rust_macro_stay_visible(self):
        for raw in (
            '"Server=db' + SEMI + 'Password={db2_password}".format(**cfg)',
            'println!("Server=db' + SEMI + 'Password={db2_password}")',
        ):
            with self.subTest(raw=raw):
                self.assertEqual(secrets.mask(raw), raw)

    def test_the_same_name_outside_code_that_fills_it_is_a_value(self):
        raw = "Server=db" + SEMI + "Password={db2_password_xyz}" + SEMI + "Database=app"
        self.assertEqual(
            secrets.mask(raw), "Server=db" + SEMI + "Password=" + R + SEMI + "Database=app"
        )
        plain = 'x = "Server=db' + SEMI + 'Password={db2_password_xyz}"'
        self.assertEqual(secrets.mask(plain), 'x = "Server=db' + SEMI + "Password=" + R + '"')

    def test_literal_braced_secrets_are_still_masked_in_an_f_string(self):
        raw = 'f"Server=db' + SEMI + "Password={" + ALPHA + SEMI + BETA + '}"'
        self.assertEqual(secrets.mask(raw), 'f"Server=db' + SEMI + "Password=" + R + '"')


class OtherRustMacros(unittest.TestCase):
    def test_a_macro_that_keeps_braces_literal_still_masks(self):
        # concat! and include_str! do not fill braces, so a braced ODBC password is a literal there.
        raw = 'concat!("Password={hunter' + "2345}" + SEMI + 'User=sa")'
        self.assertEqual(secrets.mask(raw), 'concat!("Password=' + R + SEMI + 'User=sa")')


class ShellFallbacks(unittest.TestCase):
    def test_a_quoted_reference_fallback_stays_visible(self):
        for raw in (
            'PASSWORD=${PASSWORD:-"$OTHER"}',
            'PASSWORD=${PASSWORD:-"$OTHER$MORE"}',
        ):
            with self.subTest(raw=raw):
                self.assertEqual(secrets.mask(raw), raw)

    def test_a_quoted_literal_fallback_is_still_masked(self):
        for raw, want in (
            ('PASSWORD=${PASSWORD:-"hunter' + 'x2"}', "PASSWORD=${PASSWORD:-" + R + "}"),
            ('PASSWORD=${PASSWORD:-"$OTHER-' + 'hunterx2"}', "PASSWORD=${PASSWORD:-" + R + "}"),
            # A command may print a literal, so a quoted command fallback is masked as before.
            ('PASSWORD=${PASSWORD:-"$(printf hunter' + '789)"}', "PASSWORD=${PASSWORD:-" + R + "}"),
            ('PASSWORD=${PASSWORD:-"$(cat /run/pw)"}', "PASSWORD=${PASSWORD:-" + R + "}"),
            # Single quotes keep a dollar sign literal in a shell, so this is a literal password.
            ("PASSWORD=${PASSWORD:-'$hunter" + "123'}", "PASSWORD=${PASSWORD:-" + R + "}"),
            ("PASSWORD=${PASSWORD:-'$OTHER'}", "PASSWORD=${PASSWORD:-" + R + "}"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(secrets.mask(raw), want)


if __name__ == "__main__":
    unittest.main()
