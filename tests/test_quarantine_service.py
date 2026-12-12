"""Linux filesystem and signed protocol integration without sudo or live site data."""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from Crypto.PublicKey import RSA

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "matrixos"), str(ROOT / "phoenix")]
from core.python_core.quarantine_client import QuarantineClient, QuarantineError
from matrix_gui.core.panel.quarantine import approve_archive, approve_restore, VaultConnectionSingleton
from matrix_gui.modules.railgun.remote_shell import _quarantine_grant


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux descriptor and rename semantics")
class QuarantineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.agent = RSA.generate(2048)
        cls.operator = RSA.generate(2048)

    def setUp(self):
        loader = importlib.machinery.SourceFileLoader("helper", str(ROOT / "matrixos/scripts/matrix-quarantine"))
        self.svc = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(self.svc)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.svc.ADMIN_UID = os.getuid()
        self.svc.SITE_BASE = self.home
        self.svc.POLICY = self.home / "policies"
        self.svc.STORE = self.home / "store"
        # /tmp and the host's account database stand outside this fixture.
        self.svc.private_dir = lambda p: p.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.svc.pwd = SimpleNamespace(getpwnam=lambda user: SimpleNamespace(pw_uid=12345))
        self.enterContext(patch.dict(os.environ, {"SUDO_UID": "12345"}))
        self.vault = self.enterContext(patch.object(VaultConnectionSingleton, "get")).return_value
        self.enterContext(patch("core.python_core.quarantine_client.subprocess.run", self.invoke))
        self.configure()

    def configure(self, kind="file", root="/var/www/site"):
        self.root = root
        self.web = self.home / root[1:]
        self.web.mkdir(parents=True, exist_ok=True)
        self.uid = "test-" + kind
        self.user = "matrix-test"
        self.vault.fetch_fresh.return_value = {"certs": {self.uid: {"signing": {
            "remote_privkey": self.operator.export_key().decode()}}}}
        signing = {"privkey": self.agent.export_key().decode(),
                   "remote_pubkey": self.operator.public_key().export_key().decode()}
        cfg = {"security": {"signing": signing}, "quarantine_roots": [root]}
        node = {"universal_id": self.uid, "config": cfg}
        self.grant = _quarantine_grant(node, kind, [root])
        self.svc.provision(self.user, "test", [self.grant])
        self.client = QuarantineClient(SimpleNamespace(
            tree_node=node, command_line_args=dict(universe="test", universal_id=self.uid)))

    def invoke(self, command, *, input, **kwargs):
        self.assertEqual(command, QuarantineClient.COMMAND)
        self.envelope = json.loads(input)
        try:
            result = self.svc.execute(self.user, self.envelope)
        except self.svc.Denied as exc:
            return SimpleNamespace(returncode=1, stdout=json.dumps(dict(ok=False, error=str(exc))))
        return SimpleNamespace(returncode=0, stdout=json.dumps(dict(ok=True, result=result)))

    def create(self, name="example.php"):
        local = self.web / name
        local.write_bytes(b"good")
        return local

    def request(self, path, action="quarantine", **fields):
        info = path.lstat()
        logical = "/" + str(path.relative_to(self.home))
        if action == "archive":
            fields.setdefault("approval", approve_archive(self.uid, logical))
        else:
            fields.update(kind=self.grant["kind"], reason="test")
        return self.client._call(action, path=logical, device=info.st_dev, inode=info.st_ino,
                                 ctime_ns=info.st_ctime_ns, **fields)

    def restore(self, item):
        return self.client.restore(item["id"], approve_restore(self.uid, item["id"]))

    def test_file_receipt_and_approved_restore(self):
        f = self.create()
        inode = f.stat().st_ino
        item = self.request(f)
        self.assertFalse(f.exists())
        self.assertEqual(item["inode"], inode)
        self.assertEqual(item["sha256"], hashlib.sha256(b"good").hexdigest())
        self.assertEqual(self.client.list_items(), [item])
        self.assertEqual(self.restore(item)["status"], "restored")
        self.assertEqual(f.stat().st_ino, inode)
        self.assertEqual(f.read_bytes(), b"good")
        with self.assertRaisesRegex(QuarantineError, "no_active_receipt"):
            self.restore(item)

    def test_reusable_pristine_copy_retains_evidence(self):
        f = self.create()
        f.chmod(0o640)
        good = self.request(f, "archive")
        self.assertEqual(good["status"], "archived")
        f.write_bytes(b"changed")
        bad = self.request(f)
        for _ in range(2):
            restored = self.restore(good)
            self.assertEqual(restored["inode"], f.stat().st_ino)
            self.assertEqual(f.read_bytes(), b"good")
            self.assertEqual(f.stat().st_mode & 0o777, 0o640)
            f.unlink()
        self.assertEqual({i["status"] for i in self.client.list_items()}, {"archived", "quarantined"})
        self.restore(bad)
        self.assertEqual(f.read_bytes(), b"changed")

    def test_plugin_archive_and_quarantine(self):
        self.configure("plugin", "/var/www/site/wp-content/plugins")
        plugin = self.web / "demo"
        (plugin / "nested").mkdir(parents=True)
        f = self.create("demo/nested/item.txt")
        archive = self.request(plugin, "archive")
        f.write_bytes(b"changed")
        receipt = self.request(plugin)
        self.assertNotEqual(archive["sha256"], receipt["sha256"])
        self.assertFalse(plugin.exists())
        self.restore(archive)
        self.assertEqual(f.read_bytes(), b"good")
        with self.assertRaisesRegex(QuarantineError, "destination_exists"):
            self.restore(receipt)
        self.assertEqual(f.read_bytes(), b"good")

    def test_refuse_links_in_plugin(self):
        self.configure("plugin", "/var/www/site/wp-content/plugins")
        plugin = self.web / "demo"
        plugin.mkdir()
        (plugin / "link").symlink_to(self.home)
        for action in ("archive", "quarantine"):
            with self.assertRaisesRegex(QuarantineError, "unsafe_entry"):
                self.request(plugin, action)
        self.assertEqual(self.client.list_items(), [])
        self.assertTrue(plugin.is_dir())

    def test_deny_symlink_hardlink_fifo_and_unapproved_parent(self):
        outside = self.home / "outside"
        outside.write_bytes(b"outside")
        (self.web / "link").symlink_to(outside)
        (self.web / "hard").hardlink_to(outside)
        os.mkfifo(self.web / "fifo")
        for f in (self.web / "link", self.web / "hard", self.web / "fifo", outside):
            with self.assertRaises(QuarantineError):
                self.request(f)
        self.assertEqual(outside.read_bytes(), b"outside")

    def test_wrong_operator_or_subject_and_replayed_approval(self):
        f = self.create()
        approval = approve_archive(self.uid, self.root + "/example.php")
        with self.assertRaisesRegex(QuarantineError, "invalid_signature"):
            self.request(self.create("other"), "archive", approval=approval)
        archive = self.request(f, "archive", approval=approval)
        with self.assertRaisesRegex(QuarantineError, "replayed_request"):
            self.request(f, "archive", approval=approval)
        with self.assertRaisesRegex(QuarantineError, "invalid_signature"):
            self.client.restore(archive["id"], approval)
        with self.assertRaises(QuarantineError):
            self.client.restore(archive["id"], {})

    def test_agent_signature_account_and_replay(self):
        self.client.list_items()
        with self.assertRaisesRegex(self.svc.Denied, "replayed_request"):
            self.svc.execute(self.user, self.envelope)
        self.envelope["request"]["nonce"] = "0" * 32
        with self.assertRaisesRegex(self.svc.Denied, "invalid_signature"):
            self.svc.execute(self.user, self.envelope)
        with patch.dict(os.environ, {"SUDO_UID": "56789"}), self.assertRaisesRegex(QuarantineError, "wrong_account"):
            self.client.list_items()

    def test_release_alias_retarget(self):
        site = self.home / "sites/test"
        for release in ("a", "b"):
            (site / "releases" / release / "public").mkdir(parents=True)
        site.chmod(0o755)
        link = site / "public_html"
        link.symlink_to("releases/a")
        self.configure(root="/sites/test/public_html/public")
        link.unlink()
        link.symlink_to("releases/b")
        with self.assertRaisesRegex(QuarantineError, "release_changed"):
            self.request(self.create())

    def test_pre_move_swap(self):
        f = self.create()
        original = self.svc.fingerprint
        def swap(*args):
            result = original(*args)
            f.rename(self.web / "previous")
            f.write_bytes(b"replacement")
            return result
        with patch.object(self.svc, "fingerprint", swap), self.assertRaisesRegex(QuarantineError, "source_changed"):
            self.request(f)
        self.assertEqual(f.read_bytes(), b"replacement")
        self.assertEqual(self.client.list_items()[0]["status"], "failed")

    def test_changed_during_archive(self):
        f = self.create()
        finish = self.svc.finish_copy
        def modify(*args):
            finish(*args)
            f.write_bytes(b"replacement")
        with patch.object(self.svc, "finish_copy", modify), self.assertRaisesRegex(QuarantineError, "entry_changed"):
            self.request(f, "archive")
        self.assertEqual(self.client.list_items(), [])

    def test_after_move_uncertainty_denies_restore(self):
        f = self.create()
        move = self.svc.move
        def change(*args):
            move(*args)
            next(self.svc.STORE.glob("*/*.item")).write_bytes(b"different")
        with patch.object(self.svc, "move", change), self.assertRaisesRegex(QuarantineError, "move_unconfirmed"):
            self.request(f)
        item, = self.client.list_items()
        self.assertEqual(item["status"], "quarantine_pending")
        with self.assertRaisesRegex(QuarantineError, "no_active_receipt"):
            self.restore(item)

    def test_no_overwrite_no_tampered_restore(self):
        f = self.create()
        item = self.request(f)
        f.write_bytes(b"replacement")
        with self.assertRaisesRegex(QuarantineError, "destination_exists"):
            self.restore(item)
        self.assertEqual(f.read_bytes(), b"replacement")
        self.assertEqual(self.client.list_items()[0]["status"], "quarantined")
        f.unlink()
        next(self.svc.STORE.glob("*/*.item")).write_bytes(b"different")
        with self.assertRaisesRegex(QuarantineError, "evidence_changed"):
            self.restore(item)
        self.assertFalse(f.exists())


class ReceiptPagingTests(unittest.TestCase):
    def test_signed_callback_budget_with_large_journal(self):
        from core.python_core.quarantine_client import receipt_page
        from core.python_core.class_lib.packet_delivery.utility.security.packet_size import guard_packet_size
        from core.python_core.utils.crypto_utils import encrypt_with_ephemeral_aes
        key = RSA.generate(2048).public_key().export_key().decode()
        items = [dict(id=f"{i:032x}", original_path="/var/www/site/" + "é" * 120 + "/file.php",
                      status="quarantined", sha256="a" * 64, timestamp=1000) for i in range(100)]
        seen = []
        total = receipt_page(items, 0)[2]
        self.assertGreater(total, 1)
        for page in range(total):
            records, index, pages = receipt_page(items, page)
            self.assertEqual(index, page)
            seen.extend(records)
            response = {"alerts": records, "page": index, "pages": pages, "success": True}
            sealed = encrypt_with_ephemeral_aes({"handler": "tripwire_panel.alerts_rx", "content": response}, key)
            self.assertTrue(guard_packet_size({"content": {"content": sealed}}))
        self.assertEqual(items, seen)
        self.assertEqual(receipt_page(items, -1)[1], 0)
