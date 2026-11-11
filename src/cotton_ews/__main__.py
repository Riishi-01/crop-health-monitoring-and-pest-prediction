"""`python -m cotton_ews`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main() or 0)
