# Why Tabstop is built this way

The main design choices behind Tabstop, meaning what we chose, why, what it costs and what would make us change it.

How the pieces fit is in [architecture.md](architecture.md), and what is read and stored is in [privacy.md](privacy.md).

## A local SQLite file, no server and no account

**Choice.** Tabstop keeps its record in one SQLite file on your computer, `~/.local/share/tabstop/tabstop.db` by default. There is no server to run, no account to sign in to and no sync.

**Why.** The record holds your session text, so it should stay on the computer where the sessions ran. SQLite comes with Python and gives the record transactions, so a batch of read lines and its file offset commit together, and FTS5 for search. One file is also easy to look into, copy or delete.

**Cost.** The record lives on one computer. Copying the file to another works only if your projects have the same paths there, and there is no move or backup command yet. Python's SQLite must include FTS5 and the JSON functions.

**What would change it.** Many people needing one record across several computers, which a single local file does not give them today.

## The standard library only

**Choice.** Tabstop has no third-party Python runtime dependencies. It needs Python 3.10 or newer, and Python's SQLite must include FTS5 and the JSON functions.

**Why.** A tool that reads your conversations should be easy to audit, and one install step should not pull in code you did not look at. It also keeps start-up fast, which matters because Claude Code starts a new Tabstop process for every hook.

**Cost.** We wrote and keep up things a library would have given us, such as a small replacement for `dataclasses`, a line scanner and table layout. We keep them small and tested.

**What would change it.** A library that does something the standard library cannot, with a gain worth the audit and the extra start-up time in hooks.

## Hooks that finish fast and never break the session

**Choice.** Each Tabstop hook runs under its own watchdog, set below the timeout that `tabstop install` gives Claude Code.

- session start at 11 seconds, against 15
- each prompt at 3.5 seconds, against 5
- the end of a reply at 3.5 seconds, against 5

On a failure or a time-out, a hook prints at most one fixed message, such as "Tabstop could not check for changes.", and exits with status 0.

**Why.** A hook runs on every prompt, so a slow or broken one would slow down or clutter every session. Reading the other transcripts is left to a background reader in its own process. The fixed messages never contain stored text, paths, counts or exception text, so a failure cannot leak anything into the session.

**Cost.** On a slow machine or a very large transcript, a prompt can get "Tabstop could not check for changes in time." instead of the update. What it missed can come on a later prompt, because nothing counts as delivered until it is written out. To start quickly, the dispatcher imports almost nothing before it routes, and that is why the `dataclasses` replacement exists.

**What would change it.** The time limits follow Claude Code's hook timeouts, so they would move if those did. The rule that a hook must not interrupt your session stays.

## The session writes its own notes

**Choice.** When a session starts, a hook asks it to end its replies with short note lines, such as `tabstop now: ...`, `tabstop decided: ...` and `tabstop rule: ...`. Tabstop finds them in the transcript with a regular expression. It does not ask a model to summarise the session.

**Why.** The session that did the work already knows where it stopped, so a second model call to work that out would cost tokens and could guess. Plain lines work in any client that shows text, and you can read, edit and grep them. A line that looks like a note but breaks the format is reported back to the session, not guessed at.

**Cost.** Notes are only as good as what the session writes. It can miss one or get one wrong, and Tabstop does not check that a note is true. The card and the note instruction use some of each session's context, and note lines use a few output tokens and must come at the very end of a reply to count.

**What would change it.** Evidence that sessions often skip or garble notes, or that the lines get in the way of reading replies. A replacement would still have to be read from the transcript by code, with no extra model call.

## No model to read the record

**Choice.** Every command runs no model, and the hooks never call one. The context the hooks add to a Claude Code session uses that session's tokens.

**Why.** Reading your own record should be free and quick, and the same rows should give the same answer every time. With no model call at all, Tabstop holds no API key and makes no network call itself.

**Cost.** What a model could read into a record, such as a summary of a day, is left out. Tabstop shows only what was recorded.

**What would change it.** A command that needs a judgement code cannot make. It would have to say so in its help text and in [privacy.md](privacy.md), and the list is kept short on purpose.

## Turned on per folder

**Choice.** `tabstop install <folder>` turns Tabstop on for one project. It adds the hooks to that project's `.claude/settings.local.json` and adds the folder to what the record may hold. It refuses your home folder, `/`, system folders and, unless `TABSTOP_DB` is set, temporary folders. A line from a session outside every installed project is not stored.

**Why.** Tabstop stores nothing until you say so, and then only what you named, so nothing from your other projects is stored. A folder as wide as your home folder would take in everything. An older version had a global install that read every project, and `tabstop uninstall --global` removes it.

**Cost.** Each project needs its own install, typed in a terminal, and a restart of Claude Code. A project is named by its folder path, so a moved or renamed folder starts a new project.

