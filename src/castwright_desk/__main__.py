"""``python -m castwright_desk``: starts the booth (what the installed app runs)."""

import sys

from castwright_booth.app import main

if __name__ == "__main__":
    sys.exit(main())
