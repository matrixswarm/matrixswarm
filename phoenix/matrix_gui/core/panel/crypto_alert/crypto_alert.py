from PyQt6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget


class CryptoAlertPanel(QWidget):
    cache_panel = True  # lets Phoenix cache it

    def __init__(self, session_id, bus=None, session_window=None):
        super().__init__(session_window)
        self.session_id = session_id
        self.bus = bus
        self.session_window = session_window
        self.setObjectName("crypto_alert_panel")

        # existing layout init here …
        self.layout = QVBoxLayout(self)
        self.layout.addWidget(QLabel("📈 Crypto Alerts (Phoenix mode)"))

        # back button uses Phoenix home
        back_btn = QPushButton("⬅️ Back")
        back_btn.clicked.connect(self._go_home)
        self.layout.addWidget(back_btn)

        self.layout.addWidget(QLabel("Add Crypto Alert in the Workspace and redeploy with Railgun."))

    def _go_home(self):
        if self.session_window:
            self.session_window.show_default_panel()
