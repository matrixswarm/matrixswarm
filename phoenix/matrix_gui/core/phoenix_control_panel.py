# Authored by Daniel F MacDonald and ChatGPT-5
import uuid
from pathlib import Path
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QListView, QMenu, QMessageBox, QPushButton, QSizePolicy,
    QStyle, QStyleOptionComboBox, QStylePainter, QWidget,
)
from PyQt6 import QtCore

from matrix_gui.core.event_bus import EventBus
from matrix_gui.modules.railgun.deployment_cleanup import (
    deployment_choices, deployment_stamp, deployment_status,
)
from matrix_gui.modules.directive.directive_manager_dialog import DirectiveManagerDialog
from matrix_gui.modules.net.connection_manager_dialog import ConnectionManagerDialog
from matrix_gui.modules.vault.services.vault_core_singleton import VaultCoreSingleton
from matrix_gui.registry.registry_manager import RegistryManagerDialog

from matrix_gui.modules.railgun.railgun_check_dialog import RailgunCheckDialog
from matrix_gui.modules.railgun.railgun_install_dialog import RailgunInstallDialog
from matrix_gui.modules.swarms.swarms_dialog import SwarmsDialog
#from matrix_gui.modules.railgun.railgun_reinstall_dialog import RailgunReinstallDialog

from matrix_gui.core.emit_gui_exception_log import emit_gui_exception_log
from PyQt6.QtWidgets import QFileDialog
from matrix_gui.modules.access_control.gates import manual_ui_only


def _set_toolbar_icon(button, name):
    icon_path = Path(__file__).resolve().parents[1] / "resources" / "icons" / "toolbar" / f"{name}.svg"
    button.setIcon(QIcon(str(icon_path)))
    button.setIconSize(QtCore.QSize(16, 16))


class DeploymentSelector(QComboBox):
    """Keep the ID and outcome visible when the full timestamp won't fit."""

    pending_role = QtCore.Qt.ItemDataRole.UserRole + 1
    compact_role = QtCore.Qt.ItemDataRole.UserRole + 2

    def __init__(self):
        super().__init__()
        self.setAccessibleName("Deployment")
        # Set list mode before Qt creates the popup and reserves menu scroll margins.
        self.setStyleSheet("QComboBox { combobox-popup: 0; }")
        self.setView(QListView())
        self.setPlaceholderText("Choose a deployment")
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setMaximumWidth(420)
        self.currentIndexChanged.connect(self.update_tooltip)

    def sizeHint(self):
        size = super().sizeHint()
        size.setWidth(self.maximumWidth())
        return size

    def update_tooltip(self):
        self.setToolTip(self.currentData(QtCore.Qt.ItemDataRole.ToolTipRole) or "Choose a deployment")

    def showPopup(self):
        available = self.screen().availableGeometry().width()
        self.view().setMinimumWidth(min(self.view().sizeHintForColumn(0) + 32, available))
        super().showPopup()

    def display_text(self, width):
        """Shorten the closed field only. Keep the popup and currentData intact."""
        metrics = self.fontMetrics()
        full = self.currentText()
        compact = self.currentData(self.compact_role)
        if not compact or metrics.horizontalAdvance(full) <= width:
            return full
        status, label = compact
        short_id = str(self.currentData())[:6]
        if self.currentData(self.pending_role):
            variants = (f"{status} · {label} · {short_id}", f"{status} · {short_id}")
            fallback = "Failed" if status.startswith("Failed") else "Unconfirmed"
        else:
            variants = (f"{label} · {short_id} · {status}", f"{label} · {short_id}")
            fallback = label
        for text in variants:
            if metrics.horizontalAdvance(text) <= width:
                return text
        return metrics.elidedText(f"{fallback} · {short_id}", QtCore.Qt.TextElideMode.ElideMiddle, width)

    def paintEvent(self, event):
        if self.currentIndex() < 0:
            return super().paintEvent(event)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        width = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, self
        ).width() - 6
        option.currentText = self.display_text(width)
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)


