"""Magic-byte detection and corrupt-file behaviour."""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

import pytest

from metaforge.core.errors import (
    CorruptFileError,
    FileMissingError,
    PasswordRequiredError,
    UnsupportedFormatError,
)
from metaforge.core.registry import detect_handler


def test_pdf_detected_by_magic_not_extension(sample_pdf: Path, tmp_path: Path) -> None:
    disguised = tmp_path / "disguised.dat"
    shutil.copy2(sample_pdf, disguised)
    assert detect_handler(disguised).handler_id == "pdf"


def test_docx_detected_by_zip_contents(sample_docx: Path, tmp_path: Path) -> None:
    disguised = tmp_path / "disguised.zip"
    shutil.copy2(sample_docx, disguised)
    assert detect_handler(disguised).handler_id == "docx"


def test_python_detected_by_shebang_without_extension(tmp_path: Path) -> None:
    script = tmp_path / "tool"
    script.write_text("#!/usr/bin/env python3\nprint('hi')\n")
    assert detect_handler(script).handler_id == "py"


def test_python_detected_by_extension(tmp_path: Path) -> None:
    script = tmp_path / "plain.py"
    script.write_text("x = 1\n")
    assert detect_handler(script).handler_id == "py"


def test_missing_file() -> None:
    with pytest.raises(FileMissingError):
        detect_handler("/tmp/definitely-not-here-metaforge.pdf")


def test_unsupported_text_file(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("nothing to see")
    with pytest.raises(UnsupportedFormatError):
        detect_handler(path)


def test_zip_that_is_not_docx(tmp_path: Path) -> None:
    path = tmp_path / "archive.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("hello.txt", "hi")
    with pytest.raises(UnsupportedFormatError):
        detect_handler(path)


def test_docx_extension_without_document(corrupt_docx: Path) -> None:
    with pytest.raises(CorruptFileError):
        detect_handler(corrupt_docx)


def test_pdf_extension_with_zip_contents(tmp_path: Path) -> None:
    path = tmp_path / "fake.pdf"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("x", "y")
    with pytest.raises(CorruptFileError):
        detect_handler(path)


def test_binary_python(corrupt_py: Path) -> None:
    with pytest.raises(CorruptFileError):
        detect_handler(corrupt_py)


def test_ole_docx_reports_encryption(tmp_path: Path) -> None:
    path = tmp_path / "protected.docx"
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)
    with pytest.raises(PasswordRequiredError):
        detect_handler(path)
