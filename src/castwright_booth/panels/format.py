"""Small pure helpers the panels share: clocks, meter scales, health lines. The same as the
Tauri desk's ``format.ts``, so both say the same thing."""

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


# ---- stats ----

#: A share of frames lost at or past this percent is bad (red); any loss under it is amber.
BAD_PERCENT = 5.0


def data_size(n: float | None) -> str:
    """Bytes the way OBS's Stats dock shows them: ``812 KB``, ``45.1 MB``, ``1.23 GB``
    (1024 to the next unit)."""
    if n is None:
        return "—"
    if n < 1024 * 1024:
        return f"{js_round(n / 1024):,} KB"
    if n < 1024**3:
        return f"{n / 1024**2:,.1f} MB"
    return f"{n / 1024**3:,.2f} GB"


def kbps(k: float | None) -> str:
    return "—" if k is None else f"{js_round(k):,} kb/s"


def lost(count: float | None, percent: float | None) -> str:
    """Frames lost and their share: ``4 (0.1 %)``."""
    if count is None:
        return "—"
    return f"{js_round(count):,} ({percent or 0:.1f} %)"


def loss_level(count: float | None, percent: float | None) -> str | None:
    """How a loss reads, as a theme colour: ``ok`` with none, ``warning`` with some,
    ``danger`` at :data:`BAD_PERCENT` or more. None with no numbers."""
    if count is None:
        return None
    if count <= 0:
        return "ok"
    return "danger" if (percent or 0) >= BAD_PERCENT else "warning"


def output_level(state: str | None) -> str | None:
    """An output's state as a colour: live is fine, coming up or stalled is amber, offline
    is red. Stopped has none."""
    return {"live": "ok", "starting": "warning", "stalled": "warning", "offline": "danger"}.get(
        state or ""
    )


def disk_level(free_mib: float | None) -> str | None:
    """Free space while recording: under 10 GB is amber, under 2 GB red."""
    if free_mib is None:
        return None
    if free_mib < 2 * 1024:
        return "danger"
    return "warning" if free_mib < 10 * 1024 else "ok"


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
    if event.get("kind") == "hype_train" and not (u.get("display") or u.get("login")):
        # Twitch's hype train has no one person behind it.
        return "Hype train"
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
    # A gift's recipient (castwright/castwright#277): someone else paid, so it isn't a new sub.
    if event.get("gifted") and kind == "sub":
        return with_tier("got a gifted sub")
    if event.get("gifted") and kind == "member":
        return with_tier("got a gifted membership")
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
        level = a.get("level")
        if not level:
            return "started"
        return f"ended at level {level}" if a.get("ended") else f"level {level}"
    if kind == "charity":
        return f"gave to charity {cash}".strip()
    if kind == "donation":
        return f"donated {cash}".strip()
    return str(kind or "")


def hype_progress(event: dict[str, Any]) -> str:
    """A hype train's points so far, and toward what: ``1,200 of 1,800 for level 4``, or
    ``2,000 in all`` once it's over. Empty without the detail."""
    a = event.get("amount") or {}
    if event.get("kind") != "hype_train" or a.get("total") is None:
        return ""
    total = f"{a['total']:,}"
    if a.get("ended") or not a.get("goal") or not a.get("level"):
        return f"{total} points in all"
    return f"{total} of {a['goal']:,} points for level {a['level'] + 1}"


def lost_of(strip: dict[str, Any] | None) -> dict[str, Any] | None:
    """A strip's ``lost`` (castwright/castwright#611), when its mic is gone; ``None`` while
    it's there, or on an engine from before the field."""
    lost = (strip or {}).get("lost")
    return lost if isinstance(lost, dict) else None


def muted_talking_of(strip: dict[str, Any] | None) -> dict[str, Any] | None:
    """A strip's ``muted_talking`` (castwright/castwright#874), while it's muted and someone's
    talking into it; ``None`` otherwise, or on an engine from before the field."""
    talking = (strip or {}).get("muted_talking")
    return talking if isinstance(talking, dict) else None
