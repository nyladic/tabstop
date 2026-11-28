# Security

Please report vulnerabilities privately through GitHub Security Advisories. Open the repository's Security tab and choose "Report a vulnerability". Please do not open a public issue for them.

Tabstop runs on your computer and reads your own session files. Reports about it reading outside the folders you installed it for, or sending anything off the machine beyond what [docs/privacy.md](docs/privacy.md) lists, are the most useful.

## Supported versions

Fixes go into the latest version, 0.3.x. Please check that a problem still happens on it before reporting.

## What happens next

You can expect a first reply within 7 days. Once a fix is ready, it is released and the advisory is published with credit to you, unless you ask to stay anonymous.

## What we defend against

Tabstop is built to keep your session text on your computer, in its data folder, which is `~/.local/share/tabstop` or the folder of the file `TABSTOP_DB` names. It sets its database and the database's `-wal` and `-shm` files to mode 0600, and the default folder to 0700. A folder you pick with `TABSTOP_DB` keeps its own permissions if it already exists. It makes no network calls of its own and calls no model itself. Its hooks add your saved notes and recent messages to the Claude Code session, and that goes wherever Claude Code sends it. See [docs/privacy.md](docs/privacy.md).

It does not defend against.

- another program running as you, or anyone with your account
- a secret you typed or pasted into a session, because messages are stored as typed
- a secret in an unusual form, because Tabstop masks credentials in common pasted shapes and is not a full secret scanner
- personal details in your messages, such as email addresses, because output hides only home folders and account names and text it recognises as a secret, and shows the rest of your messages as written
- a note that is false

A cloned project's files are treated as possibly hostile, so Tabstop never writes its settings through a link that leads outside the project, but it checks those links as they are when it writes, not against a program swapping them at that moment.

Notes written by the AI are shown again to later sessions in the same project, and a note written as `tabstop[name] rule: …` is shown in your installed project of that name. A hostile web page or file that an AI reads could get a fake rule or decision written into a note, and a later session would see it. Tabstop does not check that a note is true. Read rules and decisions with `tabstop status`, and remove one with `tabstop forget <id>`.
