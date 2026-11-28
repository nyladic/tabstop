# JSON contract 2

How Tabstop prints the four documents a reader program reads, and the choices made where the contract met the code.

A reader program runs `tabstop status --json`, `tabstop search --json`, `tabstop show --json` and `tabstop whats-new --json` and decodes the output strictly. The contract belongs to the reader program, and this page says how Tabstop meets it. Every check is a named test in `tests/test_contract_json.py`, and `ContractFields` fails when a field the program reads changes.

## How contract 2 sits beside the other --json output

0.3.0 is the first public release, so no earlier public `--json` shape is kept. The documents hold only what was recorded, so there is no list of things left to do. The reference lists every command's keys, including the proof object's `passed_after_edit`, `edits_since_pass` and `unnamed_edits`.

- `status --json`, `search --json` and `show --json` print contract 2 documents, not the fuller version 1 object
- `--json --rich` prints the fuller version 1 object with `"version": 1`, whose keys the reference lists (test `RichShape`)
- a contract call while Tabstop is on for no folder exits 3 with a `not_ready` error document, and with `--rich` it still prints `"off": true`
- a contract call prints its errors as an error document on stdout, never as text on stderr
- the overview, `check`, `agents`, `resume` and `folders` print the version 1 object for their command, as the reference lists it

## Choices

