"""Session-scoped, acknowledged worker configuration for Phoenix panels."""

import uuid

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from matrix_gui.core.class_lib.packet_delivery.packet.standard.command.packet import Packet


class LiveConfigClient(QObject):
    received = pyqtSignal(dict)
    failed = pyqtSignal(str)
    _incoming = pyqtSignal(dict)

    def __init__(self, panel, handler):
        super().__init__(panel)
        self.bus = panel.bus
        self.session_id = panel.session_id
        self.uid = (panel.node or {}).get("universal_id")
        self.event = "inbound.verified." + handler
        self.token = uuid.uuid4().hex
        self.pending = None
        self.connected = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._timeout)
        self._incoming.connect(self._receive)

    def connect_bus(self):
        if not self.connected and self.bus and self.uid:
            self.bus.on(self.event, self._callback)
            self.connected = True

    def disconnect_bus(self):
        self.timer.stop()
        self.pending = None
        if self.connected:
            self.connected = False
            self.bus.off(self.event, self._callback)

    def request(self, **fields):
        if self.pending:
            return
        if not self.connected:
            self.failed.emit("Agent connection unavailable.")
            return
        self.pending = uuid.uuid4().hex
        config = dict(fields, push_live_config=True, target_universal_id=self.uid,
                      session_id=self.session_id, token=self.token, request_id=self.pending)
        packet = Packet()
        packet.set_data({"handler": "cmd_update_agent",
                         "content": {"target_universal_id": self.uid, "config": config}})
        self.timer.start(30000)
        try:
            self.bus.emit("outbound.message", session_id=self.session_id,
                          channel="outgoing.command", packet=packet)
        except Exception:
            self.timer.stop()
            self.pending = None
            self.failed.emit("Could not send request. Refresh to check the agent.")

    def _callback(self, session_id, channel=None, source=None, payload=None, ts=None, **kwargs):
        if (session_id != self.session_id or not isinstance(payload, dict)
                or payload.get("verified_sender") != self.uid):
            return
        data = payload.get("content")
        if (isinstance(data, dict) and data.get("token") == self.token
                and data.get("agent_uid") == self.uid):
            # Dispatchers can call from a connector thread. Only touch Qt on the GUI thread.
            self._incoming.emit(data)

    def _receive(self, data):
        if not self.connected or not self.pending or data.get("request_id") != self.pending:
            return
        self.timer.stop()
        self.pending = None
        self.received.emit(data)

    def _timeout(self):
        self.pending = None
        self.failed.emit("No confirmation from the agent. Refresh to check its current setting.")
