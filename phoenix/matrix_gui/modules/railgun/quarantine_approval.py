"""Explicit, default-deny approval for a Railgun quarantine policy."""

from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout,
)


def approve_quarantine(parent, capabilities, *, host, universe, linux_user):
    grants = capabilities.get("quarantine")
    if not grants:
        return True

    dialog = QDialog(parent)
    dialog.setWindowTitle("Approve privileged quarantine")
    layout = QVBoxLayout(dialog)
    explanation = QLabel(
        "Railgun will install a root helper policy for these agents. They can move "
        "files or entire plugin directories out of the listed web roots. This can "
        "take a site offline. Restoring an item requires separate operator approval. "
        "Review every path before approving this deployment."
    )
    explanation.setWordWrap(True)
    layout.addWidget(explanation)
    scopes = QPlainTextEdit()
    scopes.setReadOnly(True)
    lines = [f"{linux_user}@{host}  ·  {universe}"]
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
    approve.setText("Approve quarantine")
    approve.setAutoDefault(False)
    cancel = buttons.button(QDialogButtonBox.StandardButton.Cancel)
    cancel.setDefault(True)
    cancel.setFocus()
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.resize(650, 400)
    return dialog.exec() == QDialog.DialogCode.Accepted
