"""MetaForge command line tool.

The CLI is a thin wrapper around :class:`~metaforge.core.service.MetaForgeService`.
It never reimplements format logic: it loads a session, stages edits, saves, and
reports the verification result.  All expected failures are :class:`MetaForgeError`
subclasses with stable exit codes (see ``metaforge/core/errors.py``).

Examples::

    metaforge show report.pdf
    metaforge show report.pdf --json
    metaforge set report.pdf Title "Quarterly report" Author "Ada Lovelace"
    metaforge delete report.pdf Keywords
    metaforge strip notes.docx --comments --tracked
    metaforge export report.pdf metadata.json
    metaforge import report.pdf metadata.json
"""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from .. import __version__
from ..core.errors import (
    MetaForgeError,
    PasswordRequiredError,
    UsageError,
    VerificationError,
    WrongPasswordError,
)
from ..core.models import FieldType
from ..core.service import MetaForgeService, SaveOptions, Session

logger = logging.getLogger("metaforge.cli")

EXIT_OK = 0
EXIT_UNEXPECTED = 1

EXIT_CODES_HELP = """\
exit codes:
  0  success
  1  unexpected internal error
  2  bad command line usage
  3  input file not found
  4  unsupported file format
  5  password required or rejected
  6  invalid value
  7  verification failed after saving
  8  corrupt or unreadable file
  9  write/permission failure
  10 operation not supported for this format
  130 interrupted (Ctrl+C)
"""


