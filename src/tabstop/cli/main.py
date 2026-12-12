"""Parse the command line and dispatch to the command that runs it."""

import argparse
import difflib
import os
import re
import sqlite3
import sys
import textwrap
from datetime import datetime, timezone
from typing import NoReturn

from tabstop.cli import emit
from tabstop.cli.help import COMMANDS, JSON_COMMANDS, PERSON_ONLY, PITCH, VERSION, details, guide
from tabstop.cli.output import (
    INTERNAL,
    STARTED,
    ReadProgress,
    contract_error,
    contract_mode,
    fail,
    fail_as_raised,
    fail_message,
    raised_text,
    say,
    screen_width,
    set_contract_mode,
    set_json_document,
    set_json_mode,
    show_json,
    styler,
)
from tabstop.core import projects
from tabstop.hooks.catchup import imports_root, stop, transcripts_root
from tabstop.hooks.guard import record_hook_failure
from tabstop.hooks.prompt import prompt
from tabstop.hooks.session import hook
from tabstop.ingest import reader
from tabstop.render import text
from tabstop.store import connection, errors, gates, scope
from tabstop.store import reader as store_reader


class Formatter(argparse.RawDescriptionHelpFormatter):
    """Help with no indent, laid out at the screen width."""

    def __init__(self, prog: str) -> None:
        super().__init__(prog, indent_increment=0, max_help_position=14, width=screen_width())


CONTRACT_COMMANDS = ("status", "search", "show", "whats-new")


def contract_call(arguments: list[str]) -> bool:
    """Whether this is one of the four calls of JSON contract 2, which answer in documents. The
    options may come before the command too, as in `tabstop --json status`."""
    ended = arguments[: arguments.index("--")] if "--" in arguments else arguments
    at = next((n for n, word in enumerate(ended) if not word.startswith("-")), None)
    if at is None or ended[at] not in CONTRACT_COMMANDS:
        return False
    flags = ended[:at] + ended[at + 1 :]
    return "--json" in flags and "--rich" not in flags


class Parser(argparse.ArgumentParser):
    """Report a wrong command line in Tabstop's style, with the usual exit code."""

    def __init__(self, *args, **kwargs) -> None:
        if sys.version_info >= (3, 14):  # Tabstop styles its own help, never argparse's colours
            kwargs["color"] = False
        super().__init__(*args, **kwargs)

    def format_help(self) -> str:
        """The top-level help is the grouped guide; each command keeps its own usage."""
        if self.prog == "tabstop":
            return guide(styler(emit.stdout()), screen_width())
        style = styler(emit.stdout())
        return re.sub(
            r"^(usage|positional arguments|options|examples):",
            lambda found: style("heading", found.group(0).capitalize()),
            super().format_help(),
            flags=re.M,
        )

    def print_help(self, file=None) -> None:
        if contract_mode():  # a contract call answers in a document, never in usage text
            contract_error("bad_request", "help is not available on a JSON call")
        super().print_help(file)

    def error(self, message: str, suggestion: str = "") -> NoReturn:
        if contract_mode():
            contract_error("bad_request", message)
        emit.line(text.printable(sentence(message)), file=emit.stderr())
        emit.line(self.format_usage().rstrip(), file=emit.stderr())
        if suggestion:
            emit.line(f"Did you mean {text.printable(suggestion)}?", file=emit.stderr())
        emit.line(f"Run {self.prog} --help for details.", file=emit.stderr())
        sys.exit(2)


# argparse's own messages, said as plain sentences: (its wording, ours).
ARGPARSE_WORDS = (
    (re.compile(r"^the following arguments are required: (.*)$"), r"Give \1"),
    (re.compile(r"^argument (\S+): expected one argument$"), r"\1 needs a value"),
    (
        re.compile(r"^argument (\S+): invalid choice: (.*) \(choose from (.*)\)$"),
        r"\2 is not a choice for \1. Choose from \3",
    ),
    (re.compile(r"^argument (\S+): not allowed with argument (\S+)$"), r"\1 does not go with \2"),
    (re.compile(r"^argument (\S+): (.*)$"), r"\1 \2"),
    (re.compile(r"^ambiguous option: (.*)$"), r"\1 is ambiguous"),
)