- **One shape per flag.** The contract fixes the argument lists, so `status`, `search` and `show` cannot keep two shapes under `--json`. The fuller version 1 object is under `--json --rich`. Test `RichShape`.
- **A call writes nothing.** The contract says `--json` never writes to the store, so a contract call reads only what the store already holds. The hooks store each Claude Code turn as it happens, and every other command reads new transcripts first, so the store stays current. A Codex session shows once a hook or a command has read it. A call never records an action, starts a model or asks a question, and its lock waits end within 8 seconds of its start. Test `NoUserWrites`.
- **Store number.** A command that reads transcripts gives the store one random `store_id`, which every cursor carries. Until then the cursor carries the number of the store's file, so a deleted and recreated store has another number either way.
- **Message IDs.** A stored message ID is printed lowercased with every character that is not a letter or digit removed. `show` takes only that printed form, whole or as a unique prefix of 6 or more characters, and two matches are `ambiguous_id`. When two stored IDs print the same, `show` of that ID is `ambiguous_id` and `search` leaves both hits out. Test group `Ids`.
- **The cursor.** It is `c1.<store_id>.<generation>.<seq>`, where `seq` is the store's delivery number, one counter shared by notes, test runs and actions. A rebuild of the store renumbers test runs, so it also moves the generation. The cursor returned is the number of the newest entry the call examined, sent or unusable, and rows the call filtered out never move it. Test group `Cursor`.
- **Reset.** A cursor is reset when it does not parse, names another `store_id` or generation, or is ahead of the store's newest number, as a restored older copy would be. A reset call answers like a first call, with `"reset": true`.
- **No commit events.** Commits are read live from git and never stored, so they have no place in the recorded order. `whats-new` sends `note` and `test` events, and `commit` stays a legal type for a later contract. Test `NoCommitEvents`.
- **Search finds exact matches in every project.** The text command looks only in the current folder's project and falls back to word matches, and the contract has no field for either. So a call searches every project and returns the messages and notes that hold every word. `total` counts those messages. Script sessions are left out unless `--scripts` is given, and stop words are ignored as in `tabstop search`. Tests `SearchScope`, `SearchPartial` and `SearchStopWords`.
- **whats-new needs --json.** Without it the command exits 2 with text on stderr. Test `Framing`.
- **Event IDs and dates.** A note's `date` is its recorded time, and an item's `id` is its note ID. A test run's event ID is `t` and its number in 8 digits. Test `EventIds`.
- **Size.** If the document passes 120 KiB, `status` drops projects from the end of the list, the oldest first, until it fits. `search --full` drops results and notes from the end, the longer list first, until it fits. The other documents cannot reach that size. Tests `Budget` and `WorstCaseSize`.
- **Exit 3.** `not_ready` means no folder is on, the store is of another version, or the store cannot be opened. Anything else unexpected is exit 1 `internal` with the fixed sentence "Tabstop hit an unexpected problem and gave no answer".
- **Unusable entries.** An entry whose ID breaks `[a-z0-9]{6,64}` or prints the same as another, or whose time does not parse or is `0001-01-01T00:00:00Z`, which the program reads as no time, is left out whole. In `status` the project gets one problem line, "N entries were left out". In `whats-new` it counts in `dropped`, in `search` it still counts in `total`, and in `show` it sets `truncated`. Tests `Structural` and `StructuralOutcomes`.
- **Cutting text.** A text over its limit is cut on a character and ends with `...`, and a search snippet is cut around the match with `…` where it was cut. Whitespace, newlines included, becomes single spaces, except in `show` text. A text that cleaning leaves empty drops its entry, counted as above. Tests `EventKinds`, `ShowLimits` and `EmptyAfterCleaning`.
- **Credentials.** Free text that matches the filter every `--json` document uses, or one of the reader program's last-line shapes, becomes `[redacted]` as a whole. Test commands also pass through the secret stripper `status` uses. Test group `Redaction`.
- **Error messages.** An error message is one line of at most 300 bytes, redacted and without paths. Any `/` that is not between two name characters, any `\` and any `~` becomes a space, so no absolute path survives.
- **Paths.** Message text in `search` snippets and `show` turns is passed on as `tabstop search` and `tabstop show` print it, paths included, except that a home folder, yours or another account's under `/home` or `/Users`, is written as `~` in every string, so `/home/me/app.py` is `~/app.py`. Every other free text has each absolute path replaced by `[path]`, after the credential check. The rule is the one approved on 26 Nov 2026, and [privacy.md](privacy.md#what-leaves-your-computer) states it for users. A path starts at a `/`, `~/` or `~name/`, a drive letter and a slash or backslash, or a double backslash, when that does not follow a letter, digit, `_`, `.` or `-`. It ends at the first whitespace, so the words typed after it stay, and quotes, brackets and punctuation at its end stay outside the marker. So `/home/me/My Projects/x.py` becomes `[path] Projects/x.py`, and `and/or` and `src/app/main.py` stay. A home folder or a user name never shows. A Linux or macOS user name holds no space, so the one word right after `/home/` or `/Users/` is the user name and hides with the path, and a word after a space stays. A Windows user name can hold spaces, so a path that ends inside a drive's `Users` folder, as `C:\Users\Ann Lee\x.py` does at its space, takes everything after it up to the next `\` or `/` with it, or the rest of the line when none follows, so that path becomes `[path]` whole. Tests `Paths`.
- **Branch.** The branch is cleaned like a name, and it is `""` when it is empty or git cannot say. Test group `Redaction`.
- **Hidden neighbours.** In `show`, a forgotten or erased message of the turn is left out of `turn`, and a forgotten or erased note is left out of `history`. Either sets `truncated`. A forgotten note that pointed at a shown note with `was` counts only when the replacement would have been accepted, so the same project and the same type. One of another type or another project never changed the history, and it leaves `truncated` false. An erased replacer cannot be told apart, since erasing removes what it pointed at. Test `ShowHidden`.
- **Subagent test runs.** A test run read from a subagent's transcript is left out of `status` and `whats-new`, because the contract forbids subagent transcripts. Test `SubagentRuns`.
- **Git has a time limit.** `status` reads branches and commits live from git, and five seconds after the process started it stops asking. Each of a project's two git steps takes at most 4 seconds, so git is done within about 9 seconds and a slow disk cannot pass the reader program's 10. The projects left get `branch` `""`, no commits and the problem line "commits and branch were not read in time". Test `Deadline`.
- **Every project in status.** All-project `status` includes projects in temporary folders, which the overview hides, because the contract says every project Tabstop reads. A project's `last_active` is its newest event as a moment in UTC, so a time stored with another offset sorts where it belongs, and the 50 projects are the newest by that moment. Tests `StatusAll` and `EdgeCases`.

## Open questions

- whether a contract call should read new transcripts first, which the contract forbids now
- whether `whats-new` may go without commit events
- whether message text in `search` and `show` may hold paths, which section 8 of the contract both allows and forbids
- whether test runs from subagents should stay hidden

## The cursor, step by step

- An empty store gives no events on a first call, and the cursor stands at the store's newest number.
- Seven events on a first call come oldest first, and the cursor ends at the newest. A second call with that cursor gets `"events": []`, the same cursor and `"reset": false`.
- Three new events and one the user forgot meanwhile give three events, with the cursor at the newest of them.
- Sixty new events give the newest 50 and `"dropped": 10`, and the ten older ones are never sent.
- A first call with more than 50 events gives the newest 50 and `"dropped": 0`, because nothing after a cursor was skipped.
- A cursor with another `store_id` gets the answer of a first call, with `"reset": true`.
