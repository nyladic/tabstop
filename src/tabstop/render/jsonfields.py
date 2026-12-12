"""The type of every field in a plain --json document, and the one place those documents are
cleaned.

A type says what a value is, so the right rule is used at the sink and nothing else is guessed.

- `id` and `name` are machine values and are emitted exactly. A folder or project name that
  holds a token-shaped secret is shown with it as `[redacted]`. A `path` is exact too, except
  that the home folder is written as ~, so no user name shows.
- `enum` is one of a fixed set of words, `time` a timestamp or a day, `count` a number and `flag` a
  true or false, and these pass as they are.
- `prose`, `excerpt` and `command` are words from a person, an AI or a command line. They are
  cleaned with their profile in `core/textclean.py`. A type may name another profile after a colon,
  as `prose:FULL` for the whole stored text of a message.

A `?` after a type means the value may be null. A path is dotted, and `[]` stands for each member
of a list. A command offered to be run, such as `restore` or `resume`, and a search word the person
typed are `name` values, since folding the spaces in a quoted path would break the command and a
typed argument is never rewritten. A reader program keeps its own contract in
docs/json-contract.md and is not typed here.

Version 0.3.0 has no fields that list what was left to do. It also
cleans prose, excerpt and command values, and a display placeholder for a missing value, which the
text view needs, is `null` here (PLACEHOLDERS).
"""

from tabstop.core import textclean

TYPES = ("id", "name", "path", "enum", "time", "count", "flag", "prose", "excerpt", "command")
CLEANED = {"prose": "NOTE", "excerpt": "EXCERPT", "command": "COMMAND"}

NOTE = """
id id
type enum
text prose
day time
at time
project name
status enum
from_init flag
replacement_version count
labels[] enum
"""

TODO_ITEM = """
id id
text prose
who enum
done flag
added time
touched time
closed time?
"""

PROOF = """
state enum
passed_after_edit flag
edits_since_pass count
files[] path
more count
edited_at time?
run_at time?
passed_at time?
failed[] prose:LABEL
covers enum
docs_edits count
unnamed_edits count
"""

PROBLEMS = """
project name
kind enum
detail prose:DETAIL
refs[] id
at time?
"""

TESTS = """
state enum
passed_at time?
run_at time?
docs_edits count
"""

REPO = """
repo path
branch name?
at time
snapshot id
short id
head id?
ref name
store path
store_present flag
folder path
restore name
"""


def indent(block: str, prefix: str) -> str:
    return "\n".join(f"{prefix}{line}" for line in block.strip().splitlines() if line)


def under(prefix: str, block: str) -> str:
    return indent(block, f"{prefix}.")


def snapshots(prefix: str) -> str:
    return "\n".join(
        [f"{prefix}.known flag", under(f"{prefix}.repos[]", REPO), f"{prefix}.outside count"]
    )


def notes(prefix: str, extra: str = "") -> str:
    return under(prefix, NOTE + extra)


