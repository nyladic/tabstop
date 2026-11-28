"""One rich store and every plain --json document it makes, for the field-type tests.

The store holds a main session with a note of every kind, a failing test run, a problem line and a
subagent that edited, tested and committed. `documents(case)` runs each plain --json command on it
and returns {command: parsed document}.
"""

import json
from datetime import timedelta

import test_agents
from fake import FakeSession
from tabstop.core.notes import note_ref
from tabstop.render import jsonfields
from test_cli import RECENT
from test_runs import PYTEST_BAD, call, result

PROJECT = "alpha"


class Rich(test_agents.Agents):
    def build(self):
        main = FakeSession(self.root, "m1", cwd="/work/alpha", folder="-work-alpha", at=RECENT)
        main.typed("build the thing and use sqlite for the store")
        said = main.ai(
            "Starting.\n"
            "tabstop state: Halfway through the store.\n"
            "tabstop decided: Use sqlite for the store, because it is local.\n"
            "tabstop rule: Every push needs a review.\n"
            "tabstop open: Write the export command.\n"
            "tabstop open: Add the docs page."
        )
        main.tool_edit("Edit", "/work/alpha/store.py")
        call(main, "pytest -q", "t1")
        result(main, "t1", PYTEST_BAD, error=True)
        main.typed("fix the failing test")
        main.ai(f"Closing one.\ntabstop done: {note_ref('open', said, 3)}")
        run = self.agent(
            main,
            task="split the module",
            steps=[("edit", "a.py"), ("test", False), ("commit", "abc1234")],
            at=RECENT,
            step=timedelta(minutes=1),
        )
        return run


def documents(case) -> dict:
    run = case.build()
    day = RECENT.astimezone().date().isoformat()

    def get(*arguments):
        out = case.run_tabstop(*arguments, "--json")
        case.assertIn(out.returncode, (0, 1), (arguments, out.stderr))
        return json.loads(out.stdout)

    found = {
        "overview": get(),
        "status": get("status", PROJECT, "--rich"),
        "check": get("check", PROJECT),
        "agents": get("agents", "--all"),
        "agents one": get("agents", run.id),
        "resume": get("resume", run.id),
        "folders": get("folders"),
    }
    found["search"] = get("search", "sqlite", "--rich")
    first = found["search"]["results"][0]["id"]
    found["show"] = get("show", first, "--rich")
    return found


EMPTY = object()  # the value paths_of gives for a list with no members


def paths_of(data, prefix: str = ""):
    """Every leaf path of a document, with its value, in the same notation as FIELDS."""
    if isinstance(data, dict):
        for key, value in data.items():
            yield from paths_of(value, f"{prefix}.{key}" if prefix else key)
    elif isinstance(data, list):
        for member in data:
            yield from paths_of(member, f"{prefix}[]")
        if not data:
            yield f"{prefix}[]", EMPTY
    else:
        yield prefix, data


def known_path(document: str, path: str) -> bool:
    """Whether a path is typed. A null where a list or an object is typed counts as typed."""
    fields = jsonfields.FIELDS[document]
    return (
        path in fields
        or f"{path}[]" in fields
        or any(name.startswith((f"{path}.", f"{path}[].")) for name in fields)
    )
