"""The plugin manager (booth#30): plugins, their permissions, providers and API tokens.

The engine side is castwright/castwright's plugin API (``docs/plugin-api.md``): the
``plugins.*`` admin calls (#236), scoped tokens (#233) and providers (#238). Everything here
goes over the API token the booth already holds:

- ``plugins.list`` and the ``plugin.state`` event, which
  :class:`~castwright_booth.engine.Engine` keeps in ``state["plugins"]``.
- ``plugins.enable {id, scopes}``, ``plugins.grant {id, scopes}``, ``plugins.disable``,
  ``plugins.restart`` and ``plugins.rescan``. Each answers with the plugin's entry.
- ``plugins.log {id, lines}`` → ``{"lines": [...]}``, tokens redacted by the engine. The
  booth redacts again (:func:`redact`) before showing a line.
- ``providers.get`` / ``providers.set``, and the ``providers`` event.
- For an attached plugin, ``POST /tokens {id: <plugin id>, scopes, replace}``: the token
  named after the plugin is its token. The secret is shown once, in
  :class:`~castwright_booth.tokens.SecretDialog`, and kept nowhere.

:class:`PluginManager` is a window with four tabs: Plugins, Providers, Event rules
(:class:`~castwright_booth.rules.RulesPanel`, castwright/castwright#683) and API tokens (the
:class:`~castwright_booth.tokens.TokensPanel` booth#77 added, which was built to be a tab).
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .engine import PLUGIN_UP
from .panels.base import PanelWidget, color, muted_label, restyle
from .rules import RulesPanel
from .tokens import LIVE_SCOPE, SecretDialog, TokensPanel
from .urldocks import PLUGIN_SCHEME, plugin_of

# ---- permissions in plain words ----

#: What each scope lets a plugin do, said the way the grant dialog says it.
PLAIN: dict[str, str] = {
    "state:read": "See the show's status: scenes, audio, stats and what's on program",
    "data:read": "Read on-air data, and its own saved data",
    "data:write:own": "Save its own data",
    "chat:publish": "Publish chat",
    "chat:read": "Read chat",
    "chat:feed:youtube": "Hear YouTube chat from Castwright while live",
    "events:read": "Read stream events, goals, credits and the overlay pages",
    "actions:provide": "Offer actions for the booth, the tablet and the Stream Deck",
    "actions:invoke": "Run other plugins' actions",
    "points:read": "See viewers' points balances",
    "points:spend": "Spend viewers' points",
    "points:award": "Give viewers points, up to a cap per award and per hour",
    "sources:provide": "Offer browser sources for scenes",
    "docks:provide": "Offer docks for the booth",
    "scenes:switch": "Switch scenes and the stream type",
    "scenes:edit": "Read and change your scenes",
    LIVE_SCOPE: "Go live and end the stream",
    "record:control": "Start and stop recording",
    "markers:write": "Drop stream markers",
    "predictions:run": "Run predictions: open, lock, pay out and refund viewers' bets",
    "stream-info:write": "Change the stream's title, category and tags",
    "audio:write": "Change volume, mute and audio sync",
    "audio:duck": "Turn ducking on and off",
    "audio:monitor": "Change what's in your headphones",
    "themes:write": "Install and switch themes",
}

#: Scopes that change what goes out on stream: marked in the grant dialog, and left off
#: until someone ticks them. ``live:control`` is drawn in red as well.
HEAVY = frozenset(
    {
        LIVE_SCOPE,
        "scenes:switch",
        "scenes:edit",
        "record:control",
        "predictions:run",
        "stream-info:write",
        "audio:write",
        "audio:duck",
        "themes:write",
        "actions:invoke",
    }
)

PLATFORM_NAMES = {"twitch": "Twitch", "youtube": "YouTube", "external": "external"}


def plain(scope: str) -> str:
    """``scope`` in plain words: "Publish chat", "Publish Twitch events"."""
    if scope in PLAIN:
        return PLAIN[scope]
    if scope.startswith("events:publish:"):
        platform = scope.removeprefix("events:publish:")
        return f"Publish {PLATFORM_NAMES.get(platform, platform)} events"
    return scope


# ---- states ----

#: States in which the plugin is enabled and granted (whether or not it's up right now).
ENABLED = ("enabled", "starting", "running", "degraded", "crashed", "backoff", "failed", "stopped")
#: What each state says beside a plugin.
STATE_TEXT = {
    "found": "Off",
    "invalid": "Broken manifest",
    "needs-approval": "Needs approval",
    "enabled": "Waiting",
    "starting": "Starting",
    "running": "Running",
    "degraded": "Degraded",
    "crashed": "Crashed",
    "backoff": "Restarting",
    "failed": "Failed",
    "stopped": "Stopped",
}


def state_role(state: Any) -> str:
    """The theme role a state is drawn in."""
    if state == "running":
        return "ok"
    if state in ("invalid", "crashed", "failed"):
        return "danger"
    if state in ("needs-approval", "degraded", "backoff", "enabled", "starting"):
        return "warning"
    return "muted"


def tint(w: QWidget, role: str) -> None:
    """Draws ``w``'s text in the theme's ``role`` colour (the stylesheet styles only muted
    labels), and leaves the role in ``cwRole``."""
    restyle(w, role)
    w.setStyleSheet("" if role == "muted" else f"color: {color(role).name()};")


def state_text(p: dict[str, Any]) -> str:
    s = p.get("state")
    return STATE_TEXT.get(s, s) if isinstance(s, str) else "Unknown"


# ---- logs ----

_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    # The engine's own tokens.
    (re.compile(r"cwt_[0-9A-Za-z]{8,}"), "cwt_[redacted]"),
    # An Authorization header, or anything sent as a bearer.
    (re.compile(r"(?i)\b(bearer|basic)(\s+)[^\s\"',;]+"), r"\1\2[redacted]"),
    # Twitch IRC's PASS.
    (re.compile(r"(?i)\boauth:[0-9a-z]+"), "oauth:[redacted]"),
    # token=…, "access_token": "…", password: …, a stream key in a URL's query.
    (
        re.compile(
            r"(?i)\b((?:access_|refresh_|api_|id_|client_)?(?:token|secret|password|passwd|"
            r"key|sig|signature|auth|authorization)s?)(\"?\s*[:=]\s*\"?)[^\s\"'&,;}]+"
        ),
        r"\1\2[redacted]",
    ),
    # rtmp(s)://host/app/<stream key>.
    (re.compile(r"(?i)\b(rtmps?://[^\s/]+/[^\s/]+/)[^\s\"']+"), r"\1[redacted]"),
)


def redact(line: str) -> str:
    """A log line with anything that looks like a token, key or password blanked. The engine
    redacts its tokens before sending; this is the booth's own pass over what a plugin
    printed, since the booth may be on screen in a stream."""
    for pattern, sub in _REDACTIONS:
        line = pattern.sub(sub, line)
    return line


def log_lines(result: Any) -> list[str]:
    raw = result.get("lines") if isinstance(result, dict) else None
    return [redact(x) for x in raw if isinstance(x, str)] if isinstance(raw, list) else []


#: How many log lines the manager asks for (the engine's default).
LOG_LINES = 200


# ---- plugin pages ----


def resolve_plugin_url(url: str, plugins: dict[str, Any] | None) -> tuple[str | None, str | None]:
    """A dock's URL to load: a ``plugin://<id>/<path>`` URL against the plugin's
    ``base_url``, any other URL as it is. (None, why) when the plugin can't serve it now."""
    pid = plugin_of(url)
    if pid is None:
        return url, None
    if plugins is None:
        return None, "Connect to an engine to open this plugin's page."
    p = plugins.get(pid)
    if p is None:
        return None, f"No plugin {pid} is installed."
    name = p.get("name") or pid
    if p.get("state") not in PLUGIN_UP:
        return None, f"{name} isn't running ({state_text(p).lower()})."
    base = p.get("base_url")
    try:
        ok = isinstance(base, str) and urlsplit(base).scheme in ("http", "https")
    except ValueError:
        ok = False
    if not ok:
        return None, f"{name} gave no address for its pages."
    parts = urlsplit(url)
    out = base.rstrip("/") + (parts.path or "/")
    if parts.query:
        out += "?" + parts.query
    if parts.fragment:
        out += "#" + parts.fragment
    return out, None


