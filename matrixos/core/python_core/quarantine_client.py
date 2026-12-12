"""Narrow authenticated client for the administrator-owned quarantine service."""
import base64
import json
import os
import secrets
import subprocess
import time

from Crypto.Hash import SHA256
from Crypto.PublicKey import RSA
from Crypto.Signature import pss


class QuarantineError(RuntimeError):
    pass


class QuarantineClient:
    COMMAND = ("/usr/bin/sudo", "-n", "--", "/matrix/.venv/bin/python3", "-I",
               "/matrix/scripts/matrix-quarantine", "--request")

    def __init__(self, agent):
        cfg = agent.tree_node.get("config", {})
        self.uid = agent.command_line_args["universal_id"]
        self.universe = agent.command_line_args["universe"]
        roots = cfg.get("quarantine_roots")
        self.configured = ((isinstance(roots, list) and bool(roots))
                           or cfg.get("quarantine_service") is True)
        self._key = (cfg.get("security") or {}).get("signing", {}).get("privkey")

    def _call(self, action, **fields):
        if not self.configured or not self._key:
            raise QuarantineError("Quarantine service requires an approved Railgun deployment")
        request = dict(fields, action=action, uid=self.uid, universe=self.universe,
                       nonce=secrets.token_hex(16), timestamp=int(time.time()))
        try:
            key = RSA.import_key(self._key.replace("\\n", "\n"))
            body = json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
            sig = pss.new(key).sign(SHA256.new(b"matrix-quarantine/request/v1\0" + body))
            data = json.dumps({"request": request, "signature": base64.b64encode(sig).decode()}).encode()
            result = subprocess.run(self.COMMAND, input=data, capture_output=True, timeout=25,
                                    env={"PATH": "/usr/bin:/bin"}, cwd="/", close_fds=True)
            response = json.loads(result.stdout)
        except (ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
            raise QuarantineError("Quarantine service unavailable or result unconfirmed") from exc
        if result.returncode or response.get("ok") is not True:
            raise QuarantineError(response.get("error", "Quarantine service denied request"))
        return response["result"]

    def quarantine(self, path, *, kind="file", reason="detected"):
        path = os.fspath(path)
        info = os.stat(path, follow_symlinks=False)
        return self._call("quarantine", path=path, kind=kind, reason=reason,
                          device=info.st_dev, inode=info.st_ino, ctime_ns=info.st_ctime_ns)

    def archive(self, path, approval):
        path = os.fspath(path)
        info = os.stat(path, follow_symlinks=False)
        return self._call("archive", path=path, approval=approval,
                          device=info.st_dev, inode=info.st_ino, ctime_ns=info.st_ctime_ns)

    def restore(self, receipt_id, approval):
        return self._call("restore", id=receipt_id, approval=approval)

    def list_items(self):
        return self._call("list")


def receipt_page(items, requested):
    """Budget for JSON escaping, base64 expansion and other fields in a signed callback."""
    pages = [[]]
    used = 0
    for item in items:
        size = len(json.dumps(item)) + 2
        if pages[-1] and used + size > 12 * 1024:
            pages.append([])
            used = 0
        pages[-1].append(item)
        used += size
    index = requested if type(requested) is int and 0 <= requested < len(pages) else 0
    return pages[index], index, len(pages)