def sentence(message: str) -> str:
    """One usage error as a sentence: argparse's wording made plain, a capital, a full stop."""
    for pattern, ours in ARGPARSE_WORDS:
        if pattern.match(message):
            message = pattern.sub(ours, message)
            break
    message = message.rstrip(". ")
    return message[:1].upper() + message[1:] + "."


def build_parser() -> tuple[Parser, dict[str, Parser]]:
    """Describe every command, so each one answers --help without touching the store."""
    parser = Parser(
        prog="tabstop",
        usage="tabstop [--json] [--all] [<command>] ...",
        description=PITCH,
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"tabstop {VERSION}")
    parser.add_argument(
        "--json", action="store_true", help="with no command, print the projects as one JSON object"
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="all_projects",
        help="with no command, include test folders and projects with no notes",
    )
    commands = parser.add_subparsers(dest="command", help=argparse.SUPPRESS, parser_class=Parser)
    subs = {}
    for name, (_, description, examples) in COMMANDS.items():
        subs[name] = commands.add_parser(
            name,
            prog=f"tabstop {name}",
            description=textwrap.fill(description, screen_width()),
            epilog="examples:\n" + examples.replace("\n  ", "\n") + "\n\n" + details(name),
            formatter_class=Formatter,
            allow_abbrev=False,
        )
    for name in (name for name in JSON_COMMANDS if name in subs):
        subs[name].add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help="print one JSON object instead of text",
        )
    add_reading_arguments(subs)
    add_action_arguments(subs)
    add_todo_arguments(subs)
    add_board_arguments(subs)
    add_transfer_arguments(subs)
    add_attribution_arguments(subs)
    return parser, subs


def add_board_arguments(subs: dict[str, Parser]) -> None:
    gate = subs["gate"]
    gate.add_argument("project", help="the project's name")
    gate.add_argument("branch", help="the branch name")
    gate.add_argument("gate", help=f"the gate, one of {', '.join(gates.GATES)}")
    gate.add_argument(
        "state",
        help=(
            f"the result, one of {', '.join(gates.STATES[:-1])}, or "
            f"{gates.STATES[-1]} for any gate except {gates.NO_SKIP}"
        ),
    )
    gate.add_argument("--sha", required=True, help="the commit this evidence is for")
    gate.add_argument("--link", help="an HTTPS evidence address")
    gate.add_argument("--note", help="a short note about the result")
    subs["board"].add_argument(
        "--port", type=int, default=8791, help="the loopback port, by default 8791"
    )
    subs["board"].add_argument(
        "--all",
        action="store_true",
        dest="all_changes",
        help="also show revisions completed more than 7 days ago",
    )


def add_attribution_arguments(subs: dict[str, Parser]) -> None:
    actions = subs["attribution"].add_subparsers(dest="attribution_action", required=True)
    actions.add_parser("preview", allow_abbrev=False)
    apply = actions.add_parser("apply", allow_abbrev=False)
    apply.add_argument("token")


def add_transfer_arguments(subs: dict[str, Parser]) -> None:
    """Add the options of export, import, rules and accept."""
    export = subs["export"]
    export.add_argument(
        "project", nargs="?", help="the project's name, instead of the current folder's"
    )
    export.add_argument(
        "-o", "--output", help="the file to write, tabstop- and today's date by default"
    )
    export.add_argument("--overwrite", action="store_true", help="replace the file if it exists")
    ways = export.add_mutually_exclusive_group()
    ways.add_argument(
        "--generate-passphrase",
        action="store_true",
        help="make a passphrase and print it once (the default)",
    )
    ways.add_argument("--passphrase-file", help="read the passphrase from this file")
    ways.add_argument(
        "--type-passphrase", action="store_true", help="type a passphrase, twice, at the terminal"
    )
    load = subs["import"]
    load.add_argument("file", help="the bundle file to import")
    load.add_argument(
        "--project", help="the project here it belongs to, when its remote cannot say"
    )
    load.add_argument("--passphrase-file", help="read the passphrase from this file")
    subs["rules"].add_argument("project", nargs="?", help="the project's name")
    subs["accept"].add_argument("id", help="the ID of a suggested rule")
    subs["accept"].add_argument("--yes", action="store_true", help="skip the question")


