"""Tripwire must not boot after a partially completed initialization."""

import ast
from collections import deque
from datetime import datetime, timezone
import re
import threading
import time
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "matrixos"))
from core.python_core.class_lib.packet_delivery.utility.encryption.utility.identity import IdentityObject
from core.python_core.class_lib.inotify_events.jedi_event_flow import JediEventFlow
from core.python_core.quarantine_client import receipt_page
from core.python_core.agent_progress import AgentProgress, failure_reason, path_target


class TripwireStartupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = {
            "quarantine_root": str(self.root / "quarantine"),
            "suspicious_extensions": [".php"],
            "quarantine_roots": [str(self.root)],
        }
        self.client = Mock(configured=True)
        self.identity = IdentityObject(True, "matrix")
        self.request = {"session_id": "session", "token": "token", "target_universal_id": "tripwire-fixture"}
        self.file = self.root / "test.php"
        self.file.touch()
        self.receipt = dict(status="quarantined", id="a"*32, kind="file", original_path=str(self.file),
                            device=self.file.stat().st_dev, inode=self.file.stat().st_ino, timestamp=12)
        self.client.quarantine.return_value = self.receipt
        self.client.restore.return_value = dict(self.receipt, status="restored")
        self.client.list_items.return_value = [self.receipt]
        self.restore = dict(self.request, receipt_id=self.receipt["id"], approval={"signature": "test"})
        self.log = Mock()
        self.beacon = Mock()
        self.register_beacon = Mock(return_value=self.beacon)
        fixture = self

        class BootFixture:
            def __init__(self):
                self.tree_node = {"config": fixture.config}
                self.path_resolution = {
                    "static_comm_path_resolved": str(fixture.root),
                    "comm_path_resolved": str(fixture.root),
                }
                self.command_line_args = {"universal_id": "tripwire-fixture"}
                self.log = fixture.log
                self.get_matrix_universal_id = lambda: "matrix"
                self.crypto_reply = Mock()
                self.check_for_thread_poke = fixture.register_beacon
                self.running = True

        # Load the real class body without starting a Linux process or importing
        # inotify on Windows. Only the boot environment and kernel probe are faked.
        source = ROOT / "matrixos/agents/python_core/tripwire_lite/tripwire_lite.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Agent")
        scope = {
            "BootAgent": BootFixture, "IdentityObject": IdentityObject,
            "os": os, "re": re, "threading": threading, "time": time, "deque": deque,
            "datetime": datetime, "timezone": timezone,
            "receipt_page": receipt_page,
            "JediEventFlow": JediEventFlow, "QuarantineClient": Mock(return_value=self.client),
            "interruptible_sleep": Mock(),
            "AgentProgress": AgentProgress, "failure_reason": failure_reason, "path_target": path_target,
        }
        exec(compile(ast.Module(body=[cls], type_ignores=[]), str(source), "exec"), scope)
        self.Agent = scope["Agent"]
        self.Agent._get_kernel_inotify_limits = lambda _self: (8192, 128)
        self.scope = scope

    def test_invalid_interval_cannot_leave_a_bootable_partial_agent(self):
        self.config["interval"] = "invalid"
        with self.assertRaises(ValueError):
            self.Agent()
        self.register_beacon.assert_not_called()

    def test_detect_only_mode_does_not_create_quarantine(self):
        self.config["enforce"] = False
        with patch.object(self.scope["os"], "makedirs", side_effect=PermissionError) as mkdir:
            agent = self.Agent()
        mkdir.assert_not_called()
        agent.worker()
        self.beacon.assert_called_once_with()

    def test_dry_run_mode_does_not_create_quarantine(self):
        self.config.update(enforce=True, dry_run=True)
        with patch.object(self.scope["os"], "makedirs", side_effect=PermissionError) as mkdir:
            agent = self.Agent()
        mkdir.assert_not_called()
        agent.worker()
        self.beacon.assert_called_once_with()

    def test_legacy_storage_is_never_written_or_needed(self):
        history = self.root / "tripwire_alerts.json"
        history.write_bytes(b"legacy ciphertext")
        agent = self.Agent()
        self.assertFalse((self.root / "quarantine").exists())
        self.assertIs(agent._emit_beacon, self.beacon)
        self.assertIs(agent._emit_beacon_trip_guard, self.beacon)
        self.assertEqual(history.read_bytes(), b"legacy ciphertext")
        agent.worker()
        self.beacon.assert_called_once_with()
        self.scope["interruptible_sleep"].assert_called_once_with(agent, 5)

    def test_new_template_has_no_automatic_permissions_or_bulk_restore(self):
        template = json.loads((ROOT / "phoenix/agents_meta/tripwire_lite.json").read_text(encoding="utf-8"))
        self.assertEqual(template["config"]["quarantine_roots"], [])
        self.assertNotIn("restore_all", str(template))
        self.assertFalse(hasattr(self.Agent, "cmd_restore_all"))

    def test_invalid_quarantine_path_stops_initialization(self):
        for value in (False, 17, [], {}):
            with self.subTest(value=value):
                self.config["quarantine_root"] = value
                with self.assertRaisesRegex(ValueError, "quarantine_root"):
                    self.Agent()

    def test_agent_never_reprocesses_its_quarantine(self):
        self.config["quarantine_root"] = ""
        agent = self.Agent()
        self.assertTrue(agent._is_ignored(str(self.root / "quarantine")))
        self.assertTrue(agent._is_ignored(str(self.root / "quarantine" / "timestamp" / "file.php")))
        self.assertFalse(agent._is_ignored(str(self.root / "quarantine-neighbor" / "file.php")))

    def test_monitoring_dry_run_and_unapproved_watch_never_request_a_move(self):
        for settings in ({"enforce": False}, {"enforce": True, "dry_run": True},
                         {"enforce": True, "dry_run": False, "quarantine_roots": ["/var/www/other"]}):
            with self.subTest(settings=settings):
                self.config.update(settings)
                agent = self.Agent()
                agent.drop_alert = Mock()
                agent._handle_event(str(self.root), self.file.name, ["IN_CREATE"])
                self.client.quarantine.assert_not_called()
                if settings["enforce"]:
                    self.assertIn(agent.drop_alert.call_args.args[0]["action"], ("detected", "would_quarantine"))
                else:
                    agent.drop_alert.assert_not_called()

    def test_service_failure_after_success_is_critical_and_cannot_be_restored(self):
        agent = self.Agent()
        agent.get_nodes_by_role = Mock(return_value=[Mock()])
        agent.pass_packet = Mock()
        data = Mock()
        agent.get_delivery_packet = Mock(return_value=data)
        agent._handle_event(str(self.root), self.file.name, ["IN_CREATE"])
        self.client.quarantine.assert_called_once_with(str(self.file), kind="file", reason="tripwire")
        self.client.quarantine.side_effect = PermissionError()
        agent._handle_event(str(self.root), self.file.name, ["IN_MODIFY"])
        self.assertEqual(agent.pass_packet.call_count, 2)
        alert = data.set_data.call_args.args[0]
        self.assertEqual(alert["level"], "critical")
        self.assertIn("quarantine_failed", alert["msg"])
        self.assertTrue(self.file.exists())
        self.assertFalse((self.root / "quarantine").exists())
        agent.cmd_list_alerts(self.request, {"content": self.request}, self.identity)
        records = agent.crypto_reply.call_args.kwargs["payload"]["alerts"]
        self.assertEqual(records[0], self.receipt)
        self.assertEqual(records[1]["status"], "quarantine_failed")
        self.assertNotIn("id", records[1])

    def test_unconfirmed_never_reports_success_or_hides_failure(self):
        self.config["quarantine_roots"] = []
        self.client.configured = False
        self.client.quarantine.return_value = dict(self.receipt, status="pending")
        self.client.list_items.side_effect = PermissionError()
        agent = self.Agent()
        agent.drop_alert = Mock()
        agent._handle_event(str(self.root), self.file.name, ["IN_CREATE"])
        self.client.quarantine.assert_not_called()
        self.assertEqual(agent.drop_alert.call_args.args[0]["action"], "quarantine_failed")
        agent.cmd_list_alerts(self.request, {"content": self.request}, self.identity)
        result = agent.crypto_reply.call_args.kwargs["payload"]
        self.assertFalse(result["success"])
        self.assertEqual(result["alerts"][0]["status"], "quarantine_failed")

    def test_unconfirmed_service_result_never_reports_quarantine(self):
        self.client.quarantine.return_value = dict(self.receipt, status="pending")
        agent = self.Agent()
        agent.drop_alert = Mock()
        agent._handle_event(str(self.root), self.file.name, ["IN_CREATE"])
        self.assertEqual(agent.drop_alert.call_args.args[0]["action"], "quarantine_failed")

    def test_new_directories_preserve_directory_only_watch_permissions(self):
        self.config["watch_paths"] = [{"path": str(self.root), "recursive": True, "watch_files": False}]
        directory = self.root / "new"
        directory.mkdir()
        (directory / "example.php").touch()
        agent = self.Agent()
        agent._safe_add_watch = Mock()
        agent._handle_new_directory(str(directory))
        agent._safe_add_watch.assert_called_once_with(str(directory))

    def test_archive_only_after_explicit_approval_and_inside_granted_directory(self):
        agent = self.Agent()
        req = dict(self.request, path=str(self.file), approval={"signature": "test"})
        self.client.archive.return_value = dict(self.receipt, status="archived")
        agent.cmd_archive(req, {"content": req}, IdentityObject(False, "matrix"))
        for change in ({"approval": None}, {"path": "/etc/hosts"}, {"path": str(self.root) + "/../a"}):
            modified = dict(req, **change)
            agent.cmd_archive(modified, {"content": modified}, self.identity)
        self.client.archive.assert_not_called()
        agent.cmd_archive(req, {"content": req}, self.identity)
        self.client.archive.assert_called_once_with(str(self.file), req["approval"])
        self.assertTrue(agent.crypto_reply.call_args.kwargs["payload"]["success"])
        self.client.quarantine.assert_not_called()
        self.assertTrue(self.file.exists())

    def test_restore_only_accepts_targeted_signed_matrix_requests(self):
        agent = self.Agent()
        for identity in (None, IdentityObject(False, "matrix"), IdentityObject(True, "other")):
            agent.cmd_restore_item(self.restore, {"content": self.restore}, identity)
            agent.cmd_toggle_enforce(self.request, {"content": self.request}, identity)
        self.assertTrue(agent._enforce)
        for change in ({"target_universal_id": "other"}, {"qpath": "foo"}, {"original_path": "foo"},
                       {"destination": "foo"}, {"token": ""},
                       {"receipt_id": "../foo"}, {"approval": None}):
            modified = dict(self.restore, **change)
            agent.cmd_restore_item(modified, {"content": modified}, self.identity)
        agent.cmd_restore_item(self.restore, {"content": self.request}, self.identity)
        self.client.restore.assert_not_called()
        self.client.restore.side_effect = PermissionError()
        agent.cmd_restore_item(self.restore, {"content": self.restore}, self.identity)
        self.assertFalse(agent.crypto_reply.call_args.kwargs["payload"]["success"])
        self.assertEqual(agent._restore_events, {})

    def test_successful_restore_skips_only_its_single_move_event(self):
        agent = self.Agent()
        agent.drop_alert = Mock()
        agent.cmd_restore_item(self.restore, {"content": self.restore}, self.identity)
        self.client.restore.assert_called_once_with(self.receipt["id"], self.restore["approval"])
        self.assertTrue(agent.crypto_reply.call_args.kwargs["payload"]["success"])
        agent._handle_event(str(self.root), self.file.name, ["IN_MOVED_TO"])
        self.client.quarantine.assert_not_called()
        agent._handle_event(str(self.root), self.file.name, ["IN_MODIFY"])
        self.client.quarantine.assert_called_once()
        agent._handle_event(str(self.root), self.file.name, ["IN_MOVED_TO"])
        self.assertEqual(self.client.quarantine.call_count, 2)

    def test_replaced_file_does_not_inherit_restore_exemption(self):
        agent = self.Agent()
        agent.drop_alert = Mock()
        agent.cmd_restore_item(self.restore, {"content": self.restore}, self.identity)
        self.file.rename(self.root / "previous.php")
        self.file.touch()
        agent._handle_event(str(self.root), self.file.name, ["IN_MOVED_TO"])
        self.client.quarantine.assert_called_once()


if __name__ == "__main__":
    unittest.main()
