"""The column layout every screen shares: project, label, text, then ID and date at the right."""

from collections.abc import Callable

from tabstop.core.slim import dataclass

from .text import cells, plain, printable, wrap_cells

MAX_WIDTH = 96
MIN_WIDTH = 40
DATES_FROM = 80  # narrower screens drop the date column
NAME = 9
LABEL = 12
ID = 9
DATE = 9
NAME_MAX = 18
SEPARATOR = " · "
BULLET = "- "  # starts every item, so a wrapped second line never reads as a new item


class Point(str):
    """The text of one item. The grid starts it with a bullet and hangs its wrapped lines under the
    text, two columns past the bullet."""


def point(text: str) -> "Point":
    return Point(text)


def screen_width(columns: int | None) -> int:
    """The width a screen is laid out at: the terminal's, kept between 40 and 96 columns."""
    return MAX_WIDTH if not columns else max(min(columns, MAX_WIDTH), MIN_WIDTH)


def name_column(names: list[str], width: int) -> int:
    """The width of the project column: two spaces past the longest name, within reason."""
    longest = max((cells(name) for name in names), default=0)
    return max(NAME, min(longest + 2, NAME_MAX, width // 3))


def project_name(name: str, column: int) -> str:  # noqa: ARG001
    """A project name as the column shows it. A name wider than its column is returned whole and
    takes a line of its own above its rows (see Grid.row)."""
    return printable(name)


@dataclass
class Grid:
    """Rows of one screen. `named` screens list several projects, one name column wide."""

    width: int = MAX_WIDTH
    named: int = 0
    style: Callable = plain

    @property
    def start(self) -> int:
        return self.named + LABEL

    def row(
        self, label: str, text: str, ident: str = "", date: str = "", name: str = "", paint=None
    ) -> list[str]:
        """Lay out one row. A project name wider than its column goes on a line above the row.

        The text wraps under its own column; with an ID or a date they stay on the first line.
        """
        if self.named and cells(name) > self.named - 2:  # too wide for its column: its own line
            above = [self.style("name", line) for line in wrap_cells(name, self.width)]
            return above + self.row(label, text, ident, date, "", paint)
        date = printable(date) if self.width >= DATES_FROM else ""
        lead = BULLET if isinstance(text, Point) else ""
        ident, text = printable(ident), printable(text)
        head = self._head(name, label) + lead
        start = self.start + len(lead)
        if not (ident or date):
            return self._wrapped(head, text, start)
        block = _block(ident, date)
        room = max(self.width - block - 2 - start, 1)
        if cells(text) > room:
            return self._long(head, text, room, block, ident, date, paint, start)
        gap = " " * max(self.width - block - start - cells(text), 2)
        shown = paint(text) if paint else text
        return [head + shown + gap + self._right(ident, date)]

    def _long(self, head, text, room, block, ident, date, paint, start) -> list[str]:
        """A row too long for its room: the ID and date stay on the first line, the rest of the
        text continues under the text column."""
        parts = wrap_cells(text, room)
        gap = " " * max(self.width - block - start - cells(parts[0]), 2)
        shown = paint(parts[0]) if paint else parts[0]
        blank = " " * start
        return [
            head + shown + gap + self._right(ident, date),
            *(blank + (paint(part) if paint else part) for part in parts[1:]),
        ]

    def path_row(self, label: str, path: str, name: str = "") -> list[str]:
        """A row whose text is a path, never wrapped, so it copies and pastes whole."""
        if self.named and cells(name) > self.named - 2:
            above = [self.style("name", line) for line in wrap_cells(name, self.width)]
            return above + self.path_row(label, path)
        return [self._head(name, label) + printable(path)]

    def room(self, ident: int = ID) -> int:
        """The columns a row's text has beside an ID and a date."""
        block = max(ID, ident) + (2 + DATE if self.width >= DATES_FROM else 0)
        return max(self.width - block - 2 - self.start, 1)

    def sentence(self, text: str, label: str = "", name: str = "") -> list[str]:
        """A sentence that wraps under its own column and is never cut."""
        return self._wrapped(self._head(name, label), printable(text), self.start)

    def block(self, name: str, items: list[tuple]) -> list[str]:
        """The rows of one project: its name sits on the first row only."""
        lines: list[str] = []
        for label, text, *right in items:
            lines += self.row(label, text, *right, name="" if lines else name)  # type: ignore[misc]  # `right` is at most ident and date
        return lines

    def _head(self, name: str, label: str) -> str:
        shown = ""
        if self.named:
            shown = (self.style("name", name) if name else "") + " " * (self.named - cells(name))
        tag = self.style("dim", label) if label and label != "!" else label
        return shown + tag + " " * (LABEL - cells(label))

    def _right(self, ident: str, date: str) -> str:
        right = self.style("dim", ident) if ident else ""
        if date:
            gap = (max(ID - cells(ident), 0) + 2 if ident else 0) + DATE - cells(date)
            right += " " * gap + self.style("dim", date)
        return right

    def _wrapped(self, head: str, text: str, start: int) -> list[str]:
        parts = wrap_cells(text, max(self.width - start, 1))
        blank = " " * start
        return [
            ((head if number == 0 else blank) + part).rstrip() for number, part in enumerate(parts)
        ]


def _block(ident: str, date: str) -> int:
    """The columns an ID and a date take at the right. A row with a date and no ID keeps no room
    for the ID, so its text is not wrapped short for nothing."""
    if not ident:
        return DATE if date else 0
    return max(ID, cells(ident)) + (2 + DATE if date else 0)


def title(view: str, facts: list[str], width: int, style=plain) -> list[str]:
    """The header: "Tabstop · view · facts", wrapped at the separators when it does not fit.

    A fact longer than the screen is split where it must be.
    """
    lines: list[list[str]] = [[]]
    taken = 0
    for part in ["Tabstop", view, *facts]:
        pieces = wrap_cells(part, width) if cells(part) > width else [part]
        for number, piece in enumerate(pieces):
            if lines[-1] and (number or taken + len(SEPARATOR) + cells(piece) > width):
                lines.append([])
                taken = 0
            taken += cells(piece) + (len(SEPARATOR) if lines[-1] else 0)
            lines[-1].append(piece)
    styled = [[style("dim", part) for part in parts] for parts in lines]
    styled[0][0] = style("heading", lines[0][0])
    return [style("dim", SEPARATOR).join(parts) for parts in styled]


def blocks(*groups: list[str]) -> list[str]:
    """Join groups of lines with one blank line; an empty group leaves no blank behind."""
    out: list[str] = []
    for group in groups:
        if group:
            out += ([""] if out else []) + list(group)
    return out


def wrapped(text: str, width: int) -> list[str]:
    """A closing line or message, wrapped at the screen width."""
    return wrap_cells(printable(text), width)


def screen(
    view: str, facts: list[str], items: list[tuple], closing: str, width: int, style=plain
) -> str:
    """A setup screen: the header, one block of rows and a closing line, as printable text."""
    lay = Grid(width, 0, style)
    top = title(view, facts, width, style)
    return "\n".join(blocks(top, lay.block("", items), wrapped(closing, width) if closing else []))
