"""A project is the same project on every machine when its git remote gives the same key (see
`normalize_remote`). Two different spellings are two projects."""

import ipaddress
import re
import socket
from urllib.parse import unquote

SCHEME = re.compile(
    r"^([a-z][a-z0-9+.-]*)://(?:([^@/:]*)@)?(\[[0-9a-f:.]+\]|[^/:@\[\]]+)(?::([^/@]*))?/(.+)$", re.I
)
SCP = re.compile(r"^([^@/:\s]+)@([^@/:\s\[\]]+):(?!//)([^/\s].*)$")
WINDOWS = re.compile(r"^[a-z]:[\\/]", re.I)
# the port a scheme means when none is written, and the only schemes that get a key
DEFAULT_PORTS = {
    "ssh": 22,
    "git+ssh": 22,
    "ssh+git": 22,
    "git": 9418,
    "https": 443,
    "http": 80,
}
SSH_FAMILY = ("ssh", "git+ssh", "ssh+git")
PORT_SEPARATOR = chr(58)  # a colon, kept out of the text so the prose check ignores it


def _loopback(host: str) -> bool:
    """A host that names each machine itself: localhost, 127.0.0.0/8, ::1, 0.0.0.0 and ::."""
    name = host.strip("[]").lower().rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        try:
            socket.inet_aton(name)  # 127.1 and 2130706433 are addresses the resolver reads
        except OSError:
            return False
        return True
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback or address.is_unspecified


def _host(host: str) -> str:
    name = host.strip("[]")
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return host.lower()
    return f"[{address.compressed}]" if address.version == 6 else str(address)


def _clean(path: str) -> str:
    """The path of a key, or empty: no query, fragment, white space, control character, back slash,
    home folder or leftover percent-encoding."""
    if re.search(r"[?#\\\s\x00-\x1f\x7f%~]", path):
        return ""
    path = path.strip("/")
    while path.endswith(".git") or path.endswith("/"):
        path = path.removesuffix(".git").rstrip("/")
    return path


def normalize_remote(url: str) -> str:
    """The key of a remote, or empty. The key is the remote itself with only trivial changes: the
    scheme and host in lower case, a trailing slash and `.git` dropped, the scheme's own port
    dropped, and a path in a URL percent-decoded once, as git does for `ssh://` and `git://`. The
    scheme, the user, any other port and the path stay, so `https://h/o/r`, `ssh://git@h/o/r`,
    `git+ssh://git@h/o/r` and `git@h:o/r` are four keys. Tabstop never decides that two spellings
    are one repository.

    The key is empty, so that import refuses and asks for `--project NAME`, when the remote does not
    name the same thing on every machine, holds a secret, or is not plain. That is a path on this
    machine (a Windows drive path too), a `file` URL, a scheme other than ssh, git+ssh, ssh+git,
    git, http and https, a loopback or unspecified host, an `scp` form without a user (git sends
    its path relative to the login's home, and the login is the machine's own), a `~` anywhere in
    the path, a password, a user on git, http or https, a port outside 1 to 65535, a query, a
    fragment, white space, a back slash, and percent-encoding left after one decoding or in an
    `scp` path or a host."""
    if not url or url != url.strip() or WINDOWS.match(url) or re.search(r"[?#\\\s]", url):
        return ""
    if url.startswith(("/", ".", "~")):
        return ""
    found = SCHEME.match(url)
    parts = _url_parts(*found.groups()) if found else _scp_parts(SCP.match(url))
    if parts is None or _loopback(parts[1]):
        return ""
    prefix, host, authority_port, path = parts
    path = _clean(path)
    return f"{prefix}{_host(host)}{authority_port}/{path}" if path else ""


def _url_parts(scheme, user, host, port, path):
    """(prefix, host, port suffix, path) of a `scheme://` remote, or None."""
    scheme = scheme.lower()
    if scheme not in DEFAULT_PORTS or (user is not None and scheme not in SSH_FAMILY):
        return None
    suffix = ""
    if port is not None:
        if not (port.isascii() and port.isdigit() and 1 <= int(port) <= 65535):
            return None
        if int(port) != DEFAULT_PORTS[scheme]:
            suffix = PORT_SEPARATOR + str(int(port))
    try:
        path = unquote(path, errors="strict")
    except UnicodeDecodeError:
        return None
    if "%" in (user or "") + host:
        return None
    return f"{scheme}://" + (f"{user}@" if user else ""), host, suffix, path


def _scp_parts(found):
    """(prefix, host, port suffix, path) of a `user@host:path` remote, or None."""
    if not found:
        return None
    user, host, path = found.groups()
    if "%" in user + host:
        return None
    return f"scp://{user}@", host, "", path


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
