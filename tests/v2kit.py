"""Fixture world and row formatting for the design v2 tests.

The formatting helpers state the approved layout once: project column 9, label
column 12, ID column 9, date column 9 right aligned and ending at the width, text cut with an
ellipsis."""

try:  # pins the local zone to noon; see clock.py
    import clock
except ModuleNotFoundError:
    from tests import clock  # noqa: F401
import json
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_cli import RECENT
from test_output import Screen
from test_proof import Proof
from test_runs import PYTEST_BAD

ESCAPE = re.compile(r"\x1b\[[0-9;]*m")
COLOUR = re.compile(r"\x1b\[(?:[0-9;]*;)?(?:3[0-7]|9[0-7]|4[0-7]|38|48)[0-9;]*m")
BOLD, DIM, RESET = "\x1b[1m", "\x1b[2m", "\x1b[0m"
YELLOW = "\x1b[1;33m"
FAILED = PYTEST_BAD.replace("FAILED t.py::a", "FAILED tests/test_limit.py::test_limit")
UNTESTED_10 = "tests not run since 10 files changed (m0.py, m1.py and 8 more)"
UNTESTED_1 = "tests not run since 1 file changed (a.py)"


def day_word(value: date) -> str:
    return f"{value.strftime('%a')} {value.day} {value.strftime('%b')}"


def short_date(value: date) -> str:
    text = f"{value.day} {value.strftime('%b')}"
    return text if value.year == date.today().year else f"{text} {value.year}"


def plain(text: str) -> str:
    return ESCAPE.sub("", text)


def wrap(text: str, room: int) -> list[str]:
    """Greedy word wrap. A word longer than the room breaks after its last separator in the second
    half of the room, or else a column early with a hyphen."""
    lines, current = [], ""
    for found in text.split():
        word = found
        while len(word) > room:
            if current:
                lines.append(current)
                current = ""
            after = max(
                (
                    i + 1
                    for i, c in enumerate(word[:room])
                    if c in "./\\_-,:;" and 2 * (i + 1) >= room
                ),
                default=0,
            )
            cut, mark = (after, "") if after else (room - 1, "-") if room > 1 else (room, "")
            lines.append(word[:cut] + mark)
            word = word[cut:]
        if current and len(current) + 1 + len(word) > room:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    return [*lines, current] if current or not lines else lines


def line(
    name,
    label,
    content="",
    ident="",
    date_="",
    *,
    width=96,
    mark=None,
    marker=BOLD,
    name_width=9,
    named=True,
) -> str:
    """One row of the approved layout. A name of None leaves the project column blank. Content
    that starts with "- " is an item: its wrapped lines hang two columns past the bullet."""
    prefix = ((name or "").ljust(name_width) if named else "") + label.ljust(12)
    if content.startswith("- "):
        prefix, content = prefix + "- ", content[2:]
    if not ident and not date_:
        parts = (
            wrap(content, max(width - len(prefix), 1))
            if len(prefix + content) > width
            else [content]
        )
        return "\n".join(
            [(prefix + parts[0]).rstrip(), *(" " * len(prefix) + p for p in parts[1:])]
        )
    block = (20 if date_ else 9) if ident else 9
    room = width - block - 2 - len(prefix)
    parts = wrap(content, max(room, 1)) if len(content) > room else [content]

    def marked(text):
        if not mark:
            return text
        return re.sub(f"({re.escape(mark)})", marker + r"\1" + RESET, text, flags=re.I)

    pad = " " * (width - block - len(prefix) - len(parts[0]))
    tail = (ident.ljust(9) + ("  " + date_.rjust(9) if date_ else "")) if ident else date_.rjust(9)
    first = (prefix + marked(parts[0]) + pad + tail).rstrip()
    rest = [" " * len(prefix) + marked(part) for part in parts[1:]]
    return "\n".join([first, *rest])  # a long text wraps under its column, never cut


def header(view: str, *facts: str) -> str:
    return " · ".join(["Tabstop", view, *facts])


def blocks(*groups: list[str]) -> str:
    """Blocks of lines joined by one blank line, ending with a newline."""
    return "\n\n".join("\n".join(group) for group in groups) + "\n"


