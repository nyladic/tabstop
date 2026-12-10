"""Where the store lives, and what a transcript's file name says."""

import os
from pathlib import Path

from .errors import RealStoreInTest


def data_folder() -> Path:
    return Path.home() / ".local" / "share" / "tabstop"


def refuse_real_store(*paths: Path) -> None:
    """While tests run (TABSTOP_TEST_GUARD), raise before touching anything if a path leads into the
    real home's data folders. Only path lookups (realpath) happen before the check.
    """
    real = os.environ.get("TABSTOP_TEST_REAL_HOME")
    if not os.environ.get("TABSTOP_TEST_GUARD") or not real:
        return
    protected = [
        os.path.realpath(os.path.join(real, ".local", "share", name)) for name in ("tabstop",)
    ]
    for path in paths:
        target = os.path.realpath(path)
        if any(target == folder or target.startswith(folder + os.sep) for folder in protected):
            raise RealStoreInTest(f"a test tried to use the real store at {target}")


def refuse_real_claude(path: Path) -> Path:
    """While tests run (TABSTOP_TEST_GUARD), raise if a path leads into the real home's Claude
    Code folder, where the person's own conversations and settings live. Returns the path.
    """
    real = os.environ.get("TABSTOP_TEST_REAL_HOME")
    if not os.environ.get("TABSTOP_TEST_GUARD") or not real:
        return path
    folder = os.path.realpath(os.path.join(real, ".claude"))
    target = os.path.realpath(path)
    if target == folder or target.startswith(folder + os.sep):
        raise RealStoreInTest(f"a test tried to use the real Claude folder at {target}")
    return path


def refuse_real_codex(path: Path) -> Path:
    """As refuse_real_claude, for the real home's Codex folder (~/.codex and its siblings)."""
    real = os.environ.get("TABSTOP_TEST_REAL_HOME")
    if not os.environ.get("TABSTOP_TEST_GUARD") or not real:
        return path
    target = os.path.realpath(path)
    for name in os.listdir(real) if os.path.isdir(real) else ():
        folder = os.path.realpath(os.path.join(real, name))
        if name.startswith(".codex") and (target == folder or target.startswith(folder + os.sep)):
            raise RealStoreInTest(f"a test tried to use the real Codex folder at {target}")
    return path


def tilde(path: Path) -> str:
    """As render.text.tilde: the home folder and the path count under their real path too."""
    home = str(Path.home())
    for base in dict.fromkeys((home, os.path.realpath(home))):
        for candidate in dict.fromkeys((str(path), os.path.realpath(path))):
            if candidate.startswith(base.rstrip("/") + "/"):
                return "~" + candidate[len(base.rstrip("/")) :]
    return str(path)


def default_db_path() -> Path:
    """Use TABSTOP_DB when set, so tests and experiments can never touch the real store."""
    return Path(os.environ.get("TABSTOP_DB") or data_folder() / "tabstop.db")


def imports_dir() -> Path:
    """Where init keeps what the user chose to load, which is always read."""
    return default_db_path().parent / "imports"


def testruns_module():
    """The test-run module, loaded on first use."""
    from tabstop.core import testruns

    return testruns


def runs_module():
    """The run-row module, loaded on first use."""
    from tabstop.store import runs

    return runs


def codex_module():
    """The Codex module, loaded on first use: a Claude hook never needs it."""
    from tabstop.ingest import codex

    return codex


def is_rollout(path) -> bool:
    """Whether a file is named like a Codex rollout, asking the Codex module only when the name
    could be one.
    """
    return is_rollout_name(path) and codex_module().is_rollout(path)


def is_rollout_name(path) -> bool:
    """A cheap pre-test on the file name, so the Codex module is loaded only for a name that could
    be a rollout. The module's own `is_rollout` still decides.
    """
    name = os.path.basename(os.fspath(path))
    return name.startswith("rollout-") and name.endswith(".jsonl")


def is_subagent_file(path: Path) -> bool:
    """A subagent's transcript sits in a `subagents` folder under its session. Only its test
    commands are read.
    """
    return path.parent.name == "subagents"


def owning_session(path: Path) -> tuple[str, str]:
    """The session a file's test runs belong to and the main transcript they are credited to: a
    subagent file counts for the session that ran it, so no subagent is named.
    """
    if is_subagent_file(path):
        return path.parent.parent.name, str(path.parent.parent.with_suffix(".jsonl"))
    return path.stem, str(path)
