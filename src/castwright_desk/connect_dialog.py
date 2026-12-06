"""The connect dialog: which engine, and its token."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from .connection import Connection, parse_connection


class ConnectDialog(QDialog):
    def __init__(
        self, heading: str, current: Connection | None, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Engine")
        self.current = current
        self.result_connection: Connection | None = None

        title = QLabel(f"<h2>{heading}</h2>")
        help_text = QLabel(
            "On the engine machine, run <code>castwright-engine control-url</code> and paste "
            "the link it prints, or enter the address and the token."
        )
        help_text.setWordWrap(True)
        self.url = QLineEdit(current.url if current else "")
        self.url.setObjectName("url")
        self.url.setPlaceholderText(
            "http://192.168.7.112:4466, or the link from castwright-engine control-url"
        )
        self.token = QLineEdit()
        self.token.setObjectName("token")
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText("API token (not needed if the link has one)")
        self.problem = QLabel()
        self.problem.setObjectName("problem")
        self.problem.setStyleSheet("color: #f85149;")
        self.problem.hide()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        connect = buttons.addButton("Connect", QDialogButtonBox.ButtonRole.AcceptRole)
        connect.setDefault(True)
        buttons.accepted.connect(self._connect)
        buttons.rejected.connect(self.reject)
        if current is None:
            buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Not now")

        layout = QVBoxLayout(self)
        for w in (title, help_text, self.url, self.token, self.problem, buttons):
            layout.addWidget(w)
        self.resize(520, self.sizeHint().height())

    def _connect(self) -> None:
        typed = self.token.text()
        # The same engine again with no new token: keep the one it had.
        if not typed and self.current and self.url.text().strip() == self.current.url:
            typed = self.current.token
        c = parse_connection(self.url.text(), typed)
        if c is None:
            self.problem.setText("That isn't an engine address.")
            self.problem.show()
            return
        self.result_connection = c
        self.accept()
