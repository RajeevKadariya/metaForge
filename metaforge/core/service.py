"""High-level orchestration: load, stage edits, save atomically and verify.

The service owns everything that must not be format-specific: undo/redo,
JSON import/export, backups, read-only checks, atomic replacement, preserving
filesystem metadata, applying staged filesystem edits, and re-reading the
saved file to prove the written values stuck.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import util
from .base import Handler, WriteOptions
from .docx_handler import DocxHandler
from .errors import (
    FileMissingError,
    MetaForgeError,
    PermissionDeniedError,
    UsageError,
    ValidationError,
    WriteError,
)
from .fs_handler import (
    apply_filesystem_changes,
    new_xattr_field,
    read_filesystem,
)
from .models import (
    GROUP_COMMENTS,
    GROUP_FILESYSTEM,
    GROUP_TRACKED,
    Change,
    FieldType,
    MetadataField,
    MetadataSet,
    VerificationReport,
)
from .pdf_handler import PdfHandler
from .py_handler import PyHandler
from .registry import detect_handler
from .validation import coerce_value

logger = logging.getLogger(__name__)

MAX_UNDO = 100


@dataclass
class SaveOptions:
    """How and where to write a session."""

    mode: Literal["inplace", "copy"] = "inplace"
    output: Path | None = None
    backup: bool = True
    password: str | None = None
    verify: bool = True
    compute_hash: bool = True

    def __post_init__(self) -> None:
        if self.output is not None:
            self.output = Path(self.output)
        if self.mode not in ("inplace", "copy"):
            raise UsageError(f"unknown save mode {self.mode!r}")
        if self.mode == "copy" and self.output is None:
            raise UsageError("save-as-copy requires an output path")


@dataclass
class SaveResult:
    """Outcome of a save, including verification and the freshly read metadata."""

    target: Path
    backup: Path | None
    changes: list[Change]
    verification: VerificationReport
    warnings: list[str] = field(default_factory=list)
    reloaded: MetadataSet | None = None


@dataclass
class ImportReport:
    """Summary of a JSON import."""

    applied: int = 0
    skipped: int = 0
    warnings: list[str] = field(default_factory=list)


class Session:
    """An open file with a staged, undoable working metadata set."""

    def __init__(
        self,
        *,
        service: "MetaForgeService",
        path: Path,
        handler: Handler,
        original: MetadataSet,
        password: str | None,
    ) -> None:
        self.service = service
        self.path = Path(path)
        self.handler = handler
        self.original = original
        self.working = original.clone()
        self.password = password
        self._undo: list[MetadataSet] = []
        self._redo: list[MetadataSet] = []

    # ------------------------------------------------------------------ lookups
    def find(self, identifier: str) -> MetadataField | None:
        return self.working.find(identifier)

    def require(self, identifier: str) -> MetadataField:
        return self.working.require(identifier)

    def changes(self) -> list[Change]:
        return self.working.changes()

    @property
    def strip_requested(self) -> bool:
        return self.working.strip_requested

    @property
    def strip_tracked_changes(self) -> bool:
        return bool(self.working.extras.get("strip_changes", False))

    @property
    def strip_comments(self) -> bool:
        return bool(self.working.extras.get("strip_comments", False))

    def is_dirty(self) -> bool:
        return (
            self.working.is_dirty()
            or self.strip_tracked_changes
            or self.strip_comments
        )

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    # -------------------------------------------------------------------- edits
    def _snapshot(self) -> MetadataSet:
        return self.working.clone()

    def _commit(self, before: MetadataSet) -> None:
        self._undo.append(before)
        if len(self._undo) > MAX_UNDO:
            del self._undo[0]
        self._redo.clear()

    def _restore(self, snapshot: MetadataSet) -> None:
        self.working = snapshot

    def _cancel_strip(self) -> None:
        self.working.strip_requested = False
        self.working.extras.pop("strip_changes", None)
        self.working.extras.pop("strip_comments", None)

    def set_field(
        self,
        identifier: str,
        raw_value: Any,
        field_type: FieldType | None = None,
    ) -> MetadataField:
        """Validate and stage a value change.  Raises ValidationError.

        If the field does not exist yet, a format-appropriate field is created
        (custom property, core/app property, dunder, xattr, ...), mirroring the
        GUI's "Add field" action.
        """

        field = self.working.find(identifier)
        if field is None:
            return self.add_field(identifier, raw_value, field_type)
        if not field.editable:
            raise ValidationError(f"{field.name!r} is read-only", field=field.name)
        coerced = coerce_value(field.type, raw_value, json_value=field.json_value)
        before = self._snapshot()
        field.value = coerced
        field.deleted = False
        self.handler.validate_field(field)
        self._cancel_strip()
        self._commit(before)
        return field

    def delete_field(self, identifier: str) -> None:
        """Stage a field for deletion."""

        field = self.working.require(identifier)
        if not field.editable:
            raise ValidationError(f"{field.name!r} is read-only", field=field.name)
        before = self._snapshot()
        self.working.stage_delete(field.key)
        self._cancel_strip()
        self._commit(before)

    def undelete_field(self, identifier: str) -> None:
        field = self.working.require(identifier)
        before = self._snapshot()
        self.working.stage_undelete(field.key)
        self._commit(before)

    def add_field(
        self,
        name: str,
        value: Any,
        field_type: FieldType | None = None,
    ) -> MetadataField:
        """Add a format-appropriate field (custom property, dunder, xattr...)."""

        before = self._snapshot()
        try:
            field = self._add_field_inner(name, value, field_type)
        except Exception:
            self._restore(before)
            raise
        self._cancel_strip()
        self._commit(before)
        return field

    def _add_field_inner(
        self,
        name: str,
        value: Any,
        field_type: FieldType | None = None,
    ) -> MetadataField:
        name = name.strip()
        if not name:
            raise ValidationError("field name cannot be empty")
        if name.casefold().startswith("user.") or name.casefold().startswith("xattr.user."):
            attr = name.split(".", 1)[1] if name.casefold().startswith("xattr.") else name
            if self.working.get(f"xattr.{attr}"):
                raise ValidationError(f"extended attribute {attr!r} already exists")
            field = new_xattr_field(attr, value)
            field.original = None
            self.working.add(field)
            if field.type is FieldType.BYTES:
                coerced = coerce_value(field.type, field.value)
                field.value = coerced
            return field
        field = self.handler.add_field(self.working, name, value, field_type)
        coerced = coerce_value(field.type, field.value, json_value=field.json_value)
        field.value = coerced
        self.handler.validate_field(field)
        return field

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(self.working.clone())
        self.working = self._undo.pop()
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self._undo.append(self.working.clone())
        self.working = self._redo.pop()
        return True

    def revert(self) -> None:
        """Throw away all staged edits and return to the file as loaded."""

        before = self._snapshot()
        self.working = self.original.clone()
        self._commit(before)

    def strip_all(self, *, tracked_changes: bool = False, comments: bool = False) -> None:
        """Stage removal of all document metadata (filesystem metadata stays)."""

        before = self._snapshot()
        self.working.strip_requested = True
        self.working.extras["strip_changes"] = tracked_changes
        self.working.extras["strip_comments"] = comments
        self._commit(before)

    def set_strip_changes(
        self, *, tracked_changes: bool | None = None, comments: bool | None = None
    ) -> None:
        """Toggle tracked-change/comment stripping without a full metadata strip."""

        before = self._snapshot()
        if tracked_changes is not None:
            self.working.extras["strip_changes"] = tracked_changes
        if comments is not None:
            self.working.extras["strip_comments"] = comments
        self._commit(before)

    def refresh(self, reloaded: MetadataSet) -> None:
        """Reset history after a successful save."""

        self.original = reloaded.clone()
        self.working = reloaded.clone()
        self.path = reloaded.path
        self._undo.clear()
        self._redo.clear()


class MetaForgeService:
    """Entry point used by the CLI and GUI."""

    def load(
        self,
        path: Path | str,
        *,
        password: str | None = None,
        compute_hash: bool = True,
    ) -> Session:
        path = Path(path)
        if not path.exists():
            raise FileMissingError("file not found", path=path)
        handler = detect_handler(path)
        meta = self.read_metadata(path, handler=handler, password=password, compute_hash=compute_hash)
        return Session(
            service=self,
            path=path,
            handler=handler,
            original=meta,
            password=password,
        )

    def read_metadata(
        self,
        path: Path | str,
        *,
        handler: Handler | None = None,
        password: str | None = None,
        compute_hash: bool = True,
    ) -> MetadataSet:
        """Read document + filesystem metadata without creating a session."""

        path = Path(path)
        handler = handler or detect_handler(path)
        meta = handler.read(path, password=password)
        try:
            meta.fields.extend(read_filesystem(path, compute_hash=compute_hash))
        except OSError as exc:
            meta.warnings.append(f"Filesystem metadata unavailable: {exc}")
        return meta

    # -------------------------------------------------------------------- save
    def save(self, session: Session, options: SaveOptions | None = None) -> SaveResult:
        options = options or SaveOptions()
        password = options.password if options.password is not None else session.password
        changes = session.working.changes()
        strip_flags = {
            "strip": session.working.strip_requested,
            "strip_changes": bool(session.working.extras.get("strip_changes", False)),
            "strip_comments": bool(session.working.extras.get("strip_comments", False)),
        }

        if options.mode == "copy":
            assert options.output is not None
            target = options.output
            if target.resolve() == session.path.resolve():
                raise UsageError("copy output must differ from the input file", path=target)
        else:
            target = session.path

        if not session.is_dirty() and options.mode == "inplace":
            return SaveResult(
                target=session.path,
                backup=None,
                changes=[],
                verification=VerificationReport(checked=0),
                warnings=["no changes to save"],
            )

        self._validate_changes(session.working)
        self._check_target(target, mode=options.mode)
        backup_path: Path | None = None
        warnings: list[str] = []

        # 1. Backup first, as promised in the UI.
        if options.backup:
            source_for_backup = session.path if options.mode == "inplace" else target
            if options.mode == "copy" and not target.exists():
                backup_path = None
            elif source_for_backup.exists():
                backup_path = source_for_backup.with_name(source_for_backup.name + ".bak")
                try:
                    shutil.copy2(source_for_backup, backup_path)
                    logger.info("backup written to %s", backup_path)
                except OSError as exc:
                    raise WriteError(f"could not create backup: {exc}", path=backup_path) from exc

        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{target.name}.metaforge-", suffix=".tmp", dir=str(target.parent)
        )
        os.close(fd)
        temp = Path(temp_name)
        try:
            write_options = WriteOptions(
                output=temp,
                password=password,
                strip=strip_flags["strip"],
                strip_tracked_changes=strip_flags["strip_changes"],
                strip_comments=strip_flags["strip_comments"],
            )
            session.handler.write(session.working, write_options)
            # Preserve mode/owner/user xattrs, then apply staged fs edits.
            util.copy_file_metadata(session.path, temp)
            warnings.extend(apply_filesystem_changes(session.working, temp))
            os.replace(temp, target)
            logger.info("saved %s", target)
        except MetaForgeError:
            self._safe_unlink(temp)
            raise
        except OSError as exc:
            self._safe_unlink(temp)
            raise WriteError(f"could not replace target: {exc}", path=target) from exc
        except Exception:
            self._safe_unlink(temp)
            raise

        # Capture times before verification reads the file (reads can update atime).
        post_stat = self._stat_snapshot(target)

        report = VerificationReport()
        reloaded: MetadataSet | None = None
        if options.verify:
            try:
                reloaded = self.read_metadata(
                    target,
                    handler=session.handler,
                    password=password,
                    compute_hash=options.compute_hash,
                )
            except MetaForgeError as exc:
                report.add_mismatch("__reload__", "file readable", str(exc), "re-read failed")
                return SaveResult(
                    target=target,
                    backup=backup_path,
                    changes=changes,
                    verification=report,
                    warnings=warnings + [f"verification reload failed: {exc}"],
                    reloaded=None,
                )
            self._verify(session.working, reloaded, report, post_stat=post_stat, strip_flags=strip_flags)
            warnings.extend(reloaded.warnings)
            if options.mode == "copy":
                session.path = target
            session.refresh(reloaded)

        return SaveResult(
            target=target,
            backup=backup_path,
            changes=changes,
            verification=report,
            warnings=warnings,
            reloaded=reloaded,
        )

    def _validate_changes(self, working: MetadataSet) -> None:
        if working.strip_requested:
            return
        for field in working.fields:
            kind = field.change_kind
            if kind is None:
                continue
            if not field.editable:
                raise ValidationError(f"{field.name!r} is read-only", field=field.name)
            if kind == "delete":
                continue
            coerced = coerce_value(field.type, field.value, json_value=field.json_value)
            field.value = coerced
            handler = self._handler_for_id(working.handler_id)
            if handler is not None:
                handler.validate_field(field)

    @staticmethod
    def _check_target(target: Path, *, mode: str) -> None:
        if target.exists():
            if target.is_symlink():
                raise WriteError(
                    "refusing to replace a symbolic link; save to a regular file instead",
                    path=target,
                )
            if target.is_dir():
                raise WriteError("target is a directory", path=target)
            try:
                info = os.stat(target)
            except OSError as exc:
                raise WriteError(f"cannot stat target: {exc}", path=target) from exc
            if stat.S_ISREG(info.st_mode) and (stat.S_IMODE(info.st_mode) & 0o222) == 0:
                raise PermissionDeniedError(
                    "target file is read-only (no write permission bits); "
                    "use save-as-copy or chmod it first",
                    path=target,
                )
            if not os.access(target, os.W_OK):
                raise PermissionDeniedError(
                    "target file is not writable; use save-as-copy", path=target
                )
        parent = target.parent if str(target.parent) else Path(".")
        if not parent.exists():
            raise WriteError("target directory does not exist", path=parent)
        if not os.access(parent, os.W_OK | os.X_OK):
            raise PermissionDeniedError("target directory is not writable", path=parent)
        if mode == "inplace" and target.is_symlink():
            raise WriteError("refusing to replace a symbolic link in place", path=target)

    # ------------------------------------------------------------- verification
    def _verify(
        self,
        expected: MetadataSet,
        actual: MetadataSet,
        report: VerificationReport,
        *,
        post_stat: dict[str, str],
        strip_flags: dict[str, bool],
    ) -> None:
        for change in expected.changes():
            report.checked += 1
            field = expected.get(change.key)
            if field is None:
                continue
            actual_field = self._find_expected(actual, field)
            if change.kind == "delete":
                if actual_field is not None:
                    # Line-number keyed py.comment fields shift after a deletion;
                    # only a surviving identical value proves deletion failed.
                    if field.key.startswith("py.comment.") and not field.verify_equal(
                        actual_field.value
                    ):
                        continue
                    report.add_mismatch(field.key, None, actual_field.value, "field still present")
                continue
            if actual_field is None:
                report.add_mismatch(field.key, field.value, None, "field missing after save")
                continue
            if field.key in {"fs.mtime", "fs.atime", "fs.permissions"} and field.key in post_stat:
                if not field.verify_equal(post_stat[field.key], field.type):
                    report.add_mismatch(field.key, field.value, post_stat[field.key])
                continue
            if not field.verify_equal(actual_field.value):
                report.add_mismatch(field.key, field.value, actual_field.value)

        if strip_flags["strip"]:
            report.checked += 1
            remaining: list[str] = []
            handler = self._handler_for_id(expected.handler_id)
            if handler is not None:
                remaining = handler.strip_check(
                    actual,
                    tracked=strip_flags["strip_changes"],
                    comments=strip_flags["strip_comments"],
                )
            for name in remaining:
                report.add_mismatch(f"strip:{name}", None, "present", "metadata still present")
        else:
            if strip_flags["strip_changes"]:
                report.checked += 1
                handler = self._handler_for_id(expected.handler_id)
                if handler is not None:
                    for field in actual.fields:
                        if field.group == GROUP_TRACKED:
                            report.add_mismatch(
                                f"tracked:{field.name}", None, field.value, "tracked change remains"
                            )
            if strip_flags["strip_comments"]:
                report.checked += 1
                for field in actual.fields:
                    if field.group == GROUP_COMMENTS:
                        report.add_mismatch(
                            f"comment:{field.name}", None, field.value, "comment remains"
                        )

    @staticmethod
    def _find_expected(actual: MetadataSet, field: MetadataField) -> MetadataField | None:
        if field.key.startswith("py.comment."):
            # Header comments are keyed by line number; docstring edits and
            # inserted comments shift them. Match by label instead.
            for candidate in actual.fields:
                if candidate.key.startswith("py.comment.") and candidate.name == field.name:
                    return candidate
            return None
        return actual.get(field.key)

    @staticmethod
    def _stat_snapshot(path: Path) -> dict[str, str]:
        try:
            info = os.stat(path)
        except OSError:
            return {}
        return {
            "fs.mtime": util.stat_time_iso(info.st_mtime_ns),
            "fs.atime": util.stat_time_iso(info.st_atime_ns),
            "fs.permissions": format(stat.S_IMODE(info.st_mode), "03o")
            if stat.S_IMODE(info.st_mode) <= 0o777
            else format(stat.S_IMODE(info.st_mode), "04o"),
        }

    @staticmethod
    def _handler_for_id(handler_id: str) -> Handler | None:
        if handler_id == "pdf":
            return PdfHandler()
        if handler_id == "docx":
            return DocxHandler()
        if handler_id == "py":
            return PyHandler()
        return None

    @staticmethod
    def _safe_unlink(path: Path) -> None:
        try:
            if path.exists():
                path.unlink()
        except OSError:
            logger.debug("could not remove temporary file %s", path, exc_info=True)

    # ----------------------------------------------------------- JSON transfer
    def export_json(self, session: Session, output: Path | str) -> Path:
        output = Path(output)
        try:
            output.write_text(session.working.to_json(), encoding="utf-8")
        except OSError as exc:
            raise WriteError(f"could not write JSON: {exc}", path=output) from exc
        return output

    def import_json(
        self, session: Session, data: dict[str, Any] | list[Any] | Path | str
    ) -> ImportReport:
        """Apply exported metadata to a session (all-or-nothing, one undo step)."""

        if isinstance(data, (str, Path)):
            path = Path(data)
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except OSError as exc:
                raise ValidationError(f"cannot read JSON: {exc}") from exc
            except json.JSONDecodeError as exc:
                raise ValidationError(f"invalid JSON in {path}: {exc}") from exc
        else:
            payload = data
        if isinstance(payload, list):
            items = payload
        elif isinstance(payload, dict):
            items = payload.get("fields")
        else:
            items = None
        if not isinstance(items, list):
            raise ValidationError("JSON must contain a 'fields' array")

        before = session.working.clone()
        report = ImportReport()
        try:
            for item in items:
                if not isinstance(item, dict):
                    raise ValidationError("every JSON field entry must be an object")
                self._import_field(session.working, item, report)
        except Exception:
            session.working = before
            raise
        if report.applied or report.skipped:
            session._undo.append(before)
            session._redo.clear()
            session._cancel_strip()
        return report

    def _import_field(
        self, working: MetadataSet, item: dict[str, Any], report: ImportReport
    ) -> None:
        key = str(item.get("key") or "")
        name = str(item.get("name") or key)
        identifier = key or name
        if not identifier:
            raise ValidationError("JSON field entry has neither key nor name")
        field = working.find(identifier) or (working.find(name) if name else None)
        type_name = item.get("type", "string")
        try:
            ftype = FieldType(type_name)
        except ValueError as exc:
            raise ValidationError(f"unknown field type {type_name!r} for {identifier}") from exc
        value = self._decode_json_value(item.get("value"))

        if field is not None:
            if not field.editable:
                report.skipped += 1
                report.warnings.append(f"skipped read-only field {field.name!r}")
                return
            if item.get("deleted") or value is None:
                working.stage_delete(field.key)
                report.applied += 1
                return
            field.value = coerce_value(field.type, value, json_value=field.json_value)
            field.deleted = False
            report.applied += 1
            return

        if not item.get("editable", True):
            report.skipped += 1
            report.warnings.append(f"skipped read-only field {name!r}")
            return
        if item.get("group") == GROUP_FILESYSTEM:
            report.skipped += 1
            report.warnings.append(
                f"skipped filesystem field {name!r}: it is not editable or not present"
            )
            return
        if item.get("deleted"):
            report.skipped += 1
            return
        try:
            handler = self._handler_for_id(working.handler_id)
            if handler is None:
                raise ValidationError("no handler available for import")
            if str(name).casefold().startswith(("user.", "xattr.user.")):
                attr = name.split(".", 1)[1] if name.casefold().startswith("xattr.") else name
                raw_value: Any = value
                if ftype is FieldType.BYTES:
                    raw_value = base64.b64decode(str(value))
                field = new_xattr_field(attr, raw_value)
                field.original = None
                working.add(field)
            else:
                field = handler.add_field(working, name, value, ftype)
            field.json_value = bool(item.get("json_value", False))
            field.value = coerce_value(field.type, field.value, json_value=field.json_value)
            handler.validate_field(field)
            report.applied += 1
        except (ValueError, MetaForgeError) as exc:
            raise ValidationError(f"cannot import {name!r}: {exc}") from exc

    @staticmethod
    def _decode_json_value(value: Any) -> Any:
        if isinstance(value, dict) and set(value) == {"__bytes__"}:
            return base64.b64decode(str(value["__bytes__"]))
        return value

    # ------------------------------------------------------------------- misc
    @staticmethod
    def default_backup_path(path: Path) -> Path:
        return Path(path).with_name(Path(path).name + ".bak")

    @staticmethod
    def check_password_required(path: Path) -> bool:
        """Best-effort check used by the GUI to decide whether to prompt."""

        try:
            import pikepdf
        except Exception:  # pragma: no cover - pikepdf is a hard dependency
            return False
        try:
            with pikepdf.open(path) as pdf:
                return bool(pdf.is_encrypted)
        except pikepdf.PasswordError:
            return True
        except Exception:
            return False
