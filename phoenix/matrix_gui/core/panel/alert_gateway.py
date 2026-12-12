"""Live swarm alert control shared by the email, Telegram and Discord panels."""

from PyQt6.QtWidgets import QGroupBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from matrix_gui.core.panel.live_config import LiveConfigClient


class AlertGatewayControl(QGroupBox):
    _errors = {
        "missing_profile": "In Swarms, select this agent and assign its gateway key (persistent_state) "
                           "under Requirements. Then redeploy.",
        "state_unavailable": "Saved state could not be read. Check the Registry key and agent logs.",
        "save_failed": "Could not save the change. The previous setting is still active.",
        "stale": "The setting changed elsewhere. Review the current state before trying again.",
        "invalid_request": "The agent rejected this change.",
    }

    def __init__(self, panel):
        super().__init__("Swarm alert gateway", panel)
        self.client = LiveConfigClient(panel, "alert_gateway.status")
        self.client.received.connect(self._show_status)
        self.client.failed.connect(self._unconfirmed)
        self.revision = None
        self.enabled = None
        self.state = QLabel()
        self.toggle = QPushButton("Activate")
        self.refresh = QPushButton("Refresh")
        self.note = QLabel()
        self.note.setWordWrap(True)
        row = QHBoxLayout()
        row.addWidget(self.state, 1)
        row.addWidget(self.toggle)
        row.addWidget(self.refresh)
        layout = QVBoxLayout(self)
        layout.addLayout(row)
        layout.addWidget(self.note)
        self.toggle.clicked.connect(lambda: self._request("set"))
        self.refresh.clicked.connect(self.load)
        self._unconfirmed("")

    def load(self):
        self.client.connect_bus()
        self._request("status")

    def _request(self, operation):
        if self.client.pending or (operation != "status" and not self.revision):
            return
        fields = {"alert_gateway": operation}
        if operation == "set":
            fields["revision"] = self.revision
            fields["alerts_enabled"] = not self.enabled
        self._unconfirmed("Waiting for the agent to confirm…")
        self.refresh.setEnabled(False)
        self.client.request(**fields)

    def _unconfirmed(self, reason):
        self.revision = None
        self.enabled = None
        self.state.setText("Unconfirmed")
        self.note.setText(reason)
        self.note.setVisible(bool(reason))
        self.toggle.setEnabled(False)
        self.refresh.setEnabled(True)

    def _show_status(self, data):
        enabled, revision = data.get("alerts_enabled"), data.get("revision")
        error, override = data.get("error"), data.get("override")
        if (type(enabled) is not bool or type(override) is not bool
                or not isinstance(revision, str) or not revision
                or (error is not None and (not isinstance(error, str) or error not in self._errors))):
            self._unconfirmed("Unexpected reply. Refresh to check the agent.")
            return
        self.enabled = enabled
        self.revision = revision
        source = "saved setting" if override else "deployment default"
        if error == "state_unavailable":
            source = "storage error"
        self.state.setText(f"{'Active' if enabled else 'Inactive'} · {source}")
        self.toggle.setText("Deactivate" if enabled else "Activate")
        available = error not in ("missing_profile", "state_unavailable")
        self.toggle.setEnabled(available)
        self.refresh.setEnabled(True)
        self.note.setText(self._errors.get(error, ""))
        self.note.setVisible(error is not None)
