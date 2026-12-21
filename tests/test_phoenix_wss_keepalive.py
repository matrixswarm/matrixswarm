"""Local Phoenix WSS regression tests using real control frames over socket pairs."""
import os
import socket
import sys
import unittest
from pathlib import Path
from threading import Thread
from unittest.mock import Mock, patch

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / name) for name in ("phoenix", "phoenix_terminal")]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from websocket import ABNF, WebSocket
from matrix_gui.modules.net.connector.ingress.wss import wss


class KeepAlive(unittest.TestCase):
    def setUp(self):
        self.ws, self.peer = WebSocket(), WebSocket()
        self.ws.sock, self.peer.sock = socket.socketpair()
        self.ws.connected = self.peer.connected = True
        self.ws.settimeout(0.05)
        self.peer.settimeout(2)
        self.addCleanup(self.ws.shutdown)
        self.addCleanup(self.peer.shutdown)
        self.client = wss.WSSConnector({"session_id":"test","agent":{"universal_id":"ws-test"}})
        self.client._websocket = self.ws
        self.bus = Mock()
        self.enterContext(patch.object(wss.ConnectorBus, "get", return_value=self.bus))
        self.errors = self.enterContext(patch.object(wss, "emit_gui_exception_log"))
        self.enterContext(patch.object(wss, "PONG_TIMEOUT_SECONDS", 0.35))
        self.failures = []

    def respond(self, action):
        def receive_probe():
            try:
                frame = self.peer.recv_frame()
                self.assertEqual(frame.opcode, ABNF.OPCODE_PING)
                self.assertEqual(len(frame.data), 16)
                action(frame.data)
            except BaseException as exc:
                self.failures.append(exc)
        t = Thread(target=receive_probe, daemon=True)
        t.start()
        def check():
            t.join(timeout=3)
            self.assertFalse(t.is_alive())
            if self.failures:
                raise self.failures[0]
        self.addCleanup(check)

    def inbound(self):
        return [x.kwargs['payload'] for x in self.bus.emit.call_args_list if x.args[0]=='inbound.raw']

    def test_idle_recovers_without_any_application_event(self):
        self.respond(self.peer.pong)
        self.assertTrue(self.client.loop_tick())
        self.assertIsNone(self.client._probe)
        self.assertEqual(self.ws.gettimeout(), wss.IDLE_PING_SECONDS)
        self.bus.emit.assert_not_called()
        self.errors.assert_not_called()

    def test_missing_pong_disconnects_even_after_wrong_pong(self):
        self.respond(lambda nonce: self.peer.pong(b"wrong"))
        self.assertTrue(self.client.loop_tick())
        self.assertIsNotNone(self.client._probe)
        self.assertFalse(self.client.loop_tick())
        self.assertIsInstance(self.errors.call_args.args[-1], TimeoutError)
        self.assertEqual(self.inbound(), [])

    def test_no_reply(self):
        self.respond(lambda nonce: None)
        self.assertFalse(self.client.loop_tick())
        self.assertIsInstance(self.errors.call_args.args[-1], TimeoutError)

    def test_dispatch_alert_before_pong(self):
        def reply(nonce):
            self.peer.send('{"event":"alert"}')
            self.peer.pong(nonce)
        self.respond(reply)
        self.assertTrue(self.client.loop_tick())
        self.assertEqual(self.inbound(), [{"event":"alert"}])
        self.assertIsNotNone(self.client._probe)
        self.assertTrue(self.client.loop_tick())
        self.assertIsNone(self.client._probe)
        self.assertEqual(len(self.inbound()), 1)

    def test_other_frames_cannot_extend_deadline(self):
        self.respond(lambda nonce: self.peer.send('{"event":"alert"}'))
        self.assertTrue(self.client.loop_tick())
        self.peer.send('{"event":"next"}')
        with patch.object(wss.time,"monotonic",return_value=self.client._probe[1]+1):
            self.assertFalse(self.client.loop_tick())
        self.assertEqual(self.inbound(), [{"event":"alert"}])

    def test_ping_from_server_only_sends_pong(self):
        self.peer.ping(b"peer")
        self.assertTrue(self.client.loop_tick())
        self.assertEqual(self.peer.recv_data(control_frame=True), (ABNF.OPCODE_PONG, b"peer"))
        self.bus.emit.assert_not_called()

    def test_fragmented_text_interleaved_pong_and_binary(self):
        def reply(nonce):
            self.peer.send_frame(ABNF.create_frame(b'{"i":', ABNF.OPCODE_TEXT, fin=0))
            self.peer.pong(nonce)
            self.peer.send_frame(ABNF.create_frame(b'1}', ABNF.OPCODE_CONT, fin=1))
            self.peer.send_binary(b'{"i":2}')
        self.respond(reply)
        for _ in range(3):
            self.assertTrue(self.client.loop_tick())
        self.assertEqual(self.inbound(), [{"i":1},{"i":2}])

    def test_peer_close(self):
        self.peer.send_close()
        self.assertFalse(self.client.loop_tick())
        self.assertEqual(self.inbound(), [])

    def test_stopped_client_does_not_ping(self):
        self.client.stop()
        with patch.object(self.ws,"ping") as ping:
            self.assertFalse(self.client.loop_tick())
            ping.assert_not_called()

    def test_close_clears_pending_probe(self):
        self.respond(lambda nonce: self.peer.pong(b"unrelated"))
        self.assertTrue(self.client.loop_tick())
        self.assertIsNotNone(self.client._probe)
        self.ws.shutdown()
        self.client.close()
        self.assertIsNone(self.client._probe)
        self.assertIsNone(self.client._websocket)


if __name__=="__main__":
    unittest.main(verbosity=2)
