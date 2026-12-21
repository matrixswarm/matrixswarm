"""Verify signed MatrixOS alert envelopes offline through each Phoenix reader."""
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import unittest

from Crypto.PublicKey import RSA

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name) for name in ("matrixos", "phoenix", "phoenix_terminal")]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from core.python_core.utils.crypto_utils import encrypt_with_ephemeral_aes, sign_data
from matrix_gui.core.panel.agent_tree.archive import MAX_BYTES, read_saved_alert


class SavedAlertTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.relay = RSA.generate(2048)
        cls.phoenix = RSA.generate(2048)

    def test_archived_alert_uses_original_deployment_and_relay(self):
        for kind in ("telegram_relay", "discord_relay", "email_send"):
            with self.subTest(kind=kind):
                uid = "fixture"
                serial = "a" * 64
                agent = dict(universal_id=uid, name=kind, serial=serial)
                signing = dict(pubkey=self.relay.publickey().export_key().decode(),
                               remote_privkey=self.phoenix.export_key().decode())
                saved = dict(agents=[agent], certs={uid: {"signing": signing}})
                content = dict(origin="watchdog", level="warning")
                if kind == "email_send":
                    content.update(subject="warning", body="example")
                else:
                    content.update(message="example")
                clear = dict(handler=kind + ".alert", content=content)
                digest = hashlib.sha256((serial + kind.replace("_", "-") + "-message").encode())
                sealed = encrypt_with_ephemeral_aes(clear, self.phoenix.publickey().export_key().decode())
                header = dict(serial=serial, hash=digest.hexdigest(), content=sealed, timestamp=100, expires=200)
                header["sig"] = sign_data(header, self.relay)

                def encode():
                    return base64.b64encode(json.dumps({"content": header}).encode()).decode()

                for now in (110, 300):
                    result = read_saved_alert(encode(), saved, uid, kind, now=now)
                    self.assertEqual(result["expired"], now > 200)
                    self.assertEqual(result["origin"], "watchdog")
                    self.assertEqual(result.get("message", result.get("body")), "example")
                with self.assertRaises(ValueError):
                    read_saved_alert(encode(), saved, "different", kind)
                with self.assertRaises(ValueError):
                    read_saved_alert(encode(), dict(saved, agents=[agent, agent]), uid, kind)
                with self.assertRaises(ValueError):
                    read_saved_alert(encode(), dict(saved, agents=[dict(agent, serial="b" * 64)]), uid, kind)
                header["timestamp"] = 101
                with self.assertRaises(ValueError):
                    read_saved_alert(encode(), saved, uid, kind)

    def test_rejects_multibyte_overflow_before_loading_credentials(self):
        with self.assertRaisesRegex(ValueError, "size"):
            read_saved_alert("é" * (MAX_BYTES // 2 + 1), {}, "example", "email_send")