def by_name(plugins: dict[str, Any] | None) -> list[tuple[str, dict[str, Any]]]:
    """(id, entry) in the order the manager lists them: by name, ignoring case."""
    return sorted(
        (plugins or {}).items(), key=lambda kv: str(kv[1].get("name") or kv[0]).casefold()
    )


def plugin_dock_id(pid: str, dock_id: str) -> str:
    """The URL dock id for a plugin's dock: the same each time, so a layout keeps it."""
    safe = re.sub(r"[^a-z0-9-]", "-", f"{pid}-{dock_id}".lower())
    return f"url-plugin-{safe}"


def plugin_docks(plugins: dict[str, Any] | None) -> list[tuple[str, dict[str, Any]]]:
    """(plugin id, dock) for each dock the running plugins offer, in name order."""
    out = []
    for pid, p in by_name(plugins):
        provides = p.get("provides") if isinstance(p.get("provides"), dict) else {}
        for d in provides.get("docks") or []:
            if isinstance(d, dict) and isinstance(d.get("id"), str):
                url = d.get("url")
                if not isinstance(url, str) or plugin_of(url) != pid:
                    url = f"{PLUGIN_SCHEME}://{pid}{d.get('path') or '/'}"
                out.append((pid, {**d, "url": url, "name": d.get("name") or d["id"]}))
    return out


