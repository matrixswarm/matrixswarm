from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QListWidget,
    QPushButton, QDialog, QDialogButtonBox, QTableWidget,
    QTableWidgetItem, QHeaderView, QLabel, QCheckBox, QComboBox,
    QFileDialog, QMessageBox, QPlainTextEdit
)


class ListEditorDialog(QDialog):
    """Generic dialog for editing structured lists with type-aware columns (v2)."""
    def __init__(self, title, columns, data=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.columns = []
        self.column_options = {}   # for dropdown support
        self.data = data or []

        # Normalize column definitions
        for col in columns:
            if isinstance(col, tuple):
                name, opts = col[0], col[1]
                self.columns.append(str(name))
                self.column_options[name] = opts
            else:
                self.columns.append(str(col))

        # Auto-detect boolean columns
        self.boolean_cols = {
            i for i, name in enumerate(self.columns)
            if name.lower() in (
                "recursive", "watch_dirs", "watch_files", "grant_read",
                "enabled", "active", "auto", "run_on_boot"
            )
        }

        layout = QVBoxLayout(self)

        # Table setup
        self.table = QTableWidget(len(self.data), len(self.columns))
        self.table.setHorizontalHeaderLabels(self.columns)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table)
        self.table.horizontalHeader().setStyleSheet(
            "QHeaderView::section { background-color: #777777; color: #fff; font-weight: bold; padding: 6px 8px; }"
        )

        # Populate
        for row_idx, row in enumerate(self.data):
            if not isinstance(row, dict):
                row = {self.columns[0]: str(row)}
            for col_idx, name in enumerate(self.columns):
                val = row.get(name, "")
                if col_idx in self.boolean_cols:
                    self._set_checkbox(row_idx, col_idx, self._truthy(val))
                elif name in self.column_options:
                    self._set_dropdown(row_idx, col_idx, val, self.column_options[name])
                else:
                    self.table.setItem(row_idx, col_idx, QTableWidgetItem(str(val)))

        # Buttons
        btn_row = QHBoxLayout()
        add_btn = QPushButton("Add Row")
        del_btn = QPushButton("Delete Row")
        btn_row.addWidget(add_btn)
        btn_row.addWidget(del_btn)
        layout.addLayout(btn_row)
        add_btn.clicked.connect(self._add_row)
        del_btn.clicked.connect(self._del_row)

        if self.columns == ["path", "recursive", "watch_dirs", "watch_files", "grant_read"]:
            header = self.table.horizontalHeader()
            for axis in (header, self.table.verticalHeader()):
                axis.setStyleSheet(
                    "QHeaderView { margin: 0; padding: 0; border: none; }"
                    "QHeaderView::section { background: #242428; color: white; font-weight: bold; "
                    "padding: 2px 6px; border: 1px solid #38383c; }"
                )
            header.setMinimumHeight(header.fontMetrics().height() + 22)
            header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            header.setMinimumSectionSize(header.fontMetrics().horizontalAdvance("watch_files") + 26)
            self.table.setTextElideMode(Qt.TextElideMode.ElideLeft)
            self.table.itemChanged.connect(self._show_path)
            for row in range(self.table.rowCount()):
                self._show_path(self.table.item(row, 0))
            screen = self.screen().availableGeometry()
            self.resize(min(1700, int(screen.width() * .9)), min(810, int(screen.height() * .85)))
            load = QPushButton("Import read grants…")
            load.setToolTip("Replace grant_read selections from a text file, one directory per line.")
            load.clicked.connect(self._import_read_grants)
            btn_row.addWidget(load)
            self.add_matrix_paths = QPushButton("Add MatrixOS paths")
            self.add_matrix_paths.setToolTip(
                "Add missing recursive watches for /matrix/core and /matrix/agents. "
                "Existing rows and permissions stay unchanged."
            )
            self.add_matrix_paths.clicked.connect(self._add_matrix_paths)
            btn_row.addWidget(self.add_matrix_paths)

        # Save / Cancel
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

    # ----------------------------------------------------------
    # Helpers
    # ----------------------------------------------------------
    def _truthy(self, v):
        """Normalize truthy strings/bools."""
        if isinstance(v, bool):
            return v
        s = str(v).strip().lower()
        return s in ("1", "true", "yes", "on")

    def _show_path(self, item):
        if item is not None and item.column() == 0 and item.toolTip() != item.text():
            item.setToolTip(item.text())

    def _add_matrix_paths(self):
        # Compare Linux paths on any Phoenix host. Do not resolve symlinks
        # or reinterpret an existing row's choices on the remote machine.
        present = {row["path"].rstrip("/") for row in self.get_data()}
        last_added = None
        for path in ("/matrix/core", "/matrix/agents"):
            if path in present:
                continue
            i = self.table.rowCount()
            self._add_row()
            self.table.setItem(i, 0, QTableWidgetItem(path))
            for field in ("recursive", "watch_dirs", "watch_files"):
                self.table.cellWidget(i, self.columns.index(field)).setChecked(True)
            self.table.cellWidget(i, self.columns.index("grant_read")).setChecked(False)
            last_added = i
        if last_added is not None:
            self.table.setCurrentCell(last_added, 0)
            self.table.scrollToBottom()

    def _import_read_grants(self):
        from matrix_gui.modules.railgun.remote_shell import validate_quarantine_root
        name, _ = QFileDialog.getOpenFileName(self, "Import read grants", "", "Directory lists (*.txt)")
        if not name:
            return
        try:
            with open(name, "rb") as stream:
                data = stream.read(32769)
            if len(data) > 32768:
                raise ValueError("Choose a directory list under 32 KiB.")
            paths = [validate_quarantine_root(line) for line in data.decode("utf-8-sig").splitlines()
                     if line.strip()]
            if not 1 <= len(paths) <= 32 or len(set(paths)) != len(paths):
                raise ValueError("Provide 1 to 32 distinct web directories, one per line.")
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Cannot import read grants", str(error))
            return

        current = self.get_data()
        existing = {row["path"] for row in current}
        added = [path for path in paths if path not in existing]
        cleared = sorted({row["path"] for row in current if row["grant_read"]} - set(paths))
        review = QDialog(self)
        review.setWindowTitle("Review Tripwire read requests")
        layout = QVBoxLayout(review)
        note = QLabel(
            f"Replace the grant_read selection with {len(paths)} directories for the shared swarm "
            f"account. Add {len(added)} directory watches and keep all existing watches. "
            "Railgun will ask for approval before granting access."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        preview = QPlainTextEdit()
        preview.setReadOnly(True)
        preview.setPlainText("\n".join(["Request read and traversal", *paths] +
                             (["", "Clear read requests", *cleared] if cleared else [])))
        layout.addWidget(preview)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Replace selection")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        buttons.accepted.connect(review.accept)
        buttons.rejected.connect(review.reject)
        layout.addWidget(buttons)
        review.resize(740, 530)
        if review.exec() != QDialog.DialogCode.Accepted:
            return
        grant = self.columns.index("grant_read")
        for i, row in enumerate(current):
            self.table.cellWidget(i, grant).setChecked(row["path"] in paths)
        for path in added:
            i = self.table.rowCount()
            self._add_row()
            self.table.setItem(i, 0, QTableWidgetItem(path))
            self.table.cellWidget(i, self.columns.index("watch_dirs")).setChecked(True)
            self.table.cellWidget(i, grant).setChecked(True)

    def _set_checkbox(self, row, col, checked):
        box = QCheckBox()
        box.setChecked(bool(checked))
        box.setStyleSheet("margin-left:20px;")
        self.table.setCellWidget(row, col, box)

    def _set_dropdown(self, row, col, value, options):
        box = QComboBox()
        box.addItems([str(o) for o in options])
        if value in options:
            box.setCurrentText(str(value))
        self.table.setCellWidget(row, col, box)

    def _add_row(self):
        r = self.table.rowCount()
        self.table.insertRow(r)
        # init checkboxes and dropdowns
        for col_idx, name in enumerate(self.columns):
            if col_idx in self.boolean_cols:
                self._set_checkbox(r, col_idx, False)
            elif name in self.column_options:
                self._set_dropdown(r, col_idx, "", self.column_options[name])

    def _del_row(self):
        rows = sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.table.removeRow(r)

    def get_data(self):
        results = []
        for r in range(self.table.rowCount()):
            row_dict = {}
            for c, name in enumerate(self.columns):
                widget = self.table.cellWidget(r, c)
                if c in self.boolean_cols and isinstance(widget, QCheckBox):
                    row_dict[name] = widget.isChecked()
                elif isinstance(widget, QComboBox):
                    row_dict[name] = widget.currentText()
                else:
                    item = self.table.item(r, c)
                    row_dict[name] = (item.text().strip() if item else "")
            results.append(row_dict)
        return results


class ListEditorMixin:
    """Mixin for agents that need editable list sections in config editors (v2)."""

    def _build_list_section(self, label, data, columns, attr_name):
        setattr(self, f"_{attr_name}_data", data)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        list_widget = QListWidget()
        list_widget.setSelectionMode(QListWidget.SelectionMode.SingleSelection)

        # Summary fill
        for row in data or []:
            if isinstance(row, dict):
                summary = " | ".join(f"{k}:{v}" for k, v in row.items())
            else:
                summary = str(row)
            list_widget.addItem(summary)

        layout.addWidget(list_widget)

        # Edit button
        btn_row = QHBoxLayout()
        edit_btn = QPushButton("Edit")
        btn_row.addWidget(edit_btn)
        layout.addLayout(btn_row)

        # Hook dialog
        edit_btn.clicked.connect(lambda: self._open_list_editor(label, columns, list_widget, attr_name))
        list_widget.itemDoubleClicked.connect(lambda _: self._open_list_editor(label, columns, list_widget, attr_name))

        self.layout.addRow(QLabel(label), container)
        setattr(self, attr_name, list_widget)

    def _open_list_editor(self, title, columns, list_widget, attr_name):
        current = getattr(self, f"_{attr_name}_data", []) or []
        dlg = ListEditorDialog(title, columns, current, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_data = dlg.get_data()
            setattr(self, f"_{attr_name}_data", new_data)
            list_widget.clear()
            for row in new_data:
                if isinstance(row, dict):
                    summary = " | ".join(f"{k}:{v}" for k, v in row.items())
                else:
                    summary = str(row)
                list_widget.addItem(summary)

    def _collect_list_data(self, attr_name):
        return getattr(self, f"_{attr_name}_data", [])
