"""`tabstop resume` as facts and as one screen, with where a run stopped and a brief to carry on."""

from tabstop.core import textclean
from tabstop.core.viewtypes import parse_time
from tabstop.render import agents as shown
from tabstop.render.prose import Doc, Fact, Point
from tabstop.render.text import counted, printable, wrap_cells

TESTS = {
    "ok": "Its last test run passed after its last edit.",
    "failed": "Its last test run failed after its last edit.",
    "stale": "Its last test run is older than its last edit, so run the tests again.",
    "unrun": "It ran no tests after its code edits.",
    "none": "It made no code edits that need a test run.",
}


def facts(entry: dict, row) -> dict:
    """The resume object `--json` prints, and the screen reads."""
    repos = entry["snapshots"]["repos"]
    newest = repos[0] if repos else None
    commits = (
        None if entry["recorded_commits"] is None else [c["sha"] for c in entry["recorded_commits"]]
    )
    # a snapshot's head is the commit at that stop point; with no snapshot, the last one the run
    # recorded. A snapshot with no head (an unborn repo) names none, as a recorded commit may be
    # in another repo.
    last = (newest["head"] if newest else None) or (None if newest else (commits or [None])[-1])
    found = {
        "version": 1,
        **{key: entry[key] for key in ("id", "run_id", "tool", "kind", "type", "task", "project")},
        "state": entry["state"],
        "reason": entry["reason"],
        "worktree": row["worktree"] or row["cwd"] or None,
        "stopped": {
            "last_active_at": entry["last_active_at"],
            "ended_at": entry["ended_at"],
            "branch": newest["branch"] if newest else None,
            "last_commit": last,
            "snapshot": newest,
        },
        "changed": {
            "files": entry["edits"]["files"],
            "commits": commits,
            "uncommitted": entry["changes"]["uncommitted"],
        },
        "tests": entry["tests"],
        "snapshots": entry["snapshots"],
        "restore": [r["restore"] for r in repos if r["store_present"]],
    }
    found["brief"] = brief(found)
    return found


def local(moment: str | None) -> str:
    found = parse_time(moment or "")
    return found.astimezone().strftime("%Y-%m-%d %H:%M") if found else "an unknown time"


def who(found: dict) -> str:
    if found["tool"] == "codex":
        return "Codex thread"
    return "Claude Code session" if found["kind"] == "main" else "Claude Code agent"


def brief(found: dict) -> str:
    """A brief to paste into a new agent, from recorded facts only. Its times are full dates, since
    it is read later and elsewhere."""
    stop, newest = found["stopped"], found["stopped"]["snapshot"]
    where = newest["repo"] if newest else found["worktree"] or found["project"] or "its folder"
    lines = [
        f"Carry on the work of {who(found)} {found['id']} in {where}. Tabstop recorded where it "
        "stopped, so you do not need its transcript.",
        "",
        "The task it was given follows.",
        "",
        textclean.clean(found["task"], "NOTE"),  # as the asked line shows it
        "",
        f"It was last active {local(stop['last_active_at'])}, and its state is "
        f"{found['state'].replace('-', ' ')}.",
    ]
    if not newest and stop["last_commit"]:
        lines.append(f"Its last recorded commit is {stop['last_commit'][:7]}.")
    if newest:
        place = f"branch {newest['branch']}" if newest["branch"] else "no branch"
        head = f" at commit {newest['head'][:7]}" if newest["head"] else ""
        lines.append(
            f"Its last snapshot {newest['short']} was saved {local(newest['at'])}, when the repo "
            f"was on {place}{head}. It holds the "
            "repo's files as they were then, uncommitted and untracked ones too, except ignored "
            "files, very large untracked ones and untracked files named like secrets, such as .env "
            "or private keys."
        )
    elif found["snapshots"]["outside"]:
        lines.append("Its snapshots are in folders you told Tabstop to ignore, so none is named.")
    elif found["snapshots"]["known"]:
        lines.append("No snapshot of its files was recorded for it.")
    else:
        lines.append(
            "Tabstop found no snapshot trace, so it cannot say whether its files were saved."
        )
    changed = found["changed"]
    if changed["commits"]:
        lines.append(f"Its commits so far are {', '.join(changed['commits'])}.")
    elif changed["commits"] is not None:
        lines.append("It made no recorded commit.")
    if changed["files"]:
        lines.append(f"It edited {', '.join(changed['files'])}.")
    if changed["uncommitted"]:
        dirty = ", ".join(changed["uncommitted"])
        lines.append(f"These files had uncommitted changes when Tabstop last looked, {dirty}.")
    tests = found["tests"]
    lines.append(
        TESTS.get(tests["state"], "Its tests were not read.")
        if tests["known"]
        else "Its tests were not read."
    )
    lines.append("")
    lines += start_lines(found, where)
    lines[-1] += (
        " Read git status and git log there before you change anything. Then finish the task and "
        "run the tests."
    )
    return "\n".join(lines)