# --------------------------------------------------------------------------- args
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="metaforge",
        description="View and edit PDF, DOCX, Python and filesystem metadata.",
        epilog=EXIT_CODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"MetaForge {__version__}")
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="increase log verbosity (use -vv for debug)",
    )
    parser.add_argument(
        "-q", "--quiet", action="store_true", help="only report errors"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    show = subparsers.add_parser("show", help="print metadata for a file")
    _add_file(show)
    show.add_argument("--json", action="store_true", help="emit the machine-readable JSON document")
    show.add_argument("--no-hash", action="store_true", help="skip the SHA-256 checksum")
    show.add_argument("--group", action="append", help="only show this group (repeatable)")
    _add_password(show)
    show.set_defaults(func=cmd_show)

    set_cmd = subparsers.add_parser(
        "set", help="set one or more fields (missing fields are created)"
    )
    _add_file(set_cmd)
    set_cmd.add_argument(
        "assignments",
        nargs="+",
        metavar="FIELD VALUE | FIELD=VALUE",
        help="pairs to set; use FIELD=VALUE to include values starting with '-'",
    )
    set_cmd.add_argument(
        "--type",
        choices=[item.value for item in FieldType],
        help=(
            "type for fields created by this command; applies to every new "
            "field and all of their values must fit (existing fields keep their type)"
        ),
    )
    _add_save_options(set_cmd)
    set_cmd.set_defaults(func=cmd_set)

    delete = subparsers.add_parser("delete", help="delete one or more fields")
    _add_file(delete)
    delete.add_argument("fields", nargs="+", metavar="FIELD", help="field keys or names")
    _add_save_options(delete)
    delete.set_defaults(func=cmd_delete)

    strip = subparsers.add_parser("strip", help="remove all document metadata")
    _add_file(strip)
    strip.add_argument(
        "--tracked",
        action="store_true",
        help="DOCX: accept tracked changes (insertions kept, deletions dropped)",
    )
    strip.add_argument(
        "--comments", action="store_true", help="DOCX: remove comments and comment markers"
    )
    _add_save_options(strip)
    strip.set_defaults(func=cmd_strip)

    export = subparsers.add_parser("export", help="write metadata as JSON")
    _add_file(export)
    export.add_argument(
        "output",
        nargs="?",
        type=Path,
        help="output file (default: stdout; use '-' for stdout)",
    )
    _add_password(export)
    export.set_defaults(func=cmd_export)

    import_cmd = subparsers.add_parser(
        "import", help="apply a JSON metadata document and save"
    )
    _add_file(import_cmd)
    import_cmd.add_argument("json_file", type=Path, help="JSON produced by 'metaforge export'")
    _add_save_options(import_cmd)
    import_cmd.set_defaults(func=cmd_import)

    return parser


def _add_file(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("file", type=Path, help="input file")


def _add_password(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--password",
        help="password for an encrypted PDF (or set METAFORGE_PASSWORD)",
    )


def _add_save_options(parser: argparse.ArgumentParser) -> None:
    _add_password(parser)
    parser.add_argument(
        "--output",
        type=Path,
        help="save a copy here instead of editing the input file",
    )
    parser.add_argument(
        "--no-backup", action="store_true", help="do not create filename.ext.bak"
    )
    parser.add_argument(
        "--no-verify", action="store_true", help="skip re-reading the saved file"
    )
    parser.add_argument(
        "--no-hash",
        action="store_true",
        help="skip the SHA-256 checksum while verifying",
    )


# ----------------------------------------------------------------------- helpers
def _setup_logging(args: argparse.Namespace) -> None:
    if args.quiet:
        level = logging.ERROR
    elif args.verbose >= 2:
        level = logging.DEBUG
    elif args.verbose == 1:
        level = logging.INFO
    else:
        level = logging.WARNING
    logging.basicConfig(
        level=level,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
    )


def _password(args: argparse.Namespace) -> str | None:
    return args.password or os.environ.get("METAFORGE_PASSWORD") or None


def _load(
    service: MetaForgeService,
    path: Path,
    args: argparse.Namespace,
    *,
    compute_hash: bool = True,
) -> Session:
    """Load a file, prompting once for a password when running interactively."""

    password = _password(args)
    explicit = password is not None
    last_error: MetaForgeError | None = None
    for _attempt in range(3):
        try:
            return service.load(path, password=password, compute_hash=compute_hash)
        except PasswordRequiredError as exc:
            last_error = exc
            if explicit or not sys.stdin.isatty():
                raise
            entered = getpass.getpass(f"Password for {path.name}: ")
            if not entered:
                raise
            password = entered
        except WrongPasswordError as exc:
            last_error = exc
            if explicit or not sys.stdin.isatty():
                raise
            entered = getpass.getpass("Password rejected; try again: ")
            if not entered:
                raise
            password = entered
    if last_error is not None:
        raise last_error
    raise PasswordRequiredError("password required", path=path)


def _save_options(args: argparse.Namespace) -> SaveOptions:
    mode = "copy" if getattr(args, "output", None) is not None else "inplace"
    return SaveOptions(
        mode=mode,
        output=getattr(args, "output", None),
        backup=not getattr(args, "no_backup", False),
        password=_password(args),
        verify=not getattr(args, "no_verify", False),
        compute_hash=not getattr(args, "no_hash", False),
    )


def _print_warnings(warnings: Sequence[str]) -> None:
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)


def _format_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        import base64

        return f"base64:{base64.b64encode(value).decode('ascii')}"
    text = str(value)
    return text.replace("\r\n", "\n").replace("\n", "\\n")


def _finish_save(service: MetaForgeService, session: Session, args: argparse.Namespace) -> int:
    was_dirty = session.is_dirty()
    was_strip = session.strip_requested
    result = service.save(session, _save_options(args))
    _print_warnings(result.warnings)
    if not result.verification.ok:
        for mismatch in result.verification.mismatches:
            print(
                "verification mismatch: {key} expected {expected!r} got {actual!r}{note}".format(
                    key=mismatch["key"],
                    expected=mismatch["expected"],
                    actual=mismatch["actual"],
                    note=f" ({mismatch['note']})" if mismatch.get("note") else "",
                ),
                file=sys.stderr,
            )
        raise VerificationError(
            f"verification failed after saving {result.target}",
            path=result.target,
        )
    if not args.quiet:
        if not was_dirty:
            print("No changes to save.")
        elif result.changes:
            counts: dict[str, int] = {}
            for change in result.changes:
                counts[change.kind] = counts.get(change.kind, 0) + 1
            summary = ", ".join(f"{kind} {count}" for kind, count in sorted(counts.items()))
            print(f"Saved {result.target} ({summary})")
        elif was_strip:
            print(f"Saved {result.target} (metadata stripped)")
        else:
            print(f"Saved {result.target}")
        if result.backup is not None:
            print(f"Backup: {result.backup}")
    return EXIT_OK


def _parse_assignments(
    values: Sequence[str], field_type: FieldType | None
) -> list[tuple[str, Any, FieldType | None]]:
    """Parse alternating FIELD VALUE arguments and self-contained KEY=VALUE items."""

    result: list[tuple[str, Any, FieldType | None]] = []
    index = 0
    while index < len(values):
        item = values[index]
        if "=" in item:
            key, _, value = item.partition("=")
            index += 1
        else:
            if index + 1 >= len(values):
                raise UsageError(
                    f"missing value for {item!r}; use FIELD VALUE or FIELD=VALUE"
                )
            key, value = item, values[index + 1]
            index += 2
        if not key.strip():
            raise UsageError("field name cannot be empty")
        result.append((key, value, field_type))
    return result


# --------------------------------------------------------------------- commands
def cmd_show(args: argparse.Namespace) -> int:
    service = MetaForgeService()
    session = _load(service, args.file, args, compute_hash=not args.no_hash)
    meta = session.working
    _print_warnings(meta.warnings)

    if args.json:
        print(meta.to_json())
        return EXIT_OK

    header = f"{args.file}  [{meta.handler_id}]"
    if args.group:
        wanted = {name.casefold() for name in args.group}
        groups = [g for g in meta.groups() if g.casefold() in wanted]
    else:
        groups = meta.groups()
    if not args.quiet:
        print(header)
        if session.is_dirty():
            print(f"staged changes: {len(session.changes())}")
        print("")
    for group in groups:
        print(f"[{group}]")
        for field in meta.by_group(group):
            flags = ""
            if not field.editable:
                flags += "  (read-only)"
            if field.deleted:
                flags += "  (staged for deletion)"
            print(
                f"  {field.name} = {_format_value(field.value)}"
                f"  [{field.type.value}]{flags}"
            )
        print("")
    if not groups:
        print("No metadata fields matched.", file=sys.stderr)
    return EXIT_OK


def cmd_set(args: argparse.Namespace) -> int:
    service = MetaForgeService()
    assignments = _parse_assignments(
        args.assignments, FieldType(args.type) if args.type else None
    )
    session = _load(service, args.file, args)
    for key, value, field_type in assignments:
        session.set_field(key, value, field_type)
    return _finish_save(service, session, args)


def cmd_delete(args: argparse.Namespace) -> int:
    service = MetaForgeService()
    session = _load(service, args.file, args)
    for key in args.fields:
        session.delete_field(key)
    return _finish_save(service, session, args)


def cmd_strip(args: argparse.Namespace) -> int:
    service = MetaForgeService()
    session = _load(service, args.file, args)
    session.strip_all(tracked_changes=args.tracked, comments=args.comments)
    return _finish_save(service, session, args)


def cmd_export(args: argparse.Namespace) -> int:
    service = MetaForgeService()
    session = _load(service, args.file, args)
    if args.output is None or str(args.output) == "-":
        print(session.working.to_json())
        return EXIT_OK
    path = service.export_json(session, args.output)
    if not args.quiet:
        print(f"Wrote {path}")
    return EXIT_OK


def cmd_import(args: argparse.Namespace) -> int:
    service = MetaForgeService()
    session = _load(service, args.file, args)
    report = service.import_json(session, args.json_file)
    _print_warnings(report.warnings)
    if not args.quiet:
        print(f"Imported {report.applied} field(s), skipped {report.skipped}")
    return _finish_save(service, session, args)


# ------------------------------------------------------------------------- main
def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args)
    try:
        return int(args.func(args))
    except MetaForgeError as exc:
        print(f"metaforge: {exc}", file=sys.stderr)
        logger.debug("expected failure", exc_info=True)
        return exc.exit_code
    except KeyboardInterrupt:
        print("metaforge: interrupted", file=sys.stderr)
        return 130
    except BrokenPipeError:
        return EXIT_OK
    except Exception as exc:  # pragma: no cover - defensive top-level guard
        print(f"metaforge: unexpected error: {exc}", file=sys.stderr)
        if args.verbose:
            logger.exception("unexpected error")
        return EXIT_UNEXPECTED


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
