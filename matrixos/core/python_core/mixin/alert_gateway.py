"""Shared alert admission, sender audit and Phoenix worker controls."""

from __future__ import annotations

import hashlib
import re
import uuid

from core.python_core.class_lib.packet_delivery.utility.encryption.utility.identity import IdentityObject
from core.python_core.mixin.encrypted_state import EncryptedStateMixin


class AlertGatewayMixin(EncryptedStateMixin):
    # Every request has its own signed reply. A status read must not eat a write.
    one_config_per_cycle = True

    def init_alert_gateway(self, config):
        self.alerts_enabled = bool(config.get("alerts_enabled", True))
        self._gateway_saved = False
        self._gateway_revision = uuid.uuid4().hex
        self._gateway_error = None
        security = config.get("security", {})
        if isinstance(security, dict) and "persistent_state" not in security:
            # Older directives still deliver alerts using their deployment setting.
            self._gateway_error = "missing_profile"
            self.log("[GATEWAY] Live controls require a Phoenix persistent_state assignment.")
            return

        try:
            profile = self._phoenix_persistent_state_profile()
            if not profile.get("state_id"):
                raise ValueError("Missing state identity")
            uid = self.command_line_args["universal_id"]
            # Separate agents even when a Registry record was assigned twice.
            self._gateway_record = hashlib.sha256(uid.encode("utf-8")).hexdigest()
            self.init_encrypted_state(namespace="alert_gateway")
            missing = object()
            saved = self.load_encrypted_state(self._gateway_record, default=missing)
            if saved is not missing:
                if type(saved) is not bool:
                    raise ValueError("Invalid saved gateway setting")
                self.alerts_enabled = saved
                self._gateway_saved = True
        except Exception as exc:
            # Never silently undo a saved mute after a key or storage failure.
            self.alerts_enabled = False
            self._gateway_error = "state_unavailable"
            self.log(f"[GATEWAY] Unable to restore state ({type(exc).__name__}). "
                     "Alert delivery disabled.", level="ERROR")

    @staticmethod
    def _verified_alert_sender(identity: IdentityObject | None):
        if isinstance(identity, IdentityObject) and identity.has_verified_identity():
            uid = identity.get_sender_uid()
            if isinstance(uid, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", uid):
                return uid
        return None

    def admit_alert(self, identity: IdentityObject | None) -> bool:
        """Log the authenticated immediate sender, never a claimed packet origin."""
        sender = self._verified_alert_sender(identity)
        enabled = getattr(self, "alerts_enabled", True)
        action = "accepted" if enabled else "suppressed"
        self.log(f"[GATEWAY] Alert {action} sender={sender or 'unknown'} "
                 f"verified={sender is not None}", level="INFO")
        return enabled

    def handle_gateway_config(self, config, identity: IdentityObject | None):
        """Called only by the worker thread, which serializes reads and writes."""
        if not isinstance(config, dict) or "alert_gateway" not in config:
            return
        uid = self.command_line_args["universal_id"]
        sender = self._verified_alert_sender(identity)
        if (not sender or sender != self.get_matrix_universal_id()
                or config.get("target_universal_id") != uid
                or config.get("push_live_config") is not True):
            self.log("[GATEWAY] Rejected unauthorized or mistargeted live config.", level="WARN")
            return
        for field in ("session_id", "token", "request_id"):
            value = config.get(field)
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
                self.log("[GATEWAY] Missing or invalid callback context.", level="WARN")
                return

        operation = config["alert_gateway"]
        error = self._gateway_error
        if not error and operation != "status":
            if operation != "set" or type(config.get("alerts_enabled")) is not bool:
                error = "invalid_request"
            elif config.get("revision") != self._gateway_revision:
                error = "stale"
            else:
                try:
                    enabled = config["alerts_enabled"]
                    self.save_encrypted_state(self._gateway_record, enabled)
                except Exception as exc:
                    error = "save_failed"
                    self.log(f"[GATEWAY] Could not persist change ({type(exc).__name__}). "
                             "Previous setting retained.", level="ERROR")
                else:
                    self.alerts_enabled = enabled
                    self._gateway_saved = True
                    self._gateway_revision = uuid.uuid4().hex
                    self.log(f"[GATEWAY] Changed by {sender}, alerts_enabled={enabled}")

        sent = self.crypto_reply(
            response_handler="alert_gateway.status",
            session_id=config["session_id"], token=config["token"],
            payload={
                "agent_uid": uid, "request_id": config["request_id"], "token": config["token"],
                "alerts_enabled": self.alerts_enabled, "override": self._gateway_saved,
                "revision": self._gateway_revision, "error": error,
            },
            quiet=True,
        )
        if not sent:
            self.log("[GATEWAY] Could not queue confirmation for Phoenix.", level="WARN")
