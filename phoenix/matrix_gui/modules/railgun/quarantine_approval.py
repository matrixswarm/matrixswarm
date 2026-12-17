"""Explicit, default-deny approval for a Railgun quarantine policy."""

from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout,
)


def approve_quarantine(parent, capabilities, *, host, universe, linux_user):
    grants = capabilities.get("quarantine", [])
    reads = capabilities.get("guard_reads", [])
    if not grants and not reads:
        return True

    dialog = QDialog(parent)
    dialog.setWindowTitle("Approve guard permissions")
    layout = QVBoxLayout(dialog)
    messages = []
    if reads:
        messages.append("Every native agent running as this Linux account gets directory read and "
                        "traversal. Railgun changes only the listed directories. Existing file permissions "
                        "still apply. Managed entries persist until removed by Railgun redeploy or stop.")
    if grants:
        messages.append("The quarantine helper lets the listed agents move files or entire plugin "
                        "directories. This can take a site offline. Restore requires separate approval.")
    explanation = QLabel(" ".join(messages))
    explanation.setWordWrap(True)
    layout.addWidget(explanation)
    scopes = QPlainTextEdit()
    scopes.setReadOnly(True)
    lines = [f"{linux_user}@{host}  ·  {universe}"]
    for read in reads:
        lines.extend(["", f"{read['uid']}  ·  Shared read and traversal", read["path"]])
    for grant in grants:
        scope = "Plugin directories" if grant["kind"] == "plugin" else "Files"
        lines.extend(["", f"{grant['uid']}  ·  {scope}", *grant["roots"]])
    scopes.setPlainText("\n".join(lines))
    layout.addWidget(scopes)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Yes | QDialogButtonBox.StandardButton.Cancel,
        parent=dialog,
    )
    approve = buttons.button(QDialogButtonBox.StandardButton.Yes)
    approve.setText("Approve guard permissions")
    approve.setAutoDefault(False)
    cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
    cancel.setDefault(True)
    cancel.setFocus()
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.resize(650, 400)
    return dialog.exec() == QDialog.DialogCode.Accepted
