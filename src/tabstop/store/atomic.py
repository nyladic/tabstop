"""Replace a file in one step."""

import contextlib
import os
import tempfile
from pathlib import Path


def write_private(path: Path, text: str | bytes, mode: int = 0o600) -> None:
    """Replace a file in one step, readable by this account only until it is whole.

    The temporary file is new, with a name nobody can predict, so a symlink planted at that name
    is never written through.
    """
    descriptor, name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tabstop-tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "wb" if isinstance(text, bytes) else "w") as file:
            file.write(text)
            if hasattr(os, "fchmod"):  # Windows has none
                os.fchmod(file.fileno(), mode)
        os.replace(name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise
