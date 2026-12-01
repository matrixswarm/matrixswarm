"""The desktop launcher must find its theme outside the repository directory."""
import ast
import os
from pathlib import Path
import tempfile
import unittest


class PhoenixThemeLocationTests(unittest.TestCase):
    def test_theme_and_icon_resolve_from_script_when_launched_elsewhere(self):
        source = Path(__file__).resolve().parents[1] / 'phoenix' / 'phoenix.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'load_theme')
        module = ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[]))
        namespace = {'Path': Path, '__file__': str(source)}
        exec(compile(module, str(source), 'exec'), namespace)

        class App:
            def setStyleSheet(self, value):
                self.style = value

        app = App()
        old_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as elsewhere:
            try:
                os.chdir(elsewhere)
                namespace['load_theme'](app)
            finally:
                os.chdir(old_cwd)
        self.assertIn('background-color: #0d0d0f', app.style)
        self.assertIn((source.parent / 'matrix_gui/resources/icons/drop_down.svg').as_posix(), app.style)
        self.assertTrue((source.parent / 'matrix_gui/resources/icons/drop_down.svg').is_file())


if __name__ == '__main__':
    unittest.main()
