# Changelog

All notable changes to Tabstop are listed here. The format follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.5.0] - 2026-12-08

### Added

- A Claude Code plugin in `plugin/`, with `plugin/.claude-plugin/plugin.json` and `plugin/hooks/hooks.json`, listed by `.claude-plugin/marketplace.json` at the repository root. Add it with `claude plugin marketplace add nyladic/tabstop` and `claude plugin install tabstop@tabstop`, and remove it with `claude plugin uninstall tabstop@tabstop`. Why: Claude Code can then list, install and remove the hooks itself. It ships no commands, skills, agents, MCP server or `bin/`, and it needs the `tabstop` command. The plugin sits in its own folder so Claude Code copies only its two small files, not the tests and docs.
- Without the `tabstop` command, the plugin's session start prints one line saying how to install it, and its other hooks stay silent. Why: a missing command must not break a session.
- `docs/plugin-spec.md` names each check and the test that holds it.
- Codex support, with the same three hooks. `tabstop install --codex` now adds the start-card, per-prompt and catch-up hooks to `$CODEX_HOME/hooks.json`, keeping every other hook, and `tabstop uninstall --codex` removes only those. The plugin loads in Codex through `.agents/plugins/marketplace.json` and `plugin/.codex-plugin/plugin.json` next to the Claude Code ones, so one repository serves both, and `codex plugin marketplace add nyladic/tabstop` adds it. Codex runs a hook only after you trust it with `/hooks`, and skips it silently in `codex exec` unless `--dangerously-bypass-hook-trust` is given. Why: a Codex session started with no card and no changes since the last turn, though Codex has the same hook events and the same output form. `docs/codex-spec.md` names each check and its test.
- Test runs and `apply_patch` edits in a Codex session are now read from its rollout, so `tabstop check`, status and the card count them as they do for Claude Code. Why: `check` was blind to Codex work. Commits Codex ran and sub-agent threads are read too, a record of any size is read whole, and the per-run `tabstop agents` view and its JSON fill edits, changes, commits and tests for a Codex run. `tabstop folders` lists the Codex home and its `hooks.json`. A file a shell command changed is no edit, as in Claude Code.

### Changed

- A hook claims a Codex call by its `turn_id`, which Codex sends where Claude Code sends `prompt_id`, so the plugin and `hooks.json` together answer once. The release tooling also writes and commits `plugin/.codex-plugin/plugin.json`.
- The start card tells the agent to name Claude or Codex for what it does, not only Claude. The status screen's Codex line no longer says tests and file changes come from Claude sessions only.
- A hook now claims its call before it runs. Claude Code gives a hook the same session_id, prompt_id and event whichever way it was loaded, so the first copy to start runs and any other copy of that call stays silent. This holds for the plugin, for hooks in settings, and for a plugin loaded with `--plugin-dir`, and no settings file is read to decide. Claims are small files in a `claims` folder beside the store, forgotten after 60 seconds. Why: Claude Code runs a plugin's hooks and settings hooks side by side, so one event could answer twice, and guessing from `enabledPlugins` was wrong for project settings, `--plugin-dir` and older copies. A hook with no session_id, or a prompt or stop hook with no prompt_id, always runs. A copy older than 0.5.0 takes no claim, so after updating run `tabstop install FOLDER` again, which points the settings hooks at the new copy.
- `tabstop install` writes the hooks to settings as before, with or without the plugin, and `tabstop folders` lists them. Why: stand-down is now decided when a hook runs, so removing the plugin never leaves a project without hooks, and install records only what it changed.
- The plugin's missing-command line names version 0.5.0 or newer and both remedies, adding the folder to the PATH Claude Code uses or installing the command. Why: the command can be installed but absent from that PATH.

### Fixed

- The release tooling now writes and commits `plugin/.claude-plugin/plugin.json` too, so a release no longer leaves the plugin on the old version. Why: only three files were listed.

