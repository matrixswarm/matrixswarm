"""Small reproducible checks for inbox wakeups, alert delivery and session isolation."""
import os
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "matrixos"))
from core.python_core import session_updates as updates
from core.python_core.class_lib.packet_delivery.packet.notify.alert.general import Packet
from core.python_core.class_lib.time_utils import heartbeat_checker as reader
from core.python_core.utils import packet_wakeup


class RouteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.relay = SimpleNamespace(path_resolution={"comm_path": tmp.name},
                                     command_line_args={"universal_id": "test-relay"})
        self.folder = updates.folder(self.relay, "test-relay")
        self.folder.mkdir(parents=True)

    def session(self, mode):
        sid = str(uuid.uuid4())
        command = dict(session_id=sid, ticket=uuid.uuid4().hex, mode=mode,
                       sequence=1, ref=uuid.uuid4().hex)
        self.assertTrue(updates.register(self.folder, sid, command["ticket"]))
        self.assertFalse(self.forward(command))
        (self.folder / ("connected.flag." + sid)).touch()
        self.assertTrue(self.subscribe(command))
        return command

    def subscribe(self, command):
        return updates.subscribe(self.relay, "test-relay", command)

    def forward(self, command):
        return updates.forward(self.relay, dict(session_id=command["session_id"],
                                               updates_ref=command["ref"]))

    def test_switch_retires_only_that_sessions_old_frames(self):
        a, b = self.session("live"), self.session("once")
        self.assertTrue(self.forward(a) and self.forward(b))
        self.assertFalse(self.subscribe(dict(a, ticket=b["ticket"], sequence=2, ref=uuid.uuid4().hex)))
        new = dict(a, sequence=2, mode="once", ref=uuid.uuid4().hex)
        self.assertTrue(self.subscribe(new))
        self.assertFalse(self.subscribe(a))
        self.assertFalse(self.forward(a))
        self.assertTrue(self.forward(new) and self.forward(b))
        self.assertFalse(updates.matches(self.relay, "test-relay", new["session_id"], new["ref"], "live"))
        self.assertTrue(updates.forward(self.relay, {"handler": "swarm_feed.alert"}))

    def test_reconnect_requires_a_new_revision_and_keeps_replay_floor(self):
        a = self.session("once")
        sid = a["session_id"]
        self.assertFalse(updates.register(self.folder, sid, None))
        self.assertTrue(updates.register(self.folder, sid, a["ticket"], reset=True))
        self.assertFalse(self.forward(a))
        self.assertFalse(self.subscribe(a))
        b = dict(a, sequence=2, ref=uuid.uuid4().hex)
        self.assertTrue(self.subscribe(b))
        (self.folder / ("connected.flag." + sid)).unlink()
        self.assertFalse(self.forward(b))
        updates.retire(self.folder, sid)
        self.assertIsNone(updates.current(self.relay, "test-relay", sid))
        self.assertFalse(self.subscribe(b))

    def test_bad_state_never_becomes_classic(self):
        a = self.session("live")
        sid = a["session_id"]
        (self.folder / (".updates-" + sid)).write_text("{", encoding="ascii")
        self.assertFalse(self.forward(a))
        self.assertFalse(updates.register(self.folder, sid, None))
        self.assertFalse(updates.register(self.folder, "../other", a["ticket"]))

    def test_format_survives_and_empty_text_uses_default(self):
        packet = Packet()
        packet.set_data({"msg": "short", "formatted_msg": "report\nincident 0123"})
        self.assertEqual(packet.get_packet()["formatted_msg"], "report\nincident 0123")
        packet.set_data({"msg": "short", "formatted_msg": " "})
        self.assertTrue(packet.get_packet()["formatted_msg"].endswith("\nshort"))


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux directory descriptors")
class DeliveryFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.fd = os.open(tmp.name, os.O_DIRECTORY | os.O_RDONLY)
        self.addCleanup(os.close, self.fd)

    def test_refresh_reopens_the_leaf_once(self):
        name = "poke.worker.60.0.0"
        leaf = self.base / name
        leaf.touch()
        os.utime(leaf, (0, 0))
        original = reader.open_beneath

        def replace(fd, entry, flags):
            handle = original(fd, entry, flags)
            pending = self.base / "pending"
            pending.touch()
            pending.replace(leaf)
            return handle

        with patch.object(reader, "open_beneath", side_effect=[replace(self.fd, name, os.O_RDONLY),
                                                              original(self.fd, name, os.O_RDONLY)]):
            self.assertEqual(reader._heartbeat_mtime(self.fd, name, "agent"), leaf.stat().st_mtime)
        with patch.object(reader, "open_beneath", side_effect=replace) as checked:
            with self.assertRaisesRegex(ValueError, "changed during inspection"):
                reader._heartbeat_mtime(self.fd, name, "agent")
            self.assertEqual(checked.call_count, 2)

    def test_completed_rename_wakes_receiver(self):
        wake = packet_wakeup.PacketWakeup(self.fd)
        self.addCleanup(wake.close)
        if wake.backend != "inotify":
            self.skipTest("inotify unavailable on this host")
        temp = self.base / ".packet.tmp"
        temp.write_bytes(b"test")
        self.assertFalse(wake._ready())
        temp.replace(self.base / "pk_test.json")
        self.assertTrue(wake._ready())
        self.assertFalse(os.get_inheritable(wake.fd))

    def test_watch_limit_falls_back_to_pinned_directory(self):
        with patch.object(packet_wakeup, "_watch", side_effect=OSError):
            wake = packet_wakeup.PacketWakeup(self.fd)
        self.addCleanup(wake.close)
        self.assertEqual(wake.backend, "mtime")
        wake.last_change = -1
        with patch.object(packet_wakeup.time, "sleep") as sleep:
            wake.wait(SimpleNamespace(running=True, log=Mock()), time.monotonic() + 5)
        sleep.assert_called_once_with(packet_wakeup.FALLBACK)


class MailQueueTests(unittest.TestCase):
    def test_full_queue_preserves_accepted_order_and_recovers_from_failure(self):
        from agents.python_core.email_send.factory.email_queue_manager import EmailQueueManager
        from queue import Queue

        class SmallQueue(EmailQueueManager):
            MAX_ACTIVE = 1
            MAX_QUEUE = 2
            MAX_BYTES = 256

        launched = Queue()

        def start(name, *, context, persist, on_complete):
            subject = context["payload"]["subject"]
            if subject == "failure":
                raise OSError("test failure")
            launched.put((subject, on_complete))
            return subject

        log = Mock()
        queue = SmallQueue(log, SimpleNamespace(launch=start))

        def admit(subject):
            return queue.enqueue(dict(smtp_server="local", smtp_port=465, encryption="SSL",
                                      from_addr="sender", to_addr="recipient", password="dummy-password",
                                      subject=subject, body="test"))

        try:
            self.assertFalse(admit("x" * 256))
            self.assertTrue(admit("first"))
            first, done = launched.get(timeout=2)
            self.assertEqual(first, "first")
            self.assertTrue(admit("failure"))
            self.assertTrue(admit("third"))
            self.assertFalse(admit("overflow"))
            done({"thread_id": first})
            last, done = launched.get(timeout=2)
            self.assertEqual(last, "third")
            done({"thread_id": last})
            self.assertEqual(queue.rejected, 2)
            self.assertEqual(queue.buffered, 0)
            self.assertNotIn("dummy-password", str(log.call_args_list))
        finally:
            with queue.condition:
                queue.running = False
                queue.condition.notify()
            queue.manager.join(timeout=2)
            self.assertFalse(queue.manager.is_alive())
