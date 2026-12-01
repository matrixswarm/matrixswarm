"""Launchers must not use an arbitrary working directory for user data."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'phoenix'))
from matrix_gui.util.resolve_matrixswarm_base import resolve_matrixswarm_base


class PhoenixDataLocationTests(unittest.TestCase):
    def test_fallback_and_explicit_override(self):
        old = Path.cwd()
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            working = base / 'working'
            working.mkdir()
            with patch.dict(os.environ, {'MATRIXSWARM_PATH': '', 'LOCALAPPDATA': str(base / 'local'),
                                         'XDG_DATA_HOME': str(base / 'xdg')}):
                try:
                    os.chdir(working)
                    expected = base / ('local/MatrixSwarm' if os.name == 'nt' else 'xdg/matrixswarm')
                    self.assertEqual(resolve_matrixswarm_base(), expected)
                    os.environ['MATRIXSWARM_PATH'] = str(base / 'explicit')
                    self.assertEqual(resolve_matrixswarm_base(), (base / 'explicit').resolve())
                finally:
                    os.chdir(old)


if __name__ == '__main__':
    unittest.main()
