"""MetaForge desktop window: browse, stage and save metadata edits."""

from __future__ import annotations

import logging
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QDragEnterEvent, QDropEvent, QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QSplitter,
    QStyle,
    QTableView,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core.errors import (
    MetaForgeError,
    PasswordRequiredError,
    WrongPasswordError,
)
from ..core.service import MetaForgeService, SaveOptions, Session
from .dialogs import AddFieldDialog, EditValueDialog
from .metadata_model import MetadataTableModel, format_value

logger = logging.getLogger(__name__)

ALL_GROUPS = "__all__"


class MainWindow(QMainWindow):
    """Main application window.

    The window owns one :class:`~metaforge.core.service.Session` at a time.
    Edits are staged in that session and only written by :meth:`save`.
    """

    def __init__(
        self,
        service: MetaForgeService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service or MetaForgeService()
        self.session: Session | None = None
        self.current_path: Path | None = None
        self.model = MetadataTableModel(self)
        self.model.valueEdited.connect(self._on_value_edited)

        self.setAcceptDrops(True)
        self.setMinimumSize(900, 600)
        self.resize(1180, 760)
        self._build_actions()
        self._build_ui()
        self._build_menus()
        self._refresh()
        self.statusBar().showMessage("Open a PDF, DOCX or Python file to begin", 6000)

    # ------------------------------------------------------------------- ui
    def _build_actions(self) -> None:
        style = self.style()

        def make(
            text: str,
            slot,
            *,
            shortcut: str | None = None,
            pixmap: QStyle.StandardPixmap | None = None,
            tip: str | None = None,
        ) -> QAction:
            action = QAction(text, self)
            if pixmap is not None:
                action.setIcon(style.standardIcon(pixmap))
            if shortcut:
                action.setShortcut(QKeySequence(shortcut))
            if tip:
                action.setToolTip(tip)
                action.setStatusTip(tip)
            action.triggered.connect(lambda _checked=False, target=slot: target())
            return action

        self.open_action = make(
            "&Open…",
            self.open_file,
            shortcut="Ctrl+O",
            pixmap=QStyle.StandardPixmap.SP_DialogOpenButton,
            tip="Open a PDF, DOCX or Python file",
        )
        self.reload_action = make(
            "Re&load",
            self.reload,
            shortcut="F5",
            pixmap=QStyle.StandardPixmap.SP_BrowserReload,
            tip="Discard staged edits and reload from disk",
        )
        self.save_action = make(
            "&Save",
            self.save,
            shortcut="Ctrl+S",
            pixmap=QStyle.StandardPixmap.SP_DialogSaveButton,
            tip="Write staged changes to the file (with backup)",
        )
        self.save_as_action = make(
            "Save a &copy…",
            self.save_as_copy,
            shortcut="Ctrl+Shift+S",
            tip="Write staged changes to a different file",
        )
        self.export_action = make(
            "E&xport JSON…",
            self.export_json,
            shortcut="Ctrl+E",
            tip="Export current metadata to a JSON document",
        )
        self.import_action = make(
            "&Import JSON…",
            self.import_json,
            shortcut="Ctrl+I",
            tip="Stage metadata from a JSON document",
        )
        self.quit_action = make("&Quit", self.close, shortcut="Ctrl+Q")

        self.undo_action = make(
            "&Undo",
            self.undo,
            shortcut="Ctrl+Z",
            pixmap=QStyle.StandardPixmap.SP_ArrowBack,
        )
        self.redo_action = make(
            "&Redo",
            self.redo,
            shortcut="Ctrl+Shift+Z",
            pixmap=QStyle.StandardPixmap.SP_ArrowForward,
        )
        self.revert_action = make(
            "Re&vert",
            self.revert,
            shortcut="Ctrl+R",
            tip="Discard all staged edits",
        )
        self.add_action = make(
            "&Add field…",
            self.add_field,
            shortcut="Ctrl+N",
            pixmap=QStyle.StandardPixmap.SP_FileDialogNewFolder,
            tip="Add a format-appropriate field (custom property, dunder, xattr)",
        )
        self.edit_action = make(
            "&Edit value…",
            self.edit_value,
            shortcut="F2",
            tip="Edit the selected value in a multi-line dialog",
        )
        self.delete_action = make(
            "&Delete field",
            self.delete_field,
            tip="Stage the selected field for deletion",
        )
        self.restore_action = make(
            "Restore deleted field",
            self.restore_field,
            tip="Undo a staged deletion for the selected field",
        )
        self.strip_action = make(
            "&Remove all metadata…",
            self.strip_all,
            shortcut="Ctrl+Shift+Delete",
            tip="Stage removal of all document metadata",
        )
        self.find_action = make("&Find", self.focus_search, shortcut="Ctrl+F")
        self.about_action = make("&About MetaForge", self.show_about)
        self.shortcuts_action = make("&Keyboard shortcuts", self.show_shortcuts)

    def _build_ui(self) -> None:
        splitter = QSplitter(Qt.Orientation.Horizontal, self)

        left = QWidget(self)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(6, 6, 6, 6)
        heading = QLabel("<b>Groups</b>", left)
        left_layout.addWidget(heading)
        self.group_list = QListWidget(left)
        self.group_list.setMinimumWidth(180)
        self.group_list.setMaximumWidth(280)
        self.group_list.currentItemChanged.connect(lambda *_: self._apply_filter())
        left_layout.addWidget(self.group_list, 1)
        splitter.addWidget(left)

        right = QWidget(self)
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(6, 6, 6, 6)

        search_row = QHBoxLayout()
        search_label = QLabel("Search:", right)
        self.search_edit = QLineEdit(right)
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setPlaceholderText("Filter by field name, key or value…")
        self.search_edit.textChanged.connect(lambda *_: self._apply_filter())
        search_row.addWidget(search_label)
        search_row.addWidget(self.search_edit, 1)
        right_layout.addLayout(search_row)

        self.tabs = QTabWidget(right)
        self.tabs.addTab(self._build_metadata_tab(), "Metadata")
        self.tabs.addTab(self._build_raw_tab(), "Raw")
        right_layout.addWidget(self.tabs, 1)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        self.setCentralWidget(splitter)

        status = self.statusBar()
        self.path_label = QLabel("No file open", self)
        self.change_label = QLabel("", self)
        self.backup_check = QCheckBox("Create .bak backup", self)
        self.backup_check.setChecked(True)
        self.backup_check.setToolTip(
            "Copy the original to filename.ext.bak before replacing it"
        )
        status.addWidget(self.path_label, 1)
        status.addPermanentWidget(self.change_label)
        status.addPermanentWidget(self.backup_check)

    def _build_metadata_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 4, 0, 0)

        self.warnings_box = QGroupBox("Warnings", tab)
        warnings_layout = QVBoxLayout(self.warnings_box)
        self.warnings_view = QPlainTextEdit(self.warnings_box)
        self.warnings_view.setReadOnly(True)
        self.warnings_view.setMaximumHeight(96)
        self.warnings_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        warnings_layout.addWidget(self.warnings_view)
        self.warnings_box.setVisible(False)
        layout.addWidget(self.warnings_box)

        self.table = QTableView(tab)
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.SelectedClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setWordWrap(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(
            MetadataTableModel.COL_FIELD, QHeaderView.ResizeMode.ResizeToContents
        )
        header.setSectionResizeMode(
            MetadataTableModel.COL_VALUE, QHeaderView.ResizeMode.Stretch
        )
        header.setSectionResizeMode(
            MetadataTableModel.COL_TYPE, QHeaderView.ResizeMode.ResizeToContents
        )
        header.setSectionResizeMode(
            MetadataTableModel.COL_ORIGINAL, QHeaderView.ResizeMode.Stretch
        )
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.selectionModel().selectionChanged.connect(
            lambda *_: self._update_actions()
        )
        delete_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.table)
        delete_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        delete_shortcut.activated.connect(self.delete_field)
        self.delete_shortcut = delete_shortcut
        layout.addWidget(self.table, 1)
        return tab

    def _build_raw_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 4, 0, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel("Raw view:", tab))
        self.raw_combo = QComboBox(tab)
        self.raw_combo.currentIndexChanged.connect(lambda *_: self._show_raw())
        row.addWidget(self.raw_combo, 1)
        layout.addLayout(row)

        self.raw_view = QPlainTextEdit(tab)
        self.raw_view.setReadOnly(True)
        self.raw_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        fixed = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        self.raw_view.setFont(fixed)
        layout.addWidget(self.raw_view, 1)
        return tab

    def _build_menus(self) -> None:
        bar = self.menuBar()

        file_menu = bar.addMenu("&File")
        for action in (
            self.open_action,
            self.reload_action,
            None,
            self.save_action,
            self.save_as_action,
            None,
            self.export_action,
            self.import_action,
            None,
            self.quit_action,
        ):
            if action is None:
                file_menu.addSeparator()
            else:
                file_menu.addAction(action)

        edit_menu = bar.addMenu("&Edit")
        for action in (
            self.undo_action,
            self.redo_action,
            self.revert_action,
            None,
            self.add_action,
            self.edit_action,
            self.delete_action,
            self.restore_action,
            None,
            self.find_action,
            self.strip_action,
        ):
            if action is None:
                edit_menu.addSeparator()
            else:
                edit_menu.addAction(action)

        help_menu = bar.addMenu("&Help")
        help_menu.addAction(self.shortcuts_action)
        help_menu.addAction(self.about_action)

        toolbar = self.addToolBar("Main")
        toolbar.setObjectName("main-toolbar")
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        for action in (
            self.open_action,
            self.save_action,
            self.save_as_action,
            self.reload_action,
            None,
            self.undo_action,
            self.redo_action,
            None,
            self.add_action,
            self.delete_action,
            None,
            self.strip_action,
        ):
            if action is None:
                toolbar.addSeparator()
            else:
                toolbar.addAction(action)

    # ----------------------------------------------------------------- files
    def open_file(self) -> bool:
        start = str(self.current_path.parent) if self.current_path else str(Path.home())
        filename, _filter = QFileDialog.getOpenFileName(
            self,
            "Open file",
            start,
            "Supported files (*.pdf *.docx *.py);;PDF (*.pdf);;Word documents (*.docx);;"
            "Python source (*.py);;All files (*)",
        )
        if not filename:
            return False
        return self.open_path(Path(filename))

    def open_path(self, path: Path) -> bool:
        path = Path(path)
        if not self._confirm_discard():
            return False
        password: str | None = None
        attempts = 0
        while attempts < 3:
            try:
                session = self.service.load(path, password=password)
            except PasswordRequiredError:
                entered = self._prompt_password(path, first=True)
                if entered is None:
                    return False
                password = entered
                attempts += 1
                continue
            except WrongPasswordError:
                entered = self._prompt_password(path, first=False)
                if entered is None:
                    return False
                password = entered
                attempts += 1
                continue
            except MetaForgeError as exc:
                QMessageBox.critical(self, "Cannot open file", str(exc))
                return False
            except Exception as exc:  # pragma: no cover - defensive GUI guard
                logger.exception("unexpected error opening %s", path)
                QMessageBox.critical(self, "Cannot open file", f"Unexpected error: {exc}")
                return False
            self.session = session
            self.current_path = path
            self._refresh()
            self.statusBar().showMessage(
                f"Opened {path.name} ({session.handler.display_name})", 6000
            )
            return True
        QMessageBox.critical(self, "Cannot open file", "Too many password attempts.")
        return False

    def reload(self) -> None:
        if self.session is None:
            return
        if not self._confirm_discard():
            return
        path = self.current_path or self.session.path
        password = self.session.password
        try:
            session = self.service.load(path, password=password)
        except MetaForgeError as exc:
            QMessageBox.critical(self, "Cannot reload", str(exc))
            return
        self.session = session
        self.current_path = path
        self._refresh()
        self.statusBar().showMessage(f"Reloaded {path.name}", 5000)

    def _prompt_password(self, path: Path, *, first: bool) -> str | None:
        title = "Password required" if first else "Wrong password"
        prompt = (
            f"{path.name} is encrypted.\nEnter the PDF password:"
            if first
            else "That password was rejected. Try again:"
        )
        text, accepted = QInputDialog.getText(
            self,
            title,
            prompt,
            QLineEdit.EchoMode.Password,
        )
        return text if accepted else None

    # ------------------------------------------------------------------ edits
    def _selected_field(self):
        index = self.table.currentIndex()
        if not index.isValid():
            return None
        return self.model.field_at(index.row())

    def _on_value_edited(self, key: str, text: str) -> None:
        if self.session is None:
            return
        try:
            self.session.set_field(key, text)
        except (MetaForgeError, ValueError) as exc:
            QMessageBox.warning(self, "Invalid value", str(exc))
        self._refresh()

    def add_field(self) -> None:
        if self.session is None:
            return
        dialog = AddFieldDialog(self, handler_id=self.session.handler.handler_id)
        if dialog.exec() != AddFieldDialog.DialogCode.Accepted:
            return
        name, value, field_type = dialog.values()
        try:
            field = self.session.add_field(name, value, field_type)
        except (MetaForgeError, ValueError) as exc:
            QMessageBox.warning(self, "Cannot add field", str(exc))
            return
        self._select_group(field.group)
        self._refresh()
        self._select_key(field.key)

    def edit_value(self) -> None:
        field = self._selected_field()
        if field is None or self.session is None:
            return
        if not field.editable:
            QMessageBox.information(self, "Read-only field", f"{field.name} cannot be edited.")
            return
        if field.deleted:
            QMessageBox.information(
                self, "Field deleted", "Restore the field before editing it."
            )
            return
        dialog = EditValueDialog(field, self)
        if dialog.exec() != EditValueDialog.DialogCode.Accepted:
            return
        try:
            self.session.set_field(field.key, dialog.value())
        except (MetaForgeError, ValueError) as exc:
            QMessageBox.warning(self, "Invalid value", str(exc))
        self._refresh()

    def delete_field(self) -> None:
        field = self._selected_field()
        if field is None or self.session is None:
            return
        if field.deleted:
            self.restore_field()
            return
        if not field.editable:
            QMessageBox.information(self, "Read-only field", f"{field.name} cannot be deleted.")
            return
        try:
            self.session.delete_field(field.key)
        except (MetaForgeError, ValueError) as exc:
            QMessageBox.warning(self, "Cannot delete field", str(exc))
            return
        self._refresh()

    def restore_field(self) -> None:
        field = self._selected_field()
        if field is None or self.session is None or not field.deleted:
            return
        try:
            self.session.undelete_field(field.key)
        except (MetaForgeError, ValueError) as exc:
            QMessageBox.warning(self, "Cannot restore field", str(exc))
            return
        self._refresh()

    def copy_value(self) -> None:
        field = self._selected_field()
        if field is None:
            return
        QApplication.clipboard().setText(format_value(field.value, field.type))
        self.statusBar().showMessage(f"Copied {field.name}", 3000)

    def undo(self) -> None:
        if self.session is not None and self.session.undo():
            self._refresh()

    def redo(self) -> None:
        if self.session is not None and self.session.redo():
            self._refresh()

    def revert(self) -> None:
        if self.session is None:
            return
        self.session.revert()
        self._refresh()
        self.statusBar().showMessage("Staged edits discarded", 4000)

    def strip_all(self) -> None:
        if self.session is None:
            return
        box = QMessageBox(self)
        box.setWindowTitle("Remove all metadata")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText("Remove all document metadata?")
        box.setInformativeText(
            "The change is staged and nothing is written until you save. "
            "Filesystem metadata (permissions, times, xattrs) is kept."
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return

        tracked = comments = False
        if self.session.handler.handler_id == "docx":
            has_tracked = bool(self.session.working.by_group("Tracked changes"))
            has_comments = bool(self.session.working.by_group("Comments"))
            if has_tracked or has_comments:
                answer = QMessageBox.question(
                    self,
                    "Tracked changes and comments",
                    "This document contains tracked changes and/or comments.\n\n"
                    "Remove them too?\n\nYes: accept insertions, drop deletions, "
                    "remove comments\nNo: keep them",
                    QMessageBox.StandardButton.Yes
                    | QMessageBox.StandardButton.No
                    | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.No,
                )
                if answer == QMessageBox.StandardButton.Cancel:
                    return
                tracked = comments = answer == QMessageBox.StandardButton.Yes
        self.session.strip_all(tracked_changes=tracked, comments=comments)
        self._refresh()
        self.statusBar().showMessage("Metadata removal staged; review and Save", 5000)

    # ------------------------------------------------------------------- save
    def save(self) -> bool:
        if self.session is None:
            return False
        if not self.session.is_dirty():
            self.statusBar().showMessage("No changes to save", 4000)
            return True
        options = SaveOptions(
            backup=self.backup_check.isChecked(),
            password=self.session.password,
        )
        return self._save_with(options)

    def save_as_copy(self) -> bool:
        if self.session is None:
            return False
        suggested = str(self.current_path or self.session.path)
        filename, _filter = QFileDialog.getSaveFileName(
            self,
            "Save a copy",
            suggested,
            "All files (*)",
        )
        if not filename:
            return False
        options = SaveOptions(
            mode="copy",
            output=Path(filename),
            backup=self.backup_check.isChecked(),
            password=self.session.password,
        )
        return self._save_with(options)

    def _save_with(self, options: SaveOptions) -> bool:
        assert self.session is not None
        try:
            result = self.service.save(self.session, options)
        except MetaForgeError as exc:
            QMessageBox.critical(self, "Cannot save", str(exc))
            return False
        except Exception as exc:  # pragma: no cover - defensive GUI guard
            logger.exception("unexpected error saving")
            QMessageBox.critical(self, "Cannot save", f"Unexpected error: {exc}")
            return False

        if options.mode == "copy" and result.target:
            self.current_path = result.target
        self._refresh()

        if not result.verification.ok:
            details = "\n".join(
                f"{item['key']}: expected {item['expected']!r}, got {item['actual']!r}"
                for item in result.verification.mismatches[:12]
            )
            QMessageBox.warning(
                self,
                "Verification failed",
                f"{result.verification.summary()}\n\n{details}\n\n"
                "The file was written, but the values did not read back as expected. "
                "Use Revert or the backup if needed.",
            )
            return False
        message = f"Saved {result.target.name}; {result.verification.summary()}"
        if result.backup is not None:
            message += f"; backup {result.backup.name}"
        self.statusBar().showMessage(message, 10000)
        return True

    # ------------------------------------------------------------------- JSON
    def export_json(self) -> None:
        if self.session is None:
            return
        suggested = str((self.current_path or self.session.path).with_suffix(".json"))
        filename, _filter = QFileDialog.getSaveFileName(
            self, "Export metadata as JSON", suggested, "JSON (*.json);;All files (*)"
        )
        if not filename:
            return
        try:
            path = self.service.export_json(self.session, filename)
        except MetaForgeError as exc:
            QMessageBox.critical(self, "Cannot export", str(exc))
            return
        self.statusBar().showMessage(f"Exported {path}", 6000)

    def import_json(self) -> None:
        if self.session is None:
            return
        filename, _filter = QFileDialog.getOpenFileName(
            self, "Import metadata from JSON", "", "JSON (*.json);;All files (*)"
        )
        if not filename:
            return
        try:
            report = self.service.import_json(self.session, filename)
        except MetaForgeError as exc:
            QMessageBox.critical(self, "Cannot import", str(exc))
            return
        self._refresh()
        self.statusBar().showMessage(
            f"Imported {report.applied} field(s), skipped {report.skipped}; review and Save",
            8000,
        )

    # --------------------------------------------------------------- refresh ui
    def _refresh(self) -> None:
        selected_key = None
        field = self._selected_field()
        if field is not None:
            selected_key = field.key
        meta = self.session.working if self.session is not None else None
        self.model.set_metadata(meta)
        self._refresh_groups()
        self._apply_filter()
        if selected_key:
            self._select_key(selected_key)
        self._refresh_raw()
        self._refresh_warnings()
        self._update_actions()
        self._update_title()
        self._update_status()

    def _refresh_groups(self) -> None:
        current = None
        item = self.group_list.currentItem()
        if item is not None:
            current = item.data(Qt.ItemDataRole.UserRole)
        self.group_list.blockSignals(True)
        self.group_list.clear()
        fields = self.session.working.fields if self.session is not None else []
        all_item = QListWidgetItem(f"All fields ({len(fields)})")
        all_item.setData(Qt.ItemDataRole.UserRole, ALL_GROUPS)
        self.group_list.addItem(all_item)
        selected: QListWidgetItem = all_item
        if self.session is not None:
            for group in self.session.working.groups():
                count = len(self.session.working.by_group(group))
                entry = QListWidgetItem(f"{group} ({count})")
                entry.setData(Qt.ItemDataRole.UserRole, group)
                self.group_list.addItem(entry)
                if current == group:
                    selected = entry
        if current == ALL_GROUPS:
            selected = all_item
        self.group_list.setCurrentItem(selected)
        self.group_list.blockSignals(False)

    def _apply_filter(self) -> None:
        if self.session is None:
            self.model.set_fields([])
            return
        item = self.group_list.currentItem()
        group = item.data(Qt.ItemDataRole.UserRole) if item is not None else ALL_GROUPS
        fields = (
            list(self.session.working.by_group(group))
            if group and group != ALL_GROUPS
            else list(self.session.working.fields)
        )
        query = self.search_edit.text().strip().casefold()
        if query:
            fields = [
                field
                for field in fields
                if query
                in " ".join(
                    [
                        field.name,
                        field.key,
                        field.group,
                        format_value(field.value, field.type),
                        field.note or "",
                        field.source,
                    ]
                ).casefold()
            ]
        self.model.set_fields(fields)

    def _select_key(self, key: str) -> None:
        row = self.model.row_for_key(key)
        if row >= 0:
            self.table.selectRow(row)
            self.table.scrollTo(self.model.index(row, 0))

    def _select_group(self, group: str) -> None:
        for index in range(self.group_list.count()):
            item = self.group_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == group:
                self.group_list.setCurrentItem(item)
                return
        if self.group_list.count():
            self.group_list.setCurrentRow(0)

    def _refresh_raw(self) -> None:
        previous = self.raw_combo.currentData()
        self.raw_combo.blockSignals(True)
        self.raw_combo.clear()
        if self.session is not None:
            for key in sorted(self.session.working.raw):
                self.raw_combo.addItem(key, key)
        index = self.raw_combo.findData(previous) if previous else -1
        if index >= 0:
            self.raw_combo.setCurrentIndex(index)
        elif self.raw_combo.count():
            self.raw_combo.setCurrentIndex(0)
        self.raw_combo.blockSignals(False)
        self._show_raw()

    def _show_raw(self) -> None:
        if self.session is None:
            self.raw_view.clear()
            return
        key = self.raw_combo.currentData()
        if key is None:
            self.raw_view.clear()
            return
        self.raw_view.setPlainText(self.session.working.raw.get(key, ""))

    def _refresh_warnings(self) -> None:
        warnings = self.session.working.warnings if self.session is not None else []
        self.warnings_view.setPlainText("\n".join(f"• {item}" for item in warnings))
        self.warnings_box.setVisible(bool(warnings))

    def _update_actions(self) -> None:
        has_session = self.session is not None
        dirty = bool(self.session and self.session.is_dirty())
        field = self._selected_field()
        self.reload_action.setEnabled(has_session)
        self.save_action.setEnabled(has_session and dirty)
        self.save_as_action.setEnabled(has_session)
        self.export_action.setEnabled(has_session)
        self.import_action.setEnabled(has_session)
        self.undo_action.setEnabled(bool(self.session and self.session.can_undo))
        self.redo_action.setEnabled(bool(self.session and self.session.can_redo))
        self.revert_action.setEnabled(has_session and dirty)
        self.strip_action.setEnabled(has_session)
        self.add_action.setEnabled(has_session and self.session.handler.can_add_fields)
        self.find_action.setEnabled(has_session)
        self.search_edit.setEnabled(has_session)
        self.table.setEnabled(has_session)
        self.edit_action.setEnabled(bool(field and field.editable and not field.deleted))
        self.delete_action.setEnabled(bool(field and field.editable and not field.deleted))
        self.restore_action.setEnabled(bool(field and field.deleted and field.editable))

    def _update_title(self) -> None:
        if self.session is None:
            self.setWindowTitle("MetaForge")
            return
        star = "*" if self.session.is_dirty() else ""
        self.setWindowTitle(f"{self.session.path.name}{star} — MetaForge")

    def _update_status(self) -> None:
        if self.session is None:
            self.path_label.setText("No file open")
            self.change_label.setText("")
            return
        meta = self.session.working
        self.path_label.setText(
            f"{self.session.path}  [{self.session.handler.display_name}]"
        )
        changes = len(self.session.changes())
        if self.session.strip_requested:
            self.change_label.setText("metadata removal staged")
        elif changes:
            self.change_label.setText(f"{changes} staged change(s)")
        else:
            self.change_label.setText("No staged changes")

    def _show_context_menu(self, position) -> None:
        index = self.table.indexAt(position)
        if index.isValid():
            self.table.setCurrentIndex(index)
        menu = QMenu(self)
        menu.addAction(self.edit_action)
        menu.addAction(self.add_action)
        menu.addSeparator()
        menu.addAction(self.delete_action)
        menu.addAction(self.restore_action)
        menu.addSeparator()
        copy_action = menu.addAction("Copy value")
        copy_action.triggered.connect(self.copy_value)
        menu.exec(self.table.viewport().mapToGlobal(position))

    def focus_search(self) -> None:
        self.search_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_edit.selectAll()

    # ------------------------------------------------------------------ about
    def show_about(self) -> None:
        QMessageBox.about(
            self,
            "About MetaForge",
            f"<h3>MetaForge {__version__}</h3>"
            "<p>View and edit PDF, DOCX, Python and filesystem metadata.</p>"
            "<p>Edits are staged in memory and written only when you press Save. "
            "Every save can leave a <code>filename.ext.bak</code> backup and is "
            "verified by re-reading the file.</p>"
            "<p><b>Read-only by design:</b> PDF form values, annotations and "
            "embedded files; DOCX tracked changes and comments; filesystem ctime "
            "and birth time; Python encoding declarations.</p>"
            "<p>Built with PySide6, pikepdf, pypdf and lxml.</p>",
        )

    def show_shortcuts(self) -> None:
        QMessageBox.information(
            self,
            "Keyboard shortcuts",
            "<table cellpadding='4'>"
            "<tr><td>Ctrl+O</td><td>Open</td></tr>"
            "<tr><td>Ctrl+S</td><td>Save</td></tr>"
            "<tr><td>Ctrl+Shift+S</td><td>Save a copy</td></tr>"
            "<tr><td>Ctrl+Z / Ctrl+Shift+Z</td><td>Undo / Redo</td></tr>"
            "<tr><td>Ctrl+R</td><td>Revert staged edits</td></tr>"
            "<tr><td>Ctrl+N</td><td>Add field</td></tr>"
            "<tr><td>F2</td><td>Edit value in dialog</td></tr>"
            "<tr><td>Delete</td><td>Delete selected field</td></tr>"
            "<tr><td>Ctrl+F</td><td>Search</td></tr>"
            "<tr><td>Ctrl+E / Ctrl+I</td><td>Export / Import JSON</td></tr>"
            "<tr><td>Ctrl+Shift+Delete</td><td>Remove all metadata</td></tr>"
            "</table>",
        )

    # ------------------------------------------------------------ misc events
    def _confirm_discard(self) -> bool:
        if self.session is None or not self.session.is_dirty():
            return True
        box = QMessageBox(self)
        box.setWindowTitle("Unsaved changes")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText("Save staged metadata changes?")
        box.setInformativeText(
            "The edits live only in memory until you save them."
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel
        )
        box.setDefaultButton(QMessageBox.StandardButton.Save)
        choice = box.exec()
        if choice == QMessageBox.StandardButton.Save:
            return self.save()
        if choice == QMessageBox.StandardButton.Cancel:
            return False
        return True

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile():
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        for url in event.mimeData().urls():
            if url.isLocalFile():
                path = Path(url.toLocalFile())
                QTimer.singleShot(0, lambda p=path: self.open_path(p))
                event.acceptProposedAction()
                return
        event.ignore()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._confirm_discard():
            event.accept()
        else:
            event.ignore()
