"""Core library shared by the MetaForge GUI and CLI.

Public entry points are :class:`metaforge.core.service.MetaForgeService` for
orchestration and the handler classes in :mod:`metaforge.core.pdf_handler`,
:mod:`metaforge.core.docx_handler` and :mod:`metaforge.core.py_handler`.
"""

from __future__ import annotations

from .errors import (
    CorruptFileError,
    MetaForgeError,
    PasswordRequiredError,
    UnsupportedFormatError,
    ValidationError,
    WrongPasswordError,
)
from .models import FieldType, MetadataField, MetadataSet
from .service import MetaForgeService, SaveOptions, SaveResult, Session

__all__ = [
    "CorruptFileError",
    "FieldType",
    "MetaForgeError",
    "MetaForgeService",
    "MetadataField",
    "MetadataSet",
    "PasswordRequiredError",
    "SaveOptions",
    "SaveResult",
    "Session",
    "UnsupportedFormatError",
    "ValidationError",
    "WrongPasswordError",
]
