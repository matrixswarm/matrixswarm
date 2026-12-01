# Authored by Daniel F MacDonald and ChatGPT
# Gemini, code enhancements and Docstrings
import sys
import os
import threading
import json
sys.path.insert(0, os.getenv("SITE_ROOT"))
sys.path.insert(0, os.getenv("AGENT_PATH"))
import time
from core.python_core.utils.swarm_sleep import interruptible_sleep
from openai import OpenAI
import httpx
from core.python_core.boot_agent import BootAgent
from core.python_core.agent_progress import AgentProgress, failure_reason
from core.python_core.class_lib.packet_delivery.utility.encryption.utility.identity import IdentityObject
from oracle.prompt_assembly import PromptAssembly

DEFAULT_MAX_INPUT_CHARS = 200_000
MAX_INPUT_CHARS = 1_000_000


def openai_client(api_key):
    """Keep prompts and credentials on the intended, TLS-verified API route."""
    return OpenAI(api_key=api_key, base_url="https://api.openai.com/v1",
                  http_client=httpx.Client(verify=True, trust_env=False, follow_redirects=False))


def input_limit(value):
    """Bound input size independently of any model-specific token limit."""
    try:
        return max(1000, min(MAX_INPUT_CHARS, int(value)))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_MAX_INPUT_CHARS

