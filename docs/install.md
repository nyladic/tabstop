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

## Command not found

Run `uv tool update-shell` or `pipx ensurepath`, whichever installed Tabstop, and open a new terminal.

## Turn it off and remove it

1. `tabstop uninstall FOLDER` turns Tabstop off for one project, and your notes stay. Put your project folder where FOLDER is.
2. `uv tool uninstall tabstop` or `pipx uninstall tabstop` removes the program.
3. [Turn it off and uninstall](reference.md#turn-it-off-and-uninstall) has the steps that remove everything, your notes included.

## Update

Run `tabstop update`. It runs `uv tool upgrade tabstop` or `pipx upgrade tabstop`, whichever installed this copy, and prints what changed. If it cannot tell which, it prints both commands and changes nothing. Your package manager downloads, and Tabstop makes no network call itself.
