# Contributing

How to set up the project, run the checks and send a change. Issues, fixes and ideas are welcome. Not sure where to start? Open an issue and ask.

## Setup and tests

```sh
git clone https://github.com/nyladic/tabstop && cd tabstop
TABSTOP_DB=/tmp/tabstop-test.db python3 tests/tagrun.py all
```

Always set `TABSTOP_DB` when running tests or trying the tool, so your real record stays untouched. It picks the database only, and `install` and `uninstall` still edit the settings file of the folder you give them. Python 3.10 or newer is needed, and there are no runtime dependencies.

Add `-j auto` to run the suite in parallel. It splits the test modules over several worker processes, one for each CPU less two, and gives each worker its own database and temporary folder. CI uses one worker for each CPU. The few tests that need the machine to themselves run alone after the others. Without `-j` the suite runs in one process.

```sh
TABSTOP_DB=/tmp/tabstop-test.db python3 tests/tagrun.py all -j auto
```

A change to `tests/tagrun.py` also runs `python3 tests/tagrun_check.py`, which checks on Linux that runs keep to their own worker folders and that stopping a run stops its workers.

A run whose worker goes 15 minutes without finishing a test fails, and the log shows that worker's stacks. Set `TAGRUN_TIMEOUT` to a number of seconds above 0 to change the limit.

## Lint and format

```sh
pip install pre-commit && pre-commit install
```

The hooks run ruff and codespell on each commit. CI runs these exact checks and mypy, so you can run them yourself.

```sh
python -m pip install ruff==0.17.5 codespell==2.4.3 mypy==2.4.1
ruff check .
ruff format --check src tests scripts tabstop.py
codespell
mypy
```

## Commits and pull requests

PR titles use Conventional Commits, and CI checks the title. A PR is squash merged, GitHub fills the merge commit's subject from the title, and the person merging keeps it. Commits on your branch are not checked.

```text
<type>(<scope>)?: <subject>
```

- Types are `feat`, `fix`, `docs`, `chore`, `refactor`, `test`, `perf`, `ci`, `build`, `style`, `revert`.
- Scope is lowercase letters, digits, `.`, `_`, `/` or `-`.
- Title at most 72 characters, no trailing period or space.
- One change per PR.
- Add a line under `## [Unreleased]` in `CHANGELOG.md` for anything a user would notice.

## How pull requests are judged

A pull request from outside the project goes through the same steps every time, and the last one is a person.

1. **Checks run on GitHub's own machines.** Your code is never run on a maintainer's computer. A first pull request waits for a maintainer to approve the run.
2. **Facts about the change** are computed from the diff as text (the `intake-facts` check). It fails a change of 1000 lines or more, a symbolic link, or hidden text-direction characters. It flags, without failing, a change of 300 lines or more, a change under `.github/` or `scripts/`, a dependency or build file, a binary file, source without a test, and invisible characters.
3. **An AI review reads the diff as text.** It runs only after the maintainer approves it, has no tools and cannot run anything. It can lower the result and never raise it, and a line in your diff that tries to instruct it counts against you. The result is one label (`intake:ok`, `intake:needs-human` or `intake:blocked`) and one comment.
4. **A maintainer reads the diff and merges.** The label is advice. A merge needs one approval from a code owner and every required check green, and it is pinned to the commit that was read, so pushing again starts the review over.

What helps: a small change, a test that fails before it and passes after, a title in the format above, and no edits to workflows or scripts unless that is the point. Changes to `.github/` are read line by line and may be asked to go in as an issue first. Do not paste tokens or private data into a pull request.

## Releases

The version lives in `pyproject.toml` and nowhere else by hand. `python3 scripts/version_sync.py` writes it to `tabstop.__version__` and `src/tabstop/CHANGELOG.md`, which ships in the package so `tabstop update` can print what changed. A test fails when any of them disagrees, so run the script after you change the version or release a changelog section.

You do not choose the next version. After a merge to `main`, `.github/workflows/release.yml` reads the Conventional Commit titles since the last tag and opens one release pull request. While the version is 0.x, a `feat` or a breaking change bumps the minor, and a `fix`, `perf` or `refactor` bumps the patch. `docs`, `test`, `ci`, `chore`, `style` and `build` alone make no release. The pull request renames `## [Unreleased]` to the version and date, so that section must hold what changed and why, and an empty one fails the release. Merging it tags the version, creates the GitHub release and runs the suite on the tag. To see what it would open, run `python3 scripts/release.py prepare --dry-run`. The workflow needs a `RELEASE_TOKEN` secret holding a token that can open pull requests, so that CI runs on the release pull request.

## Your data in issues and tests

Transcripts hold your prompts, code and sometimes secrets, so keep them out of the repo.

- **Tests use synthetic sessions.** Never add a real transcript, a real store or real paths as a fixture.
- **Redact before reporting.** If a bug needs part of a session to show, cut it down and replace names, paths and keys first.
- **Security problems go privately**, as [SECURITY.md](SECURITY.md) describes, never in a public issue.

## Licence of contributions

Tabstop is under the Apache License 2.0. By sending a pull request you agree that your contribution is licensed under it too, as section 5 of the licence says. You keep your copyright.

## Working together

Be kind and specific in issues and reviews. Everyone here follows the [Code of Conduct](CODE_OF_CONDUCT.md), and you can report a problem to hello@nyladic.com.

Pull requests are reviewed as time allows. Not every one is merged, and a no is about the change, not about you.
