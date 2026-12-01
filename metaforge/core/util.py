"""Small filesystem helpers shared by the core handlers.

Nothing here is document-format specific: hashing, MIME sniffing, extended
attributes, birth time lookup and metadata-preserving file replacement.
"""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .validation import format_iso_datetime

logger = logging.getLogger(__name__)

HASH_CHUNK = 1024 * 1024
XATTR_USER_PREFIX = "user."


def human_size(size: int) -> str:
    """Return a compact human-readable size (``1.5 MiB``)."""

    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def sha256_file(path: Path, *, chunk: int = HASH_CHUNK) -> str:
    """Hash a file in chunks so very large files do not need to be loaded."""

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def read_head(path: Path, size: int = 4096) -> bytes:
    """Read at most *size* leading bytes (raises OSError on permission issues)."""

    with open(path, "rb") as handle:
        return handle.read(size)


def _zip_mime(path: Path) -> str | None:
    import zipfile

    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
    except (OSError, ValueError, zipfile.BadZipFile):
        return None
    if "word/document.xml" in names:
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if "xl/workbook.xml" in names:
        return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if "ppt/presentation.xml" in names:
        return "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    return "application/zip"


def guess_mime(path: Path, head: bytes | None = None) -> str:
    """Determine a MIME type from magic bytes first, then the filename."""

    if head is None:
        try:
            head = read_head(path, 512)
        except OSError:
            head = b""
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        return _zip_mime(path) or "application/zip"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "application/x-ole-storage"
    if head.startswith(b"\x7fELF"):
        return "application/x-executable"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"GIF8"):
        return "image/gif"
    if head.startswith(b"#!") and b"python" in head[:200]:
        return "text/x-python"
    guessed, _ = mimetypes.guess_type(str(path))
    if guessed:
        return guessed
    if path.suffix.lower() == ".py":
        return "text/x-python"
    return "application/octet-stream"


def birth_time(path: Path) -> datetime | None:
    """Return the file birth (creation) time when the platform exposes it.

    Python's ``os.stat`` does not expose Linux birth time, so fall back to
    GNU ``stat -c %W``.  Failure is expected on old kernels/filesystems and
    simply means the value is unavailable.
    """

    try:
        info = os.stat(path, follow_symlinks=False)
        st_birthtime = getattr(info, "st_birthtime", None)
        if st_birthtime is not None:
            return datetime.fromtimestamp(st_birthtime, tz=timezone.utc)
    except OSError:
        return None

    if sys.platform.startswith("linux"):
        stat_bin = shutil.which("stat")
        if not stat_bin:
            return None
        try:
            proc = subprocess.run(
                [stat_bin, "-c", "%W", str(path)],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            if proc.returncode == 0:
                stamp = int(proc.stdout.strip() or "0")
                if stamp > 0:
                    return datetime.fromtimestamp(stamp, tz=timezone.utc)
        except (OSError, ValueError, subprocess.SubprocessError):
            logger.debug("birth time lookup failed for %s", path, exc_info=True)
    return None


def stat_time_iso(ns: int) -> str:
    """Format a stat ``*_ns`` value as normalised UTC ISO-8601."""

    return format_iso_datetime(datetime.fromtimestamp(ns / 1e9, tz=timezone.utc))


def list_xattrs(path: Path) -> dict[str, bytes]:
    """Return all readable extended attributes for *path*.

    Extended attributes are not supported on every filesystem; unsupported and
    permission errors are reported as an empty mapping rather than failing the
    whole metadata read.
    """

    result: dict[str, bytes] = {}
    try:
        names = os.listxattr(path, follow_symlinks=False)
    except (OSError, AttributeError):
        return result
    for name in names:
        try:
            result[name] = os.getxattr(path, name, follow_symlinks=False)
        except OSError:
            logger.debug("cannot read xattr %s on %s", name, path, exc_info=True)
    return dict(sorted(result.items()))


def set_xattr(path: Path, name: str, value: bytes) -> None:
    """Set a user extended attribute; other namespaces are rejected."""

    if not name.startswith(XATTR_USER_PREFIX):
        raise PermissionError(f"only {XATTR_USER_PREFIX}* attributes can be edited")
    os.setxattr(path, name, value, follow_symlinks=False)


def remove_xattr(path: Path, name: str) -> None:
    if not name.startswith(XATTR_USER_PREFIX):
        raise PermissionError(f"only {XATTR_USER_PREFIX}* attributes can be removed")
    try:
        os.removexattr(path, name, follow_symlinks=False)
    except OSError as exc:
        if exc.errno not in (61, 93):  # ENODATA, ENOATTR on various platforms
            raise


def copy_file_metadata(src: Path, dst: Path) -> None:
    """Copy mode, ownership and user xattrs from *src* to *dst*.

    Times are handled separately so staged ``mtime``/``atime`` edits win.
    Failures are logged, not fatal: replacing a file should still work on
    filesystems that reject chown or xattrs.
    """

    try:
        src_info = os.stat(src, follow_symlinks=False)
        dst_info = os.stat(dst, follow_symlinks=False)
    except OSError:
        return
    try:
        os.chmod(dst, stat.S_IMODE(src_info.st_mode))
    except OSError:
        logger.debug("chmod failed copying %s -> %s", src, dst, exc_info=True)
    if (src_info.st_uid, src_info.st_gid) != (dst_info.st_uid, dst_info.st_gid):
        try:
            os.chown(dst, src_info.st_uid, src_info.st_gid, follow_symlinks=False)
        except OSError:
            logger.debug("chown failed copying %s -> %s", src, dst, exc_info=True)
    for name, value in list_xattrs(src).items():
        if not name.startswith(XATTR_USER_PREFIX):
            continue
        try:
            os.setxattr(dst, name, value, follow_symlinks=False)
        except OSError:
            logger.debug("xattr copy failed for %s on %s", name, dst, exc_info=True)


def mode_octal(mode: int) -> str:
    """Format permission bits the way MetaForge displays them (``644``)."""

    return format(stat.S_IMODE(mode), "03o") if stat.S_IMODE(mode) <= 0o777 else format(
        stat.S_IMODE(mode), "04o"
    )
