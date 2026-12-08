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

For never running a hook twice, read on 8 December 2026 at code.claude.com.

1. The hooks reference says matching hooks run in parallel, and "If you define the same handler in more than one settings file, it runs once. A plugin's or skill's copy of the same handler stays separate." So Claude Code does not remove a plugin copy that settings also hold (hooks.md, "Hook handler fields").
2. Hook input has `session_id`, `prompt_id` (the user prompt being processed, absent until the first input), `hook_event_name`, `cwd`, `transcript_path`, and for SessionStart a `source`. It has no field that says whether settings or a plugin started the hook (hooks.md, "Common input fields").
3. The documented move from settings hooks to a plugin is to copy the `hooks` object into `hooks/hooks.json`, test it, and then "delete the originals from `.claude/` and remove the `hooks` object from your settings file". Until then, "a hook that is in both your settings file and `hooks/hooks.json` runs twice each time its event fires" (plugins/create.md, "Convert an existing .claude/ setup").
4. A plugin can be loaded by `--plugin-dir`, `--plugin-url`, `CLAUDE_CODE_PLUGIN_DIRS`, a skills folder, or a marketplace, and managed settings can change which load. Only some of these write `enabledPlugins` (plugins/create.md, plugins/loading.md).

What this means. Guessing from settings files what Claude Code loaded cannot be made right, since fact 4 lists loading paths that leave no entry there, and project, local and managed settings overlay each other. An earlier design did this and Codex found four ways it ran a hook twice or never. Tabstop already has a rule for one answer, in `src/tabstop/hooks/entry.py`, which says whoever claims first prints and the rest stay silent. It was held in one process. Fact 2 gives every copy of one call the same `session_id`, `prompt_id` and event, so the same claim, keyed by those and held in a file, makes a second copy silent however each was loaded. This also deletes code, since no settings file is read at all, and it is how a lock file stops a second copy of a job in other tools.

## What ships

1. `plugin/.claude-plugin/plugin.json` with name `tabstop` and the package version.
2. `.claude-plugin/marketplace.json` at the repository root with one entry, source `./plugin`.
3. `plugin/hooks/hooks.json` with the three events `tabstop install` writes, with the same timeouts. SessionStart runs `tabstop hook` for 15 seconds, UserPromptSubmit runs `tabstop prompt` for 5, and Stop runs `tabstop stop` for 5.
4. No commands, skills, agents, MCP server, monitors or `bin/`.
5. For Codex, `plugin/.codex-plugin/plugin.json` and `.agents/plugins/marketplace.json`, which point at the same `plugin/` folder and the same hooks file. `docs/codex-spec.md` has the rest.

Each command is `if command -v tabstop ...; then exec tabstop <hook>; fi` for the shell Claude Code runs it in. No wrapper file is needed.

## Decision 1, the command is missing

When `tabstop` is not on the path of the shell Claude Code uses, the test fails. SessionStart then prints one plain line that says the plugin needs the tabstop command, version 0.5.0 or newer, on the PATH Claude Code uses. It names both remedies, which are adding the folder of an installed `tabstop` to that PATH, and `uv tool install git+https://github.com/nyladic/tabstop`. UserPromptSubmit and Stop print nothing. All three exit 0, so the session is never blocked. The line is plain text, which Claude Code adds to the session at start.

## Decision 2, never twice

A hook takes a claim before it runs, in `src/tabstop/hooks/once.py`. The claim is a file in a `claims` folder beside the store, named by a hash of the event, `session_id`, `prompt_id`, `source`, `agent_id`, the store and the number of the claim's time window (a stop claim also hashes `last_assistant_message` and `stop_hook_active`, since a reply the Stop hook sent back ends the same turn again), made with O_EXCL so only one process can make it. The process that makes it runs the hook. A process that finds it, or the claim of the window before it that is still fresh, prints nothing and exits 0. A start claim holds 5 seconds, because resume and compact start a session again with the same `session_id` and a person can resume it again a few seconds later, while the copies of one call start within a second or two of each other. A prompt or stop claim holds 60 seconds, since its `prompt_id` never comes twice. The parent process is not part of the key, because Claude Code starts each hook command through a shell of its own, so the plugin's copy and the settings copy need not share a parent. Claims more than 60 seconds old, or stamped more than 60 seconds ahead of now because the clock stepped back, are removed before each claim.

Why this one. It reads no settings file, so it is the same for the plugin, for hooks in settings, for `--plugin-dir`, for a project that disables the plugin, and for managed settings. It needs no state beyond a few small files, and it undoes itself when the plugin is removed, since the settings hooks then run alone and are the only copy to claim. `tabstop install` no longer depends on whether the plugin is on, so removing the plugin never leaves a project without hooks.

Fail toward running. Anything that goes wrong in a claim means the hook runs. That covers input that is not JSON, no `session_id`, a folder that cannot be made, and a full disk. A prompt or stop hook with no `prompt_id` takes no claim either, since two different prompts would look alike and the second would be lost.

### Older copies

A Tabstop older than 0.5.0 takes no claim, so it can run beside a newer copy. The two cases are a settings hook that names an older copy by its full path, which `tabstop install` wrote, and an older `tabstop` found first on the PATH by the plugin. Neither can be made silent from the newer side. The guarantee is therefore narrow: this version's plugin and this version's manual install never print twice. An older Tabstop's hooks can, because an old executable cannot be stopped from printing. The remedy is `tabstop uninstall --hooks-only FOLDER`, which removes Tabstop's own hooks from both `.claude/settings.json` and `.claude/settings.local.json` in that folder, after showing each file and its hooks and taking a yes at a terminal, and changes nothing else in those files. `tabstop status` and `tabstop install` warn about such a file, name it, and name that command. The plugin says it needs 0.5.0 or newer, in the missing-command line and `docs/install.md`. Nothing is lost or written twice, since the older copy only reads and prints.

