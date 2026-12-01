"""PyInstaller entry point for the MetaForge CLI bundle."""

from __future__ import annotations

import sys

from metaforge.cli.main import main

if __name__ == "__main__":
    sys.exit(main())
