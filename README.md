<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo-dark.svg">
    <img src="docs/logo-light.svg" alt="Tabstop" height="48">
  </picture>
</h1>

[![Tests](https://github.com/nyladic/tabstop/actions/workflows/test.yml/badge.svg)](https://github.com/nyladic/tabstop/actions/workflows/test.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
![Python 3.10–3.14](https://img.shields.io/badge/python-3.10%E2%80%933.14-blue.svg)

Press Tab, see where you stopped.

Tabstop keeps track of where each of your projects stopped, and new Claude Code sessions start knowing it. It shows the last status, the tests and the commits with no model call, and the context it adds to a Claude Code session uses that session's tokens.

For people who run Claude Code, and Codex, across several projects. Free and open source under Apache-2.0.

[Install](#install) · [Quickstart](#quickstart) · [How it works](#how-it-works) · [Privacy](#privacy) · [Docs](#docs)

AI coding sessions end mid-task. The next one starts from zero, and across several projects you lose track of where each one stopped and whether the last change was tested. Tabstop keeps that record on your machine.

![Tabstop showing where each project stopped, then one project's status and test check](docs/demo.gif)

- `tabstop`: where every installed project stands and what was decided
- new Claude Code sessions start knowing it, so you don't re-explain
- whether tests passed after Claude Code's last edit (`tabstop check` for hooks and CI)

Claude Code sessions are read through hooks. Codex CLI sessions are read from their transcripts, as Tabstop installs no Codex hooks yet, and only after you run `tabstop install --codex`. Tabstop calls no model, has no telemetry, sync or update check of its own, and it runs your `git` read-only, with no `GIT_` variables and with hooks, file monitors, signature checks, diff programs and credential helpers switched off. Git finds a folder's repository as it normally does, so a submodule, a linked worktree, a repository with a separate git directory and a folder inside a repository all work. A repository that is your home folder, or holds it, such as a dotfiles repository, is refused, and git never looks above your home folder. A repository whose own config, or a file it includes, names a clean, smudge or process filter is not asked for its status or diff, which show as unknown, while a filter in your global or system config, such as git-lfs, still works. Linked transcripts are not read, and a link shows as a read error saying so. Project folders, session folders and `subagents` folders that are links are skipped as well, though the transcripts folder you set is followed.

Alpha. Tested in CI on Linux and macOS with Python 3.10 to 3.14. Windows gets a smoke test on 3.14 but is not supported yet.

## Install

Python 3.10 or newer, no dependencies. With uv you don't need Python first, because uv fetches it. Its SQLite must include FTS5 and the JSON functions, which the standard python.org, Homebrew, uv and distribution builds do.

```sh
# with uv (fetches Python if you don't have it)
uv tool install git+https://github.com/nyladic/tabstop

# or with pipx
pipx install git+https://github.com/nyladic/tabstop
```

Install with one of them only, because the hooks Tabstop adds name the Python of the copy that ran `tabstop install`. `tabstop --version` should print `tabstop 0.3.1`. If your shell can't find `tabstop`, run `uv tool update-shell` or `pipx ensurepath` and open a new terminal. To turn Tabstop off for a project, run `tabstop uninstall <folder>`, and your notes stay. To update, run `tabstop update`. To remove the program, run `uv tool uninstall tabstop` or `pipx uninstall tabstop`. [Uninstall](docs/reference.md#turn-it-off-and-uninstall) has the steps to remove everything, your notes included.

Updating. Run `tabstop update`, which runs `uv tool upgrade tabstop` or `pipx upgrade tabstop`, whichever installed this copy, and prints what changed. If it cannot tell which, it prints both commands and changes nothing. Your package manager downloads, and Tabstop makes no network call itself.

## Quickstart

1. Turn Tabstop on for a project, in your own terminal.

   ```sh
   tabstop install ~/path/to/project
   ```

2. Restart Claude Code, so new sessions there get Tabstop's hooks.
3. Work as usual, then run `tabstop`.

You see where each project stands and what its tests say.

```console
$ tabstop
Tabstop
date      Sat 28 Nov
projects  3, and 1 needs you

Where each project stopped
1. api  today
   rate limiting half done.
2. shop  today
   delivery fee is in cart.py.
3. blog  yesterday
   database chosen, migration next.

Needs you
1. api
   Tests not run since 1 file changed (limits.py). Run the tests.

See one project with tabstop status <name>.
```

Each screen is short sentences under headings, with the name in bold, headings in blue and what needs you in red. Long notes wrap to the terminal width (80 columns when Tabstop cannot tell) under their first letter, and a command is never wrapped, so it copies whole. A note, task description, test command or problem line over 2,000 characters is stored cut to 2,000, the last being `…`. Conversation messages are stored whole.

- `tabstop status <project>` shows a short view, and `--progress`, `--decisions`, `--rules`, `--commits`, `--tests` and `--all` show more.
- `tabstop check` says whether a passing test run came after the last edit Claude Code made (exit 0 or 1, evidence rather than proof, and Codex edits are not seen).
- `tabstop agents` shows what each agent did today, and `tabstop resume <id>` shows where one stopped and how to carry it on.
- `tabstop search <words>` finds anything said.
- `tabstop todo` keeps a small to-do list for a project, and `tabstop add "text"` records a status note, both by command with no model call.

`tabstop --help` lists every command, and the [reference](docs/reference.md) shows each one with a sample.

## How it works

The hooks start each session with a short card holding the project's rules, last state and newest decisions. They also ask the AI to end its replies with note lines such as `tabstop now: ...` for where the work stands now, `tabstop decided: ...` and `tabstop rule: ...`.

Plain Python reads those lines from the transcripts into a SQLite file. Commits come from git. Codex CLI has hooks, but Tabstop installs none for it yet. After you run `tabstop install --codex`, it reads Codex sessions when you run a command, or in the background when a Claude Code hook starts its reader. Until then it reads none.

Tabstop reports what it recorded, and it says so when it cannot know. A recorded test run after an edit is evidence, not proof, and a file changed by a shell command is not seen as an edit. The [limits](docs/reference.md#limits) list every place where its view is narrower than the work, and [what's verified](docs/reference.md#whats-verified) says what each agent's sessions give it.

## Privacy

Tabstop reads the conversations of the projects you install it for and stores the text in `~/.local/share/tabstop` (or `TABSTOP_DB`). Messages are stored as typed, so a secret you pasted into a session is stored too. When it prints, Tabstop masks credentials in the shapes people commonly paste, such as passwords and tokens in JSON, YAML, `.env` files, command flags, HTTP headers and URLs, and known token formats. It is not a full secret scanner, so a secret in an unusual form can still show.

Tabstop makes no network calls itself. It imports no network library, has no telemetry, sync or update check, and calls no model itself. `tabstop update` runs your package manager only when you ask, and that downloads, not Tabstop. Its hooks add your notes and recent messages to the Claude Code session, which goes wherever Claude Code sends it. Details are in [docs/privacy.md](docs/privacy.md).

## Docs

[docs/](docs/README.md) has every command, notes, limits, privacy, [how it is built](docs/architecture.md) and [why it is built this way](docs/design.md).

## Contributing

[Issues](https://github.com/nyladic/tabstop/issues), fixes and ideas are welcome. Open a feature request before any code, and report security problems as [SECURITY.md](SECURITY.md) describes, never in a public issue. [CONTRIBUTING.md](CONTRIBUTING.md) covers the tests, the checks and the commit format, and [AGENTS.md](AGENTS.md) is the short version for coding agents. Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

Built by [Yateesh R](https://github.com/yatysh), founder of [Nyladic Labs](https://nyladic.com).
