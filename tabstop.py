"""Start Tabstop from a checkout. Hooks written by an install from a checkout call this file."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from tabstop.hooks.entry import main

if __name__ == "__main__":
    main()
