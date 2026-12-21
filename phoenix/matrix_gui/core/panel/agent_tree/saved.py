"""Offline deployment view. No bus, connectors or live panel loader."""
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QLabel, QTreeWidget, QTreeWidgetItem, QPushButton
from PyQt6.QtCore import Qt

READERS = {"telegram_relay": "Telegram", "discord_relay": "Discord", "email_send": "Email"}

class SavedTree(QWidget):
    def __init__(self, deployment, parent=None):
        super().__init__(parent)
        self.deployment = deployment
        box = QVBoxLayout(self)
        self.status = QLabel("OFFLINE  ·  Saved agents")
        self.status.setStyleSheet("color:#ffc268; font-size:18px; font-weight:bold; padding:6px")
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        message = QLabel("Live status unknown. Select a relay to read an encrypted alert.")
        message.setWordWrap(True)
        box.addWidget(message)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setStyleSheet("QTreeWidget { font-size:17px; } QTreeWidget::item { min-height:40px; }")
        box.addWidget(self.tree)
        self.open = QPushButton("Decrypt saved alert…")
        self.open.setStyleSheet("font-size:17px; min-height:42px; font-weight:bold;")
        self.open.setEnabled(False)
        box.addWidget(self.open)
        rows = {}
        agents = [a for a in deployment.get("agents",[]) if isinstance(a, dict) and isinstance(a.get("universal_id"), str) and a["universal_id"]]
        edges = {}
        for agent in agents:
            uid = agent["universal_id"]
            name = READERS.get(agent.get("name"))
            item = QTreeWidgetItem([f"{name}  ·  {uid}" if name else uid])
            item.setData(0, Qt.ItemDataRole.UserRole, uid)
            rows[uid] = item
            for child in agent.get("children") or []:
                if isinstance(child, str):
                    edges[child] = uid
        # Old vaults only stored a flat roster. Never invent parentage.
        for uid, item in rows.items():
            seen = {uid}
            key = uid
            while key in edges:
                key = edges[key]
                if key in seen:
                    edges.pop(uid, None)
                    break
                seen.add(key)
            par = rows.get(edges.get(uid))
            if par is None or par is item:
                self.tree.addTopLevelItem(item)
            else:
                par.addChild(item)
        self.tree.expandAll()
        self.tree.itemSelectionChanged.connect(self.changed)
        self.tree.itemDoubleClicked.connect(self.read_alert)
        self.open.clicked.connect(self.read_alert)

    def choice(self):
        item = self.tree.currentItem()
        if item is None:
            return
        uid = item.data(0, Qt.ItemDataRole.UserRole)
        matches = [a for a in self.deployment["agents"] if isinstance(a, dict) and a.get("universal_id") == uid]
        if len(matches)==1 and matches[0].get("name") in READERS:
            return matches[0]

    def changed(self):
        self.open.setEnabled(bool(self.choice()))

    def read_alert(self,*_):
        agent = self.choice()
        if agent:
            from .reader import AlertReader
            dialog = AlertReader(self.deployment, agent, self.window())
            try:
                dialog.exec()
            finally:
                dialog.deleteLater()
