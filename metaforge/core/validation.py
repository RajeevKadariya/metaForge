"""Validation and normalisation of user-supplied metadata values.

Values are kept JSON-friendly inside :class:`~metaforge.core.models.MetadataSet`
(strings, ints, floats, bools), which makes export/import, undo snapshots and
read-back verification straightforward.  Normalisation happens on entry so the
value the user sees is exactly the value that will be written and compared.
"""

from __future__ import annotations

import json
import re
import stat
from datetime import date, datetime, timezone
from typing import Any

from .errors import ValidationError
from .models import FieldType

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TRUE = {"true", "yes", "on", "1", "y", "t"}
_FALSE = {"false", "no", "off", "0", "n", "f"}
_OCTAL_RE = re.compile(r"^(?:0o)?([0-7]{3,4})$")
_RWX_RE = re.compile(r"^[-r][-w][-x][-r][-w][-x][-r][-w][-x]$")


def parse_iso_datetime(value: Any) -> datetime:
    """Parse an ISO-8601 date or datetime and return an aware UTC datetime.

    Naive timestamps are documented as UTC so results do not depend on the
    machine's timezone.  A bare date is accepted and means midnight UTC.
    """

    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("empty timestamp")
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            if _ISO_DATE_RE.match(text):
                dt = datetime.fromisoformat(text + "T00:00:00+00:00")
            else:
                raise
    else:
        raise ValueError(f"not a timestamp: {value!r}")

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_iso_datetime(dt: datetime) -> str:
    """Format a datetime as UTC ISO-8601 with a trailing ``Z``."""

    dt = dt.astimezone(timezone.utc)
    if dt.microsecond:
        return dt.isoformat(timespec="microseconds").replace("+00:00", "Z")
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def normalize_datetime(value: Any) -> str:
    """Return the canonical UTC ISO-8601 representation used by MetaForge."""

    return format_iso_datetime(parse_iso_datetime(value))


def permission_string(mode: int) -> str:
    """Return the nine-character symbolic permission string (no file type)."""

    chars = []
    for shift in (6, 3, 0):
        bits = (mode >> shift) & 0o7
        chars.append("r" if bits & 4 else "-")
        chars.append("w" if bits & 2 else "-")
        chars.append("x" if bits & 1 else "-")
    text = list("".join(chars))
    if mode & stat.S_ISUID:
        text[2] = "s" if mode & stat.S_IXUSR else "S"
    if mode & stat.S_ISGID:
        text[5] = "s" if mode & stat.S_IXGRP else "S"
    if mode & stat.S_ISVTX:
        text[8] = "t" if mode & stat.S_IXOTH else "T"
    return "".join(text)


def parse_permissions(value: Any) -> str:
    """Normalise permissions to a 3- or 4-digit octal string.

    Accepts ``644``, ``0644``, ``0o644`` and symbolic ``rw-r--r--``.
    """

    if isinstance(value, bool):
        raise ValueError("permissions must be octal or symbolic, not a boolean")
    if isinstance(value, int):
        mode = value
    else:
        text = str(value).strip()
        if _RWX_RE.match(text):
            mode = 0
            special = {2: (stat.S_ISUID, 0o100), 5: (stat.S_ISGID, 0o010),
                       8: (stat.S_ISVTX, 0o001)}
            for index, char in enumerate(text):
                if index in special and char.lower() in {"s", "t"}:
                    bits, exec_bit = special[index]
                    mode |= bits
                    if char.islower():
                        mode |= exec_bit
                    continue
                shift = 6 - (index // 3) * 3
                if char == "r":
                    mode |= 4 << shift
                elif char == "w":
                    mode |= 2 << shift
                elif char == "x":
                    mode |= 1 << shift
        else:
            match = _OCTAL_RE.match(text)
            if not match:
                raise ValueError(
                    "permissions must look like 644, 0644, 0o644 or rw-r--r--"
                )
            mode = int(match.group(1), 8)
    if mode < 0 or mode > 0o7777:
        raise ValueError("permission bits must be between 0 and 7777")
    return format(mode, "04o") if mode > 0o777 else format(mode, "03o").zfill(3)


def octal_to_mode(value: Any) -> int:
    """Convert a normalised permission value to an integer mode."""

    return int(parse_permissions(value), 8)


def coerce_json_value(value: Any) -> str:
    """Validate a JSON array/object and return canonical JSON text."""

    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON: {exc.msg}") from exc
    else:
        parsed = value
    if not isinstance(parsed, (list, dict)):
        raise ValueError("expected a JSON array or object")
    return json.dumps(parsed, ensure_ascii=False, sort_keys=False)


def coerce_value(
    ftype: FieldType | str,
    value: Any,
    *,
    json_value: bool = False,
) -> Any:
    """Validate and normalise *value* for a field type.

    Raises:
        ValidationError: if the value cannot be represented as ``ftype``.
    """

    try:
        field_type = FieldType(ftype)
    except ValueError as exc:
        raise ValidationError(f"unknown field type {ftype!r}") from exc

    if json_value:
        try:
            return coerce_json_value(value)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    if field_type is FieldType.STRING:
        if isinstance(value, (list, dict)):
            return json.dumps(value, ensure_ascii=False)
        return "" if value is None else str(value)

    if field_type is FieldType.INTEGER:
        if isinstance(value, bool):
            raise ValidationError("expected an integer, got a boolean")
        try:
            return int(str(value).strip(), 10)
        except (TypeError, ValueError) as exc:
            raise ValidationError(f"expected an integer, got {value!r}") from exc

    if field_type is FieldType.FLOAT:
        if isinstance(value, bool):
            raise ValidationError("expected a number, got a boolean")
        try:
            return float(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise ValidationError(f"expected a number, got {value!r}") from exc

    if field_type is FieldType.BOOLEAN:
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
        raise ValidationError(f"expected true/false, got {value!r}")

    if field_type is FieldType.DATETIME:
        try:
            return normalize_datetime(value)
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                f"expected an ISO-8601 date/time (e.g. 2024-01-01T10:00:00Z), got {value!r}"
            ) from exc

    if field_type is FieldType.OCTAL:
        try:
            return parse_permissions(value)
        except (TypeError, ValueError) as exc:
            raise ValidationError(str(exc)) from exc

    if field_type is FieldType.BYTES:
        if isinstance(value, bytes):
            import base64

            return base64.b64encode(value).decode("ascii")
        text = str(value)
        import base64
        import binascii

        try:
            raw = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValidationError("expected base64-encoded bytes") from exc
        return base64.b64encode(raw).decode("ascii")

    raise ValidationError(f"unsupported field type {field_type}")
