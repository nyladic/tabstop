"""Each agent run's last saved snapshot per repo, read from agent-snapshot's trace file.

agent-snapshot runs from a Claude Code hook and appends one JSON line per snapshot. The file is
optional and read-only here, so Tabstop never writes it, and when it is missing nothing changes. A
line joins a run only when its session and its agent both equal the run's own, never by a suffix.
The run itself is one the person may see, and the trace is their own record of where it worked,
so its repos show wherever they are, except inside a folder they ignored, which is counted and
never named.
"""

import os
import re
import shlex
from pathlib import Path

from tabstop.core import jsontext, projects
from tabstop.core.agents import known_time, parse_time, utc_text

SHORT = 7
MAIN = "main"  # the agent agent-snapshot names for a main session
WORKTREE = ".wt-"  # agent-snapshot names a linked worktree's snapshots <agent>.wt-<name>
AGENT = re.compile(r'"agent"\s*:\s*"([^"\\]*)"')
SHA = re.compile(r"[0-9a-f]{7,64}")
FIELDS = ("at", "session", "agent", "repo", "branch", "head", "snapshot", "ref", "store")


def trace_path() -> Path:
    """TABSTOP_SNAPSHOT_TRACE, else the trace agent-snapshot writes in its own store folder."""
    named = os.environ.get("TABSTOP_SNAPSHOT_TRACE")
    if named:
        return Path(named)
    store = os.environ.get("AGENT_SNAPSHOT_STORE") or str(
        Path.home() / ".local" / "share" / "agent-snapshots"
    )
    return Path(store) / "trace.jsonl"


def key_of(row) -> tuple[str, str] | None:
    """The (session, agent) a run's trace lines carry. Codex runs have none, as the hook is Claude
    Code's."""
    if row["tool"] != "claude" or not row["session"]:
        return None
    agent = MAIN if row["kind"] == "main" else row["agent_id"]
    return (row["session"], agent) if agent else None


def valid(line) -> bool:
    if not isinstance(line, dict) or not all(isinstance(line.get(k), str) for k in FIELDS):
        return False
    return (
        parse_time(line["at"]) is not None
        and line["repo"].startswith("/")
        and bool(SHA.fullmatch(line["snapshot"]))
        and (not line["head"] or bool(SHA.fullmatch(line["head"])))
        and line["ref"] == f"refs/snapshots/{line['session']}/{line['agent']}"
    )


def read(path: Path, keys: set) -> dict | None:
    """The newest line per repo for each wanted key, or None when the file cannot be read. A line
    is parsed only when it names a wanted agent, so a long trace stays cheap."""
    agents = {agent for _, agent in keys}
    newest: dict = {}
    if not path.is_file():  # a folder or a pipe in its place is no trace, and is never opened
        return None
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for order, text in enumerate(handle):
                named = AGENT.search(text)
                if not named or base(named.group(1)) not in agents:
                    continue
                try:
                    line = jsontext.loads(text)
                except ValueError:
                    continue
                if not valid(line):
                    continue
                key = (line["session"], base(line["agent"]))
                if key not in keys:
                    continue
                rank = (known_time(line["at"]).timestamp(), order)
                kept = newest.setdefault(key, {})
                if line["repo"] not in kept or kept[line["repo"]][0] < rank:
                    kept[line["repo"]] = (rank, line)
    except (OSError, UnicodeError):
        return None
    return {key: [line for _, line in found.values()] for key, found in newest.items()}


def base(agent: str) -> str:
    """The agent a trace line names, without the worktree part agent-snapshot adds."""
    return agent.split(WORKTREE, 1)[0]


def store_root() -> str:
    """The folder `agent-snapshot restore` searches for stores."""
    found = os.environ.get("AGENT_SNAPSHOT_STORE") or str(
        Path.home() / ".local" / "share" / "agent-snapshots"
    )
    return os.path.realpath(found)


def ref_value(store: str, ref: str, cache: dict) -> str | None:
    """The commit a store's ref points at, read from its ref file or packed-refs, never by git."""
    try:
        with open(os.path.join(store, ref), encoding="utf-8") as handle:
            return handle.read().strip() or None
    except (OSError, UnicodeError):
        pass
    if store not in cache:
        packed = {}
        try:
            with open(os.path.join(store, "packed-refs"), encoding="utf-8") as handle:
                for text in handle:
                    parts = text.split()
                    if len(parts) == 2 and parts[1].startswith("refs/"):
                        packed[parts[1]] = parts[0]
        except (OSError, UnicodeError):
            pass
        cache[store] = packed
    return cache[store].get(ref)


