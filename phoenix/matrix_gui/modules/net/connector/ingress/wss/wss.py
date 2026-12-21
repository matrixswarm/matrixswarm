# Authored by Daniel F MacDonald and ChatGPT-5
import ssl, json, time, socket, uuid
from websocket import ABNF, WebSocketException, create_connection
from Crypto.PublicKey import RSA

from websocket._exceptions import WebSocketTimeoutException, WebSocketBadStatusException
from matrix_gui.core.emit_gui_exception_log import emit_gui_exception_log
from matrix_gui.modules.net.entity.adapter.agent_cert_wrapper import AgentCertWrapper
from matrix_gui.core.utils.spki_utils import verify_spki_pin
from matrix_gui.core.utils.cert_loader import tls_credential_files
from matrix_gui.core.utils import crypto_utils
from matrix_gui.core.connector_bus import ConnectorBus
from matrix_gui.core.class_lib.packet_delivery.packet.standard.command.packet import Packet
from matrix_gui.modules.net.connector.interfaces.base_connector import BaseConnector

HELLO_PROTOCOL = "matrixswarm.hello.v2"
HELLO_MAX_BYTES = 16384
IDLE_PING_SECONDS = 20
PONG_TIMEOUT_SECONDS = 15

class WSSTrustError(ConnectionError):
    """A terminal peer-identity failure, distinct from a temporary outage."""

def _establish_connection(host, port, agent, deployment, session_id, timeout=5):
    """
    Create and authenticate a secure WebSocket connection.

    1. Loads client credentials using anonymous memory when available.
    2. Opens WSS without CA/hostname identity checks.
    3. Authenticates the server using the deployment SPKI pin.
    4. Sends a signed 'hello' handshake message.
    5. Releases transient credential storage.

    Args:
        host (str): WebSocket server hostname.
        port (int): WebSocket server port.
        agent (dict): Agent metadata including 'universal_id'.
        deployment (dict): Deployment context with certificates.
        session_id (str): Session identifier for this connection.
        timeout (int): TCP connection timeout in seconds.

    Returns:
        websocket.WebSocket | None: Active WebSocket on success, else None.
    """
    cert_adapter = None
    ws = None
    try:
        cert_adapter = AgentCertWrapper(agent, deployment)
        required_tls = {
            "client certificate": cert_adapter.cert,
            "client key": cert_adapter.key,
            "server SPKI pin": cert_adapter.server_spki_pin,
        }
        missing_tls = [name for name, value in required_tls.items() if not value]
        if missing_tls:
            raise ValueError(
                "Missing required WSS trust material: "
                + ", ".join(missing_tls)
            )

        url = f"wss://{host}:{port}/ws"
        with tls_credential_files(cert_adapter.cert, cert_adapter.key) as (cert_path, key_path):
            ws = create_connection(
                url,
                timeout=timeout,
                subprotocols=[HELLO_PROTOCOL],
                sslopt={
                    "certfile": cert_path,
                    "keyfile": key_path,
                    # The deployment SPKI pin authenticates the server below.
                    "cert_reqs": ssl.CERT_NONE,
                    "check_hostname": False,
                },
            )

        # Authenticate the peer before sending the signed hello.
        peer_cert = ws.sock.getpeercert(binary_form=True)
        if not peer_cert:
            raise WSSTrustError("WSS peer did not present a certificate")
        ok, actual_pin = verify_spki_pin(
            peer_cert,
            cert_adapter.server_spki_pin,
        )
        if not ok:
            raise WSSTrustError(
                "WSS SPKI mismatch: "
                f"expected {cert_adapter.server_spki_pin}, got {actual_pin}"
            )

        print("[WSSConnector] ✅ Server SPKI pin verified")

        if ws.getsubprotocol() != HELLO_PROTOCOL:
            raise WSSTrustError("WSS server did not negotiate the required v2 handshake")
        challenge_frame = ws.recv()
        if not isinstance(challenge_frame, str) or len(challenge_frame.encode("utf-8")) > HELLO_MAX_BYTES:
            raise WSSTrustError("Invalid WSS server challenge")
        try:
            challenge = json.loads(challenge_frame)
        except (TypeError, ValueError) as exc:
            raise WSSTrustError("Invalid WSS server challenge") from exc
        token = challenge.get("challenge") if isinstance(challenge, dict) else None
        if (not isinstance(challenge, dict) or challenge.get("type") != "hello_challenge"
                or challenge.get("protocol") != HELLO_PROTOCOL
                or challenge.get("agent") != agent.get("universal_id")
                or not isinstance(token, str) or len(token) != 64
                or any(c not in "0123456789abcdef" for c in token)):
            raise WSSTrustError("Invalid WSS server challenge")

        # signed hello
        hello = {
            "type": "hello",
            "protocol": HELLO_PROTOCOL,
            "challenge": token,
            "session_id": session_id,
            "agent": agent.get("universal_id"),
            "ts": int(time.time()),
            "nonce": uuid.uuid4().hex,
        }
        priv_pem = deployment.get("certs", {}).get(agent.get("universal_id"), {}).get("signing", {}).get("remote_privkey")
        priv_key = RSA.import_key(priv_pem.encode())
        if deployment.get("_updates_ticket"):
            hello["updates_ticket"] = deployment["_updates_ticket"]
        hello["sig"] = crypto_utils.sign_data(hello, priv_key)
        ws.send(json.dumps(hello))

        receipt_frame = ws.recv()
        if not isinstance(receipt_frame, str) or len(receipt_frame.encode("utf-8")) > HELLO_MAX_BYTES:
            raise WSSTrustError("Invalid WSS hello receipt")
        try:
            receipt = json.loads(receipt_frame)
        except (TypeError, ValueError) as exc:
            raise WSSTrustError("Invalid WSS hello receipt") from exc
        if (not isinstance(receipt, dict) or receipt.get("type") != "hello_accepted"
                or receipt.get("protocol") != HELLO_PROTOCOL
                or receipt.get("agent") != agent.get("universal_id")
                or receipt.get("session_id") != session_id
                or receipt.get("challenge") != token):
            raise WSSTrustError("Invalid WSS hello receipt")
        ws.settimeout(IDLE_PING_SECONDS)
        return ws

    except Exception as e:
        code = ("WSS_TRUST_FAILED" if isinstance(e, (WSSTrustError, ssl.SSLError)) else
                "WSS_DENIED" if isinstance(e, WebSocketBadStatusException) and e.status_code in {401, 403} else
                "WSS_UNAVAILABLE" if isinstance(e, WebSocketBadStatusException) and
                    (e.status_code in {408, 429} or (type(e.status_code) is int and 500 <= e.status_code <= 599)) else
                "WSS_REJECTED" if isinstance(e, WebSocketBadStatusException) else
                "WSS_CONNECT_TIMEOUT" if isinstance(e, (socket.timeout, TimeoutError, WebSocketTimeoutException)) else
                "WSS_UNAVAILABLE" if isinstance(e, OSError) else "WSS_CONFIGURATION_INVALID")
        ConnectorBus.get(session_id).emit("channel.failure", session_id=session_id,
            channel=agent.get("universal_id"), error_code=code)
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        emit_gui_exception_log(
            f"[wss._establish_connection][{agent.get('universal_id')}] connect error",
            e,
        )
        return None
