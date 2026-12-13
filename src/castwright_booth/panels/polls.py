"""Polls (booth#94): start one poll on Twitch and YouTube at once, watch the votes come in,
end it early, and re-run a recent one.

The engine runs the poll on both platforms and adds the votes up (castwright/castwright#443).
Viewers vote in the poll their app already shows; a Twitch channel without Affiliate or
Partner counts ``1`` to ``4`` typed in chat instead. The limits are the shorter platform's, so a
poll that fits here is never rejected for its shape: the counters say how much room is left
while typing.

**Start** is off while a poll is open. **End now** closes it on both platforms at once. While
it runs: the combined bars and counts, each platform's split, and the time left. Under them,
which platforms it's running on, and a plain warning for one that isn't.
"""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QWidget,
)

from .base import PanelWidget, color, muted_label

#: The engine's limits when it doesn't say (castwright/castwright#443): Twitch's question and
#: option lengths, YouTube's option count, Twitch's duration range.
DEFAULT_LIMITS = {
    "question": 60,
    "option": 25,
    "min_options": 2,
    "max_options": 4,
    "min_duration_s": 15,
    "max_duration_s": 1800,
}
#: The timer's presets, in seconds; the last entry is "Custom".
DURATIONS = (30, 60, 120, 300)
CUSTOM = "Custom"

NO_ENGINE = "Not connected."
UNSUPPORTED = "This engine has no polls. Update it to run them from here."
UNAVAILABLE = "Polls aren't available on this engine."

NAMES = {"twitch": "Twitch", "youtube": "YouTube"}
#: What a platform that isn't in the poll says, by the engine's ``missing.code``.
WARNINGS = {
    "sign_in_again": "Twitch needs re-authorizing for polls: sign in to Twitch again.",
    "not_live": "YouTube isn't live: a poll goes in a live broadcast's chat.",
    "not_signed_in": "{name} isn't signed in.",
    "off": "Platforms are off on this engine.",
}


def limits(polls: dict[str, Any] | None) -> dict[str, int]:
    """The engine's limits, with defaults for whatever it leaves out."""
    got = (polls or {}).get("limits") or {}
    out = dict(DEFAULT_LIMITS)
    for k in out:
        if isinstance(got.get(k), int):
            out[k] = got[k]
    return out


def _count(p: dict[str, Any], i: int) -> int:
    """Platform part ``p``'s count for option ``i``."""
    c = p.get("counts") or []
    return c[i] if i < len(c) and isinstance(c[i], int) else 0


def duration_text(seconds: int) -> str:
    """``90`` → ``1:30``; ``45`` → ``0:45``."""
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def check(question: str, options: list[str], duration_s: int, lim: dict[str, int]) -> str | None:
    """Why the engine would refuse this poll, in plain words, or None when it fits. Counts
    characters after trimming, as the engine does; blank options are left out."""
    q = question.strip()
    opts = [o.strip() for o in options if o.strip()]
    if not q:
        return "Ask a question."
    if len(q) > lim["question"]:
        return f"The question is {len(q) - lim['question']} characters too long."
    if len(opts) < lim["min_options"]:
        return f"Give at least {lim['min_options']} options."
    if len(opts) > lim["max_options"]:
        return f"At most {lim['max_options']} options."
    for i, o in enumerate(opts):
        if len(o) > lim["option"]:
            return f"Option {i + 1} is {len(o) - lim['option']} characters too long."
    if not lim["min_duration_s"] <= duration_s <= lim["max_duration_s"]:
        return (
            f"A poll runs {duration_text(lim['min_duration_s'])} to "
            f"{duration_text(lim['max_duration_s'])}."
        )
    return None


