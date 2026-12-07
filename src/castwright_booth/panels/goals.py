"""Goals on the totals panel (booth#27, castwright/castwright#224).

Each goal the engine keeps gets a row: its name, a live progress bar, and Edit, Reset and
Overlay… buttons. New goal and Edit open a form under the rows: a preset (from the engine's
list), a target, a window (this stream, or until reset), an optional label, and for Custom, a
weight per kind. Progress comes from the ``goals`` event; nothing polls.

The engine does the counting and checking. The booth only formats: ``usd_cents`` goals show
dollars and take a target in dollars, which go out as cents.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .base import color, muted_label

#: The kinds a custom goal can weight, in the order the editor lists them, with what one
#: unit of each is. Hype trains can't be weighted (their bits and subs arrive on their own).
KINDS = (
    ("follow", "Follows", "each"),
    ("sub", "Subs", "each"),
    ("resub", "Resubs", "each"),
    ("gift", "Gifted subs", "per gift"),
    ("cheer", "Bits", "per bit"),
    ("super_chat", "Super Chats", "per US cent"),
    ("super_sticker", "Super Stickers", "per US cent"),
    ("donation", "Tips", "per US cent"),
    ("charity", "Charity", "per US cent"),
    ("member", "Members", "each"),
    ("member_milestone", "Member milestones", "each"),
    ("member_gift", "Gifted memberships", "per gift"),
    ("raid", "Raids", "each"),
    ("redemption", "Redemptions", "each"),
)
#: The engine's presets, for an engine that sends none (it always does).
PRESETS = (
    {"id": "subs", "label": "Subs + members", "unit": "points"},
    {"id": "support", "label": "Support ($)", "unit": "usd_cents"},
    {"id": "followers", "label": "Followers", "unit": "follows"},
    {"id": "gifts", "label": "Gifts", "unit": "gifts"},
    {"id": "custom", "label": "Custom", "unit": "points"},
)
WINDOWS = (("stream", "This stream"), ("until_reset", "Until reset"))
#: The engine's limits.
MAX_TARGET = 1_000_000_000_000
MAX_LABEL = 60
MAX_WEIGHT = 1_000_000
#: The noun after a count, by unit.
UNIT_NOUNS = {"points": "points", "follows": "follows", "gifts": "gifts"}


def amount(value: Any, unit: str) -> str:
    """One number of a goal: ``$171.60`` for cents, ``1,234`` otherwise."""
    v = int(value) if isinstance(value, (int, float)) else 0
    if unit == "usd_cents":
        return f"${v / 100:,.2f}"
    return f"{v:,}"


def progress_text(goal: dict[str, Any]) -> str:
    """``$171.60 / $250.00`` or ``21 / 50 points``, plus the percentage."""
    unit = str(goal.get("unit") or "points")
    p, t = goal.get("progress") or 0, goal.get("target") or 0
    text = f"{amount(p, unit)} / {amount(t, unit)}"
    noun = UNIT_NOUNS.get(unit)
    if noun:
        text += f" {noun}"
    if isinstance(t, int) and t > 0 and isinstance(p, int):
        text += f" ({min(999, p * 100 // t)}%)"
    return text


def preset_label(goal: dict[str, Any], presets: list[dict[str, Any]]) -> str:
    for p in presets:
        if p.get("id") == goal.get("preset"):
            return str(p.get("label") or p["id"])
    return str(goal.get("preset") or "?")


def goal_title(goal: dict[str, Any], presets: list[dict[str, Any]]) -> str:
    """The goal's label, or its preset's name. The window shows when it isn't this stream."""
    title = goal.get("label") or preset_label(goal, presets)
    if goal.get("window") == "until_reset":
        title += " (until reset)"
    return str(title)


def unpriced_text(goal: dict[str, Any]) -> str:
    cur = [str(c) for c in goal.get("unpriced") or []]
    if not cur:
        return ""
    return f"Not counted, no rate in [goals.rates]: {', '.join(cur)}"


