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

## What ships

1. `plugin/.claude-plugin/plugin.json` with name `tabstop` and the package version.
2. `.claude-plugin/marketplace.json` at the repository root with one entry, source `./plugin`.
3. `plugin/hooks/hooks.json` with the three events `tabstop install` writes, with the same timeouts. SessionStart runs `tabstop hook` for 15 seconds, UserPromptSubmit runs `tabstop prompt` for 5, and Stop runs `tabstop stop` for 5.
4. No commands, skills, agents, MCP server, monitors or `bin/`.

Each command is `if command -v tabstop ...; then TABSTOP_VIA=plugin exec tabstop <hook>; fi` for the shell Claude Code runs it in. The `TABSTOP_VIA=plugin` part is the one change from what install writes, and the next section says why. No wrapper file is needed.

## Decision 1, the command is missing

When `tabstop` is not on the path, the shell test fails. SessionStart then prints one plain line that says the plugin needs the tabstop command and gives `uv tool install git+https://github.com/nyladic/tabstop`. UserPromptSubmit and Stop print nothing. All three exit 0, so the session is never blocked. The line is plain text, which Claude Code adds to the session at start.

## Decision 2, never twice

Claude Code gives no way for a plugin to know that settings hold the same hook, and merges both (fact 4). The design is that the copy in settings stands down while the plugin is on.

1. The plugin's commands set `TABSTOP_VIA=plugin`. A hook started without it is a settings copy.
2. A settings copy reads `enabledPlugins` in the user's settings and in the working folder's `.claude/settings.json` and `.claude/settings.local.json`. When any says `tabstop@tabstop` is `true`, it prints nothing and exits. Any trouble reading means it runs.
3. `tabstop install` with the plugin on records the folder and adds no hooks to settings, says so, and leaves hooks an earlier install wrote. It names how to remove them.
4. `tabstop folders` says the plugin is on, and still lists the settings files, so both are visible.

Why this one. Refusing at install time alone cannot cover a user who enabled the plugin after installing, or who installs in a different order. A stand-down check at run time cannot be bypassed by order, needs no state, and undoes itself when the plugin is removed, because the settings copy then runs again. Detection is the one weak point, so it fails toward running. A plugin enabled only by a managed policy file is not seen, and then both copies run. That case is not tested, and is listed in Limits.

## Install and uninstall pairs

1. `uv tool install git+https://github.com/nyladic/tabstop` pairs with `uv tool uninstall tabstop`.
2. `claude plugin marketplace add nyladic/tabstop` and `claude plugin install tabstop@tabstop` pair with `claude plugin uninstall tabstop@tabstop` and `claude plugin marketplace remove tabstop`.
3. `tabstop install FOLDER` pairs with `tabstop uninstall FOLDER`, and with the plugin on neither touches settings.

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
| With the command the plugin hook gives the card | `test_with_the_command_the_plugin_hook_gives_the_card` |
| Plugin off, the settings hook runs | `test_without_the_plugin_the_settings_hook_still_runs` |
| Plugin on, the card arrives once, from the plugin | `test_with_the_plugin_on_the_settings_copy_is_silent_and_the_plugin_copy_speaks_once` |
| Every event yields, not only the card | `test_every_event_yields_to_the_plugin_not_only_the_card` |
| Project settings files count too | `test_a_plugin_enabled_in_the_project_settings_also_silences_the_settings_copy` |
| Disabled, absent or unreadable never silences | `test_a_disabled_or_absent_plugin_never_silences_the_settings_copy` |
| Removing the plugin brings the settings copy back | `test_when_the_plugin_is_off_again_the_settings_copy_resumes` |
| Install with the plugin on adds no hooks and says why | `test_install_with_the_plugin_on_adds_no_hooks_and_says_why` |
| Install with the plugin off is unchanged | `test_install_with_the_plugin_off_still_writes_the_hooks` |
| Earlier hooks are kept and named | `test_install_with_the_plugin_on_keeps_hooks_an_earlier_install_wrote` |
| Uninstall after a plugin install leaves no settings file | `test_uninstall_after_a_plugin_install_leaves_no_settings_file_behind` |
| `folders` reports both | `test_folders_reports_the_plugin_and_the_settings_hooks_together` |
| Docs give the real install and uninstall commands | `test_the_documented_install_and_uninstall_commands_are_the_real_ones` |
| The changelog names the plugin | `test_the_changelog_names_the_plugin_under_unreleased` |

The version places check, that `plugin.json` follows the package version, is held by the planted mismatch case in `tests/test_release_tooling.py`.

## Limits

1. A plugin enabled only by a managed policy file is not seen, so both copies would run.
2. The shell test needs `sh`, so the plugin is for Linux and macOS, which is where Tabstop is supported.
3. The Claude Code side, that it runs the plugin's hooks and merges them as the docs say, is not run in tests, since tests never touch a real `~/.claude`.
