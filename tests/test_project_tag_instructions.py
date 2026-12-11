"""T06-07 both hooks say how to tag a note with another project, briefly and correctly."""

try:
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401

import types
import unittest
from unittest import mock

from attributionlib import AttributionCase
from readlib import new
from tabstop.core import examples, notes, readctx
from tabstop.hooks import prompt, session

SAID = (
    "When a note is about a project other than the one this session started in, name that project "
    "in the note.",
    "tabstop KIND [alias,alias]: text",
    "tabstop now [alpha,beta]: The invoice export works and its tests pass.",
    "Aliases in brackets are comma-separated with no spaces. The colon is required.",
)


@new
class Instructions(unittest.TestCase):
    def test_both_instructions_teach_the_tag_within_their_limits(self):
        for text, limit in (
            (session.NOTE_INSTRUCTION, examples.SESSION_INSTRUCTION_MAX_CHARS),
            (examples.TAG_INSTRUCTION, examples.TURN_INSTRUCTION_MAX_CHARS),
        ):
            for line in SAID:
                self.assertIn(line, text)
            self.assertNotIn("tabstop[", text)  # the older spelling still parses and is not taught
            self.assertEqual(limit, 2000)
            self.assertLessEqual(len(text), limit)
        self.assertIn("`tabstop now:` where the work stands now", session.NOTE_INSTRUCTION)
        self.assertIn("tabstop decided:", session.NOTE_INSTRUCTION)
        self.assertNotIn("tabstop stopped:", session.NOTE_INSTRUCTION)

    def test_the_example_reads_back(self):
        found, problems = notes.parse_reply(examples.example("now", "alpha,beta"), "r1")
        self.assertEqual(problems, [])
        self.assertEqual(
            [(note.project, note.text) for note in found],
            [("alpha,beta", "The invoice export works and its tests pass.")],
        )


@new
class Turns(AttributionCase):
    def test_a_turn_with_news_teaches_it_and_a_quiet_one_stays_silent(self):
        data = {"cwd": self.paths["cedar"], "session_id": "s2", "prompt": "hi"}

        def said(news):
            """What the hook prints when its delta holds this text."""

            def builder(*given):
                given[-1].append(True)  # the folder is open

            delivery = types.SimpleNamespace(text=news)
            with (
                mock.patch.dict("os.environ", {"TABSTOP_READER": "off"}),
                mock.patch.object(prompt, "_delta_builder", builder),
                mock.patch.object(readctx, "read_surface", lambda *_, **__: delivery),
                mock.patch.object(prompt, "acknowledge"),
            ):
                return prompt.prompt_context(self.db, dict(data))

        news = said("now s1 Checks pass")
        self.assertTrue(news.startswith("now s1 Checks pass\n" + examples.TAG_INSTRUCTION), news)
        self.assertNotIn(examples.TAG_INSTRUCTION, said(""))