def add_todo_arguments(subs: dict[str, Parser]) -> None:
    """Add the options of todo and add. Both name their project the same way."""
    for name in ("todo", "add"):
        subs[name].add_argument(
            "--project", help="the project's name, instead of the current folder's"
        )
    subs["todo"].add_argument(
        "words",
        nargs="*",
        help='add, done, reopen, edit or remove, then an ID or "text"',
    )
    subs["todo"].add_argument("--done", action="store_true", help="also list the closed items")
    subs["todo"].add_argument(
        "--yes", action="store_true", help="with remove, skip the question, for scripts"
    )
    subs["add"].add_argument("words", nargs="+", help='now, decided or rule, then "text"')


def add_reading_arguments(subs: dict[str, Parser]) -> None:
    """Add the options of the commands that read: status, search, show and whats-new."""
    subs["check"].add_argument("project", nargs="?", help="the project's name")
    subs["status"].add_argument("project", nargs="?", help="the project's name")
    subs["status"].add_argument(
        "--all",
        action="store_true",
        dest="all_notes",
        help="show every row, or every row of the sections you name",
    )
    for section in ("progress", "problems", "decisions", "rules", "commits", "tests"):
        subs["status"].add_argument(
            f"--{section}",
            action="append_const",
            const=section,
            dest="sections",
            help=f"show only the {'test runs' if section == 'tests' else section}, newest 5",
        )
    subs["status"].add_argument(
        "--with-unclear",
        action="store_true",
        help="with --tests or --all, also list test runs with no result in their output",
    )
    add_agents_arguments(subs["agents"])
    subs["folders"].add_argument(
        "--all", action="store_true", dest="all_rows", help="list every git worktree"
    )
    subs["resume"].add_argument("id", help="an agent's id as tabstop agents shows it, or its start")
    subs["search"].add_argument("words", nargs="+", help="words to look for")
    subs["search"].add_argument(
        "--all",
        action="store_true",
        dest="everywhere",
        help="look in every project, even from inside one",
    )
    subs["search"].add_argument(
        "--full", action="store_true", help="list every result, not the first three of each kind"
    )
    subs["search"].add_argument(
        "--scripts", action="store_true", help="include sessions run by scripts"
    )
    subs["search"].add_argument("--sources", action="store_true", help=argparse.SUPPRESS)
    subs["show"].add_argument("id", help="the ID shown by search or status")
    for name in ("status", "search", "show"):
        subs[name].add_argument(
            "--rich",
            action="store_true",
            help="with --json, every item in full, as the other commands print it, not the "
            "short form a reader program reads",
        )
    subs["whats-new"].add_argument("--since", help="the cursor the last call printed")


def add_agents_arguments(sub: Parser) -> None:
    sub.add_argument("word", nargs="?", help="a project's name, or an agent's id")
    sub.add_argument(
        "--since", help="start at YYYY-MM-DD, yesterday or last-week, or today by default"
    )
    sub.add_argument(
        "--everywhere", action="store_true", help="ignore the current folder's project"
    )
    sub.add_argument("--all", action="store_true", dest="all_rows", help="show every row")
    sub.add_argument("--id", help="read the word as an agent id, never a project")


