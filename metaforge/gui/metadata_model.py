"""Qt table model used by the MetaForge desktop app."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QGuiApplication, QPalette

from ..core.models import FieldType, MetadataField, MetadataSet


def format_value(value: Any, field_type: FieldType | None = None) -> str:
    """Render a metadata value for display and inline editing."""

    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, bytes):
        import base64

        return base64.b64encode(value).decode("ascii")
    return str(value)


def _modified_color() -> QColor:
    """An orange that stays readable in both light and dark palettes."""

    palette = QGuiApplication.palette()
    if palette.color(QPalette.ColorRole.Window).lightness() < 128:
        return QColor("#ffb86c")
    return QColor("#b45309")


class MetadataTableModel(QAbstractTableModel):
    """Flat, filterable table of metadata fields.

    The model never mutates the session.  When the user edits the Value column
    it emits :attr:`valueEdited`; the main window validates the value through
    the service and then calls :meth:`set_fields` again.
    """

    valueEdited = Signal(str, str)

    COLUMNS = ("Field", "Value", "Type", "Original value")
    COL_FIELD = 0
    COL_VALUE = 1
    COL_TYPE = 2
    COL_ORIGINAL = 3

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._meta: MetadataSet | None = None
        self._fields: list[MetadataField] = []

    # ------------------------------------------------------------------ data
    def set_metadata(self, meta: MetadataSet | None) -> None:
        self._meta = meta
        self.set_fields(list(meta.fields) if meta is not None else [])

    def set_fields(self, fields: list[MetadataField]) -> None:
        self.beginResetModel()
        self._fields = list(fields)
        self.endResetModel()

    def field_at(self, row: int) -> MetadataField | None:
        if 0 <= row < len(self._fields):
            return self._fields[row]
        return None

    def row_for_key(self, key: str) -> int:
        for index, field in enumerate(self._fields):
            if field.key == key:
                return index
        return -1

    # ------------------------------------------------------- Qt model contract
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._fields)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.COLUMNS)

    def headerData(  # noqa: N802
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation == Qt.Orientation.Horizontal and 0 <= section < len(self.COLUMNS):
            return self.COLUMNS[section]
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        field = self.field_at(index.row())
        if field is None:
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
        if index.column() == self.COL_VALUE and field.editable and not field.deleted:
            flags |= Qt.ItemFlag.ItemIsEditable
        return flags

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        field = self.field_at(index.row())
        if field is None:
            return None

        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            if index.column() == self.COL_FIELD:
                return field.name
            if index.column() == self.COL_VALUE:
                return format_value(field.value, field.type)
            if index.column() == self.COL_TYPE:
                return field.type.value
            if index.column() == self.COL_ORIGINAL:
                if field.is_new:
                    return "(new)"
                if field.deleted:
                    return format_value(field.original, field.type) + "  (deleted)"
                return format_value(field.original, field.type)

        if role == Qt.ItemDataRole.ToolTipRole:
            parts = []
            if field.note:
                parts.append(field.note)
            if field.source:
                parts.append(f"Source: {field.source}")
            parts.append(f"Key: {field.key}")
            if field.is_new:
                parts.append("New field (not yet saved)")
            if field.deleted:
                parts.append("Staged for deletion")
            if not field.editable:
                parts.append("Read-only")
            return "\n".join(parts)

        if role == Qt.ItemDataRole.FontRole:
            font = QFont()
            if field.change_kind is not None:
                font.setBold(True)
            if field.deleted:
                font.setStrikeOut(True)
            return font if (font.bold() or font.strikeOut()) else None

        if role == Qt.ItemDataRole.ForegroundRole:
            palette = QGuiApplication.palette()
            if field.deleted:
                return QBrush(palette.color(QPalette.ColorRole.PlaceholderText))
            if field.is_new:
                return QBrush(palette.color(QPalette.ColorRole.Link))
            if field.is_modified:
                return QBrush(_modified_color())
            if not field.editable:
                return QBrush(palette.color(QPalette.ColorRole.PlaceholderText))
            return None

        if role == Qt.ItemDataRole.TextAlignmentRole and index.column() == self.COL_TYPE:
            return Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        return None

    def setData(  # noqa: N802
        self, index: QModelIndex, value: Any, role: int = Qt.ItemDataRole.EditRole
    ) -> bool:
        if (
            not index.isValid()
            or role != Qt.ItemDataRole.EditRole
            or index.column() != self.COL_VALUE
        ):
            return False
        field = self.field_at(index.row())
        if field is None or not field.editable or field.deleted:
            return False
        self.valueEdited.emit(field.key, str(value))
        return True
