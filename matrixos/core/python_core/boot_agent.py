# Authored by Daniel F MacDonald and ChatGPT
# Docstrings by Gemini
import os
import sys
import ctypes
import time
import traceback
import threading
import json
import hashlib
import fnmatch
import inspect
import copy
import queue
import stat
import re
import psutil
from contextlib import closing, contextmanager
from core.python_core.utils.packet_wakeup import PacketWakeup, TICK as INBOX_TICK
from enum import Enum
from pathlib import Path
from core.python_core.class_lib.service.service_endpoint import ServiceEndpoint
from core.python_core.class_lib.packet_delivery.interfaces.base_packet import BasePacket
from core.python_core.mixin.ghost_rider_ultra import GhostRiderUltraMixin
from core.python_core.class_lib.time_utils.heartbeat_checker import check_heartbeats
from core.python_core.core_spawner import CoreSpawner
from core.python_core.lifecycle_fence import LifecycleBusy, LifecycleFence, GENERATION_ENV
from core.python_core.safe_paths import runtime_directory, static_directory, child_directory, open_beneath, write_file_at
from core.python_core.class_lib.file_system.file_system_builder import FileSystemBuilder
from core.python_core.mixin.identity_registry import IdentityRegistryMixin
from core.python_core.class_lib.file_system.find_files_with_glob import  FileFinderGlob
from core.python_core.class_lib.processes.duplicate_job_check import  DuplicateProcessCheck
from core.python_core.class_lib.logging.logger import Logger
from core.python_core.class_lib.packet_delivery.mixin.packet_factory_mixin import PacketFactoryMixin
from core.python_core.class_lib.packet_delivery.mixin.packet_delivery_factory_mixin import PacketDeliveryFactoryMixin
from core.python_core.class_lib.packet_delivery.mixin.packet_reception_factory_mixin import PacketReceptionFactoryMixin
from core.python_core.class_lib.gui.callback_dispatcher import CallbackCtx, PhoenixCallbackDispatcher
from core.python_core.utils.crypto_utils import pem_fix
from Crypto.PublicKey import RSA
from core.python_core.class_lib.packet_delivery.utility.encryption.config import ENCRYPTION_CONFIG
from core.python_core.class_lib.packet_delivery.utility.encryption.config import EncryptionConfig
from core.python_core.utils.debug.config import DebugConfig
from cryptography.hazmat.primitives import serialization
from core.python_core.mixin.ghost_vault import decrypt_vault
from core.python_core.utils.trust_log import log_trust_banner
from core.python_core.boot_agent_thread_config import get_default_thread_registry
from core.python_core.tree_parser import TreeParser
from core.python_core.class_lib.packet_delivery.utility.crypto_processors.football import Football
from core.python_core.class_lib.packet_delivery.utility.encryption.utility.identity import IdentityObject

from core.python_core.utils.process_utils import find_jobs_by_prefix, reeeeeeebeeeengaaaaa

from Crypto.PublicKey import RSA as PyCryptoRSA
from core.python_core.utils.swarm_sleep import interruptible_sleep


