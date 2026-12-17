"""Collect per-agent health and prepare recorder-only restart observations."""
from core.python_core.class_lib.time_utils.heartbeat_checker import check_heartbeats
from core.python_core.utils.analyze_spawn_records import scan_spawns


def _heartbeat(comm_path, uid, open_zone, timeout):
    try:
        with open_zone(uid, "hello.moto") as fd:
            result = check_heartbeats(comm_path, uid, timeout, directory_fd=fd)
    except (OSError, ValueError) as exc:
        result = {"threads": {}, "meta": {"error_success": 1, "error": type(exc).__name__}}
    meta = result["meta"]
    summary = {
        "thread_count": meta.get("thread_count", 0),
        "latest_delta": round(meta.get("latest_delta", 0), 1),
        "last_seen_any": meta.get("last_seen_any"),
        "error": meta.get("error"),
        "error_success": meta.get("error_success"),
    }
    threads = {}
    display = []
    for name, info in result["threads"].items():
        row = {key: info.get(key, "-") for key in ("status", "timeout", "sleep_for", "wake_due")}
        row["delta"] = round(info["delta"], 1)
        display.append(dict(row, thread=name))
        threads[name] = dict(row, last_seen=info["last_seen"])
    if summary["error_success"]:
        threads = {"error": f"❌ {summary['error']}"}
    return summary, threads, display


def refresh(tree, comm_path, open_zone, now, timeout=0, threshold=3, window=60):
    """Update the existing Phoenix tree fields and return only observed transitions."""
    changes = []
    for node in tree.walk_tree(tree.root):
        uid = node.get("universal_id")
        if not uid:
            continue
        summary, threads, display = _heartbeat(comm_path, uid, open_zone, timeout)
        try:
            with open_zone(uid, "spawn") as fd:
                spawn = scan_spawns(fd, now, threshold, window)
        except (OSError, ValueError):
            spawn = {"count": 0, "latest_timestamp": None, "flip_tripping": None, "spawn_info": []}

        previous = (node.get("agent_status") or {}).get("spawn") or {}
        was_active = previous.get("last_known_flip", previous.get("flip_tripping") is True)
        active = spawn["flip_tripping"]
        if active is None:
            # A missing or partial observation cannot establish recovery.
            spawn["last_known_flip"] = was_active
        elif active != was_active:
            state = "detected" if active else "window cleared"
            changes.append({
                "cause": "Matrix spawn monitor",
                "level": "warning" if active else "info",
                "msg": (f"Flip-tripping {state} for {uid}. "
                        f"{spawn['recent_count']} spawns in the last {window}s (threshold {threshold})."),
            })
        if active:
            spawn["note"] = "flip-tripping detected"

        records = spawn.pop("spawn_info")
        node["agent_status"] = {"checked_at": now, "threads": threads, "spawn": spawn}
        node.setdefault("meta", {}).update({
            "threads": display, "summary": summary, "spawn": spawn["count"],
            "flipping": active, "name": node.get("name", uid), "universal_id": uid,
            "spawn_info": records,
        })
    return changes


def record_changes(agent, changes):
    """Called after tree commit. Normal alert relays do not subscribe to this role."""
    for endpoint in agent.get_nodes_by_role("hive.recorder.spawn"):
        for content in changes:
            packet = agent.get_delivery_packet("standard.command.packet")
            packet.set_data({"handler": endpoint.get_handler(), "content": content})
            agent.pass_packet(packet, endpoint.get_universal_id())
