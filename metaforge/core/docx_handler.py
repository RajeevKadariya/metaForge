"""DOCX metadata handler using zipfile + lxml directly.

python-docx does not expose every core/app/custom property (and cannot add or
delete custom properties), so MetaForge edits the OOXML parts itself.  Only
``docProps/*.xml`` (plus content types/relationships when a part is created)
are rewritten; every other archive member is copied byte-for-byte.
"""

from __future__ import annotations

import logging
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lxml import etree

from .base import Handler, WriteOptions
from .errors import CorruptFileError, ValidationError
from .models import (
    GROUP_APPLICATION,
    GROUP_ATTACHMENTS,
    GROUP_COMMENTS,
    GROUP_CUSTOM,
    GROUP_DOCUMENT,
    GROUP_STRUCTURE,
    GROUP_TRACKED,
    FieldType,
    MetadataField,
    MetadataSet,
)
from .validation import normalize_datetime

logger = logging.getLogger(__name__)

CORE_NS = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
DC_NS = "http://purl.org/dc/elements/1.1/"
DCTERMS_NS = "http://purl.org/dc/terms/"
DCMITYPE_NS = "http://purl.org/dc/dcmitype/"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
APP_NS = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
CUSTOM_NS = "http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"
VT_NS = "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CUSTOM_FMTID = "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"

CORE_XML = "docProps/core.xml"
APP_XML = "docProps/app.xml"
CUSTOM_XML = "docProps/custom.xml"
DOCUMENT_XML = "word/document.xml"
COMMENTS_XML = "word/comments.xml"
DOC_RELS = "word/_rels/document.xml.rels"
CONTENT_TYPES = "[Content_Types].xml"
PACKAGE_RELS = "_rels/.rels"

_CORE_NSMAP = {
    "cp": CORE_NS,
    "dc": DC_NS,
    "dcterms": DCTERMS_NS,
    "dcmitype": DCMITYPE_NS,
    "xsi": XSI_NS,
}
_APP_NSMAP = {None: APP_NS, "vt": VT_NS}
_CUSTOM_NSMAP = {None: CUSTOM_NS, "vt": VT_NS}


@dataclass(frozen=True)
class FieldDef:
    local: str
    name: str
    namespace: str
    field_type: FieldType
    editable: bool = True
    note: str | None = None


CORE_FIELDS: tuple[FieldDef, ...] = (
    FieldDef("title", "Title", DC_NS, FieldType.STRING),
    FieldDef("subject", "Subject", DC_NS, FieldType.STRING),
    FieldDef("creator", "Creator", DC_NS, FieldType.STRING),
    FieldDef("keywords", "Keywords", CORE_NS, FieldType.STRING),
    FieldDef("description", "Description", DC_NS, FieldType.STRING),
    FieldDef("lastModifiedBy", "Last modified by", CORE_NS, FieldType.STRING),
    FieldDef("revision", "Revision", CORE_NS, FieldType.INTEGER),
    FieldDef("created", "Created", DCTERMS_NS, FieldType.DATETIME),
    FieldDef("modified", "Modified", DCTERMS_NS, FieldType.DATETIME),
    FieldDef("lastPrinted", "Last printed", CORE_NS, FieldType.DATETIME),
    FieldDef("category", "Category", CORE_NS, FieldType.STRING),
    FieldDef("contentStatus", "Content status", CORE_NS, FieldType.STRING),
    FieldDef("identifier", "Identifier", DC_NS, FieldType.STRING),
    FieldDef("language", "Language", DC_NS, FieldType.STRING),
    FieldDef("version", "Version", CORE_NS, FieldType.STRING),
    FieldDef("coverage", "Coverage", DC_NS, FieldType.STRING),
    FieldDef("rights", "Rights", DC_NS, FieldType.STRING),
    FieldDef("source", "Source", DC_NS, FieldType.STRING),
    FieldDef("relation", "Relation", DC_NS, FieldType.STRING),
)

