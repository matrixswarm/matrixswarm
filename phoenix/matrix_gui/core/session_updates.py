"""One cockpit tab controls its own routine updates. Alerts have a separate path."""
import time
import uuid

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QWidget, QLabel, QPushButton, QComboBox, QHBoxLayout, QVBoxLayout
from matrix_gui.core.class_lib.packet_delivery.packet.standard.command.packet import Packet


class SessionUpdates(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.host = window
        self.ticket = window.deployment.get("_updates_ticket")
        self.mode = "once" if window.deployment.get("_updates_mode") == "once" else "live"
        self.ref = None
        self.sequence = 0
        self.pending = False
        self.ready = False
        self.log_token = None
        self.target = None
        self.connected = False
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self._expired)
        panel = QVBoxLayout(self)
        panel.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.selector = QComboBox(self)
        self.selector.addItems(["Live", "On demand"])
        self.selector.setCurrentIndex(int(self.mode == "once"))
        self.selector.setToolTip("This session only. Authorized alerts continue in both modes.")
        self.selector.setAccessibleName("Routine updates for this session")
        self.tree_button = QPushButton("Refresh tree")
        self.logs_button = QPushButton("Read logs once")
        self.logs_button.setToolTip("Request up to 100 recent log lines for the selected agent.")
        for widget in (self.selector, self.tree_button, self.logs_button):
            row.addWidget(widget)
        panel.addLayout(row)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        panel.addWidget(self.status)
        self.selector.currentIndexChanged.connect(self._switch)
        self.tree_button.clicked.connect(self.request)
        self.logs_button.clicked.connect(self.logs)
        self._show("Offline")
        self.setVisible(bool(self.ticket))

    def _show(self, text):
        self.status.setText(text)
        self.status.setStyleSheet("color: " + ("#52ebcb" if self.ready and self.mode=="live" else "#ffc46a"))
        available = self.connected and not self.pending and not self.log_token
        self.selector.setEnabled(available)
        self.tree_button.setEnabled(available)
        self.logs_button.setEnabled(bool(available and self.ready and self.target
                                         and self.mode == "once" and not self.host.log_paused))

    def _switch(self, index):
        self.mode = ("live", "once")[index]
        self.request()

    def open(self):
        self.connected = True
        if self.sequence and self.mode == "once":
            self._show("Reconnected · Refresh tree to request a new snapshot")
        else:
            self.request()

    def close_route(self):
        self.deadline.stop()
        self.connected = self.ready = self.pending = False
        self.ref = self.log_token = self.target = None
        self._show("Offline · Live alerts unavailable")

    def request(self):
        if not self.connected or self.pending or self.log_token:
            return
        self.ready = False
        self.pending = True
        self.sequence += 1
        self.ref = uuid.uuid4().hex
        w = self.host
        w.tree._update_queue.clear()
        w.tree.status_label.setText("Waiting for a verified tree…")
        if self.mode != "once" or getattr(self, "confirmed_mode", None) != "once":
            w.log_view.set_active_token(None)
            w.last_log_ts = None
        w._update_log_status_bar()
        self._show("Waiting for confirmation…")
        self.deadline.start(45000)
        pk = Packet()
        pk.set_data({"handler":"cmd_session_updates", "ts":time.time(),
                     "content":{"session_id":w.session_id, "ticket":self.ticket,
                                "sequence":self.sequence, "mode":self.mode, "ref":self.ref}})
        w.bus.emit("outbound.message", session_id=w.session_id, channel="outgoing.command", packet=pk)

    def accepts(self, message):
        if not self.ticket:
            return True
        if (not self.connected or not self.ref or message.get("updates_ref") != self.ref
                or message.get("updates_mode") != self.mode):
            return False
        if message.get("requested") is True:
            return self.pending
        return self.ready and self.mode == "live" and message.get("requested") is False

    def rendered(self):
        if not self.ticket or not self.pending:
            return
        self.pending = False
        self.ready = True
        self.confirmed_mode = self.mode
        self.host._update_log_status_bar()
        self.deadline.stop()
        self._show("Alerts live · " + ("Streaming" if self.mode=="live" else "Manual updates"))
        if self.mode == "live" and self.target:
            self.host.tree.request_logs(self.target, True)

    def select(self, uid):
        self.target = uid
        if self.log_token:
            self.log_token = None
            self.deadline.stop()
        self._show("Alerts live · Select Read logs once" if self.ready and self.mode=="once" else self.status.text())

    def logs(self):
        if not self.logs_button.isEnabled():
            return
        self.log_token = str(uuid.uuid4())
        self._show("Requesting recent logs…")
        self.deadline.start(45000)
        self.host.tree.request_logs(self.target, False, self.log_token)

    def received_log(self, content):
        if not self.ticket:
            return True
        if (not self.ready or content.get("updates_ref") != self.ref
                or content.get("session_id") != self.host.session_id
                or content.get("universal_id") != self.target):
            return False
        if self.mode == "live":
            return "snapshot" not in content
        if not self.log_token or content.get("token") != self.log_token:
            return False
        notes = {"ok":"Log snapshot received", "partial":"Partial log snapshot · recent lines only",
                 "empty":"No log entries", "unavailable":"Log snapshot unavailable"}
        state = content.get("snapshot")
        if state not in notes:
            return False
        self.deadline.stop()
        self.log_token = None
        self._show("Alerts live · " + notes[state])
        return True

    def _expired(self):
        if self.pending:
            self.pending = False
            self.ref = None
            self.host.tree.status_label.setText("Tree unconfirmed")
            self._show("Mode unconfirmed · Retry Refresh tree or check peer support")
        elif self.log_token:
            self.log_token = None
            self._show("No response · Retry Read logs once")
