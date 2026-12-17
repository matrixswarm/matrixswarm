from .base_editor import BaseEditor
from copy import deepcopy
from .mixin.service_roles_mixin import ServiceRolesMixin

from PyQt6.QtWidgets import (
    QWidget, QLabel, QLineEdit,
    QCheckBox, QSpinBox, QFormLayout, QMessageBox
)


class WordpressPluginGuard(BaseEditor, ServiceRolesMixin):
    """
    WordPress Plugin Guard configuration editor.

    Keeps the agent from falling back to BaseEditor and exposes the
    routing fields needed for swarm alerts / RPC panel replies.
    """

    def _build_form(self):
        cfg = deepcopy(self.config)

        # =======================================================
        # General Settings
        # =======================================================
        general_box = QWidget()
        general_layout = QFormLayout(general_box)
        general_layout.setContentsMargins(0, 0, 0, 0)
        general_layout.setSpacing(4)

        self.plugin_dir = QLineEdit(
            cfg.get("plugin_dir", "/var/www/html/wp-content/plugins")
        )

        self.snapshot_root = QLineEdit(cfg.get("snapshot_root", ""))
        self.snapshot_root.setPlaceholderText("Agent static storage or existing legacy baseline")
        self.use_agent_snapshots = QCheckBox("Use agent storage only (skip legacy baseline lookup)")
        self.use_agent_snapshots.setChecked(cfg.get("use_agent_snapshots") is True)
        self.use_agent_snapshots.setToolTip("For a new baseline. Check for existing snapshots first. "
                                           "Untracked plugins can be quarantined if enforcement is enabled.")
        self.grant_read = QCheckBox("Request plugin directory read access for the whole swarm account")
        self.grant_read.setChecked(cfg.get("grant_read") is True)
        self.grant_read.setToolTip("Railgun can grant read and traversal on this directory only. "
                                   "Plugin files and subdirectories must already be readable.")
        self.quarantine_service = QCheckBox("Allow Railgun to provision plugin quarantine")
        self.quarantine_service.setChecked(cfg.get("quarantine_service") is True)
        self.quarantine_service.setToolTip(
            "Only direct child plugin directories can be moved. Restore requires a signed Phoenix approval. "
            "Redeploy after changing this setting."
        )

        self.site_id = QLineEdit(
            cfg.get("site_id", "site1")
        )

        self.interval = QSpinBox()
        self.interval.setRange(1, 86400)
        self.interval.setValue(int(cfg.get("interval", 30)))

        self.enforce = QCheckBox("Enforce quarantine")
        self._load_saved_bool(self.enforce, cfg.get("enforce", False))

        self.block_new = QCheckBox("Quarantine new/untracked plugins")
        self._load_saved_bool(self.block_new, cfg.get("block_new", False))

        self.read_only = QCheckBox("Read only / no writes")
        self._load_saved_bool(self.read_only, cfg.get("read_only", False))

        general_layout.addRow("Plugin Directory:", self.plugin_dir)
        general_layout.addRow("Snapshot Root:", self.snapshot_root)
        general_layout.addRow(self.use_agent_snapshots)
        general_layout.addRow(self.grant_read)
        general_layout.addRow(self.quarantine_service)
        warning = QLabel("Approve known plugins before enabling automatic quarantine. Both enforcement modes "
                         "can move every untracked plugin. Saved panel settings override these defaults.")
        warning.setWordWrap(True)
        general_layout.addRow(warning)
        general_layout.addRow("Site ID:", self.site_id)
        general_layout.addRow("Scan Interval (sec):", self.interval)
        general_layout.addRow(self.enforce)
        general_layout.addRow(self.block_new)
        general_layout.addRow(self.read_only)

        self.layout.addRow(QLabel("🧩 WordPress Plugin Guard"))
        self.layout.addRow(general_box)

        # =======================================================
        # Alert / RPC Routing
        # =======================================================
        routing_box = QWidget()
        routing_layout = QFormLayout(routing_box)
        routing_layout.setContentsMargins(0, 0, 0, 0)
        routing_layout.setSpacing(4)

        self.alert_to_role = QLineEdit(
            cfg.get("alert_to_role", "hive.alert")
        )

        self.report_to_role = QLineEdit(
            cfg.get("report_to_role", "")
        )

        self.rpc_router_role = QLineEdit(
            cfg.get("rpc_router_role", "hive.rpc")
        )

        routing_layout.addRow("Alert To Role:", self.alert_to_role)
        routing_layout.addRow("Report To Role:", self.report_to_role)
        routing_layout.addRow("RPC Router Role:", self.rpc_router_role)

        self.layout.addRow(QLabel("📡 Alert / RPC Routing"))
        self.layout.addRow(routing_box)

        # =======================================================
        # Service Manager Roles
        # =======================================================
        self.layout.addRow(QLabel("🔗 Service Manager Roles"))

        default_roles = [
            "plugin.guard.status@cmd_list_alert_status",
            "plugin.guard.list_plugins@cmd_list_plugins",
            "plugin.guard.snapshot@cmd_snapshot_plugins",
            "plugin.guard.snapshot_plugin@cmd_snapshot_plugin",
            "plugin.guard.snapshot_untracked@cmd_snapshot_untracked",
            "plugin.guard.disapprove_plugin@cmd_disapprove_plugin",
            "plugin.guard.enforce@cmd_enforce",
            "plugin.guard.block@cmd_toggle_block",
            "plugin.guard.quarantine@cmd_quarantine_plugin",
            "plugin.guard.archive@cmd_archive_plugin",
            "plugin.guard.restore_plugin@cmd_restore_plugin",
        ]

        cfg.setdefault("service-manager", [{"role": default_roles}])
        # Known legacy role names never matched the Phoenix service requests.
        services = cfg.get("service-manager")
        if isinstance(services, list) and services and isinstance(services[0], dict):
            roles = services[0].get("role")
            if isinstance(roles, list) and all(isinstance(r, str) for r in roles):
                names = {r.split("@")[1]: r for r in default_roles}
                services[0]["role"] = [
                    names.get(r.partition("@")[2], r) if r.startswith("wordpress_plugin_guard.") else r
                    for r in roles if not r.endswith("@cmd_delete_quarantined_plugin")
                ]
                updated = services[0]["role"]
                if ("plugin.guard.quarantine@cmd_quarantine_plugin" in updated
                        and "plugin.guard.archive@cmd_archive_plugin" not in updated):
                    updated.append("plugin.guard.archive@cmd_archive_plugin")
        self._build_roles_section(cfg)

    def _save(self):
        roles = [role for role in self._collect_roles() if not role.endswith("@cmd_delete_quarantined_plugin")]
        plugin_dir = self.plugin_dir.text().strip()
        if self.grant_read.isChecked() or self.quarantine_service.isChecked():
            from matrix_gui.modules.railgun.remote_shell import validate_quarantine_root
            try:
                plugin_dir = validate_quarantine_root(plugin_dir, kind="plugin")
            except ValueError as exc:
                QMessageBox.warning(self, "Plugin directory", str(exc))
                return
        if self.use_agent_snapshots.isChecked() and self.snapshot_root.text().strip():
            QMessageBox.warning(self, "Snapshot storage", "Clear Snapshot Root or uncheck agent storage.")
            return
        self.node.config.pop("quarantine_dir", None)

        self.node.config.update({
            "plugin_dir": plugin_dir,
            "snapshot_root": self.snapshot_root.text().strip(),
            "use_agent_snapshots": self.use_agent_snapshots.isChecked(),
            "grant_read": self.grant_read.isChecked(),
            "quarantine_service": self.quarantine_service.isChecked(),
            "site_id": self.site_id.text().strip() or "site1",
            "interval": int(self.interval.value()),
            "enforce": self._saved_bool(self.enforce, "enforce"),
            "block_new": self._saved_bool(self.block_new, "block_new"),
            "read_only": self._saved_bool(self.read_only, "read_only"),

            # routing
            "alert_to_role": self.alert_to_role.text().strip() or "hive.alert",
            "report_to_role": self.report_to_role.text().strip(),
            "rpc_router_role": self.rpc_router_role.text().strip() or "hive.rpc",

            # service-manager
            "service-manager": self._service_manager_with_roles(roles),
        })

        self.node.mark_dirty()
        self.accept()
