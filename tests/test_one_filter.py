"""One secret pattern source: screens, the reader program, test commands, the model
check and problem lines agree on what is a secret, and `--password hunter2` is one."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import ast
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tabstop.core import contracttext, secrets, testparse

SRC = Path(__file__).resolve().parent.parent / "src" / "tabstop"
SECRETS = (
    "password=hunter2",
    "--password hunter2",
    "PGPASSWORD=hunter2 psql",
    "token: abc123",
    "Authorization Bearer abcdefghij",
    "sk-abcdefghijklmnop1234",
    "ghp_abcdefghijklmnopqrst",
    "github_pat_11ABCDEFG",
    "AK" + "IAABCDEFGHIJKLMNOP",
    "xoxb-1234-abcd",
    "-----BEGIN RSA " + "PRIVATE KEY-----",
    "--api-key=abc",
    "MY_SECRET=x",
)
PLAIN = (
    "the password rule is in the docs",
    "author: Ada",
    "3 tokens: fine",
    "core/secrets.py line 19",
    "a secret plan, nothing more",
    "--password",
)


class OneSource(unittest.TestCase):
    def test_one_credential_source(self):
        """No module but core/secrets.py compiles a pattern that names a secret word or shape."""
        words = re.compile(r"passw|token|secret|api\[_-\]\?key|ghp_|sk-|AKIA|BEGIN ", re.I)
        found = []
        for path in sorted(SRC.rglob("*.py")):
            module = str(path.relative_to(SRC))
            if module == "core/secrets.py":
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "compile"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and words.search(str(node.args[0].value))
                ):
                    found.append(f"{module}:{node.lineno}")
        self.assertEqual(found, [])

    def test_every_filter_finds_every_secret(self):
        for text in SECRETS:
            with self.subTest(text):
                self.assertEqual(secrets.hide_secret(text), secrets.REDACTED)
                self.assertNotIn("hunter2", secrets.mask(text))
                self.assertEqual(contracttext.redact(text), contracttext.REDACTED)

    def test_plain_words_pass(self):
        for text in PLAIN:
            with self.subTest(text):
                self.assertEqual(secrets.hide_secret(text), text)
                self.assertEqual(secrets.mask(text), text)

    def test_mask_keeps_the_key_and_is_idempotent(self):
        self.assertEqual(secrets.mask("run password=hunter2 now"), "run password=[redacted] now")
        self.assertEqual(secrets.mask("x --password hunter2 -k y"), "x --password [redacted] -k y")
        once = secrets.mask("PGPASSWORD=x psql --token abc")
        self.assertEqual(secrets.mask(once), once)
        self.assertFalse(secrets.has_secret(once))

    def test_contract_and_screen_agree(self):
        """A value the screens hide is a value the reader program hides, and the reverse."""
        for text in SECRETS + PLAIN:
            with self.subTest(text):
                screen = secrets.hide_secret(text) == secrets.REDACTED
                contract = contracttext.redact(text) == contracttext.REDACTED
                self.assertEqual(screen, contract)

    def test_quoted_values_masked_whole(self):
        self.assertEqual(secrets.mask('password="hello world" x'), "password=[redacted] x")
        self.assertEqual(secrets.mask("--token 'a b c' -q"), "--token [redacted] -q")
        self.assertEqual(secrets.mask('Bearer "a b"'), "Bearer [redacted]")
        self.assertEqual(secrets.mask('password="alpha\\" bravo" x'), "password=[redacted] x")
        self.assertEqual(secrets.mask("--password  hunter2 -q"), "--password  [redacted] -q")
        self.assertEqual(secrets.mask("--token\thunter2"), "--token\t[redacted]")
        self.assertEqual(secrets.mask("--password -hunter2 x"), "--password [redacted] x")
        self.assertEqual(secrets.mask('password="abc"def x'), "password=[redacted] x")
        self.assertEqual(secrets.mask("--password --verbose"), "--password --verbose")

    def test_last_pass_never_takes_a_folded_word(self):
        from tabstop.core import textclean

        once = textclean.clean("password=\nhello world", "NOTE")
        self.assertEqual(once, "password=[redacted] hello world")
        self.assertEqual(textclean.emitted(once), once)
        self.assertEqual(textclean.clean(once, "NOTE"), once)

    def test_empty_value_never_takes_the_next_line(self):
        """An empty key gets the marker, so the next line's words stay and never pass for it."""
        from tabstop.core import textclean

        text = "password=\nNext steps are ready."
        self.assertEqual(secrets.mask(text), "password=[redacted]\nNext steps are ready.")
        self.assertEqual(
            textclean.clean(text, "FULL"), "password=[redacted]\nNext steps are ready."
        )
        note = textclean.clean(text, "NOTE")
        self.assertEqual(note, "password=[redacted] Next steps are ready.")
        self.assertEqual(textclean.clean(note, "NOTE"), note)
        self.assertEqual(textclean.emitted(note), note)

    def test_a_marker_lookalike_is_not_a_masked_value(self):
        for text in (
            "password=[r]secret",
            "password=[redacted]suffix",
            "password=[redacted].secret",
            "password=[redacted],secret",
        ):
            with self.subTest(text):
                self.assertTrue(secrets.has_secret(text))
                self.assertNotIn("secret", secrets.mask(text).replace("password", ""))
                self.assertNotIn("suffix", secrets.mask(text))

    def test_agent_errors_clean_typed_words_as_labels(self):
        from tabstop.cli.commands import agents

        shown = agents.label("cnry password=hunter2 \u202eend\x1b[2J")
        self.assertNotIn("hunter2", shown)
        self.assertNotIn("\u202e", shown)
        self.assertNotIn("\x1b", shown)

    def test_punctuation_after_a_secret_stays(self):
        text = "Deploy password=hunter2; then restart."
        self.assertEqual(secrets.mask(text), "Deploy password=[redacted]; then restart.")
        self.assertEqual(
            secrets.mask("use --token abc, then go"), "use --token [redacted], then go"
        )
        self.assertEqual(secrets.mask(secrets.mask(text)), secrets.mask(text))

    def test_space_after_equals_is_masked_and_a_fixed_point(self):
        once = secrets.mask("password= hunter2 and more")
        self.assertEqual(once, "password= [redacted] and more")
        self.assertEqual(secrets.mask(once), once)

    def test_private_key_block_masked_whole(self):
        block = (
            "key below\n-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEabc\nqwerty\n"
            "-----END RSA " + "PRIVATE KEY-----\nafter"
        )
        masked = secrets.mask(block)
        self.assertEqual(masked, "key below\n[redacted]\nafter")
        cut = secrets.mask("-----BEGIN PRIVATE KEY-----\nMIIEabc then the paste was cut")
        self.assertEqual(cut, "[redacted]")

    def test_stored_test_commands_lose_the_flag_value(self):
        self.assertNotIn("hunter2", testparse.strip_secrets("pytest --password hunter2"))

    def test_connector_and_screen_agree(self):
        """A value the screens hide is a value the JSON contract hides, and the reverse."""
        for text in SECRETS + PLAIN:
            with self.subTest(text):
                screen = secrets.hide_secret(text) == secrets.REDACTED
                contract = contracttext.redact(text) == contracttext.REDACTED
                self.assertEqual(screen, contract)


if __name__ == "__main__":
    unittest.main()
