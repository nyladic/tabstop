"""A scratch folder outside the temporary directories, which Tabstop treats as throwaway.

Tests that need a project to count run in one. It is under the user's cache folder, never inside
the checkout, so a run that is killed before its cleanup leaves nothing in the repository.
"""

import tempfile
import unittest
from pathlib import Path

from tabstop.core.projects import is_throwaway

ROOT = Path(__file__).resolve().parent.parent


def make(prefix: str) -> Path:
    place = Path.home() / ".cache" / "tabstop-tests"
    place.mkdir(parents=True, exist_ok=True)
    if is_throwaway(str(place.resolve())):
        raise unittest.SkipTest("no scratch folder outside the temporary directories")
    return Path(tempfile.mkdtemp(prefix=prefix, dir=place))
