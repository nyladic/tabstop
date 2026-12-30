# Architecture

How Tabstop is put together, for people who use it and people who want to change it. Commands are in [reference.md](reference.md), and what is read and stored is in [privacy.md](privacy.md).

Why it is built this way, and what each choice costs, is in [design.md](design.md).

## What Tabstop is

Tabstop keeps a local record of your Claude Code and Codex CLI sessions, per project, and shows where each project stopped, what was decided and what changed. It is a single Python package with no runtime dependencies, a SQLite file for storage, and two ways in, which are hooks that Claude Code runs and a command line.

Everything follows one path.

```text
transcript -> ingest -> store -> view -> render
```

Nothing in Tabstop uses a model.

## Package layout

```text
src/tabstop/
  hooks/    entry (the dispatcher), guard (watchdog), session, prompt, catchup (stop), delivery
  cli/      main.py (the parser), commands/ (one module per command group), target, output, help,
            settings, snapshot
  ingest/   transcript, codex, reader, repair, runscan
  store/    connection, migrations, schema, batch, transactions, ingest, reader, refs, search,
            scope, sources, states, actions, meta, paths, errors, codex_store, parallel, runs,
            runcodex, runmeta, runpass, checkpoint
  core/     notes, projects, readctx and the read* modules, view* modules,
            history, testruns, testparse, agents and agent*, proof, factbook,
            clip, clock, slim
  render/   text, grid, git, delta, card, status, search, overview, agents, since, notes, ...
```

`src/tabstop/__main__.py` and the `tabstop.py` at the repository root only start the program.

## Data flow

### Note lines

The session is asked, at session start, to end its replies with short lines.

```text
tabstop now: delivery fee is in shop.py
tabstop decided: the fee is 40, because the owner asked for it
tabstop rule: Claude runs the tests before every commit
```

The tags are `now`, `decided` and `rule`. The store keeps `now` as `state`. `stopped:` is still read as `now:`, and the older tags `state:` and `open:` are still read. So are the retired tags todo, ask, idea, done and dropped, which older stores and transcripts hold. They are stored as they were written and no screen, count or document lists them. We use plain lines in the reply text because every client that can show text can carry them, and because a human can read, edit and grep them. There is no tool call, no server and no format that only one program understands.

Two commands write by hand instead. `tabstop add` stores a note through the same writer, as the reply of a session named `add-you`, `add-claude` or `add-codex`, which a rebuild keeps. `tabstop todo` keeps its own `todos` table, which no transcript feeds, so the retired `open:` notes never reach it.

`core/notes.py` finds these lines at the very end of a reply with a regular expression and nothing else. A line that looks like a note but breaks the format is not guessed at. It is recorded as a problem and reported back to the session so the next reply can fix it.

Each note gets an ID derived from where it came from (the event and its position), so IDs do not depend on the order sessions are read in.

### Transcripts to events

Claude Code writes one JSON-lines transcript per session. `ingest/` reads these files incrementally.

The store remembers, per file, how far it has verified (a byte offset plus digests of samples of the content). If a file only grew, the reader continues from the offset. If the beginning changed, it reads the file again from the start.

The reader keeps your messages and the assistant's replies. From tool calls it keeps only facts, meaning the paths of edited files inside the project, commit IDs, each spawned agent's task, status, duration and token count, and each test run's command, result and failed test names. Other tool output and automated prompts are dropped.

`core/factbook.py` is the one place that counts and judges. It gives each project's test verdict, and every screen and JSON builder reads it from there, so the overview, status and card agree. The newest run with a result decides a verdict, runs at the same instant fail together, and a verdict belongs to a project or folder and never to one command. `core/proof.py` pairs the edits with the test runs, and only code edits need a run. An edit whose path ends in one of `DOC_ENDINGS` is a docs edit, which still counts as an edit everywhere else.

Reading happens in batches. A batch is parsed and hashed outside any transaction, then committed in one short write transaction together with its new offset. If the commit is lost, the rows and the offset are lost together and the bytes are read again, so nothing is half-read.

### The store

SQLite holds.

- events (messages)
- note rows
- per-file read state
- your actions (forget, unforget, erase)
- tables that older versions used for saved reports, now unused
- test runs
- agent runs, with their edited paths and commit IDs

Search uses an FTS5 virtual table over event text. A project's commits come from `git`, run as a subprocess when a card or status is built. An agent's commit IDs come from its transcript.

Notes are stored as they were written. What stands (which `state` is current, which note a `was:` replaces) is not stored. The `core/view*.py` modules work it out on every read from the notes plus your actions. This keeps the stored data simple and means a fix to the rules changes old answers too.

