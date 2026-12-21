"""Bridge a single paired local AI to a small, closed set of signed services."""
import itertools
import math
import os
import re
import stat
import sys
import threading
import time

for _path in (os.getenv("SITE_ROOT"), os.getenv("AGENT_PATH")):
    if _path:
        sys.path.insert(0, _path)

from core.python_core.agent_progress import AgentProgress, failure_reason
from core.python_core.boot_agent import BootAgent
from core.python_core.mixin.reflex_service import approved_sender
if __package__:
    from . import exchange
else:
    from directory_reflex import exchange

HANDLERS = {"system.health": "cmd_reflex_health", "alerts.summary": "cmd_reflex_summary",
            "directory.check": "cmd_check_directory"}
REQUEST = re.compile(r"([a-f0-9]{32})\.json")
COUNTS = {"entries", "added", "removed", "modified"}


def safe_result(job, result):
    """Validate the entire service payload before passing a result outside the swarm."""
    if not isinstance(result, dict):
        return None
    if job == "system.health":
        if (set(result) == {"cpu_percent", "memory_percent", "disk_percent"}
                and all(type(n) in (int, float) and 0 <= n <= 100 for n in result.values())):
            return result
    elif job == "alerts.summary":
        if (set(result) == {"info", "warning", "critical", "other"}
                and all(type(n) is int and 0 <= n < 2**63 for n in result.values())):
            return result
    elif job == "directory.check":
        if (set(result) == COUNTS | {"status", "pin"}
                and result["status"] in ("baseline", "changed", "unchanged")
                and result["pin"] in ("unconfigured", "match", "mismatch")
                and all(type(result[k]) is int and 0 <= result[k] <= 10000 for k in COUNTS)):
            return result
        if result.get("status") == "incomplete":
            from core.python_core.agent_progress import REASONS
            if isinstance(result.get("reason"), str) and result["reason"] in REASONS:
                return {"status": "incomplete", "reason": result["reason"]}
    return None


