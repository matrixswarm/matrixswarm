"""Encrypted alerts must not inherit a chat client's fonts or colors."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "phoenix"))

from PyQt6.QtCore import QMimeData
from PyQt6.QtWidgets import QApplication

from matrix_gui.core.panel.custom_panels.discord_relay.discord_relay import DiscordRelay
from matrix_gui.core.panel.custom_panels.email_send.email_send import EmailSend
from matrix_gui.core.panel.custom_panels.telegram_relay.telegram_relay import TelegramRelay
from matrix_gui.modules.vault.services.vault_connection_singleton import VaultConnectionSingleton


class AlertPasteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @patch.object(VaultConnectionSingleton, "get")
    def test_rich_paste_uses_plain_envelope_without_chat_formatting(self, get_vault):
        get_vault.return_value.fetch_fresh.return_value = {}
        mime = QMimeData()
        envelope = "MATRIXSWARM-ENCRYPTED-ALERT-V1\nYWJjZA=="
        mime.setText(envelope)
        mime.setHtml('<span style="color:#000000">formatted preview</span>')
        for panel_class in (TelegramRelay, DiscordRelay, EmailSend):
            with self.subTest(panel=panel_class.__name__):
                panel = panel_class("test", Mock(), node={"universal_id": "lab"})
                self.addCleanup(panel.close)
                field = panel.encrypted_alert_input
                field.insertFromMimeData(mime)
                self.assertEqual(field.toPlainText(), envelope)
                self.assertFalse(field.acceptRichText())


if __name__ == "__main__":
    unittest.main()
