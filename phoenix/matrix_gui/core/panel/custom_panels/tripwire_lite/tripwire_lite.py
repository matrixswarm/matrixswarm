# Built by ChatGPT-5.1 + Commander 2025
import time
import json
import re
import posixpath
import uuid

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTextEdit,
    QInputDialog, QAbstractItemView, QTableWidget, QTableWidgetItem, QMessageBox, QTabWidget, QDialog, QHeaderView
)
from PyQt6.QtCore import pyqtSignal, Qt, QTimer

from matrix_gui.core.panel.custom_panels.interfaces.base_panel_interface import PhoenixPanelInterface
from matrix_gui.core.class_lib.packet_delivery.packet.standard.command.packet import Packet
from matrix_gui.core.panel.control_bar import PanelButton
from matrix_gui.core.panel.quarantine import approve_archive, approve_restore
from matrix_gui.core.emit_gui_exception_log import emit_gui_exception_log

class TripwireLite(PhoenixPanelInterface):
    cache_panel = True
    received = pyqtSignal(str, object)

    def __init__(self, session_id, bus=None, node=None, session_window=None):
        super().__init__(session_id, bus, node=node, session_window=session_window)
        self.agent_uid = (node or {}).get("universal_id")
        self.pending = {}
        self._signals_connected = False
        self.setLayout(self._build_layout())
        self.received.connect(self._receive)
        self.timeout = QTimer(self)
        self.timeout.setInterval(1000)
        self.timeout.timeout.connect(self._expire)
        self._timers.append(self.timeout)
        self._handlers = {
            name: self._callback(name)
            for name in ("status_ack", "enforce_ack", "dryrun_ack", "reset_ack", "alerts_rx", "restore_ack", "archive_ack")
        }

    def _build_layout(self):
        layout = QVBoxLayout()

        layout.addWidget(QLabel("<b>Tripwire Lite – Commander Edition</b>"))

        # Tabs
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        # ======================================================
        # TAB 1: Controls
        # ======================================================
        dash = QWidget()
        dash_lay = QVBoxLayout()
        dash.setLayout(dash_lay)

        # --- Control Buttons ---
        row = QHBoxLayout()

        btn_refresh = QPushButton("Refresh Status")
        btn_refresh.clicked.connect(self._refresh_status)
        row.addWidget(btn_refresh)

        btn_enforce = QPushButton("Toggle Enforce")
        btn_enforce.clicked.connect(self._toggle_enforce)
        row.addWidget(btn_enforce)

        btn_dryrun = QPushButton("Toggle Dry-Run")
        btn_dryrun.clicked.connect(self._toggle_dryrun)
        row.addWidget(btn_dryrun)

        btn_reset = QPushButton("Reset Watches")
        btn_reset.clicked.connect(self._reset_watches)
        row.addWidget(btn_reset)

        dash_lay.addLayout(row)

        # --- Status Output ---
        self.status_text = QTextEdit()
        self.status_text.setReadOnly(True)
        dash_lay.addWidget(self.status_text)

        self.tabs.addTab(dash, "Controls")

        # ======================================================
        # TAB 2: Alerts Table
        # ======================================================
        alerts_table_tab = QWidget()
        alerts_table_lay = QVBoxLayout()
        alerts_table_tab.setLayout(alerts_table_lay)

        self.journal_status = QLabel()
        self.journal_status.setWordWrap(True)
        alerts_table_lay.addWidget(self.journal_status)
        self.alert_table = QTableWidget(0, 5)
        self.alert_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.alert_table.verticalHeader().hide()
        header = self.alert_table.horizontalHeader()
        # The native Windows header can paint white behind the Hive theme's light text.
        header.setStyleSheet("""
            QHeaderView { margin: 0; padding: 0; border: none; }
            QHeaderView::section {
                background-color: #1b1b1d;
                color: #e0e0e0;
                border: none;
                border-bottom: 1px solid #333338;
                padding: 6px;
            }
        """)
        header.setStretchLastSection(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.alert_table.setHorizontalHeaderLabels(
            ["Time", "Path", "Status", "Inspect", "Restore"]
        )
        alerts_table_lay.addWidget(self.alert_table)

        btn_row = QHBoxLayout()
        btn_refresh = QPushButton("Refresh List")
        btn_refresh.clicked.connect(lambda: self._list_alerts())
        btn_row.addWidget(btn_refresh)

        self.page = 0
        self.prev_page = QPushButton("Previous")
        self.next_page = QPushButton("Next")
        self.prev_page.clicked.connect(lambda: self._list_alerts(self.page - 1))
        self.next_page.clicked.connect(lambda: self._list_alerts(self.page + 1))
        for button in (self.prev_page, self.next_page):
            button.setEnabled(False)
            btn_row.addWidget(button)

        self.archive_button = QPushButton("Archive known-good file…")
        self.archive_button.clicked.connect(self._archive_file)
        btn_row.addWidget(self.archive_button)
        alerts_table_lay.addLayout(btn_row)
        self.tabs.addTab(alerts_table_tab, "Quarantine")
        return layout

    def _on_show(self):
        self.roots = []
        self.archive_button.setEnabled(False)
        self.timeout.start()
        self._refresh_status()
        self._list_alerts()

    def _list_alerts(self, page=0):
        self.prev_page.setEnabled(False)
        self.next_page.setEnabled(False)
        self.alert_table.setRowCount(0)
        self.journal_status.setText("Loading quarantine receipts…")
        self._send("list_alerts", "alerts_rx", page=page)

    def _show_receipts(self, content):
        self.alert_table.setRowCount(0)
        self.page, pages = content.get("page", 0), content.get("pages", 1)
        self.prev_page.setEnabled(self.page > 0)
        self.next_page.setEnabled(self.page + 1 < pages)
        self.journal_status.setText(
            f"Page {self.page + 1} of {pages}. "
            + ("Service receipts and recent failures from this run." if content.get("success") is True
             else "Quarantine service unavailable. Only recent local failures are shown.")
            + " Older local quarantine files are outside this journal."
        )
        for item in content.get("alerts", []):
            if not isinstance(item, dict):
                continue
            try:
                timestamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(item["timestamp"]))
                path, status = item["original_path"], item["status"]
                if not isinstance(path, str) or not isinstance(status, str):
                    continue
            except (KeyError, TypeError, ValueError, OSError, OverflowError):
                continue
            row = self.alert_table.rowCount()
            self.alert_table.insertRow(row)
            self.alert_table.setRowHeight(row, 42)
            state = "Known-good archive" if status == "archived" else status
            for index, value in enumerate((timestamp, path, state)):
                self.alert_table.setItem(row, index, QTableWidgetItem(value))
            inspect = QPushButton("Inspect")
            inspect.clicked.connect(lambda _, rec=item: self._inspect_alert(rec))
            self.alert_table.setCellWidget(row, 3, inspect)
            if self._restorable(item) and content.get("success") is True:
                restore = QPushButton("Restore")
                restore.clicked.connect(lambda _, rec=item: self._restore_item(rec))
                self.alert_table.setCellWidget(row, 4, restore)

    @staticmethod
    def _restorable(item):
        return (item.get("status") in ("quarantined", "archived") and item.get("kind") == "file"
                and isinstance(item.get("id"), str) and re.fullmatch("[0-9a-f]{32}", item["id"])
                and isinstance(item.get("original_path"), str))

    def _inspect_alert(self, item):
        dialog = QDialog(self)
        dialog.setWindowTitle("Tripwire record")
        layout = QVBoxLayout(dialog)
        text = QTextEdit()
        text.setReadOnly(True)
        text.setPlainText(json.dumps(item, indent=2))
        layout.addWidget(text)
        dialog.resize(680, 400)
        dialog.exec()
        dialog.deleteLater()

    def _confirm(self, title, text):
        prompt = QMessageBox(self)
        prompt.setWindowTitle(title)
        prompt.setTextFormat(Qt.TextFormat.PlainText)
        prompt.setIcon(QMessageBox.Icon.Warning)
        prompt.setText(text)
        prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        prompt.setDefaultButton(QMessageBox.StandardButton.No)
        confirmed = prompt.exec() == QMessageBox.StandardButton.Yes
        prompt.deleteLater()
        return confirmed and self._signals_connected

    def _archive_file(self):
        if "archive_ack" in self.pending or not self.roots:
            return
        path, ok = QInputDialog.getText(self, "Archive one file", "Absolute path on the server")
        if not ok:
            return
        if (not path.isprintable() or posixpath.normpath(path) != path or len(path) > 2048
                or not any(path.startswith(root + "/") for root in self.roots)):
            QMessageBox.warning(self, "Invalid path", "Choose a file under a configured quarantine root.")
            return
        if not self._confirm("Create a known-good archive?",
                             f"Agent {self.agent_uid}\nFile {json.dumps(path)}\n\n"
                             "The service will copy the current file and leave the original in place. "
                             "Have you independently verified that this file is clean?"):
            return
        try:
            approval = approve_archive(self.agent_uid, path)
        except Exception:
            QMessageBox.warning(self, "Archive cancelled", "Check the active deployment and unlocked vault.")
            return
        self.archive_button.setEnabled(False)
        self.journal_status.setText("Awaiting an archive receipt…")
        self._send("archive", "archive_ack", path=path, approval=approval)

    def _restore_item(self, item):
        if not self._restorable(item) or "restore_ack" in self.pending:
            return
        receipt = item["id"]
        source = "known-good archive" if item["status"] == "archived" else "quarantined file"
        confirmed = self._confirm(
            f"Restore one {source}?",
            f"Agent {self.agent_uid}\nReceipt {receipt}\nOriginal path {json.dumps(item['original_path'])}\n"
            f"SHA-256 {item.get('sha256', 'unavailable')}\n\n"
            "The original path must be vacant. Restoring a malicious file could expose the site. "
            "Have you verified this file is safe to restore?")
        if not confirmed:
            return
        try:
            approval = approve_restore(self.agent_uid, receipt)
        except Exception:
            QMessageBox.warning(self, "Restore cancelled", "Phoenix could not sign the approval. Check the active deployment and vault.")
            return
        self.alert_table.setEnabled(False)
        self.journal_status.setText("Awaiting a restore receipt…")
        self._send("restore_item", "restore_ack", receipt_id=receipt, approval=approval)

    def get_panel_buttons(self):
        return [
            PanelButton("🛡️", "Tripwire Lite", lambda: self.session_window.show_specialty_panel(self))
        ]

    def _refresh_status(self):
        self._send("status", "status_ack")

    def _toggle_enforce(self):
        self._send("toggle_enforce", "enforce_ack")

    def _toggle_dryrun(self):
        self._send("toggle_dry_run", "dryrun_ack")

    def _reset_watches(self):
        self._send("reset", "reset_ack")

    def _send(self, service, callback, **extra):
        if not self.agent_uid:
            return
        token = uuid.uuid4().hex
        self.pending[callback] = (token, time.monotonic() + 45, extra.get("receipt_id"))
        payload = dict(extra, target_universal_id=self.agent_uid, session_id=self.session_id,
                       return_handler="tripwire_panel." + callback, token=token)
        packet = Packet()
        packet.set_data({"handler": "cmd_service_request", "ts": time.time(),
                         "content": {"service": "tripwire.guard." + service, "payload": payload}})
        try:
            self.bus.emit("outbound.message", session_id=self.session_id,
                          channel="outgoing.command", packet=packet)
        except Exception as exc:
            emit_gui_exception_log("TripwirePanel._send", exc)
            self._unconfirmed(callback)

    def _callback(self, name):
        def callback(session_id, payload=None, **_):
            if (session_id == self.session_id and isinstance(payload, dict)
                    and payload.get("verified_sender") == self.agent_uid
                    and isinstance(payload.get("content"), dict)):
                self.received.emit(name, payload["content"])
        return callback

    def _receive(self, name, content):
        pending = self.pending.get(name)
        if (not self._signals_connected or not pending or content.get("token") != pending[0]
                or (name == "restore_ack" and content.get("receipt_id") != pending[2])):
            return
        self.pending.pop(name)
        if name == "alerts_rx":
            self._show_receipts(content)
        elif name == "restore_ack":
            self.alert_table.setEnabled(True)
            self._list_alerts()
            if content.get("success") is True:
                QMessageBox.information(self, "Tripwire", "The service confirmed this restore.")
            else:
                QMessageBox.warning(self, "Tripwire", "Restore unconfirmed. Check the latest service receipts.")
        elif name == "archive_ack":
            self.archive_button.setEnabled(bool(self.roots))
            self._list_alerts()
            if content.get("success") is True:
                QMessageBox.information(self, "Tripwire", "The service confirmed this archive.")
            else:
                QMessageBox.warning(self, "Tripwire", "Archive unconfirmed. Check the service receipts.")
        elif name == "status_ack":
            roots = content.get("quarantine_roots")
            self.roots = [r for r in roots if isinstance(r, str)] if isinstance(roots, list) else []
            self.archive_button.setEnabled(bool(self.roots) and "archive_ack" not in self.pending)
            self.status_text.setPlainText(json.dumps({k:v for k,v in content.items() if k != "token"}, indent=2))
        else:
            self._refresh_status()

    def _expire(self):
        for name, (_, deadline, _) in list(self.pending.items()):
            if time.monotonic() >= deadline:
                self._unconfirmed(name)

    def _unconfirmed(self, name):
        self.pending.pop(name, None)
        if name in ("alerts_rx", "restore_ack", "archive_ack"):
            self.archive_button.setEnabled(bool(self.roots) and "archive_ack" not in self.pending)
            self.alert_table.setEnabled(True)
            self.alert_table.setRowCount(0)
            self.journal_status.setText("No confirmation. Refresh the list to check the current state.")
        else:
            self.status_text.setPlainText("No confirmation. Refresh status before changing settings.")

    def on_deployment_updated(self, deployment):
        self.pending.clear()
        self.alert_table.setRowCount(0)
        self.alert_table.setEnabled(True)
        if self._signals_connected:
            self._on_show()

    def _connect_signals(self):
        if not self._signals_connected:
            for name, handler in self._handlers.items():
                self.bus.on("inbound.verified.tripwire_panel." + name, handler)
            self._signals_connected = True

    def _disconnect_signals(self):
        if self._signals_connected:
            self._signals_connected = False
            self.timeout.stop()
            self.pending.clear()
            self.alert_table.setEnabled(True)
            for name, handler in self._handlers.items():
                self.bus.off("inbound.verified.tripwire_panel." + name, handler)
