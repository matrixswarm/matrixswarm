import os
import sys
from pathlib import Path
from copy import deepcopy
import unittest
import threading
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "phoenix"))
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QDialog, QListWidget, QMessageBox
from matrix_gui.modules.railgun.deployment_cleanup import deployment_status, prepare_cleanup, track_attempt
from matrix_gui.modules.directive.directive_manager_dialog import DirectiveManagerDialog
from matrix_gui.modules.directive.deploy_options_dialog import DeployOptionsDialog
from matrix_gui.modules.vault.services.vault_core_singleton import VaultCoreSingleton
from matrix_gui.swarm_workspace.cls_lib.deployment.dialog.railgun import RailgunDialog, RailgunWorker


class CleanupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.vault = Mock()
        def record(host="192.0.2.1", universe="test", port=22):
            return {"universe": universe, "railgun_target_identity": {"host": host, "port": port}}
        self.vault.data = {"deployments": {"new": record(), "old": record(),
            "other-ip": record("192.0.2.2"), "other-universe": record(universe="other"),
            "other-port": record(port=2222), "legacy": {"universe": "test"}}}
        self.vault.patch.side_effect = lambda key, value: self.vault.data.update({key: value}) or True
        self.vault._lock = threading.RLock()
        self.vault._closed = False
        self.vault._workspace_active = None
        self.vault._workspace_queue = []
        self.vault.transform_section.side_effect = lambda key, fn: VaultCoreSingleton.transform_section(self.vault, key, fn)
        self.active = patch("matrix_gui.modules.vault.services.vault_core_singleton.VaultCoreSingleton.get", return_value=self.vault)
        self.active.start()
        self.addCleanup(self.active.stop)

    def test_matching_only_and_idempotent(self):
        finish = prepare_cleanup(self.vault, "new", True)
        self.assertEqual(finish(), 1)
        self.assertEqual(finish(), 0)
        self.assertEqual(set(self.vault.data["deployments"]), {"new", "other-ip", "other-universe", "other-port", "legacy"})

    def test_disabled_changed_and_later_records_are_preserved(self):
        self.assertEqual(prepare_cleanup(self.vault, "new", False)(), 0)
        finish = prepare_cleanup(self.vault, "new", True)
        self.vault.data["deployments"]["old"]["label"] = "edited"
        self.vault.data["deployments"]["later"] = deepcopy(self.vault.data["deployments"]["new"])
        self.assertEqual(finish(), 0)

    def test_failed_write_preserves_live_records(self):
        before = deepcopy(self.vault.data)
        finish = prepare_cleanup(self.vault, "new", True)
        self.vault.patch.side_effect = None
        self.vault.patch.return_value = False
        with self.assertRaises(RuntimeError):
            finish()
        self.assertEqual(self.vault.data, before)

    def test_replaced_current_record_blocks_cleanup(self):
        finish = prepare_cleanup(self.vault, "new", True)
        self.vault.data["deployments"]["new"]["label"] = "changed"
        with self.assertRaises(RuntimeError):
            finish()
        self.vault.patch.assert_not_called()

    def test_busy_vault_retains_records_and_allows_later_retry(self):
        finish = prepare_cleanup(self.vault, "new", True)
        self.vault._workspace_active = object()
        with self.assertRaises(RuntimeError):
            finish()
        self.assertIn("old", self.vault.data["deployments"])
        self.vault._workspace_active = None
        self.assertEqual(finish(), 1)

    def test_transform_and_patch_share_one_lock(self):
        attempted = []
        def probe():
            acquired = self.vault._lock.acquire(blocking=False)
            attempted.append(acquired)
            if acquired:
                self.vault._lock.release()
        def check():
            thread = threading.Thread(target=probe)
            thread.start()
            thread.join(1)
            self.assertFalse(thread.is_alive())
        def transform(records):
            check()
            records["added"] = {}
            return records
        def patch_section(key, records):
            check()
            self.vault.data[key] = records
            return True
        self.vault.patch.side_effect = patch_section
        self.assertTrue(self.vault.transform_section("deployments", transform))
        self.assertEqual(attempted, [False, False])

    def test_default_checkbox_checked_and_can_opt_out(self):
        dialog = DeployOptionsDialog({}, "test")
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(dialog.remove_previous.isChecked())
        dialog.remove_previous.setChecked(False)
        self.assertFalse(dialog.remove_previous.isChecked())

    def test_finish_requires_fresh_receipt_success_and_no_cancel(self):
        for code, fresh, cancelled in ((0, True, False), (1, True, False), (0, False, False), (0, True, True)):
            with self.subTest(code=code, fresh=fresh, cancelled=cancelled):
                cleanup = Mock(return_value=1)
                with patch.object(RailgunWorker, "start"):
                    dialog = RailgunDialog(None, {}, {}, "synthetic", {"success_cleanup": cleanup})
                self.addCleanup(dialog.deleteLater)
                dialog.worker.fresh_success = fresh
                if cancelled:
                    dialog.worker.cancel()
                dialog.finish(code)
                dialog.finish(code)
                self.assertEqual(cleanup.call_count, int(code == 0 and fresh and not cancelled))

    def test_initial_attempt_only_promotes_on_receipt_or_removes_before_dispatch(self):
        outcomes = (
            ("pre-dispatch failure", False, False, True, None),
            ("connection lost after dispatch", True, False, True, True),
            ("connection lost after receipt", True, True, True, None),
            ("zero exit without receipt", True, False, False, True),
            ("zero exit with receipt", True, True, False, None),
        )
        for name, dispatched, receipt, failed, pending in outcomes:
            with self.subTest(name=name):
                records = self.vault.data["deployments"]
                records["new"] = {**records["old"], "railgun_pending": True}
                resolve = track_attempt(self.vault, "new", records["new"])
                with patch.object(RailgunWorker, "start"):
                    dialog = RailgunDialog(None, {}, {}, "synthetic", {"record_outcome": resolve})
                self.addCleanup(dialog.deleteLater)
                dialog.worker._remote_started = dispatched
                dialog.worker.fresh_success = receipt
                with patch.object(VaultCoreSingleton, "get", return_value=self.vault):
                    if failed:
                        dialog.fail("SSH error")
                    else:
                        dialog.finish(0)
                records = self.vault.data["deployments"]
                self.assertEqual("new" in records, dispatched)
                self.assertEqual(records.get("new", {}).get("railgun_pending"), pending)
                self.assertIn("old", records)

    def test_receipt_requires_exact_request_and_supports_split_chunks(self):
        worker = RailgunWorker({}, {}, "synthetic", {"railgun_request_id": "a" * 32})
        worker._stdout(b"[RAILGUN][REPLAY] Request already completed (exit=0)\n")
        self.assertFalse(worker.fresh_success)
        marker = ("[RAILGUN][COMPLETED] request=" + "a" * 32 + " exit=0\n").encode()
        worker._stdout(marker[:25])
        worker._stdout(marker[25:])
        self.assertTrue(worker.fresh_success)

    def test_failure_receipt_retains_recovery_and_never_cleans_previous(self):
        request = "b" * 32
        receipt = f"[RAILGUN][COMPLETED] request={request} exit=77\r\n".encode()
        for lost in (True, False):
            records = self.vault.data["deployments"]
            records["new"] = dict(records["old"], railgun_pending=True)
            opts = dict(railgun_request_id=request, success_cleanup=Mock(),
                        record_outcome=track_attempt(self.vault, "new", records["new"]))
            with patch.object(RailgunWorker, "start"):
                dialog = RailgunDialog(None, {}, {}, "synthetic", opts)
            self.addCleanup(dialog.deleteLater)
            dialog.worker._remote_started = True
            dialog.worker._stdout(receipt.replace(b"bbb", b"aaa") + receipt.replace(b"77", b"770"))
            dialog.worker._stdout(receipt[:-1])
            self.assertIsNone(dialog.worker.failure_code)
            dialog.worker._stdout(receipt[-1:])
            if lost:
                dialog.fail("SSH reply lost")
            else:
                dialog.finish(77)
            records = self.vault.data["deployments"]
            opts["success_cleanup"].assert_not_called()
            self.assertIn("old", records)
            self.assertTrue(records["new"]["railgun_pending"])
            self.assertEqual(deployment_status(records["new"]), "Failed (exit 77)")

    def test_directive_list_preserves_identity_and_status_on_refresh(self):
        store = self.vault.get_store.return_value
        store.get_data.return_value = {
            "failed": dict(label="same :: label", railgun_pending=True, railgun_exit_code=77),
            "legacy": dict(label="same :: label"),
            "unknown": dict(label="same :: label", railgun_pending=True),
            "good": dict(label="same :: label", deployed_at="2026-12-16T09:10", railgun_exit_code=0),
        }
        dlg = DirectiveManagerDialog.__new__(DirectiveManagerDialog)
        QDialog.__init__(dlg)
        self.addCleanup(dlg.deleteLater)
        widget = dlg.deployed_list_widget = QListWidget(dlg)
        dlg._populate_deployed()
        dlg.refresh_lists()
        self.assertEqual(widget.count(), 4)
        statuses = ["Boot confirmed", "Saved", "Failed (exit 77)", "Boot unconfirmed"]
        for i, status in enumerate(statuses):
            self.assertTrue(widget.item(i).text().startswith(status))
        widget.setCurrentRow(2)
        self.assertEqual(widget.currentItem().data(Qt.ItemDataRole.UserRole), "failed")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as confirm:
            dlg._on_delete_deployed()
        self.assertIn("Failed (exit 77)", confirm.call_args.args[2])
        store.delete_dep.assert_called_once_with("failed")

    def test_success_cleanup_preserves_failed_and_unconfirmed_attempts(self):
        records = self.vault.data["deployments"]
        records["new"]["railgun_pending"] = True
        records["unknown"] = deepcopy(records["new"])
        records["failed"] = dict(records["new"], railgun_exit_code=77)
        cleanup = prepare_cleanup(self.vault, "new", True)
        track_attempt(self.vault, "new", records["new"])(confirmed=True)
        self.assertEqual(cleanup(), 1)
        records = self.vault.data["deployments"]
        self.assertNotIn("old", records)
        self.assertEqual(deployment_status(records["new"]), "Boot confirmed")
        self.assertEqual(deployment_status(records["unknown"]), "Boot unconfirmed")
        self.assertEqual(deployment_status(records["failed"]), "Failed (exit 77)")


if __name__ == "__main__":
    unittest.main()
