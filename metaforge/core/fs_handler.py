"""Filesystem metadata shared by every document handler.

These fields are always present, even when a format has no metadata of its
own.  Permissions, timestamps and extended attributes are editable; ``ctime``,
inode, owner and size are not.  Linux does not provide a way to set ``ctime``
directly, so MetaForge deliberately shows it read-only instead of using
clock-manipulation hacks.
"""

from __future__ import annotations

import base64
import grp
import logging
import os
import pwd
import stat
from pathlib import Path
from . import util
from .models import (
    GROUP_FILESYSTEM,
    GROUP_XATTR,
    FieldType,
    MetadataField,
    MetadataSet,
)
from .validation import format_iso_datetime, octal_to_mode, parse_iso_datetime

logger = logging.getLogger(__name__)

CTIME_NOTE = (
    "ctime (inode change time) cannot be set on Linux. It is updated by the "
    "kernel whenever permissions, ownership, xattrs or file contents change. "
    "MetaForge does not forge filesystem timestamps or change the system clock."
)


def _owner_name(uid: int) -> str:
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _group_name(gid: int) -> str:
    try:
        return grp.getgrgid(gid).gr_name
    except KeyError:
        return str(gid)


def _file_type(mode: int) -> str:
    if stat.S_ISREG(mode):
        return "Regular file"
    if stat.S_ISDIR(mode):
        return "Directory"
    if stat.S_ISLNK(mode):
        return "Symbolic link"
    if stat.S_ISFIFO(mode):
        return "FIFO"
    if stat.S_ISSOCK(mode):
        return "Socket"
    return "Special file"


def _xattr_field(name: str, raw: bytes) -> MetadataField:
    editable = name.startswith(util.XATTR_USER_PREFIX)
    note = f"{len(raw)} byte(s) in namespace {name.split('.', 1)[0]}"
    if not editable:
        note += "; only user.* attributes can be edited without privileges"
    try:
        text = raw.decode("utf-8")
        if any(ord(char) < 9 for char in text):
            raise UnicodeDecodeError("utf-8", raw, 0, 1, "control characters")
        return MetadataField(
            name=name,
            value=text,
            type=FieldType.STRING,
            group=GROUP_XATTR,
            editable=editable,
            source="xattr",
            note=note,
            key=f"xattr.{name}",
        )
    except UnicodeDecodeError:
        return MetadataField(
            name=name,
            value=base64.b64encode(raw).decode("ascii"),
            type=FieldType.BYTES,
            group=GROUP_XATTR,
            editable=editable,
            source="xattr",
            note=note + "; binary value shown as base64",
            key=f"xattr.{name}",
        )