def add_action_arguments(subs: dict[str, Parser]) -> None:
    """Add the options of the commands that change something."""
    for name in ("install", "uninstall"):
        subs[name].add_argument("folder", nargs="*", help="one project folder, . or a path")
        subs[name].add_argument(
            "--here", action="store_true", help="the current folder (same as .)"
        )
        subs[name].add_argument(
            "--codex",
            action="store_true",
            help=(
                "also read Codex CLI sessions beside Claude Code's, which are its session list "
                "and the sessions of your chosen projects"
                if name == "install"
                else "stop reading the selected Codex home. Other registered homes stay on, "
                "and so do Claude Code's sessions"
            ),
        )
    subs["install"].add_argument(
        "--status-style",
        action="store_true",
        help="also make Claude Code reply in short status lines in this folder",
    )
    subs["install"].add_argument(
        "--hooks",
        action="store_true",
        dest="hooks",
        help="write the hooks to the settings without asking whether the plugin is on, for when "
        "Tabstop could not ask",
    )
    subs["uninstall"].add_argument(
        "--global",
        action="store_true",
        dest="everywhere",
        help="remove an older install that read every project",
    )
    subs["uninstall"].add_argument(
        "--hooks-only",
        action="store_true",
        dest="hooks_only",
        help="remove only the hooks from the settings and keep Tabstop on for the project, "
        "for when the plugin's hooks do the work",
    )
    subs["ignore"].add_argument("folder", help="the folder to keep out")
    subs["update"].add_argument("--changes-since", help=argparse.SUPPRESS)
    for name in ("forget", "unforget", "erase"):
        subs[name].add_argument("id", help="the ID shown by status or search")
    for name in ("forget", "unforget", "erase"):
        subs[name].add_argument("--yes", action="store_true", help="skip the question, for scripts")


def run() -> None:
    """Run one command. Reading comes first, so what is printed is current."""
    arguments = sys.argv[1:]
    if run_hook_command(arguments):
        return
    contract = contract_call(arguments)
    set_contract_mode(contract)
    parser, subs = build_parser()
    if arguments[:1] == ["help"]:
        show_help(parser, subs, arguments[1:])
        return
    if arguments[:1] == ["version"]:
        emit.line(f"tabstop {VERSION}")
        return
    options = parse_options(parser, subs, arguments)
    command = options.command or "overview"
    as_json = getattr(options, "json", False)
    set_json_mode(as_json)
    set_json_document(command)
    check_options(subs, command, options, as_json, arguments)
    exit_code = 3 if contract else 2  # an error exits 2, or 3 on a contract call
    try:
        dispatch(command, options, as_json)
    except BrokenPipeError:
        raise
    except (OSError, sqlite3.Error):
        fail(
            "Tabstop could not open or write its store",
            "Check that the file is writable and not in use, then run this again.",
            code=exit_code,
        )
    except errors.SchemaMismatch:
        fail_message(
            "the store was made by another version of Tabstop" if contract else raised_text(),
            code=exit_code,
        )
    except errors.UnknownRef:
        fail_as_raised(exit_code)
    except Exception:
        if not contract:
            raise
        contract_error("internal", INTERNAL)
    finally:
        set_contract_mode(False)
        set_json_document("")
        set_json_mode(False)  # a program that runs a command twice must not stay in JSON mode


def show_help(parser: Parser, subs: dict[str, Parser], words: list[str]) -> None:
    """`tabstop help` prints the guide, and `tabstop help <command>` that command's own help."""
    if not words:
        parser.print_help()
        return
    name = words[0]
    if len(words) > 1:
        parser.error(f"tabstop help takes one command, not {' '.join(words)}")
    if name in subs:
        subs[name].print_help()
        return
    close = difflib.get_close_matches(name, list(COMMANDS), n=1, cutoff=0.6)
    parser.error(f"Tabstop has no command '{name}'", f"tabstop help {close[0]}" if close else "")


