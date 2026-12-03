# Contributing

How to set up the project, run the checks and send a change. Issues, fixes and ideas are welcome. Not sure where to start? Open an issue and ask.

## Setup and tests

```sh
git clone https://github.com/nyladic/tabstop && cd tabstop
TABSTOP_DB=/tmp/tabstop-test.db python3 tests/tagrun.py all
```

Always set `TABSTOP_DB` when running tests or trying the tool, so your real record stays untouched. It picks the database only, and `install` and `uninstall` still edit the settings file of the folder you give them. Python 3.10 or newer is needed, and there are no runtime dependencies.

Add `-j auto` to run the suite in parallel, as CI does. It splits the test modules over several worker processes, one for each CPU less two, and gives each worker its own database and temporary folder. The few tests that need the machine to themselves run alone after the others. Without `-j` the suite runs in one process.

```sh
TABSTOP_DB=/tmp/tabstop-test.db python3 tests/tagrun.py all -j auto
```

A change to `tests/tagrun.py` also runs `python3 tests/tagrun_check.py`, which checks on Linux that runs keep to their own worker folders and that stopping a run stops its workers.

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

## Releases

The version lives in `pyproject.toml` and nowhere else by hand. `python3 scripts/version_sync.py` writes it to `tabstop.__version__`, the README line that names it and `src/tabstop/CHANGELOG.md`, which ships in the package so `tabstop update` can print what changed. A test fails when any of them disagrees, so run the script after you change the version or release a changelog section.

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
