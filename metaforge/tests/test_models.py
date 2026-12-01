"""Tests for the metadata model and value validation."""

from __future__ import annotations

import json

import pytest

from metaforge.core.errors import ValidationError
from metaforge.core.models import (
    FieldType,
    MetadataField,
    MetadataSet,
    VerificationReport,
)
from metaforge.core.validation import (
    coerce_json_value,
    coerce_value,
    normalize_datetime,
    parse_iso_datetime,
    parse_permissions,
    permission_string,
)


def make_set() -> MetadataSet:
    meta = MetadataSet(path="/tmp/example", handler_id="test")
    meta.add(MetadataField("Title", "Old", key="core.title", group="Document"))
    meta.add(
        MetadataField(
            "Author", "Alice", key="info.Author", group="Document", source="Info"
        )
    )
    return meta


def test_field_change_kinds() -> None:
    field = MetadataField("Title", "Old", key="core.title")
    assert field.change_kind is None
    field.value = "New"
    assert field.is_modified
    assert field.change_kind == "update"
    field.deleted = True
    assert field.change_kind == "delete"
    added = MetadataField("Custom", "x", key="custom.X", is_new=True)
    assert added.change_kind == "add"


def test_find_by_key_name_and_convenience_prefix() -> None:
    meta = make_set()
    assert meta.find("core.title").name == "Title"
    assert meta.find("title").key == "core.title"
    assert meta.find("Author").value == "Alice"
    meta.add(MetadataField("__author__", "Zoe", key="py.dunder.__author__"))
    assert meta.find("__author__").value == "Zoe"
    assert meta.find("py.__author__").value == "Zoe"
    assert meta.find("py.dunder.__author__").value == "Zoe"
    assert meta.find("does-not-exist") is None


def test_stage_set_delete_and_undelete() -> None:
    meta = make_set()
    meta.stage_set("title", "Changed")
    assert meta.is_dirty()
    assert meta.changes()[0].kind == "update"
    meta.stage_delete("Title")
    assert meta.changes()[0].kind == "delete"
    meta.stage_undelete("Title")
    assert meta.changes()[0].kind == "update"
    new = MetadataField("New", 1, key="custom.New", is_new=True, group="Custom")
    meta.add(new)
    meta.stage_delete("custom.New")
    assert meta.get("custom.New") is None


def test_clone_is_independent() -> None:
    meta = make_set()
    clone = meta.clone()
    clone.stage_set("Title", "Clone")
    assert meta.find("Title").value == "Old"
    assert clone.find("Title").value == "Clone"


def test_json_roundtrip(tmp_path) -> None:
    meta = make_set()
    meta.warnings.append("a warning")
    meta.raw["XMP"] = "<x/>"
    meta.stage_set("Title", "New")
    path = tmp_path / "meta.json"
    path.write_text(meta.to_json(), encoding="utf-8")
    data = json.loads(path.read_text())
    assert data["format"] == "metaforge-1"
    restored = MetadataSet.from_dict(data)
    assert restored.find("Title").value == "New"
    assert restored.find("Title").original == "Old"
    assert restored.warnings == ["a warning"]
    assert restored.raw["XMP"] == "<x/>"


def test_datetime_normalisation() -> None:
    assert normalize_datetime("2024-01-01") == "2024-01-01T00:00:00Z"
    assert normalize_datetime("2024-01-01T10:00:00+02:00") == "2024-01-01T08:00:00Z"
    assert normalize_datetime("2024-01-01T10:00:00") == "2024-01-01T10:00:00Z"
    assert normalize_datetime("2024-01-01T10:00:00.123456Z") == (
        "2024-01-01T10:00:00.123456Z"
    )
    assert parse_iso_datetime("2024-01-01T10:00:00Z").tzinfo is not None
    with pytest.raises(ValueError):
        parse_iso_datetime("not a date")


def test_validation_types() -> None:
    assert coerce_value(FieldType.INTEGER, "42") == 42
    assert coerce_value(FieldType.BOOLEAN, "YES") is True
    assert coerce_value(FieldType.BOOLEAN, "0") is False
    assert coerce_value(FieldType.FLOAT, "1.25") == 1.25
    assert coerce_value(FieldType.OCTAL, "755") == "755"
    assert coerce_value(FieldType.OCTAL, "rw-r--r--") == "644"
    assert coerce_value(FieldType.STRING, None) == ""
    with pytest.raises(ValidationError):
        coerce_value(FieldType.INTEGER, "four")
    with pytest.raises(ValidationError):
        coerce_value(FieldType.BOOLEAN, "perhaps")
    with pytest.raises(ValidationError):
        coerce_value(FieldType.DATETIME, "2024-13-45")
    with pytest.raises(ValidationError):
        coerce_value(FieldType.OCTAL, "999")


def test_permission_roundtrip() -> None:
    for text, mode in (("644", 0o644), ("0755", 0o755), ("rwxr-x---", 0o750)):
        normalized = parse_permissions(text)
        assert int(normalized, 8) == mode
        assert parse_permissions(permission_string(mode)) == normalized
    assert parse_permissions("4755") == "4755"
    assert permission_string(0o4755) == "rwsr-xr-x"


def test_json_array_validation() -> None:
    assert json.loads(coerce_json_value('["a", "b"]')) == ["a", "b"]
    assert json.loads(coerce_json_value({"x": 1})) == {"x": 1}
    with pytest.raises(ValueError):
        coerce_json_value("not json")
    with pytest.raises(ValueError):
        coerce_json_value('"scalar"')


def test_verification_report() -> None:
    report = VerificationReport(checked=2)
    assert report.ok
    report.add_mismatch("Title", "A", "B")
    assert not report.ok
    assert "mismatch" in report.summary()