def run_hook_command(arguments: list[str]) -> bool:
    """Handle the commands Claude Code's hooks call. They load nothing else."""
    if arguments not in (["hook"], ["prompt"], ["stop"], ["read"]):
        return False
    if arguments != ["read"] and os.environ.get("TABSTOP_OFF") == "1":
        return True
    try:  # a hook never fails loudly: a newer store or any other fault ends it quietly
        if arguments == ["read"]:
            reader.run()
        else:
            {"hook": hook, "prompt": prompt, "stop": stop}[arguments[0]](sys.stdin.read())
    except Exception:
        record_hook_failure(arguments[0])
    return True


def parse_options(parser: Parser, subs: dict[str, Parser], arguments: list[str]):
    if arguments and not arguments[0].startswith("-") and arguments[0] not in subs:
        nearby = difflib.get_close_matches(arguments[0], [*COMMANDS, "help"], n=1, cutoff=0.6)
        parser.error(
            f"Tabstop has no command '{arguments[0]}'", f"tabstop {nearby[0]}" if nearby else ""
        )
    options, extra = parser.parse_known_args(arguments)
    if extra:
        owner = subs.get(options.command, parser)
        flags = [flag for action in owner._actions for flag in action.option_strings]
        close = next(
            (
                found[0]
                for word in extra
                if word.startswith("-")
                and (found := difflib.get_close_matches(word.split("=")[0], flags, n=1, cutoff=0.6))
            ),
            "",
        )
        owner.error(
            f"Tabstop does not know {' '.join(extra)}",
            f"tabstop {options.command} {close}".replace("  ", " ")
            if close and options.command
            else close,
        )
    return options


def check_options(subs, command: str, options, as_json: bool, arguments: list[str]) -> None:
    """Refuse combinations of options that make no sense, and commands a tool must not run."""
    if command == "whats-new" and not as_json:
        subs[command].error("whats-new prints JSON only, so add --json")
    if getattr(options, "rich", False) and not as_json:
        subs[command].error("--rich goes with --json")
    if as_json and command not in (*JSON_COMMANDS, "overview"):
        names = ["tabstop", *JSON_COMMANDS]
        subs[command].error(f"--json works with {', '.join(names[:-1])} and {names[-1]}")
    if (
        command == "status"
        and options.with_unclear
        and not options.all_notes
        and "tests" not in (options.sections or ())
    ):
        subs["status"].error("--with-unclear goes with --tests or --all")
    if command in ("install", "uninstall") and options.here and options.folder:
        subs[command].error("give a folder or --here, not both")
    if (
        command == "uninstall"
        and options.hooks_only
        and not (options.folder or options.here or options.everywhere)
    ):
        subs[command].error("--hooks-only goes with a folder, --here or --global")
    if command == "install" and options.status_style and not (options.folder or options.here):
        subs[command].error("--status-style goes with a folder or --here")
    if guarded(command, options) and not sys.stdin.isatty():
        fail(
            f"Tabstop runs {command} only when its input is a terminal",
            f"{GUARD_WHY}\nRun this in your own terminal.\n  tabstop",
            arguments,
        )


GUARD_WHY = "This keeps an agent from changing your notes or settings for you."


def guarded(command: str, options) -> bool:
    """The commands only a person at a terminal may run: those that change notes or settings."""
    if command == "update" and getattr(options, "changes_since", None):
        return False  # the new copy only reads its changelog, and a program starts it
    if command == "attribution":
        return options.attribution_action == "apply"
    return command in PERSON_ONLY


def dispatch(command: str, options, as_json: bool) -> None:
    """Run one command. Each command's module loads only when it is used."""
    if command == "board":
        from tabstop.cli.commands.board import board

        board(options, as_json)
    elif command == "gate":
        from tabstop.cli.commands.gate import gate

        db = connection.connect()
        try:
            gate(db, options)
        finally:
            db.close()
    elif command in ("install", "uninstall"):
        from tabstop.cli.commands.install import switch

        switch(command, options)
    elif command == "attribution":
        from tabstop.cli.commands.attribution import run

        run(options)
    elif command == "folders":
        from tabstop.cli.commands.folders import folders

        folders(as_json, options.all_rows)
    elif command == "update":
        from tabstop.cli.commands.update import update

        update(options.changes_since)
    elif command == "ignore":
        from tabstop.cli.commands.ignore import keep_out

        keep_out(options.folder)
    else:
        run_with_store(command, options, as_json)


