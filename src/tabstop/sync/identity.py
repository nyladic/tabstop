"""A project is the same project on every machine when its git remote is the same, whatever its
path or the way the remote is spelled."""

import re

SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*)://(?:[^@/]*@)?([^/:@]+)(?::(\d+))?/(.+)$", re.I)
# the port a scheme means when none is written: a remote on any other port is another server
DEFAULT_PORTS = {"ssh": "22", "https": "443", "http": "80", "git": "9418"}
SCP = re.compile(r"^(?:[^@/:\s]+@)?([^@/:\s]+):(?!//)([^/\s].*)$")


def normalize_remote(url: str) -> str:
    """`host/owner/repo` from a remote URL: the host in lower case, no scheme, user, trailing slash
    or `.git`. A port is kept unless it is the scheme's own (`host:2222/owner/repo`), because two
    ports are two servers and may hold two repositories. Empty for no remote or a path on this
    machine."""
    url = url.strip()
    found = SCHEME.match(url) or (None if url.startswith(("/", ".", "~")) else SCP.match(url))
    if not found:
        return ""
    if found.re is SCHEME:
        scheme, host, port, path = found.groups()
        host = host.lower()
        if port and port.lstrip("0") != DEFAULT_PORTS.get(scheme.lower(), ""):
            host = f"{host}:{port.lstrip('0') or '0'}"
        path = path.strip("/")
    else:
        host, path = found.group(1).lower(), found.group(2).strip("/")
    while path.endswith(".git") or path.endswith("/"):
        path = path.removesuffix(".git").rstrip("/")
    return f"{host}/{path}" if path else ""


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
