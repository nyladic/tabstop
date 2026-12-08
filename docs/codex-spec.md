# Codex spec

What Tabstop does for Codex CLI, the choices behind it, and the check and test that holds each claim. Status is draft, for 0.5.0.

## Facts from the official docs

Read on 8 December 2026 at learn.chatgpt.com/docs (developers.openai.com/codex redirects there), and checked against the installed codex-cli 0.159.1 in a scratch `CODEX_HOME`.

1. Codex reads hooks from `$CODEX_HOME/hooks.json` for the user, `.codex/hooks.json` for a trusted project, and `/etc/codex/hooks.json` for the system. `[hooks]` in `config.toml` is the same thing in TOML. Hooks are on by default (hooks).
2. The events include SessionStart, UserPromptSubmit, PreToolUse, PostToolUse and Stop. Every command hook gets `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `model` and, during a turn, `permission_mode`. SessionStart adds `source`, UserPromptSubmit adds `turn_id` and `prompt`, Stop adds `turn_id`, `stop_hook_active` and `last_assistant_message` (hooks).
3. SessionStart and UserPromptSubmit take `hookSpecificOutput.additionalContext`, the same form Claude Code reads. Plain stdout is added as context for those two and ignored for Stop. Timeouts are in seconds (hooks).
4. PostToolUse names the tool and gives `tool_input.command` for Bash and apply_patch. The docs give no schema for `tool_response` for those tools, so it carries no documented exit code. The docs say the transcript format is not a stable interface (hooks).
5. A hook that is not managed runs only after the person reviews and trusts it with `/hooks`, and a changed hook needs a new review. `--dangerously-bypass-hook-trust` runs enabled hooks without it. Run here, `codex exec` with no flag ran no hook and printed no message, and with the flag it ran the SessionStart and UserPromptSubmit hooks (checked, not documented for exec).
6. A plugin can ship `hooks/hooks.json`, and an optional `.codex-plugin/plugin.json` is a compatibility manifest. The marketplace file is `.agents/plugins/marketplace.json`, and `.claude-plugin/marketplace.json` is read as a legacy location. Plugin hooks need the same trust review. Plugin hook commands get `PLUGIN_ROOT` and also `CLAUDE_PLUGIN_ROOT` (plugins/build, hooks).
7. Checked here, the existing Claude plugin folder installed in Codex with `codex plugin marketplace add` and `codex plugin add tabstop@tabstop`, and its three hooks ran from the plugin cache. `codex plugin remove` and `codex plugin marketplace remove` took it out again.
8. Codex writes a rollout file per session. Its protocol defines the event records `exec_command_end` (call_id, command as an argument list, cwd, aggregated_output, exit_code, status, source) and `patch_apply_end` (call_id, success, status, changes by path, each with a type of add, delete or update). Source is codex-rs/protocol in the Codex repository on GitHub. The docs do not promise this file format.

## Prior art

Claude Code hands a hook the same fields under the same event names, so the lowest-code route is to run the hooks we have, which print the form both tools read. Codex's own plugin loader accepted the Claude plugin folder as it is, so the Codex plugin adds two small manifests next to it and no second hooks file. Plugin hooks and a user `hooks.json` run side by side in Codex as they do in Claude Code, so the one-answer claim in `once.py` is reused. It needs only the field that names a turn, which is `turn_id` in Codex and `prompt_id` in Claude Code. For the file side, other tools that wrap Claude Code and Codex read the rollout, since the hook output for a finished command is undocumented. A hook that wrote to the store would also skip the consent and scope checks the reader holds, so reading the admitted rollout is the route that keeps them.

## What ships

1. `hooks/codex_input.py` names a Codex session as the store does, `codex:<home id>:<thread id>`, from the rollout's path and the consented homes, with no look at the disk. A home nobody turned on is left alone and read by nothing.
2. `hooks/catchup.py` reads a Codex rollout through the Codex reader when the hook's `transcript_path` is named like one, so the start, prompt and stop hooks catch up as they do for Claude Code.
3. `hooks/once.py` uses `turn_id` when there is no `prompt_id`.
4. `ingest/codextools.py` makes the same work, test-call, edit and commit records a Claude transcript gives, from `exec_command_end` and `patch_apply_end`, and `store/codex_store.py` stores them for a main thread and, under its own run and agent id, for a sub-agent thread.
5. `tabstop install --codex` adds the three hooks to `$CODEX_HOME/hooks.json`, and `tabstop uninstall --codex` removes only those, deleting the file when nothing else was in it.
6. `.agents/plugins/marketplace.json` and `plugin/.codex-plugin/plugin.json` make `codex plugin marketplace add nyladic/tabstop` work from the same repository and the same `plugin/` folder.

## Case table

Each row is a test in `tests/test_codex_hooks.py`.

| Case | Result |
| --- | --- |
| Codex SessionStart for a rollout in a turned-on home | One `hookSpecificOutput` object with the card, exit 0 |
| Codex UserPromptSubmit and Stop | Exit 0, Stop prints nothing |
| Rollout in a home nobody turned on | Session id left as it came, nothing read, nothing stored |
| Claude transcript path | Input left as it came |
| Same Codex `turn_id` from the plugin and from `hooks.json` | The first prints, the second is silent |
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

1. Codex runs a hook only after the person trusts it with `/hooks`, and `codex exec` skips an untrusted hook silently (learn.chatgpt.com/docs/hooks).
2. The rollout format is not a stable interface (learn.chatgpt.com/docs/hooks). A record Tabstop does not recognise is skipped, and the fixtures are written by hand from the documented protocol.
3. Codex has no output style, so `--status-style` is not offered for Codex. The start card carries the note instruction.
4. Plugin hooks are for plugins installed by hand, not Codex's public directory (learn.chatgpt.com/docs/plugins/build).

## Limits

1. See the platform limits above.
2. A rollout record is read whole, so a single record of hundreds of megabytes is held in memory for a moment, as for a Claude Code transcript line.
3. The hooks file goes to the home Tabstop reads, which is `$TABSTOP_CODEX_HOME`, else `$CODEX_HOME`, else `~/.codex`. Codex reads the one `$CODEX_HOME` names.
4. A Tabstop older than 0.5.0 takes no claim, so beside a newer copy a Codex card can show twice. After updating, run `tabstop install --codex` again, which replaces the old path in `hooks.json` with the new copy.
5. `tabstop check` does not see sub-agent edits, for Claude Code and Codex alike.
