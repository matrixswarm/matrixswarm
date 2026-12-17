"""Exercise the actual Phoenix panel, queued replies and operator confirmations."""
import os
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
PROBE = r'''
import sys
from unittest.mock import Mock, patch
sys.path.insert(0, sys.argv[1])
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QUrl
from matrix_gui.core.panel.custom_panels.wordpress_plugin_guard import plugin_guard as guard
from matrix_gui.swarm_workspace.cls_lib.agent.config_editors.wordpress_plugin_guard import WordpressPluginGuard

app = QApplication([])
node = Mock(config={"snapshot_root": "/opt/swarm/existing", "service-manager": [{"role": [
    "plugin.guard.quarantine@cmd_quarantine_plugin", "plugin.guard.delete_quarantined@cmd_delete_quarantined_plugin"
]}]})
editor = WordpressPluginGuard(node)
assert not editor.grant_read.isChecked()
assert not editor.use_agent_snapshots.isChecked()
editor.grant_read.setChecked(True)
assert not editor.quarantine_service.isChecked()
editor.quarantine_service.setChecked(True)
editor._save()
assert node.config["grant_read"] is True
assert node.config["quarantine_service"] is True
assert node.config["snapshot_root"] == "/opt/swarm/existing"
assert node.config["service-manager"][0]["role"] == [
    "plugin.guard.quarantine@cmd_quarantine_plugin", "plugin.guard.archive@cmd_archive_plugin"
]

bus = Mock()
panel = guard.PluginGuard("session", bus, node={"universal_id": "guard"})
panel.show()
app.processEvents()

def sent():
    return bus.emit.call_args.kwargs["packet"].get_packet()["content"]

def reply(data, sender="guard", token=None):
    body = dict(data, agent_uid="guard", token=token or sent()["payload"]["token"])
    panel._queue_output("session", {"verified_sender": sender, "content": body})
    app.processEvents()

def link(action):
    return QUrl(next(key for key, value in panel._actions.items() if value[0] == action))

assert sent()["service"] == "plugin.guard.status"
assert sent()["payload"]["target_universal_id"] == "guard"
item = {"id": "a" * 32, "plugin": "other", "timestamp": 60, "can_restore": True}
status = dict(plugin_dir="/var/www/site/wp-content/plugins", block_new=False, enforce_state=False,
              tracked_clean=["sample"], tracked_alerts={}, untracked=["<a href='evil'>x</a>"],
              quarantine_available=True, read_only=False, quarantined_plugins=[], archived_plugins=[item])
reply(status, sender="other")
reply(status, token="stale")
assert panel.pending and not panel._actions
reply(status)
assert panel.pending is None and "Pristine archives" in panel.output_box.toPlainText()
assert "<a href='evil'>" in panel.output_box.toPlainText()
panel._show_status()
reply(dict(status, page=0, pages=2))
assert panel.next_page.isEnabled() and not panel.prev_page.isEnabled()
panel.next_page.click()
assert sent()["payload"]["page"] == 1
reply(dict(status, page=1, pages=2))
assert panel.prev_page.isEnabled() and not panel.next_page.isEnabled()
panel.prev_page.click()
assert sent()["payload"]["page"] == 0
reply(status)
archive = link("archive")
with patch.object(guard, "approve_archive", return_value={"signature": "approval"}) as approve:
    panel._confirm = lambda prompt: False
    panel._handle_anchor(archive)
    approve.assert_not_called()
    panel._confirm = lambda prompt: "known good" in prompt
    panel._handle_anchor(archive)
    approve.assert_called_once_with("guard", "/var/www/site/wp-content/plugins/sample")
    assert sent()["service"] == "plugin.guard.archive"
    assert sent()["payload"]["approval"] == {"signature": "approval"}
    reply({"operation": "archive", "success": True, "plugin": "sample", "receipt_id": item["id"]})
    assert sent()["service"] == "plugin.guard.status"
    reply(status)
    panel._handle_anchor(archive)
    approve.assert_called_once()
with patch.object(guard, "approve_restore", return_value={"signature": "restore"}) as approve:
    panel._confirm = lambda prompt: "Restore" in prompt
    panel._handle_anchor(link("restore_plugin"))
    approve.assert_called_once_with("guard", item["id"])
    assert sent()["service"] == "plugin.guard.restore_plugin"
    request = sent()["payload"]
    assert request["receipt_id"] == item["id"] and "plugin" not in request
    reply({"operation": "restore", "success": False})
    assert "unconfirmed" in panel.message.text()
    reply(dict(status, read_only=True))
    assert not panel._actions and not panel.block_btn.isEnabled()
panel.close()
app.processEvents()
'''


class WordpressPanelTests(unittest.TestCase):
    def test_archive_and_restore_confirmations(self):
        result = subprocess.run(
            [sys.executable, "-B", "-c", PROBE, str(ROOT / "phoenix")],
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"), capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
