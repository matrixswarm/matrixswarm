# Authored by Daniel F MacDonald and ChatGPT
# Gemini Docstrings
import sys
import os
from pathlib import Path
sys.path.insert(0, os.getenv("SITE_ROOT"))
sys.path.insert(0, os.getenv("AGENT_PATH"))

import ssl
import time
import hmac
import re
import secrets
from core.python_core.utils.packet_freshness import packet_is_fresh
import copy
import threading
import asyncio
import websockets
import json
import uuid
from Crypto.PublicKey import RSA
from core.python_core.class_lib.packet_delivery.utility.encryption.utility.identity import IdentityObject
from core.python_core.utils.swarm_trustkit import extract_spki_pin_from_cert
from core.python_core.boot_agent import BootAgent
from core.python_core.utils.crypto_utils import pem_fix
from core.python_core.utils.cert_loader import load_cert_chain_from_memory
from core.python_core.utils.swarm_sleep import interruptible_sleep
from core.python_core.utils import crypto_utils
from core.python_core.class_lib.packet_delivery.utility.security.packet_size import guard_packet_size
from core.python_core.class_lib.packet_delivery.utility.security.packet_security import wrap_packet_securely

HELLO_PROTOCOL = "matrixswarm.hello.v2"
HELLO_TIMEOUT = 5.0
HELLO_MAX_BYTES = 16384
SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")

