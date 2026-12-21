"""Passive hive.alert listener. Its ordinary agent log is the journal."""
import os
import re
import sys
import unicodedata

for _path in (os.getenv("SITE_ROOT"), os.getenv("AGENT_PATH")):
    if _path:
        sys.path.insert(0, _path)

from core.python_core.boot_agent import BootAgent
from core.python_core.mixin.reflex_service import serve_reflex
from core.python_core.class_lib.logging.logger import Logger
from core.python_core.class_lib.packet_delivery.utility.encryption.utility.identity import IdentityObject


def _text(value, limit):
    """Keep each alert on one line, including in Phoenix's plain text view."""
    if not isinstance(value, str):
        return ""
    sample = value[:8192]
    clean = "".join(" " if unicodedata.category(c) in {"Cc", "Cf", "Cs"} else c
                    for c in sample)
    clean = Logger.redact_text(" ".join(clean.split()))
    if len(clean) > limit or len(sample) < len(value):
        return clean[:limit] + "…"
    return clean


class Agent(BootAgent):
    AGENT_VERSION = "1.0.0"

    def post_boot(self):
        self.log(f"Alert Recorder v{self.AGENT_VERSION} ready for hive.alert (log only).")

    def cmd_reflex_summary(self, content, packet, identity=None):
        # Counts only, scoped to this recorder process. Never expose raw alert text.
        def observe():
            return dict(getattr(self, "_reflex_counts", self._empty_counts()))
        return serve_reflex(self, content, identity, "alerts.summary", observe)

    @staticmethod
    def _empty_counts():
        return dict(info=0, warning=0, critical=0, other=0)

    def cmd_send_alert_msg(self, content, packet, identity: IdentityObject = None):
        # Only the receiver's verified identity can attribute this hop.
        sender = None
        if isinstance(identity, IdentityObject) and identity.has_verified_identity():
            sender = identity.get_sender_uid()
        if not isinstance(sender, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", sender):
            self.log("[HIVE.ALERT] sender=unknown verified=false body omitted")
            return

        prefix = f"[HIVE.ALERT] sender={sender} verified=true"
        if not isinstance(content, dict):
            self.log(f"{prefix} invalid alert content")
            return

        # Forensic Detective places the trigger and incident ID in the embed.
        embed = content.get("embed_data")
        if not isinstance(embed, dict):
            embed = {}
        level = _text(content.get("level"), 24) or "unspecified"
        if not hasattr(self, "_reflex_counts"):
            self._reflex_counts = self._empty_counts()
        bucket = level.lower()
        self._reflex_counts[bucket if bucket in self._reflex_counts else "other"] += 1
        details = [f"{prefix} level={level}"]
        for key, value in (("cause", content.get("cause")), ("title", embed.get("title")),
                           ("footer", embed.get("footer"))):
            text = _text(value, 160)
            if text:
                details.append(f"{key}={text}")
        message = (_text(embed.get("description"), 2048)
                   or _text(content.get("msg"), 2048)
                   or _text(content.get("formatted_msg"), 2048)
                   or "[no message]")
        self.log(" | ".join([*details, f"message={message}"]))


if __name__ == "__main__":
    Agent().boot()
