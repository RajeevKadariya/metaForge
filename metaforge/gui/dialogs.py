"""Small modal dialogs for adding and editing metadata values."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..core.models import FieldType, MetadataField

_HINTS = {
    "pdf": "Unknown names become custom Info keys. Use xmp.PREFIX:name for XMP, e.g. xmp.dc:description.",
    "docx": "Unknown names become custom document properties. Core and app property names also work.",
    "py": "Use a dunder (__author__), a header comment (# Author), Module docstring, or Shebang.",
}


class AddFieldDialog(QDialog):
    """Ask for a name, type and value for a new field."""

    def __init__(self, parent: QWidget | None = None, *, handler_id: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle("Add metadata field")
        self.setMinimumWidth(520)
        self._handler_id = handler_id

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(self)
        self.name_edit.setPlaceholderText("e.g. Department")
        form.addRow("Name:", self.name_edit)

        self.type_combo = QComboBox(self)
        for item in FieldType:
            self.type_combo.addItem(item.value, item)
        self.type_combo.setCurrentIndex(self.type_combo.findData(FieldType.STRING))
        form.addRow("Type:", self.type_combo)

        self.value_edit = QPlainTextEdit(self)
        self.value_edit.setPlaceholderText("Value")
        self.value_edit.setTabChangesFocus(True)
        self.value_edit.setFixedHeight(96)
        form.addRow("Value:", self.value_edit)
        layout.addLayout(form)

        hint = QLabel(_HINTS.get(handler_id, "The value is validated for the selected type before saving."), self)
        hint.setWordWrap(True)
        layout.addWidget(hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.name_edit.setFocus(Qt.FocusReason.OtherFocusReason)

    def values(self) -> tuple[str, str, FieldType]:
        name = self.name_edit.text().strip()
        value = self.value_edit.toPlainText()
        raw = self.type_combo.currentData()
        field_type = raw if isinstance(raw, FieldType) else FieldType(raw)
        return name, value, field_type


class EditValueDialog(QDialog):
    """Multi-line editor for values that are awkward to edit in a table cell."""

    def __init__(self, field: MetadataField, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Edit {field.name}")
        self.setMinimumSize(560, 340)
        self._field = field

        layout = QVBoxLayout(self)
        title = QLabel(f"<b>{field.name}</b> ({field.type.value})", self)
        layout.addWidget(title)
        if field.note:
            note = QLabel(field.note, self)
            note.setWordWrap(True)
            layout.addWidget(note)
        self.editor = QPlainTextEdit(self)
        self.editor.setTabChangesFocus(True)
        self.editor.setPlainText(_display(field.value))
        layout.addWidget(self.editor, 1)

        if field.json_value:
            hint_text = "This XMP value is stored as JSON. Keep a valid JSON array or object."
        elif field.type is FieldType.DATETIME:
            hint_text = "Use ISO-8601, e.g. 2024-01-31T12:00:00Z. Naive times are treated as UTC."
        elif field.type is FieldType.OCTAL:
            hint_text = "Use octal (755) or symbolic (rwxr-xr-x) permissions."
        elif field.type is FieldType.BOOLEAN:
            hint_text = "Use true/false, yes/no or 1/0."
        else:
            hint_text = "The value is validated before it is staged."
        hint = QLabel(hint_text, self)
        hint.setWordWrap(True)
        layout.addWidget(hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.editor.setFocus(Qt.FocusReason.OtherFocusReason)

    def value(self) -> str:
        return self.editor.toPlainText()


def _display(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)
