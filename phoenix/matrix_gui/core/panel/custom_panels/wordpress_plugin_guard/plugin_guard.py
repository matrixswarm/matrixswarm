import time
import uuid
from html import escape
from pathlib import PurePosixPath

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QVBoxLayout, QMessageBox, QHBoxLayout, QLabel, QPushButton, QTextBrowser

from matrix_gui.core.class_lib.packet_delivery.packet.standard.command.packet import Packet
from matrix_gui.core.emit_gui_exception_log import emit_gui_exception_log
from matrix_gui.core.panel.control_bar import PanelButton
from matrix_gui.core.panel.custom_panels.interfaces.base_panel_interface import PhoenixPanelInterface
from matrix_gui.core.panel.quarantine import approve_archive, approve_restore


class PluginGuard(PhoenixPanelInterface):
    """Manage trusted baselines and review administrator-managed plugin quarantine."""

    cache_panel = True
    received = pyqtSignal(dict)
    channel = "inbound.verified.plugin_guard.panel.update"

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.agent_uid = (self.node or {}).get("universal_id")
        self.pending = None
        self._actions = {}
        self._update_timer = QTimer(self)
        self._update_timer.setSingleShot(True)
        self._update_timer.timeout.connect(self._unconfirmed)
        self._timers.append(self._update_timer)
        self.received.connect(self._receive, Qt.ConnectionType.QueuedConnection)
        layout = QVBoxLayout(self)
        buttons = QHBoxLayout()
        buttons.addWidget(QLabel("WordPress Plugin Guard"))
        buttons.addStretch()
        self.show_status_btn = QPushButton("Show Status")
        self.enforce_btn = QPushButton("Enforce")
        self.block_btn = QPushButton("Block New")
        buttons.addWidget(self.show_status_btn)
        buttons.addWidget(self.enforce_btn)
        buttons.addWidget(self.block_btn)
        layout.addLayout(buttons)
        self.show_status_btn.clicked.connect(self._show_status)
        self.enforce_btn.clicked.connect(lambda: self._toggle("enforce"))
        self.block_btn.clicked.connect(lambda: self._toggle("block_new"))
        self.message = QLabel()
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.output_box = QTextBrowser()
        self.output_box.setOpenLinks(False)
        self.output_box.setOpenExternalLinks(False)
        self.output_box.anchorClicked.connect(self._handle_anchor)
        layout.addWidget(self.output_box)
        paging = QHBoxLayout()
        self.page = 0
        self.prev_page = QPushButton("Previous receipts")
        self.next_page = QPushButton("Next receipts")
        self.prev_page.clicked.connect(lambda: self._send("status", page=self.page - 1))
        self.next_page.clicked.connect(lambda: self._send("status", page=self.page + 1))
        self.page_label = QLabel()
        for widget in (self.prev_page, self.page_label, self.next_page):
            paging.addWidget(widget)
        layout.addLayout(paging)
        self._disable_edits()

    def _connect_signals(self):
        self.bus.on(self.channel, self._queue_output)

    def _disconnect_signals(self):
        self.bus.off(self.channel, self._queue_output)
        self._update_timer.stop()
        self.pending = None
        self._disable_edits()

    def get_panel_buttons(self):
        return [PanelButton("🧹", "Plugin Guard", lambda: self.session_window.show_specialty_panel(self))]

    def _on_show(self):
        self._show_status()

    def _disable_edits(self):
        self._actions.clear()
        self.prev_page.setEnabled(False)
        self.next_page.setEnabled(False)
        self.enforce_btn.setEnabled(False)
        self.block_btn.setEnabled(False)

    def _unconfirmed(self):
        self.pending = None
        self._disable_edits()
        self.show_status_btn.setEnabled(True)
        self.message.setText("No confirmation from this guard. Refresh status before trying again.")

    def _show_status(self):
        self.message.setText("Checking plugin status…")
        self._send("status")

    def _send(self, action, **extra):
        if self.pending:
            return
        if not self.agent_uid:
            self._unconfirmed()
            return
        token = uuid.uuid4().hex
        self.pending = (token, action, extra.get("receipt_id"))
        self._disable_edits()
        self.show_status_btn.setEnabled(False)
        self._update_timer.start(45000)
        payload = dict(extra, target_universal_id=self.agent_uid, session_id=self.session_id,
                       return_handler="plugin_guard.panel.update", token=token)
        try:
            packet = Packet()
            packet.set_data({"handler": "cmd_service_request", "ts": time.time(),
                             "content": {"service": "plugin.guard." + action, "payload": payload}})
            self.bus.emit("outbound.message", session_id=self.session_id, channel="outgoing.command", packet=packet)
        except Exception as exc:
            emit_gui_exception_log("PluginGuard._send", exc)
            self._unconfirmed()

    def _queue_output(self, session_id, payload=None, **_):
        if (session_id == self.session_id and isinstance(payload, dict)
                and payload.get("verified_sender") == self.agent_uid
                and isinstance(payload.get("content"), dict)):
            self.received.emit(payload["content"])

    def _receive(self, data):
        if (not self.pending or data.get("token") != self.pending[0]
                or data.get("agent_uid") != self.agent_uid):
            return
        _, action, receipt = self.pending
        self.pending = None
        self._update_timer.stop()
        self.show_status_btn.setEnabled(True)
        if data.get("operation"):
            if data.get("success") is not True:
                self.message.setText("Operation unconfirmed. Check the guard log and refresh status.")
            elif (action == "restore_plugin" and data.get("operation") == "restore"
                  and data.get("receipt_id") == receipt and data.get("plugin")):
                self.message.setText(f"Restored {data['plugin']}. Its trusted baseline was left unchanged.")
            elif (action == "archive" and data.get("operation") == "archive"
                  and data.get("plugin") and data.get("receipt_id")):
                self.message.setText(f"Archived {data['plugin']}. Receipt {data['receipt_id']}")
            elif (action == "quarantine" and data.get("operation") == "quarantine"
                  and data.get("plugin") and data.get("receipt_id")):
                self.message.setText(f"Quarantined {data['plugin']}. Receipt {data['receipt_id']}")
            else:
                self._unconfirmed()
                return
            if action != "status":
                self._send("status")
            return
        if "quarantine_available" not in data:
            self._unconfirmed()
            return
        if self.message.text() in ("Checking plugin status…", "Waiting for confirmation…"):
            self.message.setText(f"Last scan {data.get('last_scan', 'unknown')}")
        try:
            self._render(data)
        except (KeyError, TypeError, ValueError, AttributeError, OSError, OverflowError):
            self._unconfirmed()

    def _toggle(self, mode):
        enable = not self._modes[mode]
        if enable:
            scope = "untracked" if mode == "block_new" else "untracked and modified"
            if not self._confirm(f"Quarantine {scope} plugins automatically on the next scan?"):
                return
        self.message.setText("Waiting for confirmation…")
        self._send("block" if mode == "block_new" else "enforce", **{mode: enable})

    def _confirm(self, prompt):
        return QMessageBox.warning(
            self, "WordPress Plugin Guard", prompt,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def _handle_anchor(self, url):
        entry = self._actions.get(url.toString())
        if not entry or self.pending:
            return
        action, name, receipt = entry
        plugin = escape(name)
        path = str(PurePosixPath(self.plugin_dir) / name)
        prompts = {
            "archive": f"Confirm that {escape(path)} is known good and save a pristine archive? "
                       "This copies the current files without approving them or changing the live site.",
            "restore_plugin": f"Restore {plugin} to the live site? Review it first. Restoring leaves its "
                              f"baseline unchanged. Automatic enforcement may quarantine it again. Receipt {receipt}",
            "quarantine": f"Move {plugin} out of the active plugin directory?",
            "snapshot_plugin": f"Approve the current contents of {plugin} as the trusted baseline?",
            "disapprove_plugin": f"Remove the trusted baseline for {plugin}? Automatic enforcement may quarantine it.",
        }
        if not self._confirm(prompts[action]) or self._actions.get(url.toString()) != entry:
            return
        payload = {"plugin": name}
        try:
            if action == "restore_plugin":
                payload = {"receipt_id": receipt, "approval": approve_restore(self.agent_uid, receipt)}
            elif action == "archive":
                if ("/" in name or name in ("", ".", "..") or not path.startswith("/")
                        or PurePosixPath(path).parent != PurePosixPath(self.plugin_dir)):
                    raise ValueError("Invalid plugin path")
                payload["approval"] = approve_archive(self.agent_uid, path)
        except Exception:
            self.message.setText("Could not sign the request. Check the active deployment and unlocked vault.")
            return
        self.message.setText("Waiting for confirmation…")
        self._send(action, **payload)

    def _render(self, data):
        # QTextBrowser's HTML links otherwise retain the Windows light-theme blue.
        dark = self.output_box.palette().base().color().lightness() < 128
        link_color = "#48e5c2" if dark else "#005b94"
        self.output_box.document().setDefaultStyleSheet(
            f"a {{ color: {link_color}; text-decoration: underline; }}"
        )
        self.page, pages = data.get("page", 0), data.get("pages", 1)
        self.prev_page.setEnabled(self.page > 0)
        self.next_page.setEnabled(self.page + 1 < pages)
        self.page_label.setText(f"Receipts {self.page + 1} of {pages}")
        self._actions.clear()
        self.plugin_dir = data["plugin_dir"]
        writable = data.get("read_only") is False
        available = data.get("quarantine_available") is True
        self._modes = {"block_new": data["block_new"], "enforce": data["enforce_state"]}
        for mode, button, label in (("block_new", self.block_btn, "Block New"),
                                    ("enforce", self.enforce_btn, "Enforce")):
            button.setText(label + (" ON" if self._modes[mode] else " OFF"))
            button.setEnabled(writable and (available or self._modes[mode]))
        parts = []
        if not writable:
            parts.append("<p>Read-only monitoring. Changes are disabled.</p>")
        if not available:
            parts.append("<p>Quarantine unavailable. Check the service journal.</p>"
                         if data.get("quarantine_configured") else
                         "<p>Quarantine disabled. Enable the service in the workspace and redeploy via Railgun.</p>")

        def entry(name, actions, note="", receipt=None):
            # Filenames are untrusted. Link targets are local, single-render handles.
            parts.append(f"<p><b>{escape(name)}</b> {escape(note)}")
            for action, label in actions:
                if not writable or (not available and action in ("quarantine", "restore_plugin", "archive")):
                    continue
                key = "guard:" + uuid.uuid4().hex
                self._actions[key] = (action, name, receipt)
                parts.append(f" &nbsp; <a href='{key}'>{label}</a>")
            parts.append("</p>")

        def receipt_entry(item, label):
            can_restore = item.get("can_restore") is True
            when = time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(item["timestamp"]))
            note = f"Receipt {item['id']} · {when}"
            if item.get("sha256"):
                note += f" · SHA-256 {item['sha256']}"
            if not can_restore:
                note += " · Original path occupied"
            entry(item["plugin"], [("restore_plugin", label)] if can_restore else [], note, item["id"])

        parts.append("<h3>Tracked and clean</h3>")
        for name in data["tracked_clean"]:
            entry(name, [("disapprove_plugin", "Disapprove"), ("quarantine", "Quarantine"),
                         ("archive", "Archive known-good copy")])
        parts.append("<h3>Untracked plugins</h3>")
        for name in data["untracked"]:
            entry(name, [("snapshot_plugin", "Approve"), ("quarantine", "Quarantine"),
                         ("archive", "Archive known-good copy")])
        if available:
            parts.append("<h3>Quarantined plugins</h3>")
            if not data["quarantined_plugins"]:
                parts.append("<p>No active plugin receipts.</p>")
            for item in data["quarantined_plugins"]:
                receipt_entry(item, "Restore")
            parts.append("<h3>Pristine archives</h3>")
            parts.append("<p>Operator-confirmed copies. Restore only when the original directory is absent.</p>")
            for item in data.get("archived_plugins", []):
                receipt_entry(item, "Restore archive")
        parts.append("<h3>Integrity alerts</h3>")
        for name, info in data["tracked_alerts"].items():
            entry(name, [("snapshot_plugin", "Mark Clean"), ("quarantine", "Quarantine")],
                  info.get("reason", "Unknown change"))
        self.output_box.setHtml("".join(parts))
