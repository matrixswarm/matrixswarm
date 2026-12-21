"""Session-scoped routing state for the cockpit, separate from alert delivery.

The signed transport hello installs a pending ticket before publishing reachability.
Only Matrix handles the sealed session command. The ticket and revision identify
a return route, never a user, a command target or a right to inspect an alert.
"""
from pathlib import Path
import json
import os
import re
import tempfile
import time
import uuid


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None


def valid_session(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _path(folder, sid):
    if not valid_session(sid):
        raise ValueError("Invalid session")
    return Path(folder) / (".updates-" + sid)


def _write(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".pending-")
    try:
        with os.fdopen(fd, "w", encoding="ascii") as out:
            json.dump(data, out, separators=(",", ":"))
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _read(folder, sid):
    """None is a legacy transport, invalid state always fails closed."""
    if not valid_session(sid):
        return None
    try:
        with _path(folder, sid).open("r", encoding="ascii") as src:
            value = json.loads(src.read(1024))
        if (isinstance(value, dict) and valid_id(value.get("ticket"))
                and type(value.get("sequence")) is int
                and (value.get("mode") == "pending" or (
                    value.get("mode") in ("live", "once") and valid_id(value.get("ref"))))):
            return value
    except FileNotFoundError:
        return None
    except (ValueError, OSError):
        pass
    return {"mode": "invalid"}


def register(folder, sid, ticket, *, reset=False):
    """Called after authenticated hello. Heartbeats never grant subscriptions."""
    if ticket is None:
        return _read(folder, sid) is None
    if not valid_id(ticket) or not valid_session(sid):
        return False
    state = _read(folder, sid)
    if state is not None:
        if state.get("ticket") != ticket:
            return False
        if not reset:
            return True
    _write(_path(folder, sid), dict(ticket=ticket, sequence=(state or {}).get("sequence", 0), mode="pending"))
    return True


def retire(folder, sid):
    if valid_session(sid):
        _path(folder, sid).unlink(missing_ok=True)


def folder(agent, relay):
    return Path(agent.path_resolution["comm_path"]) / relay / "broadcast"


def current(agent, relay, sid):
    return _read(folder(agent, relay), sid)


def subscribe(agent, relay, command):
    """Call under the Matrix lifecycle lock, after verifying the return route."""
    if not isinstance(command, dict) or set(command) != {"session_id", "ticket", "sequence", "mode", "ref"}:
        return False
    sid = command["session_id"]
    if (not valid_session(sid) or not valid_id(command["ticket"]) or not valid_id(command["ref"])
            or type(command["sequence"]) is not int or not 0 < command["sequence"] < 2**53
            or command["mode"] not in ("live", "once")):
        return False
    location = folder(agent, relay)
    old = _read(location, sid)
    if (not old or old.get("ticket") != command["ticket"] or command["sequence"] <= old["sequence"]
            or old.get("ref") == command["ref"]):
        return False
    _write(_path(location, sid), command)
    return True


def matches(agent, relay, sid, ref, mode=None):
    if not valid_id(ref) or not valid_session(sid):
        return False
    state = current(agent, relay, sid)
    if not state or state.get("ref") != ref or mode and state.get("mode") != mode:
        return False
    try:
        return time.time() - (folder(agent, relay) / ("connected.flag." + sid)).stat().st_mtime < 900
    except OSError:
        return False


def forward(agent, packet):
    """Reject stale routine frames at the final relay, before any fanout."""
    data = packet.get_packet() if hasattr(packet, "get_packet") else packet
    if not isinstance(data, dict):
        return False
    if "updates_ref" not in data:
        return True  # Existing authenticated alerts and ordinary RPCs are independent.
    return matches(agent, agent.command_line_args["universal_id"], data.get("session_id"), data["updates_ref"])
