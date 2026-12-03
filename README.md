<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo-dark.svg">
    <img src="docs/logo-light.svg" alt="Tabstop" height="48">
  </picture>
</h1>
Press Tab, see where you stopped.
[![Tests](https://github.com/nyladic/tabstop/actions/workflows/test.yml/badge.svg)](https://github.com/nyladic/tabstop/actions/workflows/test.yml) [![License Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE) ![Python 3.10–3.14](https://img.shields.io/badge/python-3.10%E2%80%933.14-blue.svg)

Tabstop keeps track of where each of your projects stopped, and new Claude Code sessions start knowing it. It shows the last status, the tests and the commits with no model call, and the context it adds to a Claude Code session uses that session's tokens.
It is for people who run Claude Code across several projects. It is free, open source and in alpha.

```console
$ tabstop
Tabstop
date      Thu 26 Nov
projects  3, and 1 needs you

Where each project stopped
1. api  today
   rate limiting half done, tests failing.
2. shop  today
   delivery fee is in cart.py.
3. blog  yesterday
   database chosen, migration next.

Needs you
1. api
   Tests not run since 1 file changed (limits.py). Run the tests.

See one project with tabstop status <name>.
```

## Install

Needs [uv](https://docs.astral.sh/uv/) and git, and uv fetches Python 3.10 or newer. Other ways to install are in [docs/install.md](docs/install.md). After installing, `tabstop --version` should print `tabstop 0.3.1`.

```sh
uv tool install git+https://github.com/nyladic/tabstop
```

## Quickstart

1. Turn Tabstop on for a project, with your own folder in place of PROJECT-FOLDER.

   ```sh
   tabstop install PROJECT-FOLDER
   ```

2. Restart Claude Code, so new sessions there get Tabstop's hooks.
3. Work as usual, then run `tabstop` in any folder to see a screen like the sample above.

## How it works

Hooks start each session with a short card of the project's rules, last state and newest decisions. They ask the AI to end replies with note lines such as `tabstop now: ...` and `tabstop decided: ...`. Plain Python reads those lines from the transcripts into one SQLite file. [Architecture](docs/architecture.md) has the rest.

## Works with our other tools

Nyladic Labs makes three tools that work together.

1. Tabstop keeps where each project stopped, across your Claude Code and Codex sessions.
2. Connect brings Tabstop's state, and the files you allow, into claude.ai and ChatGPT.
3. Stanch checks an app before you launch it.

You are reading about Tabstop. Connect reads Tabstop and serves it to claude.ai and ChatGPT. Stanch adding its findings to Tabstop notes is planned.

## Privacy

1. Tabstop reads the conversations of the projects you install it for. Linked transcripts are not read.
2. It stores their text in `~/.local/share/tabstop`, or the file `TABSTOP_DB` names. Conversation messages are stored whole, and test commands lose key-like values.
3. Tabstop itself sends nothing. It has no telemetry, sync or update check, and it calls no model. Hooks add your notes and recent messages to the Claude Code session. That goes wherever Claude Code sends it.
4. Run `tabstop folders` to see where it is on. [docs/privacy.md](docs/privacy.md) lists every file it reads and writes. Printed credentials are masked. Tabstop is not a full secret scanner, so a secret in an unusual form can still show.

## Status and limits

1. Alpha. Tested in CI on Linux and macOS with Python 3.10 to 3.14. Windows gets a smoke test on 3.14 but is not supported yet.
2. Tabstop installs no Codex hooks yet. It reads Codex sessions from their transcripts, and only after you run `tabstop install --codex`.
3. `tabstop check` gives evidence, not proof. A file changed by a shell command, and any Codex edit, is not seen.
4. A note, task description, test command or problem line over 2,000 characters is stored cut to 2,000. The [limits](docs/reference.md#limits) list the rest.

## Updating

Run `tabstop update`. It runs `uv tool upgrade tabstop` or `pipx upgrade tabstop`, whichever installed this copy. It then prints what changed. If it cannot tell which, it prints both commands and changes nothing. Run `tabstop --version` to see the version you have.

## Docs

1. [Reference](docs/reference.md) documents every command, and [all docs](docs/README.md) lists the rest.
2. [Architecture](docs/architecture.md) shows how it is built.
3. [Design](docs/design.md) says why it is built this way.
4. [Privacy](docs/privacy.md) covers what is read, stored and run, including git.
5. [Security](SECURITY.md) says how to report a problem.

## Help and license

1. Ask or report in [Issues](https://github.com/nyladic/tabstop/issues) or at hello@nyladic.com. Report security problems as [SECURITY.md](SECURITY.md) says.
2. Open a feature request before any code. [CONTRIBUTING.md](CONTRIBUTING.md) has the checks, and [CHANGELOG.md](CHANGELOG.md) lists changes.
3. Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

Built by [Yateesh R](https://github.com/yatysh), founder of [Nyladic Labs](https://nyladic.com).
