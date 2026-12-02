"""The agents list and one agent's detail, as text."""

import shlex
from datetime import datetime, timedelta

from tabstop.core import textclean
from tabstop.core.clock import at_stamp, stamp
from tabstop.core.viewtypes import parse_known, parse_time
from tabstop.render import text
from tabstop.render.prose import Doc, Fact, Point
from tabstop.render.text import SGR, cells, counted, pad, printable, wrap_cells

WIDTH = 96
ROWS = 3
COMMITS = 3  # recorded commits a row names before "+N"
MARK_ALONE = 2  # the "!" column of a one-project list: the mark and a space
PROJECT_WIDTH = 9
LABEL_WIDTH = 12
GAP = 2
TYPE_MAX = 20  # fits Claude Code's own agent types, such as claude-code-guide
MIN_TYPE = 5
MIN_TASK = 12
NARROW = 30  # a task column narrower than this moves the task and facts to the lines below
STACK_BELOW = 60
NOT_READ = "edits, commits and tests not read for Codex"
WHY = {
    "error-result": "failed because the parent got an error result",
    "error-status": "failed because the parent's result status says it failed",
    "by-you": "stopped by you",
    "finished": "done because Claude Code marked it finished",
    "result": "done because the parent got a completed result",
    "complete": "done because Codex recorded the task as complete",
    "interrupted": "stopped because Codex recorded an interruption",
    "active": "running, an estimate from a write to its file in the last 10 minutes",
}
UNKNOWN = {
    "worktree-removed": "worktree removed",
    "not-git": "not a git folder",
    "git-timeout": "git did not answer",
    "unsafe-config": "the repository's git config names a filter program",
}


def heading(listing, since: str, name: str | None, today: bool, style) -> str:
    """The header: Tabstop bold, then the view, scope and counts dim."""
    labels = {
        "done": "done",
        "running": "running",
        "failed": "failed",
        "stopped": "stopped",
        "no_result": "no result",
    }
    parts = ["agents", *([name] if name else []), "today" if today else f"since {since}"]
    parts.append(counted(len(listing.runs), "run"))
    parts += [
        f"{listing.counts[key]} {label}" for key, label in labels.items() if listing.counts[key]
    ]
    return style("heading", "Tabstop") + style("dim", "".join(f" · {part}" for part in parts))


def wrap_heading(top: str, room: int) -> list[str]:
    """The header split at its separators when it is wider than the screen, never inside a
    fact such as "14 no result"."""
    plain_ = SGR.sub("", top)
    if cells(plain_) <= room:
        return [top]
    parts = plain_.split(" · ")
    lines, current = [], parts[0]
    for part in parts[1:]:
        if cells(current) + 3 + cells(part) > room:
            lines.append(current)
            current = part
        else:
            current += " · " + part
    return [*lines, current]


def duration(millis: int | None) -> str:
    if millis is None:
        return ""
    seconds = round(millis / 1000)
    if seconds < 60:
        return f"{seconds} s"
    minutes = seconds // 60
    return f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{minutes} min"


REREADING = (
    "Agent times from before this update are still being read again, so a time not read again yet "
    "may include idle gaps."
)
FAR = timedelta(hours=12)  # for a run whose turns were never read: too far apart to be one sitting


def latest(entry: dict) -> str:
    """The latest valid time the run was recorded at: its result or its last activity."""
    both = [t for t in (entry["ended_at"], entry["last_active_at"]) if t and parse_time(t)]
    return max(both, key=parse_known) if both else ""


def spread(entry: dict) -> bool:
    """True when the run's first and last activity are too far apart to call the gap work time."""
    start, stop = parse_time(entry["started_at"]), parse_time(latest(entry))
    return bool(start and stop and abs(stop - start) > FAR)


def span_words(entry: dict, today) -> str:
    """ "started <day> · last active <day>", for a run resumed long after it began."""
    stop = latest(entry)
    return f"started {text.short_day(entry['started_at'], today)} · last active " + (
        text.short_day(stop, today)
    )


