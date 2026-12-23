"""Predictions (castwright/castwright#686): "Will it live?" on the job on the bench, paid in
viewer points, on Twitch and YouTube at once.

**Open** starts one on the job on the bench right then. With the question left blank it asks
the engine's configured one (``[bench.prediction] question``); type one to ask something
else. Viewers bet with ``!bet yes <points>`` / ``!bet no <points>`` in chat. **Lock bets**
stops new ones. **Yes** or **No** settles it and pays the winners out of the pot;
**Refund** gives every stake back. Both ask first: points move and can't be put back from
here. The job on the bench going fixed or dead settles it by itself, unless the engine's
``auto_resolve`` is off.

Where it stands comes in ``hello`` (castwright/castwright#777; an older engine is asked with
``predictions.get``), then live from the engine's ``prediction`` event. Opening, locking and
settling need ``predictions:run`` (``admin`` on engines before it); following it needs only
``events:read``.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QWidget,
)

from .base import PanelWidget, color, muted_label

#: The engine's longest question, in characters.
MAX_QUESTION = 60
SIDES = ("yes", "no")
SIDE_NAMES = {"yes": "Yes", "no": "No"}

NO_ENGINE = "Not connected."
UNSUPPORTED = "This engine has no predictions. Update it to run them from here."
UNAVAILABLE = "Viewer points are off on this engine: predictions are paid in them."

STATES = {
    "open": "Bets are open: viewers type !bet yes <points> or !bet no <points>.",
    "closed": "Bets are locked. Settle it when you know.",
}


def points(n: Any) -> str:
    """``1,700 points``; ``1 point``."""
    n = n if isinstance(n, int) and not isinstance(n, bool) else 0
    return f"{n:,} point{'' if n == 1 else 's'}"


def _side(p: dict[str, Any], key: str, side: str) -> int:
    v = (p.get(key) or {}).get(side)
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def result_text(p: dict[str, Any] | None) -> str:
    """How a settled prediction ended, in a line: who won and what went where."""
    if not p:
        return ""
    state = p.get("state")
    if state == "cancelled":
        return f"Refunded: every stake went back ({points(p.get('pot'))})."
    if state != "resolved":
        return ""
    outcome = p.get("outcome")
    name = SIDE_NAMES.get(outcome, str(outcome))
    if outcome not in SIDES or not _side(p, "bettors", outcome):
        return f"{name}. Nobody called it, so every stake went back."
    n = _side(p, "bettors", outcome)
    viewers = "viewer" if n == 1 else "viewers"
    return f"{name}: {points(p.get('pot'))} paid out to {n:,} {viewers}."


def about_text(p: dict[str, Any]) -> str:
    """What it's on: ``On the bench: Pioneer DJM-900``, or that only a hand settles it."""
    device = p.get("device")
    if isinstance(device, str) and device:
        return f"On the bench: {device}."
    return "Nothing was on the bench when it opened, so only you can settle it."


