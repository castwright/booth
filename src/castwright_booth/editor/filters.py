"""An item's filters in the scene editor: the kinds the engine offers (``filters.list``), new
filters from their defaults, and the set-item patches that add, remove, switch off and on,
reorder and change them.

A filter switched off moves to the item's ``filters_off``, kept with its settings and not
drawn, as obs-websocket's SetSourceFilterEnabled does. Mirrors the Tauri desk's
``editor/filters.ts``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .model import Item

Filter = dict[str, Any]
Patch = dict[str, list[Filter]]


@dataclass(frozen=True)
class Entry:
    """One row of the filter list: on ones first, in drawing order, then the switched-off."""

    filter: Filter
    on: bool
    index: int


def _on(item: Item) -> list[Filter]:
    f = item.get("filters")
    return list(f) if isinstance(f, list) else []


def _off(item: Item) -> list[Filter]:
    f = item.get("filters_off")
    return list(f) if isinstance(f, list) else []


def entries(item: Item) -> list[Entry]:
    return [Entry(f, True, i) for i, f in enumerate(_on(item))] + [
        Entry(f, False, i) for i, f in enumerate(_off(item))
    ]


def _empty(v: Any) -> bool:
    return v is None or v == ""


def new_filter(kind: dict[str, Any], values: dict[str, Any] | None = None) -> Filter:
    """A new filter of ``kind``, with every setting that has a default. Paths start empty, for
    the user to fill in (the engine refuses a mask or LUT without one)."""
    values = values or {}
    f: Filter = {"type": kind["type"]}
    for p in kind.get("params", []):
        v = values.get(p["name"])
        if v is None:
            v = p.get("default")
        if not _empty(v):
            f[p["name"]] = v
    return f


def needs_path(kind: dict[str, Any]) -> dict[str, Any] | None:
    """The path a filter can't do without (a mask's or a LUT's file), if it has no default."""
    return next(
        (p for p in kind.get("params", []) if p.get("kind") == "path" and _empty(p.get("default"))),
        None,
    )


def add_filter(item: Item, f: Filter) -> Patch:
    return {"filters": [*_on(item), f]}


def remove_filter(item: Item, e: Entry) -> Patch:
    if e.on:
        return {"filters": [f for i, f in enumerate(_on(item)) if i != e.index]}
    return {"filters_off": [f for i, f in enumerate(_off(item)) if i != e.index]}


def toggle_filter(item: Item, e: Entry) -> Patch:
    """Switches a filter off (to the end of ``filters_off``) or back on (to the end of
    ``filters``)."""
    on, off = _on(item), _off(item)
    if e.on:
        return {
            "filters": [f for i, f in enumerate(on) if i != e.index],
            "filters_off": [*off, e.filter],
        }
    return {
        "filters": [*on, e.filter],
        "filters_off": [f for i, f in enumerate(off) if i != e.index],
    }


def move_filter(item: Item, e: Entry, by: int) -> Patch | None:
    """Moves an on filter one place earlier (-1) or later (1) in drawing order; None at an end
    or for a switched-off one."""
    on = _on(item)
    to = e.index + by
    if not e.on or to < 0 or to >= len(on):
        return None
    on[e.index], on[to] = on[to], on[e.index]
    return {"filters": on}


def set_param(item: Item, e: Entry, p: dict[str, Any], raw: str) -> Patch | None:
    """Changes one setting. An empty value removes it, so the engine's default applies; a
    number outside the kind's range is clamped into it. None for a number that isn't one."""
    value: Any = raw.strip()
    if p.get("kind") == "number":
        if value == "":
            value = None
        else:
            try:
                n = float(value)
            except ValueError:
                return None
            if not math.isfinite(n):
                return None
            if p.get("max") is not None:
                n = min(p["max"], n)
            if p.get("min") is not None:
                n = max(p["min"], n)
            value = int(n) if n == int(n) else n
    elif value == "":
        value = None
    nxt = dict(e.filter)
    if value is None:
        nxt.pop(p["name"], None)
    else:
        nxt[p["name"]] = value
    lst = _on(item) if e.on else _off(item)
    lst[e.index] = nxt
    return {"filters": lst} if e.on else {"filters_off": lst}


def param_value(f: Filter, p: dict[str, Any]) -> str:
    """A setting's value for its field: what the filter has, else its default, else blank."""
    v = f.get(p["name"])
    if v is None:
        v = p.get("default")
    if v is None:
        return ""
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    return str(v)


def kind_label(t: str) -> str:
    """``image-mask`` → ``Image mask``."""
    s = t.replace("-", " ")
    return s[:1].upper() + s[1:]
