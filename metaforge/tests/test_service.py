"""Service behaviour: staging, undo, backups, atomic saves, JSON transfer."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from metaforge.core.errors import (
    FileMissingError,
    UsageError,
    ValidationError,
    WriteError,
)
from metaforge.core.service import MetaForgeService, SaveOptions


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_nothing_touches_disk_until_save(sample_pdf: Path) -> None:
    before = file_hash(sample_pdf)
    service = MetaForgeService()
    session = service.load(sample_pdf)
    session.set_field("info.Title", "Staged")
    session.set_field("fs.permissions", "600")
    session.delete_field("info.Author")
    assert session.is_dirty()
    assert file_hash(sample_pdf) == before
    assert os.stat(sample_pdf).st_mode & 0o777 == 0o644


def test_undo_redo_and_revert(sample_pdf: Path) -> None:
    session = MetaForgeService().load(sample_pdf)
    assert not session.can_undo and not session.can_redo
    assert not session.is_dirty()

    session.set_field("info.Title", "One")
    session.set_field("info.Title", "Two")
    assert session.find("info.Title").value == "Two"
    assert session.undo() and session.find("info.Title").value == "One"
    assert session.undo() and session.find("info.Title").value == "Sample PDF Title"
    assert not session.undo()
    assert session.can_redo
    assert session.redo() and session.find("info.Title").value == "One"
    assert session.redo() and session.find("info.Title").value == "Two"

    session.revert()
    assert session.find("info.Title").value == "Sample PDF Title"
    assert not session.is_dirty()
    assert not session.can_redo


def test_strip_can_be_undone(sample_pdf: Path) -> None:
    session = MetaForgeService().load(sample_pdf)
    session.strip_all(tracked_changes=True, comments=True)
    assert session.strip_requested
    assert session.strip_tracked_changes
    assert session.strip_comments
    session.undo()
    assert not session.strip_requested
    assert not session.strip_tracked_changes
    assert not session.strip_comments


def test_add_field_via_set_and_undo(sample_pdf: Path) -> None:
    session = MetaForgeService().load(sample_pdf)
    field = session.set_field("Department", "Research")
    assert field.is_new and field.key == "info.Department"
    assert session.undo()
    assert session.find("info.Department") is None
    assert session.redo()
    assert session.find("info.Department") is not None


def test_add_xattr_field(sample_pdf: Path) -> None:
    try:
        os.getxattr(sample_pdf, b"user.metaforge")
    except OSError:
        pass
    session = MetaForgeService().load(sample_pdf)
    field = session.add_field("user.metaforge.test", "hello")
    assert field.group == "Extended attributes"
    result = MetaForgeService().save(session, SaveOptions(backup=False))
    if not result.verification.ok:
        pytest.skip("user xattrs not supported on this filesystem")
    assert os.getxattr(sample_pdf, b"user.metaforge.test") == b"hello"


def test_no_change_save_is_a_noop(sample_pdf: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_pdf)
    before = file_hash(sample_pdf)
    result = service.save(session)
    assert result.changes == []
    assert result.backup is None
    assert file_hash(sample_pdf) == before
    assert any("no changes" in warning for warning in result.warnings)


def test_backup_contains_original_bytes(sample_pdf: Path) -> None:
    original = sample_pdf.read_bytes()
    service = MetaForgeService()
    session = service.load(sample_pdf)
    session.set_field("info.Title", "Backed up")
    result = service.save(session)
    assert result.backup is not None and result.backup.exists()
    assert result.backup.read_bytes() == original
    assert result.verification.ok
    assert service.load(result.backup).find("info.Title").value == "Sample PDF Title"


def test_atomic_failure_leaves_target_and_cleans_temp(
    sample_pdf: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = MetaForgeService()
    session = service.load(sample_pdf)
    session.set_field("info.Title", "Will fail")
    original = sample_pdf.read_bytes()

    def boom(*_args, **_kwargs):
        raise WriteError("simulated writer failure", path=sample_pdf)

    monkeypatch.setattr(session.handler, "write", boom)
    with pytest.raises(WriteError):
        service.save(session, SaveOptions(backup=False))
    assert sample_pdf.read_bytes() == original
    leftovers = [p.name for p in sample_pdf.parent.iterdir() if ".metaforge-" in p.name]
    assert leftovers == []


def test_save_result_lists_changes(sample_pdf: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_pdf)
    session.set_field("info.Title", "Changed")
    session.delete_field("info.Author")
    session.add_field("NewKey", "value")
    result = service.save(session, SaveOptions(backup=False))
    kinds = {(change.kind, change.key) for change in result.changes}
    assert ("update", "info.Title") in kinds
    assert ("delete", "info.Author") in kinds
    assert ("add", "info.NewKey") in kinds
    assert result.verification.ok


def test_copy_mode_requires_output(sample_pdf: Path) -> None:
    with pytest.raises(UsageError):
        SaveOptions(mode="copy")
    service = MetaForgeService()
    session = service.load(sample_pdf)
    session.set_field("info.Title", "x")
    with pytest.raises(UsageError):
        service.save(session, SaveOptions(mode="copy", output=sample_pdf))


def test_missing_file() -> None:
    with pytest.raises(FileMissingError):
        MetaForgeService().load("/tmp/no-such-metaforge-file.pdf")


def test_symlink_target_is_refused(sample_pdf: Path, tmp_path: Path) -> None:
    link = tmp_path / "link.pdf"
    link.symlink_to(sample_pdf)
    service = MetaForgeService()
    session = service.load(link)
    session.set_field("info.Title", "Through link")
    with pytest.raises(WriteError):
        service.save(session, SaveOptions(backup=False))


def test_json_export_and_import(sample_pdf: Path, tmp_path: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_pdf)
    session.set_field("info.Title", "Export me")
    session.add_field("ExportKey", "exported")
    session.delete_field("info.Author")
    export_path = tmp_path / "meta.json"
    service.export_json(session, export_path)
    data = json.loads(export_path.read_text(encoding="utf-8"))
    assert data["format"] == "metaforge-1"
    exported = {(f["key"], f["value"]) for f in data["fields"]}
    assert ("info.Title", "Export me") in exported

    # Import into a fresh session and stage the same changes.
    other = service.load(sample_pdf)
    report = service.import_json(other, export_path)
    assert report.applied >= 3
    assert other.find("info.Title").value == "Export me"
    assert other.find("info.ExportKey") is not None
    assert other.find("info.Author").deleted

    result = service.save(other, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches


def test_json_import_is_all_or_nothing(sample_pdf: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_pdf)
    payload = {
        "fields": [
            {"key": "info.Title", "type": "string", "value": "Changed"},
            {"key": "info.Author", "type": "not-a-type", "value": "Bob"},
        ]
    }
    with pytest.raises(ValidationError):
        service.import_json(session, payload)
    assert session.find("info.Title").value == "Sample PDF Title"
    assert not session.is_dirty()


def test_json_import_skips_read_only_and_missing(sample_docx: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_docx)
    report = service.import_json(
        session,
        {
            "fields": [
                {"key": "docx.hidden_text", "type": "string", "value": "No"},
                {
                    "key": "fs.nonexistent",
                    "name": "Nope",
                    "group": "Filesystem",
                    "type": "string",
                    "value": "x",
                },
            ]
        },
    )
    assert report.skipped >= 2
    assert not any("hidden_text" in change.key for change in session.changes())


def test_password_prompt_helper(sample_pdf: Path) -> None:
    service = MetaForgeService()
    assert service.check_password_required(sample_pdf) is False
    assert service.default_backup_path(sample_pdf).name == sample_pdf.name + ".bak"


def test_import_json_bad_payload(sample_pdf: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_pdf)
    with pytest.raises(ValidationError):
        service.import_json(session, {"nope": []})
    with pytest.raises(ValidationError):
        service.import_json(session, "[not a list]")
