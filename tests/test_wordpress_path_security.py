"""Untrusted RPC names must not escape the guard's managed directories."""
import ast
try:
    import fcntl
except ImportError:
    fcntl = None
from functools import wraps
import threading
import os
import stat
from pathlib import Path
import re
from unittest.mock import Mock, patch
import tempfile
import time
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "matrixos/agents/python_core/wordpress_plugin_guard/wordpress_plugin_guard.py"
tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
helpers = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in {"_panel_command", "_snapshot_root", "_serialize_manifest", "_safe_component", "_safe_child", "_reject_linked_tree", "_raise_walk_error"}]
agent = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Agent")
names = {"_set_mode", "cmd_enforce", "cmd_toggle_block", "cmd_archive_plugin", "_containment_request", "_quarantine", "_receipts", "_normalize_folder_name", "cmd_snapshot_plugin", "cmd_disapprove_plugin", "cmd_quarantine_plugin", "cmd_restore_plugin"}
methods = [n for n in agent.body if isinstance(n, ast.FunctionDef) and n.name in names]
scope = {"IdentityObject": Mock, "re": re, "wraps": wraps, "fcntl": fcntl, "stat": stat, "os": os, "time": time}
exec(compile(ast.Module(body=helpers + methods, type_ignores=[]), str(SOURCE), "exec"), scope)


class Guard:
    _normalize_folder_name = scope["_normalize_folder_name"]
    cmd_snapshot_plugin = scope["cmd_snapshot_plugin"]
    cmd_disapprove_plugin = scope["cmd_disapprove_plugin"]
    cmd_archive_plugin = scope["cmd_archive_plugin"]
    cmd_quarantine_plugin = scope["cmd_quarantine_plugin"]
    _containment_request = scope["_containment_request"]
    _set_mode = scope["_set_mode"]
    cmd_enforce = scope["cmd_enforce"]
    cmd_toggle_block = scope["cmd_toggle_block"]
    _quarantine = scope["_quarantine"]
    _receipts = scope["_receipts"]
    cmd_restore_plugin = scope["cmd_restore_plugin"]

    def __init__(self, root):
        self._manifest_lock = threading.RLock()
        self.plugin_dir = str(root / "plugins")
        self.read_only = False
        self.enforce = False
        self.block_new = False
        self.quarantine_client = Mock(configured=True)
        self.command_line_args = {"universal_id": "guard"}
        self.get_matrix_universal_id = lambda: "matrix"
        self._broadcast_output = Mock()
        self.drop_alert = Mock()
        self.snapshot_root = str(root / "snapshots")
        self.site_id = "site1"
        self.manifest = {"tracked_plugins": {}, "untracked_plugins": {}}
        self.snapshots = []

    def log(self, *args, **kwargs):
        pass

    def _ensure_dir(self, path):
        os.makedirs(path, exist_ok=True)

    def _load_manifest(self):
        return self.manifest

    def _save_manifest(self, manifest):
        self.manifest = manifest

    def _snapshot_plugin(self, path, manifest):
        self.snapshots.append((path, manifest))

    def _register_plugin(self, manifest, plugin, normalized):
        manifest["tracked_plugins"][plugin] = {"normalized": normalized}

    def _begin_approval(self, plugin, normalized):
        self.manifest.setdefault("pending_approvals", {})[normalized] = plugin

    def _finish_approval(self, plugin, normalized):
        self._register_plugin(self.manifest, plugin, normalized)
        del self.manifest["pending_approvals"][normalized]

    def _cmd_list_alert_status(self, *args):
        pass


class WordpressPathSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for directory in ("plugins", "quarantine", "snapshots/site1", "outside"):
            (self.root / directory).mkdir(parents=True)
        self.victim = self.root / "outside" / "fixture.txt"
        self.victim.write_text("safe", encoding="utf-8")
        self.guard = Guard(self.root)
        self.identity = Mock()
        self.identity.has_verified_identity.return_value = True
        self.identity.get_sender_uid.return_value = "matrix"
        self.req = dict(session_id="session", token="token", target_universal_id="guard")
        self.item = dict(status="quarantined", kind="plugin", id="d"*32, timestamp=12,
                         original_path=str(self.root / "plugins/example"))
        self.client = self.guard.quarantine_client
        self.client.list_items.return_value = [self.item]
        self.client.restore.return_value = dict(self.item, status="restored")

    def call(self, name, plugin):
        req = dict(self.req, plugin=plugin)
        getattr(self.guard, name)(req, {"content": req}, self.identity)

    def restore(self, **fields):
        req = dict(self.req, receipt_id=self.item["id"], approval={"signature": "approval"})
        req.update(fields)
        self.guard.cmd_restore_plugin(req, {"content": req}, self.identity)

    def test_unreadable_subdirectory_does_not_pass_snapshot_walk(self):
        from unittest.mock import patch
        def fail_walk(_path, **kwargs):
            kwargs["onerror"](PermissionError("denied"))
            yield
        with patch.object(os, "walk", side_effect=fail_walk):
            with self.assertRaises(PermissionError):
                scope["_reject_linked_tree"](str(self.root / "plugins"))

    def test_rpc_commands_reject_escape_components(self):
        commands = ("cmd_snapshot_plugin", "cmd_disapprove_plugin", "cmd_quarantine_plugin", "cmd_restore_plugin")
        for command in commands:
            for name in ("../outside", "..", ".", str(self.root / "outside"), "a/b", "a\\b", "x\nfile"):
                with self.subTest(command=command, name=name):
                    self.call(command, name)
                    self.assertTrue(self.victim.exists())
                    self.assertFalse(self.guard.snapshots)

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links unavailable")
    def test_rpc_commands_refuse_linked_plugin_and_quarantine(self):
        try:
            (self.root / "plugins" / "linked").symlink_to(self.root / "outside", target_is_directory=True)
            (self.root / "quarantine" / "linked").symlink_to(self.root / "outside", target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symbolic link creation unavailable: {type(exc).__name__}")
        for command in ("cmd_snapshot_plugin", "cmd_quarantine_plugin", "cmd_restore_plugin"):
            with self.subTest(command=command):
                self.call(command, "linked")
                self.assertTrue(self.victim.exists())
                self.assertFalse(self.guard.snapshots)

    def test_forged_manifest_name_cannot_delete_outside_snapshot(self):
        outside = self.root / "snapshots" / "outside.json"
        outside.write_text("fixture", encoding="utf-8")
        self.guard.manifest["tracked_plugins"]["valid"] = {"normalized": "../outside"}
        self.call("cmd_disapprove_plugin", "valid")
        self.assertTrue(outside.exists())
        self.assertIn("valid", self.guard.manifest["tracked_plugins"])

    def test_linked_snapshot_directory_cannot_delete_outside_file(self):
        site = self.root / "snapshots" / "site1"
        site.rmdir()
        try:
            site.symlink_to(self.root / "outside", target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symbolic link creation unavailable: {type(exc).__name__}")
        victim = self.root / "outside" / "valid.json"
        victim.write_text("safe", encoding="utf-8")
        self.guard.manifest["tracked_plugins"]["valid"] = {"normalized": "valid"}
        try:
            self.call("cmd_disapprove_plugin", "valid")
        except ValueError:
            pass  # POSIX lock acquisition rejects the linked site before dispatch.
        self.assertTrue(victim.exists())
        self.assertIn("valid", self.guard.manifest["tracked_plugins"])

    def test_snapshot_uses_actual_suffixed_plugin_directory(self):
        source = self.root / "plugins" / "example_1234"
        source.mkdir()
        self.call("cmd_snapshot_plugin", source.name)
        self.assertEqual(len(self.guard.snapshots), 1)
        self.assertEqual(Path(self.guard.snapshots[0][0]), source)

    def test_manual_quarantine_returns_receipt(self):
        (self.root / "plugins/example").mkdir()
        self.client.quarantine.return_value = self.item
        self.call("cmd_quarantine_plugin", "example")
        self.client.quarantine.assert_called_once_with(self.item["original_path"], kind="plugin",
                                                       reason="wordpress_plugin_guard")
        self.assertEqual(self.guard._broadcast_output.call_args.args[0]["receipt_id"], self.item["id"])
        self.assertFalse(any(getattr(method, "name", "") == "cmd_delete_quarantined_plugin"
                             for method in agent.body))

    def test_denied_quarantine_reports_failure(self):
        (self.root / "plugins/example").mkdir()
        self.client.quarantine.side_effect = PermissionError("denied")
        self.call("cmd_quarantine_plugin", "example")
        self.assertFalse(self.guard._broadcast_output.call_args.args[0]["success"])
        self.assertEqual(self.guard.drop_alert.call_args.args[0]["action"], "quarantine_failed")
        self.assertTrue((self.root / "plugins/example").is_dir())

    def test_known_good_archive_requires_explicit_signed_request(self):
        source = self.root / "plugins/example"
        source.mkdir()
        self.call("cmd_archive_plugin", "example")
        self.client.archive.assert_not_called()
        req = dict(self.req, plugin="example", approval={"signature": "granted"})
        self.client.archive.return_value = dict(self.item, status="archived")
        self.guard.cmd_archive_plugin(req, {"content": req}, self.identity)
        self.client.archive.assert_called_once_with(str(source), req["approval"])
        self.assertTrue(self.guard._broadcast_output.call_args.args[0]["success"])
        self.assertTrue(source.is_dir())
        self.assertFalse(self.guard.snapshots)
        self.assertFalse(self.guard.manifest["tracked_plugins"])

    def test_archive_rejects_path_escape_and_bad_confirmation(self):
        (self.root / "plugins/example").mkdir()
        for name in ("../outside", "missing", "example"):
            req = dict(self.req, plugin=name, approval={"signature": "granted"})
            self.client.archive.return_value = self.item
            self.guard.cmd_archive_plugin(req, {"content": req}, self.identity)
            self.assertFalse(self.guard._broadcast_output.call_args.args[0]["success"])
        self.client.archive.assert_called_once()

    def test_archive_receipt_uses_same_restore_path(self):
        self.client.list_items.return_value = [dict(self.item, status="archived")]
        self.restore()
        self.client.restore.assert_called_once_with(self.item["id"], {"signature": "approval"})
        self.assertTrue(self.guard._broadcast_output.call_args.args[0]["success"])
        self.assertFalse(self.guard.snapshots)

    def test_restoration_never_approves_or_changes_baselines(self):
        self.restore()
        self.client.restore.assert_called_once_with(self.item["id"], {"signature": "approval"})
        self.assertTrue(self.guard._broadcast_output.call_args.args[0]["success"])
        self.assertFalse(self.guard.snapshots)
        self.assertFalse(self.guard.manifest["tracked_plugins"])

    def test_reject_old_names_bad_receipts_and_unsigned_requests(self):
        for fields in ({"receipt_id": "../example"}, {"receipt_id": "a"*32}, {"plugin": "example"},
                       {"destination": "/elsewhere"}, {"approval": None}):
            self.restore(**fields)
            self.assertFalse(self.guard._broadcast_output.call_args.args[0]["success"])
        self.client.restore.assert_not_called()

    def test_only_in_scope_active_receipts_can_be_restored(self):
        for change in (dict(kind="file"), dict(status="restored"), dict(original_path=str(self.victim))):
            self.client.list_items.return_value = [dict(self.item, **change)]
            self.restore()
        self.client.list_items.return_value = [self.item]
        (self.root / "plugins/example").mkdir()
        self.restore()
        self.client.restore.assert_not_called()

    def test_invalid_confirmation_never_claims_success(self):
        self.client.restore.return_value = dict(self.item, status="restored", id="c"*32)
        self.restore()
        self.assertFalse(self.guard._broadcast_output.call_args.args[0]["success"])
        self.assertEqual(self.guard.drop_alert.call_args.args[0]["action"], "restore_failed")

    def test_only_verified_matrix_routed_commands_for_this_guard(self):
        (self.root / "plugins/example").mkdir()
        for verified, sender, target in ((False, "matrix", "guard"), (True, "other", "guard"),
                                         (True, "matrix", "wrong-guard")):
            self.identity.has_verified_identity.return_value = verified
            self.identity.get_sender_uid.return_value = sender
            self.req["target_universal_id"] = target
            self.call("cmd_quarantine_plugin", "example")
            self.call("cmd_snapshot_plugin", "example")
            self.restore()
        self.assertFalse(self.client.mock_calls)
        self.assertFalse(self.guard.snapshots)
        self.guard._broadcast_output.assert_not_called()

    def test_read_only_blocks_manual_quarantine_and_restore(self):
        (self.root / "plugins/example").mkdir()
        self.guard.read_only = True
        self.call("cmd_quarantine_plugin", "example")
        self.restore()
        self.assertFalse(self.client.mock_calls)
        self.assertFalse(self.guard._broadcast_output.call_args.args[0]["success"])

    def test_both_modes_require_service_before_enable_and_persist_first(self):
        for attr, method in (("enforce", self.guard.cmd_enforce), ("block_new", self.guard.cmd_toggle_block)):
            req = dict(self.req, **{attr: True})
            self.client.configured = False
            method(req, {"content": req}, self.identity)
            self.assertFalse(getattr(self.guard, attr))
            self.client.configured = True
            with patch.object(self.guard, "_save_manifest", side_effect=PermissionError("denied")):
                method(req, {"content": req}, self.identity)
            self.assertFalse(getattr(self.guard, attr))
            method(req, {"content": req}, self.identity)
            self.assertTrue(getattr(self.guard, attr))
            self.assertTrue(self.guard.manifest[attr])
            self.client.configured = False
            req[attr] = False
            method(req, {"content": req}, self.identity)
            self.assertFalse(getattr(self.guard, attr))

    def test_snapshot_directory_defaults_to_agent_static_storage(self):
        static = str(self.root / "static")
        with patch.object(os, "lstat", side_effect=FileNotFoundError()):
            self.assertEqual(scope["_snapshot_root"]({}, "site1", static), os.path.join(static, "wordpress_snapshots"))
        with patch.object(os, "lstat", side_effect=[FileNotFoundError(), Mock()]):
            self.assertEqual(scope["_snapshot_root"]({}, "site1", static), "/opt/swarm/guard/snapshots")
        with patch.object(os, "lstat", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                scope["_snapshot_root"]({}, "site1", static)

    def test_new_site_can_explicitly_skip_legacy_lookup(self):
        with patch.object(os, "lstat", side_effect=AssertionError("unexpected lookup")):
            self.assertEqual(scope["_snapshot_root"]({"use_agent_snapshots": True}, "site1", "/static"),
                             "/static/wordpress_snapshots")

    def test_explicit_snapshot_root_is_preserved(self):
        self.assertEqual(scope["_snapshot_root"]({"snapshot_root": "/custom"}, "site1", "/static"), "/custom")

    def test_nested_symlink_is_rejected_before_snapshot(self):
        plugin = self.root / "plugins" / "example"
        plugin.mkdir()
        try:
            (plugin / "linked-file").symlink_to(self.victim)
        except OSError as exc:
            self.skipTest(f"symbolic link creation unavailable: {type(exc).__name__}")
        with self.assertRaises(ValueError):
            scope["_reject_linked_tree"](str(plugin))
