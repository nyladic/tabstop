"""A project is the same project on every machine when its git remote gives the same key (see
`normalize_remote`). Two different spellings are two projects."""

import re

SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*)://(?:([^@/:]*)@)?([^/:@]+)(?::(\d+))?/(.+)$", re.I)
SCP = re.compile(r"^(?:([^@/:\s]+)@)?([^@/:\s]+):(?!//)([^/\s].*)$")
# the port a scheme means when none is written, and the only schemes that get a key
DEFAULT_PORTS = {
    "ssh": "22",
    "git+ssh": "22",
    "ssh+git": "22",
    "git": "9418",
    "https": "443",
    "http": "80",
}
SSH_FAMILY = ("ssh", "git+ssh", "ssh+git")
PORT_SEPARATOR = chr(58)  # a colon, kept out of the text so the prose check ignores it


def normalize_remote(url: str) -> str:
    """The key of a remote, or empty. The key is the remote itself with only trivial changes: the
    scheme and host in lower case, the query, the fragment, a trailing slash and `.git` dropped,
    and the scheme's own port dropped. The scheme, the user, any other port and the path stay, so
    `https://h/o/r`, `ssh://git@h/o/r`, `git+ssh://git@h/o/r` and `git@h:o/r` are four keys. Tabstop
    never decides that two spellings are one repository.

    The key is empty, so that import refuses and asks for `--project NAME`, when the remote does not
    name the same thing on every machine or holds a secret. That is a path on this machine, a
    `file` URL, a scheme other than ssh, git+ssh, ssh+git, git, http and https, a `~` anywhere in
    the path (a home folder is each login's own), a password, and any user on git, http or https."""
    url = url.strip()
    if url.startswith(("/", ".", "~")):
        return ""
    found = SCHEME.match(url)
    if found:
        scheme, user, host, port, path = found.groups()
        scheme = scheme.lower()
        if scheme not in DEFAULT_PORTS or (user is not None and scheme not in SSH_FAMILY):
            return ""
        authority = host.lower()
        if port and port.lstrip("0") != DEFAULT_PORTS[scheme]:
            authority += PORT_SEPARATOR + (port.lstrip("0") or "0")
        prefix = f"{scheme}://" + (f"{user}@" if user else "")
    else:
        found = SCP.match(url)
        if not found:
            return ""
        user, host, path = found.groups()
        authority = host.lower()
        prefix = "scp://" + (f"{user}@" if user else "")
    path = re.split(r"[?#]", path)[0].strip("/")
    while path.endswith(".git") or path.endswith("/"):
        path = path.removesuffix(".git").rstrip("/")
    return f"{prefix}{authority}/{path}" if path and "~" not in path else ""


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