**What would change it.** If installing one folder at a time proves tedious, a way to name several at once. Reading only the folders you named is the point of this choice, so that part stays.

## Read-only transcripts, and a scratch database for trials

**Choice.** Tabstop reads Claude Code transcripts and Codex session files and never writes to them. It keeps its data only in its own data folder, or beside the file `TABSTOP_DB` names. Besides that data, it edits `.claude/settings.local.json` in the folders you install or uninstall, and the global Claude Code settings file for `uninstall --global`. Setting `TABSTOP_DB` points it at another database file, which tests and trials use.

**Why.** The transcripts belong to Claude Code and Codex, and reading them must not change them. Because they stay intact, anything Tabstop reads from them can be read again while the files exist, so a batch of fresh lines can be written with lighter durability. A newer Tabstop upgrades the database in place the first time it opens it, so a trial build belongs on a scratch file, not on your real record.

**Cost.** Tabstop reads file formats it does not control, so when Claude Code or Codex changes one, Tabstop has to follow. `TABSTOP_DB` picks the database only, and `install` and `uninstall` still edit the settings file of the folder you give them.

**What would change it.** If Claude Code or Codex offered a stable, documented export of session events, reading that would be better than reading their raw files.

## Proof from recorded facts, not a model's judgement

**Choice.** `tabstop check`, the proof line and `tabstop agents` are built from recorded facts, which are Claude Code's edit calls (Edit, Write, NotebookEdit), recognised test commands and their results, commit IDs, and what `git` says. `check` asks whether the newest decisive test run passed and started after the last recorded Claude Code code edit. A decisive run is one that passed or failed, and an `unclear` run does not count either way. It exits 0 when that is so, and also when no code edit is recorded, since then no test is needed. It exits 1 when the newest decisive run failed, no run followed the last code edit, or there is no run, so an earlier pass after the edit does not count once a later run fails. It exits 2 when the project is not found, the request is ambiguous, or the record changed while it was being read.

**Choice.** Docs edits need no test run, by the maintainer's rule of 2026-11-25. A file is documentation by its file ending alone, compared without case. The endings are `.md`, `.markdown`, `.mdx`, `.rst`, `.txt` and `.adoc`. The one exception is a `.txt` file that is a dependency or build list (`requirements*.txt`, `constraints*.txt`, `CMakeLists.txt`) or sits under a folder named `tests`, `fixtures`, `testdata`, `requirements` or `constraints`, which is code. Any other folder or file name does not count, and an edit with no stored path is code.

The list is `DOC_ENDINGS` in `core/proof.py`, its one place in the code, and `tests/test_doc_facts.py` checks the docs against it. Docs edits still count as edits in `tabstop agents` and every other edit count.

**Why.** A model saying the work is done is one more claim, not evidence. Parsed facts give the same answer every run and can be traced back to the transcript. A run shows as passed only when the tool's exit status or a runner's exact summary line says so, and anything else is `unclear`.

**Cost.** It is evidence, not proof.

- an edit made by a shell command (`sed -i`, a script) is not seen
- a recognised test command counts, whichever tests it ran
- Edits a shell command made are not seen, in Claude Code or Codex
- a turn undone with `/rewind` still counts

**What would change it.** More recorded facts, such as which files a shell command changed or which tests a run covered, would let these checks see more. A model's opinion would not be one of those facts.

## Tests with unittest, a tag runner and structural guards

**Choice.** The tests use `unittest` from the standard library. `tests/tagrun.py` runs the whole suite or the tests of one tag, and prints one line per failure class. A few tests parse the source with `ast` to hold rules across all of it.

- every resolver call names its store connection
- every top-level function and class is reached from a real entry point, and every table is both written and read
- every write into a stamped table goes through a named writer

**Why.** With no test dependency, a contributor runs the suite with the same Python that runs Tabstop. A privacy rule is easy to break in one new query, so a scan of the whole source catches what a test of one command would miss. Privacy tests assert on what was opened, not only on what was printed, and the tests turn on a guard that raises if a path leads into the real data folder.

**Cost.** `unittest` is wordier than other test libraries. The structural guards are strict. A new helper that no entry point reaches, or a resolver call without its connection, fails the suite until it is wired in.

**What would change it.** A test library that saves contributors more time than installing it costs. A guard changes only when the rule it holds changes.

## Prior art

The closest project we know of is Simon Willison's [`llm`](https://llm.datasette.io/), a command-line tool and Python library for working with many language models. By default it [logs all prompts and responses to a SQLite database](https://llm.datasette.io/en/stable/logging.html), and `llm logs -q` searches them.

Both keep a local, searchable record of work done with AI. Tabstop differs in three ways.

- it reads the transcripts that Claude Code and Codex already write, instead of being the tool you send prompts through
- it carries work state between sessions, meaning where a project stopped and what was decided. It is shown to the next Claude Code session
- it has no runtime dependencies
