# Plugin spec

What the Tabstop Claude Code plugin is, the choices behind it, and the check and test that holds each claim. Status is draft, for 0.5.0.

## Facts from the official docs

Read on 7 December 2026 at code.claude.com.

1. The manifest is `.claude-plugin/plugin.json` inside the plugin folder. Only `name` is required, and `version` pins a release (plugins/manifest-reference.md).
2. Hooks live in `hooks/hooks.json` as `{"type":"command","command":"..."}`, and a command on the path works (hooks.md).
3. Installing records `enabledPlugins` in `~/.claude/settings.json` and copies the files to `~/.claude/plugins/cache`. Uninstalling removes them (plugins/loading.md, plugins/cli-reference.md).
4. A plugin's hooks merge with hooks in settings. The same handler in both runs twice (plugins/loading.md).
5. A marketplace is `.claude-plugin/marketplace.json` in a git repository, added with `/plugin marketplace add nyladic/tabstop`. Third-party marketplaces are not reviewed (plugins/install.md, plugins/publish.md).
6. There is no documented way for a plugin to install a pip or uv command. The documented pattern is that the tool's own installer runs `claude plugin marketplace add` and then `claude plugin install` (plugins/publish.md, "Ship a plugin with your own tool").
7. A plugin with `bin/` is not installed by claude.ai, so none ships.
8. A marketplace entry may be a relative path to a folder inside the marketplace repository, written from the marketplace root. The docs say "Write a relative path string for a plugin inside the marketplace directory" and show `"source": "./plugins/my-first-plugin"` (plugin-marketplaces.md, "Add plugin entries" and "Write relative paths from the marketplace root"). Claude Code then caches that folder, which is why the plugin lives in `plugin/` and the cache holds none of our tests or docs.

## Prior art

Plugins that wrap a command line tool, such as the pattern in fact 6, keep the tool installed apart and let the plugin carry only configuration. We follow it. The plugin carries the three hooks and nothing else, and `uv tool install` stays the way to get the command.

For never running a hook twice, read on 8 December 2026 at code.claude.com and developers.openai.com, and run live on 8 December 2026 with claude 2.1.339 and codex-cli 0.159.1, each in a scratch config home.

1. Claude Code, hooks reference, "Hook handler fields": "If you define the same handler in more than one settings file, it runs once. A plugin's or skill's copy of the same handler stays separate." Matching hooks run in parallel.
2. Live, `claude -p` with a probe command that appends a line to a file, the byte-identical command in `--plugin-dir` hooks and in project settings: settings alone 1 line, plugin alone 1, plugin and settings 2. The same command in `settings.json` and `settings.local.json` gave 1, and one plugin directory given twice gave 1.
3. Codex, hooks docs: "Matching hooks from multiple files all run." and "When a plugin is enabled, Codex can load lifecycle hooks from that plugin alongside user, project, and managed hooks." The source keeps duplicates on purpose (codex-rs/hooks, a test named `select_handlers_keeps_duplicate_stop_handlers` builds two handlers with the command "echo same" and expects 2).
4. Live, `codex exec --dangerously-bypass-hook-trust` in a scratch `CODEX_HOME`, the same probe in an installed plugin and in `hooks.json`: plugin alone 1 line, plugin and `hooks.json` 2.
5. Hook input has no field that says whether settings or a plugin started the hook (hooks.md, "Common input fields"), and a plugin can be loaded in ways that leave no settings entry (`--plugin-dir`, `--plugin-url`, `CLAUDE_CODE_PLUGIN_DIRS`, plugins/create.md and plugins/loading.md).
6. The documented move from settings hooks to a plugin is to delete the originals, because "a hook that is in both your settings file and `hooks/hooks.json` runs twice each time its event fires" (plugins/create.md, "Convert an existing .claude/ setup"). Both tools list their plugins as JSON: `claude plugin list --json` (each plugin has `id` and `enabled`) and `codex plugin list --json` (`installed`, each with `name` and `enabled`).

What this means. Neither tool runs one command once when a plugin and a settings file both hold it, so writing the same command in both places cannot work. The earlier designs guessed from settings files, and then took a claim by clock window. Each hit a boundary, merged two resumes or skipped a call with no prompt ID, three times in review, because a time window is a guess about which calls are copies. This design has one source of hooks per tool, as the docs' own move says, and a claim for the cases where two sources run anyway. `tabstop install` asks the tool's own list command whether the plugin is on and, if so, writes no hooks. The claim is keyed on the ids the tool sends, never on a clock window, except that a start, which has no turn id, holds for 10 seconds. A claim cannot be skipped by a copy of this version, whichever source it came from.

## What ships

