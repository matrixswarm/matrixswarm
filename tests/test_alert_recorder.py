"""Offline tests for the passive hive.alert endpoint."""
import base64
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "matrixos"))
from agents.python_core.alert_recorder.alert_recorder import Agent
from core.python_core.class_lib.logging.logger import Logger
from core.python_core.class_lib.packet_delivery.utility.encryption.utility.identity import IdentityObject


class AlertRecorderTests(unittest.TestCase):
    def setUp(self):
        self.agent = Agent.__new__(Agent)
        self.agent.command_line_args = {"agent_name": "alert_recorder"}
        self.agent.log = Mock()
        self.agent.pass_packet = Mock(side_effect=AssertionError("Unexpected forwarding"))
        self.sender = IdentityObject(True, "forensic-detective-a12345")

    def tearDown(self):
        self.agent.pass_packet.assert_not_called()

    def test_real_role_lookup_keeps_other_relays_and_dispatches_repeated_notices(self):
        meta = ROOT / "phoenix" / "agents_meta"
        recorder, relay = [json.loads((meta / f"{name}.json").read_text(encoding="utf-8"))
                           for name in ("alert_recorder", "telegram_relay")]
        self.agent._service_manager_services = [relay, recorder]
        endpoints = self.agent.get_nodes_by_role("hive.alert")
        self.assertCountEqual([ep.get_universal_id() for ep in endpoints],
                              [relay["universal_id"], recorder["universal_id"]])
        endpoint = next(ep for ep in endpoints if ep.get_universal_id() == recorder["universal_id"])
        self.assertEqual(endpoint.get_handler(), "cmd_send_alert_msg")
        notice = self.agent.get_delivery_packet("notify.alert.general")
        notice.set_data({"msg": "Apache down", "cause": "watchdog", "level": "critical",
                         "origin": "fake", "universal_id": "fake"})
        command = self.agent.get_delivery_packet("standard.command.packet")
        command.set_data({"handler": endpoint.get_handler(), "origin": "fake"})
        command.set_auto_fill_sub_packet(False)
        wire = command.set_packet(notice, "content").get_packet()
        for _ in range(2):
            getattr(self.agent, wire["handler"])(wire["content"], wire, self.sender)
        self.assertEqual(self.agent.log.call_count, 2)
        for call in self.agent.log.call_args_list:
            line = call.args[0]
            self.assertIn("sender=forensic-detective-a12345 verified=true", line)
            self.assertIn("level=critical", line)
            self.assertIn("cause=watchdog", line)
            self.assertIn("message=Apache down", line)
            self.assertNotIn("fake", line)

    def test_detective_produces_one_complete_report_for_each_recipient(self):
        agents = str(ROOT / "matrixos" / "agents" / "python_core")
        with patch.object(sys, "path", [agents, *sys.path]), patch.dict(
            os.environ, SITE_ROOT=str(ROOT / "matrixos"), AGENT_PATH=agents
        ):
            from forensic_detective.forensic_detective import Agent as Detective

        detective = Detective.__new__(Detective)
        detective.alert_role = "hive.alert"
        detective.command_line_args = {"universal_id": self.sender.get_sender_uid()}
        detective._service_manager_services = [
            json.loads((ROOT / "phoenix" / "agents_meta" / f"{name}.json").read_text())
            for name in ("telegram_relay", "alert_recorder")
        ]
        deliveries = []

        def deliver(command, target):
            wire = command.get_packet()
            deliveries.append(target)
            self.assertEqual(wire["content"]["embed_data"]["footer"], "Incident ID: test-id")
            if target == "alert-recorder":
                getattr(self.agent, wire["handler"])(wire["content"], wire, self.sender)
            return True

        detective.pass_packet = deliver
        with redirect_stdout(StringIO()) as console:
            detective.send_simple_alert("Probe timed out", "test-id",
                                        {"service_name": "site_sentinel", "status": "SITE_UNAVAILABLE"})
        self.assertNotIn("[SET_DATA] ERROR", console.getvalue())
        self.assertCountEqual(deliveries, ["telegram-bot-father-2", "alert-recorder"])
        self.agent.log.assert_called_once()
        line = self.agent.log.call_args.args[0]
        for text in ("sender=forensic-detective-a12345", "SITE_UNAVAILABLE", "test-id", "Probe timed out"):
            self.assertIn(text, line)

    def test_unverified_or_invalid_sender_never_uses_payload_claims(self):
        for identity in (None, {}, IdentityObject(False, "fake"), IdentityObject(True, None),
                         IdentityObject(True, "fake\nsecond line")):
            with self.subTest(identity=identity):
                self.agent.log.reset_mock()
                self.agent.cmd_send_alert_msg({"msg": "untrusted", "origin": "fake"},
                                              {"origin": "fake"}, identity)
                self.agent.log.assert_called_once_with(
                    "[HIVE.ALERT] sender=unknown verified=false body omitted")

    def test_forensic_evidence_is_one_timestamped_encrypted_log_record(self):
        with TemporaryDirectory() as temp, redirect_stdout(StringIO()) as console:
            self.agent.logger = Logger(temp)
            self.agent.logger.set_encryption_key(base64.b64encode(b"x" * 32))
            del self.agent.log
            self.agent.cmd_send_alert_msg({
                "msg": "no investigator", "token": "hidden",
                "embed_data": {"title": "Site Sentinel", "footer": "Incident ID: abc",
                               "description": "SITE_UNAVAILABLE\nAuthorization: Bearer secret-value"},
            }, {"token": "hidden"}, self.sender)
            raw = Path(self.agent.logger.default_log_file).read_text(encoding="utf-8")
            self.assertEqual(len(raw.splitlines()), 1)
            self.assertNotIn("SITE_UNAVAILABLE", raw)
            record = json.loads(Logger.decrypt_log_line(raw, b"x" * 32))
            self.assertTrue(record["timestamp"])
            line = Logger.render_log_line(record)
            self.assertEqual(len(line.splitlines()), 1)
            for text in ("Site Sentinel", "Incident ID: abc", "SITE_UNAVAILABLE", "[REDACTED]"):
                self.assertIn(text, line)
            for text in ("secret-value", "hidden"):
                self.assertNotIn(text, line + console.getvalue())

    def test_bounded_text_and_malformed_fallbacks(self):
        for content, expected in (
            (None, "invalid alert content"),
            ({"msg": {}, "embed_data": []}, "[no message]"),
            ({"formatted_msg": "A\r\nB\u202e\0C\u2028D"}, "message=A B C D"),
            ({"msg": "a" * 100000}, "a" * 2048 + "…"),
        ):
            with self.subTest(expected=expected[:24]):
                self.agent.log.reset_mock()
                self.agent.cmd_send_alert_msg(content, {}, self.sender)
                self.agent.log.assert_called_once()
                line = self.agent.log.call_args.args[0]
                self.assertIn(expected, line)
                self.assertLess(len(line), 2300)


if __name__ == "__main__":
    unittest.main()
