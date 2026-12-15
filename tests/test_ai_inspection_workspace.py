"""Exercise the AI workspace with a real offscreen Qt widget."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]


class InspectionWorkspaceTests(unittest.TestCase):
    def test_scoped_read_controls_and_evidence_cleanup(self):
        # Some diagnostic tests establish a QCoreApplication in the runner.
        # Use a clean Qt process for the widget and its clipboard.
        case = textwrap.dedent("""
            from PyQt6.QtWidgets import QApplication
            from matrix_gui.modules.access_control.inspection_workspace import InspectionWorkspace

            app = QApplication([])
            submitted = []
            tab = InspectionWorkspace(
                "<b>Golden</b>", "golden-id", "golden", "session-id",
                [{"name": "log_health", "universal_id": "log-health-test"}],
                {"logs.read"}, lambda *args: submitted.append(args),
            )
            assert tab.actions.count() == 1
            assert not tab.run.isEnabled()
            tab.ready = True
            tab.update_controls()
            tab.run.click()
            assert submitted == [("logs.read", "log-health-test")]
            pending = tab.begin("logs.read")
            assert not tab.run.isEnabled()
            tab.cancel.click()
            assert pending.is_set()
            assert not tab.run.isEnabled()
            tab.request = None
            tab.show_evidence(lambda: True, {"runtime_id": "golden-boot"}, {
                "agent_id": "log-health-test", "observed_at": "2026-12-13T19:00:00Z",
                "truncated": True, "state": "readable", "entries": [],
            }, "logs.read")
            assert "Sample truncated" in tab.status.text()
            assert "log-health-test" in tab.text.toPlainText()
            tab.prompts.setCurrentText("Log Health restart")
            tab.copy_question()
            question = app.clipboard().text()
            assert "golden-id" in question and "fresh heartbeat" in question
            tab.clear_evidence()
            assert not tab.text.toPlainText() and not tab.summary.text()
        """)
        process = subprocess.run(
            [sys.executable, "-c", case], cwd=ROOT / "phoenix",
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
