"""Event rules (castwright/castwright#683): a stream event fires an action a plugin offers.

The engine keeps them as ``[[alerts.actions]]`` in its config. Everything here goes over the
API token the booth already holds (they need ``admin``):

- ``stream-events.actions`` → ``{rules, plugins}``: each rule with ``id``, ``enabled``,
  ``ready`` and, when it can't fire, ``why``; ``plugins`` is what the running plugins offer,
  as ``plugins.actions`` lists it.
- ``stream-events.actions.set {rules}``: the whole list, saved to the engine's config file and
  checked the way loading checks it. A bad rule is a 400 naming every problem.
- ``stream-events.actions.test {kind, rule, …}``: a made-up event through one rule, nothing
  recorded or alerted, answered with what the plugin said (``fired``).

:class:`RulesPanel` is the plugin manager's Event rules tab: the rules, a form to add or edit
one (event kind and filters → plugin action and its params, each a fixed value or one of the
event's), Remove, and Test.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .panels.base import PanelWidget, color, muted_label, restyle

# ---- what an event has ----

#: Every kind a rule can name, in the order the form lists them: (kind, label, what its
#: amount is, or None when it has none).
KINDS: tuple[tuple[str, str, str | None], ...] = (
    ("follow", "Follow", None),
    ("sub", "Sub", "subs"),
    ("resub", "Resub", "months"),
    ("gift", "Gifted subs", "subs gifted"),
    ("cheer", "Cheer", "bits"),
    ("raid", "Raid", "viewers"),
    ("redemption", "Channel points redemption", None),
    ("hype_train", "Hype train", "level"),
    ("super_chat", "Super Chat", "money"),
    ("super_sticker", "Super Sticker", "money"),
    ("member", "Member", "members"),
    ("member_milestone", "Member milestone", "months"),
    ("member_gift", "Gifted memberships", "memberships gifted"),
    ("donation", "Tip", "money"),
    ("charity", "Charity", "money"),
    ("purchase", "Merch purchase", "money"),
)
KIND_LABELS = {k: label for k, label, _ in KINDS}
#: Kinds with a tier (subs and memberships).
TIERED = ("sub", "resub", "gift", "member", "member_milestone", "member_gift")
#: Kinds someone can be gifted, which only fire a rule that asks for gifted ones.
GIFTABLE = ("sub", "member")
#: Kinds whose amount is money, in the currency's unit.
MONEY = ("super_chat", "super_sticker", "donation", "charity", "purchase")
PLATFORMS = (
    ("", "Any platform"),
    ("twitch", "Twitch"),
    ("youtube", "YouTube"),
    ("external", "Other"),
)
TIERS = (("", "Any tier"), ("1", "Tier 1"), ("2", "Tier 2"), ("3", "Tier 3"))

#: The event's values a param can take, by kind (the engine's ``PLACEHOLDERS``).
COMMON_VALUES = ("user", "user_login", "user_id", "kind", "platform", "event_id", "test")


def values_for(kind: str) -> list[str]:
    """The placeholders an event of ``kind`` can fill, the kind's own first."""
    own: list[str] = []
    if kind in MONEY:
        own += ["amount", "money", "micros", "currency"]
    elif kind == "cheer":
        own += ["amount", "bits"]
    elif kind == "raid":
        own += ["amount", "viewers"]
    elif kind == "hype_train":
        own += ["amount", "level"]
    elif kind in TIERED:
        own += ["amount", "count", "tier"]
    elif kind == "redemption":
        own += ["reward", "reward_id"]
    out = own + list(COMMON_VALUES)
    if kind != "follow":
        out.append("message")
    return out


# ---- rules in words ----

#: What a rule needs an id to be: the engine's limit.
MAX_ID = 64
#: Fields the engine adds to a listed rule that aren't the rule.
LISTED_ONLY = ("ready", "why")


def stored(rule: dict[str, Any]) -> dict[str, Any]:
    """A listed rule as ``stream-events.actions.set`` takes it."""
    out = {k: v for k, v in rule.items() if k not in LISTED_ONLY}
    if out.get("enabled", True):
        out.pop("enabled", None)
    return out


