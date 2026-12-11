# Install

The other ways to install Tabstop, what it needs, and what to do when the command is not found.

## Needs

Tabstop installs from [PyPI](https://pypi.org/project/tabstop/) with [uv](https://docs.astral.sh/uv/). It needs git and Python 3.10 or newer, and no packages. With uv you do not need Python first, because uv fetches it. The SQLite in your Python must include FTS5 and the JSON functions. The python.org, Homebrew, uv and distribution builds do.

## With pipx

Use pipx instead of uv if you prefer it.

```sh
pipx install tabstop
```

Install with one of them only. Any hooks `tabstop install` writes name the Python of the copy that ran `tabstop install`.

## From GitHub

A copy installed from GitHub before Tabstop was on PyPI keeps working, and `tabstop update` updates it from there. To move to PyPI, run this.

```sh
uv tool install --force tabstop
```

## As a Claude Code plugin

The plugin only adds Tabstop's hooks, and Claude Code installs and removes them. It needs the `tabstop` command, version 0.5.0 or newer, so install that first with uv or pipx. Claude Code has no way to install a command for a plugin.

```sh
claude plugin marketplace add nyladic/tabstop
claude plugin install tabstop@tabstop
```

Then run `tabstop install FOLDER` for each project, which turns the reading on. When the plugin is on for the project, which install asks of `claude plugin list --json` (our `tabstop@tabstop` only, and a plugin added to another project does not count), it writes no hooks to your settings, because Claude Code runs a plugin's hooks and a settings file's hooks side by side, even when the command is the same, and the plugin is the one source. Restart Claude Code. Run `/plugin` in Claude Code to see it. Third-party marketplaces are not reviewed by Anthropic, so read the plugin's two small files first, `plugin/.claude-plugin/plugin.json` and `plugin/hooks/hooks.json`.

What is promised is this. With the plugin on, `tabstop install` writes no hooks. If a plugin and settings hooks are both installed, `tabstop status` warns and prints the one clean-up command for that case, which is `tabstop uninstall --hooks-only FOLDER` for a project's settings, `tabstop uninstall --hooks-only --global` for your user settings, and `tabstop install --codex` for Codex. A call can show twice in three cases. The plugin was added after `tabstop install` wrote settings hooks, a plugin was loaded only with `--plugin-dir`, or a Tabstop older than 0.5.0 left hooks in a settings file. A copy older than 0.5.0 cannot take part in anything, so Tabstop cannot stop it from printing. When Tabstop cannot ask the tool at all (it is missing from the PATH, fails or does not answer), it does not guess. It writes no hooks, prints one line that says why, and `tabstop install --hooks FOLDER` (or `tabstop install --codex --hooks`) writes them anyway. `tabstop status` then says it could not check. For the first and last, `tabstop status` and `tabstop install` name the file and the fix, and `tabstop status` also says when a project that is on has no hooks at all, for example after the plugin was removed, and names `tabstop install FOLDER`. For the settings case it names the file and `tabstop uninstall --hooks-only FOLDER`, which shows each Tabstop hook in that folder's `.claude/settings.json` and `.claude/settings.local.json`, asks you to type yes in your terminal, removes only those hooks and keeps Tabstop on for the project, so the plugin's hooks still read it. Do not use plain `tabstop uninstall FOLDER` for this, because it also turns the project off. If you remove the plugin, run `tabstop install FOLDER` again. With the plugin off, it writes the settings hooks. For Codex, `tabstop install --codex` does the same with `codex plugin list --json`.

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

Or run `tabstop install --codex`, which reads your Codex sessions and, when the Codex plugin is off, writes the three hooks to `hooks.json` in your Codex home. Either way, open Codex and run `/hooks` to review and trust the hooks. Codex skips an untrusted hook, and `codex exec` does so silently unless it is run with `--dangerously-bypass-hook-trust`. Run `tabstop install --codex` too if you want Codex sessions read, since the plugin alone only gives the hooks. Then run `tabstop install FOLDER` for each project. When the Tabstop plugin is on for a tool, `tabstop install` writes no hooks for that tool. When Tabstop cannot ask whether the plugin is on, it writes no hooks and says why. `tabstop install --hooks FOLDER` and `tabstop install --codex --hooks` write the hooks without asking. For Codex that means `tabstop install --codex` writes no hooks to `hooks.json` while the plugin is on, so only the plugin's run. Add the plugin after an install and run `tabstop install --codex` again to take them out.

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
