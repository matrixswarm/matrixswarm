"""Fail-closed builders for MatrixOS SSH launch commands."""

import base64
import hashlib
import json
import posixpath
import re
import shlex


_SAFE_REMOTE_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_SAFE_LINUX_USER = re.compile(r"[a-z_][a-z0-9_-]{0,30}\Z")
_ALLOWED_BOOT_FLAGS = {
    "--clean",
    "--debug",
    "--reboot",
    "--reboot-new",
    "--rug-pull",
    "--protect-memory",
}
_WATCHDOG_SERVICE_BY_AGENT = {
    "apache_watchdog": "httpd",
    "nginx_watchdog": "nginx",
    "redis_watchdog": "redis",
    "mysql_watchdog": "mysqld",
}
_ALLOWED_WATCHDOG_UNITS = {
    "apache2.service",
    "httpd.service",
    "mariadb.service",
    "mysqld.service",
    "nginx.service",
    "redis.service",
}
_ALLOWED_LOG_SCOPE_ROOTS = (
    "/var/log/apache2",
    "/var/log/httpd",
    "/var/log/mariadb",
    "/var/log/mysql",
    "/var/log/nginx",
    "/var/log/redis",
)
_ALLOWED_EXACT_LOG_FILES = {
    "/var/log/auth.log",
    "/var/log/dovecot.log",
    "/var/log/fail2ban.log",
    "/var/log/mail.log",
    "/var/log/maillog",
    "/var/log/messages",
    "/var/log/mysqld.log",
    "/var/log/secure",
    "/var/log/syslog",
}
_WATCHDOG_LOG_TARGETS = {
    "apache_watchdog": ("/var/log/apache2", "/var/log/httpd"),
    "nginx_watchdog": ("/var/log/nginx",),
    "mysql_watchdog": (
        "/var/log/mariadb",
        "/var/log/mysql",
        "/var/log/mysqld.log",
    ),
    "redis_watchdog": ("/var/log/redis",),
}
_FORENSIC_LOG_TARGETS = tuple(
    dict.fromkeys(
        path
        for targets in _WATCHDOG_LOG_TARGETS.values()
        for path in targets
    )
)
_RUNTIME_CAPABILITY_FIELDS = {
    "watchdog_services",
    "gatekeeper_secure_log",
    "wordpress",
    "quarantine",
    "guard_reads",
    "watch_checks",
    "mcp_worker",
    "log_read_scopes",
    "log_read_files",
}
MAX_BOOT_ENVELOPE_BYTES = 16 * 1024 * 1024
_BOOT_BUNDLE_FIELDS = {"nonce", "tag", "ciphertext"}
_MATRIXD_STDIN_PROBE = (
    "HELP=$(/matrix/.venv/bin/python3 /matrix/scripts/matrixd boot --help 2>&1); "
    "if printf '%s' \"$HELP\" | grep -F -- '--directive-stdin' >/dev/null "
    "&& printf '%s' \"$HELP\" | grep -F -- '--protect-memory' >/dev/null; "
    "then exit 0; else exit 65; fi"
)


def encode_boot_envelope(encrypted_bundle, swarm_key_b64):
    """Serialize one bounded, encrypted MatrixD boot payload for SSH stdin."""
    if not isinstance(encrypted_bundle, dict):
        raise ValueError("Encrypted directive bundle must be an object")
    if set(encrypted_bundle) != _BOOT_BUNDLE_FIELDS:
        raise ValueError("Encrypted directive bundle has unexpected fields")
    for field in sorted(_BOOT_BUNDLE_FIELDS):
        value = encrypted_bundle.get(field)
        if not isinstance(value, str) or not value:
            raise ValueError(f"Encrypted directive {field} is required")
        try:
            base64.b64decode(value, validate=True)
        except (ValueError, TypeError) as error:
            raise ValueError(
                f"Encrypted directive {field} is not valid Base64"
            ) from error

    key_text = str(swarm_key_b64 or "").strip()
    try:
        decoded_key = base64.b64decode(key_text, validate=True)
    except (ValueError, TypeError) as error:
        raise ValueError("Vault swarm key is not valid Base64") from error
    if not 16 <= len(decoded_key) <= 64:
        raise ValueError("Vault swarm key has an invalid length")

    payload = json.dumps(
        {
            "version": 1,
            "encrypted_bundle": encrypted_bundle,
            "swarm_key": key_text,
        },
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    if len(payload) > MAX_BOOT_ENVELOPE_BYTES:
        raise ValueError("Encrypted boot envelope exceeds the 16 MiB limit")
    return payload


def send_boot_envelope(channel, encrypted_bundle, swarm_key_b64, *, check_cancel=None):
    """Send a boot envelope once, then close only the SSH write direction."""
    payload = encode_boot_envelope(encrypted_bundle, swarm_key_b64)
    if check_cancel is None:
        channel.sendall(payload)
    else:
        import time
        import socket
        deadline = time.monotonic() + 60
        channel.settimeout(0.5)
        offset = 0
        while offset < len(payload):
            check_cancel()
            if time.monotonic() >= deadline:
                raise TimeoutError("Boot envelope upload timed out")
            try:
                sent = channel.send(payload[offset:offset + 32768])
            except socket.timeout:
                continue
            if sent <= 0:
                raise ConnectionError("SSH channel closed during boot upload")
            offset += sent
        check_cancel()
    channel.shutdown_write()
    return len(payload)


def verify_remote_matrixd_stdin(client, timeout=30):
    """Fail before secret transfer when remote MatrixD lacks sealed stdin boot."""
    _stdin, stdout, stderr = client.exec_command(
        _MATRIXD_STDIN_PROBE, timeout=timeout
    )
    output = stdout.read(4_097)
    error = stderr.read(4_097)
    status = stdout.channel.recv_exit_status()
    if len(output) > 4_096 or len(error) > 4_096:
        raise RuntimeError("Remote MatrixD capability probe exceeded its limit")
    if status != 0:
        raise RuntimeError(
            "Remote MatrixOS update required: matrixd does not support "
            "sealed --directive-stdin and --protect-memory boot"
        )
    return True


def validate_remote_token(value, label):
    """Return a conservative command token or reject it before SSH use."""
    cleaned = str(value or "").strip()
    if not _SAFE_REMOTE_TOKEN.fullmatch(cleaned):
        raise ValueError(
            f"{label} must contain only letters, numbers, '.', '_', or '-' "
            "and be no longer than 128 characters"
        )
    return cleaned


def quote_remote_argument(value, label):
    """Validate required shell data and return its POSIX-quoted form."""
    cleaned = str(value or "").strip()
    if not cleaned:
        raise ValueError(f"{label} is required")
    if any(control in cleaned for control in ("\x00", "\r", "\n")):
        raise ValueError(f"{label} contains a forbidden control character")
    return shlex.quote(cleaned)


def validate_linux_user(value, label="Linux user"):
    """Validate a conservative, non-root Linux service-account name."""
    cleaned = str(value or "").strip()
    if not _SAFE_LINUX_USER.fullmatch(cleaned):
        raise ValueError(
            f"{label} must start with a lowercase letter or '_', contain only "
            "lowercase letters, numbers, '_' or '-', and be at most 31 characters"
        )
    if not cleaned.startswith("matrix-"):
        raise ValueError(f"{label} must be a dedicated 'matrix-' service account")
    return cleaned


def default_linux_user(universe):
    """Create a stable service-account suggestion from a universe name."""
    universe = validate_remote_token(universe, "Universe name")
    slug = re.sub(r"[^a-z0-9_-]+", "-", universe.lower()).strip("-_")
    if not slug:
        slug = "universe"
    candidate = f"matrix-{slug}"
    if len(candidate) > 31:
        digest = hashlib.sha256(universe.encode("utf-8")).hexdigest()[:6]
        candidate = f"{candidate[:24].rstrip('-_')}-{digest}"
    return validate_linux_user(candidate)


def _walk_agent_nodes(node):
    """Yield agent dictionaries from a compiled directive tree."""
    if isinstance(node, dict):
        if node.get("enabled", True) is not True:
            return
        if node.get("name"):
            yield node
            yield from _walk_agent_nodes(node.get("children"))
        else:
            yield from _walk_agent_nodes(node.get("agents"))
    elif isinstance(node, list):
        for value in node:
            yield from _walk_agent_nodes(value)


def validate_quarantine_root(path, kind="file"):
    """Never repair a malformed path into a privileged scope."""
    if not isinstance(path, str) or len(path) > 512 or not path.startswith("/"):
        raise ValueError("A quarantine root must be an absolute web path up to 512 characters")
    parts = path[1:].split("/")
    if (kind not in ("file", "plugin")
            or len(parts) < 3
            or not ((parts[0] == "sites" and parts[2] == "public_html")
                    or parts[:2] == ["var", "www"])
            or any(not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,254}", p) for p in parts)):
        raise ValueError("Quarantine roots must be /sites/<site>/public_html or /var/www/<site>, or below")
    if kind == "plugin" and (len(parts) < 5 or parts[-2:] != ["wp-content", "plugins"]):
        raise ValueError("WordPress plugin directory must end in /wp-content/plugins")
    return path


def _guard_reads(entries):
    """Only explicit, bounded web directory requests can reach the ACL helper."""
    if not isinstance(entries, list) or len(entries) > 32:
        raise ValueError("Expected up to 32 guard directories")
    result = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"uid", "kind", "path", "recursive", "files"}:
            raise ValueError("Invalid monitoring request")
        uid, kind = entry["uid"], entry["kind"]
        if not isinstance(uid, str) or not _SAFE_REMOTE_TOKEN.fullmatch(uid) or kind not in ("watch", "plugin"):
            raise ValueError("Invalid monitoring agent")
        if any(type(entry[key]) is not bool for key in ("recursive", "files")):
            raise ValueError("Invalid monitoring flags")
        if kind == "plugin" and not (entry["recursive"] and entry["files"]):
            raise ValueError("Plugin monitoring requires recursive file access")
        validate_quarantine_root(entry["path"], "plugin" if kind == "plugin" else "file")
        if entry not in result:
            result.append(dict(entry))
    return result


def _quarantine_public_key(value, *, private=False):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    if not isinstance(value, str) or len(value) > 8192:
        raise ValueError("Quarantine requires dedicated agent packet signing keys")
    try:
        pem = value.replace("\\n", "\n").encode("ascii")
        if private:
            key = serialization.load_pem_private_key(pem, password=None).public_key()
        else:
            key = serialization.load_pem_public_key(pem)
    except (ValueError, TypeError):
        raise ValueError("Invalid quarantine packet signing key") from None
    if not isinstance(key, rsa.RSAPublicKey) or not 2048 <= key.key_size <= 4096:
        raise ValueError("Quarantine requires 2048–4096 bit RSA packet signing keys")
    return key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("ascii")


def _validate_quarantine(grants):
    if not isinstance(grants, list) or len(grants) > 16:
        raise ValueError("Expected a list of up to 16 quarantine grants")
    seen = set()
    keys = set()
    result = []
    for grant in grants:
        if not isinstance(grant, dict) or set(grant) != {
            "uid", "kind", "roots", "agent_pubkey", "operator_pubkey"
        }:
            raise ValueError("Invalid quarantine grant fields")
        uid, roots, kind = grant["uid"], grant["roots"], grant["kind"]
        if (not isinstance(uid, str)
                or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}", uid)
                or uid in seen):
            raise ValueError("Invalid or duplicate quarantine agent ID")
        seen.add(uid)
        if not isinstance(roots, list) or not 1 <= len(roots) <= 16 or (kind == "plugin" and len(roots) != 1):
            raise ValueError("Expected 1–16 Tripwire roots or one WordPress plugin root")
        roots = [validate_quarantine_root(path, kind) for path in roots]
        if len(set(roots)) != len(roots):
            raise ValueError("Duplicate quarantine root")
        agent = _quarantine_public_key(grant["agent_pubkey"])
        operator = _quarantine_public_key(grant["operator_pubkey"])
        if agent == operator or agent in keys or operator in keys:
            raise ValueError("Use distinct agent and operator signing keys for every guard")
        keys.update((agent, operator))
        result.append(dict(uid=uid, kind=kind, roots=roots, agent_pubkey=agent, operator_pubkey=operator))
    return result


