"""Remove only captured, unchanged vault records after a fresh successful boot."""
from copy import deepcopy
import ipaddress


def deployment_status(record):
    """Describe the original launch receipt, never infer live swarm health."""
    code = record.get("railgun_exit_code")
    if record.get("railgun_pending"):
        if type(code) is int and 0 < code <= 255:
            return f"Failed (exit {code})"
        return "Boot unconfirmed"
    return "Boot confirmed" if type(code) is int and code == 0 else "Saved"


def deployment_choices(records):
    choices = [(key, record) for key, record in records.items() if isinstance(record, dict)]
    return sorted(choices, key=lambda item: (
        not item[1].get("railgun_pending"), str(item[1].get("deployed_at") or "")
    ), reverse=True)


def deployment_stamp(record):
    stamp = str(record.get("deployed_at") or "").strip()
    return stamp.replace("T", " ")[:16] if stamp else "unknown time"


def target(record):
    identity = record.get("railgun_target_identity") or {}
    try:
        return (str(ipaddress.ip_address(identity["host"])), int(identity.get("port", 22)))
    except (ValueError, KeyError, TypeError):
        return None


def prepare_cleanup(vault, deployment_id, enabled):
    records = vault.data.get("deployments", {})
    current = deepcopy(records[deployment_id])
    if current.pop("railgun_pending", None):
        current["railgun_exit_code"] = 0
    candidates = {key: deepcopy(record) for key, record in records.items()
                  if enabled and key != deployment_id and isinstance(record, dict)
                  and not record.get("railgun_pending")
                  and current.get("universe") and record.get("universe") == current["universe"]
                  and target(current) is not None and target(record) == target(current)}
    used = False

    def finish():
        nonlocal used
        if used:
            return 0
        # Never apply to another unlocked vault or to a changed deployment.
        from matrix_gui.modules.vault.services.vault_core_singleton import VaultCoreSingleton
        if VaultCoreSingleton.get() is not vault:
            raise RuntimeError("Original vault is no longer active")
        removed = []
        def transform(latest):
            if latest.get(deployment_id) != current:
                raise RuntimeError("Current deployment changed during launch")
            removed.extend(key for key, record in candidates.items() if latest.get(key) == record)
            for key in removed:
                del latest[key]
            return latest
        if not vault.transform_section("deployments", transform):
            raise RuntimeError("Vault rejected deployment cleanup")
        used = True
        return len(removed)
    return finish


def track_attempt(vault, deployment_id, record):
    """Resolve a staged attempt without changing other deployment records."""
    expected = deepcopy(record)

    def finish(*, confirmed, failure_code=None):
        from matrix_gui.modules.vault.services.vault_core_singleton import VaultCoreSingleton
        if failure_code is not None and (
                confirmed or type(failure_code) is not int or not 1 <= failure_code <= 255):
            raise ValueError("Invalid Railgun failure receipt")
        if VaultCoreSingleton.get() is not vault:
            raise RuntimeError("Original vault is no longer active")

        def transform(records):
            if records.get(deployment_id) != expected:
                raise RuntimeError("Deployment record changed during launch")
            if confirmed:
                records[deployment_id].pop("railgun_pending")
                records[deployment_id]["railgun_exit_code"] = 0
            elif failure_code is not None:
                # Keep the recovery material out of successful-boot cleanup.
                records[deployment_id]["railgun_exit_code"] = failure_code
            else:
                del records[deployment_id]
            return records

        if not vault.transform_section("deployments", transform):
            raise RuntimeError("Vault rejected deployment outcome update")

    return finish
