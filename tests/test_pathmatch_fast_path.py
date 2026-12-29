"""The view pathmatch takes of a text is the same however it is built, and a long plain text is
viewed quickly. CPU time is measured, never wall time, so a busy machine does not count."""

try:  # pins the local zone to noon and guards the real store; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import time
import unittest

from readlib import new, preserves
from tabstop.core import pathmatch

# A text holding an escape is read character by character. Added after the text under test, it
# makes the whole of it be read that way, and it starts with a space so it joins with nothing.
ESCAPE = " %41"

TEXTS = {
    "empty": "",
    "plain": "the parser keeps one plain line for the cache",
    "home": "see /home/someone/notes and /Users/someone/notes",
    "tilde": "run it from ~/notes and -I/home/someone/include",
    "percent encodings": "/home/some%20one/%e2%9c%93/x and %C3%A9",
    "bad percent": "100% sure, %zz, %4, %",
    "broken utf-8": "before %ff%fe after",
    "escaped slash": r"\/home\/someone\/x",
    "escaped unicode": r"caf\u00e9 and \ud83d\ude00 and \ud800 alone",
    "windows": r"C:\Users\someone\notes and /mnt/c/Users/someone",
    "lone backslash": "a \\ b and one at the end \\",
    "unicode": "caf\u00e9 \u00fcber \u4e2d\u6587 \N{GRINNING FACE}",
    "decomposed": "cafe\u0301 and A\u030angstro\u0308m",
    "leading mark": "\u0301 starts with a mark",
    "lines and tabs": "one\ntwo\r\n\tthree\x00four",
}

# A 500,000 character plain text took 0.47 to 0.64 seconds of CPU when read character by
# character. The limit is a third of the least, and several times what a direct view costs.
PLAIN_SIZE = 500_000
PLAIN_CPU_SECONDS = 0.15


def seen(text):
    chars, starts, ends = pathmatch.view(text)
    return chars, list(starts), list(ends)


class SameView(unittest.TestCase):
    @preserves
    def test_every_text_is_viewed_as_the_full_reading_views_it(self):
        for name, text in TEXTS.items():
            with self.subTest(name):
                chars, starts, ends = seen(text)
                full, full_starts, full_ends = seen(text + ESCAPE)
                size = len(text)
                self.assertEqual(full, chars + " A")
                self.assertEqual(full_starts, [*starts, size, size + 1])
                self.assertEqual(full_ends, [*ends, size + 1, size + 4])


class PlainCost(unittest.TestCase):
    @new
    def test_a_long_plain_text_is_viewed_within_the_cpu_limit(self):
        line = "the parser keeps a plain line of text for the cache, number seven. "
        text = (line * (PLAIN_SIZE // len(line) + 1))[:PLAIN_SIZE]
        spent = []
        for _ in range(3):
            began = time.process_time()
            chars, starts, ends = pathmatch.view(text)
            spent.append(time.process_time() - began)
        self.assertEqual(chars, text)
        self.assertEqual((starts[0], starts[-1], ends[-1]), (0, PLAIN_SIZE - 1, PLAIN_SIZE))
        self.assertLess(
            min(spent),
            PLAIN_CPU_SECONDS,
            f"viewing {PLAIN_SIZE} plain characters took {min(spent):.3f} s of CPU",
        )


if __name__ == "__main__":
    unittest.main()