class PredictionsPanel(PanelWidget):
    redraw_on = ("predictions",)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-predictions-body")

        self.heading = muted_label()
        self.heading.setObjectName("prediction-heading")

        # ---- opening one ----
        self.question = QLineEdit()
        self.question.setObjectName("prediction-question")
        self.question.setAccessibleName("Prediction question, optional")
        self.question.textChanged.connect(lambda _t: self._render_form())
        self.question.returnPressed.connect(lambda: self.open_prediction())
        self.question_count = muted_label()
        self.question_count.setWordWrap(False)
        self.open = QPushButton("Open")
        self.open.setObjectName("prediction-open")
        self.open.setToolTip("Open a prediction on the job on the bench now")
        self.open.clicked.connect(lambda: self.open_prediction())
        form = QHBoxLayout()
        form.addWidget(self.question, 1)
        form.addWidget(self.question_count)
        form.addWidget(self.open)
        self.limits = muted_label()
        self.limits.setObjectName("prediction-limits")

        # ---- the one going ----
        self.live_host = QWidget()
        live = self.column(self.live_host, margins=0, spacing=4)
        self.live_question = QLabel()
        self.live_question.setObjectName("prediction-live-question")
        self.live_question.setWordWrap(True)
        font = self.live_question.font()
        font.setBold(True)
        self.live_question.setFont(font)
        self.about = muted_label()
        self.about.setObjectName("prediction-about")
        self.state_line = muted_label()
        self.state_line.setObjectName("prediction-state")
        live.addWidget(self.live_question)
        live.addWidget(self.about)
        bars = QGridLayout()
        bars.setHorizontalSpacing(6)
        bars.setColumnStretch(1, 1)
        #: (bar, count) per side, for tests.
        self.bars: dict[str, tuple[QProgressBar, QLabel]] = {}
        for i, side in enumerate(SIDES):
            bar = QProgressBar()
            bar.setObjectName(f"prediction-bar-{side}")
            bar.setTextVisible(False)
            bar.setMaximumHeight(10)
            count = QLabel()
            count.setObjectName(f"prediction-count-{side}")
            bars.addWidget(QLabel(SIDE_NAMES[side]), i, 0)
            bars.addWidget(bar, i, 1)
            bars.addWidget(count, i, 2)
            self.bars[side] = (bar, count)
        live.addLayout(bars)
        self.pot = QLabel()
        self.pot.setObjectName("prediction-pot")
        live.addWidget(self.pot)
        live.addWidget(self.state_line)

        self.lock = QPushButton("Lock bets")
        self.lock.setObjectName("prediction-lock")
        self.lock.setToolTip("No more bets")
        self.lock.clicked.connect(self.lock_bets)
        self.yes = QPushButton("Yes")
        self.yes.setObjectName("prediction-yes")
        self.yes.setToolTip("Settle it Yes and pay those who bet yes")
        self.yes.clicked.connect(lambda: self.resolve("yes"))
        self.no = QPushButton("No")
        self.no.setObjectName("prediction-no")
        self.no.setToolTip("Settle it No and pay those who bet no")
        self.no.clicked.connect(lambda: self.resolve("no"))
        self.refund = QPushButton("Refund")
        self.refund.setObjectName("prediction-refund")
        self.refund.setToolTip("Call it off and give every stake back")
        self.refund.clicked.connect(self.cancel)
        buttons = QHBoxLayout()
        buttons.addWidget(self.lock)
        buttons.addStretch(1)
        buttons.addWidget(QLabel("Settle:"))
        buttons.addWidget(self.yes)
        buttons.addWidget(self.no)
        buttons.addWidget(self.refund)
        live.addLayout(buttons)

        self.error = QLabel()
        self.error.setObjectName("prediction-error")
        self.error.setWordWrap(True)
        self.error.hide()

        # ---- settled ----
        self.last = QLabel()
        self.last.setObjectName("prediction-last")
        self.last.setWordWrap(True)
        self.recent_heading = muted_label("Recent")
        self.recent_host = QWidget()
        self.recent_col = self.column(self.recent_host, margins=0, spacing=2)
        self.recent_labels: list[QLabel] = []

        inner = QWidget()
        col = self.column(inner, margins=0)
        col.addLayout(form)
        col.addWidget(self.limits)
        col.addWidget(self.error)
        col.addWidget(self.live_host)
        col.addWidget(self.last)
        col.addWidget(self.recent_heading)
        col.addWidget(self.recent_host)
        col.addStretch(1)
        outer = self.column(self)
        outer.addWidget(self.heading)
        outer.addWidget(self.scrolled(inner), 1)

        self.busy = False
        #: Asks before points move; tests replace it.
        self.confirm = self._ask
        self.render("all")

    # ---- the state ----

    def _ps(self) -> dict[str, Any] | None:
        ps = self.state.get("predictions")
        return ps if isinstance(ps, dict) else None

    def current(self) -> dict[str, Any] | None:
        """The prediction going (open or locked), or None."""
        p = (self._ps() or {}).get("prediction")
        return p if isinstance(p, dict) and p.get("state") in ("open", "closed") else None

    def _up(self) -> bool:
        e = self.engine
        ps = self._ps()
        return bool(e and e.is_open and ps and ps.get("available"))

    # ---- the commands ----

    def open_prediction(self) -> None:
        """``predictions.open``, with the typed question or, left blank, the configured one."""
        e = self.engine
        q = self.question.text().strip()
        if e is None or self.busy or not self._up() or self.current() or len(q) > MAX_QUESTION:
            return
        self._run(
            "Couldn't open it",
            lambda ok, err: e.open_prediction(q or None, ok=ok, err=err),
            clear=True,
        )

    def lock_bets(self) -> None:
        e = self.engine
        p = self.current()
        if e is None or self.busy or not p or p.get("state") != "open":
            return
        self._run("Couldn't lock the bets", lambda ok, err: e.close_prediction(ok=ok, err=err))

    def resolve(self, outcome: str) -> None:
        e = self.engine
        p = self.current()
        if e is None or self.busy or not p or outcome not in SIDES:
            return
        name = SIDE_NAMES[outcome]
        if not self.confirm(
            f"Settle “{p.get('question')}” as {name}? The {points(p.get('pot'))} in the pot "
            f"go to those who bet {outcome}. This can't be undone from here."
        ):
            return
        self._run(
            "Couldn't settle it",
            lambda ok, err: e.resolve_prediction(outcome, ok=ok, err=err),
        )

    def cancel(self) -> None:
        e = self.engine
        p = self.current()
        if e is None or self.busy or not p:
            return
        if not self.confirm(
            f"Call off “{p.get('question')}” and give every stake back ({points(p.get('pot'))})?"
        ):
            return
        self._run("Couldn't refund it", lambda ok, err: e.cancel_prediction(ok=ok, err=err))

    def _run(self, what: str, call: Any, clear: bool = False) -> None:
        self.error.hide()
        self.busy = True
        self.render("predictions")

        def done(_r: Any) -> None:
            self.busy = False
            if clear:
                self.question.clear()
            self.render("predictions")

        def failed(why: str) -> None:
            self.busy = False
            self._fail(f"{what}: {why}")
            self.render("predictions")

        call(done, failed)

    def _ask(self, text: str) -> bool:
        answer = QMessageBox.question(self, "Predictions", text)
        return answer == QMessageBox.StandardButton.Yes

    def _fail(self, text: str) -> None:
        self.error.setStyleSheet(f"color: {color('danger').name()};")
        self.error.setText(text)
        self.error.show()

    # ---- drawing ----

    def render(self, change: str = "all") -> None:
        e = self.engine
        connected = bool(e and e.is_open)
        ps = self._ps()
        if change in ("all", "phase"):
            self.error.hide()
            self.busy = False
        if not connected:
            heading = NO_ENGINE
        elif ps is None:
            why = self.state.get("predictions_why")
            heading = f"Predictions aren't available: {why}" if why else UNSUPPORTED
        elif not ps.get("available"):
            heading = UNAVAILABLE
        else:
            heading = ""
        self.heading.setText(heading)
        self.heading.setVisible(bool(heading))

        lim = (ps or {}).get("limits") or {}
        default_q = lim.get("question") if isinstance(lim.get("question"), str) else ""
        self.question.setPlaceholderText(
            f"Question (blank: “{default_q}”)" if default_q else "Question (optional)"
        )
        lo, hi = lim.get("min_bet"), lim.get("max_bet")
        self.limits.setText(
            f"Bets {lo:,} to {hi:,} points a viewer."
            if isinstance(lo, int) and isinstance(hi, int)
            else ""
        )
        self.limits.setVisible(connected and ps is not None and isinstance(lo, int))
        self._render_form()

        p = self.current() if connected else None
        self._render_current(p)
        recent = (ps or {}).get("recent") or [] if connected else []
        last = recent[0] if recent and not p else None
        self.last.setText(f"Last: {last.get('question')} — {result_text(last)}" if last else "")
        self.last.setVisible(bool(last))
        self._render_recent(recent[1:] if last else recent)

    def _render_form(self) -> None:
        q = self.question.text().strip()
        n = len(q)
        self.question_count.setText(f"{n}/{MAX_QUESTION}")
        self.question_count.setStyleSheet(
            f"color: {color('danger').name()};" if n > MAX_QUESTION else ""
        )
        can = self._up() and not self.busy and self.current() is None
        self.open.setEnabled(can and n <= MAX_QUESTION)
        self.question.setEnabled(self._up() and self.current() is None)

    def _render_current(self, p: dict[str, Any] | None) -> None:
        self.live_host.setVisible(p is not None)
        if p is None:
            return
        self.live_question.setText(str(p.get("question") or ""))
        self.about.setText(about_text(p))
        pot = p.get("pot") if isinstance(p.get("pot"), int) else 0
        for side, (bar, count) in self.bars.items():
            total = _side(p, "totals", side)
            n = _side(p, "bettors", side)
            bar.setRange(0, max(pot, 1))
            bar.setValue(total)
            pct = round(100 * total / pot) if pot else 0
            count.setText(f"{total:,} · {pct}% · {n:,} {'viewer' if n == 1 else 'viewers'}")
        self.pot.setText(f"Pot: {points(pot)}")
        self.state_line.setText(STATES.get(str(p.get("state")), ""))
        free = not self.busy
        self.lock.setEnabled(free and p.get("state") == "open")
        for b in (self.yes, self.no, self.refund):
            b.setEnabled(free)

    def _render_recent(self, recent: list[dict[str, Any]]) -> None:
        while self.recent_col.count():
            item = self.recent_col.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.recent_labels = []
        for p in recent:
            label = muted_label(f"{p.get('question')} — {result_text(p)}")
            self.recent_col.addWidget(label)
            self.recent_labels.append(label)
        self.recent_heading.setVisible(bool(recent))
        self.recent_host.setVisible(bool(recent))
