"""The cleaner's promises, each held by exact fixtures."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import sys
import unicodedata
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tabstop.core import contracttext, textclean
from tabstop.render import text as render_text

NOTE = "NOTE"


def clean(raw: str, profile: str = NOTE, init: bool = False) -> str:
    return textclean.clean(raw, profile, init)


class Bold(unittest.TestCase):
    def test_bold_pairs_go_and_literals_stay(self):
        cases = {
            "**bold** word": "bold word",
            "say **hi**, then go": "say hi, then go",
            "(**x**)": "(x)",
            "**a b** and **c**": "a b and c",
            "a*b*c": "a*b*c",
            "a**b**c": "a**b**c",
            "f(**kwargs)": "f(**kwargs)",
            "src/*.py": "src/*.py",
            "snake_case": "snake_case",
            "__init__": "__init__",
            "an **unclosed bold": "an **unclosed bold",
            "`**code**` stays": "`**code**` stays",
            "**_x_** is kept": "**_x_** is kept",  # the inner text must start with a letter
        }
        for raw, shown in cases.items():
            with self.subTest(raw):
                self.assertEqual(clean(raw), shown)


class Escapes(unittest.TestCase):
    def test_escape_sequences_removed_whole(self):
        cases = {
            "red \x1b[31mtext\x1b[0m end": "red text end",
            "go \x1b]8;;https://cnry.invalid\x07link\x1b]8;;\x07 now": "go link now",
            "go \x1b]8;;https://cnry.invalid\x1b\\link\x1b]8;;\x1b\\ now": "go link now",
            "kept so far \x1b[3": "kept so far",
            "kept so far \x1b]8;;https://cnry.invalid": "kept so far",
            "a\x9b31mb": "a b",
        }
        for raw, shown in cases.items():
            with self.subTest(raw):
                self.assertEqual(clean(raw), shown)

    def test_removed_controls_never_join_words(self):
        self.assertEqual(clean("one\x00two"), "one two")
        self.assertEqual(clean("one\u202etwo\u2069three"), "one two three")
        self.assertEqual(clean("one\u200btwo"), "one two")
        self.assertEqual(clean("one \u202e two"), "one two")
        self.assertEqual(clean("one\x1b[0mtwo"), "one two")
        self.assertEqual(clean("done\u200d\u200c"), "done\u200d\u200c")  # the joiners stay

    def test_every_format_character_goes(self):
        kept = {0x200C, 0x200D}
        for code in range(0x110000):
            if unicodedata.category(chr(code)) == "Cf" and code not in kept:
                with self.subTest(hex(code)):
                    self.assertEqual(textclean.safe(f"a{chr(code)}b"), "a b")


class Returns(unittest.TestCase):
    def test_cr_is_line_break_outside_commands(self):
        self.assertEqual(clean("one\rtwo"), "one two")
        self.assertEqual(clean("one\r\ntwo"), "one two")
        self.assertEqual(clean("one\rtwo\rthree", "FULL"), "one\ntwo\nthree")
        self.assertEqual(clean("one\r\ntwo", "FULL"), "one\ntwo")
        self.assertEqual(clean("one\rtwo", "DETAIL"), "one two")

    def test_cr_overwrite_in_commands(self):
        self.assertEqual(clean("make 10%\rmake 100%", "COMMAND"), "make 100%")
        self.assertEqual(clean("abcdef\rxy", "COMMAND"), "xycdef")  # a shorter overwrite
        self.assertEqual(clean("one\r\ntwo", "COMMAND"), "one two")
        self.assertEqual(clean("a\rb\rc", "COMMAND"), "c")
        self.assertEqual(textclean.overwrite("loading\rdone"), "doneing")


class Init(unittest.TestCase):
    def test_init_mark_only_as_import_prefix(self):
        typed = "(from init) I typed this mark myself"
        self.assertEqual(clean(typed), typed)
        self.assertEqual(clean(typed, init=False), typed)
        self.assertEqual(clean(typed, init=True), "I typed this mark myself")
        self.assertEqual(clean("a note (from init) mid", init=True), "a note (from init) mid")
        self.assertEqual(render_text.shown(typed), typed)
        self.assertEqual(render_text.shown(typed, "s1"), typed)
        self.assertEqual(render_text.shown(typed, "init-proj"), "I typed this mark myself")
        self.assertEqual(
            render_text.shown("mid (from init) mark", "init-proj"), "mid (from init) mark"
        )
        self.assertFalse(render_text.from_init(typed, "s1"))
        self.assertTrue(render_text.from_init(typed, "init-proj"))


class Wrapping(unittest.TestCase):
    def test_wrap_keeps_supported_clusters(self):
        clusters = {
            "zwj": "\N{MAN}\u200d\N{WOMAN}\u200d\N{GIRL}",
            "flags": "\U0001f1ee\U0001f1f3\U0001f1fa\U0001f1f8",
            "skin": "\U0001f44d\U0001f3fd",
            "combining": "éé",
            "devanagari": "क्षिन",
            "variation": "❤️",
        }
        for name, cluster in clusters.items():
            for room in range(3, 9):
                with self.subTest(name=name, room=room):
                    word = "ab" + cluster + "cd" + cluster + "ef" + cluster
                    lines = render_text.wrap_cells(word, room)
                    body = [line[:-1] if line.endswith("-") else line for line in lines]
                    self.assertEqual("".join(body), word)
                    for line in lines:
                        self.assertNotIn(line[:1], "्́ि️\u200d")
                        self.assertFalse(line[-1:] == "\u200d")
                        self.assertNotIn(unicodedata.category(line[0]), ("Mn", "Mc", "Me"))
                        self.assertNotIn(ord(line[0]), range(0x1F3FB, 0x1F400))
                    flat = "".join(body)
                    for piece in (cluster,):
                        self.assertEqual(flat.count(piece), 3)


class Secrets(unittest.TestCase):
    def test_secret_spans_masked(self):
        cases = {
            "password=hunter2": "password=[redacted]",
            "run --password hunter2 now": "run --password [redacted] now",
            "PGPASSWORD=x psql": "PGPASSWORD=[redacted] psql",
            "cat <<EOF\npassword=hunter2\nEOF": "cat <<EOF password=[redacted] EOF",
            "key sk-abcdefghijklmnop1234 ok": "key [redacted] ok",
            "ghp_abcdefghijklmnopqrst": "[redacted]",
            "github_pat_11ABCDEFG": "[redacted]",
            "AK" + "IAABCDEFGHIJKLMNOP": "[redacted]",
            "xoxb-1234-abcd": "[redacted]",
            "-----BEGIN RSA " + "PRIVATE KEY-----": "[redacted]",
            "Authorization Bearer abcdefghij": "Authorization Bearer [redacted]",
        }
        for raw, shown in cases.items():
            with self.subTest(raw):
                self.assertEqual(clean(raw), shown)
        self.assertEqual(clean("password=hunter2", "DETAIL"), "[redacted]")
        self.assertEqual(clean("a\npassword=hunter2", "FULL"), "a\npassword=[redacted]")

    def test_secret_false_positives(self):
        for raw in (
            "the password rule is in the docs",
            "author: Ada",
            "3 tokens: fine",
            "core/secrets.py line 19",
            "a secret plan, nothing more",
            "--password",
        ):
            with self.subTest(raw):
                self.assertEqual(clean(raw), raw)


class Shape(unittest.TestCase):
    def test_idempotent_and_only_registered_markers(self):
        corpus = (
            "plain words",
            "**bold** and a literal [redacted] and [pasted text] and ~",
            "password=hunter2 then password=[redacted]",
            "cnry \x1b]8;;https://x\x07link\x1b]8;;\x07 \u202erlt\u2069 end",
            "First sentence here is long enough. Second one follows. Third.",
            "# Heading\n\n- item one is here\n- item two\n\nBody text for you.",
            "see [the docs](https://example.test/a) now, said _quietly_ and *firmly* ok",
            "<pasted_content>big paste</pasted_content> then more words follow here",
            "a\rb\rc",
            "~/work/x and … an ellipsis",
            "one two three …",
        )
        profiles = ("NOTE", "EXCERPT", "FULL", "COMMAND", "DETAIL", "POINT", "LABEL", "COMMIT")
        markers = ("[redacted]", "[pasted text]", "~", "…")
        for raw in corpus:
            for profile in profiles:
                with self.subTest(raw=raw, profile=profile):
                    once = clean(raw, profile)
                    self.assertEqual(clean(once, profile), once)
                    rest = once
                    for mark in markers:
                        rest = rest.replace(mark, "")
                    chars = iter(c for c in raw if not c.isspace())
                    for char in (c for c in rest if not c.isspace()):
                        self.assertIn(char, chars, f"{char!r} was added to {raw!r}")

    def test_unknown_profile_is_refused(self):
        with self.assertRaises(ValueError):
            clean("x", "NOPE")

    def test_full_keeps_blank_lines_indent_and_code(self):
        raw = "one\n\n    indented\n```py\nx = 1\n```\n[a link](https://e.test/x) **bold**\n"
        self.assertEqual(clean(raw, "FULL"), raw.rstrip("\n") + "\n")
        self.assertEqual(clean("a\x1b[31m\x07b\n\nc", "FULL"), "a b\n\nc")


class Excerpts(unittest.TestCase):
    def test_excerpt_is_the_first_real_sentence(self):
        cases = {
            "Fix the login bug. Then ship it.": "Fix the login bug…",
            "Fix the login bug now": "Fix the login bug now",
            "<pasted_content>junk junk</pasted_content> please look at this": (
                "[pasted text] please look at this"
            ),
            "# Plan\n\n- first we fix the build\n- then more": "first we fix the build…",
            "see [the docs](https://e.test/x) for more": "see the docs for more",
            "say _quietly_ or *firmly* here": "say quietly or firmly here",
            "name __init__ and test_x stay here": "name __init__ and test_x stay here",
            "password=hunter2 is it": "password=[redacted] is it",
        }
        for raw, shown in cases.items():
            with self.subTest(raw):
                self.assertEqual(clean(raw, "EXCERPT"), shown)


class OneSafe(unittest.TestCase):
    def test_printable_and_contract_call_safe(self):
        hostile = "a\u202eb\u2069c\u200bd\x1b]8;;https://x\x07e\x1b[0mf"
        self.assertEqual(render_text.printable(hostile), textclean.safe(hostile))
        self.assertEqual(contracttext.plain(hostile), textclean.safe(hostile))
        for out in (render_text.printable(hostile), contracttext.plain(hostile)):
            for bad in ("\u202e", "\u2069", "\u200b", "\x1b", "https://x"):
                self.assertNotIn(bad, out)
        self.assertEqual(contracttext.plain("one\ttwo\nthree  four"), "one two three four")
        self.assertEqual(contracttext.plain("a\nb\r\nc", multiline=True), "a\nb\nc")



if __name__ == "__main__":
    unittest.main()


class TestOutputOverwrite(unittest.TestCase):
    def test_cr_progress_in_test_output_reads_its_final_state(self):
        from tabstop.core import testparse

        out = "collecting 10%\r============ 3 passed in 0.10s ============\n"
        self.assertEqual(testparse.summary("pytest", out), "passed")
        names = testparse.failed_names("running 50%\rFAILED tests/test_a.py::test_one - boom\n")
        self.assertEqual(names, ["test_one"])


class NestedPastes(unittest.TestCase):
    def test_a_paste_inside_a_paste_shows_no_pasted_words(self):
        from tabstop.core import textclean

        raw = (
            "Please review <pasted_content>private outer <pasted_content>inner</pasted_content>"
            " more private</pasted_content> now."
        )
        once = textclean.clean(raw, "EXCERPT")
        self.assertNotIn("private", once)
        self.assertNotIn("inner", once)
        self.assertEqual(textclean.clean(once, "EXCERPT"), once)


class ShortOpener(unittest.TestCase):
    def test_a_short_opener_gives_way_on_the_same_line(self):
        from tabstop.core import textclean

        self.assertEqual(
            textclean.clean("Done. Fix the login bug now.", "EXCERPT"), "Fix the login bug now."
        )


class BoldBesideCode(unittest.TestCase):
    def test_a_pair_touching_a_code_span_keeps_its_stars(self):
        from tabstop.core import textclean

        self.assertEqual(textclean.clean("`x`**bold** y", "NOTE"), "`x`**bold** y")
        self.assertEqual(textclean.clean("y **bold**`x`", "NOTE"), "y **bold**`x`")
        self.assertEqual(textclean.clean("a **bold** `x` b", "NOTE"), "a bold `x` b")


class LiteralPlaceholders(unittest.TestCase):
    def test_private_use_text_is_kept_as_typed(self):
        from tabstop.core import textclean

        self.assertEqual(textclean.clean("\ue0000\ue001", "NOTE"), "\ue0000\ue001")
        self.assertEqual(
            textclean.clean("\ue0000\ue001 and `real`", "NOTE"), "\ue0000\ue001 and `real`"
        )


class ExcerptPlaceholders(unittest.TestCase):
    def test_literal_placeholder_text_beside_code_is_kept(self):
        from tabstop.core import textclean

        raw = "literal \ue0000\ue001 and `hello` here."
        self.assertEqual(textclean.clean(raw, "EXCERPT"), "literal \ue0000\ue001 and hello here.")
        huge = "x \ue000" + "9" * 5000 + "\ue001 and `y` end."
        self.assertIn("and y end.", textclean.clean(huge, "EXCERPT"))