def holders(ref: str, store: str, cache: dict) -> list[str]:
    """Every store beside this one that holds the ref."""
    root = os.path.dirname(store.rstrip("/"))
    try:
        names = sorted(e.path for e in os.scandir(root) if e.name.endswith(".git"))
    except OSError:
        names = []
    return [name for name in names if ref_value(name, ref, cache)]


def plain_restore(line: dict, cache: dict) -> bool:
    """Whether `agent-snapshot restore` brings back exactly this snapshot. That needs the store to
    be where restore looks, the only one there with the ref, and its ref this snapshot."""
    store = line["store"].rstrip("/")
    return (
        os.path.realpath(os.path.dirname(store)) == store_root()
        and holders(line["ref"], store, cache) == [store]
        and ref_value(store, line["ref"], cache) == line["snapshot"]
    )


def visible(repo: str, ignored: list[str]) -> bool:
    """Any repo but one inside a folder the person ignored, also through a link that leads there."""
    paths = {repo, os.path.realpath(repo)}
    folders = {*ignored, *(os.path.realpath(folder) for folder in ignored)}
    return not any(projects.is_inside(path, folder) for path in paths for folder in folders)


def target(repo: str, short_id: str) -> str:
    """The new folder a restore makes, beside the repo and named for the run."""
    return f"{repo.rstrip('/')}-{short_id}"


def git_restore(line: dict, folder: str) -> str:
    """What `agent-snapshot restore` runs, aimed at this repo's own store and at this exact
    snapshot. An older snapshot is an ancestor of a newer one, so it is there after the fetch, and
    when the store holds only an older one the switch fails rather than restoring other work."""
    store, ref, where = (shlex.quote(x) for x in (line["store"], line["ref"], folder))
    branch = shlex.quote("recovered-" + f"{line['session']}-{line['agent']}")
    snapshot = shlex.quote(line["snapshot"])
    return (
        f"git clone -q {store} {where} && git -C {where} fetch -q origin {ref} "
        f"&& git -C {where} switch -q -c {branch} {snapshot}"
    )


def part(lines: list[dict], short_id: str, ignored: list[str], cache: dict) -> dict:
    """A run's `snapshots` object: its visible repos, newest first, and how many are hidden. The
    agent-snapshot restore command is given only when it brings back exactly this snapshot.
    Otherwise git is aimed at this store and this snapshot."""
    shown = [line for line in lines if visible(line["repo"], ignored)]
    repos = []
    for line in sorted(shown, key=lambda x: (-known_time(x["at"]).timestamp(), x["repo"])):
        folder = target(line["repo"], short_id)
        if plain_restore(line, cache):
            name = f"{line['session']}/{line['agent']}"
            restore = f"agent-snapshot restore {shlex.quote(name)} {shlex.quote(folder)}"
        else:
            restore = git_restore(line, folder)
        repos.append(
            {
                "repo": line["repo"],
                "branch": line["branch"] or None,
                "at": utc_text(known_time(line["at"])),
                "snapshot": line["snapshot"],
                "short": line["snapshot"][:SHORT],
                "head": line["head"] or None,
                "ref": line["ref"],
                "store": line["store"],
                "store_present": os.path.isdir(line["store"]),
                "folder": folder,
                "restore": restore,
            }
        )
    return {"known": True, "repos": repos, "outside": len(lines) - len(shown)}


UNKNOWN = {"known": False, "repos": [], "outside": 0}


def attach(db, entries: list[dict], rows: dict) -> None:
    """Put `snapshots` on each entry, reading the trace file once."""
    from tabstop.store import scope

    wanted = {e["run_id"]: key_of(rows[e["run_id"]]) for e in entries}
    found = read(trace_path(), {k for k in wanted.values() if k})
    ignored = scope.ignored_paths(db) if found else []
    cache: dict = {}
    for entry in entries:
        key = wanted[entry["run_id"]]
        if found is None:
            entry["snapshots"] = dict(UNKNOWN)
            continue
        lines = found.get(key, []) if key else []
        entry["snapshots"] = part(lines, entry["id"], ignored, cache)
