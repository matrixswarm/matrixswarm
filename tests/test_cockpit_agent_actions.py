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


class CockpitAgentActions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = QMainWindow()
        self.addCleanup(self.window.close)
        self.node = {"name": "alert_recorder", "universal_id": "recorder-1"}

    def test_toolbar_after_rebuild_keeps_existing_agent_controls(self):
        for name in ("_launch_restart_agent", "_launch_replace_agent_source",
                     "_launch_hotswap_agent_modal", "_launch_multiplexer", "_launch_matrix_reboot",
                     "toggle_threads_panel", "toggle_config_panel", "_toggle_log_pause"):
            setattr(self.window, name, Mock())
        self.window.detail_panel = Mock()
        self.window.log_paused = False
        bar = ControlBar(self.window)
        bar.reset_to_default()
        bar.set_selected_agent(self.node)
        self.assertEqual([button.accessibleName() for button in bar.default_buttons],
                         ["Restart", "Replace Source", "Hotswap"])
        bar.hotswap_btn.click()
        self.window._launch_hotswap_agent_modal.assert_called_once_with("recorder-1")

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
