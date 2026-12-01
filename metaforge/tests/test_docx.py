"""DOCX handler tests: OOXML parts, custom properties, tracked changes."""

from __future__ import annotations

import zipfile
from pathlib import Path

import docx as python_docx
import pytest
from lxml import etree

from metaforge.core.errors import CorruptFileError, ValidationError
from metaforge.core.models import (
    GROUP_COMMENTS,
    GROUP_CUSTOM,
    GROUP_TRACKED,
    FieldType,
)
from metaforge.core.service import MetaForgeService, SaveOptions

CUSTOM_NS = "http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"
VT_NS = "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"


def test_read_exposes_core_app_custom_and_signals(sample_docx: Path) -> None:
    session = MetaForgeService().load(sample_docx)
    meta = session.working

    assert session.find("core.title").value == "Old DOCX Title"
    assert session.find("core.creator").value == "Alice Example"
    assert session.find("core.revision").value == 3
    assert session.find("app.Company").value == "Acme Corp"
    assert session.find("app.Manager").value == "Grace Hopper"

    custom = {f.name: f for f in meta.by_group(GROUP_CUSTOM)}
    assert custom["Client"].value == "Beta Ltd"
    assert custom["ReviewCount"].value == 7
    assert custom["ReviewCount"].type is FieldType.INTEGER
    assert custom["Approved"].value is True
    assert custom["Approved"].type is FieldType.BOOLEAN
    assert custom["DueDate"].value == "2024-06-01T00:00:00Z"
    assert custom["DueDate"].type is FieldType.DATETIME

    assert len(meta.by_group(GROUP_TRACKED)) == 2
    assert len(meta.by_group(GROUP_COMMENTS)) == 1
    assert "Yes" in session.find("docx.hidden_text").value
    assert any(f.key.startswith("docx.link.") for f in meta.fields)
    assert len(meta.by_group("Attachments")) >= 1
    assert any("chart.xlsx" in f.value for f in meta.by_group("Attachments"))
    assert meta.raw["docProps/core.xml"].startswith("<?xml")
    assert meta.raw["docProps/app.xml"].startswith("<?xml")
    assert meta.raw["docProps/custom.xml"].startswith("<?xml")
    assert "Please revise" in meta.raw["word/comments.xml"]


def test_edit_metadata_preserves_document_body(sample_docx: Path) -> None:
    with zipfile.ZipFile(sample_docx) as archive:
        before_document = archive.read("word/document.xml")
        before_styles = archive.read("word/styles.xml")

    service = MetaForgeService()
    session = service.load(sample_docx)
    session.set_field("core.title", "New DOCX Title")
    session.set_field("core.created", "2024-07-08T09:10:11Z")
    session.set_field("app.Company", "New Corp")
    session.set_field("custom.Client", "Gamma Inc")
    session.set_field("custom.ReviewCount", "9")
    session.set_field("custom.Approved", "false")
    session.set_field("custom.DueDate", "2025-01-02T03:04:05Z")

    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches

    with zipfile.ZipFile(sample_docx) as archive:
        assert archive.read("word/document.xml") == before_document
        assert archive.read("word/styles.xml") == before_styles

    reopened = python_docx.Document(str(sample_docx))
    assert reopened.core_properties.title == "New DOCX Title"
    assert [p.text for p in reopened.paragraphs] == [
        "Hello DOCX body hidden",
        "Second paragraph stays intact",
    ]

    reloaded = service.load(sample_docx)
    assert reloaded.find("app.Company").value == "New Corp"
    assert reloaded.find("custom.Client").value == "Gamma Inc"
    assert reloaded.find("custom.ReviewCount").value == 9
    assert reloaded.find("custom.Approved").value is False
    assert reloaded.find("custom.DueDate").value == "2025-01-02T03:04:05Z"