### Readers

Every command that shows data (`tabstop`, `status`, `search`, `show`) goes through one read path that takes a snapshot, gathers rows, reduces them to a view and renders it. `render/` turns the view into text or JSON.

## The session-start card and the per-prompt delta

Three hooks are registered in a project's `.claude/settings.local.json`.

- `SessionStart` prints the card, a short block (aimed at 2,000 characters) with the project's last state, rules, recent decisions and what changed in git since the last note. It also adds the note instruction and the names of your other installed projects. If the folder is not an installed project, or is ignored, it prints nothing. The card also names the last recorded run and warns about uncommitted files, commits on no remote branch and a detached HEAD. A run the last session made a moment ago may not be read yet.
- `UserPromptSubmit` prints the delta. Each session has a delivery cursor, the highest sequence number already shown to it. On each prompt the hook first reads the new lines of this session's own transcript and starts the background reader for the rest, then prints only what is new since the cursor, meaning notes written by other sessions in the same project, new problems, and anything still unread.

  If nothing is new it prints nothing, so a quiet project costs no context, apart from a notice that still has to be shown or one line while a background read is still running. The cursor (`hooks/delivery.py`) moves only after the text has been written out, so a failed write does not mark anything as delivered. It also moves for a turn with nothing to deliver, while the hook still holds the right to answer. Such a turn may still print a notice or the background-read line, and those lines alone never stand in for delivered content.
- `Stop` reads the finished reply and stores its note lines. It prints nothing.

Hooks run on every prompt, so start-up cost matters. The dispatcher in `hooks/entry.py` imports almost nothing before deciding where to go. A small replacement for `dataclasses` (`core/slim.py`) exists because the standard module pulls in `inspect` and `ast`, which cost some milliseconds on every hook start.

### The hook rule

A hook is designed to fail without interrupting your session. `hooks/entry.py` starts a backstop timer before importing anything else, and each hook runs its own watchdog of 11 seconds for session start, 3.5 for a prompt and for stop. A hook process ends in one ordered step (`finish` in `hooks/entry.py`): it flushes stdout and stderr, logs a flush error to `hook-errors.log`, then calls `os._exit`, so the interpreter never shuts down. It masks no signal and starts no timer for this, and it unblocks SIGINT and SIGTERM and sets them to their default action first, so a signal ends the process at once. A hook that hangs after that, for example on a full pipe, is ended by Claude Code's own hook timeout. The delivery record is written right after the answer is printed, with no wait between, and only when this hook printed it (not when the time-out sentence took its place, and not for content that was dropped before it printed; a turn with nothing new is recorded, so its cursor moves); a kill between the print and the record repeats that answer on the next turn.

If a hook is slow, or raises anything at all, a single lock lets only one answer through.

- The hook's own answer, or, when it raises, a fixed failure sentence such as "Tabstop could not check for changes." (`hooks/guard.py`, `hooks/entry.py`).
- On a time-out, the watchdog's fixed sentence, such as "Tabstop could not check for changes in time." (`hooks/entry.py`, `hooks/session.py`, `hooks/prompt.py`).

There are five fixed sentences, three for a failure and two for a time-out. Stop prints none of them. The process exits with status 0 either way.

The sentences never contain stored text, paths, counts or exception text. A closed pipe ends with exit 0 and no traceback. A full pipe blocks the final flush, and Claude Code's hook timeout ends the process by signal, not with status 0. Setting `TABSTOP_OFF=1` turns every hook into a no-op.

## Codex

Codex CLI runs the same three hooks as Claude Code, and `hooks/codex_input.py` names a Codex session as the store does, from strings alone, before the hooks run unchanged. `tabstop install --codex` registers one Codex home in Tabstop's own database. When the Codex plugin is off, it also adds the hooks to that home's `hooks.json`. The sessions are read from their rollout files on disk.

`ingest/codex.py` does not walk the folder looking for sessions. Codex keeps its own list of sessions in `state_N.sqlite`. Tabstop opens that file read-only through SQLite's authorizer set to deny by default, allowing only six columns of its `threads` table, plus the table names and that table's column list. A rollout file is opened only after that list says the session started in a project you installed.

Of each session it keeps your messages, the agent's replies and their `tabstop` notes, plus a run record of times, status, duration, token count and folder, and for a spawned agent its name and parent. From a main thread it also keeps the test commands and successful `apply_patch` files (`ingest/codextools.py`), as the same work and test run rows a Claude Code session gives. Reading runs when you run a command, or in the background when a Claude Code hook starts the reader.

