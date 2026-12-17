"""Preparation cancellation must neither persist nor start a remote launch."""
import os
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "phoenix"))
from PyQt6.QtWidgets import QApplication, QDialog
from PyQt6.QtCore import QTimer
from matrix_gui.swarm_workspace.cls_lib.deployment import deploy as module


class CancellationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_quarantine_shows_all_scopes_and_defaults_to_cancel(self):
        from PyQt6.QtWidgets import QDialogButtonBox, QPlainTextEdit
        observed = []

        def inspect():
            dialog = self.app.activeModalWidget()
            buttons = dialog.findChild(QDialogButtonBox)
            cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
            approve = buttons.button(QDialogButtonBox.StandardButton.Yes)
            observed.append((cancel.isDefault(), approve.isDefault(),
                             dialog.findChild(QPlainTextEdit).toPlainText()))
            approve.click()

        roots = ["/var/www/one", "/var/www/two"]
        QTimer.singleShot(0, inspect)
        self.assertTrue(module.approve_quarantine(
            None, {"quarantine": [{"uid": "guard", "kind": "file", "roots": roots}]},
            host="example.local", universe="fixture", linux_user="matrix-fixture",
        ))
        self.assertEqual(observed[0][:2], (True, False))
        for field in ("matrix-fixture@example.local", "guard", *roots):
            self.assertIn(field, observed[0][2])

    def test_cancel_each_preparation_dialog(self):
        for phase in ("label", "options", "quarantine", "sources", "preview", "save-rejected", "success"):
            with self.subTest(phase=phase):
                vault = Mock()
                vault.data = {"deployments": {"existing": {"label": "keep"}}}
                vault.patch.return_value = phase != "save-rejected"
                # Exercise the actual locked transform, mocking only the final write.
                vault._lock = threading.RLock()
                vault._closed = False
                vault._workspace_active = None
                vault._workspace_queue = []
                vault.transform_section.side_effect = lambda key, fn: module.VaultCoreSingleton.transform_section(vault, key, fn)
                vault.get_store.return_value.get_namespace.return_value = {}
                opts = {"clown_car": phase == "sources", "universe": "test", "linux_user": "matrix-test", "railgun_target": {"serial": "synthetic"}}
                with patch.object(module.VaultCoreSingleton, "get", return_value=vault), patch.object(module.QInputDialog, "getText", return_value=("test", phase != "label")), patch.object(module, "DeployOptionsDialog") as options, patch.object(module, "AgentRootValidator") as sources, patch.object(module, "EncryptionStagingDialog") as preview, patch.object(module, "generate_swarm_encrypted_directive", return_value=({}, b"synthetic", "hash")), patch.object(module, "derive_runtime_capabilities", return_value={}), patch.object(module.RailgunDialog, "launch") as launch, patch.object(module.QMessageBox, "information"), patch.object(module.QMessageBox, "critical"), patch("builtins.print"):
                    options.return_value.exec.return_value = QDialog.DialogCode.Rejected if phase == "options" else QDialog.DialogCode.Accepted
                    options.return_value.get_options.return_value = opts
                    sources.return_value.run.return_value = None
                    preview.return_value.exec.return_value = QDialog.DialogCode.Rejected if phase == "preview" else QDialog.DialogCode.Accepted
                    if phase == "quarantine":
                        module.derive_runtime_capabilities.return_value = {
                            "quarantine": [{"uid": "tw", "kind": "file", "roots": ["/var/www/test"]}]
                        }
                        QTimer.singleShot(0, lambda: self.app.activeModalWidget().reject())
                    result = module.Deploy().deploy_directive(None, {"agents": {}}, SimpleNamespace(deployment={"agents": [], "certs": {}}), "workspace")
                    if phase == "quarantine":
                        preview.assert_not_called()
                        module.QMessageBox.critical.assert_not_called()
                    self.assertIs(result, phase == "success")
                    if phase == "success":
                        launch.assert_called_once()
                        saved = next(record for key, record in vault.patch.call_args.args[1].items() if key != "existing")
                        for key, value in saved["railgun_boot_options"].items():
                            self.assertEqual(value, launch.call_args.args[-1].get(key))
                        self.assertEqual(saved["railgun_request_id"], saved["railgun_boot_options"]["railgun_request_id"])
                    else:
                        launch.assert_not_called()
                    if phase not in ("success", "save-rejected"):
                        vault.patch.assert_not_called()
                    self.assertEqual(vault.data, {"deployments": {"existing": {"label": "keep"}}})


if __name__ == "__main__":
    unittest.main()
