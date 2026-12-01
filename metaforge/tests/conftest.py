"""Generated fixtures shared by the test suite.

Every fixture is built at test time, so the repository contains no opaque
binary samples and the tests prove MetaForge handles files produced by real
libraries (python-docx, pikepdf, lxml).
"""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pikepdf
import pytest
from lxml import etree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CUSTOM_NS = "http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"
APP_NS = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
VT_NS = "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"
CORE_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
DC_NS = "http://purl.org/dc/elements/1.1/"
DCTERMS_NS = "http://purl.org/dc/terms/"


def _add_pdf_text(pdf: pikepdf.Pdf, text: str, *, page_size=(612, 792)):
    page = pdf.add_blank_page(page_size=page_size)
    font = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name.Font,
            Subtype=pikepdf.Name.Type1,
            BaseFont=pikepdf.Name.Helvetica,
        )
    )
    page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    page.Contents = pdf.make_stream(
        f"BT /F1 24 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1")
    )
    return page


def build_pdf(path: Path, *, encrypt: bool = False) -> Path:
    """Create a feature-rich PDF: Info, XMP, pages, annotation, attachment..."""

    pdf = pikepdf.new()
    page = _add_pdf_text(pdf, "Hello MetaForge")
    _add_pdf_text(pdf, "Second page text", page_size=(320, 480))

    with pdf.open_metadata() as xmp:
        xmp["dc:title"] = "Sample PDF Title"
        xmp["dc:creator"] = ["Alice Example"]
        xmp["dc:subject"] = ["metadata", "testing"]
        xmp["pdf:Keywords"] = "metaforge, sample"
        xmp["xmp:CreatorTool"] = "MetaForge test suite"
        xmp["xmp:CreateDate"] = "2024-01-01T10:00:00Z"

    # Set Info last: pikepdf's update_docinfo can otherwise drop unmapped keys.
    pdf.docinfo["/Title"] = "Sample PDF Title"
    pdf.docinfo["/Author"] = "Alice Example"
    pdf.docinfo["/Subject"] = "Metadata testing"
    pdf.docinfo["/Keywords"] = "metaforge, sample"
    pdf.docinfo["/Creator"] = "pytest"
    pdf.docinfo["/Producer"] = "MetaForge test suite"
    pdf.docinfo["/CreationDate"] = "D:20240101100000Z"
    pdf.docinfo["/ModDate"] = "D:20240102100000Z"
    pdf.docinfo["/CustomKey"] = "custom value"

    annot = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name.Annot,
            Subtype=pikepdf.Name.Text,
            Rect=[72, 600, 92, 620],
            Contents=pikepdf.String("Review note"),
            T=pikepdf.String("Bob Reviewer"),
            M=pikepdf.String("D:20240103120000Z"),
        )
    )
    page.obj["/Annots"] = [annot]

    attachment = path.parent / "attachment-source.txt"
    attachment.write_text("attachment payload", encoding="utf-8")
    pdf.attachments["notes.txt"] = pikepdf.AttachedFileSpec.from_filepath(
        pdf, str(attachment)
    )

    with pdf.open_outline() as outline:
        outline.root.append(pikepdf.OutlineItem("Chapter 1", 0))

    field = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name.Annot,
            Subtype=pikepdf.Name.Widget,
            T=pikepdf.String("FullName"),
            FT=pikepdf.Name.Tx,
            V=pikepdf.String("Ada Lovelace"),
            Rect=[72, 500, 250, 520],
        )
    )
    pdf.Root["/AcroForm"] = pikepdf.Dictionary(Fields=[field])

    pdf.trailer["/ID"] = pikepdf.Array(
        [pikepdf.String("0123456789abcdef"), pikepdf.String("fedcba9876543210")]
    )
    if encrypt:
        pdf.save(
            path,
            encryption=pikepdf.Encryption(user="user", owner="owner", R=6),
        )
    else:
        pdf.save(path)
    return path


