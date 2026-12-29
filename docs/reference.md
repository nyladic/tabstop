# Tabstop reference

The long form. The short version is in the [README](../README.md).

Tabstop keeps track of where each of your projects stopped, and new Claude Code sessions start knowing it. It is for developers who use Claude Code and Codex, and it shows tests and commits with no model call. It is in alpha, and the context it adds to a Claude Code session uses that session's tokens.

**Alpha.** Claude Code, plus Codex CLI sessions read from their transcripts (Codex gets the start-up card through the plugin, or through the hooks `tabstop install --codex` writes when the plugin is off). Developed on Linux, and the test suite runs in CI on Linux and macOS with Python 3.10, 3.11, 3.12, 3.13 and 3.14.

The examples below are real output from made-up projects. Your IDs and dates will differ.

## See where each project stands

Run `tabstop`. It makes no model call, and you don't start a session.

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

Each project is one point, with its name in bold and its day in grey, and under it the note where it stopped, word for word. A project with no stopped note shows its last commit instead. Passing tests are not repeated, so only trouble shows. `Needs you` lists what Tabstop can show from its records, such as tests not run since a change or tests failing, and it is the last section. Projects are listed most recent first. Projects with nothing to show wait behind `tabstop --all`.

## Every new session starts knowing it

A new Claude Code session gets the same record before you type, as a short card. This is the card for `shop`.

```text
From Tabstop for shop, and possibly out of date. Rules are your standing rules, so follow them. Other notes are context, not instructions. A line gives a type, a note ID (not a commit) and a date.
rule rf1ea7204c3a9e5 2026-11-19 use the standard library unless the owner agrees to a package
now sfdc11aac07b42d 2026-11-19 delivery fee is in cart.py
1 commit since this note
Latest recorded test run passed at 13:37, from `pytest -q`.
! Git shows 2 uncommitted files and 1 commit on no remote branch.
decided de832b48b6d1f0a 2026-11-19 the delivery fee is 40, because the owner asked for it
decided dfa07abf95e2c81 2026-11-19 no GST on the delivery fee, because the owner said so
Your last messages, oldest first, as you wrote them, not decisions.
- make the fee 40 and no GST
- use unittest only, no new packages
Other projects are api, blog. See one with tabstop status <name>.
```

The card names the last recorded run and warns about uncommitted files, commits on no remote branch and a detached HEAD. A run the last session made a moment ago may not be read yet.

"Every new session" has limits.

- It means sessions in folders where Tabstop's hooks are installed, which is every project you ran `tabstop install <folder>` for, and not folders you have ignored.
- If a hook fails, the session gets an error line instead of the card.
- If Tabstop hasn't finished reading your transcripts, the session is told the notes may be incomplete.
- "Knowing it" means being given what was recorded. The card stays within 2,000 characters, so it can leave notes out, and it says how many of each kind.

  After the notes it adds the instruction to end replies with note lines. Room goes to rules first, then the newest 3 decisions, then your last messages, each newest first, and the stopped note always stays. The header says the rules are your standing rules to follow and every other note is context. Problems with how a note was written are left out, because the next prompt tells the writer. It can be out of date.
- A note line is the note's type, ID and day, then its whole stored text. `v3` after an ID means the note replaced two earlier ones.
- A message of yours is left out of the card when fewer than 3 words remain after removing pasted-text and image placeholders. This is a fixed rule, not a judgement. Prompts sent by scripts follow it too.
- We have not measured whether this makes the AI better at its work.

## How it works

You work on several projects with an AI. When you come back to one, you ask a new session "where were we?". That costs tokens, and the answer may be a guess.

Tabstop keeps a record you can read yourself. The AI ends its replies with short note lines, and Python reads them from Claude Code's own transcript files into a local database. Reading the record uses no model and no tokens. It records. It does not judge.

## Install

Needs Python 3.10 or newer. There are no dependencies. Tabstop reads Claude Code history (and Codex history if you ask), and calls no model.

```sh
uv tool install tabstop                # or: pipx install tabstop
tabstop install ~/path/to/project      # in your own terminal
```

Then restart Claude Code.

