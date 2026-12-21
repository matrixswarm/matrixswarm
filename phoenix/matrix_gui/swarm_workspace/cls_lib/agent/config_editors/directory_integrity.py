"""Workspace configuration for the read-only directory monitor."""
import re
from PyQt6.QtWidgets import QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QSpinBox

from .base_editor import BaseEditor


class DirectoryIntegrity(BaseEditor):
    def _build_form(self):
        note = QLabel(
            "Monitor one existing directory recursively. No permissions are granted and files are never moved. "
            "Use a real directory under /sites/<site>/public_html, /sites/<site>/releases/<release>, "
            "/var/www/<site> or /srv/www/<site>. Root paths cannot contain symlinks. "
            "Choose a small tree the swarm account can read (10,000 entries including root, 256 MiB per scan)."
        )
        note.setWordWrap(True)
        self.layout.addRow(note)
        self.path = QLineEdit(self.config.get("directory", ""))
        self.path.setMinimumWidth(380)
        self.interval = QSpinBox()
        self.interval.setRange(5, 86400)
        self.interval.setSuffix(" seconds")
        self.interval.setValue(self.config.get("interval_sec", 300))
        self.pin = QLineEdit(self.config.get("expected_sha256", ""))
        self.pin.setPlaceholderText("Blank learns a new baseline on each start")
        self.allow = QPlainTextEdit()
        self.allow.setMaximumHeight(95)
        self.allow.setPlaceholderText("Optional, one trusted agent UID per line")
        self.allow.setPlainText("\n".join(self.config.get("allowed_requesters", [])))
        self.layout.addRow("Directory", self.path)
        self.layout.addRow("Scan every", self.interval)
        self.layout.addRow("Known-good SHA-256", self.pin)
        self.layout.addRow("Signed check requests", self.allow)
        help_text = QLabel(
            "Changes and failed scans go to hive.alert. Pin the fingerprint from a reviewed, known-good "
            "scan to check across restarts. Leave the requester list blank for scheduled scans only."
        )
        help_text.setWordWrap(True)
        self.layout.addRow(help_text)

    def _save(self):
        root, pin = self.path.text().strip(), self.pin.text().strip().lower()
        allowed = [s.strip() for s in self.allow.toPlainText().splitlines() if s.strip()]
        error = None
        if (len(root) > 512 or not re.fullmatch(
                r"/(?:sites/[\w.-]+/(?:public_html|releases/[\w.-]+)|(?:var|srv)/www/[\w.-]+)(?:/[\w. -]+)*", root)
                or any(p in (".", "..") for p in root.split("/"))):
            error = "Enter an absolute web directory without wildcards, traversal or a trailing slash."
        elif pin and not re.fullmatch(r"[a-f0-9]{64}", pin):
            error = "Enter a 64-character SHA-256 fingerprint or leave it blank."
        elif (len(allowed) > 32 or len(allowed) != len(set(allowed))
              or any(not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", uid) for uid in allowed)):
            error = "Use up to 32 distinct agent IDs, one per line."
        if error:
            QMessageBox.warning(self, "Directory Integrity", error)
            return
        self.node.config.update(directory=root, expected_sha256=pin, interval_sec=self.interval.value(),
                                allowed_requesters=allowed)
        self.node.mark_dirty()
        self.accept()
