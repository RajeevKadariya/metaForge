"""PyInstaller entry point for the MetaForge GUI bundle."""

from __future__ import annotations

import sys

from metaforge.gui.app import main

if __name__ == "__main__":
    sys.exit(main())
