"""ZIP resolution must never downgrade to a cleartext lookup."""
import ast
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


class StormCrowZipTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "matrixos/agents/python_core/storm_crow/storm_crow.py"
        method = next(n for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.FunctionDef)
                      and n.name == "resolve_zip_to_latlon")
        self.requests = Mock()
        ns = {"requests": self.requests, "re": re}
        exec(compile(ast.Module([method], []), str(path), "exec"), ns)
        agent = SimpleNamespace(log=Mock(), _private_config={"weather_latitude": "1", "weather_longitude": "2"})
        self.resolve = lambda code: ns["resolve_zip_to_latlon"](agent, code)

    def test_preserves_leading_zero(self):
        response = self.requests.get.return_value
        response.status_code = 200
        response.json.return_value = {"places": [{"latitude": "3", "longitude": "4"}]}
        self.assertEqual(self.resolve("04736"), ("3", "4"))
        self.requests.get.assert_called_once_with("https://api.zippopotam.us/us/04736",
                                                  timeout=5, allow_redirects=False)

    def test_redirect_and_malformed_zip_use_configured_fallback(self):
        self.assertEqual(self.resolve("12345/other"), ("1", "2"))
        self.requests.get.assert_not_called()
        self.requests.get.return_value.status_code = 302
        self.assertEqual(self.resolve(20007), ("1", "2"))
        self.requests.get.return_value.json.assert_not_called()
