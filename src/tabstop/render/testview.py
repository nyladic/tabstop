"""Test runs as rows: the latest result of each command, or every run."""

from .text import counted, day_word, printable


class _Lazy:
    """A test-run module, imported at first use so a prompt with no test runs never loads it."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __getattr__(self, name):
        import importlib

        return getattr(importlib.import_module(self.name), name)


testruns = _Lazy("tabstop.core.testruns")
testparse = _Lazy("tabstop.core.testparse")


def result_word(result: str) -> str:
    """A stored result as the one word the ID column holds: passed, failed or unclear."""
    return result.replace("output says ", "")


def run_item(run: dict, today, label: str = "") -> tuple:
    """One row: the command, then its result in the ID column and its day."""
    return (label, printable(run["shown"]), result_word(run["result"]), day_word(run["at"], today))


def proof_data(db, project: str) -> dict:
    from tabstop.core import proof

    return proof.as_json(proof.read(db, project))


def count_sentence(history: list[dict], with_unclear: bool) -> str:
    """How many runs there were and how many came to a result, for a list of every run."""
    results = sum(map(testruns.has_result, history))
    if not with_unclear and results < len(history):
        return f"{results} runs with a result of {len(history)}"
    return f"{counted(len(history), 'run')}, {results} with a result"


def every_run(history: list[dict], today, with_unclear: bool) -> list[tuple]:
    """A row for each run that came to a result (and each other one when asked), newest first."""
    return [run_item(run, today) for run in history if with_unclear or testruns.has_result(run)]
