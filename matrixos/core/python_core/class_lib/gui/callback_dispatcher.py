
import os
import time
from core.python_core.utils.crypto_utils import encrypt_with_ephemeral_aes, sign_data


class CallbackCtx:
    """Structured context for secure callback dispatch."""

    def __init__(
        self,
        agent=None,
        rpc_role=None,
        signing_key=None,
        remote_pub_pem=None,
        serial=None,
        origin=None,
        response_handler=None,
        confirm_response=False,
        session_id=None,
        token=None,
    ):
        self._agent = agent
        self._rpc_role = rpc_role or (agent.tree_node.get("rpc_role") if agent else None)
        self._signing_key = signing_key or (getattr(agent, "_signing_key_obj", None))
        self._remote_pub_pem = remote_pub_pem or (getattr(agent, "_signing_keys", {}).get("remote_pubkey") if agent else None)
        self._serial = serial or (getattr(agent, "_serial_num", None))
        self._origin = origin or (getattr(agent, "command_line_args", {}).get("universal_id") if agent else None)
        self._response_handler = response_handler
        self._confirm_response = bool(confirm_response)
        self._session_id = session_id
        self._token = token

    # === Setters ===
    def set_rpc_role(self, role: str): self._rpc_role = role; return self
    def set_signing_key(self, key): self._signing_key = key; return self
    def set_remote_pubkey(self, pem): self._remote_pub_pem = pem; return self
    def set_serial(self, serial): self._serial = serial; return self
    def set_origin(self, origin): self._origin = origin; return self
    def set_response_handler(self, handler): self._response_handler = handler; return self
    def set_confirm_response(self, confirm: bool): self._confirm_response = bool(confirm); return self
    def set_session_id(self, sid): self._session_id = sid; return self
    def set_token(self, token): self._token = token; return self

    # === Getters ===
    def get_rpc_role(self): return self._rpc_role
    def get_signing_key(self): return self._signing_key
    def get_remote_pubkey(self): return self._remote_pub_pem
    def get_serial(self): return self._serial
    def get_origin(self): return self._origin
    def get_response_handler(self): return self._response_handler
    def get_session_id(self): return self._session_id
    def get_token(self): return self._token

    # === Boolean checks ===
    def has_rpc_role(self): return bool(self._rpc_role)
    def has_signing_key(self): return bool(self._signing_key)
    def has_remote_pubkey(self): return bool(self._remote_pub_pem)
    def has_origin(self): return bool(self._origin)
    def has_response_handler(self): return bool(self._response_handler)
    def has_confirm_response(self): return bool(self._confirm_response)
    def is_ready(self):
        return all([self.has_rpc_role(), self.has_signing_key(), self.has_remote_pubkey()])

    def __repr__(self):
        return f"<CallbackCtx rpc_role={self._rpc_role} origin={self._origin} serial={self._serial}>"

