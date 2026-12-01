"""Abstract handler contract and write options.

A handler owns one document format: it knows how to sniff it, read its
metadata into a :class:`~metaforge.core.models.MetadataSet`, and write staged
changes without touching the rest of the document.  Filesystem metadata is
added by the service so every format gets it consistently.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import UnsupportedOperationError
from .models import FieldType, MetadataField, MetadataSet


@dataclass
class WriteOptions:
    """Options for a single handler write.

    The output is always a path (often a temporary file); the service handles
    backups, atomic replacement and filesystem metadata afterwards.
    """

    output: Path
    password: str | None = None
    strip: bool = False
    strip_tracked_changes: bool = False
    strip_comments: bool = False

    def __post_init__(self) -> None:
        self.output = Path(self.output)


class Handler(ABC):
    """Base class for format handlers."""

    handler_id: str = "base"
    display_name: str = "Base"
    extensions: tuple[str, ...] = ()
    can_add_fields: bool = False

    @classmethod
    @abstractmethod
    def sniff(cls, path: Path, head: bytes) -> bool:
        """Return True when *head* (and/or the path) identifies this format."""

    @abstractmethod
    def read(self, path: Path, *, password: str | None = None) -> MetadataSet:
        """Read all metadata for *path*.

        Implementations add document-specific fields and raw views; the
        service appends filesystem fields afterwards.
        """

    @abstractmethod
    def write(self, meta: MetadataSet, options: WriteOptions) -> None:
        """Apply staged changes from *meta* and write the result to options.output.

        Implementations must never modify the original file in place; the
        service owns backup and atomic-replace semantics.
        """

    def add_field(
        self,
        meta: MetadataSet,
        name: str,
        value: Any,
        field_type: FieldType | None = None,
    ) -> MetadataField:
        """Add a new format-appropriate field (custom property, dunder, ...)."""

        raise UnsupportedOperationError(
            f"adding fields is not supported for {self.display_name}"
        )

    def strip_check(
        self,
        meta: MetadataSet,
        *,
        tracked: bool = False,
        comments: bool = False,
    ) -> list[str]:
        """Return metadata field names still present after a strip operation.

        Used by the service to verify that "remove all metadata" really removed
        everything.  The default assumes nothing can be checked.
        """

        return []

    def validate_field(self, field: MetadataField) -> None:
        """Validate a staged value that type coercion alone cannot check."""

        return None

    # ------------------------------------------------------------- small helpers
    @staticmethod
    def _new_field(
        *,
        name: str,
        value: Any,
        key: str,
        group: str,
        source: str,
        field_type: FieldType = FieldType.STRING,
        note: str | None = None,
        editable: bool = True,
        json_value: bool = False,
        is_new: bool = False,
    ) -> MetadataField:
        field = MetadataField(
            name=name,
            value=value,
            type=field_type,
            group=group,
            editable=editable,
            source=source,
            note=note,
            key=key,
            json_value=json_value,
            is_new=is_new,
        )
        if is_new:
            field.original = None
        return field
