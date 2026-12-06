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


# ---- stream events ----

#: Currencies shown with a symbol; the rest as their ISO code. Zero-decimal ones show no cents.
CURRENCY_SYMBOLS = {"USD": "$", "CAD": "CA$", "AUD": "A$", "EUR": "€", "GBP": "£", "JPY": "¥"}
ZERO_DECIMAL = {"JPY", "KRW", "CLP", "ISK", "HUF", "TWD", "VND", "IDR"}


def money(micros: int, currency: str) -> str:
    """Money in millionths of the currency's unit, the way the engine keeps it: ``$5.00``,
    ``¥500``, ``12.50 BRL``."""
    cur = (currency or "").upper()
    value = micros / 1_000_000
    text = f"{value:,.0f}" if cur in ZERO_DECIMAL else f"{value:,.2f}"
    sym = CURRENCY_SYMBOLS.get(cur)
    return f"{sym}{text}" if sym else f"{text} {cur}".strip()


def tier(t: Any) -> str:
    """A sub's tier as Twitch sends it (``1000``) or a YouTube level name, as is."""
    if t in ("1000", "2000", "3000"):
        return f"Tier {int(t) // 1000}"
    return str(t) if t else ""


def who(event: dict[str, Any]) -> str:
    """The name to show for an event, as the engine's ``User::shown`` picks it."""
    u = event.get("user") or {}
    if u.get("anonymous"):
        return "Anonymous"
    return u.get("display") or u.get("login") or "Anonymous"


def what(event: dict[str, Any]) -> str:
    """What someone did, after their name: ``gifted 5``, ``100 bits``, ``Super Chat $5.00``."""
    kind = event.get("kind")
    a = event.get("amount") or {}
    count = a.get("count") or 0
    t = tier(a.get("tier"))
    cash = money(a["micros"], a.get("currency", "")) if "micros" in a else ""

    def with_tier(text: str) -> str:
        return f"{text} ({t})" if t else text

    if kind == "follow":
        return "followed"
    if kind == "sub":
        return with_tier("subscribed")
    if kind == "resub":
        return with_tier("resubscribed")
    if kind == "gift":
        return with_tier(f"gifted {count:,}")
    if kind == "member_gift":
        return f"gifted {count:,} membership{'' if count == 1 else 's'}"
    if kind == "cheer":
        return f"{a.get('bits', 0):,} bits"
    if kind == "super_chat":
        return f"Super Chat {cash}".strip()
    if kind == "super_sticker":
        return f"Super Sticker {cash}".strip()
    if kind == "member":
        return with_tier("became a member")
    if kind == "member_milestone":
        return with_tier("member milestone")
    if kind == "raid":
        return f"raided with {a.get('viewers', 0):,}"
    if kind == "redemption":
        return "redeemed"
    if kind == "hype_train":
        return "hype train"
    if kind == "charity":
        return f"gave to charity {cash}".strip()
    if kind == "donation":
        return f"donated {cash}".strip()
    return str(kind or "")