def when_text(rule: dict[str, Any]) -> str:
    """``Sub on Twitch, tier 3, gifted`` — what fires it."""
    kind = str(rule.get("kind") or "?")
    parts = [KIND_LABELS.get(kind, kind)]
    platform = rule.get("platform")
    if platform:
        parts[0] += f" on {dict(PLATFORMS).get(str(platform).lower(), platform)}"
    if rule.get("min") is not None:
        unit = next((u for k, _, u in KINDS if k == kind), None) or ""
        n = rule["min"]
        n = int(n) if isinstance(n, float) and n.is_integer() else n
        parts.append(f"${n} or more" if unit == "money" else f"{n}+ {unit}".rstrip())
    if rule.get("tier"):
        parts.append(f"tier {rule['tier']}")
    if rule.get("gifted"):
        parts.append("gifted")
    if rule.get("reward"):
        parts.append(f"reward “{rule['reward']}”")
    return ", ".join(parts)


def does_text(rule: dict[str, Any]) -> str:
    return f"{rule.get('plugin', '?')} · {rule.get('action', '?')}"


def status_text(rule: dict[str, Any]) -> tuple[str, str]:
    """(text, theme role) for the list's Status column."""
    if rule.get("enabled") is False:
        return "Off", "muted"
    if rule.get("ready") is False:
        return str(rule.get("why") or "Can't fire"), "warning"
    return "Ready", "ok"


def test_event(rule: dict[str, Any]) -> dict[str, Any]:
    """``stream-events.actions.test``'s params: a made-up event that passes ``rule``'s filters,
    fired at that rule alone."""
    kind = str(rule.get("kind") or "follow")
    p: dict[str, Any] = {
        "kind": kind,
        "rule": rule.get("id"),
        "user": "Test viewer",
        "user_login": "test_viewer",
        "user_id": "0",
    }
    if rule.get("platform"):
        p["platform"] = str(rule["platform"]).lower()
    least = rule.get("min")
    if kind in MONEY:
        dollars = max(5.0, float(least or 0))
        p["amount"] = {"micros": round(dollars * 1_000_000), "currency": "USD"}
    elif kind == "cheer":
        p["amount"] = {"bits": max(100, _ceil(least))}
    elif kind == "raid":
        p["amount"] = {"viewers": max(42, _ceil(least))}
    elif kind == "hype_train":
        p["amount"] = {"level": max(2, _ceil(least)), "total": 1500}
    elif kind in TIERED:
        count = max(5 if kind in ("gift", "member_gift") else 1, _ceil(least))
        amount: dict[str, Any] = {"count": count}
        if rule.get("tier"):
            amount["tier"] = str(rule["tier"])
        p["amount"] = amount
    if rule.get("gifted"):
        p["gifted"] = True
    if kind == "redemption":
        title = str(rule.get("reward") or "Test reward")
        p["reward"] = {"id": title, "title": title}
    return p


def _ceil(n: Any) -> int:
    if not isinstance(n, (int, float)):
        return 0
    return int(n) if float(n).is_integer() else int(n) + 1


def fired_text(result: Any) -> str:
    """What a test did, a line per rule that fired."""
    fired = (result or {}).get("fired") if isinstance(result, dict) else None
    if not fired:
        return "Nothing fired: the made-up event didn't match the rule."
    lines = []
    for f in fired:
        who = f"{f.get('plugin')} · {f.get('action')}"
        if "error" in f:
            e = f["error"] or {}
            lines.append(f"{who} failed ({e.get('code')}): {e.get('message')}")
        else:
            lines.append(f"{who} answered {json.dumps(f.get('result'))}")
    return "\n".join(lines)


# ---- params ----

PLACEHOLDER = re.compile(r"^\{[a-z_]+\}$")


def param_text(value: Any) -> str:
    """A param as its field shows it: text as is, anything else as JSON."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value)


def param_value(text: str, schema: dict[str, Any] | None) -> Any:
    """A field's text as the param it sends. A lone ``{value}`` goes as it is (the engine
    gives it the event value's type); otherwise the schema's type says how to read it.
    Raises ``ValueError`` when it doesn't fit."""
    t = text.strip()
    if PLACEHOLDER.match(t):
        return t
    kind = (schema or {}).get("type")
    if kind == "string":
        return text
    if kind is None:
        # No type to go by: numbers, true/false and JSON read as themselves, the rest as text.
        try:
            return json.loads(t)
        except ValueError:
            return text
    try:
        v = json.loads(t)
    except ValueError:
        raise ValueError(f"isn't {_a(kind)}") from None
    ok = {
        "integer": isinstance(v, int) and not isinstance(v, bool),
        "number": isinstance(v, (int, float)) and not isinstance(v, bool),
        "boolean": isinstance(v, bool),
        "object": isinstance(v, dict),
        "array": isinstance(v, list),
    }.get(str(kind), True)
    if not ok:
        raise ValueError(f"isn't {_a(kind)}")
    return v


