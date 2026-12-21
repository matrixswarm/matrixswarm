"""Read only. This dialog has no bus, workers, command buttons or network connection."""
from datetime import datetime
from pathlib import Path
from PyQt6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPlainTextEdit,
                             QPushButton, QFileDialog)
from PyQt6.QtCore import Qt
from .archive import MAX_BYTES, read_saved_alert
from .saved import READERS

class AlertReader(QDialog):
    def __init__(self, deployment, agent, parent=None):
        super().__init__(parent)
        self.deployment = deployment
        self.agent = agent
        self.setStyleSheet("QPlainTextEdit, QLabel, QPushButton {font-size:17px;} QPushButton {min-height:38px;}")
        self.resize(820,630)
        self.setWindowTitle("Offline alert reader")
        box = QVBoxLayout(self)
        title=QLabel(f"OFFLINE   ·   {READERS[agent['name']]}   ·   {agent['universal_id']}")
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setStyleSheet("color:#ffc268; font-weight:bold; font-size:18px")
        box.addWidget(title)
        self.field=QPlainTextEdit()
        self.field.setPlaceholderText("Paste the entire encrypted alert or open the attached text file.")
        box.addWidget(self.field,1)
        actions=QHBoxLayout()
        box.addLayout(actions)
        for label,slot in [("Open text file…",self.load),("Clear",self.clear),("Decrypt",self.decrypt)]:
            button=QPushButton(label)
            button.clicked.connect(slot)
            actions.addWidget(button)
        self.decrypt_button=button
        self.status=QLabel("")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.status)
        self.output=QPlainTextEdit()
        self.output.setReadOnly(True)
        box.addWidget(self.output,2)
        self.field.textChanged.connect(self.reset)

    def reset(self):
        self.output.clear()
        self.status.setText("View only. Use the deployment that received this alert.")

    def clear(self):
        self.field.clear()
        self.reset()

    def done(self,code):
        self.clear()
        super().done(code)

    def load(self):
        filename,_=QFileDialog.getOpenFileName(self,"Open encrypted alert","","Text files (*.txt)")
        if not filename:
            return
        self.clear()
        try:
            path=Path(filename)
            if not path.is_file() or path.stat().st_size>MAX_BYTES:
                raise ValueError
            with path.open('rb') as f:
                content=f.read(MAX_BYTES+1)
            if len(content)>MAX_BYTES:
                raise ValueError
            self.field.setPlainText(content.decode("utf-8-sig"))
        except (OSError,ValueError):
            self.status.setText("Could not load the alert. Use a UTF-8 text file up to 512 KiB.")

    def decrypt(self):
        self.reset()
        try:
            a=self.agent
            result=read_saved_alert(self.field.toPlainText(),self.deployment,a["universal_id"],a["name"])
            when = ("Unknown" if result["sent_at"] is None else datetime.fromtimestamp(result["sent_at"]).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z"))
            state="Expired · view only" if result["expired"] else "Archived · view only"
            self.status.setText(f"Relay signature verified · {state}\nSent {when} · Reported origin {result['origin']}")
            self.output.setPlainText(result["message"] if "message" in result else result["subject"]+"\n\n"+result["body"])
        except Exception:
            self.status.setText("Could not verify this alert. Check the saved deployment, relay and complete encrypted alert.")
