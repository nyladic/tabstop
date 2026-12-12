"""The command catalogue and the grouped guide behind `tabstop --help`."""

from tabstop import __version__ as VERSION  # noqa: F401 (main and the tests read it here)
from tabstop.render import grid, text

ISSUES = "https://github.com/nyladic/tabstop/issues"


PITCH = (
    "Tabstop keeps track of where each of your projects stopped, and new Claude Code sessions "
    "start knowing it. It is for developers who use Claude Code and Codex, and it shows tests and "
    "commits with no model call. It is in alpha, and the context it adds to a Claude Code session "
    "uses that session's tokens."
)


JSON_COMMANDS = (
    "board",
    "status",
    "check",
    "search",
    "show",
    "agents",
    "resume",
    "folders",
    "whats-new",
    "todo",
    "add",
)


COMMANDS = {
    "gate": (
        "record a gate result for a commit",
        "Record evidence for one project, branch and commit without reading transcripts or "
        "calling a model. The required sha keeps old passes from appearing on a new revision.",
        "tabstop gate shop feature green pass --sha abc123\n  "
        'tabstop gate shop feature review fail --sha abc123 --note "Needs a fix"',
    ),
    "board": (
        "show each change and its recorded gates",
        "Serve a private read-only page on 127.0.0.1 that refreshes every 5 seconds until Ctrl-C. "
        "Keep its address private, or use --json for one snapshot without a server.",
        "tabstop board\n  tabstop board --port 9000\n  tabstop board --json --all",
    ),
    "attribution": (
        "file older notes under the projects they were about",
        "Look at the conversations older notes came from, and show which projects each would be "
        "filed under. Nothing changes until you apply the token it prints.",
        "tabstop attribution preview\n  tabstop attribution apply TOKEN",
    ),
    "status": (
        "one project in full",
        "Show one project's current work, which is where it stopped, its tests, and the newest "
        "decisions, rules and commits. Uses the current folder's project when none is named.",
        "tabstop status\n  tabstop status shop --decisions",
    ),
    "check": (
        "were the tests run after the last edit",
        "Say whether a recorded passing test run came after the last recorded edit, from "
        "Claude Code or Codex, which is evidence, not proof, and edits a shell command made are "
        "not seen. Exits 0 when it did or no "
        "code edit is recorded, 1 when a code edit has no passing run after it or the newest run "
        "after the last edit failed, and 2 on an error.",
        "tabstop check\n  tabstop check shop --json",
    ),
    "agents": (
        "what each agent did today, with its proof",
        "List today's agent runs, or those since a date, each with its state, edits, git changes "
        "and test evidence. Name a project to list only its runs, or an agent's id to read one run "
        "in full.",
        "tabstop agents\n  tabstop agents shop --since yesterday",
    ),
    "resume": (
        "where one agent stopped, and how to carry its work on",
        "Show where one agent run stopped, from recorded facts and with no model, with the "
        "agent-snapshot restore command and a brief to paste into a new agent. Give the id "
        "tabstop agents shows, or at least the first 4 characters of the full id.",
        "tabstop resume k7m2x9q\n  tabstop resume k7m2x9q --json",
    ),
    "folders": (
        "list the folders Tabstop is turned on for",
        "List each project Tabstop is turned on for, with whether the plugin or a settings file "
        "runs its hooks and how many git worktrees it has.",
        "tabstop folders\n  tabstop folders --all",
    ),
    "search": (
        "find anything said",
        "Find the messages and notes that contain every word, newest first, with their IDs. Common "
        "words such as what, did and we are ignored, so you can ask in English.",
        "tabstop search what did we decide about sqlite\n  tabstop search -- --global",
    ),
    "whats-new": (
        "a JSON change feed, what changed since a cursor",
        "Print the notes and test runs recorded after a cursor, oldest first, as JSON only. "
        "Pass back the cursor it prints to get only what came after it.",
        "tabstop whats-new --json\n  tabstop whats-new --json --since c1.2f.0.41",
    ),
    "show": (
        "read the whole turn a message belongs to",
        "Print the whole turn a message from search belongs to, without tool calls, and the "
        "command that resumes its session.",
        "tabstop show d1a2b3c4d5e6f70",
    ),
    "todo": (
        "a small to-do list for a project",
        "Keep a short list of things to do for a project, with no model call. Run it alone to "
        "see the open items, or give add, done, reopen, edit or remove with an ID or text.",
        'tabstop todo add "Ask the bank about the invoice"\n  tabstop todo done t4a1c09e2\n'
        "  tabstop todo --done --project shop",
    ),
    "add": (
        "record a now, decided or rule note by command",
        "Record a status note the way a session does, for a fact no session wrote down. The type "
        "is now, decided or rule, and the note follows the rules of a session's notes.",
        'tabstop add "The export works"\n  tabstop add rule "Never push on Friday"',
    ),
    "update": (
        "update Tabstop with uv or pipx, then say what changed",
        "Run the package manager that installed this copy, uv tool upgrade tabstop or pipx "
        "upgrade tabstop, then print the changelog sections since your old version. If it cannot "
        "tell which one installed it, it prints both commands and changes nothing.",
        "tabstop update",
    ),
    "install": (
        "turn on for one project folder",
        "Turn Tabstop on for one project folder, and add its hooks to Claude Code unless the "
        "plugin runs them. From then on Tabstop copies "
        "the text of your conversations there into its store on this computer.",
        "tabstop install ~/projects/shop\n  tabstop install -- -odd",
    ),
    "uninstall": (
        "turn off for one project folder. Your notes stay",
        "Remove Tabstop's hooks for one project folder. Your notes stay in the store.",
        "tabstop uninstall .\n  tabstop uninstall -- -odd",
    ),
    "ignore": (
        "keep a folder out of Tabstop, permanently",
        "Keep a folder out of Tabstop for good, and there is no undo. Nothing new from it is "
        "stored, turns already read that name it are deleted, and older ones stop showing.",
        "tabstop ignore ~/projects/private",
    ),
    "export": (
        "write one project's notes to an encrypted file",
        "Write a project's notes, rules, erases and to-do items to a file that only its passphrase "
        "opens, and print a made passphrase once. Messages, paths and test commands never go.",
        "tabstop export shop\n  tabstop export shop -o shop.tsb --passphrase-file pass.txt",
    ),
    "import": (
        "read an exported file into the matching project",
        "Open a file made by tabstop export, show what it would add to the project here with the "
        "same git remote, and write only after you type yes.",
        "tabstop import tabstop-2026-12-05.tsb\n  tabstop import shop.tsb --project shop",
    ),
    "rules": (
        "list the rules that came from a file",
        "List the rules an import brought and where each says it came from. None binds a session "
        "until you accept it.",
        "tabstop rules\n  tabstop rules shop",
    ),
    "accept": (
        "make a suggested rule your own",
        "Make one rule from tabstop rules a standing rule of its project, here only.",
        "tabstop accept r1a2b3c4d",
    ),
    "forget": (
        "a note is wrong",
        "Hide a wrong note and undo what it did. Its record stays, so unforget can bring it back.",
        "tabstop forget d1a2b3c4d5e6f70",
    ),
    "unforget": (
        "bring a forgotten note back",
        "Bring a forgotten note back, along with what it did.",
        "tabstop unforget d1a2b3c4d5e6f70",
    ),
    "erase": (
        "remove a note's text for good",
        "Remove a note's or message's text from Tabstop's store for good, with every note "
        "written in the same message. This cannot be undone.",
        "tabstop erase d1a2b3c4d5e6f70",
    ),
}


