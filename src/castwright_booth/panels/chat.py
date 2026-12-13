"""Chat (booth#29): both platforms' chat in one list, read from the engine's chat stream.

The engine relays what the chat provider (duplexchat, by default) publishes: a backlog from
``chat.get``, then ``chat.message`` and the removals. Each line shows its platform, the name in
its colour with role marks, and the message with emotes as images the height of a line. A
highlight gets the accent's background and a system line (a raid notice) is muted. The list
follows new lines until you scroll up; then a button jumps back to the newest.

The reply box calls the provider's ``chat.send`` action. There's no local echo: your message
shows when the provider publishes it back.

**Chat text stays in memory.** Nothing here logs it or writes it to settings, the reply box
included.
"""

from __future__ import annotations

import contextlib
import hashlib
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
    QTextImageFormat,
)
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..engine import PLUGIN_UP
from .base import PanelWidget, color, current_theme, muted_label, restyle

PLATFORMS = ("twitch", "youtube")
#: The platform badge's letters (its colour is the theme's `twitch` / `youtube`).
BADGES = {"twitch": "TW", "youtube": "YT"}
#: The platforms' names, for the reply box.
PLATFORM_NAMES = {"twitch": "Twitch", "youtube": "YouTube"}
#: Role marks, in the order they're shown.
ROLES = (
    ("broadcaster", "HOST"),
    ("moderator", "MOD"),
    ("vip", "VIP"),
    ("member", "MEM"),
    ("subscriber", "SUB"),
    ("verified", "✓"),
)
#: Names without a colour of their own get one of these, by user id.
NAME_COLORS = ("#E05A47", "#3BA55D", "#4F8EF7", "#D9A21B", "#B464E0", "#1DB3A8", "#E0699B")
#: What the reply box offers to send to (shown only when the action takes a platform).
TARGET_BOTH = "both"
#: The most emote images kept, and the most bytes one may be.
EMOTE_CACHE = 400
EMOTE_MAX_BYTES = 512 * 1024
EMOTE_TIMEOUT_MS = 10_000
#: Padding either side of a platform badge's letters.
THIN = "\N{THIN SPACE}"

Fetch = Callable[[str, Callable[[bytes], None], Callable[[str], None]], None]