# ----------------------------------------------------------------------
class WSSConnector(BaseConnector):
    """
    Persistent WebSocket connector for Matrix packet streams over TLS.

    Implements BaseConnector for a long-lived WSS connection:
      - loop_tick(): one iteration of receiving, heartbeat, and dispatch
      - send(): publish outbound packets on the WebSocket
      - close(): tear down the socket and emit final status

    Attributes:
        _websocket (websocket.WebSocket): Active WebSocket instance or None.
        _probe: Outstanding ping payload and monotonic reply deadline, if any.
    """

    # The socket blocks until the next frame or idle deadline.
    success_interval = 0.0

    def __init__(self, shared=None):
        """
        Initialize internal state for persistent WebSocket.

        Args:
            shared (dict, optional): Shared context including 'session_id',
                'agent', 'deployment', and initial 'packet' if any.
        """
        super().__init__(shared=shared)
        self._websocket = None
        self._probe = None


    # ----------------------------- main loop ---------------------------
    def loop_tick(self):
        """
        Perform one receive-and-dispatch cycle with heartbeat management.

        - Connect if socket is missing or stale.
        - Dispatch application messages separately from control frames.
        - Handle socket errors, timeouts, and ghost sockets.
        - Probe quiet sockets without requesting a tree or a log update.
        """
        continue_loop = False
        try:

            if not self._websocket:
                self._connect_socket()
                print(f"Establishing websocket connection...")
                if self._websocket:
                    continue_loop=True

            else:

                msg = self._receive(self._websocket)
                if msg is None:
                    return True  # Transport control only.

                self._emit_status("connected")
                ConnectorBus.get(self.session_id).emit(
                    "inbound.raw",
                    session_id=self.session_id,
                    channel=self.agent.get("universal_id"),
                    source=self.agent.get("universal_id"),
                    payload=json.loads(msg),
                    ts=time.time(),
                )

                continue_loop=True

        except (socket.timeout, TimeoutError, WebSocketTimeoutException) as e:
            emit_gui_exception_log(f"[WSSConnector] 💀 Socket timeout ({type(e).__name__})", e)
        except (OSError, WebSocketException) as e:
            emit_gui_exception_log(f"[WSSConnector] 💀 Socket failure detected ({type(e).__name__})", e)

        return continue_loop

    # ----------------------------- helpers -----------------------------
    def _connect_socket(self):
        """
        Establish or re-establish the WebSocket connection.

        Uses _establish_connection helper; on success, updates status
        and timestamps, else retries after a pause.
        """
        sid = self.session_id
        agent = self.agent
        dep = self.deployment
        conn = agent.get("connection", {})
        host, port = conn.get("host"), conn.get("port")

        if not host or not port:
            print(f"[WSSConnector] Missing host/port for {sid}")
            time.sleep(2)
            return

        ws = _establish_connection(host, port, agent, dep, sid)
        if ws:
            self._websocket = ws
            self._emit_status("connected", host, port)
            print(f"[WSSConnector] Connected to {host}:{port}")
        else:
            self._emit_status("disconnected")
            time.sleep(5)

    def _receive(self, ws):
        """Use the existing reader for pongs so it never competes with alerts."""
        while True:
            if self._probe is not None:
                remaining = self._probe[1] - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("WebSocket pong overdue")
                ws.settimeout(remaining)
            try:
                # websocket-client automatically answers incoming PING frames.
                opcode, data = ws.recv_data(control_frame=True)
            except (TimeoutError, WebSocketTimeoutException) as exc:
                if self._probe is not None:
                    raise TimeoutError("WebSocket pong overdue") from exc
                if self.stopped() or ws is not self._websocket:
                    raise ConnectionError("WebSocket stopped") from exc
                payload = uuid.uuid4().bytes
                ws.ping(payload)
                self._probe = (payload, time.monotonic() + PONG_TIMEOUT_SECONDS)
                continue

            if self._probe is not None and time.monotonic() >= self._probe[1]:
                raise TimeoutError("WebSocket pong overdue")
            if opcode == ABNF.OPCODE_PONG:
                if self._probe is not None and data == self._probe[0]:
                    self._probe = None
                    ws.settimeout(IDLE_PING_SECONDS)
                return None
            if opcode == ABNF.OPCODE_PING:
                return None
            if opcode not in (ABNF.OPCODE_TEXT, ABNF.OPCODE_BINARY) or not data:
                raise ConnectionError("WebSocket closed or empty frame")
            # Never let application traffic extend an outstanding pong deadline.
            if opcode == ABNF.OPCODE_TEXT and isinstance(data, bytes):
                return data.decode("utf-8")
            return data

    def _close_socket(self):
        """
        Close the underlying WebSocket and reset the instance reference.
        """
        try:
            if self._websocket:
                self._websocket.close()
        except Exception:
            pass
        self._websocket = None
        self._probe = None

    # ----------------------------- abstract impls ----------------------
    def send(self, packet: Packet, timeout=10):
        """
        Send a Matrix packet outbound over the WebSocket.

        Args:
            packet (Packet): The packet to serialize and send.
            timeout (int): Unused; for signature consistency with BaseConnector.
        """
        if not self._websocket:
            print(f"[WSSConnector] no socket for {self.session_id}")
            return
        try:
            self._websocket.send(json.dumps(packet.get_packet()))
        except Exception as e:
            print(f"[WSSConnector] send fail: {e}")

    def close(self, session_id=None, channel_name=None):
        """
        Tear down the WebSocket, emit final status, and mark as disconnected.

        Args:
            session_id (str, optional): Session identifier for the event.
            channel_name (str, optional): Channel name (defaults to 'wss').
        """
        self._close_socket()
        self._emit_status("disconnected")