def _quarantine_grant(node, kind, roots):
    security = node["config"].get("security")
    signing = security.get("signing") if isinstance(security, dict) else None
    if not isinstance(signing, dict):
        raise ValueError("Enable packet signing before requesting quarantine")
    return {
        "uid": node.get("universal_id"), "kind": kind, "roots": roots,
        "agent_pubkey": _quarantine_public_key(signing.get("privkey"), private=True),
        "operator_pubkey": _quarantine_public_key(signing.get("remote_pubkey")),
    }


def _wordpress_capability(config):
    root = config.get("snapshot_root", "")
    if type(config.get("use_agent_snapshots", False)) is not bool or (root and config.get("use_agent_snapshots")):
        raise ValueError("Choose either a WordPress snapshot root or agent storage")
    plugin_dir = config.get("plugin_dir", "/var/www/html/wp-content/plugins")
    if isinstance(plugin_dir, str) and plugin_dir.startswith("/var/www/"):
        # Legacy monitor-only locations are read-only. The separate quarantine
        # grant always requires the stricter /wp-content/plugins suffix.
        checked = _managed_path(plugin_dir, "WordPress plugin directory", "/var/www")
        if checked != plugin_dir.rstrip("/"):
            raise ValueError("Invalid WordPress plugin directory")
    else:
        checked = validate_quarantine_root(plugin_dir, "plugin")
    return {
        "plugin_dir": checked,
        "snapshot_root": _managed_path(root, "WordPress snapshot root", "/opt/swarm") if root else "",
    }


def _wordpress_sites(value):
    # Older deployments store one object. Check every site in a multi-guard swarm.
    return value if isinstance(value, list) else ([value] if value else [])


def deployment_runtime_capabilities(record):
    """The saved deployment tree omits directive configuration and signing material."""
    saved = record.get("runtime_capabilities")
    if saved:
        return validate_runtime_capabilities(saved)
    agents = record.get("agents")
    if not agents:
        return {}
    derived = derive_runtime_capabilities(agents)
    if derived.get("quarantine") or derived.get("guard_reads"):
        raise ValueError("Redeploy to approve guard permissions before use")
    return derived


def _systemd_unit(value):
    """Return a sudoers-safe systemd unit from the strict watchdog allowlist."""
    unit = str(value or "").strip()
    if not unit.endswith(".service"):
        unit += ".service"
    if unit not in _ALLOWED_WATCHDOG_UNITS:
        raise ValueError(f"Unsupported watchdog systemd unit: {unit}")
    return unit


def _managed_path(value, label, allowed_root):
    """Validate an absolute capability path beneath one fixed system root."""
    cleaned = str(value or "").strip()
    if not cleaned or any(ord(ch) < 32 for ch in cleaned):
        raise ValueError(f"{label} is required and must not contain controls")
    normalized = posixpath.normpath(cleaned)
    root = posixpath.normpath(allowed_root)
    if not normalized.startswith(root.rstrip("/") + "/"):
        raise ValueError(f"{label} must be beneath {root}")
    return normalized


def _log_read_target(value, label="Log path"):
    """Map one configured log path to a bounded directory scope or exact file."""
    cleaned = str(value or "").strip()
    if not cleaned or any(ord(ch) < 32 for ch in cleaned):
        raise ValueError(f"{label} is required and must not contain controls")
    normalized = posixpath.normpath(cleaned)
    if not normalized.startswith("/"):
        raise ValueError(f"{label} must be an absolute path")
    for root in _ALLOWED_LOG_SCOPE_ROOTS:
        if normalized == root or normalized.startswith(root + "/"):
            return "scope", root
    if normalized in _ALLOWED_EXACT_LOG_FILES:
        return "file", normalized
    raise ValueError(
        f"{label} is outside the approved service-log allowlist: {normalized}"
    )


