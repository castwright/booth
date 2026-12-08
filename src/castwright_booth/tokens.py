"""API tokens (booth#72): make, list and revoke the engine's extra tokens.

An extra token is for an attached plugin or a tool on another machine that shouldn't hold the
API token (castwright/castwright#233, merged in #309). Each has an id and its own scopes, never
``admin``. The engine routes, all with the API token the booth already holds:

- ``GET /tokens`` → ``{"tokens": [{id, scopes, created_ms}]}``.
- ``POST /tokens`` {id, scopes, replace?} → the same fields plus ``token``, the secret. It's the
  only time the secret exists outside the caller: the engine keeps its SHA-256.
- ``DELETE /tokens/{id}``: it stops working at once, and its WebSockets are closed.

After every change the engine sends a ``tokens`` event with the list (no secrets), which
:class:`~castwright_booth.engine.Engine` keeps in ``state["tokens"]``.

**The secret.** It's shown once, in :class:`SecretDialog`, with a Copy button. Nothing here
logs it, writes it to settings or keeps it after that dialog closes.

:class:`TokensPanel` is a plain panel so the plugin manager (booth#30) can host it as a tab;
until then :class:`TokensDialog` holds it, from Booth → API tokens….
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from PySide6.QtCore import QRegularExpression, Qt
from PySide6.QtGui import QGuiApplication, QRegularExpressionValidator
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .panels.base import PanelWidget, color, muted_label

#: The scope that can take the show live or off air: drawn in red.
LIVE_SCOPE = "live:control"

#: What a token can carry and what each allows, in the engine's order
#: (``castwright_api::scopes::SCOPES``, less ``admin``, plus the one publish scope it takes
#: today). Scopes marked "no routes yet" are accepted but reach nothing until their phase lands.
SCOPES: tuple[tuple[str, str], ...] = (
    ("state:read", "Read status, stats, program, audio, scenes and their stills"),
    ("data:read", "Read on-air data keys, and its own plugin.<id>.* keys"),
    ("data:write:own", "Write keys under plugin.<id>.*, where <id> is this token's id"),
    ("chat:publish", "Publish to the chat stream (no routes yet)"),
    ("chat:read", "Read the chat stream (no routes yet)"),
    ("events:read", "Read stream events, goals, credits and the overlay pages"),
    ("events:publish:external", "Send stream events in through POST /stream-events"),
    ("actions:provide", "Offer actions (no routes yet)"),
    ("actions:invoke", "Call other plugins' actions (no routes yet)"),
    ("sources:provide", "Offer browser sources (no routes yet)"),
    ("docks:provide", "Offer booth docks (no routes yet)"),
    ("scenes:switch", "Put scenes on program and pick the stream type"),
    ("scenes:edit", "Read and change scenes in the editor"),
    (LIVE_SCOPE, "Go live and end the stream"),
    ("record:control", "Start and stop recording"),
    ("stream-info:write", "Change the stream's title and info"),
    ("audio:write", "Change the mixer"),
    ("themes:write", "Install and switch themes"),
)

#: A token id, as the engine takes it: a-z, 0-9 and -, up to 64, not starting with -.
ID_PATTERN = r"[a-z0-9][a-z0-9-]{0,63}"

NO_ENGINE = "Not connected."
LOADING = "Loading…"
EMPTY = "No extra tokens. Make one for a plugin or a tool that shouldn't hold the API token."
UNSUPPORTED = "This engine has no extra tokens. Update it to make them from here."
NOT_SHOWN_AGAIN = (
    "Copy it now: it won't be shown again. The engine keeps only a hash of it, so a lost "
    "token can't be recovered, only replaced."
)


def created_text(ms: Any) -> str:
    """``2026-12-07 21:04`` in this machine's time, or blank."""
    if not isinstance(ms, int) or isinstance(ms, bool) or ms <= 0:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000))


def tokens_of(value: Any) -> list[dict[str, Any]]:
    """The ``{id, scopes, created_ms}`` entries of a ``GET /tokens`` reply or ``tokens`` event.
    Anything else in them (a secret, should one ever come) is dropped here."""
    raw = value.get("tokens") if isinstance(value, dict) else value
    out = []
    for t in raw if isinstance(raw, list) else []:
        if isinstance(t, dict) and isinstance(t.get("id"), str):
            scopes = t.get("scopes")
            out.append(
                {
                    "id": t["id"],
                    "scopes": [s for s in scopes if isinstance(s, str)]
                    if isinstance(scopes, list)
                    else [],
                    "created_ms": t.get("created_ms"),
                }
            )
    return sorted(out, key=lambda t: t["id"])