class Agent(BootAgent):
    """
    Acts as a gateway to a Large Language Model (LLM) for the swarm.

    This agent receives prompts from other agents, queries the configured
    OpenAI model (e.g., gpt-3.5-turbo), and delivers the AI-generated
    response back to the requesting agent. It enables other agents to leverage
    advanced AI for tasks like reasoning, content generation, and analysis.
    """
    def __init__(self):
        """
        Initializes the Oracle agent and the OpenAI client.

        This method loads the OpenAI API key from the agent's configuration
        or an environment variable and instantiates the OpenAI client used
        to communicate with the LLM API.
        """
        super().__init__()
        self.progress = AgentProgress(self, {
            "llm_chat": (None, 180), "llm_embeddings": (None, 180), "llm_clusters": (None, 180)})

        try:
            self.AGENT_VERSION = "2.0"

            self._cfg_lock = threading.Lock()
            self._prompt_assembly = PromptAssembly()

            config = self.tree_node.get("config", {})
            openai = config.get("openai", {}) or config

            self.api_key = openai.get("api_key")
            self.model = config.get("model", "gpt-5.6-terra")
            self.temperature = config.get("temperature",0)
            self.response_mode = config.get("response_mode", "terse")
            self.max_input_chars = input_limit(config.get("max_input_chars", DEFAULT_MAX_INPUT_CHARS))
            self.client = openai_client(self.api_key)

            self.dump_incoming_prompts = bool(config.get("dump_incoming_prompts", False))

            self.processed_query_ids = set()
            self.outbox_path = os.path.join(self.path_resolution["comm_path_resolved"], "outbox")
            os.makedirs(self.outbox_path, exist_ok=True)
            self.use_dummy_data = False
            self._emit_beacon = self.check_for_thread_poke("worker", timeout=60, emit_to_file_interval=10)
        except Exception as e:
            reason = failure_reason(e) if getattr(self, "api_key", None) else "MISSING_CONFIGURATION"
            for operation in ("llm_chat", "llm_embeddings", "llm_clusters"):
                self.progress.block(operation, reason)
            self.log(error=e, block='main_try', level='ERROR')

    def _spawn_service_thread(self, target, *args, **kwargs):
        t = threading.Thread(
            target=target,
            args=args,
            kwargs=kwargs,
            daemon=True  # dies automatically with process
        )
        t.start()

    def cmd_msg_prompt(self, content, packet, identity: IdentityObject = None):
        # Dispatch only
        self._spawn_service_thread(
            self._cmd_msg_prompt_worker,
            content,
            packet,
            identity
        )

    def cmd_generate_embeddings(self, content, packet, identity: IdentityObject = None):
        self._spawn_service_thread(
            self._cmd_generate_embeddings_worker,
            content,
            packet,
            identity
        )

    def cmd_prompt_fragment(self, content, packet, identity: IdentityObject = None):
        """Assemble bounded chunks from one verified agent before invoking Oracle."""
        if not isinstance(identity, IdentityObject) or not identity.has_verified_identity():
            return
        try:
            request = self._prompt_assembly.accept(identity.get_sender_uid(), content)
            if request is not None:
                self._spawn_service_thread(self._cmd_msg_prompt_worker, request, packet, identity)
        except ValueError as exc:
            self.log(f'[ORACLE][FRAGMENT] Rejected: {exc}', level='WARNING')

    def cmd_label_clusters(self, content, packet, identity: IdentityObject = None):
        self._spawn_service_thread(
            self._cmd_label_clusters_worker,
            content,
            packet,
            identity
        )

    def post_boot(self):
        self.log(f"{self.NAME} v{self.AGENT_VERSION} – have a cookie.")

    def dump_messages_check(self, messages):
        if self.dump_incoming_prompts:
            try:
                safe_preview = json.dumps(messages, indent=2)[:4000]
                self.log(f"[ORACLE][PROMPT_DUMP]\n{safe_preview}", level="INFO")
            except Exception as e:
                self.log("[ORACLE][PROMPT_DUMP] Failed to dump prompt", error=e, level="ERROR")

    def worker_pre(self):
        """
        A one-time setup hook that runs before the main worker loop starts.

        This method performs a critical health check to ensure that an OpenAI
        API key has been successfully loaded. If no key is found, it logs a
        warning, indicating that the agent will not be functional.
        """
        if not self.api_key:
            self.log("[ORACLE][ERROR] No API key detected. Is your .env loaded?")
        else:
            self.log("[ORACLE] Pre-boot hooks initialized.")

    def worker_post(self):
        """A one-time hook that runs after the agent's main loops have exited."""
        self.log("[ORACLE] Oracle shutting down. No more prophecies today.")

    def _cmd_msg_prompt_worker(self, content, packet, identity):
        """
        Oracle analysis using NEW multi-message format only.
        Expected content:
          {
            "messages": [...],         # list of chat messages
            "query_id": "...",
            "return_handler": "...",
            "session_id": "...",
            "token": "...",
            "rpc_role": "hive.rpc"    # optional override
          }
        """

        try:

            self.log("[ORACLE] Reflex prompt received.")
            # --- Mode selection ---
            use_callback = bool(content.get("use_callback", False))

            messages = content.get("messages")
            return_handler = content.get("return_handler")
            response_mode = (content.get("response_mode") or self.response_mode or "terse").lower()
            query_id = content.get("query_id", 0)
            session_id = content.get("session_id","")
            token = content.get("token", "")


            # Resolve target uid (for swarm-mode only)
            target_uid = None
            if not use_callback:
                if not self.encryption_enabled:
                    # plaintext swarm – target specified directly
                    target_uid = content.get("target_universal_id", False)
                else:
                    # encrypted swarm – require verified identity
                    if isinstance(identity, IdentityObject) and identity.has_verified_identity():
                        target_uid = identity.get_sender_uid()

            # In swarm mode we require a target to send packet to
            if not use_callback and not target_uid:
                self.log("[ORACLE][ERROR] target_universal_id missing. Cannot respond in swarm mode.")
                return

            if not isinstance(messages, list) or not messages:
                self.log(f"[ORACLE][ERROR] Missing or invalid messages array (query_id={query_id}, universal_id={target_uid}).")
                return

            self.log(f"[ORACLE] Received {len(messages)} chat chunks (query_id={query_id}).")
            self.log(f"[ORACLE] Response mode: {response_mode}")

            # Never silently remove messages: reject inputs exceeding the configured limit.
            json_response = bool(content.get("json_response", False))
            try:
                total_chars = sum(len(json.dumps(m.get("content", ""), ensure_ascii=False)) for m in messages)
            except (TypeError, AttributeError):
                total_chars = self.max_input_chars + 1
            if total_chars > self.max_input_chars:
                error = f"Oracle input exceeds configured limit of {self.max_input_chars} characters."
                self.log(f"[ORACLE][INPUT_LIMIT] {error} (query_id={query_id})", level="WARNING")
                response = json.dumps({"error": "input_too_large", "message": error}) if json_response else error
            else:
                if json_response:
                    system_note = {
                        "role": "system",
                        "content": (
                            "Return ONLY valid JSON. Do not include prose or explanations. "
                            "Respond with a single JSON array or object that can be parsed directly."
                        ),
                    }
                    # prepend our instruction
                    messages.insert(0, system_note)

                try:
                    with self._cfg_lock:
                        client = self.client
                        model = self.model
                        temperature = self.temperature

                    try:

                        self.dump_messages_check(messages)

                        request = {
                            "model": model,
                            "messages": messages,
                            "timeout": 30,
                        }
                        if not model.startswith(("gpt-5", "gpt-6")):
                            request["temperature"] = temperature
                        with self.progress.attempt("llm_chat"):
                            response = client.chat.completions.create(
                                **request
                            ).choices[0].message.content.strip()
                    except TimeoutError:
                        self.log("[ORACLE][TIMEOUT] OpenAI call exceeded 30s, aborting.")
                        response = json.dumps({"error": "oracle_timeout"}) if json_response else "Oracle request timed out."
                    except Exception as e:
                        self.log("[ORACLE][ERROR] LLM failure", error=e)
                        response = json.dumps({"error": "oracle_request_failed"}) if json_response else "Oracle request failed."


                    if json_response:
                        try:
                            json.loads(response)
                            self.log("[ORACLE][JSON] Valid JSON output produced.")
                        except Exception as je:
                            self.log(f"[ORACLE][JSON][WARN] Model returned non-JSON: {je}")
                            import re
                            match = re.search(r'(\[.*\]|\{.*\})', response, re.S)
                            candidate = match.group(1) if match else ""
                            try:
                                json.loads(candidate)
                                response = candidate
                            except (ValueError, TypeError):
                                response = json.dumps({"error": "oracle_invalid_json"})

                except Exception as e:
                    self.log("[ORACLE][FATAL] chat completion crashed.", error=e)
                    response = json.dumps({"error": "oracle_request_failed"}) if json_response else "Oracle request failed."

            if use_callback:
                self.log(f"[ORACLE] ✅ Completed analysis for Phoenix.")
            else:
                self.log(f"[ORACLE] ✅ Completed analysis for {query_id}.")

            # --- CALLBACK MODE (Phoenix / GUI) ---
            if use_callback:
                payload = {
                    "query_id": query_id,
                    "response": response,
                    "origin": self.command_line_args.get("universal_id", "oracle"),
                    "response_mode": response_mode,
                }

                ok = self.crypto_reply(
                    response_handler=return_handler,
                    payload=payload,
                    session_id=session_id,
                    token=token,
                    rpc_role=self.tree_node.get("config", {}).get("rpc_router_role", "hive.rpc")
                )

                if ok:
                    self.log(f"[ORACLE] Sent callback reply → {return_handler} (session={session_id})")
                else:
                    self.log("[ORACLE][ERROR] crypto_reply failed for callback mode.")

            else:

                # --- SWARM MODE (original behavior) ---
                pk_resp = self.get_delivery_packet("standard.command.packet")
                pk_resp.set_data({
                    "handler": return_handler,  # This is what the recipient will process
                    "packet_id": int(time.time()),
                    "content": {
                        "query_id": query_id,
                        "response": response,
                        "origin": self.command_line_args.get("universal_id", "oracle"),
                        "response_mode": response_mode,

                    }
                })

                # Send the response back to the original requester
                self.pass_packet(pk_resp, target_uid)
                self.log(f"[ORACLE] Sent {return_handler} reply to {target_uid} for query_id {query_id}")

        except Exception as e:
            self.log(error=e, level="ERROR", block="main_try")

    def _cmd_generate_embeddings_worker(self, content, packet, identity):
        """
        Handles embedding requests from TrendScout or other agents.
        Expects:
          content = {
              "text": "string or list of strings",
              "return_handler": "handler_to_call_back",
              "session_id": optional,
              "token": optional
          }
        """
        try:

            target_uid = None

            if not self.encryption_enabled:
                # plaintext swarm – target specified directly
                target_uid = content.get("target_universal_id", False)
            else:
                # encrypted swarm – require verified identity
                if isinstance(identity, IdentityObject) and identity.has_verified_identity():
                    target_uid = identity.get_sender_uid()

            if not target_uid:
                self.log("[ORACLE][ERROR] target_universal_id missing. Cannot respond in swarm mode.")
                return

            #text
            text = content.get("text")

            #ref id
            id = content.get("id", 0)

            return_handler = content.get("return_handler", "cmd_oracle_embedding_response")

            if not text:
                self.log("[ORACLE][ERROR] Empty text for embedding.")
                return
            self.log("embedding start")
            try:
                self.dump_messages_check(text)
                # Support both string and list inputs
                with self.progress.attempt("llm_embeddings"):
                    response = self.client.embeddings.create(
                        model="text-embedding-3-small",
                        input=text,
                        timeout=30
                    )
            except TimeoutError:
                self.log("[ORACLE][EMBEDDINGS][TIMEOUT] OpenAI call exceeded 30s, aborting.")
                return
            except Exception as e:
                self.log("[ORACLE][EMBEDDINGS][ERROR] LLM failure", error=e)
                return

            self.log("embedding end")

            embeddings = [d.embedding for d in response.data]

            payload = {
                "response_type": 1,  # marker that it's an embedding
                "embeddings": embeddings,
                "model": "text-embedding-3-small",
                "count": len(embeddings),
                "id": id,
                "text": text
            }

            if target_uid:
                pk_resp = self.get_delivery_packet("standard.command.packet")
                pk_resp.set_data({
                    "handler": return_handler,
                    "content": payload
                })
                self.pass_packet(pk_resp, target_uid)
                self.log(f"[ORACLE] → Sent embeddings back to {target_uid}")
            else:
                self.log("[ORACLE][WARN] No target UID found for swarm callback.")


        except Exception as e:
            self.log("[ORACLE][ERROR] Failed embedding request", error=e)

    def worker(self, config=None, identity=None):
        # Emit beacon for Phoenix heartbeat
        if self.running:
            self._emit_beacon()
            self.progress.flush()

            # Detect config changes dynamically
            if isinstance(config, dict) and bool(config.get("push_live_config", 0)):
                self.log("[ORACLE] 🔁 Live config update detected.")
                self._apply_live_config(config)

            interruptible_sleep(self, 5)
            return

        self.log("[ORACLE] Shutdown requested, stopping worker.")
        interruptible_sleep(self, 0.5)

    def _apply_live_config(self, cfg: dict):
        """
        Dynamically applies updated configuration pushed from Phoenix.
        Supports API key, model, temperature, response mode, and
        new debug flag: dump_incoming_prompts.
        """
        try:
            new_key = cfg.get("api_key") or self.api_key
            new_model = cfg.get("model", self.model)
            new_mode = cfg.get("response_mode", self.response_mode)
            new_temperature = cfg.get("temperature", self.temperature)
            new_dump_flag = bool(cfg.get("dump_incoming_prompts", getattr(self, "dump_incoming_prompts", False)))

            self.max_input_chars = input_limit(cfg.get("max_input_chars", self.max_input_chars))

            # --- API key reload ---
            if new_key != self.api_key:
                with self._cfg_lock:
                    self.client = openai_client(new_key)
                    self.api_key = new_key
                    self.log("[ORACLE][LIVE] API key updated and client reloaded")

            # --- Model switch ---
            if new_model != self.model:
                with self._cfg_lock:
                    self.model = new_model
                    self.log(f"[ORACLE][LIVE] Model switched → {new_model}")

            # --- Response mode switch ---
            if new_mode != self.response_mode:
                with self._cfg_lock:
                    self.response_mode = new_mode
                    self.log(f"[ORACLE][LIVE] Response mode switched → {new_mode}")

            # --- Temperature update ---
            if new_temperature != self.temperature:
                with self._cfg_lock:
                    self.temperature = new_temperature
                    self.log(f"[ORACLE][LIVE] Temperature switched → {new_temperature}")

            # --- Debug flag for prompt dumping ---
            if new_dump_flag != getattr(self, "dump_incoming_prompts", False):
                with self._cfg_lock:
                        self.dump_incoming_prompts = new_dump_flag
                        self.log(f"[ORACLE][LIVE] 🪣 dump_incoming_prompts set → {self.dump_incoming_prompts}")

        except Exception as e:
            self.log("[ORACLE][ERROR] Failed to apply live config", error=e)

    def _cmd_label_clusters_worker(self, content, packet, identity):


        try:

            target_uid = None

            if not self.encryption_enabled:
                # plaintext swarm – target specified directly
                target_uid = content.get("target_universal_id", False)
            else:
                # encrypted swarm – require verified identity
                if isinstance(identity, IdentityObject) and identity.has_verified_identity():
                    target_uid = identity.get_sender_uid()

            if not target_uid:
                self.log("[ORACLE][ERROR] target_universal_id missing. Cannot respond in swarm mode.")
                return

            clusters = content.get("clusters", [])

            self.log("clustering start")
            prompt = "Name each semantic group of tags:\n\n"
            for i, c in enumerate(clusters):
                prompt += f"Cluster {i+1}: {', '.join(c['tags'])}\n"

            try:
                self.dump_messages_check(prompt)
                request = {
                    "model": self.model,
                    "messages": [{"role": "user", "content": prompt}],
                    "timeout": 30,
                }
                if not self.model.startswith(("gpt-5", "gpt-6")):
                    request["temperature"] = 0.3
                with self.progress.attempt("llm_clusters"):
                    response = self.client.chat.completions.create(
                        **request
                    ).choices[0].message.content
            except TimeoutError:
                self.log("[ORACLE][CLUSTERS][TIMEOUT] OpenAI call exceeded 30s, aborting.")
                return
            except Exception as e:
                self.log("[ORACLE][CLUSTERS][ERROR] LLM failure", error=e)
                return

            self.log("clustering done")

            payload = {"labels": response}

            pk_resp = self.get_delivery_packet("standard.command.packet")
            pk_resp.set_data({
                "handler": content.get("return_handler"),
                "content": payload
            })
            self.pass_packet(pk_resp, target_uid)
        except Exception as e:
            self.log(error=e, block="main_try", level="ERROR")

if __name__ == "__main__":
    agent = Agent()
    agent.boot()