### Case table

Each row is a test in `tests/test_plugin.py`. A claim is named by event, `session_id`, `prompt_id`, `source`, `agent_id`, its time window and, for Stop, the last message and `stop_hook_active`.

| Case | Result |
| --- | --- |
| Plugin copy then settings copy, same call | The first prints, the second prints nothing and exits 0 |
| A plugin loaded twice, by `--plugin-dir` and by the marketplace | One prints |
| The plugin listed in any settings file, or disabled in one | No change, no settings file is read |
| 16 copies at once | Exactly one prints |
| Another `session_id` | Prints |
| Same `session_id`, `source` startup, compact or resume | Each source prints once |
| Two copies of one start, even either side of a window boundary | Exactly one prints |
| The same session started again (resume) 10 seconds later | Prints |
| A prompt or stop call again after 60 seconds | Prints, the old claim is removed |
| UserPromptSubmit or Stop with another `prompt_id` | Prints |
| UserPromptSubmit or Stop with no `prompt_id` | Always prints, no claim |
| No `session_id`, an empty or non-string one, or input that is not an object | Always prints |
| Input that is not JSON | The hook runs as it did before |
| The `claims` folder cannot be made | The hook runs |
| SessionStart and UserPromptSubmit of one prompt | Separate claims, both print |
| Claim files | Mode 0600 in a 0700 folder, empty, named by a hash and never by the session id |
| Install, plugin on or off | Hooks are written to settings as without the plugin |
| Plugin removed after install | The settings hooks are still there |
| Owner adds `"hooks": {}` after an install | Uninstall leaves it |
| `folders` | Lists only settings files that exist, and says nothing of the plugin |

## Install and uninstall pairs

1. `uv tool install git+https://github.com/nyladic/tabstop` pairs with `uv tool uninstall tabstop`.
2. `claude plugin marketplace add nyladic/tabstop` and `claude plugin install tabstop@tabstop` pair with `claude plugin uninstall tabstop@tabstop` and `claude plugin marketplace remove tabstop`.
3. `tabstop install FOLDER` pairs with `tabstop uninstall FOLDER`, with or without the plugin.

Tabstop never runs `claude plugin`. A later `tabstop install --plugin` would be the pattern in fact 6, and is not in this version.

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
| The second copy is silent however each was loaded | `test_the_second_copy_of_one_hook_is_silent_however_each_was_loaded` |
| No settings file is read | `test_a_plugin_listed_in_any_settings_file_changes_nothing` |
| Another session or source speaks again | `test_a_different_session_or_source_speaks_again` |
| No usable session id, always runs | `test_a_hook_without_a_usable_session_id_always_runs` |
| Prompts are claimed apart, no prompt id never silences | `test_each_prompt_is_claimed_apart_and_a_missing_prompt_id_never_silences` |
| A claim is forgotten after the window | `test_a_claim_is_forgotten_after_the_window` |
| Many copies at once, one answer | `test_many_copies_at_once_give_exactly_one_answer` |
| A claim that cannot be made runs the hook | `test_a_claim_that_cannot_be_made_runs_the_hook` |
| Claim files are private and hashed | `test_the_claims_sit_beside_the_store_and_are_private` |
| Install writes hooks with the plugin on | `test_install_writes_the_hooks_whether_or_not_the_plugin_is_on` |
| Removing the plugin leaves the hooks | `test_removing_the_plugin_leaves_an_installed_project_with_its_hooks` |
| An owner's empty `hooks` survives | `test_an_empty_hooks_setting_the_owner_added_survives_install_and_uninstall` |
| `folders` is true | `test_folders_names_only_files_that_exist_and_says_nothing_of_the_plugin` |
| Docs give the real install and uninstall commands | `test_the_documented_install_and_uninstall_commands_are_the_real_ones` |
| The changelog names the plugin under 0.5.0 | `test_the_changelog_names_the_plugin_under_the_release_that_ships_it` |
| Every place says 0.5.0 | `test_the_release_says_0_5_0_in_every_place` |
| The release commits plugin.json | `test_the_release_commits_every_place_that_names_the_version` |

The version places check, that `plugin.json` follows the package version, is held by the planted mismatch case in `tests/test_release_tooling.py`.

## Limits

1. A Tabstop older than 0.5.0 takes no claim, so beside a newer copy the card can show twice. Status warns about it and names `tabstop uninstall --hooks-only FOLDER`. See Older copies.
2. A Stop hook fired again for the same `prompt_id` within 60 seconds with the same `last_assistant_message` and `stop_hook_active` is skipped. It prints nothing, and the next event reads what it would have. A Stop with another final message or flag prints.
3. The shell test needs `sh`, so the plugin is for Linux and macOS, which is where Tabstop is supported.
4. The Claude Code side, that it runs the plugin's hooks and merges them as the docs say, is not run in tests, since tests never touch a real `~/.claude`.
5. A start copy that starts more than 5 seconds after the first also prints, since the start claim holds only 5 seconds. This is accepted, as copies of one call start within a second or two.
6. A first copy that dies or times out after it took the claim leaves the second silent, so that card is lost once. This is accepted, since the claim must be taken before the handler runs to keep two copies from printing.