def platform_lines(poll: dict[str, Any] | None) -> list[tuple[str, str]]:
    """``[(kind, text), ...]`` for each platform part: kind is ``ok``, ``note`` or ``warn``."""
    out = []
    n = len((poll or {}).get("options") or [])
    for p in (poll or {}).get("platforms") or []:
        if not isinstance(p, dict):
            continue
        name = NAMES.get(p.get("platform"), str(p.get("platform") or "?"))
        state = p.get("state")
        if state == "missing":
            m = p.get("missing") or {}
            text = WARNINGS.get(m.get("code"), "{name}: {message}")
            out.append(("warn", text.format(name=name, message=m.get("message") or "not running")))
        elif p.get("mode") == "chat":
            out.append(("note", f"{name} is using chat votes: viewers type 1-{n} in chat."))
        elif state == "closed":
            out.append(("ok", f"{name}: closed."))
        else:
            out.append(("ok", f"{name}: running."))
    return out


def result_text(poll: dict[str, Any] | None) -> str:
    """``DnB wins with 12 votes``, ``A tie: DnB and Dubstep, 4 each``, or ``No votes``."""
    if not poll or poll.get("state") != "ended":
        return ""
    res = poll.get("result") or {}
    winners = [i for i in res.get("winners") or [] if isinstance(i, int)]
    options = poll.get("options") or []
    counts = poll.get("counts") or []
    if not winners or not counts:
        return "No votes."
    names = [str(options[i]) for i in winners if i < len(options)]
    n = counts[winners[0]] if winners[0] < len(counts) else 0
    votes = "vote" if n == 1 else "votes"
    if len(names) > 1:
        return f"A tie: {' and '.join(names)}, {n:,} {votes} each."
    return f"{names[0]} wins with {n:,} {votes}."