def refuse_while_off(db, command: str) -> None:
    """End a command that has nothing to show while Tabstop is on for no folder."""
    from tabstop.cli.commands.status import KEPT, TURN_ON_AGAIN, holds_notes

    if contract_mode():
        contract_error("not_ready", "Tabstop is not installed in any folder")
    if command in (
        "check",
        "agents",
        "resume",
        "todo",
        "add",
        "export",
        "import",
        "rules",
        "accept",
    ):  # nothing was read, so nothing can be said
        if holds_notes(db):
            fail(KEPT, TURN_ON_AGAIN, code=2)
        fail(
            "Tabstop is off, so it has read nothing",
            "To turn it on here, run tabstop install --here.",
            code=2,
        )


UPGRADE = "The store is from an older Tabstop, so run any plain tabstop command once to upgrade it"


def run_contract(command: str, options, as_json: bool) -> None:
    """Answer a contract call from what hooks and other commands stored. The store is opened for
    reading alone, so the call writes nothing, and a store that first needs an upgrade is refused
    as it is. Lock waits end inside the reader program's 10 seconds."""
    from tabstop.store.errors import Outdated

    try:
        db = connection.read_only(deadline=STARTED + 8.0)
    except Outdated:
        contract_error("not_ready", UPGRADE)
    if db is None or not scope.scope_folders(db):
        contract_error("not_ready", "Tabstop is not installed in any folder")
    run_command(db, command, options, as_json)


def run_with_store(command: str, options, as_json: bool) -> None:  # noqa: PLR0912 - one flat command dispatch
    from tabstop.cli.commands.status import first_run_line, off_data, off_message
    from tabstop.store import migrations

    if contract_mode():
        run_contract(command, options, as_json)
        return
    db = connection.connect()
    if command not in ("forget", "unforget", "erase") and not scope.scope_folders(db):
        refuse_while_off(db, command)
        show_json(off_data(db)) if as_json else say(off_message(db))
        return
    migrations.name_store(db)
    first_run = not db.execute("SELECT 1 FROM sources LIMIT 1").fetchone()
    if first_run and history_to_read(db):
        emit.line(
            "Reading your Claude Code transcripts on this computer for the first time.",
            file=emit.stderr(),
        )
    with_agents = command in ("agents", "resume", "check", "status", "overview")
    whole = command in (
        "agents",
        "resume",
        "check",
    )  # these show agent history, so they wait for all of it
    progress = ReadProgress()
    lock = reader.try_lock(db)  # held while this command reads, so no background reader races it
    try:
        if lock is None:
            reader.follow(db, progress, history=whole)
        else:
            reader.not_catching_up(db)
        store_reader.read_all(
            db, transcripts_root(), subagents=with_agents, on_progress=progress, replays=whole
        )
    finally:
        progress.close()
        if lock is not None:
            os.close(lock)
    waiting = migrations.parked_runs(db)
    if not waiting and migrations.away_back(db):
        from tabstop.hooks.guard import SELF

        reader.start(SELF)  # a transcript is back, so the re-read can file what waited for it
    if whole and waiting:
        from tabstop.hooks.guard import SELF

        reader.start(SELF)  # the older runs it shows are checked in the background
        emit.line(parked_line(), file=emit.stderr())
    if not whole:
        # while the reader still lists what an update queued, its size is not known yet
        history = 0 if migrations.relist_owed(db) else store_reader.history_left(db)
        if history or migrations.relist_owed(db) or waiting:
            from tabstop.hooks.guard import SELF

            reader.start(SELF)  # after the lock is let go, so the reader can take it
            line = history_line(history) if history or not waiting else parked_line()
            emit.line(line, file=emit.stderr())
    store_reader.read_all(db, imports_root(), subagents=with_agents, replays=whole)
    from tabstop.store import codex_store

    for line in codex_store.read_all(db):
        emit.line(text.printable(line), file=emit.stderr())
    if first_run:
        first_run_line(db)
    run_command(db, command, options, as_json)