class PhoenixControlPanel(QWidget):
    """
    Thin top-bar widget that lets the user unlock a vault, pick a
    deployment profile, and spin up a live Phoenix *SessionWindow*.

    Signals
    -------
    vault_updated(dict)
        Emitted after the connection-manager dialog mutates ``self.vault_data``.
    request_vault_save(dict)
        Ask the cockpit to persist the in-memory vault copy to disk.
    request_vault_load()
        Ask the cockpit to (re)load a vault from disk.
    """
    vault_updated = QtCore.pyqtSignal(dict)
    request_vault_save = QtCore.pyqtSignal(dict)
    request_vault_load = QtCore.pyqtSignal()
    def __init__(self, parent=None):
        super().__init__(parent)

        try:
            self.setObjectName("PhoenixControlPanel")
            self.layout = QFormLayout(self)
            self.layout.setContentsMargins(6, 6, 6, 6)
            self.layout.setSpacing(4)

            # Keep the session controls together. Qt wraps the management group
            # as a unit when both groups no longer fit on a single line.
            self.layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            self.layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            session = QHBoxLayout()
            self.management = QHBoxLayout()
            self.layout.setLayout(0, QFormLayout.ItemRole.LabelRole, session)
            self.layout.setLayout(0, QFormLayout.ItemRole.FieldRole, self.management)

            # === Primary Controls ===
            self.deployment_selector = DeploymentSelector()
            session.addWidget(self.deployment_selector)

            self.connect_btn = QPushButton("Connect")
            _set_toolbar_icon(self.connect_btn, "connect")
            self.connect_btn.setObjectName("connect")
            self.connect_btn.clicked.connect(self.launch_deployment_dialog)
            self.saved_btn = QPushButton("Saved tree")
            self.saved_btn.setToolTip("Open the saved agent tree and decrypt alerts offline")
            self.saved_btn.clicked.connect(self.open_saved_tree)
            self.update_selector = QComboBox()
            self.update_selector.addItems(["Live (classic)", "Live", "On demand"])
            self.update_selector.setAccessibleName("New session updates")
            self.update_selector.setToolTip("Use Live (classic) with older MatrixOS. Live and On demand require updated agents. Alerts stay live in every mode.")
            session.addWidget(self.update_selector)
            session.addWidget(self.connect_btn)
            session.addWidget(self.saved_btn)
            self.management.addStretch()

            self.conn_btn = QPushButton("Registry")
            _set_toolbar_icon(self.conn_btn, "registry")
            self.conn_btn.setObjectName("connMgr")
            self.conn_btn.setToolTip("Manage registered SSH connections.")
            self.conn_btn.clicked.connect(self.launch_registry_manager)
            self.management.addWidget(self.conn_btn)

            self.swarms_btn = QPushButton("Swarms")
            _set_toolbar_icon(self.swarms_btn, "swarms")
            self.swarms_btn.setObjectName("swarms")
            self.swarms_btn.setToolTip(
                "List and stop active MatrixOS universes on Registry SSH servers."
            )
            self.swarms_btn.clicked.connect(self.open_swarms)
            self.management.addWidget(self.swarms_btn)

            self.directives_btn = QPushButton("Deploy")
            _set_toolbar_icon(self.directives_btn, "deploy")
            self.directives_btn.setObjectName("document")
            self.directives_btn.setToolTip(
                "Create or open a swarm workspace, then launch it securely "
                "through Railgun."
            )
            self.directives_btn.setAccessibleName("Deploy a swarm")
            self.directives_btn.clicked.connect(self.open_directive_manager)
            self.management.addWidget(self.directives_btn)

            #railgun build
            self.build_railgun_menu()
            self.management.addStretch()

            self.vault_btn = QPushButton("Vault")
            _set_toolbar_icon(self.vault_btn, "vault")
            self.vault_btn.setObjectName("vault")
            self.vault_btn.setToolTip(
                "Close the active encrypted vault and return to vault unlock."
            )
            self.vault_btn.setAccessibleName("Manage encrypted vault")
            self.vault_btn.clicked.connect(self.reopen_vault)
            self.management.addWidget(self.vault_btn)

            self.terminal_btn = QPushButton("AI Mode")
            self.terminal_btn.setObjectName("terminalMode")
            _set_toolbar_icon(self.terminal_btn, "terminal")
            self.terminal_btn.setToolTip("Configure vault-owned AI access, approve clients, and revoke connections.")
            self.terminal_btn.clicked.connect(self.open_terminal_mode)
            self.management.addWidget(self.terminal_btn)
            self.ai_kill_btn = QPushButton("Kill AI")
            self.ai_kill_btn.setToolTip("Revoke every AI connection and close AI inspection tabs until the next vault unlock.")
            self.ai_kill_btn.setStyleSheet("color: #ff7060;")
            self.ai_kill_btn.clicked.connect(self.kill_ai_access)
            self.ai_kill_btn.hide()
            self.management.addWidget(self.ai_kill_btn)

            #keep the registry dialog alive
            self._registry_dialog = None

            # Wire events
            EventBus.on("vault.unlocked", self.on_vault_unlocked)
            # vault.update requests a write before the singleton publishes it.
            # Refresh only after the committed state is available to read().
            EventBus.on("vault.core.update", self.on_vault_update)

        except Exception as e:
            emit_gui_exception_log("PhoenixControlPanel.__init__", e)


    def build_railgun_menu(self):

        try:

            # === Railgun Button ===
            self.railgun_btn = QPushButton("Railgun")
            _set_toolbar_icon(self.railgun_btn, "railgun")
            self.railgun_btn.setObjectName("railgun")

            # Give Railgun a dropdown menu
            menu = QMenu(self)

            install_action = menu.addAction("Install MatrixOS…")
            install_action.triggered.connect(self.open_railgun_installer)

            check_action = menu.addAction("Check Remote Host…")
            check_action.triggered.connect(self.open_railgun_check)


            self.railgun_btn.setMenu(menu)
            self.management.addWidget(self.railgun_btn)

        except Exception as e:
            emit_gui_exception_log("PhoenixControlPanel.launch", e)

    def open_terminal_mode(self):
        from matrix_gui.modules.access_control.access_control_dialog import AccessControlDialog

        try:
            dialog = AccessControlDialog(self.window())
            try:
                dialog.exec()
            finally:
                dialog.deleteLater()
        except Exception as error:
            emit_gui_exception_log("PhoenixControlPanel.open_terminal_mode", error)
            QMessageBox.warning(self, "AI Mode", "Unlock the Vault before opening access control.")

    def kill_ai_access(self):
        core = VaultCoreSingleton.get()
        core.access_control.kill_switch()
        gateway = getattr(self.window(), "_ai_gateway", None)
        if gateway is not None:
            gateway.stop()
        self.ai_kill_btn.setEnabled(False)
        self.terminal_btn.setText("AI Mode · Killed")

    @manual_ui_only
    def open_railgun_installer(self):
        """
        Open the Railgun Install dialog.
        This will allow selecting:
        - Local MatrixOS folder OR GitHub download
        - SSH target (from vault)
        - Install path
        - Optional overwrite
        """
        try:
            dlg = RailgunInstallDialog(parent=self)
            dlg.exec()
        except Exception as e:
            emit_gui_exception_log("PhoenixControlPanel.open_railgun_installer", e)

    @manual_ui_only
    def open_swarms(self):
        try:
            dialog = SwarmsDialog(parent=self)
            dialog.exec()
        except Exception as e:
            emit_gui_exception_log("PhoenixControlPanel.open_swarms", e)

    @manual_ui_only
    def open_railgun_check(self):
        """
        Remote host inspection via SSH.
        """
        try:

            dlg = RailgunCheckDialog(parent=self)
            dlg.exec()
        except Exception as e:
            emit_gui_exception_log("PhoenixControlPanel.open_railgun_check", e)

    def refresh_deployments(self):
        """Populate Deployment combobox from PhoenixVaultCore."""
        try:

            vault = VaultCoreSingleton.get().read()
            deployments = vault.get("deployments", {})

            selected_id = self.deployment_selector.currentData()
            previous_ids = {self.deployment_selector.itemData(i)
                            for i in range(self.deployment_selector.count())}
            pending_role = DeploymentSelector.pending_role
            previous_pending = {self.deployment_selector.itemData(i)
                                for i in range(self.deployment_selector.count())
                                if self.deployment_selector.itemData(i, pending_role)}
            self.deployment_selector.clear()

            # Every attempt has different credentials, even for identical labels.
            choices = deployment_choices(deployments)
            for dep_id, meta in choices:
                label = str(meta.get("label") or dep_id)
                deployed_at = str(meta.get("deployed_at") or "").strip()
                display = f"{label} · {deployment_stamp(meta)} · {str(dep_id)[:6]}"
                status = deployment_status(meta)
                if meta.get("railgun_pending"):
                    display = f"{status} · {display}"
                else:
                    display += f" · {status}"
                self.deployment_selector.addItem(display, dep_id)
                index = self.deployment_selector.count() - 1
                self.deployment_selector.setItemData(index, bool(meta.get("railgun_pending")), pending_role)
                compact = (status, label)
                self.deployment_selector.setItemData(index, compact, DeploymentSelector.compact_role)
                self.deployment_selector.setItemData(
                    index,
                    (
                        f"Deployment ID: {dep_id}\n"
                        f"{status} · {deployed_at or 'unknown'}\n"
                        "Connect must match the certificate bundle currently "
                        "running on MatrixOS."
                    ),
                    QtCore.Qt.ItemDataRole.ToolTipRole,
                )

            if choices:
                current_ids = {dep_id for dep_id, _ in choices}
                promoted = choices[0][0] in previous_pending and not choices[0][1].get("railgun_pending")
                if selected_id in current_ids and not (current_ids - previous_ids) and not promoted:
                    self.deployment_selector.setCurrentIndex(
                        self.deployment_selector.findData(selected_id))
                else:
                    self.deployment_selector.setCurrentIndex(0)
            self.deployment_selector.update_tooltip()

        except Exception as e:
            emit_gui_exception_log("PhoenixControlPanel.refresh_deployments", e)

    def on_vault_update(self, **kwargs):
        """Refresh after the vault publishes a committed update.

        Parameters
        ----------
        **kwargs
            Ignored; the current snapshot is read from the vault singleton.
        """
        try:
            self.refresh_deployments()
        except Exception as e:
            emit_gui_exception_log("PhoenixControlPanel.on_vault_update", e)

    @manual_ui_only
    def launch_registry_manager(self):
        try:
            # Create once
            if self._registry_dialog is None:
                self._registry_dialog = RegistryManagerDialog(parent=self)

                # Ensure reference is cleared if user closes it
                self._registry_dialog.finished.connect(self._on_registry_closed)

            # Re-show instead of re-create
            self._registry_dialog.show()
            self._registry_dialog.raise_()
            self._registry_dialog.activateWindow()

        except Exception as e:
            emit_gui_exception_log("PhoenixControlPanel.launch_registry_manager", e)

    def _on_registry_closed(self, _result=None):
        self._registry_dialog = None

    @manual_ui_only
    def launch_deployment_dialog(self):
            """Open a live session for the currently selected deployment.

            Validates that a vault is unlocked and the selected deployment exists,
            then emits the **session.open.requested** bus event with a brand-new
            UUID-4 ``session_id`` and the deployment metadata payload.
            """

            try:
                dep_id = self.deployment_selector.currentData()
                if not dep_id:
                    QMessageBox.warning(self, "No Deployment", "Please select a deployment first.")
                    return

                vault = VaultCoreSingleton.get().read()

                if "deployments" not in vault:
                    QMessageBox.warning(self, "No Vault", "Vault data not loaded or invalid.")
                    return

                deployment = vault["deployments"].get(dep_id)
                if not deployment:
                    QMessageBox.warning(self, "Invalid Deployment", f"Deployment {dep_id} not found in vault.")
                    return

                # Tag deployment with its vault id
                deployment = dict(deployment, id=dep_id)
                deployment.pop("_updates_ticket", None)
                deployment.pop("_updates_mode", None)
                index = self.update_selector.currentIndex()
                if index > 0:
                    deployment.update(_updates_ticket=uuid.uuid4().hex,
                                      _updates_mode=("live", "once")[index - 1])

                # Generate a unique session ID
                session_id = str(uuid.uuid4())

                # Emit session.open.requested with proper signature
                EventBus.emit(
                    "session.open.requested",
                    session_id=session_id,
                    deployment=deployment
                )
            except Exception as e:
                emit_gui_exception_log("PhoenixControlPanel.launch_deployment_dialog", e)

    @manual_ui_only
    def open_saved_tree(self):
        from PyQt6.QtWidgets import QDialog, QVBoxLayout
        from matrix_gui.core.panel.agent_tree.saved import SavedTree
        store = VaultCoreSingleton.get()
        if store.access_control.ai_mode:
            return
        dep_id = self.deployment_selector.currentData()
        deployment = store.read().get("deployments", {}).get(dep_id)
        if not deployment:
            QMessageBox.information(self, "Saved tree", "Select a saved deployment first.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Offline agent tree · {deployment.get('label', 'Saved')} · {dep_id[:8]}")
        dialog.resize(640,700)
        QVBoxLayout(dialog).addWidget(SavedTree(deployment,dialog))
        def invalidate(**kwargs):
            for child in dialog.findChildren(QDialog):
                child.reject()
            dialog.reject()
        EventBus.on("vault.closed", invalidate)
        EventBus.on("vault.core.update", invalidate)
        try:
            dialog.exec()
        finally:
            EventBus.off("vault.closed", invalidate)
            EventBus.off("vault.core.update", invalidate)
            dialog.deleteLater()

    def reopen_vault(self):
        """Close the active vault and trigger the cockpit’s re-unlock workflow."""
        reply = QMessageBox.question(
            self, "Close current vault?",
            "Are you sure you want to close this vault?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        EventBus.emit("vault.closed")
        EventBus.emit("vault.reopen.requested")

    # =========================================================
    # Vault lifecycle
    # =========================================================
    def on_vault_unlocked(self, **kwargs):
        """Receive the ``vault.unlocked`` signal and cache path / password."""
        self.vault_unlocked = True

        #self.vault_data or {}
        self.refresh_deployments()
        ai_mode = VaultCoreSingleton.get().access_control.ai_mode
        for button in (self.connect_btn, self.update_selector, self.saved_btn, self.conn_btn, self.swarms_btn,
                       self.directives_btn, self.railgun_btn):
            button.setEnabled(not ai_mode)
        self.terminal_btn.setText("AI Mode · Access" if ai_mode else "AI Mode")
        self.ai_kill_btn.setVisible(ai_mode)
        self.ai_kill_btn.setEnabled(ai_mode)
        # now that we have vault_data, start sessions + dispatcher
        #self.sessions = SessionManager(EventBus)
        #self.dispatcher = OutboundDispatcher(EventBus, self.sessions, vault=self.vault_data)
        #self.dispatcher.start()

    @manual_ui_only
    def open_directive_manager(self):
        dlg = DirectiveManagerDialog()
        dlg.exec()
