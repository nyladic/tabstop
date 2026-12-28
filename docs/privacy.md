# Privacy: scope and ignore

What Tabstop reads and stores, what leaves your computer, and how to keep a folder out.

- **Scope.** Tabstop reads no transcript until you run `tabstop install <folder>`, and then only that project (a git repository and its worktrees, or the folder itself). Before that, `tabstop` only counts the folders in Claude Code's history that hold a `.jsonl` file, and looks at file names, not text. As a storage check, with only `~/proj/shop` installed, a session in `~/proj/other` containing the word "zebra" was not stored.

  ```console
  $ tabstop search zebra --all
  Nothing matches "zebra". Try other words: tabstop search <words>
  ```

- **Also read.** Tabstop always reads its `imports` folder, which holds notes an older version kept from its history import. An install from an older version that read every project keeps reading every project until you run `tabstop uninstall --global`. After `tabstop install --codex`, Tabstop reads six columns of Codex's session list, such as each session's ID, file and folder, and opens only the sessions that started in an installed project.
- **Ignore.** `tabstop ignore <folder>` keeps a folder out for good. What was stored from inside it stops showing, and `tabstop erase <id>` no longer reaches it, so erase what you want gone before you ignore. A turn elsewhere that involved the folder is removed (see [project attribution](#project-attribution)). There is no undo.

  ```console
  $ tabstop ignore ~/proj/other
  Tabstop · ignore · ~/proj/other

  kept out    for good, nothing new from it is stored
  deleted     turns read since Tabstop 0.6 that name it
  hidden      older ones, to delete one run tabstop erase <id> first
  undo        none
  ```

- **Edits and test runs.** `tabstop check` and the proof line read the file edits and test runs Tabstop recorded from Claude Code. Only a path inside the project is stored, relative to it, and a path outside is stored as "outside" with no name. `tabstop forget` hides notes and leaves edits and test runs in place, while `tabstop erase <id>` removes the ones on the same transcript entry. The session-start card shows the latest test run recorded for that project, with its result, time and command.
- **Limit.** A session is told the names of your other installed projects and can run `tabstop` on them, so this is not a wall between projects.

## Project attribution

Tabstop files a note under the projects its turn worked in, which it finds from the files and folders in the turn's tool calls. A turn is your message and everything up to your next one.

- **Ignored folders.** A turn that names an ignored folder anywhere, reaches one through a link, or tags a note with an ignored project is left out whole, with its text, notes and search entries. A name that starts with the folder's path counts too, so ignoring `~/proj/shop` also leaves out a turn that shows `~/proj/shop-docs`. Tabstop keeps only that a turn was left out.
- **Folders that are off.** A project you did not turn on gets no notes from other projects' turns, and the turn is kept.
- **Limit.** A path put together from variables while a command runs, and not recorded in the turn, is not seen. A link to an ignored folder that Tabstop has not been told about is not seen when only the link's path shows.

## How it runs git and reads transcripts

How Tabstop keeps your own tools from running code while it reads.

- **Git is read-only.** Tabstop runs your `git` with no `GIT_` variables. Hooks, file monitors, signature checks, diff programs and credential helpers are switched off.
- **Repositories.** Git finds a folder's repository as it normally does, so a submodule, a linked worktree, a repository with a separate git directory and a folder inside a repository all work.
- **Home folder.** A repository that is your home folder, or holds it, such as a dotfiles repository, is refused. Git never looks above your home folder.
- **Filters.** A repository whose own config, or a file it includes, names a clean, smudge or process filter is not asked for its status or diff, and these show as unknown. A filter in your global or system config, such as git-lfs, still works. A repository that names a filter shows uncommitted files as unknown on the start card too.
- **Links.** Linked transcripts are not read, and a link shows as a read error saying so. Project folders, session folders and `subagents` folders that are links are skipped as well. The transcripts folder you set is followed.

## What it touches

Where Tabstop reads and writes, and how to move each place.

- **Claude Code transcripts:** read from `~/.claude/projects`, or `$CLAUDE_CONFIG_DIR/projects`.
- **Codex sessions:** read from `$TABSTOP_CODEX_HOME`, else `$CODEX_HOME`, else `~/.codex`, only after `tabstop install --codex`. When the Codex plugin is off, that also writes the three hooks to `$CODEX_HOME/hooks.json` and changes nothing else in the file. When the plugin is on or cannot be asked, it writes none. `tabstop uninstall --codex` removes only those hooks again.
- **Hooks:** written to `.claude/settings.local.json` inside each project you install, when the Claude Code plugin is off. When the plugin is on or cannot be asked, install writes none there.
- **The record:** written to `~/.local/share/tabstop/tabstop.db`, or the file `$TABSTOP_DB` names.
- **Git:** your own `git` runs in your project folders, to see commits and uncommitted files. At session start it reads whether your checkout has uncommitted files, commits on no remote branch or a detached HEAD. It stores none of this and prints no branch, file or remote name. Remote branches are as of your last fetch.

## What leaves your computer

- **Tabstop itself.** Only `tabstop board` imports the HTTP server and listens on 127.0.0.1. It makes no outbound connection or DNS lookup. It has no telemetry or update check. `tabstop update` runs your package manager, uv or pipx, and the package manager downloads the new version. Tabstop makes no call itself, and runs it only when you ask.
- **A bundle you export.** `tabstop export` writes one file you name. It is encrypted before it is written, with a passphrase that only you hold, and nothing is sent anywhere. It holds the project's notes, rules, erases and to-do items, with text cleaned as screens clean it. The text of a note is carried as written, apart from the masking screens apply to the key shapes Tabstop knows and to your home folder, and apart from the project's root and its linked worktrees, as typed and as resolved, which become `<tabstop:project-folder>` (a folder below the root that Tabstop was turned on for is not swapped on its own, so `<root>/frontend` is carried as `<tabstop:project-folder>/frontend`) and is put back by the import. Any other absolute path in a note stays as written, so keep secrets out of your notes. It never holds message text, transcript offsets, inodes, project folder fields, test commands, agent tasks or problem details, and its file name and its bytes hold no project name, remote or device name outside the encryption. Inside it the device name is the fixed words "this device", never the machine's own name. `docs/sync-classes.json` says which table and column is which, and a test fails when one has no class. The first export makes this device's signing keys in a `sync` folder beside the store, mode 0700, with each key file at 0600. `tabstop import` shows what it would add and writes only after you type yes. A rule in a file is a suggestion and binds nothing until you run `tabstop accept`. An erase of yours is final, so an older file never brings the note back.
- **Git.** It runs your own `git` in your project folders to see commits and uncommitted files. At session start it reads whether your checkout has uncommitted files, commits on no remote branch or a detached HEAD. It stores none of this and prints no branch, file or remote name. Remote branches are as of your last fetch.
- **No model of its own.** Tabstop calls no model itself.
- **Hooks.** They never call a model, but they add your saved notes, recent messages, the latest recorded test command and counts from git to the Claude Code session as context. That goes wherever Claude Code sends it, which is to its provider. At session start they add your notes and recent messages to the Claude Code session.
- **A reader program.** `tabstop status`, `search`, `show` and `whats-new` with `--json` print what a reader program may pass on. They print only projects Tabstop is on for and never an ignored, forgotten or erased item, and a text that looks like a credential becomes `[redacted]`. Notes, commits, test commands and problems keep the words you typed and hide each folder path as `[path]`. A path ends at the first whitespace, so in `/home/me/My Projects/x.py` only `/home/me/My` is hidden and `Projects/x.py` stays. A home folder or a user name never shows. A Linux or macOS user name cannot hold a space, so the one word right after `/home/` or `/Users/` is the user name and is always hidden, and a word after a space stays. A Windows user name can hold spaces, so after a drive and `\Users\`, as in `C:\Users\Ann Lee\x.py`, everything up to the next `\` or `/` is hidden, and when none follows the rest of the line is hidden too. Message text in `search` and `show` is passed on as you wrote it, except that a home folder is written as `~`, yours and any other account's under `/home` or `/Users`, any Windows account's under a drive's `Users` folder in any letter case, and a named shell home such as `~me/app.py`, so `/home/me/app.py` shows as `~/app.py` and no user name shows. A Windows name with spaces is hidden whole when a separator follows it or when it ends the line. A Windows name may hold a bracket pair such as `Ann [Work]`. A spaced name under `/home` or `/Users` whose later words start with a capital is hidden whole when a slash, a closing mark, a comma, a full stop, an exclamation mark, a question mark, a semicolon or a colon followed by a space, or the line's end follows it, and an apostrophe inside a word, as in `O'Brien`, is part of a name. A printed command that would name another account's folder shows `<folder>` instead, because a masked path would point at your own home. A bare `~me` with no slash after it is not recognised, because it cannot be told from ordinary text such as `~5` or `~approx`.
- **Plain `--json`.** Words in a document, such as note text, message excerpts and test commands, are cleaned of terminal controls and known secret values, as the screens do. IDs are machine values and are printed exactly. Project names, folder names and paths are too, except that your home folder is written as `~`, so a folder under it shows as `~/shop`, and a name shaped like a key or token shows as `[redacted]`. A secret with no such shape in a folder name is shown as named, so keep secrets out of folder names. No pattern finds every secret.

Tabstop masks credentials in the shapes people commonly paste, and it is not a full secret scanner, so a secret in an unusual form can still show. It reads a key and its value in JSON (compact, pretty, nested, in arrays), YAML, `.env` files and shell assignments, command flags, HTTP headers (`Authorization` with any scheme, `Cookie`, `Set-Cookie`, `X-Api-Key` and similar), URLs with a password in them, query strings and connection strings, and it knows the shapes of common tokens such as GitHub, AWS, Slack, Stripe and Google keys, JSON web tokens and private key blocks. When a key in one of those shapes has a name with a word such as password, token, secret or api key, the value after it is hidden and the key and the structure stay. A key written in another shape, such as a function name that carries a secret in its argument, may be missed. This is a judgment by key name and value shape, so ordinary code that only looks similar, such as `token = get_token()` or `token_count=4096`, is left alone. A secret that sits in a sentence with no key, such as "the password is hunter2", or one under a key name with none of those words, is not found. A password that itself holds an escaped line break, a backslash then n or r, followed by text that reads as another key, such as `key=value`, is cut at that break, so the part of the password after it is not hidden.

What Tabstop hides when it prints is only this. Home folders and account names, as `~`, and text it recognises as a secret, as `[redacted]`. Everything else in your messages is shown as you wrote it, including email addresses, names, phone numbers and anything else personal, and no screen or JSON document masks them. In reader program JSON (`--json` without `--rich`), notes, commits, test commands and problems hide folder paths as `[path]`, as described above. Screens and `--json --rich` show a path in a note as you wrote it, so a note that says `use /srv/shop/app.py` keeps that path there.

Typed secrets are stored as typed, because Tabstop stores your messages as you wrote them. No pattern finds every secret. A test command is stored with values that look like keys or passwords removed. If you pasted a secret into a session, run `tabstop erase <id>` on that message. Erase blanks the text in the store at once. If another Tabstop command is reading at that moment, the old bytes stay in the store's journal until it finishes, and erase says so. A later command that opens the store for writing, such as `tabstop status`, tries again to clear them, also when the erase was cut short, and erase says when something is still waiting. A reader program call never writes, so it does not. Backups you made and the transcript Claude Code or Codex keeps are outside this.