- A hook process now ends by `os._exit` after flushing stdout and stderr, instead of shutting the interpreter down. A failed hook, and a flush that fails, are noted in `hook-errors.log`. Why: on macOS with Python 3.11 and 3.12 a hook sometimes crashed at exit (signal 11, nothing printed). A cancelled timer thread waking during interpreter shutdown is the likely cause, not proven. The crash came from the hook's own exit and changed no stored note. The exit masks no signal and starts no timer: a hook stuck after its answer, for example on a full pipe, is ended by Claude Code's hook timeout. The record that a note was delivered is written right after the answer is printed, with no waiting in between. Nothing is recorded when the hook's own time-out sentence was printed instead of the answer, or when the content was dropped before it printed, even if a notice printed in its place. A turn with nothing to deliver is recorded only while the hook still holds the right to answer. A turn with nothing new is recorded, so the cursor moves. A hook unblocks SIGINT and SIGTERM and sets them to their default action on entry, so a signal ends it at once. With `TABSTOP_DEBUG=1`, a broken stderr no longer stops the log line. A process killed between the print and the record repeats that answer on the next turn. A hook run with `TABSTOP_OFF=1` returns without this, and a kill that cannot be caught still ends it at once.
- `tabstop --help` and the reference no longer name a private product in the `--json` line, and the 0.4.0 notes no longer do either. Why: a user cannot look it up.

## [0.4.0] - 2026-12-06

### Added

- `tabstop update` runs `uv tool upgrade tabstop` or `pipx upgrade tabstop`, whichever installed this copy, then prints the changelog sections between your old version and the new one. It says which manager it chose and why. When it cannot tell, it prints both commands and changes nothing. Why: updating meant knowing how you installed and then reading the changelog by hand. Tabstop still makes no network call, because the package manager downloads.
- `src/tabstop/CHANGELOG.md` ships in the package, so the upgraded copy can print its own changes. Why: an installed copy had no changelog to read.
- `.github/workflows/release.yml`, `scripts/release.py` and `scripts/version_sync.py` compute the next version from commit titles and open a release pull request, and merging it tags, releases and tests the tag. Why: the version was chosen and written by hand in several places.
- `tabstop todo` with add, done, reopen, edit and remove, and a To do section in status. Why: there was no quick place to keep small things for a project from the terminal. It is commands only, with no model call and nothing read from transcripts, because agent-written open items in earlier versions went stale with nothing to close them.
- `tabstop add [type] "text"` records a now, decided or rule note by command. Why: a fact you knew had no way in unless a session wrote it.
- `status --json --rich` gains `todo` and `todo_older`. Plain `status --json`, contract 2, is byte for byte the same, so programs that read it see no to-dos until a later change.
- `tabstop status --progress` and `--problems`.

### Changed

