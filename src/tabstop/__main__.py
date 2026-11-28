"""Run Tabstop as `python -m tabstop`, or by this file's path.

An installed hook starts it by path, from any folder.
"""

import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
if sys.path and Path(sys.path[0] or ".").resolve() == PACKAGE:
    sys.path[0] = str(PACKAGE.parent)

from tabstop.hooks.entry import main  # noqa: E402 - after the path is set

if __name__ == "__main__":
    main()
