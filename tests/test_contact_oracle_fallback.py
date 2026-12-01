"""Unknown Oracle classifications use the operator's configured fallback."""
import ast
from pathlib import Path
import time
import unittest
from unittest.mock import Mock

SOURCE = Path(__file__).resolve().parents[1] / 'matrixos/agents/python_core/contact_reflex/contact_reflex.py'
tree = ast.parse(SOURCE.read_text())
agent_node = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'Agent')
methods = [node for node in agent_node.body if isinstance(node, ast.FunctionDef) and node.name == 'cmd_oracle_response']
module = ast.fix_missing_locations(ast.Module(body=methods, type_ignores=[]))
namespace = {'time': time}
exec(compile(module, str(SOURCE), 'exec'), namespace)


class Probe:
    cmd_oracle_response = namespace['cmd_oracle_response']

    def __init__(self, fallback):
        self.pending_evals = {'q': {'data': {'message': 'hello'}, 'fingerprint': 'fp'}}
        self.memory_vectors = {}
        self.enable_fallback_forward = fallback
        self.log = Mock()
        self.forward_clean_message = Mock()


class ContactOracleFallbackTests(unittest.TestCase):
    def test_valid_labels(self):
        for label in ('spam', 'not_spam'):
            agent = Probe(False)
            agent.cmd_oracle_response({'query_id': 'q', 'response': label}, None)
            self.assertEqual(agent.forward_clean_message.call_count, int(label == 'not_spam'))
            self.assertEqual('fp' in agent.memory_vectors, label == 'spam')

    def test_invalid_label_obeys_fallback(self):
        for fallback in (False, True):
            agent = Probe(fallback)
            agent.cmd_oracle_response({'query_id': 'q', 'response': 'Oracle request failed.'}, None)
            self.assertEqual(agent.forward_clean_message.call_count, int(fallback))
            if fallback:
                self.assertEqual(agent.forward_clean_message.call_args.args[0]['oracle_status'], 'invalid_response')


if __name__ == '__main__':
    unittest.main()