def changes_facts(entry: dict) -> list[str]:
    found = entry["changes"]
    if not found["known"]:
        return [UNKNOWN[found["reason"]]]
    facts = []
    if entry["recorded_commits"]:
        commits = entry["recorded_commits"]
        shas = ", ".join(c["sha"] for c in commits[:COMMITS])
        extra = f" +{len(commits) - COMMITS}" if len(commits) > COMMITS else ""
        facts.append(f"recorded commit{'s' if len(commits) > 1 else ''} {shas}{extra}")
    if found["later_commits"]:
        shown = ", ".join(c["sha"] for c in found["later_commits"][:3])
        total = len(entry["edits"]["files"])
        facts.append(
            f"later commit touched {found['files_touched']} of {counted(total, 'file')} ({shown})"
        )
    if found["uncommitted"]:
        facts.append(f"{len(found['uncommitted'])} uncommitted")
    return facts


def tests_fact(entry: dict) -> list[str]:
    words = {
        "ok": "tests passed",
        "failed": "tests failed",
        "stale": "tests older than the last edit",
        "unrun": "tests not run",
    }
    return [words[entry["tests"]["state"]]] if entry["tests"]["state"] in words else []


def edit_words(inside: int, away: int) -> str:
    """A run's edits, with those outside the project named apart, since its files and tests
    count only the edits inside it."""
    if not away:
        return counted(inside, "edit") if inside else "no edits"
    if not inside:
        return f"{counted(away, 'edit')} outside the project"
    return f"{counted(inside, 'edit')}, plus {away} outside the project"


def facts_of(entry: dict) -> str:
    """A row's facts, in a fixed order, joined by a dot."""
    parts = []
    if entry["tool"] == "claude":
        away = entry["edits"].get("outside") or 0
        inside = entry["edits"]["count"] - away
        parts.append(edit_words(inside, away))
        if inside or entry["recorded_commits"]:
            parts += changes_facts(entry) + tests_fact(entry)
    today = datetime.now().astimezone().date()
    if entry.get("active_ms") is None and spread(entry):
        parts.append(span_words(entry, today))
    elif entry["state"] in ("running", "no-result"):
        parts.append(f"last active {stamp(entry['last_active_at'] or '', today)}")
    elif entry["duration_ms"] is not None:
        parts.append(f"ran {duration(entry['duration_ms'])}")
    return " · ".join(parts)


def mark_width(widths: dict) -> int:
    """The "!" column: the shared label column beside a project column, else just wide enough."""
    return LABEL_WIDTH if widths["multi"] else widths["mark"]


def row_lines(entry: dict, project: str, widths: dict, room: int | None, style) -> list[str]:
    """One run's row, with a type wider than its column stacked on a line above it."""
    kind = printable(entry["type"])
    if room is None or cells(kind) <= widths["type"]:
        return _row_lines(entry, project, widths, room, style, kind)
    lead = (PROJECT_WIDTH if widths["multi"] else 0) + mark_width(widths)
    lead += widths["state"] + widths["id"]
    above = [" " * lead + style("name", part) for part in wrap_cells(kind, max(room - lead, 1))]
    return [*above, *_row_lines(entry, project, widths, room, style, "")]


def _row_lines(
    entry: dict, project: str, widths: dict, room: int | None, style, kind: str
) -> list[str]:
    """One run's row: project, "!", status, id, type and task, the task wrapping under itself,
    then its facts on the lines below, indented under the task."""
    mark = "!" if entry["marked"] else ""
    state = " " * widths["indent"] + entry["state"].replace("-", " ")
    lead = pad(project, PROJECT_WIDTH if widths["multi"] else 0) + pad(mark, mark_width(widths))
    lead += pad(state, widths["state"]) + pad(entry["id"], widths["id"])
    column = cells(SGR.sub("", lead)) + widths["type"] + GAP
    facts, task = facts_of(entry), textclean.clean(entry["task"], "NOTE")
    head = f"{lead}{style('name', pad(kind, widths['type']))}{' ' * GAP}"
    if room is None:
        lines = [f"{head}{task}".rstrip()]
        lines += [" " * column + facts] if facts else []
        return [*lines, *_note(entry, column)]
    if room - column < NARROW:
        base = (PROJECT_WIDTH if widths["multi"] else 0) + mark_width(widths) + GAP
        body = [" " * base + part for part in wrap_cells(task, max(room - base, 1))]
        body += [" " * base + part for part in wrap_cells(facts, max(room - base, 1))] * bool(facts)
        return [f"{lead}{style('name', kind)}".rstrip(), *body, *_note(entry, base)]
    space = room - column
    parts = wrap_cells(task, space)
    lines = [f"{head}{parts[0]}".rstrip(), *(" " * column + part for part in parts[1:])]
    lines += [" " * column + part for part in wrap_cells(facts, space)] if facts else []
    return [*lines, *_note(entry, column)]


