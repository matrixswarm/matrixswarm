"""A persistent public pairing and its exact, read-only routing grants."""
import json
import re

from PyQt6.QtWidgets import QCheckBox, QFormLayout, QLabel, QLineEdit, QPlainTextEdit
from .base_editor import BaseEditor


class ReflexPair(BaseEditor):
    jobs = {"system.health": "System Health", "alerts.summary": "Alert Recorder",
            "directory.check": "Directory Integrity"}

    def __init__(self, parent=None, new_conn=False, default_channel_options=None):
        super().__init__(parent, default_channel_options)
        self.label = QLineEdit(self.generate_default_label())
        self.public = QPlainTextEdit()
        self.public.setMaximumHeight(145)
        self.enabled = QCheckBox("Enable signed requests after deployment")
        self.targets = {}
        form = QFormLayout(self)
        note = QLabel("Paste the public JSON printed by exchange.py provision on the swarm host. "
                      "Never paste a private key. Enter an exact deployed agent UID for each permitted "
                      "job. Blank denies that job. Changes take effect after a new deploy and Railgun.")
        note.setWordWrap(True)
        form.addRow(note)
        form.addRow("Label", self.label)
        form.addRow("Public pairing", self.public)
        for job, label in self.jobs.items():
            target = self.targets[job] = QLineEdit()
            target.setPlaceholderText(f"{label} UID (optional)")
            form.addRow(job, target)
        form.addRow(self.enabled)
        form.addRow("Registry ID", self.serial)

    def get_directory_path(self):
        return ["config", "security", "reflex_pair"]

    def on_load(self, data):
        self.label.setText(data.get("label", ""))
        self.serial.setText(data.get("serial", ""))
        self.public.setPlainText(json.dumps(data.get("public", {}), indent=2))
        self.enabled.setChecked(data.get("enabled") is True)
        routes = data.get("routes", {})
        if not isinstance(routes, dict) or set(routes) - self.jobs.keys():
            raise ValueError("Unknown Reflex grants")
        for job, field in self.targets.items():
            field.setText(routes.get(job, ""))

    def deploy_fields(self):
        try:
            public = json.loads(self.public.toPlainText())
        except (ValueError, RecursionError):
            raise ValueError("Paste valid public pairing JSON.") from None
        if (not isinstance(public, dict) or set(public) !=
                {"pair", "client_uid", "swarm_uid", "client_public", "reflex_public"}
                or not isinstance(public["pair"], str)
                or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", public["pair"])
                or any(type(public[k]) is not int or not 0 < public[k] < 2**32-1
                       for k in ("client_uid", "swarm_uid"))
                or public["client_uid"] == public["swarm_uid"]
                or any(not isinstance(public[k], str) or not re.fullmatch("[a-f0-9]{64}", public[k])
                       for k in ("client_public", "reflex_public"))
                or public["client_public"] == public["reflex_public"]):
            raise ValueError("Expected the two distinct public keys, Linux UIDs and pair name only.")
        routes = {job: field.text().strip() for job, field in self.targets.items() if field.text().strip()}
        if any(not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", uid) for uid in routes.values()):
            raise ValueError("Use an exact agent UID for each job.")
        if self.enabled.isChecked() and not routes:
            raise ValueError("An enabled pairing needs at least one approved job.")
        return dict(public=public, routes=routes, enabled=self.enabled.isChecked())

    def serialize(self):
        return dict(serial=self.get_serial(), label=self.label.text().strip(), **self.deploy_fields())

    def is_validated(self):
        if not self.label.text().strip() or not self._require_serial()[0]:
            return False, "A label and Registry ID are required."
        try:
            self.deploy_fields()
        except ValueError as error:
            return False, str(error)
        return True, ""