Codex sessions are stored in the same tables as Claude Code sessions, tagged by tool, so the same code reads both.

## Privacy model

Tabstop's rule is that it stores nothing until you say so, and then only what you named, which is the projects you install. An install from an older version that read every project keeps reading every project until you run `tabstop uninstall --global`. Before install, `tabstop` lists Claude Code's history folders and checks for transcript file names, but opens no transcript.

- **Install scope.** `tabstop install <folder>` is the only thing that adds a project. It takes one folder, and refuses the home folder, `/`, system folders and temporary folders (`refuse_target` in `cli/target.py`), because a scope that broad would read everything. Temporary folders are allowed only when `TABSTOP_DB` is set, which tests use.

  A project is a git repository with its worktrees, or the folder itself. A transcript line from a folder outside every installed project is not stored. If you later install a project, lines skipped earlier for being out of scope are read again.

- **Read snapshots and authorization.** A read does not ask the filesystem or the database "is this allowed?" at each step, because the answer could change halfway through a command. Instead each read opens one snapshot (`core/readctx.py`), which is one transaction that captures the following.

  - the scope
  - the ignored folders
  - the generation counters
  - a temporary table of the folders this read is allowed to show

  Every query that produces rows or counts joins against that table, so a row from outside the project cannot be shown, counted, or used to answer an "is there anything here" question. Before output is emitted, the snapshot rechecks the generation counters and discards the result if you ran `ignore`, `erase` or `forget` meanwhile. Code that would resolve a folder without a store connection inside a snapshot raises instead of guessing.

- **No outbound network.** Only the board imports the HTTP server to listen on 127.0.0.1. Serving and refreshing use no outbound connection or DNS lookup. Tabstop has no telemetry or update check. It runs your `git`.

- **No model call.** No command calls a model, and the hooks never do. They do add your notes and recent messages to the Claude Code session, which Claude Code sends wherever it is configured to. The assistant that writes the note lines is the session you were already running.

- **Ignore and erase.** `tabstop ignore <folder>` keeps a folder out permanently. `tabstop erase <id>` deletes stored text and remembers a fingerprint so a re-read does not bring it back. Codex messages are fingerprinted by content for this.

- **Limit.** A session is told the names of your other installed projects and can run `tabstop` on them. Tabstop separates what is stored and shown per project, but it is not a wall between projects that you have installed.

## The database and migrations

The store is one SQLite file, by default `tabstop.db` in `~/.local/share/tabstop` (or the path in `TABSTOP_DB`). It runs in WAL mode, with `secure_delete` on and owner-only file modes, which are 0600 for the files and 0700 for the default folder. A folder named by `TABSTOP_DB` that already exists keeps its own permissions (`store/connection.py`). A `-wal` and `-shm` file sit next to it, plus a `.reader.lock` file so only one background reader runs.

The schema version is kept in `PRAGMA user_version`. `store/migrations.py` holds numbered functions (`upgrade_5` ... `upgrade_19`). All the steps a store needs run in one transaction, and each sets the new version at its end. Opening a database newer than the code refuses to run rather than guess.

An older one is upgraded in place, and your messages and notes stay. Each migration checks what already exists before it changes anything, so a run interrupted halfway can be repeated. The upgrade runs in whichever hook opens the store first, so a step whose work grows with your history only leaves a mark. Schema 14 adds its columns and the `relist_14` mark, and the readers that read the whole history (the background reader, and `tabstop agents` and `check`) list the subagent files it owes a read from their first byte, 64 sessions per committed batch, carrying on from the last batch after a kill.

Durability is left at SQLite's default, `synchronous = FULL`, except in one place. A batch of freshly read transcript lines runs under `NORMAL`, then `FULL` is put back. That is safe only because those rows can be derived again from the transcript, and the read offset commits in the same transaction. Your own actions and the delivery cursor never use `NORMAL`.

Test runs never touch the real store. When tests run, a guard raises if any path resolves into the real data folder.

## Paths and macOS

Which project a transcript line belongs to is decided from the folder it ran in. Claude Code names its transcript folders by turning a path into a slug, which is ambiguous (`/work/shop/private` and `/work/shop-private` give the same slug), so the slug alone is never trusted. On macOS, `/var`, `/etc` and `/tmp` are links into `/private`, and a session may report either form. Tabstop treats them as one folder, but only when the link actually exists on that machine.

## Why there are no dependencies

A tool that reads your conversations should be easy to audit, and one install step should not pull in code you did not look at.

The standard library has what we need.

- `sqlite3` with FTS5
- `json`
- `argparse`
- `subprocess` for git and the background history reader
- `threading` for the watchdog

