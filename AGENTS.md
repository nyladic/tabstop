# Notes for coding agents

Tabstop is a Python command line tool with no runtime dependencies. It needs Python 3.10 or newer and uses the standard library only. [CONTRIBUTING.md](CONTRIBUTING.md) has the full guide, and [docs/architecture.md](docs/architecture.md) explains the code.

## Never touch the real store

Set `TABSTOP_DB` to a scratch file in the same command, every time you run Tabstop or its tests. Without it, Tabstop reads and writes the store in `~/.local/share/tabstop`, which holds the owner's real notes.

```sh
TABSTOP_DB=/tmp/tabstop-agent.db python3 tabstop.py status
```

## Run the tests

`tests/tagrun.py` runs the suite and prints one line per kind of failure. `-j auto` runs it in parallel, as CI does.

```sh
TABSTOP_DB=/tmp/tabstop-agent.db python3 tests/tagrun.py all -j auto
TABSTOP_DB=/tmp/tabstop-agent.db python3 tests/tagrun.py all -v test_status test_card
```

Name modules after `all` to run only those, and add `-v` to see each test's name. A change to `tests/tagrun.py` also runs `python3 tests/tagrun_check.py`.
A worker stuck for 15 minutes without finishing a test is stopped with its stacks printed. `TAGRUN_TIMEOUT` sets the seconds, above 0.

## Write plain prose

Everything Tabstop prints, and every doc, is plain English with no colon or semicolon inside a sentence. Write "To see them, run tabstop folders." rather than putting a colon before the command. `tests/test_plain_prose.py` reads every string in the source and fails on a new one. Keep sentences short, and keep a note's ID, file name or number exact.

## Before you commit

```sh
ruff check .
ruff format --check src tests scripts tabstop.py
codespell
mypy
```

Commit subjects are Conventional Commits of at most 72 characters, such as `fix(status): keep the stopped note when a session ends`.
