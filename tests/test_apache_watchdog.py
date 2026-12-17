"""Offline Apache Watchdog transition tests using the real packet builders."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

MATRIXOS = Path(__file__).resolve().parents[1] / "matrixos"
with patch.object(sys, "path", [str(MATRIXOS), *sys.path]), patch.dict(
    os.environ, SITE_ROOT=str(MATRIXOS), AGENT_PATH=str(MATRIXOS / "agents/python_core")
):
    from agents.python_core.apache_watchdog import apache_watchdog


class ApacheWatchdogTests(unittest.TestCase):
    def test_alert_levels_match_forensic_reports_across_outage_and_recovery(self):
        agent = apache_watchdog.Agent.__new__(apache_watchdog.Agent)
        agent.command_line_args = {"universal_id": "apache-watchdog-test"}
        agent.alert_role = "hive.alert"
        agent.report_role = "hive.forensics.data_feed"
        agent.always_alert = True
        agent.interval = 0
        agent.stats = {"last_state": None, "uptime_sec": 0, "downtime_sec": 0}
        agent._last_run_log = 0
        agent._emit_beacon = Mock()
        agent.maybe_roll_day = Mock()
        agent.log = Mock()
        agent.log_proto = Mock()
        agent.collect_apache_diagnostics = Mock(return_value={})
        agent.restart_apache = Mock()
        agent.is_apache_running = Mock(side_effect=[True, False, True, True, True])
        agent.are_ports_open = Mock(side_effect=[True, False, True, True])

        agent._service_manager_services = [
            {"universal_id": uid, "config": {"service-manager": [{"role": [role]}]}}
            for uid, role in (
                ("recorder", "hive.alert@cmd_send_alert_msg"),
                ("relay", "hive.alert@cmd_send_alert_msg"),
                ("detective", "hive.forensics.data_feed@cmd_ingest_status_report"),
            )
        ]
        packets = []
        build = agent.get_delivery_packet

        def track_packet(name):
            packet = build(name)
            packets.append(packet)
            return packet

        deliveries = {"recorder": [], "relay": [], "detective": []}

        def deliver(command, target):
            deliveries[target].append(command.get_packet()["content"].copy())
            return True

        agent.get_delivery_packet = track_packet
        agent.pass_packet = deliver

        with (
            patch.object(apache_watchdog.shutil, "which", return_value="/usr/sbin/httpd"),
            patch.object(apache_watchdog.requests, "get", return_value=Mock(text="192.0.2.1")),
            patch.object(apache_watchdog, "interruptible_sleep"),
        ):
            # Baseline, outage, running without ports, recovered, stable.
            for expected_count in (0, 1, 1, 2, 2):
                agent.worker()
                for items in deliveries.values():
                    self.assertEqual(len(items), expected_count)

        agent.restart_apache.assert_called_once_with()
        for packet in packets:
            self.assertTrue(packet.is_valid(), packet.get_error_success_msg())
        self.assertEqual(deliveries["recorder"], deliveries["relay"])
        self.assertEqual([item["level"] for item in deliveries["recorder"]], ["critical", "info"])
        reports = [(item["status"], item["severity"]) for item in deliveries["detective"]]
        self.assertEqual(reports, [("DOWN", "CRITICAL"), ("RECOVERED", "INFO")])
