"""The built-in panels: scenes, mixer, sources, destinations, stats, the hit list, the
stream totals, the credits, polls, predictions, the treat menu, the accounts, chat, the
radio outputs and the recording uploads.

Each is a :class:`~.base.PanelWidget` that follows one engine and redraws when the part of
its state it shows changes. The window asks :func:`make_panel` for a dock's body by panel id;
the program preview and the scene editor are built elsewhere.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QSettings

from .accounts import AccountsPanel
from .base import PanelWidget
from .chat import ChatPanel
from .credits import CreditsPanel
from .health import HealthPanel
from .hitlist import HitListPanel
from .mixer import MixerPanel
from .polls import PollsPanel
from .predictions import PredictionsPanel
from .radio import RadioPanel
from .scenes import ScenesPanel
from .stats import StatsPanel
from .totals import TotalsPanel
from .treats import TreatsPanel
from .uploads import UploadsPanel

#: Panel id → how to make its body, given the booth's settings.
FACTORIES: dict[str, Callable[[QSettings], PanelWidget]] = {
    "scenes": lambda settings: ScenesPanel(settings),
    "mixer": lambda _settings: MixerPanel(),
    "sources": lambda _settings: HealthPanel("sources"),
    "destinations": lambda _settings: HealthPanel("destinations"),
    "stats": lambda _settings: StatsPanel(),
    "hitlist": lambda settings: HitListPanel(settings),
    "totals": lambda settings: TotalsPanel(settings),
    "credits": lambda _settings: CreditsPanel(),
    "polls": lambda _settings: PollsPanel(),
    "predictions": lambda _settings: PredictionsPanel(),
    "treats": lambda _settings: TreatsPanel(),
    "accounts": lambda _settings: AccountsPanel(),
    "chat": lambda _settings: ChatPanel(),
    "radio": lambda _settings: RadioPanel(),
    "uploads": lambda _settings: UploadsPanel(),
}


def make_panel(panel_id: str, settings: QSettings) -> PanelWidget | None:
    """The body for ``panel_id``, or None when it isn't one of these."""
    make = FACTORIES.get(panel_id)
    return make(settings) if make else None


__all__ = [
    "FACTORIES",
    "AccountsPanel",
    "ChatPanel",
    "CreditsPanel",
    "HealthPanel",
    "HitListPanel",
    "MixerPanel",
    "PanelWidget",
    "PollsPanel",
    "PredictionsPanel",
    "RadioPanel",
    "ScenesPanel",
    "StatsPanel",
    "TotalsPanel",
    "TreatsPanel",
    "UploadsPanel",
    "make_panel",
]
