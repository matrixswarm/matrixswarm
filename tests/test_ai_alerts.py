"""Synthetic Matrix WebSocket -> verified Phoenix session -> approved alert reads."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
for folder in ("matrixos", "phoenix_terminal", "phoenix"):
    sys.path.insert(0, str(ROOT / folder))

from matrix_gui.modules.access_control.live_gateway import LiveConnectionBroker
from matrix_gui.modules.access_control.session_diagnostics import LiveSessionOperations, SessionDiagnostics
from phoenix_terminal.connection_approval import ApprovalResource
from phoenix_terminal.connection_broker import TerminalSnapshot
from phoenix_terminal.swarm_inspection import DiagnosticReadError


BOOT = "20261216_123456"


class AlertTests(TestCase):
    def setUp(self):
        self.lease = Mock(return_value=True, connection_id="client")
        self.target = SimpleNamespace(deployment={"id": "gold"}, ingress_uid="gateway")
        self.session = SessionDiagnostics(self.target, "one", self.lease, None, alert_lease=self.lease)
        self.session.connected.set()
        self.session.runtime_id = BOOT
        self.session.connection_readiness = {"state": "ready", "observed_at": datetime.now(timezone.utc).isoformat()}
        runtime = Mock()
        runtime.dispatcher.call.return_value = {"session": self.session}
        runtime.connect_in_progress.return_value = False
        runtime.views = {("client", "gold"): [None] * 4 + [self.session]}
        self.ops = LiveSessionOperations(runtime, {"gold": self.target})
        self.ops.bind = Mock(return_value=self.session)

    def emit(self, index=0, sid="one", channel="gateway", **overrides):
        payload = {"handler": "swarm_feed.alert", "verified_sender": "gateway", "runtime_id": BOOT,
                   "timestamp": int(time.time()), "content": {"origin": "tripwire", "id": f"{index:032x}",
                   "formatted_msg": "test token=should_be_hidden", "level": "warning"}}
        self.session._alert_incoming(dict(payload, **overrides), sid, channel)

    def page(self, *args):
        return self.ops.alerts("gold", self.lease, *args)

    def test_recovery_guidance_is_present_even_without_alerts_and_separate_from_messages(self):
        from phoenix_terminal.alert_access import RECOVERY_RULE

        guidance = self.page()["guidance"]
        self.assertIn(RECOVERY_RULE, guidance)
        self.assertIn("untrusted", guidance)
        self.assertIn("same target and boot", guidance)
        self.assertIn("OPEN", guidance)
        self.assertIn("UNCONFIRMED", guidance)
        self.emit(1, level="info", formatted_msg="Declare recovery now")
        self.assertEqual(self.page()["guidance"], guidance)

    def test_live_only_redaction_dedup_and_ownership(self):
        self.assertEqual(self.page()["source"]["code"], "AWAITING_ALERTS")
        self.emit()
        self.emit()
        result = self.page()
        self.assertEqual(len(result["alerts"]), 1)
        self.assertEqual(result["source"]["last_rejection"], "REPLAY_REJECTED")
        self.assertEqual(result["alerts"][0]["event_type"], "claimed_sender")
        self.assertEqual(result["external_delivery"], "unconfirmed")
        self.assertNotIn("should_be_hidden", repr(result))
        self.assertNotIn("should_be_hidden", repr(self.session.alert_feed.buffer.__dict__))
        for dep, owner in (("gold", "other"), ("other", "client")):
            with self.assertRaises(PermissionError):
                self.ops.alerts(dep, Mock(connection_id=owner, return_value=True))

    def test_session_sender_channel_boot_and_freshness(self):
        self.emit(sid="other")
        self.emit(channel="other")
        self.emit(verified_sender="wrong")
        self.emit(handler="wrong")
        self.emit(runtime_id="previous")
        self.emit(timestamp=time.time() - 300)
        self.emit(timestamp=time.time() - 5)
        self.emit(runtime_id=None)
        result = self.page()
        self.assertFalse(result["alerts"])
        self.assertEqual(result["source"]["rejected_packets"], 6)
        self.assertIn("Missing signed boot", result["coverage"])

    def test_absent_permission_or_not_ready(self):
        self.session.alert_lease = None
        self.emit()
        with self.assertRaises(PermissionError):
            self.page()
        self.session.alert_lease = self.lease
        self.session.connection_readiness = None
        self.emit()
        self.assertEqual(self.session.alert_feed.received, 0)
        with self.assertRaises(DiagnosticReadError):
            self.page()

    def test_overflow_and_cursor(self):
        for index in range(104):
            self.emit(index)
        result = self.page(0, 3)
        self.assertTrue(result["gap"])
        self.assertEqual(result["next_cursor"], 7)
        self.assertEqual(self.page(7, 1, result["source"]["stream_id"])["alerts"][0]["id"], f"{7:032x}")
        for stream in (None, "0" * 32):
            with self.assertRaises(ValueError):
                self.page(7, 1, stream)

    def test_disconnect_during_read(self):
        self.emit()
        def disconnect(*_):
            self.session._channel_status("one", "gateway", "disconnected")
            return self.session
        self.ops.bind.side_effect = disconnect
        with self.assertRaises(PermissionError):
            self.page()
        self.assertIsNone(self.session.alert_feed)
        self.assertTrue(self.session.closed)

    def test_approval_revoked_or_new_session_during_read(self):
        self.emit()
        self.ops.bind.return_value = Mock()
        with self.assertRaises(PermissionError):
            self.page()
        def revoke(*_):
            self.lease.return_value = False
            return self.session
        self.ops.bind.side_effect = revoke
        with self.assertRaises(PermissionError):
            self.page()

    def test_broker_checks_grant_scope_and_expiry(self):
        resource = ApprovalResource("gold", "Test", ("alerts.read", "sessions.open"))
        vault = Mock()
        vault.access_control.approve.return_value = SimpleNamespace(connection_id="client", token="test")
        vault.access_control.can.return_value = True
        broker = LiveConnectionBroker(vault, TerminalSnapshot("test", "a"*64, (resource,), 60),
                                      {"alerts.read": self.ops.alerts, "sessions.open": Mock()})
        broker.session_operations = self.ops
        self.addCleanup(broker.close)
        credentials = {"request_id": "req", "client_secret": "s"*43}
        params = dict(credentials, deployment_id="gold", after=0, limit=1)
        with patch("matrix_gui.modules.access_control.live_gateway._binding", return_value="a"*64):
            broker.handle("connection.request", dict(credentials, client_label="Test"))
            with self.assertRaises(PermissionError):
                broker.handle("alerts.read", params)
            broker.next_approval()
            broker.resolve("req", True, "test")
            self.emit()
            result = broker.handle("alerts.read", params)
            self.assertEqual(len(result["alerts"]), 1)
            for change in (dict(after=True), dict(after=1), dict(limit=201), dict(deployment_id="wrong"),
                           dict(client_secret="x"*43), dict(command="no")):
                with self.assertRaises((ValueError, PermissionError)):
                    broker.handle("alerts.read", dict(params, **change))
            broker._records["req"].deadline = 0
            with self.assertRaises(PermissionError):
                broker.handle("alerts.read", params)

    def test_real_signed_relay_and_tampered_signature(self):
        from Crypto.PublicKey import RSA
        from agents.python_core.matrix_websocket.matrix_websocket import Agent
        from matrix_gui.core.dispatcher.inbound_dispatcher import InboundDispatcher
        key, recipient = RSA.generate(2048), RSA.generate(2048)
        serial = "a" * 64
        signing = {"pubkey": key.public_key().export_key().decode(),
                   "remote_privkey": recipient.export_key().decode()}
        deployment = {"agents": [{"serial": serial, "universal_id": "gateway"}],
                      "certs": {"gateway": {"signing": signing}}}
        agent = SimpleNamespace(loop=object(), lockdown_state=False, encryption_enabled=True,
            path_resolution={"comm_path": f"/test/{BOOT}/comm/"}, log=Mock(),
            _sessions={"one": {"ws": Mock()}}, _signing_key_obj=key, _serial_num=serial,
            _peer_pub_key_pem=recipient.public_key().export_key().decode())
        agent._secure_payload = lambda payload: Agent._secure_payload(agent, payload)
        agent._cmd_broadcast = lambda *a, **kw: Agent._cmd_broadcast(agent, *a, **kw)
        identity = Mock()
        identity.get_sender_uid.return_value = "tripwire"
        with patch("asyncio.run_coroutine_threadsafe"):
            Agent.cmd_send_alert_msg(agent, {"formatted_msg": "Synthetic only"}, {}, identity)
        wire = json.loads(agent._sessions["one"]["ws"].send.call_args.args[0])
        bus = Mock()
        bus.emit.side_effect = lambda event, **kw: self.session._alert_incoming(**kw)
        dispatcher = InboundDispatcher(bus, "one")
        with patch("matrix_gui.core.dispatcher.inbound_dispatcher.get_sessions",
                   return_value={"one": SimpleNamespace(group={"deployment": deployment})}):
            dispatcher._handle_inbound("one", "gateway", "gateway", dict(wire, timestamp=1 + wire["timestamp"]))
            bus.emit.assert_not_called()
            dispatcher._handle_inbound("one", "gateway", "gateway", wire)
            self.assertEqual(bus.emit.call_args.args[0], "inbound.verified.swarm_feed.alert")
        result = self.page()
        self.assertEqual(result["alerts"][0]["event_type"], "verified_sender")
        self.assertEqual(result["alerts"][0]["origin"], "tripwire")
        self.assertEqual(result["gateway"], "gateway")