def _note(entry: dict, column: int) -> list[str]:
    return [" " * column + NOT_READ] if entry["tool"] == "codex" else []


def command_for(name: str, options: dict) -> str:
    parts = ["tabstop agents", shlex.quote(name), "--all"]
    if options.get("since"):
        parts += ["--since", options["since"]]
    if options.get("everywhere"):
        parts.append("--everywhere")
    return " ".join(parts)


def groups_of(listing) -> list[tuple[str, list]]:
    """Runs grouped by project, in the order of their first row."""
    found: dict[str, list] = {}
    for entry in listing.runs:
        found.setdefault(entry["project"], []).append(entry)
    return list(found.items())


def column_widths(shown: list[tuple[dict, int]], multi: bool, room: int | None) -> dict:
    """Widths every row shares: status, id and type, with at least two spaces after each.

    On a narrow terminal nesting indent goes first, then the type column shrinks to its minimum.
    """
    alone = MARK_ALONE if any(e["marked"] for e, _ in shown) else 0
    lead = (PROJECT_WIDTH if multi else 0) + (LABEL_WIDTH if multi else alone)
    words = max(cells(e["state"]) for e, _ in shown) + GAP
    ids = max(cells(e["id"]) for e, _ in shown) + GAP
    cap = None if room is None else max(room - lead - words - ids - MIN_TYPE - GAP, 0)
    deepest = max(2 * level for _, level in shown)
    state = words + (deepest if cap is None else min(deepest, cap))
    kind = min(max(cells(printable(e["type"])) for e, _ in shown), TYPE_MAX)
    if room is not None:
        kind = max(min(kind, room - lead - state - ids - MIN_TASK - GAP), MIN_TYPE)
    mark = MARK_ALONE if any(e["marked"] for e, _ in shown) else 0
    return {
        "state": state,
        "id": ids,
        "type": kind,
        "multi": multi,
        "indent": 0,
        "cap": cap,
        "mark": mark,
    }


def _indent(widths: dict, level: int) -> int:
    return 2 * level if widths["cap"] is None else min(2 * level, widths["cap"])


def project_cell(name: str, style) -> str:
    """The project column's cell; a name too wide for it is stacked above the rows instead."""
    text = printable(name or "(no project)")
    if cells(text) > PROJECT_WIDTH - GAP:
        return " " * PROJECT_WIDTH
    return style("name", text) + " " * (PROJECT_WIDTH - cells(text))


def outside_line(count: int) -> str:
    """The footer for subagents that ran in folders Tabstop is not on for, with the way on."""
    ran = "agent ran" if count == 1 else "agents ran"
    return (
        f"{count} {ran} outside your installed folders, so only their count is shown. "
        "To read them, install their folder with tabstop install <folder>."
    )


STATES = ("running", "failed", "stopped", "no-result", "done")
HEADINGS = {
    "running": "Running",
    "failed": "Failed",
    "stopped": "Stopped",
    "no-result": "No result",
    "done": "Done",
}
TESTS_WORDS = {
    "ok": "passed",
    "failed": "failed",
    "stale": "older than the last edit",
    "unrun": "not run",
}


def kind_word(entry: dict) -> str:
    """The agent's type as a name, such as "Worker" or "Main session"."""
    kind = printable(entry["type"] or "agent")
    return "Main session" if kind == "main" else kind[:1].upper() + kind[1:]


def edit_fact(entry: dict) -> str:
    """A run's edits in the project and outside it, since its files and tests count only the
    edits inside it."""
    away = entry["edits"].get("outside") or 0
    inside = entry["edits"]["count"] - away
    if inside and away:
        return f"{inside} in this project, {away} outside it"
    if inside:
        return f"{inside} in this project"
    return f"none in this project, {away} outside it" if away else "none in this project"