def tint(label: QLabel, key: str) -> None:
    """Colours a label from the theme (``warning`` or ``danger``)."""
    label.setProperty("cwRole", None)
    label.setStyleSheet(f"color: {color(key).name()};")


class GoalRow:
    """One goal's widgets on the grid."""

    def __init__(self, section: GoalsSection, goal_id: str) -> None:
        self.goal_id = goal_id
        self.title = QLabel()
        self.title.setObjectName(f"goal-title-{goal_id}")
        self.bar = QProgressBar()
        self.bar.setObjectName(f"goal-bar-{goal_id}")
        self.bar.setTextVisible(True)
        self.warn = muted_label()
        self.warn.setObjectName(f"goal-unpriced-{goal_id}")
        tint(self.warn, "warning")
        self.edit = QPushButton("Edit")
        self.edit.setObjectName(f"goal-edit-{goal_id}")
        self.edit.clicked.connect(lambda: section.edit(goal_id))
        self.reset = QPushButton("Reset")
        self.reset.setObjectName(f"goal-reset-{goal_id}")
        self.reset.setToolTip("Back to zero, counting from now")
        self.reset.clicked.connect(lambda: section.reset(goal_id))
        self.overlay = QPushButton("Overlay…")
        self.overlay.setObjectName(f"goal-overlay-{goal_id}")
        self.overlay.setToolTip("Open this goal's bar in the Overlay picker")
        self.overlay.clicked.connect(lambda: section.show_overlay(goal_id))

    def widgets(self) -> list[QWidget]:
        return [self.title, self.bar, self.warn, self.edit, self.reset, self.overlay]

    def show(self, goal: dict[str, Any], presets: list[dict[str, Any]]) -> None:
        self.title.setText(goal_title(goal, presets))
        self.title.setToolTip(f"{preset_label(goal, presets)} · id {self.goal_id}")
        target = goal.get("target") or 0
        progress = goal.get("progress") or 0
        # QProgressBar holds ints: scale big numbers down to a per-mille bar.
        self.bar.setRange(0, 1000)
        done = min(1.0, progress / target) if target else 0.0
        self.bar.setValue(round(done * 1000))
        self.bar.setFormat(progress_text(goal))
        warn = unpriced_text(goal)
        self.warn.setText(warn)
        self.warn.setVisible(bool(warn))