def test_add_and_delete_custom_properties(sample_docx: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_docx)
    session.add_field("Project", "MetaForge")
    session.add_field("Priority", 5, FieldType.INTEGER)
    session.add_field("Flag", True, FieldType.BOOLEAN)
    session.delete_field("custom.Client")
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches

    with zipfile.ZipFile(sample_docx) as archive:
        xml = archive.read("docProps/custom.xml")

    root = etree.fromstring(xml)
    names = [prop.get("name") for prop in root]
    assert "Project" in names and "Priority" in names and "Flag" in names
    assert "Client" not in names
    props = {prop.get("name"): prop for prop in root}
    assert props["Priority"].find(f"{{{VT_NS}}}i4").text == "5"
    assert props["Flag"].find(f"{{{VT_NS}}}bool").text == "true"
    assert props["Project"].find(f"{{{VT_NS}}}lpwstr").text == "MetaForge"
    for prop in root:
        assert prop.get("fmtid") == "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"
        assert prop.get("pid")

    reloaded = service.load(sample_docx)
    assert reloaded.find("custom.Client") is None
    assert reloaded.find("custom.Project").value == "MetaForge"


def test_add_core_and_app_properties(sample_docx: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_docx)
    session.add_field("Rights", "CC-BY-4.0")
    session.add_field("Hyperlink base", "https://example.test/docs/")
    session.add_field("Language", "en-GB")
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches
    reloaded = service.load(sample_docx)
    assert reloaded.find("core.rights").value == "CC-BY-4.0"
    assert reloaded.find("app.HyperlinkBase").value == "https://example.test/docs/"
    assert reloaded.find("core.language").value == "en-GB"


def test_read_only_fields_are_not_editable(sample_docx: Path) -> None:
    session = MetaForgeService().load(sample_docx)
    assert not session.find("docx.hidden_text").editable
    assert not session.working.by_group(GROUP_TRACKED)[0].editable
    assert not session.working.by_group(GROUP_COMMENTS)[0].editable
    with pytest.raises(ValidationError):
        session.set_field("docx.hidden_text", "No")
    with pytest.raises(ValidationError):
        session.delete_field("docx.hidden_text")


def test_strip_metadata_changes_and_comments(sample_docx: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_docx)
    session.strip_all(tracked_changes=True, comments=True)
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches

    with zipfile.ZipFile(sample_docx) as archive:
        names = archive.namelist()
        assert "word/comments.xml" not in names
        document = archive.read("word/document.xml")
        core = archive.read("docProps/core.xml")

    assert b"<w:ins" not in document
    assert b"<w:del" not in document
    assert b"commentReference" not in document
    assert b"Old DOCX Title" not in core

    reopened = python_docx.Document(str(sample_docx))
    texts = [p.text for p in reopened.paragraphs]
    # Insertions are accepted, deletions dropped; no comment markers remain.
    assert texts == ["Hello DOCX body inserted hidden", "Second paragraph stays intact"]

    reloaded = service.load(sample_docx)
    assert reloaded.working.by_group(GROUP_TRACKED) == []
    assert reloaded.working.by_group(GROUP_COMMENTS) == []
    assert not [f for f in reloaded.working.fields if f.group == "Document"]


def test_strip_only_comments_keeps_tracked_changes(sample_docx: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_docx)
    session.strip_all(tracked_changes=False, comments=True)
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches
    reloaded = service.load(sample_docx)
    assert len(reloaded.working.by_group(GROUP_TRACKED)) == 2
    assert reloaded.working.by_group(GROUP_COMMENTS) == []


def test_corrupt_docx(corrupt_docx: Path) -> None:
    with pytest.raises(CorruptFileError):
        MetaForgeService().load(corrupt_docx)


def test_docx_without_properties_can_gain_custom_field(tmp_path: Path) -> None:
    path = tmp_path / "bare.docx"
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.'
        'wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    package_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
        'officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>Hello bare DOCX</w:t></w:r></w:p></w:body>"
        "</w:document>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", package_rels)
        archive.writestr("word/document.xml", document)

    service = MetaForgeService()
    session = service.load(path)
    assert not [
        field
        for field in session.working.fields
        if field.key.startswith(("core.", "app.", "custom."))
    ]
    assert any("No docProps/core.xml" in warning for warning in session.working.warnings)

    session.set_field("Department", "Research")
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches

    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        assert "docProps/core.xml" in names
        assert "docProps/app.xml" in names
        assert "docProps/custom.xml" in names
        assert b"Hello bare DOCX" in archive.read("word/document.xml")
    assert service.load(path).find("custom.Department").value == "Research"