def run_facts(entry: dict, today) -> list[Fact]:
    """The facts under one run, in a fixed order."""
    if entry["tool"] == "codex":
        return [Fact("edits", "not read for Codex")]
    away = entry["edits"].get("outside") or 0
    inside = entry["edits"]["count"] - away
    facts = [Fact("edits", edit_fact(entry))]
    if entry["recorded_commits"]:
        facts.append(Fact("commits", f"{len(entry['recorded_commits'])} recorded"))
    if inside or entry["recorded_commits"]:
        later = [f for f in changes_facts(entry) if not f.startswith("recorded")]
        if later:
            facts.append(Fact("changes", ", ".join(later)))
        word = TESTS_WORDS.get(entry["tests"]["state"], "")
        if word:
            facts.append(Fact("tests", word, red="failed" if word == "failed" else ""))
    if entry.get("active_ms") is None and spread(entry):
        stop = latest(entry)
        span = f"{text.short_day(entry['started_at'], today)} to {text.day_word(stop, today)}"
        facts.append(Fact("active", span))
    elif entry["state"] in ("running", "no-result"):
        facts.append(Fact("active", stamp(entry["last_active_at"] or "", today)))
    elif entry["duration_ms"] is not None:
        facts.append(Fact("ran", duration(entry["duration_ms"])))
    return facts


def run_point(entry: dict, today) -> Point:
    task = textclean.clean(entry["task"], "NOTE")
    return Point(f'{kind_word(entry)}, "{task}"', tail=entry["id"], facts=run_facts(entry, today))


def count_words(listing) -> str:
    """ "11, with 10 done and 1 running": the runs, then each state that has any."""
    labels = {
        "done": "done",
        "running": "running",
        "failed": "failed",
        "stopped": "stopped",
        "no_result": "no result",
    }
    parts = [
        f"{listing.counts[key]} {label}" for key, label in labels.items() if listing.counts[key]
    ]
    total = str(len(listing.runs))
    if not parts:
        return total
    joined = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    return f"{total}, with {joined}"


def list_view(listing, options: dict, style, hint, width: int | None, everything: bool) -> str:  # noqa: ARG001
    """The header, then a section for each state of run, three runs unless everything is asked
    for. Each run is a point with its facts under it."""
    today = datetime.now().astimezone().date()
    doc = Doc(width or 80, style)
    name = listing.project
    when = "today" if options["today"] else f"since {options['since_name']}"
    doc.header(
        f"{printable(name)} agents" if name else "Agents",
        [Fact("date", when), Fact("runs", count_words(listing))],
    )
    several = len({e["project"] for e in listing.runs}) > 1
    order = {state: number for number, state in enumerate(STATES)}
    ranked = sorted(listing.runs, key=lambda e: order.get(e["state"], len(order)))
    shown: list[dict] = []
    hints: list[str] = []
    taken: dict = {}
    for entry in ranked:
        key = entry["project"] if several else None
        taken[key] = taken.get(key, 0) + 1
        if everything or taken[key] <= ROWS:
            shown.append(entry)
    for key, count in taken.items():
        if not everything and count > ROWS:
            where = key if several else name
            hints.append(f"{count - ROWS} more with {command_for(where or '', options)}.")
    for state in STATES:
        points = []
        for entry in (e for e in shown if e["state"] == state):
            point = run_point(entry, today)
            if several:
                point.facts.insert(0, Fact("project", printable(entry["project"] or "no project")))
            points.append(point)
        doc.section(HEADINGS[state], points)
    away = sum(e["outside_children"] for e in listing.runs)
    if away:
        ran = "agent ran" if away == 1 else "agents ran"
        hints.append(
            f"{away} {ran} in folders Tabstop does not read. "
            "Run tabstop install in a folder to read it."
        )
    if listing.rereading:
        hints.append(REREADING)
    hints.append("To carry one on, run tabstop resume <id>.")
    doc.hint(*hints)
    return doc.render()


def empty_view(name: str | None, since: str, today: bool, last: datetime | None, hint) -> str:
    where = f" in {name}" if name else ""
    first = f"No agents ran today{where}." if today else f"No agents ran since {since}{where}."
    if last is None:
        return f"{first} To see all projects, run {hint('tabstop agents --everywhere')}."
    day = last.astimezone().date()
    command = f"tabstop agents{f' {shlex.quote(name)}' if name else ''} --since {day.isoformat()}"
    days = (datetime.now().astimezone().date() - day).days
    if days in (0, 1):
        when = "today" if days == 0 else "yesterday"
        return f"{first} The last was {when}. To see it, run {hint(command)}."
    shown = f"{day.day} {text.MONTHS[day.month - 1]}"
    shown += f" {day.year}" if day.year != datetime.now().astimezone().year else ""
    return f"{first} The last was on {shown}. To see it, run {hint(command)}."


