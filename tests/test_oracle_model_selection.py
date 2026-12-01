"""Oracle model selection must preserve custom model identifiers."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "phoenix"))

from PyQt6.QtWidgets import QApplication
from matrix_gui.swarm_workspace.cls_lib.agent.config_editors.oracle import Oracle
from matrix_gui.core.panel.custom_panels.oracle.oracle_config_panel import OracleConfigPanel


class Node:
    def __init__(self, model):
        self.config = {"model": model}
        self._dirty = False
    def get_name(self):
        return "oracle"
    def mark_dirty(self):
        self._dirty = True


class Bus:
    def __init__(self):
        self.messages = []
    def emit(self, event, **kwargs):
        self.messages.append(kwargs["packet"]._data)


class OracleModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_workspace_custom_model_survives_save_and_reopen(self):
        node = Node("vendor-model-future")
        editor = Oracle(node)
        self.assertEqual(editor.model.currentText(), "vendor-model-future")
        editor.model.setEditText("new-model-id")
        editor._save()
        self.assertEqual(node.config["model"], "new-model-id")
        reopened = Oracle(node)
        self.assertEqual(reopened.model.currentText(), "new-model-id")

    def test_live_panel_sends_typed_model_and_blank_leaves_it_unchanged(self):
        bus = Bus()
        panel = OracleConfigPanel("session", bus, node={"universal_id": "oracle"})
        with patch("matrix_gui.core.panel.custom_panels.oracle.oracle_config_panel.QMessageBox.information"):
            panel._save_config()
            self.assertNotIn("model", bus.messages[-1]["content"]["config"])
            panel.model_combo.setEditText("new-model-id")
            panel._save_config()
        self.assertEqual(bus.messages[-1]["content"]["config"]["model"], "new-model-id")


if __name__ == "__main__":
    unittest.main()