APP_FIELDS: tuple[FieldDef, ...] = (
    FieldDef("Application", "Application", APP_NS, FieldType.STRING, False,
             "Application that last saved the document (read-only)"),
    FieldDef("AppVersion", "Application version", APP_NS, FieldType.STRING, False),
    FieldDef("Company", "Company", APP_NS, FieldType.STRING),
    FieldDef("Manager", "Manager", APP_NS, FieldType.STRING),
    FieldDef("Template", "Template", APP_NS, FieldType.STRING),
    FieldDef("TotalTime", "Total editing time (minutes)", APP_NS, FieldType.INTEGER),
    FieldDef("Pages", "Pages", APP_NS, FieldType.INTEGER, True,
             "Word recalculates page counts when the document is next saved"),
    FieldDef("Words", "Words", APP_NS, FieldType.INTEGER, True,
             "Word recalculates word counts when the document is next saved"),
    FieldDef("Characters", "Characters", APP_NS, FieldType.INTEGER),
    FieldDef("CharactersWithSpaces", "Characters (with spaces)", APP_NS, FieldType.INTEGER),
    FieldDef("Lines", "Lines", APP_NS, FieldType.INTEGER),
    FieldDef("Paragraphs", "Paragraphs", APP_NS, FieldType.INTEGER),
    FieldDef("DocSecurity", "Document security", APP_NS, FieldType.INTEGER),
    FieldDef("ScaleCrop", "Scale crop", APP_NS, FieldType.BOOLEAN),
    FieldDef("LinksUpToDate", "Links up to date", APP_NS, FieldType.BOOLEAN),
    FieldDef("SharedDoc", "Shared document", APP_NS, FieldType.BOOLEAN),
    FieldDef("HyperlinksChanged", "Hyperlinks changed", APP_NS, FieldType.BOOLEAN),
    FieldDef("HyperlinkBase", "Hyperlink base", APP_NS, FieldType.STRING),
)

_CORE_BY_LOCAL = {item.local.casefold(): item for item in CORE_FIELDS}
_APP_BY_LOCAL = {item.local.casefold(): item for item in APP_FIELDS}

_VT_INT = {"i1", "i2", "i4", "i8", "int", "uint", "ui1", "ui2", "ui4", "ui8"}
_VT_FLOAT = {"r4", "r8", "decimal"}
_VT_DATETIME = {"filetime", "date"}
_VT_STRING = {"lpwstr", "lpstr", "bstr", "cy"}

_TRACKED_NAMES = {
    "ins": "Insertion",
    "del": "Deletion",
    "moveFrom": "Move from",
    "moveTo": "Move to",
    "rPrChange": "Run formatting change",
    "pPrChange": "Paragraph formatting change",
    "tblPrChange": "Table formatting change",
    "trPrChange": "Table row change",
    "tcPrChange": "Table cell change",
    "sectPrChange": "Section change",
    "numberingChange": "Numbering change",
    "cellIns": "Table cell insertion",
    "cellDel": "Table cell deletion",
    "cellMerge": "Table cell merge",
}


