"""Exercise the AI workspace with a real offscreen Qt widget."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class InspectionWorkspaceTests(unittest.TestCase):
    def test_scoped_read_controls_and_evidence_cleanup(self):
        # Some diagnostic tests establish a QCoreApplication in the runner.
        # Use a clean Qt process for the widget and its clipboard.
        case = textwrap.dedent("""
            from PyQt6.QtWidgets import QApplication
            from matrix_gui.modules.access_control.inspection_workspace import InspectionWorkspace

            app = QApplication([])
            submitted = []
            tab = InspectionWorkspace(
                "<b>Golden</b>", "golden-id", "golden", "session-id",
                [{"name": "log_health", "universal_id": "log-health-test"}],
                {"logs.read"}, lambda *args: submitted.append(args),
            )
            assert tab.actions.count() == 1
            assert not tab.run.isEnabled()
            tab.ready = True
            tab.update_controls()
            tab.run.click()
            assert submitted == [("logs.read", "log-health-test")]
            pending = tab.begin("logs.read")
            assert not tab.run.isEnabled()
            tab.cancel.click()
            assert pending.is_set()
            assert not tab.run.isEnabled()
            tab.request = None
            tab.show_evidence(lambda: True, {"runtime_id": "golden-boot"}, {
                "agent_id": "log-health-test", "observed_at": "2026-12-13T19:00:00Z",
                "truncated": True, "state": "readable", "entries": [],
            }, "logs.read")
            assert "Sample truncated" in tab.status.text()
            assert "log-health-test" in tab.text.toPlainText()
            tab.prompts.setCurrentText("Log Health restart")
            tab.copy_question()
            question = app.clipboard().text()
            assert "golden-id" in question and "fresh heartbeat" in question
            from phoenix_terminal.alert_access import RECOVERY_RULE
            tab.prompts.setCurrentText("Investigate an alert")
            tab.copy_question()
            assert RECOVERY_RULE in app.clipboard().text()
            tab.clear_evidence()
            assert not tab.text.toPlainText() and not tab.summary.text()

            from unittest.mock import Mock
            from matrix_gui.core.panel.home.terminal_access_controls import TerminalAccessControls
            from matrix_gui.modules.vault.terminal_access_policy import default_policy
            vault = Mock()
            vault.read.return_value = {"deployments": {"gold": {"label": "Gold", "agents": []}}}
            vault.access_control.policy.return_value = default_policy().to_record()
            controls = TerminalAccessControls(vault_authority=vault, terminal_mode=True, access_mode=True)
            controls.enabled_checkbox.setChecked(True)
            assert controls.alerts_checkbox.isEnabled() and not controls.alerts_checkbox.isChecked()
            assert not controls.railgun_checkbox.isEnabled()
            controls.alerts_checkbox.setChecked(True)
            row = controls.deployment_scope.topLevelItem(0)
            controls.set_deployment_selection(row, "alerts.read", True)
            controls.save_policy()
            vault.access_control.set_policy.assert_not_called()
            assert "Select Connect" in controls.summary.text()
            controls.connect_checkbox.setChecked(True)
            controls.set_deployment_selection(row, "sessions.open", True)
            controls.save_policy()
            permissions = vault.access_control.set_policy.call_args.kwargs["permissions"]
            assert permissions["alerts.read"] == {"deployment_ids": ["gold"], "enabled": True}
            assert not permissions["logs.read"]["enabled"]
            tab = InspectionWorkspace("Gold", "gold", "gold", "session", [], {"alerts.read"},
                                      lambda *args: submitted.append(args))
            assert tab.actions.currentText() == "Live alerts"
            tab.ready = True
            tab.update_controls()
            tab.run.click()
            assert submitted[-1][0] == "alerts.read"
            tab.show_evidence(None, {}, {"alerts": [], "coverage": "Unconfirmed", "gap": False}, "alerts.read")
            assert "Unconfirmed" in tab.summary.text()
            tab.clear_evidence()
            assert not tab.text.toPlainText() and not tab.summary.text()
        """)
        process = subprocess.run(
            [sys.executable, "-c", case], cwd=ROOT / "phoenix",
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_stale_scope_and_highlight_require_explicit_save_before_open(self):
        case = textwrap.dedent("""
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from unittest.mock import patch
            from PyQt6.QtCore import Qt
            from PyQt6.QtWidgets import QApplication, QWidget
            from matrix_gui.modules.access_control.access_control_dialog import AccessControlDialog
            from matrix_gui.modules.vault.services import vault_service_loader
            from matrix_gui.modules.vault.services.vault_core_singleton import VaultCoreSingleton
            from matrix_gui.modules.vault.crypto.vault_handler import load_vault_singlefile

            app = QApplication([])
            cockpit = QWidget()
            vault_service_loader.initialize()
            with TemporaryDirectory() as tmp:
                path = Path(tmp) / "test.json"
                data = {"deployments": {"backup": {"label": "Backup"}, "current": {"label": "Phoenix"}}}
                vault = VaultCoreSingleton.initialize(data, "test", path, ai_mode=True)
                vault.access_control.set_policy(enabled=True, permissions={
                    "agents.list": {"enabled": True, "deployment_ids": ["old"]}})
                dialog = AccessControlDialog(cockpit)
                controls = dialog.controls
                assert "old" in controls.policy_warning.text()
                assert not controls.enabled_checkbox.isChecked()
                controls.enabled_checkbox.setChecked(True)
                actions = {"agents.list", "alerts.read", "logs.read", "sessions.open", "swarms.list"}
                for action in actions:
                    controls.operation_checkboxes[action].setChecked(True)
                tree = controls.deployment_scope
                tree.setCurrentItem(tree.topLevelItem(1))
                assert "No deployment checked" in controls.summary.text()
                controls.save_button.click()
                assert "not saved" in controls.summary.text()
                assert "old" in controls.policy_warning.text()
                controls.check_row.click()
                for col in (1, 2, 3, 4, 6):
                    assert tree.topLevelItem(0).checkState(col) == Qt.CheckState.Unchecked
                    assert tree.topLevelItem(1).checkState(col) == Qt.CheckState.Checked
                assert tree.topLevelItem(1).checkState(5) == Qt.CheckState.Unchecked
                assert tree.topLevelItem(1).text(7) == "Blocked"
                with patch("matrix_gui.modules.access_control.live_gateway.LiveGateway") as gateway:
                    dialog.tabs.setCurrentIndex(1)
                    dialog.open_button.click()
                    gateway.assert_not_called()
                    assert dialog.tabs.currentIndex() == 0
                    controls.save_button.click()
                    assert controls.policy_warning.isHidden()
                    assert "AI policy saved" in controls.summary.text()
                    saved = load_vault_singlefile("test", str(path))["access_control"]["permissions"]
                    assert {action for action, rule in saved.items() if rule["enabled"]} == actions
                    assert all(saved[action]["deployment_ids"] == ["current"] for action in actions)
                    controls.lifetime_seconds.setValue(600)
                    dialog.open_button.click()
                    gateway.assert_not_called()
                    assert "unsaved" in controls.summary.text()
                    controls.lifetime_seconds.setValue(900)
                    gateway.return_value.closed = True
                    dialog.open_button.click()
                    gateway.assert_called_once()
                dialog.reject()
                vault.close()
        """)
        process = subprocess.run(
            [sys.executable, "-c", case], cwd=ROOT / "phoenix",
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
