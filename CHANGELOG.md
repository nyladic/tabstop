# Changelog

All notable changes to Tabstop are listed here. The format follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.0] - 2026-11-28

The first public version. Tabstop shows where each project stopped, and nothing else.

### Added

- `tabstop` shows where each project stopped, its tests and what was decided. `tabstop status <project>` shows one project in full.
- `tabstop agents` shows what each agent did (Claude Code sessions and subagents, Codex threads), with its state, what it edited, what git says about those files, and its own test evidence. `tabstop resume <id>` shows where one run stopped and how to carry it on.
- `tabstop check` says whether a recorded passing test run came after the last recorded edit. It exits 0 when so (or when no edit is recorded), 1 when not, and 2 on an error. `tabstop status` and the session card show the same line. A run that only changed docs needs no test run.
- `tabstop search` finds anything you or the AI said, and `tabstop show` reads the whole turn.
- `tabstop whats-new --json [--since <cursor>]` is a JSON change feed of the notes and test runs recorded after a cursor.
- JSON contract 2 for `status`, `search`, `show` and `whats-new`. Each call prints one strict document with `"contract": 2` and a `"kind"`, and an error prints an error document on stdout with exit 1, 2 or 3. A call reads only what the store holds and writes nothing. [docs/json-contract.md](docs/json-contract.md) lists every choice. Add `--rich` to `status`, `search` or `show` for the fuller object with `"version": 1`.
- Hooks for Claude Code, so new sessions in installed projects start knowing where they stand. The AI is asked for three kinds of note line, `tabstop now:`, `tabstop decided:` and `tabstop rule:`.
- Codex CLI sessions are read too, after `tabstop install --codex`.
- `tabstop install` and `tabstop uninstall` turn Tabstop on and off for a folder. `tabstop folders` lists where it is on and `tabstop ignore` keeps a folder out for good.
- `tabstop forget`, `unforget` and `erase` fix or remove a note by hand.
- Older agent history is read in the background after an update, so no command waits for it. `tabstop agents`, `tabstop resume` and `tabstop check` wait, because that history is what they show.
- A note, task description, test command or problem line over 2,000 characters is stored cut to 2,000 characters, the last being `…`. Conversation messages are stored whole. A project with no stopped note shows its last commit. A project quiet for 7 days raises no `!` in the overview.
- Output is plain text with bold for the main facts and dim ids, dates and paths. It carries no colour with `NO_COLOR` or `TERM=dumb`, and no escapes at all when piped or with `--json`. A searched word stays bold on a terminal.
- One cleaner prepares every note, message, command and name for the screen at print time, and stored text stays exactly as written.
- A local database in `~/.local/share/tabstop` (or `TABSTOP_DB`). Tabstop uses no model, and has no telemetry, sync or update check of its own.
- A code of conduct (Contributor Covenant 2.1), with hello@nyladic.com for reports.

### Not included

- There is no to-do list. Tabstop reports where work stopped and what it can show from its records, such as failing or untested edits. Notes written with the tags `todo`, `ask`, `idea`, `done` and `dropped`, which earlier builds asked for, are still read and stored, and no screen, count or document lists them.
- `watch` and `report` are not in this version. They return in 0.3.1.

[0.3.0]: https://github.com/nyladic/tabstop/releases/tag/v0.3.0