class DocxHandler(Handler):
    """Read/write OOXML package metadata, comments and tracked-change info."""

    handler_id = "docx"
    display_name = "Word document (DOCX)"
    extensions = (".docx",)
    can_add_fields = True

    @classmethod
    def sniff(cls, path: Path, head: bytes) -> bool:
        if not (head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06")):
            return False
        try:
            with zipfile.ZipFile(path) as archive:
                return "word/document.xml" in archive.namelist()
        except (OSError, zipfile.BadZipFile):
            return False

    # ------------------------------------------------------------------ reading
    def read(self, path: Path, *, password: str | None = None) -> MetadataSet:
        path = Path(path)
        meta = MetadataSet(path=path, handler_id=self.handler_id)
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
                if DOCUMENT_XML not in names:
                    raise CorruptFileError("not a Word document: word/document.xml missing", path=path)
                core_bytes = self._read_part(archive, CORE_XML)
                app_bytes = self._read_part(archive, APP_XML)
                custom_bytes = self._read_part(archive, CUSTOM_XML)
                document_bytes = self._read_part(archive, DOCUMENT_XML)
                comments_bytes = self._read_part(archive, COMMENTS_XML)
                rels_bytes = self._read_part(archive, DOC_RELS)
                embedded = [
                    (info.filename, info.file_size)
                    for info in archive.infolist()
                    if info.filename.startswith("word/embeddings/") and not info.is_dir()
                ]
        except zipfile.BadZipFile as exc:
            raise CorruptFileError(f"invalid DOCX zip: {exc}", path=path) from exc
        except OSError as exc:
            raise CorruptFileError(f"cannot read DOCX: {exc}", path=path) from exc

        if core_bytes is None:
            meta.warnings.append("No docProps/core.xml part; core fields can be added.")
        else:
            self._read_core(core_bytes, meta)
            meta.raw["docProps/core.xml"] = core_bytes.decode("utf-8", errors="replace")
        if app_bytes is None:
            meta.warnings.append("No docProps/app.xml part.")
        else:
            self._read_app(app_bytes, meta)
            meta.raw["docProps/app.xml"] = app_bytes.decode("utf-8", errors="replace")
        if custom_bytes is None:
            meta.extras["has_custom_part"] = False
        else:
            self._read_custom(custom_bytes, meta)
            meta.raw["docProps/custom.xml"] = custom_bytes.decode("utf-8", errors="replace")
            meta.extras["has_custom_part"] = True

        if document_bytes is not None:
            self._read_document_signals(document_bytes, comments_bytes, meta)
        if rels_bytes is not None:
            self._read_relationships(rels_bytes, meta)
        for name, size in embedded:
            meta.add(
                MetadataField(
                    name=f"Embedded: {name}",
                    value=f"{size} bytes",
                    group=GROUP_ATTACHMENTS,
                    editable=False,
                    source="OOXML package",
                    note="Embedded object; preserved unchanged",
                    key=f"docx.embedded.{name}",
                )
            )
        if comments_bytes is not None:
            meta.raw["word/comments.xml"] = comments_bytes.decode("utf-8", errors="replace")
        return meta

    @staticmethod
    def _read_part(archive: zipfile.ZipFile, name: str) -> bytes | None:
        try:
            return archive.read(name)
        except KeyError:
            return None

    def _read_core(self, data: bytes, meta: MetadataSet) -> None:
        root = self._parse_xml(data, "core.xml")
        for definition in CORE_FIELDS:
            element = root.find(f"{{{definition.namespace}}}{definition.local}")
            if element is None or element.text is None:
                continue
            raw = element.text
            value: Any = raw
            ftype = definition.field_type
            note = definition.note
            if ftype is FieldType.DATETIME:
                try:
                    value = normalize_datetime(raw)
                except (TypeError, ValueError):
                    ftype = FieldType.STRING
                    note = f"Unparseable W3CDTF date; raw value: {raw!r}"
            elif ftype is FieldType.INTEGER:
                try:
                    value = int(raw.strip())
                except ValueError:
                    ftype = FieldType.STRING
                    note = "Non-numeric revision value kept as text"
            meta.add(
                MetadataField(
                    name=definition.name,
                    value=value,
                    type=ftype,
                    group=GROUP_DOCUMENT,
                    editable=definition.editable,
                    source="docProps/core.xml",
                    note=note,
                    key=f"core.{definition.local}",
                )
            )

    def _read_app(self, data: bytes, meta: MetadataSet) -> None:
        root = self._parse_xml(data, "app.xml")
        for definition in APP_FIELDS:
            element = root.find(f"{{{APP_NS}}}{definition.local}")
            if element is None or element.text is None:
                continue
            raw = element.text.strip()
            value: Any = raw
            ftype = definition.field_type
            note = definition.note
            try:
                if ftype is FieldType.INTEGER:
                    value = int(raw)
                elif ftype is FieldType.BOOLEAN:
                    value = raw.lower() in {"true", "1", "yes"}
                elif ftype is FieldType.DATETIME:
                    value = normalize_datetime(raw)
            except (TypeError, ValueError):
                ftype = FieldType.STRING
                note = f"Unexpected value {raw!r}; kept as text"
            meta.add(
                MetadataField(
                    name=definition.name,
                    value=value,
                    type=ftype,
                    group=GROUP_APPLICATION,
                    editable=definition.editable,
                    source="docProps/app.xml",
                    note=note,
                    key=f"app.{definition.local}",
                )
            )

    def _read_custom(self, data: bytes, meta: MetadataSet) -> None:
        root = self._parse_xml(data, "custom.xml")
        for prop in root.findall(f"{{{CUSTOM_NS}}}property"):
            name = prop.get("name") or "(unnamed)"
            value_element = self._value_element(prop)
            if value_element is None:
                value: Any = ""
                ftype = FieldType.STRING
                editable = True
                note = "Custom property without a value element"
            else:
                vt_type = etree.QName(value_element).localname
                raw = value_element.text or ""
                editable = True
                note = f"OOXML custom property ({vt_type}), pid={prop.get('pid', '?')}"
                if vt_type in _VT_INT:
                    try:
                        value = int(raw)
                        ftype = FieldType.INTEGER
                    except ValueError:
                        value, ftype, editable = raw, FieldType.STRING, False
                        note += "; value is not a valid integer, kept read-only"
                elif vt_type in _VT_FLOAT:
                    try:
                        value = float(raw)
                        ftype = FieldType.FLOAT
                    except ValueError:
                        value, ftype, editable = raw, FieldType.STRING, False
                        note += "; value is not a valid number, kept read-only"
                elif vt_type == "bool":
                    value = raw.strip().lower() in {"true", "1"}
                    ftype = FieldType.BOOLEAN
                elif vt_type in _VT_DATETIME:
                    try:
                        value = normalize_datetime(raw)
                        ftype = FieldType.DATETIME
                    except (TypeError, ValueError):
                        value, ftype, editable = raw, FieldType.STRING, False
                        note += "; value is not a valid date, kept read-only"
                elif vt_type in _VT_STRING:
                    value, ftype = raw, FieldType.STRING
                else:
                    # vectors/variants are preserved but not editable.
                    value = etree.tostring(value_element, encoding="unicode")
                    ftype, editable = FieldType.STRING, False
                    note += "; vector/variant types are preserved read-only"
            meta.add(
                MetadataField(
                    name=name,
                    value=value,
                    type=ftype,
                    group=GROUP_CUSTOM,
                    editable=editable,
                    source="docProps/custom.xml",
                    note=note,
                    key=f"custom.{name}",
                )
            )

    def _read_document_signals(
        self, document: bytes, comments: bytes | None, meta: MetadataSet
    ) -> None:
        root = self._parse_xml(document, "document.xml")
        revisions: list[MetadataField] = []
        for element in root.iter():
            local = etree.QName(element).localname
            if local not in _TRACKED_NAMES:
                continue
            author = element.get(f"{{{W_NS}}}author", "")
            date = element.get(f"{{{W_NS}}}date", "")
            if not author and not date:
                continue
            text = "".join(
                (child.text or "")
                for child in element.iter()
                if etree.QName(child).localname in {"t", "delText"}
            ).strip()
            text = re.sub(r"\s+", " ", text)
            if len(text) > 160:
                text = text[:157] + "..."
            when = date
            if date:
                try:
                    when = normalize_datetime(date)
                except (TypeError, ValueError):
                    pass
            value = f"{_TRACKED_NAMES[local]} by {author or '(unknown)'}"
            if when:
                value += f" on {when}"
            if text:
                value += f": {text}"
            revisions.append(
                MetadataField(
                    name=f"Revision {len(revisions) + 1}: {_TRACKED_NAMES[local]}",
                    value=value,
                    group=GROUP_TRACKED,
                    editable=False,
                    source="word/document.xml",
                    note="Tracked change; read-only. Use strip with --tracked to accept all.",
                    key=f"tracked.{len(revisions)}",
                )
            )
        for field in revisions:
            meta.add(field)
        if revisions:
            meta.extras["tracked_count"] = len(revisions)
            meta.warnings.append(
                f"{len(revisions)} tracked change(s) present. Metadata-only edits preserve them; "
                "use the strip option to accept/remove them."
            )

        comment_fields = 0
        if comments is not None:
            try:
                comment_root = self._parse_xml(comments, "comments.xml")
            except CorruptFileError:
                comment_root = None
            if comment_root is not None:
                for comment in comment_root.findall(f"{{{W_NS}}}comment"):
                    author = comment.get(f"{{{W_NS}}}author", "")
                    initials = comment.get(f"{{{W_NS}}}initials", "")
                    date = comment.get(f"{{{W_NS}}}date", "")
                    text = "".join(
                        (child.text or "")
                        for child in comment.iter()
                        if etree.QName(child).localname == "t"
                    ).strip()
                    when = date
                    if date:
                        try:
                            when = normalize_datetime(date)
                        except (TypeError, ValueError):
                            pass
                    value = f"by {author or '(unknown)'}"
                    if initials:
                        value += f" ({initials})"
                    if when:
                        value += f" on {when}"
                    if text:
                        value += f": {text[:300]}"
                    meta.add(
                        MetadataField(
                            name=f"Comment {comment.get(f'{{{W_NS}}}id', str(comment_fields + 1))}",
                            value=value,
                            group=GROUP_COMMENTS,
                            editable=False,
                            source="word/comments.xml",
                            note="Word comment; read-only. Use strip with --comments to remove.",
                            key=f"comment.{comment_fields}",
                        )
                    )
                    comment_fields += 1
        if comment_fields:
            meta.extras["comment_count"] = comment_fields
            meta.warnings.append(
                f"{comment_fields} comment(s) present. Authors and dates are shown read-only."
            )

        hidden = sum(
            1
            for element in root.iter()
            if etree.QName(element).localname in {"vanish", "specVanish"}
        )
        meta.add(
            MetadataField(
                name="Hidden text indicator",
                value=("Yes" + f" ({hidden} hidden run/paragraph marker(s))") if hidden else "No",
                group=GROUP_STRUCTURE,
                editable=False,
                source="word/document.xml",
                note="Text with the hidden font attribute may still be searchable or printable",
                key="docx.hidden_text",
            )
        )

    def _read_relationships(self, data: bytes, meta: MetadataSet) -> None:
        root = self._parse_xml(data, "document.xml.rels")
        for index, rel in enumerate(root.findall(f"{{{REL_NS}}}Relationship")):
            if (rel.get("TargetMode") or "").lower() != "external":
                continue
            target = rel.get("Target", "")
            rel_type = (rel.get("Type", "").rsplit("/", 1)[-1]) or "relationship"
            meta.add(
                MetadataField(
                    name=f"Linked: {rel_type}",
                    value=target,
                    group=GROUP_ATTACHMENTS,
                    editable=False,
                    source="word/_rels/document.xml.rels",
                    note="External target referenced by the document; preserved read-only",
                    key=f"docx.link.{index}",
                )
            )

    # ------------------------------------------------------------------ writing
    def write(self, meta: MetadataSet, options: WriteOptions) -> None:
        path = Path(meta.path)
        replacements: dict[str, bytes] = {}
        removals: set[str] = set()

        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
                core_bytes = self._read_part(archive, CORE_XML)
                app_bytes = self._read_part(archive, APP_XML)
                custom_bytes = self._read_part(archive, CUSTOM_XML)
                document_bytes = self._read_part(archive, DOCUMENT_XML)
                rels_bytes = self._read_part(archive, DOC_RELS)
                content_types_bytes = self._read_part(archive, CONTENT_TYPES)
                package_rels_bytes = self._read_part(archive, PACKAGE_RELS)
        except (zipfile.BadZipFile, OSError) as exc:
            raise CorruptFileError(f"cannot reopen DOCX for writing: {exc}", path=path) from exc

        if options.strip:
            core_root = self._new_core_root()
            app_root = self._new_app_root()
            custom_root = self._new_custom_root()
            replacements[CORE_XML] = self._serialize(core_root)
            replacements[APP_XML] = self._serialize(app_root)
            replacements[CUSTOM_XML] = self._serialize(custom_root)
            if custom_bytes is None:
                content_types_bytes, package_rels_bytes = self._ensure_parts(
                    content_types_bytes, package_rels_bytes, core=False, app=False, custom=True
                )
            if app_bytes is None:
                content_types_bytes, package_rels_bytes = self._ensure_parts(
                    content_types_bytes, package_rels_bytes, core=False, app=True, custom=False
                )
            if core_bytes is None:
                content_types_bytes, package_rels_bytes = self._ensure_parts(
                    content_types_bytes, package_rels_bytes, core=True, app=False, custom=False
                )
        else:
            core_root = self._parse_xml(core_bytes, "core.xml") if core_bytes else self._new_core_root()
            app_root = self._parse_xml(app_bytes, "app.xml") if app_bytes else self._new_app_root()
            custom_root = (
                self._parse_xml(custom_bytes, "custom.xml") if custom_bytes else self._new_custom_root()
            )
            self._apply_core(meta, core_root)
            self._apply_app(meta, app_root)
            new_custom = self._apply_custom(meta, custom_root)
            replacements[CORE_XML] = self._serialize(core_root)
            replacements[APP_XML] = self._serialize(app_root)
            replacements[CUSTOM_XML] = self._serialize(custom_root)
            if custom_bytes is None and new_custom:
                content_types_bytes, package_rels_bytes = self._ensure_parts(
                    content_types_bytes, package_rels_bytes, core=False, app=False, custom=True
                )
            if core_bytes is None:
                content_types_bytes, package_rels_bytes = self._ensure_parts(
                    content_types_bytes, package_rels_bytes, core=True, app=False, custom=False
                )
            if app_bytes is None:
                content_types_bytes, package_rels_bytes = self._ensure_parts(
                    content_types_bytes, package_rels_bytes, core=False, app=True, custom=False
                )

        if options.strip_tracked_changes or options.strip_comments:
            if document_bytes is None:
                raise CorruptFileError("word/document.xml missing", path=path)
            document_root = self._parse_xml(document_bytes, "document.xml")
            if options.strip_tracked_changes:
                self._accept_tracked_changes(document_root)
            if options.strip_comments:
                self._remove_comment_references(document_root)
            replacements[DOCUMENT_XML] = self._serialize(document_root)

        if options.strip_comments:
            for name in sorted(names):
                if re.match(r"word/comments[^/]*\.xml$", name):
                    removals.add(name)
            if rels_bytes is not None:
                rels_root = self._parse_xml(rels_bytes, "document.xml.rels")
                self._remove_comment_relationships(rels_root)
                replacements[DOC_RELS] = self._serialize(rels_root)
            if content_types_bytes is not None:
                ct_root = self._parse_xml(content_types_bytes, CONTENT_TYPES)
                self._remove_comment_content_types(ct_root)
                content_types_bytes = self._serialize(ct_root)

        if content_types_bytes is not None:
            replacements[CONTENT_TYPES] = content_types_bytes
        if package_rels_bytes is not None:
            replacements[PACKAGE_RELS] = package_rels_bytes

        try:
            self._rewrite_zip(path, options.output, replacements, removals)
        except (OSError, zipfile.BadZipFile) as exc:
            raise CorruptFileError(f"failed to write DOCX: {exc}", path=path) from exc
        logger.info("wrote DOCX metadata to %s", options.output)

    def _apply_core(self, meta: MetadataSet, root: etree._Element) -> None:
        for field in meta.fields:
            if not field.key.startswith("core."):
                continue
            kind = field.change_kind
            if kind is None:
                continue
            local = field.key[len("core.") :]
            definition = _CORE_BY_LOCAL.get(local.casefold())
            namespace = definition.namespace if definition else DC_NS
            tag = f"{{{namespace}}}{local}"
            existing = root.findall(tag)
            if kind == "delete":
                for element in existing:
                    root.remove(element)
                continue
            element = existing[0] if existing else etree.SubElement(root, tag)
            element.text = self._word_value(field)
            if field.type is FieldType.DATETIME:
                element.set(f"{{{XSI_NS}}}type", "dcterms:W3CDTF")

    def _apply_app(self, meta: MetadataSet, root: etree._Element) -> None:
        for field in meta.fields:
            if not field.key.startswith("app."):
                continue
            kind = field.change_kind
            if kind is None:
                continue
            local = field.key[len("app.") :]
            definition = _APP_BY_LOCAL.get(local.casefold())
            if definition and not definition.editable:
                raise ValidationError(f"{definition.name} is read-only", field=field.name)
            tag = f"{{{APP_NS}}}{local}"
            existing = root.findall(tag)
            if kind == "delete":
                for element in existing:
                    root.remove(element)
                continue
            element = existing[0] if existing else etree.SubElement(root, tag)
            element.text = self._word_value(field)

    def _apply_custom(self, meta: MetadataSet, root: etree._Element) -> bool:
        """Apply custom-property edits; return True if new properties were added."""

        properties = {
            prop.get("name"): prop
            for prop in root.findall(f"{{{CUSTOM_NS}}}property")
            if prop.get("name") is not None
        }
        pids = []
        for prop in properties.values():
            try:
                pids.append(int(prop.get("pid", "0")))
            except ValueError:
                continue
        next_pid = max(pids, default=1) + 1
        added = False

        for field in meta.fields:
            if not field.key.startswith("custom."):
                continue
            kind = field.change_kind
            if kind is None:
                continue
            name = field.key[len("custom.") :]
            prop = properties.get(name)
            if kind == "delete":
                if prop is not None:
                    root.remove(prop)
                continue
            if prop is None:
                prop = etree.SubElement(root, f"{{{CUSTOM_NS}}}property")
                prop.set("fmtid", CUSTOM_FMTID)
                prop.set("pid", str(next_pid))
                prop.set("name", name)
                next_pid += 1
                properties[name] = prop
                added = True
            for old in list(prop):
                prop.remove(old)
            value_element = etree.SubElement(prop, self._vt_tag(field.type))
            value_element.text = self._custom_value(field)
        return added

    def _accept_tracked_changes(self, root: etree._Element) -> None:
        """Accept all revisions: keep insertions, drop deletions and change records."""

        for element in list(root.iter()):
            local = etree.QName(element).localname
            parent = element.getparent()
            if parent is None:
                continue
            if local in {"ins", "moveTo"}:
                index = parent.index(element)
                parent.remove(element)
                for child in list(element):
                    parent.insert(index, child)
                    index += 1
            elif local in {"del", "moveFrom"}:
                parent.remove(element)
            elif local.endswith("PrChange") or local in {
                "cellIns",
                "cellDel",
                "cellMerge",
                "numberingChange",
            }:
                parent.remove(element)

    def _remove_comment_references(self, root: etree._Element) -> None:
        for element in list(root.iter()):
            local = etree.QName(element).localname
            if local in {"commentRangeStart", "commentRangeEnd", "commentReference"}:
                parent = element.getparent()
                if parent is not None:
                    parent.remove(element)

    @staticmethod
    def _remove_comment_relationships(root: etree._Element) -> None:
        for rel in list(root.findall(f"{{{REL_NS}}}Relationship")):
            rel_type = rel.get("Type", "")
            if rel_type.rsplit("/", 1)[-1].startswith("comments"):
                root.remove(rel)

    @staticmethod
    def _remove_comment_content_types(root: etree._Element) -> None:
        for override in list(root.findall(f"{{{CT_NS}}}Override")):
            part = override.get("PartName", "")
            if part.startswith("/word/comments") and part.endswith(".xml"):
                root.remove(override)

    # ------------------------------------------------------------ XML plumbing
    @staticmethod
    def _parse_xml(data: bytes | None, label: str) -> etree._Element:
        if data is None:
            raise CorruptFileError(f"missing {label}")
        parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
        try:
            return etree.fromstring(data, parser=parser)
        except etree.XMLSyntaxError as exc:
            raise CorruptFileError(f"invalid XML in {label}: {exc}") from exc

    @staticmethod
    def _serialize(root: etree._Element) -> bytes:
        return etree.tostring(
            root, xml_declaration=True, encoding="UTF-8", standalone=True
        )

    @staticmethod
    def _new_core_root() -> etree._Element:
        return etree.Element(f"{{{CORE_NS}}}coreProperties", nsmap=_CORE_NSMAP)

    @staticmethod
    def _new_app_root() -> etree._Element:
        return etree.Element(f"{{{APP_NS}}}Properties", nsmap=_APP_NSMAP)

    @staticmethod
    def _new_custom_root() -> etree._Element:
        return etree.Element(f"{{{CUSTOM_NS}}}Properties", nsmap=_CUSTOM_NSMAP)

    @staticmethod
    def _value_element(prop: etree._Element) -> etree._Element | None:
        for child in prop:
            return child
        return None

    @staticmethod
    def _word_value(field: MetadataField) -> str:
        if field.type is FieldType.DATETIME:
            return normalize_datetime(field.value)
        if field.type is FieldType.INTEGER:
            return str(int(field.value))
        if field.type is FieldType.BOOLEAN:
            return "true" if str(field.value).lower() in {"true", "1", "yes"} else "false"
        return "" if field.value is None else str(field.value)

    @staticmethod
    def _vt_tag(ftype: FieldType) -> str:
        mapping = {
            FieldType.INTEGER: "i4",
            FieldType.FLOAT: "r8",
            FieldType.BOOLEAN: "bool",
            FieldType.DATETIME: "filetime",
        }
        return f"{{{VT_NS}}}{mapping.get(ftype, 'lpwstr')}"

    @staticmethod
    def _custom_value(field: MetadataField) -> str:
        if field.type is FieldType.BOOLEAN:
            return "true" if str(field.value).lower() in {"true", "1", "yes"} else "false"
        if field.type is FieldType.DATETIME:
            return normalize_datetime(field.value)
        return "" if field.value is None else str(field.value)

    # -------------------------------------------------------- package plumbing
    def _ensure_parts(
        self,
        content_types: bytes | None,
        package_rels: bytes | None,
        *,
        core: bool,
        app: bool,
        custom: bool,
    ) -> tuple[bytes | None, bytes | None]:
        ct_root = (
            self._parse_xml(content_types, CONTENT_TYPES)
            if content_types
            else etree.Element(f"{{{CT_NS}}}Types", nsmap={None: CT_NS})
        )
        rel_root = (
            self._parse_xml(package_rels, PACKAGE_RELS)
            if package_rels
            else etree.Element(f"{{{REL_NS}}}Relationships", nsmap={None: REL_NS})
        )
        overrides = {
            item.get("PartName")
            for item in ct_root.findall(f"{{{CT_NS}}}Override")
        }
        targets = {
            item.get("Target") for item in rel_root.findall(f"{{{REL_NS}}}Relationship")
        }
        definitions = []
        if core:
            definitions.append(
                (
                    "/docProps/core.xml",
                    "application/vnd.openxmlformats-package.core-properties+xml",
                    "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties",
                    "docProps/core.xml",
                )
            )
        if app:
            definitions.append(
                (
                    "/docProps/app.xml",
                    "application/vnd.openxmlformats-officedocument.extended-properties+xml",
                    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties",
                    "docProps/app.xml",
                )
            )
        if custom:
            definitions.append(
                (
                    "/docProps/custom.xml",
                    "application/vnd.openxmlformats-officedocument.custom-properties+xml",
                    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties",
                    "docProps/custom.xml",
                )
            )
        for part_name, content_type, rel_type, target in definitions:
            if part_name not in overrides:
                override = etree.SubElement(ct_root, f"{{{CT_NS}}}Override")
                override.set("PartName", part_name)
                override.set("ContentType", content_type)
            if target not in targets:
                rel = etree.SubElement(rel_root, f"{{{REL_NS}}}Relationship")
                rel.set("Id", f"rIdMetaForge{len(rel_root)}")
                rel.set("Type", rel_type)
                rel.set("Target", target)
        return self._serialize(ct_root), self._serialize(rel_root)

    @staticmethod
    def _rewrite_zip(
        source: Path,
        output: Path,
        replacements: dict[str, bytes],
        removals: set[str],
    ) -> None:
        with zipfile.ZipFile(source) as zin, zipfile.ZipFile(
            output, "w", compression=zipfile.ZIP_DEFLATED
        ) as zout:
            zout.comment = zin.comment
            existing = set(zin.namelist())
            for item in zin.infolist():
                if item.filename in removals:
                    continue
                if item.filename in replacements:
                    data = replacements[item.filename]
                else:
                    data = zin.read(item.filename)
                info = zipfile.ZipInfo(item.filename, date_time=item.date_time)
                info.compress_type = item.compress_type
                info.external_attr = item.external_attr
                info.internal_attr = item.internal_attr
                info.create_system = item.create_system
                zout.writestr(info, data)
            for name, data in replacements.items():
                if name not in existing:
                    zout.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)

    # ---------------------------------------------------------------- add/strip
    def add_field(
        self,
        meta: MetadataSet,
        name: str,
        value: Any,
        field_type: FieldType | None = None,
    ) -> MetadataField:
        raw_name = name.strip()
        if not raw_name:
            raise ValidationError("field name cannot be empty")

        # Allow "core.title" / "app.Company" spellings when importing JSON.
        if raw_name.casefold().startswith(("core.", "app.")):
            prefix, _, local = raw_name.partition(".")
            if prefix.casefold() == "core" and local.casefold() in _CORE_BY_LOCAL:
                definition = _CORE_BY_LOCAL[local.casefold()]
                key = f"core.{definition.local}"
                group = GROUP_DOCUMENT
                ftype = definition.field_type
            elif prefix.casefold() == "app" and local.casefold() in _APP_BY_LOCAL:
                definition = _APP_BY_LOCAL[local.casefold()]
                if not definition.editable:
                    raise ValidationError(f"{definition.name} is read-only")
                key = f"app.{definition.local}"
                group = GROUP_APPLICATION
                ftype = definition.field_type
            else:
                raise ValidationError(f"unknown DOCX property {raw_name!r}")
            if meta.get(key):
                raise ValidationError(f"field {key} already exists")
            field = MetadataField(
                name=definition.name,
                value=value,
                type=ftype,
                group=group,
                editable=True,
                source="docProps/core.xml" if group == GROUP_DOCUMENT else "docProps/app.xml",
                note="Created by MetaForge",
                key=key,
                is_new=True,
            )
            field.original = None
            meta.add(field)
            return field

        core_match = _CORE_BY_LOCAL.get(raw_name.casefold())
        if core_match is not None:
            return self._add_meta_field(meta, core_match, value, field_type, GROUP_DOCUMENT,
                                        "docProps/core.xml")

        app_match = _APP_BY_LOCAL.get(raw_name.casefold())
        if app_match is not None:
            if not app_match.editable:
                raise ValidationError(f"{app_match.name} is read-only", field=app_match.name)
            return self._add_meta_field(meta, app_match, value, field_type, GROUP_APPLICATION,
                                        "docProps/app.xml")

        if meta.get(f"custom.{raw_name}"):
            raise ValidationError(f"custom property {raw_name!r} already exists")
        field = MetadataField(
            name=raw_name,
            value=value,
            type=field_type or FieldType.STRING,
            group=GROUP_CUSTOM,
            editable=True,
            source="docProps/custom.xml",
            note="New custom document property",
            key=f"custom.{raw_name}",
            is_new=True,
        )
        field.original = None
        meta.add(field)
        return field

    def _add_meta_field(
        self,
        meta: MetadataSet,
        definition: FieldDef,
        value: Any,
        field_type: FieldType | None,
        group: str,
        source: str,
    ) -> MetadataField:
        key = f"{'core' if group == GROUP_DOCUMENT else 'app'}.{definition.local}"
        if meta.get(key):
            raise ValidationError(f"field {key} already exists")
        field = MetadataField(
            name=definition.name,
            value=value,
            type=field_type or definition.field_type,
            group=group,
            editable=True,
            source=source,
            note="Created by MetaForge",
            key=key,
            is_new=True,
        )
        field.original = None
        meta.add(field)
        return field

    def strip_check(
        self,
        meta: MetadataSet,
        *,
        tracked: bool = False,
        comments: bool = False,
    ) -> list[str]:
        remaining = [
            field.name
            for field in meta.fields
            if field.key.startswith(("core.", "app.", "custom."))
            and field.key not in {"app.Application", "app.AppVersion"}
        ]
        if tracked:
            remaining.extend(field.name for field in meta.fields if field.group == GROUP_TRACKED)
        if comments:
            remaining.extend(field.name for field in meta.fields if field.group == GROUP_COMMENTS)
        return remaining