class EmoteCache(QObject):
    """Emote images by URL: fetched once, without the engine's token, and kept (the last
    :data:`EMOTE_CACHE`). ``loaded`` says one arrived and ``failed`` that one never will;
    a failed one shows as its alt text."""

    loaded = Signal(str)
    failed = Signal(str)

    def __init__(self, fetch: Fetch | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._fetch = fetch or self._fetch_http
        self._images: OrderedDict[str, QImage] = OrderedDict()
        self._failed: set[str] = set()
        self._pending: set[str] = set()
        self._net: QNetworkAccessManager | None = None

    def image(self, url: str) -> QImage | None:
        img = self._images.get(url)
        if img is not None:
            self._images.move_to_end(url)
        return img

    def has_failed(self, url: str) -> bool:
        return url in self._failed or not url.startswith("https://")

    def want(self, url: str) -> None:
        """Starts fetching ``url`` unless it's here, on its way, or known to fail."""
        if url in self._images or url in self._pending or url in self._failed:
            return
        if not url.startswith("https://"):
            self._failed.add(url)
            self.failed.emit(url)
            return
        self._pending.add(url)

        def ok(data: bytes) -> None:
            self._pending.discard(url)
            img = QImage.fromData(data)
            if img.isNull():
                self._fail(url)
                return
            self._images[url] = img
            while len(self._images) > EMOTE_CACHE:
                self._images.popitem(last=False)
            self.loaded.emit(url)

        self._fetch(url, ok, lambda _why: self._fail(url))

    def _fail(self, url: str) -> None:
        self._pending.discard(url)
        self._failed.add(url)
        self.failed.emit(url)

    def _fetch_http(self, url: str, ok: Callable[[bytes], None], err: Callable[[str], None]):
        if self._net is None:
            self._net = QNetworkAccessManager(self)
        req = QNetworkRequest(QUrl(url))
        req.setTransferTimeout(EMOTE_TIMEOUT_MS)
        reply = self._net.get(req)

        def finished() -> None:
            data = bytes(reply.readAll().data())
            failed = reply.error() != QNetworkReply.NetworkError.NoError
            reply.deleteLater()
            if failed or len(data) > EMOTE_MAX_BYTES:
                err("fetch failed")
            else:
                ok(data)

        reply.finished.connect(finished)


class ChatView(QTextBrowser):
    """The lines. Emotes are images named by their URL: :meth:`loadResource` hands out the
    cached image, or a blank square the size of a line while it's on its way."""

    #: A line was clicked: its index in the panel's messages.
    line_clicked = Signal(int)

    def __init__(self, emotes: EmoteCache, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.emotes = emotes
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setUndoRedoEnabled(False)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.document().setDocumentMargin(6)
        self.jump = QPushButton("New messages ↓", self)
        self.jump.setObjectName("chat-jump")
        restyle(self.jump, "accent")
        self.jump.hide()

    def line_height(self) -> int:
        return self.fontMetrics().height()

    def loadResource(self, kind: int, url: QUrl) -> Any:
        if kind == QTextDocument.ResourceType.ImageResource.value:
            key = url.toString()
            img = self.emotes.image(key)
            if img is not None:
                return img
            self.emotes.want(key)
            h = self.line_height()
            blank = QImage(h, h, QImage.Format.Format_ARGB32)
            blank.fill(Qt.GlobalColor.transparent)
            return blank
        return super().loadResource(kind, url)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.place_jump()

    def place_jump(self) -> None:
        self.jump.adjustSize()
        vp = self.viewport().geometry()
        self.jump.move(
            vp.left() + (vp.width() - self.jump.width()) // 2,
            vp.bottom() - self.jump.height() - 8,
        )

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and not self.textCursor().hasSelection():
            self.line_clicked.emit(self.cursorForPosition(event.position().toPoint()).blockNumber())


def name_color(user: dict[str, Any], dark: bool) -> QColor:
    """The name's colour: the platform's, made readable on this theme, or one by user id."""
    c = QColor(user.get("color") or "")
    if not c.isValid():
        digest = hashlib.sha1(str(user.get("id", "")).encode()).digest()
        c = QColor(NAME_COLORS[digest[0] % len(NAME_COLORS)])
    lightness = c.lightnessF()
    if dark and lightness < 0.45:
        c = QColor.fromHslF(c.hslHueF(), c.hslSaturationF(), 0.62)
    elif not dark and lightness > 0.6:
        c = QColor.fromHslF(c.hslHueF(), c.hslSaturationF(), 0.38)
    return c


def message_text(m: dict[str, Any]) -> str:
    """The message as plain text, emotes as their alt text (for tests and accessibility)."""
    out = []
    for p in m.get("parts") or []:
        if not isinstance(p, dict):
            continue
        if p.get("type") == "emote":
            out.append(str(p.get("alt") or ""))
        else:
            out.append(str(p.get("text") or ""))
    return "".join(out)


NO_PROVIDER = "No chat provider is set. Choose one in the plugin manager."
NO_PROVIDER_LINKED = (
    'No chat provider is set. Choose one in the <a href="plugins">plugin manager</a>.'
)


class ChatPanel(PanelWidget):
    redraw_on = ("chat", "providers", "plugins")

    #: How close to the bottom (in pixels) still counts as following the newest line.
    PIN_SLACK = 4

    def __init__(self, fetch: Fetch | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.emotes = EmoteCache(fetch, self)
        self.emotes.loaded.connect(self._emote_loaded)
        self.emotes.failed.connect(lambda _u: self._rebuild_soon.start())
        self.messages: list[dict[str, Any]] = []
        self.pinned = True
        self._rebuilding = False
        self._rebuild_soon = QTimer(self)
        self._rebuild_soon.setSingleShot(True)
        self._rebuild_soon.setInterval(30)
        self._rebuild_soon.timeout.connect(self.rebuild)

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.notice = muted_label()
        self.notice.setObjectName("chat-notice")
        self.notice.setContentsMargins(8, 6, 8, 6)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.linkActivated.connect(lambda _href: self._open_plugins())
        col.addWidget(self.notice)
        #: Opens the plugin manager's Providers tab; the window sets it (booth#30).
        self.open_plugins: Callable[[], None] | None = None
        self.empty = muted_label("Not connected.")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(self.empty, 1)
        self.view = ChatView(self.emotes)
        self.view.setObjectName("chat-view")
        self.view.line_clicked.connect(self._aim_at_line)
        col.addWidget(self.view, 1)
        bar = self.view.verticalScrollBar()
        bar.valueChanged.connect(self._scrolled)
        bar.rangeChanged.connect(self._range_changed)
        self.view.jump.clicked.connect(self.jump_to_newest)

        # The reply box.
        self.reply = QWidget()
        row = QHBoxLayout(self.reply)
        row.setContentsMargins(6, 6, 6, 6)
        row.setSpacing(6)
        self.target = QComboBox()
        self.target.setObjectName("chat-target")
        self.target.setToolTip("Where a reply goes")
        self.target.setAccessibleName("Reply goes to")
        self.target.currentIndexChanged.connect(
            lambda _i: self.input.setPlaceholderText(self.reply_goes_to())
        )
        self.input = QLineEdit()
        self.input.setObjectName("chat-input")
        self.input.setAccessibleName("Reply")
        self.input.setMaxLength(500)
        self.input.returnPressed.connect(self.send)
        self.send_button = QPushButton("Send")
        self.send_button.clicked.connect(self.send)
        # Wipes the chat everywhere it's shown: the overlay on stream, the dock, this panel.
        self.clear_button = QPushButton("Clear")
        self.clear_button.setObjectName("chat-clear")
        self.clear_button.setToolTip(
            "Clear chat from the overlay, the dock and here. "
            "Nothing is deleted on Twitch or YouTube."
        )
        self.clear_button.clicked.connect(self.clear)
        #: Asks before clearing; tests replace it.
        self.confirm: Callable[[str, str], bool] = self._confirm
        row.addWidget(self.target)
        row.addWidget(self.input, 1)
        row.addWidget(self.send_button)
        row.addWidget(self.clear_button)
        col.addWidget(self.reply)
        self.result = muted_label()
        self.result.setObjectName("chat-result")
        self.result.setContentsMargins(8, 0, 8, 6)
        self.result.setTextFormat(Qt.TextFormat.PlainText)
        col.addWidget(self.result)
        self.result.hide()
        self._sending = False
        self._clearing = False

    # ---- following the engine ----

    def set_engine(self, engine) -> None:
        if self.engine is not None:
            with contextlib.suppress(RuntimeError, TypeError):
                self.engine.chat.disconnect(self._on_chat)
        super().set_engine(engine)
        if engine is not None:
            engine.chat.connect(self._on_chat)
        self._take_all()

    def _on_chat(self, kind: str, data: Any) -> None:
        if self.sender() is not self.engine:
            return
        if kind == "message" and isinstance(data, dict):
            self._append(data["message"], data.get("dropped", 0))
        else:
            self._take_all()

    def _take_all(self) -> None:
        chat = self.state.get("chat")
        self.messages = list(chat["messages"]) if chat else []
        self.rebuild()
        self._show_state()

    def render(self, change: str) -> None:
        if change in ("all", "phase", "chat"):
            self._take_all()
        self._show_state()

    # ---- the lines ----

    def rebuild(self) -> None:
        """Draws every kept line again: after a backlog, a removal, a failed emote or a new
        theme. Keeps the place you scrolled to, or the bottom when following."""
        self._rebuild_soon.stop()
        bar = self.view.verticalScrollBar()
        was = bar.value()
        self._rebuilding = True
        doc = self.view.document()
        doc.clear()
        cursor = QTextCursor(doc)
        for i, m in enumerate(self.messages):
            self._write(cursor, m, first=i == 0)
        self._rebuilding = False
        if self.pinned:
            bar.setValue(bar.maximum())
        else:
            bar.setValue(min(was, bar.maximum()))
        self._show_state()

    def _append(self, m: dict[str, Any], dropped: int) -> None:
        doc = self.view.document()
        bar = self.view.verticalScrollBar()
        if dropped:
            before = doc.size().height()
            self._drop_front(dropped)
            if not self.pinned:
                # Keep the lines you're reading where they are.
                bar.setValue(max(0, bar.value() - int(before - doc.size().height())))
        self.messages.append(m)
        cursor = QTextCursor(doc)
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self._write(cursor, m, first=len(self.messages) == 1)
        if self.pinned:
            bar.setValue(bar.maximum())
        else:
            self.view.jump.show()
            self.view.place_jump()
        self._show_state()

    def _drop_front(self, n: int) -> None:
        doc = self.view.document()
        n = min(n, len(self.messages))
        del self.messages[:n]
        if not self.messages:
            doc.clear()
            return
        cursor = QTextCursor(doc)
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.movePosition(QTextCursor.MoveOperation.NextBlock, QTextCursor.MoveMode.KeepAnchor, n)
        cursor.removeSelectedText()
        # The block that's left took the removed one's format: give it its own back.
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.setBlockFormat(self._block_format(self.messages[0]))

    def _block_format(self, m: dict[str, Any]) -> QTextBlockFormat:
        fmt = QTextBlockFormat()
        fmt.setTopMargin(2)
        fmt.setBottomMargin(2)
        if m.get("kind") == "highlight":
            fmt.setBackground(color("accent-soft"))
            fmt.setLeftMargin(0)
        else:
            fmt.clearBackground()
        return fmt

    def _write(self, cursor: QTextCursor, m: dict[str, Any], first: bool) -> None:
        dark = current_theme().colors["bg"].lightnessF() < 0.5
        base = QTextCharFormat()
        base.setForeground(color("fg"))
        if first:
            cursor.setBlockFormat(self._block_format(m))
            cursor.setBlockCharFormat(base)
        else:
            cursor.insertBlock(self._block_format(m), base)
        kind = m.get("kind")
        user = m.get("user") or {}

        small = QTextCharFormat(base)
        small.setFontWeight(QFont.Weight.Bold)
        small.setFontPointSize(max(6.0, self.font().pointSizeF() * 0.75))

        platform = m.get("platform")
        letters = BADGES.get(platform, str(platform or "?")[:2].upper())
        fill = color(platform) if platform in BADGES else color("muted")
        badge = QTextCharFormat(small)
        badge.setBackground(fill)
        badge.setForeground(QColor("#ffffff"))
        badge.setToolTip(str(platform))
        cursor.insertText(f"{THIN}{letters}{THIN}", badge)
        cursor.insertText(" ", base)

        if kind == "system":
            text = QTextCharFormat(base)
            text.setForeground(color("muted"))
            text.setFontItalic(True)
            self._write_parts(cursor, m, text)
            return

        roles = user.get("roles") if isinstance(user.get("roles"), list) else []
        for role, mark in ROLES:
            if role in roles:
                f = QTextCharFormat(small)
                f.setForeground(color("muted"))
                f.setToolTip(role)
                cursor.insertText(mark, f)
                cursor.insertText(" ", base)

        name = QTextCharFormat(base)
        name.setFontWeight(QFont.Weight.Bold)
        name.setForeground(name_color(user, dark))
        cursor.insertText(str(user.get("display") or user.get("login") or "?"), name)
        cursor.insertText(": ", base)
        self._write_parts(cursor, m, base)

    def _write_parts(self, cursor: QTextCursor, m: dict[str, Any], fmt: QTextCharFormat) -> None:
        line = self.view.line_height()
        for p in m.get("parts") or []:
            if not isinstance(p, dict):
                continue
            if p.get("type") == "emote":
                url = str(p.get("url") or "")
                alt = str(p.get("alt") or "")
                if not url or self.emotes.has_failed(url):
                    cursor.insertText(alt, fmt)
                    continue
                img = QTextImageFormat()
                img.setName(url)
                img.setHeight(line)
                img.setToolTip(alt)
                img.setProperty(QTextFormat.Property.ImageAltText, alt)
                cursor.insertImage(img)
            else:
                cursor.insertText(str(p.get("text") or ""), fmt)

    def _emote_loaded(self, url: str) -> None:
        doc = self.view.document()
        img = self.emotes.image(url)
        if img is None:
            return
        doc.addResource(QTextDocument.ResourceType.ImageResource.value, QUrl(url), img)
        doc.markContentsDirty(0, doc.characterCount())
        self.view.viewport().update()

    # ---- scrolling ----

    def _scrolled(self, value: int) -> None:
        if self._rebuilding:
            return
        bar = self.view.verticalScrollBar()
        self.pinned = value >= bar.maximum() - self.PIN_SLACK
        if self.pinned:
            self.view.jump.hide()

    def _range_changed(self, _lo: int, hi: int) -> None:
        if self.pinned and not self._rebuilding:
            self.view.verticalScrollBar().setValue(hi)

    def jump_to_newest(self) -> None:
        self.pinned = True
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.view.jump.hide()

    def _open_plugins(self) -> None:
        if self.open_plugins is not None:
            self.open_plugins()

    # ---- state ----

    def _providers(self) -> dict[str, str]:
        """Platform → the plugin providing its chat."""
        if self.engine is None:
            return {}
        return {p: pid for p in PLATFORMS if (pid := self.engine.chat_provider(p))}

    def _problem(self) -> str | None:
        """Why chat may not be coming, for the notice; None when it should be."""
        s = self.state
        if self.engine is None or not self.engine.is_open:
            return None
        providers = s.get("providers")
        if providers is None:
            return None  # an engine without providers: nothing to say
        mine = self._providers()
        if not mine:
            return NO_PROVIDER
        plugins = s.get("plugins")
        if plugins is None:
            return None
        for pid in dict.fromkeys(mine.values()):
            p = plugins.get(pid)
            if p is None:
                return f"The chat provider {pid} isn't installed."
            if p.get("state") not in PLUGIN_UP:
                why = f": {p['reason']}" if p.get("reason") else ""
                return f"{p.get('name') or pid} is {p.get('state') or 'down'}{why}. Chat is paused."
        return None

    def _send_action(self, pid: str) -> dict[str, Any] | None:
        return self._action(pid, "chat.send")

    def _clear_action(self, pid: str) -> dict[str, Any] | None:
        return self._action(pid, "chat.clear")

    def _action(self, pid: str, action_id: str) -> dict[str, Any] | None:
        plugins = self.state.get("plugins") or {}
        p = plugins.get(pid)
        if not p or p.get("state") not in PLUGIN_UP:
            return None
        return next((a for a in p.get("actions") or [] if a.get("id") == action_id), None)

    def _clear_calls(self) -> list[tuple[str, dict[str, Any]]]:
        """The `chat.clear` calls that clear every platform's chat: one per provider, with a
        `platform` only when it provides some platforms and its action takes one."""
        mine = {p: pid for p, pid in self._providers().items() if self._clear_action(pid)}
        calls: list[tuple[str, dict[str, Any]]] = []
        for pid in dict.fromkeys(mine.values()):
            platforms = [p for p, owner in mine.items() if owner == pid]
            provides_all = all(self.engine.chat_provider(p) == pid for p in PLATFORMS)
            if provides_all or not self._takes_platform(self._clear_action(pid) or {}):
                calls.append((pid, {}))
            else:
                calls.extend((pid, {"platform": p}) for p in platforms)
        return calls

    @staticmethod
    def _takes_platform(action: dict[str, Any]) -> bool:
        params = action.get("params")
        props = params.get("properties") if isinstance(params, dict) else None
        return isinstance(props, dict) and "platform" in props

    @staticmethod
    def _platform_values(action: dict[str, Any]) -> list[Any]:
        """The values `chat.send`'s `platform` param allows, if its schema lists them."""
        params = action.get("params")
        props = params.get("properties") if isinstance(params, dict) else None
        platform = props.get("platform") if isinstance(props, dict) else None
        values = platform.get("enum") if isinstance(platform, dict) else None
        return values if isinstance(values, list) else []

    def _targets(self) -> list[tuple[str, str]]:
        """What the reply box can send to: (target, label). Empty when nothing can."""
        mine = {p: pid for p, pid in self._providers().items() if self._send_action(pid)}
        if not mine:
            return []
        if not all(self._takes_platform(self._send_action(pid) or {}) for pid in mine.values()):
            return [(TARGET_BOTH, "Reply")]
        out = [(p, PLATFORM_NAMES.get(p, p)) for p in mine]
        if len(out) > 1:
            out.insert(0, (TARGET_BOTH, "Both"))
        return out

    def reply_goes_to(self) -> str:
        """Where a reply goes now, for the box's placeholder."""
        target = self.target.currentData() or TARGET_BOTH
        mine = self._providers()
        if target != TARGET_BOTH:
            mine = {p: pid for p, pid in mine.items() if p == target}
        where = " and ".join(PLATFORM_NAMES.get(p, p) for p in mine) or "chat"
        via = ", ".join(dict.fromkeys(mine.values()))
        return f"Reply to {where}" + (f" through {via}" if via else "")

    def _show_state(self) -> None:
        s = self.state
        connected = self.engine is not None and self.engine.is_open
        chat = s.get("chat")
        if not connected:
            self.empty.setText("Not connected.")
        elif chat is None:
            self.empty.setText("This engine has no chat stream.")
        else:
            self.empty.setText("No chat yet.")
        has_lines = connected and bool(self.messages)
        self.empty.setVisible(not has_lines)
        self.view.setVisible(has_lines)
        problem = self._problem()
        if problem == NO_PROVIDER and self.open_plugins is not None:
            # The one notice the booth writes itself: safe as rich text, with the link.
            self.notice.setTextFormat(Qt.TextFormat.RichText)
            self.notice.setText(NO_PROVIDER_LINKED)
        else:
            # Others carry a plugin's reason: never rich text.
            self.notice.setTextFormat(Qt.TextFormat.PlainText)
            self.notice.setText(problem or "")
        self.notice.setVisible(bool(problem))
        restyle(self.notice, "danger" if problem else "muted")

        targets = self._targets() if connected and chat is not None else []
        clearable = connected and chat is not None and bool(self._clear_calls())
        self.reply.setVisible(bool(targets) or clearable)
        for w in (self.input, self.send_button):
            w.setVisible(bool(targets))
        self.clear_button.setVisible(clearable)
        self.clear_button.setEnabled(not self._clearing)
        current = self.target.currentData()
        shown = [
            (self.target.itemData(i), self.target.itemText(i)) for i in range(self.target.count())
        ]
        if shown != targets:
            self.target.clear()
            for value, label in targets:
                self.target.addItem(label, value)
            i = self.target.findData(current)
            self.target.setCurrentIndex(max(0, i))
        self.target.setVisible(len(targets) > 1)
        self.input.setPlaceholderText(self.reply_goes_to())
        self.send_button.setEnabled(not self._sending)
        if not targets and not clearable:
            self.result.hide()

    def _aim_at_line(self, index: int) -> None:
        if 0 <= index < len(self.messages):
            i = self.target.findData(self.messages[index].get("platform"))
            if i >= 0:
                self.target.setCurrentIndex(i)

    # ---- replying ----

    def send(self) -> None:
        text = self.input.text().strip()
        if not text or self.engine is None or self._sending:
            return
        target = self.target.currentData() or TARGET_BOTH
        mine = {p: pid for p, pid in self._providers().items() if self._send_action(pid)}
        if target != TARGET_BOTH:
            mine = {p: pid for p, pid in mine.items() if p == target}
        calls: list[tuple[str, dict[str, Any]]] = []
        for pid in dict.fromkeys(mine.values()):
            action = self._send_action(pid) or {}
            if not self._takes_platform(action):
                calls.append((pid, {"text": text}))
                continue
            platforms = [p for p, owner in mine.items() if owner == pid]
            if len(platforms) > 1 and TARGET_BOTH in self._platform_values(action):
                platforms = [TARGET_BOTH]
            # A schema that takes `platform` needs one (#82): the target, the single platform
            # this plugin provides, `both`, or else one call per platform.
            calls.extend((pid, {"text": text, "platform": p}) for p in platforms)
        if not calls:
            return
        self._sending = True
        self.send_button.setEnabled(False)
        left = [len(calls)]
        failures: list[str] = []

        def finish() -> None:
            left[0] -= 1
            if left[0]:
                return
            self._sending = False
            self.send_button.setEnabled(True)
            if failures:
                self._say("Not sent: " + "; ".join(failures), "danger")
            else:
                self.input.clear()
                self._say("Sent.", "muted")

        def ok(_result: Any) -> None:
            finish()

        def err(why: str) -> None:
            code = getattr(why, "code", None)
            failures.append(
                "the provider isn't running" if code == 503 else str(why) or "no answer"
            )
            finish()

        for pid, params in calls:
            self.engine.send_chat(pid, params, ok=ok, err=err)

    # ---- clearing ----

    def _confirm(self, title: str, text: str) -> bool:
        return QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes

    def clear(self) -> None:
        if self.engine is None or self._clearing:
            return
        calls = self._clear_calls()
        if not calls:
            return
        if not self.confirm(
            "Clear chat",
            "Clear chat from the overlay on stream, the dock and here?\n"
            "Nothing is deleted on Twitch or YouTube.",
        ):
            return
        self._clearing = True
        self.clear_button.setEnabled(False)
        left = [len(calls)]
        failures: list[str] = []

        def finish() -> None:
            left[0] -= 1
            if left[0]:
                return
            self._clearing = False
            self.clear_button.setEnabled(True)
            if failures:
                self._say("Not cleared: " + "; ".join(failures), "danger")
            else:
                self._say("Cleared.", "muted")

        def err(why: str) -> None:
            code = getattr(why, "code", None)
            failures.append(
                "the provider isn't running" if code == 503 else str(why) or "no answer"
            )
            finish()

        for pid, params in calls:
            self.engine.clear_chat(pid, params, ok=lambda _r: finish(), err=err)

    def _say(self, text: str, role: str) -> None:
        self.result.setText(text)
        restyle(self.result, role)
        self.result.show()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            # A new theme: the names and highlights are drawn in its colours.
            self._rebuild_soon.start()