def history_to_read(db) -> bool:
    """True when Claude Code's history holds a folder this store would read. Folders there are named
    after the project path, every character that is not a letter or digit written as a dash."""
    folders = scope.scope_folders(db)
    try:
        names = [
            entry.name
            for entry in os.scandir(transcripts_root())
            if entry.is_dir(follow_symlinks=False)
        ]
    except OSError:
        return False
    if not names:
        return False
    if projects.EVERYTHING in folders:
        return True
    marks = [re.sub(r"[^A-Za-z0-9]", "-", folder) for folder in folders]
    return any(name.startswith(mark) for name in names for mark in marks)


def history_line(left: int) -> str:
    """What a command says while older agent history is still read in the background, after a
    first install or an update alike, so it assumes neither. 0 bytes means the files are still
    being listed, so no size is said."""
    size = f"{left / 1024**3:.1f} GB" if left >= 1024**3 else f"{max(left // 1024**2, 1)} MB"
    about = f", about {size}" if left else ""
    return (
        f"Reading older agent history in the background{about}. "
        "Agent and test lines from older sessions fill in when it is done."
    )


def parked_line() -> str:
    """What a command says while the test runs an older Tabstop filed wait to be checked."""
    return (
        "Checking where older test runs ran, in the background. "
        "They show in test lines once that is done."
    )


def run_command(db, command: str, options, as_json: bool) -> None:
    if as_json and command in CONTRACT_COMMANDS and not getattr(options, "rich", False):
        from tabstop.cli.commands.contract import answer

        answer(db, command, options)
        return
    now = datetime.now(timezone.utc)
    if command == "overview":
        from tabstop.cli.commands.status import overview_command

        overview_command(db, as_json, options.all_projects)
    elif command == "status":
        from tabstop.cli.commands.status import status

        status(
            db,
            options.project or "",
            now,
            as_json,
            getattr(options, "all_notes", False),
            tuple(getattr(options, "sections", None) or ()),
            getattr(options, "with_unclear", False),
        )
    elif command in ("todo", "add"):
        from tabstop.cli.commands import todo as todo_commands

        getattr(todo_commands, command)(db, options, as_json)
    elif command in ("export", "import", "rules", "accept"):
        from tabstop.cli.commands import transfer

        getattr(transfer, "import_" if command == "import" else command)(db, options)
    elif command == "check":
        from tabstop.cli.commands.check import check

        check(db, options.project or "", as_json)
    elif command == "agents":
        from tabstop.cli.commands.agents import agents

        agents(db, options, as_json)
    elif command == "resume":
        from tabstop.cli.commands.resume import resume

        resume(db, options, as_json)
    else:
        run_other(db, command, options, as_json)


def run_other(db, command: str, options, as_json: bool) -> None:
    """The commands that name their own words: search, show and the fixes."""
    if command == "search":
        from tabstop.cli.commands.search import search

        search(
            db, " ".join(options.words), as_json, options.everywhere, options.scripts, options.full
        )
    elif command == "show":
        from tabstop.cli.commands.show import show

        show(db, options.id, as_json)
    else:
        from tabstop.cli.commands import edit

        if not edit.correct(db, command, options.id, getattr(options, "yes", False)):
            emit.flush()
            sys.exit(3)  # the erase is done in the store, but some imported copies are pending


def main() -> None:
    """Run the program, and end quietly when the user stops it or closes the pipe."""
    try:
        run()
        emit.flush()
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:
        emit.silence()
        sys.exit(0)
    except (OSError, sqlite3.Error):
        fail(
            "Tabstop could not open or write its store",
            "Check that the file is writable and not in use, then run this again.",
        )
