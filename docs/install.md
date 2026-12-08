# Install

The other ways to install Tabstop, what it needs, and what to do when the command is not found.

## Needs

Tabstop installs with [uv](https://docs.astral.sh/uv/), which needs git for the address below. Python 3.10 or newer and no packages. With uv you do not need Python first, because uv fetches it. The SQLite in your Python must include FTS5 and the JSON functions. The python.org, Homebrew, uv and distribution builds do.

## With pipx

Use pipx instead of uv if you prefer it.

```sh
pipx install git+https://github.com/nyladic/tabstop
```

Install with one of them only. The hooks Tabstop adds name the Python of the copy that ran `tabstop install`.

## As a Claude Code plugin

The plugin only adds Tabstop's hooks, and Claude Code installs and removes them. It needs the `tabstop` command, version 0.5.0 or newer, so install that first with uv or pipx. Claude Code has no way to install a command for a plugin.

```sh
claude plugin marketplace add nyladic/tabstop
claude plugin install tabstop@tabstop
```

Then run `tabstop install FOLDER` for each project, which turns the reading on and adds the hooks to your settings as usual. Restart Claude Code. Run `/plugin` in Claude Code to see it. Third-party marketplaces are not reviewed by Anthropic, so read the plugin's two small files first, `plugin/.claude-plugin/plugin.json` and `plugin/hooks/hooks.json`.

If this version's plugin and this version's hooks in your settings both run, only the first answers each event and the other stays silent, so nothing shows twice. The hooks of an older Tabstop cannot be silenced, so with one of those in a settings file a call can show twice. Tabstop decides this when the hook runs, from the session and the event, and reads no settings file. Claude Code's own advice, when you move hooks into a plugin, is to remove the originals, and you can do that with `tabstop uninstall --hooks-only FOLDER`, which shows each Tabstop hook in that folder's `.claude/settings.json` and `.claude/settings.local.json`, asks you to type yes in your terminal, removes only those hooks and keeps Tabstop on for the project, so the plugin's hooks still read it. Do not use plain `tabstop uninstall FOLDER` for this, because it also turns the project off and the plugin then reads nothing. `tabstop install FOLDER` brings the settings hooks back if you remove the plugin. When a settings file still runs another Tabstop's hooks, `tabstop status` and `tabstop install` name the file and give that command, `tabstop uninstall --hooks-only FOLDER`.

A Tabstop older than 0.5.0 cannot take part in this. If you updated, run `tabstop install FOLDER` again for each project, so the settings hooks name the new copy.

If the `tabstop` command is missing from the PATH Claude Code uses, a new session prints one line saying so, and every other hook stays silent. Your session starts as usual. If tabstop is installed, add its folder to that PATH, as Command not found below says. Otherwise install it.

To remove the plugin, run these two commands. Your notes and the `tabstop` command stay.

```sh
claude plugin uninstall tabstop@tabstop
claude plugin marketplace remove tabstop
```

## As a Codex plugin, or Codex hooks

Both need the `tabstop` command, version 0.5.0 or newer. Either one gives Codex the start card, the per-prompt changes and the catch-up hook, and Codex reads the same plugin folder Claude Code does.

```sh
codex plugin marketplace add nyladic/tabstop
codex plugin add tabstop@tabstop
```

Or run `tabstop install --codex`, which writes the three hooks to `hooks.json` in your Codex home and also reads your Codex sessions. Either way, open Codex and run `/hooks` to review and trust the hooks. Codex skips an untrusted hook, and `codex exec` does so silently unless it is run with `--dangerously-bypass-hook-trust`. Run `tabstop install --codex` too if you want Codex sessions read, since the plugin alone only gives the hooks. Then run `tabstop install FOLDER` for each project. If the plugin and `hooks.json` both run, only the first copy of a call answers.

To remove them, run these. Your notes and the `tabstop` command stay.

```sh
codex plugin remove tabstop@tabstop
codex plugin marketplace remove tabstop
tabstop uninstall --codex
```

## Command not found

Run `uv tool update-shell` or `pipx ensurepath`, whichever installed Tabstop, and open a new terminal.

## Turn it off and remove it

1. `claude plugin uninstall tabstop@tabstop` removes the plugin, if you added it. [As a Claude Code plugin](#as-a-claude-code-plugin) has the rest.
2. `tabstop uninstall FOLDER` turns Tabstop off for one project, and your notes stay. Put your project folder where FOLDER is.
3. `uv tool uninstall tabstop` or `pipx uninstall tabstop` removes the program.
4. [Turn it off and uninstall](reference.md#turn-it-off-and-uninstall) has the steps that remove everything, your notes included.

## Update

Run `tabstop update`. It runs `uv tool upgrade tabstop` or `pipx upgrade tabstop`, whichever installed this copy, and prints what changed. If it cannot tell which, it prints both commands and changes nothing. Your package manager downloads, and Tabstop makes no network call itself.
