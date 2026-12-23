"""Treats (booth#93): the queue of treats to order, and the menu viewers pick from.

The **Queue** tab is :mod:`.treat_queue`. The rest of this file is the **Menu** tab
(castwright/castwright#442): what viewers can send as a gift card.

Viewers buy a delivery-app e-gift card on the app's own site and mail it to the treats inbox,
with their name and the treat in the message. This panel is where the menu is kept: the page's
title, the inbox, each app's gift card link, and the treats themselves (app, restaurant, name,
a rough price with delivery, and a picture). **Save menu** sends it to the engine
(``treats.menu.set``), which hands it to castwright-relay for the public ``/treats`` page.

Nothing here touches money. The relay checks the menu in full; its answer shows under the
buttons (from ``status.platforms.relay``: ``menu`` and ``menu_error``).
"""

from __future__ import annotations

import base64
import re
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTabWidget,
    QWidget,
)

from .base import PanelWidget, color, muted_label
from .treat_queue import APP_NAMES, APPS, MAX_TEXT, TreatQueueView, dollars

#: The relay's limits.
MAX_ITEMS = 60
MAX_IMAGE = 512 * 1024
#: A picture over the limit, or of another type, is re-encoded as a JPEG this wide at most.
SHRINK_TO = 800

NO_ENGINE = "Not connected."
UNSUPPORTED = "This engine keeps no treat menu. Update it (castwright#442)."
LOADING = "Loading the menu…"
MAGIC = {"image/png": b"\x89PNG", "image/jpeg": b"\xff\xd8\xff", "image/webp": b"RIFF"}


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:40].strip("-") or "treat"


def unique_id(base: str, taken: set[str]) -> str:
    if base not in taken:
        return base
    for n in range(2, 1000):
        cand = f"{base[:36]}-{n}"
        if cand not in taken:
            return cand
    return base


def item_text(item: dict[str, Any]) -> str:
    """``Iced latte · Corner Coffee (DoorDash) · about $9``"""
    parts = [str(item.get("name") or "?"), str(item.get("restaurant") or "?")]
    text = f"{parts[0]} · {parts[1]} ({APP_NAMES.get(item.get('app') or '', '?')})"
    price = dollars(item.get("price_cents"))
    if price:
        text += f" · about {price}"
    if item.get("image"):
        text += " · picture"
    return text


def picture(raw: bytes) -> dict[str, str] | None:
    """An item picture the relay takes: PNG, JPEG or WebP up to 512 KiB as they are; anything
    else Qt can read is shrunk and re-encoded as a JPEG. None: not a picture."""
    for mime, magic in MAGIC.items():
        webp_ok = mime != "image/webp" or raw[8:12] == b"WEBP"
        if raw.startswith(magic) and len(raw) <= MAX_IMAGE and webp_ok:
            return {"type": mime, "data": base64.b64encode(raw).decode()}
    img = QImage.fromData(raw)
    if img.isNull():
        return None
    if img.width() > SHRINK_TO:
        img = img.scaledToWidth(SHRINK_TO, Qt.TransformationMode.SmoothTransformation)
    for quality in (85, 70, 55, 40):
        buf = QByteArray()
        dev = QBuffer(buf)
        dev.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(dev, "JPEG", quality)
        data = bytes(buf.data())
        if len(data) <= MAX_IMAGE:
            return {"type": "image/jpeg", "data": base64.b64encode(data).decode()}
    return None


def problems(menu: dict[str, Any]) -> list[str]:
    """What the relay would refuse, said plainly, before anything is sent."""
    out = []
    if not menu["title"].strip():
        out.append("The page needs a title.")
    inbox = menu["inbox"]
    if not re.fullmatch(r"[^@\s]+@[^@\s]+", inbox):
        out.append("The treats inbox needs to be an email address.")
    links = {a["app"] for a in menu["apps"]}
    for a in menu["apps"]:
        if not a["gift_card_url"].startswith("https://"):
            out.append(f"The {APP_NAMES[a['app']]} gift card link needs to start with https://.")
    missing = sorted({i["app"] for i in menu["items"]} - links)
    for app in missing:
        out.append(f"A treat is on {APP_NAMES[app]}, which has no gift card link yet.")
    if len(menu["items"]) > MAX_ITEMS:
        out.append(f"The menu holds at most {MAX_ITEMS} treats.")
    return out