def validate_service_log_path(value, label="Log path"):
    """Validate editor input against the same log policy used by deployment."""
    _log_read_target(value, label)
    return posixpath.normpath(str(value).strip())


def _append_log_target(scopes, files, value, label="Log path"):
    kind, path = _log_read_target(value, label)
    target = scopes if kind == "scope" else files
    if path not in target:
        target.append(path)


def describe_runtime_capabilities(capabilities):
    """Return stable, non-secret descriptions of Railgun-managed grants."""
    data = validate_runtime_capabilities(capabilities)
    grants = []
    for unit in data["watchdog_services"]:
        grants.append(f"SUDO restart {unit}")
    if data["gatekeeper_secure_log"]:
        grants.append("READ SSH authentication log")
    for path in data["log_read_scopes"]:
        grants.append(f"READ {path}/**")
    for path in data["log_read_files"]:
        if path not in {"/var/log/secure", "/var/log/auth.log"} or not data["gatekeeper_secure_log"]:
            grants.append(f"READ {path}")
    managed = set()
    for entry in data.get("guard_reads", []):
        if entry["kind"] == "plugin":
            managed.add(entry["path"])
        grants.append(f"READ/TRAVERSE shared account directory {entry['path']} ({entry['uid']})"[:512])
    for wordpress in _wordpress_sites(data["wordpress"]):
        for field, access in (("plugin_dir", "READ"), ("snapshot_root", "READ/WRITE")):
            if not wordpress[field] or wordpress[field] in managed:
                continue
            line = f"REQUIRES operator-provisioned {access} {wordpress[field]}/**"
            # Matrix accepts at most 512 characters per boot attestation line.
            grants.append(line if len(line) <= 512 else line[:490] + "..." + line[-19:])
    for grant in data.get("quarantine", []):
        label = f"SUDO quarantine {grant['kind']} for {grant['uid']}"
        summary = f"{label} under {', '.join(grant['roots'])}"
        grants.append(summary if len(summary) <= 512 else f"{label} under {len(grant['roots'])} approved roots")
    if data["mcp_worker"]:
        grants.append("SUDO fixed matrix-mcp-launch wrapper (isolated account)")
    return grants


def describe_universe_teardown_grant(universe):
    """Describe the exact control-plane cleanup grant for one universe."""
    universe = validate_remote_token(universe, "Universe name")
    return (
        f"SUDO teardown {universe} directive/key; optional runtime/static trees"
    )


