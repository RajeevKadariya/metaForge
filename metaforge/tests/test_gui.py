"""GUI smoke tests (offscreen Qt, no modal dialogs)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QFileDialog, QInputDialog  # noqa: E402

from metaforge.core.models import FieldType  # noqa: E402
from metaforge.core.service import MetaForgeService  # noqa: E402
from metaforge.gui.dialogs import AddFieldDialog, EditValueDialog  # noqa: E402
from metaforge.gui.main_window import ALL_GROUPS, MainWindow  # noqa: E402
from metaforge.gui.metadata_model import MetadataTableModel  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    from metaforge.gui.app import create_application

    return create_application(["metaforge-gui-tests"])


@pytest.fixture
def window(qapp):
    window = MainWindow()
    yield window
    window.session = None
    window.deleteLater()
    qapp.processEvents()


def test_empty_window(window) -> None:
    assert window.windowTitle() == "MetaForge"
    assert window.model.rowCount() == 0
    assert not window.save_action.isEnabled()
    assert not window.add_action.isEnabled()
    assert not window.undo_action.isEnabled()
    assert window.group_list.count() == 1


def test_open_edit_save_in_place(window, sample_pdf: Path) -> None:
    assert window.open_path(sample_pdf)
    assert window.model.rowCount() > 10
    assert "*" not in window.windowTitle()
    assert window.save_action.isEnabled() is False

    row = window.model.row_for_key("info.Title")
    assert row >= 0
    index = window.model.index(row, MetadataTableModel.COL_VALUE)
    assert window.model.flags(index) & Qt.ItemFlag.ItemIsEditable
    assert window.model.setData(index, "GUI Title", Qt.ItemDataRole.EditRole)
    assert window.session.find("info.Title").value == "GUI Title"
    assert window.session.is_dirty()
    assert "*" in window.windowTitle()
    assert window.save_action.isEnabled()

    window.backup_check.setChecked(False)
    assert window.save()
    assert not window.session.is_dirty()
    assert "*" not in window.windowTitle()
    assert MetaForgeService().load(sample_pdf).find("info.Title").value == "GUI Title"
    assert "verified" in window.statusBar().currentMessage()


def test_read_only_cells_are_not_editable(window, sample_pdf: Path) -> None:
    assert window.open_path(sample_pdf)
    row = window.model.row_for_key("pdf.page_count")
    index = window.model.index(row, MetadataTableModel.COL_VALUE)
    assert not (window.model.flags(index) & Qt.ItemFlag.ItemIsEditable)
    assert not window.model.setData(index, "99", Qt.ItemDataRole.EditRole)
    row = window.model.row_for_key("fs.ctime")
    index = window.model.index(row, MetadataTableModel.COL_VALUE)
    assert not (window.model.flags(index) & Qt.ItemFlag.ItemIsEditable)


def test_invalid_edit_reverts_and_warns(window, sample_pdf: Path, monkeypatch) -> None:
    assert window.open_path(sample_pdf)
    messages = []
    monkeypatch.setattr(
        "metaforge.gui.main_window.QMessageBox.warning",
        lambda *args, **kwargs: messages.append(args[2] if len(args) > 2 else ""),
    )
    row = window.model.row_for_key("fs.permissions")
    index = window.model.index(row, MetadataTableModel.COL_VALUE)
    assert window.model.setData(index, "not-a-mode", Qt.ItemDataRole.EditRole)
    field = window.session.find("fs.permissions")
    assert field.value == "644"
    assert messages and "permission" in messages[0].lower()


def test_groups_and_search(window, sample_pdf: Path) -> None:
    assert window.open_path(sample_pdf)
    groups = [window.group_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(window.group_list.count())]
    assert groups[0] == ALL_GROUPS
    assert "Document" in groups and "Filesystem" in groups

    for index in range(window.group_list.count()):
        item = window.group_list.item(index)
        if item.data(Qt.ItemDataRole.UserRole) == "Document":
            window.group_list.setCurrentItem(item)
            break
    assert window.model.rowCount() >= 3
    assert all(field.group == "Document" for field in window.session.working.by_group("Document"))
    for row in range(window.model.rowCount()):
        assert window.model.field_at(row).group == "Document"

    window.search_edit.setText("creation")
    assert window.model.rowCount() >= 1
    for row in range(window.model.rowCount()):
        field = window.model.field_at(row)
        assert "creation" in (field.name + field.key + str(field.value)).casefold()

    window.search_edit.setText("no-such-value-anywhere")
    assert window.model.rowCount() == 0
    window.search_edit.setText("")


def test_add_delete_restore_undo_redo(window, sample_pdf: Path) -> None:
    assert window.open_path(sample_pdf)
    field = window.session.add_field("Department", "Research")
    window._refresh()
    window._select_key(field.key)
    assert window._selected_field().key == "info.Department"
    assert window.edit_action.isEnabled()

    # Deleting a field that was only just added simply drops it.
    window.delete_field()
    assert window.session.find("info.Department") is None
    window.undo()
    assert window.session.find("info.Department") is not None
    window.redo()
    assert window.session.find("info.Department") is None

    # Existing fields are staged for deletion and can be restored.
    window._select_key("info.Author")
    window.delete_field()
    assert window.session.find("info.Author").deleted
    assert window.restore_action.isEnabled()
    window.restore_field()
    assert not window.session.find("info.Author").deleted


def test_raw_tab_switches_views(window, sample_pdf: Path) -> None:
    assert window.open_path(sample_pdf)
    assert window.raw_combo.count() >= 2
    assert window.raw_view.toPlainText()
    first_key = window.raw_combo.currentData()
    first_text = window.raw_view.toPlainText()
    window.raw_combo.setCurrentIndex(1)
    second_key = window.raw_combo.currentData()
    assert second_key != first_key
    assert window.raw_view.toPlainText() == window.session.working.raw[second_key]
    assert window.raw_view.toPlainText() != first_text


def test_export_and_import_json(window, sample_pdf: Path, tmp_path: Path, monkeypatch) -> None:
    assert window.open_path(sample_pdf)
    export_path = tmp_path / "gui.json"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *a, **k: (str(export_path), "")
    )
    window.export_json()
    assert export_path.exists()

    window.session.set_field("info.Title", "Changed before import")
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *a, **k: (str(export_path), "")
    )
    window.import_json()
    assert window.session.find("info.Title").value == "Sample PDF Title"


def test_save_as_copy(window, sample_pdf: Path, tmp_path: Path, monkeypatch) -> None:
    assert window.open_path(sample_pdf)
    copy_path = tmp_path / "window-copy.pdf"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *a, **k: (str(copy_path), "")
    )
    window.backup_check.setChecked(False)
    window.session.set_field("info.Title", "Window copy")
    assert window.save_as_copy()
    assert copy_path.exists()
    assert window.current_path == copy_path
    assert MetaForgeService().load(copy_path).find("info.Title").value == "Window copy"
    assert MetaForgeService().load(sample_pdf).find("info.Title").value == "Sample PDF Title"


def test_encrypted_pdf_password_prompt(window, encrypted_pdf: Path, monkeypatch) -> None:
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("user", True))
    assert window.open_path(encrypted_pdf)
    assert window.session.password == "user"
    assert window.session.find("pdf.encrypted").value is True
    assert window.session.find("info.Title").value == "Sample PDF Title"


def test_wrong_password_then_correct(window, encrypted_pdf: Path, monkeypatch) -> None:
    answers = iter([("wrong", True), ("user", True)])
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: next(answers))
    monkeypatch.setattr(
        "metaforge.gui.main_window.QMessageBox.warning",
        lambda *args, **kwargs: None,
    )
    assert window.open_path(encrypted_pdf)
    assert window.session.password == "user"


def test_add_field_dialog_values(qapp) -> None:
    dialog = AddFieldDialog(handler_id="pdf")
    dialog.name_edit.setText("ReviewCount")
    dialog.type_combo.setCurrentIndex(dialog.type_combo.findData(FieldType.INTEGER))
    dialog.value_edit.setPlainText("12")
    name, value, field_type = dialog.values()
    assert name == "ReviewCount"
    assert value == "12"
    assert field_type is FieldType.INTEGER
    dialog.deleteLater()


def test_edit_value_dialog(qapp, sample_pdf: Path) -> None:
    session = MetaForgeService().load(sample_pdf)
    field = session.find("info.Subject")
    dialog = EditValueDialog(field)
    assert dialog.value() == "Metadata testing"
    dialog.editor.setPlainText("New subject")
    assert dialog.value() == "New subject"
    dialog.deleteLater()
