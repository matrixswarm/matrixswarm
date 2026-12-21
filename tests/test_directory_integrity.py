import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "matrixos"))
sys.path.insert(0, str(ROOT / "phoenix_terminal"))
from agents.python_core.directory_integrity import monitor, directory_integrity as reflex
from phoenix_terminal.progress_diagnostics import progress_page, timestamp


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux descriptor-based scanning")
class ScannerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "site"
        self.root.mkdir()

    def scan(self):
        with patch.object(monitor, "validate_root", side_effect=lambda p: p):
            return monitor.snapshot(str(self.root))

    def test_root_constraints(self):
        for path in ("/", "/etc", "/var/www/site/", "/sites/../public_html", "/sites/a/public_html/../secrets",
                     "/var/www/site/*", "/srv/www//x", "/sites/a/releases/../x", None):
            with self.assertRaises(monitor.ScanError):
                monitor.validate_root(path)
        for path in ("/sites/site/public_html", "/sites/test/releases/r1/module", "/var/www/test", "/srv/www/a/x"):
            self.assertEqual(monitor.validate_root(path), path)

    def test_nested_files_contents_permissions_and_removal(self):
        p = self.root / "folder"
        p.mkdir()
        file = p / "one.php"
        file.write_text("alpha")
        original = self.scan()
        before = file.stat()
        file.write_text("bravo")
        os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
        modified = self.scan()
        self.assertEqual(monitor.changes(original, modified)["modified"], ["folder/one.php"])
        self.assertEqual(file.read_text(), "bravo")
        self.assertEqual(file.stat().st_ino, before.st_ino)
        file.chmod(file.stat().st_mode ^ 0o100)
        self.assertNotEqual(modified, self.scan())
        file.unlink()
        self.assertEqual(monitor.changes(original, self.scan())["removed"], ["folder/one.php"])

    def test_special_files_and_symlinks_never_followed(self):
        outside = self.root.parent / "outside"
        outside.write_text("secret")
        (self.root / "link").symlink_to(outside)
        os.mkfifo(self.root / "fifo")
        previous = self.scan()
        outside.write_text("something different")
        self.assertEqual(previous, self.scan())
        (self.root / "link").unlink()
        (self.root / "link").symlink_to("other")
        self.assertNotEqual(previous, self.scan())
        self.root = self.root / "link"
        with self.assertRaises(OSError):
            self.scan()

    def test_budget_failures(self):
        (self.root / "x").write_text("longer")
        for key in ("MAX_ENTRIES", "MAX_BYTES"):
            with patch.object(monitor, key, 1), self.assertRaisesRegex(monitor.ScanError, "RESOURCE_LIMIT"):
                self.scan()

    def test_replaced_during_read(self):
        file = self.root / "x"
        file.write_text("before")
        read = os.read
        def swap(*args):
            file.write_text("now different")
            return read(*args)
        with patch.object(monitor.os, "read", side_effect=swap), self.assertRaisesRegex(monitor.ScanError, "IO_FAILURE"):
            self.scan()


class AgentTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.a = reflex.Agent.__new__(reflex.Agent)
        self.a.path_resolution = dict(comm_path_resolved=temp.name, reboot_uuid="boot")
        self.a.command_line_args = dict(universal_id="observer")
        self.a.log = Mock()
        self.a._beacon = Mock()
        self.cfg = dict(directory="/var/www/test", allowed_requesters=["watchdog"])
        self.a._configure(self.cfg)
        self.sender = reflex.IdentityObject(True, "watchdog")
        self.request = dict(target="observer", request_id="a"*32, issued_at=int(time.time()), boot_id="boot")

    def page(self):
        self.a.progress.flush(force=True)
        document = json.loads((self.folder / "progress.json").read_text())
        return progress_page(dict(document, state="available"), timestamp(time.time()))

    def test_denial_repeat_and_restored_access(self):
        with patch.object(reflex, "snapshot", side_effect=[{"file":1},PermissionError(),PermissionError(),{"file":2}]):
            self.assertEqual(self.a._scan()["status"], "baseline")
            self.assertFalse(self.a._pending)
            self.assertEqual(self.a._scan()["reason"], "PERMISSION_DENIED")
            self.a._scan()
            self.assertEqual(len(self.a._pending), 1)
            page = self.page()
            self.assertEqual(page["assessment"], "blocked")
            self.assertEqual(page["operations"][0]["consecutive_failures"], 2)
            self.assertEqual(self.a._scan()["modified"], 1)
            self.assertEqual(self.page()["operations"][0]["recovery"], "success_after_failure")
            self.assertEqual(len(self.a._pending), 2)

    def test_pinned_mismatch_and_no_repeat(self):
        self.a._configure(dict(self.cfg, expected_sha256=monitor.fingerprint({"a":1})))
        with patch.object(reflex, "snapshot", side_effect=[{"a":0},{"a":0},{"a":1}]):
            self.assertEqual(self.a._scan()["pin"], "mismatch")
            self.assertEqual(self.a._scan()["pin"], "mismatch")
            self.assertEqual(len(self.a._pending), 1)
            self.assertEqual(self.a._scan()["pin"], "match")
            self.assertEqual(len(self.a._pending), 2)

    def test_invalid_configuration_does_not_scan(self):
        with patch.object(reflex, "snapshot") as scan:
            for override in (dict(directory="/etc"),dict(interval_sec=True),dict(allowed_requesters="all"),
                             dict(expected_sha256="bad")):
                self.a._configure(dict(self.cfg, **override))
                self.assertEqual(self.a._scan()["reason"],"INVALID_CONFIGURATION")
            scan.assert_not_called()

    def test_reject_unauthorized_stale_or_flexible_requests(self):
        for who in (None, reflex.IdentityObject(False,"watchdog"),reflex.IdentityObject(True,"other")):
            self.a.cmd_check_directory(self.request, {}, who)
            self.assertIsNone(self.a._requested)
        for extra in (dict(target="other"),dict(issued_at=0),dict(issued_at=int(time.time())+100),
                      dict(path="/etc"),dict(handler="unapproved"),dict(boot_id="old"),dict(request_id="bad")):
            self.a.cmd_check_directory(dict(self.request, **extra), {}, self.sender)
            self.assertIsNone(self.a._requested)

    def test_verified_reply_limited_and_replay_dropped(self):
        self.a.cmd_check_directory(self.request, {}, self.sender)
        self.a._send = Mock(return_value=True)
        with patch.object(reflex,"snapshot", return_value={"sensitive":1}):
            self.a.worker()
        uid, handler, result = self.a._send.call_args.args
        self.assertEqual((uid, handler), ("watchdog","cmd_directory_result"))
        self.assertNotIn("sensitive",str(result))
        self.assertEqual(result["request_id"],self.request["request_id"])
        self.a._last_request = 0
        self.a.cmd_check_directory(self.request, {}, self.sender)
        self.assertIsNone(self.a._requested)

    def test_delivery_failure_and_targeted_retry(self):
        endpoints = [Mock(), Mock()]
        for ep, name in zip(endpoints, ("first","second")):
            ep.get_universal_id.return_value = name
            ep.get_handler.return_value = "cmd_send_alert_msg"
        self.a.get_nodes_by_role = Mock(return_value=endpoints)
        self.a._send = Mock(side_effect=[True,False,True])
        self.a._notice("test")
        self.a._deliver()
        self.assertEqual(self.page()["operations"][1]["blocked_reason"], "IO_FAILURE")
        self.a._last_delivery = 0
        self.a._deliver()
        self.assertFalse(self.a._pending)
        self.assertEqual([c.args[0] for c in self.a._send.call_args_list], ["first","second","second"])
        self.assertEqual(self.page()["operations"][1]["recovery"], "success_after_failure")


class WorkspaceTests(unittest.TestCase):
    def test_real_offscreen_save_and_invalid_roots(self):
        import subprocess
        result = subprocess.run([sys.executable, "-B", "-c", """
import json
from pathlib import Path
from unittest.mock import Mock, patch
from PyQt6.QtWidgets import QApplication, QMessageBox
from matrix_gui.swarm_workspace.cls_lib.agent.config_editors.directory_integrity import DirectoryIntegrity

app = QApplication([])
meta = json.loads(Path("agents_meta/directory_integrity.json").read_text())
assert meta["constraints"][0]["packet_signing"] == {"in": True,"out":True}
node = Mock(config=meta["config"], _dirty=False)
editor = DirectoryIntegrity(node)
editor.show()
app.processEvents()
with patch.object(QMessageBox, "warning") as warning:
    editor.path.setText("/sites/test/public_html/../etc")
    editor._save()
    assert warning.called and node.config["directory"] == ""
    editor.path.setText("/sites/test/releases/v1/module")
    editor.allow.setPlainText("*")
    editor._save()
    assert warning.call_count == 2
editor.allow.setPlainText("watchdog-1")
editor.interval.setValue(60)
editor.pin.setText("A"*64)
editor.save_btn.click()
assert editor.result() == 1
assert node.config["expected_sha256"] == "a"*64 and node.config["interval_sec"] == 60
assert node.config["allowed_requesters"] == ["watchdog-1"]
assert node.config["service-manager"][0]["auth"]["sig"]
assert "quarantine_roots" not in node.config
reopened = DirectoryIntegrity(node)
assert reopened.path.text() == "/sites/test/releases/v1/module"
"""], cwd=ROOT / "phoenix", env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr.decode()[-1200:])
