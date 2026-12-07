"""What a bundle says about where its project came from. The git remote is only a word in a refusal
message: it is never used to choose which project a file goes to."""

import re

CREDENTIAL = re.compile(r"^([a-z][a-z0-9+.-]*://)[^/@]*@", re.I)
MAX_HINT = 200


def remote_hint(root: str) -> str:
    """The origin remote of the repository at `root` (else its only remote) for a message, or empty.
    A user or password in it, a query or a fragment is dropped or refused, so no secret is ever
    written to a file."""
    from tabstop.core import gitrun

    def get(*args: str) -> str:
        try:
            done = gitrun.run(root, *args, check=False)
        except (OSError, ValueError):
            return ""
        return done.stdout.strip() if done.returncode == 0 else ""

    url = get("config", "--get", "remote.origin.url")  # as written, no url.insteadOf
    if not url:
        names = get("remote").split()
        url = get("config", "--get", f"remote.{names[0]}.url") if len(names) == 1 else ""
    if re.search(r"[?#\s]", url) or url.startswith(("/", ".", "~")):
        return ""
    return CREDENTIAL.sub(r"\1", url)[:MAX_HINT]