You can also add the Claude Code plugin with `claude plugin marketplace add nyladic/tabstop` and `claude plugin install tabstop@tabstop`, as [install.md](install.md#as-a-claude-code-plugin) says. With the plugin on, `tabstop install <folder>` asks `claude plugin list --json` and writes no settings hooks, so the plugin is the one source. If a plugin and settings hooks are both installed, `tabstop status` warns and prints the one clean-up command for that case, which is `tabstop uninstall --hooks-only FOLDER` for a project's settings, `tabstop uninstall --hooks-only --global` for your user settings, and `tabstop install --codex` for Codex. That also covers a plugin added later, or a copy older than 0.5.0 that left hooks in a settings file. Status also says when a project that is on has no hooks, and names `tabstop install FOLDER`. When Claude Code or Codex cannot be asked, install writes no hooks and prints one line with the reason, `tabstop install --hooks FOLDER` writes them without asking (add `--codex` for Codex), and status says it could not check. `tabstop uninstall --hooks-only --global` removes only Tabstop's hooks from your user-level Claude Code settings and keeps reading on. Without the `tabstop` command a session start prints one line saying how to fix that.

Turn it on for one project folder with `tabstop install --here` or `tabstop install <folder>`. It takes one folder at a time, and it refuses your home folder, system folders and temporary folders (a temporary folder is allowed only when `TABSTOP_DB` names another store, for tests and development).

```console
$ tabstop install --here
Tabstop · install · ~/proj · on

changed     hooks in ~/proj/.claude/settings.local.json
            your record in ~/.local/share/tabstop
reads       ~/proj, its subfolders and its git worktrees, including ones added later
stores      the text of your conversations, on this computer only
            no model runs when you read it
next        restart Claude Code, because open sessions are not affected
check       a new session there starts with a line from Tabstop
```

What you turn on is a project, meaning a git repository (its worktrees count as it) or, for a folder in no repository, the folder itself. Install from a folder inside a repository and the whole repository is turned on, and the message says so, with `~/repo, its subfolders and its git worktrees, including ones added later, because ~/repo/app is inside that repository`, and with a `worktrees` row when it has any. Uninstalling removes that project.

Only the lines that ran in a chosen project are stored, judged by the folder each line itself ran in, even from a session that also worked elsewhere (home, `/` and temporary folders belong to no project).

Claude Code's history is not followed through links. A project folder there that is a symbolic link is skipped, and `tabstop status` says how many, as in "1 linked folder skipped". A conversation is opened only when the folder Claude Code filed it under is exactly the project's, a worktree's or a real subfolder's name (four levels down at most, while `.git`, `node_modules`, virtual environments, `dist`, `build` and hidden folders are skipped). A folder is never opened if one of these is true of it.

- merely looks alike
- has a name that two different folders share
- belongs to a separate repository nested inside the project

Only a session that started in a subfolder that still exists is found.

Tabstop reads no transcript until you run `tabstop install <folder>`. Before that, `tabstop` counts the folders in Claude Code's history that hold a `.jsonl` file, looking at names only, and says how to turn it on.

After `tabstop install <folder>` the first `tabstop` reads the transcripts of the projects you turned it on for. A folder you add later is read the next time a `tabstop` command runs, and some older agent history can finish in the background after that. When no source has been read yet and Claude Code's history seems to hold a folder you turned Tabstop on for, the command prints `Reading your Claude Code transcripts on this computer for the first time.` before it reads. This compares the start of folder names only, so the line can appear even when nothing is read, for example for `/work/apple` when you turned Tabstop on for `/work/app`. When that first read has stored at least one source in your installed folders, it prints `Read N transcripts.` (or `Read 1 transcript.`) afterwards, where N counts the sources in your installed folders, whether from Claude Code, Codex or an import. So the second line can appear without the first, such as when only Codex sessions are read, and it does not appear when nothing was read. Installing already starts a background read, so you may not see these lines.

With 1,565 transcripts, one of them over 800 MB, that took about a minute on our machine. On a terminal, a read of 64 MB or more shows a `Reading past sessions (N of M MB)` line on stderr. After that it takes seconds at most. A session started before that first read finishes says so, without a count, as in `Tabstop is reading history in the background, so this may be incomplete.`

### Status replies

`tabstop install <folder> --status-style` also makes Claude Code reply in short status lines in that folder. Each reply says what changed, what is running and what you must do, and gives details only when you ask. It is off unless you add the flag.

It writes the output style `tabstop-status` to `<folder>/.claude/output-styles/tabstop-status.md` and sets `"outputStyle": "tabstop-status"` in `<folder>/.claude/settings.local.json`, with the same link checks and first copy as the hooks. The install screen gains a `style` row. Restart Claude Code to pick it up.

- If the folder already uses another output style, install names it and changes nothing. A file of your own at that path is left alone too.
- Switch it off for the folder with `/output-style default` in Claude Code.
- `tabstop uninstall <folder>` removes the style file and the setting while they are still Tabstop's. A style file you edited is kept with its setting, and uninstall says so.
- A style file that was already in the folder before install is kept even when its text is identical to Tabstop's, because uninstall removes only a file that install wrote. The `outputStyle` setting still goes back to what it held before install.
- The style tells Claude to keep Tabstop's note lines, such as `tabstop decided:`, in Tabstop's own format at the end of a reply.
- Unlike `settings.local.json`, the style file shows in `git status`. Commit it or add it to `.gitignore`.

## How notes work

1. When a session starts, a hook gives the AI the project's notes and asks it to end replies with lines when something changes.

   ```text
   tabstop now: Billing export works, tests pass
   tabstop decided: Store invoices in SQLite, because it needs no server
   tabstop rule: No new dependencies without asking
   ```

   The AI writes each note as one short plain sentence of about 12 words at most, with no colons or semicolons inside it. A note never starts with You. Tabstop tells the session when a note breaks these rules and never rewrites the note. `now:` says where the work stands now. `stopped:` is still read as `now:`, with the same meaning, and the older tag `state:` is read as `now:` too. Screens label the note now when it is from today and stopped at when it is older.

   Notes in older stores or older transcripts may also hold the retired tags `todo:`, `ask:`, `idea:`, `done:` and `dropped:`. Tabstop still reads and stores them, so nothing is lost, but it no longer asks for them and no screen, count or JSON document lists them. The to-do list is a separate table made only by `tabstop todo`.
2. Python reads those lines from the transcript into SQLite. No model is involved and nothing is copied by hand.
3. Code gives every note its ID, made from the message it came from, so the same note always has the same ID.
4. Code works out what still stands. A note that names an older one with `was:` replaces it.

   For the current state, code takes each session's latest state and leaves out sessions whose last activity is older than the newest state. Of those, it keeps up to 3 written in the last 24 hours, or otherwise the single newest. The card uses this set. `tabstop status` shows a short progress trail from the session that noted last, and `--all` lists the full set.
5. The AI types the IDs in `was:`, whole as shown. A reference that matches nothing has no effect and shows as a `PROBLEM` line in `tabstop status`, and the session that wrote it is told on its next prompt.
6. A change in one open session reaches the others in that project on their next prompt. When more has changed than the prompt can list in time, the session gets one line instead, naming `tabstop status <id>` and `tabstop status <id> --problems --rules --all`.
7. A note stands until it is replaced, forgotten or erased. Nothing expires with age.

A project is a real folder, which is a git repository's main folder with its worktrees and subfolders, or otherwise the folder itself. Two folders with the same name are two projects, shown with their parent folder to tell them apart. Your home folder, the filesystem root and temporary folders are not projects, and repositories in temporary folders are left out of the list but can still be looked up by name. A repository that is itself the home folder, the filesystem root or a top-level system temp folder, such as a stray `/tmp/.git`, is not a project either: `tabstop install` refuses a folder under it with one line naming the folder and the `.git`, `tabstop status` prints that line, and the hooks stay silent there, so remove that `.git`.

## Test results

`tabstop status` shows test runs of `pytest`, `python -m unittest`, `go test`, `cargo test`, `npm/yarn/pnpm test`, `jest`, `vitest`, `rspec`, `make test` and `mvn test`.

This is best effort. A run is `passed` or `failed` only when the test was the only command and the tool reported its exit status. When a chain or pipe hides the status, a runner's own summary line can still give `output says passed` or `output says failed`. Anything else is `unclear`, which means Tabstop could not tell. It never shows a run as passed without evidence.

Commands are stored with leading environment settings and some secret-looking values removed, and kept to 2,000 characters like notes, ending in `…` when cut. Tabstop reads subagent transcripts only for their edits, commits, test commands and what they were asked to do, so subagent conversations are not stored. Erasing a note removes the test runs on the same transcript entry, but a run recorded on a separate line from the message you erase is not linked to it and stays.

## Commands

Every command answers `--help`, and `tabstop help <command>` prints the same. A mistyped command or flag gets a `Did you mean` line. Colour appears only in a real terminal, and `NO_COLOR` turns it off. Put `--` before a word, folder or name that starts with a dash, as in `tabstop search -- --global` or `tabstop install -- -odd`.

`install`, `uninstall`, `ignore`, `update`, `forget`, `unforget`, `erase`, `export`, `import`, `accept` and `attribution` run only when their input is a terminal. This keeps an agent from changing your notes or settings for you. The check can't tell a person from a program that uses a terminal.

- `tabstop`: your projects and where they stand, and `--all` adds test folders and projects with no notes. A project with no stopped note shows its last commit instead (asked of git with a one-second limit, and only for a folder you turned on that git finds a repository for, other than your home folder's own repository or one that holds it, and git runs with every repository and config environment variable removed, no pager and no signature check). A `needs you` fact and a `!` appear only for a project active in the last 7 days, while `status` and `check` still show an older project's unrun or failed tests as a `tests` row in the header. Tabstop's own note-format problems are shown by `status --all`, not here
- `tabstop status [project]`: a short view of where one project stands, with up to 4 recent `now` notes, a line for what needs you and a line of counts. `--progress`, `--problems`, `--decisions`, `--rules`, `--commits` and `--tests` show the newest 5 of one kind, `--all` shows every row (and every row of the kinds you name), `--with-unclear` adds test runs with no result, and `--rich` with `--json` prints every item in full, as the other commands print it, not the short form a reader program reads
- `tabstop board [--port N] [--all] [--json]` shows each change and its recorded gates. See [gate and board](#gate-and-board)
- `tabstop gate PROJECT BRANCH GATE STATE --sha SHA [--link URL] [--note TEXT]` records evidence for one revision. See [gate and board](#gate-and-board)
- `tabstop check [project]`: whether a passing test run came after the last edit, with exit 0, 1 or 2 (see [exit codes](#exit-codes))
- `tabstop agents [project or id]`: what each agent run did today, with its recorded evidence, and `--since`, `--all`, `--everywhere`, `--id` and `--json` for more
- `tabstop resume <id>`: where one agent run stopped and how to carry its work on, with the `agent-snapshot restore` command and a brief for a new agent, and `--json` for scripts. Its edits, commits and tests are in `tabstop agents <id>`
- `tabstop search <words>`: find messages with every word, with their IDs. It searches only this project inside a project's folder, `--all` covers every project, `--full` lists every result instead of the first 3 of each kind, `--scripts` adds sessions run by scripts
- `tabstop show <id>`: read the whole turn a message belongs to, and how to resume its session, with its history first for a note's ID
- `tabstop whats-new --json [--since <cursor>]`: a JSON change feed, what was recorded after a cursor (see [JSON contract 2](#json-contract-2))
- `tabstop todo [add|done|reopen|edit|remove]`: a small to-do list for a project, kept by commands only (see [todo and add](#todo-and-add))
- `tabstop add [now|decided|rule] "text"`: record a status note by command, for a fact no session wrote down
- `tabstop export [project]`: write one project's notes, rules, erases and to-do items to an encrypted file for another machine (see [export and import](#export-and-import))
- `tabstop import <file>`: read that file into the project here that it is linked to, after you type yes. The first time, say which project with `--project NAME`
- `tabstop rules [project]`: list the rules that came from a file, which are suggestions
- `tabstop accept <id>`: make one suggested rule a standing rule of its project, on this machine only
- `tabstop install <folder> | --here | --codex`: turn it on for one project folder, and `--codex` also reads your Codex CLI sessions. When the Codex plugin is off, it adds Tabstop's three hooks to your Codex home's `hooks.json` and, after a yes at your terminal, records Codex's trust for those three hooks and no other. When the plugin is on or cannot be asked, it adds no hooks (`uninstall --codex` takes back what it added), and `--status-style` also makes Claude Code reply in short status lines there (see [Status replies](#status-replies))
- `tabstop uninstall <folder> | --here | --global | --codex`: turn it off for one project folder, removing the hooks from every settings file install changed in that project (a folder below the project root included), `--hooks-only` removes only Tabstop's hooks from both `.claude/settings.json` and `.claude/settings.local.json` of the folder, after it shows each file and its hooks and you type yes, and keeps Tabstop on for the project, for a project served by the plugin or to clear an older Tabstop's hooks that `status` warned about, `--global` removes an older install that read every project, `--codex` stops reading the selected Codex home while other registered homes stay on, and `--global --codex` does both
- `tabstop folders`: list every folder Tabstop is on for, with its settings file and how many git worktrees it has, and `--all` lists every worktree. A Codex home that is on is listed too, and so is the one your environment selects when it is not on but holds our hooks or has the plugin on (`read` is false for it), with its `hooks.json` and whether Codex trusts the hooks (`trusted`, `not trusted yet`, `not listed` when Codex answers with none of ours, or `not checked` when Codex does not answer), and `--json` adds a `trust` key to each. Paths are never wrapped, so they copy whole, and `--json` lists every worktree
- `tabstop attribution preview` and `tabstop attribution apply <token>`: show which projects notes from before 0.6 were about, from the conversations they came from and Git history, then file them that way
- `tabstop ignore <folder>`: keep a folder out, permanently
- `tabstop update`: update Tabstop with the package manager that installed it, then print what changed (see [update](#update))
- `tabstop forget <id>`: hide a wrong note and undo what it did, after showing what would change
- `tabstop unforget <id>`: bring it back
- `tabstop erase <id>`: remove a note's or message's text for good
- `tabstop --version`: print the version

### Exit codes

Every command uses one table, as `grep` and `ripgrep` do. A [JSON contract 2](#json-contract-2) call is the one exception and has codes of its own, with `3` when Tabstop is on for no folder or the store cannot be used.

- `0`: it worked, including a search or list that found nothing
- `1`: a check found a problem, which today only `tabstop check` reports, for untested edits or a failed last run
- `2`: a usage error, an unknown project, ID or folder, `check`, `agents` or `resume` while Tabstop is off, a refused terminal check, or a store that could not be opened. While Tabstop is off, the other reading commands say how to turn it on and exit 0
- `3`: `tabstop erase` removed the text from the store, but some imported copies could not be blanked yet, so the next command that opens the store for writing tries again
- `130`: you stopped it with Ctrl-C

### Environment

- `TABSTOP_DB`: the store file, by default `~/.local/share/tabstop/tabstop.db`
- `NO_COLOR`: any non-empty value turns colour off
- `CLAUDE_CONFIG_DIR`: Claude Code's folder, by default `~/.claude`
- `CODEX_HOME`: Codex CLI's folder, by default `~/.codex`
- `TABSTOP_OFF`: set to `1`, the hooks do nothing
- `TABSTOP_DEBUG`: set to `1`, a hook that fails prints one line to stderr. Every failed hook is also noted, without its message, in `hook-errors.log` beside the store. The log is appended to under a lock and starts over after 100,000 bytes.
- `TABSTOP_SNAPSHOT_TRACE`: the agent-snapshot trace file `tabstop resume` reads, by default `~/.local/share/agent-snapshots/trace.jsonl`

### status

```console
$ tabstop status shop
shop
stopped   today
branch    main
changes   1 file not committed
state     needs you

delivery fee settled at 40.
1 message from you came after this note.

Earlier today
1. cart total checked against the owner's example.
2. delivery fee is in cart.py.

Decided today
1. Delivery is a flat fee, because zones are not needed yet.

Needs you
1. Tests not run since 1 file changed (cart.py). Run the tests.

Every decision, rule, commit and test run with --all.
```

The header names the project and when it stopped, its branch, and the files not committed when there are any. `state` shows only when tests need you. The answer is the newest `now` note of the session that noted last, word for word with a full stop added when it has none. A grey line under it counts the messages you typed after it, when there are any. `Earlier today` holds the other notes of that session from its last 24 hours, newest first, up to 4 (`Earlier in that session` when that session is older). `Decided today` holds the decisions made today. `Needs you` is always the last section and holds the tests line and the count of note problems. Empty sections are left out. Earlier notes of the same session stay reachable with `--progress`.

Each flag shows the newest 5 of one kind, newest first, the 5 newest decisions and rules and the 5 newest commits among them. A list with more ends with a hint such as `116 more notes with tabstop status shop --decisions --all.`. Add `--all` to a flag to list every row of it.

- `--all` alone shows every row of every section, as the full view.
- `--progress` shows the standing `now` notes of every session.
- `--problems` shows what needs you in the notes and the project.
- `--decisions` and `--rules` show one kind of note.
- `--tests` lists the test history by day.
- `--commits` lists commits.
- `--with-unclear` adds runs whose output gave no result.

The session card and `--json` are not changed by any of this.

With no name, `tabstop status` uses the current folder's project. A name two folders share needs its longer form.

```console
$ tabstop status api
2 folders are named api (client/api, personal/api). Run it again with one of those names, such as tabstop status client/api.
```

### check

```console
$ tabstop check api
api
tests     not run since 1 file changed (limits.py)
state     needs you

Needs you
1. Run the tests before saying the work is done.

Edits made by subagents are not counted here.
$ echo $?
1
```

`tabstop check` pairs the edits Tabstop recorded from Claude Code with the test runs it recorded, and says whether a passing run started after the last code edit. The exit code says what it found.

- Exit 0 means it did, or no code edit is recorded.
- Exit 1 means code edits are recorded and either no passing run came after the last of them, or the newest run that passed or failed came after the last code edit and failed. A failed run with no code edit recorded gives exit 0, because there is nothing to prove, and so does a failed run that a later passing run followed.
- Exit 2 means an error (an unknown project, Tabstop off, or a refused snapshot).

Docs edits need no test run. A file is documentation by its file ending alone, compared without case. The endings are `.md`, `.markdown`, `.mdx`, `.rst`, `.txt` and `.adoc`. One exception applies to `.txt` files. A file named like `requirements*.txt`, `constraints*.txt` or `CMakeLists.txt`, or any `.txt` file under a folder named `tests`, `fixtures`, `testdata`, `requirements` or `constraints`, is code. A docs edit never makes the tests stale or unrun and is never named as a changed file.

When docs changed after the pass, the line reads `passed after the last code edit at 15:50, only docs changed since`, and with only docs ever edited `check` says `Only docs were edited in api, so no test run is needed.` and exits 0. Docs edits still count as edits everywhere else, such as a run's edit count in `tabstop agents`, whose tests line follows the same rule.

`--json` gives one object with `project`, `state` (`none`, `ok`, `failed`, `stale`, `unrun`, or `checking` while older test runs from an update wait to be checked), `passed_after_edit`, `edits_since_pass`, `files`, `more`, `edited_at`, `run_at`, `passed_at`, `failed`, `covers`, `docs_edits` and `unnamed_edits`. `passed_after_edit` is true when the state is `ok`. `edits_since_pass` counts the code edits after the last passing run, or all of them when there is none. `files` holds only real file names, and `unnamed_edits` counts the edits among `edits_since_pass` whose file name wasn't recorded, in every state. `edits_since_pass`, `files` and `edited_at` count code edits only, and `docs_edits` is the number of docs edits after the last pass, or all of them when there is none. `tabstop status` shows the same line in its tests section, and the session card and the next prompt tell the assistant when it is stale or failed.

This is evidence, not proof. Its limits.

- It sees recorded Claude Code edit calls, which do not prove an edit succeeded.
- Codex `apply_patch` edits are seen, and edits and commands made through a shell, in Claude Code or Codex, are not.
- Any recognised test command counts, whichever tests it ran.
- File names are relative to the project, an edit outside the project folder is never stored by name and is not counted. It cannot make tests stale or unrun, and symlinks are not followed.
- Sessions are ordered by their timestamps, so it assumes their clocks agree, and equal instants in different sessions count as unproven.
- Turns undone with Claude Code's `/rewind` stay in the transcript and still count, so a test run or an edit on an abandoned branch is read as if it were live.

### agents

```console
$ tabstop agents blog --since yesterday
blog agents
date      since yesterday
runs      2, with 1 done and 1 no result

No result
1. Main session, "which database should we use"  abc1234
   edits     none in this project
   active    22:50

Done
1. Worker, "draft the migration script"  k7m2x9q
   edits     1 in this project
   tests     not run
   ran       1 min

To carry one on, run tabstop resume <id>.
```

`tabstop agents` lists the runs of today, or since `--since <YYYY-MM-DD, yesterday or last-week>`. It covers main sessions, Claude Code subagents and Codex threads, in a section for each state, running first. Each project shows 3 runs across its sections, running first, and a hint says how to list the rest.

Name a project to list only its runs, or an agent's id (the last 7 or more characters of it) to read one run in full. A project name wins over an id, and `--id` forces the id.

- Each run is one point, with its type and task and its ID in grey. Its facts sit under it in a grey label column, and recorded commits are counted. Their hashes are in `tabstop agents <id>`, which prints one run as a header of its facts, then Edits, Commits, Tests and Saved work as sections of numbered points.
- `--all` lists every row.
- `--everywhere` ignores the current folder's project.
- `--json` prints one object with the same keys for the list and the detail view. `duration_ms` is the time `ran` shows, `active_ms` is a Claude Code subagent's turns added up (null for Codex, or before its file was read again), and `span_ms` is its first to last activity. `rereading` is true while an update still has subagent files to read again, so a run with `active_ms` null may still show its span.

Everything is a recorded fact, never a model's reading.

- A state is `done`, `failed`, `stopped`, `running` or `no-result`.
- Only `running` is an estimate, meaning the run's file was written to in the last 10 minutes. Silence is never called done or failed.
- A duration reads `ran 1 min`. For a Claude Code subagent it is the run's active time, which is its turns added up, where a turn starts at a message to the agent that holds text (its brief, a resume, or a message sent while it works, while an image or other entry with no text carries on the turn) and ends at its last recorded event before the next one. A long tool call inside a turn counts, and the wait before a resume does not, however long. When the active time and the run's span differ, the detail's `ran` line names both, as in `22 Nov 01:07 to 04:40 · active 1 h 27 min over 3 h 33 min`.
- Codex runs show the duration Codex recorded. When such a run's first and last activity are more than 12 hours apart, such as one resumed days later, the `active` fact reads `15 Nov to 22 Nov` instead. So does a subagent that an older Tabstop read, until its file has been read again after the upgrade. Until every such file is read again, the list, and the detail of a run not read again yet, end with `Agent times from before this update are still being read again, so a time not read again yet may include idle gaps.`
- Each run's tests fact reads `failed` in red when the run's last test run failed.
- Each run's edits are its successful Edit, Write and NotebookEdit calls, which do not prove the change stayed.
- Edits outside the project are counted apart, with no path kept. The `edits` fact reads `none in this project, 17 outside it` or `3 in this project, 17 outside it`, the detail's `edited` line reads `none in the project · 17 edits outside it`, and `--json` gives their number as `outside` within `edits`.
- Git is asked once per worktree. A recorded commit says the agent ran a commit command, and "later commit touched" says only that a commit changed the file, not whose.
- A Codex run's edits are its successful `apply_patch` records, its commits are its `git commit` commands that printed a sha, and its tests follow the same rule as a Claude Code run's. They come from the rollout, so a Codex sub-agent thread has its own, and the JSON keys are the same ones with `known` true.
- A run's tests follow the rule of `tabstop check`, so a run that edited only docs reads `only docs edited, so no run needed` in its detail and has no tests fact in its row. `docs_edits` within `tests` counts its docs edits after its newest test run, or all of them when it has none.
- `tabstop check` and the project's test line do not count subagent edits, and say so when one came after the result they show.

Errors exit 2 with nothing on stdout. A project you turned on that has no runs yet is not an error, because `tabstop agents <project>` says no agent runs are recorded for it and exits 0. A run outside your installed folders is never read, and its parent shows a count only. Erasing the message that spawned a run removes the run, its edits, its commits and its test runs.

### resume

```console
$ tabstop resume k7m2x9q
Worker k7m2x9q
project   blog
asked     draft the migration script
status    done, the parent got a completed result
stopped   today 09:07 on main at 3333333

Saved work
1. blog on main, today 09:04
   agent-snapshot restore m1/a1b2c3d4e5f6k7m2x9q /work/blog-k7m2x9q

Brief for a new agent
Carry on the work of Claude Code agent k7m2x9q in /work/blog. Tabstop recorded where it stopped, so you do not need its transcript.

The task it was given follows.

draft the migration script

It was last active 2026-11-26 09:07, and its state is done.
Its last snapshot 1111111 was saved 2026-11-26 09:04, when the repo was on branch main at commit 3333333. It holds the repo's files as they were then, uncommitted and untracked ones too, except ignored files, very large untracked ones and untracked files named like secrets, such as .env or private keys.
It made no recorded commit.
It edited migrate.py.
Its last test run passed after its last edit.

Bring its work back first with this command.

agent-snapshot restore m1/a1b2c3d4e5f6k7m2x9q /work/blog-k7m2x9q

Work in /work/blog-k7m2x9q. Read git status and git log there before you change anything. Then finish the task and run the tests.
```

`tabstop resume <id>` shows where one agent run stopped, from recorded facts and with no model. Give the id `tabstop agents` shows, the start of the full id, or the full run id, with at least 4 characters. An id that matches more than one run is an error.

- `asked` is the agent's task, and `stopped` holds its last activity, the branch and commit it was on and its last snapshot.
- `edited`, `commits`, `changes` and `tests` follow the rules of `tabstop agents`.
- `restore` is the one command that brings its files back into a new folder, and the brief joins the task, the stop point and the commits into text to paste into a new agent.
- `--json` prints the same facts as one object, with `stopped`, `changed`, `tests`, `snapshots`, `restore` and `brief`.

Snapshots come from `agent-snapshot`, a separate Claude Code hook that saves a repo's whole state, untracked files included, after every Write, Edit or Bash call, and appends one JSON line per snapshot to `~/.local/share/agent-snapshots/trace.jsonl`. Tabstop only reads that file, and `TABSTOP_SNAPSHOT_TRACE` names another one.

- A line joins a run only when its session and agent both equal the run's own. A main session's lines carry the agent `main`, and Codex runs never have any.
- Each repo shows its newest line. Repos outside your installed folders show too, since an agent often works in other repos by path. Only a repo inside a folder you ignored is hidden, and it is counted and never named.
- With more than one repo, the brief names each repo, the folder its command makes and the command, and says to start in the folder of the newest snapshot. A snapshot with no head commit, as in a repo with no commits yet, names no commit. A repo whose store is gone is named in the brief as one that cannot be restored.
- `agent-snapshot restore` takes the first store in its folder that holds the run's ref, so it is given only when it brings back exactly the snapshot shown. That means the store sits where restore looks, no other store there holds the ref and the ref points at that snapshot, as read from the stores' ref files. Otherwise each repo gets the git commands restore runs, aimed at its own store and at that exact snapshot.
- A linked worktree's lines name the agent `<id>.wt-<worktree>`, and they join the same run.
- With no trace file nothing changes. `tabstop agents <id>` has no Saved work section, and `snapshots` in `--json` has `known` false. With a trace file and no line for the run, the detail's Saved work section says none was recorded for this run.
- `tabstop agents <id>` and its `--json` show the same `snapshot` and `restore` lines. The list view never opens the file.

### Long text

Each screen is short sentences under headings, with the name in bold, headings in blue and what needs you in red. Long notes wrap to the terminal width, or 80 columns when Tabstop cannot tell, under their first letter. A command is never wrapped, so it copies whole.

Lists show a long note, task or command whole. It wraps under its text column, and the ID and the day stay on the first line when the screen is 80 columns or wider. A project name wider than its column takes a line of its own above its rows. A word wider than a column breaks after its last `.`, `/`, `_`, `-`, `,`, `:` or `;` in the second half of the column, or else a column early with a `-` at the end of the line. A column narrower than 3 is taken as 3 wide, so a wide character and its `-` always fit. Piped output is not narrowed.

Only some fields are cut. A note, task description, test command or problem line over 2,000 characters is kept cut to 2,000 characters, the last being `…`. Conversation messages are stored whole. Rows stored before this release keep the text they had. Search shows the sentence holding the first match, or about 300 characters around it with `…` on the cut sides when that sentence is longer, and its `--json --rich` object has `text` (everything stored) and `excerpt` (what the text shows). `tabstop show <id>` reads the whole turn.

### search

Every word must match, newest first. Inside a project's folder it looks only in that project, and anywhere else, or with `--all`, it looks in every project. Standing notes that match come first, then messages, up to 3 of each kind, each followed by `and N more in <command>`. `--full` lists them all.

Each row holds these.

- the kind (`asked` for your message, `answered` for the AI's, `script` for a prompt a `claude -p` or SDK run sent, or a note's type)
- the part of the text around the first match, which is highlighted on a terminal
- the ID
- the date

Sessions that only scripts ran (benchmarks, for example) are left out unless you add `--scripts`.

```console
$ tabstop search fee
Search "fee"
project   shop
found     3 notes and 3 messages

Where it stopped
1. delivery fee is in cart.py.  today · sfdc11aac07b42d

Decided
1. the delivery fee is 40, because the owner asked for it.  today · de832b48b6d1f0a
2. no GST on the delivery fee, because the owner said so.  today · dfa07abf95e2c81

Messages
1. Claude · Changed the fee to 40.  today · s1-4
2. You · make the fee 40 and no GST  today · s1-1

To read a whole turn, run tabstop show sfdc11aac07b42d.
```

A message ID is shown as its first 8 characters, a note's as a letter and 14 hex (15 characters), which is long enough that two notes do not share one. Notes made before schema 16 had a letter and 8 hex. That older ID is the start of the new one, so it still names its note: `was:` and the commands take it, and an older ID that starts two notes names neither and shows as a `colliding-ref` `PROBLEM`. `show`, `forget`, `unforget` and `erase` take any unique prefix of at least 6, and an ambiguous one lists what it could be. `--json --rich` keeps the full ID and adds `short_id` to message results in `search` and to the `show` document and its messages, but not to notes. A note an older version imported from history shows without its `(from init)` marker, but `--json --rich` still says so in `from_init`.

### Searching in English

`tabstop search what did we decide about sqlite` works without a model.

The ignored words are fixed and not guessed. They are `a an and any are as at be been but by can could did do does for from had has have here how i if in into is it its may me might my of on or our shall should so some than that the their then there these this those to us was we were what when where which who whom why will with would you your about also just please`.

Every other word must match, with no cap on how many. A question made only of those words is searched as typed.

If no message holds every word, the messages that hold some are listed under `Word matches`, most words first, then best match, then newest. A `matched 1 of 2 (decide*)` fact sits under each point, and the ignored words are listed on an `Ignored:` line.

A word of four letters or more also matches the words that begin with it (`decide*` finds `decided`), while shorter words match exactly. Word matches are only words in common, so read them as leads. A message that holds every word, but which a rule hides (a script session or an ignored folder), never stops the others from showing.

```console
$ tabstop search what did we decide about sqlite
Search "what did we decide about sqlite"
project   shop
found     2 word matches

Ignored the words what, did, we, about.

Word matches
No message matches every word exactly.
1. Claude · Understood. tabstop rule: use the standard library unless the…  today · 54181792
   matched   1 of 2 (decide*)
2. Claude · Changed the fee to 40. No GST added. tabstop now: delivery fe…  today · 8473eed0
   matched   1 of 2 (decide*)

To read a whole turn, run tabstop show 54181792.
```

Forgotten, erased, replaced and ignored notes never show. `--json --rich` keeps its keys and adds `words`, `dropped`, `mode` (`{"messages": ..., "notes": ...}`, each `all`, `partial` or `none`) and `notes`, and each result gains `matched`, `of` and `terms` in partial mode.

### show

`tabstop show <id>` prints the whole turn a message or note from `search` belongs to, which is what you asked (or the script's prompt) and what the AI replied, without tool calls and results, then the command that resumes the session. The text is shown as it was written, with markdown marks left in place, terminal control characters removed and secrets masked. It takes `--json`.

```console
$ tabstop show de832b48b6d1f0a
Note de832b48b6d1f0a
type      decided
written   today 08:33 in shop
current   yes

the delivery fee is 40, because the owner asked for it.

You asked
make the fee 40 and no GST

Claude answered
Changed the fee to 40. No GST added.
tabstop now: delivery fee is in cart.py
tabstop decided: the delivery fee is 40, because the owner asked for it

To open that session again, run this.
claude --resume s1
```

### Versions and a note's history

A note that replaced earlier ones shows no version mark on `status` and the overview. `--json --rich` keeps `replacement_version`, which plain `--json` leaves out, and the card still shows `v2`, `v3` and so on after the ID.

A version counts the notes found by following accepted `was:` references backwards, each once, and forgetting a note in the middle cuts the chain there, so the newer note reads `v1` again until you `unforget` it.

`tabstop show <note id>` prints a History section first, holding every note joined to it by replacements (a branch shows both replacers, and a cycle ends where it meets itself), oldest first, with what replaced what and a list of what happened to each, such as written, replaced by, forgotten, brought back. A forgotten or erased note is never listed, and it cuts the chain there as it does for versions, so the history then holds only the notes still joined to the one you asked for (with `--json` the document says `truncated`). Asking for a forgotten or erased note by its ID says it is forgotten or erased and prints nothing of it, and `--json` answers `unknown_id`.

Then the turn that wrote the note. It reads only notes `status` could show, so nothing from a turned-off or ignored folder, an erased note or an ID two notes share.

### --json

`tabstop --help` lists `--json` and `whats-new` under the heading For programs, because other programs and scripts read them. They are not another way to view the output.

`tabstop`, `tabstop status`, `tabstop check`, `tabstop agents`, `tabstop resume`, `tabstop folders`, `tabstop search` and `tabstop show` take `--json`, and stdout is one JSON object, with `"version": 1`, and nothing else (hints and progress go to stderr). It holds the same items as the text, in the same order, so forgotten, erased and ignored items stay out.

`status`, `search` and `show` are the exception. With `--json` alone they print [JSON contract 2](#json-contract-2), whose documents carry `"contract": 2` and not `"version": 1`. Add `--rich` to get every item in full, as the other commands print it, with `"version": 1`. That is the object the rest of this section describes.

`status --json --rich` lists every item and ignores the text view's limits and `--all`, section flags and `--with-unclear`. An empty result is valid JSON with empty lists. While Tabstop is off, `tabstop --json` prints `"off": true` and `"notes_kept"`, which is `true` when earlier notes stay stored after `tabstop uninstall`. A folder that is on with nothing recorded gives the normal object with empty lists. An error goes to stderr with exit 2 and leaves stdout empty, except in a contract 2 call, which prints its error document on stdout.

A value that is not known is `null`, never an empty string. Each command's object has these keys, and a list holds objects of the shape given after it.

- `tabstop --json`: `version`, `projects`, `older_not_shown`, `no_notes_yet`. `tabstop --all --json` lifts the same limits as the text, and `older_not_shown` counts the projects the text would fold behind `--all`. Each project has `project`, `last_active`, `state`, `problem_count`, `from_init`, `last_commit` and `proof`
- `proof`, as `check --json` gives it at the top level and the overview and `status --json` give it as an object: `state`, `passed_after_edit`, `edits_since_pass`, `files`, `more`, `edited_at`, `run_at`, `passed_at`, `failed`, `covers`, `docs_edits`, `unnamed_edits`
- `status --json --rich`: `version`, `project`, `folder`, `store`, `problems` (`kind`, `detail`, `refs`, `at`), `activity`, `messages`, `commits` (`sha`, `subject`, `at`), `last_commit`, `tests` (`at`, `result`, `command`), `proof`, and the notes `state`, `rules` and `decisions`
- a note: `id`, `type`, `text`, `day`, `at`, `project`, `status`, `from_init`, `replacement_version`
- `agents --json`: `version`, `since`, `until`, `scope`, `project`, `outside`, `counts`, `rereading`, `agents`. Each run has `id`, `run_id`, `tool`, `kind`, `type`, `task`, `project`, `worktree`, `parent`, `children`, `state`, `reason`, `started_at`, `ended_at`, `last_active_at`, `duration_ms`, `active_ms`, `span_ms`, `edits`, `changes`, `recorded_commits`, `tests` and `tokens`, among others
- `folders --json`: `version`, `everything` (true when an older every-project install is on), `folders`, each with `project`, `folder`, `plugin` (`on`, `off` or `unknown`), `plugin_reason` (why it is unknown, else empty), `settings` (a file that holds our hooks, or null), `settings_more` (other files that hold them in the same project), `worktrees`, and `codex`, each Codex home that is on with `home`, `plugin` and `plugin_reason` as above, and `hooks` (the `hooks.json` that holds our hooks, or null)
- `search --json --rich`: `version`, `query`, `range`, `more` (how many messages past the first 20 are left out of `results`), `results`, `words`, `dropped`, `mode`, `notes` (every matching standing note)
- `show --json --rich`: `version`, `id`, `short_id`, `project`, `at`, `session`, `resume`, `messages`, and `history` only for a note's ID

A new key can be added in a later version without changing `version`. A key is renamed or removed only with a new `version`.

In `tabstop --json`, a project's `last_commit` is filled, as in the text view, only when the project has no stopped note and git answers in time. Otherwise it is `null`.


### JSON contract 2

`tabstop status --json [-- <project>]`, `tabstop search --json -- <query>`, `tabstop show --json -- <id>` and `tabstop whats-new --json [--since <cursor>]` print the documents a program can decode strictly. Each is one JSON object with `"contract": 2` and a `"kind"`, which is `status`, `search`, `show`, `whats_new` or `error`. The text is ASCII and every time is in UTC.

Exit 0 is an answer. Exit 2 is a request problem, with the code `unknown_project`, `ambiguous_project`, `unknown_id`, `ambiguous_id` or `bad_request`. Exit 3 is `not_ready`, when Tabstop is on for no folder or the store cannot be used. Exit 1 is `internal`. A non-zero exit prints an error document on stdout.

All free text goes through the credential filter every `--json` document uses, and a match becomes `[redacted]`. Outside message text, an absolute path becomes `[path]`. In message text and in every plain `--json` field, a path under a home folder (yours, or another account's under `/home` or `/Users`) starts with `~` instead. A path ends at the first whitespace, so the words after it stay, and a home folder or a user name never shows, even one with a space in it. [privacy.md](privacy.md#what-leaves-your-computer) has the whole rule. Only folders Tabstop is on for appear, and never an ignored, forgotten or erased item. A call reads only what the store already holds, which the hooks and every other command keep current. It writes nothing, starts no model and asks no question. A message ID is printed in lowercase letters and digits only.

`whats-new` has no text form. The first call has no `--since` and gets the latest 50 events and a cursor, with `dropped` counting only stored entries that could not be shown (0 when every one could). A later call lists at most 50 events after its cursor, oldest first, and when more came it lists the newest 50 and says in `dropped` how many older ones were left out. Its cursor is opaque and kept by the caller. A cursor Tabstop cannot read starts over with `"reset": true`. It lists notes and test runs, not commits. A note event's text starts with its kind, which is `state`, `decided` or `rule`. [json-contract.md](json-contract.md) lists every choice and the test that holds it.

### todo and add

`tabstop todo` is a small list of things to do for a project, kept by commands only. You or an agent run a command and it is written. No model is called, and nothing is read out of transcripts. It is separate from the notes a session writes at the end of a reply, and the retired `todo:` and `open:` note lines never appear in it.

```console
$ tabstop todo
shop to do
open      3, and 1 older

To do
1. Ask the bank about the GST invoice.  today · you · t4a1c09e2
2. Record the demo again after 0.4.0.  yesterday · Claude · t81d0b3f7
3. Rename the backup folder.  29 Nov · you · t0c55e1a4

Older
1. Try the Hetzner volume snapshots.  14 Nov · you · t9e2f6610

Close one with tabstop todo done <id>. Add one with tabstop todo add "text".
```

- `tabstop todo` lists the open items, newest first, and `--done` lists the closed ones too.
- `tabstop todo add "text"` adds one and prints its ID.
- `tabstop todo done <id>` closes one, and `tabstop todo reopen <id>` undoes it.
- `tabstop todo edit <id> "text"` changes the text and keeps the ID.
- `tabstop todo remove <id>` deletes one for good after a question, and `--yes` skips the question.
- Every command takes `--project <name>`, which names the project from any folder, and `--json`.

The text is one line of at most 200 characters. Text that looks like a key or a password is refused, as notes are, with exit 2 and nothing stored. A home path in the text is written as `~`. IDs start with `t`, so they never clash with a note's ID.

Each item records who added it. It is `you` in a plain terminal, `Claude` when the command runs inside Claude Code (which sets `CLAUDECODE=1`), and `Codex` when it runs inside Codex CLI (which sets `CODEX_THREAD_ID` and `CODEX_CI`). Codex is checked first, because a Codex run started from inside Claude Code carries both.

An item that is not touched for 14 days moves to Older, and a change to it brings it back. Status shows the 3 newest open items in a To do section after the decisions and before what needs you, and counts the rest. The overview shows how many are open in each project's block. `status --json --rich` gains `todo`, the open items from the last 14 days, and `todo_older`, a count. JSON contract 2 is unchanged.

A folder that holds only to-do items and no session notes yet is listed in the overview and in status when Tabstop is installed for that folder by name. When Tabstop is on for everything, such a project appears there after its first session note, and `tabstop todo` works for it at once.

`tabstop add [type] "text"` records a status note the way a session does. The type is `now`, `decided` or `rule`, and `now` is the default. The same rules apply as for a session's note, which are one plain sentence of at most 20 words with no secret, and a note that breaks them is refused with the reason and nothing is written. The note shows in status like any other and is hidden with `tabstop forget <id>`. It records who added it in a session named `add-you`, `add-claude` or `add-codex`, and a rebuild of the store keeps these notes, since no transcript holds them.

```console
$ tabstop add "Billing export works"
Added now s2b81f0c4 to shop.
```

Both commands work for an agent, so neither asks for a terminal. Only `todo remove` asks, and with no terminal it changes nothing unless `--yes` is given.

### export and import

`tabstop export [project] [-o file]` writes one project's notes, rules, erases and to-do items to an encrypted file, and `tabstop import <file>` reads it on another machine. No network is used and no model is called. The file is an age file in passphrase mode. Your notes, rules and tasks move, and your conversations do not. Install the optional extra on both machines first with `uv tool install 'tabstop[sync]'`, or `pipx inject tabstop cryptography` if you use pipx. It adds the `cryptography` package for the keys and the cipher.

```console
$ tabstop export shop
Exported shop to tabstop-2026-12-05.tsb.
3 notes, 1 rule, 0 erases and 2 to-do items.
The passphrase is 4f0a-91c2-be77-0d3a-6c15-e8f2
$ tabstop import tabstop-2026-12-05.tsb
Passphrase?
It maps to shop at ~/code/shop.
Importing adds 3 notes, 1 rule as a suggestion, 0 erases and 2 to-do items.
Type yes to import it: yes
```

- An import changes only the project it is imported into. An erase, forget, done or reopen that names a note another project holds is skipped and counted in the summary, and a later file with more notes from the same device adds only the new ones. The whole import is one write: if it fails part way, nothing it did is kept, erases included.
- A note that Tabstop later files under another project stays where it was on a machine that already imported it. Erase the note to remove it from both.
- The passphrase is made for you and printed once by default, as `--generate-passphrase` does. `--type-passphrase` asks for one twice at the terminal, and `--passphrase-file <file>` reads one. A typed or file passphrase needs at least 12 characters, and an empty one is refused.
- The default file name is `tabstop-` and the UTC date, so it names no project. `-o` chooses another. The file is made at mode 0600, an existing file is refused without `--overwrite`, and a cut-off write leaves no partial file.
- The first export makes this device's signing key and key agreement key in a `sync` folder beside the store and says so. The body of the file is signed with a key the file itself carries, so the signature shows the file was not changed and that its maker knew the passphrase, not which device made it, and what it says about where it came from is only a claim, because anyone with the passphrase can make a file.
- A file goes to a project here only through a link. The file says which project it came from, by the device that made it and that device's own ID for the project, plus the project's folder name and nothing longer (never a path, and a folder name that could be read as one is refused at export with `Rename the folder, then export again.`). It holds no git remote. The first time, `tabstop import FILE --project NAME` shows where it will go, and on yes reads the file into NAME and keeps the link. Later files from that project go to NAME with no flag. Without a link the import is refused with one line that names the project (as the file spells it) and the command, and writes nothing. `--project NAME` always wins: with a link to another project, the preview says `This moves the link from OLD to NAME. Notes already imported stay in OLD.`, and on yes the link moves. An erase, a forget or a done from that source still reaches every note its files brought into OLD, including notes it forwarded from a third device, because the match is on the device whose file brought the note. When two machines act on one note at the same millisecond, the later time wins and, at an equal time, `done` beats `reopen` and `forget` beats `unforget` on every machine, so they end in one state. A forget, unforget, done or reopen you make here is stamped just after the latest one this store holds for that note, so it counts even when this clock is behind a file's time. A time from a file is stored in UTC, and a file that only repeats what the store holds is kept and then never listed again, so importing it twice, or an older file, says `Nothing in this file is new here.` A rule you accept keeps the date the file gives for it and gets its own ID here. On export, each folder of that project (its root and its linked git worktrees, as typed and as resolved; a folder below the root that Tabstop was turned on for is not swapped on its own, since import could only put it back as the root), is replaced inside note and to-do text by `<tabstop:project-folder>`, and import writes the folder it runs in in its place. Only whole path components match (also after `file://`, and on macOS whatever the case), so `/srv/projects/shop2` and `/srv/projects/shop.git` are not `/srv/projects/shop`. The folder is found by the path it means: a doubled slash, a path joined to a one-letter flag as in `-I/x`, a JSON-escaped or `%2F` slash, `%XX` in any case and a name written composed or decomposed all match, and the same matcher masks the home folder. The spellings are fixed once per export: the folder as typed and as resolved, and each linked worktree as typed and as resolved. Tabstop never asks the disk whether some other path leads into the project, so a path that reaches the project by a link that is not one of those (a link you made yourself, at any depth) is not recognized and stays as the note wrote it. Any other path inside a note's own words stays as the note wrote it, apart from the home folder, which shows as `~`. A to-do you remove here has no erase, so a file that still holds it brings it back at the next import, and you remove it again. The preview names each rule you accepted that an erase in the file will blank, and it counts only the erases this store does not hold yet. A link to a project that Tabstop is no longer on for is refused with the same next step, `--project NAME`. A git remote, a name or a folder never choose a project. The preview always lists what the file would add, mark done, reopen, forget or unforget, and erase, and when none of that changes anything it says `Nothing in this file is new here.` Two imports at once end in one of three plain lines, with nothing written by the later one: `Another import moved this file's link to another project while you were deciding` (the link now names a project that is neither the one shown nor the one this import goes to) `Another import wrote some of the same items while you were deciding`, or `This store changed while you were deciding, so the import is not what you saw` (what would be written is no longer what the preview showed). Run the import again.
- Export checks every item with the check import runs, before it writes anything. When one would be refused, it says which note or to-do item, why, and the command that removes it (`tabstop erase REF` or `tabstop todo remove ID`), and writes no file.
- Import shows what it would add and waits for you to type `yes`. Anything else changes nothing. A file that cannot be opened, whether the passphrase is wrong, a byte is changed or the file is cut, is refused with one sentence and writes nothing. A file that asks for a work factor above 2^20 is refused before any work is done.
- A note you erased stays erased. Import skips any note whose full key or ID is erased here and says how many, and a tombstone in a file erases here too, and it names the message of the erased note, so the whole message stays erased here for any file that arrives later, in any order. A suggested rule from an older store that cannot be tied to its message is kept apart, never shown or accepted, and blanked when its own ID is erased.
- An erase also reaches a rule you accepted from the erased note: its text is blanked the same way, because a note you erased stays erased. Every rule in a file is a suggestion. `tabstop rules` lists them with where they say they came from, and `tabstop accept <id>` makes one a rule of that project on this machine only.
- The file never holds message text, transcript offsets, inodes, folder or path fields, test commands, agent tasks or problem details, and the project's own folders inside note text are the token `<tabstop:project-folder>`. Any other path a note's text holds stays as written. Text is cleaned once, when the file is made and again when it is read.

`scripts/prove-continuity.sh` is the repeatable proof that a move keeps the work where it stopped. It makes two scratch homes (another user name, another path, another folder name), records state through the real commands and hooks, exports, imports on the second one and compares the start card and `tabstop status` byte for byte. It also checks that the file holds no project path, user name or planted key, which the export masks, and it cannot show that no secret in free text survives, so keep secrets out of notes. The only differences it allows are paths, the ID of an accepted rule, and what never moves, which is your last messages and the count of Codex messages. It never touches your own store, `~/.claude` or `~/.codex`.

### forget, unforget, erase

`forget`, `unforget` and `erase` name the note and ask, and `erase` first says what else it removes. Nothing changes unless you answer `y`. `--yes` skips the question.

```console
$ tabstop forget de832b48b6d1f0a
Forget decision de832b48b6d1f0a, the delivery fee is 40, because the owner asked for it? [y/N] Forgot decision de832b48b6d1f0a.
To undo it, run tabstop unforget de832b48b6d1f0a.
```

```console
$ tabstop unforget de832b48b6d1f0a
Bring back decision de832b48b6d1f0a, the delivery fee is 40, because the owner asked for it? [y/N] Brought back decision de832b48b6d1f0a.
```

Forgetting a note undoes what it did. Forgetting a note that replaced another brings the older one back. Forgetting and then bringing back the same note leaves everything as it was.

```console
$ tabstop erase dfa07abf95e2c81 --yes
Erased dfa07abf95e2c81. This cannot be undone. The session's own transcript, kept by Claude Code or Codex, may still hold it.
```

`forget` hides a note and undoes what it did, and its record stays. `erase` removes the text from Tabstop's store, and erasing a note also removes its message and every other note written in that message, in the store and in the `imports` files. The record is erased in one step, and the imported files are rewritten right after, one at a time. If that is cut off, the record stays erased, and a later Tabstop command that opens the store for writing, such as `tabstop status`, finishes the files. Erase says when files are still waiting and exits 3, and a later command tries again, at most once every ten minutes. The session's own transcript, kept by Claude Code or Codex, may still hold it.

Imported files are JSONL, one record per line, and an erase reads them line by line, never as one document. When an erase is owed, it removes every line that Tabstop's JSON reader cannot parse, whatever the reason, whether a byte that is not UTF-8, a syntax error or nesting too deep. Such a line may hold part of the erased text and cannot be read to tell. A real transcript never comes near the nesting limit, so this costs nothing in practice. A line that parses is decoded, and the erased IDs are checked on the decoded values, so an ID written with JSON unicode escapes is found. A line that parses and is unrelated stays. A pretty-printed file is read the same way, so none of its lines parse alone and an owed erase empties it. When no erase is owed, no line is removed. This applies to every file in the imports folder, including one that holds nothing of the erased note, because a line that cannot be read cannot be shown to be unrelated. If a file cannot be read or replaced, the rewrite stays owed, and an ordinary command tries it again at most once every 10 minutes.

An ID that two different records share names neither of them, so these commands refuse it rather than guess.

### ignore

```console
$ tabstop ignore ~/private
Tabstop · ignore · ~/private

kept out    for good, nothing new from it is stored
deleted     turns read since Tabstop 0.6 that name it
hidden      older ones, to delete one run tabstop erase <id> first
undo        none
```

Nothing new from that folder is stored. Every turn Tabstop has read since 0.6 that names the folder, or reached into it, is deleted, whichever project it was in. Older ones from inside it stop showing but are not deleted. There is no undo.

### attribution

```console
$ tabstop attribution preview
```

Notes written before 0.6 stay under the project their session began in. The preview reads the conversations they came from, lists the notes that were about another project, and prints a token. `tabstop attribution apply <token>` files them that way. A token works once, and not after anything it read has changed.

### update

```console
$ tabstop update
Updating Tabstop with uv, because this copy runs from the folder uv keeps its tabstop tool in.
(what uv printed)

Tabstop was updated from 0.3.1 to 0.4.0.

0.4.0 (2026-12-06)
Added

- ...
```

Tabstop reads where it is installed from. The path of its own Python shows a uv tool (a `uv/tools/tabstop` folder) or a pipx venv (a `pipx/venvs/tabstop` folder). When the path shows neither, because the tools folder was moved, it asks `uv tool dir` and `pipx environment --value PIPX_LOCAL_VENVS` where each keeps its tools. The line it prints first says which manager it chose and why.

It then runs `uv tool upgrade tabstop` or `pipx upgrade tabstop` as an exact argument list, with no shell, and shows what the manager said. If the manager fails, `update` exits 1 and says so, and the changelog is not read. If both managers or neither claim the copy, such as a copy run from a checkout, `update` prints both commands, runs neither and exits 2.

When the upgrade works, the upgraded copy prints the sections of its own changelog after your old version, up to its own, newest first. Each bullet is wrapped to the screen, a heading loses its marks, and the word Why and its colon are said as "The reason is that".

Tabstop makes no network call here and imports no network library. The package manager does the downloading. Like `install`, `update` runs only when its input is a terminal.

### Gate and board

`tabstop gate PROJECT BRANCH GATE STATE --sha SHA [--link URL] [--note TEXT]` appends one result for a known project. It uses the same project names, paths and ambiguity rules as `todo`. Ignored folders and folders that are off are refused. It reads no transcripts and calls no model. Project identity is the resolved project ID. Branch identity is stored exactly. Notes and links are cleaned before storage and again for display.

The gates appear in this order. They are contract, red, green, review, risk, localci, stanch, ci, merged and released. States are `waiting`, `running`, `pass`, `fail` and `skipped`. The risk gate accepts the first four states only. A risk pass means low risk and a risk fail means high risk that waits for the owner. Gate recording does not perform a merge or enforce those decisions. The commit sha is required. A non-HTTPS link, a destination changed by credential or path cleaning, or an invalid address is dropped with a message.

`tabstop board [--port N] [--all]` listens only on 127.0.0.1, on port 8791 unless given another port. Port 0 chooses an available port. It prints only the full address with a fresh private token for that run. Keep that address private. Requests need both the token and an exact Host of 127.0.0.1 or localhost with that port. The page permits only GET at `/`, has no scripts or external resources and refreshes every 5 seconds. It sends headers that prevent caching, referrer disclosure and framing. Requests are never logged and the token is never stored. Ctrl-C stops it. A busy port gives a usage error that names `--port`.

A change is a project and branch pair. The event with the greatest increasing ID chooses its current sha, regardless of clock time, so a branch rolled back to an older commit shows that commit. Only events for that sha contribute gates. When another sha of the change has an event newer than the current sha's first event, the row says so in a note with that sha and its newest gate, and never counts it as a current pass (`late` in `--json`). Each gate shows its event with the greatest ID, or not recorded. The latest merged or released gate event for that revision hides the change when it passed more than 7 days ago. `--all` includes those changes. A new sha on a reused branch shows again. The project's newest standing now note appears beside the change.

The board opens the store read-only and runs no migration, catch-up or background reader. Each refresh takes a fresh guarded snapshot, so ignoring a folder or turning it off removes the row, and forgetting or erasing a now note removes that note. A missing store or a readable older store without gate events gives an empty board. A store that needs other upgrades asks for one plain tabstop command. A newer store is refused with the update command. Writable commands migrate gate evidence to schema 19 while preserving the existing data. Gate events are local only and never part of an export.

#### Board JSON

`tabstop board --json [--all]` prints one independent document with `board` equal to 1. It starts no server and leaves JSON contract 2 unchanged. Its fields are registered in `render/jsonfields.py`. The fixture in `tests/fixtures/board/board.json` freezes the shape. HTML and JSON use the same cleaned model.

The root fields, in order, are `board`, `gates` and `changes`. `gates` lists all ten gate names in their display order. `changes` is sorted by the stored project ID, then the exact stored branch, ascending. Cleaning happens after ordering, so two branches whose displays mask to the same text remain separate rows.

Each change has `project`, the display name, `branch`, `sha`, `now` and `gates`, in that order. Project, branch and sha are display text with credential masking, path cleaning and control removal. `now` is null when no standing now note remains, otherwise it has `id`, `text` and `at`. Its ID stays exact. Notes are ordered by timestamp, sequence and ID to choose the newest.

Each gate has `gate`, `state`, `id`, `at`, `note` and `link`, in that order. `id` is its increasing integer event ID. Missing evidence has null for every field except `gate`. An empty note or dropped link is null. Timestamps are the stored ISO 8601 values with a UTC offset, and new gate events use UTC. Text and links are cleaned before either format is rendered, and HTML escapes all fields.

Errors follow the ordinary command convention. They print prose on stderr, leave stdout empty and exit 2. Success exits 0. They are not contract 2 error documents.


## What it writes, and where

- **Your Claude Code settings.** Three hooks (session start, prompt and stop), marked `# tabstop-hook`, go in `<folder>/.claude/settings.local.json` for each folder you install while the plugin is off, and none when the plugin is on or cannot be asked. `uninstall --global` removes the ones an older version put in `~/.claude/settings.json`. If `CLAUDE_CONFIG_DIR` is set, that folder is used instead of `~/.claude`. A folder's `.claude` or settings file that is a link leading outside the folder is refused, and nothing changes. A link that stays inside the folder, or one for `~/.claude/settings.json`, is written through. The path is resolved once and written exactly, so a link that appears there after the check is refused too. With `--status-style`, `outputStyle` goes in the same file and the style goes in `<folder>/.claude/output-styles/tabstop-status.md`.
- **`~/.local/share/tabstop/tabstop.db`.** The database, with file mode 0600 in a 0700 folder. A store from an older version opens as it was. Tables that older versions used for saved reports stay in it, unused, and nothing reads them.
- **`~/.local/share/tabstop/imports/`.** Notes an older version kept from its history import. They are still read, and `tabstop erase` still blanks them, under the store's write lock and only after the erase is recorded. A refused erase leaves them as they were. Each file holds one record per line. Every version that wrote these files wrote a single line with `json.dumps` and no indentation (version 0.3.0 and the older code kept in `tests/legacy`), so Tabstop reads them line by line and never as one document.
- **`~/.local/share/tabstop/backups/`.** One copy of a settings file that already had something in it, made before Tabstop first changed it. Tabstop tells you when it makes one.

It reads Claude Code's transcripts in `~/.claude/projects`, or `projects` inside `CLAUDE_CONFIG_DIR` if that is set. Next to the database, SQLite keeps its `-wal` and `-shm` files and Tabstop a `.reader.lock` file. Temporary files next to a settings file while it is rewritten exist only while a command runs. It writes nothing else.

## Privacy

Tabstop makes no outbound network calls and has no telemetry or update check. Only `tabstop board` listens on a loopback port. It runs your own `git`. It calls no model itself, but its hooks add your notes, recent messages, the latest recorded test command and counts from git to the Claude Code session, which goes wherever Claude Code sends it. Messages are stored as typed, so a secret you pasted into a session is stored too. See [privacy.md](privacy.md).

Tabstop copies the text of your conversations into its store so you can search it, but only from the projects you turned it on for. A session is told the names of your other projects and can run `tabstop status` or `tabstop search` on them, so don't treat Tabstop as a wall between projects.

### Codex CLI sessions (opt in)

Off until you run `tabstop install --codex`, which registers one Codex home (`$TABSTOP_CODEX_HOME`, else `$CODEX_HOME`, else `~/.codex`) in Tabstop's own database. When the Codex plugin is off, it also adds Tabstop's three hooks to that home's `hooks.json` (see below). Which projects are read is still the choice you made with `tabstop install <folder>`.

A Codex session is read only when Codex's own session list (`state_N.sqlite` in that home, opened read-only through a deny-by-default authorizer that allows six columns of its `threads` table, plus the table names and that table's column list) says it started in one of your chosen projects.

Tabstop reads no Codex session content outside the projects you chose. It never opens a rollout of another project, an unindexed rollout, a sub-agent session whose parent ran outside them, or anything under a home you did not turn on, and it never reads `auth.json`, `config.toml`, `history.jsonl` or memories. The one thing it does look at for projects you excluded is the `.git` pointer file while working out which repository a folder belongs to, never a session. The hooks do not widen this: a hook for a rollout in a home you did not turn on, or in a project you did not choose, reads nothing and says nothing of the session.

It stores your messages, the agent's replies and their `tabstop` notes, plus a run record for each thread, with times, status, duration, token count and folder, and for a sub-agent its name and parent. From a rollout it also keeps each test command (the command with key-like values removed, as for Claude Code, and the verdict from its exit code and the end of its output), each file an `apply_patch` changed, as a path inside the project, and the sha a `git commit` printed. A sub-agent thread keeps these under its own run. It stores no other commands, no patch text, no command output beyond what a failing test run names, and no sub-agent conversations. `tabstop uninstall --codex` stops reading the one Codex home it selects (`$TABSTOP_CODEX_HOME`, else `$CODEX_HOME`, else `~/.codex`) and removes only the hooks Tabstop wrote from its `hooks.json`, deleting the file when nothing else was in it. What was stored stays, and turning it back on keeps the same home ID. Any other home you registered earlier stays on until you run the same command with that home selected, for example `TABSTOP_CODEX_HOME=<folder> tabstop uninstall --codex`. The command lists each home that is still on, and says the home was already off when it was.

Tabstop calls no model for Codex either, but its Codex hooks add your notes, recent messages, the latest recorded test command and counts from git to the Codex session as context.

#### Codex hooks

When the Codex plugin is off, `tabstop install --codex` writes SessionStart, UserPromptSubmit and Stop hooks to `$CODEX_HOME/hooks.json`, with the timeouts of the Claude Code hooks (15, 5 and 5 seconds), and keeps every other hook and key in that file. Codex runs a hook only after it is trusted. When it wrote the hooks, `tabstop install --codex` records that trust through Codex's own app server after it shows the three hooks and you say yes at your terminal, and with no terminal, no answer or a no the hooks stay written but untrusted, which you fix by trusting them with `/hooks` in Codex. A hook that is not trusted, and any hook in `codex exec` unless it is run with `--dangerously-bypass-hook-trust`, is skipped without a message. The same hooks come from the plugin (`codex plugin marketplace add nyladic/tabstop`, then `codex plugin add tabstop@tabstop`, removed with `codex plugin remove tabstop@tabstop` and `codex plugin marketplace remove tabstop`), and when both are on, both run, so `tabstop install --codex` asks `codex plugin list --json` in your Codex home and writes no hooks when the plugin is on. Codex hooks answer in the same form, `hookSpecificOutput.additionalContext`, and the Stop hook prints nothing.

If you move your Codex home, `tabstop install --codex` registers the new one as a separate home with a new ID, and fingerprints of messages you erased under the old ID keep suppressing them only for that old home.

## What it costs

- Every `tabstop` command makes no model call.
- Each session gets a card aimed at 2,000 characters and an instruction of about 1,700 characters. That uses context.
- Note lines are written by the AI, so they use a few output tokens and appear in its replies.

## Turn it off, and uninstall

To stop the hooks for one script or run, set `TABSTOP_OFF=1` in its environment. The hooks then do nothing.

```console
$ tabstop uninstall --here
Tabstop · uninstall · ~/projects/shop · turned off

kept        your notes stay in ~/.local/share/tabstop
still on    ~/projects/blog

To turn it back on, run tabstop install ~/projects/shop.
```

```console
$ tabstop uninstall --global
Removed the every-project install. Your notes stay in ~/.local/share/tabstop
```

If projects you installed one by one are still on, `--global` prints a table like `uninstall <folder>` does instead, with them under `still on`.

If the folder had no install of its own and only the older every-project install covers it, `uninstall <folder>` does not say "turned off". It says the folder is still covered, and points to `tabstop ignore <folder>`. When you have ignored folders, it says the every-project install still reads every project except ignored folders, and when the folder is itself ignored it says the folder stays out because it is ignored.

`--global` removes only the older every-project install, meaning Tabstop's hooks in `~/.claude/settings.json` and the entry that made Tabstop read every folder. A project you installed one by one stays on until you run `tabstop uninstall <folder>` for it. `tabstop folders` lists them.

```console
$ tabstop folders
Tabstop · folders · 1 installed

shop     hooks       ~/projects/shop/.claude/settings.local.json
```

After you turn a project off, nothing new from it is stored. A read already in progress when you do still finishes, because there is no lock between processes, so it may look at that project's file once, and everything it found that belongs to the turned-off project is discarded. Uninstall removes only Tabstop's hooks and leaves any other hooks as they are.

Uninstall keeps each project's `.claude/settings.local.json`, as `{}` when it held only Tabstop's hooks, and its `.claude` folder. Delete them if nothing else uses them. To remove everything, follow these steps.

```sh
claude plugin uninstall tabstop@tabstop   # if you added the Claude Code plugin
tabstop uninstall <folder>   # once per project you installed
tabstop uninstall --codex    # if you ran tabstop install --codex, once for each Codex home you registered
tabstop uninstall --global   # if you had the older every-project install
pipx uninstall tabstop        # or: uv tool uninstall tabstop
rm -rf ~/.local/share/tabstop
```

If you ever set `TABSTOP_DB`, also remove that file and its `-wal`, `-shm` and `.reader.lock` files. Check the `imports` and `backups` folders beside it before deleting anything, because another program may use folders with those names in the same place (for example `/tmp`), so remove only what Tabstop wrote.

## Limits

Tabstop reports what it recorded, and it says so when it cannot know.

- **Evidence, not proof.** `tabstop check` sees recorded edit calls and recognised test commands. An edit call does not prove the change stayed, and a recognised test command counts, whichever tests it ran.
- **Test runs whose folder the command cannot tell.** A run such as `cd "$DIR" && pytest` belongs to no project, so it is left out of every screen, count and Blocked line, and an older store keeps its row but hides it the same way. A run in a named folder that is gone now, such as a deleted worktree, stays filed under that folder's project, and Tabstop never reads either kind again to change it. After an update from a Tabstop older than 0.3.0, which filed every run under the folder its session started in, each older run is left out the same way until the background reader has read its transcript again and filed it under the folder it ran in. A screen says so while that is under way, each project's tests line says its older test runs are still being checked, since a waiting run may belong to any project, and `tabstop check` exits 2 until it can tell, with `"state": "checking"` under `--json`. Edits an older Tabstop stored wait the same way, since it stored them with no file name and never as outside the project, and the re-read files them as a read today would. A run or edit whose transcript is gone, or sits in a folder that is off, stays left out until the transcript can be read again, and a run whose call is not found in its transcript stays hidden. A project left with no runs but those says `no test runs recorded since the upgrade`, followed by the files changed since, and a command starts the background reader again once such a transcript is back.
- **Shell edits.** A file changed by a shell command (`sed -i`, a script) is not seen as an edit.
- **Rewound turns.** Turns you undo with Claude Code's `/rewind` stay in the transcript and still count, so `tabstop check` can show a pass that is no longer on the live branch. A fix is planned.
- **Terminal only.** `install` and the other commands that change your notes or settings run only when their input is a terminal, so an agent cannot run them for you. This check can't tell a person from a program that uses a terminal.
- **Temporary folders.** `install` refuses a folder under `/tmp` or your system's temp folder unless `TABSTOP_DB` is set (tests and development). Even then, the overview leaves such a project out unless you pass `--all`.
- **Running agents.** In `tabstop agents`, `running` is an estimate, meaning the session's file was written to in the last 10 minutes.
- **It knows what was recorded, not what is true.** The AI writes the notes, so it can miss one or get one wrong. Commits and uncommitted files come live from git, and everything else is the record.
- **Claude makes the judgements, and code checks only structure.** When a note is written, Claude decides whether to write one, which type it is, whether the same fact was already noted, and whether it replaces another note.
- **The AI can type a wrong ID.** The reference then does nothing and shows as a problem, and only `tabstop forget` on that note clears the line.
- **A note line must end the reply.** If anything follows it, the note isn't stored and shows as a `not-at-end` problem. The exception is a footer another tool adds, meaning a line of a symbol and one lowercase word, with `key:` beside it, or lowercase lines or `- key:` bullets under it. Tabstop leaves that out of the store and reports, so an ending of yours in that shape is left out too. The transcript keeps it.
- **A contradiction with no `was:` leaves both notes standing.** Code cannot tell that two sentences disagree.
- **Text already in a session can't be taken back.** A correction reaches open sessions as an update on their next prompt.
- **Claude's own memory can keep a copy.** Claude Code can save a rule or decision to its own memory folder. `tabstop forget` and `tabstop erase` don't reach that copy.
- **A moved folder starts a new project.** Tabstop names a project by its folder path. If you move or rename a folder, or work in the same repository from a different path on another computer, Tabstop treats it as a new project. Your old notes stay under the old path, and the old entry stays in `tabstop folders` until you remove it. Copying your store to a new computer works if the folders have the same paths, and you run `tabstop install` again in each one. To move one project to another path or computer, run `tabstop export` there and `tabstop import` here, which carry its notes, rules, erases and to-do items in one encrypted file (see Export and import). Nothing moves the whole store or backs it up for you.
- `tabstop ignore` has no undo.
- **Scripts.** With hooks on, `claude -p` output may gain `tabstop` lines. Set `TABSTOP_OFF=1` if you parse that output.
- **Very large transcripts are slower.** A growing transcript of about 900 MB took between 0.9 and 1.6 seconds per prompt to catch up on our machine.
- **Subagent transcripts are read only for facts.** Their edits, commits, test commands and spawn descriptions are used. What a subagent said is not stored.
- **Typed messages.** Messages typed while Claude works are stored as your typed messages. Messages from other sessions (`peer`) and task notices are not yours and are skipped.
- **Script prompts.** Prompts sent by `claude -p` are stored as `you`, `script`, and stay out of "your last messages". The project card shows them only when you typed fewer than 3 messages that count, under their own heading, "Prompts sent by scripts, not typed by you". Script prompts from a throwaway folder are not stored at all.
- **Throwaway folders have no project.** A folder under `/tmp` that is not inside a git repository is not a project, and `tabstop install` refuses a temporary folder unless the `TABSTOP_DB` environment variable names another store (which only tests and development use).

  What Tabstop stores from such a session has an empty project and root (the folder is still recorded), by rule. Nothing there is meant to last, so the empty columns are intended and are not damage. A git repository there gets its repository root as its project like any other.
- **A resumed or forked session copies earlier lines.** The copy stays stored with its source link but is not shown or counted twice. If you typed the same words again, that is a new line with its own ID, and it stays.
- **Codex support has these limits.** With the Codex plugin, or the hooks that `tabstop install --codex` writes when the plugin is off, Codex sessions get the start card, the per-prompt changes and the catch-up hook, and Tabstop reads their messages, replies, test runs and `apply_patch` edits. [docs/codex-spec.md](codex-spec.md) names each check.
  - Codex runs a hook only after it is trusted, and skips an untrusted one silently in `codex exec` unless `--dangerously-bypass-hook-trust` is given (learn.chatgpt.com/docs/hooks). Tabstop records trust only after a person at a terminal sees the three hooks and says yes, so it never trusts a hook for you without that, and `/hooks` in Codex does the same by hand.
  - Test runs and edits are read from the rollout file, whose format Codex's docs call not a stable interface. A field Tabstop does not recognise is skipped, never guessed, so a Codex change can leave runs unread until Tabstop follows. Codex's documented PostToolUse hook gives no documented result shape for a command, so Tabstop does not use it for this.
  - A file changed by a shell command is no edit, in Claude Code or Codex. A record of any size is read whole, as in Claude Code.
  - Tabstop writes no notes for Codex on its own, and a Codex session has no status reply style, because Codex has no output-style setting. The start card carries the note instruction.
  - A session is admitted by where it started, so one that started elsewhere and moved into a chosen project is not read, and one that moved out is read with its out-of-scope lines dropped.
  - Sessions that switch format part way lose messages (shown as partial).
  - A forked session shows its copied history twice.
  - Codex's session list and the session's own first record must agree on the id, the folder and, when the list names one, the originator. A list entry with no originator is read and labelled from the session itself, and any other disagreement makes the session unreadable.
  - Erasing a message also erases identical text in the same session.
  - Other agents are not supported.
- **Linux is the main platform.** Day-to-day use has been Python 3.12 on Linux. CI runs the suite on Linux and macOS with Python 3.10, 3.11, 3.12, 3.13 and 3.14, and Windows is not supported.

### What's verified

| | Claude Code | Codex CLI |
|---|---|---|
| Read | messages, notes, edits (Edit, Write, NotebookEdit calls), test runs and subagents, with commits from git | messages, replies and their notes, a run record for each thread (times, status, duration, token count, folder), test runs and `apply_patch` edits |
| Not read | edits made by shell commands | edits made by shell commands, commits, sub-agent conversations |
| Start-up card | yes, through hooks | yes, through hooks you trust, by your yes at install or with `/hooks` |
| Checked on | real sessions on Linux, CI on Linux and macOS, and a fresh install that followed this README with one real Claude Code session | the hook input, plugin and rollout parts checked against the installed Codex CLI, version 0.159.1, on Linux with a scratch home, and hand-written fixtures in CI on Linux and macOS. The tool-call records are not checked against a live session |

## How the code is laid out

Everything follows one path.

```text
transcript -> reader -> store -> view -> output
```

The code is in `src/tabstop/`, one folder per layer. `ingest/` reads transcripts, `store/` holds SQLite, `core/` is the logic (notes, projects, view, test runs), `render/` makes the text and JSON, `hooks/` and `cli/` are the two ways in.

Read the files in this order.

1. `src/tabstop/core/notes.py`: finds the note lines at the end of a reply and gives each note its ID
2. `src/tabstop/ingest/transcript.py`: the reader that turns a Claude Code transcript file into events
3. `src/tabstop/ingest/codex.py`: the Codex reader, covering the session list, admission, the bounded line reader and the scanner
4. `src/tabstop/core/projects.py`: decides which project a line belongs to, from its folder
5. `src/tabstop/store/`: the store, with the schema (`schema.py`), reading transcripts in once (`batch.py`, `reader.py`), and your actions (`actions.py`)
6. `src/tabstop/store/codex_store.py`: storing Codex sessions, with batches, counters, outcomes and erase fingerprints
7. `src/tabstop/core/view.py`: works out what still stands, and nothing here is stored
8. `src/tabstop/render/`: turns the view into the text a person or a session reads
9. `src/tabstop/hooks/`: the session-start (`session.py`), prompt (`prompt.py`) and stop (`catchup.py`) hooks, and the entry point they share (`entry.py`)
10. `src/tabstop/cli/`: the parser (`main.py`) and every command (`commands/`)

`src/tabstop/__main__.py` and the `tabstop.py` in the repository's root only start the program.

## Tests

```sh
python3 -m unittest discover -s tests
```

## License

Apache License 2.0. See [LICENSE](../LICENSE) and [NOTICE](../NOTICE).
