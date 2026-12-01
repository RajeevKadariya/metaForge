"""PDF handler tests: reading, editing, preserving content, encryption."""

from __future__ import annotations

from pathlib import Path

import pikepdf
import pytest
from pypdf import PdfReader

from metaforge.core.errors import (
    CorruptFileError,
    PasswordRequiredError,
    WrongPasswordError,
)
from metaforge.core.models import GROUP_ANNOTATIONS, GROUP_ATTACHMENTS
from metaforge.core.service import MetaForgeService, SaveOptions


def test_read_exposes_every_supported_group(sample_pdf: Path) -> None:
    session = MetaForgeService().load(sample_pdf)
    meta = session.working

    assert session.find("info.Title").value == "Sample PDF Title"
    assert session.find("info.Author").value == "Alice Example"
    assert session.find("info.CreationDate").value == "2024-01-01T10:00:00Z"
    assert session.find("dc:title").value == "Sample PDF Title"
    assert session.find("xmp.dc:creator").value == '["Alice Example"]'
    assert session.find("pdf.page_count").value == 2
    assert session.find("pdf.version").value.startswith("1.")
    assert session.find("pdf.encrypted").value is False
    assert session.find("pdf.linearized").value is False
    assert session.find("pdf.id.0") is not None
    assert session.find("pdf.id.1") is not None

    annotations = meta.by_group(GROUP_ANNOTATIONS)
    assert len(annotations) == 1
    assert "Review note" in annotations[0].value
    attachments = meta.by_group(GROUP_ATTACHMENTS)
    assert len(attachments) == 1
    assert "notes.txt" in attachments[0].value
    assert session.find("pdf.bookmark.0").value == "Chapter 1"
    assert "FullName" in session.find("pdf.form.0").name
    assert any(f.key.startswith("pdf.font.") for f in meta.fields)
    assert any(f.key.startswith("pdf.page_size.") for f in meta.fields)
    assert "XMP packet" in meta.raw
    assert "Info dictionary (JSON)" in meta.raw


def test_edit_metadata_preserves_page_text(sample_pdf: Path) -> None:
    before = PdfReader(str(sample_pdf)).pages[0].extract_text()
    service = MetaForgeService()
    session = service.load(sample_pdf)

    session.set_field("info.Title", "Edited Title")
    session.set_field("info.Author", "Bob")
    session.set_field("info.CreationDate", "2024-03-04T05:06:07Z")
    session.set_field("dc:title", "Edited XMP Title")
    session.set_field("dc:creator", '["Bob", "Carol"]')

    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches
    assert result.reloaded is not None

    after = PdfReader(str(sample_pdf)).pages[0].extract_text()
    assert before == after
    with pikepdf.open(sample_pdf) as pdf:
        assert str(pdf.docinfo["/Title"]) == "Edited Title"
        assert str(pdf.docinfo["/Author"]) == "Bob"
        with pdf.open_metadata() as xmp:
            assert xmp["dc:title"] == "Edited XMP Title"
            assert xmp["dc:creator"] == ["Bob", "Carol"]

    reloaded = service.load(sample_pdf)
    assert reloaded.find("info.Title").value == "Edited Title"
    assert reloaded.find("dc:title").value == "Edited XMP Title"


def test_delete_info_field(sample_pdf: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_pdf)
    session.delete_field("info.Author")
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches
    with pikepdf.open(sample_pdf) as pdf:
        assert "/Author" not in pdf.docinfo
    assert service.load(sample_pdf).find("info.Author") is None


def test_add_custom_info_and_xmp_fields(sample_pdf: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_pdf)
    session.add_field("Department", "Research")
    session.add_field("xmp.dc:description", "A new description")
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches
    with pikepdf.open(sample_pdf) as pdf:
        assert str(pdf.docinfo["/Department"]) == "Research"
        with pdf.open_metadata() as xmp:
            assert xmp["dc:description"] == "A new description"


def test_strip_removes_info_and_xmp_but_keeps_text(sample_pdf: Path) -> None:
    before = PdfReader(str(sample_pdf)).pages[0].extract_text()
    service = MetaForgeService()
    session = service.load(sample_pdf)
    session.strip_all()
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches

    with pikepdf.open(sample_pdf) as pdf:
        assert list(pdf.docinfo.items()) == []
        assert "/Metadata" not in pdf.Root
    assert PdfReader(str(sample_pdf)).pages[0].extract_text() == before
    reloaded = service.load(sample_pdf)
    assert not [f for f in reloaded.working.fields if f.key.startswith(("info.", "xmp."))]


def test_encrypted_pdf_requires_password(encrypted_pdf: Path) -> None:
    service = MetaForgeService()
    assert service.check_password_required(encrypted_pdf)
    with pytest.raises(PasswordRequiredError):
        service.load(encrypted_pdf)

    session = service.load(encrypted_pdf, password="user")
    assert session.find("pdf.encrypted").value is True
    assert session.find("info.Title").value == "Sample PDF Title"

    session.set_field("info.Title", "Encrypted edit")
    result = service.save(session, SaveOptions(password="user", backup=False))
    assert result.verification.ok, result.verification.mismatches

    with pytest.raises(PasswordRequiredError):
        service.load(encrypted_pdf)
    reopened = service.load(encrypted_pdf, password="user")
    assert reopened.find("info.Title").value == "Encrypted edit"
    with pikepdf.open(encrypted_pdf, password="owner") as pdf:
        assert pdf.is_encrypted


def test_wrong_password_is_reported(encrypted_pdf: Path) -> None:
    with pytest.raises((WrongPasswordError, PasswordRequiredError)):
        MetaForgeService().load(encrypted_pdf, password="wrong")


def test_corrupt_pdf(corrupt_pdf: Path) -> None:
    with pytest.raises(CorruptFileError):
        MetaForgeService().load(corrupt_pdf)


def test_save_as_copy_leaves_original_untouched(sample_pdf: Path, tmp_path: Path) -> None:
    original = sample_pdf.read_bytes()
    service = MetaForgeService()
    session = service.load(sample_pdf)
    session.set_field("info.Title", "Copy title")
    output = tmp_path / "copy.pdf"
    result = service.save(
        session, SaveOptions(mode="copy", output=output, backup=False)
    )
    assert result.verification.ok, result.verification.mismatches
    assert sample_pdf.read_bytes() == original
    assert service.load(output).find("info.Title").value == "Copy title"


def test_pdf_without_metadata_can_gain_fields(tmp_path: Path) -> None:
    path = tmp_path / "blank.pdf"
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    pdf.save(path)
    pdf.close()

    service = MetaForgeService()
    session = service.load(path)
    assert not [f for f in session.working.fields if f.key.startswith(("info.", "xmp."))]
    assert session.find("pdf.page_count").value == 1

    session.add_field("Department", "Research")
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches
    reloaded = service.load(path)
    assert reloaded.find("info.Department").value == "Research"

    session = service.load(path)
    session.strip_all()
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches
    assert service.load(path).find("info.Department") is None
