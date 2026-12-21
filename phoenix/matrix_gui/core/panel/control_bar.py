from pathlib import Path

from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QToolBar,
    QToolButton,
    QWidget,
)
from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QFont, QIcon
from matrix_gui.core.emit_gui_exception_log import emit_gui_exception_log


ICONS = Path(__file__).resolve().parents[2] / "resources" / "icons"


class PanelButton:
    def __init__(self, icon, text, handler):
        self.icon = icon
        self.text = text
        self.handler = handler


class ControlBar(QWidget):
    """Single-row session controls. Agent selection never adds a toolbar row."""

    def __init__(self, session_window):
        super().__init__(session_window)
        try:
            self.session_window = session_window
            self.icon_size = QSize(16, 16)
            self._selected_uid = None
            self._selected_label = "Select an agent"
            self._selected_status = None
            self.setObjectName("PhoenixControlDeck")
            self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self.setFont(QFont("Segoe UI", 9))

            self.setStyleSheet(
                """
                QWidget#PhoenixControlDeck {
                    background: #0d0d0f;
                    border: none;
                }
                QLabel#ControlTargetBadge {
                    color: #79e9d3;
                    background: #112825;
                    border: 1px solid #205449;
                    border-radius: 5px;
                    margin: 0;
                    padding: 4px 8px;
                }
                QToolButton#ControlDeckButton[panelSlot="true"] {
                    background: #15302f;
                    border-color: #277161;
                    color: #95f7de;
                }
                QToolButton#ControlDeckButton[panelSlot="true"]:disabled {
                    background: #14181c;
                    border-color: #272d33;
                    color: #8a94a1;
                }
                QToolButton#ControlDeckButton[panelSlot="true"]:enabled:hover,
                QToolButton#ControlDeckButton[panelSlot="true"]:enabled:focus {
                    background: #1c4641;
                    border-color: #54dec0;
                }
                QToolButton#ControlDeckButton, QMenu {
                    font-family: "Segoe UI", "Noto Sans", sans-serif;
                    font-size: 11pt;
                }
                QToolButton#ControlDeckButton {
                    color: #e3e7ee;
                    background: transparent;
                    border: 1px solid transparent;
                    border-radius: 5px;
                    padding: 4px 8px;
                }
                QToolButton#ControlDeckButton[actionMenu="true"] {
                    padding-right: 22px;
                    background: #17191c;
                    border-color: #30343b;
                }
                QToolButton#ControlDeckButton::menu-indicator {
                    subcontrol-origin: padding;
                    subcontrol-position: center right;
                    right: 6px;
                    image: url("DROPDOWN_ICON");
                }
                QToolButton#ControlDeckButton:hover, QToolButton#ControlDeckButton:focus {
                    color: #b8fff1;
                    background: #18242b;
                    border-color: #286c6d;
                }
                QToolButton#ControlDeckButton:pressed {
                    background: #21353c;
                }
                QToolButton#ControlDeckButton:checked {
                    color: #9cf7e2;
                    background: #173b3b;
                    border-color: #19cbb4;
                }
                QToolButton#ControlDeckButton:disabled {
                    color: #5d6674;
                }
                QFrame#ControlDeckDivider {
                    color: #2a303b;
                    background: #2a303b;
                    max-width: 1px;
                    margin: 4px 0; border: none; padding: 0;
                }
                QMenu {
                    color: #e3e7ee;
                    background: #14171d;
                    border: 1px solid #353c49;
                    padding: 4px;
                }
                QMenu::separator { height: 1px; background: #353c49; margin: 4px; }
                QMenu::item { padding: 7px 24px 7px 12px; }
                QMenu::item:selected { background: #253941; color: #b8fff1; }
                """.replace("DROPDOWN_ICON", (ICONS / "drop_down.svg").as_posix())
            )

            self.top_row = QHBoxLayout(self)
            self.top_row.setContentsMargins(6, 4, 6, 3)
            self.top_row.setSpacing(2)
            self._build_default_buttons()

            session_window.addToolBar(
                Qt.ToolBarArea.TopToolBarArea,
                self._as_toolbar_proxy(),
            )
        except Exception as e:
            emit_gui_exception_log("control_bar.__init__", e)

    # -----------------------------------
    # Button + layout helpers
    # -----------------------------------
    def _make_button(self, icon, text, handler, tooltip=None, checkable=False):
        try:
            btn = QToolButton()
            btn.setObjectName("ControlDeckButton")
            btn.setFont(self.font())
            btn.setIconSize(self.icon_size)
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            btn.setAutoRaise(True)
            btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            btn.setCheckable(checkable)
            btn.setText(f"{icon}  {text}".strip() if icon else text)
            btn.setToolTip(tooltip or text)
            btn.setStatusTip(tooltip or text)
            btn.setAccessibleName(text)

            if handler:
                # Do not pass QToolButton's checked bool into optional uid args.
                btn.clicked.connect(lambda _checked=False: handler())
            return btn
        except Exception as e:
            emit_gui_exception_log("control_bar._make_button", e)

    def _make_toggle_button(self, icon, text, check_fn, toggle_fn, tooltip):
        btn = self._make_button(icon, text, None, tooltip, checkable=True)
        if not btn:
            return None
        try:
            btn.setChecked(bool(check_fn()))
            btn.toggled.connect(lambda _checked: toggle_fn())
        except Exception as e:
            emit_gui_exception_log("control_bar._make_toggle_button", e)
        return btn

    def _add_divider(self):
        divider = QFrame()
        divider.setObjectName("ControlDeckDivider")
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setFrameShadow(QFrame.Shadow.Plain)
        divider.setFixedSize(1, 24)
        self.top_row.addSpacing(6)
        self.top_row.addWidget(divider)
        self.top_row.addSpacing(6)

    def _clear_layout(self, layout):
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

    def _run_for_selected_agent(self, handler):
        """Prefer the live tree target, while preserving modal fallback."""
        if self._selected_uid:
            handler(self._selected_uid)
        else:
            handler()

    # -----------------------------------
    # Public interface
    # -----------------------------------
    def clear_buttons(self):
        self._clear_layout(self.top_row)

    def set_panel_actions(self, actions):
        """Replace the prior agent's complete action set, including its popup."""
        self._panel_actions = tuple(actions)
        self.set_panel_open(False)

    def set_panel_open(self, opened):
        """The return button occupies the same slot as the panel launcher."""
        btn = self.panel_btn
        self._prefix_btn = btn if opened else None
        previous = btn.menu()
        if previous is not None:
            btn.setMenu(None)
            previous.close()
            previous.deleteLater()

        btn.setPopupMode(QToolButton.ToolButtonPopupMode.DelayedPopup)
        actions = self._panel_actions
        if opened:
            label, hint = "‹  Cockpit", "Return to the agent tree"
        elif not actions:
            label = "Agent panel"
            hint = ("No panel for this agent" if self._selected_uid else
                    "Select an agent with a custom panel")
        elif len(actions) == 1:
            label = "Open panel"
            hint = f"Open {actions[0].text} for {self._selected_label}"
        else:
            label = f"Panels ({len(actions)})"
            hint = f"Choose a panel for {self._selected_label}"
            menu = QMenu(btn)
            for action in actions:
                menu.addAction(action.text).triggered.connect(
                    lambda _checked=False, item=action: self._open_panel(item)
                )
            btn.setMenu(menu)
            btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)

        btn.setEnabled(opened or bool(actions))
        btn.setText(btn.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, btn.width() - 32))
        btn.setToolTip(hint)
        btn.setStatusTip(hint)
        btn.setAccessibleName(hint)

    def _open_panel(self, action=None):
        if self._prefix_btn is not None:
            if action is None:
                self.session_window.show_default_panel()
            return
        if action is None and len(self._panel_actions) == 1:
            action = self._panel_actions[0]
        if action is not None and action in self._panel_actions:
            action.handler()

    def set_selected_agent(self, node):
        """Reflect the latest tree selection without owning tree state."""
        try:
            node = node or {}
            uid = node.get("universal_id") or node.get("uid") or node.get("id")
            label = node.get("name") or node.get("agent_name") or uid or "Select an agent"
            status = node.get("agent_status") or node.get("status")
            if isinstance(status, dict):
                status = status.get("state") or status.get("status")

            self._selected_uid = uid
            self._selected_label = str(label)
            self._selected_status = status
            self._update_target_badge()
            self.set_panel_actions(())
        except Exception as e:
            emit_gui_exception_log("control_bar.set_selected_agent", e)

    def _update_target_badge(self):
        text = self._selected_label
        if self._selected_status:
            text += f"  ·  {str(self._selected_status).upper()}"
        self.target_badge.setText(self.target_badge.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideMiddle, self.target_badge.maximumWidth() - 22
        ))
        self.target_badge.setToolTip(
            f"Selected agent: {text}" + (f"\nUniversal ID: {self._selected_uid}" if self._selected_uid else "")
        )

    def refresh_toggle_states(self):
        """Synchronize view toggles after a panel changes outside the deck."""
        try:
            for button, checked in (
                (getattr(self, "threads_btn", None), self.session_window.detail_panel.inspector_group.isVisible()),
                (getattr(self, "config_btn", None), self.session_window.detail_panel.config_group.isVisible()),
                (getattr(self, "logs_btn", None), self.session_window.log_paused),
            ):
                if button:
                    button.blockSignals(True)
                    button.setChecked(bool(checked))
                    button.blockSignals(False)
        except Exception as e:
            emit_gui_exception_log("control_bar.refresh_toggle_states", e)

    def reset_to_default(self):
        self.clear_buttons()
        self._build_default_buttons()

    def _as_toolbar_proxy(self):
        proxy = QToolBar("Phoenix Session Controls")
        proxy.setObjectName("PhoenixSessionControls")
        proxy.setStyleSheet("QToolBar#PhoenixSessionControls { background: #0d0d0f; border: none; }")
        proxy.setMovable(False)
        proxy.setFloatable(False)
        proxy.addWidget(self)
        return proxy

    # -----------------------------------
    # Build primary command deck
    # -----------------------------------
    def _action_menu(self, title, operations, destructive, handler):
        button = self._make_button("", title, None)
        button.setProperty("actionMenu", True)
        menu = QMenu(button)
        for label, callback in operations:
            menu.addAction(label).triggered.connect(lambda _checked=False, fn=callback: fn())
        menu.addSeparator()
        menu.addAction(destructive).triggered.connect(lambda _checked=False: handler())
        button.setMenu(menu)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.top_row.addWidget(button)
        return button

    def _build_default_buttons(self):
        session = self.session_window
        self.target_badge = QLabel(self._selected_label)
        self.target_badge.setObjectName("ControlTargetBadge")
        self.target_badge.setTextFormat(Qt.TextFormat.PlainText)
        self.target_badge.setAccessibleName("Selected agent")
        self.target_badge.ensurePolished()
        badge_width = self.target_badge.fontMetrics().horizontalAdvance("matrix_websocket") + 30
        self.target_badge.setFixedWidth(badge_width)
        self._update_target_badge()
        self.target_badge.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.top_row.addWidget(self.target_badge)
        self.top_row.addSpacing(4)

        self.panel_btn = self._make_button("", "Agent panel", self._open_panel)
        self.panel_btn.setProperty("panelSlot", True)
        self.top_row.addWidget(self.panel_btn)
        self.panel_btn.ensurePolished()
        metrics = self.panel_btn.fontMetrics()
        self.panel_btn.setFixedWidth(metrics.horizontalAdvance("Open panel") + 45)
        self.panel_btn.setFixedHeight(self.panel_btn.sizeHint().height())
        self.set_panel_actions(())
        self._add_divider()

        self.threads_btn = self._make_toggle_button(
            "", "Inspector", lambda: session.detail_panel.inspector_group.isVisible(),
            session.toggle_threads_panel, "Show or hide the selected agent inspector.",
        )
        self.config_btn = self._make_toggle_button(
            "", "Config", lambda: session.detail_panel.config_group.isVisible(),
            session.toggle_config_panel, "Show or hide agent configuration details.",
        )
        self.logs_btn = self._make_toggle_button(
            "", "Pause Logs", lambda: session.log_paused,
            session._toggle_log_pause, "Pause or resume the live log stream.",
        )
        for button, icon in ((self.threads_btn, "inspect"), (self.config_btn, "config"),
                             (self.logs_btn, "pause")):
            button.setIcon(QIcon(str(ICONS / "toolbar" / f"{icon}.svg")))
            self.top_row.addWidget(button)

        self.top_row.addStretch(1)
        self.agent_actions_btn = self._action_menu(
            "Agent actions", [
                ("Restart…", lambda: self._run_for_selected_agent(session._launch_restart_agent)),
                ("Hotswap…", lambda: self._run_for_selected_agent(session._launch_hotswap_agent_modal)),
                ("Replace Source on server…", session._launch_replace_agent_source),
            ],
            "Delete selected agent…", lambda: self._run_for_selected_agent(session._launch_delete_agent),
        )
        self.top_row.addSpacing(4)
        self.swarm_actions_btn = self._action_menu(
            "Swarm actions", [
                ("Routes…", session._launch_multiplexer),
                ("Reload…", session._launch_matrix_reboot),
            ],
            "Destroy remote universe…", lambda: session._launch_universe_teardown(),
        )
