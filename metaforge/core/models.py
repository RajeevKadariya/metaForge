"""In-memory metadata model shared by every handler.

A :class:`MetadataSet` is a flat list of :class:`MetadataField` objects grouped
for display.  Each field remembers its original value so the UI can highlight
modifications and the writer can compute a minimal diff.  Deletions are staged
by marking a field ``deleted`` instead of dropping it, which keeps them visible
(and undoable) until the file is saved.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field as dataclass_field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Iterator

GROUP_ORDER = [
    "Document",
    "Application",
    "Custom",
    "Filesystem",
    "XMP",
    "Extended attributes",
    "Structure",
    "Tracked changes",
    "Comments",
    "Annotations",
    "Attachments",
    "Bookmarks",
    "Form fields",
    "Fonts",
    "Pages",
    "Statistics",
]

GROUP_DOCUMENT = "Document"
GROUP_APPLICATION = "Application"
GROUP_CUSTOM = "Custom"
GROUP_FILESYSTEM = "Filesystem"
GROUP_XMP = "XMP"
GROUP_XATTR = "Extended attributes"
GROUP_STRUCTURE = "Structure"
GROUP_TRACKED = "Tracked changes"
GROUP_COMMENTS = "Comments"
GROUP_ANNOTATIONS = "Annotations"
GROUP_ATTACHMENTS = "Attachments"
GROUP_BOOKMARKS = "Bookmarks"
GROUP_FORM = "Form fields"
GROUP_FONTS = "Fonts"
GROUP_PAGES = "Pages"
GROUP_STATISTICS = "Statistics"


class FieldType(StrEnum):
    """Logical type of a metadata value, used for validation and display."""

    STRING = "string"
    INTEGER = "integer"
    FLOAT = "float"
    BOOLEAN = "boolean"
    DATETIME = "datetime"
    OCTAL = "octal"
    BYTES = "bytes"


_UNSET = object()


def _slug(text: str) -> str:
    slug = re.sub(r"[^0-9A-Za-z_.-]+", "_", text.strip()).strip("_")
    return slug or "field"


@dataclass
class MetadataField:
    """One metadata item.

    Attributes:
        name: Human-readable label shown in the GUI/CLI.
        value: Current (possibly staged) value.
        type: Logical type used for validation.
        group: Display group, one of :data:`GROUP_ORDER` by convention.
        editable: Whether MetaForge can write this field back.
        source: Where the value came from (``Info``, ``XMP``, ``stat``, ...).
        note: Optional explanation, also used as a GUI tooltip.
        key: Stable identifier used for lookup and writing (``info.Author``).
        original: Value as read from disk, used for change highlighting.
        is_new: Field added by the user during this session.
        deleted: Field staged for removal.
        json_value: Value is an XMP array/object edited as JSON text.
    """

    name: str
    value: Any
    type: FieldType = FieldType.STRING
    group: str = GROUP_DOCUMENT
    editable: bool = True
    source: str = ""
    note: str | None = None
    key: str = ""
    original: Any = dataclass_field(default=_UNSET, repr=False)
    is_new: bool = False
    deleted: bool = False
    json_value: bool = False

    def __post_init__(self) -> None:
        self.type = FieldType(self.type)
        if not self.key:
            self.key = f"{_slug(self.group).lower()}.{_slug(self.name)}"
        if self.original is _UNSET:
            self.original = copy.deepcopy(self.value)
        if self.deleted:
            self.editable = True

    @property
    def is_modified(self) -> bool:
        """True when the staged value differs from the value on disk."""

        if self.deleted:
            return not self.is_new
        if self.is_new:
            return True
        return self.value != self.original

    @property
    def change_kind(self) -> str | None:
        """Return ``add``, ``update``, ``delete`` or ``None``."""

        if self.deleted and not self.is_new:
            return "delete"
        if self.is_new and not self.deleted:
            return "add"
        if not self.deleted and self.value != self.original:
            return "update"
        return None

    def copy(self) -> "MetadataField":
        """Deep-copy this field (used by undo snapshots)."""

        return copy.deepcopy(self)

    def verify_equal(self, other_value: Any, ftype: FieldType | None = None) -> bool:
        """Compare values tolerantly (used after save).

        Integer-looking strings and timestamps can be represented slightly
        differently by different readers, so normalise before comparing.
        """

        ftype = ftype or self.type
        if ftype is FieldType.INTEGER:
            try:
                return int(str(self.value)) == int(str(other_value))
            except (TypeError, ValueError):
                return False
        if ftype is FieldType.FLOAT:
            try:
                return abs(float(self.value) - float(other_value)) < 1e-9
            except (TypeError, ValueError):
                return False
        if ftype is FieldType.BOOLEAN:
            return str(self.value).lower() == str(other_value).lower()
        if ftype is FieldType.DATETIME:
            from .validation import parse_iso_datetime

            try:
                delta = abs(
                    (parse_iso_datetime(self.value) - parse_iso_datetime(other_value)).total_seconds()
                )
                return delta < 0.001
            except (TypeError, ValueError):
                return False
        if ftype is FieldType.OCTAL:
            from .validation import parse_permissions

            try:
                return parse_permissions(self.value) == parse_permissions(other_value)
            except (TypeError, ValueError):
                return False
        return self.value == other_value


@dataclass
class Change:
    """A staged difference between the working set and the file on disk."""

    key: str
    name: str
    kind: str
    old: Any
    new: Any
    group: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "kind": self.kind,
            "old": _json_safe(self.old),
            "new": _json_safe(self.new),
            "group": self.group,
        }


def _json_safe(value: Any) -> Any:
    if isinstance(value, bytes):
        import base64

        return {"__bytes__": base64.b64encode(value).decode("ascii")}
    if isinstance(value, (datetime,)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return value


@dataclass
class MetadataSet:
    """All metadata read for one file, plus raw views and warnings."""

    path: Path
    handler_id: str
    fields: list[MetadataField] = dataclass_field(default_factory=list)
    raw: dict[str, str] = dataclass_field(default_factory=dict)
    warnings: list[str] = dataclass_field(default_factory=list)
    extras: dict[str, Any] = dataclass_field(default_factory=dict)
    strip_requested: bool = False

    def __post_init__(self) -> None:
        self.path = Path(self.path)

    # ------------------------------------------------------------------ lookup
    def add(self, field: MetadataField) -> MetadataField:
        """Append a field, rejecting duplicate keys."""

        if any(existing.key == field.key for existing in self.fields):
            raise ValueError(f"duplicate metadata key {field.key!r}")
        self.fields.append(field)
        return field

    def get(self, key: str) -> MetadataField | None:
        for item in self.fields:
            if item.key == key:
                return item
        return None

    def find(self, identifier: str) -> MetadataField | None:
        """Find a field by key or display name, case-insensitively.

        Accepts ``Author``, ``info.Author``, ``__author__``, ``dc:creator`` and
        similar user-friendly spellings.  Exact matches win, then normalised
        matches (spaces/underscores/case ignored), then key suffixes.
        """

        ident = identifier.strip()
        if not ident:
            return None
        for item in self.fields:
            if item.key == ident:
                return item
        for item in self.fields:
            if item.name == ident:
                return item
        folded = ident.casefold()
        for item in self.fields:
            if item.name.casefold() == folded or item.key.casefold() == folded:
                return item

        def norm(value: str) -> str:
            return re.sub(r"[^0-9a-z]+", "", value.casefold())

        wanted = norm(ident)
        if not wanted:
            return None
        for item in self.fields:
            if norm(item.name) == wanted or norm(item.key) == wanted:
                return item
        for item in self.fields:
            suffix = item.key.rsplit(".", 1)[-1]
            if norm(suffix) == wanted:
                return item
        # Accept convenient "py.__author__", "py.dunder.__author__",
        # "core.title" and similar names even when the stored key is longer.
        for prefix in ("py.dunder.", "py.", "core.", "app.", "custom.", "info.", "xmp."):
            if ident.startswith(prefix):
                inner = ident[len(prefix) :]
                for item in self.fields:
                    if item.key == inner or item.name.casefold() == inner.casefold():
                        return item
                for item in self.fields:
                    if norm(item.name) == norm(inner) or norm(item.key) == norm(inner):
                        return item
        return None

    def require(self, identifier: str) -> MetadataField:
        found = self.find(identifier)
        if found is None:
            raise KeyError(identifier)
        return found

    def __iter__(self) -> Iterator[MetadataField]:
        return iter(self.fields)

    # ------------------------------------------------------------------ groups
    def groups(self) -> list[str]:
        """Return groups in display order, including only non-empty ones."""

        present = {item.group for item in self.fields}
        ordered = [name for name in GROUP_ORDER if name in present]
        ordered.extend(sorted(present - set(ordered)))
        return ordered

    def by_group(self, group: str) -> list[MetadataField]:
        return [item for item in self.fields if item.group == group]

    def visible_fields(self, *, include_deleted: bool = True) -> list[MetadataField]:
        return [item for item in self.fields if include_deleted or not item.deleted]

    # ------------------------------------------------------------------ edits
    def stage_set(self, identifier: str, value: Any) -> MetadataField:
        """Set a field value after caller-side validation."""

        item = self.require(identifier)
        if not item.editable:
            raise ValueError(f"field {item.name!r} is read-only")
        item.value = value
        item.deleted = False
        return item

    def stage_delete(self, identifier: str) -> MetadataField:
        """Stage a field for deletion (or drop it if it was only just added)."""

        item = self.require(identifier)
        if not item.editable:
            raise ValueError(f"field {item.name!r} is read-only")
        if item.is_new:
            self.fields.remove(item)
        else:
            item.deleted = True
        return item

    def stage_undelete(self, identifier: str) -> MetadataField:
        item = self.require(identifier)
        item.deleted = False
        return item

    # ------------------------------------------------------------------ diff
    def changes(self) -> list[Change]:
        """Return the staged changes relative to the file on disk."""

        result: list[Change] = []
        for item in self.fields:
            kind = item.change_kind
            if kind is None:
                continue
            if kind == "delete":
                new = None
            else:
                new = item.value
            result.append(
                Change(
                    key=item.key,
                    name=item.name,
                    kind=kind,
                    old=item.original,
                    new=new,
                    group=item.group,
                )
            )
        return result

    def is_dirty(self) -> bool:
        return self.strip_requested or bool(self.changes())

    def clone(self) -> "MetadataSet":
        """Deep copy suitable for an undo snapshot."""

        return copy.deepcopy(self)

    # ------------------------------------------------------------- serialisation
    def to_dict(self, *, include_original: bool = True) -> dict[str, Any]:
        fields = []
        for item in self.fields:
            data: dict[str, Any] = {
                "key": item.key,
                "name": item.name,
                "value": _json_safe(item.value),
                "type": item.type.value,
                "group": item.group,
                "editable": item.editable,
                "source": item.source,
                "note": item.note,
                "is_new": item.is_new,
                "deleted": item.deleted,
                "json_value": item.json_value,
            }
            if include_original:
                data["original"] = _json_safe(item.original)
            fields.append(data)
        return {
            "format": "metaforge-1",
            "path": str(self.path),
            "handler": self.handler_id,
            "fields": fields,
            "warnings": list(self.warnings),
            "raw": dict(self.raw),
            "extras": {key: _json_safe(value) for key, value in self.extras.items()},
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, path: Path | None = None) -> "MetadataSet":
        """Create a set from exported JSON (handler id and raw views included)."""

        source_path = Path(data.get("path") or path or ".")
        meta = cls(
            path=path or source_path,
            handler_id=str(data.get("handler", "unknown")),
            warnings=list(data.get("warnings", [])),
            raw=dict(data.get("raw", {})),
            extras=dict(data.get("extras", {})),
        )
        for item in data.get("fields", []):
            ftype = FieldType(item.get("type", "string"))
            field = MetadataField(
                name=str(item.get("name", item.get("key", "field"))),
                value=item.get("value"),
                type=ftype,
                group=str(item.get("group", GROUP_DOCUMENT)),
                editable=bool(item.get("editable", True)),
                source=str(item.get("source", "")),
                note=item.get("note"),
                key=str(item.get("key", "")),
                original=item.get("original", _UNSET),
                is_new=bool(item.get("is_new", False)),
                deleted=bool(item.get("deleted", False)),
                json_value=bool(item.get("json_value", False)),
            )
            meta.add(field)
        return meta


@dataclass
class VerificationReport:
    """Result of re-reading a saved file and comparing written values."""

    checked: int = 0
    mismatches: list[dict[str, Any]] = dataclass_field(default_factory=list)
    ok: bool = True

    def add_mismatch(self, key: str, expected: Any, actual: Any, note: str = "") -> None:
        self.mismatches.append(
            {
                "key": key,
                "expected": _json_safe(expected),
                "actual": _json_safe(actual),
                "note": note,
            }
        )
        self.ok = False

    def summary(self) -> str:
        if self.ok:
            return f"verified {self.checked} field(s); no mismatches"
        return f"{len(self.mismatches)} mismatch(es) after verifying {self.checked} field(s)"
