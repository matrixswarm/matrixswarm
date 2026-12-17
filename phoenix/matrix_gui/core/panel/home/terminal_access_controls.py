"""Terminal Mode authoring controls for the persisted Terminal access policy."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSpinBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from matrix_gui.modules.vault.services.vault_core_singleton import VaultCoreSingleton
from matrix_gui.modules.vault.terminal_access_policy import (
    DEFAULT_APPROVAL_LIFETIME_SECONDS,
    MAX_APPROVAL_LIFETIME_SECONDS,
    MIN_APPROVAL_LIFETIME_SECONDS,
    SECTION_KEY,
    TerminalAccessPolicyError,
    default_policy,
    deployment_ids,
    validate_policy,
)


class TerminalAccessControls(QGroupBox):
    """Author policy only; this widget never starts or approves a connection."""

    _AI_UNAVAILABLE_OPERATIONS = {
        "railgun.launch": (
            "Blocked",
            "Railgun launch has no approved AI adapter in this pilot. Launch "
            "permission cannot be selected or saved.",
        ),
    }

    def __init__(self, parent=None, *, vault_authority=None, terminal_mode=False, access_mode=False):
        super().__init__("AI access" if access_mode else "Terminal access", parent)
        self.setObjectName("TerminalAccessControls")
        self._vault_authority = vault_authority
        self._terminal_mode = terminal_mode is True
        self._access_mode = access_mode is True
        self._loading = False

        layout = QVBoxLayout(self)
        explanation = QLabel(
            "Prepare the exact authority Phoenix Terminal may request. "
            "Saving this policy does not start a listener or approve a client."
        )
        explanation.setWordWrap(True)
        explanation.setTextFormat(Qt.TextFormat.PlainText)
        explanation.setObjectName("TerminalAccessExplanation")
        layout.addWidget(explanation)

        self.enabled_checkbox = QCheckBox("Allow Terminal access requests for this Vault")
        self.enabled_checkbox.setObjectName("TerminalAccessEnabled")
        self.enabled_checkbox.toggled.connect(self._sync_enabled_state)
        layout.addWidget(self.enabled_checkbox)

        lifetime_row = QHBoxLayout()
        lifetime_row.addWidget(QLabel("Maximum approved connection lifetime:"))
        self.lifetime_seconds = QSpinBox()
        self.lifetime_seconds.setObjectName("TerminalAccessLifetime")
        self.lifetime_seconds.setRange(
            MIN_APPROVAL_LIFETIME_SECONDS,
            MAX_APPROVAL_LIFETIME_SECONDS,
        )
        self.lifetime_seconds.setSingleStep(60)
        self.lifetime_seconds.setSuffix(" seconds")
        self.lifetime_seconds.setValue(DEFAULT_APPROVAL_LIFETIME_SECONDS)
        self.lifetime_seconds.valueChanged.connect(lambda *_: self._sync_enabled_state())
        lifetime_row.addWidget(self.lifetime_seconds)
        lifetime_row.addStretch()
        layout.addLayout(lifetime_row)

        self.alerts_checkbox = QCheckBox("Prepare read-only swarm alert permission")
        self.alerts_checkbox.setObjectName("TerminalAlertsReadEnabled")
        self.alerts_checkbox.setToolTip(
            "Read only. This does not permit acknowledge, delete, mute, restart, "
            "settings, or any other action."
        )
        self.alerts_checkbox.toggled.connect(self._sync_enabled_state)
        layout.addWidget(self.alerts_checkbox)

        self.swarms_checkbox = QCheckBox("Prepare read-only Swarms inventory on saved servers")
        self.railgun_checkbox = QCheckBox("Prepare Railgun launch of saved deployments (never replace active swarms)")
        self.agents_checkbox = QCheckBox("Prepare read-only agent process and heartbeat inventory")
        self.logs_checkbox = QCheckBox("Prepare read-only recent agent logs (swarm inspection also requires agent inventory above)")
        self.sessions_checkbox = QCheckBox("Prepare listing of Phoenix cockpit session tabs")
        self.connect_checkbox = QCheckBox("Prepare opening a Phoenix cockpit session (Connect; does not start a swarm)")
        self.operation_checkboxes = {
            "alerts.read": self.alerts_checkbox,
            "swarms.list": self.swarms_checkbox,
            "agents.list": self.agents_checkbox,
            "logs.read": self.logs_checkbox,
            "sessions.list": self.sessions_checkbox,
            "sessions.open": self.connect_checkbox,
            "railgun.launch": self.railgun_checkbox,
        }
        for operation, checkbox in tuple(self.operation_checkboxes.items())[1:]:
            checkbox.setObjectName("Terminal" + operation.replace(".", "_") + "Enabled")
            checkbox.setToolTip("Exact saved deployment only. Logs may contain sensitive application text; review before sharing with a model. No arbitrary shell, edit, kill, or restart authority.")
            checkbox.toggled.connect(self._sync_enabled_state)
            layout.addWidget(checkbox)

        if self._access_mode:
            row = QHBoxLayout()
            hint = QLabel("Check individual boxes or select a row and apply the permissions above.")
            hint.setWordWrap(True)
            row.addWidget(hint, stretch=1)
            self.check_row = QPushButton("Check enabled permissions on selected row")
            self.check_row.setAutoDefault(False)
            self.check_row.setEnabled(False)
            self.check_row.setToolTip("Check the permissions chosen above on this row only. Review before saving.")
            self.check_row.clicked.connect(self._check_enabled_on_row)
            row.addWidget(self.check_row)
            layout.addLayout(row)

        self.deployment_scope = QTreeWidget()
        self.deployment_scope.setObjectName("TerminalAlertDeploymentScope")
        self._destination_column = len(self.operation_checkboxes) + 1
        self.deployment_scope.setHeaderLabels(("Prepared deployment", "Alert reads", "Swarms inventory", "Agents", "Logs / inspect", "Session list", "Connect", "Railgun launch", "Fixed destination"))
        self.deployment_scope.setHorizontalScrollMode(QTreeWidget.ScrollMode.ScrollPerPixel)
        header = self.deployment_scope.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.deployment_scope.setColumnWidth(0, self.fontMetrics().horizontalAdvance("M" * 20))
        for column in range(1, self._destination_column):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self._destination_column, QHeaderView.ResizeMode.ResizeToContents)
        check = (Path(__file__).resolve().parents[3] / "resources/icons/permission-check.svg").as_posix()
        self.deployment_scope.setStyleSheet(
            "QScrollBar:horizontal { height: 14px; }"
            "QScrollBar::handle:horizontal { background: #586873; min-width: 30px; }"
            "QTreeWidget::item { min-height: 24px; }"
            "QTreeWidget::indicator { width: 16px; height: 16px; border: 1px solid #8d9aa5; "
            "background: #101519; border-radius: 3px; }"
            'QTreeWidget::indicator:checked { background: #06594a; border-color: #c3fff5; '
            f'image: url("{check}"); }}'
            "QHeaderView { border: none; margin: 0; padding: 0; }"
            "QHeaderView::section { background: #1b1b1d; color: #ddd; "
            "border: 1px solid #333; padding: 6px; }"
        )
        self.deployment_scope.setRootIsDecorated(False)
        self.deployment_scope.setMinimumHeight(130)
        self.deployment_scope.setMaximumHeight(180)
        self.deployment_scope.itemChanged.connect(lambda *_: self._sync_enabled_state())
        if self._access_mode:
            self.deployment_scope.itemSelectionChanged.connect(self._sync_enabled_state)
        layout.addWidget(self.deployment_scope)

        # Keep stored-policy errors separate from the changing draft summary.
        self.policy_warning = QLabel()
        self.policy_warning.setTextFormat(Qt.TextFormat.PlainText)
        self.policy_warning.setWordWrap(True)
        self.policy_warning.hide()
        layout.addWidget(self.policy_warning)

        row = QHBoxLayout()
        self.summary = QLabel("Terminal access is off.")
        self.summary.setObjectName("TerminalAccessSummary")
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        self.save_button = QPushButton("Save Terminal access policy")
        self.save_button.setObjectName("SaveTerminalAccessPolicy")
        self.save_button.clicked.connect(self.save_policy)
        row.addWidget(self.summary, stretch=1)
        row.addWidget(self.save_button)
        layout.addLayout(row)

        if self._access_mode:
            explanation.setText("Choose read permissions and Connect for the same deployment. "
                                "Save the policy, then open AI access and approve the client separately.")
            self.enabled_checkbox.setText("Allow AI access requests for this Vault")
            self.connect_checkbox.setText("Connect — open a read-only session without booting a swarm")
            self.swarms_checkbox.setText("Swarms inventory — read the connected swarm’s inventory")
            self.agents_checkbox.setText("Agents — read the agent tree, process history and work observations")
            self.logs_checkbox.setText("Logs / inspect — read recent logs from this boot. Inspection also requires Agents.")
            self.sessions_checkbox.setText("Session list — list the client’s AI inspection tabs")
            self.alerts_checkbox.setText("Alert reads — read live alerts from the connected swarm")
            self.alerts_checkbox.setToolTip(
                "Requires Connect on the same deployment and an updated Matrix WebSocket. "
                "Alert text can contain sensitive data. Only new events are captured.")
            self.railgun_checkbox.setText("Railgun launch — blocked in this AI Mode pilot")
            for operation, (_, tooltip) in self._AI_UNAVAILABLE_OPERATIONS.items():
                self.operation_checkboxes[operation].setToolTip(tooltip)
            self.save_button.setText("Save AI access policy")
        self.refresh_from_vault()

    def _authority(self):
        return self._vault_authority or VaultCoreSingleton.get()

    def refresh_from_vault(self):
        self.setVisible(self._terminal_mode)
        if not self._terminal_mode:
            return
        self._loading = True
        try:
            vault = self._authority().read()
            self.setEnabled(True)
            ids = deployment_ids(vault)
            try:
                raw_policy = self._authority().access_control.policy() if self._access_mode else vault.get(SECTION_KEY)
                policy = validate_policy(raw_policy, ids)
                warning = ""
            except TerminalAccessPolicyError as exc:
                policy = default_policy()
                warning = f"Stored policy is invalid and grants nothing: {exc}"

            self.enabled_checkbox.setChecked(policy.enabled)
            self.lifetime_seconds.setValue(policy.approval_lifetime_seconds)
            for operation, checkbox in self.operation_checkboxes.items():
                checkbox.setChecked(policy.permissions[operation].enabled)
            deployments = vault.get("deployments", {})
            self.deployment_scope.clear()
            for deployment_id in ids:
                meta = deployments[deployment_id]
                label = meta.get("label") if isinstance(meta.get("label"), str) else deployment_id
                target = meta.get("railgun_target_identity") or {}
                destination = f"{target.get('host', '?')}:{target.get('port', '?')} · {meta.get('universe', '?')}"
                item = QTreeWidgetItem((f"{label} [{deployment_id}]", *("" for _ in self.operation_checkboxes), destination))
                item.setToolTip(0, f"{label} [{deployment_id}]")
                item.setToolTip(self._destination_column, destination)
                item.setData(0, Qt.ItemDataRole.UserRole, deployment_id)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                for operation in self.operation_checkboxes:
                    self.set_deployment_selection(item, operation,
                        deployment_id in policy.permissions[operation].deployment_ids)
                self.deployment_scope.addTopLevelItem(item)
            self._loading = False
            self._sync_enabled_state()
            if warning and self._access_mode:
                warning += ("\nChoose the current deployment and permissions again, then click "
                            "Save AI access policy. Selections do not transfer to a new deployment ID.")
            self.policy_warning.setText(warning)
            self.policy_warning.setVisible(bool(warning))
        except RuntimeError:
            self.setEnabled(False)
            self.summary.setText("Unlock a Vault to author Terminal access.")
        finally:
            self._loading = False

    def supports_operation(self, operation):
        return not self._access_mode or operation not in self._AI_UNAVAILABLE_OPERATIONS

    def set_deployment_selection(self, item, operation, selected):
        """Unavailable columns show status rather than a selectable checkbox."""
        column = tuple(self.operation_checkboxes).index(operation) + 1
        if not self.supports_operation(operation):
            label, tooltip = self._AI_UNAVAILABLE_OPERATIONS[operation]
            item.setData(column, Qt.ItemDataRole.CheckStateRole, None)
            item.setText(column, label)
            item.setToolTip(column, tooltip)
            return
        item.setText(column, "")
        item.setCheckState(column,
            Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked)

    def _selected_deployment_ids(self, column=1) -> list[str]:
        operation = tuple(self.operation_checkboxes)[column - 1]
        if not self.supports_operation(operation):
            return []
        return [
            self.deployment_scope.topLevelItem(index).data(
                0, Qt.ItemDataRole.UserRole
            )
            for index in range(self.deployment_scope.topLevelItemCount())
            if self.deployment_scope.topLevelItem(index).checkState(column)
            == Qt.CheckState.Checked
        ]

    def _check_enabled_on_row(self):
        rows = self.deployment_scope.selectedItems()
        if not self._access_mode or not self.enabled_checkbox.isChecked() or len(rows) != 1:
            return
        for operation, checkbox in self.operation_checkboxes.items():
            if self.supports_operation(operation) and checkbox.isChecked():
                self.set_deployment_selection(rows[0], operation, True)

    def _missing_columns(self):
        return [self.deployment_scope.headerItem().text(column)
                for column, checkbox in enumerate(self.operation_checkboxes.values(), 1)
                if checkbox.isChecked() and not self._selected_deployment_ids(column)]

    def _sync_enabled_state(self):
        enabled = self.enabled_checkbox.isChecked()
        self.lifetime_seconds.setEnabled(enabled)
        for checkbox in self.operation_checkboxes.values():
            checkbox.setEnabled(enabled)
        if self._access_mode:
            self.railgun_checkbox.setChecked(False)
            self.railgun_checkbox.setEnabled(False)
        self.deployment_scope.setEnabled(enabled and any(c.isChecked() for c in self.operation_checkboxes.values()))
        if self._access_mode:
            self.check_row.setEnabled(self.deployment_scope.isEnabled()
                                     and len(self.deployment_scope.selectedItems()) == 1)
        if self._loading:
            return
        if not enabled:
            self.summary.setText("AI access is off; saving grants nothing." if self._access_mode
                                 else "Terminal access is off; saving grants nothing.")
        elif not any(c.isChecked() for c in self.operation_checkboxes.values()):
            self.summary.setText("Approval may be requested, but no operation is permitted.")
        elif self._access_mode and (missing := self._missing_columns()):
            self.summary.setText("No deployment checked for " + ", ".join(missing)
                                 + ". Check the matching boxes in the table before saving.")
        else:
            scopes = "; ".join(f"{operation}: {len(self._selected_deployment_ids(column))}"
                for column, (operation, checkbox) in enumerate(self.operation_checkboxes.items(), 1)
                if checkbox.isChecked())
            self.summary.setText(
                f"Prepared deployment scopes — {scopes}; "
                f"approval expires within {self.lifetime_seconds.value()} seconds."
                + self._inspection_summary()
            )

    def _inspection_summary(self):
        if not self.enabled_checkbox.isChecked() or not self.logs_checkbox.isChecked():
            return ""
        columns = {operation: column for column, operation in enumerate(self.operation_checkboxes, 1)}
        logs = set(self._selected_deployment_ids(columns["logs.read"]))
        agents = set(self._selected_deployment_ids(columns["agents.list"])) if self.agents_checkbox.isChecked() else set()
        missing = logs - agents
        if missing:
            return (f" Swarm inspection is unavailable for {len(missing)} log-enabled deployment(s): "
                    "enable agent inventory above and select the same deployment in Agents.")
        return f" Swarm inspection prepared for {len(logs & agents)} deployment(s)."

    def _draft_policy(self, ids):
        if self._access_mode and self.enabled_checkbox.isChecked() and (missing := self._missing_columns()):
            raise TerminalAccessPolicyError("Check deployment boxes in the table for " + ", ".join(missing) + ".")
        permissions = {}
        for column, (operation, checkbox) in enumerate(self.operation_checkboxes.items(), 1):
            selected = self._selected_deployment_ids(column)
            if self.enabled_checkbox.isChecked() and checkbox.isChecked() and not selected:
                raise TerminalAccessPolicyError(f"Select at least one prepared deployment for {operation}")
            supported = self.supports_operation(operation)
            permissions[operation] = {"enabled": checkbox.isChecked() and supported,
                                      "deployment_ids": selected if supported else []}
        record = {
            "schema_version": 1,
            "enabled": self.enabled_checkbox.isChecked(),
            "approval_lifetime_seconds": self.lifetime_seconds.value(),
            "permissions": permissions,
        }
        if self._access_mode and record["enabled"] and permissions["alerts.read"]["enabled"]:
            connect = permissions["sessions.open"]
            if not connect["enabled"] or not set(permissions["alerts.read"]["deployment_ids"]).issubset(
                    connect["deployment_ids"]):
                raise TerminalAccessPolicyError("Select Connect for each deployment with alert reads")
        return validate_policy(record, ids)

    def require_saved_ai_policy(self):
        """Do not open an older scope while the operator sees different selections."""
        ids = deployment_ids(self._authority().read())
        saved = validate_policy(self._authority().access_control.policy(), ids)
        draft = self._draft_policy(ids)
        if (draft.enabled != saved.enabled
                or draft.approval_lifetime_seconds != saved.approval_lifetime_seconds
                or any(rule.enabled != saved.permissions[action].enabled
                       or set(rule.deployment_ids) != set(saved.permissions[action].deployment_ids)
                       for action, rule in draft.permissions.items())):
            raise TerminalAccessPolicyError("Your AI access selections have unsaved changes.")
        if not saved.enabled:
            raise TerminalAccessPolicyError("Allow AI access requests and select the current deployment.")

    def save_policy(self):
        try:
            policy = self._draft_policy(deployment_ids(self._authority().read()))
            if self._access_mode:
                self._authority().access_control.set_policy(enabled=policy.enabled,
                    approval_lifetime_seconds=policy.approval_lifetime_seconds,
                    permissions=policy.to_record()["permissions"])
            elif not self._authority().patch(SECTION_KEY, policy.to_record()):
                raise RuntimeError("Vault writer rejected the update")
            self.policy_warning.clear()
            self.policy_warning.hide()
            if self._access_mode:
                message = ("AI policy saved. Previous approvals were revoked. Open AI access to accept new requests."
                           if policy.enabled else "AI policy saved. AI access is off.")
            else:
                message = "Terminal access policy saved. No listener or client access was started."
            self.summary.setText(message + self._inspection_summary())
        except (RuntimeError, ValueError, PermissionError) as exc:
            name = "AI" if self._access_mode else "Terminal"
            self.summary.setText(f"{name} access policy was not saved: {exc}")


class TerminalAccessPanel(QWidget):
    """Compatibility wrapper for layouts that require a plain QWidget."""

    def __init__(self, parent=None, **kwargs):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.controls = TerminalAccessControls(self, **kwargs)
        layout.addWidget(self.controls)
