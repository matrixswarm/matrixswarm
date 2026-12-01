"""Registry editors keep their save and cancel buttons on small screens."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'phoenix'))
from PyQt6.QtCore import QRect
from PyQt6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QScrollArea
from matrix_gui.registry.object_classes.editors.ssh import SSH


class RegistryEditorScreenSizeTests(unittest.TestCase):
    def test_ssh_editor_actions_remain_visible_at_1024_by_768(self):
        app = QApplication.instance() or QApplication([])
        class Screen:
            def availableGeometry(self):
                return QRect(0, 0, 1024, 728)
        def inspect_dialog(dialog):
            dialog.show()
            app.processEvents()
            buttons = dialog.findChild(QDialogButtonBox)
            scroll = dialog.findChild(QScrollArea)
            self.assertIsNotNone(scroll)
            self.assertLessEqual(dialog.height(), 696)
            self.assertLessEqual(buttons.geometry().bottom(), dialog.height())
            self.assertTrue(buttons.isVisible())
            dialog.close()
            return QDialog.DialogCode.Rejected
        with patch.object(QApplication, 'primaryScreen', return_value=Screen()), \
             patch.object(QDialog, 'exec', inspect_dialog):
            self.assertEqual(SSH(new_conn=True).exec(), QDialog.DialogCode.Rejected)


if __name__ == '__main__':
    unittest.main()