1. `plugin/.claude-plugin/plugin.json` with name `tabstop` and the package version.
2. `.claude-plugin/marketplace.json` at the repository root with one entry, source `./plugin`.
3. `plugin/hooks/hooks.json` with the three events `tabstop install` writes when the plugin is off, with the same timeouts. SessionStart runs `tabstop hook` for 15 seconds, UserPromptSubmit runs `tabstop prompt` for 5, and Stop runs `tabstop stop` for 5.
4. No commands, skills, agents, MCP server, monitors or `bin/`.
5. For Codex, `plugin/.codex-plugin/plugin.json` and `.agents/plugins/marketplace.json`, which point at the same `plugin/` folder and the same hooks file. `docs/codex-spec.md` has the rest.

Each command is `if command -v tabstop ...; then exec tabstop <hook>; fi` for the shell Claude Code runs it in. No wrapper file is needed.

## Decision 1, the command is missing

When `tabstop` is not on the path of the shell Claude Code uses, the test fails. SessionStart then prints one plain line that says the plugin needs the tabstop command, version 0.5.0 or newer, on the PATH Claude Code uses. It names both remedies, which are adding the folder of an installed `tabstop` to that PATH, and `uv tool install git+https://github.com/nyladic/tabstop`. UserPromptSubmit and Stop print nothing. All three exit 0, so the session is never blocked. The line is plain text, which Claude Code adds to the session at start.

## Decision 2, one source of hooks

One function per tool, in `src/tabstop/cli/coverage.py`, says how a folder is covered: `none`, `plugin`, `settings` or `both`. Install, status and the stray-folder checks all call it, and the list is asked once per run, with a 5 second limit, so nothing is cached longer than one command.

For Claude Code it runs `claude plugin list --json` from the folder, because the answer depends on the project. Only the entry `tabstop@tabstop`, our own marketplace, counts, and only when `enabled` is true and the entry is on for this folder: scope `user` or `managed`, or a project or local entry whose `projectEnabled` is true or whose `projectPath` holds the folder. A plugin added to another project counts as none here, so install writes the hooks. For Codex it runs `codex plugin list --json` and counts the plugin named `tabstop` from the marketplace `tabstop`, enabled. The settings side is whether a settings file (Claude Code: the user's, and the folder's `settings.local.json` and `settings.json`) or `$CODEX_HOME/hooks.json` holds a hook of ours. Nothing else reads a settings file to decide.

When the plugin covers the folder, install writes no hooks for that tool, takes out any hooks of its own an earlier install wrote, keeps every other key and hook, and says on the screen that the plugin runs the hooks. The project is still turned on in the store. The answer is on, off or unknown. When the tool is not on the path, fails, takes more than 5 seconds or prints something that is not JSON, it is unknown, never off, since a guess either way can leave a project with two sources or none. Install then writes no hooks for that tool, leaves existing ones as they are, prints one line with the reason and names `tabstop install --hooks FOLDER`, which writes the hooks without asking (`--codex --hooks` for Codex). Status says it could not check. A list that is valid but shows no covering entry, is off, but an entry of ours with a scope Tabstop does not know is unknown, and install writes no hooks. The Codex list runs with `CODEX_HOME` set to the home Tabstop selected (`TABSTOP_CODEX_HOME` first), and the Claude Code list with `CLAUDE_CONFIG_DIR` set to the folder Tabstop reads. The only code that starts Codex or Claude Code is `cli/plugins.py` (both lists) and `cli/codex_trust.py` (the app-server, also run in the selected home), and a test holds that. Trust is bound to what was shown: the listing is fetched again before writing and nothing is trusted unless it holds exactly the keys, hashes and commands the person saw.

Status says something in three cases only: hooks beside the plugin, no hooks at all, and a tool that could not be asked. Both sources cover a folder: it names each settings file and `tabstop uninstall --hooks-only FOLDER` (Claude Code), or says to run `tabstop install --codex` (Codex). No source covers a project that is on: it says no hooks cover it and names `tabstop install FOLDER`, or `tabstop install --codex` for Codex. With one source it says nothing.

The hooks keep one claim per event, in `src/tabstop/hooks/claim.py`, taken in `hooks/entry.py` once stdin is read and before any hook code loads. The key is the session ID, the event and the turn: `prompt_id` (Claude Code) or `turn_id` (Codex) for a prompt or a stop, plus the transcript's size and time for a stop, so a later stop in a longer turn is its own. A start has no turn, so its key is the session ID, its `source` and the transcript's size and time, and it holds for 10 seconds. The first source makes the claim file under `<store>.claims/`, locks it with `flock` and runs the hook, which prints and records. Every other source finds it and stays silent, runs nothing and records nothing. The owner marks it done when it ends, and the kernel drops the lock if the owner dies. A source that finds the claim held waits up to 3 seconds. It stays silent when the owner finishes and takes the claim over when the owner died first, and the lock lets one waiter do that. A live owner that is still running after 3 seconds is left to print, and the waiter stays silent. Claims older than a day are removed. A stop is split from its twin when the transcript changes between their two starts, and then both run, which is a repeat and never a loss (a stop prints nothing). Every call without an exact key (no session ID, no `source` on a start, no prompt or turn ID on a prompt or stop, input that is not a JSON object, or a claims folder that cannot be written) runs and prints, because a lost card costs more than a repeated one.