A dependency-free tool also installs with `pipx` on any machine with Python 3.10 or newer, and starts quickly, which matters for hooks. The cost is that we wrote things a library would have given us (the small dataclass, the line scanner, table layout), and we keep them small and tested. SQLite must include FTS5 and the JSON functions, and the standard python.org, Homebrew and distribution builds do.

## Tests

Tests use `unittest`. Always set `TABSTOP_DB` to a throwaway file, so your real record is never touched. It picks the database only, and `install` and `uninstall` still edit the settings file of the folder you give them.

```sh
TABSTOP_DB=/tmp/tabstop-test.db python3 tests/tagrun.py all
```

`tests/tagrun.py` runs the whole suite or only the tests with one tag, and prints one line per failure class instead of every trace.

A worker that goes 15 minutes without finishing a test is stuck. A watchdog prints every thread's stack and exits it, so the run fails with the test's name in the log in place of waiting for the CI limit. `TAGRUN_TIMEOUT` sets the seconds, and tagrun refuses a value that is not a finite number above 0.

With `-j auto` it runs the suite in parallel. Each test module goes to one of several worker processes, one for each CPU less two, and in CI one for each CPU. Each worker is `tagrun.py` itself running its share, with its own database next to the one in `TABSTOP_DB` and its own temporary folder, so no two workers share a store or a temporary folder. The shares are balanced by how long each module took in the last run, and by test counts on the first run. A module that would take longer than an even share is split by test class over several workers. The tests that must have the machine to themselves run alone after the others. Most of them have time limits that a busy machine would miss, and `test_public_hygiene` reads the scratch folders other tests make in the checkout. `SERIAL` in `tagrun.py` names these modules and says why for each. The summary is the same as a run in one process, with one more line giving the wall time and the number of workers.

A few tests are structural rather than behavioural. They parse the source with `ast` to check two things.

- Every resolver call names its store connection.
- Every function and table is reachable from a real entry point.

Privacy tests assert on what was opened, not only on what was printed.

`tests/test_doc_facts.py` checks a chosen set of numbers and lists the public docs state, such as the schema version, the stored-text limit, the hook limits, the fixed sentences, the Python versions, the commands and the docs endings. It reads each from its one source in the code and fails naming the doc line when a doc says otherwise. It checks the sentences it knows, so a new claim worded another way needs its own entry.

CI runs these checks.

- the suite on Linux across Python 3.10, 3.11, 3.12, 3.13 and 3.14
- the suite on macOS before a release
- ruff and codespell
- a smoke test on Windows with Python 3.14
- an install of the built package into a clean environment
- a check that the source archive carries the tests
- on a pull request, its title
- CodeQL, pip-audit and gitleaks

## Where to start reading

If you want to follow one piece of data end to end, read in this order.

1. `core/notes.py`: finds note lines at the end of a reply and gives each an ID
2. `ingest/transcript.py`: turns a Claude Code transcript into events
3. `ingest/codex.py`: reads Codex sessions, meaning the session list, admission and the bounded line scanner
4. `core/projects.py`: decides which project a line belongs to, and what is in scope
5. `store/schema.py`, `store/migrations.py`: the tables and how an older database is upgraded
6. `store/batch.py`, `store/transactions.py`: how a read batch and the durability levels are committed
7. `store/actions.py`, `store/search.py`: your actions, and search
8. `core/view.py` and `core/view*.py`: works out what still stands, and nothing here is stored
9. `core/readctx.py`: the read snapshot every surface goes through
10. `render/`: turns a view into the text a person or a session reads
11. `hooks/entry.py`, `hooks/guard.py`: the dispatcher and its watchdog
12. `hooks/session.py`, `hooks/prompt.py`, `hooks/catchup.py`: the three hooks
13. `cli/main.py`, `cli/commands/`: the parser and every command

## Adding a command

A command belongs in `cli/commands/`. It should.

- Open the store.
- Take a snapshot through the read path.
- Ask `core/` for a view.
- Hand the view to `render/`.

Do not query the store from a renderer, and do not print from `core/`.

If the command shows rows, they must come from the snapshot's allowed folders, and the structural tests will fail a resolver call that does not name its connection.

If the command writes (for example a new kind of action), it runs in its own transaction, not under the relaxed durability used for ingest, and it bumps the generation counter so a read in progress discards its result rather than showing something stale.

No command calls a model, and a new one should not.

## Contributing

Pull request titles follow Conventional Commits, and a squash merge fills the commit subject on `main` from the title, as [CONTRIBUTING.md](../CONTRIBUTING.md) describes.
