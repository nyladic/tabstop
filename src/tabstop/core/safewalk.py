"""The one way Tabstop lists the files of a Claude Code session folder, so a link never leads the
reader out of the history it was asked to read."""

import os
import stat
from pathlib import Path


def is_real_folder(path: str | Path) -> bool:
    """True for a folder that is not itself a link. False for anything else, or when it is gone."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def subagent_names(main: Path, prefix: str = "") -> list[str]:
    """The names of the subagent transcripts of one main transcript, sorted. The project folder, the
    session folder and the subagents folder must each be a real folder and not a link, and each file
    must be a plain file and not a link. Anything else gives an empty list."""
    session = main.with_suffix("")
    folder = session / "subagents"
    if not all(is_real_folder(one) for one in (main.parent, session, folder)):
        return []
    try:
        with os.scandir(folder) as entries:
            return sorted(
                entry.name
                for entry in entries
                if entry.name.startswith(prefix)
                and entry.name.endswith(".jsonl")
                and entry.is_file(follow_symlinks=False)
            )
    except OSError:
        return []


def subagent_files(main: Path, prefix: str = "") -> list[Path]:
    """The subagent transcripts of one main transcript as paths, see `subagent_names`."""
    folder = main.with_suffix("") / "subagents"
    return [folder / name for name in subagent_names(main, prefix)]


def linked_folders(root: Path) -> int:
    """How many entries of `root` are links to folders. The walks here never follow one, so a
    project kept behind such a link is not read, and `tabstop status` says how many there are."""
    try:
        with os.scandir(root) as entries:
            return sum(1 for entry in entries if entry.is_symlink() and entry.is_dir())
    except OSError:
        return 0


def walk_transcripts(root: Path):
    """Yield main session files one at a time. Subagents live deeper and are not listed."""
    try:
        folders = sorted(os.scandir(root), key=lambda entry: entry.name)
    except OSError:
        return
    for folder in folders:
        try:
            if not folder.is_dir(follow_symlinks=False):
                continue
            names = sorted(
                entry.name
                for entry in os.scandir(folder.path)
                if entry.name.endswith(".jsonl") and entry.is_file(follow_symlinks=False)
            )
        except OSError:
            continue
        for name in names:
            yield Path(folder.path) / name


def walk_subagents(root: Path):
    """Yield the subagent transcripts under a session folder, for the background reader only.

    Hooks never call this.
    """
    try:
        folders = sorted(os.scandir(root), key=lambda entry: entry.name)
    except OSError:
        return
    for folder in folders:
        try:
            if not folder.is_dir(follow_symlinks=False):
                continue
            sessions = sorted(
                entry.path
                for entry in os.scandir(folder.path)
                if entry.is_dir(follow_symlinks=False)
            )
        except OSError:
            continue
        for session in sessions:
            try:
                if not is_real_folder(Path(session) / "subagents"):
                    continue  # a link here would lead the reader out of the session folder
                names = sorted(
                    entry.name
                    for entry in os.scandir(Path(session) / "subagents")
                    if entry.name.endswith(".jsonl") and entry.is_file(follow_symlinks=False)
                )
            except OSError:
                continue
            for name in names:
                yield Path(session) / "subagents" / name