### Older copies and a plugin added later

The guarantee is exact. Copies of this version and newer never print or record twice for one event with an exact key, whatever holds them: the plugin, a settings file of the user, of the folder, of a subfolder, of the repository root or of a linked worktree, `$CODEX_HOME/hooks.json`, or a plugin loaded only with `--plugin-dir`. A Tabstop older than 0.5.0 knows no claim, so it prints on its own. Each copy of this version writes a marker `<store>.claims/exe/<id of its program>` before it looks, and it stays silent when a settings file (for a Claude Code call the user's, the session's folder files and the repository root's local file, and for a Codex call only Codex's `hooks.json`) holds a Tabstop hook run by a program that exists and has no marker. Two copies of this version never both stay silent for each other, because a copy writes its marker before it looks. A hook whose program is gone cannot print, so nothing yields to it. This version still shows twice beside an older copy that no settings file names (a plugin of an older version, or a path that moved), and beside an older copy that cannot answer, it stays silent and the card is lost. `tabstop status` and `tabstop install` list each settings file that holds Tabstop's hooks beside the plugin, or hooks of another Tabstop, and name `tabstop uninstall --hooks-only FOLDER`, which removes Tabstop's own hooks from both `.claude/settings.json` and `.claude/settings.local.json` of that folder after showing each file and its hooks and taking a yes at a terminal, and changes nothing else in those files. For Codex, run `tabstop install --codex` again after adding the plugin, which takes its hooks out of `hooks.json`. The reverse also holds, so after `claude plugin uninstall`, run `tabstop install FOLDER` again to get the hooks back. The plugin says it needs 0.5.0 or newer, in the missing-command line and `docs/install.md`.

### Case table

Each row is a test, in `tests/test_plugin.py` unless it says otherwise.

| Case | Result |
| --- | --- |
| Install, our plugin listed enabled for this folder | No hooks written, the project is on, the screen says the plugin runs them |
| A plugin for another project, or another marketplace's `tabstop` | Counts as off, hooks written (`tests/test_coverage.py`) |
| Our entry enabled with a scope Tabstop does not know | Unknown, no hooks written, a line with the reason and `--hooks` (`tests/test_coverage.py`) |
| The plugin removed after a plugin install, nothing else covers | Status says no hooks cover the project and names `tabstop install FOLDER` (`tests/test_coverage.py`) |
| Codex `hooks.json` and the Codex plugin both | Status says to run `tabstop install --codex` (`tests/test_coverage.py`) |
| The tool slow, missing, failing or unreadable | Unknown: no hooks written, a line with the reason and `--hooks`, status says it could not check (`tests/test_coverage.py`) |
| Install, the plugin on, hooks written earlier | Ours taken out, other keys kept, an empty `hooks` not left behind |
| Install with a plugin disabled, or another plugin only, in a valid list | Hooks written |
| Install with no `claude` on the path, `claude` failing, or output that is not JSON | Unknown, no hooks written |
| Uninstall after a plugin install | The project turns off and the file is unchanged |
| Status or install, the plugin on and settings hooks present | Names the file and `tabstop uninstall --hooks-only FOLDER` |
| The same prompt or turn reaching the hook from the plugin and from settings | The first prints and records, the others print nothing (`tests/test_hook_claim.py`) |
| A different prompt, session, event or a later stop in a longer transcript | Each runs (`tests/test_hook_claim.py`) |
| A start twice, 9 seconds apart, then 11 seconds apart | The first is silent, the second runs (`tests/test_hook_claim.py`) |
| No session ID, no `source` on a start, no prompt or turn ID, input that is not an object, or an unwritable claims folder | Runs and prints each time (`tests/test_hook_claim.py`) |
| The owner died before it finished | One waiting source takes over and prints, the rest are silent (`tests/test_hook_claim.py`) |
| Eight sources started together | One runs (`tests/test_hook_claim.py`) |
| An older settings hook with an existing program and no marker | This copy stays silent and takes no claim (`tests/test_hook_claim.py`) |
| The older program is gone, or it wrote its marker | This copy runs and claims (`tests/test_hook_claim.py`) |
| Codex install, the plugin listed (`tests/test_codex_hooks.py`) | No `hooks.json` hooks, an earlier file of only ours is deleted, a line says to trust them in `/hooks` |
| Codex install, plugin not installed or disabled (`tests/test_codex_hooks.py`) | Three hooks written |
| Codex install, no answer (`tests/test_codex_hooks.py`) | No hooks written, a line with the reason and `--codex --hooks` |
| `folders` | Lists only settings files that exist |

