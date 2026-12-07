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

If the plugin and the hooks in your settings both run, only the first answers each event and the other stays silent, so nothing shows twice. Tabstop decides this when the hook runs, from the session and the event, and reads no settings file. Claude Code's own advice, when you move hooks into a plugin, is to remove the originals, and you can do that with `tabstop uninstall FOLDER`. Then the plugin is the only copy, and `tabstop install FOLDER` brings the settings hooks back if you remove the plugin.

A Tabstop older than 0.5.0 cannot take part in this. If you updated, run `tabstop install FOLDER` again for each project, so the settings hooks name the new copy.

If the `tabstop` command is missing from the PATH Claude Code uses, a new session prints one line saying so, and every other hook stays silent. Your session starts as usual. If tabstop is installed, add its folder to that PATH, as Command not found below says. Otherwise install it.

To remove the plugin, run these two commands. Your notes and the `tabstop` command stay.

```sh
claude plugin uninstall tabstop@tabstop
claude plugin marketplace remove tabstop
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
