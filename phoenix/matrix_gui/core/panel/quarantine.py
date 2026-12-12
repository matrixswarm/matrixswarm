"""Sign one operator-confirmed action for a specific agent and subject."""
import base64
import json
import os
import re
import time

from Crypto.Hash import SHA256
from Crypto.PublicKey import RSA
from Crypto.Signature import pss

from matrix_gui.modules.vault.services.vault_connection_singleton import VaultConnectionSingleton


def _approve(uid, action, **subject):
    if not uid:
        raise ValueError("Select an agent")
    deployment = VaultConnectionSingleton.get().fetch_fresh(target="deployment")
    signing = deployment["certs"][uid]["signing"]
    key = RSA.import_key(signing["remote_privkey"].replace("\\n", "\n"))
    grant = dict(subject, uid=uid, expires=int(time.time()) + 90)
    body = json.dumps(grant, sort_keys=True, separators=(",", ":")).encode()
    signature = pss.new(key).sign(SHA256.new(b"matrix-quarantine/" + action + b"/v1\0" + body))
    return {"expires": grant["expires"], "signature": base64.b64encode(signature).decode()}


def approve_restore(uid, receipt_id):
    if not isinstance(receipt_id, str) or not re.fullmatch("[0-9a-f]{32}", receipt_id):
        raise ValueError("Select a valid receipt")
    return _approve(uid, b"restore", id=receipt_id)


def approve_archive(uid, path):
    path = os.fspath(path)
    if not isinstance(path, str) or not path.startswith("/") or not path.isprintable():
        raise ValueError("Select an absolute site path")
    return _approve(uid, b"archive", path=path)
