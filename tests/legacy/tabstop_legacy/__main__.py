"""Run Tabstop as `python -m tabstop`, or by this file's path, which is how an installed hook starts it from any folder."""

import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
if sys.path and Path(sys.path[0] or ".").resolve() == PACKAGE:
    sys.path[0] = str(PACKAGE.parent)

from tabstop_legacy.cli.app import main  # noqa: E402

if __name__ == "__main__":
    main()
