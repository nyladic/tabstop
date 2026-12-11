# Tabstop

Press Tab, see where you stopped.

You come back to a project and can't remember where you stopped. Neither can your AI. Tabstop remembers for both of you.

1. **You see it.** Run `tabstop` to see where each project stopped and what needs you.
2. **Your AI knows it.** A new session starts with what was done, what you decided and your rules.
3. **Nothing to write.** Your AI adds the notes as it works, and reading them needs no model call.

It is for developers who use Claude Code and Codex. It is free, open source and in alpha.

```sh
uv tool install tabstop
```

Then turn it on for a project, with your own folder in place of PROJECT-FOLDER, and restart Claude Code.

```sh
tabstop install PROJECT-FOLDER
```

The [README](https://github.com/nyladic/tabstop#readme) has pictures, privacy and limits, and the [reference](https://github.com/nyladic/tabstop/blob/main/docs/reference.md) has every command. Tested on Linux and macOS.
