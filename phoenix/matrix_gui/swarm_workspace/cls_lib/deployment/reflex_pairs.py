"""Bind Registry grants to specific recipients in the compiled directive only."""
from .exceptions.manual_constraint_failure import ManualConstraintFailure

TARGETS = {"system.health": "system_health", "alerts.summary": "alert_recorder",
           "directory.check": "directory_integrity"}


def bind_reflex_pairs(root):
    def flatten(node):
        yield node
        for child in node["children"]:
            yield from flatten(child)

    nodes = list(flatten(root))
    bridges = [n for n in nodes if n["name"] == "directory_reflex"]
    if not bridges:
        return
    by_uid = {n["universal_id"]: n for n in nodes}
    if len(nodes) != len(by_uid):
        raise ManualConstraintFailure("Reflex requires distinct agent UIDs.")
    used = set()
    for bridge in bridges:
        policy = bridge["config"]["security"]["reflex_pair"]
        if not policy["enabled"]:
            continue
        pair = policy["public"]["pair"]
        if pair in used:
            raise ManualConstraintFailure("Only one active Directory Reflex may own a pairing.")
        used.add(pair)
        for job, uid in policy["routes"].items():
            target = by_uid.get(uid)
            if not target or target["name"] != TARGETS[job]:
                raise ManualConstraintFailure(f"Assign {job} to a deployed {TARGETS[job]} UID in Registry.")
            field = "allowed_requesters" if job == "directory.check" else "reflex_callers"
            callers = target["config"].setdefault(field, [])
            if not isinstance(callers, list):
                raise ManualConstraintFailure("Invalid Reflex recipient allowlist.")
            if bridge["universal_id"] not in callers:
                callers.append(bridge["universal_id"])
            if len(callers) > 32:
                raise ManualConstraintFailure("Too many approved requesters on a Reflex recipient.")