def relay_text(relay: dict[str, Any] | None) -> tuple[str, str | None]:
    """What the relay did with the menu, and a colour key for it."""
    if not isinstance(relay, dict) or relay.get("disabled"):
        return ("The relay is off on this engine, so the public page won't update.", "warning")
    menu = relay.get("menu")
    if menu == "saved":
        return ("The public page is up to date.", None)
    if menu == "refused":
        why = relay.get("menu_error") or "no reason given"
        return (f"The relay refused the menu: {why}", "danger")
    if relay.get("state") != "live":
        return ("The relay is offline; it gets the menu when it reconnects.", "warning")
    if menu == "sent":
        return ("Sent to the relay…", None)
    return ("Not saved yet.", None)


class ItemForm(QWidget):
    """Add or edit one treat."""

    def __init__(self, panel: TreatsPanel) -> None:
        super().__init__()
        self.setObjectName("treat-form")
        self.panel = panel
        #: The index being edited, or None for a new one.
        self.index: int | None = None
        self.image: dict[str, str] | None = None
        col = panel.column(self, margins=0)
        self.heading = QLabel()
        col.addWidget(self.heading)
        form = QFormLayout()
        self.app = QComboBox()
        self.app.setAccessibleName("App")
        for app_id, name in APPS:
            self.app.addItem(name, app_id)
        self.restaurant = QLineEdit()
        self.restaurant.setObjectName("treat-restaurant")
        self.restaurant.setAccessibleName("Restaurant")
        self.restaurant.setMaxLength(MAX_TEXT)
        self.name = QLineEdit()
        self.name.setObjectName("treat-name")
        self.name.setAccessibleName("Treat")
        self.name.setMaxLength(MAX_TEXT)
        self.price = QDoubleSpinBox()
        self.price.setObjectName("treat-price")
        self.price.setAccessibleName("Rough price with delivery")
        self.price.setPrefix("$")
        self.price.setDecimals(2)
        self.price.setRange(0, 1000)
        self.price.setSpecialValueText("No price")
        pic = QHBoxLayout()
        self.pic_label = muted_label()
        self.pic_label.setObjectName("treat-picture")
        self.pic_choose = QPushButton("Choose…")
        self.pic_choose.setObjectName("treat-picture-choose")
        self.pic_choose.clicked.connect(self._choose)
        self.pic_clear = QPushButton("Remove")
        self.pic_clear.setObjectName("treat-picture-clear")
        self.pic_clear.clicked.connect(lambda: self._set_image(None))
        pic.addWidget(self.pic_label, 1)
        pic.addWidget(self.pic_choose)
        pic.addWidget(self.pic_clear)
        form.addRow("App", self.app)
        form.addRow("Restaurant", self.restaurant)
        form.addRow("Treat", self.name)
        form.addRow("Price", self.price)
        form.addRow("Picture", pic)
        col.addLayout(form)
        self.error = QLabel()
        self.error.setObjectName("treat-form-error")
        self.error.setWordWrap(True)
        self.error.setStyleSheet(f"color: {color('danger').name()};")
        self.error.hide()
        col.addWidget(self.error)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.hide)
        self.done = QPushButton("Done")
        self.done.setObjectName("treat-done")
        self.done.clicked.connect(self._done)
        buttons.addWidget(cancel)
        buttons.addWidget(self.done)
        col.addLayout(buttons)
        self.hide()

    def _set_image(self, image: dict[str, str] | None) -> None:
        self.image = image
        if image:
            size = len(base64.b64decode(image["data"])) // 1024
            self.pic_label.setText(f"{image['type'].split('/')[1].upper()}, {size} KiB")
        else:
            self.pic_label.setText("None")
        self.pic_clear.setEnabled(image is not None)

    def _choose(self) -> None:
        path = self.panel.pick_file()
        if not path:
            return
        try:
            with open(path, "rb") as f:
                raw = f.read(32 * 1024 * 1024)
        except OSError as e:
            self._fail(f"Couldn't read that file: {e.strerror or e}")
            return
        img = picture(raw)
        if img is None:
            self._fail("That isn't a picture this can use.")
            return
        self.error.hide()
        self._set_image(img)

    def _fail(self, why: str) -> None:
        self.error.setText(why)
        self.error.show()

    def open_item(self, index: int | None, item: dict[str, Any] | None = None) -> None:
        self.index = index
        item = item or {}
        self.heading.setText("<b>Edit treat</b>" if index is not None else "<b>New treat</b>")
        self.app.setCurrentIndex(max(0, self.app.findData(item.get("app") or "doordash")))
        self.restaurant.setText(str(item.get("restaurant") or ""))
        self.name.setText(str(item.get("name") or ""))
        self.price.setValue((item.get("price_cents") or 0) / 100)
        self._set_image(item.get("image"))
        self.error.hide()
        self.show()
        self.name.setFocus()

    def _done(self) -> None:
        name, restaurant = self.name.text().strip(), self.restaurant.text().strip()
        if not name or not restaurant:
            self._fail("A treat needs a name and a restaurant.")
            return
        cents = round(self.price.value() * 100)
        item: dict[str, Any] = {"app": self.app.currentData(), "restaurant": restaurant,
                                "name": name}  # fmt: skip
        if cents:
            item["price_cents"] = cents
        if self.image:
            item["image"] = self.image
        self.panel.put_item(self.index, item)
        self.hide()