class GoalForm(QWidget):
    """New goal / Edit: the preset, target, window, label and Custom's weights."""

    def __init__(self, section: GoalsSection) -> None:
        super().__init__()
        self.setObjectName("goal-form")
        self.section = section
        #: The goal being edited, or None for a new one.
        self.goal_id: str | None = None

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 4, 0, 4)
        self.heading = QLabel()
        col.addWidget(self.heading)
        form = QFormLayout()
        self.preset = QComboBox()
        self.preset.setAccessibleName("Preset")
        self.preset.currentIndexChanged.connect(self._preset_changed)
        self.target = QDoubleSpinBox()
        self.target.setAccessibleName("Target")
        self.target.setMaximum(MAX_TARGET)
        self.target.setGroupSeparatorShown(True)
        self.window = QComboBox()
        self.window.setAccessibleName("Window")
        for w_id, text in WINDOWS:
            self.window.addItem(text, w_id)
        self.window.setToolTip(
            "This stream: back to zero when the stream ends. Until reset: carries across "
            "streams until you press Reset."
        )
        self.label = QLineEdit()
        self.label.setAccessibleName("Label")
        self.label.setMaxLength(MAX_LABEL)
        self.label.setPlaceholderText("Optional, shown over the bar")
        form.addRow("Preset", self.preset)
        form.addRow("Target", self.target)
        form.addRow("Window", self.window)
        form.addRow("Label", self.label)
        col.addLayout(form)

        # Custom: a weight per kind, ticked to count it.
        self.custom = QWidget()
        self.custom.setObjectName("goal-custom")
        cg = QGridLayout(self.custom)
        cg.setContentsMargins(0, 0, 0, 0)
        cg.setVerticalSpacing(2)
        self.kind_on: dict[str, QCheckBox] = {}
        self.kind_weight: dict[str, QSpinBox] = {}
        for i, (kind, text, per) in enumerate(KINDS):
            on = QCheckBox(text)
            on.setObjectName(f"goal-kind-{kind}")
            w = QSpinBox()
            w.setObjectName(f"goal-weight-{kind}")
            w.setAccessibleName(f"{text} weight")
            w.setRange(1, MAX_WEIGHT)
            w.setEnabled(False)
            on.toggled.connect(w.setEnabled)
            cg.addWidget(on, i, 0)
            cg.addWidget(w, i, 1)
            cg.addWidget(muted_label(f"points {per}"), i, 2)
            self.kind_on[kind] = on
            self.kind_weight[kind] = w
        self.tier_points = QCheckBox("Twitch subs and gifts count tier points (1 / 2 / 6)")
        self.tier_points.setObjectName("goal-tier-points")
        cg.addWidget(self.tier_points, len(KINDS), 0, 1, 3)
        col.addWidget(self.custom)

        self.error = QLabel()
        self.error.setObjectName("goal-error")
        self.error.setWordWrap(True)
        tint(self.error, "danger")
        self.error.hide()
        col.addWidget(self.error)
        buttons = QHBoxLayout()
        self.delete = QPushButton("Delete")
        self.delete.setObjectName("goal-delete")
        self.delete.clicked.connect(self._delete)
        self.cancel = QPushButton("Cancel")
        self.cancel.clicked.connect(self.close_form)
        self.save = QPushButton("Save")
        self.save.setObjectName("goal-save")
        self.save.setProperty("cwRole", "accent")
        self.save.clicked.connect(self._save)
        buttons.addWidget(self.delete)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel)
        buttons.addWidget(self.save)
        col.addLayout(buttons)
        self.hide()

    # ---- filling ----

    def set_presets(self, presets: list[dict[str, Any]]) -> None:
        current = self.preset.currentData()
        self.preset.blockSignals(True)
        self.preset.clear()
        for p in presets:
            self.preset.addItem(str(p.get("label") or p["id"]), p["id"])
            if p.get("help"):
                self.preset.setItemData(
                    self.preset.count() - 1, str(p["help"]), Qt.ItemDataRole.ToolTipRole
                )
        i = self.preset.findData(current)
        self.preset.setCurrentIndex(max(0, i))
        self.preset.blockSignals(False)

    def unit(self) -> str:
        for p in self.section.presets():
            if p.get("id") == self.preset.currentData():
                return str(p.get("unit") or "points")
        return "points"

    def _preset_changed(self, *_a: Any) -> None:
        dollars = self.unit() == "usd_cents"
        value = self.target.value()
        self.target.setDecimals(2 if dollars else 0)
        self.target.setPrefix("$" if dollars else "")
        self.target.setMinimum(0.01 if dollars else 1)
        self.target.setMaximum(MAX_TARGET / 100 if dollars else MAX_TARGET)
        self.target.setValue(value)
        self.custom.setVisible(self.preset.currentData() == "custom")

    def open_new(self) -> None:
        self.goal_id = None
        self.heading.setText("<b>New goal</b>")
        self.preset.setCurrentIndex(0)
        self._preset_changed()
        self.target.setValue(100)
        self.window.setCurrentIndex(0)
        self.label.clear()
        for kind in self.kind_on:
            self.kind_on[kind].setChecked(False)
            self.kind_weight[kind].setValue(1)
        self.tier_points.setChecked(False)
        self.delete.hide()
        self._open()

    def open_goal(self, goal: dict[str, Any]) -> None:
        self.goal_id = str(goal["id"])
        self.heading.setText(f"<b>Edit goal</b> <code>{self.goal_id}</code>")
        i = self.preset.findData(goal.get("preset"))
        self.preset.setCurrentIndex(max(0, i))
        self._preset_changed()
        target = int(goal.get("target") or 1)
        self.target.setValue(target / 100 if self.unit() == "usd_cents" else target)
        self.window.setCurrentIndex(max(0, self.window.findData(goal.get("window"))))
        self.label.setText(str(goal.get("label") or ""))
        weights = {
            w.get("kind"): w.get("weight") for w in goal.get("weights") or [] if isinstance(w, dict)
        }
        for kind in self.kind_on:
            self.kind_on[kind].setChecked(kind in weights)
            self.kind_weight[kind].setValue(int(weights.get(kind) or 1))
        self.tier_points.setChecked(bool(goal.get("tier_points")))
        self.delete.show()
        self._open()

    def _open(self) -> None:
        self.error.hide()
        self.save.setEnabled(True)
        self.show()

    def close_form(self) -> None:
        self.goal_id = None
        self.hide()

    # ---- sending ----

    def spec(self) -> dict[str, Any]:
        """What ``goals.set`` gets."""
        preset = self.preset.currentData()
        t = self.target.value()
        target = round(t * 100) if self.unit() == "usd_cents" else round(t)
        spec: dict[str, Any] = {
            "preset": preset,
            "target": max(1, target),
            "window": self.window.currentData(),
        }
        if self.goal_id is not None:
            spec["id"] = self.goal_id
        label = self.label.text().strip()
        if label:
            spec["label"] = label
        if preset == "custom":
            spec["weights"] = [
                {"kind": k, "weight": self.kind_weight[k].value()}
                for k, on in self.kind_on.items()
                if on.isChecked()
            ]
            if self.tier_points.isChecked():
                spec["tier_points"] = True
        return spec

    def show_error(self, why: str) -> None:
        self.save.setEnabled(True)
        self.error.setText(why)
        self.error.show()

    def _save(self) -> None:
        spec = self.spec()
        if spec["preset"] == "custom" and not spec["weights"]:
            self.show_error("Tick at least one kind for a custom goal.")
            return
        self.save.setEnabled(False)
        self.error.hide()
        self.section.save(spec)

    def _delete(self) -> None:
        if self.goal_id is not None:
            self.section.delete(self.goal_id)