def build_docx(path: Path) -> Path:
    """Create a DOCX with core/app/custom props, comments and tracked changes."""

    import docx as python_docx

    document = python_docx.Document()
    document.add_paragraph("Hello DOCX body")
    document.add_paragraph("Second paragraph stays intact")
    document.core_properties.title = "Old DOCX Title"
    document.core_properties.author = "Alice Example"
    document.core_properties.subject = "Metadata testing"
    document.core_properties.keywords = "docx, metadata"
    document.core_properties.category = "Tests"
    document.core_properties.last_modified_by = "Alice"
    document.core_properties.revision = 3
    document.save(path)

    with zipfile.ZipFile(path) as archive:
        parts = {item.filename: archive.read(item.filename) for item in archive.infolist()}

    # app.xml: Company, Manager and a couple of stats.
    app_root = etree.fromstring(parts["docProps/app.xml"])
    for tag, text in (
        ("Company", "Acme Corp"),
        ("Manager", "Grace Hopper"),
        ("Pages", "1"),
        ("Words", "9"),
    ):
        element = app_root.find(f"{{{APP_NS}}}{tag}")
        if element is None:
            element = etree.SubElement(app_root, f"{{{APP_NS}}}{tag}")
        element.text = text
    parts["docProps/app.xml"] = _serialize(app_root)

    # core.xml: lastPrinted and contentStatus.
    core_root = etree.fromstring(parts["docProps/core.xml"])
    last_printed = etree.SubElement(core_root, f"{{{CORE_NS}}}lastPrinted")
    last_printed.text = "2024-01-05T09:00:00Z"
    status = etree.SubElement(core_root, f"{{{CORE_NS}}}contentStatus")
    status.text = "Draft"
    parts["docProps/core.xml"] = _serialize(core_root)

    # custom.xml with three different vt types.
    custom_root = etree.Element(f"{{{CUSTOM_NS}}}Properties", nsmap={None: CUSTOM_NS, "vt": VT_NS})
    _custom_prop(custom_root, "Client", "lpwstr", "Beta Ltd", 2)
    _custom_prop(custom_root, "ReviewCount", "i4", "7", 3)
    _custom_prop(custom_root, "Approved", "bool", "true", 4)
    _custom_prop(custom_root, "DueDate", "filetime", "2024-06-01T00:00:00Z", 5)
    parts["docProps/custom.xml"] = _serialize(custom_root)

    # Mark custom part in [Content_Types].xml and package relationships.
    ct_root = etree.fromstring(parts["[Content_Types].xml"])
    override = etree.SubElement(ct_root, f"{{{CT_NS}}}Override")
    override.set("PartName", "/docProps/custom.xml")
    override.set(
        "ContentType",
        "application/vnd.openxmlformats-officedocument.custom-properties+xml",
    )
    parts["[Content_Types].xml"] = _serialize(ct_root)
    package_rels = etree.fromstring(parts["_rels/.rels"])
    relationship = etree.SubElement(package_rels, f"{{{REL_NS}}}Relationship")
    relationship.set("Id", "rIdCustom")
    relationship.set(
        "Type",
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties",
    )
    relationship.set("Target", "docProps/custom.xml")
    parts["_rels/.rels"] = _serialize(package_rels)

    # Document body: tracked insertion/deletion, hidden run, comment reference.
    document_root = etree.fromstring(parts["word/document.xml"])
    body = document_root.find(f"{{{W_NS}}}body")
    paragraph = body.find(f"{{{W_NS}}}p")
    insertion = etree.SubElement(paragraph, f"{{{W_NS}}}ins")
    insertion.set(f"{{{W_NS}}}id", "1")
    insertion.set(f"{{{W_NS}}}author", "Alice")
    insertion.set(f"{{{W_NS}}}date", "2024-01-01T10:00:00Z")
    run = etree.SubElement(insertion, f"{{{W_NS}}}r")
    etree.SubElement(run, f"{{{W_NS}}}t").text = " inserted"

    deletion = etree.SubElement(paragraph, f"{{{W_NS}}}del")
    deletion.set(f"{{{W_NS}}}id", "2")
    deletion.set(f"{{{W_NS}}}author", "Bob")
    deletion.set(f"{{{W_NS}}}date", "2024-01-02T10:00:00Z")
    run = etree.SubElement(deletion, f"{{{W_NS}}}r")
    etree.SubElement(run, f"{{{W_NS}}}delText").text = " deleted"

    run = etree.SubElement(paragraph, f"{{{W_NS}}}r")
    run_props = etree.SubElement(run, f"{{{W_NS}}}rPr")
    etree.SubElement(run_props, f"{{{W_NS}}}vanish")
    etree.SubElement(run, f"{{{W_NS}}}t").text = " hidden"

    start = etree.SubElement(paragraph, f"{{{W_NS}}}commentRangeStart")
    start.set(f"{{{W_NS}}}id", "0")
    run = etree.SubElement(paragraph, f"{{{W_NS}}}r")
    reference = etree.SubElement(run, f"{{{W_NS}}}commentReference")
    reference.set(f"{{{W_NS}}}id", "0")
    end = etree.SubElement(paragraph, f"{{{W_NS}}}commentRangeEnd")
    end.set(f"{{{W_NS}}}id", "0")
    parts["word/document.xml"] = _serialize(document_root)

    comments = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:comments xmlns:w="{W_NS}">'
        f'<w:comment w:id="0" w:author="Carol" w:date="2024-02-01T09:00:00Z" '
        f'w:initials="C"><w:p><w:r><w:t>Please revise</w:t></w:r></w:p></w:comment>'
        f"</w:comments>"
    ).encode("utf-8")
    parts["word/comments.xml"] = comments

    ct_root = etree.fromstring(parts["[Content_Types].xml"])
    override = etree.SubElement(ct_root, f"{{{CT_NS}}}Override")
    override.set("PartName", "/word/comments.xml")
    override.set(
        "ContentType",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml",
    )
    parts["[Content_Types].xml"] = _serialize(ct_root)

    rels = etree.fromstring(parts["word/_rels/document.xml.rels"])
    relationship = etree.SubElement(rels, f"{{{REL_NS}}}Relationship")
    relationship.set("Id", "rIdComments")
    relationship.set(
        "Type",
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments",
    )
    relationship.set("Target", "comments.xml")
    external = etree.SubElement(rels, f"{{{REL_NS}}}Relationship")
    external.set("Id", "rIdExternal")
    external.set(
        "Type",
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject",
    )
    external.set("Target", "/home/alice/shared/chart.xlsx")
    external.set("TargetMode", "External")
    parts["word/_rels/document.xml.rels"] = _serialize(rels)

    parts["word/embeddings/oleObject1.bin"] = b"\xd0\xcf\x11\xe0" + b"embedded-object" * 4

    temp = path.with_suffix(".tmp.docx")
    with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    temp.replace(path)
    return path