- The README is rewritten to the Nyladic README guide, and the long notes on git hardening, colours and wrapping moved to `docs/privacy.md` and `docs/reference.md`. A new `docs/install.md` holds the pipx steps. The pitch sentence is split in two, so each sentence is 20 words or fewer. Tests now check the README against the guide, which has no Quickstart or Python badge. Why: a stranger could not tell in one screen what Tabstop is and what to type first, and the caveats sat above the install command.
- The version is kept in `pyproject.toml`, and `scripts/version_sync.py` writes it to `tabstop.__version__` and the shipped changelog. A test fails when a place disagrees. Why: the version was written by hand in several places and the README had drifted from the package.
- The to-do list and the notes `tabstop add` writes print in format D, like the other reading commands.
- Status and the other reading commands now print short sentences under headings, because the column layout was hard to read on a phone and in chat. `tabstop`, `status`, `check`, `agents`, `resume`, `search` and `show` follow one layout, called format D. A header block has the name in bold and facts in a grey label column. The answer is one sentence, then each section has a heading and numbered points. "Needs you" is always last, and a grey hint line ends the screen. Empty sections are left out.
- Text wraps to the terminal width, or 80 columns when Tabstop cannot tell, and a wrapped line lines up under the first letter of its text. A command, such as the `agent-snapshot restore` line of `resume` or `claude --resume`, is printed whole on one line and never wrapped. A hint that holds a command, such as "To read a whole turn, run tabstop show <id>.", breaks before the command and never inside it.
- Section headings are blue (24-bit colour, else 256 colours, else bold alone), "Needs you" and failures are red, and labels, dates and IDs are grey. Nothing is coloured with NO_COLOR, TERM=dumb or piped output, except that a searched word stays bold.
- Notes are shown word for word, with a full stop added only when one is missing. In search, a `now` note that a newer `now` note of its project outranks is marked "earlier", and `show` says whether a note is current with yes or no. Times use the 24-hour clock.
- `tabstop agents <id>` is in format D too. A header has the run's facts, then Edits, Commits, Tests and Saved work are sections of numbered points, and each restore command is kept whole.
- `tabstop status` keeps what it showed before in the new layout. A quiet project's unrun or failed tests are a `tests` row in the header, the notes another session wrote today are pointed at in a grey line, and `--all` says how many commits and unnoted turns came after the stopped note.
- A command in a hint stays whole on one line at any width, also a long one such as `tabstop status <name> --decisions --all`. The line may run past the width, so the command copies and runs. Before, a narrow terminal split it at a dash.
- An error that offers a command, such as "Run it again with one of those names, such as tabstop status <path>.", breaks its line before the command and never inside it, because a command split across two lines no longer copies and runs. Error messages now keep commands whole the same way hints do.
- `tabstop status --tests` and `--all` say the tests proof as a sentence, such as "Tests not run since 1 file changed" or "Passed after the last edit at 09:12". Before this release these views left it out. Only the short view leaves out a proof that is fine.
- `tabstop status --problems` lists the tests that need you and says how many problems it leaves out, with the command for the rest.
- `tabstop show` of a note keeps its history in the new layout. A forgotten or brought back note says so, and a replacement says which note it replaces and which replaced it, also when the note has no other version.
- `tabstop search` of every project names the project of each result, also when all results are from one project.
- `tabstop show` no longer paints `current   no` red, because a replaced note is not a failure.
- The heading "Earlier today" is used only when every note under it is from today, else "Earlier in that session" with dates.
- `--json` is listed under For programs in `tabstop --help`, because next to the reading options it looked like another way to view the output. `whats-new` moved there too, since it only prints JSON.
- `tabstop status` opens with a short view. It shows up to 4 recent `now` notes of the session that noted last, a `needs you` line that names the project and day, and one `more` line of counts with the flags that list them. Before, six notes in one session showed as one.
- The section flags `--decisions`, `--rules`, `--commits` and `--tests` show the newest 5 of their kind and end with `and N more`. Add `--all` to list every row. This changes the text view only.
- `tabstop status --all` lists every `now` note. Before, it showed only the newest while the short view promised everything there. The "and N more" line of each capped flag now names the command that lists the rest, with `--all` and, for tests, `--with-unclear`. Before, it repeated the same capped view.
- `--progress` and the short view keep the order the notes were written in, also when one reply holds several. Before, notes with one time were ordered by their IDs, which dropped and shuffled steps.
- `--problems` keeps the newest 5 problems, not the oldest, and lists the tests that need you first. Before, a project whose only problem was tests not run showed an empty view.
- Bare `tabstop` no longer ends with the routine "Next, run tabstop status" line. The line stays only when no project is listed.
- `tabstop folders` and `tabstop install` no longer end with the routine "To turn it off" line, and `install` no longer suggests adding another folder.
- `tabstop resume` shows what was asked, the status, where it stopped and the snapshot, then the brief. Its edits, commits and tests are in `tabstop agents <id>`. The JSON is unchanged.

### Fixed

