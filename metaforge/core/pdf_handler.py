"""PDF metadata handler built on pikepdf, with pypdf as a cross-check reader.

pikepdf (qpdf) is authoritative for reading and writing because it preserves
the object graph, streams and page content.  pypdf is used only to
cross-check the classic Info dictionary and to make inconsistencies visible.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Iterable

import pikepdf

from .base import Handler, WriteOptions
from .errors import (
    CorruptFileError,
    MetaForgeError,
    PasswordRequiredError,
    ValidationError,
    WrongPasswordError,
)
from .models import (
    GROUP_ANNOTATIONS,
    GROUP_ATTACHMENTS,
    GROUP_BOOKMARKS,
    GROUP_CUSTOM,
    GROUP_DOCUMENT,
    GROUP_FORM,
    GROUP_FONTS,
    GROUP_PAGES,
    GROUP_STRUCTURE,
    GROUP_XMP,
    FieldType,
    MetadataField,
    MetadataSet,
)
from .validation import normalize_datetime, parse_iso_datetime
from . import util

logger = logging.getLogger(__name__)

try:  # pikepdf exposes namespace tables; fall back to the common prefixes.
    from pikepdf.models.metadata import PdfMetadata

    _NS = dict(PdfMetadata.NS)
    _REVERSE_NS = dict(PdfMetadata.REVERSE_NS)
except Exception:  # pragma: no cover - only older/newer pikepdf builds
    _NS = {"dc": "http://purl.org/dc/elements/1.1/", "xmp": "http://ns.adobe.com/xap/1.0/"}
    _REVERSE_NS = {uri: prefix for prefix, uri in _NS.items()}

_INFO_ORDER = [
    "Title",
    "Author",
    "Subject",
    "Keywords",
    "Creator",
    "Producer",
    "CreationDate",
    "ModDate",
    "Trapped",
]
_DATE_INFO_KEYS = {"CreationDate", "ModDate"}
_DATE_XMP_LOCALS = {
    "createdate",
    "modifydate",
    "metadatadate",
    "date",
    "datecreated",
    "datemodified",
}
_PDF_DATE_RE = re.compile(
    r"^\s*D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?"
    r"(?:(Z)|([+-])(\d{2})'?(\d{2})?'?)?"
)


class PdfHandler(Handler):
    """Read and write PDF Info, XMP, trailer IDs and structural metadata."""

    handler_id = "pdf"
    display_name = "PDF"
    extensions = (".pdf",)
    can_add_fields = True
    parsed_pdf_date = False

    @classmethod
    def sniff(cls, path: Path, head: bytes) -> bool:
        return head.startswith(b"%PDF-") or b"%PDF-" in head[:1024]

    # ------------------------------------------------------------------ reading
    def read(self, path: Path, *, password: str | None = None) -> MetadataSet:
        path = Path(path)
        meta = MetadataSet(path=path, handler_id=self.handler_id)
        try:
            pdf = pikepdf.open(path, password=password or "")
        except pikepdf.PasswordError as exc:
            if password:
                raise WrongPasswordError("incorrect PDF password", path=path) from exc
            raise PasswordRequiredError("PDF is encrypted; a password is required", path=path) from exc
        except FileNotFoundError as exc:
            raise CorruptFileError(f"PDF not found: {exc}", path=path) from exc
        except pikepdf.PdfError as exc:
            raise CorruptFileError(f"cannot parse PDF: {exc}", path=path) from exc
        except OSError as exc:
            raise CorruptFileError(f"cannot read PDF: {exc}", path=path) from exc

        try:
            with pdf:
                self._read_info(pdf, meta)
                self._read_xmp(pdf, meta)
                self._read_structure(pdf, meta)
                self._read_fonts(pdf, meta)
                self._read_annotations(pdf, meta)
                self._read_attachments(pdf, meta)
                self._read_bookmarks(pdf, meta)
                self._read_form_fields(pdf, meta)
                self._cross_check_pypdf(path, password, meta)
                if not pdf.is_encrypted:
                    self._cross_check_exiftool(path, meta)
                self._detect_incremental_updates(path, meta)
                self._add_raw_views(pdf, meta)
        except MetaForgeError:
            raise
        except Exception as exc:  # defensive: never crash the GUI on odd PDFs
            logger.exception("unexpected PDF read failure")
            raise CorruptFileError(f"could not read PDF metadata: {exc}", path=path) from exc
        return meta

    def _read_info(self, pdf: pikepdf.Pdf, meta: MetadataSet) -> None:
        try:
            items = list(pdf.docinfo.items())
        except Exception as exc:
            meta.warnings.append(f"Info dictionary unreadable: {exc}")
            return
        info: dict[str, Any] = {}
        for key, value in items:
            name = str(key).lstrip("/")
            info[name] = value

        names = [name for name in _INFO_ORDER if name in info]
        names.extend(sorted(name for name in info if name not in _INFO_ORDER))

        for name in names:
            raw = info[name]
            text = self._stringify(raw)
            key = f"info.{name}"
            group = GROUP_DOCUMENT if name in _INFO_ORDER else GROUP_CUSTOM
            note = None
            if name in _DATE_INFO_KEYS:
                parsed = self._parse_pdf_date(text)
                if parsed:
                    note = f"PDF date: {text}"
                    meta.add(
                        MetadataField(
                            name=name,
                            value=parsed,
                            type=FieldType.DATETIME,
                            group=group,
                            editable=True,
                            source="Info",
                            note=note,
                            key=key,
                        )
                    )
                else:
                    note = f"Unparseable PDF date; raw value: {text!r}"
                    meta.add(
                        MetadataField(
                            name=name,
                            value=text,
                            type=FieldType.STRING,
                            group=group,
                            editable=True,
                            source="Info",
                            note=note,
                            key=key,
                        )
                    )
                continue
            meta.add(
                MetadataField(
                    name=name,
                    value=text,
                    type=FieldType.STRING,
                    group=group,
                    editable=True,
                    source="Info",
                    note=note,
                    key=key,
                )
            )

    def _read_xmp(self, pdf: pikepdf.Pdf, meta: MetadataSet) -> None:
        raw_bytes: bytes | None = None
        try:
            if "/Metadata" in pdf.Root:
                raw_bytes = pdf.Root.Metadata.read_bytes()
        except Exception as exc:
            meta.warnings.append(f"could not read raw XMP stream: {exc}")

        names: dict[str, str] = {}
        try:
            with pdf.open_metadata(
                set_pikepdf_as_editor=False, update_docinfo=False, strict=False
            ) as xmp:
                entries = list(xmp.keys())
                for expanded in entries:
                    uri, local = self._split_qname(expanded)
                    prefix = self._prefix_for(uri, meta)
                    display = f"{prefix}:{local}"
                    key = f"xmp.{display}"
                    try:
                        value = xmp.get(expanded)
                    except Exception:
                        continue
                    if value is None:
                        continue
                    json_value = isinstance(value, (list, dict))
                    if json_value:
                        text_value = json.dumps(value, ensure_ascii=False)
                        note = f"{display} is an XMP array/object; edit as JSON. Namespace: {uri}"
                        ftype = FieldType.STRING
                    else:
                        text_value = str(value)
                        ftype = FieldType.STRING
                        note = f"Namespace: {uri}"
                        if local.casefold() in _DATE_XMP_LOCALS:
                            try:
                                text_value = normalize_datetime(text_value)
                                ftype = FieldType.DATETIME
                            except (TypeError, ValueError):
                                note += " (unparseable date kept as text)"
                    names[key] = expanded
                    meta.add(
                        MetadataField(
                            name=display,
                            value=text_value,
                            type=ftype,
                            group=GROUP_XMP,
                            editable=True,
                            source="XMP",
                            note=note,
                            key=key,
                            json_value=json_value,
                        )
                    )
        except Exception as exc:
            meta.warnings.append(f"XMP packet could not be parsed: {exc}")

        if raw_bytes:
            meta.raw["XMP packet"] = raw_bytes.decode("utf-8", errors="replace")
        meta.extras["xmp_names"] = names

    def _read_structure(self, pdf: pikepdf.Pdf, meta: MetadataSet) -> None:
        meta.extras["is_encrypted"] = bool(pdf.is_encrypted)
        meta.extras["pdf_version"] = str(pdf.pdf_version)
        meta.extras["linearized"] = bool(pdf.is_linearized)
        meta.extras["page_count"] = len(pdf.pages)

        meta.add(
            MetadataField(
                name="PDF version",
                value=str(pdf.pdf_version),
                group=GROUP_STRUCTURE,
                editable=False,
                source="header",
                key="pdf.version",
            )
        )
        meta.add(
            MetadataField(
                name="Page count",
                value=len(pdf.pages),
                type=FieldType.INTEGER,
                group=GROUP_STRUCTURE,
                editable=False,
                source="pages",
                key="pdf.page_count",
            )
        )

        ids = self._trailer_ids(pdf)
        for index, id_hex in enumerate(ids):
            meta.add(
                MetadataField(
                    name=f"Trailer /ID[{index}]",
                    value=id_hex,
                    group=GROUP_STRUCTURE,
                    editable=False,
                    source="trailer",
                    note="Document identifier pair from the PDF trailer",
                    key=f"pdf.id.{index}",
                )
            )

        encrypted = bool(pdf.is_encrypted)
        meta.add(
            MetadataField(
                name="Encrypted",
                value=encrypted,
                type=FieldType.BOOLEAN,
                group=GROUP_STRUCTURE,
                editable=False,
                source="trailer",
                note="Saving preserves encryption; the password is required again on open",
                key="pdf.encrypted",
            )
        )
        if encrypted:
            try:
                enc = pdf.encryption
                meta.add(
                    MetadataField(
                        name="Encryption revision",
                        value=int(enc.R),
                        type=FieldType.INTEGER,
                        group=GROUP_STRUCTURE,
                        editable=False,
                        source="security handler",
                        key="pdf.encryption_r",
                    )
                )
                meta.add(
                    MetadataField(
                        name="Encryption algorithm (V)",
                        value=int(enc.V),
                        type=FieldType.INTEGER,
                        group=GROUP_STRUCTURE,
                        editable=False,
                        source="security handler",
                        key="pdf.encryption_v",
                    )
                )
            except Exception as exc:
                logger.debug("encryption details unavailable: %s", exc)
            meta.warnings.append(
                "PDF is encrypted: MetaForge opens it with the supplied password and "
                "preserves encryption when saving. Some PDF readers may still cache "
                "metadata that was visible before stripping."
            )

        linearized = bool(pdf.is_linearized)
        meta.add(
            MetadataField(
                name="Linearized",
                value=linearized,
                type=FieldType.BOOLEAN,
                group=GROUP_STRUCTURE,
                editable=False,
                source="qpdf",
                note="Fast-web-view linearization is removed by a normal save",
                key="pdf.linearized",
            )
        )
        if linearized:
            meta.warnings.append(
                "PDF is linearized; MetaForge rewrites the file and the result will "
                "no longer be linearized."
            )

        # Page geometry (bounded to keep the table usable on huge documents).
        limit = min(len(pdf.pages), 200)
        for index in range(limit):
            try:
                page = pdf.pages[index]
                box = [float(v) for v in page.mediabox]
                width = abs(box[2] - box[0])
                height = abs(box[3] - box[1])
                rotate = int(page.obj.get("/Rotate", 0))
                value = (
                    f"{width:.1f} x {height:.1f} pt "
                    f"({width * 25.4 / 72:.0f} x {height * 25.4 / 72:.0f} mm)"
                    + (f", rotated {rotate} deg" if rotate else "")
                )
            except Exception:
                value = "unreadable page geometry"
            meta.add(
                MetadataField(
                    name=f"Page {index + 1} size",
                    value=value,
                    group=GROUP_PAGES,
                    editable=False,
                    source="page tree",
                    key=f"pdf.page_size.{index + 1}",
                )
            )
        if len(pdf.pages) > limit:
            meta.warnings.append(
                f"Page geometry shown for the first {limit} of {len(pdf.pages)} pages."
            )

    def _read_fonts(self, pdf: pikepdf.Pdf, meta: MetadataSet) -> None:
        seen: dict[tuple[str, str, bool], int] = {}
        try:
            pages = list(pdf.pages)[:500]
        except Exception:
            return
        for page in pages:
            try:
                resources = page.obj.get("/Resources")
                if resources is None:
                    continue
                font_dict = resources.get("/Font")
                if font_dict is None:
                    continue
                items = font_dict.items()
            except Exception:
                continue
            for _key, font in items:
                try:
                    base = str(font.get("/BaseFont", "(unnamed)")).lstrip("/")
                    subtype = str(font.get("/Subtype", "unknown")).lstrip("/")
                    descriptor = font.get("/FontDescriptor")
                    embedded = False
                    if descriptor is not None:
                        embedded = any(
                            key in descriptor for key in ("/FontFile", "/FontFile2", "/FontFile3")
                        )
                    signature = (base, subtype, embedded)
                    seen[signature] = seen.get(signature, 0) + 1
                except Exception:
                    continue
        index = 0
        for (base, subtype, embedded), count in sorted(seen.items()):
            meta.add(
                MetadataField(
                    name=f"Font: {base}",
                    value=f"{subtype}, {'embedded' if embedded else 'not embedded'}, used {count}x",
                    group=GROUP_FONTS,
                    editable=False,
                    source="page resources",
                    key=f"pdf.font.{index}",
                )
            )
            index += 1

    def _read_annotations(self, pdf: pikepdf.Pdf, meta: MetadataSet) -> None:
        count = 0
        for page_index, page in enumerate(pdf.pages):
            try:
                annots = page.obj.get("/Annots")
                if annots is None:
                    continue
                annots = list(annots)
            except Exception:
                continue
            for annot in annots:
                if count >= 500:
                    meta.warnings.append("Annotation list truncated at 500 entries.")
                    return
                try:
                    subtype = str(annot.get("/Subtype", "Annotation")).lstrip("/")
                    author = self._stringify(annot.get("/T", ""))
                    contents = self._stringify(annot.get("/Contents", ""))
                    modified = self._stringify(annot.get("/M", ""))
                    parsed_modified = self._parse_pdf_date(modified) if modified else None
                    value = f"{subtype} on page {page_index + 1}"
                    extras = []
                    if author:
                        extras.append(f"author={author}")
                    if parsed_modified:
                        extras.append(f"modified={parsed_modified}")
                    if contents:
                        text = contents.replace("\n", " ")
                        extras.append("text=" + (text[:120] + ("..." if len(text) > 120 else "")))
                    if extras:
                        value += "; " + "; ".join(extras)
                    meta.add(
                        MetadataField(
                            name=f"Annotation {count + 1}",
                            value=value,
                            group=GROUP_ANNOTATIONS,
                            editable=False,
                            source="page annotations",
                            key=f"pdf.annot.{count}",
                        )
                    )
                    count += 1
                except Exception:
                    continue

    def _read_attachments(self, pdf: pikepdf.Pdf, meta: MetadataSet) -> None:
        try:
            names = list(pdf.attachments.keys())
        except Exception:
            return
        for index, name in enumerate(names):
            size = "unknown size"
            mime = ""
            try:
                attached = pdf.attachments[name].get_file()
                size = f"{attached.size} bytes"
                mime = attached.mime_type or ""
            except Exception:
                pass
            value = name
            if mime:
                value += f" ({mime}, {size})"
            else:
                value += f" ({size})"
            meta.add(
                MetadataField(
                    name=f"Attachment: {name}",
                    value=value,
                    group=GROUP_ATTACHMENTS,
                    editable=False,
                    source="EmbeddedFiles",
                    note="Attachment contents are preserved by MetaForge; only the listing is shown",
                    key=f"pdf.attachment.{index}",
                )
            )

    def _read_bookmarks(self, pdf: pikepdf.Pdf, meta: MetadataSet) -> None:
        try:
            root_items = list(pdf.open_outline().root)
        except Exception:
            return
        collected: list[tuple[int, str]] = []

        def walk(items: Iterable[Any], depth: int) -> None:
            if len(collected) >= 500:
                return
            for item in items:
                title = str(getattr(item, "title", item))
                collected.append((depth, title))
                children = getattr(item, "children", None)
                if children:
                    walk(list(children), depth + 1)

        walk(root_items, 0)
        for index, (depth, title) in enumerate(collected):
            meta.add(
                MetadataField(
                    name=f"Bookmark {index + 1}",
                    value=("  " * depth) + title,
                    group=GROUP_BOOKMARKS,
                    editable=False,
                    source="outline",
                    key=f"pdf.bookmark.{index}",
                )
            )

    def _read_form_fields(self, pdf: pikepdf.Pdf, meta: MetadataSet) -> None:
        try:
            acroform = pdf.Root.get("/AcroForm")
        except Exception:
            return
        if acroform is None:
            return
        try:
            fields = list(acroform.get("/Fields", []))
        except Exception:
            return
        collected: list[MetadataField] = []

        def walk(nodes: Iterable[Any], prefix: str) -> None:
            if len(collected) >= 500:
                return
            for node in nodes:
                try:
                    name = self._stringify(node.get("/T", ""))
                    full_name = f"{prefix}.{name}" if prefix and name else (name or prefix)
                    field_type = str(node.get("/FT", "")).lstrip("/")
                    value = node.get("/V")
                    if field_type or value is not None:
                        value_text = self._stringify(value) if value is not None else ""
                        collected.append(
                            MetadataField(
                                name=f"Form field: {full_name or '(unnamed)'}",
                                value=f"{field_type or 'field'}"
                                + (f" = {value_text}" if value_text else ""),
                                group=GROUP_FORM,
                                editable=False,
                                source="AcroForm",
                                note="Form values are displayed read-only",
                                key=f"pdf.form.{len(collected)}",
                            )
                        )
                    kids = node.get("/Kids")
                    if kids:
                        walk(list(kids), full_name)
                except Exception:
                    continue

        walk(fields, "")
        for field in collected:
            meta.add(field)

    def _cross_check_pypdf(
        self, path: Path, password: str | None, meta: MetadataSet
    ) -> None:
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(path))
            if reader.is_encrypted:
                if not password:
                    meta.warnings.append(
                        "pypdf cross-check skipped: PDF is encrypted and no password is available"
                    )
                    return
                if not reader.decrypt(password):
                    meta.warnings.append("pypdf cross-check skipped: password rejected")
                    return
            raw = reader.metadata or {}
            simplified = {
                str(key).lstrip("/"): str(value) for key, value in dict(raw).items()
            }
            meta.raw["pypdf Info (JSON)"] = json.dumps(simplified, indent=2, ensure_ascii=False)
            for name in ("Title", "Author", "Subject", "Keywords", "Creator", "Producer"):
                if name not in simplified:
                    continue
                field = meta.get(f"info.{name}")
                if field is None:
                    continue
                if field.value != simplified[name]:
                    meta.warnings.append(
                        f"pypdf reports {name}={simplified[name]!r} but pikepdf reports "
                        f"{field.value!r}; the file may contain duplicate/old values."
                    )
        except Exception as exc:
            logger.debug("pypdf cross-check failed: %s", exc)
            meta.warnings.append(f"pypdf cross-check unavailable: {exc}")

    def _cross_check_exiftool(self, path: Path, meta: MetadataSet) -> None:
        """Optionally compare a few fields with ExifTool.

        ExifTool is not a dependency.  When it is installed it provides an
        independent reader that often exposes leftovers other libraries hide.
        """

        exiftool = shutil.which("exiftool")
        if not exiftool:
            return
        command = [
            exiftool,
            "-json",
            "-Title",
            "-Author",
            "-Subject",
            "-Keywords",
            "-Creator",
            "-Producer",
            str(path),
        ]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("exiftool cross-check failed: %s", exc)
            return
        if completed.returncode != 0 or not completed.stdout.strip():
            return
        try:
            payload = json.loads(completed.stdout)
            data = payload[0] if isinstance(payload, list) else payload
        except (json.JSONDecodeError, IndexError, TypeError) as exc:
            logger.debug("exiftool JSON unusable: %s", exc)
            return
        if not isinstance(data, dict):
            return
        meta.raw["exiftool (JSON)"] = json.dumps(
            {key: value for key, value in data.items() if key != "SourceFile"},
            indent=2,
            ensure_ascii=False,
        )
        for name in ("Title", "Author", "Subject", "Keywords", "Creator", "Producer"):
            reported = data.get(name)
            if reported is None:
                continue
            field = meta.get(f"info.{name}")
            if field is None:
                continue
            if str(field.value).strip() != str(reported).strip():
                meta.warnings.append(
                    f"exiftool reports {name}={reported!r} but pikepdf reports "
                    f"{field.value!r}; the file may contain duplicate/old values."
                )

    def _detect_incremental_updates(self, path: Path, meta: MetadataSet) -> None:
        count = 0
        try:
            with open(path, "rb") as handle:
                tail = b""
                while True:
                    block = handle.read(util.HASH_CHUNK)
                    if not block:
                        break
                    data = tail + block
                    count += data.count(b"%%EOF")
                    tail = data[-4:]
        except OSError:
            return
        if count > 1:
            meta.extras["eof_markers"] = count
            meta.warnings.append(
                f"Detected {count} %%EOF markers: this PDF contains incremental-save "
                "leftovers (old metadata may still be recoverable from the file). "
                "Saving with MetaForge rewrites the complete file and drops them."
            )

    def _add_raw_views(self, pdf: pikepdf.Pdf, meta: MetadataSet) -> None:
        structure = {
            "pdf_version": str(pdf.pdf_version),
            "pages": len(pdf.pages),
            "encrypted": bool(pdf.is_encrypted),
            "linearized": bool(pdf.is_linearized),
            "trailer_ids": self._trailer_ids(pdf),
        }
        meta.raw["Structure (JSON)"] = json.dumps(structure, indent=2)
        info_json = {}
        for field in meta.fields:
            if field.key.startswith("info."):
                info_json[field.key[5:]] = field.value
        if info_json:
            meta.raw["Info dictionary (JSON)"] = json.dumps(
                info_json, indent=2, ensure_ascii=False
            )

    # ------------------------------------------------------------------ writing
    def write(self, meta: MetadataSet, options: WriteOptions) -> None:
        path = Path(meta.path)
        try:
            pdf = pikepdf.open(path, password=options.password or "")
        except pikepdf.PasswordError as exc:
            raise WrongPasswordError("incorrect PDF password while saving", path=path) from exc
        except pikepdf.PdfError as exc:
            raise CorruptFileError(f"cannot reopen PDF for writing: {exc}", path=path) from exc

        try:
            with pdf:
                if options.strip:
                    self._strip(pdf)
                else:
                    self._apply_info(pdf, meta)
                    self._apply_xmp(pdf, meta)
                pdf.save(
                    str(options.output),
                    encryption=True if pdf.is_encrypted else None,
                    linearize=False,
                    # Keep content streams untouched, only the metadata changes.
                    recompress_flate=False,
                    fix_metadata_version=False,
                )
        except MetaForgeError:
            raise
        except pikepdf.PdfError as exc:
            raise CorruptFileError(f"failed to write PDF: {exc}", path=path) from exc
        except OSError as exc:
            raise CorruptFileError(f"failed to write PDF: {exc}", path=path) from exc
        logger.info("wrote PDF metadata to %s", options.output)

    def _apply_info(self, pdf: pikepdf.Pdf, meta: MetadataSet) -> None:
        for field in meta.fields:
            if not field.key.startswith("info."):
                continue
            kind = field.change_kind
            if kind is None:
                continue
            name = field.key[len("info.") :]
            pdf_key = "/" + name.lstrip("/")
            try:
                if kind == "delete":
                    if pdf_key in pdf.docinfo:
                        del pdf.docinfo[pdf_key]
                    continue
                value = field.value
                if field.type is FieldType.DATETIME or name in _DATE_INFO_KEYS:
                    value = self._to_pdf_date(str(field.value))
                pdf.docinfo[pdf_key] = str(value)
            except Exception as exc:
                raise ValidationError(f"could not set Info/{name}: {exc}", field=field.name) from exc

    def _apply_xmp(self, pdf: pikepdf.Pdf, meta: MetadataSet) -> None:
        names: dict[str, str] = meta.extras.get("xmp_names", {})
        edits = [
            field
            for field in meta.fields
            if field.key.startswith("xmp.") and field.change_kind is not None
        ]
        if not edits:
            return
        with pdf.open_metadata(
            set_pikepdf_as_editor=False, update_docinfo=False, strict=False
        ) as xmp:
            for field in edits:
                expanded = names.get(field.key)
                if not expanded:
                    prefix, _, local = field.key[len("xmp.") :].partition(":")
                    uri = _NS.get(prefix)
                    if not uri:
                        raise ValidationError(
                            f"unknown XMP namespace prefix {prefix!r}", field=field.name
                        )
                    expanded = f"{{{uri}}}{local}"
                try:
                    if field.change_kind == "delete":
                        del xmp[expanded]
                    else:
                        value: Any = field.value
                        if field.json_value:
                            value = json.loads(str(field.value))
                        elif field.type is FieldType.BOOLEAN:
                            value = str(field.value).lower() == "true"
                        xmp[expanded] = value
                except KeyError:
                    continue
                except Exception as exc:
                    raise ValidationError(
                        f"could not set XMP property {field.name}: {exc}", field=field.name
                    ) from exc

    def _strip(self, pdf: pikepdf.Pdf) -> None:
        """Remove the Info dictionary and the XMP packet."""

        try:
            for key in list(pdf.docinfo.keys()):
                try:
                    del pdf.docinfo[key]
                except Exception:
                    pass
            if "/Info" in pdf.trailer:
                del pdf.trailer["/Info"]
        except Exception as exc:
            logger.warning("could not remove Info dictionary: %s", exc)
        try:
            if "/Metadata" in pdf.Root:
                del pdf.Root["/Metadata"]
        except Exception as exc:
            logger.warning("could not remove XMP metadata stream: %s", exc)
        # Metadata may also hide in the catalog as a direct metadata object.
        try:
            if "/PieceInfo" in pdf.Root:
                del pdf.Root["/PieceInfo"]
        except Exception:
            pass

    def strip_check(
        self,
        meta: MetadataSet,
        *,
        tracked: bool = False,
        comments: bool = False,
    ) -> list[str]:
        remaining = []
        for field in meta.fields:
            if field.key.startswith(("info.", "xmp.")) and not field.deleted:
                remaining.append(field.name)
        return remaining

    def validate_field(self, field: MetadataField) -> None:
        """Validate a staged XMP value (arrays/objects are edited as JSON)."""

        if field.json_value and not field.deleted and field.value is not None:
            try:
                parsed = json.loads(str(field.value))
            except json.JSONDecodeError as exc:
                raise ValidationError(
                    f"{field.name} must contain valid JSON: {exc}", field=field.name
                ) from exc
            if not isinstance(parsed, (list, dict)):
                raise ValidationError(
                    f"{field.name} must be a JSON array or object", field=field.name
                )

    def add_field(
        self,
        meta: MetadataSet,
        name: str,
        value: Any,
        field_type: FieldType | None = None,
    ) -> MetadataField:
        name = name.strip()
        if not name:
            raise ValidationError("field name cannot be empty")
        if name.startswith("xmp.") or ":" in name:
            raw = name[4:] if name.startswith("xmp.") else name
            prefix, sep, local = raw.partition(":")
            if not sep or not prefix or not local:
                raise ValidationError("XMP fields must be named prefix:local, e.g. pdf:Keywords")
            uri = _NS.get(prefix)
            if not uri:
                raise ValidationError(f"unknown XMP namespace prefix {prefix!r}")
            key = f"xmp.{prefix}:{local}"
            if meta.get(key):
                raise ValidationError(f"field {key} already exists")
            json_value = isinstance(value, (list, dict))
            text = json.dumps(value, ensure_ascii=False) if json_value else str(value)
            field = MetadataField(
                name=f"{prefix}:{local}",
                value=text,
                type=field_type or FieldType.STRING,
                group=GROUP_XMP,
                editable=True,
                source="XMP",
                note=f"New XMP property. Namespace: {uri}",
                key=key,
                is_new=True,
                json_value=json_value,
            )
            field.original = None
            meta.extras.setdefault("xmp_names", {})[key] = f"{{{uri}}}{local}"
            meta.add(field)
            return field

        info_name = name.lstrip("/").replace(" ", "_")
        if not re.match(r"^[A-Za-z0-9_.:-]+$", info_name):
            raise ValidationError(
                "custom Info keys may contain letters, digits, '.', '_', ':' and '-'"
            )
        key = f"info.{info_name}"
        if meta.get(key):
            raise ValidationError(f"field {key} already exists")
        field = MetadataField(
            name=info_name,
            value=str(value),
            type=field_type or FieldType.STRING,
            group=GROUP_CUSTOM,
            editable=True,
            source="Info",
            note="Custom PDF Info dictionary entry",
            key=key,
            is_new=True,
        )
        field.original = None
        meta.add(field)
        return field

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _stringify(value: Any) -> str:
        if value is None:
            return ""
        try:
            if isinstance(value, pikepdf.Object):
                if value.type_code == pikepdf.ObjectType.string:
                    return str(value)
                if value.type_code == pikepdf.ObjectType.name:
                    return str(value).lstrip("/")
        except Exception:
            pass
        return str(value)

    @staticmethod
    def _split_qname(expanded: str) -> tuple[str, str]:
        match = re.match(r"^\{([^}]*)\}(.+)$", expanded)
        if match:
            return match.group(1), match.group(2)
        return "", expanded

    @staticmethod
    def _prefix_for(uri: str, meta: MetadataSet) -> str:
        if uri in _REVERSE_NS:
            return _REVERSE_NS[uri]
        # Stable synthetic prefix for unknown namespaces.
        used = set(meta.extras.setdefault("xmp_prefixes", {}).values())
        for existing_uri, prefix in meta.extras.setdefault("xmp_prefixes", {}).items():
            if existing_uri == uri:
                return prefix
        index = 1
        while f"ns{index}" in used or f"ns{index}" in _NS:
            index += 1
        prefix = f"ns{index}"
        meta.extras["xmp_prefixes"][uri] = prefix
        return prefix

    @staticmethod
    def _trailer_ids(pdf: pikepdf.Pdf) -> list[str]:
        try:
            ids = pdf.trailer.get("/ID")
            if ids is None:
                return []
            return [bytes(item).hex() for item in ids]
        except Exception:
            return []

    @staticmethod
    def _parse_pdf_date(raw: str) -> str | None:
        match = _PDF_DATE_RE.match(raw or "")
        if not match:
            return None
        year, month, day, hour, minute, second = match.group(1, 2, 3, 4, 5, 6)
        if not year:
            return None
        text = (
            f"{int(year):04d}-{int(month or 1):02d}-{int(day or 1):02d}"
            f"T{int(hour or 0):02d}:{int(minute or 0):02d}:{int(second or 0):02d}"
        )
        if match.group(7):  # Z
            text += "+00:00"
        elif match.group(8):
            sign, off_hour, off_minute = match.group(8, 9, 10)
            text += f"{sign}{int(off_hour):02d}:{int(off_minute or 0):02d}"
        try:
            return normalize_datetime(text)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _to_pdf_date(iso: str) -> str:
        dt = parse_iso_datetime(iso).astimezone()  # PDF dates are local wall time
        return dt.strftime("D:%Y%m%d%H%M%S") + (
            dt.strftime("%z")[:3] + "'" + dt.strftime("%z")[3:] + "'"
        )
