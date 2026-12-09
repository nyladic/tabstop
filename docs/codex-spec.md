# Codex spec

What Tabstop does for Codex CLI, the choices behind it, and the check and test that holds each claim. Status is final, for 0.5.0, checked live on 8 December 2026.

## Facts from the official docs

Read on 8 December 2026 at learn.chatgpt.com/docs (developers.openai.com/codex redirects there), and checked against the installed codex-cli 0.159.1 in a scratch `CODEX_HOME`.

1. Codex reads hooks from `$CODEX_HOME/hooks.json` for the user, `.codex/hooks.json` for a trusted project, and `/etc/codex/hooks.json` for the system. `[hooks]` in `config.toml` is the same thing in TOML. Hooks are on by default (hooks).
2. The events include SessionStart, UserPromptSubmit, PreToolUse, PostToolUse and Stop. Every command hook gets `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `model` and, during a turn, `permission_mode`. SessionStart adds `source`, UserPromptSubmit adds `turn_id` and `prompt`, Stop adds `turn_id`, `stop_hook_active` and `last_assistant_message` (hooks).
3. SessionStart and UserPromptSubmit take `hookSpecificOutput.additionalContext`, the same form Claude Code reads. Plain stdout is added as context for those two and ignored for Stop. Timeouts are in seconds (hooks).
4. PostToolUse names the tool and gives `tool_input.command` for Bash and apply_patch. The docs give no schema for `tool_response` for those tools, so it carries no documented exit code. The docs say the transcript format is not a stable interface (hooks).
5. A hook that is not managed runs only after the person reviews and trusts it with `/hooks`, and "Codex records trust against the hook's current hash", so a changed hook needs a new review. `--dangerously-bypass-hook-trust` runs enabled hooks without it. The docs do not say where trust is stored or how to record it from a command. Run here, `codex exec` with no flag ran no hook and printed no message (checked, not documented for exec). See "Hook trust" below.
6. A plugin can ship `hooks/hooks.json`, and an optional `.codex-plugin/plugin.json` is a compatibility manifest. The marketplace file is `.agents/plugins/marketplace.json`, and `.claude-plugin/marketplace.json` is read as a legacy location. Plugin hooks need the same trust review. Plugin hook commands get `PLUGIN_ROOT` and also `CLAUDE_PLUGIN_ROOT` (plugins/build, hooks).
7. Checked here, the existing Claude plugin folder installed in Codex with `codex plugin marketplace add` and `codex plugin add tabstop@tabstop`, and its three hooks ran from the plugin cache. `codex plugin remove` and `codex plugin marketplace remove` took it out again.
8. Codex writes a rollout file per session. Its protocol defines the event records `exec_command_end` (call_id, command as an argument list, cwd, aggregated_output, exit_code, status, source) and `patch_apply_end` (call_id, success, status, changes by path, each with a type of add, delete or update). Source is codex-rs/protocol in the Codex repository on GitHub. The docs do not promise this file format. Checked live, codex-cli 0.159.1 writes neither of those two. It writes `event_msg` records of type `item_completed` whose item is a `CommandExecution` or a `FileChange` (see "Live check"), and both shapes are read.

## Prior art

Claude Code hands a hook the same fields under the same event names, so the lowest-code route is to run the hooks we have, which print the form both tools read. Codex's own plugin loader accepted the Claude plugin folder as it is, so the Codex plugin adds two small manifests next to it and no second hooks file. Plugin hooks and a user `hooks.json` run side by side in Codex as they do in Claude Code, and run live a plugin and `hooks.json` with the same command gave two runs. So `tabstop install --codex` asks `codex plugin list --json` and writes no hooks when the plugin is on, see plugin-spec.md. For the file side, other tools that wrap Claude Code and Codex read the rollout, since the hook output for a finished command is undocumented. A hook that wrote to the store would also skip the consent and scope checks the reader holds, so reading the admitted rollout is the route that keeps them.

## What ships

1. `hooks/codex_input.py` names a Codex session as the store does, `codex:<home id>:<thread id>`, from the rollout's path and the consented homes, with no look at the disk. A home nobody turned on is left alone and read by nothing.
2. `hooks/catchup.py` reads a Codex rollout through the Codex reader when the hook's `transcript_path` is named like one, so the start, prompt and stop hooks catch up as they do for Claude Code.
3. `cli/plugins.py` asks `codex plugin list --json` (and `claude plugin list --json`), and install writes no hooks when the Tabstop plugin is enabled.
4. `ingest/codextools.py` makes the same work, test-call, edit and commit records a Claude transcript gives, from `exec_command_end` and `patch_apply_end`, and `store/codex_store.py` stores them for a main thread and, under its own run and agent id, for a sub-agent thread.
5. When the Codex plugin is off, `tabstop install --codex` adds the three hooks to `$CODEX_HOME/hooks.json`. When the plugin is on or cannot be asked, it adds none. `tabstop uninstall --codex` `tabstop uninstall --codex` removes only those, deleting the file when nothing else was in it.
6. `.agents/plugins/marketplace.json` and `plugin/.codex-plugin/plugin.json` make `codex plugin marketplace add nyladic/tabstop` work from the same repository and the same `plugin/` folder.

## Hook trust

Question: is there a supported way for `tabstop install --codex`, run by the person at their own terminal, to record Codex's trust for Tabstop's hooks and nothing else, and for uninstall to remove it? Yes, found in this order.

1. The docs (learn.chatgpt.com/docs/hooks) describe the review in `/hooks` and the flag `--dangerously-bypass-hook-trust`, and say trust is recorded against the hook's current hash. They give no config key.
2. The Codex binary, codex-cli 0.159.1, holds the key `hooks.state."<key>".trusted_hash`, a `HookStateToml` type in its config schema, and a TUI message `config/batchWrite failed while updating hook trust`. So `/hooks` records trust as a table in `$CODEX_HOME/config.toml`, written through the app-server.
3. The app-server protocol (`codex app-server generate-json-schema`) has `hooks/list`, which returns for each hook its `key`, `currentHash`, `trustStatus` (`managed`, `untrusted`, `trusted` or `modified`), `source`, `sourcePath` and `command`, and `config/batchWrite`, which takes edits of a key path with `upsert` or `replace` and a value.
4. Prior art on this machine: `devtool doctor codex` reads the same `hooks/list` from a started `codex app-server` and says "devtool does not grant trust itself". It checks and never writes. Tabstop's install is the person's own command, so it writes the one thing `/hooks` would, and for Tabstop's hooks only.

What `tabstop install --codex` does, in `src/tabstop/cli/codex_trust.py`:

1. Install is for a person. When the plugin is off it writes `hooks.json` and then, as Codex's own `/hooks` does, shows the three hooks with their command lines and asks `[y/N]`. Only `y` or `yes` goes on. With no terminal on its input, no answer or any other answer, nothing is recorded and it prints the one step. Uninstall takes trust back without asking. Tests: `Asks` in `tests/test_codex_trust.py`.
2. Starts `codex app-server` with `CODEX_HOME` set to that home, asks `hooks/list`, and keeps only a hook from that home's `hooks.json` whose command is exactly one of the three lines install wrote.
3. For each of those not yet trusted, sends `config/batchWrite` with `hooks.state."<key>".trusted_hash` set to the `currentHash` Codex itself reported. The hash is never computed by Tabstop, so a change in how Codex hashes cannot make a wrong entry.
4. Has already written the hooks to `hooks.json`, since running install is the owner's consent to that. The question is only about trust. Prints `trusted in Codex for Tabstop's three hooks only` after a yes. If Codex is not on the path, does not answer in 10 seconds or refuses, it changes nothing and prints `written but not trusted by Codex yet` and the one step `In Codex, run /hooks and trust Tabstop's three hooks.`
5. `tabstop uninstall --codex` lists the hooks first, removes the `hooks.state` table of each hook with Tabstop's mark by a `replace` with null, removes `config.toml` only if that left it empty, then removes the hooks from `hooks.json`.
6. `tabstop folders`, and its `--json` `trust` key, show `trusted`, `not trusted yet` (also for a hook changed since) or `not checked`, so a skipped hook is never silent. This is a slower start, about 0.2 seconds, so it is not on the status screen.

Tests: `tests/test_codex_trust.py`, with a stand-in app-server in the protocol's shape (`tests/codexappfake.py`) and one test on the real codex in a scratch home when it is on the path.

## Case table

Each row is a test in `tests/test_codex_hooks.py`.

| Case | Result |
| --- | --- |
| Codex SessionStart for a rollout in a turned-on home | One `hookSpecificOutput` object with the card, exit 0 |
| Codex UserPromptSubmit and Stop | Exit 0, Stop prints nothing |
| Rollout in a home nobody turned on | Session id left as it came, nothing read, nothing stored |
| Claude transcript path | Input left as it came |
| The Codex plugin and `hooks.json` both hold the hooks | Both run, so install asks `codex plugin list --json` in the selected home and writes no hooks when the plugin is on, and status names both |
| Codex plugin list cannot be asked | No hooks written, one line says why and names `tabstop install --codex --hooks`, status says it could not check |
| Trust asked, then a listed hook changes | Nothing is trusted, one line says the hooks changed |
| Another `turn_id`, or SessionStart with another `source` | Prints |
| Prompt with neither `prompt_id` nor `turn_id` | Always prints |
| Passing test command with exit code 0 | One run, passed |
| Failing test command | One run, `output says failed`, with the failing names |
| Command that is not a test | Nothing |
| Exit code missing, a string, a bool or a float | Nothing |
| Source `user_shell` or `unified_exec_interaction`, or status `declined` | Nothing |
| Source `unified_exec_startup` | Counts |
| `bash -lc script` and a bare argument list | The script, and the list joined |
| A record of the wrong shape | Skipped, the rest of the file is read |
| Folder doubtful | Nothing |
| Successful patch, a file inside and one outside the project | One change with a relative path, one outside change with no path, no content stored |
| Patch that failed, was declined or has an unknown change type | Nothing |
| Reading again, or a rewritten file | Each run and change once |
| Failed or declined patch | One failed edit of the run, no change, no work row |
| `git commit` with exit 0 and a `[branch sha]` line | The sha recorded on the run, once |
| `git status`, `echo git commit`, exit 1, no sha, `user_shell`, declined | No commit |
| A shell command that writes a file | No edit |
| Sub-agent thread with a patch, a test run and a commit | Its own edits, tests under its agent id and commit, no work row, no conversation |
| Sub-agent whose parent ran outside the chosen projects | Nothing |
| Record over 4 MB (a test run, a patch) | Read whole, the next record kept |
| Big record with no newline yet | Waits, read when its newline arrives |
| Cursor an older Tabstop left inside a skipped record | Read again from the first byte |
| `folders` with a Codex home on | The home and its `hooks.json` (null when none of ours) |
| Install and uninstall with `AGENTS.md` present | Never written or changed |
| Project left out or home not on | Nothing |
| Edit then pass then edit | `check` says unrun, ok, then stale |
| Command output | Not stored beyond the failing names |
| Install | Three hooks, mode 0600, timeouts 15, 5 and 5, home registered |
| Install, with Codex answering | Exactly our three hooks trusted, another hook in the file left untrusted, twice gives three entries |
| Install, Codex missing, refusing or silent | Hooks written, nothing trusted, the one step printed, `folders` says `not checked` |
| Hook changed after trust | `not trusted yet` |
| A hook with our mark that is not a line install wrote | Never trusted |
| Uninstall | Only our trust entries removed, another hook's kept, an emptied `config.toml` removed, one with other settings kept |
| Live `CommandExecution` or `FileChange` record (`tests/test_codex_real_format.py`, from a real rollout) | Test runs passed, failed and passed, five edits by path, the `file:` folder read, a failed change a failed edit, no exit code or a person's command nothing, a commit's sha recorded |
| Install twice, with other hooks and keys | One copy of ours, the rest kept |
| Uninstall | Only our hooks removed, an empty event the owner had stays |
| Uninstall with no file, or none of ours | Nothing changes |
| A hooks.json that is not JSON | Left alone and nothing turned on |
| Codex marketplace and manifest | One entry for `./plugin`, same name, version and hooks file as the Claude ones |

## Parity with Claude Code

A feature ships with Claude Code and Codex support, or with a platform limit proven by official docs. For each Codex item, where the Claude Code side does it (all paths under `src/tabstop/`), and the test.

| Item | Claude Code does it at | Codex | Test |
| --- | --- | --- | --- |
| Per-run edits, changes, tests in `agents` and its JSON | `store/runs.py` keep_edits (313), `core/agents.py` edit_part and test_part | Full, same tables and keys with `known` true | `AgentsView` in `tests/test_codex_parity.py` |
| Commits | `ingest/runscan.py` is_commit (162), COMMITTED (17), `store/runs.py` keep_commits (350) | Full, same functions | `Commits` |
| Edits made through a shell | None, FILE_TOOLS is Edit, Write and NotebookEdit (`ingest/runscan.py` 14) | Equal, a shell command is no edit for either | `ShellEdits` |
| Sub-agent threads | `store/sources.py` keep_subagent_batch (131) and `store/runs.py` keep_child (257) | Full, own run, agent id, no conversation, no work rows | `Subagents` |
| Records over 4 MB | `ingest/transcript.py` next_line (192) reads a line of any size | Full, `ingest/codex.py` read_line reads a record whole | `BigRecords` |
| `tabstop folders` lists the file install wrote | `cli/commands/folders.py` installed | Full, `codex` key and rows | `Folders` |
| A block in CLAUDE.md or AGENTS.md | None, no code in Tabstop writes CLAUDE.md | Equal, nothing writes AGENTS.md either | `AgentsFile` |

Platform limits, documented with the official page:

1. Codex runs a hook only after the person trusts it, and `codex exec` skips an untrusted hook silently (learn.chatgpt.com/docs/hooks). When the plugin is off and a person runs `tabstop install --codex` at a terminal with Codex on the path, it records the trust after a yes (see "Hook trust"). Otherwise the one step is printed and `tabstop folders` says so.
2. The rollout format is not a stable interface (learn.chatgpt.com/docs/hooks). A record Tabstop does not recognise is skipped. The `item_completed` shape is held by a redacted fixture of a real codex-cli 0.159.1 session, and the older protocol shape by hand-written fixtures.
3. Codex has no output style, so `--status-style` is not offered for Codex. The start card carries the note instruction.
4. Plugin hooks are for plugins installed by hand, not Codex's public directory (learn.chatgpt.com/docs/plugins/build).

## Live check

Run on 8 December 2026 with codex-cli 0.159.1 and Claude Code 2.1.339, each on a scratch toy git repository with a scratch store, a scratch `CODEX_HOME` holding a copy of only the login file, and a scratch Claude config for the plugin commands. Nothing was written to `~/.claude`, `~/.codex` or `~/.codex-plus`, and the scratch homes and the copied login were deleted afterwards. Claude Code's own session record for the toy folder stays in its `~/.claude/projects`, as any run leaves one.

| Feature | Claude Code | Codex |
| --- | --- | --- |
| Session start card | Fresh start: `Tabstop has no notes yet for repoc`. Resume: `From Tabstop for repoc ... rule/now/decided ...` with the first turn's notes. Both the plugin's and the settings hooks ran, which is how that live check was made before install learned to write only one | Fresh start: `Tabstop has no notes yet for repox`. Resume: the card with the earlier notes and a note added from outside, recorded in the rollout as a developer message |
| Per-prompt delta | Printed on the third prompt: `IDs of the notes you just wrote, to use with was:` and the three notes | The hook ran each turn. A resume starts with a card that already holds the notes, so nothing was left for the delta. A captured real hook input run through the hook printed the same `IDs of the notes you just wrote` text. A probe hook showed Codex stores a UserPromptSubmit answer as a developer message |
| Stop catch-up | Notes written with `tabstop now:` and `tabstop decided:` were stored and showed in the next card and in `status` | Same, notes from the final message were stored and shown in the next card |
| `tabstop status` | `stopped today`, `changes 1 file not committed`, the now note, Decided, Needs you | Same shape, with `30 messages from Codex sessions` |
| `tabstop check` | `not run since 1 file changed (calc.py)`, then after a run `passed after the last edit` | Before the fix `No edits are recorded` (finding below). After it `passed after the last edit at 07:43` |
| `tabstop agents` | One main run, `edits 4`, the commit known, `tests older than the last edit`, then `passed` | One Codex run, `edits 5` and `tests passed` once the fix was in, and the toy's uncommitted files listed |
| Hooks and plugin | `claude plugin marketplace add`, `install`, `list` (version 0.5.0), `uninstall` all worked in a scratch config | `codex plugin marketplace add`, `plugin add`, `plugin list`, `plugin remove`, `marketplace remove` all worked in a scratch home |
| Hook trust | Not needed | With the plugin off, `install --codex` trusted the three hooks after a yes at a terminal, the hooks ran, `folders` said `trusted in Codex`, `uninstall --codex` removed the three entries and `hooks.json`, and Codex's own `projects` entry stayed. With codex off the path, install printed the one step |
| Export and import to a second scratch home | 8 notes moved, the start card's note lines equal, only the working tree and the local `Prompts sent by scripts` line differ | 10 notes moved, same result |

Findings, each fixed:

1. The codex-cli 0.159.1 writes `item_completed` records with a `CommandExecution` or `FileChange` item, not the protocol's `exec_command_end` and `patch_apply_end`, and the folder is a `file:` URI. Tabstop read neither, so `check` said `No edits are recorded` and `agents` had no edits or tests. `ingest/codextools.py` now reads both shapes, with a redacted fixture of the real rollout in `tests/fixtures/codex-0.159.1-rollout.jsonl`, and a `file:` URI is read as a folder.
2. `scripts/prove-continuity.sh` asked for a start card twice with one session id, which an earlier build answered once, so it saw nothing. It still uses a new session id for each ask, which costs nothing now.
3. A stray edit in an old commit changed the `check` error test to a sentence the program never prints. The test says what the program says again.

Not proven live:

1. A commit run by the Codex agent. The `workspace-write` sandbox of codex-cli 0.159.1 makes `.git` read-only, so `git commit` failed in the agent, and a wider sandbox was not used. The commit shape is held by a test that gives a real `CommandExecution` record a commit command and output. The toy was committed by hand, and `agents` showed the commit.
2. A hook delta that carries a peer's note in the middle of one Codex turn, because `codex exec` has one prompt per run.
3. The prompt shown in `agents` reads `(no prompt recorded)` for both tools, because a prompt sent by `claude -p` or `codex exec` is a script's, not typed by a person, as the card says.

## Limits

1. See the platform limits above.
2. A rollout record is read whole, so a single record of hundreds of megabytes is held in memory for a moment, as for a Claude Code transcript line.
3. The hooks file goes to the home Tabstop reads, which is `$TABSTOP_CODEX_HOME`, else `$CODEX_HOME`, else `~/.codex`. Codex reads the one `$CODEX_HOME` names.
4. With the plugin on, a Codex plugin added after `tabstop install --codex` wrote hooks shows a card once, since the first source for one session, event and `turn_id` prints and records and the other is silent (`tests/test_hook_claim.py`). A Tabstop older than 0.5.0 in `hooks.json` knows no claim, and this version is silent beside it only while `hooks.json` names it by a path that exists. Run `tabstop install --codex` again, which takes Tabstop's hooks out of `hooks.json` when the plugin is on and replaces the old path otherwise.
5. `tabstop check` does not see sub-agent edits, for Claude Code and Codex alike.
