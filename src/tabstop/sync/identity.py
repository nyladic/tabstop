"""A project is the same project on every machine when its git remote is the same after only
trivial changes (see `normalize_remote`). Two different spellings are two projects."""

import re

SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*)://(?:([^@/:]*)@)?([^/:@]+)(?::(\d+))?/(.+)$", re.I)
SCP = re.compile(r"^(?:([^@/:\s]+)@)?([^@/:\s]+):(?!//)([^/\s].*)$")
# the port a scheme means when none is written
DEFAULT_PORTS = {"ssh": "22", "https": "443", "http": "80", "git": "9418"}


def normalize_remote(url: str) -> str:
    """A remote as a key, changed only in trivial ways: the scheme and the host in lower case, a
    trailing slash and `.git` dropped, the scheme's own port dropped. The scheme, the user, any
    other port and the path stay, so `https://h/o/r`, `ssh://git@h/o/r` and `git@h:o/r` are three
    keys: Tabstop never decides that two spellings are one repository. Empty for no remote, a path
    on this machine, or a remote with a password or a user on http or https, which is a
    credential and is never put in a file. An empty key matches nothing, and import then asks for
    `--project NAME`."""
    url = url.strip()
    if url.startswith(("/", ".", "~")):
        return ""
    found = SCHEME.match(url)
    if found:
        scheme, user, host, port, path = found.groups()
        scheme = scheme.lower()
        if user is not None and scheme in ("http", "https"):
            return ""
        authority = host.lower()
        if port and port.lstrip("0") != DEFAULT_PORTS.get(scheme, ""):
            authority += chr(58) + (port.lstrip("0") or "0")
        prefix = f"{scheme}://" + (f"{user}@" if user else "")
    else:
        found = SCP.match(url)
        if not found:
            return ""
        user, host, path = found.groups()
        authority = host.lower()
        prefix = "scp://" + (f"{user}@" if user else "")
    path = path.strip("/")
    while path.endswith(".git") or path.endswith("/"):
        path = path.removesuffix(".git").rstrip("/")
    return f"{prefix}{authority}/{path}" if path else ""


def remote_of(root: str) -> str:
    """The normalized remote of the repository at `root`: origin, else the only remote, else
    empty."""
    from tabstop.core import gitrun

    def get(*args: str) -> str:
        try:
            done = gitrun.run(root, *args, check=False)
        except (OSError, ValueError):
            return ""
        return done.stdout.strip() if done.returncode == 0 else ""

    url = get("remote", "get-url", "origin")
    if not url:
        names = get("remote").split()
        url = get("remote", "get-url", names[0]) if len(names) == 1 else ""
    return normalize_remote(url)