# ---- the grant dialog ----


class GrantDialog(QDialog):
    """The permissions a plugin asks for, in plain words, to grant before it runs.

    ``mode`` is ``enable`` (it's off), ``approve`` (it asks for more than was approved, and
    stays down until someone chooses: Approve or Deny) or ``change`` (it's on; this replaces
    its grant). Heavy scopes are marked and start unticked.
    """

    def __init__(self, entry: dict[str, Any], mode: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.entry, self.mode = entry, mode
        #: ``approve`` or ``deny`` once a button was pressed.
        self.choice: str | None = None
        name = entry.get("name") or entry["id"]
        version = entry.get("version") or ""
        asked = [s for s in entry.get("permissions") or [] if isinstance(s, str)]
        granted = {s for s in entry.get("granted") or [] if isinstance(s, str)}
        self.setWindowTitle(f"{name}: permissions")
        col = QVBoxLayout(self)

        heading = {
            "enable": f"Turn on <b>{html.escape(name)}</b> {html.escape(version)}? It asks to:",
            "approve": (
                f"<b>{html.escape(name)}</b> {html.escape(version)} now asks for more than you "
                "approved. It stays off until you choose."
            ),
            "change": f"What <b>{html.escape(name)}</b> may do:",
        }[mode]
        head = QLabel(heading)
        head.setObjectName("grant-heading")
        head.setWordWrap(True)
        col.addWidget(head)

        self.boxes: dict[str, QCheckBox] = {}
        for scope in asked:
            new = mode == "approve" and scope not in granted
            text = plain(scope)
            if scope == LIVE_SCOPE:
                text += ": can take the show live or off air"
            elif scope in HEAVY:
                text += ": changes what goes out"
            if new:
                text += " (new)"
            box = QCheckBox(text)
            box.setObjectName(f"perm-{scope}")
            box.setToolTip(scope)
            if mode == "enable":
                box.setChecked(scope not in HEAVY)
            elif mode == "approve":
                box.setChecked(scope in granted or scope not in HEAVY)
            else:
                box.setChecked(scope in granted)
            if scope == LIVE_SCOPE:
                red = color("danger").name()
                box.setStyleSheet(f"QCheckBox {{ color: {red}; font-weight: bold; }}")
            elif scope in HEAVY:
                box.setStyleSheet(f"QCheckBox {{ color: {color('warning').name()}; }}")
            elif new:
                box.setStyleSheet("QCheckBox { font-weight: bold; }")
            self.boxes[scope] = box
            col.addWidget(box)
        if not asked:
            col.addWidget(muted_label("It asks for no permissions."))
        col.addWidget(
            muted_label(
                "It can do only what's ticked: anything else it tries is refused. "
                "Stream keys, destination URLs and platform tokens are never given to a plugin."
            )
        )

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        ok_text = {"enable": "Enable", "approve": "Approve", "change": "Save"}[mode]
        self.ok = buttons.addButton(ok_text, QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok.setObjectName("grant-ok")
        self.ok.setProperty("cwRole", "accent")
        self.ok.clicked.connect(lambda: self._choose("approve"))
        self.deny: QPushButton | None = None
        if mode == "approve":
            self.deny = buttons.addButton("Deny", QDialogButtonBox.ButtonRole.DestructiveRole)
            self.deny.setObjectName("grant-deny")
            self.deny.setProperty("cwRole", "danger")
            self.deny.setToolTip("Keep it off. Its old grant is kept.")
            self.deny.clicked.connect(lambda: self._choose("deny"))
        buttons.rejected.connect(self.reject)
        col.addWidget(buttons)

    def scopes(self) -> list[str]:
        return [s for s, box in self.boxes.items() if box.isChecked()]

    def _choose(self, choice: str) -> None:
        self.choice = choice
        self.accept()


# ---- the plugins tab ----

NO_ENGINE = "Not connected."
UNSUPPORTED = "This engine has no plugins. Update it to manage them here."
EMPTY = "No plugins found. Put a plugin's folder in the engine's plugins folder, then Rescan."


class PluginsPanel(PanelWidget):
    """The plugins, each with its state, permissions, log and docks."""

    redraw_on = ("plugins",)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-plugins-body")
        #: Opens a plugin's dock: (plugin id, dock from ``provides.docks``). The window sets it.
        self.open_dock: Callable[[str, dict[str, Any]], None] | None = None
        #: Asks before making an attached plugin's token. Tests swap it.
        self.confirm_token: Callable[[str], bool] = self._ask_token
        self.grant_dialog: GrantDialog | None = None
        self.secret_dialog: SecretDialog | None = None
        self._log_for: str | None = None
        #: The selected plugin's state when the log was last read: a change reads it again.
        self._log_state: Any = None

        col = self.column(self)
        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        lcol = QVBoxLayout(left)
        lcol.setContentsMargins(0, 0, 0, 0)
        self.list = QTreeWidget()
        self.list.setObjectName("plugins-list")
        self.list.setHeaderLabels(["Plugin", "Version", "State"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.itemSelectionChanged.connect(self._picked)
        lcol.addWidget(self.list, 1)
        self.empty = muted_label()
        self.empty.setObjectName("plugins-empty")
        lcol.addWidget(self.empty)
        self.rescan_button = QPushButton("Rescan")
        self.rescan_button.setObjectName("plugins-rescan")
        self.rescan_button.setToolTip("Read the engine's plugins folder again")
        self.rescan_button.clicked.connect(self.rescan)
        lcol.addWidget(self.rescan_button)
        split.addWidget(left)

        right = QWidget()
        rcol = QVBoxLayout(right)
        rcol.setContentsMargins(8, 0, 0, 0)
        self.title = QLabel()
        self.title.setObjectName("plugin-title")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        f = self.title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.2)
        self.title.setFont(f)
        rcol.addWidget(self.title)
        self.meta = muted_label()
        self.meta.setObjectName("plugin-meta")
        self.meta.setTextFormat(Qt.TextFormat.PlainText)
        rcol.addWidget(self.meta)
        self.state_label = QLabel()
        self.state_label.setObjectName("plugin-state")
        self.state_label.setWordWrap(True)
        self.state_label.setTextFormat(Qt.TextFormat.PlainText)
        rcol.addWidget(self.state_label)
        self.warnings = QLabel()
        self.warnings.setObjectName("plugin-warnings")
        self.warnings.setWordWrap(True)
        self.warnings.setTextFormat(Qt.TextFormat.PlainText)
        tint(self.warnings, "warning")
        rcol.addWidget(self.warnings)

        buttons = QHBoxLayout()
        self.grant_button = QPushButton("Enable…")
        self.grant_button.setObjectName("plugin-grant")
        self.grant_button.setProperty("cwRole", "accent")
        self.grant_button.clicked.connect(self.ask_grant)
        buttons.addWidget(self.grant_button)
        self.restart_button = QPushButton("Restart")
        self.restart_button.setObjectName("plugin-restart")
        self.restart_button.clicked.connect(self.restart)
        buttons.addWidget(self.restart_button)
        self.disable_button = QPushButton("Disable")
        self.disable_button.setObjectName("plugin-disable")
        self.disable_button.clicked.connect(self.disable)
        buttons.addWidget(self.disable_button)
        self.token_button = QPushButton("Make token…")
        self.token_button.setObjectName("plugin-token")
        self.token_button.setToolTip("An attached plugin connects with a token made for it")
        self.token_button.clicked.connect(self.ask_token)
        buttons.addWidget(self.token_button)
        buttons.addStretch(1)
        rcol.addLayout(buttons)

        rcol.addWidget(QLabel("Permissions"))
        self.perms = QLabel()
        self.perms.setObjectName("plugin-permissions")
        self.perms.setWordWrap(True)
        self.perms.setTextFormat(Qt.TextFormat.RichText)
        rcol.addWidget(self.perms)

        self.docks_box = QWidget()
        self.docks_row = QHBoxLayout(self.docks_box)
        self.docks_row.setContentsMargins(0, 0, 0, 0)
        rcol.addWidget(self.docks_box)

        log_head = QHBoxLayout()
        log_head.addWidget(QLabel("Log"))
        log_head.addStretch(1)
        self.log_button = QPushButton("Refresh log")
        self.log_button.setObjectName("plugin-log-refresh")
        self.log_button.clicked.connect(self.fetch_log)
        log_head.addWidget(self.log_button)
        rcol.addLayout(log_head)
        self.log = QPlainTextEdit()
        self.log.setObjectName("plugin-log")
        self.log.setReadOnly(True)
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.log.setPlaceholderText("Nothing in its log yet.")
        rcol.addWidget(self.log, 1)
        self.status = muted_label()
        self.status.setObjectName("plugins-status")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        rcol.addWidget(self.status)
        split.addWidget(right)
        split.setStretchFactor(1, 2)
        col.addWidget(split, 1)
        self.render("all")

    # ---- state ----

    @property
    def connected(self) -> bool:
        return self.engine is not None and bool(getattr(self.engine, "is_open", False))

    @property
    def plugins(self) -> dict[str, dict[str, Any]] | None:
        p = self.state.get("plugins")
        return p if isinstance(p, dict) else None

    def selected_id(self) -> str | None:
        items = self.list.selectedItems()
        return items[0].data(0, Qt.ItemDataRole.UserRole) if items else None

    def selected(self) -> dict[str, Any] | None:
        pid = self.selected_id()
        return (self.plugins or {}).get(pid) if pid else None

    def select(self, pid: str) -> None:
        for i in range(self.list.topLevelItemCount()):
            item = self.list.topLevelItem(i)
            item.setSelected(item.data(0, Qt.ItemDataRole.UserRole) == pid)

    def render(self, change: str) -> None:
        picked = self.selected_id()
        plugins = self.plugins
        self.list.blockSignals(True)
        self.list.clear()
        for pid, p in by_name(plugins):
            item = QTreeWidgetItem([str(p.get("name") or pid), str(p.get("version") or ""), ""])
            item.setText(2, state_text(p))
            item.setData(0, Qt.ItemDataRole.UserRole, pid)
            role = state_role(p.get("state"))
            if role != "muted":
                item.setForeground(2, color(role))
            if p.get("reason"):
                item.setToolTip(2, str(p["reason"]))
            self.list.addTopLevelItem(item)
            if pid == picked:
                item.setSelected(True)
        if self.list.selectedItems() == [] and self.list.topLevelItemCount():
            self.list.topLevelItem(0).setSelected(True)
        self.list.blockSignals(False)
        for i in range(3):
            self.list.resizeColumnToContents(i)
        if not self.connected:
            self.empty.setText(NO_ENGINE)
        elif plugins is None:
            self.empty.setText(UNSUPPORTED)
        else:
            self.empty.setText("" if plugins else EMPTY)
        self.empty.setVisible(bool(self.empty.text()))
        self.rescan_button.setEnabled(self.connected and plugins is not None)
        now = (self.selected() or {}).get("state")
        if change == "plugins" and self.selected_id() == picked and now != self._log_state:
            # What the last action said is old news once its state moves on.
            self.status.setText("")
        self._details(
            fetch_log=self.selected_id() != picked or change == "all" or now != self._log_state
        )

    def _picked(self) -> None:
        self.status.setText("")
        self._details(fetch_log=True)

    def _details(self, fetch_log: bool = False) -> None:
        p = self.selected()
        on = p is not None and self.connected
        for w in (self.grant_button, self.restart_button, self.disable_button, self.token_button):
            w.setEnabled(False)
        self.token_button.setVisible(False)
        self._clear_docks()
        if p is None:
            self.title.setText("")
            self.meta.setText("")
            self.state_label.setText("")
            self.warnings.hide()
            self.perms.setText("")
            self.log.clear()
            self._log_for = None
            self.log_button.setEnabled(False)
            return
        pid = p["id"]
        state = p.get("state")
        self.title.setText(str(p.get("name") or pid))
        meta = [f"{pid}", str(p.get("version") or "")]
        if p.get("licence"):
            meta.append(str(p["licence"]))
        if p.get("mode"):
            meta.append(str(p["mode"]))
        self.meta.setText(" · ".join(m for m in meta if m))
        if p.get("description"):
            self.meta.setText(self.meta.text() + "\n" + str(p["description"]))
        why = f": {p['reason']}" if p.get("reason") else ""
        self.state_label.setText(f"{state_text(p)}{why}")
        tint(self.state_label, state_role(state))
        warnings = [w for w in p.get("warnings") or [] if isinstance(w, str)]
        self.warnings.setText("\n".join(warnings))
        self.warnings.setVisible(bool(warnings))
        self.perms.setText(self._perms_html(p))

        # What can be done from here, by state.
        self.grant_button.setText(
            "Review permissions…"
            if state == "needs-approval"
            else "Enable…"
            if state == "found"
            else "Permissions…"
        )
        self.grant_button.setEnabled(on and state in ("found", "needs-approval", *ENABLED))
        self.restart_button.setEnabled(on and state in ENABLED)
        self.disable_button.setEnabled(on and state in (*ENABLED, "needs-approval"))
        attached = p.get("mode") == "attached"
        self.token_button.setVisible(attached)
        self.token_button.setEnabled(on and attached and state in ENABLED)

        for dpid, dock in plugin_docks({pid: p}):
            b = QPushButton(f"Open {dock['name']}")
            b.setObjectName(f"plugin-dock-{dock['id']}")
            b.clicked.connect(lambda _=False, d=dock, i=dpid: self._open_dock(i, d))
            self.docks_row.addWidget(b)
        self.docks_row.addStretch(1)

        self.log_button.setEnabled(on)
        if fetch_log or self._log_for != pid:
            self.fetch_log()

    def _clear_docks(self) -> None:
        while self.docks_row.count():
            w = self.docks_row.takeAt(0).widget()
            if w is not None:
                w.deleteLater()

    @staticmethod
    def _perms_html(p: dict[str, Any]) -> str:
        asked = [s for s in p.get("permissions") or [] if isinstance(s, str)]
        granted = {s for s in p.get("granted") or [] if isinstance(s, str)}
        if not asked:
            return "<i>None asked for.</i>" if p.get("state") != "invalid" else ""
        rows = []
        for s in asked:
            words = html.escape(plain(s))
            if s == LIVE_SCOPE:
                words = f"<b style='color:{color('danger').name()}'>{words}</b>"
            elif s in HEAVY:
                words = f"<span style='color:{color('warning').name()}'>{words}</span>"
            mark = "✓" if s in granted else "·"
            tail = "" if s in granted else " <i>(not granted)</i>"
            rows.append(f"{mark} {words}{tail}")
        return "<br>".join(rows)

    def _open_dock(self, pid: str, dock: dict[str, Any]) -> None:
        if self.open_dock is not None:
            self.open_dock(pid, dock)

    # ---- calls ----

    def _call(self, method: str, params: dict[str, Any], doing: str, done: str, what: str) -> None:
        if not self.connected:
            return
        self.status.setText(doing)

        def ok(entry: Any) -> None:
            self.engine.take_plugin(entry)
            self.status.setText(done)

        def err(why: str) -> None:
            self.status.setText(f"Couldn't {what}: {why}")

        self.engine.call(method, params, ok=ok, err=err)

    def ask_grant(self) -> GrantDialog | None:
        """Enable…, Review permissions… or Permissions… (window-modal, not blocking)."""
        p = self.selected()
        if p is None or not self.connected:
            return None
        state = p.get("state")
        mode = {"found": "enable", "needs-approval": "approve"}.get(state, "change")
        d = GrantDialog(p, mode, self)
        d.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        pid = p["id"]
        d.accepted.connect(lambda: self._granted(pid, mode, d.choice, d.scopes()))
        d.destroyed.connect(lambda: setattr(self, "grant_dialog", None))
        self.grant_dialog = d
        d.open()
        return d

    def _granted(self, pid: str, mode: str, choice: str | None, scopes: list[str]) -> None:
        name = ((self.plugins or {}).get(pid) or {}).get("name") or pid
        if choice == "deny":
            self._call(
                "plugins.disable", {"id": pid}, "Turning it off…", f"{name} stays off.", "deny it"
            )
        elif mode == "change":
            self._call(
                "plugins.grant",
                {"id": pid, "scopes": scopes},
                "Saving…",
                "Permissions saved.",
                "save its permissions",
            )
        else:
            self._call(
                "plugins.enable",
                {"id": pid, "scopes": scopes},
                "Enabling…",
                f"{name} is on.",
                "enable it",
            )

    def restart(self) -> None:
        p = self.selected()
        if p is not None:
            self._call(
                "plugins.restart", {"id": p["id"]}, "Restarting…", "Restarted.", "restart it"
            )

    def disable(self) -> None:
        p = self.selected()
        if p is not None:
            self._call("plugins.disable", {"id": p["id"]}, "Disabling…", "Disabled.", "disable it")

    def rescan(self) -> None:
        if not self.connected:
            return
        self.status.setText("Rescanning…")

        def ok(r: Any) -> None:
            self.engine.take_plugins(r)
            self.status.setText("Rescanned.")

        self.engine.call(
            "plugins.rescan",
            ok=ok,
            err=lambda why: self.status.setText(f"Couldn't rescan: {why}"),
        )

    def fetch_log(self) -> None:
        p = self.selected()
        if p is None or not self.connected:
            return
        pid = p["id"]
        self._log_for = pid
        self._log_state = p.get("state")

        def ok(r: Any) -> None:
            if self._log_for != pid:
                return
            self.log.setPlainText("\n".join(log_lines(r)))
            bar = self.log.verticalScrollBar()
            bar.setValue(bar.maximum())

        def err(why: str) -> None:
            if self._log_for == pid:
                self.log.setPlainText("")
                self.log.setPlaceholderText(f"Couldn't read its log: {why}")

        self.engine.call("plugins.log", {"id": pid, "lines": LOG_LINES}, ok=ok, err=err)

    # ---- an attached plugin's token ----

    def _ask_token(self, name: str) -> bool:
        return (
            QMessageBox.question(
                self,
                "Make a token",
                f"Make a token for {name}?\n\nIt's shown once, for you to put in the plugin's "
                "own settings. A token made for it before stops working.",
                QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
                QMessageBox.StandardButton.Cancel,
            )
            == QMessageBox.StandardButton.Yes
        )

    def ask_token(self) -> None:
        p = self.selected()
        if p is None or not self.connected or p.get("mode") != "attached":
            return
        pid, name = p["id"], p.get("name") or p["id"]
        if not self.confirm_token(name):
            return
        scopes = [s for s in p.get("granted") or [] if isinstance(s, str)]
        self.status.setText("Making its token…")

        def made(r: Any) -> None:
            secret = r.get("token") if isinstance(r, dict) else None
            if not isinstance(secret, str) or not secret:
                self.status.setText("The token was made, but the engine sent no secret.")
                return
            self.show_secret(pid, secret)
            # The engine ties a plugin to the token named after it when its grant is set.
            self._call(
                "plugins.grant",
                {"id": pid, "scopes": scopes},
                "Linking the token…",
                f"Token made. Put it in {name}'s settings.",
                "link its token",
            )

        self.engine.http(
            "POST",
            "/tokens",
            {"id": pid, "scopes": scopes, "replace": True},
            ok=made,
            err=lambda why: self.status.setText(f"Couldn't make its token: {why}"),
        )

    def show_secret(self, pid: str, secret: str) -> SecretDialog:
        d = SecretDialog(pid, secret, self)
        d.destroyed.connect(lambda: setattr(self, "secret_dialog", None))
        self.secret_dialog = d
        d.open()
        return d


# ---- the providers tab ----

PLATFORMS = ("twitch", "youtube")
KINDS = (("chat", "Chat"), ("events", "Events"), ("viewers", "Viewers"), ("subs", "Subs"))
NO_PROVIDERS = "This engine has no providers. Update it to choose them here."


class ProvidersPanel(PanelWidget):
    """Who supplies chat, events, viewers and subs, per platform (``providers.get`` /
    ``providers.set``)."""

    redraw_on = ("providers", "plugins")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-providers-body")
        col = self.column(self)
        col.addWidget(
            muted_label(
                "Each kind of thing has one provider per platform. Anything from another is "
                "dropped. When a provider is down its slots go quiet: nothing switches by "
                "itself, since switching mid-stream can count totals twice."
            )
        )
        grid = QGridLayout()
        for c, platform in enumerate(PLATFORMS):
            grid.addWidget(QLabel(f"<b>{PLATFORM_NAMES[platform]}</b>"), 0, c + 1)
        self.boxes: dict[str, QComboBox] = {}
        for r, (kind, label) in enumerate(KINDS):
            grid.addWidget(QLabel(label), r + 1, 0)
            for c, platform in enumerate(PLATFORMS):
                slot = f"{kind}.{platform}"
                box = QComboBox()
                box.setObjectName(f"provider-{slot}")
                box.activated.connect(lambda _i, s=slot: self._picked(s))
                self.boxes[slot] = box
                grid.addWidget(box, r + 1, c + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)
        col.addLayout(grid)
        self.quiet = QLabel()
        self.quiet.setObjectName("providers-quiet")
        self.quiet.setWordWrap(True)
        self.quiet.setTextFormat(Qt.TextFormat.PlainText)
        tint(self.quiet, "warning")
        col.addWidget(self.quiet)
        self.status = muted_label()
        self.status.setObjectName("providers-status")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        col.addWidget(self.status)
        col.addStretch(1)
        self.render("all")

    @property
    def connected(self) -> bool:
        return self.engine is not None and bool(getattr(self.engine, "is_open", False))

    def render(self, change: str) -> None:
        slots = self.state.get("providers")
        plugins = self.state.get("plugins") or {}
        on = self.connected and isinstance(slots, dict)
        quiet = []
        for slot, box in self.boxes.items():
            kind = slot.split(".")[0]
            current = slots.get(slot) if isinstance(slots, dict) else None
            choices: list[tuple[str, str]] = []
            if kind != "chat":
                choices.append(("engine", "Engine"))
            for pid, p in by_name(plugins):
                if p.get("state") == "invalid":
                    continue
                label = str(p.get("name") or pid)
                if p.get("state") not in PLUGIN_UP:
                    label += f" ({state_text(p).lower()})"
                choices.append((pid, label))
            choices.append(("off", "Off"))
            if isinstance(current, str) and current not in [v for v, _ in choices]:
                choices.append((current, f"{current} (not installed)"))
            box.blockSignals(True)
            box.clear()
            for value, label in choices:
                box.addItem(label, value)
            if isinstance(current, str):
                box.setCurrentIndex(box.findData(current))
            box.blockSignals(False)
            box.setEnabled(on)
            p = plugins.get(current) if isinstance(current, str) else None
            if (
                isinstance(current, str)
                and current not in ("engine", "off")
                and (p is None or p.get("state") not in PLUGIN_UP)
            ):
                platform = PLATFORM_NAMES[slot.split(".")[1]]
                who = (p or {}).get("name") or current
                quiet.append(f"{platform} {kind} is quiet: {who} isn't running.")
        self.quiet.setText("\n".join(dict.fromkeys(quiet)))
        self.quiet.setVisible(bool(quiet) and on)
        if not self.connected:
            self.status.setText(NO_ENGINE)
        elif slots is None:
            self.status.setText(NO_PROVIDERS)
        elif change in ("all", "providers"):
            self.status.setText("")

    def _picked(self, slot: str) -> None:
        box = self.boxes[slot]
        value = box.currentData()
        if not self.connected or not isinstance(value, str):
            return
        self.status.setText("Saving…")

        def ok(r: Any) -> None:
            self.engine.take_providers(r)
            self.status.setText("Saved.")

        def err(why: str) -> None:
            self.render("all")
            self.status.setText(f"Couldn't change it: {why}")

        self.engine.call("providers.set", {slot: value}, ok=ok, err=err)


# ---- the window ----

TABS = ("plugins", "providers", "rules", "tokens")


class PluginManager(QDialog):
    """Booth → Plugins…: plugins, providers, event rules and API tokens, as tabs."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Plugins")
        self.resize(820, 560)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("plugin-manager-tabs")
        self.plugins = PluginsPanel()
        self.providers = ProvidersPanel()
        self.rules = RulesPanel()
        self.tokens = TokensPanel()
        self.tabs.addTab(self.plugins, "Plugins")
        self.tabs.addTab(self.providers, "Providers")
        self.tabs.addTab(self.rules, "Event rules")
        self.tabs.addTab(self.tokens, "API tokens")
        col.addWidget(self.tabs, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.setContentsMargins(8, 0, 8, 8)
        col.addWidget(buttons)

    def set_engine(self, engine: Any) -> None:
        for panel in (self.plugins, self.providers, self.rules, self.tokens):
            panel.set_engine(engine)

    def show_tab(self, tab: str) -> None:
        self.tabs.setCurrentIndex(TABS.index(tab) if tab in TABS else 0)