class GoalsSection(QWidget):
    """The goals part of the totals panel. ``open_overlay(goal_id)`` opens the Overlay picker
    on that goal's bar; the window sets it to its scene editor's."""

    def __init__(self, panel: Any) -> None:
        super().__init__()
        self.setObjectName("totals-goals")
        self.panel = panel
        self.open_overlay: Callable[[str], None] | None = None
        #: Asks before a reset or delete; tests swap it.
        self.confirm: Callable[[str, str], bool] = self._confirm
        self.rows: dict[str, GoalRow] = {}
        self._order: list[str] = []

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        bar = QHBoxLayout()
        title = QLabel("Goals")
        f = title.font()
        f.setBold(True)
        title.setFont(f)
        bar.addWidget(title)
        bar.addStretch(1)
        self.new_btn = QPushButton("New goal")
        self.new_btn.setObjectName("goal-new")
        self.new_btn.clicked.connect(self.new)
        bar.addWidget(self.new_btn)
        col.addLayout(bar)

        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(6)
        self.grid.setVerticalSpacing(2)
        self.grid.setColumnStretch(0, 1)
        col.addWidget(self.grid_host)
        self.empty = muted_label()
        self.empty.setObjectName("goals-empty")
        col.addWidget(self.empty)
        self.message = muted_label()
        self.message.setObjectName("goals-message")
        tint(self.message, "danger")
        self.message.hide()
        col.addWidget(self.message)
        self.form = GoalForm(self)
        col.addWidget(self.form)

    # ---- state ----

    @property
    def engine(self) -> Any:
        return self.panel.engine

    def data(self) -> dict[str, Any] | None:
        return (self.panel.state or {}).get("goals")

    def goals(self) -> list[dict[str, Any]]:
        return list((self.data() or {}).get("goals") or [])

    def goal(self, goal_id: str) -> dict[str, Any] | None:
        return next((g for g in self.goals() if g.get("id") == goal_id), None)

    def presets(self) -> list[dict[str, Any]]:
        got = (self.data() or {}).get("presets")
        return [p for p in got or PRESETS if isinstance(p, dict) and "id" in p]

    def render(self) -> None:
        d = self.data()
        open_ = self.engine is not None and d is not None
        self.new_btn.setEnabled(open_)
        if d is None:
            self.empty.setText("This engine doesn't keep goals yet (castwright#224).")
            self.form.close_form()
        else:
            self.empty.setText("No goals yet. New goal makes one.")
        presets = self.presets()
        self.form.set_presets(presets)
        goals = self.goals()
        order = [str(g["id"]) for g in goals]
        if order != self._order:
            self._order = order
            while self.grid.count():
                item = self.grid.takeAt(0)
                if item.widget() is not None:
                    item.widget().deleteLater()
            self.rows = {}
            for i, gid in enumerate(order):
                row = GoalRow(self, gid)
                self.rows[gid] = row
                # The name and buttons, then the bar across the whole width (its text is
                # long: "$171.60 / $250.00 (68%)"), then any warning.
                r = i * 3
                self.grid.addWidget(row.title, r, 0)
                self.grid.addWidget(row.edit, r, 1)
                self.grid.addWidget(row.reset, r, 2)
                self.grid.addWidget(row.overlay, r, 3)
                self.grid.addWidget(row.bar, r + 1, 0, 1, 4)
                self.grid.addWidget(row.warn, r + 2, 0, 1, 4)
        for g in goals:
            self.rows[str(g["id"])].show(g, presets)
        self.grid_host.setVisible(bool(goals))
        self.empty.setVisible(not goals)
        # A goal deleted elsewhere closes its form.
        if self.form.goal_id is not None and self.goal(self.form.goal_id) is None:
            self.form.close_form()

    # ---- actions ----

    def _confirm(self, title: str, text: str) -> bool:
        return QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes

    def _failed(self, what: str) -> Callable[[str], None]:
        def err(why: str) -> None:
            self.message.setText(f"{what}: {why}")
            self.message.show()

        return err

    def new(self) -> None:
        if self.data() is None:
            return
        self.message.hide()
        self.form.open_new()

    def edit(self, goal_id: str) -> None:
        g = self.goal(goal_id)
        if g is not None:
            self.message.hide()
            self.form.open_goal(g)

    def save(self, spec: dict[str, Any]) -> None:
        if self.engine is None:
            return
        self.engine.set_goal(spec, ok=lambda _g: self.form.close_form(), err=self.form.show_error)

    def reset(self, goal_id: str) -> None:
        g = self.goal(goal_id)
        if self.engine is None or g is None:
            return
        name = goal_title(g, self.presets())
        if not self.confirm("Reset goal", f"Take “{name}” back to zero, counting from now?"):
            return
        self.message.hide()
        self.engine.reset_goal(goal_id, err=self._failed("Couldn't reset it"))

    def delete(self, goal_id: str) -> None:
        g = self.goal(goal_id)
        if self.engine is None or g is None:
            return
        name = goal_title(g, self.presets())
        if not self.confirm(
            "Delete goal", f"Delete “{name}”? An overlay showing it stops showing it."
        ):
            return
        self.engine.delete_goal(
            goal_id, ok=lambda _r: self.form.close_form(), err=self.form.show_error
        )

    def show_overlay(self, goal_id: str) -> None:
        if self.open_overlay is not None:
            self.open_overlay(goal_id)