def start_lines(found: dict, where: str) -> list[str]:
    """How the new agent brings the work back: one command, or each repo's own command and folder,
    and the folder to start in."""
    out: list[str] = []
    for repo in found["snapshots"]["repos"]:
        if not repo["store_present"]:
            out.append(
                f"The store for {repo['repo']} is gone, so its snapshot {repo['short']} cannot be "
                "restored."
            )
    out += [""] if out else []
    ready = [r for r in found["snapshots"]["repos"] if r["store_present"]]
    if len(ready) == 1:
        out += ["Bring its work back first with this command.", "", ready[0]["restore"], ""]
        out.append(f"Work in {ready[0]['folder']}.")
    elif ready:
        out.append(f"It saved work in {len(ready)} repos. Bring each one back with its command.")
        for repo in ready:
            out += [
                "",
                f"For {repo['repo']}, into {repo['folder']}, run this.",
                "",
                repo["restore"],
            ]
        out += [
            "",
            f"Its newest snapshot is in {ready[0]['repo']}, so start in {ready[0]['folder']}.",
        ]
    else:
        out.append(f"Work in {where}.")
    return out


def stopped_words(found: dict, today) -> str:
    """When and where the run stopped, as "today 09:44 on main at f587a5f"."""
    stop, newest = found["stopped"], found["stopped"]["snapshot"]
    words = (
        shown.when_of(stop["last_active_at"], today)
        if stop["last_active_at"]
        else "no activity recorded"
    )
    if stop["branch"]:
        words += f" on {printable(stop['branch'])}"
    if stop["last_commit"]:
        words += f" at {stop['last_commit'][:7]}"
    if newest:
        return words
    if found["snapshots"]["outside"]:
        return words + ", snapshots only in folders you ignored"
    if found["snapshots"]["known"]:
        return words + ", no snapshot recorded"
    return words + ", no snapshot trace found"


def saved_work(entry: dict, today) -> list[Point]:
    """One point for each repo the run saved, with its restore command kept whole."""
    found = entry.get("snapshots")
    if not found or not found["known"]:
        return []
    points = []
    for repo in found["repos"]:
        name = printable(textclean.folder_name(repo["repo"]))
        branch = printable(repo["branch"] or "no branch")
        words = f"{name} on {branch}, {shown.when_of(repo['at'], today)}"
        if repo["store_present"]:
            points.append(Point(words, commands=[printable(repo["restore"])]))
        else:
            points.append(Point(f"{words}, its store is gone, so it cannot be restored"))
    if found["outside"]:
        points.append(Point(f"{counted(found['outside'], 'repo')} in folders you ignored"))
    return points


def screen(found: dict, entry: dict, today, style, width: int | None) -> str:
    """One screen: the task, where it stopped, how to continue. Evidence is in tabstop agents."""
    doc = Doc(width or 80, style)
    why = shown.WHY.get(entry["reason"]) or shown.quiet_status(entry)
    doc.header(
        f"{shown.kind_word(entry)} {entry['id']}",
        [
            Fact("project", printable(entry["project"] or "no project")),
            Fact("asked", textclean.clean(found["task"], "NOTE")),
            Fact("status", why.replace(" because ", ", ", 1)),
            Fact("stopped", stopped_words(found, today)),
        ],
    )
    points = saved_work(entry, today)
    doc.section("Saved work", points)
    commands = {c for point in points for c in point.commands}
    doc.add([style("section", "Brief for a new agent")])
    lines: list[str] = []
    for line in printable_brief(found["brief"]).split("\n"):
        lines += [line] if not line or line in commands else wrap_cells(line, doc.width)
    doc.add(lines)
    doc.hint(
        *(
            ["Each command brings back one repo into a new folder. Nothing is overwritten."]
            if commands
            else []
        )
    )
    return doc.render()


def printable_brief(text: str) -> str:
    """The brief with each line made safe to print, its line breaks kept."""
    return "\n".join(printable(line) for line in text.split("\n"))
