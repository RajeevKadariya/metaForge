"""Filesystem metadata: hashing, permissions, times and xattrs."""

from __future__ import annotations

import hashlib
import os
import stat
from datetime import timezone
from pathlib import Path

import pytest

from metaforge.core.errors import PermissionDeniedError
from metaforge.core.service import MetaForgeService, SaveOptions
from metaforge.core.validation import parse_iso_datetime


def test_filesystem_fields(sample_pdf: Path) -> None:
    session = MetaForgeService().load(sample_pdf)
    size = session.find("fs.size")
    assert size is not None and size.value == sample_pdf.stat().st_size
    assert not size.editable
    permissions = session.find("fs.permissions")
    assert permissions is not None and permissions.editable
    assert permissions.value == "644"
    assert "rw-r--r--" in (permissions.note or "")
    assert session.find("fs.sha256").value == hashlib.sha256(
        sample_pdf.read_bytes()
    ).hexdigest()
    assert session.find("fs.mime").value == "application/pdf"
    assert session.find("fs.owner").value.startswith(os.getlogin() if hasattr(os, "getlogin") else "")
    ctime = session.find("fs.ctime")
    assert ctime is not None and not ctime.editable
    assert "cannot be set" in (ctime.note or "")
    assert session.find("fs.atime").editable
    assert session.find("fs.mtime").editable


def test_edit_permissions_and_mtime(sample_pdf: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_pdf)
    session.set_field("fs.permissions", "600")
    session.set_field("fs.mtime", "2020-05-06T07:08:09Z")
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches
    info = os.stat(sample_pdf)
    assert stat.S_IMODE(info.st_mode) == 0o600
    expected = parse_iso_datetime("2020-05-06T07:08:09Z")
    assert abs(info.st_mtime - expected.timestamp()) < 1


def test_xattr_edit_and_delete(sample_pdf: Path) -> None:
    try:
        os.setxattr(sample_pdf, b"user.metaforge", b"one")
    except OSError as exc:
        pytest.skip(f"user xattrs not supported here: {exc}")
    service = MetaForgeService()
    session = service.load(sample_pdf)
    field = session.find("user.metaforge")
    assert field is not None and field.editable
    session.set_field("user.metaforge", "two")
    result = service.save(session)
    assert result.verification.ok, result.verification.mismatches
    assert os.getxattr(sample_pdf, b"user.metaforge") == b"two"

    session = service.load(sample_pdf)
    session.delete_field("user.metaforge")
    result = service.save(session)
    assert result.verification.ok, result.verification.mismatches
    with pytest.raises(OSError):
        os.getxattr(sample_pdf, b"user.metaforge")
    assert service.load(sample_pdf).find("user.metaforge") is None


def test_read_only_file_in_place_fails_but_copy_works(read_only_pdf: Path, tmp_path: Path) -> None:
    service = MetaForgeService()
    session = service.load(read_only_pdf)
    session.set_field("info.Title", "Read-only edit")
    with pytest.raises(PermissionDeniedError):
        service.save(session)
    output = tmp_path / "copy.pdf"
    result = service.save(
        session, SaveOptions(mode="copy", output=output, backup=False)
    )
    assert result.verification.ok, result.verification.mismatches
    assert output.exists()
    assert stat.S_IMODE(os.stat(read_only_pdf).st_mode) == 0o444


def test_backup_files_and_disable(sample_pdf: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_pdf)
    session.set_field("info.Title", "With backup")
    result = service.save(session)
    backup = sample_pdf.with_name(sample_pdf.name + ".bak")
    assert result.backup == backup
    assert backup.exists()
    backup.unlink()

    session = service.load(sample_pdf)
    session.set_field("info.Title", "No backup")
    result = service.save(session, SaveOptions(backup=False))
    assert result.backup is None
    assert not backup.exists()


def test_project_mtime_has_timezone(sample_pdf: Path) -> None:
    session = MetaForgeService().load(sample_pdf)
    value = session.find("fs.mtime").value
    assert parse_iso_datetime(value).tzinfo == timezone.utc
