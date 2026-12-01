"""CLI contract tests: commands, JSON output and stable exit codes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from metaforge.cli.main import main
from metaforge.core.service import MetaForgeService


def run(capsys, *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_show_human_and_json(sample_pdf: Path, capsys) -> None:
    code, out, err = run(capsys, "show", str(sample_pdf), "--group", "Document")
    assert code == 0
    assert "Sample PDF Title" in out
    assert "[Document]" in out
    assert "[Filesystem]" not in out
    assert "read-only" not in out

    code, out, err = run(capsys, "show", str(sample_pdf), "--json")
    assert code == 0
    data = json.loads(out)
    assert data["format"] == "metaforge-1"
    assert data["handler"] == "pdf"
    assert any(field["key"] == "info.Title" for field in data["fields"])
    assert any(field["key"] == "fs.sha256" for field in data["fields"])


def test_show_no_hash(sample_pdf: Path, capsys) -> None:
    code, out, _err = run(capsys, "show", str(sample_pdf), "--no-hash")
    assert code == 0
    assert "SHA-256" not in out
    code, out, _err = run(capsys, "show", str(sample_pdf))
    assert "SHA-256" in out


def test_set_creates_backup_and_updates(sample_pdf: Path, capsys) -> None:
    code, out, _err = run(capsys, "set", str(sample_pdf), "Title", "CLI Title", "Author=Ada")
    assert code == 0
    assert "Saved" in out
    backup = sample_pdf.with_name(sample_pdf.name + ".bak")
    assert backup.exists()
    backup.unlink()
    loaded = MetaForgeService().load(sample_pdf)
    assert loaded.find("info.Title").value == "CLI Title"
    assert loaded.find("info.Author").value == "Ada"


def test_set_new_field_with_type(sample_pdf: Path, capsys) -> None:
    code, _out, _err = run(
        capsys,
        "set",
        str(sample_pdf),
        "ReviewCount",
        "12",
        "--type",
        "integer",
        "--no-backup",
    )
    assert code == 0
    loaded = MetaForgeService().load(sample_pdf)
    assert loaded.find("info.ReviewCount").value == "12"


def test_set_type_does_not_apply_to_existing_fields(sample_pdf: Path, capsys) -> None:
    code, _out, _err = run(
        capsys,
        "set",
        str(sample_pdf),
        "Title",
        "Typed but still text",
        "--type",
        "integer",
        "--no-backup",
    )
    assert code == 0
    loaded = MetaForgeService().load(sample_pdf)
    field = loaded.find("info.Title")
    assert field.value == "Typed but still text"
    assert field.type.value == "string"


def test_set_invalid_type_exit_code(sample_pdf: Path, capsys) -> None:
    code, _out, err = run(
        capsys, "set", str(sample_pdf), "NewCount", "abc", "--type", "integer"
    )
    assert code == 6
    assert "integer" in err


def test_set_missing_value_exit_code(sample_pdf: Path, capsys) -> None:
    code, _out, err = run(capsys, "set", str(sample_pdf), "Title")
    assert code == 2
    assert "missing value" in err


def test_delete_and_noop(sample_pdf: Path, capsys) -> None:
    code, out, _err = run(capsys, "delete", str(sample_pdf), "Keywords", "--no-backup")
    assert code == 0
    assert "delete 1" in out
    assert MetaForgeService().load(sample_pdf).find("info.Keywords") is None

    code, out, _err = run(capsys, "set", str(sample_pdf), "Title", "Sample PDF Title", "--no-backup")
    assert code == 0
    assert "No changes to save" in out


def test_set_output_copy(sample_pdf: Path, tmp_path: Path, capsys) -> None:
    original = sample_pdf.read_bytes()
    copy = tmp_path / "copy.pdf"
    code, out, _err = run(
        capsys, "set", str(sample_pdf), "Title", "Copied", "--output", str(copy)
    )
    assert code == 0
    assert copy.exists()
    assert sample_pdf.read_bytes() == original
    assert MetaForgeService().load(copy).find("info.Title").value == "Copied"


def test_export_and_import_roundtrip(sample_pdf: Path, tmp_path: Path, capsys) -> None:
    export_path = tmp_path / "meta.json"
    code, out, _err = run(capsys, "export", str(sample_pdf), str(export_path))
    assert code == 0
    assert export_path.exists()
    assert "Wrote" in out

    # Change and delete, save, then restore via import.
    code, _out, _err = run(
        capsys,
        "set",
        str(sample_pdf),
        "Title",
        "Temporary",
        "NewKey",
        "value",
        "--no-backup",
    )
    assert code == 0
    code, _out, _err = run(capsys, "delete", str(sample_pdf), "Author", "--no-backup")
    assert code == 0
    code, out, _err = run(capsys, "import", str(sample_pdf), str(export_path), "--no-backup")
    assert code == 0
    assert "Imported" in out and "Saved" in out
    loaded = MetaForgeService().load(sample_pdf)
    assert loaded.find("info.Title").value == "Sample PDF Title"
    assert loaded.find("info.Author").value == "Alice Example"


def test_export_to_stdout(sample_pdf: Path, capsys) -> None:
    code, out, _err = run(capsys, "export", str(sample_pdf), "-")
    assert code == 0
    assert json.loads(out)["handler"] == "pdf"


def test_strip_docx_comments_and_tracked(sample_docx: Path, capsys) -> None:
    code, out, _err = run(
        capsys, "strip", str(sample_docx), "--tracked", "--comments", "--no-backup"
    )
    assert code == 0
    assert "metadata stripped" in out
    loaded = MetaForgeService().load(sample_docx)
    assert loaded.working.by_group("Tracked changes") == []
    assert loaded.working.by_group("Comments") == []
    assert loaded.working.by_group("Document") == []


def test_strip_python(sample_py: Path, capsys) -> None:
    code, _out, _err = run(capsys, "strip", str(sample_py), "--no-backup")
    assert code == 0
    text = sample_py.read_text(encoding="utf-8")
    assert "__author__" not in text
    assert "# Author:" not in text
    compile(text, str(sample_py), "exec")


def test_show_unsupported_and_missing(capsys, tmp_path: Path) -> None:
    code, _out, err = run(capsys, "show", str(tmp_path / "missing.pdf"))
    assert code == 3
    assert "not found" in err

    unsupported = tmp_path / "notes.txt"
    unsupported.write_text("hi")
    code, _out, err = run(capsys, "show", str(unsupported))
    assert code == 4
    assert "unsupported" in err.lower()

    corrupt = tmp_path / "broken.pdf"
    corrupt.write_bytes(b"%PDF-1.4\nnot really\n")
    code, _out, _err = run(capsys, "show", str(corrupt))
    assert code == 8


def test_encrypted_password_flow(encrypted_pdf: Path, capsys) -> None:
    code, _out, err = run(capsys, "show", str(encrypted_pdf))
    assert code == 5
    assert "password" in err.lower()

    code, out, _err = run(capsys, "show", str(encrypted_pdf), "--password", "user")
    assert code == 0
    assert "Sample PDF Title" in out

    code, _out, _err = run(
        capsys,
        "set",
        str(encrypted_pdf),
        "Title",
        "CLI encrypted",
        "--password",
        "user",
        "--no-backup",
    )
    assert code == 0
    assert (
        MetaForgeService().load(encrypted_pdf, password="user").find("info.Title").value
        == "CLI encrypted"
    )


def test_import_bad_json(sample_pdf: Path, tmp_path: Path, capsys) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not valid json")
    code, _out, err = run(capsys, "import", str(sample_pdf), str(bad))
    assert code == 6
    assert "JSON" in err


def test_unknown_subcommand_is_argparse_error(capsys) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["nonsense"])
    assert excinfo.value.code == 2
