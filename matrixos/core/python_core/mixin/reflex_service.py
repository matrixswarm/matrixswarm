"""Reusable, fail-closed service gate. Only trust the authenticated immediate hop."""
import re
import time

from core.python_core.class_lib.packet_delivery.utility.encryption.utility.identity import IdentityObject


def approved_sender(identity, allowed):
    if not isinstance(identity, IdentityObject) or not identity.has_verified_identity():
        return None
    uid = identity.get_sender_uid()
    if (isinstance(allowed, (list, tuple, set)) and isinstance(uid, str)
            and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", uid) and uid in allowed):
        return uid
    return None


def serve_reflex(agent, content, identity, operation, observe):
    """One fixed job per handler. Call observe only after authentication and authorization."""
    allowed = agent.tree_node.get("config", {}).get("reflex_callers", [])
    uid = approved_sender(identity, allowed)
    if not uid or not isinstance(content, dict) or set(content) != {
            "request_id", "issued_at", "target", "boot_id", "operation"}:
        return
    rid = content["request_id"]
    now = time.time()
    if (content["operation"] != operation or content["target"] != agent.command_line_args["universal_id"]
            or content["boot_id"] != agent.path_resolution["reboot_uuid"]
            or type(content["issued_at"]) is not int or not now - 60 <= content["issued_at"] <= now + 5
            or not isinstance(rid, str) or not re.fullmatch("[a-f0-9]{32}", rid)):
        return
    # Packet listener serializes handler invocations.
    recent = {key: expiry for key, expiry in getattr(agent, "_reflex_recent", {}).items() if expiry > now}
    if (uid, rid) in recent or len(recent) >= 256:
        return
    recent[uid, rid] = now + 70
    agent._reflex_recent = recent
    data = agent.get_delivery_packet("standard.general.json.packet")
    data.set_data({"request_id": rid, "operation": operation, "result": observe()})
    command = agent.get_delivery_packet("standard.command.packet")
    command.set_data({"handler": "cmd_reflex_result"})
    command.set_packet(data, "content")
    command.set_auto_fill_sub_packet(False)
    return agent.pass_packet(command, uid)
