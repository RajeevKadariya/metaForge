"""Python source metadata handler.

Python has no metadata container, so MetaForge treats module docstrings,
shebangs, PEP 263 encoding cookies, ``__dunder__`` assignments and
``# Author:`` style header comments as metadata.  Edits are located with the
``ast`` module and applied as text-range replacements, which preserves the
surrounding formatting, comments and line endings.
"""

from __future__ import annotations

import ast
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .base import Handler, WriteOptions
from .errors import CorruptFileError, ValidationError
from .models import (
    GROUP_CUSTOM,
    GROUP_DOCUMENT,
    GROUP_STATISTICS,
    FieldType,
    MetadataField,
    MetadataSet,
)
logger = logging.getLogger(__name__)

_DUNDER_RE = re.compile(r"^__[A-Za-z0-9_]+__$")
_CODING_RE = re.compile(rb"^[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)")
_CODING_TEXT_RE = re.compile(r"^[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)")
_HEADER_RE = re.compile(
    r"^(?P<prefix>[ \t]*#[ \t]*)(?P<label>[A-Za-z][A-Za-z0-9 _-]{1,30}?)"
    r"(?P<sep>[ \t]*:[ \t]*)(?P<value>.*?)(?P<eol>\r\n|\r|\n)?$"
)
_HEADER_LABELS = {
    "author",
    "created",
    "copyright",
    "license",
    "licence",
    "email",
    "version",
    "maintainer",
    "company",
    "date",
    "contact",
    "updated",
    "description",
    "website",
    "repository",
    "homepage",
    "status",
}
_UTF8 = "utf-8"


@dataclass
class DecodedSource:
    text: str
    encoding: str
    bom: bool
    declared: str | None
    newline: str
    warning: str | None = None


def decode_python_source(data: bytes, *, path: Path | None = None) -> DecodedSource:
    """Decode Python bytes honouring BOMs and PEP 263 declarations.

    Falls back to latin-1 (with a warning) when no declaration exists and the
    bytes are not valid UTF-8, so arbitrary legacy files remain viewable.
    """

    declared: str | None = None
    for line in data.splitlines()[:2]:
        match = _CODING_RE.match(line)
        if match:
            declared = match.group(1).decode("ascii", errors="replace")
            break

    bom = data.startswith(b"\xef\xbb\xbf")
    warning: str | None = None
    encoding = declared or ("utf-8-sig" if bom else "utf-8")
    normalized = encoding.lower().replace("_", "-")
    if normalized in {"utf-8", "utf8"} and bom:
        encoding = "utf-8-sig"
    if normalized in {"latin-1", "latin1", "iso-8859-1"}:
        encoding = "latin-1"

    try:
        text = data.decode(encoding)
    except (UnicodeDecodeError, LookupError) as exc:
        if declared:
            raise CorruptFileError(
                f"declared encoding {declared!r} cannot decode the file: {exc}",
                path=path,
            ) from exc
        try:
            text = data.decode("utf-8-sig")
            encoding = "utf-8-sig"
        except UnicodeDecodeError:
            text = data.decode("latin-1")
            encoding = "latin-1"
            warning = (
                "File is not valid UTF-8 and has no PEP 263 encoding declaration; "
                "it was decoded as latin-1 and will be written back as latin-1."
            )

    if "\r\n" in text:
        newline = "\r\n"
    elif "\r" in text:
        newline = "\r"
    else:
        newline = "\n"
    return DecodedSource(
        text=text,
        encoding=encoding,
        bom=bom or encoding.lower() == "utf-8-sig",
        declared=declared,
        newline=newline,
        warning=warning,
    )