class World(Proof, Screen):
    maxDiff = None

    """Six projects: web (10 untested edits), api (failing tests, 5 to do), ledger (1 untested
    edit), notes (no edits), blog (two decisions) and shop (tests passed), newest first."""

    tags = ("open", "state")  # the tags written in the fixture: old ones are read forever
    API_TODO = (
        "fix the burst window",
        "add a limit override per key",
        "document the limits",
        "load test the limiter",
        "return 429 with Retry-After",
    )
    BLOG_TODO = ("add an RSS feed", "write the migration script")

    def note(self, kind, text):
        word = self.tags[0] if kind == "todo" else self.tags[1]
        return f"tabstop {word}: {text}"

    def setUp(self):
        super().setUp()
        self.env["HOME"] = str(self.dir)
        self.env["CLAUDE_CONFIG_DIR"] = str(self.dir / ".claude")

    def at(self, minutes):
        return RECENT - timedelta(minutes=minutes)

    def build(self, read=True):
        self.shown = {}
        step = timedelta(seconds=5)
        web = self.make("web", cwd="/work/web", at=self.at(0), step=timedelta(0))
        web.typed("start web")
        web.ai(self.note("state", "layout helpers renamed"))
        for number in range(10):
            web.tool_edit("Edit", f"/work/web/m{number}.py")
        api = self.make("api", cwd="/work/api", at=self.at(10), step=step)
        api.typed("add rate limiting to the API")
        api.ai(
            self.note("state", "rate limiting half done, tests failing")
            + "".join("\n" + self.note("todo", item) for item in self.API_TODO)
        )
        api.tool_edit("Edit", "/work/api/limit.py")
        self.shown["api"], self.iso_api = self.run_tests(api, ok=False, text=FAILED)
        ledger = self.make("ledger", cwd="/work/ledger", at=self.at(20), step=step)
        ledger.typed("start ledger")
        ledger.ai(self.note("todo", "handle quoted commas"))
        ledger.tool_edit("Edit", "/work/ledger/a.py")
        notes = self.make("notes", cwd="/work/notes", at=self.at(30), step=step)
        notes.typed("start notes")
        notes.ai(
            self.note("state", "talk outline tidied") + "\n" + self.note("todo", "pick the demo")
        )
        blog = self.make("blog", cwd="/work/blog", at=self.at(40), step=step)
        blog.typed("which database should the blog use?")
        self.blog_reply = [
            "SQLite fits.",
            self.note("state", "database chosen, migration next"),
            "tabstop decided: use SQLite, not Postgres, because it is one file",
            "tabstop decided: no comments in v1, to keep moderation out",
            *(self.note("todo", item) for item in self.BLOG_TODO),
        ]
        blog.ai("\n".join(self.blog_reply))
        shop = self.make("shop", cwd="/work/shop", at=self.at(50), step=step)
        shop.typed("start shop")
        shop.ai(
            self.note("state", "delivery fee added to the total")
            + "\n"
            + self.note("todo", "add a PDF export")
        )
        shop.tool_edit("Edit", "/work/shop/cart.py")
        self.shown["shop"], _ = self.run_tests(shop, ok=True)
        if read:
            self.run_tabstop("read")

    def out(self, *arguments, **kwargs):
        return self.run_tabstop(*arguments, **kwargs).stdout

    def piped(self, *arguments):
        """Run with output on a pipe, as a script or a person piping it would."""
        return self.run_tabstop(*arguments, tty=False)

    def ref(self, text):
        try:
            return self.note_id(text)
        except TypeError:
            self.fail(f"no note is stored with the text {text!r}")

    def data(self, *arguments):
        """The JSON a command prints, or a failure naming what it printed instead."""
        rich = ("--rich",) if arguments[:1] in (("status",), ("search",), ("show",)) else ()
        result = self.run_tabstop(*arguments, "--json", *rich)
        try:
            return json.loads(result.stdout)
        except ValueError:
            self.fail(f"no JSON from tabstop {' '.join(arguments)}: {result.stderr.strip()[:120]}")

    def find(self, lines, word):
        """The first line that contains the word, or a failure that shows what there was."""
        found = [x for x in lines if word in x]
        if not found:
            self.fail(f"no line contains {word!r} in:\n" + "\n".join(lines))
        return found[0]

    def git_repo(self, name, commits=3):
        folder = self.dir / name
        folder.mkdir()
        git = ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
        for number in range(commits):
            subprocess.run(
                [*git, "commit", "-q", "--allow-empty", "-m", f"commit number {number}"], check=True
            )
        return folder

    def sentence_failed(self):
        return f"tests failed at {self.shown['api']} in test_limit"

    def sentence_passed(self):
        return f"passed after the last edit at {self.shown['shop']}"

    def local(self, stamp: str) -> datetime:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone()


def rows(name, label, text, *, width=96, named=True, name_width=9):
    """A sentence with no ID or date: whole, wrapped under its content column."""
    start = (name_width if named else 0) + 12
    bullet = "- " if text.startswith("- ") else ""
    parts = wrap(text[len(bullet) :], max(width - start - len(bullet), 1))
    first = line(name, label, bullet + parts[0], width=width, named=named, name_width=name_width)
    rest = (
        line(None, "", " " * len(bullet) + part, width=width, named=named, name_width=name_width)
        for part in parts[1:]
    )
    return [first, *rest]


def row(name, label, text, ident="", date_="", *, width=96, named=True, name_width=9, mark=None):
    """One row at any width: the date is dropped below 80 columns, text beside an ID or a date wraps
    under its column, with the ID and date on the first line."""
    width = max(min(width, 96), 40)
    date_ = date_ if width >= 80 else ""
    if ident or date_:
        return line(
            name,
            label,
            text,
            ident,
            date_,
            width=width,
            named=named,
            name_width=name_width,
            mark=mark,
        ).split("\n")
    return rows(name, label, text, width=width, named=named, name_width=name_width)


def head(parts, width=96):
    """The header lines: facts wrapped at ' · ' boundaries, continuation lines at column 0."""
    out, current = [], parts[0]
    for part in parts[1:]:
        if len(current) + 3 + len(part) <= width:
            current += " · " + part
        else:
            out.append(current)
            current = part
    return [*out, current]
