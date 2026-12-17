"""Exercise the Tripwire panel and grant editor in offscreen Qt."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "phoenix"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox
from matrix_gui.swarm_workspace.cls_lib.agent.config_editors.mixin.list_editor_mixin import ListEditorDialog
from matrix_gui.core.panel.custom_panels.tripwire_lite import tripwire_lite as panel
from matrix_gui.swarm_workspace.cls_lib.agent.config_editors.tripwire_lite import TripwireLite as Editor


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.bus = Mock()
        self.view = panel.TripwireLite("session", self.bus, node={"universal_id": "tw-one"})
        self.view.show()
        self.app.processEvents()
        self.addCleanup(self.view.close)
        self.item = dict(id="a"*32, kind="file", status="quarantined", timestamp=22,
                         original_path="/var/www/blog/example.php", sha256="d"*64)

    def last_payload(self):
        return self.bus.emit.call_args.kwargs["packet"].get_packet()["content"]["payload"]

    def test_verified_receipts_and_failure_rows(self):
        payload = self.last_payload()
        self.assertEqual(payload["target_universal_id"], "tw-one")
        callback = self.view._handlers["alerts_rx"]
        records = [self.item, dict(self.item, status="restored"),
                   dict(self.item, status="quarantine_failed")]
        content = dict(token=payload["token"], success=True, alerts=records)
        callback("session", payload=dict(verified_sender="other", content=content))
        callback("different", payload=dict(verified_sender="tw-one", content=content))
        callback("session", payload=dict(verified_sender="tw-one", content=dict(content, token="old")))
        self.assertEqual(self.view.alert_table.rowCount(), 0)
        callback("session", payload=dict(verified_sender="tw-one", content=content))
        self.assertEqual(self.view.alert_table.rowCount(), 3)
        self.assertIsNotNone(self.view.alert_table.cellWidget(0, 4))
        for row in [1, 2]:
            self.assertIsNone(self.view.alert_table.cellWidget(row, 4))

    def test_journal_navigation(self):
        self.view._show_receipts({"success": True, "alerts": [self.item], "page": 0, "pages": 2})
        self.assertFalse(self.view.prev_page.isEnabled())
        self.view.next_page.click()
        self.assertEqual(self.last_payload()["page"], 1)
        self.view._show_receipts({"success": True, "alerts": [self.item], "page": 1, "pages": 2})
        self.assertFalse(self.view.next_page.isEnabled())
        self.view.prev_page.click()
        self.assertEqual(self.last_payload()["page"], 0)

    def test_operator_confirmation_required_and_restore_contains_no_path(self):
        self.bus.emit.reset_mock()
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.No) as confirm, \
                patch.object(panel, "approve_restore", return_value={"signature":"approved"}) as sign:
            self.view._restore_item(self.item)
            sign.assert_not_called()
            self.bus.emit.assert_not_called()
            confirm.return_value = QMessageBox.StandardButton.Yes
            self.view._restore_item(self.item)
            sign.assert_called_once_with("tw-one", self.item["id"])
        payload = self.last_payload()
        self.assertEqual(set(payload), {"target_universal_id", "session_id", "return_handler",
                                        "receipt_id", "token", "approval"})
        self.assertEqual(payload["receipt_id"], self.item["id"])
        self.assertEqual(payload["approval"], {"signature":"approved"})
        content = dict(token=payload["token"], success=True, receipt_id="b"*32)
        callback = self.view._handlers["restore_ack"]
        with patch.object(QMessageBox, "information") as message:
            callback("session", payload=dict(verified_sender="tw-one", content=content))
            message.assert_not_called()
            content["receipt_id"] = self.item["id"]
            callback("session", payload=dict(verified_sender="tw-one", content=content))
            message.assert_called_once()
        self.assertEqual(self.last_payload()["return_handler"], "tripwire_panel.alerts_rx")

    def test_editor_requires_explicit_valid_grants_and_preserves_watches(self):
        config = json.loads((ROOT / "phoenix/agents_meta/tripwire_lite.json").read_text())["config"]
        watches = config["watch_paths"].copy()
        node = Mock(config=config)
        editor = Editor(node)
        self.addCleanup(editor.close)
        self.assertEqual(editor.quarantine_roots.toPlainText(), "")
        with patch.object(QMessageBox, "warning") as warn:
            for invalid in ("/var/www", "/etc", "/sites/a/public_html/../b", "/var/www/a\n/var/www/a"):
                editor.quarantine_roots.setPlainText(invalid)
                editor._save()
                self.assertEqual(config["quarantine_roots"], [])
            self.assertEqual(warn.call_count, 4)
        editor.quarantine_roots.setPlainText("/sites/one/public_html/public\n/var/www/two")
        editor._save()
        self.assertEqual(config["quarantine_roots"], ["/sites/one/public_html/public", "/var/www/two"])
        self.assertEqual(config["watch_paths"], watches)

    def test_import_exact_grants_keeps_watches_and_review_is_required(self):
        columns = ["path", "recursive", "watch_dirs", "watch_files", "grant_read"]
        root = "/sites/example/public_html/module"
        child = root + "/Wip"
        watch = dict(path=root, recursive=True, watch_dirs=True, watch_files=False, grant_read=True)
        dlg = ListEditorDialog("Watch Paths", columns, [watch])
        self.addCleanup(dlg.close)
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "paths.txt"
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(file), "")), \
                    patch.object(QDialog, "exec", return_value=QDialog.DialogCode.Rejected) as review, \
                    patch.object(QMessageBox, "warning") as warning:
                for bad in ("", "/etc", child + "\n" + child, "\n".join(child + str(i) for i in range(33))):
                    file.write_text(bad)
                    dlg._import_read_grants()
                self.assertEqual(warning.call_count, 4)
                review.assert_not_called()
                file.write_text(child + "\n" + child + "/src\n")
                dlg._import_read_grants()
                self.assertEqual(dlg.get_data(), [watch])
                review.return_value = QDialog.DialogCode.Accepted
                dlg._import_read_grants()
                dlg._import_read_grants()
                self.assertEqual(dlg.get_data(), [
                    dict(watch, grant_read=False),
                    dict(watch, path=child, recursive=False),
                    dict(watch, path=child + "/src", recursive=False),
                ])

    def test_guard_read_is_explicit_and_validated_per_directory(self):
        config = {"watch_paths": [{"path": "/var/www/blog", "grant_read": True}]}
        editor = Editor(Mock(config=config))
        editor._save()
        self.assertTrue(config["watch_paths"][0]["grant_read"])
        self.assertFalse(config["quarantine_roots"])
        with patch.object(editor, "_collect_list_data", return_value=[{"path": "/etc", "grant_read": True}]), \
                patch.object(QMessageBox, "warning") as warning:
            editor._save()
            warning.assert_called_once()
        self.assertEqual(config["watch_paths"][0]["path"], "/var/www/blog")

    def test_archiving_requires_approval_and_remains_distinct_from_quarantine(self):
        path = "/var/www/blog/example.php"
        token = self.view.pending["status_ack"][0]
        self.view._handlers["status_ack"]("session", payload=dict(
            verified_sender="tw-one", content=dict(token=token, quarantine_roots=["/var/www/blog"])))
        self.assertTrue(self.view.archive_button.isEnabled())
        self.bus.emit.reset_mock()
        with patch.object(panel.QInputDialog, "getText", return_value=(path, True)), \
                patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.No) as confirm, \
                patch.object(panel, "approve_archive", return_value={"signature":"test"}) as sign:
            self.view._archive_file()
            self.bus.emit.assert_not_called()
            sign.assert_not_called()
            confirm.return_value = QMessageBox.StandardButton.Yes
            self.view._archive_file()
            sign.assert_called_once_with("tw-one", path)
        self.assertEqual(self.last_payload()["approval"], {"signature":"test"})
        self.assertEqual(self.last_payload()["path"], path)
        self.assertEqual(self.last_payload()["return_handler"], "tripwire_panel.archive_ack")
        self.view._show_receipts({"success": True, "alerts": [dict(self.item, status="archived")]})
        self.assertEqual(self.view.alert_table.item(0, 2).text(), "Known-good archive")
        self.assertIsNotNone(self.view.alert_table.cellWidget(0, 4))

    def test_editor_migrates_legacy_roles_only_on_save(self):
        config = json.loads((ROOT / "phoenix/agents_meta/tripwire_lite.json").read_text())["config"]
        legacy = ["tripwire.guard.restore_item@cmd_restore_item", "tripwire.guard.restore_all@cmd_restore_all",
                  "tripwire.guard.delete_alert@cmd_delete_alert", "custom.role@cmd_custom"]
        config["service-manager"][0]["role"] = legacy.copy()
        editor = Editor(Mock(config=config))
        self.addCleanup(editor.close)
        self.assertEqual(config["service-manager"][0]["role"], legacy)
        editor._save()
        self.assertEqual(config["service-manager"][0]["role"],
                         [legacy[0], legacy[-1], "tripwire.guard.archive@cmd_archive"])