class MakeTokenDialog(QDialog):
    """Make token…: an id and the scopes. ``taken`` are the ids that exist, which need
    Replace (it revokes the old secret)."""

    def __init__(self, taken: set[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Make an API token")
        self.taken = taken
        col = QVBoxLayout(self)

        col.addWidget(QLabel("Id"))
        self.id_field = QLineEdit()
        self.id_field.setObjectName("token-id")
        self.id_field.setPlaceholderText("e.g. my-plugin")
        self.id_field.setValidator(
            QRegularExpressionValidator(QRegularExpression(ID_PATTERN), self.id_field)
        )
        self.id_field.textChanged.connect(self._check)
        col.addWidget(self.id_field)
        col.addWidget(
            muted_label(
                "a-z, 0-9 and -. A plugin's token takes the plugin's id: "
                "it writes data under plugin.<id>."
            )
        )

        col.addWidget(QLabel("Scopes"))
        grid = QGridLayout()
        self.boxes: dict[str, QCheckBox] = {}
        for i, (scope, what) in enumerate(SCOPES):
            box = QCheckBox(scope)
            box.setObjectName(f"scope-{scope}")
            box.setToolTip(what)
            box.toggled.connect(self._check)
            if scope == LIVE_SCOPE:
                box.setText(f"{scope}: can go live")
                red = color("danger").name()
                box.setStyleSheet(f"QCheckBox {{ color: {red}; font-weight: bold; }}")
            self.boxes[scope] = box
            grid.addWidget(box, i // 2, i % 2)
        col.addLayout(grid)

        self.replace = QCheckBox("Replace the token with this id (its old secret stops working)")
        self.replace.setObjectName("token-replace")
        self.replace.toggled.connect(self._check)
        col.addWidget(self.replace)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.make = buttons.addButton("Make token", QDialogButtonBox.ButtonRole.AcceptRole)
        self.make.setObjectName("token-make")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        col.addWidget(buttons)
        self._check()

    def token_id(self) -> str:
        return self.id_field.text()

    def scopes(self) -> list[str]:
        return [s for s, box in self.boxes.items() if box.isChecked()]

    def _check(self) -> None:
        taken = self.token_id() in self.taken
        self.replace.setVisible(taken)
        ok = (
            self.id_field.hasAcceptableInput()
            and bool(self.scopes())
            and (not taken or self.replace.isChecked())
        )
        self.make.setEnabled(ok)


class SecretDialog(QDialog):
    """Shows a new token's secret, once, with Copy. The field is emptied when it closes and
    the dialog deletes itself, so the secret lives no longer than this window."""

    def __init__(self, token_id: str, secret: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("New API token")
        col = QVBoxLayout(self)
        col.addWidget(QLabel(f"The token for <b>{token_id}</b>:"))
        self.field = QLineEdit(secret)
        self.field.setObjectName("token-secret")
        self.field.setReadOnly(True)
        self.field.setMinimumWidth(420)
        col.addWidget(self.field)
        warn = QLabel(NOT_SHOWN_AGAIN)
        warn.setObjectName("token-not-shown-again")
        warn.setWordWrap(True)
        col.addWidget(warn)
        row = QHBoxLayout()
        self.copy = QPushButton("Copy")
        self.copy.setObjectName("token-copy")
        self.copy.setProperty("cwRole", "accent")
        self.copy.clicked.connect(self._copy)
        row.addWidget(self.copy)
        row.addStretch(1)
        done = QPushButton("Done")
        done.clicked.connect(self.accept)
        row.addWidget(done)
        col.addLayout(row)
        self.finished.connect(self.field.clear)

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.field.text())
        self.copy.setText("Copied")


class TokensPanel(PanelWidget):
    """The list, with Make token…, Revoke and Refresh."""

    redraw_on = ("tokens",)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-tokens-body")
        self.tokens: list[dict[str, Any]] = []
        self.supported = True
        #: Asks before a revoke. Tests swap it.
        self.confirm_revoke: Callable[[str], bool] = self._ask_revoke
        #: The open Make and secret dialogs, if any.
        self.make_dialog: MakeTokenDialog | None = None
        self.secret_dialog: SecretDialog | None = None

        col = self.column(self)
        col.addWidget(
            muted_label(
                "Extra tokens for plugins and tools that shouldn't hold the API token. "
                "Each can do only what its scopes allow."
            )
        )
        self.list = QTreeWidget()
        self.list.setObjectName("tokens-list")
        self.list.setHeaderLabels(["Id", "Scopes", "Made"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.itemSelectionChanged.connect(self._enable)
        col.addWidget(self.list, 1)
        self.status = muted_label()
        self.status.setObjectName("tokens-status")
        col.addWidget(self.status)

        row = QHBoxLayout()
        self.make = QPushButton("Make token…")
        self.make.setObjectName("tokens-make")
        self.make.clicked.connect(self.ask_make)
        row.addWidget(self.make)
        self.revoke = QPushButton("Revoke…")
        self.revoke.setObjectName("tokens-revoke")
        self.revoke.setProperty("cwRole", "danger")
        self.revoke.clicked.connect(self.ask_revoke)
        row.addWidget(self.revoke)
        row.addStretch(1)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh)
        row.addWidget(self.refresh_button)
        col.addLayout(row)
        self.render("all")

    # ---- the engine ----

    @property
    def connected(self) -> bool:
        return self.engine is not None and bool(getattr(self.engine, "is_open", False))

    def render(self, change: str) -> None:
        if change == "tokens":
            self._take(self.state.get("tokens"))
        elif not self.connected:
            self.tokens = []
            self._draw(NO_ENGINE)
        else:
            self.refresh()

    def refresh(self) -> None:
        """Asks the engine for the list."""
        if not self.connected:
            self._draw(NO_ENGINE)
            return
        self.status.setText(LOADING)
        self.engine.http("GET", "/tokens", ok=self._take, err=self._list_failed)

    def _take(self, value: Any) -> None:
        self.supported = True
        self.tokens = tokens_of(value)
        self._draw("" if self.tokens else EMPTY)

    def _list_failed(self, why: str) -> None:
        if "not found" in why.lower():
            self.supported = False
            self.tokens = []
            self._draw(UNSUPPORTED)
        else:
            self._draw(f"Couldn't list the tokens: {why}")

    def _draw(self, status: str) -> None:
        picked = self.selected_id()
        self.list.clear()
        for t in self.tokens:
            item = QTreeWidgetItem([t["id"], ", ".join(t["scopes"]), created_text(t["created_ms"])])
            item.setData(0, Qt.ItemDataRole.UserRole, t["id"])
            if LIVE_SCOPE in t["scopes"]:
                item.setForeground(1, color("danger"))
                item.setToolTip(1, "Can go live and end the stream")
            self.list.addTopLevelItem(item)
            if t["id"] == picked:
                item.setSelected(True)
        for i in range(3):
            self.list.resizeColumnToContents(i)
        self.status.setText(status)
        self._enable()

    def _enable(self) -> None:
        on = self.connected and self.supported
        self.make.setEnabled(on)
        self.refresh_button.setEnabled(self.connected)
        self.revoke.setEnabled(on and self.selected_id() is not None)

    def selected_id(self) -> str | None:
        items = self.list.selectedItems()
        return items[0].data(0, Qt.ItemDataRole.UserRole) if items else None

    # ---- make ----

    def ask_make(self) -> MakeTokenDialog | None:
        """Opens Make token… (window-modal, not blocking). Returns the dialog."""
        if not self.connected:
            return None
        d = MakeTokenDialog({t["id"] for t in self.tokens}, self)
        d.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        d.accepted.connect(lambda: self.make_token(d.token_id(), d.scopes(), d.replace.isChecked()))
        d.destroyed.connect(lambda: setattr(self, "make_dialog", None))
        self.make_dialog = d
        d.open()
        return d

    def make_token(self, token_id: str, scopes: list[str], replace: bool = False) -> None:
        if not self.connected:
            return
        body: dict[str, Any] = {"id": token_id, "scopes": scopes}
        if replace:
            body["replace"] = True
        self.status.setText(f"Making {token_id}…")

        def made(r: Any) -> None:
            secret = r.get("token") if isinstance(r, dict) else None
            self.refresh()
            if isinstance(secret, str) and secret:
                self.show_secret(token_id, secret)
            else:
                self.status.setText(f"{token_id} was made, but the engine sent no secret.")

        self.engine.http("POST", "/tokens", body, ok=made, err=self._make_failed)

    def _make_failed(self, why: str) -> None:
        self.status.setText(f"Couldn't make the token: {why}")

    def show_secret(self, token_id: str, secret: str) -> SecretDialog:
        d = SecretDialog(token_id, secret, self)
        d.destroyed.connect(lambda: setattr(self, "secret_dialog", None))
        self.secret_dialog = d
        d.open()
        return d

    # ---- revoke ----

    def _ask_revoke(self, token_id: str) -> bool:
        return (
            QMessageBox.warning(
                self,
                "Revoke token",
                f"Revoke {token_id}?\n\nAnything connected with it is cut off at once, and it "
                "can't connect again. This can't be undone: you'd make a new token instead.",
                QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
                QMessageBox.StandardButton.Cancel,
            )
            == QMessageBox.StandardButton.Yes
        )

    def ask_revoke(self) -> None:
        token_id = self.selected_id()
        if token_id is None or not self.connected or not self.confirm_revoke(token_id):
            return
        self.status.setText(f"Revoking {token_id}…")
        self.engine.http(
            "DELETE",
            f"/tokens/{quote(token_id, safe='')}",
            ok=lambda _r: self.refresh(),
            err=lambda why: self.status.setText(f"Couldn't revoke {token_id}: {why}"),
        )


class TokensDialog(QDialog):
    """Booth → API tokens…: the panel in a window of its own, until the plugin manager
    (booth#30) gives it a tab."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("API tokens")
        self.resize(620, 380)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        self.panel = TokensPanel(self)
        col.addWidget(self.panel)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.setContentsMargins(8, 0, 8, 8)
        col.addWidget(buttons)

    def set_engine(self, engine: Any) -> None:
        self.panel.set_engine(engine)