class PyHandler(Handler):
    """Read and rewrite Python module metadata without disturbing code."""

    handler_id = "py"
    display_name = "Python source"
    extensions = (".py",)
    can_add_fields = True

    @classmethod
    def sniff(cls, path: Path, head: bytes) -> bool:
        return head.startswith(b"#!") and b"python" in head[:200].lower()

    # ------------------------------------------------------------------ reading
    def read(self, path: Path, *, password: str | None = None) -> MetadataSet:
        path = Path(path)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise CorruptFileError(f"cannot read Python file: {exc}", path=path) from exc

        source = decode_python_source(data, path=path)
        text = source.text
        lines = text.splitlines(keepends=True)
        meta = MetadataSet(path=path, handler_id=self.handler_id)
        meta.extras["encoding"] = source.encoding
        meta.extras["bom"] = source.bom
        meta.extras["declared_encoding"] = source.declared
        meta.extras["newline"] = source.newline
        if source.warning:
            meta.warnings.append(source.warning)

        syntax_ok = True
        tree: ast.Module | None = None
        try:
            tree = ast.parse(text, filename=str(path))
        except SyntaxError as exc:
            syntax_ok = False
            meta.warnings.append(
                f"Python syntax error on line {exc.lineno}: {exc.msg}. "
                "Metadata is shown read-only until the source parses."
            )
        meta.extras["syntax_ok"] = syntax_ok

        declared = source.declared
        if declared:
            meta.add(
                MetadataField(
                    name="Encoding declaration",
                    value=declared,
                    group=GROUP_DOCUMENT,
                    editable=False,
                    source="PEP 263 cookie",
                    note=(
                        "The encoding declaration is read-only; changing it requires "
                        "re-encoding the whole file. Detected encoding: " + source.encoding
                    ),
                    key="py.encoding_declaration",
                )
            )
        meta.add(
            MetadataField(
                name="Detected encoding",
                value=source.encoding,
                group=GROUP_DOCUMENT,
                editable=False,
                source="BOM/PEP 263",
                note="Encoding used when reading and writing this file",
                key="py.encoding",
            )
        )

        if lines and lines[0].startswith("#!"):
            meta.add(
                MetadataField(
                    name="Shebang",
                    value=lines[0].rstrip("\r\n"),
                    group=GROUP_DOCUMENT,
                    editable=syntax_ok,
                    source="line 1",
                    note="Interpreter line; deleting it removes line 1",
                    key="py.shebang",
                )
            )

        docstring_node: ast.Expr | None = None
        if tree is not None and tree.body:
            first = tree.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                docstring_node = first
                meta.add(
                    MetadataField(
                        name="Module docstring",
                        value=first.value.value,
                        group=GROUP_DOCUMENT,
                        editable=True,
                        source="ast",
                        note="Editing rewrites only the docstring literal; code formatting is preserved",
                        key="py.docstring",
                    )
                )

        if tree is not None:
            self._read_dunders(tree, meta)
        elif not syntax_ok:
            self._read_dunders_fallback(lines, meta)

        skip_lines = set()
        if docstring_node is not None:
            skip_lines = set(
                range(docstring_node.lineno, (docstring_node.end_lineno or docstring_node.lineno) + 1)
            )
        self._read_header_comments(lines, meta, editable=syntax_ok, skip_lines=skip_lines)
        self._read_stats(tree, text, meta, syntax_ok=syntax_ok)
        meta.raw["Source header"] = "".join(lines[:80])
        return meta

    def _read_dunders(self, tree: ast.Module, meta: MetadataSet) -> None:
        seen: dict[str, int] = {}
        for node in tree.body:
            target: ast.expr | None = None
            value: ast.Constant | None = None
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                if isinstance(node.value, ast.Constant):
                    value = node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                target = node.target
                if isinstance(node.value, ast.Constant):
                    value = node.value
            if not isinstance(target, ast.Name) or value is None:
                continue
            name = target.id
            if not _DUNDER_RE.match(name):
                continue
            raw_value = value.value
            if isinstance(raw_value, bool):
                ftype = FieldType.BOOLEAN
            elif isinstance(raw_value, int):
                ftype = FieldType.INTEGER
            elif isinstance(raw_value, float):
                ftype = FieldType.FLOAT
            elif isinstance(raw_value, str):
                ftype = FieldType.STRING
            else:
                continue
            seen[name] = seen.get(name, 0) + 1
            if seen[name] > 1:
                # Duplicate module-level assignment: keep the first field, the
                # last assignment still wins at import time.  Mark it so the
                # user knows the file is unusual.
                existing = meta.get(f"py.dunder.{name}")
                if existing is not None and existing.note:
                    existing.note += "; duplicate assignment later in the file"
                continue
            note = "Top-level dunder assignment, edited in place with ast positions"
            meta.add(
                MetadataField(
                    name=name,
                    value=raw_value,
                    type=ftype,
                    group=GROUP_CUSTOM,
                    editable=True,
                    source="ast",
                    note=note,
                    key=f"py.dunder.{name}",
                )
            )

    def _read_dunders_fallback(self, lines: list[str], meta: MetadataSet) -> None:
        pattern = re.compile(
            r"^[ \t]*(?P<name>__[A-Za-z0-9_]+__)[ \t]*(?::[^=\n]+)?=[ \t]*(?P<value>.+?)"
            r"(?:[ \t]*#.*)?(?:\r\n|\r|\n)?$"
        )
        for lineno, line in enumerate(lines[:50], start=1):
            match = pattern.match(line)
            if not match:
                continue
            name = match.group("name")
            if meta.get(f"py.dunder.{name}"):
                continue
            try:
                value = ast.literal_eval(match.group("value").strip())
            except (ValueError, SyntaxError):
                continue
            if isinstance(value, bool):
                ftype = FieldType.BOOLEAN
            elif isinstance(value, int):
                ftype = FieldType.INTEGER
            elif isinstance(value, float):
                ftype = FieldType.FLOAT
            elif isinstance(value, str):
                ftype = FieldType.STRING
            else:
                continue
            meta.add(
                MetadataField(
                    name=name,
                    value=value,
                    type=ftype,
                    group=GROUP_CUSTOM,
                    editable=False,
                    source="regex",
                    note=f"Fallback match on line {lineno}; read-only because the file has syntax errors",
                    key=f"py.dunder.{name}",
                )
            )

    def _read_header_comments(
        self,
        lines: list[str],
        meta: MetadataSet,
        *,
        editable: bool,
        skip_lines: set[int] | None = None,
    ) -> None:
        skip_lines = skip_lines or set()
        for index, line in enumerate(lines[:60], start=1):
            if index in skip_lines:
                continue
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                break
            match = _HEADER_RE.match(line.rstrip("\r\n"))
            if not match:
                continue
            label = match.group("label").strip()
            if label.casefold() not in _HEADER_LABELS:
                continue
            meta.add(
                MetadataField(
                    name=f"{label} (header comment)",
                    value=match.group("value"),
                    group=GROUP_CUSTOM,
                    editable=editable,
                    source=f"line {index}",
                    note=f"Comment on line {index}; only the value text is rewritten",
                    key=f"py.comment.{index}",
                )
            )

    def _read_stats(
        self, tree: ast.Module | None, text: str, meta: MetadataSet, *, syntax_ok: bool
    ) -> None:
        lines = text.splitlines()
        blank = sum(1 for line in lines if not line.strip())
        stats: list[tuple[str, Any, FieldType, str]] = [
            ("Line count", len(lines), FieldType.INTEGER, "splitlines() count"),
            ("Non-blank lines", len(lines) - blank, FieldType.INTEGER, ""),
        ]
        if tree is not None:
            functions = [
                node.name
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            classes = [node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
            imports: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imports.extend(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    module = "." * node.level + (node.module or "")
                    names = ", ".join(alias.name for alias in node.names)
                    imports.append(f"{module} ({names})")
            seen: set[str] = set()
            unique_imports = [item for item in imports if not (item in seen or seen.add(item))]
            stats.extend(
                [
                    ("Function count", len(functions), FieldType.INTEGER, "including methods"),
                    ("Class count", len(classes), FieldType.INTEGER, ""),
                    ("Functions", ", ".join(functions) if functions else "none", FieldType.STRING, ""),
                    ("Classes", ", ".join(classes) if classes else "none", FieldType.STRING, ""),
                    (
                        "Imports",
                        ", ".join(unique_imports) if unique_imports else "none",
                        FieldType.STRING,
                        "Modules imported at any level",
                    ),
                ]
            )
        stats.append(
            ("Syntax valid", syntax_ok, FieldType.BOOLEAN, "ast.parse() result")
        )
        for name, value, ftype, note in stats:
            meta.add(
                MetadataField(
                    name=name,
                    value=value,
                    type=ftype,
                    group=GROUP_STATISTICS,
                    editable=False,
                    source="ast/text",
                    note=note or None,
                    key=f"py.stat.{re.sub(r'[^a-z0-9]+', '_', name.casefold())}",
                )
            )

    # ------------------------------------------------------------------ writing
    def write(self, meta: MetadataSet, options: WriteOptions) -> None:
        path = Path(meta.path)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise CorruptFileError(f"cannot read Python file: {exc}", path=path) from exc
        source = decode_python_source(data, path=path)
        text = source.text
        lines = text.splitlines(keepends=True)
        starts = self._line_starts(lines)

        try:
            tree = ast.parse(text, filename=str(path))
        except SyntaxError as exc:
            raise ValidationError(
                f"cannot rewrite a Python file that does not parse "
                f"(line {exc.lineno}: {exc.msg})"
            ) from exc

        edits: list[tuple[int, int, str]] = []

        def offset(lineno: int, byte_col: int) -> int:
            return self._offset(lines, starts, lineno, byte_col)

        def node_value_range(node: ast.AST) -> tuple[int, int]:
            value = getattr(node, "value", None)
            if value is None or not hasattr(value, "lineno"):
                return (offset(node.lineno, node.col_offset), offset(node.end_lineno, node.end_col_offset))
            return (
                offset(value.lineno, value.col_offset),
                offset(value.end_lineno, value.end_col_offset),
            )

        dunder_nodes = self._dunder_nodes(tree)
        docstring = self._docstring_node(tree)
        docstring_lines = set()
        if docstring is not None:
            docstring_lines = set(
                range(docstring.lineno, (docstring.end_lineno or docstring.lineno) + 1)
            )
        header_entries = self._header_entries(text, skip_lines=docstring_lines)

        if options.strip:
            for nodes in dunder_nodes.values():
                for node in nodes:
                    edits.append(self._delete_statement(lines, starts, text, node))
            for lineno, _label, _value, _start, _end in header_entries:
                edits.append(self._delete_line(lines, starts, lineno))
        else:
            new_dunders: list[MetadataField] = []
            new_headers: list[MetadataField] = []
            new_docstring: MetadataField | None = None
            new_shebang: MetadataField | None = None

            for field in meta.fields:
                kind = field.change_kind
                if kind is None:
                    continue
                if field.key.startswith("py.dunder."):
                    name = field.key[len("py.dunder.") :]
                    if not _DUNDER_RE.match(name):
                        raise ValidationError(f"invalid dunder name {name!r}", field=field.name)
                    nodes = dunder_nodes.get(name, [])
                    if kind == "add":
                        new_dunders.append(field)
                        continue
                    if not nodes:
                        raise ValidationError(
                            f"{name} is no longer present in the file", field=field.name
                        )
                    if kind == "delete":
                        for node in nodes:
                            edits.append(
                                self._delete_statement(lines, starts, text, node)
                            )
                        continue
                    node = nodes[0]
                    start, end = node_value_range(node)
                    edits.append((start, end, self._literal(field)))
                elif field.key == "py.docstring":
                    if kind == "add":
                        new_docstring = field
                        continue
                    if docstring is None:
                        raise ValidationError(
                            "module docstring is no longer present", field=field.name
                        )
                    start = offset(docstring.lineno, docstring.col_offset)
                    end = offset(docstring.end_lineno, docstring.end_col_offset)
                    if kind == "delete":
                        edits.append((start, end, ""))
                    else:
                        original = text[start:end]
                        edits.append(
                            (start, end, self._format_docstring(str(field.value), original))
                        )
                elif field.key == "py.shebang":
                    if kind == "add":
                        new_shebang = field
                        continue
                    if not lines or not lines[0].startswith("#!"):
                        raise ValidationError(
                            "shebang line is no longer present", field=field.name
                        )
                    start = starts[0]
                    end = len(lines[0])
                    if kind == "delete":
                        edits.append((start, end, ""))
                    else:
                        value = str(field.value).strip()
                        if not value.startswith("#!"):
                            raise ValidationError(
                                "shebang must start with '#!'", field=field.name
                            )
                        eol = self._line_ending(lines[0], source.newline)
                        edits.append((start, end, value + eol))
                elif field.key.startswith("py.comment."):
                    if field.key.startswith("py.comment.new."):
                        if kind != "delete":
                            new_headers.append(field)
                        continue
                    try:
                        lineno = int(field.key.rsplit(".", 1)[1])
                    except ValueError:
                        continue
                    match_entry = next(
                        (entry for entry in header_entries if entry[0] == lineno), None
                    )
                    if match_entry is None:
                        raise ValidationError(
                            f"header comment line {lineno} is no longer present",
                            field=field.name,
                        )
                    entry_lineno, _label, _value, value_start, value_end = match_entry
                    if kind == "delete":
                        edits.append(self._delete_line(lines, starts, entry_lineno))
                    else:
                        edits.append((value_start, value_end, str(field.value)))

            # Insertion points (computed against the original text).
            after_code_header = self._after_shebang_coding(lines)
            if header_entries:
                header_end = self._line_end_offset(
                    lines, starts, text, header_entries[-1][0]
                )
            elif docstring is not None:
                header_end = self._line_end_offset(
                    lines, starts, text, docstring.end_lineno
                )
            else:
                header_end = (
                    self._line_end_offset(lines, starts, text, after_code_header)
                    if after_code_header
                    else 0
                )
            if docstring is not None:
                base_offset = self._line_end_offset(
                    lines, starts, text, docstring.end_lineno
                )
            elif header_entries:
                base_offset = self._line_end_offset(
                    lines, starts, text, header_entries[-1][0]
                )
            elif after_code_header == 0:
                base_offset = 0
            else:
                base_offset = self._line_end_offset(
                    lines, starts, text, after_code_header
                )
            base_offset = header_end
            docstring_offset = (
                starts[after_code_header]
                if after_code_header < len(starts)
                else len(text)
            )

            if new_shebang is not None:
                value = str(new_shebang.value).strip()
                if not value.startswith("#!"):
                    raise ValidationError("shebang must start with '#!'", field=new_shebang.name)
                edits.append(
                    (0, 0, value + source.newline)
                )
            if new_docstring is not None:
                literal = self._format_docstring(str(new_docstring.value), "")
                edits.append(
                    self._line_insertion(
                        text, docstring_offset, literal, source.newline
                    )
                )
            if new_headers:
                pieces = []
                for field in new_headers:
                    label = self._header_label_for(field, meta)
                    value = str(field.value).replace("\r", " ").replace("\n", " ")
                    pieces.append(f"# {label}: {value}")
                insertion = source.newline.join(pieces) + source.newline
                edits.append(self._line_insertion(text, header_end, insertion, source.newline))
            if new_dunders:
                pieces = []
                for field in new_dunders:
                    name = field.key[len("py.dunder.") :]
                    pieces.append(f"{name} = {self._literal(field)}")
                insertion = source.newline.join(pieces) + source.newline
                edits.append(self._line_insertion(text, base_offset, insertion, source.newline))

        result = self._apply_edits(text, edits)
        try:
            ast.parse(result, filename=str(path))
        except SyntaxError as exc:
            raise ValidationError(
                f"edit would make the Python source invalid (line {exc.lineno}: {exc.msg}); "
                "no file was written"
            ) from exc

        try:
            encoded = result.encode(source.encoding)
        except (UnicodeEncodeError, LookupError) as exc:
            raise ValidationError(
                f"result cannot be encoded as {source.encoding}: {exc}"
            ) from exc
        try:
            options.output.write_bytes(encoded)
        except OSError as exc:
            raise CorruptFileError(f"failed to write Python file: {exc}", path=path) from exc
        logger.info("wrote Python metadata to %s", options.output)

    # ------------------------------------------------------------- edit helpers
    @staticmethod
    def _line_starts(lines: list[str]) -> list[int]:
        starts = []
        position = 0
        for line in lines:
            starts.append(position)
            position += len(line)
        return starts

    @staticmethod
    def _offset(lines: list[str], starts: list[int], lineno: int, byte_col: int) -> int:
        if lineno < 1 or lineno > len(lines):
            return starts[-1] + len(lines[-1]) if lines else 0
        line = lines[lineno - 1]
        prefix_bytes = line.encode("utf-8")[:byte_col]
        prefix = prefix_bytes.decode("utf-8", errors="ignore")
        return starts[lineno - 1] + len(prefix)

    def _delete_statement(
        self,
        lines: list[str],
        starts: list[int],
        text: str,
        node: ast.AST,
    ) -> tuple[int, int, str]:
        start_line = node.lineno
        end_line = node.end_lineno or start_line
        start_col = self._offset(lines, starts, start_line, node.col_offset)
        end_col = self._offset(lines, starts, end_line, node.end_col_offset)
        prefix = text[starts[start_line - 1] : start_col]
        line_end = starts[end_line - 1] + len(lines[end_line - 1])
        suffix = text[end_col:line_end].rstrip("\r\n")
        if prefix.strip() or (suffix.strip() and not suffix.strip().startswith("#")):
            raise ValidationError(
                "cannot safely delete an assignment that shares a line with other code "
                f"(line {start_line})"
            )
        return (starts[start_line - 1], line_end, "")

    @staticmethod
    def _delete_line(lines: list[str], starts: list[int], lineno: int) -> tuple[int, int, str]:
        if lineno < 1 or lineno > len(lines):
            return (0, 0, "")
        start = starts[lineno - 1]
        end = start + len(lines[lineno - 1])
        return (start, end, "")

    @staticmethod
    def _line_end_offset(
        lines: list[str], starts: list[int], text: str, lineno: int
    ) -> int:
        if not lines:
            return 0
        lineno = max(1, min(lineno, len(lines)))
        return starts[lineno - 1] + len(lines[lineno - 1])

    @staticmethod
    def _line_insertion(
        text: str, offset: int, content: str, newline: str
    ) -> tuple[int, int, str]:
        prefix = ""
        if offset > 0 and text[offset - 1] not in "\r\n":
            prefix = newline
        if content and not content.endswith(("\n", "\r")):
            content += newline
        return (offset, offset, prefix + content)

    @staticmethod
    def _apply_edits(text: str, edits: list[tuple[int, int, str]]) -> str:
        indexed = list(enumerate(edits))
        for _index, (start, end, replacement) in sorted(
            indexed,
            key=lambda item: (item[1][0], item[1][1], item[0]),
            reverse=True,
        ):
            text = text[:start] + replacement + text[end:]
        return text

    @staticmethod
    def _line_ending(line: str, default: str) -> str:
        if line.endswith("\r\n"):
            return "\r\n"
        if line.endswith("\n"):
            return "\n"
        if line.endswith("\r"):
            return "\r"
        return default

    @staticmethod
    def _literal(field: MetadataField) -> str:
        if field.type is FieldType.INTEGER:
            return str(int(field.value))
        if field.type is FieldType.FLOAT:
            return repr(float(field.value))
        if field.type is FieldType.BOOLEAN:
            return "True" if str(field.value).lower() in {"true", "1", "yes"} else "False"
        return repr(str(field.value))

    @staticmethod
    def _format_docstring(text: str, original: str) -> str:
        raw_prefix = ""
        prefix_match = re.match(r"(?i)^([rubf]*)", original)
        trailing_backslashes = len(text) - len(text.rstrip("\\"))
        if (
            prefix_match
            and "r" in prefix_match.group(1).lower()
            and trailing_backslashes % 2 == 0
        ):
            raw_prefix = "r"
        body = text if raw_prefix else text.replace("\\", "\\\\")
        for delimiter in ('"""', "'''"):
            if delimiter not in body:
                return f"{raw_prefix}{delimiter}{body}{delimiter}"
        return repr(text)

    @staticmethod
    def _dunder_nodes(tree: ast.Module) -> dict[str, list[ast.Assign | ast.AnnAssign]]:
        result: dict[str, list[ast.Assign | ast.AnnAssign]] = {}
        for node in tree.body:
            target = None
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
            elif isinstance(node, ast.AnnAssign):
                target = node.target
            if isinstance(target, ast.Name) and _DUNDER_RE.match(target.id):
                if not isinstance(node, ast.Assign) and not isinstance(node, ast.AnnAssign):
                    continue
                value = getattr(node, "value", None)
                if isinstance(value, ast.Constant) and isinstance(
                    value.value, (str, int, float, bool)
                ):
                    result.setdefault(target.id, []).append(node)
        return result

    @staticmethod
    def _docstring_node(tree: ast.Module) -> ast.Expr | None:
        if not tree.body:
            return None
        first = tree.body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            return first
        return None

    @staticmethod
    def _header_entries(
        text: str, *, skip_lines: set[int] | None = None
    ) -> list[tuple[int, str, str, int, int]]:
        entries: list[tuple[int, str, str, int, int]] = []
        skip_lines = skip_lines or set()
        line_offset = 0
        for lineno, line in enumerate(text.splitlines(keepends=True)[:60], start=1):
            if lineno in skip_lines:
                line_offset += len(line)
                continue
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                break
            match = _HEADER_RE.match(line.rstrip("\r\n"))
            if match and match.group("label").strip().casefold() in _HEADER_LABELS:
                value_start = line_offset + match.start("value")
                value_end = line_offset + match.end("value")
                entries.append(
                    (lineno, match.group("label").strip(), match.group("value"),
                     value_start, value_end)
                )
            line_offset += len(line)
        return entries

    @staticmethod
    def _after_shebang_coding(lines: list[str]) -> int:
        index = 0
        if lines and lines[0].startswith("#!"):
            index = 1
        if index < len(lines) and index < 2 and _CODING_TEXT_RE.match(lines[index]):
            index += 1
        return index

    @staticmethod
    def _header_end_offset(lines: list[str], starts: list[int], text: str) -> int:
        end = 0
        for index, line in enumerate(lines[:60], start=1):
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                break
            end = starts[index - 1] + len(line)
        return end

    @staticmethod
    def _header_label_for(field: MetadataField, meta: MetadataSet) -> str:
        mapping = meta.extras.get("py_new_headers", {})
        label = mapping.get(field.key)
        if label:
            return str(label)
        name = field.name.replace("(header comment)", "").strip()
        name = re.sub(r"[^A-Za-z0-9 _-]+", "", name).strip()
        return name or "Author"

    # ---------------------------------------------------------------- add/strip
    def add_field(
        self,
        meta: MetadataSet,
        name: str,
        value: Any,
        field_type: FieldType | None = None,
    ) -> MetadataField:
        raw = name.strip()
        if not raw:
            raise ValidationError("field name cannot be empty")
        if _DUNDER_RE.match(raw):
            key = f"py.dunder.{raw}"
            if meta.get(key):
                raise ValidationError(f"field {raw} already exists")
            ftype = field_type or self._infer_type(value)
            field = MetadataField(
                name=raw,
                value=value,
                type=ftype,
                group=GROUP_CUSTOM,
                editable=True,
                source="ast",
                note="New module-level dunder, inserted as source text",
                key=key,
                is_new=True,
            )
            field.original = None
            meta.add(field)
            return field
        if raw.casefold() in {"module docstring", "docstring"}:
            if meta.get("py.docstring"):
                raise ValidationError("module docstring already exists")
            field = MetadataField(
                name="Module docstring",
                value=str(value),
                group=GROUP_DOCUMENT,
                editable=True,
                source="ast",
                note="New module docstring; inserted after the shebang/coding lines",
                key="py.docstring",
                is_new=True,
            )
            field.original = None
            meta.add(field)
            return field
        if raw.casefold() == "shebang":
            if meta.get("py.shebang"):
                raise ValidationError("shebang already exists")
            field = MetadataField(
                name="Shebang",
                value=str(value),
                group=GROUP_DOCUMENT,
                editable=True,
                source="line 1",
                key="py.shebang",
                is_new=True,
            )
            field.original = None
            meta.add(field)
            return field
        label = raw.lstrip("#").strip()
        if label.casefold() in _HEADER_LABELS:
            slug = re.sub(r"[^a-z0-9]+", "_", label.casefold()).strip("_")
            key = f"py.comment.new.{slug}"
            field = MetadataField(
                name=f"{label} (header comment)",
                value=str(value),
                group=GROUP_CUSTOM,
                editable=True,
                source="new comment",
                note="New header comment inserted at the end of the header block",
                key=key,
                is_new=True,
            )
            field.original = None
            meta.extras.setdefault("py_new_headers", {})[key] = label
            meta.add(field)
            return field
        raise ValidationError(
            "Python fields must be a dunder (__author__), a header comment "
            "(# Author), the module docstring, or the shebang"
        )

    @staticmethod
    def _infer_type(value: Any) -> FieldType:
        if isinstance(value, bool):
            return FieldType.BOOLEAN
        if isinstance(value, int):
            return FieldType.INTEGER
        if isinstance(value, float):
            return FieldType.FLOAT
        return FieldType.STRING

    def strip_check(
        self,
        meta: MetadataSet,
        *,
        tracked: bool = False,
        comments: bool = False,
    ) -> list[str]:
        return [
            field.name
            for field in meta.fields
            if field.key.startswith(("py.dunder.", "py.comment."))
        ]

    def validate_field(self, field: MetadataField) -> None:
        """Check Python-specific constraints before the file is written."""

        if field.deleted:
            return
        if field.key == "py.shebang":
            value = str(field.value or "").strip()
            if not value.startswith("#!"):
                raise ValidationError(
                    "shebang must start with '#!'", field=field.name
                )
        elif field.key.startswith("py.dunder."):
            name = field.key[len("py.dunder.") :]
            if not _DUNDER_RE.match(name):
                raise ValidationError(
                    f"invalid dunder name {name!r}", field=field.name
                )