class BootAgent(PacketFactoryMixin, PacketDeliveryFactoryMixin, PacketReceptionFactoryMixin, GhostRiderUltraMixin, IdentityRegistryMixin):
    """The foundational class for all agents in the MatrixSwarm.
    This class provides the core functionality required for an agent to operate
    within the swarm, including secure initialization from a vault, lifecycle
    management through multithreading, and the packet-based communication system.
    All specific agents must inherit from BootAgent.
    """
    if __name__ == "__main__":

        raise RuntimeError("Direct execution of agents is forbidden. Only Matrix may be launched via bootloader.")

    def __init__(self):
        """Initializes the agent by securely decrypting its configuration.
        This method is the entry point for a newly spawned agent. It reads the
        SYMKEY and VAULTFILE from environment variables, decrypts the payload,
        and uses it to set up all core attributes, including security keys,
        path resolutions, and cryptographic handlers ("Footballs") for
        communication.

        Attributes:
            path_resolution (dict): A dictionary of all essential filesystem paths.
            command_line_args (dict): Arguments passed at spawn time, like universal_id.
            tree_node (dict): The agent's specific node from the master directive.
            swarm_key (str): The global AES key used for general packet encryption.
            private_key (str): The agent's personal AES key.
            matrix_pub (str): The PEM-encoded public key of the root Matrix agent.
            matrix_priv (str | None): Matrix signing key, provisioned only to
                Matrix and explicitly verified recovery sentinels.
            public_key_obj: The agent's own public key as a cryptography object.
            private_key_obj: The agent's own private key as a cryptography object.
            logger (Logger): An encrypted logger instance for this agent.
            running (bool): A flag that controls the main loops of the agent's threads.
            _pass_football (Football): A pre-configured crypto handler for sending packets.
            _catch_football (Football): A pre-configured crypto handler for receiving packets.
        """
        print("[BOOT] Matrix waking up...")

        try:
            payload = decrypt_vault()
            print("[VAULT] Decryption succeeded")
        except Exception as e:
            print(f"[FATAL] Vault decryption failed: {e}")
            exit()

        self.path_resolution = payload["path_resolution"]
        self.command_line_args = payload["args"]
        self.tree_node = payload["tree_node"]
        self._source_sha256 = payload.get("source_sha256")
        # Keep this agent's communication directory pinned for its lifetime.
        # Thread beacons and control operations must not follow a later path
        # replacement into a different directory.
        with runtime_directory(self.path_resolution["install_path"], self.command_line_args["universe"],
                               self.path_resolution["reboot_uuid"], "comm") as comm_root_fd:
            self._runtime_comm_root_fd = os.dup(comm_root_fd)
            with child_directory(comm_root_fd, self.command_line_args["universal_id"]) as comm_fd:
                self._runtime_comm_fd = os.dup(comm_fd)
        self.matrix_universal_id = str(
            self.command_line_args.get("matrix") or "matrix"
        )
        self.memory_protection = bool(
            self.command_line_args.get("protect_memory", 0)
        )

        #used by the swarm to encrypt packets
        self.swarm_key = payload.get("swarm_key")  #swarm AES Key
        #this is for Matrix only and maybe a bogus key, only the real Matrix gets this and her Sentinels
        self.private_key = payload.get("private_key") #private AES Key

        #these 2 guys are aux and are created by the parent
        self.matrix_pub = payload.get("matrix_pub")
        self.matrix_priv = payload.get("matrix_priv")

        #these are the same 2 guys that have been converted in the vault
        self.public_key_obj = payload["public_key_obj"]
        self.private_key_obj = payload["private_key_obj"]
        self.pub_fingerprint = payload["pub_fingerprint"]
        self.secure_keys = payload.get("secure_keys", {})
        self.cached_pem = payload.get("cached_pem", {})
        #hold Matrix credentials, encase of her going down
        self.security_box = payload.get("security_box", {})

        #is the agent_tree loaded?
        self.is_agent_tree_loaded = False
        self._service_catalog_ready = threading.Event()


        config = EncryptionConfig()

        #to be accessed by long packet_listener processes
        self._emit_beacon_packet_listener = self.check_for_thread_poke("packet_listener", timeout=60)

        #automatic throttle
        self.throttle_queue = queue.Queue(maxsize=1)

        self.debug = DebugConfig()

        with static_directory(self.path_resolution["install_path"], self.command_line_args["universe"],
                              self.path_resolution["reboot_uuid"], "comm",
                              child=self.command_line_args["universal_id"], create_child=True) as comm_fd:
            with child_directory(comm_fd, "logs", create=True) as log_fd:
                self.logger = Logger(self.path_resolution["static_comm_path_resolved"], "logs", "agent.log", directory_fd=log_fd)

        # Arm encrypted logging before emitting any agent record. Previously
        # the memory-boundary status was written as one plaintext JSON line,
        # which was harmless but looked like a decrypt failure when streamed.
        self.encryption_enabled = bool(payload.get("encryption_enabled", 0))
        if self.encryption_enabled:
            config.set_swarm_key(self.swarm_key)
            config.set_private_key(self.private_key)
            config.set_enabled(True)
            self.logger.set_encryption_key(self.swarm_key)

        if self.memory_protection:
            if not sys.platform.startswith("linux"):
                self.log(
                    "[BOOT][FATAL] Root-only memory protection requires Linux.",
                    level="CRITICAL",
                )
                raise RuntimeError("Root-only memory protection requires Linux")
            dumpable = ctypes.CDLL(None, use_errno=True).prctl(3, 0, 0, 0, 0)
            if dumpable != 0:
                self.log(
                    "[BOOT][FATAL] Agent process is dumpable; secure boot denied.",
                    level="CRITICAL",
                )
                raise RuntimeError("PR_GET_DUMPABLE did not confirm protection")
            self.log(
                "[BOOT][MEMORY] protected: PR_SET_DUMPABLE=0; inspection "
                "restricted to root/CAP_SYS_PTRACE."
            )
        else:
            self.log("[BOOT][MEMORY] protection not requested.")

        # Optional fingerprint of Matrix public key
        try:
            self.matrix_fingerprint = hashlib.sha256(self.matrix_pub.encode()).hexdigest()[:12]
        except Exception as e:
            self.log(f"[BOOT] matrix_pub is missing. Trust cannot be verified.", error=e, block="optional_fingerprint")

        try:
            self.matrix_pub_obj = serialization.load_pem_public_key(self.matrix_pub.encode())
        except Exception as e:
            self.matrix_pub_obj = None
            self.log(f"[BOOT] matrix_pub is missing. Trust cannot be verified.", error=e, block="serialize_public_key")
            exit()

        self.matrix_priv_obj = None
        if self.matrix_priv:
            try:
                self.matrix_priv_obj = PyCryptoRSA.import_key(self.matrix_priv)
                self.log("[BOOT] 🔐 Matrix signing capability imported.")
            except Exception as e:
                self.log(
                    "[BOOT] ❌ Invalid provisioned Matrix signing capability",
                    error=e,
                )
                exit()
        else:
            self.log(
                "[BOOT] Matrix signing capability not provisioned; "
                "running as an ordinary agent."
            )

        # 🧬 Chain-of-trust determination
        uid = self.command_line_args.get("universal_id", "")
        log_trust_banner(
            agent_name=uid,
            logger=self.logger,
            pub=self.secure_keys.get("pub"),
            matrix_pub=self.matrix_pub,
            matrix_priv=self.matrix_priv,
            swarm_key=self.swarm_key,
            private_key=self.private_key
        )

        #this option will be pulled from the command line as debug
        #all packets all directives, using the self.swarm_key
        self.packet_encryption=True

        self.boot_time = time.time()
        self.running = False
        self.subordinates = []
        self.thread_registry = get_default_thread_registry()

        if self.encryption_enabled:
            config.set_pub(self.public_key_obj)
            config.set_priv(self.private_key_obj)
            config.set_matrix_pub(self.matrix_pub_obj)
            config.set_matrix_priv(self.matrix_priv_obj)

        self.verbose = bool(self.command_line_args.get('verbose',0))

        debug = bool(self.command_line_args.get('debug',0))

        #decapitate the pod run file; 1=yes or 0=no?
        self.rug_pull = bool(self.command_line_args.get('rug_pull', 0))

        self.debug.set_enabled(enabled = debug)
        if self.debug.is_enabled():
            status="enabled"
        else:
            status="disabled"
        self.log(f"Debugging: {status}")

        if self.encryption_enabled:
            status = "enabled"
        else:
            status = "disabled"
        self.log(f"Encryption: {status}")

        status="disabled"
        if self.rug_pull:
            # kick the chair out
            status = "enabled"
        self.log(f"Rug pull: {status}")

        if self.rug_pull:
            # kick the chair out
            ppath = os.path.join(self.path_resolution["pod_path_resolved"], "run")
            try:
                with runtime_directory(self.path_resolution["install_path"], self.command_line_args["universe"],
                                       self.path_resolution["reboot_uuid"], "pod",
                                       child=self.command_line_args["install_name"]) as pod_fd:
                    os.unlink("run", dir_fd=pod_fd)
                print(f"[RUG-PULL] 🪓 Deleted {ppath}")
                self.log(f"[RUG-PULL] 🪓 Deleted {ppath}")

            except Exception as e:
                print(f"[RUG-PULL][FAIL] Could not delete {ppath}: {e}")
                self.log(f"[RUG-PULL][FAIL] Could not delete {ppath}", error=e, level="ERROR")

        self._loaded_tree_nodes={}
        self._service_manager_services = {}

        self._outgoing_addins = []  # keep BootAgent skinny

        self.running = False
        self.NAME = self.command_line_args.get("agent_name", "UNKNOWN")


        self.initialize_callback_dispatcher()


        '''
        fb.add_identity(matrix_node['vault'],
                identity_name="agent_owner",    #owner identity
                verify_universal_id=True,       #make sure the universal_id of the agent is the same as the one in the identity
                universal_id="matrix",          #compare universal_id to the one stored in the identity, sanity check
                is_payload_identity=True,         #yes, this payload is an identity, if identity embedding is turned on this will be the identity that will be embeded, since it will be the identity of the user sending the packet
                sig_verifier_pubkey=matrix_pub,   #this pubkey is used to verify the identity, always Matrix's pubkey
                is_pubkey_for_encryption=False,    #if you turn on asymmetric encryption the pubkey in the identity will encrypt, check payload size
                is_privkey_for_signing=True,       #use the privkey that belongs to the identity pubkey to sign the whole subpacket
                )
        '''

        #cache the identity, no need to do the calculations every instantiation
        #basic identity template to send a packet
        self._pass_football= Football()
        self._pass_football.set_identity_sig_verifier_pubkey(self.matrix_pub)  # this is used to verify the agent's own identity, sanity check
        self._pass_football.add_identity(self.tree_node["vault"],
                                    identity_name="agent_owner",
                                    universal_id=self.command_line_args.get("universal_id"), #verify the agents own universal_id,
                                    is_payload_identity=True,
                                    is_privkey_for_signing=True
                                    )
        self._pass_football.set_pubkey_verifier(self.matrix_pub) #Matrix pubkey to verify the inner-identity
        self._pass_football.set_identity_base_path(self.path_resolution['comm_path'])
        #self._pass_football.set_aes_key(self.swarm_key)
        #self._pass_football.set_aes_encryption_pubkey() #used for sending the aes encryption key using targets, pubkey
        #self._pass_football.set_aes_encryption_privkey() #used by the receiving target to decrypt the aes key and decrypt the payload


        # basic identity template to receive a packet
        self._catch_football = Football()
        self._catch_football.set_identity_sig_verifier_pubkey(self.matrix_pub)  # this is used to verify the agent's own identity, sanity check
        self._catch_football.add_identity(
                                         self.tree_node["vault"],
                                         identity_name="agent_owner",
                                         universal_id=self.command_line_args.get("universal_id"),
                                         )
        self._catch_football.set_pubkey_verifier(self.matrix_pub)  # Matrix pubkey to verify the inner-identity
        self._catch_football.set_aes_encryption_privkey(self.secure_keys.get("priv"))  #used by the receiving agent to decrypt the aes key that wa
        # s encrypted with the paired pubkey, then using the aes key to decrypt the payload
        self._catch_football.set_identity_base_path(self.path_resolution['comm_path'])

        self.last_tree_mtime = 0

    def get_matrix_universal_id(self):
        """Return the authoritative root address supplied by CoreSpawner."""
        return self.matrix_universal_id

    class FootballType(Enum):
        PASS = 1
        CATCH = 2

    def get_football(self, type: FootballType = FootballType.PASS ):

        try:
            if type == self.FootballType.CATCH:
                fb = copy.deepcopy(self._catch_football)
            elif type == self.FootballType.PASS:
                fb = copy.deepcopy(self._pass_football)
            else:
                raise ValueError("Unknown football type or type not provided")

        except Exception as e:
            self.log(error=e, block="main_try")

        return fb

    def log(self, msg="", error: Exception = None, block=None, include_stack=True, level="INFO", custom_tail=None):
        """A custom logging method that automatically injects agent context.

        This wrapper around the standard logger automatically prepends a prefix
        to every log message, including the agent's name, the calling method's
        name, and the line number. This provides rich, contextual logging
        across the entire swarm with zero configuration.

        Args:
            msg (str): The message to log.
            error (Exception, optional): An exception object to log.
            block (str, optional): An optional string to add a custom block name.
            level (str, optional): The log level (e.g., "INFO", "ERROR").
        """
        try:

            if custom_tail:

                agent = self.command_line_args.get("agent_name", "UNKNOWN").upper()

                prefix = f"[{agent}]{custom_tail}"

            else:

                frame = inspect.currentframe()
                outer_frames = inspect.getouterframes(frame)

                if len(outer_frames) > 1:
                    outer = outer_frames[1]
                else:
                    outer = outer_frames[0]

                method_name = outer.function.upper()
                lineno = outer.lineno

                if not isinstance(error, (BaseException, type(None))):
                    raise TypeError(f"'error' must be an Exception, not {type(error).__name__}")

                agent = self.command_line_args.get("agent_name", "UNKNOWN").upper()

                prefix = f"[{agent}][{method_name}][L{lineno}]"

            if block:
                prefix += f"[{block.upper()}]"

            if not msg and error is None:
                return  # no payload to log

            if error:
                err_str = str(error)
                if include_stack:
                    # get last traceback frame where the error occurred
                    tb = traceback.extract_tb(error.__traceback__)
                    if tb:
                        last_frame = tb[-1]
                        filename = os.path.basename(last_frame.filename)
                        line_no = last_frame.lineno
                        func = last_frame.name
                        prefix += f"[{filename}:L{line_no}:{func}]"
                    # include traceback in debug log
                    self.logger.log(traceback.format_exc(), level="DEBUG")
                self.logger.log(f"{prefix} {msg} : {err_str}", level=level)

            else:
                self.logger.log(f"{prefix} {msg}", level=level)

        except Exception as fallback:
            print(f"[LOG-FAIL] Logging system failure: {fallback}")

    def log_proto(self, message: str, level: str = "INFO", block: str = None):
        """
        A standardized logging proto for use across agents.

        Args:
            message (str): The message body.
            level (str): One of INFO, WARN, ERROR, CRITICAL, DEBUG.
            block (str): Optional subsystem/block label.
        """
        try:
            prefix = f"[{self.command_line_args.get('agent_name', 'UNKNOWN').upper()}]"
            if block:
                prefix += f"[{block.upper()}]"
            self.log(f"{prefix} {message}", level=level)
        except Exception as e:
            print(f"[LOG-PROTO-FAIL] {e}")

    def initialize_callback_dispatcher(self):
        """
        Initializes the callback dispatcher for the current context.

        This method attempts to load signing keys from the configuration tree
        and creates a callback context using the available private and public
        keys. It sets up a `PhoenixCallbackDispatcher` instance if the keys
        are present; otherwise, it logs a warning about the absence of signing
        keys.

        The method performs the following actions:
        1. Imports necessary classes for callback dispatching and RSA key handling.
        2. Retrieves the private and public keys from the configuration settings.
        3. If both keys are present:
           - Fixes the private key format if necessary.
           - Imports the private key as an RSA key object.
           - Creates a `CallbackCtx` instance with relevant parameters, such as
             RPC role, signing key, remote public key, serial number, and
             origin.
           - Initializes a `PhoenixCallbackDispatcher` with the current
             object and associates it with the created context.
        4. If either key is absent, logs a warning and sets the callback to `None`.

        Exception handling is included to manage any errors during the initialization
        process. If an error occurs, the callback is disabled, and an error message
        is logged.

        Attributes:
            callback (PhoenixCallbackDispatcher or None): The callback dispatcher
                instance, or None if not initialized.
        """
        try:

            signing = self.tree_node.get("config", {}).get("security", {}).get("signing", {})
            priv = signing.get("privkey")
            pub = signing.get("remote_pubkey")

            if priv and pub:
                priv = pem_fix(priv)
                key_obj = RSA.import_key(priv.encode() if isinstance(priv, str) else priv)

                ctx = (
                    CallbackCtx(agent=self)
                    .set_rpc_role(self.tree_node.get("config", {}).get("rpc_router_role", "hive.rpc"))
                    .set_signing_key(key_obj)
                    .set_remote_pubkey(pub)
                    .set_serial(self.tree_node.get("serial"))
                    .set_origin(self.command_line_args.get("universal_id"))
                    .set_confirm_response(True)
                )

                self.callback = PhoenixCallbackDispatcher(self)
                self.callback.ctx = ctx

            else:
                self.callback = None
                self.log("[CALLBACK] No signing keys — callback disabled.")

        except Exception as e:
            self.callback = None
            self.log("[CALLBACK][FATAL] Failed to initialize callback dispatcher", error=e)

    def crypto_reply(self, response_handler: str, payload: dict, session_id=None, token=None, rpc_role=None, quiet=False):
        """
        Unified callback helper that signs and dispatches a secure response.

        This method is responsible for sending a secure response through the
        callback dispatcher. It ensures that the response is properly signed
        and dispatched using the current callback context.

        Parameters:
            response_handler (str): The name of the handler that will process
                the response on the receiving end.
            payload (dict): The data to be included in the response, which
                will be dispatched to the specified return handler.
            session_id (Optional[str]): An optional session identifier to
                associate the response with a specific session. Default is None.
            token (Optional[str]): An optional token for additional security
                or authentication purposes. Default is None.
            rpc_role (str, optional): If provided, overrides the default RPC role.
                This lets you target a specific routing role such as 'hive.rpc'.

        Returns:
            bool: True if the response was successfully dispatched, False
                otherwise.

        If the callback context is missing, it logs an error message and
        returns False. If an error occurs during the dispatch process,
        it logs the error details and also returns False.

        This method relies on the presence of a valid callback context
        and ensures that all required parameters are set before dispatching
        the response.
        """
        try:
            if not self.callback:
                self.log("[CALLBACK] Missing callback context.")
                return False

            ctx = self.callback.clone()

            #allow overriding rpc role (route override)
            if rpc_role:
                ctx.set_rpc_role(rpc_role)

            ctx.set_response_handler(response_handler)
            if session_id:
                ctx.set_session_id(session_id)

            if token:
                ctx.set_token(token)

            return bool(self.callback.dispatch(ctx, payload, quiet=quiet))

        except Exception as e:
            self.log("[CALLBACK][ERROR] crypto_reply failed", error=e)
            return False


    def send_message(self, message):
        self.log(f"[SEND] {json.dumps(message)}")

    @contextmanager
    def _own_comm_zone(self, name, *, create=False):
        with child_directory(self._runtime_comm_fd, name, create=create) as fd:
            yield fd

    @contextmanager
    def _child_comm_zone(self, universal_id, name, *, create=False):
        with child_directory(self._runtime_comm_root_fd, universal_id, create=create) as agent_fd:
            with child_directory(agent_fd, name, create=create) as fd:
                yield fd

    @staticmethod
    def _regular_marker_exists(directory_fd, name):
        try:
            fd = open_beneath(directory_fd, name, os.O_PATH | os.O_NOFOLLOW)
        except FileNotFoundError:
            return False
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(f"Unsafe control marker: {name}")
            return True
        finally:
            os.close(fd)

    @staticmethod
    def _regular_entry_identity(directory_fd, name):
        fd = open_beneath(directory_fd, name, os.O_PATH | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(f"Unsafe channel entry: {name}")
            return info.st_dev, info.st_ino
        finally:
            os.close(fd)

    @classmethod
    def _unlink_received_entry(cls, directory_fd, name, identity):
        try:
            if cls._regular_entry_identity(directory_fd, name) == identity:
                os.unlink(name, dir_fd=directory_fd)
                return True
        except FileNotFoundError:
            pass
        return False

    def directive_watcher(self):
        """
        Periodically checks if this agent's agent_tree.json exists or was modified.
        If missing or updated, sends a request to Matrix (or parent) to re-delegate it.
        """
        while self.running:
            try:
                with self._own_comm_zone("directive", create=True) as directive_fd:
                    try:
                        fd = open_beneath(directive_fd, "agent_tree.json", os.O_PATH | os.O_NOFOLLOW)
                    except FileNotFoundError:
                        self.log("[TREE-WATCH] agent_tree.json missing — requesting from parent.")
                        self.request_agent_tree()
                    else:
                        try:
                            info = os.fstat(fd)
                            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                                raise ValueError("Unsafe directive file")
                            current_mtime = info.st_mtime
                        finally:
                            os.close(fd)
                        if current_mtime != self.last_tree_mtime:
                            if self.debug.is_enabled():
                                self.log("[TREE-WATCH] Detected update to agent_tree.json")
                            self.last_tree_mtime = current_mtime

            except Exception as e:
                self.log("[TREE-WATCH][ERROR]", error=e)

            interruptible_sleep(self, 10)

    def request_agent_tree(self):
        """
        Sends a request to Matrix or the parent to receive the agent's tree slice.
        """
        try:
            payload = {
                "handler": "cmd_deliver_agent_tree_to_child",
                "timestamp": time.time(),
                "content": {
                    "universal_id": self.command_line_args.get("universal_id")
                }
                #"sig": sign_packet(
            }

            target = self.get_matrix_universal_id()

            pk1 = self.get_delivery_packet("standard.command.packet")
            pk1.set_data(payload)
            self.pass_packet(pk1, target, "incoming")
            self.log(f"[TREE-REQUEST] Tree request sent to {target}.")

        except Exception as e:
            self.log("[TREE-REQUEST][ERROR]", error=e)

    def enforce_singleton(self):
        self.log("[ENFORCE] singleton loop starting...")
        try:
            while self.running:
                try:
                    job_label = DuplicateProcessCheck.get_self_job_label()
                    if DuplicateProcessCheck.check_all_duplicate_risks(job_label=job_label, check_path=False):
                        self.running = False
                        self.log(
                            f"[ENFORCE] {self.command_line_args['universal_id']} detected duplicate — standing down.")
                    else:
                        if self.debug.is_enabled():
                            self.log(f"[ENFORCE] {self.command_line_args['universal_id']} is primary for job {job_label}.")

                    with self._own_comm_zone("incoming") as incoming_fd:
                        if self._regular_marker_exists(incoming_fd, "die"):
                            self.running = False
                            self.log(f"[ENFORCE] die.cookie ingested — going down easy...")
                        if self.running and self._regular_marker_exists(incoming_fd, "punji"):
                            self.running = False
                            self.log(f"[ENFORCE] hit punji — exiting...")

                except Exception as inner:
                    self.log(f"[ENFORCE][ERROR] loop iteration crashed: {inner}", error=inner)

                interruptible_sleep(self, 1.5)

        except Exception as outer:
            self.log(f"[ENFORCE][FATAL] thread crashed: {outer}", error=outer)
        finally:
            self.log("[ENFORCE] loop exited, DONE")

        self.shutdown_now("die.cookie")

    def shutdown_now(self, reason="normal"):
        self.log(f"[SHUTDOWN] agent terminating ({reason})")
        try:
            time.sleep(0.5)
        finally:
            os._exit(0)

    def monitor_threads(self):
        while self.running:
            # Only monitor if worker_thread exists
            if hasattr(self, "worker_thread") and self.worker_thread and not self.worker_thread.is_alive():
                self.log("[WATCHDOG] worker() thread has crashed. Logging beacon death.")
                self.emit_dead_poke("worker", "Worker thread crashed unexpectedly.")
                self.running = False
                os._exit(1)
            interruptible_sleep(self, 3)

    def resolve_factory_injections(self):
        self.log("Starting factory injection from 'factories' block only.")

        config = self.tree_node.get("config", {})
        factories = config.get("factories", {})

        if self.debug.is_enabled():
            self.log(f"Found factories: {list(factories.keys())}")

        for dotted_path, factory_config in factories.items():
            if not isinstance(dotted_path, str) or "." not in dotted_path:
                self.log(f"Invalid factory path: {dotted_path}")
                continue

            try:
                full_module_path = f"agent.{self.command_line_args['agent_name']}.factory.{dotted_path}"
                self.log(f"Attempting: {full_module_path}")
                mod = __import__(full_module_path, fromlist=["attach"])
                mod.attach(self, factory_config)
                self.log(f"Loaded: {full_module_path}")
            except Exception as e:
                self.log(f"{dotted_path} → {e}", error=e, block="main-try")

    def is_worker_overridden(self):
        return self.__class__.worker != BootAgent.worker

    def boot(self):
        """Starts the agent's main operational threads.

       This is the primary entry point to activate the agent after it has been
       initialized. It sets the agent's status to 'running' and launches all
       essential background threads for heartbeat, singleton enforcement,
       inter-agent communication, and the main worker process.
       """
        try:
            self.pre_boot()
            self.running = True
            self.thread_registry["worker"]["active"] = self.is_worker_overridden()
            self.worker_thread = threading.Thread(target=self._throttled_worker_wrapper, name="worker", daemon=False)
            self.worker_thread.start()
            threading.Thread(target=self.enforce_singleton, name="enforce_singleton", daemon=True).start()
            self.thread_registry["enforce_singleton"]["active"] = True
            threading.Thread(target=self.spawn_manager, name="spawn_manager", daemon=True).start()
            self.thread_registry["spawn_manager"]["active"] = True
            threading.Thread(target=self.directive_watcher, name="directive_watcher", daemon=True).start()
            self.thread_registry["directive_watcher"] = {"active": True, "timeout": 30}
            threading.Thread(target=self.packet_listener, name="packet_listener", daemon=True).start()
            self.thread_registry["packet_listener"]["active"] = True
            self.start_dynamic_throttle()
            self.post_boot()
            self._publish_ready_marker()
            ready_fd = os.environ.pop("MATRIX_BOOT_READY_FD", None)
            if ready_fd is not None:
                descriptor = int(ready_fd)
                try:
                    os.write(descriptor, b"1")
                except OSError:
                    # The supervising boot process disappeared; do not leave
                    # an unacknowledged agent running with partial startup.
                    self.running = False
                    os._exit(1)
                finally:
                    os.close(descriptor)
            self.monitor_threads()

            #clear you're own punji file
            punji_file = os.path.join(self.path_resolution['comm_path'], self.command_line_args['universal_id'], 'incoming', 'punji')
            try:
                with self._own_comm_zone("incoming") as incoming_fd:
                    if self._regular_marker_exists(incoming_fd, "punji"):
                        os.unlink("punji", dir_fd=incoming_fd)
                        self.log(f"[BOOT] Cleared punji: {punji_file}")
                    else:
                        self.log(f"[BOOT] No punji file to remove at: {punji_file}")
            except Exception as e:
                self.log(f"[BOOT] Failed to remove punji: {punji_file}", error=e)

        except Exception as e:
            self.running = False
            ready_fd = os.environ.pop("MATRIX_BOOT_READY_FD", None)
            if ready_fd is not None:
                try:
                    os.close(int(ready_fd))
                except (OSError, ValueError):
                    pass
            self.log(error=e, block="main-try")

    def _publish_ready_marker(self):
        """Publish process-bound readiness only after post_boot succeeds."""
        if not self.running:
            raise RuntimeError("Agent stopped before readiness")
        sha = self._source_sha256
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError("Missing or invalid authenticated source hash")
        pid = os.getpid()
        started = psutil.Process(pid).create_time()
        marker = {"universal_id": self.command_line_args["universal_id"],
                  "pid": pid, "process_started_at": started, "source_sha256": sha}
        with runtime_directory(self.path_resolution["install_path"], self.command_line_args["universe"],
                               self.path_resolution["reboot_uuid"], "pod",
                               child=self.command_line_args["install_name"]) as pod_fd:
            write_file_at(pod_fd, "ready.json", json.dumps(marker).encode("utf-8"), mode=0o600, durable=True)

    """The main operational loop for the agent, intended to be overridden.
    This method is called repeatedly by the _throttled_worker_wrapper.
    Developers should override this method in their own agent classes to
    define the agent's primary logic and tasks. The base implementation
    simply logs a message and sleeps.

    Args:
        config (dict, optional): A dictionary containing the agent's
            most recent configuration, loaded dynamically from the
            /config directory. Defaults to None.
        identity (IdentityObject, optional): An object containing the
            verified identity of the sender if the worker is triggered
            by a packet. Defaults to None.
    """

    def worker(self, config=None, identity=None):
        pass

    def pre_boot(self):
        """A one-time setup hook called before the main threads start.
        This method is intended to be overridden by child agent classes.
        It runs once during the boot() sequence, after initialization but
        before the heartbeat, worker, or listener threads are launched. It is
        ideal for initial health checks or setup that doesn't require threads.
        """
        self.log("[BOOT] Default pre_boot (override me if needed)")

    def post_boot(self):
        """A one-time setup hook called after the main threads have started.
        This method is intended to be overridden by child agent classes.
        It runs once at the end of the boot() sequence after all core
        background threads are active. It is ideal for tasks that should
        run once the agent is fully operational.
        """
        self.log("[BOOT] Default post_boot (override me if needed)")

    def packet_listener(self):
        """Monitors the incoming directory for new command packets.
        This method is the core of inter-agent communication. Running in a
        continuous loop, it watches the agent's `/incoming` directory for new
        `.json` files. When a file appears, it uses a ReceptionAgent to
        securely decrypt and validate the packet. It then dynamically calls the
        appropriate handler method within the agent to process the command.
        After processing, the packet file is deleted.
        """
        self.log("Monitoring incoming packets...")
        with self._own_comm_zone("incoming", create=True) as incoming_fd:
            self._packet_listener_anchored(incoming_fd)

    def _packet_listener_anchored(self, incoming_fd):
        #TOP TRY
        try:

            football = self.get_football(type=self.FootballType.CATCH)
            ra = self.get_reception_agent("file.json_file", new=True, football=football)
            ra.set_location({"path": self.path_resolution["comm_path"]}) \
                .set_address([self.command_line_args["universal_id"]]) \
                .set_drop_zone({"drop": "incoming"}) \
                .set_directory_fd(incoming_fd)

        except Exception as e:
            self.log(error=e, block="top_try")
            self.running = False
            return

        try:
            with closing(PacketWakeup(incoming_fd)) as wake:
                self.log(f"Packet listener ready ({wake.backend})")
                self._receive_inbox(incoming_fd, ra, wake)
        finally:
            ra.close()

    def _receive_inbox(self, incoming_fd, ra, wake):
        next_tick = 0.0
        while self.running:
            try:
                self._emit_beacon_packet_listener()
                # Scan once at startup and on every wake, including the safety tick.
                for fname in os.listdir(incoming_fd):
                    #dynamic config packet
                    try:
                        if not fname.startswith("pk_") or not fname.endswith(".json"):
                            continue
                        identity_at_read = self._regular_entry_identity(incoming_fd, fname)

                        pk = self.get_delivery_packet("standard.command.packet", new=True)
                        pk2 = self.get_delivery_packet("standard.general.json.packet", new=True)
                        pk.set_packet(pk2)

                        packet = ra.set_identifier(fname) \
                                   .set_packet(pk) \
                                   .receive()

                        try:
                            self._unlink_received_entry(incoming_fd, fname, identity_at_read)
                        except Exception as e:
                            pass

                        try:
                            identity=ra.get_identity()
                        except Exception as e:
                            identity=None

                        try:
                            pk = packet.get_packet()
                        except Exception as e:
                            self.log(f"Failed to process {fname} :{pk}", error=e, block="dynamic_config_packet")
                            pk={}

                        if ra.get_error_success() or packet is None:
                            pk={}
                            self.log(f"Failed to receive data from reception agent or error: {ra.get_error_success_msg()}.")

                        if self.debug.is_enabled():
                            self.log(f"processing packet: {fname}")

                        handler = pk.get("handler")
                        if not handler:
                            self.log(f"[UNIFIED][SKIP] No 'call' in: {fname} packet: {pk}")
                            continue

                        handler_name = pk.get("handler")
                        content = pk.get("content", {})

                        # 1. Check if the class has a direct method with this name
                        handler_fn = getattr(self, handler_name, None)
                        #factory handler check

                        if not handler_name.startswith("cmd_"):
                            self.log(f"[INVALID HANDLER NAME]: {handler_name}")
                            continue

                        if callable(handler_fn):
                            try:
                                handler_fn(content, pk, identity)
                                if self.debug.is_enabled():
                                    self.log(f"[UNIFIED] ✅ Executed handler: {handler_name}")
                                continue
                            except Exception as e:
                                self.log(f"[UNIFIED][ERROR] Handler '{handler_name}' failed: {e}")

                    except Exception as e:
                        self.log(f"Failed to process {fname}", error=e)
                        continue

            except Exception as loop_error:
                self.log("Error in loop", error=loop_error, block="main_try")

            # Preserve maintenance cadence even under continuous packet traffic.
            if time.monotonic() >= next_tick:
                try:
                    handler_fn = getattr(self, "packet_listener_post", None)
                    if callable(handler_fn):
                        handler_fn()
                except Exception as e:
                    self.log(error=e, block="packet_listener_post")
                next_tick = time.monotonic() + INBOX_TICK

            wake.wait(self, next_tick)

    def save_directive(self, path: dict, node_tree :dict, football:Football):
        """
        Encrypt and deliver the directive tree using a structured path dictionary.

        path: {
            "path": base communication path (e.g., /comm/data),
            "address": universal_id (e.g., agent ID),
            "drop": drop zone (e.g., 'directive'),
            "name": filename (e.g., 'agent_tree_master.json')
        }
        """
        ra = None
        try:

            pk1 = self.get_delivery_packet("standard.tree.packet", new=True)
            pk1.set_data(node_tree)
            ra = self.get_delivery_agent("file.json_file", new=True, football=football)
            ra.set_location({"path": path["path"]})
            if os.path.normpath(path["path"]) == os.path.normpath(self.path_resolution["comm_path"]):
                ra.set_location_fd(self._runtime_comm_root_fd)
            ra.set_identifier(path['name']) \
                .set_metadata({"atomic": True}) \
                .set_address([path["address"]]) \
                .set_drop_zone({"drop": path["drop"]}) \
                .set_packet(pk1) \
                .deliver()

            if ra.get_error_success():
                self.log(f"[BOOT][DUMP-TREE-DELIVERY-ERROR] {ra.get_error_success_msg()}")
                return False

            if self.encryption_enabled:
                if self.debug.is_enabled():
                    self.log(f"[SAVE] ✅ Encrypted directive delivered to {path['address']}/{path['drop']}/{path['name']}")
            else:
                if self.debug.is_enabled():
                    self.log(f"[SAVE] ✅ Directive delivered to {path['address']}/{path['drop']}/{path['name']}")

            return True

        except Exception as e:
            self.log(f"[BOOT][DUMP-TREE-DELIVERY-ERROR] ❌", error=e, block="main_try")
            return False
        finally:
            close = getattr(ra, "close", None)
            if callable(close):
                close()

    def load_directive(self, path :dict, football:Football, *, directory_fd=None):
        receiver = None
        zone_context = None
        zone_entered = False
        try:

            if ENCRYPTION_CONFIG.is_enabled():
                football.set_allowed_sender_ids([self.get_matrix_universal_id()])

            pk1 = self.get_delivery_packet("standard.tree.packet", new=True)

            receiver = self.get_reception_agent("file.json_file", football=football)
            receiver.set_location({"path": path["path"]})
            address = path.get("address")
            if (directory_fd is None and hasattr(self, "_runtime_comm_fd") and
                    os.path.normpath(path["path"]) == os.path.normpath(self.path_resolution["comm_path"]) and
                    address in (self.command_line_args["universal_id"], [self.command_line_args["universal_id"]])):
                zone_context = self._own_comm_zone(path["drop"])
                directory_fd = zone_context.__enter__()
                zone_entered = True
            receiver.set_identifier(path["name"]) \
                .set_address(path["address"]) \
                .set_packet(pk1) \
                .set_drop_zone({"drop": path["drop"]})
            if directory_fd is not None:
                receiver.set_directory_fd(directory_fd)
            packet = receiver.receive()

            if packet is None:
                raise ValueError("Failed to receive data from reception agent.")

            data=packet.get_packet()

            return TreeParser.load_tree_direct(data)

        except Exception as e:
            self.log(f"[BOOT][DUMP-TREE-DELIVERY-ERROR] ❌", error=e, block="main_try")
            return TreeParser.load_tree_direct({})
        finally:
            close = getattr(receiver, "close", None)
            if callable(close):
                close()
            if zone_entered:
                zone_context.__exit__(None, None, None)


    def _throttled_worker_wrapper(self):
        """A wrapper that manages the execution of the main worker() method.

        This wrapper provides two key features:
        1.  Dynamic Throttling: It monitors the system's load average and
            introduces a delay between worker() loop executions if the load
            is too high, preventing the swarm from overloading the host system.
        2.  Real-Time Configuration: It monitors the agent's /config directory
            for new .json files. If a new config file is dropped, it is
            securely loaded and passed into the next execution of the worker()
            method, allowing for on-the-fly configuration changes.
        """
        self.log("Throttled worker wrapper engaged.")
        with self._own_comm_zone("config", create=True) as config_fd:
            self._throttled_worker_anchored(config_fd)

    def _throttled_worker_anchored(self, config_fd):
        config_path = os.path.join(self.path_resolution["comm_path_resolved"], "config")
        fpath=None
        one_at_a_time = getattr(self, "one_config_per_cycle", False)
        last_dir_mtime = None if one_at_a_time else os.fstat(config_fd).st_mtime_ns
        last_worker_cycle_execution = 0
        try:

            football = self.get_football( type = self.FootballType.CATCH)
            ra = self.get_reception_agent("file.json_file", new=True, football=football)
            ra.set_location({"path": self.path_resolution["comm_path"]}) \
                .set_address([self.command_line_args["universal_id"]]) \
                .set_drop_zone({"drop": "config"}) \
                .set_directory_fd(config_fd)

        except Exception as e:
            self.log(f"Failed to process", error=e, block="main_try")
            return

        # Optional pre-hook (called ONCE before loop)
        if hasattr(self, "worker_pre"):
            try:
                self.worker_pre()
                self.resolve_factory_injections()
            except Exception as e:
                self.log(error=e)

        while self.running:

            try:
                # Wake periodically so shutdown cannot strand this non-daemon
                # thread after the throttle producer has stopped.
                try:
                    self.throttle_queue.get(timeout=0.5)
                except queue.Empty:
                    continue

                config={}
                identity = None
                _config = {} #temp config

                try:

                    # Snapshot-style agents keep the last config. Request/reply
                    # workers leave subsequent packets queued for the next cycle.
                    current_dir_mtime = os.fstat(config_fd).st_mtime_ns
                    if current_dir_mtime != last_dir_mtime:
                        last_dir_mtime = current_dir_mtime

                        for fname in os.listdir(config_fd):

                            if not fname.endswith(".json"):
                                continue
                            identity_at_read = self._regular_entry_identity(config_fd, fname)

                            #get json packet
                            pk1 = self.get_delivery_packet("standard.general.json.packet", new=True)

                            packet = ra.set_identifier(fname) \
                                .set_packet(pk1) \
                                .receive()

                            fpath = os.path.join(config_path, fname)  # get the file's path

                            if ra.get_error_success() or packet is None:
                                self.log("Could not receive worker configuration.", level="WARN")
                                continue
                            _config = packet.get_packet()

                            if self.debug.is_enabled():
                                self.log(f"config: path: {fpath}")

                            self._unlink_received_entry(config_fd, fname, identity_at_read)

                            if isinstance(_config, dict):
                                config = _config.copy()
                                identity = ra.get_identity()
                                if one_at_a_time:
                                    last_dir_mtime = None
                                    break

                except Exception as e:
                    self.log("Could not process worker configuration.", error=e)

                #AVOID SPAMMING LOGS
                now = time.time()
                if (last_worker_cycle_execution + 30) < now:
                    last_worker_cycle_execution = now
                    if self.debug.is_enabled():
                        self.log(f"Executing worker cycle...")

                #REMEMBER THIS ISN'T ENTERED LIKE PACKET_LISTENER
                #THERE MAY BE A LARGE TIMEOUT IN WORKER
                if not self.running:
                    break
                self.worker(config, identity)

            except Exception as e:
                self.log(error=e, block="main_try")

            interruptible_sleep(self, 1)

        ra.close()

        # Optional post-hook (called ONCE after loop exits)
        if hasattr(self, "worker_post"):
            try:
                self.worker_post()
            except Exception as e:
                self.log(error=e)


    #used to verify and map threads to verify consciousness
    def check_for_thread_poke(self, thread_token="packet_listener", timeout=None, sleep_for=None, emit_to_file_interval=10):
        """
        Returns an emit() function that writes a heartbeat file no more often than
        emit_to_file_interval seconds. File name encodes timeout/sleep info.
        """
        wake_due = int(time.time() + sleep_for) if sleep_for else 0
        timeout_val = timeout if timeout else 0
        sleep_val = sleep_for if sleep_for else 0
        last_emit = [0]  # closure storage

        def emit():
            now = time.time()
            if now - last_emit[0] < emit_to_file_interval:
                # too soon since last write, skip
                return

            filename = f"poke.{thread_token}.{timeout_val}.{sleep_val}.{wake_due}"
            with self._own_comm_zone("hello.moto", create=True) as poke_fd:
                write_file_at(poke_fd, filename, b"")

            last_emit[0] = now
            if self.debug.is_enabled():
                print(f"[BEACON] {thread_token} emitted as {filename} at {now}")

        return emit

    def emit_dead_poke(self, thread_name, error_msg):
        with self._own_comm_zone("hello.moto", create=True) as poke_fd:
            data = {
                "status": "dead",
                "last_seen": time.time(),
                "error": error_msg
            }
            write_file_at(poke_fd, f"poke.{thread_name}", json.dumps(data, indent=2).encode("utf-8"))

    def get_load(self):
        if hasattr(os, "getloadavg"):
            return os.getloadavg()[0]
        else:
            # Windows: fallback (always return 0 or use psutil.cpu_percent())
            try:
                import psutil
                # Return normalized value, e.g., %CPU / 100
                return psutil.cpu_percent() / 100.0
            except ImportError:
                return 0  # Safe default

    def start_dynamic_throttle(self, min_delay=2, max_delay=10, max_load=2.0):
        def dynamic_throttle_loop():
            last_throttle_cycle_execution = False
            greatest_load = 0
            while self.running:
                try:
                    load_avg = self.get_load()
                    scale = min(1.0, (load_avg - max_load) / max_load) if load_avg > max_load else 0
                    delay = int(min_delay + scale * (max_delay - min_delay))

                    if scale > 0:
                        if not last_throttle_cycle_execution:
                            last_throttle_cycle_execution = True
                            if self.debug.is_enabled():
                                self.log(f"[THROTTLE_STARTED] Load: {load_avg:.2f} → delay: {delay}s")
                        if load_avg > greatest_load:
                            greatest_load = load_avg
                    else:
                        if last_throttle_cycle_execution:
                            last_throttle_cycle_execution = False
                            if self.debug.is_enabled():
                                self.log(f"[THROTTLE_ENDED] Highest Load: {greatest_load:.2f}")
                            greatest_load = 0

                    # Signal the worker thread to proceed.
                    try:
                        self.throttle_queue.put_nowait(True)
                    except queue.Full:
                        # Queue is already full, meaning worker hasn't processed the last signal.
                        # Do nothing and let the queue act as a buffer of size 1.
                        pass

                    interruptible_sleep(self, delay)
                except Exception as e:
                    self.log(error=e)
                    interruptible_sleep(self, min_delay)

        threading.Thread(target=dynamic_throttle_loop, daemon=True).start()

    def get_nodes_by_role_with_priority(self, role, scope='any'):
        nodes = self.get_nodes_by_role(role, scope=scope)
        prioritized = []

        for node in nodes:
            config = node.get('config', {})
            role_priority_map = config.get('priority', {})
            priority = role_priority_map.get(role, role_priority_map.get('default', 1))  # default = 1

            prioritized.append((priority, node))

        prioritized.sort(key=lambda x: x[0])  # lower = higher priority
        return [n for _, n in prioritized]


    def _resolve_scope(self, scope: str):
        """
        Normalize scope string into a depth_limit.
        Returns None for unlimited depth (whole swarm).
        """
        if not scope or scope in ("any", "child(0)"):
            return None  # full swarm
        if scope.startswith("child("):
            try:
                return int(scope.split("(")[1].split(")")[0])
            except Exception:
                return 1
        if scope == "child":
            return 1
        return None

    def get_nodes_by_role(self, role: str, return_count: int = 0):
        """
        Finds agents in the swarm based on advertised roles.
        Expects 'role' to be a string or comma-separated list.
        Returns a list of ServiceEndpoint objects.
        """
        try:
            role_patterns = [r.strip().lower() for r in role.split(",") if r.strip()]
            if not role_patterns:
                return []

            nodes = self.get_cached_service_managers()
            endpoints = []

            for node in nodes:
                uid = node.get("universal_id")
                for svc in node.get("config", {}).get("service-manager", []):
                    for role_entry in svc.get("role", []):  # already a list
                        role_entry = role_entry.strip()
                        if "@" in role_entry:
                            role_name, handler = [x.strip() for x in role_entry.split("@", 1)]
                        else:
                            role_name, handler = role_entry.strip(), None

                        for pattern in role_patterns:
                            if fnmatch.fnmatch(role_name.lower(), pattern):
                                ep = ServiceEndpoint({
                                    "role": role_name,
                                    "handler": handler,
                                    "universal_id": uid,
                                })
                                if ep.is_clear():
                                    endpoints.append(ep)
                                break  # one match is enough per entry

                if return_count > 0 and len(endpoints) >= return_count:
                    break

            return endpoints if return_count <= 0 else endpoints[:return_count]

        except Exception as e:
            self.log(f"[INTEL][ERROR] get_nodes_by_role failed: {e}")
            return []

    def get_nodes_by_subscription(self, topic: str, scope: str = "any", return_count: int = 0):
        """Finds nodes with services subscribed to a specific topic.

        This function queries the agent's cached data to find and return a
        list of nodes that have a service subscribed to a specific topic. It
        iterates through all cached service manager configurations and checks
        their subscriptions, ensuring each matching node is returned only once.

        Note:
            The 'scope' parameter is parsed but not currently used to filter
            the nodes. The search is always performed across all cached nodes.

        Args:
            topic (str): The subscription topic to search for, e.g.,
                "system.health.report".
            scope (str): Defines the intended search scope.
                Defaults to "child".
            return_count (int): The maximum number of matching nodes to return.
                If 0 or less, all matches are returned. Defaults to 0.

        Returns:
            list: A list of node objects that match the subscription topic.
            Returns an empty list if no nodes are found or if an error
            occurs during execution.
        """
        try:
            topic = topic.strip()
            if not topic:
                return []

            # Determine the depth limit from scope
            depth_limit = None
            if scope.startswith("child("):
                try:
                    depth_limit = int(scope.split("(")[1].split(")")[0])
                except:
                    depth_limit = 1
            elif scope == "child":
                depth_limit = 1
            elif scope in ("any", "child(0)"):
                depth_limit = None  # no limit
            else:
                depth_limit = 1

            # BFS to honor depth_limit
            nodes = self.get_cached_service_managers()
            uid_to_node = {n.get("universal_id"): n for n in nodes}

            # Start from this agent's node
            start_uid = self.command_line_args.get("universal_id")
            seen_uids = set()
            matches = []
            queue = [(start_uid, 0)]  # (uid, current_depth)

            while queue:
                uid, cur_depth = queue.pop(0)
                if uid in seen_uids:
                    continue
                seen_uids.add(uid)
                node = uid_to_node.get(uid)
                if not node:
                    continue

                # Check for subscription at this node
                for svc in node.get("config", {}).get("service-manager", []):
                    subscriptions = svc.get("subscribe", [])
                    if isinstance(subscriptions, str):
                        subscriptions = [subscriptions]
                    for sub in subscriptions:
                        if sub.strip() == topic:
                            matches.append(node)
                            break  # Only one match per node

                # Queue children if within depth_limit
                if depth_limit is None or cur_depth < depth_limit:
                    for child in node.get("children", []):
                        cuid = child.get("universal_id")
                        if cuid and cuid not in seen_uids:
                            queue.append((cuid, cur_depth + 1))

                if return_count > 0 and len(matches) >= return_count:
                    break

            return matches if return_count <= 0 else matches[:return_count]

        except Exception as e:
            self.log(f"[INTEL][ERROR] get_nodes_by_subscription failed: {e}")
            return []

    def get_cached_service_managers(self):
        cached = getattr(self, "_service_manager_services", None)
        if cached:
            return cached

        # Matrix already owns the authoritative master tree in memory.  During
        # sealed-stream boots its delegated agent_tree.json may not have been
        # consumed by spawn_manager yet, so waiting on that file leaves service
        # discovery empty even though the swarm and its WSS relay are healthy.
        # Prime the same minimal catalog directly from the loaded master tree.
        master = getattr(self, "_agent_tree_master", None)
        if master is not None and hasattr(master, "get_minimal_services_tree"):
            try:
                cached = master.get_minimal_services_tree(
                    self.get_matrix_universal_id()
                )
                self._service_manager_services = cached
                if cached:
                    self.log(
                        f"[INTEL] Service catalog primed from master tree "
                        f"({len(cached)} endpoints)."
                    )
                return cached
            except Exception as e:
                self.log(
                    "[INTEL][ERROR] Failed to prime service catalog from "
                    "master tree",
                    error=e,
                )

        return []

    #orginizes level one children by role
    def track_direct_subordinates(self):
        for child in self.tree_node.get("children", []):
            role = child.get("config", {}).get("role")
            uid = child.get("universal_id")
            if role and uid:
                self.subordinates[role] = uid
        self.log(f"[INTEL] Subordinate registry: {self.subordinates}")



    def spawn_manager(self):

        time_delta_timeout = 60

        last_tree_mtime = 0
        tree = None  # Initial tree holder

        tree_path = {
            "path": self.path_resolution["comm_path"],
            "address": self.command_line_args["universal_id"],
            "drop": "directive",
            "name": "agent_tree.json"
        }

        emit_beacon = self.check_for_thread_poke("spawn_manager", timeout=60)

        retry_ids = None
        while self.running:
            deferred = set()
            try:

                emit_beacon()

                if self.debug.is_enabled():
                    print(f"[SPAWN] Checking for delegated children of {self.command_line_args['universal_id']}")

                with self._own_comm_zone("directive", create=True) as directive_fd:
                    try:
                        fd = open_beneath(directive_fd, "agent_tree.json", os.O_PATH | os.O_NOFOLLOW)
                    except FileNotFoundError:
                        interruptible_sleep(self, 5)
                        continue
                    try:
                        info = os.fstat(fd)
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                            raise ValueError("Unsafe agent directive")
                        mtime = info.st_mtime_ns
                        directive_identity = (info.st_dev, info.st_ino)
                    finally:
                        os.close(fd)
                    if mtime != last_tree_mtime:
                        football = self.get_football(type=self.FootballType.CATCH)
                        tp = self.load_directive(tree_path, football=football, directory_fd=directive_fd)

                        if not tp or not hasattr(tp, "root") or not isinstance(tp.root, dict):
                            self.log("[SPAWN] Corrupt or invalid tree — deleting and re-requesting.")
                            self._unlink_received_entry(directive_fd, "agent_tree.json", directive_identity)
                            continue

                        # Publish the catalog before waking first-time log requests.
                        self._service_manager_services = getattr(tp, "_service_manager_services", [])
                        self.is_agent_tree_loaded = True
                        self._service_catalog_ready.set()
                        tree = tp.root
                        last_tree_mtime = mtime
                        if self.debug.is_enabled():
                            self.log(f"[SPAWN] Tree updated from disk.")

                if not tree:
                    print(f"[SPAWN][ERROR] Could not load tree for {self.command_line_args['universal_id']}")
                    interruptible_sleep(self, 3)
                    continue

                for child_id in tp.get_first_level_child_ids(self.command_line_args["universal_id"]):

                    node = tp.nodes.get(child_id)
                    if not node:
                        self.log(f"[SPAWN] Could not find node for {child_id}")
                        interruptible_sleep(self, 3)
                        continue

                    if retry_ids is not None and node.get("universal_id") not in retry_ids:
                        continue

                    # Skip deleted nodes
                    if node.get('lifecycle_status',{}).get("locked", False):
                        if self.debug.is_enabled():
                            self.log(f"[SPAWN-BLOCKED] {node.get('universal_id')} is marked deleted.")
                        interruptible_sleep(self, 3)
                        continue

                    # Skip if die token exists
                    try:
                        with self._child_comm_zone(node.get("universal_id"), "incoming") as incoming_fd:
                            die_exists = self._regular_marker_exists(incoming_fd, "die")
                    except FileNotFoundError:
                        die_exists = False
                    if die_exists:
                        self.log(f"[SPAWN-BLOCKED] {node.get('universal_id')} has die file.")
                        interruptible_sleep(self, 3)
                        continue

                    #Go time
                    if self.clear_to_spawn(self.command_line_args.get("universe"), node.get("universal_id")):

                        #check to see if this agent is a cronjob
                        #This block first checks the node for a tag 'is_cron_job'
                        #if it contains that tag, it checks to see if a mission.complete file is in the hello.moto dir
                        #if the file doesn't exist it exits the block and spawns the agent
                        #if the file does exist it gets the interval from the node in secs or defaults 3600(6 min), and then
                        #checks the mtime of the file and calculates if the cron_interval_sec has elapsed since the files creation
                        #if it has the time has elapsed it removes the file and spawns the agent
                        #if not, it goes directly to jail; no pass go.
                        #once the agent carries out it's mission it drops the mission.complete file and the process goes, and continues forever, and ever, and ever.
                        is_cron_job_and_time_to_awake=False
                        if node.get("is_cron_job", False):
                            try:
                                with self._child_comm_zone(node.get("universal_id"), "hello.moto") as hello_fd:
                                    if self._regular_marker_exists(hello_fd, "mission.complete"):
                                        identity = self._regular_entry_identity(hello_fd, "mission.complete")
                                        info = os.stat("mission.complete", dir_fd=hello_fd, follow_symlinks=False)
                                        interval = node.get("cron_interval_sec", 3600)
                                        if (time.time() - info.st_mtime) >= interval:
                                            self.log(f"[CRON] Interval met for {node.get('universal_id')}. Removing completion marker.")
                                            if not self._unlink_received_entry(hello_fd, "mission.complete", identity):
                                                is_cron_job_and_time_to_awake = True
                                        else:
                                            is_cron_job_and_time_to_awake=True
                            except FileNotFoundError:
                                pass

                        #if not a cronjob, enter; if is a cronjob and it's time to awake from slumber then
                        if not is_cron_job_and_time_to_awake:
                            # Call spawn function
                            self.spawn_agent_direct(
                                universe=self.command_line_args.get("universe"),
                                spawner=self.command_line_args["universal_id"],
                                universal_id=node.get("universal_id"),
                                agent_name=node.get("name"),
                                tree_node=node,
                                keychain=self.ring_keychain(node),
                                deferred=deferred,
                            )

            except Exception as e:
                self.log(error=e, block="main_try")

            # Give only lock-contended children one early retry. Re-read the
            # directive and repeat all checks, without shortening the normal
            # heartbeat and shutdown grace period for other agents.
            if deferred and retry_ids is None:
                retry_ids = deferred
                self.log(f"[SPAWN] Lifecycle busy, retrying {len(deferred)} deferred start(s) in 1s.")
                interruptible_sleep(self, 1)
                continue
            if deferred:
                self.log(f"[SPAWN] Lifecycle still busy, {len(deferred)} start(s) deferred to next pass.",
                         level="WARNING")
            retry_ids = None
            interruptible_sleep(self, 15)

    def clear_to_spawn(self, universe, universal_id)->bool:

        # THIS WHOLE BLOCK IS WHAT CONTROLS REBOOTING BASED ON ANY POKE.* FILE DETECTED AS STALE
        clear_to_spawn = False

        try:

            # Skip if recent heartbeat is alive, all pokes are alive or sleeping
            try:
                with self._child_comm_zone(universal_id, "hello.moto") as hello_fd:
                    result = check_heartbeats(self.path_resolution['comm_path'], universal_id, directory_fd=hello_fd)
            except FileNotFoundError:
                result = {"meta": {"error_success": 1, "error": f"hello.moto missing for {universal_id}"}, "threads": {}}
            meta = result["meta"]
            threads = result["threads"]

            safe_to_continue=True
            if meta["error_success"]:
                self.log(f"[HEARTBEAT] {universal_id} failed: {meta['error']}")
            else:
                # log failed threads with deltas
                for t, s in threads.items():
                    if s["status"] == "failed":
                        self.log(f"[HEARTBEAT] {universal_id}:{t} failed delta={s['delta']}s (timeout={s['timeout']})")

                if all(s["status"] in ("alive", "sleeping") for s in threads.values()):
                    safe_to_continue = False  # healthy, no respawn


            if safe_to_continue:
                # defense, encase stray poke got inside hello.moto directory, which would initiate a phantom status, leading to stale poke file, leading to reboot
                try:
                    with self._child_comm_zone(universal_id, "hello.moto") as hello_fd:
                        for name in os.listdir(hello_fd):
                            if name.startswith("poke."):
                                identity = self._regular_entry_identity(hello_fd, name)
                                self._unlink_received_entry(hello_fd, name, identity)
                except FileNotFoundError:
                    pass

                # 1. Check the process list for agent with cmd line --job {universe=universe, defaults to ai}:{spawner=parent agent, obviously this agent}:{universal_id=agent getting spawned}:{agent_name=actual agent being spawned comm/<agent><agent>}
                #   for active propess in memroy
                matches = find_jobs_by_prefix(universe, universal_id, match_mode="exact")
                # job_prefix = f"{universe}:{universal_id}"
                # no matches - assumed no agent in memory
                if not matches:
                    try:
                        # make sure the punji file is deleted, because if not, and it exists next iteration then it will restart a take-down
                        with self._child_comm_zone(universal_id, "incoming") as incoming_fd:
                            if self._regular_marker_exists(incoming_fd, "punji"):
                                identity = self._regular_entry_identity(incoming_fd, "punji")
                                self._unlink_received_entry(incoming_fd, "punji", identity)
                    except FileNotFoundError:
                        pass
                    clear_to_spawn = True

                # 2. If the punji file exists that means singleton_enforcement didn't shut down the agent, it had 20secs(spawn_manager sleep interval * 1) to do so(bottom of this function interruptible_sleep(self, 20))
                else:
                    with self._child_comm_zone(universal_id, "incoming", create=True) as incoming_fd:
                        if not self._regular_marker_exists(incoming_fd, "punji"):
                            write_file_at(incoming_fd, "punji", b"ouch")
                            self.log(f"[BOOT][PUNJI] Dropped punji for {universal_id}")
                        else:
                            self.log(reeeeeeebeeeengaaaaa(matches))

        except Exception as e:
            self.log(error=e, block="main_try")

        return clear_to_spawn

    def ring_keychain(self, node:dict)->dict:

        try:
            if not isinstance(node, dict):
                return {}

            keychain={}
            keychain["priv"] = node.get("vault",{}).get("priv",{})
            keychain["pub"] = node.get("vault",{}).get("identity",{}).get('pub',{})
            keychain["swarm_key"] = self.swarm_key
            keychain['private_key'] = node.get("vault",{}).get("private_key")
            keychain["matrix_pub"] = self.matrix_pub
            # Ordinary agents verify Matrix with the public key but must not
            # receive any Matrix signing capability.
            keychain["matrix_priv"] = None
            keychain["encryption_enabled"]=int(self.encryption_enabled)
            keychain["security_box"] = self.security_box.copy()
            #Matrix is running, and currently spawning
            if node.get("universal_id") == self.get_matrix_universal_id():
                keychain["matrix_priv"] = self.matrix_priv
                keychain["private_key"] = self.private_key

            cfg = node.get("config", {})
            #these items will be returned to Matrix encase of her early demise
            #this block is basically only given to a sentinel, that's the only one that would need this
            #len of keychain["security_box"] is checked because multiple iterations will cause it
            #to be overridden
            if bool(cfg.get("matrix_secure_verified",0)):
                #self.log(f"{node}")
                uid=node.get('universal_id')
                self.log(f"[TRUST][{uid.upper()}] - matrix_secure_verified: TRUE → injecting real Matrix private key.")
                keychain["security_box"]["encryption_enabled"] = int(self.encryption_enabled)
                #if this agent is assigned matrix_secure_verified then it was assigned matrix's keys during assign_identity_to_all_nodes
                keychain["security_box"]["matrix_priv"] = keychain["matrix_priv"] = cfg["matrix_secure_store"]["matrix_priv"]
                keychain["security_box"]["matrix_pub"] = cfg["matrix_secure_store"]["matrix_pub"]
                keychain["security_box"]["matrix_key"] = cfg["matrix_secure_store"]["matrix_key"]
                #keychain["security_box"]["priv"] = self.secure_keys['priv'] in tree_node
                #keychain["security_box"]["pub"] = self.secure_keys['pub']   in tree_node
                #keychain["security_box"]["private_key"] = self.private_key   in tree_node
                keychain["security_box"]["swarm_key"] = self.swarm_key
                keychain["security_box"]["node"] = cfg["matrix_secure_store"]["matrix_node"]
                keychain["security_box"]["spawner"] = self.command_line_args["spawner"]

            return keychain

        except Exception as e:
            self.log(error=e, block="main_try")

        return {}

    def spawn_agent_direct(self, universe, spawner, universal_id, agent_name, tree_node, keychain=None, *, deferred=None):
        # Acquire before constructing CoreSpawner: construction and channel,
        # pod, and identity setup all write into the universe.
        try:
            if universe != self.command_line_args.get("universe"):
                raise RuntimeError("Spawn universe does not match the owning agent")
            expected = os.environ.get(GENERATION_ENV)
            fence = LifecycleFence(self.path_resolution["install_path"], universe)
            with fence.shared(expected):
                if fence.read_state()["boot_id"] != self.path_resolution["reboot_uuid"]:
                    raise RuntimeError("Agent boot does not match the active universe")
                return self._spawn_agent_direct_fenced(universe, spawner, universal_id, agent_name, tree_node, keychain)
        except LifecycleBusy:
            if deferred is not None:
                deferred.add(universal_id)
            else:
                self.log(f"[SPAWN] Lifecycle busy, deferred start of {universal_id}.")
            return None
        except Exception as exc:
            self.log(f"[SPAWN-ERROR] Lifecycle fence refused spawn of {universal_id}: {exc}")
            return None

    def _spawn_agent_direct_fenced(self, universe, spawner, universal_id, agent_name, tree_node, keychain=None):

        try:

            if tree_node.get('lifecycle_status',{}).get("locked", False):
                self.log(f"[SPAWN-ERROR] Attempted to spawn locked agent {universal_id}. Blocking.")
                return

            cp = CoreSpawner(
                self.command_line_args.get("universe"),
                self.path_resolution["install_path"],
                self.path_resolution["reboot_uuid"],
                python_site=self.path_resolution["python_site"],
                detected_python=self.path_resolution["python_exec"],
            )
            cp.set_matrix_universal_id(self.get_matrix_universal_id())
            cp.set_protect_memory(self.memory_protection)

            if keychain and len(keychain) > 0:
                cp.set_keys(keychain)

            comm_file_spec = []
            cp.ensure_comm_channel(universal_id, comm_file_spec, tree_node.get("filesystem", {}))
            new_uuid, pod_path = cp.create_runtime()

            cp.set_verbose(self.verbose)
            cp.set_debug(self.debug.is_enabled())
            cp.set_rug_pull(self.rug_pull)

            identity={"identity": tree_node.get("vault",{}).get("identity", {}), "sig": tree_node.get("vault",{}).get("sig", {})}
            with runtime_directory(cp.pm.base, cp.pm.universe, cp.pm.reboot_uuid,
                                   "comm", child=universal_id) as comm_fd:
                with child_directory(comm_fd, "codex", create=True) as codex_fd:
                    FileSystemBuilder().process_item_fd(codex_fd, {
                        "name": "signed_public_key.json", "type": "f",
                        "content": identity, "atomic": True,
                    })


            try:
                result = cp.spawn_agent(
                    universe=universe,
                    spawner=spawner,
                    universal_id=universal_id,
                    agent_name=agent_name,
                    spawn_uuid=new_uuid,
                    tree_node=tree_node,
                )

            except Exception as e:
                self.log(f"Failed to spawn agent {universal_id}.", error=e, level="CRITICAL",  block="agent_spawn")
                return None

            return result

        except Exception as e:

            self.log(error=e, block="main_try")

    def pass_packet(self, packet:BasePacket, target_uid:str, drop_zone:str="incoming"):
        """
        A high-level helper method to securely prepare and deliver a packet.

        This method encapsulates the entire delivery process: creating a Football,
        loading the target's identity, getting a DeliveryAgent, and delivering
        the packet.

        Args:
            packet (BasePacket): The packet object to be sent.
            target_uid (str): The universal_id of the recipient agent.
            drop_zone (str): The sub-directory to deliver to (e.g., "incoming").

        Returns:
            bool: True if delivery was successful, False otherwise.
        """
        da = None
        try:
            with self._child_comm_zone(target_uid, "codex") as codex_fd:
                fd = open_beneath(codex_fd, "signed_public_key.json", os.O_RDONLY | os.O_NONBLOCK)
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise ValueError("Unsafe target identity file")
                    with os.fdopen(fd, "r", encoding="utf-8") as file:
                        fd = -1
                        identity_vault = json.load(file)
                finally:
                    if fd >= 0:
                        os.close(fd)
            football = self.get_football(type=self.FootballType.PASS)
            if not football.load_identity_file(vault=identity_vault, universal_id=target_uid):
                self.log(f"[PASS-PACKET][FAIL] Invalid target identity for {target_uid}.", level="ERROR")
                return False
            da = self.get_delivery_agent("file.json_file", football=football, new=True)
            da.set_location({"path": self.path_resolution["comm_path"]})
            da.set_location_fd(self._runtime_comm_root_fd)
            da.set_address([target_uid]) \
                .set_drop_zone({"drop": drop_zone}) \
                .set_packet(packet) \
                .deliver()

            if da.get_error_success() != 0:
                self.log(f"[PASS-PACKET][FAIL] to {target_uid}: {da.get_error_success_msg()}", level="ERROR")
                return False
            else:
                if self.debug.is_enabled():
                    self.log(f"Packet passed to {target_uid} successfully.")

                return True
        except Exception as e:
            self.log(f"Failed during pass_packet to {target_uid}", error=e, level="ERROR")
            return False
        finally:
            close = getattr(da, "close", None)
            if callable(close):
                close()

    def catch_packet(self, filename, drop_zone="incoming"):
        """
        A high-level helper method to securely receive and decrypt a packet.

        This encapsulates the process of setting up a Football and ReceptionAgent
        to process a single file from a drop zone.

        Args:
            filename (str): The name of the packet file to be processed.
            drop_zone (str): The sub-directory the file is in (e.g., "incoming").

        Returns:
            dict: The decrypted packet content, or None on failure.
        """
        ra = None
        try:
            football = self.get_football(type=self.FootballType.CATCH)
            ra = self.get_reception_agent("file.json_file", new=True, football=football)

            packet_obj = self.get_delivery_packet("standard.command.packet")  # A generic packet to hold the data

            with self._own_comm_zone(drop_zone) as zone_fd:
                packet = ra.set_location({"path": self.path_resolution["comm_path"]}) \
                    .set_address([self.command_line_args["universal_id"]]) \
                    .set_drop_zone({"drop": drop_zone}) \
                    .set_directory_fd(zone_fd) \
                    .set_identifier(filename) \
                    .set_packet(packet_obj) \
                    .receive()

            if packet is None or ra.get_error_success() != 0:
                self.log(f"Failed to receive packet {filename}: {ra.get_error_success_msg()}", level="ERROR")
                return None

            return packet.get_packet()

        except Exception as e:
            self.log(f"Failed during catch_packet for {filename}", error=e, level="ERROR")
            return None
        finally:
            close = getattr(ra, "close", None)
            if callable(close):
                close()

    def verify_identity(self, identity: IdentityObject, allowed_uids: list[str]) -> bool:
        """Centralized identity gatekeeper for secure handlers."""
        if not self.encryption_enabled:
            return True  # swarm running in plaintext mode

        # reject invalid or missing identity
        if not isinstance(identity, IdentityObject) or not identity.has_verified_identity():
            self.log("[AUTH] Unauthorized access attempt: no valid IdentityObject")
            return False

        sender = identity.get_sender_uid()
        if sender not in allowed_uids:
            self.log(f"[AUTH] Unauthorized access attempt from {sender} (allowed: {allowed_uids})")
            return False

        return True