def _a(kind: Any) -> str:
    return {
        "integer": "a whole number",
        "number": "a number",
        "boolean": "true or false",
        "object": "a JSON object",
        "array": "a JSON list",
    }.get(str(kind), str(kind))


def schema_props(schema: Any) -> dict[str, dict[str, Any]]:
    """An action's params schema's properties, by name."""
    if not isinstance(schema, dict):
        return {}
    props = schema.get("properties")
    if not isinstance(props, dict):
        return {}
    return {k: v if isinstance(v, dict) else {} for k, v in props.items()}


def tint(w: QWidget, role: str) -> None:
    restyle(w, role)
    w.setStyleSheet("" if role == "muted" else f"color: {color(role).name()};")


# ---- the form ----


class RuleForm(QWidget):
    """New rule / Edit: when (kind and filters) and what (plugin, action and params)."""

    def __init__(self, panel: RulesPanel) -> None:
        super().__init__()
        self.setObjectName("rule-form")
        self.panel = panel
        #: The index of the rule being edited, or None for a new one.
        self.index: int | None = None
        self.param_boxes: dict[str, QComboBox] = {}

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 4, 0, 4)
        self.heading = QLabel()
        col.addWidget(self.heading)
        form = QFormLayout()
        self.rule_id = QLineEdit()
        self.rule_id.setObjectName("rule-id")
        self.rule_id.setAccessibleName("Rule name")
        self.rule_id.setMaxLength(MAX_ID)
        self.rule_id.setPlaceholderText("Optional; the plugin hears it")
        self.enabled = QCheckBox("On")
        self.enabled.setObjectName("rule-enabled")
        self.kind = QComboBox()
        self.kind.setObjectName("rule-kind")
        self.kind.setAccessibleName("Event")
        for k, label, _ in KINDS:
            self.kind.addItem(label, k)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        self.platform = QComboBox()
        self.platform.setObjectName("rule-platform")
        self.platform.setAccessibleName("Platform")
        for v, label in PLATFORMS:
            self.platform.addItem(label, v)
        self.min_row = min_row = QHBoxLayout()
        self.has_min = QCheckBox("At least")
        self.has_min.setObjectName("rule-has-min")
        self.min = QDoubleSpinBox()
        self.min.setObjectName("rule-min")
        self.min.setAccessibleName("Minimum")
        self.min.setRange(0, 1_000_000_000)
        self.min.setEnabled(False)
        self.has_min.toggled.connect(self.min.setEnabled)
        self.min_unit = muted_label()
        min_row.addWidget(self.has_min)
        min_row.addWidget(self.min, 1)
        min_row.addWidget(self.min_unit)
        self.tier = QComboBox()
        self.tier.setObjectName("rule-tier")
        self.tier.setAccessibleName("Tier")
        for v, label in TIERS:
            self.tier.addItem(label, v)
        self.gifted = QCheckBox("Only gifted ones (a gift fires its own rule once, as a gift)")
        self.gifted.setObjectName("rule-gifted")
        self.reward = QLineEdit()
        self.reward.setObjectName("rule-reward")
        self.reward.setAccessibleName("Reward")
        self.reward.setPlaceholderText("Any reward; or its title or id")
        self.plugin = QComboBox()
        self.plugin.setObjectName("rule-plugin")
        self.plugin.setAccessibleName("Plugin")
        self.plugin.currentIndexChanged.connect(self._plugin_changed)
        self.action = QComboBox()
        self.action.setObjectName("rule-action")
        self.action.setAccessibleName("Action")
        self.action.currentIndexChanged.connect(self._action_changed)
        form.addRow("Name", self.rule_id)
        form.addRow("", self.enabled)
        form.addRow("When", self.kind)
        form.addRow("Platform", self.platform)
        form.addRow("Amount", min_row)
        form.addRow("Tier", self.tier)
        form.addRow("", self.gifted)
        form.addRow("Reward", self.reward)
        form.addRow("Plugin", self.plugin)
        form.addRow("Action", self.action)
        self.rows = form
        col.addLayout(form)

        self.action_help = muted_label()
        self.action_help.setObjectName("rule-action-help")
        self.action_help.setTextFormat(Qt.TextFormat.PlainText)
        col.addWidget(self.action_help)
        self.params_host = QWidget()
        self.params_grid = QGridLayout(self.params_host)
        self.params_grid.setContentsMargins(0, 0, 0, 0)
        self.params_grid.setColumnStretch(1, 1)
        col.addWidget(self.params_host)
        self.extra_label = muted_label(
            'Other params, as a JSON object. A value can be an event\'s: "{count}".'
        )
        col.addWidget(self.extra_label)
        self.extra = QPlainTextEdit()
        self.extra.setObjectName("rule-extra-params")
        self.extra.setAccessibleName("Other params")
        self.extra.setFixedHeight(60)
        col.addWidget(self.extra)
        self.values = muted_label()
        self.values.setObjectName("rule-values")
        self.values.setTextFormat(Qt.TextFormat.PlainText)
        col.addWidget(self.values)

        self.error = QLabel()
        self.error.setObjectName("rule-error")
        self.error.setWordWrap(True)
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        tint(self.error, "danger")
        self.error.hide()
        col.addWidget(self.error)
        buttons = QHBoxLayout()
        self.cancel = QPushButton("Cancel")
        self.cancel.setObjectName("rule-cancel")
        self.cancel.clicked.connect(self.close_form)
        self.save = QPushButton("Save")
        self.save.setObjectName("rule-save")
        self.save.setProperty("cwRole", "accent")
        self.save.clicked.connect(self._save)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel)
        buttons.addWidget(self.save)
        col.addLayout(buttons)
        #: The params of the rule opened, kept until the action's fields are drawn.
        self._params: dict[str, Any] = {}
        self._plugins: list[dict[str, Any]] = []
        #: (plugin, action, schema) the param fields were drawn for.
        self._drawn: tuple[Any, ...] = ()
        self.hide()

    # ---- filling ----

    def _kind_changed(self, *_a: Any) -> None:
        kind = self.kind.currentData() or "follow"
        unit = next((u for k, _, u in KINDS if k == kind), None)
        self.rows.setRowVisible(self.min_row, unit is not None)
        self.min_unit.setText(
            "dollars (in the event's currency)" if unit == "money" else unit or ""
        )
        self.min.setDecimals(2 if unit == "money" else 0)
        self.rows.setRowVisible(self.tier, kind in TIERED)
        self.rows.setRowVisible(self.gifted, kind in GIFTABLE)
        self.rows.setRowVisible(self.reward, kind == "redemption")
        vals = ", ".join("{" + v + "}" for v in values_for(kind))
        self.values.setText(f"Event values: {vals}")
        for box in self.param_boxes.values():
            self._fill_values(box, kind)

    def _fill_values(self, box: QComboBox, kind: str) -> None:
        text = box.currentText()
        box.blockSignals(True)
        box.clear()
        box.addItem("")
        for v in values_for(kind):
            box.addItem("{" + v + "}")
        box.setEditText(text)
        box.blockSignals(False)

    def set_plugins(
        self,
        plugins: list[dict[str, Any]],
        want_plugin: str | None = None,
        want_action: str | None = None,
    ) -> None:
        """The running plugins' actions, from the listing. A rule's plugin or action that
        isn't there right now stays in its menu, marked."""
        self._plugins = plugins
        if want_plugin is None:
            want_plugin = self.plugin.currentData()
        if want_action is None:
            want_action = self.action.currentData()
        self.plugin.blockSignals(True)
        self.plugin.clear()
        for p in plugins:
            self.plugin.addItem(str(p.get("name") or p["id"]), p["id"])
        if want_plugin and self.plugin.findData(want_plugin) < 0:
            self.plugin.addItem(f"{want_plugin} (not running)", want_plugin)
        i = self.plugin.findData(want_plugin) if want_plugin else -1
        self.plugin.setCurrentIndex(i if i >= 0 else 0)
        self.plugin.blockSignals(False)
        self._fill_actions(want_action)

    def _actions(self) -> list[dict[str, Any]]:
        pid = self.plugin.currentData()
        p = next((p for p in self._plugins if p.get("id") == pid), None)
        return [a for a in (p or {}).get("actions") or [] if isinstance(a, dict) and "id" in a]

    def _plugin_changed(self, *_a: Any) -> None:
        self._fill_actions(None)

    def _fill_actions(self, want: str | None) -> None:
        self.action.blockSignals(True)
        self.action.clear()
        for a in self._actions():
            self.action.addItem(str(a.get("name") or a["id"]), a["id"])
        if want and self.action.findData(want) < 0:
            self.action.addItem(f"{want} (not offered)", want)
        i = self.action.findData(want) if want else -1
        self.action.setCurrentIndex(i if i >= 0 else 0)
        self.action.blockSignals(False)
        self._action_changed()

    def action_schema(self) -> dict[str, Any] | None:
        a = next((a for a in self._actions() if a["id"] == self.action.currentData()), None)
        params = (a or {}).get("params")
        return params if isinstance(params, dict) else None

    def _action_changed(self, *_a: Any) -> None:
        drawn = (
            self.plugin.currentData(),
            self.action.currentData(),
            json.dumps(self.action_schema(), sort_keys=True),
        )
        if drawn == self._drawn and self.param_boxes:
            # The same fields: leave what's being typed alone.
            return
        self._drawn = drawn
        # What's typed carries over to the new action's fields of the same name.
        for k, b in self.param_boxes.items():
            if b.currentText().strip():
                self._params[k] = b.currentText()
            else:
                self._params.pop(k, None)
        try:
            more = json.loads(self.extra.toPlainText() or "{}")
            if isinstance(more, dict):
                self._params.update(more)
        except ValueError:
            pass
        self._clear_params()
        a = next((a for a in self._actions() if a["id"] == self.action.currentData()), None)
        self.action_help.setText(str((a or {}).get("description") or ""))
        self.action_help.setVisible(bool((a or {}).get("description")))
        props = schema_props(self.action_schema())
        required = set((self.action_schema() or {}).get("required") or [])
        kind = self.kind.currentData() or "follow"
        for r, (name, s) in enumerate(props.items()):
            label = QLabel(name + (" *" if name in required else ""))
            box = QComboBox()
            box.setEditable(True)
            box.setObjectName(f"rule-param-{name}")
            box.setAccessibleName(name)
            self._fill_values(box, kind)
            box.setEditText(param_text(self._params.get(name)))
            tip = s.get("description") or ""
            if s.get("type"):
                tip = f"{tip} ({s['type']})".strip()
            box.setToolTip(tip)
            label.setToolTip(tip)
            self.params_grid.addWidget(label, r, 0)
            self.params_grid.addWidget(box, r, 1)
            self.param_boxes[name] = box
        self.params_host.setVisible(bool(props))
        extra = {k: v for k, v in self._params.items() if k not in props}
        self.extra.setPlainText(json.dumps(extra) if extra else "")

    def _clear_params(self) -> None:
        while self.params_grid.count():
            item = self.params_grid.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.param_boxes = {}

    def open_new(self, plugins: list[dict[str, Any]]) -> None:
        self.open_rule(None, {"kind": "sub", "plugin": "", "action": ""}, plugins)

    def open_rule(
        self, index: int | None, rule: dict[str, Any], plugins: list[dict[str, Any]]
    ) -> None:
        self.index = index
        rid = str(rule.get("id") or "")
        self.heading.setText("<b>New rule</b>" if index is None else "<b>Edit rule</b>")
        self.rule_id.setText(rid)
        self.enabled.setChecked(rule.get("enabled", True) is not False)
        k = self.kind.findData(rule.get("kind"))
        if k < 0 and rule.get("kind"):
            self.kind.addItem(str(rule["kind"]), rule["kind"])
            k = self.kind.count() - 1
        self.kind.setCurrentIndex(max(0, k))
        self.platform.setCurrentIndex(
            max(0, self.platform.findData(str(rule.get("platform") or "").lower()))
        )
        self.has_min.setChecked(rule.get("min") is not None)
        self.min.setValue(float(rule.get("min") or 0))
        tier = _tier_key(rule.get("tier"))
        if tier and self.tier.findData(tier) < 0:
            # A level name, like a YouTube membership's: kept as it is.
            self.tier.addItem(str(rule["tier"]), tier)
        self.tier.setCurrentIndex(max(0, self.tier.findData(tier)))
        self.gifted.setChecked(bool(rule.get("gifted")))
        self.reward.setText(str(rule.get("reward") or ""))
        params = rule.get("params")
        self._params = dict(params) if isinstance(params, dict) else {}
        self._clear_params()
        self.extra.clear()
        self._drawn = ()
        self.set_plugins(plugins, str(rule.get("plugin") or ""), str(rule.get("action") or ""))
        self._kind_changed()
        self.error.hide()
        self.save.setEnabled(True)
        self.show()
        self.panel.form_area.show()

    def close_form(self) -> None:
        self.index = None
        self.hide()
        self.panel.form_area.hide()

    # ---- reading back ----

    def rule(self) -> dict[str, Any]:
        """The rule as the form has it. Raises ``ValueError`` with what's wrong."""
        kind = self.kind.currentData()
        plugin = self.plugin.currentData()
        action = self.action.currentData()
        if not plugin:
            raise ValueError("Pick a plugin. Only running plugins offer actions.")
        if not action:
            raise ValueError("Pick an action.")
        r: dict[str, Any] = {"kind": kind}
        rid = self.rule_id.text().strip()
        if rid:
            r["id"] = rid
        if not self.enabled.isChecked():
            r["enabled"] = False
        if self.platform.currentData():
            r["platform"] = self.platform.currentData()
        has_amount = next((u for k, _, u in KINDS if k == kind), None) is not None
        if self.has_min.isChecked() and has_amount:
            m = self.min.value()
            r["min"] = int(m) if float(m).is_integer() else m
        if kind in TIERED and self.tier.currentData():
            r["tier"] = self.tier.currentData()
        if kind in GIFTABLE and self.gifted.isChecked():
            r["gifted"] = True
        if kind == "redemption" and self.reward.text().strip():
            r["reward"] = self.reward.text().strip()
        r["plugin"] = plugin
        r["action"] = action
        params: dict[str, Any] = {}
        extra = self.extra.toPlainText().strip()
        if extra:
            try:
                more = json.loads(extra)
            except ValueError:
                raise ValueError("Other params aren't JSON.") from None
            if not isinstance(more, dict):
                raise ValueError('Other params must be a JSON object, like {"size": 2}.')
            params.update(more)
        props = schema_props(self.action_schema())
        for name, box in self.param_boxes.items():
            text = box.currentText()
            if not text.strip():
                params.pop(name, None)
                continue
            try:
                params[name] = param_value(text, props.get(name))
            except ValueError as e:
                raise ValueError(f"{name} {e}, or an event value like {{count}}.") from None
        if params:
            r["params"] = params
        return r

    def show_error(self, why: str) -> None:
        self.save.setEnabled(True)
        self.error.setText(why)
        self.error.show()

    def _save(self) -> None:
        try:
            rule = self.rule()
        except ValueError as e:
            self.show_error(str(e))
            return
        self.save.setEnabled(False)
        self.error.hide()
        self.panel.save_rule(self.index, rule)