class TreatsPanel(PanelWidget):
    redraw_on = ("status", "treats")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-treats-body")
        #: The menu being edited; None until the engine answers.
        self.items: list[dict[str, Any]] = []
        self.loaded = False
        self.supported = True
        self.dirty = False
        #: Picks a picture file; tests swap it.
        self.pick_file: Callable[[], str] = self._pick_file

        self.heading = muted_label()
        self.heading.setObjectName("treats-heading")
        form = QFormLayout()
        self.title = QLineEdit()
        self.title.setObjectName("treats-title")
        self.title.setAccessibleName("Page title")
        self.title.setMaxLength(MAX_TEXT)
        self.title.setPlaceholderText("Treats for IamMrCupp")
        self.inbox = QLineEdit()
        self.inbox.setObjectName("treats-inbox")
        self.inbox.setAccessibleName("Treats inbox")
        self.inbox.setMaxLength(254)
        self.inbox.setPlaceholderText("Where viewers send gift cards")
        form.addRow("Page title", self.title)
        form.addRow("Treats inbox", self.inbox)
        self.links: dict[str, QLineEdit] = {}
        for app_id, name in APPS:
            e = QLineEdit()
            e.setObjectName(f"treats-link-{app_id}")
            e.setAccessibleName(f"{name} gift card link")
            e.setPlaceholderText(f"https://… {name}'s own gift card page")
            e.textEdited.connect(self._edited)
            form.addRow(f"{name} gift cards", e)
            self.links[app_id] = e
        self.title.textEdited.connect(self._edited)
        self.inbox.textEdited.connect(self._edited)

        self.list = QListWidget()
        self.list.setObjectName("treats-list")
        self.list.setAccessibleName("Treats")
        self.list.itemDoubleClicked.connect(lambda _i: self.edit())
        self.list.currentRowChanged.connect(lambda _r: self._buttons())
        row = QHBoxLayout()
        self.add = QPushButton("Add treat")
        self.add.setObjectName("treats-add")
        self.add.clicked.connect(lambda: self.form.open_item(None))
        self.edit_btn = QPushButton("Edit")
        self.edit_btn.setObjectName("treats-edit")
        self.edit_btn.clicked.connect(self.edit)
        self.remove = QPushButton("Remove")
        self.remove.setObjectName("treats-remove")
        self.remove.clicked.connect(self.remove_item)
        self.up = QPushButton("Up")
        self.up.setObjectName("treats-up")
        self.up.clicked.connect(lambda: self.move(-1))
        self.down = QPushButton("Down")
        self.down.setObjectName("treats-down")
        self.down.clicked.connect(lambda: self.move(1))
        for b in (self.add, self.edit_btn, self.remove, self.up, self.down):
            row.addWidget(b)
        row.addStretch(1)
        self.form = ItemForm(self)

        self.error = QLabel()
        self.error.setObjectName("treats-error")
        self.error.setWordWrap(True)
        self.error.setStyleSheet(f"color: {color('danger').name()};")
        self.error.hide()
        self.relay = muted_label()
        self.relay.setObjectName("treats-relay")
        self.relay.setWordWrap(True)
        save_row = QHBoxLayout()
        self.save = QPushButton("Save menu")
        self.save.setObjectName("treats-save")
        self.save.setProperty("cwRole", "accent")
        self.save.clicked.connect(self.save_menu)
        save_row.addWidget(self.relay, 1)
        save_row.addWidget(self.save)

        inner = QWidget()
        col = self.column(inner, margins=0)
        col.addWidget(self.heading)
        col.addLayout(form)
        col.addWidget(QLabel("<b>Treats</b>"))
        col.addWidget(self.list, 1)
        col.addLayout(row)
        col.addWidget(self.form)
        menu = QWidget()
        page = self.column(menu, margins=6)
        page.addWidget(self.scrolled(inner), 1)
        page.addWidget(self.error)
        page.addLayout(save_row)
        self.queue = TreatQueueView(self)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("treats-tabs")
        # No raised pane: the tabs sit on the panel's own background, like every other panel.
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self.queue, "Queue")
        self.tabs.addTab(menu, "Menu")
        self.column(self).addWidget(self.tabs)
        self.render("all")

    # ---- loading ----

    def _pick_file(self) -> str:
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose a picture", "", "Pictures (*.png *.jpg *.jpeg *.webp *.heic *.gif)"
        )
        return path

    def _load(self) -> None:
        e = self.engine
        if e is None or not e.is_open:
            return
        self.loaded = True

        def got(r: Any) -> None:
            self.supported = True
            if self.dirty:
                # A reconnect mid-edit keeps what's being edited.
                self.heading.setText("")
                self._buttons()
                return
            self.show_menu((r or {}).get("menu") if isinstance(r, dict) else None)

        def failed(why: str) -> None:
            # An engine without the menu answers "unknown method" or a 404.
            self.supported = False
            self.heading.setText(UNSUPPORTED)
            self._buttons()

        e.call("treats.menu.get", ok=got, err=failed)

    def show_menu(self, menu: dict[str, Any] | None) -> None:
        menu = menu if isinstance(menu, dict) else {}
        self.title.setText(str(menu.get("title") or ""))
        self.inbox.setText(str(menu.get("inbox") or ""))
        urls = {
            a.get("app"): a.get("gift_card_url")
            for a in menu.get("apps") or []
            if isinstance(a, dict)
        }
        for app_id, e in self.links.items():
            e.setText(str(urls.get(app_id) or ""))
        self.items = [dict(i) for i in menu.get("items") or [] if isinstance(i, dict)]
        self.dirty = False
        self.heading.setText("")
        self._fill()

    # ---- editing ----

    def _edited(self, *_a: Any) -> None:
        self.dirty = True
        self._buttons()

    def _fill(self, select: int | None = None) -> None:
        self.list.clear()
        for it in self.items:
            QListWidgetItem(item_text(it), self.list)
        if select is not None and 0 <= select < len(self.items):
            self.list.setCurrentRow(select)
        self._buttons()

    def edit(self) -> None:
        i = self.list.currentRow()
        if 0 <= i < len(self.items):
            self.form.open_item(i, self.items[i])

    def put_item(self, index: int | None, item: dict[str, Any]) -> None:
        taken = {str(it.get("id")) for n, it in enumerate(self.items) if n != index}
        if index is not None and self.items[index].get("id") not in (None, ""):
            item["id"] = self.items[index]["id"]
        else:
            item["id"] = unique_id(slug(f"{item['name']} {item['restaurant']}"), taken)
        if index is None:
            self.items.append(item)
            index = len(self.items) - 1
        else:
            self.items[index] = item
        self.dirty = True
        self._fill(index)

    def remove_item(self) -> None:
        i = self.list.currentRow()
        if 0 <= i < len(self.items):
            del self.items[i]
            self.dirty = True
            self.form.hide()
            self._fill(min(i, len(self.items) - 1))

    def move(self, by: int) -> None:
        i = self.list.currentRow()
        j = i + by
        if 0 <= i < len(self.items) and 0 <= j < len(self.items):
            self.items[i], self.items[j] = self.items[j], self.items[i]
            self.dirty = True
            self._fill(j)

    def menu(self) -> dict[str, Any]:
        """What ``treats.menu.set`` gets: only the apps that have a link."""
        return {
            "title": self.title.text().strip(),
            "inbox": self.inbox.text().strip(),
            "apps": [
                {"app": app_id, "gift_card_url": e.text().strip()}
                for app_id, e in self.links.items()
                if e.text().strip()
            ],
            "items": [dict(i) for i in self.items],
        }

    def save_menu(self) -> None:
        e = self.engine
        if e is None or not e.is_open or not self.supported:
            return
        menu = self.menu()
        bad = problems(menu)
        if bad:
            self.error.setText(" ".join(bad))
            self.error.show()
            return
        self.error.hide()
        self.save.setEnabled(False)

        def ok(_r: Any) -> None:
            self.dirty = False
            self._buttons()

        def failed(why: str) -> None:
            self.error.setText(f"Couldn't save the menu: {why}")
            self.error.show()
            self._buttons()

        e.call("treats.menu.set", {"menu": menu}, ok=ok, err=failed)

    # ---- drawing ----

    def _buttons(self) -> None:
        up = bool(self.engine and self.engine.is_open and self.loaded and self.supported)
        i = self.list.currentRow()
        picked = 0 <= i < len(self.items)
        self.add.setEnabled(up and len(self.items) < MAX_ITEMS)
        self.edit_btn.setEnabled(up and picked)
        self.remove.setEnabled(up and picked)
        self.up.setEnabled(up and picked and i > 0)
        self.down.setEnabled(up and picked and i < len(self.items) - 1)
        self.save.setEnabled(up)
        self.save.setText("Save menu*" if self.dirty else "Save menu")

    def render(self, change: str = "all") -> None:
        self.queue.render()
        waiting = len(self.queue.treats("waiting", "unfillable"))
        self.tabs.setTabText(0, f"Queue ({waiting})" if waiting else "Queue")
        if change == "treats":
            return
        e = self.engine
        up = bool(e and e.is_open)
        if not up:
            self.loaded = False
            self.heading.setText(NO_ENGINE)
        elif not self.loaded:
            self.heading.setText(LOADING)
            self._load()
        status = self.state.get("status") or {}
        relay = (status.get("platforms") or {}).get("relay") if isinstance(status, dict) else None
        text, key = relay_text(relay)
        if self.dirty:
            text = "Unsaved changes. " + text
        self.relay.setText(text if up and self.supported else "")
        self.relay.setStyleSheet(f"color: {color(key).name()};" if key else "")
        self._buttons()
