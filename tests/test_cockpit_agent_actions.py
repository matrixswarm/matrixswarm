"""The cockpit manages existing agents. Additions go through the Workspace."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "phoenix"))
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QMainWindow, QMenu, QTreeWidgetItem

from matrix_gui.core.panel.agent_tree.agent_tree import PhoenixAgentTree
from matrix_gui.core.panel.control_bar import ControlBar
from matrix_gui.core.phoenix_control_panel import DeploymentSelector


class CockpitAgentActions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = QMainWindow()
        self.addCleanup(self.window.close)
        self.node = {"name": "alert_recorder", "universal_id": "recorder-1"}

    def make_bar(self):
        for name in ("_launch_restart_agent", "_launch_replace_agent_source",
                     "_launch_hotswap_agent_modal", "_launch_multiplexer", "_launch_matrix_reboot",
                     "_launch_delete_agent", "_launch_universe_teardown",
                     "toggle_threads_panel", "toggle_config_panel", "_toggle_log_pause"):
            setattr(self.window, name, Mock())
        self.window.detail_panel = Mock()
        self.window.log_paused = False
        return ControlBar(self.window)

    def test_toolbar_after_rebuild_keeps_existing_agent_controls(self):
        bar = self.make_bar()
        bar.set_selected_agent(self.node)
        bar.reset_to_default()
        self.assertIn("recorder-1", bar.target_badge.toolTip())
        actions = bar.agent_actions_btn.menu().actions()
        self.assertEqual([a.text() for a in actions],
                         ["Restart…", "Hotswap…", "Replace Source on server…", "", "Delete selected agent…"])
        self.assertTrue(actions[-2].isSeparator())
        actions[0].trigger()
        actions[1].trigger()
        actions[2].trigger()
        self.window._launch_restart_agent.assert_called_once_with("recorder-1")
        self.window._launch_hotswap_agent_modal.assert_called_once_with("recorder-1")
        self.window._launch_replace_agent_source.assert_called_once_with()
        self.window._launch_delete_agent.assert_not_called()
        bar.set_selected_agent(dict(self.node, universal_id="recorder-2"))
        actions[-1].trigger()
        self.window._launch_delete_agent.assert_called_once_with("recorder-2")

    def test_swarm_actions_and_view_toggles_stay_independent(self):
        bar = self.make_bar()
        for button in (bar.threads_btn, bar.config_btn, bar.logs_btn):
            self.assertFalse(button.icon().isNull())
            button.click()
        self.window.toggle_threads_panel.assert_called_once_with()
        self.window.toggle_config_panel.assert_called_once_with()
        self.window._toggle_log_pause.assert_called_once_with()
        self.window._launch_restart_agent.assert_not_called()
        actions = bar.swarm_actions_btn.menu().actions()
        self.assertEqual([a.text() for a in actions], ["Routes…", "Reload…", "", "Destroy remote universe…"])
        self.assertTrue(actions[-2].isSeparator())
        actions[0].trigger()
        actions[1].trigger()
        self.window._launch_multiplexer.assert_called_once_with()
        self.window._launch_matrix_reboot.assert_called_once_with()
        self.window._launch_universe_teardown.assert_not_called()
        actions[-1].trigger()
        self.window._launch_universe_teardown.assert_called_once_with()

    def test_compact_selector_preserves_outcome_id_and_popup_text(self):
        selector = DeploymentSelector()
        self.addCleanup(selector.deleteLater)
        for status, prefix in (("Failed (exit 77)", "Failed"), ("Boot unconfirmed", "Unconfirmed")):
            selector.clear()
            text = f"{status} · phoenix · 2026-12-18 15:00 · 29a710"
            selector.addItem(text, "29a710abcdef")
            selector.setItemData(0, True, selector.pending_role)
            selector.setItemData(0, (status, "phoenix"), selector.compact_role)
            selector.setCurrentIndex(0)
            compact = f"{prefix} · 29a710"
            width = selector.fontMetrics().horizontalAdvance(compact) + 1
            self.assertEqual(selector.display_text(width), compact)
            self.assertEqual(selector.itemText(0), text)
            self.assertEqual(selector.currentData(), "29a710abcdef")

    def test_tree_menu_only_targets_existing_agent(self):
        tree = PhoenixAgentTree("test", parent=self.window)
        self.window.setCentralWidget(tree)
        item = QTreeWidgetItem(tree.tree, ["Recorder"])
        item.setData(0, Qt.ItemDataRole.UserRole, self.node)
        self.window.show()
        self.app.processEvents()
        with patch.object(QMenu, "exec") as popup:
            tree._on_context_menu(tree.tree.visualItemRect(item).center())
        popup.assert_called_once()
        menu = tree.findChild(QMenu)
        self.assertEqual([a.text().split(maxsplit=1)[-1] for a in menu.actions()],
                         ["Delete recorder-1", "Restart recorder-1", "Hotswap recorder-1"])