class PhoenixCallbackDispatcher:
    """Handles encryption, signing, and delivery of callback responses."""

    # Relay agents own their connected.flag leases and normally remove them
    # immediately (WebSocket) or at the configured heartbeat timeout (email).
    # This ceiling only protects against an abandoned flag after a relay crash.
    DEFAULT_SESSION_FLAG_MAX_AGE = 900

    def __init__(self, agent):
        self.agent = agent
        self.ctx = None

    def clone(self):
        """
        Create a shallow clone of the current callback context.
        """
        base = self.ctx or CallbackCtx(agent=self.agent)

        c = CallbackCtx(agent=self.agent)
        c._rpc_role = getattr(base, "_rpc_role", None)
        c._signing_key = getattr(base, "_signing_key", None)
        c._remote_pub_pem = getattr(base, "_remote_pub_pem", None)
        c._serial = getattr(base, "_serial", None)
        c._origin = getattr(base, "_origin", None)
        c._confirm_response = getattr(base, "_confirm_response", False)
        c._response_handler = getattr(base, "_response_handler", None)
        c._session_id = getattr(base, "_session_id", None)
        c._token = getattr(base, "_token", None)
        return c

    def _session_endpoints(self, endpoints, session_id):
        """Return only RPC relays that currently own ``session_id``.

        A role such as ``hive.rpc`` may be implemented by several transports.
        Session-bound callbacks must not be broadcast to transports that do
        not own that session; their connected flag is the transport-neutral
        ownership lease.
        """
        if session_id is None:
            return list(endpoints)

        sid = str(session_id).strip()
        if not sid or os.path.basename(sid) != sid or "/" in sid or "\\" in sid:
            return []

        paths = getattr(self.agent, "path_resolution", {}) or {}
        comm_path = paths.get("comm_path")
        if not comm_path:
            return []

        cfg = getattr(self.agent, "tree_node", {}).get("config", {}) or {}
        try:
            max_age = max(
                1,
                int(cfg.get("callback_session_flag_max_age", self.DEFAULT_SESSION_FLAG_MAX_AGE)),
            )
        except (TypeError, ValueError):
            max_age = self.DEFAULT_SESSION_FLAG_MAX_AGE

        now = time.time()
        active = []
        for endpoint in endpoints:
            relay_uid = endpoint.get_universal_id()
            flag = os.path.join(
                comm_path,
                relay_uid,
                "broadcast",
                f"connected.flag.{sid}",
            )
            try:
                if os.path.isfile(flag) and now - os.path.getmtime(flag) <= max_age:
                    active.append(endpoint)
            except OSError:
                # A relay can remove its flag while callbacks are being routed.
                continue
        return active

    def dispatch(self, ctx: CallbackCtx = None, content: dict = None, quiet=False):
        """
        Dispatch a secure callback with validated context.
        """
        try:
            context = ctx or self.ctx or CallbackCtx(agent=self.agent)

            # === 1. Context validation ===
            if not context.has_rpc_role():
                self.agent.log("[CALLBACK] rpc_role missing — aborting dispatch.")
                return False
            if not context.has_confirm_response():
                self.agent.log("[CALLBACK] confirm_response=0 — skipping callback.")
                return False
            if not isinstance(content, dict) or not content:
                self.agent.log("[CALLBACK] Invalid or empty content — nothing to send.")
                return False
            if not context.is_ready():
                self.agent.log("[CALLBACK] Incomplete context — missing crypto or role data.")
                return False

            rpc_role = context.get_rpc_role()
            signing_key = context.get_signing_key()
            remote_pub_pem = context.get_remote_pubkey()
            serial = context.get_serial()
            origin = context.get_origin()
            response_handler = context.get_response_handler()
            session_id = context.get_session_id()
            token = context.get_token()

            # Drop Vault content belongs to one live Phoenix session. Never
            # take the generic callback path that can fan out to all relays.
            if response_handler == "drop_vault.result" and not session_id:
                self.agent.log("[CALLBACK][DROP_VAULT] Missing target session; reply discarded.", level="ERROR")
                return False

            # === 2. Find endpoints ===
            endpoints = self.agent.get_nodes_by_role(rpc_role)
            if not endpoints:
                self.agent.log(f"[CALLBACK] No endpoints found for rpc_role='{rpc_role}'.")
                return False
            endpoints = self._session_endpoints(endpoints, session_id)
            if not endpoints:
                if response_handler == "drop_vault.result":
                    self.agent.log("[CALLBACK][DROP_VAULT] No live RPC relay owns the target session.", level="ERROR")
                elif not quiet:
                    self.agent.log(
                        f"[CALLBACK] No active relay owns session '{session_id}' "
                        f"for rpc_role='{rpc_role}'."
                    )
                return False
            if not quiet:
                self.agent.log(f"[CALLBACK] Found {len(endpoints)} endpoints for rpc_role='{rpc_role}'")

            ref = content.get("updates_ref") if response_handler == "agent_log_view.update" else None
            if response_handler in ("crypto_alert.update", "npc_simulator.gameboard.response"):
                from core.python_core.session_updates import current
                if len(endpoints) != 1 or not session_id:
                    return False
                policy = current(self.agent, endpoints[0].get_universal_id(), session_id)
                if policy is not None:
                    if policy.get("mode") != "live":
                        return False
                    ref = policy["ref"]
            if ref is not None:
                from core.python_core.session_updates import matches
                endpoints = [ep for ep in endpoints if matches(self.agent, ep.get_universal_id(), session_id, ref)]
                if len(endpoints) != 1:
                    return False
            # === 3. Encrypt + Sign ===
            payload = {"handler": response_handler, "content": content}

            sealed = encrypt_with_ephemeral_aes(payload, remote_pub_pem)
            wrapper = {
                "serial": serial,
                "content": sealed,
                "timestamp": int(time.time()),
            }

            wrapper["sig"] = sign_data(wrapper, signing_key)

            pk = self.agent.get_delivery_packet("standard.command.packet")

            data = {
                "handler": "dummy_handler",
                "origin": origin,
                "content": wrapper,
                "token": token,
            }
            if session_id is not None:
                data["session_id"] = session_id

            pk.set_data(data)
            if ref is not None:
                pk.set_payload_item("updates_ref", ref)

            # === 4. Send ===
            delivered = False
            for ep in endpoints:
                pk.set_payload_item("handler", ep.get_handler())
                sent_this = bool(self.agent.pass_packet(pk, ep.get_universal_id()))
                if sent_this:
                    delivered = True
                elif response_handler == "drop_vault.result":
                    self.agent.log("[CALLBACK][DROP_VAULT] Encrypted reply could not be queued to the session relay.", level="ERROR")
                elif not quiet:
                    self.agent.log(f"[CALLBACK][ERROR] Delivery failed to rpc handler uid={ep.get_universal_id()}.", level="ERROR")
                if sent_this and not quiet:
                    self.agent.log(f"[CALLBACK] ✅ Callback dispatched to rpc handler (uid={ep.get_universal_id()}.{ep.get_handler()}) ")
            return delivered

        except Exception as e:
            self.agent.log(f"[CALLBACK][ERROR] Dispatch failed: {e}")
            return False
