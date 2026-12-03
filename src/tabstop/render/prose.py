"""Format D, the one layout the reading commands print.

A header block (the name in bold, then facts in a 10 wide label column), one answer sentence,
sections that each have a heading and a blank line, numbered points, a "Needs you" section last and
a grey hint at the end. A wrapped line lines up under the first character of its text. A command is
never wrapped, so it copies whole.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .text import LINT_MARKS, cells, plain, wrap_cells

LABEL = 10
GAP = "  "
STOPS = ".!?…"
CLOSERS = "\"')]”’"


GLUE = "\x00"  # stands for a space inside a command while a line is wrapped
# A command is the word tabstop after "run", "with", "See", "and", "such as" or "example", then its
# arguments. Plain words that end it, as in "run tabstop install in a folder", are listed here.
COMMAND = re.compile(
    r"\b(run|with|See|see|and|Run|such as|example) "
    r"(tabstop( (?!(in|to|for|first|with|and|or|so|then|if)\b)\S+)+)"
)


def hold_commands(text: str) -> str:
    """The text with the spaces inside each command made unbreakable, so a line break comes before
    the command and never inside it. A command wider than the room is still cut."""
    return COMMAND.sub(lambda found: found.group(1) + " " + found.group(2).replace(" ", GLUE), text)


def with_stop(text: str) -> str:
    """The text with a final full stop, added only when it has no ending mark of its own."""
    text = text.rstrip()
    core = text.rstrip(CLOSERS + LINT_MARKS)
    if not core or core[-1] in STOPS:
        return text
    return text + "."


@dataclass
class Fact:
    """One labelled fact. `red` is the words at the start of the value that are painted red.
    A `whole` value (a command) is never wrapped."""

    label: str
    value: str
    red: str = ""
    whole: bool = False


@dataclass
class Point:
    """One numbered point. `head` is a bold name, then its grey tail, on a line of its own above
    the text. `lead` is grey words before the text and `tail` grey words kept whole after it."""

    text: str = ""
    head: str = ""
    head_tail: str = ""
    lead: str = ""
    red: str = ""
    tail: str = ""
    facts: list[Fact] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)


class Doc:
    """Blocks of lines joined by one blank line each, so an empty block leaves no gap."""

    def __init__(self, width: int, style: Callable = plain, mark: Callable = str):
        self.width, self.style, self.mark = width, style, mark
        self.blocks: list[list[str]] = []

    # painting -----------------------------------------------------------------------------

    def _pieces(self, line: str, painted: list[tuple[str, str]]) -> str:
        """A plain line with its leading painted words and the search mark applied."""
        out, rest = "", line
        for words, kind in painted:
            if words and rest.startswith(words):
                out += self.style(kind, words)
                rest = rest[len(words) :]
        return out + self.mark(rest)

    def _text(self, text: str, room: int, painted: list[tuple[str, str]]) -> list[str]:
        """Wrapped lines, the leading painted words coloured on the first."""
        lines = self._wrap(text, room)
        return [self._pieces(line, painted if n == 0 else []) for n, line in enumerate(lines)]

    def _wrap(self, text: str, room: int) -> list[str]:
        return [line.replace(GLUE, " ") for line in wrap_cells(hold_commands(text), room, GLUE)]

    def _plain(self, text: str, room: int) -> list[str]:
        return self._wrap(text, room)

    # blocks -------------------------------------------------------------------------------

    def add(self, lines: list[str]) -> None:
        if lines:
            self.blocks.append(lines)

    def header(self, name: str, facts: list[Fact], painted: bool = True) -> None:
        lines = [self.style("name", name)] if painted else [name]
        lines += self.fact_lines(facts, 0)
        self.add(lines)

    def fact_lines(self, facts: list[Fact], indent: int) -> list[str]:
        out: list[str] = []
        for fact in facts:
            label = self.style("dim", fact.label.ljust(LABEL))
            pad = " " * indent
            if fact.whole:
                out.append(pad + label + fact.value)
                continue
            parts = self._text(fact.value, max(self.width - indent - LABEL, 1), self._red(fact))
            out.append(pad + label + parts[0])
            out += [pad + " " * LABEL + part for part in parts[1:]]
        return out

    def _red(self, fact_or_point) -> list[tuple[str, str]]:
        return [(fact_or_point.red, "bad")] if fact_or_point.red else []

    def sentence(self, text: str, red: str = "", dim: bool = False) -> list[str]:
        """Wrapped lines of a sentence at the full width."""
        if dim:
            return [self.style("dim", line) for line in self._plain(text, self.width)]
        return self._text(text, self.width, [(red, "bad")] if red else [])

    def paragraph(self, text: str, red: str = "", dim_under: str = "") -> None:
        lines = self.sentence(text, red)
        if dim_under:
            lines += self.sentence(dim_under, dim=True)
        self.add(lines)

    def section(self, heading: str, points: list[Point], needs: bool = False) -> None:
        """A heading, a blank line, then the points. A section with no point is left out."""
        if not points:
            return
        body: list[str] = [self.style("needs" if needs else "section", heading)]
        width = len(str(len(points))) + 2
        for number, point in enumerate(points, 1):
            body += self.point_lines(f"{number}.".ljust(width), point)
        self.add(body)

    def section_intro(self, heading: str, intro: str, points: list[Point]) -> None:
        """A section whose first line is a sentence, before its points."""
        if not points:
            return
        body: list[str] = [self.style("section", heading), *self.sentence(intro)]
        width = len(str(len(points))) + 2
        for number, point in enumerate(points, 1):
            body += self.point_lines(f"{number}.".ljust(width), point)
        self.add(body)

    def point_lines(self, prefix: str, point: Point) -> list[str]:
        indent = len(prefix)
        pad, room = " " * indent, max(self.width - indent, 1)
        lines: list[str] = []
        first = prefix
        if point.head:
            head = self.style("name", point.head)
            if point.head_tail:
                head += GAP + self.style("dim", point.head_tail)
            lines.append(first + head)
            first = pad
        text = (point.lead + " " if point.lead and point.text else point.lead) + point.text
        painted = [(point.lead, "dim")] if point.lead else []
        painted += [(point.red, "bad")] if point.red else []
        if text:
            parts = self._text(text, room, painted)
            plain_last = self._wrap(text, room)[-1]
            body = [(first if n == 0 else pad) + part for n, part in enumerate(parts)]
        else:
            body, plain_last = [], ""
        if point.tail:
            tail = self.style("dim", point.tail)
            if body and cells(plain_last) + len(GAP) + cells(point.tail) <= room:
                body[-1] += GAP + tail
            else:
                body.append((first if not body else pad) + tail)
        lines += body
        lines += self.fact_lines(point.facts, indent)
        lines += [pad + command for command in point.commands]
        return lines

    def lines(self, rows: list[str], dim: bool = False) -> None:
        """Lines that are kept as they are, such as a command or a message as written."""
        self.add([self.style("dim", row) if dim else row for row in rows])

    def hint(self, *texts: str, command: str = "") -> None:
        """The closing grey lines, each wrapped, then an optional command line kept whole."""
        lines: list[str] = []
        for text in texts:
            lines += self.sentence(text, dim=True)
        if command:
            lines.append(command)
        self.add(lines)

    def render(self) -> str:
        out: list[str] = []
        for block in self.blocks:
            out += ([""] if out else []) + block
        return "\n".join(line.rstrip() if line.strip() == "" else line for line in out)