class Agent(BootAgent):
    AGENT_VERSION = "1.0.0"

    def __init__(self):
        super().__init__()
        self._beacon = self.check_for_thread_poke("worker", timeout=90, emit_to_file_interval=10)
        self._configure(self.tree_node["config"].get("security", {}).get("reflex_pair", {}))

    def _configure(self, policy):
        self.progress = AgentProgress(self, {"reflex_inbox": (None, 30),
                                            "reflex_dispatch": (None, 35), "reflex_reply": (None, 15)})
        self._policy = policy
        self._mail = None
        self._pending = {}
        self._lock = threading.Lock()
        self._last_job = {}
        self._cleanup_at = 0
        self._inbox_entries = None
        self._last_status = None
        self._publish_at = 0

    def post_boot(self):
        self.log(f"Directory Reflex v{self.AGENT_VERSION} enabled={self._policy.get('enabled') is True}")

    def _open(self):
        public = self._policy["public"]
        root, local, key = exchange.open_pair(public["pair"], "reflex")
        routes = self._policy["routes"]
        exchange.require(local == public and isinstance(routes, dict) and routes
                         and not routes.keys() - HANDLERS.keys()
                         and all(isinstance(uid, str) and re.fullmatch("[A-Za-z0-9_-]{1,128}", uid)
                                 for uid in routes.values()))
        self._mail = root, local, key

    def _reply(self, request, status, result=None):
        root, _, key = self._mail
        data = dict(request=request, status=status, result=result or {}, at=int(time.time()))
        with self.progress.attempt("reflex_reply"):
            exchange.publish(root/"outbox", request["id"]+".json", exchange.signed(key, b"response", data))
        self.log(f"[REFLEX] pair={request['pair']} job={request['job']} id={request['id']} status={status}")

    def _read(self, path, rid):
        root, public, _ = self._mail
        raw = exchange.read_file(path, public["client_uid"])
        req = exchange.verified(public["client_public"], b"request", raw)
        exchange.require(set(req) == {"id", "issued", "pair", "job"} and req["id"] == rid
                         and req["pair"] == public["pair"] and req["job"] in HANDLERS
                         and type(req["issued"]) is int and time.time()-exchange.TTL <= req["issued"] <= time.time()+5)
        # Reserve before dispatch. The receipt survives process restarts and outlives the request.
        fd = os.open(root/"state"/rid, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        return req

    def _dispatch(self, req):
        job, rid = req["job"], req["id"]
        target = self._policy["routes"].get(job)
        if not target:
            return self._reply(req, "denied")
        now = time.monotonic()
        if now - self._last_job.get(job, -math.inf) < (11 if job == "directory.check" else 1):
            return self._reply(req, "busy")
        self._last_job[job] = now
        inner = self.get_delivery_packet("standard.general.json.packet")
        fields = dict(request_id=rid, issued_at=int(time.time()), target=target,
                      boot_id=self.path_resolution["reboot_uuid"])
        if job != "directory.check":
            fields["operation"] = job
        inner.set_data(fields)
        command = self.get_delivery_packet("standard.command.packet")
        command.set_data({"handler": HANDLERS[job]})
        command.set_packet(inner, "content")
        command.set_auto_fill_sub_packet(False)
        token = self.progress.begin("reflex_dispatch")
        with self._lock:
            self._pending[rid] = (req, target, token, now + 30)
        if not self.pass_packet(command, target):
            self._finish(rid, "unavailable")

    def _finish(self, rid, status, result=None):
        with self._lock:
            item = self._pending.pop(rid, None)
        if item is None:
            return
        req, target, token, deadline = item
        if time.monotonic() >= deadline:
            status, result = "timeout", None
        reason = {"timeout": "TIMEOUT", "unavailable": "DEPENDENCY_UNAVAILABLE"}.get(status)
        self.progress.finish("reflex_dispatch", token, reason)
        self._reply(req, status, result)

    def _receive(self, content, identity, directory):
        if not isinstance(content, dict) or not isinstance(content.get("request_id"), str):
            return
        rid = content["request_id"]
        with self._lock:
            item = self._pending.get(rid)
        if not item or not approved_sender(identity, [item[1]]):
            return
        job = item[0]["job"]
        if directory != (job == "directory.check"):
            return
        if directory:
            payload = {k: v for k, v in content.items() if k != "request_id"}
        elif content.get("operation") == job:
            payload = content.get("result")
        else:
            return
        result = safe_result(job, payload)
        if result is not None:
            self._finish(rid, "unavailable" if result.get("status") == "incomplete" else "ok", result)

    def cmd_reflex_result(self, content, packet, identity=None):
        self._receive(content, identity, False)

    def cmd_directory_result(self, content, packet, identity=None):
        self._receive(content, identity, True)

    def _poll(self):
        if not self._mail:
            self._open()
        root = self._mail[0]
        now = time.monotonic()
        with self._lock:
            expired = [rid for rid, item in self._pending.items() if item[3] <= now]
        for rid in expired:
            self._finish(rid, "timeout")
        if now >= self._cleanup_at:
            for folder, pattern, age in (("state", r"[a-f0-9]{32}", 180), ("outbox", REQUEST, 300)):
                with os.scandir(root/folder) as files:
                    for file in itertools.islice(files, 4096):
                        if re.fullmatch(pattern, file.name):
                            info = file.stat(follow_symlinks=False)
                            if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and time.time()-info.st_mtime > age:
                                os.unlink(file.path)
            self._cleanup_at = now + 60
        rejected = 0
        # Resume long queues on the next cycle. Unrelated files must not
        # permanently hide valid messages behind the first 32 entries.
        if self._inbox_entries is None:
            self._inbox_entries = os.scandir(root/"inbox")
        for _ in range(32):
            file = next(self._inbox_entries, None)
            if file is None:
                self._inbox_entries.close()
                self._inbox_entries = None
                break
            match = REQUEST.fullmatch(file.name)
            if not match:
                continue
            try:
                req = self._read(file.path, match[1])
            except (ValueError, TypeError, RecursionError, FileExistsError, FileNotFoundError,
                    exchange.InvalidSignature):
                rejected += 1
            else:
                self._dispatch(req)
            finally:
                try:
                    os.unlink(file.path)
                except (FileNotFoundError, IsADirectoryError):
                    pass
        if rejected:
            self.log(f"[REFLEX] Rejected {rejected} malformed, invalid, expired or repeated requests.", level="WARNING")

    def worker(self, config=None, identity=None):
        self._beacon()
        if self._policy.get("enabled") is False:
            self.progress.flush()
            return
        token = self.progress.begin("reflex_inbox")
        try:
            exchange.require(self._policy.get("enabled") is True)
            self._poll()
        except Exception as exc:
            reason = "INVALID_CONFIGURATION" if isinstance(exc, (KeyError, TypeError, ValueError)) else failure_reason(exc)
            self.progress.finish("reflex_inbox", token, reason)
            if self._last_status != reason:
                self.log(f"[REFLEX] Inbox unavailable ({reason})", level="ERROR")
            self._last_status = reason
        else:
            self.progress.finish("reflex_inbox", token)
            self._last_status = "ready"
        if time.monotonic() >= self._publish_at:
            self.progress.flush(force=True)
            self._publish_at = time.monotonic() + 5


if __name__ == "__main__":
    Agent().boot()