DOCUMENTS = {
    "board": """
board count
gates[] enum
changes[].project prose:LABEL
changes[].project_id id
changes[].branch prose:LABEL
changes[].sha prose:LABEL
changes[].now.id id
changes[].now.text prose
changes[].now.at time
changes[].gates[].gate enum
changes[].gates[].state enum?
changes[].gates[].id count?
changes[].gates[].at time?
changes[].gates[].note prose?
changes[].gates[].link prose:LABEL?
changes[].late[].sha prose:LABEL
changes[].late[].gate enum
changes[].late[].state enum
changes[].late[].id count
""",
    "overview": f"""
version count
projects[].project name
projects[].last_active time?
projects[].state prose?
projects[].problem_count count
projects[].from_init flag
projects[].last_commit prose:COMMIT?
{under("projects[].proof", PROOF)}
older_not_shown count
no_notes_yet count
off flag
notes_kept flag
""",
    "status": f"""
version count
project name
folder path
store path
{under("problems[]", PROBLEMS)}
activity prose
messages[] excerpt
commits[].sha id
commits[].subject prose:COMMIT
commits[].at time
last_commit prose:COMMIT?
tests[].at time
tests[].result enum
tests[].command command
{under("proof", PROOF)}
{notes("state[]")}
{notes("rules[]")}
{notes("decisions[]")}
{under("todo[]", TODO_ITEM)}
todo_older count
""",
    "todo": f"""
version count
project name
{under("todo[]", TODO_ITEM)}
{under("older[]", TODO_ITEM)}
{under("done[]", TODO_ITEM)}
{under("added", TODO_ITEM)}
{under("item", TODO_ITEM)}
action enum
""",
    "add": """
version count
project name
added.id id
added.type enum
added.text prose
""",
    "check": f"""
version count
project name
{PROOF}
""",
    "agents": f"""
version count
since time
until time
scope enum
project name?
outside count
counts.agents count
counts.done count
counts.running count
counts.failed count
counts.stopped count
counts.no_result count
rereading flag
agents[].id id
agents[].run_id id
agents[].tool enum
agents[].kind enum
agents[].type name
agents[].task prose?
agents[].project name?
agents[].worktree name?
agents[].parent id?
agents[].children[] id
agents[].outside_children count
agents[].depth count
agents[].state enum
agents[].reason enum?
agents[].estimate flag
agents[].marked flag
agents[].reasons[] enum
agents[].started_at time
agents[].ended_at time?
agents[].last_active_at time?
agents[].duration_ms count?
agents[].active_ms count?
agents[].span_ms count?
agents[].edits.known flag
agents[].edits.count count?
agents[].edits.pending count?
agents[].edits.failed count?
agents[].edits.files[] path
agents[].edits.outside count?
agents[].changes.known flag
agents[].changes.reason enum?
agents[].changes.uncommitted[] path
agents[].changes.later_commits[].sha id
agents[].changes.later_commits[].files[] path
agents[].changes.files_touched count?
agents[].recorded_commits[].sha id
agents[].recorded_commits[].in_git flag
agents[].tests.known flag
agents[].tests.state enum?
agents[].tests.passed_at time?
agents[].tests.run_at time?
agents[].tests.docs_edits count?
agents[].tokens.known flag
agents[].tokens.total count?
agents[].tokens.source enum?
{snapshots("agents[].snapshots")}
""",
    "resume": f"""
version count
id id
run_id id
tool enum
kind enum
type name
task prose?
project name?
state enum
reason enum?
worktree path?
stopped.last_active_at time?
stopped.ended_at time?
stopped.branch name?
stopped.last_commit id?
{under("stopped.snapshot", REPO)}
changed.files[] path
changed.commits[] id
changed.uncommitted[] path
tests.known flag
tests.state enum?
tests.passed_at time?
tests.run_at time?
tests.docs_edits count?
{snapshots("snapshots")}
restore[] name
brief prose:FULL
""",
    "folders": """
version count
everything flag
folders[].project name
folders[].folder path
folders[].plugin name
folders[].plugin_reason name
folders[].settings path?
folders[].settings_more[] path
folders[].worktrees[] path
codex[].home path
codex[].read flag
codex[].plugin name
codex[].plugin_reason name
codex[].hooks path?
codex[].trust name?
""",
    "search": """
version count
query name
range enum
more count
results[].id id
results[].short_id id
results[].project name
results[].at time
results[].who enum
results[].from_init flag
results[].text prose:FULL
results[].excerpt excerpt
results[].matched count
results[].of count
results[].terms[] name
words[] name
dropped[] name
mode.messages enum
mode.notes enum
notes[].id id
notes[].type enum
notes[].text prose
notes[].project name
notes[].day time
notes[].replacement_version count
notes[].matched count
notes[].of count
""",
    "show": """
version count
id id
short_id id
project name
at time
session id
resume name
messages[].id id
messages[].short_id id
messages[].who enum
messages[].from_init flag
messages[].text prose:FULL
""",
}

# A display placeholder the text view needs, by document and path. In JSON it is a missing value.
PLACEHOLDERS = {
    ("agents", "agents[].task"): "(no description)",
    ("resume", "task"): "(no description)",
}


class Field:
    def __init__(self, kind: str, nullable: bool, profile: str | None):
        self.kind, self.nullable, self.profile = kind, nullable, profile


def parse(text: str) -> dict[str, Field]:
    fields = {}
    for line in text.strip().splitlines():
        if not line.strip():
            continue
        path, spec = line.split()
        nullable = spec.endswith("?")
        kind, _, profile = spec.rstrip("?").partition(":")
        if kind not in TYPES:
            raise ValueError(f"{path} has the unknown type {kind}")
        fields[path] = Field(kind, nullable, profile or CLEANED.get(kind))
    return fields


FIELDS = {name: parse(text) for name, text in DOCUMENTS.items()}


def listing(document: str) -> str:
    """One line per field in the golden file, as `path type[:profile][?]`."""
    lines = []
    for path, field in FIELDS[document].items():
        kind = field.kind
        if field.profile != CLEANED.get(field.kind):
            kind = f"{kind}{chr(58)}{field.profile}"
        lines.append(f"{path} {kind}{'?' if field.nullable else ''}")
    return "\n".join(lines) + "\n"


def tidy(document: str, path: str, value):
    field = FIELDS[document].get(path)
    if field is None or not isinstance(value, str):
        return value
    if value == PLACEHOLDERS.get((document, path)):
        return None
    if field.kind in ("name", "path"):  # exact, except for the home folder and a credential shape
        from tabstop.core import secrets

        found = secrets.mask_shapes(value)
        return textclean.home(found) if field.kind == "path" else found
    return textclean.clean(value, field.profile) if field.profile else value


def clean_document(document: str, data):
    """The document with every prose, excerpt and command value cleaned and each placeholder null.
    Ids and names are never touched, and a path changes only by its home folder becoming ~. A
    document with no entry here, such as a contract one, is returned as it is."""
    if document not in FIELDS:
        return data

    def walk(value, path):
        if isinstance(value, dict):
            return {
                key: walk(member, f"{path}.{key}" if path else key) for key, member in value.items()
            }
        if isinstance(value, list):
            return [walk(member, f"{path}[]") for member in value]
        return tidy(document, path, value)

    return walk(data, "")