def _tier_key(t: Any) -> str:
    """``Tier 3``, ``3000`` and ``3`` are the menu's ``3``; anything else stays as written."""
    raw = str(t or "").strip()
    s = raw.lower().removeprefix("tier").strip()
    s = {"1000": "1", "2000": "2", "3000": "3"}.get(s, s)
    return s if s in ("1", "2", "3") else raw


# ---- the tab ----

NO_ENGINE = "Not connected."
LOADING = "Loading…"
UNSUPPORTED = "This engine has no event rules. Update it to make them here."
EMPTY = "No rules yet. New rule makes one: a sub, a raid or a redemption firing a plugin's action."


class RulesPanel(PanelWidget):
    """The event rules: the list with whether each can fire, New rule / Edit / Remove / Test,
    and the form."""

    redraw_on = ("plugins", "edited")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-rules-body")
        #: Asks before removing a rule; tests swap it.
        self.confirm: Callable[[str, str], bool] = self._confirm
        #: The last listing: {rules, plugins}, or None before one came (or when unsupported).
        self.data: dict[str, Any] | None = None
        self.unsupported = False
        self._asking = False

        col = self.column(self)
        col.addWidget(
            muted_label(
                "A rule fires a plugin's action when a stream event comes in: an emote "
                "explosion on a sub, a rain of emotes on a raid. Test fires a made-up event "
                "at a rule, with nothing recorded or alerted."
            )
        )
        self.list = QTreeWidget()
        self.list.setObjectName("rules-list")
        self.list.setHeaderLabels(["Rule", "When", "Does", "Status"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.itemSelectionChanged.connect(self._picked)
        self.list.itemDoubleClicked.connect(self._double_clicked)
        self.list.setMinimumHeight(110)
        col.addWidget(self.list, 1)
        self.empty = muted_label()
        self.empty.setObjectName("rules-empty")
        col.addWidget(self.empty)
        bar = QHBoxLayout()
        self.new_btn = QPushButton("New rule")
        self.new_btn.setObjectName("rules-new")
        self.new_btn.clicked.connect(self.new)
        self.edit_btn = QPushButton("Edit")
        self.edit_btn.setObjectName("rules-edit")
        self.edit_btn.clicked.connect(self.edit)
        self.remove_btn = QPushButton("Remove")
        self.remove_btn.setObjectName("rules-remove")
        self.remove_btn.clicked.connect(self.remove)
        self.test_btn = QPushButton("Test")
        self.test_btn.setObjectName("rules-test")
        self.test_btn.setToolTip("Fire a made-up event at this rule; nothing is recorded")
        self.test_btn.clicked.connect(self.test)
        self.refresh_btn = QPushButton("Refresh")
        self.refresh_btn.setObjectName("rules-refresh")
        self.refresh_btn.clicked.connect(self.refresh)
        for b in (self.new_btn, self.edit_btn, self.remove_btn, self.test_btn):
            bar.addWidget(b)
        bar.addStretch(1)
        bar.addWidget(self.refresh_btn)
        col.addLayout(bar)
        self.status = QLabel()
        self.status.setObjectName("rules-status")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(self.status)
        self.form = RuleForm(self)
        # The form scrolls on its own, so the list keeps its rows while it's open.
        self.form_area = self.scrolled(self.form)
        self.form_area.setObjectName("rules-form-area")
        self.form_area.hide()
        col.addWidget(self.form_area, 2)
        self.render("all")

    # ---- state ----

    @property
    def connected(self) -> bool:
        return self.engine is not None and bool(getattr(self.engine, "is_open", False))

    def rules(self) -> list[dict[str, Any]]:
        return [r for r in (self.data or {}).get("rules") or [] if isinstance(r, dict)]

    def plugins(self) -> list[dict[str, Any]]:
        got = (self.data or {}).get("plugins") or []
        return [p for p in got if isinstance(p, dict) and "id" in p]

    def plugin(self, pid: Any) -> dict[str, Any] | None:
        return next((p for p in self.plugins() if p["id"] == pid), None)

    def selected(self) -> int | None:
        items = self.list.selectedItems()
        return self.list.indexOfTopLevelItem(items[0]) if items else None

    def render(self, change: str) -> None:
        if change == "phase" and not self.connected:
            self.data, self.unsupported = None, False
        # Asked only while the tab shows; showing it asks again.
        if self.isVisible() and change in ("all", "phase", "plugins", "edited"):
            self.refresh()
        self._draw()

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        self.refresh()

    def _draw(self) -> None:
        rules = self.rules()
        keep = self.selected()
        self.list.blockSignals(True)
        self.list.clear()
        for r in rules:
            text, role = status_text(r)
            item = QTreeWidgetItem([str(r.get("id") or ""), when_text(r), does_text(r), text])
            item.setToolTip(3, text)
            if role != "ok":
                item.setForeground(3, color("warning" if role == "warning" else "muted"))
            self.list.addTopLevelItem(item)
        for c in range(3):
            self.list.resizeColumnToContents(c)
        if keep is not None and keep < len(rules):
            self.list.setCurrentItem(self.list.topLevelItem(keep))
        self.list.blockSignals(False)
        on = self.connected and self.data is not None
        if not self.connected:
            self.empty.setText(NO_ENGINE)
        elif self.unsupported:
            self.empty.setText(UNSUPPORTED)
        elif self.data is None:
            self.empty.setText(LOADING)
        else:
            self.empty.setText(EMPTY)
        self.empty.setVisible(not rules)
        self.list.setVisible(bool(rules))
        self.new_btn.setEnabled(on)
        self._picked()
        if not on:
            self.form.close_form()
        elif self.form.isVisible():
            self.form.set_plugins(self.plugins())

    def _picked(self) -> None:
        on = self.connected and self.data is not None and self.selected() is not None
        for b in (self.edit_btn, self.remove_btn, self.test_btn):
            b.setEnabled(on)

    # ---- talking to the engine ----

    def refresh(self) -> None:
        if not self.connected or self._asking:
            return
        self._asking = True

        def ok(r: Any) -> None:
            self._asking = False
            self.unsupported = False
            self.data = r if isinstance(r, dict) else {"rules": [], "plugins": []}
            self._draw()

        def err(why: str) -> None:
            self._asking = False
            if getattr(why, "code", None) == 404 or "unknown method" in why:
                self.unsupported = True
                self.data = None
            else:
                self.status.setText(f"Couldn't read the rules: {why}")
            self._draw()

        self.engine.call("stream-events.actions", {}, ok=ok, err=err)

    def _set(self, rules: list[dict[str, Any]], done: str, err: Callable[[str], None]) -> None:
        def ok(r: Any) -> None:
            if isinstance(r, dict):
                self.data = {"rules": r.get("rules") or [], "plugins": r.get("plugins") or []}
            self.status.setText(done)
            self.form.close_form()
            self._draw()

        self.engine.call("stream-events.actions.set", {"rules": rules}, ok=ok, err=err)

    def _unique_id(self, kind: str, taken: set[str]) -> str:
        n = 1
        while f"{kind}-{n}" in taken:
            n += 1
        return f"{kind}-{n}"

    def save_rule(self, index: int | None, rule: dict[str, Any]) -> None:
        if not self.connected:
            self.form.show_error(NO_ENGINE)
            return
        rules = [stored(r) for r in self.rules()]
        if index is None:
            if "id" not in rule:
                # A name of its own, so it keeps it wherever it moves in the list.
                rule["id"] = self._unique_id(rule["kind"], {str(r.get("id")) for r in rules})
            rules.append(rule)
            done = f"Added {rule['id']}."
        else:
            if "id" not in rule:
                rule["id"] = rules[index].get("id") or self._unique_id(
                    rule["kind"], {str(r.get("id")) for r in rules}
                )
            rules[index] = rule
            done = f"Saved {rule['id']}."
        self._set(rules, done, self.form.show_error)

    def new(self) -> None:
        if not self.connected or self.data is None:
            return
        self.status.setText("")
        self.form.open_new(self.plugins())

    def edit(self) -> None:
        i = self.selected()
        if i is None:
            return
        self.status.setText("")
        self.form.open_rule(i, self.rules()[i], self.plugins())

    def _double_clicked(self, *_a: Any) -> None:
        self.edit()

    def _confirm(self, title: str, text: str) -> bool:
        return QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes

    def remove(self) -> None:
        i = self.selected()
        if i is None or not self.connected:
            return
        rules = self.rules()
        name = str(rules[i].get("id") or "")
        if not self.confirm(
            "Remove rule", f"Remove “{name}”? Undo in the scene editor brings it back."
        ):
            return
        keep = [stored(r) for j, r in enumerate(rules) if j != i]

        def err(why: str) -> None:
            self.status.setText(f"Couldn't remove it: {why}")

        self._set(keep, f"Removed {name}.", err)

    def test(self) -> None:
        i = self.selected()
        if i is None or not self.connected:
            return
        rule = self.rules()[i]
        self.status.setText(f"Testing {rule.get('id')}…")
        self.test_btn.setEnabled(False)

        def ok(r: Any) -> None:
            self._picked()
            self.status.setText(fired_text(r))

        def err(why: str) -> None:
            self._picked()
            self.status.setText(f"Couldn't test it: {why}")

        self.engine.call("stream-events.actions.test", test_event(rule), ok=ok, err=err)