DOCS = "https://github.com/nyladic/tabstop/blob/main/docs/reference.md"

# The reference section each command's help links to, when it is not named after the command.
SECTIONS = {
    "gate": "gate-and-board",
    "board": "gate-and-board",
    "forget": "forget-unforget-erase",
    "unforget": "forget-unforget-erase",
    "erase": "forget-unforget-erase",
    "uninstall": "turn-it-off-and-uninstall",
    "folders": "install",
    "whats-new": "json-contract-2",
    "todo": "todo-and-add",
    "add": "todo-and-add",
    "export": "export-and-import",
    "import": "export-and-import",
    "rules": "export-and-import",
    "accept": "export-and-import",
}


def details(name: str) -> str:
    """The last line of a command's help, the reference section that holds the rest."""
    return f"Details are at {DOCS}#{SECTIONS.get(name, name)}"


PERSON_ONLY = (
    "forget",
    "unforget",
    "erase",
    "install",
    "uninstall",
    "ignore",
    "update",
    "export",
    "import",
    "accept",
)


GUIDE = (
    (
        "See where you stopped (no model call)",
        [
            ("status", "one project's current work"),
            ("check", "were the tests run after the last edit"),
            ("board", "each change and its recorded gates"),
            ("agents", "what each agent did, with its proof"),
            ("resume", "where an agent stopped, and how to carry on"),
            ("search", "find anything said"),
            ("show", "read the whole turn of a message"),
        ],
    ),
    (
        "Keep notes and a to-do list (no model call)",
        [
            ("todo", "a small to-do list for a project"),
            ("add", "record a now, decided or rule note"),
            ("gate", "record a gate result for a commit"),
        ],
    ),
    (
        "Move a project to another machine (no network)",
        [
            ("export", "write a project's notes to an encrypted file"),
            ("import", "read that file on the other machine"),
            ("rules", "list rules that came from a file"),
            ("accept", "make a suggested rule your own"),
        ],
    ),
    (
        "Set up",
        [
            ("install", "turn it on"),
            ("uninstall", "turn it off, your notes stay"),
            ("folders", "list where it is on"),
            ("update", "update with uv or pipx"),
            ("ignore", "keep a folder out"),
            ("attribution", "file older notes by project"),
        ],
    ),
    (
        "Fix a note",
        [
            ("forget", "hide a wrong note"),
            ("unforget", "bring it back"),
            ("erase", "remove text for good"),
        ],
    ),
    (
        "For programs",
        [
            ("--json", "other programs and scripts read it"),
            ("whats-new", "a JSON change feed since a cursor"),
        ],
    ),
    (
        "Options",
        [
            ("--all", "with no command, also show test folders and projects with no notes"),
            ("--version", "print the version"),
            ("-h, --help", "show this help. tabstop help <command> shows one command's help"),
        ],
    ),
    (
        "Environment",
        [
            ("TABSTOP_DB", "the store file, by default ~/.local/share/tabstop/tabstop.db"),
            ("NO_COLOR", "any non-empty value turns colour off"),
            ("CLAUDE_CONFIG_DIR", "Claude Code's folder, by default ~/.claude"),
            ("CODEX_HOME", "Codex CLI's folder, by default ~/.codex"),
            ("TABSTOP_OFF", "set to 1, the hooks do nothing"),
        ],
    ),
    (
        "Exit codes",
        [
            ("0", "it worked"),
            ("1", "a check found a problem, such as tabstop check with untested edits"),
            ("2", "a usage error, or a project, ID or folder that was not found"),
        ],
    ),
    (
        "If something looks wrong",
        [
            ("wrong note", "tabstop forget <id>"),
            ("old notes", "ask the session to update them, or restart it"),
            ("a ! line", "it names what to do next"),
            ("stuck", ISSUES),
        ],
    ),
)


def _entry(lay, label: str, note: str) -> list[str]:
    """One row of the guide. A label too wide for its column is followed by two spaces and its
    text, so no line is indented."""
    if text.cells(label) > grid.LABEL - 2:  # two spaces always part a label from its text
        line = f"{label}  {note}"
        return (
            [line] if text.cells(line) <= lay.width else [label, *text.wrap_cells(note, lay.width)]
        )
    return lay.sentence(note, label)


def guide(style=text.plain, width: int = grid.MAX_WIDTH) -> str:
    """Return the grouped guide that `tabstop --help` prints."""
    lay = grid.Grid(width, 0, style)
    groups = [
        [
            "Press Tab, see where you stopped.",
            *text.wrap_cells(PITCH, width),
        ],
        text.wrap_cells(
            "Run tabstop alone to see every project and where it stands, or tabstop <command>.",
            width,
        ),
    ]
    for heading, entries in GUIDE:
        bold = [style("heading", line) for line in text.wrap_cells(heading, width)]
        groups.append(bold + [line for label, note in entries for line in _entry(lay, label, note)])
    return (
        "\n".join(grid.blocks(grid.title("help", ["every command"], width, style), *groups)) + "\n"
    )