class PollsPanel(PanelWidget):
    redraw_on = ("polls", "status")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("panel-polls-body")

        # ---- the form ----
        self.question = QLineEdit()
        self.question.setObjectName("poll-question")
        self.question.setPlaceholderText("Question")
        self.question.setAccessibleName("Poll question")
        self.question_count = muted_label()
        self.question_count.setWordWrap(False)
        self.options: list[QLineEdit] = []
        self.option_counts: list[QLabel] = []
        form = QGridLayout()
        form.setHorizontalSpacing(6)
        form.setVerticalSpacing(4)
        form.setColumnStretch(0, 1)
        form.addWidget(self.question, 0, 0)
        form.addWidget(self.question_count, 0, 1)
        for i in range(DEFAULT_LIMITS["max_options"]):
            e = QLineEdit()
            e.setObjectName(f"poll-option-{i}")
            e.setPlaceholderText(f"Option {i + 1}" + ("" if i < 2 else " (optional)"))
            e.setAccessibleName(f"Poll option {i + 1}" + ("" if i < 2 else ", optional"))
            c = muted_label()
            c.setWordWrap(False)
            form.addWidget(e, i + 1, 0)
            form.addWidget(c, i + 1, 1)
            e.textChanged.connect(self._form_changed)
            self.options.append(e)
            self.option_counts.append(c)
        self.question.textChanged.connect(self._form_changed)

        self.timer_pick = QComboBox()
        self.timer_pick.setObjectName("poll-timer")
        for s in DURATIONS:
            self.timer_pick.addItem(duration_text(s), s)
        self.timer_pick.addItem(CUSTOM, None)
        self.timer_pick.setCurrentIndex(1)
        self.custom = QSpinBox()
        self.custom.setObjectName("poll-custom-seconds")
        self.custom.setSuffix(" s")
        self.custom.setRange(DEFAULT_LIMITS["min_duration_s"], DEFAULT_LIMITS["max_duration_s"])
        self.custom.setValue(90)
        self.custom.hide()
        self.timer_pick.currentIndexChanged.connect(self._form_changed)
        self.custom.valueChanged.connect(self._form_changed)

        self.start = QPushButton("Start")
        self.start.setObjectName("poll-start")
        self.start.setToolTip("Start the poll on Twitch and YouTube")
        self.start.clicked.connect(self.start_poll)
        self.end = QPushButton("End now")
        self.end.setObjectName("poll-end")
        self.end.setToolTip("Close the poll on both platforms now")
        self.end.clicked.connect(self.end_poll)
        buttons = QHBoxLayout()
        buttons.addWidget(QLabel("Timer"))
        buttons.addWidget(self.timer_pick)
        buttons.addWidget(self.custom)
        buttons.addStretch(1)
        buttons.addWidget(self.start)
        buttons.addWidget(self.end)

        self.problem = muted_label()
        self.problem.setObjectName("poll-problem")
        self.error = QLabel()
        self.error.setObjectName("poll-error")
        self.error.setWordWrap(True)
        self.error.hide()
        self.heading = muted_label()
        self.heading.setObjectName("poll-heading")
        self.reauth = QLabel(WARNINGS["sign_in_again"])
        self.reauth.setObjectName("poll-reauth")
        self.reauth.setWordWrap(True)
        self.reauth.hide()

        # ---- the running poll ----
        self.live_host = QWidget()
        live = self.column(self.live_host, margins=0, spacing=4)
        head = QHBoxLayout()
        self.live_question = QLabel()
        self.live_question.setObjectName("poll-live-question")
        self.live_question.setWordWrap(True)
        self.time_left = QLabel()
        self.time_left.setObjectName("poll-time-left")
        head.addWidget(self.live_question, 1)
        head.addWidget(self.time_left)
        live.addLayout(head)
        self.bars_host = QWidget()
        self.bars = QGridLayout(self.bars_host)
        self.bars.setContentsMargins(0, 0, 0, 0)
        self.bars.setHorizontalSpacing(6)
        self.bars.setVerticalSpacing(2)
        self.bars.setColumnStretch(1, 1)
        live.addWidget(self.bars_host)
        self.result = QLabel()
        self.result.setObjectName("poll-result")
        self.result.setWordWrap(True)
        live.addWidget(self.result)
        self.platforms_host = QWidget()
        self.platforms_col = self.column(self.platforms_host, margins=0, spacing=2)
        live.addWidget(self.platforms_host)

        # ---- recent ----
        self.recent_heading = muted_label("Recent: tap one to run it again.")
        self.recent_host = QWidget()
        self.recent_col = self.column(self.recent_host, margins=0, spacing=2)

        inner = QWidget()
        col = self.column(inner, margins=0)
        col.addLayout(form)
        col.addLayout(buttons)
        col.addWidget(self.problem)
        col.addWidget(self.error)
        col.addWidget(self.reauth)
        col.addWidget(self.live_host)
        col.addWidget(self.recent_heading)
        col.addWidget(self.recent_host)
        col.addStretch(1)
        outer = self.column(self)
        outer.addWidget(self.heading)
        outer.addWidget(self.scrolled(inner), 1)

        #: The bar rows shown: (label, bar, count, split) per option, for tests.
        self.rows: list[tuple[QLabel, QProgressBar, QLabel, QLabel]] = []
        self.platform_labels: list[QLabel] = []
        self.recent_buttons: list[QPushButton] = []
        self._shown_poll: str | None = None
        self._shown_recent: list[str] = []
        self.busy = False
        self.clock = QTimer(self)
        self.clock.setInterval(500)
        self.clock.timeout.connect(self._tick)
        #: Seconds since the epoch, for the time left; tests replace it.
        self.now = time.time
        self.render("all")

    # ---- the form ----

    def spec(self) -> dict[str, Any]:
        """``polls.start``'s params from the form."""
        return {
            "question": self.question.text().strip(),
            "options": [e.text().strip() for e in self.options if e.text().strip()],
            "duration_s": self.duration(),
        }

    def duration(self) -> int:
        s = self.timer_pick.currentData()
        return int(s) if isinstance(s, int) else int(self.custom.value())

    def fill(self, poll: dict[str, Any]) -> None:
        """Puts a poll's question, options and timer in the form."""
        self.question.setText(str(poll.get("question") or ""))
        opts = [str(o) for o in poll.get("options") or []]
        for i, e in enumerate(self.options):
            e.setText(opts[i] if i < len(opts) else "")
        d = poll.get("duration_s")
        i = self.timer_pick.findData(d) if isinstance(d, int) else -1
        if i >= 0:
            self.timer_pick.setCurrentIndex(i)
        elif isinstance(d, int):
            self.timer_pick.setCurrentIndex(self.timer_pick.count() - 1)
            self.custom.setValue(d)

    def _form_changed(self, *_a: Any) -> None:
        self.custom.setVisible(self.timer_pick.currentData() is None)
        self._render_form()

    def _render_form(self) -> None:
        ps = self.state.get("polls")
        lim = limits(ps)
        danger = f"color: {color('danger').name()};"

        def count(label: QLabel, text: str, most: int) -> None:
            n = len(text.strip())
            label.setText(f"{n}/{most}")
            label.setStyleSheet(danger if n > most else "")

        count(self.question_count, self.question.text(), lim["question"])
        for e, c in zip(self.options, self.option_counts, strict=True):
            count(c, e.text(), lim["option"])
        self.custom.setRange(lim["min_duration_s"], lim["max_duration_s"])
        why = check(self.question.text(), [e.text() for e in self.options], self.duration(), lim)
        typed = bool(self.question.text().strip() or any(e.text().strip() for e in self.options))
        self.problem.setText(why or "")
        self.problem.setVisible(bool(why) and typed)
        self.start.setEnabled(self._can_start() and why is None)

    def _can_start(self) -> bool:
        e = self.engine
        ps = self.state.get("polls")
        if not (e and e.is_open and ps and ps.get("available")) or self.busy:
            return False
        poll = ps.get("poll")
        return not (poll and poll.get("state") == "open")

    # ---- the commands ----

    def start_poll(self, spec: dict[str, Any] | None = None) -> None:
        spec = spec if isinstance(spec, dict) else self.spec()
        e = self.engine
        if e is None or not self._can_start():
            return
        if check(
            spec["question"], spec["options"], spec["duration_s"], limits(self.state.get("polls"))
        ):
            return
        self.error.hide()
        self.busy = True
        self.render("polls")

        def done(_r: Any) -> None:
            self.busy = False
            self.render("polls")

        def failed(why: str) -> None:
            self.busy = False
            self._fail(f"Couldn't start the poll: {why}")
            self.render("polls")

        e.start_poll(spec, ok=done, err=failed)

    def end_poll(self) -> None:
        e = self.engine
        if e is None or not e.is_open:
            return
        self.error.hide()
        e.end_poll(err=lambda why: self._fail(f"Couldn't end the poll: {why}"))

    def _fail(self, text: str) -> None:
        self.error.setStyleSheet(f"color: {color('danger').name()};")
        self.error.setText(text)
        self.error.show()

    # ---- drawing ----

    def render(self, change: str = "all") -> None:
        e = self.engine
        up = bool(e and e.is_open)
        ps = self.state.get("polls")
        if change in ("all", "phase"):
            self.error.hide()
            self.busy = False
        if not up:
            heading = NO_ENGINE
        elif ps is None:
            heading = UNSUPPORTED
        elif not ps.get("available"):
            heading = UNAVAILABLE
        else:
            heading = ""
        self.heading.setText(heading)
        self.heading.setVisible(bool(heading))
        poll = (ps or {}).get("poll")
        is_open = bool(poll and poll.get("state") == "open")
        self.end.setEnabled(up and is_open)
        self.reauth.setVisible(up and ps is not None and self._twitch_needs_reauth())
        self._render_poll(poll if up else None)
        self._render_recent((ps or {}).get("recent") or [] if up else [])
        self._render_form()
        if is_open:
            if not self.clock.isActive():
                self.clock.start()
        else:
            self.clock.stop()
        self._tick()

    def _twitch_needs_reauth(self) -> bool:
        """Whether Twitch's sign-in predates polls, from ``status.platforms.twitch.polls``."""
        st = self.state.get("status")
        tw = ((st or {}).get("platforms") or {}).get("twitch") if isinstance(st, dict) else None
        return isinstance(tw, dict) and tw.get("polls") == "sign_in_again"

    def _render_poll(self, poll: dict[str, Any] | None) -> None:
        self.live_host.setVisible(poll is not None)
        if poll is None:
            self._shown_poll = None
            return
        options = [str(o) for o in poll.get("options") or []]
        if self._shown_poll != poll.get("id"):
            self._shown_poll = poll.get("id")
            while self.bars.count():
                item = self.bars.takeAt(0)
                if item.widget() is not None:
                    item.widget().deleteLater()
            self.rows = []
            for i, text in enumerate(options):
                label = QLabel(f"{i + 1}. {text}")
                bar = QProgressBar()
                bar.setObjectName(f"poll-bar-{i}")
                bar.setTextVisible(False)
                bar.setMaximumHeight(10)
                count = QLabel()
                count.setObjectName(f"poll-count-{i}")
                split = muted_label()
                split.setObjectName(f"poll-split-{i}")
                split.setWordWrap(False)
                self.bars.addWidget(label, 2 * i, 0)
                self.bars.addWidget(bar, 2 * i, 1)
                self.bars.addWidget(count, 2 * i, 2)
                self.bars.addWidget(split, 2 * i + 1, 1, 1, 2)
                self.rows.append((label, bar, count, split))
        self.live_question.setText(str(poll.get("question") or ""))
        counts = [c if isinstance(c, int) else 0 for c in poll.get("counts") or []]
        total = sum(counts)
        running = [
            p
            for p in poll.get("platforms") or []
            if isinstance(p, dict) and p.get("state") != "missing"
        ]
        winners = set((poll.get("result") or {}).get("winners") or [])
        ended = poll.get("state") == "ended"
        for i, (label, bar, count, split) in enumerate(self.rows):
            n = counts[i] if i < len(counts) else 0
            bar.setRange(0, max(total, 1))
            bar.setValue(n)
            pct = round(100 * n / total) if total else 0
            count.setText(f"{n:,} · {pct}%")
            font = label.font()
            font.setBold(ended and i in winners)
            label.setFont(font)
            split.setText(
                " · ".join(
                    f"{NAMES.get(p.get('platform'), p.get('platform'))} {_count(p, i):,}"
                    for p in running
                )
            )
            split.setVisible(len(running) > 1)
        self.result.setText(result_text(poll))
        self.result.setVisible(ended)
        self._render_platforms(platform_lines(poll))

    def _render_platforms(self, lines: list[tuple[str, str]]) -> None:
        while self.platforms_col.count():
            item = self.platforms_col.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.platform_labels = []
        for kind, text in lines:
            label = QLabel(text)
            label.setWordWrap(True)
            if kind == "warn":
                label.setStyleSheet(f"color: {color('danger').name()};")
            elif kind == "note":
                label.setProperty("cwRole", "muted")
            self.platforms_col.addWidget(label)
            self.platform_labels.append(label)

    def _render_recent(self, recent: list[dict[str, Any]]) -> None:
        ids = [str(p.get("id")) for p in recent]
        if ids != self._shown_recent:
            self._shown_recent = ids
            while self.recent_col.count():
                item = self.recent_col.takeAt(0)
                if item.widget() is not None:
                    item.widget().deleteLater()
            self.recent_buttons = []
            for p in recent:
                b = QPushButton(f"{p.get('question')} ({len(p.get('options') or [])} options)")
                b.setObjectName(f"poll-recent-{len(self.recent_buttons)}")
                b.setToolTip("Run this poll again now")
                spec = {
                    "question": str(p.get("question") or ""),
                    "options": [str(o) for o in p.get("options") or []],
                    "duration_s": p.get("duration_s")
                    if isinstance(p.get("duration_s"), int)
                    else 60,
                }
                b.clicked.connect(lambda _c=False, s=spec: self._rerun(s))
                self.recent_col.addWidget(b)
                self.recent_buttons.append(b)
        can = self._can_start()
        for b in self.recent_buttons:
            b.setEnabled(can)
        self.recent_heading.setVisible(bool(recent))
        self.recent_host.setVisible(bool(recent))

    def _rerun(self, spec: dict[str, Any]) -> None:
        self.fill(spec)
        self.start_poll(spec)

    def _tick(self) -> None:
        ps = self.state.get("polls") or {}
        poll = ps.get("poll")
        if not poll or poll.get("state") != "open":
            self.time_left.setText("Ended" if poll else "")
            return
        ends = poll.get("ends_ms")
        if isinstance(ends, int):
            self.time_left.setText(duration_text(round(ends / 1000 - self.now())))