- After the jobs of a long first read finish, the wait for their last progress messages now has one fixed deadline, and progress never passes 100 percent. Why: that wait could run on while messages kept arriving, a file that grew during the read could count past the total, and a worker could block at exit on a full progress pipe. Each job now counts only its own share, and no worker waits to flush at exit.
- Tests that place notes near the current time keep them in the past around local midnight. Why: notes placed up to two hours ahead crossed midnight late at night and turned "today" into a date, so the tests failed for two hours every night.
- Notes added with `tabstop add` in two projects no longer show together in `tabstop show`. Why: every addition shared one turn, so a note of one project printed beside another's. Two adds at the same moment can no longer share a turn either.
- `tabstop todo` and `tabstop add` refuse an ignored folder, with or without `--project`, and refuse a name two folders share until a path is given, as `status` does. Why: the installed-folder fallback skipped both checks and could write to the wrong project.
- A rebuild keeps the folders of notes added by command, so their project still shows in status. Why: the rebuild deleted the folder records and nothing restored them.
- Status and `tabstop --all` list a folder that holds only to-do items and show its To do section. Why: they reported nothing recorded for it.
- `todo add` and `add` refuse text that holds a secret even when it also holds the word `[redacted]`. Why: the check looked for the marker, so a text that already had one passed.
- `tabstop todo remove --json` prints one JSON document for yes and for no, with the question on stderr, and the document says `removed`. Why: the question went to stdout, so the output was not JSON.
- Contract `--json` reads of a store that has not yet been upgraded for the to-do table answer instead of `not_ready`. Why: the to-do table raised the schema number, and a read that may not write refused until a plain command had upgraded the store. The to-do table is the only change, and no contract call reads it.

### Unchanged

- The session card and `status --json` (contract 2) are byte for byte the same. The overview's `--json` differs only where a folder holds just to-do items.

## [0.3.1] - 2026-12-01

### Fixed

