"""Read-only directory integrity checks with optional, authenticated live requests."""
import json
import os
import re
import sys
import threading
import time

for _path in (os.getenv("SITE_ROOT"), os.getenv("AGENT_PATH")):
    if _path:
        sys.path.insert(0, _path)

from core.python_core.boot_agent import BootAgent
from core.python_core.mixin.reflex_service import approved_sender
from core.python_core.agent_progress import AgentProgress, failure_reason, path_target
from core.python_core.class_lib.packet_delivery.utility.encryption.utility.identity import IdentityObject
if __package__:
    from .monitor import ScanError, changes, fingerprint, snapshot, validate_root
else:
    from directory_integrity.monitor import ScanError, changes, fingerprint, snapshot, validate_root


class Agent(BootAgent):
    AGENT_VERSION = "1.0.0"

    def __init__(self):
        super().__init__()
        self._configure(self.tree_node.get("config", {}))
        self._beacon = self.check_for_thread_poke("worker", timeout=90, emit_to_file_interval=10)

    def _configure(self, cfg):
        self._directory = cfg.get("directory", "")
        self._expected = cfg.get("expected_sha256", "")
        interval = cfg.get("interval_sec", 300)
        allowed = cfg.get("allowed_requesters", [])
        self._valid = (type(interval) is int and 5 <= interval <= 86400
                       and isinstance(self._expected, str)
                       and re.fullmatch(r"(?:[a-f0-9]{64})?", self._expected)
                       and isinstance(allowed, list) and len(allowed) <= 32
                       and all(isinstance(uid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", uid)
                               for uid in allowed))
        self._allowed = set(allowed) if self._valid else set()
        self._interval = interval if self._valid else 300
        self.progress = AgentProgress(self, {"directory_scan": (self._interval, 60),
                                            "directory_notify": (None, 30)}, publish_interval=10)
        self._previous = None
        self._problem = None
        self._last_scan = self._last_request = self._last_delivery = float("-inf")
        self._lock = threading.Lock()
        self._requested = None
        self._seen = {}
        self._pending = []

    def post_boot(self):
        self.log(f"Directory Integrity v{self.AGENT_VERSION} read-only, interval={self._interval}s, "
                 f"baseline={'pinned' if self._expected else 'first complete scan'}")

    def cmd_check_directory(self, content, packet, identity: IdentityObject = None):
        """The authenticated caller may request only this deployment's fixed scan."""
        uid = approved_sender(identity, self._allowed)
        if (not uid or not isinstance(content, dict)
                or set(content) != {"request_id", "issued_at", "target", "boot_id"}
                or content["target"] != self.command_line_args["universal_id"]
                or content["boot_id"] != self.path_resolution["reboot_uuid"]
                or type(content["issued_at"]) is not int or not time.time() - 60 <= content["issued_at"] <= time.time() + 5
                or not isinstance(content["request_id"], str)
                or not re.fullmatch(r"[a-f0-9]{32}", content["request_id"])):
            return
        now = time.monotonic()
        key = (uid, content["request_id"])
        with self._lock:
            self._seen = {k: expiry for k, expiry in self._seen.items() if expiry > now}
            if key in self._seen or self._requested or now - self._last_request < 10:
                return
            self._last_request = now
            self._seen[key] = now + 70
            self._requested = key

    def _send(self, uid, handler, payload, kind="standard.general.json.packet"):
        inner = self.get_delivery_packet(kind)
        inner.set_data(payload)
        command = self.get_delivery_packet("standard.command.packet")
        command.set_data({"handler": handler})
        command.set_packet(inner, "content")
        command.set_auto_fill_sub_packet(False)
        return self.pass_packet(command, uid)

    def _notice(self, text):
        self.log("[DIRECTORY-INTEGRITY] " + text, level="WARNING")
        if len(self._pending) >= 32:
            self.log("[DIRECTORY-INTEGRITY] Alert queue full, see local history", level="ERROR")
            return
        self._pending.append((text, set()))

    def _deliver(self):
        if not self._pending or time.monotonic() - self._last_delivery < 5:
            return
        self._last_delivery = time.monotonic()
        text, sent = self._pending[0]
        token = self.progress.begin("directory_notify")
        try:
            endpoints = self.get_nodes_by_role("hive.alert")
            if not endpoints:
                raise ScanError("DEPENDENCY_UNAVAILABLE")
            message = dict(msg=text, cause="Directory Integrity", level="warning",
                           universal_id=self.command_line_args["universal_id"])
            for endpoint in endpoints:
                uid = endpoint.get_universal_id()
                if uid not in sent and self._send(uid, endpoint.get_handler(), message, "notify.alert.general"):
                    sent.add(uid)
            if any(ep.get_universal_id() not in sent for ep in endpoints):
                raise ScanError("IO_FAILURE")
        except Exception as exc:
            self.progress.finish("directory_notify", token, failure_reason(exc))
        else:
            self._pending.pop(0)
            self.progress.finish("directory_notify", token)

    def _scan(self):
        token = self.progress.begin("directory_scan")
        try:
            if not self._valid:
                raise ScanError("INVALID_CONFIGURATION")
            current = snapshot(validate_root(self._directory))
            digest = fingerprint(current)
        except Exception as exc:
            reason = failure_reason(exc)
            state = {"PERMISSION_DENIED": "permission_denied", "MISSING_PATH": "missing",
                     "INVALID_CONFIGURATION": "invalid"}.get(reason, "io_failure")
            self.progress.set_context("directory_scan", [path_target("watch_path", 1, self._directory, state, reason)])
            self.progress.finish("directory_scan", token, reason)
            if self._problem != reason:
                self._notice(f"Directory scan incomplete ({reason}). Integrity unknown.")
            self._problem = reason
            return {"status": "incomplete", "reason": reason}

        self.progress.set_context("directory_scan", [path_target("watch_path", 1, self._directory, "readable")])
        self.progress.finish("directory_scan", token)
        pin = ("unconfigured" if not self._expected else "match" if digest == self._expected else "mismatch")
        initial = self._previous is None
        delta = changes(self._previous if not initial else current, current)
        counts = {kind: len(paths) for kind, paths in delta.items()}
        status = "baseline" if initial else "changed" if any(counts.values()) else "unchanged"
        summary = f"scan={status} pin={pin} entries={len(current)-1} " + " ".join(
            f"{kind}={count}" for kind, count in counts.items())
        if initial or status == "changed" or self._problem:
            self.log(f"[DIRECTORY-INTEGRITY] {summary} sha256={digest}")
            for kind, paths in delta.items():
                for name in paths[:8]:
                    self.log(f"[DIRECTORY-INTEGRITY] {kind} {json.dumps(name, ensure_ascii=True)[:240]}")
        if self._problem or status == "changed" or (initial and pin == "mismatch"):
            prefix = "Scan access restored. " if self._problem else ""
            self._notice(prefix + summary)
        self._problem = None
        self._previous = current
        return dict(status=status, pin=pin, entries=len(current)-1, **counts)

    def worker(self, config=None, identity=None):
        self._beacon()
        with self._lock:
            request, self._requested = self._requested, None
        scanned = bool(request) or time.monotonic() - self._last_scan >= self._interval
        if scanned:
            self._last_scan = time.monotonic()
            result = self._scan()
            if request:
                uid, request_id = request
                if not self._send(uid, "cmd_directory_result", dict(request_id=request_id, **result)):
                    self.log("[DIRECTORY-INTEGRITY] Signed reply delivery failed", level="WARNING")
        self._deliver()
        self.progress.flush(force=scanned)


if __name__ == "__main__":
    Agent().boot()
