"""Python source handler: in-place ast edits, encodings, line endings."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from metaforge.core.errors import CorruptFileError, ValidationError
from metaforge.core.service import MetaForgeService, SaveOptions


def test_read_metadata(sample_py: Path) -> None:
    session = MetaForgeService().load(sample_py)
    assert session.find("py.shebang").value == "#!/usr/bin/env python3"
    assert session.find("py.encoding_declaration").value == "utf-8"
    assert session.find("py.encoding").value == "utf-8"
    assert session.find("py.docstring").value == (
        "Old module docstring.\n\nIt has two paragraphs."
    )
    assert session.find("__author__").value == "Alice"
    assert session.find("__version__").value == "1.2.3"
    assert session.find("__license__").value == "MIT"
    assert session.find("py.stat.line_count").value > 20
    assert session.find("py.stat.function_count").value == 2
    assert session.find("py.stat.class_count").value == 1
    assert "greet" in session.find("py.stat.functions").value
    assert "Greeter" in session.find("py.stat.classes").value
    assert "os" in session.find("py.stat.imports").value
    assert session.find("py.stat.syntax_valid").value is True
    assert [f.value for f in session.working.fields if f.key.startswith("py.comment.")] == [
        "Alice",
        "2024-01-01",
        "MIT",
    ]
    assert "Source header" in session.working.raw


def test_edit_dunders_docstring_and_comments(sample_py: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_py)
    before_functions = session.find("py.stat.function_count").value

    session.set_field("__author__", "Bob")
    session.set_field("__version__", "2.0.0")
    session.set_field("py.docstring", 'New summary.\n\nWith a quote " and a backslash \\')
    session.set_field("Author (header comment)", "Carol")
    session.set_field("py.shebang", "#!/usr/bin/env python3.12")
    session.set_field("__maintainer__", "Dave")
    session.set_field("# Status", "stable")

    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches

    text = sample_py.read_text(encoding="utf-8")
    assert text.startswith('#!/usr/bin/env python3.12\n# -*- coding: utf-8 -*-\n"""New summary.')
    assert '# Author: Carol' in text
    assert "__author__ = 'Bob'" in text
    assert "__version__ = '2.0.0'" in text
    assert "__maintainer__ = 'Dave'" in text
    assert "# Status: stable" in text

    module = ast.parse(text)
    assert module.body[0].value.value == 'New summary.\n\nWith a quote " and a backslash \\'
    # Code is untouched apart from metadata.
    assert sample_py.read_text(encoding="utf-8").count("def greet") == 1
    assert before_functions == 2

    reloaded = service.load(sample_py)
    assert reloaded.find("__author__").value == "Bob"
    assert reloaded.find("__version__").value == "2.0.0"
    assert reloaded.find("__maintainer__").value == "Dave"
    assert reloaded.find("Module docstring").value == 'New summary.\n\nWith a quote " and a backslash \\'
    assert {f.name: f.value for f in reloaded.working.fields if f.key.startswith("py.comment.")}[
        "Author (header comment)"
    ] == "Carol"


def test_delete_dunder_and_header_comment(sample_py: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_py)
    session.delete_field("__license__")
    session.delete_field("Created (header comment)")
    session.delete_field("py.shebang")
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches
    text = sample_py.read_text(encoding="utf-8")
    assert "__license__" not in text
    assert "# Created:" not in text
    assert not text.startswith("#!")
    compile(text, str(sample_py), "exec")

    reloaded = service.load(sample_py)
    assert reloaded.find("__license__") is None
    assert all(
        "Created" not in f.name
        for f in reloaded.working.fields
        if f.key.startswith("py.comment.")
    )


def test_strip_removes_dunders_and_comments(sample_py: Path) -> None:
    service = MetaForgeService()
    session = service.load(sample_py)
    session.strip_all()
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches
    text = sample_py.read_text(encoding="utf-8")
    assert "__author__" not in text
    assert "__version__" not in text
    assert "# Author:" not in text
    assert "# License:" not in text
    # The module docstring is documentation; it is kept.
    assert '"""Old module docstring.' in text
    compile(text, str(sample_py), "exec")
    reloaded = service.load(sample_py)
    assert not [f for f in reloaded.working.fields if f.key.startswith(("py.dunder.", "py.comment."))]


def test_latin1_file_is_written_back_latin1(latin1_py: Path) -> None:
    service = MetaForgeService()
    session = service.load(latin1_py)
    assert session.find("py.encoding_declaration").value == "latin-1"
    assert session.find("__author__").value == "René"
    session.set_field("__author__", "Renée")
    session.set_field("Author (header comment)", "Renée")
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches
    data = latin1_py.read_bytes()
    assert b"Ren\xe9e" in data
    assert b"\\xe9" not in data
    data.decode("latin-1")


def test_non_utf8_without_declaration_gets_warning(tmp_path: Path) -> None:
    path = tmp_path / "legacy.py"
    path.write_bytes(b'# Author: Ren\xe9\n__author__ = "Ren\xe9"\nprint("caf\xe9")\n')
    session = MetaForgeService().load(path)
    assert session.find("py.encoding").value == "latin-1"
    assert any("latin-1" in warning for warning in session.working.warnings)
    session.set_field("__author__", "René")
    result = MetaForgeService().save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches
    assert path.read_bytes().decode("latin-1").count("René") >= 2


def test_crlf_line_endings_are_preserved(tmp_path: Path) -> None:
    path = tmp_path / "windows.py"
    path.write_bytes(
        b'# Author: Alice\r\n__author__ = "Alice"\r\n\r\ndef hello():\r\n    return "hi"\r\n'
    )
    service = MetaForgeService()
    session = service.load(path)
    session.set_field("__author__", "Bob")
    session.set_field("# Maintainer", "Carol")
    result = service.save(session, SaveOptions(backup=False))
    assert result.verification.ok, result.verification.mismatches
    data = path.read_bytes()
    assert b"\r\n" in data
    assert b"\n" not in data.replace(b"\r\n", b"")
    assert b"# Maintainer: Carol\r\n" in data
    compile(data.decode("utf-8"), str(path), "exec")


def test_syntax_error_is_read_only(tmp_path: Path) -> None:
    path = tmp_path / "broken.py"
    path.write_text('__author__ = "Alice"\n\ndef broken(:\n    pass\n', encoding="utf-8")
    service = MetaForgeService()
    session = service.load(path)
    assert session.find("py.stat.syntax_valid").value is False
    assert any("syntax error" in warning.lower() for warning in session.working.warnings)
    assert session.find("__author__").editable is False
    with pytest.raises(ValidationError):
        session.set_field("__author__", "Bob")
    session.strip_all()
    with pytest.raises(ValidationError):
        service.save(session, SaveOptions(backup=False))


def test_invalid_additions_are_rejected(sample_py: Path) -> None:
    session = MetaForgeService().load(sample_py)
    with pytest.raises(ValidationError):
        session.add_field("not metadata", "x")
    with pytest.raises(ValidationError):
        session.add_field("__not-a-dunder__", "x")
    with pytest.raises(ValidationError):
        session.set_field("py.shebang", "not a shebang")


def test_corrupt_python(corrupt_py: Path) -> None:
    with pytest.raises(CorruptFileError):
        MetaForgeService().load(corrupt_py)