## Install and uninstall pairs

1. `uv tool install git+https://github.com/nyladic/tabstop` pairs with `uv tool uninstall tabstop`.
2. `claude plugin marketplace add nyladic/tabstop` and `claude plugin install tabstop@tabstop` pair with `claude plugin uninstall tabstop@tabstop` and `claude plugin marketplace remove tabstop`.
3. `tabstop install FOLDER` pairs with `tabstop uninstall FOLDER`, and `tabstop uninstall --hooks-only FOLDER` removes only the hooks.

Tabstop never runs `claude plugin` to change anything. It runs `claude plugin list --json` to ask. A later `tabstop install --plugin` would be the pattern in fact 6, and is not in this version.

## Checks

| Check | Test |
| --- | --- |
| The manifest names `tabstop` and pins the package version | `test_manifest_names_tabstop_and_pins_the_package_version` |
| One marketplace entry with source `./plugin` | `test_marketplace_has_one_entry_that_is_this_repository` |
| Exactly the three events, commands and timeouts | `test_hooks_json_has_exactly_the_events_install_writes` |
| Install and the plugin agree on events and timeouts | `test_install_and_the_plugin_agree_on_events_and_timeouts` |
| Nothing else ships, and no `bin/` | `test_nothing_else_ships_in_the_plugin` |
| Missing command, SessionStart prints one plain line and exits 0 | `test_session_start_without_the_command_prints_one_plain_line_and_exits_0` |
| Missing command, the other events are silent | `test_the_other_events_without_the_command_are_silent_and_exit_0` |
| Missing command, the line names the version and both remedies | `test_the_command_is_missing_message_names_the_version_and_both_remedies` |
| With the command the plugin hook gives the card | `test_with_the_command_the_plugin_hook_gives_the_card` |
| Without the plugin the settings hook runs | `test_without_the_plugin_the_settings_hook_still_runs` |
| Plugin on, install writes no hooks | `test_install_with_the_plugin_on_writes_no_hooks_and_still_turns_the_project_on` |
| Plugin on, an earlier copy is taken out | `test_install_with_the_plugin_on_takes_out_an_earlier_copy_and_keeps_the_rest` |
| A plugin known to be off writes the hooks | `test_install_writes_the_hooks_when_the_plugin_is_known_to_be_off` |
| A plugin state that is unknown writes none | `test_install_writes_no_hooks_when_the_plugin_state_is_unknown` |
| Uninstall after a plugin install | `test_uninstall_after_a_plugin_install_turns_the_project_off_and_leaves_the_file` |
| Status names hooks beside the plugin | `test_status_names_settings_hooks_that_run_beside_the_plugin` |
| A second copy of a start stays silent, a call with no exact key prints | `test_a_second_copy_of_a_session_start_stays_silent_and_a_call_without_a_source_prints` |
| Docs give the real install and uninstall commands | `test_the_documented_install_and_uninstall_commands_are_the_real_ones` |
| The changelog names the plugin under Unreleased, which the release workflow numbers | `test_the_changelog_names_the_plugin_under_the_release_that_ships_it` |
| Every place says the package version | `test_every_place_says_the_package_version_and_the_release_workflow_numbers_the_next` |
| The release commits plugin.json | `test_the_release_commits_every_place_that_names_the_version` |

The version places check, that `plugin.json` follows the package version, is held by the planted mismatch case in `tests/test_release_tooling.py`.

## Limits

1. A Tabstop older than 0.5.0 knows no claim. This version is silent beside it only while a settings file names it by a path that exists, and otherwise the card can show twice. Status warns and names the fix. See Older copies.
2. If the plugin is removed after an install that wrote no hooks, the project has none until `tabstop install FOLDER` is run again. `tabstop status` says so, but only when asked in that project, and `folders` does not show the state.
3. The list command is asked once per install or status, at most 5 seconds when it hangs, and status asks Claude Code when, and only when, the project is on or a settings hook of ours exists.
4. The shell test needs `sh`, so the plugin is for Linux and macOS, which is where Tabstop is supported.
5. The Claude Code side, that it runs the plugin's hooks as the docs say, is not run in tests, since tests never touch a real `~/.claude`. The run counts in Prior art were made by hand in a scratch config.
