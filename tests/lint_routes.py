"""The route table for the output lint.

Each case is a route, meaning a command with its flags, an error branch, an interactive answer or
a hook event, with the canaries it must show in their exact cleaned form. `{decided}`,
`{message}` and `{folder}` are filled from the canary store. test_output_lint checks that every
command, flag and hook event of the real parser appears in some case, and that no case shows any
raw payload in any form.

A canary is named by its source in textcanary.CANARIES and by which end of the value it is,
`first` or `last`. Excerpts show only the first sentence of a message, so a route that shows a
message excerpt names only its first canary.
"""

from dataclasses import dataclass, field

# Why a route names no canary.
ACTION = "an action or setup route, which names only IDs, folders and counts"
ERROR = "an error or help route, which shows only program text and the typed argument"
JSON = "a JSON route, whose fields are typed and cleaned by jsonfields and held by golden files"
COUNTS = "a route whose stored text is a count, a test command or a problem hidden whole"


@dataclass(frozen=True)
class Route:
    name: str
    argv: tuple[str, ...]
    shows: tuple[str, ...] = ()  # "now", "decided.last", ... from textcanary.CANARIES
    stdin: str = ""
    json: bool = False
    notes: str = ""
    # flags this case stands for when not in argv
    covers: tuple[str, ...] = field(default=())
    # raw pieces this route keeps by design, as `show` keeps a message
    allows: tuple[str, ...] = ()
    why: str = ""  # why a route shows no stored text, when it names no canary