NOTHING = "No agents recorded. To turn Tabstop on for a project, run tabstop install <folder>."


def when_of(moment: str, today) -> str:
    local = datetime.fromisoformat(moment.replace("Z", "+00:00")).astimezone()
    days = (today - local.date()).days
    word = "today" if days == 0 else "yesterday" if days == 1 else text.short_day(moment, today)
    return f"{word} {local.strftime('%H:%M')}"


def worktree_line(entry: dict) -> str:
    """The worktree's folder name, or "project root" when the run was in the project folder."""
    name = entry["worktree"]
    return "project root" if not name or name == entry["project"] else printable(name)


def listed(names: list[str], command: str, hint, everything: bool = False) -> str:
    if everything or len(names) <= ROWS:
        return ", ".join(names)
    return f"{', '.join(names[:ROWS])} and {len(names) - ROWS} more in {hint(command)}"


def edited_line(entry: dict, hint, everything: bool = False) -> str:
    if not entry["edits"]["known"]:
        return "not read for Codex"
    found = entry["edits"]
    away = found.get("outside") or 0
    line = listed(found["files"], f"tabstop agents {entry['id']} --all", hint, everything)
    outside = f"{counted(away, 'edit')} outside {'the project' if line else 'it'}"
    notes = [outside] if away else []
    notes += [
        f"{counted(found[key], 'call')} {words}"
        for key, words in (("failed", "failed"), ("pending", "has no result"))
        if found[key]
    ]
    line = line or ("none in the project" if away else "none")
    return " · ".join([line, *notes])


def changes_line(entry: dict) -> str:
    found = entry["changes"]
    if not found["known"]:
        return "not read for Codex" if entry["tool"] == "codex" else UNKNOWN[found["reason"]]
    if found["uncommitted"]:
        return f"{len(found['uncommitted'])} uncommitted ({', '.join(found['uncommitted'])})"
    later = [f for f in changes_facts(entry) if f.startswith("later")]
    return later[0] if later else "none"


def tests_line(entry: dict) -> str:
    found = entry["tests"]
    if not found["known"]:
        return "not read for Codex"
    at = f" {at_stamp(found['run_at'])}" if found["run_at"] else ""
    # With no code edit, any edit of its own with a path is docs, covered by a run or not.
    if found["state"] == "none" and (found.get("docs_edits") or entry["edits"].get("files")):
        return "only docs edited, so no run needed"
    if found["state"] == "ok" and found.get("docs_edits"):
        return f"passed after its last code edit{at}, only docs changed since"
    return {
        "ok": f"passed after its last edit{at}",
        "failed": f"failed after its last edit{at}",
        "stale": f"run{at}, older than its last edit" if at else "older than its last edit",
        "unrun": "not run",
        "none": "no edits to cover",
    }[found["state"]]


def took_words(entry: dict) -> str:
    """How long a finished run took: its active time, with the span it took it over when the two
    differ."""
    took, span = duration(entry["duration_ms"]), duration(entry.get("span_ms"))
    if entry.get("active_ms") is None or not span or span == took:
        return took
    return f"active {took} over {span}"


def ran_line(entry: dict, today) -> str:
    start = when_of(entry["started_at"], today)
    if entry.get("active_ms") is None and spread(entry):
        return span_words(entry, today)
    if entry["ended_at"]:
        end = after_start(entry, entry["ended_at"], today)
        return f"{start} to {end} · {took_words(entry)}".rstrip(" ·")
    return f"{start} · last active {after_start(entry, entry['last_active_at'] or '', today)}"


def after_start(entry: dict, moment: str, today) -> str:
    """A later time of a run: bare on the start's day, which the line already names, else with its
    own day."""
    began = parse_time(entry["started_at"])
    if began is None:
        return stamp(moment, today)
    return stamp(moment, began.astimezone().date())