class Agent(BootAgent):
    """
    The Matrix WebSocket Agent, a specialized BootAgent for secure,
    bidirectional communication with front-end applications.

    This agent extends the core `BootAgent` functionality with a secure
    WebSocket server. It's designed to provide a real-time, authenticated
    data feed for human-in-the-loop interfaces, such as a GUI. It enforces
    strict security checks, including mTLS and cryptographic signature
    verification, to ensure only trusted clients can connect and exchange
    messages. It also manages active client sessions and broadcasts messages
    to connected clients.

    Attributes:
        AGENT_VERSION (str): The version of the agent.
        allowlist_ips (list): A list of IP addresses permitted to connect.
        port (int): The network port the WebSocket server listens on.
        _sessions (dict): A dictionary mapping session IDs to connection data.
        loop (asyncio.AbstractEventLoop): The asyncio event loop running the server.
        websocket_ready (bool): A flag indicating if the WebSocket server is bound.
        interval (int): The sleep interval for the worker loop.
        first_run (bool): A flag to indicate the first execution of the worker.
        cert_pem (str): The agent's TLS certificate in PEM format.
        key_pem (str): The agent's private key in PEM format.
        ca_pem (str): The CA root certificate for client verification.
        local_spki (str): The SHA-256 SPKI pin of the agent's server certificate.
        peer_pub_key (Crypto.PublicKey.RSA): The public key used to verify
            signatures on incoming messages.
        ws_priv (Crypto.PublicKey.RSA): The private key used to sign outbound messages.
        _stop_event (threading.Event): An event used to signal the WebSocket thread to stop.
        _thread (threading.Thread): The thread running the WebSocket server.
        _config (dict): A copy of the agent's most recent configuration.
        _lock (threading.Lock): A lock to protect access to shared resources.
        emit_process_beacon (function): A beacon to signal the process is alive.
        emit_service_beacon (function): A beacon to signal the service is healthy.

    Methods:
        post_boot():
            Logs a message confirming the agent is fully operational.

        worker():
            Manages the lifecycle of the WebSocket thread, starting it on
            first run or restarting it if the configuration changes or the
            thread has died.

        start_socket_loop():
            Initializes and runs the asyncio event loop for the WebSocket server,
            setting up the SSL context and handling server startup.

        websocket_handler():
            A wrapper for the main handler to catch top-level exceptions.

        _websocket_handler_core():
            The core handler for new WebSocket connections. It performs
            multi-layered security checks, including IP allowlisting and
            cryptographic signature verification on the initial handshake.
            It also sets up a session and a keep-alive ping for the client.

        update_broadcast_flag():
            Creates or removes a file flag to signal other parts of the system
            that a GUI is connected, which can be used to trigger alerts.

        cmd_rpc_route():
            Routes an RPC-style packet to a specific client session if a session
            ID is provided. If not, it broadcasts the packet to all clients.

        cmd_send_alert_msg():
            A command handler that formats and dispatches an alert message to
            all connected GUI clients.

        _canon(obj):
            A static helper method to create a canonical, sorted JSON string
            for consistent signing.

        _now():
            A static helper method to get the current timestamp.

        _sign_content(content):
            Signs a dictionary using the agent's private key and returns a
            base64-encoded signature.

        cmd_alert_to_gui():
            Dispatches a formatted alert to all connected GUI clients via
            the WebSocket.

        cmd_hive_log_delivery():
            Handles requests to retrieve and format log files, then broadcasts
            the content to a connected GUI client.

        decrypt_log_line():
            A placeholder for a method to decrypt a single line of an encrypted
            log file.

        _cmd_broadcast():
            Broadcasts a message to all currently connected WebSocket clients
            using a thread-safe coroutine.
        """
    def __init__(self):
        """
        Initializes the Matrix WebSocket agent.

        It first calls the parent `BootAgent` constructor, then securely
        loads TLS certificates and keys from the agent's directive. It
        sets up state variables for managing WebSocket connections and
        prepares the agent for network communication.
        """
        super().__init__()
        self.AGENT_VERSION = "2.1.0"

        try:

            config = self.tree_node.get("config", {})
            self.allowlist_ips = config.get("allowlist_ips", [])

            # allow incoming packets (True=Deny, False=Allow)
            self.lockdown_state = config.get('lockdown_state', False)  # whether the agent currently accepts external connections (False=accepting packets, True=not accepting packets)
            self.lockdown_time = config.get('lockdown_time', 0)  # seconds to stay offline before auto-reopen (0 = none)
            self.lockdown_expires = 0  # epoch timestamp when lockdown ends

            self._cfg_lock = threading.Lock()

            self.port = config.get("port", 8765)
            self._sessions = {}
            self.loop = None
            self.websocket_ready = False
            self.interval = 10
            self.first_run = True

            self._last_flag_cleanup=0

            security = config.get("security")
            conn = security.get("connection")

            server_cert = conn.get("server_cert")
            client_cert = conn.get("client_cert")
            ca_root = conn.get("ca_root")

            # Load our server TLS cert & key
            cert_pem = server_cert.get("cert")
            key_pem = server_cert.get("key")
            ca_pem = ca_root.get("cert")

            if not cert_pem or not key_pem:
                raise ValueError("Missing server TLS cert/key in connection.server_cert")

            # Store in-memory PEMs
            self._cert_pem = pem_fix(cert_pem)
            self._key_pem = pem_fix(key_pem)
            self._ca_pem = pem_fix(ca_pem)

            # Enforce this client SPKI pin before the signed session hello.
            self._expected_peer_spki = client_cert.get("spki_pin")

            #FAILSAFE
            # === Security Key Material Loading ===
            try:

                self._serial_num = self.tree_node.get('serial')

                # === Load our signing private key ===
                signing_cfg = security.get("signing")
                priv_pem = signing_cfg.get("privkey")
                if priv_pem:
                    priv_pem = pem_fix(priv_pem)
                    self._signing_key_obj = RSA.import_key(priv_pem.encode())
                    self.log("[WS][SIGN] ✅ Private signing key loaded.")
                else:
                    self._signing_key_obj = None
                    self.log("[WS][SIGN][WARN] No private signing key in config.")

                # === Load their public verify key (for inbound sigs) ===
                peer_verify_pem = signing_cfg.get("remote_pubkey")
                if peer_verify_pem:
                    self._peer_pub_key = RSA.import_key(peer_verify_pem.encode())
                    self._peer_pub_key_pem = peer_verify_pem
                    self.log("[WS][SIGN] ✅ Remote public verify key loaded.")
                else:
                    self._peer_pub_key = None
                    self.log("[WS][SIGN][WARN] No remote pubkey (signature verify) in config.")

            except Exception as e:
                self._signing_key_obj = None
                self._peer_pub_key = None
                self.log("[WS][SECURITY][FATAL] ❌ Failed to load cryptographic keys", error=e)

            self.log("[CERT-LOADER] Embedded certs loaded into memory.")

        except Exception as e:
            self.log("[CERT-LOADER][FATAL] Failed to load certs from config.security.connection", error=e, block="init")
            time.sleep(2)
            self.run_server_retries = False


        self._stop_event = None
        self._thread = None
        self._config = None
        self._lock = threading.Lock()
        self.emit_process_beacon = self.check_for_thread_poke(
            "websocket_process", timeout=60, emit_to_file_interval=30
        )
        self.emit_service_beacon = self.check_for_thread_poke(
            "websocket_service", timeout=60, emit_to_file_interval=30
        )

    def post_boot(self):
        """
        A one-time setup hook called after the main threads have started.

        This method is overridden to log a confirmation that the agent is
        fully operational and the perimeter guard is in place.
        """
        self.log(f"{self.NAME} v{self.AGENT_VERSION} – perimeter guard up.")

    def packet_listener_post(self):
        try:
            #clean old flags every 60 sec's
            if (time.time() - self._last_flag_cleanup) > 60:
                self._last_flag_cleanup = time.time()
                self._cleanup_old_broadcast_flags()

        except Exception as e:
            self.log(error=e, level="ERROR")

    def worker(self, config:dict = None, identity:IdentityObject = None):
        """
        The main operational loop for the agent, overridden from `BootAgent`.

        This method is responsible for managing the lifecycle of the WebSocket
        server thread. It ensures the server is started on the first run,
        restarted if the configuration changes, or restarted if the thread
        crashes unexpectedly. It also emits a process liveness beacon.

        Args:
            config (dict, optional): The latest configuration from a packet.
            identity (IdentityObject, optional): The identity of the packet sender.
        """
        try:

            self.emit_process_beacon()
            if config is None:
                config = self.tree_node.get("config", {})  # Default fallback

            if self.lockdown_state and self.lockdown_time > 0:
                now = int(time.time())
                if now >= self.lockdown_expires:
                    self.log("[LOCKDOWN] Time expired. Reopening perimeter.")
                    self.toggle_perimeter(False, 0)  # Reopen and reset

            with self._lock:
                if self._thread and self._thread.is_alive():
                    if config == self._config:
                        # Config unchanged, thread alive — do nothing
                        return
                    else:
                        self.log("[WS] Launching WebSocket thread... Or Config changed and restarting thread...")
                        self._stop_event.set()
                        self._thread.join(timeout=3)
                elif self._thread and not self._thread.is_alive():
                    self.log("[WS] Previous thread is dead — restarting...")

                # Start new thread
                self._config = copy.deepcopy(config)  # Defensive copy
                self._stop_event = threading.Event()
                self._thread = threading.Thread(target=self.start_socket_loop, daemon=True)
                self._thread.start()
                self.log("[WS] WebSocket thread started.")


        except Exception as e:

            self.log(error=e, block="main_try")

        interruptible_sleep(self, self.interval)

    def cmd_status(self, content, packet, identity: IdentityObject = None):
        try:
            session_id = content.get("session_id")
            token = content.get("token")
            return_handler = content.get("return_handler")
            payload = {
                "lockdown_state": "Lockdown" if self.lockdown_state else "Open",
                "lockdown_time": self.lockdown_time,
                "lockdown_expires": str(bool(self.lockdown_expires)),
            }

            self.crypto_reply(
                response_handler=return_handler,
                payload=payload,
                session_id=session_id,
                token=token,
                rpc_role=self.tree_node.get("config", {}).get("rpc_router_role", "hive.rpc"),
            )

        except Exception as e:
            self.log(error=e, block="main_try", level="ERROR")

    def cmd_toggle_perimeter(self, content, packet, identity: IdentityObject = None):
        """
        Swarm command to raise or lower this agent's perimeter.
        Expects content keys:
            lockdown_state (bool)            -> True=open, False=lockdown
            lockdown_time (int)     -> seconds before auto reopen (optional)
            token (str)             -> optional 2FA token for override
        """
        try:

            lockdown_state = bool(content.get("lockdown_state", True))  # up accepting packets, down rejecting packets
            lockdown_time = int(content.get("lockdown_time", 0))  # how long to lockdown in secs or 0 stay down
            session_id = content.get("session_id")
            token = content.get("token")
            return_handler = content.get("return_handler")

            self.toggle_perimeter(lockdown_state, lockdown_time)

            payload = {
                "lockdown_state": "Lockdown" if self.lockdown_state else "Open",
                "lockdown_time": self.lockdown_time,
                "lockdown_expires": str(bool(self.lockdown_expires)),
            }

            self.crypto_reply(
                response_handler=return_handler,
                payload=payload,
                session_id=session_id,
                token=token,
                rpc_role=self.tree_node.get("config", {}).get("rpc_router_role", "hive.rpc"),
            )

            self.log(f"[LOCKDOWN] Perimeter toggled → {payload}")

        except Exception as e:
            self.log(f"[LOCKDOWN][ERROR] cmd_toggle_perimeter failed: {e}")

    def toggle_perimeter(self, lockdown_state, lockdown_time):
        self.lockdown_time = lockdown_time
        if not lockdown_state:
            self.lockdown_state = False
        else:
            self.lockdown_state = True
            self.lockdown_expires = int(time.time()) + lockdown_time if lockdown_time > 0 else 0

    def start_socket_loop(self):
        """
        Initializes and runs the asyncio event loop for the WebSocket server.
        This method is designed to run in a separate thread. It sets up the
        SSL context with mTLS requirements, binds the server to a host and port,
        and starts the event loop. It also schedules a service heartbeat beacon
        and a broadcast flag updater to run concurrently.
        """
        try:
            self.log("[WS] Booting WebSocket TLS thread...")
            time.sleep(1)

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self.loop = loop

            async def launch():

                self.log("[WS] Preparing SSL context...")
                ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ssl_context.verify_mode = ssl.CERT_REQUIRED

                load_cert_chain_from_memory(ssl_context, self._cert_pem, self._key_pem)

                # Load CA root from memory if present
                ssl_context.load_verify_locations(cadata=self._ca_pem)
                self.log("[WS][DEBUG] Loaded CA root from memory")

                try:
                    server = await websockets.serve(
                        self.websocket_handler,
                        host="0.0.0.0",
                        port=self.port,
                        ssl=ssl_context,
                        subprotocols=[HELLO_PROTOCOL],
                        ping_interval=None,
                        ping_timeout=None,
                    )

                    self.log("[WS][BOOT] Listener bound")
                except Exception as e:
                    self.log(f"[WS][BOOT ERROR] {e}")
                    return

                self.websocket_ready = True
                self.log(f"[WS] SECURE WebSocket bound on port {self.port} (TLS enabled)")

                # Service beacon heartbeat inside the loop
                async def service_heartbeat():
                    while not self._stop_event.is_set():
                        self.emit_service_beacon()
                        await asyncio.sleep(30)

                loop.create_task(service_heartbeat())

                async def refresh_broadcast_flag():
                    while not self._stop_event.is_set():
                        # bump all active session flags
                        for sid in list(self._sessions.keys()):
                            self.update_broadcast_flag(session_id=sid)
                        await asyncio.sleep(15)

                loop.create_task(refresh_broadcast_flag())

                await server.wait_closed()

            loop.run_until_complete(launch())

            async def monitor_stop():
                while not self._stop_event.is_set():
                    await asyncio.sleep(1)
                self.log("[WS] Stop event received — shutting down WebSocket server.")
                loop.stop()

            loop.create_task(monitor_stop())
            loop.run_forever()
            loop.close()
            self.log("[WS] Event loop closed.")

        except Exception as e:
            self.log("[WS][FATAL] WebSocket startup failed", error=e, block="main_try")
            self.running = False

    async def websocket_handler(self, websocket):
        """
        A wrapper for the main WebSocket handler.

        This function wraps the core handler to provide a consistent top-level
        exception catch, ensuring graceful closure even in case of unexpected
        errors.
        """
        try:
            await self._websocket_handler_core(websocket)
        except Exception as e:
            self.log(f"[WS][FATAL] websocket_handler crashed", error=e, block="main_try")
            try:
                await websocket.close(reason="handler crash")
            except:
                pass

    async def _websocket_handler_core(self, websocket):
        """
        The core handler for new WebSocket connections.

        This method orchestrates the connection lifecycle:
        1. It performs the initial handshake (`_handle_handshake`), which includes
           waiting for the 'hello' packet, signature verification, and session binding.
        2. If the handshake succeeds, it enters the message processing loop
           (`_handle_message_loop`) to handle all incoming signed packets.
        3. The `finally` block ensures proper session cleanup, including removing
           the client from the active set, popping the session from the dictionary,
           and removing the local broadcast flag.

        :param websocket: The incoming WebSocket connection object.
        :type websocket: websockets.WebSocketServerProtocol
        """
        try:

            ip = getattr(websocket, "remote_address", None)
            if isinstance(ip, tuple):
                ip = ip[0]
            else:
                ip = "unknown"

            self.log(f"[WS][CONNECT] Client connected from IP: {ip}")

            # Explicitly confirm the client is in allowlist (or no allowlist restriction)
            if self.allowlist_ips:
                if ip not in self.allowlist_ips:
                    self.log(f"[WS][SECURITY] IP {ip} explicitly blocked by allowlist")
                    await websocket.close(reason="Blocked by IP allowlist")
                    return
                else:
                    self.log(f"[WS][SECURITY] IP {ip} explicitly allowed by allowlist")
            else:
                self.log("[WS][SECURITY] No IP allowlist restriction in place")

            # are we open for business? if not, log and shut it down
            if self.lockdown_state:
                self.log(f"[MATRIX-WEBSOCKET][BLOCKED] Packet Processing is Off. Access attempt from {ip}.")
                await websocket.close(reason="Packet Processing is Off")
                return

            sslobj = websocket.transport.get_extra_info("ssl_object")
            cert_bin = sslobj.getpeercert(binary_form=True) if sslobj else None

            if not cert_bin or not self._expected_peer_spki:
                await websocket.close(reason="No client cert")
                return

            actual_pin = extract_spki_pin_from_cert(cert_bin)

            if actual_pin != self._expected_peer_spki:
                self.log(f"[WS][SPKI DENY] got {actual_pin}, expected {self._expected_peer_spki}")
                await websocket.close(reason="SPKI mismatch")
                return
            else:
                self.log(f"[WS][SPKI Verified] (peer={actual_pin}, expected={self._expected_peer_spki})")

            # Phase 1: Handshake
            sid = await self._handle_handshake(websocket)
            if not sid:
                return

            # Phase 2: Message loop
            await self._handle_message_loop(websocket, sid)

        except Exception as e:
            self.log(f"[WS][FATAL] Handshake exception: {e}")
            await websocket.close(reason="Internal WebSocket exception")

        finally:
            sid = None
            if hasattr(websocket, "session_id"):
                sid = websocket.session_id
                current = self._sessions.get(sid)
                if current is not None and current.get("ws") is websocket:
                    self._sessions.pop(sid, None)
                    self.update_broadcast_flag(session_id=sid, remove=True)
            self.log(f"[WS][CLEANUP] Client '{sid}' removed. Active={len(self._sessions)}")

    async def _handle_handshake(self, websocket):
        """
        Performs the initial secure 'hello' handshake with the client.

        This critical phase enforces multiple security and session checks:
        1. Waits for a JSON 'hello' packet, expecting fields like "type" and "session_id".
        2. Verifies the packet's digital signature using the agent's known
           `peer_pub_key` to authenticate the client application.
        3. If successful, it binds the `session_id` to the WebSocket object,
           updates the `_sessions` dictionary, and starts an asynchronous keep-alive
           ping task for the client.
        4. Creates the local broadcast flag file to signal other agents that a
           GUI session is active.

        :param websocket: The active WebSocket connection.
        :type websocket: websockets.WebSocketServerProtocol
        :returns: The valid session ID (str) upon success, or None on failure.
        :rtype: str or None
        """
        try:
            if websocket.subprotocol != HELLO_PROTOCOL:
                await websocket.close(reason="v2 required")
                return None

            # The connection-local random challenge remains unique across
            # process, host, cache and universe restarts.  The client signs it
            # only after authenticating this server's SPKI pin.
            agent_id = self.command_line_args["universal_id"]
            challenge = secrets.token_hex(32)
            deadline = time.monotonic() + HELLO_TIMEOUT
            await asyncio.wait_for(websocket.send(json.dumps({
                "type": "hello_challenge", "protocol": HELLO_PROTOCOL,
                "agent": agent_id, "challenge": challenge,
            })), timeout=HELLO_TIMEOUT)
            handshake = await asyncio.wait_for(
                websocket.recv(), timeout=max(0, deadline - time.monotonic())
            )
            if not isinstance(handshake, str) or len(handshake.encode("utf-8")) > HELLO_MAX_BYTES:
                await websocket.close(reason="invalid hello")
                return None
            hello = json.loads(handshake)

            if (not isinstance(hello, dict) or hello.get("type") != "hello"
                    or hello.get("protocol") != HELLO_PROTOCOL
                    or hello.get("agent") != agent_id
                    or not isinstance(hello.get("session_id"), str)
                    or SESSION_ID_PATTERN.fullmatch(hello["session_id"]) is None):
                self.log("[WS][SESSION][WARN] Invalid hello packet, closing.")
                await websocket.close(reason="invalid hello")
                return None

            supplied = hello.get("challenge")
            if (not isinstance(supplied, str) or len(supplied) != 64
                    or any(c not in "0123456789abcdef" for c in supplied)
                    or not hmac.compare_digest(challenge, supplied)
                    or time.monotonic() > deadline):
                await websocket.close(reason="invalid challenge")
                return None

            if "sig" not in hello:
                await websocket.close(reason="missing signature")
                return None

            try:
                if not crypto_utils.verify_signed_payload(hello, hello["sig"], self._peer_pub_key):
                    raise ValueError("Signature verification failed")
                self.log(f"[WS][HELLO] Signature Accepted")
            except Exception as e:
                self.log(f"[WS][HELLO][DENY] Bad signature: {e}")
                await websocket.close(reason="bad hello signature")
                return None

            # The random connection-local challenge provides replay defense;
            # wall-clock freshness remains an independent existing policy.
            if not packet_is_fresh(hello.get("ts"), window=120):
                self.log("[WS][HELLO][DENY] Stale hello")
                await websocket.close(reason="stale hello")
                return None
            if time.monotonic() > deadline:
                await websocket.close(reason="hello expired")
                return None

            sid = hello["session_id"]
            if "updates_ticket" in hello:
                from core.python_core import session_updates as updates
                directory = updates.folder(self, agent_id)
                directory.mkdir(exist_ok=True)
                if not updates.valid_id(hello["updates_ticket"]) or not updates.register(
                        directory, sid, hello["updates_ticket"], reset=True):
                    await websocket.close(reason="invalid session registration")
                    return None
            websocket.session_id = sid
            self._sessions[sid] = {
                "ws": websocket,
                "agent": hello.get("agent"),
                "started": time.time()
            }

            self.update_broadcast_flag(session_id=sid)

            # A client must not report a connection until the server has
            # authenticated the hello and bound its session.  TLS protects
            # this receipt; its challenge prevents accepting a stale one.
            await asyncio.wait_for(websocket.send(json.dumps({
                "type": "hello_accepted", "protocol": HELLO_PROTOCOL,
                "agent": agent_id, "session_id": sid, "challenge": challenge,
            })), timeout=max(0, deadline - time.monotonic()))
            self.log(f"[WS][SESSION] Bound to session_id={sid}")
            return sid

        except Exception as e:
            self.log(f"[WS][SESSION][ERROR] Handshake failed: {e}")
            await websocket.close(reason="handshake failed")
            return None

    async def _handle_message_loop(self, websocket, sid):
        """
        Processes all incoming signed packets from an authenticated client session.

        This loop continuously waits for messages and applies a series of
        security and validation guards to every packet:
        1. **Structure Guard**: Ensures the packet structure is valid JSON.
        2. **Size Guard**: Prevents oversized payloads using `guard_packet_size`.
        3. **Timestamp / Replay Guard**: Checks the packet's timestamp (`ts`) to
           prevent replay attacks (must be within a 120-second window).
        4. **Signature Guard**: Verifies the digital signature (`sig`) using the
           `peer_pub_key`.
        Upon passing all checks, an acknowledgement (`ack`) is sent back to the client.

        :param websocket: The active WebSocket connection.
        :type websocket: websockets.WebSocketServerProtocol
        :param sid: The verified session ID of the client.
        :type sid: str
        """
        while True:
            try:
                raw = await websocket.recv()
                self.log(f"[WS][MESSAGE RECEIVED] {raw}")
                outer = json.loads(raw)

                sig_b64 = outer.get("sig")
                inner = outer.get("content", {})

                # --- Structure guard ---
                if not isinstance(inner, dict):
                    await websocket.send(json.dumps({"type": "error", "message": "bad packet format"}))
                    continue

                # --- Size guard ---
                if not guard_packet_size(inner, log=self.log):
                    await websocket.send(json.dumps({"type": "error", "message": "bad or oversize payload"}))
                    continue

                # --- Timestamp guard; authenticated by the signature below ---
                ts = inner.get("ts")
                if not packet_is_fresh(ts, window=120):
                    await websocket.send(json.dumps({"type": "error", "message": "stale or bad timestamp"}))
                    continue

                # --- Signature guard ---
                try:
                    if not crypto_utils.verify_signed_payload(inner, sig_b64, self._peer_pub_key):
                        raise ValueError("Signature verification failed")
                    data = inner
                    self.log(f"[WS][MSG] Signature Accepted")
                except Exception as e:
                    self.log(f"[WS][SIG DENY] {e}")
                    await websocket.close(reason="bad message signature")
                    break

                # --- Ack only if all guards pass ---
                await websocket.send(json.dumps({"type": "ack", "echo": data}))

            except websockets.ConnectionClosed as cc:
                self.log(f"[WS][DISCONNECT] Graceful disconnect ({cc.code}): {cc.reason}")
                break
            except json.JSONDecodeError:
                self.log("[WS][ERROR] Malformed JSON")
                await websocket.send(json.dumps({"type": "error", "message": "Malformed JSON"}))
            except Exception as e:
                self.log(f"[WS][ERROR] Unexpected: {e}")
                break

    def update_broadcast_flag(self, session_id=None, remove=False):
        """
        Creates or removes a local filesystem flag.

        This method is used to signal other processes or agents within the
        swarm that a GUI client is actively connected via WebSocket. The
        flag's presence can be used to trigger certain behaviors, such as
        sending real-time alerts.
        """
        base = os.path.join(self.path_resolution["comm_path_resolved"], "broadcast")
        os.makedirs(base, exist_ok=True)

        flag = os.path.join(base, f"connected.flag.{session_id}") if session_id else os.path.join(base, "connected.flag")

        if remove:
            if os.path.exists(flag):
                os.remove(flag)
            from core.python_core.session_updates import retire
            retire(base, session_id)
            return

        open(flag, "w").close()
        os.utime(flag, None)

    def _cleanup_old_broadcast_flags(self):
        """
        Remove stale WebSocket broadcast flags from the /broadcast directory.
        This runs once per packet_listener() cycle (via packet_listener_post).
        """
        try:
            broadcast_dir = os.path.join(self.path_resolution["comm_path_resolved"], "broadcast")
            if not os.path.isdir(broadcast_dir):
                return

            now = time.time()
            active = set(self._sessions.keys())
            removed = 0

            for fname in os.listdir(broadcast_dir):
                if not fname.startswith("connected.flag"):
                    continue
                fpath = os.path.join(broadcast_dir, fname)

                # Extract session id (if present)
                parts = fname.split(".")
                sid = parts[-1] if len(parts) > 2 else None

                # delete if stale or not in active sessions
                if (sid and sid not in active) or (now - os.path.getmtime(fpath) > 900):
                    try:
                        os.remove(fpath)
                        from core.python_core.session_updates import retire
                        retire(broadcast_dir, sid)
                        removed += 1
                    except Exception:
                        continue

            if removed and self.debug.is_enabled():
                self.log(f"[WS][CLEANUP] Removed {removed} stale broadcast flags from {broadcast_dir}")

        except Exception as e:
            self.log("[WS][CLEANUP][ERROR] Broadcast cleanup failed", error=e)


    def cmd_rpc_route(self, content, packet, identity:IdentityObject = None):
        """
        Routes an RPC-style packet to a specific GUI session.

        This command handler receives a packet, checks for a `session_id`, and
        if found, attempts to send the packet's content directly to that
        specific WebSocket client. If no `session_id` is specified or found,
        it falls back to broadcasting the message to all connected clients.
        """
        try:

            from core.python_core.session_updates import forward
            if not forward(self, packet):
                return
            session_id = packet.get("session_id", False)
            #Note: never depend on origin, you should only depend on identity, and that is only live when encryption is turned on for the swarm
            #      because that is cryptigraphically certain to be the agent
            if identity and identity.has_verified_identity():
                sender=identity.get_sender_uid()
            else:
                sender=packet.get("origin", "not specified")

            # are we open for business? if not, log and shut it down
            if self.lockdown_state:
                self.log(f"[MATRIX-WEBSOCKET][BLOCKED] Packet Processing is Off. Access attempt from {sender}.")
                return

            if session_id and session_id in self._sessions:
                websocket = self._sessions[session_id]["ws"]
                if self.debug.is_enabled():
                    self.log(f"[WS][ROUTER] Directing to session {session_id} : Sender: {sender}")

                data = json.dumps(content, separators=(",", ":"), sort_keys=False)
                async def deliver():
                    # A session can disconnect or switch modes while the frame waits.
                    if self._sessions.get(session_id, {}).get("ws") is websocket and forward(self, packet):
                        await websocket.send(data)
                asyncio.run_coroutine_threadsafe(deliver(), self.loop)

            else:
                if session_id:
                    self.log(f"[WS][ROUTER][DISPOSED] Session '{session_id}' not found — disposing: Sender: {sender}")
                else:
                    self.log(f"[WS][ROUTER] No session_id — broadcasting to all: Sender: {sender}.")
                    encrypt_outgoing = content.get("encrypt_outgoing", False) #assume the agent already encrypted the message
                    self._cmd_broadcast(content, identity=identity, encrypt_outgoing=bool(encrypt_outgoing))

        except Exception as e:
            self.log("[WS][ROUTER][ERROR] Failed to route RPC packet", error=e)


    def cmd_send_alert_msg(self, content, packet, identity:IdentityObject = None):
        """
        Sends an alert message to the connected GUI clients.

        This command handler formats an alert message from an incoming packet
        into a standard GUI-compatible format and then uses the broadcast
        method to send it to all active WebSocket clients.
        """
        try:

            if self.encryption_enabled and identity and identity.has_verified_identity():
                sender=identity.get_sender_uid()
            else:
                sender=packet.get("origin", "not specified")

            # Format the alert message
            msg = content.get("formatted_msg") or content.get("msg") or "[SWARM] Alert received."

            # Construct GUI-style feed packet
            broadcast_packet = {
                "handler": "swarm_feed.alert",
                "content": {
                    "origin": sender,
                    "timestamp": time.time(),
                    "id": uuid.uuid4().hex,
                    "formatted_msg": msg,
                    "level": content.get("level", "info")
                }
            }

            # Dispatch it via WebSocket
            self._cmd_broadcast(broadcast_packet, identity=identity, encrypt_outgoing=True)

            self.log("Alert message sent to GUI feed.")
        except Exception as e:
            self.log(error=e)  # Optional: write full trace to logs

    def _cmd_broadcast(self, content, identity:IdentityObject = None, encrypt_outgoing=True):
        """
        Broadcasts a message to all active WebSocket clients.

        This method is the primary mechanism for sending data from the agent
        to connected GUI clients. It serializes the packet, iterates through
        all active connections, and sends the message asynchronously. It also
        handles the removal of any connections that have gone dead.
        """
        try:

            sender="not specified"
            if identity and identity.has_verified_identity():
                sender = identity.get_sender_uid()

            #are we open for business? if not, log and shut it down
            if self.lockdown_state:
                self.log(f"[MATRIX-WEBSOCKET][BLOCKED] Packet Processing is Off. Access attempt from {sender}.")
                return

            if not isinstance(content, dict):
                self.log("[WS][REFLEX][SKIP] Content is not a dict.")
                return

            if self.loop is None:
                self.log("[WS][REFLEX][SKIP] Event loop not ready.")
                return

            if bool(encrypt_outgoing):
                # Stamp the actual boot and immediate sender inside the signed
                # envelope, including for broadcasts forwarded via RPC.
                if content.get("handler") == "swarm_feed.alert" and isinstance(content.get("content"), dict):
                    verified = bool(self.encryption_enabled and identity and identity.has_verified_identity())
                    alert = dict(content["content"], origin_verified=verified)
                    if verified:
                        alert["origin"] = sender
                    content = dict(content, content=alert,
                                   runtime_id=Path(self.path_resolution["comm_path"]).parent.name)
                content = self._secure_payload(content)

            content = json.dumps(content, separators=(",", ":"), sort_keys=False)

            for session_id, session in self._sessions.items():
                try:
                    websocket = session["ws"]
                    self.log(f"[WS][ROUTER] Directing to session {session_id} : Sender: {sender}")

                    asyncio.run_coroutine_threadsafe(websocket.send(content), self.loop)

                except Exception as e:
                    self.log(error=e, block="websocket_send", level="ERROR")

        except Exception as e:
            self.log(error=e, block="main_try", level="ERROR")

    def _secure_payload(self, payload: dict):
        try:

            packet=wrap_packet_securely(
                payload,
                peer_pub_key_pem=self._peer_pub_key_pem,
                serial_num=self._serial_num,
                signing_key_obj=self._signing_key_obj,
                logger=self.log,
            )
            self.log('Hive alert packet encrypted. Ready for transport')
            return packet

        except Exception as e:
            self.log("[WS][SEND][ERROR] Failed to send secure packet", error=e)

if __name__ == "__main__":
    agent = Agent()
    agent.boot()
