"""Small pure helpers the panels share: clocks, meter scales, health lines. The same as the
Tauri desk's ``format.ts``, so both desks say the same thing."""

from __future__ import annotations

import math
from typing import Any

#: Where the meters bottom out, in dBFS.
DB_FLOOR = -60.0


def js_round(x: float) -> int:
    """Half away from zero for positives, the way JavaScript's ``Math.round`` does."""
    return math.floor(x + 0.5)


def clock(secs: float) -> str:
    """``h:mm:ss``."""
    s = max(0, math.floor(secs))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def db_to_pct(db: float | None) -> float:
    """A peak in dBFS as a meter width, 0 to 100. Silence (``None``) and anything under the floor
    is 0."""
    if db is None or db <= DB_FLOOR:
        return 0.0
    return min(100.0, (1 - db / DB_FLOOR) * 100)


def vol_db(v: float) -> str:
    """A strip's linear volume (0 to 2) in dB, as the fader shows it."""
    # A true minus sign, as the Tauri desk shows it.
    return "−∞ dB" if v <= 0 else f"{20 * math.log10(v):.1f} dB"  # noqa: RUF001


def unit_meta(u: dict[str, Any] | None, role: str) -> str:
    """One health line for a unit: why it's down, how fast it's going, how often it
    restarted."""
    if not u:
        return ""
    bits: list[str] = []
    offline = u.get("state") == "offline"
    # GStreamer errors trail a long debug suffix; the first sentence is the useful part.
    if offline and u.get("reason"):
        bits.append(str(u["reason"]).split(" (")[0])
    if offline and u.get("retry_in_ms"):
        bits.append(f"retry in {math.ceil(u['retry_in_ms'] / 1000)} s")
    if role == "output" and u.get("kbps") is not None:
        bits.append(f"{js_round(u['kbps']):,} kbps")
    if role == "output" and u.get("backlog_ms"):
        bits.append(f"{js_round(u['backlog_ms'])} ms queued")
    # Encoders and recordings count audio and video packets together; that's not a frame rate.
    if role in ("source", "core") and u.get("fps"):
        bits.append(f"{u['fps']:.0f} fps")
    restarts = u.get("restarts")
    if restarts:
        word = "reconnect" if role == "output" else "restart"
        bits.append(f"{restarts} {word}{'' if restarts == 1 else 's'}")
    if u.get("down_for_ms"):
        bits.append(f"down {js_round(u['down_for_ms'] / 1000)} s")
    return " · ".join(bits)