def quiet_status(entry: dict) -> str:
    return f"no result recorded, last active {stamp(entry['last_active_at'] or '')}"


def after_note(after) -> str:
    """The note on project tests that passed after the run, with the day when it isn't today."""
    who = "main session" if not after[1] else f"agent {after[1][-7:]}"
    return f"Project tests after this run passed {at_stamp(after[0])} ({who})."


def parent_line(entry: dict, rows: dict) -> str:
    parent = next(
        (r for r in rows.values() if r["agent_id"].endswith(entry["parent"] or "\0")), None
    )
    if parent is None:
        return "none"
    kind = "main session" if parent["kind"] == "main" else printable(parent["type"] or "agent")
    return f"{kind} {entry['parent']}"


def labelled(shown: list[tuple[str, str]], room: int | None) -> list[str]:
    """One labelled line each, wrapped under its label. A restore command is never wrapped, so it
    copies whole."""
    lines = []
    for label, value in shown:
        whole = label == "restore" or not room
        parts = [value] if whole or not room else wrap_cells(value, room - LABEL_WIDTH)
        lines.append((pad(label, LABEL_WIDTH) + parts[0]).rstrip())
        lines += [" " * LABEL_WIDTH + part for part in parts[1:]]
    return lines


def snapshot_words(repo: dict, today) -> str:
    """One repo's last snapshot, as its folder, branch, time and short id."""
    name = printable(textclean.folder_name(repo["repo"]))
    parts = [name, printable(repo["branch"] or "no branch"), when_of(repo["at"], today)]
    parts.append(repo["short"])
    if not repo["store_present"]:
        parts.append("its store is gone, so it cannot be restored")
    return " · ".join(parts)


def snapshot_lines(entry: dict, today) -> list[tuple[str, str]]:
    """The run's last snapshot per repo and its restore command. With no trace file there are
    none, and with no line for the run it says so."""
    found = entry.get("snapshots")
    if not found or not found["known"]:
        return []
    if not found["repos"] and not found["outside"]:
        return [("snapshot", "none recorded for this run")]
    shown = []
    for repo in found["repos"]:
        shown.append(("snapshot", snapshot_words(repo, today)))
        if repo["store_present"]:
            shown.append(("restore", printable(repo["restore"])))
    if found["outside"]:
        more = counted(found["outside"], "repo")
        shown.append(("snapshot", f"{more} in folders you ignored"))
    return shown


def detail_view(
    entry: dict, listing, after, today, style, hint, width: int | None = None, everything=False
) -> str:
    """Every fact behind one run's row, one labelled line each."""
    codex = entry["tool"] == "codex"
    tokens = entry["tokens"]
    by = "Codex" if codex else "Claude Code"
    shown = [
        (
            "status",
            WHY.get(entry["reason"]) or quiet_status(entry),
        ),
        ("ran", ran_line(entry, today)),
        ("parent", parent_line(entry, listing.rows)),
        ("worktree", worktree_line(entry)),
        ("edited", edited_line(entry, hint, everything)),
        ("changes", changes_line(entry)),
        (
            "commits",
            "not read for Codex"
            if codex
            else (
                ", ".join(f"recorded commit {c['sha']}" for c in entry["recorded_commits"])
                or "none recorded"
            ),
        ),
        ("tests", tests_line(entry)),
        ("tokens", f"{tokens['total']:,}, recorded by {by}" if tokens["known"] else "not recorded"),
        ("children", ", ".join(entry["children"]) or "none"),
    ]
    facts = [entry["id"], printable(entry["type"]), entry["project"] or "no project"]
    head = style("heading", "Tabstop") + style(
        "dim", "".join(f" · {part}" for part in ["agents", *facts])
    )
    room = None if width is None else min(width, WIDTH)
    task = textclean.clean(entry["task"], "NOTE")
    lines = [head, "", *(wrap_cells(task, room) if room else [task]), ""]
    lines += labelled(shown, room) + labelled(snapshot_lines(entry, today), room)
    notes = []
    if after:
        notes.append(after_note(after))
    if entry["kind"] == "subagent" and not codex:
        notes.append("Tabstop check does not see subagent edits.")
    if listing.rereading and entry["active_ms"] is None and not codex:
        notes.append(REREADING)
    return "\n".join([*lines, *([""] if notes else []), *notes])