- A test command with an unquoted `Authorization: Basic <credential>` header no longer keeps the credential. After the names Authorization, Proxy-Authorization, X-Api-Key, Api-Key and Cookie, the scheme word and the value that follows are hidden, in a quoted header, an `-H` value or a bare word.
- Running `tabstop erase` again on an ID that is already erased now retries the imported copies that are still owed and says the true state. It exits 3 with the same "copies pending" message while they remain, and 0 once they are clean.
- An erase now looks at the message ID first and blanks every string in that message, whatever shape its content has, so a text block whose text is null, a number or missing can no longer keep the erased text in a later block. A note erased in a later block is found past such a block too.
- A transcript line that is valid JSON but of a shape Tabstop does not know is skipped like one nested too deeply, and the file is read to its end. Before, it stopped the file for good. Skipped lines are not counted anywhere, so `Scan.skipped` is gone.
- `tabstop status` says "1 linked folder skipped" when Claude Code's history holds folders that are symbolic links, which Tabstop has never followed. The line is plain text and the JSON is unchanged.
- Python 3.14 loaded `ast` in a hook, through the erase result class. It is a plain named tuple now, so a hook stays light on every version.
- The hook failure log is opened for append and locked while a line is added or the log starts over, so two hooks failing together no longer overwrite each other's line.
- The retry of an owed erase and the clean-up of erased names each keep their own ten-minute back-off, so a clean-up that keeps failing cannot hold back an erase.
- `Journal.popitem` on an empty journal raises `KeyError`, as a dict does. Reading runs catches only a lost file, a busy store or bad JSON, and any other fault now reaches the hook guard, which logs it.
- Tests that make symbolic links are skipped, with the reason, on an account that may not make them. The test of malformed transcript records now asserts the exact outcome of each.
- An owed erase removes unparseable lines in every imported file, including one that has nothing to do with the erased note. This is deliberate and documented. Imported files are always JSONL, and an unreadable line may hold part of the erased text.
- An erase scrubs every string of an erased imported message, whatever the shape of its content, so text no longer survives in string content, in a later text block or in a tool result.
- `tabstop erase` now says when the record is erased but some imported copies could not be blanked, and exits 3 until a later command finishes them. The legacy clean-up of erased project names uses the same ten-minute retry limit, so an unreadable import no longer makes every open scan the imports folder.
- A folder that is in no repository, or that sits in the home folder's repository, is asked about once per process, like a folder that has one.
- A slow `git log` no longer crashes the overview on Windows, which has no process groups.
- The run journal's `update` and `|=` read their argument once, so a generator of pairs works. A lone surrogate from a path or name that is not UTF-8 shows as U+FFFD. Subagent transcripts and their meta files are opened as regular files only. A transcript line nested too deeply to read is skipped, and the scan goes on, where before it stopped the file with an error.
- A stray or damaged file in the imports folder no longer stops an erase or locks the store, since every reader of those files now skips a file of the wrong shape. Imported files are ordinary transcripts and hold many kinds of record, so a line is damaged only when its bytes are not valid UTF-8 or it is not valid JSON. Each line is decoded on its own, so one bad byte costs only its own line, and every valid JSON line of any type, such as a tool call or a summary, is kept. When an erase is owed, damaged lines are removed, since a cut line may hold part of the erased text, and a file is rewritten in one step. With no erase owed, nothing is removed. The one-time clean-up of project names in older erased files follows the same rule. A folder that cannot be listed, a file that cannot be read or a replacement that fails is not skipped. The erase keeps its rewrite owed, still handles every other file, and the next command tries again. The clean-up is not marked done while a file could not be handled, so the next command tries it again, and the store always opens.
- An owed erase now removes every imported line that Tabstop's JSON reader cannot parse, whatever the reason, whether bad UTF-8, a syntax error or nesting too deep. This replaces the earlier exception for deep lines, which could keep erased text that had no ID in it. A line that parses is decoded and checked for erased IDs on the decoded values, so an ID written with JSON unicode escapes is found, and an unrelated valid line is kept. Imported files are always read line by line, as JSONL is, and the whole-document fallback is gone, so a pretty-printed file is no longer kept whole. A real transcript never comes near the nesting limit. If a file cannot be read, the erase retries at most once every 10 minutes, with the time kept in the store, so one unreadable file no longer makes every command scan the imports.
- Git older than 2.26, which lacks `config --show-scope`, is still read. The filter check falls back to the local and worktree config, and refuses only when that fails too. A project that is in no repository shows no git line, and one git must not be asked about shows "git unknown" once. Git runs with `GIT_OPTIONAL_LOCKS=0`, so a read never takes the index lock, and its output is decoded as UTF-8 on every platform, so a non-ASCII path reads the same everywhere.
- The overview's repository lookup counts against its time budget, gets only the time left, and is skipped when none is.
- After a credential flag in a test command, the next word is read as another credential flag only when it starts with `--` or is a listed short flag. Any other word is the hidden value, so `--password -secret tests` keeps `tests`.
- The run reader's undo journal records every way a dict can change, `setdefault`, `update`, `pop`, `popitem`, `del`, `|=` and `clear` included, so a rejected line is always taken back whole.
- Tests that need control characters in file names or symbolic links skip on Windows with a reason.
- Reading and writing files no longer fails on Windows, where `os.O_NOFOLLOW` does not exist. Without it a link is still refused by a check on the file itself.
- `status` and `diff` now ignore submodules, so a submodule's own config, which is never checked, cannot run a filter program.
- A hook that quietly drops a failed delivery record, a failed proof line or a failed run read now leaves a line in `hook-errors.log` too. A cut last line in a transcript and a spent deadline are expected and leave none.
- A failing rollback after a failed commit no longer replaces the commit error. Each folder's repository and filter check runs once per process, not before every git call. A flag such as `--session-token` is hidden by its words, not by a dead list entry.
- JSON nested too deeply to parse is now an error like any other bad JSON, in imported files, Claude and Codex transcripts, settings files and hook input, with its own kind so a caller can tell it from a syntax error. It no longer aborts an erase, blocks later files or stops a command. All such parsing goes through one helper.
- A transcript line of the wrong shape adds nothing to what a read found, and is recorded as a read error, not a crash that left the file stuck as could not store it, and reading runs never stops a command on one bad file.
- `tabstop ignore` and the repair marks now roll back when a write or its commit fails, so no half-open write is left behind.
- The background reader and the hook commands stay quiet on a store from a newer Tabstop, or on any other fault, instead of printing a traceback.
- Every git call now goes through one helper that removes the GIT_* variables, turns off the pager, and sets off `core.fsmonitor`, hooks, signature checks, external diff programs, text conversion filters, `gpg` programs, the credential helper and automatic maintenance. Git finds the repository of a folder as it normally does, so a submodule, a linked worktree, a repository with a separate git directory and a folder inside a repository all work, as in 0.3.0. One function decides, for the screens, agent checks and install. It refuses a repository whose top folder is your home folder or holds it, such as a dotfiles repository, and git is told never to look above your home folder. A leading git option other than `-c` is refused. Other settings in a repository's own config are still read. Before `status` and `diff`, git's effective config is read, includes and worktree config as well. When a repository-controlled scope names a `filter.<name>.clean`, `smudge` or `process` program, or the config cannot be read, no status or diff is run and the uncommitted count and diff show as unknown, so a repository cannot run a program through a file filter. Filters in your global and system config, such as git-lfs, are allowed.
- Agent file checks read git paths with `-z` and split the log by its record structure, so names with non-ASCII letters, a leading control character or a leading newline match the paths in transcripts.
- Transcripts are found and opened one way everywhere. A transcript file is opened without following a link and only when it is a regular file. One helper lists the subagent files for the background reader, repair, the re-read and the signature check. The walk skips a project folder, a session folder, a `subagents` folder and a transcript file that is a link, at every level. The transcripts folder you set or the default one is not checked, because you may link it on purpose.
- A test command is stored whole when a flag only has "auth" or "token" as part of a setting name, such as `--no-auth` or `--token-count`. The word after a flag that names a credential is always hidden as its value, even when it starts with a dash, unless it is itself a credential flag, which then hides its own value. So a harmless word after a credential flag may be hidden too, such as `--maxfail` in `--auth --maxfail 3`. A `name=value` flag hides its value as before. Flags that name a credential in any spelling are covered, such as `--auth-header`, `--authHeader`, `--AUTH_TOKEN`, `--x.api.key` or `--bearer`. A secret in a quoted header is removed whole, with its quotes. When the hidden word is an auth scheme (bearer, basic, token, digest or apikey, in any case), the word after it is hidden too, so `--auth-header Bearer <token>` no longer leaks the token.
- `tabstop install` leaves a settings file alone when its hooks are not groups of objects, instead of failing. `tabstop uninstall` walks such a file tolerantly and removes only its own hook entries, and `tabstop install` no longer fails on an `outputStyle` that is a list or an object.
- Edits to `requirements*.txt`, `constraints*.txt`, `CMakeLists.txt` and any `.txt` file under `tests`, `fixtures`, `testdata`, `requirements` or `constraints` now make recorded tests stale, because they are code, not docs.
- A hook that fails stays quiet for you, but now leaves one line (time, hook, kind of error and where, never the message) in `hook-errors.log` beside the store, mode 0600, and prints it to stderr when `TABSTOP_DEBUG=1`. This covers a failure a hook handler catches itself, such as a failed database connection in the Stop hook, as well as one that escapes it.
- Reading a long transcript takes time in line with its size again. A line that is rejected is taken back by undoing only the few entries it wrote, not by copying what the read had found so far, which made a session with thousands of tool results slow in the square of its length.
- A rollback after a failed write no longer hides the error that caused it, and `has_our_hook` skips an odd unrelated hook entry as uninstall does. The list of transcripts for a rebuild keeps one sorted order and no longer reaches into the hook code. The docs list every folder whose `.txt` files count as code.
- A Claude transcript that is a symbolic link is still refused on purpose. Linked transcripts are not read, and the read error now says "linked transcript skipped" instead of a bare system error.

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
- `watch` and `report` are not in this version.

[0.3.0]: https://github.com/nyladic/tabstop/releases/tag/v0.3.0
[0.3.1]: https://github.com/nyladic/tabstop/releases/tag/v0.3.1
