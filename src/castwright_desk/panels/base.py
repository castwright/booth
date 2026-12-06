"""What every built-in panel shares: following one engine, and the theme's colours."""

from __future__ import annotations

import contextlib
from functools import lru_cache

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QScrollArea, QVBoxLayout, QWidget

from ..engine import Engine
from ..theme import QtTheme

#: The application property :meth:`QtTheme.apply` leaves the applied theme in.
THEME_PROPERTY = "cwTheme"


@lru_cache(maxsize=2)
def _builtin(theme_id: str) -> QtTheme:
    return QtTheme.builtin(theme_id)


def current_theme() -> QtTheme:
    """The theme the app is drawn with, for colours a palette has no slot for (meters, health
    pills). Before one is applied, the built-in that matches the palette."""
    app = QApplication.instance()
    t = app.property(THEME_PROPERTY) if app is not None else None
    if isinstance(t, QtTheme):
        return t
    light = app is not None and app.palette().window().color().lightnessF() > 0.5
    return _builtin("light" if light else "dark")


def color(key: str) -> QColor:
    return current_theme().colors[key]


def muted_label(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setProperty("cwRole", "muted")
    label.setWordWrap(True)
    return label


def restyle(w: QWidget, role: str | None) -> None:
    """Sets ``cwRole`` and makes the stylesheet look again."""
    if w.property("cwRole") == role:
        return
    w.setProperty("cwRole", role)
    w.style().unpolish(w)
    w.style().polish(w)


class PanelWidget(QWidget):
    """A panel's body. It redraws from the engine's state when a change it shows comes in
    (``all`` and ``phase`` always do), so a reconnect's ``hello`` brings it back by itself."""

    #: The :attr:`Engine.changed` kinds this panel shows, besides ``all`` and ``phase``.
    redraw_on: tuple[str, ...] = ()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.engine: Engine | None = None
        self.setMinimumSize(120, 80)

    def set_engine(self, engine: Engine | None) -> None:
        if self.engine is not None:
            # It may be gone with its engine already.
            with contextlib.suppress(RuntimeError, TypeError):
                self.engine.changed.disconnect(self._on_change)
        self.engine = engine
        if engine is not None:
            engine.changed.connect(self._on_change)
        self.render("all")

    def _on_change(self, change: str) -> None:
        if self.sender() is not self.engine:
            return
        if change in ("all", "phase") or change in self.redraw_on:
            self.render(change)

    @property
    def state(self) -> dict:
        return self.engine.state if self.engine is not None else {}

    def render(self, change: str) -> None:
        raise NotImplementedError

    @staticmethod
    def scrolled(content: QWidget) -> QScrollArea:
        """``content`` in a frameless scroll area that only scrolls up and down."""
        area = QScrollArea()
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(content)
        area.viewport().setAutoFillBackground(False)
        content.setAutoFillBackground(False)
        return area

    @staticmethod
    def column(parent: QWidget, margins: int = 8, spacing: int = 6) -> QVBoxLayout:
        col = QVBoxLayout(parent)
        col.setContentsMargins(margins, margins, margins, margins)
        col.setSpacing(spacing)
        return col