def encode_runtime_capability_manifest(capabilities, *, universe=None):
    """Encode a public capability attestation for Matrix's boot log."""
    grants = describe_runtime_capabilities(capabilities)
    if universe is not None:
        grants.append(describe_universe_teardown_grant(universe))
    payload = json.dumps(
        {"version": 1, "grants": grants},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return base64.b64encode(payload).decode("ascii")


def derive_runtime_capabilities(agent_tree):
    """Derive the least privileges required by enabled agents in a directive."""
    services = []
    gatekeeper_secure_log = False
    sites = []
    quarantine = []
    reads = []
    watch_checks = []
    mcp_worker = False
    log_read_scopes = []
    log_read_files = []

    for node in _walk_agent_nodes(agent_tree):
        if node.get("enabled") is False:
            continue
        name = node.get("name")
        config = node.get("config") or {}

        if name in _WATCHDOG_SERVICE_BY_AGENT:
            service = config.get(
                "service_name", _WATCHDOG_SERVICE_BY_AGENT[name]
            )
            unit = _systemd_unit(service)
            if unit not in services:
                services.append(unit)
            for path in _WATCHDOG_LOG_TARGETS.get(name, ()):
                _append_log_target(
                    log_read_scopes,
                    log_read_files,
                    path,
                    f"{name} diagnostic log",
                )
        elif name == "gatekeeper":
            gatekeeper_secure_log = True
            for path in (
                config.get("log_path"),
                "/var/log/secure",
                "/var/log/auth.log",
            ):
                if path:
                    _append_log_target(
                        log_read_scopes,
                        log_read_files,
                        path,
                        "Gatekeeper log path",
                    )
        elif name == "site_sentinel":
            traffic = config.get("traffic") or {}
            if traffic.get("enabled", True):
                for path in traffic.get("access_logs", ()):
                    _append_log_target(
                        log_read_scopes,
                        log_read_files,
                        path,
                        "Site Sentinel access log",
                    )
        elif name == "log_health":
            path = config.get("log_path")
            if path:
                _append_log_target(
                    log_read_scopes,
                    log_read_files,
                    path,
                    "Log Health path",
                )
        elif name == "log_watcher":
            collectors = config.get("collectors") or {}
            if isinstance(collectors, dict):
                for collector_name, collector in collectors.items():
                    if not isinstance(collector, dict):
                        continue
                    for path in collector.get("paths", ()):
                        _append_log_target(
                            log_read_scopes,
                            log_read_files,
                            path,
                            f"Log Watcher {collector_name} path",
                        )
        elif name == "forensic_detective":
            # The detective dynamically selects a service investigator from
            # incoming reports, so its bounded maximum is every supported
            # service-log family. Kernel dmesg remains deliberately ungranted.
            for path in _FORENSIC_LOG_TARGETS:
                _append_log_target(
                    log_read_scopes,
                    log_read_files,
                    path,
                    "Forensic Detective diagnostic log",
                )
        elif name == "tripwire_lite":
            for watch in config.get("watch_paths") or ():
                if isinstance(watch, str):
                    watch = {"path": watch}
                if not isinstance(watch, dict):
                    continue
                if type(watch.get("grant_read", False)) is not bool:
                    raise ValueError("Tripwire grant_read must be a boolean")
                if watch.get("grant_read"):
                    reads.append(dict(uid=node.get("universal_id"), kind="watch", path=watch.get("path"),
                                      recursive=watch.get("recursive", False), files=watch.get("watch_files", False)))
                elif len(watch_checks) < 32:
                    # Non-web and legacy paths stay with Tripwire's runtime diagnostics.
                    try:
                        path = validate_quarantine_root(watch.get("path"))
                    except ValueError:
                        continue
                    if path not in watch_checks:
                        watch_checks.append(path)
            roots = config.get("quarantine_roots", [])
            if not isinstance(roots, list):
                raise ValueError("Tripwire quarantine_roots must be a list")
            if roots:
                quarantine.append(_quarantine_grant(node, "file", roots))
        elif name == "wordpress_plugin_guard":
            wordpress = _wordpress_capability(config)
            sites.append(wordpress)
            if type(config.get("grant_read", False)) is not bool:
                raise ValueError("WordPress grant_read must be a boolean")
            if config.get("grant_read"):
                reads.append(dict(uid=node.get("universal_id"), kind="plugin",
                                  path=config.get("plugin_dir", wordpress["plugin_dir"]), recursive=True, files=True))
            enabled = config.get("quarantine_service", False)
            if type(enabled) is not bool:
                raise ValueError("WordPress quarantine_service must be a boolean")
            if enabled:
                path = validate_quarantine_root(config.get("plugin_dir", wordpress["plugin_dir"]), "plugin")
                quarantine.append(_quarantine_grant(node, "plugin", [path]))
        elif name == "mcp_reflex":
            mcp_worker = True

    return {
        "watchdog_services": services,
        "gatekeeper_secure_log": gatekeeper_secure_log,
        "wordpress": sites[0] if len(sites) == 1 else sites or None,
        **({"watch_checks": watch_checks} if watch_checks else {}),
        **({"guard_reads": _guard_reads(reads)} if reads else {}),
        **({"quarantine": _validate_quarantine(quarantine)} if quarantine else {}),
        "mcp_worker": mcp_worker,
        "log_read_scopes": log_read_scopes,
        "log_read_files": log_read_files,
    }


def validate_runtime_capabilities(capabilities):
    """Validate persisted capability metadata before assembling a root script."""
    data = capabilities or {}
    if not isinstance(data, dict):
        raise ValueError("Runtime capabilities must be an object")
    unexpected = set(data) - _RUNTIME_CAPABILITY_FIELDS
    if unexpected:
        raise ValueError(
            "Unexpected runtime capability fields: "
            + ", ".join(sorted(unexpected))
        )
    services = []
    for value in data.get("watchdog_services", ()):
        unit = _systemd_unit(value)
        if unit not in services:
            services.append(unit)

    sites = []
    for wordpress in _wordpress_sites(data.get("wordpress")):
        if not isinstance(wordpress, dict) or "plugin_dir" not in wordpress:
            raise ValueError("Invalid WordPress capability")
        sites.append(_wordpress_capability(wordpress))
    watch_checks = data.get("watch_checks", [])
    if not isinstance(watch_checks, list) or len(watch_checks) > 32:
        raise ValueError("Invalid Tripwire preflight list")
    for path in watch_checks:
        validate_quarantine_root(path)
    reads = _guard_reads(data.get("guard_reads", []))
    if any(r["kind"] == "plugin" and not any(s["plugin_dir"] == r["path"] for s in sites) for r in reads):
        raise ValueError("Plugin read grant outside the configured plugin directories")
    quarantine = _validate_quarantine(data.get("quarantine", []))

    log_read_scopes = []
    log_read_files = []
    for value in data.get("log_read_scopes", ()):
        kind, path = _log_read_target(value, "Log read scope")
        if kind != "scope":
            raise ValueError(f"Log read scope must be a service-log directory: {path}")
        if path not in log_read_scopes:
            log_read_scopes.append(path)
    for value in data.get("log_read_files", ()):
        kind, path = _log_read_target(value, "Log read file")
        if kind != "file":
            raise ValueError(f"Log read file must be an approved exact file: {path}")
        if path not in log_read_files:
            log_read_files.append(path)

    return {
        "watchdog_services": services,
        "gatekeeper_secure_log": bool(data.get("gatekeeper_secure_log", False)),
        "wordpress": sites[0] if len(sites) == 1 else sites or None,
        **({"watch_checks": watch_checks} if watch_checks else {}),
        **({"guard_reads": reads} if reads else {}),
        **({"quarantine": quarantine} if quarantine else {}),
        "mcp_worker": bool(data.get("mcp_worker", False)),
        "log_read_scopes": log_read_scopes,
        "log_read_files": log_read_files,
    }


def mcp_worker_linux_user(swarm_user):
    """Derive a separate per-universe account for untrusted MCP workers."""
    swarm_user = validate_linux_user(swarm_user, "Swarm Linux user")
    candidate = f"{swarm_user}-mcp"
    if len(candidate) > 31:
        digest = hashlib.sha256(swarm_user.encode("utf-8")).hexdigest()[:6]
        candidate = f"{swarm_user[:20].rstrip('-_')}-mcp-{digest}"
    return validate_linux_user(candidate, "MCP worker Linux user")


def _root_shell(script):
    """Run one fixed script as root, supporting root or passwordless-sudo SSH."""
    # This multiline script is assembled exclusively from validated or fixed
    # fragments above; shlex.quote is intentional because the public argument
    # helper correctly rejects control characters in operator-provided values.
    quoted = shlex.quote(script)
    return (
        "if [ \"$(id -u)\" -eq 0 ]; then "
        f"/bin/sh -c {quoted}; "
        "elif command -v sudo >/dev/null 2>&1; then "
        f"sudo -n /bin/sh -c {quoted}; "
        "else echo '[MATRIX][ERROR] Root or passwordless sudo is required.' >&2; exit 77; fi"
    )


def _lifecycle_provision_lines():
    """Provision a stable lock inode without replacing an existing fence."""
    return [
        'LIFECYCLE_GID=$(getent group "$SWARM_USER" | cut -d: -f3)',
        '[ -n "$LIFECYCLE_GID" ] || { echo "[MATRIX][ERROR] Swarm group is missing; provision the account first." >&2; exit 78; }',
        'for PARENT in /matrix/universes /matrix/universes/lifecycle; do',
        '  [ ! -L "$PARENT" ] || { echo "[MATRIX][ERROR] Symlinked lifecycle boundary: $PARENT" >&2; exit 77; }',
        '  if [ ! -e "$PARENT" ]; then install -d -o root -g root -m 0711 "$PARENT"; fi',
        '  [ -d "$PARENT" ] && [ "$(stat -c "%u:%g:%a" "$PARENT")" = "0:0:711" ] || '
        '{ echo "[MATRIX][ERROR] Unsafe lifecycle boundary: $PARENT" >&2; exit 77; }',
        'done',
        'LIFECYCLE_DIR="/matrix/universes/lifecycle/$UNIVERSE"',
        '[ ! -L "$LIFECYCLE_DIR" ] || { echo "[MATRIX][ERROR] Symlinked lifecycle directory." >&2; exit 77; }',
        'if [ ! -e "$LIFECYCLE_DIR" ]; then install -d -o root -g "$LIFECYCLE_GID" -m 0750 "$LIFECYCLE_DIR"; fi',
        '[ -d "$LIFECYCLE_DIR" ] && [ "$(stat -c "%u:%g:%a" "$LIFECYCLE_DIR")" = "0:$LIFECYCLE_GID:750" ] || '
        '{ echo "[MATRIX][ERROR] Unsafe lifecycle directory." >&2; exit 77; }',
        'LIFECYCLE_LOCK="$LIFECYCLE_DIR/lock"',
        '[ ! -L "$LIFECYCLE_LOCK" ] || { echo "[MATRIX][ERROR] Symlinked lifecycle lock." >&2; exit 77; }',
        'if [ ! -e "$LIFECYCLE_LOCK" ]; then',
        '  if (set -C; umask 077; printf \'%s\' \'{"version":1,"state":"STOPPED","generation":null,"boot_id":null}\' > "$LIFECYCLE_LOCK") 2>/dev/null; then',
        '    chown root:"$LIFECYCLE_GID" "$LIFECYCLE_LOCK"; chmod 0660 "$LIFECYCLE_LOCK"',
        '  fi',
        'fi',
        '[ -f "$LIFECYCLE_LOCK" ] && [ ! -L "$LIFECYCLE_LOCK" ] && '
        '[ "$(stat -c "%u:%g:%a:%h" "$LIFECYCLE_LOCK")" = "0:$LIFECYCLE_GID:660:1" ] || '
        '{ echo "[MATRIX][ERROR] Unsafe lifecycle lock; refusing to replace it." >&2; exit 77; }',
    ]


_GUARD_HELPER = "/matrix/scripts/matrix-guard-access"


def _guard_command(action, reads):
    plan = base64.b64encode(json.dumps(reads, separators=(",", ":")).encode()).decode("ascii")
    return (f'/matrix/.venv/bin/python3 -I -B {_GUARD_HELPER} {action} '
            f'"$SWARM_USER" "$UNIVERSE" {plan} </dev/null')


def _guard_setup(reads):
    return [
        'guard_cleanup() { if [ -f "/etc/matrixswarm/guard-access/$SWARM_USER.json" ]; then '
        f'{_guard_command("--apply", [])}; fi; }}',
        ('if ' if reads else 'if [ -d /etc/matrixswarm/guard-access ] && ') +
        f'{{ [ ! -f {_GUARD_HELPER} ] || [ -L {_GUARD_HELPER} ]; }}; then',
        "  echo '[GUARD][ERROR] Update MatrixOS before managing guard access.' >&2; exit 69",
        'fi',
    ]


_QUARANTINE_HELPER = "/matrix/.venv/bin/python3 -I /matrix/scripts/matrix-quarantine"
_REVOKE_QUARANTINE = [
    'rm -f "/etc/sudoers.d/matrixswarm-$SWARM_USER-quarantine"',
    'for POLICY_DIR in /etc/matrixswarm /etc/matrixswarm/quarantine; do',
    '  [ ! -L "$POLICY_DIR" ] || exit 77',
    '  [ -e "$POLICY_DIR" ] || continue',
    '  BAD_POLICY_DIR=$(find "$POLICY_DIR" -maxdepth 0 '
    '\\( ! -user root -o -perm /022 \\) -print -quit)',
    '  [ -d "$POLICY_DIR" ] && [ -z "$BAD_POLICY_DIR" ] || exit 77',
    'done',
    'rm -f "/etc/matrixswarm/quarantine/$SWARM_USER.json"',
]


def _provision_quarantine(grants):
    # Pass only normalized public data. The sealed envelope owns SSH stdin.
    policy = base64.b64encode(json.dumps(grants, separators=(",", ":")).encode()).decode("ascii")
    return [
        'SUDOERS_TMP=$(mktemp /etc/sudoers.d/.matrixswarm-quarantine.XXXXXX)',
        'trap \'rm -f "$SUDOERS_TMP" "/etc/sudoers.d/matrixswarm-$SWARM_USER-quarantine" '
        '"/etc/matrixswarm/quarantine/$SWARM_USER.json"; guard_cleanup\' EXIT',
        f'printf \'%s ALL=(root) NOPASSWD: {_QUARANTINE_HELPER} --request\\n\' "$SWARM_USER" > "$SUDOERS_TMP"',
        'chown root:root "$SUDOERS_TMP"',
        'chmod 0440 "$SUDOERS_TMP"',
        'visudo -cf "$SUDOERS_TMP" >/dev/null',
        f'{_QUARANTINE_HELPER} --provision "$SWARM_USER" "$UNIVERSE" {policy} </dev/null',
        'mv -fT "$SUDOERS_TMP" "/etc/sudoers.d/matrixswarm-$SWARM_USER-quarantine"',
    ]


def _wordpress_release_alias(plugin_dir):
    """Recognize the same single root-owned release alias as the quarantine helper."""
    if not plugin_dir.startswith("/sites/"):
        return []
    site = "/sites/" + plugin_dir.split("/")[2]
    suffix = plugin_dir[len(site + "/public_html"):]
    return [
        f'  SITE={shlex.quote(site)}',
        '  if [ "$MANAGED_DIR" = "$PLUGIN_DIR" ] && [ -L "$SITE/public_html" ]; then',
        '    [ "$(stat -c %u "$SITE/public_html")" = 0 ] || exit 77',
        '    [ "$(stat -c %u "$SITE")" = 0 ] && [ -z "$(find "$SITE" -maxdepth 0 -perm /022 -print)" ] || exit 77',
        '    RELEASE=$(readlink -- "$SITE/public_html")',
        '    case "$RELEASE" in *[!a-zA-Z0-9_./-]*) exit 77 ;; esac',
        '    printf "%s\\n" "$RELEASE" | LC_ALL=C grep -Eq "^releases/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,254}$" || exit 77',
        f'    EXPECTED_DIR="$SITE/$RELEASE"{shlex.quote(suffix)}',
        '  fi',
    ]


def build_remote_matrixd_command(
    *,
    action,
    universe,
    linux_user,
    boot_flags=(),
    reboot_id=None,
    runtime_capabilities=None,
    request_id=None,
    require_inactive=False,
):
    """Build the shared Railgun/DeployDialog least-privilege command.

    Root is used only to provision service accounts and directory ownership.
    MatrixD and every native swarm agent run as ``linux_user``. Root grants are
    derived from the compiled directive and restricted to the exact resources
    required by Gatekeeper, service watchdogs, WordPress Plugin Guard, and the
    isolated MCP worker. The swarm account receives no general sudo permission.
    """
    if action not in {"start", "restart", "stop"}:
        raise ValueError("Remote action must be start, restart, or stop")

    universe = validate_remote_token(universe, "Universe name")
    linux_user = validate_linux_user(linux_user, "Swarm Linux user")
    capabilities = validate_runtime_capabilities(runtime_capabilities)
    capability_manifest = encode_runtime_capability_manifest(
        capabilities, universe=universe
    )
    flags = []
    for flag in boot_flags:
        if flag not in _ALLOWED_BOOT_FLAGS:
            raise ValueError(f"Unsupported MatrixD boot flag: {flag}")
        flags.append(flag)
    if reboot_id:
        reboot_id = validate_remote_token(reboot_id, "Reboot ID")
        flags.extend(("--reboot-id", reboot_id))

    restart_requested = action == "restart" or any(
        flag in flags for flag in ("--reboot", "--reboot-new", "--reboot-id")
    )
    if type(require_inactive) is not bool:
        raise ValueError("require_inactive must be boolean")
    if require_inactive and (action != "start" or restart_requested or request_id is None):
        raise ValueError("Guarded launch requires start without restart flags and a durable request ID")

    q_universe = quote_remote_argument(universe, "Universe name")
    q_user = quote_remote_argument(linux_user, "Swarm Linux user")
    matrixd = "/matrix/.venv/bin/python3 /matrix/scripts/matrixd"
    common_env = (
        "env PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 SITE_ROOT=/matrix "
        "MATRIX_RUNTIME_CAPABILITIES_B64="
        f"{quote_remote_argument(capability_manifest, 'Capability manifest')}"
    )

    lines = [
        "set -eu",
        "cd /matrix",
        "command -v runuser >/dev/null 2>&1 || "
        "{ echo '[MATRIX][ERROR] runuser is required.' >&2; exit 69; }",
        f"SWARM_USER={q_user}",
        f"UNIVERSE={q_universe}",
        # Never execute MatrixOS as root until the shared code boundary has
        # been proven root-owned and immutable to service accounts.  Symlinks
        # inside a root-owned venv are expected, so the recursive audit checks
        # regular files and directories only.
        "[ -d /matrix ] && [ ! -L /matrix ] || "
        "{ echo '[MATRIX][ERROR] /matrix must be a real directory.' >&2; exit 77; }",
        "BAD_SOURCE=$(find /matrix -maxdepth 0 "
        "\\( ! -user root -o -perm /022 \\) -print -quit)",
        "[ -z \"$BAD_SOURCE\" ] || "
        "{ echo '[MATRIX][ERROR] /matrix is not root-locked.' >&2; exit 77; }",
        "BAD_SOURCE=$(find /matrix -maxdepth 1 -type f "
        "\\( ! -user root -o -perm /022 \\) -print -quit)",
        "[ -z \"$BAD_SOURCE\" ] || "
        "{ echo \"[MATRIX][ERROR] Shared source is not root-locked: $BAD_SOURCE\" >&2; exit 77; }",
        "for SOURCE_ROOT in /matrix/agents /matrix/ai /matrix/core /matrix/docs "
        "/matrix/scripts /matrix/sounds /matrix/teams /matrix/.venv /matrix/mcp/.venv; do",
        "  [ -e \"$SOURCE_ROOT\" ] || continue",
        "  [ ! -L \"$SOURCE_ROOT\" ] || "
        "{ echo \"[MATRIX][ERROR] Shared source root is a symlink: $SOURCE_ROOT\" >&2; exit 77; }",
        "  BAD_SOURCE=$(find \"$SOURCE_ROOT\" -xdev "
        "\\( -type f -o -type d \\) "
        "\\( ! -user root -o -perm /022 \\) -print -quit)",
        "  [ -z \"$BAD_SOURCE\" ] || "
        "{ echo \"[MATRIX][ERROR] Shared source is not root-locked: $BAD_SOURCE\" >&2; exit 77; }",
        "done",
    ]
    request_preflight = list(lines)
    reads = capabilities.get("guard_reads", [])
    lines.extend(_guard_setup(reads))

    if action == "stop":
        lines.extend([
            *_lifecycle_provision_lines(),
            # Root is the external control plane and can terminate a universe
            # that predates service-account isolation as well as a current one.
            f"{common_env} {matrixd} kill --universe {q_universe}",
            *_REVOKE_QUARANTINE,
            'guard_cleanup',
        ])
        return _root_shell("\n".join(lines))

    quarantine = capabilities.get("quarantine", [])
    if quarantine:
        lines.extend([
            "test -f /matrix/scripts/matrix-quarantine && test ! -L /matrix/scripts/matrix-quarantine || "
            "{ echo '[QUARANTINE][ERROR] Update MatrixOS before enabling quarantine.' >&2; exit 69; }",
            "/matrix/.venv/bin/python3 -I -B -c 'from Crypto.Hash import SHA256; "
            "from Crypto.PublicKey import RSA; from Crypto.Signature import pss' || "
            "{ echo '[QUARANTINE][ERROR] Install MatrixOS requirements first.' >&2; exit 69; }",
            "command -v sudo >/dev/null && command -v visudo >/dev/null || exit 69",
        ])

    q_flags = " ".join(
        quote_remote_argument(flag, "MatrixD boot argument") for flag in flags
    )

    lines.extend([
            # Old recursive ACL grants cannot be safely revoked without knowing
            # the ACL state that preceded them. Require explicit operator review.
            "WP_ACL_MANIFEST=\"/etc/matrixswarm/capabilities/$SWARM_USER.wordpress-acl\"",
            "if [ -e \"$WP_ACL_MANIFEST\" ] || [ -L \"$WP_ACL_MANIFEST\" ]; then",
            "  printf '[PLUGIN-GUARD][ERROR] Review and reconcile legacy WordPress ACLs recorded in %s before deployment.\\n' \"$WP_ACL_MANIFEST\" >&2",
            "  exit 77",
            "fi",
    ])

    lines.extend([
        # A service account's primary group is also its universe capability.
        # Refuse pre-existing shared groups, including users that share the
        # same numeric primary GID, rather than silently weakening isolation.
        "provision_isolated_account() {",
        "  PRIVATE_USER=$1",
        "  if ! getent group \"$PRIVATE_USER\" >/dev/null 2>&1; then "
        "groupadd --system \"$PRIVATE_USER\"; fi",
        "  PRIVATE_GID=$(getent group \"$PRIVATE_USER\" | cut -d: -f3)",
        "  CONFLICTING_PRIMARY=$(getent passwd | awk -F: "
        "-v gid=\"$PRIVATE_GID\" -v user=\"$PRIVATE_USER\" "
        "'$4 == gid && $1 != user { print $1; exit }')",
        "  [ -z \"$CONFLICTING_PRIMARY\" ] || "
        "{ echo \"[MATRIX][ERROR] Private group $PRIVATE_USER is shared by $CONFLICTING_PRIMARY.\" >&2; return 78; }",
        "  GROUP_MEMBERS=$(getent group \"$PRIVATE_USER\" | cut -d: -f4)",
        "  CONFLICTING_MEMBER=$(printf '%s\\n' \"$GROUP_MEMBERS\" | tr ',' '\\n' | "
        "awk -v user=\"$PRIVATE_USER\" 'NF && $0 != user { print; exit }')",
        "  [ -z \"$CONFLICTING_MEMBER\" ] || "
        "{ echo \"[MATRIX][ERROR] Private group $PRIVATE_USER includes $CONFLICTING_MEMBER.\" >&2; return 78; }",
        "  if id -u \"$PRIVATE_USER\" >/dev/null 2>&1; then",
        "    ACCOUNT_SHELL=$(getent passwd \"$PRIVATE_USER\" | cut -d: -f7)",
        "    case \"$ACCOUNT_SHELL\" in /usr/sbin/nologin|/sbin/nologin|/bin/false) ;; "
        "*) echo '[MATRIX][ERROR] Refusing an existing login-capable account.' >&2; return 78 ;; esac",
        "    usermod -g \"$PRIVATE_USER\" \"$PRIVATE_USER\" >/dev/null",
        "  else",
        "    useradd --system --no-create-home --home-dir /nonexistent "
        "--shell /usr/sbin/nologin --gid \"$PRIVATE_USER\" \"$PRIVATE_USER\"",
        "  fi",
        "}",
        "provision_isolated_account \"$SWARM_USER\"",
        "SWARM_GROUP=$SWARM_USER",
        *_lifecycle_provision_lines(),
        # Older helpers reject this action before kill instead of checking
        # the replacement against ACLs that are about to disappear.
        *([_guard_command("--check-replacement" if restart_requested else "--check", reads)]
          if reads else []),
        *(
            [f"{common_env} {matrixd} kill --universe {q_universe}"]
            if restart_requested
            else []
        ),
        *_REVOKE_QUARANTINE,
        "for BOUNDARY_PATH in /matrix/universes /matrix/universes/runtime "
        "/matrix/universes/static \"/matrix/universes/runtime/$UNIVERSE\" "
        "\"/matrix/universes/static/$UNIVERSE\"; do",
        "  [ ! -L \"$BOUNDARY_PATH\" ] || "
        "{ echo \"[MATRIX][ERROR] Refusing symlinked universe boundary: $BOUNDARY_PATH\" >&2; exit 77; }",
        "done",
        "install -d /matrix/universes /matrix/universes/runtime /matrix/universes/static",
        "chown root:root /matrix/universes /matrix/universes/runtime /matrix/universes/static",
        "chmod 0711 /matrix/universes /matrix/universes/runtime /matrix/universes/static",
        "install -d \"/matrix/universes/runtime/$UNIVERSE\" "
        "\"/matrix/universes/static/$UNIVERSE\"",
        "if command -v setfacl >/dev/null 2>&1; then "
        "setfacl -R -P -b -- \"/matrix/universes/runtime/$UNIVERSE\" "
        "\"/matrix/universes/static/$UNIVERSE\"; fi",
        "chown -hR \"$SWARM_USER:$SWARM_GROUP\" "
        "\"/matrix/universes/runtime/$UNIVERSE\" "
        "\"/matrix/universes/static/$UNIVERSE\"",
        "chown root:\"$SWARM_GROUP\" \"/matrix/universes/runtime/$UNIVERSE\" "
        "\"/matrix/universes/static/$UNIVERSE\"",
        "chmod 0770 \"/matrix/universes/runtime/$UNIVERSE\" "
        "\"/matrix/universes/static/$UNIVERSE\"",
    ])

    requested_log_scopes = capabilities["log_read_scopes"]
    requested_log_files = capabilities["log_read_files"]
    log_access_requested = bool(requested_log_scopes or requested_log_files)
    lines.extend([
        # Reconcile every Railgun-managed log ACL before applying the current
        # directive. This prevents a removed agent from leaving access behind.
        "if command -v setfacl >/dev/null 2>&1; then",
    ])
    for path in _ALLOWED_LOG_SCOPE_ROOTS:
        q_path = quote_remote_argument(path, "Managed log scope")
        lines.extend([
            f"  if [ -d {q_path} ]; then",
            f"    find {q_path} -type f -exec setfacl -x \"u:$SWARM_USER\" {{}} + 2>/dev/null || true",
            f"    find {q_path} -type d -exec setfacl -x \"u:$SWARM_USER\" {{}} + 2>/dev/null || true",
            f"    find {q_path} -type d -exec setfacl -d -x \"u:$SWARM_USER\" {{}} + 2>/dev/null || true",
            "  fi",
        ])
    for path in sorted(_ALLOWED_EXACT_LOG_FILES):
        q_path = quote_remote_argument(path, "Managed log file")
        lines.append(
            f"  if [ -f {q_path} ]; then setfacl -x \"u:$SWARM_USER\" {q_path} 2>/dev/null || true; fi"
        )
    lines.extend([
        "else",
        *(
            ["  echo '[LOG-ACCESS][ERROR] setfacl/acl is required.' >&2; exit 69"]
            if log_access_requested
            else ["  :"]
        ),
        "fi",
    ])

    if log_access_requested:
        lines.append("command -v readlink >/dev/null 2>&1 || { echo '[LOG-ACCESS][ERROR] readlink is required.' >&2; exit 69; }")
    for path in requested_log_scopes:
        q_path = quote_remote_argument(path, "Log read scope")
        lines.extend([
            f"if [ -d {q_path} ]; then",
            f"  REAL_LOG_SCOPE=$(readlink -f -- {q_path})",
            f"  [ \"$REAL_LOG_SCOPE\" = {q_path} ] || {{ echo '[LOG-ACCESS][ERROR] Refusing redirected log scope: {path}' >&2; exit 66; }}",
            f"  find {q_path} -type d -exec setfacl -m \"u:$SWARM_USER:r-x\" {{}} +",
            f"  find {q_path} -type d -exec setfacl -d -m \"u:$SWARM_USER:r-x\" {{}} +",
            f"  find {q_path} -type f -exec setfacl -m \"u:$SWARM_USER:r--\" {{}} +",
            f"  echo '[LOG-ACCESS] READ {path}/**'",
            "else",
            f"  echo '[LOG-ACCESS][WARN] Requested log scope is absent: {path}' >&2",
            "fi",
        ])
    for path in requested_log_files:
        q_path = quote_remote_argument(path, "Log read file")
        lines.extend([
            f"if [ -f {q_path} ]; then",
            f"  REAL_LOG_FILE=$(readlink -f -- {q_path})",
            f"  [ \"$REAL_LOG_FILE\" = {q_path} ] || {{ echo '[LOG-ACCESS][ERROR] Refusing redirected log file: {path}' >&2; exit 66; }}",
            f"  setfacl -m \"u:$SWARM_USER:r--\" {q_path}",
            f"  echo '[LOG-ACCESS] READ {path}'",
            "else",
            f"  echo '[LOG-ACCESS][WARN] Requested log file is absent: {path}' >&2",
            "fi",
        ])

    watchdog_services = capabilities["watchdog_services"]
    if watchdog_services:
        sudo_commands = ", ".join(
            f"/usr/bin/systemctl restart {unit}"
            for unit in watchdog_services
        )
        q_sudo_commands = quote_remote_argument(
            sudo_commands, "Watchdog sudo commands"
        )
        lines.extend([
            "command -v sudo >/dev/null 2>&1 || "
            "{ echo '[WATCHDOG][ERROR] sudo is required.' >&2; exit 69; }",
            "command -v visudo >/dev/null 2>&1 || "
            "{ echo '[WATCHDOG][ERROR] visudo is required.' >&2; exit 69; }",
            "SUDOERS_TMP=$(mktemp /etc/sudoers.d/.matrixswarm-watchdogs.XXXXXX)",
            f"printf '%s ALL=(root) NOPASSWD: %s\\n' \"$SWARM_USER\" {q_sudo_commands} > \"$SUDOERS_TMP\"",
            "chown root:root \"$SUDOERS_TMP\" && chmod 0440 \"$SUDOERS_TMP\"",
            "visudo -cf \"$SUDOERS_TMP\" >/dev/null",
            "mv -f \"$SUDOERS_TMP\" \"/etc/sudoers.d/matrixswarm-$SWARM_USER-watchdogs\"",
        ])
    else:
        lines.append('rm -f "/etc/sudoers.d/matrixswarm-$SWARM_USER-watchdogs"')

    # Matrix normally runs as the isolated universe account, so it cannot
    # unlink legacy boot directives from the root-owned boot_directives
    # directory.  Grant only the two exact cleanup forms exposed by the
    # confirmed teardown dialog.  The validated universe is embedded in the
    # sudoers command; no wildcard, shell, arbitrary matrixd action, or other
    # universe is authorized.
    teardown_commands = ", ".join((
        f"/matrix/.venv/bin/python3 /matrix/scripts/matrixd kill "
        f"--universe {universe} --delete-directive-with-key",
        f"/matrix/.venv/bin/python3 /matrix/scripts/matrixd kill "
        f"--universe {universe} --delete-directive-with-key --clean-up",
    ))
    q_teardown_commands = quote_remote_argument(
        teardown_commands, "Universe teardown sudo commands"
    )
    lines.extend([
        "command -v sudo >/dev/null 2>&1 || "
        "{ echo '[TEARDOWN][ERROR] sudo is required.' >&2; exit 69; }",
        "command -v visudo >/dev/null 2>&1 || "
        "{ echo '[TEARDOWN][ERROR] visudo is required.' >&2; exit 69; }",
        "SUDOERS_TMP=$(mktemp /etc/sudoers.d/.matrixswarm-teardown.XXXXXX)",
        f"printf '%s ALL=(root) NOPASSWD: %s\\n' \"$SWARM_USER\" "
        f"{q_teardown_commands} > \"$SUDOERS_TMP\"",
        "chown root:root \"$SUDOERS_TMP\" && chmod 0440 \"$SUDOERS_TMP\"",
        "visudo -cf \"$SUDOERS_TMP\" >/dev/null",
        "mv -f \"$SUDOERS_TMP\" "
        "\"/etc/sudoers.d/matrixswarm-$SWARM_USER-teardown\"",
    ])

    if capabilities["gatekeeper_secure_log"]:
        lines.extend([
            "getent group matrix-secure-readers >/dev/null 2>&1 || groupadd --system matrix-secure-readers",
            "usermod -aG matrix-secure-readers \"$SWARM_USER\"",
            "if [ -e /var/log/secure ]; then",
            "  chgrp matrix-secure-readers /var/log/secure",
            "  chmod 0640 /var/log/secure",
            "  AUTH_RULE_FILE=",
            "  for CANDIDATE in /etc/rsyslog.conf /etc/rsyslog.d/*.conf; do",
            "    [ -f \"$CANDIDATE\" ] || continue",
            "    if grep -q 'var/log/secure' \"$CANDIDATE\"; then AUTH_RULE_FILE=$CANDIDATE; break; fi",
            "  done",
            "  [ -n \"$AUTH_RULE_FILE\" ] || { echo '[GATEKEEPER][ERROR] rsyslog /var/log/secure rule not found.' >&2; exit 66; }",
            "  if ! grep 'var/log/secure' \"$AUTH_RULE_FILE\" | grep -q 'fileGroup=\"matrix-secure-readers\"'; then",
            "    [ -f \"$AUTH_RULE_FILE.matrixswarm.bak\" ] || cp -a \"$AUTH_RULE_FILE\" \"$AUTH_RULE_FILE.matrixswarm.bak\"",
            "    sed -i -E 's#^authpriv\\.\\*.*var/log/secure.*$#authpriv.* action(type=\"omfile\" file=\"/var/log/secure\" fileOwner=\"root\" fileGroup=\"matrix-secure-readers\" fileCreateMode=\"0640\")#' \"$AUTH_RULE_FILE\"",
            "    rsyslogd -N1 >/dev/null",
            "    /usr/bin/systemctl restart rsyslog.service",
            "  fi",
            "elif [ -e /var/log/auth.log ]; then",
            "  echo '[GATEKEEPER][WARN] /var/log/auth.log requires distro-specific persistent ACL provisioning.' >&2",
            "fi",
        ])
    else:
        lines.extend([
            "if getent group matrix-secure-readers >/dev/null 2>&1; then",
            "  gpasswd -d \"$SWARM_USER\" matrix-secure-readers >/dev/null 2>&1 || true",
            "fi",
        ])

    # Apply only after shutdown. A failed boot must not leave new ACLs behind.
    if reads:
        lines.extend([_guard_command("--apply", reads), "trap 'guard_cleanup' EXIT"])
    else:
        lines.append('guard_cleanup')

    if capabilities.get("watch_checks"):
        paths = " ".join(shlex.quote(path) for path in capabilities["watch_checks"])
        lines.extend([
            f"for WATCH_DIR in {paths}; do",
            '  if ! runuser -u "$SWARM_USER" -- test -r "$WATCH_DIR" || '
            '! runuser -u "$SWARM_USER" -- test -x "$WATCH_DIR"; then',
            '    echo "[TRIPWIRE][WARNING] $SWARM_USER cannot read or traverse $WATCH_DIR. '
            'Check the directory and parent access or request monitoring access in Workspace." >&2',
            "  fi",
            "done",
        ])

    for wordpress in _wordpress_sites(capabilities["wordpress"]):
        q_plugin_dir = quote_remote_argument(
            wordpress["plugin_dir"], "WordPress plugin directory"
        )
        q_snapshot_root = shlex.quote(wordpress["snapshot_root"])
        lines.extend([
            "command -v readlink >/dev/null 2>&1 || { echo '[PLUGIN-GUARD][ERROR] readlink is required.' >&2; exit 69; }",
            f"PLUGIN_DIR={q_plugin_dir}",
            f"SNAPSHOT_ROOT={q_snapshot_root}",
            "for MANAGED_DIR in \"$PLUGIN_DIR\" \"$SNAPSHOT_ROOT\"; do",
            '  [ -n "$MANAGED_DIR" ] || continue',
            "  [ -d \"$MANAGED_DIR\" ] || { printf '[PLUGIN-GUARD][ERROR] Directory not found: %s; provision it and its access before deployment.\\n' \"$MANAGED_DIR\" >&2; exit 66; }",
            "  REAL_MANAGED_DIR=$(readlink -f -- \"$MANAGED_DIR\")",
            '  EXPECTED_DIR=$MANAGED_DIR',
            *_wordpress_release_alias(wordpress["plugin_dir"]),
            "  [ \"$REAL_MANAGED_DIR\" = \"$EXPECTED_DIR\" ] || { echo '[PLUGIN-GUARD][ERROR] Refusing redirected managed directory.' >&2; exit 66; }",
            '  if ! runuser -u "$SWARM_USER" -- test -r "$MANAGED_DIR" || '
            '! runuser -u "$SWARM_USER" -- test -x "$MANAGED_DIR" || '
            '{ [ "$MANAGED_DIR" = "$SNAPSHOT_ROOT" ] && ! runuser -u "$SWARM_USER" -- test -w "$MANAGED_DIR"; }; then',
            "    printf '[PLUGIN-GUARD][ERROR] %s cannot access %s; provision the required permissions and parent traversal before deployment.\\n' \"$SWARM_USER\" \"$MANAGED_DIR\" >&2",
            "    exit 77",
            "  fi",
            "done",
        ])

    if capabilities["mcp_worker"]:
        worker_user = mcp_worker_linux_user(linux_user)
        q_worker_user = quote_remote_argument(worker_user, "MCP worker Linux user")
        lines.extend([
            "command -v sudo >/dev/null 2>&1 || "
            "{ echo '[MCP][ERROR] sudo is required for the sealed worker launcher.' >&2; exit 69; }",
            "command -v visudo >/dev/null 2>&1 || "
            "{ echo '[MCP][ERROR] visudo is required for the sealed worker launcher.' >&2; exit 69; }",
            "test -x /usr/local/libexec/matrix-mcp-launch",
            "test -x /matrix/mcp/.venv/bin/python3",
            "test -f /matrix/agents/python_core/mcp_reflex/worker/mcp_stdio_worker.py",
            f"MCP_USER={q_worker_user}",
            "provision_isolated_account \"$MCP_USER\"",
            "MCP_GROUP=$MCP_USER",
            "MCP_WORK_DIR=\"/matrix/mcp/workers/$UNIVERSE\"",
            "for BOUNDARY_PATH in /matrix/mcp /matrix/mcp/workers \"$MCP_WORK_DIR\"; do",
            "  [ ! -L \"$BOUNDARY_PATH\" ] || "
            "{ echo \"[MCP][ERROR] Refusing symlinked worker boundary: $BOUNDARY_PATH\" >&2; exit 77; }",
            "done",
            "install -d /matrix/mcp/workers",
            "chown root:root /matrix/mcp/workers",
            "chmod 0711 /matrix/mcp/workers",
            "install -d \"$MCP_WORK_DIR\"",
            "if command -v setfacl >/dev/null 2>&1; then "
            "setfacl -R -P -b -- \"$MCP_WORK_DIR\"; fi",
            "chown -hR \"$MCP_USER:$MCP_GROUP\" \"$MCP_WORK_DIR\"",
            "chown root:\"$MCP_GROUP\" \"$MCP_WORK_DIR\"",
            "chmod 0770 \"$MCP_WORK_DIR\"",
            "install -d -o root -g root -m 0700 /etc/matrixswarm/mcp-launchers",
            "WORKER_SCRIPT=/matrix/agents/python_core/mcp_reflex/worker/mcp_stdio_worker.py",
            "WORKER_HASH=$(sha256sum \"$WORKER_SCRIPT\" | awk '{print $1}')",
            "PROFILE_TMP=$(mktemp /etc/matrixswarm/mcp-launchers/.profile.XXXXXX)",
            "printf '{\"worker_user\":\"%s\",\"working_directory\":\"%s\","
            "\"python\":\"/matrix/mcp/.venv/bin/python3\","
            "\"worker_script\":\"%s\",\"worker_sha256\":\"%s\"}\\n' "
            "\"$MCP_USER\" \"$MCP_WORK_DIR\" \"$WORKER_SCRIPT\" \"$WORKER_HASH\" "
            "> \"$PROFILE_TMP\"",
            "chown root:root \"$PROFILE_TMP\" && chmod 0600 \"$PROFILE_TMP\"",
            "mv -f \"$PROFILE_TMP\" \"/etc/matrixswarm/mcp-launchers/$SWARM_USER.json\"",
            "SUDOERS_TMP=$(mktemp /etc/sudoers.d/.matrixswarm-mcp.XXXXXX)",
            "printf '%s ALL=(root) NOPASSWD: /usr/local/libexec/matrix-mcp-launch\\n' "
            "\"$SWARM_USER\" > \"$SUDOERS_TMP\"",
            "chown root:root \"$SUDOERS_TMP\" && chmod 0440 \"$SUDOERS_TMP\"",
            "visudo -cf \"$SUDOERS_TMP\" >/dev/null",
            "mv -f \"$SUDOERS_TMP\" \"/etc/sudoers.d/matrixswarm-$SWARM_USER-mcp\"",
        ])
    else:
        # A later directive that removes MCP must also revoke the exact grant
        # and root-owned profile created by an earlier MCP-enabled deployment.
        lines.extend([
            "rm -f \"/etc/sudoers.d/matrixswarm-$SWARM_USER-mcp\"",
            "rm -f \"/etc/matrixswarm/mcp-launchers/$SWARM_USER.json\"",
        ])

    if quarantine:
        lines.extend(_provision_quarantine(quarantine))

    boot_command = (
        f"runuser -u \"$SWARM_USER\" -- {common_env} "
        f"{matrixd} boot --universe {q_universe} --directive-stdin"
    )
    if q_flags:
        boot_command += f" {q_flags}"

    lines.append(boot_command)
    if quarantine or reads:
        lines.append("trap - EXIT")
    if request_id is not None:
        if reads and not restart_requested:
            require_inactive = True
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-f0-9]{32,64}", request_id):
            raise ValueError("Invalid Railgun request ID")
        encoded_command = base64.b64encode("\n".join(lines).encode()).decode("ascii")
        wrapper = "/matrix/scripts/matrix-railgun-request"
        request_preflight.extend([
            f"test -f {wrapper} || {{ echo '[RAILGUN][ERROR] Update MatrixOS: durable request wrapper missing.' >&2; exit 69; }}",
            f"exec /matrix/.venv/bin/python3 {wrapper} --universe {q_universe} "
            f"--request-id {shlex.quote(request_id)} --command-b64 {shlex.quote(encoded_command)}",
        ])
        if require_inactive:
            # Older servers cannot silently ignore the non-replacement contract.
            request_preflight.insert(-1,
                f"test \"$(/matrix/.venv/bin/python3 {wrapper} --inactive-protocol)\" = railgun-inactive-v1 || "
                "{ echo '[RAILGUN][ERROR] Update MatrixOS: inactive launch guard missing.' >&2; exit 69; }")
            request_preflight[-1] += " --require-inactive"
        lines = request_preflight
    command = _root_shell("\n".join(lines))
    if (quarantine or reads or capabilities.get("watch_checks")) and len(command.encode()) > 120 * 1024:
        raise ValueError("Railgun launch command too large. Reduce guard scopes.")
    return command