# A git subject is not markdown, so the COMMIT profile keeps its stars, and a route that shows
# the last commit keeps them too.
COMMIT_STARS = ("**bold",)
NOTE_KINDS = ("now", "decided", "rule")
ROUTES = (
    Route("overview", (), ("now",)),
    Route("overview all", ("--all",), ("now",)),
    Route("overview json", ("--json",), ("now",), json=True),
    Route("status", ("status",), ("now",)),
    Route("status progress", ("status", "--progress"), ("now",)),
    Route("status problems", ("status", "--problems"), why=COUNTS),
    Route(
        "status named",
        ("status", "cnryproj", "--all"),
        ("decided", "now", "rule"),
        allows=COMMIT_STARS,
    ),
    Route("status decisions", ("status", "--decisions"), ("decided",)),
    Route("status rules", ("status", "--rules"), ("rule",)),
    Route("status commits", ("status", "--commits"), ("commit@full",), allows=COMMIT_STARS),
    Route(
        "status tests",
        ("status", "--tests", "--with-unclear"),
        why=COUNTS,
    ),
    Route(
        "status rich",
        ("status", "--json", "--rich"),
        ("decided", "now", "rule", "typed"),
        json=True,
        allows=COMMIT_STARS,
    ),
    Route(
        "status json",
        ("status", "--json"),
        json=True,
        allows=COMMIT_STARS,
        why=JSON,
    ),
    Route(  # a typed argument is echoed as typed, made safe and with secrets masked
        "status unknown project",
        ("status", "cnry99 **bold99** \u202ertl99 password=hunter2"),
        allows=("**bold",),
        why=ERROR,
    ),
    Route(
        "check",
        ("check",),
        why=COUNTS,
    ),
    Route(
        "check json",
        ("check", "--json"),
        json=True,
        why=JSON,
    ),
    Route(
        "folders",
        ("folders", "--all"),
        why=COUNTS,
    ),
    Route(
        "folders json",
        ("folders", "--json"),
        json=True,
        why=JSON,
    ),
    Route("search notes", ("search", "cnry07"), ("decided",)),
    Route("search messages", ("search", "cnry01", "--full"), ("typed",)),
    Route(
        "search all",
        ("search", "cnry", "--all", "--scripts", "--sources"),
        ("decided", "reply", "typed"),
    ),
    Route(
        "search rich",
        ("search", "cnry", "--json", "--rich"),
        ("decided", "reply", "typed"),
        json=True,
        allows=("**bold",),
    ),
    Route(
        "search json",
        ("search", "cnry", "--json"),
        json=True,
        why=JSON,
    ),
    Route("show message", ("show", "{message}"), ("typed@full",), allows=("**bold",)),
    Route(
        "show message rich",
        ("show", "{message}", "--json", "--rich"),
        json=True,
        allows=("**bold",),
        why=JSON,
    ),
    Route(
        "show json",
        ("show", "{decided}", "--json"),
        json=True,
        why=JSON,
    ),
    Route(
        "show unknown",
        ("show", "cnry99zz"),
        why=ERROR,
    ),
    Route("agents", ("agents", "--all", "--everywhere", "--since", "2026-10-01"), ("typed",)),
    Route(
        "agents id",
        ("agents", "--id", "cnry99zz"),
        why=ERROR,
    ),
    Route(
        "agents json",
        ("agents", "--json"),
        json=True,
        why=JSON,
    ),
    Route(
        "resume",
        ("resume", "cnry99zz"),
        why=ERROR,
    ),
    Route(
        "resume json",
        ("resume", "cnry99zz", "--json"),
        json=True,
        why=ERROR,
    ),
    Route(
        "whats-new",
        ("whats-new", "--json", "--since", "2026-10-01"),
        json=True,
        why=JSON,
    ),
    Route(
        "whats-new json",
        ("whats-new", "--json"),
        json=True,
        why=JSON,
    ),
    Route(
        "forget",
        ("forget", "{decided}", "--yes"),
        why=ACTION,
    ),
    Route(
        "unforget",
        ("unforget", "{decided}", "--yes"),
        why=ACTION,
    ),
    Route(
        "erase",
        ("erase", "cnry99zz", "--yes"),
        why=ACTION,
    ),
    Route(
        "install",
        ("install", "--here", "--status-style"),
        why=ACTION,
    ),
    Route(
        "install codex",
        ("install", "--codex"),
        why=ACTION,
    ),
    Route(
        "install hooks",
        ("install", "--here", "--hooks"),
        why=ACTION,
    ),
    Route(
        "uninstall",
        ("uninstall", "--here"),
        why=ACTION,
    ),
    Route(
        "uninstall codex",
        ("uninstall", "--codex"),
        why=ACTION,
    ),
    Route(
        "uninstall hooks only",
        ("uninstall", "--hooks-only", "--here"),
        why=ACTION,
    ),
    Route(
        "uninstall global",
        ("uninstall", "--global"),
        why=ACTION,
    ),
    Route(
        "update",
        ("update",),
        why=ERROR,  # with no terminal the command refuses before it runs any package manager
    ),
    Route(
        "update changes",
        ("update", "--changes-since", "0.3.0"),
        why=ACTION,
    ),
    Route(
        "ignore",
        ("ignore", "/nonexistent/cnry99"),
        why=ACTION,
    ),
    Route(
        "bad flag",
        ("status", "--cnry99"),
        why=ERROR,
    ),
    Route(
        "unknown command",
        ("cnry99cmd",),
        why=ERROR,
    ),
    Route(
        "version",
        ("--version",),
        why=ERROR,
    ),
    Route(
        "help",
        ("--help",),
        why=ERROR,
    ),
    Route("hook", ("hook",), ("decided", "now", "rule"), stdin="{hook}"),
    Route(
        "prompt",
        ("prompt",),
        stdin="{prompt}",
        why=COUNTS,
    ),
    Route(
        "stop",
        ("stop",),
        stdin="{stop}",
        why=COUNTS,
    ),
    # last, since an added note becomes the newest one and moves what the hook shows
    Route("export", ("export", "x", "-o", "y"), why=ERROR),
    Route("export overwrite", ("export", "x", "--overwrite"), why=ERROR),
    Route("export generate", ("export", "x", "--generate-passphrase"), why=ERROR),
    Route("export typed", ("export", "x", "--type-passphrase"), stdin="a\na\n", why=ERROR),
    Route("export output", ("export", "x", "--output", "y"), why=ERROR),
    Route("export file", ("export", "x", "--passphrase-file", "z"), why=ERROR),
    Route("import", ("import", "m", "--project", "p"), why=ERROR),
    Route("import file", ("import", "m", "--passphrase-file", "z"), why=ERROR),
    Route("rules", ("rules", "nosuch"), why=ERROR),
    Route("rules project", ("rules", "cnryproj"), why=COUNTS),
    Route("attribution", ("attribution", "preview"), why=COUNTS),
    Route("attribution apply", ("attribution", "apply", "nosuch"), why=ERROR),
    Route("accept", ("accept", "r00000000", "--yes"), why=ERROR),
    Route("todo", ("todo", "--project", "cnryproj"), why=COUNTS),
    Route("todo done", ("todo", "--done", "--project", "cnryproj"), why=COUNTS),
    Route("todo json", ("todo", "--json", "--project", "cnryproj"), json=True, why=JSON),
    # an add that is refused, since a stored item has a new random ID on every run
    Route("todo add", ("todo", "add", "", "--project", "cnryproj"), why=ERROR),
    Route("todo close", ("todo", "done", "t00000000", "--project", "cnryproj"), why=ERROR),
    Route("todo reopen", ("todo", "reopen", "t00000000", "--project", "cnryproj"), why=ERROR),
    Route("todo edit", ("todo", "edit", "t00000000", "New words"), why=ERROR),
    Route("todo remove", ("todo", "remove", "t00000000", "--yes"), why=ERROR),
    Route(
        "gate",
        (
            "gate",
            "cnryproj",
            "main",
            "nosuch",
            "pass",
            "--sha",
            "abc123",
            "--link",
            "https://example.com/x",
            "--note",
            "ok",
        ),
        why=ERROR,
    ),
    Route("board json", ("board", "--json", "--all", "--port", "0"), json=True, why=JSON),
    Route("add", ("add", "now", "Has a colon: here", "--project", "cnryproj"), why=ERROR),
    Route(
        "add rule",
        ("add", "rule", "Has a colon: here", "--json", "--project", "cnryproj"),
        why=ERROR,
    ),
)
HOOK_EVENTS = ("hook", "prompt", "stop")

# Flag combinations that change what a screen shows, each run together by some route.
PAIRS = (
    ("search", "--json", "--rich"),
    ("status", "--json", "--rich"),
    ("show", "--json", "--rich"),
    ("status", "--tests", "--with-unclear"),
)
