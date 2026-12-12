# Authored by Daniel F MacDonald and ChatGPT
# Tripwire v2 – Global File Guard
import sys
import os

sys.path.insert(0, os.getenv("SITE_ROOT"))
sys.path.insert(0, os.getenv("AGENT_PATH"))

import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
import inotify.adapters
import inotify.constants
from core.python_core.class_lib.inotify_events.jedi_event_flow import JediEventFlow
from core.python_core.boot_agent import BootAgent
from core.python_core.agent_progress import AgentProgress, failure_reason, path_target
from core.python_core.utils.swarm_sleep import interruptible_sleep
from core.python_core.class_lib.packet_delivery.utility.encryption.utility.identity import IdentityObject
from core.python_core.quarantine_client import QuarantineClient, receipt_page

class Agent(BootAgent):
    """
    Tripwire v2 – GlobalGuard

    A defensive agent that monitors specified filesystem paths for write events
    (create, modify, move) using the Linux inotify mechanism. It enforces a simple
    security policy based on paths and file extensions to identify suspicious activity.

    Core Features:
      * **Filesystem Monitoring:** Uses `inotify` to asynchronously listen for
          filesystem events on configured `watch_paths`.
      * **Policy Engine:** Determines suspiciousness based on `suspicious_extensions`
          and `allowed_extensions`. Ignored paths are whitelisted.
      * **Enforcement Mode:**
          * `ENFORCE` (Active): Requests containment inside approved roots via the
              quarantine service. Watch paths alone confer no write permission.
          * `DRY-RUN` (Simulated): Logs and alerts what *would* have been quarantined.
          * `Detect-Only` (Enforce=False): Logs detections without quarantining.
      * **Alerting:** Dispatches alerts to a configured role (`alert_to_role`)
          upon detection or quarantine, with a separate cooldown for failures.
      * **Persistence:** Queries the quarantine service for its authoritative receipts.
      * **RPC Interface:** Provides commands for checking status, toggling
          enforcement/dry-run, resetting watch paths, and managing quarantined items.
    """

    def __init__(self):
        super().__init__()
        self.progress = AgentProgress(self, {"watch_setup": (None, 300),
            "event_listener": (60, 120), "quarantine": (None, 120)})
        try:

            # Retrieve inotify kernel limits for watches and instances
            # mw: max_user_watches, mi: max_user_instances
            mw, mi = self._get_kernel_inotify_limits()
            # Log the kernel limits to help debug configuration issues with inotify
            self.log(f"[TRIPWIRE-GUARD] Kernel inotify limits: max_user_watches={mw}, max_user_instances={mi}")

            # Initialize the inotify notifier and related state
            self._notifier = None  # The inotify notifier instance (to be created later)
            self._rebuild_flag = False  # Flag to determine if watchers need rebuilding

            # Load configuration for tripwire from "tree_node" (possibly user-defined settings)
            cfg = self.tree_node.get("config", {}) or {}

            # Get the list of directories to watch and ignore from the configuration
            watch_paths = cfg.get("watch_paths", [])  # Directories to monitor for changes
            self._ignore_paths = cfg.get("ignore_paths", [])  # Directories or paths to ignore

            # Normalize and clean up the paths to make them absolute or consistent format
            self._watch_paths = self._normalize_watch_paths(watch_paths)

            # Ignore old storage if watched, but never create or write to it.
            self._legacy_root = self._resolve_quarantine_root(cfg.get("quarantine_root"))
            self._quarantine = QuarantineClient(self)
            self._restore_lock = threading.Lock()
            self._restore_events = {}
            self._recent_failures = deque(maxlen=20)
            self._roots = cfg.get("quarantine_roots", [])
            if not isinstance(self._roots, list) or not all(isinstance(r, str) for r in self._roots):
                raise ValueError("quarantine_roots must be a list of directories")

            # Operation mode settings
            self._dry_run = bool(cfg.get("dry_run", False))  # If True, no real enforcement is done
            self._enforce = bool(cfg.get("enforce", True))  # If True, security rules are enforced

            if self._enforce and not self._dry_run and not self._quarantine.configured:
                self.log("[TRIPWIRE] No quarantine grant. Monitoring remains active. "
                         "Configure approved quarantine roots in Railgun.", level="WARN")

            # Configure file extension policies
            self.allowed_extensions = set(cfg.get("allowed_extensions", []))  # Safe file extensions
            self.suspicious_extensions = set(cfg.get("suspicious_extensions", []))  # Extensions to flag as suspicious

            # Define alert and RPC (Remote Procedure Call) roles
            self.alert_role = cfg.get("alert_to_role", "hive.alert")  # Role/handler to alert in case of issues
            self.rpc_role = cfg.get("rpc_router_role", "hive.rpc")  # Default role for RPC communication

            # Cooldown period to prevent triggering too many alerts/logs for the same path
            self._cooldown = int(cfg.get("cooldown", 300))  # Default: 300 seconds

            # Scan interval (defines how often the inotify `event_gen` loop runs)
            self._interval = int(cfg.get("interval", 5))  # Default: 5 seconds

            # Timeout for inotify event generation (defines maximum wait time for events)
            self._inotify_timeout = int(cfg.get("inotify_timeout", 60))  # Default: 60 seconds

            # Initialize the Jedi event flow handler (handles event processing and post-processing logic)
            self._jedi = JediEventFlow(logger=self.log)  # Custom logic encapsulated in this object

            # Avoid spamming alerts and quarantining the same issue multiple times
            self._last_alert = 0  # Timestamp of the last sent alert
            self._last_failure_alert = 0

            # Heartbeat beacon for the worker and the tripwire guard
            # These beacons ensure the system is healthy and operating correctly, emitting updates at specific intervals
            self._emit_beacon = self.check_for_thread_poke(
                "worker",
                timeout=self._interval * 12,  # Set worker beacon timeout based on interval
                emit_to_file_interval=10  # Emit every 10 seconds to log or file
            )

            self._emit_beacon_trip_guard = self.check_for_thread_poke(
                "tripwire_guard",
                timeout=self._inotify_timeout * 2,  # Tripwire guard timeout based on inotify timeout
                emit_to_file_interval=10
            )

            # Log the initialization state for debugging purposes
            self.log(
                f"[TRIPWIRE-GUARD][INIT] watch={self._watch_paths} ignore={self._ignore_paths} "
                f"dry_run={self._dry_run} enforce={self._enforce} quarantine_configured={self._quarantine.configured}"
            )

        except Exception as e:
            self.progress.block("watch_setup", failure_reason(e))
            self.log("[TRIPWIRE-GUARD][INIT] Failed to init", error=e, level="CRITICAL")
            # Do not boot a partially initialized guard. Otherwise worker()
            # hides this original failure behind repeated missing-field errors.
            raise

    # ---------- Core Helpers ----------
    def _resolve_quarantine_root(self, configured):
        """Old quarantine folders remain excluded from watches during upgrades."""
        if configured is not None and not isinstance(configured, str):
            raise ValueError("quarantine_root must be a path string or empty for automatic storage")
        requested = (configured or "").strip()
        # Old directives mapped the shared default to private static storage.
        if not requested or requested.rstrip("/") == "/matrix/quarantine":
            return os.path.join(self.path_resolution["static_comm_path_resolved"], "quarantine")
        return requested

    def _is_ignored(self, full_path: str) -> bool:
        """Check if the given path should be ignored based on the ignore list."""
        full_path = os.path.abspath(full_path)
        quarantine = os.path.abspath(self._legacy_root)
        if full_path == quarantine or full_path.startswith(quarantine + os.sep):
            return True
        for p in self._ignore_paths:
            if full_path.startswith(p + os.sep) or full_path == p:
                return True
        return False

    def _get_ext(self, full_path: str) -> str:
        """Extract and return the file extension from the given file name."""
        _, ext = os.path.splitext(full_path)
        return ext.lower()

    def _is_suspicious(self, full_path: str, event_types) -> bool:
        """
        Simple first-pass policy:
          • If path is ignored → not suspicious
          • If extension in suspicious_extensions → suspicious
          • If extension not in allowed_extensions and not empty → suspicious
          • DELETE events are just logged, not quarantined

        """
        if self._is_ignored(full_path):
            return False

        ext = self._get_ext(full_path)

        # Delete events aren't quarantine candidates; just interesting
        if "IN_DELETE" in event_types or "IN_DELETE_SELF" in event_types:
            return False

        # Strong rule: obviously bad extensions
        if ext in self.suspicious_extensions:
            return True

        # If we have a known allowed set, treat unknowns as suspicious
        if self.allowed_extensions and ext not in self.allowed_extensions and ext != "":
            return True

        return False

    def _cooldown_ok(self, *, failure=False) -> bool:
        """A successful quarantine or dry run cannot suppress a failure notice."""
        field = "_last_failure_alert" if failure else "_last_alert"
        now = time.time()
        if now - getattr(self, field) < self._cooldown:
            return False
        setattr(self, field, now)
        return True

    def _panel_request(self, content, packet, identity):
        # A panel operation must be routed by Matrix to this exact instance.
        return (isinstance(content, dict) and isinstance(packet, dict) and content == packet.get("content")
                and content.get("target_universal_id") == self.command_line_args["universal_id"]
                and all(isinstance(content.get(key), str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", content[key])
                        for key in ("session_id", "token"))
                and isinstance(identity, IdentityObject) and identity.has_verified_identity()
                and identity.get_sender_uid() == self.get_matrix_universal_id())

    def _get_kernel_inotify_limits(self):
        """Fetch the kernel's inotify limits for max watches and instances."""
        try:
            with open("/proc/sys/fs/inotify/max_user_watches") as f:
                max_watches = int(f.read().strip())
            with open("/proc/sys/fs/inotify/max_user_instances") as f:
                max_instances = int(f.read().strip())
            return max_watches, max_instances
        except Exception as e:
            self.log(f"[TRIPWIRE-GUARD][ERROR] Cannot read kernel inotify limits: {e}")
            return 8192, 128  # safe fallback

    def _get_current_watchers(self):
        """Retrieve the current number of inotify watchers in use."""
        try:
            pid = os.getpid()
            count = 0
            for fd in os.listdir(f"/proc/{pid}/fdinfo"):
                try:
                    with open(f"/proc/{pid}/fdinfo/{fd}") as f:
                        if "inotify" in f.read():
                            count += 1
                except:
                    pass
            return count
        except:
            return 0

    def _estimate_watchers_needed(self):
        """Estimate the total number of inotify watches needed for the given directories."""
        try:
            dirs = 0
            for entry in self._watch_paths:
                base = entry.get("path")
                if not base:
                    continue
                for root, _, _ in os.walk(base):
                    if self._is_ignored(root):
                        continue
                    dirs += 1
            return dirs

        except Exception as e:
            self.log(error=e, level="CRITICAL", block="main_try")

    def cmd_tripwire_reset(self, content, packet, identity):
        """Reset the inotify tripwire instance to reinitialize watchers."""
        if not self._panel_request(content, packet, identity):
            return
        try:
            self.log("[TRIPWIRE] RPC received — resetting watch paths.")
            self._rebuild_flag = True
            self.crypto_reply(response_handler="tripwire_panel.reset_ack",
                              payload={"queued": True, "token": content.get("token")},
                              session_id=content["session_id"], token=content.get("token"))
        except Exception as e:
            self.log(error=e, level="CRITICAL", block="main_try")

    # ============================================================
    # RPC COMMAND: LIST STATUS
    # ============================================================
    def cmd_list_status(self, content, packet, identity):
        """
        Return current Tripwire runtime status, including inotify kernel limits,
        watcher counts, and estimates of total filesystem entries.
        """
        if not self._panel_request(content, packet, identity):
            return
        try:
            max_watches, max_instances = self._get_kernel_inotify_limits()
            current_watchers = self._get_current_watchers()
            estimated_needed = self._estimate_watchers_needed()

            status = {
                "enforce": self._enforce,
                "dry_run": self._dry_run,
                "quarantine_service_configured": self._quarantine.configured,
                "quarantine_roots": self._roots,
                "token": content.get("token"),
                "ignore": self._ignore_paths,
                "paths": self._watch_paths,
                "cooldown": self._cooldown,
                "suspicious_ext": list(self.suspicious_extensions),
                "allowed_ext": list(self.allowed_extensions),
                "timestamp": int(time.time()),

                # new intel
                "kernel_limits": {
                    "max_user_watches": max_watches,
                    "max_user_instances": max_instances,
                },
                "watcher_usage": {
                    "current_watches": current_watchers,
                    "estimated_needed": estimated_needed,
                    "utilization_percent": round((current_watchers / max_watches) * 100, 2)
                    if max_watches else 0,
                },
            }

            self.crypto_reply(
                response_handler="tripwire_panel.status_ack",
                payload=status,
                session_id=content.get("session_id"),
                token=content.get("token")
            )

        except Exception as e:
            self.log("[STATUS][ERROR] Failed to compile status", error=e)

    # ============================================================
    # RPC COMMAND: TOGGLE ENFORCE
    # ============================================================
    def cmd_toggle_enforce(self, content, packet, identity):
        """
        Toggle enforcement mode (true/false) and return the new value.
        """
        if not self._panel_request(content, packet, identity):
            return
        # Flip actual enforce flag
        self._enforce = not self._enforce

        # Respond back to Phoenix
        self.crypto_reply(
            response_handler="tripwire_panel.enforce_ack",
            payload={"enforce": self._enforce, "token": content.get("token")},
            session_id=content.get("session_id"),
            token=content.get("token")
        )

    # ============================================================
    # RPC COMMAND: TOGGLE DRY-RUN
    # ============================================================
    def cmd_toggle_dry_run(self, content, packet, identity:IdentityObject=None):
        """Toggle the 'dry run' mode for monitoring without enforcement."""
        if not self._panel_request(content, packet, identity):
            return
        self._dry_run = not self._dry_run
        self.crypto_reply(
            response_handler="tripwire_panel.dryrun_ack",
            payload={"dry_run": self._dry_run, "token": content.get("token")},
            session_id=content.get("session_id"),
            token=content.get("token")
        )

    def cmd_list_alerts(self, content, packet, identity):
        """Query the service journal. Never infer restore eligibility from legacy files."""
        if not self._panel_request(content, packet, identity):
            return
        result = {"alerts": [], "success": False, "token": content.get("token")}
        try:
            result["alerts"] = [item for item in self._quarantine.list_items() if item.get("kind") == "file"]
            result["success"] = True
        except Exception as exc:
            self.log(f"[TRIPWIRE] Quarantine journal unavailable ({type(exc).__name__}).", level="WARN")
        result["alerts"].extend(reversed(self._recent_failures.copy()))
        result["alerts"], result["page"], result["pages"] = receipt_page(result["alerts"], content.get("page"))
        self.crypto_reply(response_handler="tripwire_panel.alerts_rx", payload=result,
                          session_id=content["session_id"], token=content.get("token"))

    def cmd_archive(self, content, packet, identity: IdentityObject = None):
        """Only a signed operator choice can create a known-good archive."""
        if not self._panel_request(content, packet, identity):
            return
        path = content.get("path")
        result = {"success": False, "token": content.get("token")}
        try:
            if (not isinstance(path, str) or not os.path.isabs(path) or not path.isprintable()
                    or len(path) > 2048 or os.path.normpath(path) != path
                    or not any(path.startswith(root + "/") for root in self._roots)
                    or not isinstance(content.get("approval"), dict)):
                raise ValueError("Invalid archive request")
            item = self._quarantine.archive(path, content["approval"])
            if (item["status"] != "archived" or item["kind"] != "file" or item["original_path"] != path
                    or not re.fullmatch(r"[0-9a-f]{32}", item["id"])):
                raise ValueError("Archive was not confirmed")
            result.update(success=True, receipt_id=item["id"])
            self.log(f"[TRIPWIRE] Archived receipt {item['id']}.")
        except Exception as exc:
            self.log(f"[TRIPWIRE] Archive unconfirmed ({type(exc).__name__}).", level="ERROR")
        self.crypto_reply(response_handler="tripwire_panel.archive_ack", payload=result,
                          session_id=content["session_id"], token=content.get("token"))

    def cmd_restore_item(self, content, packet, identity: IdentityObject = None):
        """Restore one receipt only. The service validates Phoenix's signed approval."""
        if not self._panel_request(content, packet, identity):
            return
        receipt = content.get("receipt_id")
        if (not isinstance(receipt, str) or not re.fullmatch(r"[0-9a-f]{32}", receipt)
                or not isinstance(content.get("approval"), dict)
                or set(content) - {"target_universal_id", "session_id", "token", "return_handler",
                                   "receipt_id", "approval"}):
            self.log("[TRIPWIRE] Rejected malformed restore request.", level="WARN")
            return
        success = False
        try:
            # The listener may observe IN_MOVED_TO before restore() replies.
            with self._restore_lock:
                item = self._quarantine.restore(receipt, content["approval"])
                if item["status"] != "restored" or item["id"] != receipt or item["kind"] != "file":
                    raise ValueError("Restore was not confirmed")
                now = time.monotonic()
                self._restore_events = {k: v for k, v in self._restore_events.items() if v > now}
                self._restore_events[item["original_path"], item["device"], item["inode"]] = now + 5
                success = True
            self.log(f"[TRIPWIRE] Restored receipt {receipt}.")
        except Exception as exc:
            self.log(f"[TRIPWIRE] Restore unconfirmed for {receipt} ({type(exc).__name__}).", level="ERROR")
        self.crypto_reply(response_handler="tripwire_panel.restore_ack",
                          payload={"success": success, "receipt_id": receipt, "token": content.get("token")},
                          session_id=content["session_id"], token=content.get("token"))

    # ---------- Alert Dispatch ----------
    def drop_alert(self, info: dict):
        """
        Dispatch a general alert to whatever agent handles Discord/Phoenix alerts,
        using the same pattern as wordpress_plugin_guard.
        """
        try:
            if not self.alert_role:
                self.log("[TRIPWIRE-GUARD][ALERT] No alert_role configured, skipping.", level="WARN")
                return

            endpoints = self.get_nodes_by_role(self.alert_role)
            if not endpoints:
                self.log(f"[TRIPWIRE-GUARD][ALERT] No endpoints found for role={self.alert_role}", level="WARN")
                return

            pk1 = self.get_delivery_packet("standard.command.packet")
            pk2 = self.get_delivery_packet("notify.alert.general")

            msg_text = (
                "🛡 Tripwire v2 Alert\n\n"
                f"• Path: {info.get('path')}\n"
                f"• Event: {info.get('event')}\n"
                f"• Action: {info.get('action', 'observed')}\n"
                f"• DryRun: {info.get('dry_run')}\n"
                f"• Enforce: {info.get('enforce')}\n"
                f"• Time: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%SZ')}"
            )

            pk2.set_data({
                "msg": msg_text,
                "universal_id": self.command_line_args.get("universal_id", "tripwire_guard"),
                "level": "critical" if info.get("action") in ("quarantine", "would_quarantine", "quarantine_failed") else "info",
                "cause": "Filesystem Drop Detected",
                "origin": self.command_line_args.get("universal_id", "tripwire_guard")
            })

            pk1.set_packet(pk2, "content")

            for ep in endpoints:
                pk1.set_payload_item("handler", ep.get_handler())
                self.pass_packet(pk1, ep.get_universal_id())

            # Optional: also send a structured status event to Phoenix feed / hive logger
            # (reuse plugin_guard.send_status_report style if you want deeper telemetry)
        except Exception as e:
            self.log("[TRIPWIRE-GUARD][ALERT] Failed to dispatch alert", error=e, level="ERROR")

    # ---------- Core Event Handling ----------
    def _handle_event(self, path: str, filename: str, event_types):
        """Process events triggered by inotify for a specific file or directory."""
        if not any(ev in event_types for ev in ("IN_CREATE", "IN_MODIFY", "IN_CLOSE_WRITE", "IN_MOVED_TO")):
            return
        full_path = os.path.join(path, filename)
        if "IN_ISDIR" in event_types or not self._is_suspicious(full_path, event_types):
            return
        # A restore suppresses only the single rename event for the same object.
        # Never disable enforcement globally, or ignore later writes to this path.
        if "IN_MOVED_TO" in event_types:
            with self._restore_lock:
                try:
                    entry = os.lstat(full_path)
                except FileNotFoundError:
                    return
                except OSError:
                    entry = None
                if entry and self._restore_events.pop((full_path, entry.st_dev, entry.st_ino), 0) > time.monotonic():
                    return

        if "IN_CREATE" in event_types:
            self._jedi.record(full_path, "created")

        if "IN_MODIFY" in event_types or "IN_CLOSE_WRITE" in event_types:
            self._jedi.record(full_path, "modified")

        if "IN_MOVED_TO" in event_types or "IN_MOVED_FROM" in event_types:
            self._jedi.record(full_path, "moved")

        info = {"path": full_path, "event": ",".join(event_types),
                "dry_run": self._dry_run, "enforce": self._enforce}
        monitor_only = bool(self._roots) and not any(full_path.startswith(root + "/") for root in self._roots)
        if self._dry_run or not self._enforce or monitor_only:
            info["action"] = "would_quarantine" if self._enforce and not monitor_only else "detected"
            self.log(f"[TRIPWIRE] {info['action']} {full_path!r}", level="WARN")
            if self._enforce and self._cooldown_ok():
                self.drop_alert(info)
            return

        try:
            # Ignore queued writes on a file already removed. A new file at the
            # same path must always be evaluated, even during the alert cooldown.
            try:
                os.lstat(full_path)
            except FileNotFoundError:
                return
            with self.progress.attempt("quarantine"):
                if not self._roots or not self._quarantine.configured:
                    raise PermissionError("Missing approved quarantine roots")
                item = self._quarantine.quarantine(full_path, kind="file", reason="tripwire")
                if (item["status"] != "quarantined" or item["kind"] != "file"
                        or item["original_path"] != full_path or not re.fullmatch(r"[0-9a-f]{32}", item["id"])):
                    raise ValueError("Quarantine was not confirmed")
            info["action"] = "quarantine"
            self._jedi.record(full_path, "quarantined")
            self.log(f"[TRIPWIRE] Quarantined {full_path!r}, receipt {item['id']}.", level="WARN")
        except Exception as exc:
            info["action"] = "quarantine_failed"
            self._recent_failures.append({"timestamp": int(time.time()), "original_path": full_path,
                                          "status": "quarantine_failed", "reason": type(exc).__name__})
            self.log(f"[TRIPWIRE] Quarantine unconfirmed for {full_path!r} ({type(exc).__name__}).",
                     level="CRITICAL")
        if self._cooldown_ok(failure=info["action"] == "quarantine_failed"):
            self.drop_alert(info)

    # ---------- Agent Lifecycle ----------
    def post_boot(self):
        """Perform post-initialization tasks after loading configuration."""
        setup_started = False
        try:
            self.log(f"{self.NAME} – Tripwire v2 GlobalGuard online.")
            self._notifier = inotify.adapters.Inotify()
            setup_started = True
            self._build_watcher_table()
            threading.Thread(target=self._listen_for_events, daemon=True).start()
        except Exception as e:
            if not setup_started:
                self.progress.block("watch_setup", failure_reason(e))
            self.progress.block("event_listener", "LISTENER_STOPPED")
            self.log(error=e, level="ERROR", block="main_try")

    def _clear_all_watches(self):
        """Clear all active inotify watches, resetting the watcher state."""
        try:
            if self._notifier:
                self._notifier = inotify.adapters.Inotify()  # recreate the notifier object
            self.watch_count = 0
        except Exception as e:
            self._watch_build_reason = failure_reason(e)
            self.log(f"[TRIPWIRE] Failed to clear watches: {e}")

    def _listen_for_events(self):
        """Listen for inotify events and handle them in real-time."""
        poll_failed = False
        try:
            self.log("[TRIPWIRE] 🔌 Listening for file events…")
            events = iter(self._notifier.event_gen(yield_nones=True))
            while self.running:
                if self._rebuild_flag:
                    self._rebuild_flag = False
                    self._build_watcher_table()
                    events = iter(self._notifier.event_gen(yield_nones=True))
                token = self.progress.begin("event_listener")
                try:
                    event = next(events)
                except Exception as exc:
                    poll_failed = True
                    reason = "LISTENER_STOPPED" if isinstance(exc, StopIteration) else failure_reason(exc)
                    self.progress.finish("event_listener", token, reason)
                    raise
                else:
                    self.progress.finish("event_listener", token)

                self._emit_beacon_trip_guard()
                # flush any events qued to the logs
                self._jedi.flush()

                if event is None:
                    continue  # just in case
                try:
                    (_, type_names, path, filename) = event
                    if not path or not filename:
                        continue
                    path, filename = os.fsdecode(path), os.fsdecode(filename)
                    if "IN_ISDIR" in type_names and ("IN_CREATE" in type_names or "IN_MOVED_TO" in type_names):
                        self._handle_new_directory(os.path.join(path, filename))
                        continue
                    self._handle_event(path, filename, type_names)
                except Exception as e:
                    self.log(f"[TRIPWIRE][EVT-FAIL] {event} → {e}", level="ERROR")
        except Exception as e:
            if not poll_failed:
                self.progress.block("event_listener", "LISTENER_STOPPED")
            self.log("[TRIPWIRE][EVT-LOOP-CRASH] Event listener crashed", error=e)

    def _handle_new_directory(self, full_path: str):
        """Automatically add inotify watchers for newly created directories."""
        try:
            # Must actually be a directory
            if self._is_ignored(full_path) or os.path.islink(full_path) or not os.path.isdir(full_path):
                return

            scopes = [entry for entry in self._watch_paths if entry["recursive"]
                      and full_path.startswith(entry["path"].rstrip(os.sep) + os.sep)]
            if not scopes:
                return
            # Preserve directory-only monitoring and ignore rules on newly added trees.
            for root, dirs, files in os.walk(full_path, onerror=self._watch_walk_error):
                dirs[:] = [d for d in dirs if not self._is_ignored(os.path.join(root, d))]
                if any(scope["watch_dirs"] for scope in scopes):
                    self._safe_add_watch(root)
                if any(scope["watch_files"] for scope in scopes):
                    for filename in files:
                        path = os.path.join(root, filename)
                        if os.path.isfile(path):
                            self._safe_add_watch(path)

        except Exception as e:
            self.progress.block("watch_setup", failure_reason(e))
            self.log(f"[TRIPWIRE][DIR-WATCH] Error adding watcher for {full_path}", error=e)

    def _build_watcher_table(self):
        """Build and maintain a table of active watchers to track monitored paths."""
        token = self.progress.begin("watch_setup")
        self._watch_build_reason = None
        self._watch_building = True
        self._watch_context_index = None
        self._watch_targets = {index: path_target("watch_path", index, entry["path"], "not_attempted")
                               for index, entry in enumerate(self._watch_paths, 1)}
        try:
            self._populate_watcher_table()
        except Exception as exc:
            self.progress.finish("watch_setup", token, failure_reason(exc))
            raise
        else:
            reason = self._watch_build_reason or (None if self.watch_count else "NO_WATCHES")
            self.progress.finish("watch_setup", token, reason)
        finally:
            self.progress.set_context("watch_setup", list(self._watch_targets.values()))
            self._watch_context_index = None
            self._watch_building = False

    def _note_watch_target(self, path, state, reason=None):
        index = getattr(self, "_watch_context_index", None)
        if index is None:
            index = next((i for i, entry in enumerate(self._watch_paths, 1)
                          if path == entry["path"] or str(path).startswith(entry["path"].rstrip("/") + "/")),
                         len(self._watch_paths) + 1)
        targets = getattr(self, "_watch_targets", {})
        prior = targets.get(index)
        if prior and prior["reason"]:
            return  # Preserve the failing location until a complete rebuild.
        label = path if reason else self._watch_paths[index - 1]["path"] if index <= len(self._watch_paths) else path
        targets[index] = path_target("watch_path", index, label, state, reason)
        self._watch_targets = targets
        if not getattr(self, "_watch_building", False):
            self.progress.set_context("watch_setup", list(targets.values()))

    def _note_watch_failure(self, path, reason):
        state = {"MISSING_PATH": "missing", "PERMISSION_DENIED": "permission_denied",
                 "INVALID_CONFIGURATION": "invalid"}.get(reason, "io_failure")
        self._note_watch_target(path, state, reason)

    def _populate_watcher_table(self):
        try:
            max_watches, max_instances = self._get_kernel_inotify_limits()
            current = self._get_current_watchers()
            needed = self._estimate_watchers_needed()

            if current + needed > int(max_watches * 0.8):
                self._watch_build_reason = "RESOURCE_LIMIT"
                self.log("[TRIPWIRE-GUARD][CRITICAL] Watcher limit too low! Sentinel refusing to start.")
                self.drop_alert({
                    "path": "SENTINEL",
                    "event": "RESOURCE_LIMIT",
                    "action": "fail_safe",
                    "message": (
                        f"Tripwire would exceed kernel max_user_watches.\n"
                        f"Current: {current}\nNeeded: {needed}\nMax: {max_watches}\n"
                        "Increase with: sudo sysctl -w fs.inotify.max_user_watches=524288"
                    )
                })
                return
        except Exception as e:
            self._watch_build_reason = failure_reason(e)
            self.log(error=e, level="ERROR", block="main_try")


        self.log("[TRIPWIRE] 🔄 Rebuilding watcher table…")
        self._clear_all_watches()
        self.watch_count = 0
        watched_entries = []

        for index, entry in enumerate(self._watch_paths, 1):
            self._watch_context_index = index
            base = entry["path"]
            recursive = entry["recursive"]
            watch_dirs = entry["watch_dirs"]
            watch_files = entry["watch_files"]

            try:
                os.stat(base)
            except OSError as exc:
                self._watch_build_reason = failure_reason(exc)
                self._note_watch_failure(base, self._watch_build_reason)
                self.log(f"[TRIPWIRE] ⚠ Skipped inaccessible path: {base}")
                continue

            if recursive:
                for dirpath, dirnames, filenames in os.walk(base, onerror=self._watch_walk_error):
                    # Normalize current path
                    dirpath = os.path.abspath(dirpath)
                    # Skip the current directory entirely
                    if self._is_ignored(dirpath):
                        dirnames[:] = []  # <- don't descend
                        continue

                    # Prune subdirectories
                    dirnames[:] = [d for d in dirnames if not self._is_ignored(os.path.join(dirpath, d))]
                    dirpath = dirpath.decode(errors="ignore") if isinstance(dirpath, bytes) else str(dirpath)
                    filenames = [
                        f.decode(errors="ignore") if isinstance(f, (bytes, bytearray)) else str(f)
                        for f in filenames
                    ]
                    if watch_dirs:
                        if self._safe_add_watch(dirpath):
                            watched_entries.append(dirpath)
                    if watch_files:
                        for fname in filenames:
                            fpath = os.path.join(dirpath, fname)
                            if os.path.isfile(fpath):
                                if self._safe_add_watch(fpath):
                                    watched_entries.append(fpath)
            else:
                if watch_dirs:
                    if self._safe_add_watch(base):
                        watched_entries.append(base)
                if watch_files:
                    try:
                        for fname in os.listdir(base):
                            fpath = os.path.join(base, fname)
                            if os.path.isfile(fpath):
                                if self._safe_add_watch(fpath):
                                    watched_entries.append(fpath)
                    except Exception as e:
                        self._watch_build_reason = failure_reason(e)
                        self._note_watch_failure(base, self._watch_build_reason)
                        self.log(f"[TRIPWIRE] ⚠ Unable to list {base}: {e}")

        self.log("[TRIPWIRE] WATCH SUMMARY:")
        for path in watched_entries:
            self.log(f"  • {path}")
        self.log(f"[TRIPWIRE] Total watches: {self.watch_count}")

    def _watch_walk_error(self, exc):
        self._watch_build_reason = failure_reason(exc)
        self._note_watch_failure(getattr(exc, "filename", None), self._watch_build_reason)
        if not getattr(self, "_watch_building", False):
            self.progress.block("watch_setup", self._watch_build_reason)

    def _safe_add_watch(self, path):
        """Safely add an inotify watch for the given path, handling errors if any."""

        WATCH_MASK = (
                inotify.constants.IN_MODIFY |
                inotify.constants.IN_CREATE |
                inotify.constants.IN_DELETE |
                inotify.constants.IN_MOVED_TO |
                inotify.constants.IN_MOVED_FROM
        )

        try:
            if isinstance(path, bytes):
                path = path.decode(errors="replace")
            elif not isinstance(path, str):
                path = str(path)

            if self._is_ignored(path):
                return False
            if os.path.islink(path) and not any(entry["path"] == path for entry in self._watch_paths):
                return False
            self._notifier.add_watch(path, mask=WATCH_MASK)
            self.watch_count += 1
            self._note_watch_target(path, "watching")
            return True

        except Exception as e:
            self._watch_build_reason = failure_reason(e)
            self._note_watch_failure(path, self._watch_build_reason)
            if not getattr(self, "_watch_building", False):
                self.progress.block("watch_setup", self._watch_build_reason)
            self.log(f"[WATCH] Failed for {repr(path)}: {e}")
            return False

    def _normalize_watch_paths(self, paths: list):
        """Normalize and clean the given list of paths into absolute paths."""
        normalized = []

        for entry in paths:
            if isinstance(entry, str):
                normalized.append({
                    "path": entry,
                    "recursive": False,
                    "watch_dirs": True,
                    "watch_files": False
                })

            elif isinstance(entry, dict):
                normalized.append({
                    "path": str(entry.get("path")),
                    "recursive": bool(entry.get("recursive", False)),
                    "watch_dirs": bool(entry.get("watch_dirs", True)),
                    "watch_files": bool(entry.get("watch_files", False)),
                })

        return normalized

    def worker(self, config=None, identity:IdentityObject=None):
        """Main worker function handling file monitoring and taking actions."""
        if not self.running:
            return

        self._emit_beacon()
        self.progress.flush()
        interruptible_sleep(self, self._interval)


if __name__ == "__main__":
    agent = Agent()
    agent.boot()
