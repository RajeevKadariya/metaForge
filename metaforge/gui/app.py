"""Launch the MetaForge desktop app.

Usage::

    metaforge-gui [FILE]

The application follows the system Qt style and palette, so light and dark
desktop themes work without a separate setting.  Only palette roles are used
for modified/read-only highlighting, which keeps contrast acceptable in both.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .. import __version__
from .main_window import MainWindow

logger = logging.getLogger("metaforge.gui")


def create_application(argv: list[str] | None = None) -> QApplication:
    """Create (or return) the QApplication with MetaForge identity."""

    existing = QApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    app = QApplication(argv if argv is not None else [sys.argv[0]])
    app.setApplicationName("MetaForge")
    app.setApplicationDisplayName("MetaForge")
    app.setOrganizationName("MetaForge")
    app.setDesktopFileName("metaforge")
    # Do not force Fusion or a palette: Qt follows the desktop's light/dark
    # theme and our custom colours come from QPalette roles.
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="metaforge-gui",
        description="View and edit PDF, DOCX, Python and filesystem metadata.",
    )
    parser.add_argument("file", nargs="?", type=Path, help="file to open at startup")
    parser.add_argument("--version", action="version", version=f"MetaForge {__version__}")
    parser.add_argument("-v", "--verbose", action="count", default=0)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose >= 2 else logging.INFO if args.verbose else logging.WARNING,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
    )

    app = create_application([sys.argv[0]])
    window = MainWindow()
    window.show()
    if args.file is not None:
        QTimer.singleShot(0, lambda: window.open_path(args.file))
    return app.exec()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