def _custom_prop(root, name: str, vt: str, value: str, pid: int) -> None:
    prop = etree.SubElement(root, f"{{{CUSTOM_NS}}}property")
    prop.set("fmtid", "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}")
    prop.set("pid", str(pid))
    prop.set("name", name)
    etree.SubElement(prop, f"{{{VT_NS}}}{vt}").text = value


def _serialize(root) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


@pytest.fixture
def sample_pdf(tmp_path: Path) -> Path:
    return build_pdf(tmp_path / "sample.pdf")


@pytest.fixture
def encrypted_pdf(tmp_path: Path) -> Path:
    return build_pdf(tmp_path / "encrypted.pdf", encrypt=True)


@pytest.fixture
def sample_docx(tmp_path: Path) -> Path:
    return build_docx(tmp_path / "sample.docx")


@pytest.fixture
def sample_py(tmp_path: Path) -> Path:
    path = tmp_path / "module.py"
    path.write_text(
        '#!/usr/bin/env python3\n'
        "# -*- coding: utf-8 -*-\n"
        '"""Old module docstring.\n\n'
        'It has two paragraphs."""\n'
        "# Author: Alice\n"
        "# Created: 2024-01-01\n"
        "# License: MIT\n"
        "\n"
        "import os\n"
        "import sys\n"
        "from pathlib import Path\n"
        "\n"
        '__author__ = "Alice"\n'
        '__version__ = "1.2.3"\n'
        '__license__ = "MIT"\n'
        "\n"
        "\n"
        "def greet(name: str) -> str:\n"
        '    """Return a greeting."""\n'
        '    return f"Hello {name}"\n'
        "\n"
        "\n"
        "class Greeter:\n"
        "    def run(self) -> str:\n"
        '        return greet("world")\n',
        encoding="utf-8",
    )
    return path


@pytest.fixture
def latin1_py(tmp_path: Path) -> Path:
    path = tmp_path / "legacy.py"
    path.write_bytes(
        b"# -*- coding: latin-1 -*-\n"
        b"# Author: Ren\xe9\n"
        b'__author__ = "Ren\xe9"\n'
        b"__version__ = 1\n"
        b"\n"
        b"def hello():\n"
        b'    return "caf\xe9"\n'
    )
    return path


@pytest.fixture
def corrupt_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "corrupt.pdf"
    path.write_bytes(b"%PDF-1.4\nthis is not a pdf\n%%EOF\n")
    return path


@pytest.fixture
def corrupt_docx(tmp_path: Path) -> Path:
    path = tmp_path / "corrupt.docx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("hello.txt", "not a word document")
    return path


@pytest.fixture
def corrupt_py(tmp_path: Path) -> Path:
    path = tmp_path / "binary.py"
    path.write_bytes(b"\x00\x01\x02binary\x00data")
    return path


@pytest.fixture
def read_only_pdf(tmp_path: Path) -> Path:
    path = build_pdf(tmp_path / "readonly.pdf")
    os.chmod(path, 0o444)
    return path
