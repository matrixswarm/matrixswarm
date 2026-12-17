from copy import deepcopy
from PyQt6.QtCore import Qt
from .base_editor import BaseEditor
from .mixin.service_roles_mixin import ServiceRolesMixin
from .mixin.list_editor_mixin import ListEditorMixin

from PyQt6.QtWidgets import (
    QWidget, QLabel, QLineEdit, QPlainTextEdit, QMessageBox,
    QCheckBox, QSpinBox, QFormLayout
)

class TripwireLite(BaseEditor, ServiceRolesMixin, ListEditorMixin):
    """
    Tripwire Lite configuration editor
    Commander Edition — refactored with ListEditorMixin
    """
    def _build_form(self):
        cfg = self.config

        # =======================================================
        # --- GENERAL SETTINGS ---
        # =======================================================
        general_box = QWidget()
        general_layout = QFormLayout(general_box)
        general_layout.setContentsMargins(0, 0, 0, 0)
        general_layout.setSpacing(4)

        self.quarantine_roots = QPlainTextEdit()
        self.quarantine_roots.setMaximumHeight(76)
        self.quarantine_roots.setPlaceholderText("No quarantine permissions requested")
        roots = cfg.get("quarantine_roots", [])
        if isinstance(roots, list) and all(isinstance(r, str) and r.splitlines() == [r] for r in roots):
            self.quarantine_roots.setPlainText("\n".join(roots))
        else:
            self.quarantine_roots.setPlaceholderText("Invalid saved roots. Enter approved paths again.")
            self.quarantine_roots.setProperty("invalidSavedRoots", True)
            self.quarantine_roots.textChanged.connect(
                lambda: self.quarantine_roots.setProperty("invalidSavedRoots", False)
            )

        self.interval = QSpinBox()
        self.interval.setRange(1, 3600)
        self.interval.setValue(int(cfg.get("interval", 5)))

        self.cooldown = QSpinBox()
        self.cooldown.setRange(0, 86400)
        self.cooldown.setValue(int(cfg.get("cooldown", 900)))

        self.dry_run = QCheckBox("Dry run (do not quarantine)")
        self.dry_run.setChecked(bool(cfg.get("dry_run", True)))

        self.enforce = QCheckBox("Enforce (actively quarantine)")
        self.enforce.setChecked(bool(cfg.get("enforce", False)))

        grant_help = QLabel(
            "Watch paths only enable monitoring. To request quarantine permissions in Railgun, "
            "enter one approved directory per line under /sites/<site>/public_html or "
            "/var/www/<site>, including the site root if needed. Leave empty for no permissions. "
            "Quarantine requires Enforce on and Dry run off."
        )
        grant_help.setTextFormat(Qt.TextFormat.PlainText)
        grant_help.setWordWrap(True)
        general_layout.addRow(grant_help)
        general_layout.addRow("Quarantine permissions", self.quarantine_roots)
        general_layout.addRow("Scan Interval (sec):", self.interval)
        general_layout.addRow("Cooldown (sec):", self.cooldown)
        general_layout.addRow(self.dry_run)
        general_layout.addRow(self.enforce)

        self.layout.addRow(QLabel("🛡️ General Settings"))
        self.layout.addRow(general_box)

        # =======================================================
        # --- WATCH PATHS (list of dicts) ---
        # =======================================================
        watch_help = QLabel(
            "Directory event watches: enable watch_dirs and disable watch_files; "
            "enable recursive for subdirectories. For a protected file, watch its "
            "readable parent directory instead of granting access to its contents. "
            "Direct file watches require file read permission. Select grant_read for Railgun "
            "to request read and traversal on that directory for the whole swarm account. "
            "Parent traversal and access to files and subdirectories must already exist."
        )
        watch_help.setWordWrap(True)
        self.layout.addRow(watch_help)
        self._build_list_section(
            label="👁️ Watch Paths",
            data=cfg.get("watch_paths", []),
            columns=["path", "recursive", "watch_dirs", "watch_files", "grant_read"],
            attr_name="watch_paths"
        )

        # =======================================================
        # --- IGNORE PATHS (simple list) ---
        # =======================================================
        ignore_data = [{"path": p} for p in cfg.get("ignore_paths", [])]
        self._build_list_section(
            label=" Ignore Paths",
            data=ignore_data,
            columns=["path"],
            attr_name="ignore_paths"
        )

        # =======================================================
        # --- ALLOWED EXTENSIONS (simple list) ---
        # =======================================================
        allowed_data = [{"extension": x} for x in cfg.get("allowed_extensions", [])]
        self._build_list_section(
            label=" Allowed Extensions",
            data=allowed_data,
            columns=["extension"],
            attr_name="allowed_extensions"
        )

        # =======================================================
        # --- SUSPICIOUS EXTENSIONS (simple list) ---
        # =======================================================
        suspicious_data = [{"extension": x} for x in cfg.get("suspicious_extensions", [])]
        self._build_list_section(
            label=" Suspicious Extensions",
            data=suspicious_data,
            columns=["extension"],
            attr_name="suspicious_extensions"
        )

        # =======================================================
        # --- ALERT ROUTING ---
        # =======================================================
        self.alert_to_role = QLineEdit(cfg.get("alert_to_role", "hive.alert"))

        self.layout.addRow(QLabel(" Alert Routing"))
        self.layout.addRow("Alert To Role:", self.alert_to_role)

        # =======================================================
        # --- SERVICE MANAGER ROLES ---
        # =======================================================
        self.layout.addRow(QLabel("🔗 Service Manager Roles"))
        defaults = [
            "tripwire.guard.status@cmd_list_status",
            "tripwire.guard.toggle_enforce@cmd_toggle_enforce",
            "tripwire.guard.toggle_dry_run@cmd_toggle_dry_run",
            "tripwire.guard.list_alerts@cmd_list_alerts",
            "tripwire.guard.archive@cmd_archive",
            "tripwire.guard.restore_item@cmd_restore_item",
            "tripwire.guard.reset@cmd_tripwire_reset",
        ]
        # Work on a copy until the operator saves the editor.
        services = deepcopy(cfg.get("service-manager", [{"role": defaults}]))
        if isinstance(services, list) and services and isinstance(services[0], dict):
            roles = services[0].get("role")
            if isinstance(roles, list) and all(isinstance(r, str) for r in roles):
                roles[:] = [r for r in roles if not r.endswith(("@cmd_restore_all", "@cmd_delete_alert"))]
                if ("tripwire.guard.restore_item@cmd_restore_item" in roles
                        and "tripwire.guard.archive@cmd_archive" not in roles):
                    roles.append("tripwire.guard.archive@cmd_archive")
        self._build_roles_section({"service-manager": services})

    # =======================================================
    # SAVE LOGIC
    # =======================================================
    def _save(self):
        from matrix_gui.modules.railgun.remote_shell import validate_quarantine_root
        try:
            if self.quarantine_roots.property("invalidSavedRoots"):
                raise ValueError("Replace invalid saved roots or cancel.")
            roots = [validate_quarantine_root(path) for path in
                     self.quarantine_roots.toPlainText().split("\n") if path.strip()]
            if len(roots) > 16 or len(set(roots)) != len(roots):
                raise ValueError("Provide at most 16 distinct directories.")
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid quarantine permissions", str(exc))
            return
        roles = self._collect_roles()

        # List editor returns list of dicts, so convert appropriately:

        # WATCH PATHS: list of dicts exactly matching expected structure
        watch_paths = self._collect_list_data("watch_paths")

        try:
            for entry in watch_paths:
                if isinstance(entry, dict) and entry.get("grant_read") is True:
                    validate_quarantine_root(entry.get("path"))
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid monitoring directory", str(exc))
            return

        # IGNORE PATHS: collapse dict → list of strings
        ignore_paths = [x["path"] for x in self._collect_list_data("ignore_paths")]

        # Allowed + suspicious extensions
        allowed_extensions = [x["extension"] for x in self._collect_list_data("allowed_extensions")]
        suspicious_extensions = [x["extension"] for x in self._collect_list_data("suspicious_extensions")]

        self.node.config.update({
            "quarantine_roots": roots,
            "interval": int(self.interval.value()),
            "cooldown": int(self.cooldown.value()),
            "dry_run": self.dry_run.isChecked(),
            "enforce": self.enforce.isChecked(),
            "watch_paths": watch_paths,
            "ignore_paths": ignore_paths,
            "allowed_extensions": allowed_extensions,
            "suspicious_extensions": suspicious_extensions,
            "alert_to_role": self.alert_to_role.text().strip(),
            "service-manager": self._service_manager_with_roles(roles),
        })

        self.node.mark_dirty()
        self.accept()
