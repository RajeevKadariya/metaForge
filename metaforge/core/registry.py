"""Handler registry and magic-byte detection.

Extensions are a hint only: a ``.pdf`` that is actually a ZIP is reported as
corrupt rather than being handed to the PDF parser, and a PDF with an unusual
name still opens because the magic bytes win.
"""

from __future__ import annotations

import logging
import zipfile
from pathlib import Path

from .base import Handler
from .docx_handler import DocxHandler
from .errors import (
    CorruptFileError,
    FileMissingError,
    PasswordRequiredError,
    UnsupportedFormatError,
)
from .pdf_handler import PdfHandler
from .py_handler import PyHandler
from .util import read_head

logger = logging.getLogger(__name__)

_HANDLERS: list[Handler] = [PdfHandler(), DocxHandler(), PyHandler()]


def handlers() -> list[Handler]:
    return list(_HANDLERS)


def handler_by_id(handler_id: str) -> Handler | None:
    for handler in _HANDLERS:
        if handler.handler_id == handler_id:
            return handler
    return None


def detect_handler(path: Path) -> Handler:
    """Choose a handler using magic bytes plus (for Python) the extension."""

    path = Path(path)
    if not path.exists():
        raise FileMissingError("file not found", path=path)
    if not path.is_file():
        raise UnsupportedFormatError("not a regular file", path=path)

    try:
        head = read_head(path, 4096)
    except PermissionError as exc:
        raise UnsupportedFormatError(f"cannot read file ({exc})", path=path) from exc

    suffix = path.suffix.lower()

    pdf_magic = head.startswith(b"%PDF-") or b"%PDF-" in head[:1024]
    if pdf_magic:
        return _HANDLERS[0]

    zip_magic = head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06")
    if zip_magic:
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
        except (OSError, zipfile.BadZipFile) as exc:
            if suffix == ".docx":
                raise CorruptFileError(f"invalid DOCX zip container: {exc}", path=path) from exc
            raise CorruptFileError(f"invalid ZIP container: {exc}", path=path) from exc
        if "word/document.xml" in names:
            return _HANDLERS[1]
        if suffix == ".docx":
            raise CorruptFileError("ZIP file has no word/document.xml part", path=path)
        if suffix == ".pdf":
            raise CorruptFileError("file has a .pdf extension but ZIP contents", path=path)
        raise UnsupportedFormatError(
            "ZIP archive is not a Word document (supported: PDF, DOCX, .py)", path=path
        )

    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        if suffix == ".docx":
            raise PasswordRequiredError(
                "this DOCX is encrypted or uses the legacy OLE container; "
                "remove the password in Word first",
                path=path,
            )
        raise UnsupportedFormatError(
            "legacy/encrypted OLE document (only DOCX, PDF and .py are supported)",
            path=path,
        )

    python_shebang = head.startswith(b"#!") and b"python" in head[:200].lower()
    if python_shebang or suffix == ".py":
        if b"\x00" in head:
            raise CorruptFileError("Python source contains NUL bytes (binary file)", path=path)
        return _HANDLERS[2]

    if suffix == ".pdf":
        raise CorruptFileError("missing %PDF- signature", path=path)
    if suffix == ".docx":
        raise CorruptFileError("missing ZIP/DOCX signature", path=path)

    raise UnsupportedFormatError(
        "unsupported format; MetaForge handles PDF, DOCX and Python (.py) files", path=path
    )