def read_filesystem(path: Path, *, compute_hash: bool = True) -> list[MetadataField]:
    """Return filesystem metadata fields for *path*."""

    path = Path(path)
    info = os.stat(path, follow_symlinks=False)
    size = info.st_size
    mode = stat.S_IMODE(info.st_mode)
    mtime = util.stat_time_iso(info.st_mtime_ns)
    atime = util.stat_time_iso(info.st_atime_ns)
    ctime = util.stat_time_iso(info.st_ctime_ns)

    fields: list[MetadataField] = [
        MetadataField(
            name="Size",
            value=size,
            type=FieldType.INTEGER,
            group=GROUP_FILESYSTEM,
            editable=False,
            source="stat",
            note=f"{util.human_size(size)} ({size} bytes)",
            key="fs.size",
        ),
        MetadataField(
            name="Permissions",
            value=format(mode, "03o") if mode <= 0o777 else format(mode, "04o"),
            type=FieldType.OCTAL,
            group=GROUP_FILESYSTEM,
            editable=True,
            source="stat",
            note=f"{stat.filemode(info.st_mode)} — edit as octal (644) or symbolic (rw-r--r--)",
            key="fs.permissions",
        ),
        MetadataField(
            name="Owner",
            value=f"{_owner_name(info.st_uid)} (uid {info.st_uid})",
            type=FieldType.STRING,
            group=GROUP_FILESYSTEM,
            editable=False,
            source="stat",
            note="Changing ownership requires root; use chown if needed",
            key="fs.owner",
        ),
        MetadataField(
            name="Group",
            value=f"{_group_name(info.st_gid)} (gid {info.st_gid})",
            type=FieldType.STRING,
            group=GROUP_FILESYSTEM,
            editable=False,
            source="stat",
            note="Changing group requires privileges; use chgrp if needed",
            key="fs.group",
        ),
        MetadataField(
            name="File type",
            value=_file_type(info.st_mode),
            type=FieldType.STRING,
            group=GROUP_FILESYSTEM,
            editable=False,
            source="stat",
            key="fs.type",
        ),
        MetadataField(
            name="Inode",
            value=info.st_ino,
            type=FieldType.INTEGER,
            group=GROUP_FILESYSTEM,
            editable=False,
            source="stat",
            note="Inode number changes when a file is atomically replaced",
            key="fs.inode",
        ),
        MetadataField(
            name="Hard links",
            value=info.st_nlink,
            type=FieldType.INTEGER,
            group=GROUP_FILESYSTEM,
            editable=False,
            source="stat",
            key="fs.links",
        ),
        MetadataField(
            name="Modified",
            value=mtime,
            type=FieldType.DATETIME,
            group=GROUP_FILESYSTEM,
            editable=True,
            source="stat",
            note="mtime; editable with os.utime()",
            key="fs.mtime",
        ),
        MetadataField(
            name="Accessed",
            value=atime,
            type=FieldType.DATETIME,
            group=GROUP_FILESYSTEM,
            editable=True,
            source="stat",
            note="atime; editable with os.utime()",
            key="fs.atime",
        ),
        MetadataField(
            name="Changed (ctime)",
            value=ctime,
            type=FieldType.DATETIME,
            group=GROUP_FILESYSTEM,
            editable=False,
            source="stat",
            note=CTIME_NOTE,
            key="fs.ctime",
        ),
    ]

    born = util.birth_time(path)
    if born is not None:
        fields.append(
            MetadataField(
                name="Created (birth time)",
                value=format_iso_datetime(born),
                type=FieldType.DATETIME,
                group=GROUP_FILESYSTEM,
                editable=False,
                source="statx",
                note="Filesystem creation time; read-only on Linux",
                key="fs.birth_time",
            )
        )

    try:
        mime = util.guess_mime(path)
    except OSError:
        mime = "application/octet-stream"
    fields.append(
        MetadataField(
            name="MIME type",
            value=mime,
            type=FieldType.STRING,
            group=GROUP_FILESYSTEM,
            editable=False,
            source="magic",
            key="fs.mime",
        )
    )

    if compute_hash:
        try:
            digest = util.sha256_file(path)
            fields.append(
                MetadataField(
                    name="SHA-256",
                    value=digest,
                    type=FieldType.STRING,
                    group=GROUP_FILESYSTEM,
                    editable=False,
                    source="hash",
                    note="Full-file SHA-256, streamed in 1 MiB chunks",
                    key="fs.sha256",
                )
            )
        except OSError as exc:
            logger.warning("hashing %s failed: %s", path, exc)

    for name, raw in util.list_xattrs(path).items():
        fields.append(_xattr_field(name, raw))
    return fields


def xattr_value_bytes(field: MetadataField) -> bytes:
    """Decode a field's value back to bytes for ``os.setxattr``."""

    if field.type is FieldType.BYTES:
        return base64.b64decode(str(field.value))
    return str(field.value).encode("utf-8")


def apply_filesystem_changes(meta: MetadataSet, target: Path) -> list[str]:
    """Apply staged permissions, timestamps and xattr edits to *target*.

    Returns a list of human-readable warnings for non-fatal failures.
    """

    target = Path(target)
    warnings: list[str] = []
    xattr_ops: list[tuple[str, MetadataField]] = []
    times: dict[str, int] = {}

    for field in meta.fields:
        if field.group not in (GROUP_FILESYSTEM, GROUP_XATTR):
            continue
        if field.change_kind is None:
            continue
        if field.key == "fs.permissions":
            try:
                os.chmod(target, octal_to_mode(field.value))
            except OSError as exc:
                warnings.append(f"permissions not applied: {exc}")
        elif field.key in ("fs.mtime", "fs.atime"):
            try:
                stamp = parse_iso_datetime(field.value)
                times[field.key] = int(stamp.timestamp() * 1_000_000_000)
            except (ValueError, TypeError) as exc:
                warnings.append(f"{field.name} not applied: {exc}")
        elif field.group == GROUP_XATTR:
            xattr_ops.append((field.key, field))

    for key, field in xattr_ops:
        name = key[len("xattr.") :]
        try:
            if field.change_kind == "delete":
                util.remove_xattr(target, name)
            else:
                util.set_xattr(target, name, xattr_value_bytes(field))
        except OSError as exc:
            warnings.append(f"extended attribute {name} not applied: {exc}")

    if times:
        try:
            info = os.stat(target)
            atime_ns = times.get("fs.atime", info.st_atime_ns)
            mtime_ns = times.get("fs.mtime", info.st_mtime_ns)
            os.utime(target, ns=(atime_ns, mtime_ns))
        except OSError as exc:
            warnings.append(f"timestamps not applied: {exc}")
    return warnings


def new_xattr_field(name: str, value: str | bytes) -> MetadataField:
    """Build a user.* xattr field for add-field/import-style operations."""

    if not name.startswith(util.XATTR_USER_PREFIX):
        raise ValueError(f"extended attribute name must start with {util.XATTR_USER_PREFIX!r}")
    if isinstance(value, bytes):
        raw = value
    else:
        raw = value.encode("utf-8")
    field = _xattr_field(name, raw)
    field.is_new = True
    field.original = None
    return field
