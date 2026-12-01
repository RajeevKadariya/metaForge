"""Typed errors and stable process exit codes for MetaForge.

The CLI maps every :class:`MetaForgeError` to ``exit_code``.  Keeping the
numbers here (instead of in the CLI) makes them part of the library contract
and lets the GUI reuse the same semantics when it needs to distinguish a bad
password from a corrupt file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable


class MetaForgeError(Exception):
    """Base class for all expected MetaForge failures.

    ``exit_code`` follows ``sysexits`` conventions loosely: 2 is reserved by
    argparse for usage errors, so domain errors start at 3.
    """

    exit_code: int = 1

    def __init__(self, message: str, *, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else None
        if self.path is not None and str(self.path) not in message:
            message = f"{message}: {self.path}"
        super().__init__(message)


class UsageError(MetaForgeError):
    """Bad combination of options."""

    exit_code = 2


class FileMissingError(MetaForgeError):
    """The requested input file does not exist."""

    exit_code = 3


class UnsupportedFormatError(MetaForgeError):
    """No handler recognises the file (by magic bytes or extension)."""

    exit_code = 4


class PasswordRequiredError(MetaForgeError):
    """A password is needed before the document can be opened."""

    exit_code = 5


class WrongPasswordError(MetaForgeError):
    """The supplied password was rejected."""

    exit_code = 5


class ValidationError(MetaForgeError):
    """A user-supplied value failed type validation."""

    exit_code = 6

    def __init__(self, message: str, *, field: str | None = None) -> None:
        self.field = field
        if field:
            message = f"{field}: {message}"
        super().__init__(message)


class VerificationError(MetaForgeError):
    """The saved file could not be read back or values did not stick."""

    exit_code = 7


class CorruptFileError(MetaForgeError):
    """The file exists but its structure cannot be parsed."""

    exit_code = 8


class WriteError(MetaForgeError):
    """Writing, replacing, or backing up the target failed."""

    exit_code = 9


class PermissionDeniedError(WriteError):
    """The target cannot be modified in place (read-only or not owned)."""

    exit_code = 9


class UnsupportedOperationError(MetaForgeError):
    """The handler does not support this operation for this file."""

    exit_code = 10


def format_errors(errors: Iterable[Exception]) -> str:
    """Join several errors into one human-readable line."""

    return "; ".join(str(err) for err in errors)
