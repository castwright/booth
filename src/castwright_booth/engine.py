"""The booth's link to one engine: the API's WebSocket (``/ws``), its calls and events, and the
state they keep. It mirrors the Tauri desk's ``engine.ts``, so both read the engine the
same way.

Calls go over the socket as ``{"id", "method", "params"}`` and come back as ``{"id",
"result"}`` or ``{"id", "error"}``. Events come as ``{"event", "data"}``; ``hello`` carries the
whole picture when the socket opens. The per-profile layouts go over HTTP
(``GET``/``PUT /profiles/{profile}/layout``), with the token as a bearer header.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from PySide6.QtCore import QByteArray, QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from .connection import Connection

_log = logging.getLogger(__name__)

CALL_TIMEOUT_MS = 30_000
RETRY_MIN_MS = 1000
RETRY_MAX_MS = 8000

# What the connection is doing, for the status dot and the connect dialog.
CONNECTING = "connecting"
OPEN = "open"
RECONNECTING = "reconnecting"
UNAUTHORIZED = "unauthorized"

# What a token check (:meth:`Engine._check_token_http`) found, after a socket that never got in.
TOKEN_OK = "ok"  # the engine took the token: it was restarting, so try again
TOKEN_REFUSED = "refused"  # the engine said 401: the token is wrong
ENGINE_DOWN = "down"  # nothing answered

Ok = Callable[[Any], None]
Err = Callable[[str], None]
#: ``check(conn, done)`` asks the engine whether it takes ``conn``'s token and calls ``done``
#: with :data:`TOKEN_OK`, :data:`TOKEN_REFUSED` or :data:`ENGINE_DOWN`.
Check = Callable[[Connection, Callable[[str], None]], None]


def _make_socket(parent: QObject) -> Any:
    from PySide6.QtWebSockets import QWebSocket

    # Parented, so Qt owns it and deleteLater() is the only delete.
    return QWebSocket(parent=parent)


def empty_state() -> dict[str, Any]:
    return {
        "catalog": {"scenes": [], "units": []},
        "program": None,
        "live": None,
        "audio": None,
        "status": None,
        # The Stats dock's numbers (`stats.get`, then a `stats` event every second). None
        # until an engine that has them answers.
        "stats": None,
        # Each strip's peak (dBFS, None for silence) from the `audio.meters` push, by source id.
        "meters": {},
        # The rest of the mix from the same push (castwright/castwright#773): Program's
        # readings, the buses', monitor's and guest's peaks, `ducked_db` and `gate_open`. None
        # until a push carries `@mix`, so an older engine stays None and the mixer polls.
        "mix": None,
        "preflight": None,
        # The active profile's id, and the profiles the engine has ({id, name}).
        "profile": None,
        "profiles": [],
        # The chat stream (castwright/castwright#237): `messages`, oldest first and at most
        # CHAT_KEEP, kept in memory only. None until an engine that has one answers
        # `chat.get`. Chat text never goes to a log or to settings.
        "chat": None,
        # Who provides what (castwright/castwright#238): slot (`chat.twitch`) → a plugin id,
        # `engine` or `off`. None until an engine that has providers answers.
        "providers": None,
        # The engine's plugins by id: each `plugins.list` entry (state, reason, version,
        # licence, mode, permissions, granted, provides, base_url, …) plus `actions`, kept
        # up to date from `plugin.state`. None until an engine that has plugins answers.
        "plugins": None,
        # The extra API tokens ({id, scopes, created_ms}, no secrets) from the last `tokens`
        # event (castwright/castwright#309). None until one comes; the Tokens view asks itself.
        "tokens": None,
        # The profile whose stored layout last changed, from a `profile.layout` event.
        "layout_changed": None,
        # The active stream type's layout key: shown instead of the profile's while set.
        "stream_type_layout": None,
        "source_controls": None,
        # Stream events (Phase 2d): this stream's events, oldest first, and its totals.
        "stream": empty_stream(),
        # The alert queue (castwright/castwright#278): `paused`, `queued` and the alert on
        # screen (`current`, or None). The same for every client. None until an engine that
        # has one answers.
        "alerts": None,
        # Those counts by key (`viewers.twitch`: 123), from `data.watch`.
        "counts": {},
        # The active theme's id: the one overlays wear on stream. None until an engine that
        # has one answers.
        "active_theme": None,
        # Sign-ins from the booth (castwright/castwright#270), by platform. `sign_in` holds the
        # code a sign-in is waiting on (`user_code`, `verification_uri`, `expires_in`, plus
        # `deadline`: this booth's monotonic clock, in seconds, when the code runs out).
        # `sign_in_result` holds how the last one ended (`state`, `message`, `account`).
        "sign_in": {},
        "sign_in_result": {},
        # Goals (castwright/castwright#224): `goals.get`'s payload (`goals`, `presets`,
        # `rates`), from `hello` and every `goals` event. None for an engine without them.
        "goals": None,
        # End-of-stream credits (castwright/castwright#290): `credits` is what the overlay
        # will list ({session, live, groups}, or None before the first stream) and `cue` the
        # last `credits` event ({action, at_ms}, or None). The whole thing is None for an
        # engine without credits.
        "credits": None,
        # Polls (castwright/castwright#443): `polls.get`'s payload (`poll`, the open or last
        # one; `recent`, ended ones newest first; `limits`; `available`), from `hello` and
        # every `poll` event. None for an engine without polls.
        "polls": None,
        # "Will it live?" predictions (castwright/castwright#686): `predictions.get`'s payload
        # (`prediction`, the one going or None; `recent`, settled ones newest first; `limits`;
        # `available`), fetched on `hello` and kept up to date from every `prediction` event.
        # None for an engine without them; `predictions_why` then holds what it said.
        "predictions": None,
        "predictions_why": None,
        # The last stream marker this booth heard of (castwright/castwright#687), from a
        # `markers.add` reply or a `marker` event: {id, offset_ms, note?, twitch?, …}.
        "marker": None,
        # Treats waiting to be ordered (booth#93): `treats.queue.get`'s payload (`treats`,
        # `pools`, `thresholds`, `food_run_ms`, `now_ms`), from the connect and every
        # `treats.queue` event. None for an engine without the queue.
        "treats": None,
        # Radio outputs (castwright/castwright#857): each `[[radio]]`'s status from `GET
        # /radio`, kept up to date from every `radio` event. None until the engine answers;
        # an empty list for one with no radios, or too old to have them (a 404). Each status
        # gets `heard_at`: this booth's wall clock when it came, to count `uptime_s` on from.
        "radios": None,
        # Why `GET /radio` last failed, other than a 404 (None when it didn't).
        "radios_why": None,
        # Uploads of the local recording (castwright/castwright#858): `uploads.list`'s payload
        # (`jobs` newest first, `running`, `live`, `destinations`, `problems`) plus
        # `available`, kept up to date from every `upload` event. None until the engine
        # answers. An engine that can't upload (no uploader, or too old: "no method") gets
        # `available: False` and empty lists. A job that's uploading gets `progress_at` (this
        # booth's wall clock at its last progress) and `rate` (bytes a second, smoothed).
        "uploads": None,
        # Why `uploads.list` last failed, other than the engine not having uploads.
        "uploads_why": None,
        # Twitch ad breaks (castwright/castwright#870): `ads.get`'s payload (`live`,
        # `in_break`, `break_ends_at`, `next_break_at`, `snoozes_left`, `scopes_ok`, …), from
        # the connect and every `ads` event. None for an engine without them.
        "ads": None,
        # The End stream sequence (castwright/castwright#878): `end-stream.get`'s payload
        # (`configured`, `steps`, `run`), from `hello` or the connect, then every
        # `end_stream` event. None for an engine without it.
        "end_stream": None,
    }


def _chat_message(m: Any) -> bool:
    """Whether ``m`` is a ChatMessage the booth can show: ids, a user and a list of parts."""
    return (
        isinstance(m, dict)
        and isinstance(m.get("id"), str)
        and isinstance(m.get("platform"), str)
        and isinstance(m.get("user"), dict)
        and isinstance(m.get("parts"), list)
    )


def empty_stream() -> dict[str, Any]:
    """What the engine says about this stream's events: ``events`` oldest first, the
    ``session`` they belong to (None off air), its ``totals`` and both leaderboards."""
    return {"session": None, "totals": None, "leaderboard": [], "all_time": [], "events": []}


#: The most chat messages the booth keeps (the engine's ring holds 200; the booth keeps more
#: once they've arrived, so a busy chat can be scrolled back a little further).
CHAT_KEEP = 500
#: How many a (re)connect asks the engine for: its whole ring.
CHAT_BACKLOG = 200
#: Plugin states in which a plugin is connected and its actions answer.
PLUGIN_UP = ("running", "degraded")

#: Ended polls the booth keeps for re-running (the engine keeps as many).
POLLS_RECENT = 5
#: Settled predictions the booth keeps (the engine keeps as many).
PREDICTIONS_RECENT = 5

#: The most events a reconnect asks for to fill its gap (the engine's own cap).
GAP_LIMIT = 1000
#: The data-channel counts the booth follows: live viewers, subscribers and followers per
#: platform, as the engine's Twitch and YouTube clients set them.
COUNT_KEYS = ("viewers.*", "subs.*", "followers.*")


#: The key in `audio.meters` that carries the whole mix rather than one strip's peak.
METERS_MIX_KEY = "@mix"


def is_unknown_method(why: str) -> bool:
    """An engine that hasn't got the method: it says "no method" (older ones "unknown")."""
    return "no method" in why or "unknown method" in why


class RecordClock:
    """How long the running recording has gone, with its paused stretches left out — the
    way the engine's ``GetRecordStatus`` counts it (castwright/castwright#783).

    Engines from 0.1.123 send the time themselves (castwright/castwright#801):
    ``recording_ms`` recorded and ``recording_paused_ms`` paused in all, on ``/live``,
    ``live.get`` and the ``record`` event, both left out when nothing is recording. Each one
    that arrives resets the clock to the engine's count; between them it ticks on locally,
    and holds while paused.

    An older engine only says when the recording started and whether it's paused, so the
    booth times the pauses it sees itself. A pause that was already running when the booth
    connected counts from then: that clock can run ahead of the engine's by the part of the
    pause the booth missed, never behind it.
    """

    def __init__(self) -> None:
        self.since: float | None = None
        #: Seconds recorded and paused at :attr:`at`, and whether it was paused then.
        self.recorded_s = 0.0
        self.paused_s = 0.0
        self.at: float | None = None
        self.paused = False
        #: Whether the last count came from the engine rather than the booth's own timing.
        self.from_engine = False
        self._last: Any = None

    def take(self, live: Any, now: float) -> None:
        """Follows ``live`` (a ``/live`` payload) at wall-clock time ``now``."""
        if live is self._last and live is not None:
            # The same payload again: nothing new, and the engine's count in it is stale.
            return
        self._last = live
        live = live if isinstance(live, dict) else {}
        since = _number(live.get("recording_since_unix"))
        if since != self.since:
            # Another recording, or none: its time isn't this one's.
            self.since, self.at, self.from_engine = since, None, False
            self.recorded_s = self.paused_s = 0.0
        if since is None:
            self.paused = False
            return
        paused = live.get("recording_paused") is True
        recorded, paused_for = (
            _number(live.get("recording_ms")),
            _number(live.get("recording_paused_ms")),
        )
        if recorded is not None:
            self.recorded_s = max(0.0, recorded / 1000)
            self.paused_s = max(0.0, paused_for / 1000) if paused_for is not None else self.paused_s
            self.from_engine = True
        elif self.at is None:
            # First sight of it, timed by the booth: everything so far was recorded.
            self.recorded_s, self.paused_s = max(0.0, now - since), 0.0
        else:
            # Carried on from the last count, to now.
            self.recorded_s = self.elapsed(now) or 0.0
            self.paused_s = self.paused_for(now) or 0.0
        self.at, self.paused = now, paused

    def elapsed(self, now: float) -> float | None:
        """Seconds recorded at ``now``, frozen while paused; None when nothing is recording."""
        if self.since is None or self.at is None:
            return None
        return self.recorded_s + (0.0 if self.paused else max(0.0, now - self.at))

    def paused_for(self, now: float) -> float | None:
        """Seconds paused in all at ``now``, a running pause included; None when nothing is
        recording."""
        if self.since is None or self.at is None:
            return None
        return self.paused_s + (max(0.0, now - self.at) if self.paused else 0.0)


def _number(v: Any) -> float | None:
    """``v`` if it's a number (not a bool), else None."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class CallError(str):
    """What a call's ``err`` gets: the engine's message, with its HTTP-style ``code`` when it
    sent one (``503`` busy, ``403`` the overlay token, ``404`` nothing by that id)."""

    code: int | None

    def __new__(cls, message: object, code: int | None = None) -> CallError:
        out = super().__new__(cls, str(message))
        out.code = code
        return out


class _Pending:
    __slots__ = ("err", "ok", "timer")

    def __init__(self, ok: Ok | None, err: Err | None, timer: QTimer) -> None:
        self.ok, self.err, self.timer = ok, err, timer


class Engine(QObject):
    """One engine connection that keeps itself up.

    ``changed`` says what changed, so panels only redraw what they show: ``phase``, ``all``,
    ``program``, ``live``, ``preflight``, ``audio``, ``meters``, ``status``, ``profile``,
    ``layout``, ``edited``, ``themes``, ``stream`` (stream events, their ticks or a removal),
    ``totals`` (the stream's totals and leaderboards), ``counts`` (viewers, subscribers and
    followers), ``alerts`` (the alert queue), ``goals`` (the goals and their progress),
    ``polls`` (the poll and its counts), ``predictions`` (the prediction and its totals),
    ``marker`` (the last stream marker), ``ads`` (Twitch's ad breaks), ``radio`` (the radio
    outputs), ``uploads`` (the recording uploads and their progress), ``active_theme`` (the
    theme overlays wear on stream), ``tokens`` (the extra API tokens), ``chat`` (the chat
    stream came or went; its lines come on :attr:`chat`), ``providers`` (who provides what)
    or ``plugins`` (the plugins and their states).
    """

    changed = Signal(str)
    #: The chat stream, one step at a time, so the chat panel doesn't redraw every line for
    #: each new one: ``reset`` (None: the backlog replaced everything), ``message`` ({message,
    #: dropped}: one appended, ``dropped`` gone from the front for the cap), or ``removed``
    #: (None: deletes or a clear took some out). ``state["chat"]`` is already updated.
    chat = Signal(str, object)

    def __init__(
        self,
        conn: Connection,
        socket_factory: Callable[[QObject], Any] = _make_socket,
        check: Check | None = None,
        fresh_token: Callable[[], str | None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.conn = conn
        self.state = empty_state()
        self.phase = CONNECTING
        # Whether a `hello` has come: until then a None in `state` means "not heard yet",
        # not "the engine has none" (booth#129).
        self.heard = False
        #: The wall clock, in seconds: tests swap it to move time.
        self.now: Callable[[], float] = time.time
        #: The running recording's time, pauses left out (castwright/castwright#783).
        self.record_clock = RecordClock()
        #: The engine answered ``record.pause`` with "no method": no pausing on this one.
        self.record_pause_missing = False
        self._socket_factory = socket_factory
        self._check = check or self._check_token_http
        # For this machine's own engine: rereads its token file, so a token that changed on
        # disk is picked up without asking (castwright/booth#121).
        self._fresh_token = fresh_token
        self._ws: Any = None
        self._opened = False
        self._next_id = 1
        self._pending: dict[int, _Pending] = {}
        self._retry_ms = RETRY_MIN_MS
        self._stopped = True
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.timeout.connect(self._connect)
        self._net = QNetworkAccessManager(self)

    # ---- lifecycle ----

    @property
    def is_open(self) -> bool:
        return self.phase == OPEN

    @property
    def retry_ms(self) -> int:
        """How long the next reconnect waits."""
        return self._retry_ms

    def start(self) -> None:
        if not self._stopped:
            return
        self._stopped = False
        self._connect()

    def stop(self) -> None:
        self._stopped = True
        self._retry.stop()
        ws, self._ws = self._ws, None
        if ws is not None:
            ws.close()
            if hasattr(ws, "deleteLater"):
                ws.deleteLater()
        self._fail_pending("disconnected")

    def _set_phase(self, phase: str) -> None:
        if self.phase == phase:
            return
        self.phase = phase
        self.changed.emit("phase")

    def _connect(self) -> None:
        if self._stopped:
            return
        ws = self._socket_factory(self)
        self._ws = ws
        self._opened = False
        ws.connected.connect(lambda: self._on_open(ws))
        ws.textMessageReceived.connect(lambda text: self._on_text(ws, text))
        ws.disconnected.connect(lambda: self._on_closed(ws))
        if hasattr(ws, "errorOccurred"):
            ws.errorOccurred.connect(lambda *_: self._on_closed(ws))
        ws.open(QUrl(self.conn.ws_url()))

    def _on_open(self, ws: Any) -> None:
        if ws is not self._ws:
            return
        self._opened = True
        self._retry_ms = RETRY_MIN_MS
        self._set_phase(OPEN)

    def _on_text(self, ws: Any, text: str) -> None:
        if ws is not self._ws:
            return
        try:
            message = json.loads(text)
        except ValueError:
            return  # not JSON: ignore it rather than drop the connection
        if isinstance(message, dict):
            self.on_message(message)

    def _on_closed(self, ws: Any) -> None:
        if ws is not self._ws:
            return  # replaced, stopped, or already handled (error, then disconnected)
        self._ws = None
        opened = self._opened
        if hasattr(ws, "deleteLater"):
            ws.deleteLater()
        self._fail_pending("connection lost")
        if self._stopped:
            return
        if opened:
            self._schedule_retry()
            return

        # Never got in. Ask the engine whether it takes the token before deciding anything:
        # a socket that fails while the engine is still coming back from a restart, with the
        # engine up a moment later, looks the same from here as a wrong token
        # (castwright/booth#121). Only a 401 means the token; don't hammer it then, ask.
        conn = self.conn

        def checked(found: str) -> None:
            if self._stopped or self._ws is not None or self._retry.isActive():
                return
            if self.conn is not conn:
                return  # the connection changed while the check was out
            if found == TOKEN_REFUSED:
                fresh = self._fresh_token() if self._fresh_token else None
                if fresh and fresh != conn.token:
                    _log.info("the engine's token file changed: reconnecting with it")
                    self.conn = Connection(url=conn.url, token=fresh)
                    self._retry_ms = RETRY_MIN_MS
                    self._set_phase(RECONNECTING)
                    self._connect()
                    return
                self._set_phase(UNAUTHORIZED)
            else:
                self._schedule_retry()

        self._check(conn, checked)

    def _schedule_retry(self) -> None:
        self._set_phase(RECONNECTING)
        self._retry.start(self._retry_ms)
        self._retry_ms = min(self._retry_ms * 2, RETRY_MAX_MS)

    def _check_token_http(self, conn: Connection, done: Callable[[str], None]) -> None:
        """Whether the engine takes ``conn``'s token: ``GET /status`` with it as a bearer
        header. A 401 is a wrong token; any other answer means the token got past the
        engine's check (it was restarting, or busy); no answer means it's down."""
        req = QNetworkRequest(QUrl(conn.http_url("/status")))
        req.setRawHeader(b"Authorization", f"Bearer {conn.token}".encode())
        req.setTransferTimeout(3000)
        reply = self._net.get(req)

        def finished() -> None:
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            reply.deleteLater()
            if status is None:
                done(ENGINE_DOWN)
            elif int(status) == 401:
                done(TOKEN_REFUSED)
            else:
                done(TOKEN_OK)

        reply.finished.connect(finished)

    # ---- calls ----

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        ok: Ok | None = None,
        err: Err | None = None,
    ) -> None:
        """Calls ``method``; ``ok`` gets the result, ``err`` the engine's message."""
        ws = self._ws
        if ws is None or not self.is_open:
            if err:
                QTimer.singleShot(0, self, lambda: err("not connected"))
            return
        call_id = self._next_id
        self._next_id += 1
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: self._time_out(call_id))
        timer.start(CALL_TIMEOUT_MS)
        self._pending[call_id] = _Pending(ok, err, timer)
        ws.sendTextMessage(json.dumps({"id": call_id, "method": method, "params": params or {}}))

    def _time_out(self, call_id: int) -> None:
        p = self._pending.pop(call_id, None)
        if p and p.err:
            p.err("no answer from the engine")

    def _fail_pending(self, why: str) -> None:
        pending, self._pending = self._pending, {}
        for p in pending.values():
            p.timer.stop()
            p.timer.deleteLater()
            if p.err:
                p.err(why)

    # ---- HTTP ----

    def http(
        self,
        verb: str,
        path: str,
        body: Any = None,
        ok: Ok | None = None,
        err: Err | None = None,
        bearer: str | None = None,
    ) -> None:
        """One HTTP call to the engine with the token, JSON in and out. ``bearer`` sends another
        token instead (the overlay picker checks the overlay token with it). ``err`` gets a
        :class:`CallError` whose ``code`` is the HTTP status, when the engine answered."""
        req = QNetworkRequest(QUrl(self.conn.http_url(path)))
        token = self.conn.token if bearer is None else bearer
        req.setRawHeader(b"Authorization", f"Bearer {token}".encode())
        req.setTransferTimeout(CALL_TIMEOUT_MS)
        data = QByteArray()
        if body is not None:
            req.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
            data = QByteArray(json.dumps(body).encode())
        reply = self._net.sendCustomRequest(req, verb.encode(), data)

        def finished() -> None:
            raw = bytes(reply.readAll().data())
            failed = reply.error() != QNetworkReply.NetworkError.NoError
            text = reply.errorString()
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            reply.deleteLater()
            try:
                value = json.loads(raw) if raw else None
            except ValueError:
                value = None
            if failed:
                message = value.get("error") if isinstance(value, dict) else None
                if isinstance(message, dict):
                    message = message.get("message")
                if err:
                    err(CallError(message or text, status if isinstance(status, int) else None))
            elif ok:
                ok(value)

        reply.finished.connect(finished)

    def get_bytes(
        self,
        path: str,
        ok: Callable[[bytes], None],
        err: Err | None = None,
        token: bool = True,
        limit: int | None = None,
    ) -> None:
        """A GET whose answer isn't JSON (a theme package, a font), as bytes. ``token=False``
        sends none, for the engine's open routes. More than ``limit`` bytes is an error."""
        req = QNetworkRequest(QUrl(self.conn.http_url(path)))
        if token:
            req.setRawHeader(b"Authorization", f"Bearer {self.conn.token}".encode())
        req.setTransferTimeout(CALL_TIMEOUT_MS)
        reply = self._net.get(req)

        def finished() -> None:
            data = bytes(reply.readAll().data())
            failed = reply.error() != QNetworkReply.NetworkError.NoError
            why = reply.errorString()
            reply.deleteLater()
            if failed:
                if err:
                    err(why)
            elif limit is not None and len(data) > limit:
                if err:
                    err(f"it's bigger than {limit // (1024 * 1024)} MiB")
            else:
                ok(data)

        reply.finished.connect(finished)

    def get_layout(self, profile: str, ok: Ok, err: Err) -> None:
        """The layout JSON stored for ``profile`` (None when there's none)."""
        self.http(
            "GET",
            f"/profiles/{quote(profile, safe='')}/layout",
            ok=lambda r: ok(r.get("layout") if isinstance(r, dict) else None),
            err=err,
        )

    def put_layout(self, profile: str, layout: Any, ok: Ok | None, err: Err | None) -> None:
        """Stores ``layout`` for ``profile``. The route takes the bare layout, not a wrapper."""
        self.http("PUT", f"/profiles/{quote(profile, safe='')}/layout", layout, ok, err)

    # ---- events ----

    def layout_key(self) -> str | None:
        """The layout the booth should show instead of the profile's: the stream type's."""
        return self.state["stream_type_layout"]

    def on_message(self, m: dict[str, Any]) -> None:
        """Applies a reply or an event. Public for tests."""
        call_id = m.get("id")
        if call_id is not None:
            p = self._pending.pop(call_id, None)
            if p is None:
                return
            p.timer.stop()
            p.timer.deleteLater()
            if m.get("error") is not None:
                e = m["error"]
                if p.err:
                    if isinstance(e, dict):
                        code = e.get("code")
                        code = code if isinstance(code, int) else None
                        p.err(CallError(e.get("message", e), code))
                    else:
                        p.err(CallError(e))
            elif p.ok:
                p.ok(m.get("result"))
            return

        s, d, event = self.state, m.get("data"), m.get("event")
        if not isinstance(d, dict):
            d = {}
        if event == "hello":
            self.heard = True
            s["catalog"] = d.get("catalog") or s["catalog"]
            s["program"] = d.get("program")
            # Another engine may be older: it has to answer `record.pause` again.
            self.record_pause_missing = False
            self.take_live(d.get("live"), emit=False)
            s["audio"] = d.get("audio")
            # Another engine may be older: it has to show `@mix` again.
            s["mix"] = None
            s["status"] = d.get("status")
            # The engine's own word on what's waiting, whatever this booth saw before.
            s["sign_in"] = {}
            self._take_status_sign_ins(s["status"], whole=True)
            self._take_profiles(d.get("profiles"))
            st = d.get("stream_type")
            s["stream_type_layout"] = st.get("layout") if isinstance(st, dict) else None
            self._take_stream_hello(d.get("stream_events"))
            se = d.get("stream_events")
            self._take_alerts(se.get("alerts") if isinstance(se, dict) else None, emit=False)
            self._take_goals(d.get("goals"), emit=False)
            self._take_polls(d.get("polls"), emit=False)
            # Predictions are in `hello` since castwright/castwright#777. An older engine
            # leaves the key out, so ask. `null` means they aren't set up: ask then too, so
            # the panel can say why in the engine's words.
            s["predictions"] = None
            s["predictions_why"] = None
            hp = d.get("predictions")
            if isinstance(hp, dict) and "limits" in hp:
                self._take_predictions(hp, emit=False)
            else:
                self.fetch_predictions()
            self.state["credits"] = None
            self._take_credits(se, emit=False)
            # This connection hears about the counts from now on; the reply has them as now.
            self.call("data.watch", {"keys": list(COUNT_KEYS)}, ok=self._take_counts)
            # Older engines have no stats: they answer with an error, and `stats` stays None.
            self.call("stats.get", ok=self._take_stats)
            # Older engines have no active theme either.
            self.call("themes.active", ok=self._take_active_theme)
            # Nor chat, providers or plugins (Phase 2e).
            self._fetch_chat()
            self.call("providers.get", ok=self._take_providers)
            self.call("plugins.list", ok=self._take_plugins)
            self.fetch_treats()
            # Another engine may have other radios, or none: ask again.
            s["radios"] = None
            s["radios_why"] = None
            self.fetch_radios()
            # Nor are uploads, and another engine may have other ones.
            s["uploads"] = None
            s["uploads_why"] = None
            self.fetch_uploads()
            # Not in `hello`: ask. An engine from before ad breaks says "no method".
            self.state["ads"] = None
            self.fetch_ads()
            # In the admin `hello` since castwright/castwright#882; an older engine leaves it
            # out, so ask, and it says "no method".
            self.state["end_stream"] = None
            hs = d.get("end_stream")
            if isinstance(hs, dict) and isinstance(hs.get("configured"), bool):
                self._take_end_stream(hs, emit=False)
            else:
                self.fetch_end_stream()
            self.changed.emit("all")
        elif event == "program.scene":
            if s["program"] is not None:
                s["program"]["scene"] = d.get("scene")
            self.changed.emit("program")
        elif event == "live":
            self.take_live(d)
        elif event == "record":
            # Recording started, stopped, paused or resumed — from here, a deck key, the
            # obs-websocket or another client. It carries the whole of `/live`, plus `state`.
            self.take_live({k: v for k, v in d.items() if k != "state"})
        elif event == "preflight":
            s["preflight"] = d
            self.changed.emit("preflight")
        elif event == "audio.strip":
            for strip in (s["audio"] or {}).get("strips", []):
                if strip.get("source") == d.get("source"):
                    strip.update(d)
                    # One that carries `input` is the whole strip, and the engine leaves
                    # `lost` out once the mic's back (castwright/castwright#611).
                    if "input" in d and "lost" not in d:
                        strip.pop("lost", None)
                    # Same for `muted_talking` (castwright/castwright#874), but a strip that
                    # isn't an input has no `input`: every whole strip carries its mute,
                    # volume and sends. And unmuted is never talking into a muted mic.
                    whole = all(k in d for k in ("mute", "volume", "sends"))
                    if "muted_talking" not in d and (whole or d.get("mute") is False):
                        strip.pop("muted_talking", None)
            self.changed.emit("audio")
        elif event in ("audio.monitor", "audio.guest", "audio.program"):
            # The headphones, the guest send or Program's master section changed.
            if s["audio"] is not None:
                s["audio"][event.removeprefix("audio.")] = d
                self.changed.emit("audio")
        elif event == "audio.bus":
            # A `[[bus]]`'s level or mute changed, from this booth or another client.
            for bus in (s["audio"] or {}).get("buses") or []:
                if isinstance(bus, dict) and bus.get("id") == d.get("id"):
                    bus.update(d)
                    self.changed.emit("audio")
                    break
        elif event == "audio.meters":
            # `@mix` is a reserved id, never a strip: it's kept apart so nothing reads it as one.
            mix = d.pop(METERS_MIX_KEY, None)
            s["meters"] = d
            if isinstance(mix, dict):
                s["mix"] = mix
            self.changed.emit("meters")
        elif event == "status":
            s["status"] = d
            self._take_status_sign_ins(d)
            self.changed.emit("status")
        elif event == "accounts":
            self._take_sign_in(d)
        elif event == "stats":
            self._take_stats(d)
        elif event == "profile.switched":
            self._take_profiles(d)
            self.changed.emit("profile")
            # The new profile has its own scenes; the event only names the one on air.
            self.call("program.get", ok=self._take_program)
        elif event == "stream-type":
            layout = d.get("layout")
            if layout != s["stream_type_layout"]:
                s["stream_type_layout"] = layout
                self.changed.emit("profile")
        elif event == "themes.changed":
            self.changed.emit("themes")
        elif event == "themes.active":
            self._take_active_theme(d)
        elif event == "profile.layout":
            s["layout_changed"] = d.get("profile")
            self.changed.emit("layout")
        elif event == "scene.edited":
            self.changed.emit("edited")
            self.call("program.get", ok=self._take_program)
            self.call("catalog.get", ok=self._take_catalog)
            # An edit can add or remove an audio source, and with it a mixer strip.
            self.call("audio.get", ok=self._take_audio)
        elif event == "source.controls":
            # Someone set a camera's controls (castwright#439).
            s["source_controls"] = d
            self.changed.emit("controls")
        elif event == "import.obs.applied":
            # An OBS collection came in (booth#58); its scene.edited refreshes the scenes.
            s["obs_import"] = d
            self.changed.emit("imported")
        elif event == "stream.event":
            if self._add_stream_events([d]):
                self.changed.emit("stream")
        elif event == "stream.ack":
            for ev in s["stream"]["events"]:
                if ev.get("id") == d.get("id"):
                    ev["ack"] = bool(d.get("ack"))
                    self.changed.emit("stream")
                    break
        elif event == "stream.removed":
            if self._remove_stream_events(d):
                self.changed.emit("stream")
        elif event == "stream.linked":
            if self._link_recipients(d):
                self.changed.emit("stream")
        elif event == "stream.alerts":
            self._take_alerts(d)
        elif event == "data.changed":
            key = d.get("key")
            if isinstance(key, str) and key.split(".")[0] + ".*" in COUNT_KEYS:
                s["counts"][key] = d.get("value")
                self.changed.emit("counts")
        elif event == "goals":
            self._take_goals(d)
        elif event == "poll":
            self._take_poll(d.get("poll"))
        elif event == "prediction":
            self._take_prediction(d.get("prediction"))
        elif event == "marker":
            self._take_marker(d.get("marker"))
        elif event == "treats.queue":
            self._take_treats(d)
        elif event == "radio":
            self._take_radio(d)
        elif event == "upload":
            self._take_upload_event(d)
        elif event == "ads":
            self._take_ads(d)
        elif event == "end_stream":
            self._take_end_stream(d)
        elif event == "stream.totals":
            if self._take_totals(d):
                # Whatever of the new stream came before this, in case it came first.
                self._fetch_events()
                self.changed.emit("stream")
            self.changed.emit("totals")
            self._take_credits(d)
        elif event == "tokens":
            # An extra token was made, replaced or revoked: the list as it is now, no secrets.
            tokens = d.get("tokens")
            s["tokens"] = tokens if isinstance(tokens, list) else []
            self.changed.emit("tokens")
        elif event in ("chat.message", "chat.delete", "chat.delete-user", "chat.clear"):
            self._take_chat_event(event, d)
        elif event == "providers":
            self._take_providers(d)
        elif event == "plugin.state":
            self._take_plugin_state(d)
        elif event == "credits":
            c = s["credits"]
            if c is not None and d.get("action") in ("roll", "stop"):
                c["cue"] = {"action": d["action"], "at_ms": d.get("at_ms")}
                self.changed.emit("credits")

    # ---- chat (castwright/castwright#237) ----
    #
    # Nothing here logs: chat text and names are viewers' words, and stay in memory.

    def _fetch_chat(self) -> None:
        def took(result: Any) -> None:
            messages = result.get("messages") if isinstance(result, dict) else None
            if not isinstance(messages, list):
                return
            kept = [m for m in messages if _chat_message(m)][-CHAT_KEEP:]
            self.state["chat"] = {"messages": kept}
            self.chat.emit("reset", None)
            self.changed.emit("chat")

        def failed(_why: str) -> None:
            # An engine without a chat stream (or a token without chat:read).
            if self.state["chat"] is not None:
                self.state["chat"] = None
                self.chat.emit("reset", None)
                self.changed.emit("chat")

        self.call("chat.get", {"limit": CHAT_BACKLOG}, ok=took, err=failed)

    def _take_chat_event(self, event: str, d: dict[str, Any]) -> None:
        chat = self.state["chat"]
        if chat is None:
            return  # the backlog hasn't come yet; it will include this
        messages: list[dict[str, Any]] = chat["messages"]
        if event == "chat.message":
            if not _chat_message(d):
                return
            messages.append(d)
            dropped = max(0, len(messages) - CHAT_KEEP)
            del messages[:dropped]
            self.chat.emit("message", {"message": d, "dropped": dropped})
            return
        platform = d.get("platform")
        if event == "chat.delete":
            gone = lambda m: m.get("platform") == platform and m.get("id") == d.get("id")  # noqa: E731
        elif event == "chat.delete-user":
            user = d.get("user")
            uid = user.get("id") if isinstance(user, dict) else None
            if uid is None:
                return
            gone = lambda m: m.get("platform") == platform and m["user"].get("id") == uid  # noqa: E731
        else:  # chat.clear: one platform's, or every platform's without one
            gone = lambda m: platform is None or m.get("platform") == platform  # noqa: E731
        kept = [m for m in messages if not gone(m)]
        if len(kept) != len(messages):
            chat["messages"] = kept
            self.chat.emit("removed", None)

    def chat_provider(self, platform: str) -> str | None:
        """The plugin that provides ``platform``'s chat, or None (``off``, or not known)."""
        p = self.state["providers"]
        v = p.get(f"chat.{platform}") if isinstance(p, dict) else None
        return v if isinstance(v, str) and v not in ("off", "engine", "") else None

    def _take_providers(self, result: Any) -> None:
        if not isinstance(result, dict):
            return
        slots = {k: v for k, v in result.items() if isinstance(k, str) and isinstance(v, str)}
        if slots != self.state["providers"]:
            self.state["providers"] = slots
            self.changed.emit("providers")

    @staticmethod
    def _plugin_entry(p: dict[str, Any]) -> dict[str, Any]:
        """One ``plugins.list`` entry as the booth keeps it: everything the engine sent (no
        entry ever holds a secret), with ``name`` and ``actions`` always there."""
        provides = p.get("provides")
        actions = provides.get("actions") if isinstance(provides, dict) else None
        out = dict(p)
        out["name"] = p.get("name") if isinstance(p.get("name"), str) else p["id"]
        out["actions"] = [a for a in actions or [] if isinstance(a, dict) and "id" in a]
        return out

    def _take_plugins(self, result: Any) -> None:
        plugins = result.get("plugins") if isinstance(result, dict) else None
        if not isinstance(plugins, list):
            return
        out: dict[str, dict[str, Any]] = {}
        for p in plugins:
            if isinstance(p, dict) and isinstance(p.get("id"), str):
                out[p["id"]] = self._plugin_entry(p)
        self.state["plugins"] = out
        self.changed.emit("plugins")

    def take_plugins(self, result: Any) -> None:
        """The whole list, as ``plugins.list`` and ``plugins.rescan`` answer with it."""
        self._take_plugins(result)

    def take_plugin(self, entry: Any) -> None:
        """One plugin's entry, as ``plugins.enable`` and the other ``plugins.*`` calls answer
        with it."""
        plugins = self.state["plugins"]
        if plugins is None or not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            return
        plugins[entry["id"]] = self._plugin_entry(entry)
        self.changed.emit("plugins")

    def take_providers(self, result: Any) -> None:
        """Every provider slot, as ``providers.set`` answers with them."""
        self._take_providers(result)

    def _take_plugin_state(self, d: dict[str, Any]) -> None:
        plugins = self.state["plugins"]
        pid = d.get("id")
        if plugins is None or not isinstance(pid, str):
            return
        p = plugins.setdefault(pid, {"id": pid, "name": pid, "actions": []})
        p["state"], p["reason"] = d.get("state"), d.get("reason")
        if isinstance(d.get("since"), str):
            p["since"] = d["since"]
        if p["state"] not in PLUGIN_UP:
            # What it offers is what it offered this run: nothing, once it's down.
            p["actions"] = []
            p["provides"] = {}
            p.pop("base_url", None)
        self.changed.emit("plugins")
        # The rest of its entry may have changed too: what it offers now it's up, the
        # permissions a new version asks for when it needs approval. State changes are rare.
        self.call("plugins.list", ok=self._take_plugins)

    def send_chat(
        self,
        plugin: str,
        params: dict[str, Any],
        ok: Ok | None = None,
        err: Err | None = None,
    ) -> None:
        """Calls ``plugin``'s ``chat.send`` with ``params`` through ``plugins.invoke``.
        There's no local echo: the message shows when the provider publishes it back."""

        self.invoke_action(plugin, "chat.send", params, ok=ok, err=err)

    def clear_chat(
        self,
        plugin: str,
        params: dict[str, Any],
        ok: Ok | None = None,
        err: Err | None = None,
    ) -> None:
        """Calls ``plugin``'s ``chat.clear`` with ``params`` through ``plugins.invoke``: it
        clears the overlay, the dock and the engine's chat stream. Nothing is deleted on the
        platforms; the lines here go when the engine sends ``chat.clear``."""
        self.invoke_action(plugin, "chat.clear", params, ok=ok, err=err)

    def invoke_action(
        self,
        plugin: str,
        action: str,
        params: dict[str, Any],
        ok: Ok | None = None,
        err: Err | None = None,
    ) -> None:
        """Calls ``plugin``'s ``action`` through ``plugins.invoke``; ``ok`` gets its result."""

        def done(r: Any) -> None:
            if ok:
                ok(r.get("result") if isinstance(r, dict) else r)

        self.call(
            "plugins.invoke",
            {"plugin": plugin, "action": action, "params": params},
            ok=done,
            err=err,
        )

    # ---- credits (castwright/castwright#290) ----

    def _take_credits(self, d: Any, emit: bool = True) -> None:
        """The credits from ``hello``'s stream events or a ``stream.totals`` event. An engine
        that has credits always sends the key, null before the first stream."""
        if not isinstance(d, dict) or "credits" not in d:
            return
        c = d["credits"] if isinstance(d["credits"], dict) else None
        cur = self.state["credits"]
        if cur is None:
            self.state["credits"] = {"credits": c, "cue": None}
        elif cur["credits"] != c:
            cur["credits"] = c
        else:
            return
        if emit:
            self.changed.emit("credits")

    def roll_credits(self, action: str = "roll", err: Err | None = None) -> None:
        """Cues every credits page: ``roll`` starts them from the top and ``stop`` hides them.
        The engine changes nothing else; its ``credits`` event says what was sent."""
        self.call("credits.roll", {"action": action}, err=err)

    # ---- polls (castwright/castwright#443) ----

    def _take_polls(self, d: Any, emit: bool = True) -> None:
        """``polls.get``'s payload, whole. Anything that isn't one leaves an engine without
        polls (None)."""
        if isinstance(d, dict) and "limits" in d:
            poll = d.get("poll")
            self.state["polls"] = {
                "poll": poll if isinstance(poll, dict) and "id" in poll else None,
                "recent": [p for p in d.get("recent") or [] if isinstance(p, dict) and "id" in p],
                "limits": d["limits"] if isinstance(d["limits"], dict) else {},
                "available": d.get("available", True) is not False,
            }
        else:
            self.state["polls"] = None
        if emit:
            self.changed.emit("polls")

    def _take_poll(self, poll: Any) -> None:
        """The poll from a ``poll`` event or a ``polls.start``/``polls.end`` reply. An ended
        one joins the recent list at the front, once, and the list keeps the last few."""
        ps = self.state["polls"]
        if ps is None or not isinstance(poll, dict) or "id" not in poll:
            return
        ps["poll"] = poll
        if poll.get("state") == "ended":
            recent = [p for p in ps["recent"] if p.get("id") != poll["id"]]
            ps["recent"] = [poll, *recent][:POLLS_RECENT]
        self.changed.emit("polls")

    def start_poll(
        self, spec: dict[str, Any], ok: Ok | None = None, err: Err | None = None
    ) -> None:
        """``polls.start`` {question, options, duration_s}: on Twitch and YouTube at once. The
        engine refuses a second one while one is open (409), and when neither platform could
        open it (502, saying why for each)."""

        def done(r: Any) -> None:
            if isinstance(r, dict):
                self._take_poll(r.get("poll"))
            if ok:
                ok(r)

        self.call("polls.start", spec, ok=done, err=err)

    def end_poll(self, ok: Ok | None = None, err: Err | None = None) -> None:
        """``polls.end``: closes the open poll on both platforms now."""

        def done(r: Any) -> None:
            if isinstance(r, dict):
                self._take_poll(r.get("poll"))
            if ok:
                ok(r)

        self.call("polls.end", {}, ok=done, err=err)

    # ---- predictions (castwright/castwright#686) ----

    def fetch_predictions(self) -> None:
        """``predictions.get``. An engine without them, or without viewer points set up,
        answers with an error: ``predictions`` stays None and ``predictions_why`` says why."""

        def failed(why: str) -> None:
            self.state["predictions"] = None
            self.state["predictions_why"] = str(why)
            self.changed.emit("predictions")

        self.call("predictions.get", ok=self._take_predictions, err=failed)

    def _take_predictions(self, d: Any, emit: bool = True) -> None:
        """``predictions.get``'s payload, whole (from the reply or ``hello``)."""
        if isinstance(d, dict) and "limits" in d:
            p = d.get("prediction")
            self.state["predictions"] = {
                "prediction": p if isinstance(p, dict) and "id" in p else None,
                "recent": [r for r in d.get("recent") or [] if isinstance(r, dict) and "id" in r],
                "limits": d["limits"] if isinstance(d["limits"], dict) else {},
                "available": d.get("available", True) is not False,
            }
            self.state["predictions_why"] = None
        else:
            self.state["predictions"] = None
        if emit:
            self.changed.emit("predictions")

    def _take_prediction(self, p: Any) -> None:
        """The prediction from a ``prediction`` event or a ``predictions.*`` reply. A settled
        one (resolved or cancelled) stops being the one going and joins ``recent``, as the
        engine does."""
        ps = self.state["predictions"]
        if ps is None or not isinstance(p, dict) or "id" not in p:
            return
        if p.get("state") in ("resolved", "cancelled"):
            ps["prediction"] = None
            recent = [r for r in ps["recent"] if r.get("id") != p["id"]]
            ps["recent"] = [p, *recent][:PREDICTIONS_RECENT]
        else:
            ps["prediction"] = p
        self.changed.emit("predictions")

    def _prediction_call(
        self, method: str, params: dict[str, Any], ok: Ok | None, err: Err | None
    ) -> None:
        def done(r: Any) -> None:
            if isinstance(r, dict):
                self._take_prediction(r.get("prediction"))
            if ok:
                ok(r)

        self.call(method, params, ok=done, err=err)

    def open_prediction(
        self, question: str | None = None, ok: Ok | None = None, err: Err | None = None
    ) -> None:
        """``predictions.open {question?}``: on the job on the bench now, if any. Without a
        question, the engine asks its configured one (``[bench.prediction] question``). 409
        while one is going or with points off."""
        params = {"question": question} if question else {}
        self._prediction_call("predictions.open", params, ok, err)

    def close_prediction(self, ok: Ok | None = None, err: Err | None = None) -> None:
        """``predictions.close``: no more bets."""
        self._prediction_call("predictions.close", {}, ok, err)

    def resolve_prediction(
        self, outcome: str, ok: Ok | None = None, err: Err | None = None
    ) -> None:
        """``predictions.resolve {outcome}``: ``yes`` or ``no``; pays out."""
        self._prediction_call("predictions.resolve", {"outcome": outcome}, ok, err)

    def cancel_prediction(self, ok: Ok | None = None, err: Err | None = None) -> None:
        """``predictions.cancel``: refunds every stake."""
        self._prediction_call("predictions.cancel", {}, ok, err)

    # ---- radio outputs (castwright/castwright#857) ----
    #
    # Over HTTP: the engine has no socket methods for them. Its `radio` event carries one
    # output's whole status on every change of state, listeners or Now Playing.

    def fetch_radios(self) -> None:
        """``GET /radio``: every radio output's status. A 404 is an engine with none (or one
        from before them): ``radios`` becomes an empty list. Anything else leaves what's
        there and says why in ``radios_why``."""

        def took(r: Any) -> None:
            radios = r.get("radios") if isinstance(r, dict) else None
            now = self.now()
            self.state["radios"] = [
                {**x, "heard_at": now} for x in radios or [] if isinstance(x, dict) and "id" in x
            ]
            self.state["radios_why"] = None
            self.changed.emit("radio")

        def failed(why: str) -> None:
            if getattr(why, "code", None) == 404 or str(why).lower() == "not found":
                self.state["radios"] = []
                self.state["radios_why"] = None
            else:
                self.state["radios_why"] = str(why)
            self.changed.emit("radio")

        self.http("GET", "/radio", ok=took, err=failed)

    def _take_radio(self, status: Any) -> None:
        """One output's status, from a ``radio`` event or a route's reply: it replaces the one
        with its id, or joins the list."""
        if not isinstance(status, dict) or "id" not in status:
            return
        status = {**status, "heard_at": self.now()}
        radios = self.state["radios"] or []
        for i, r in enumerate(radios):
            if r.get("id") == status["id"]:
                radios[i] = {**r, **status}
                break
        else:
            radios.append(status)
        self.state["radios"] = radios
        self.changed.emit("radio")

    def _radio_call(
        self, verb: str, radio_id: str, what: str, body: Any, ok: Ok | None, err: Err | None
    ) -> None:
        def done(r: Any) -> None:
            self._take_radio(r)
            if ok:
                ok(r)

        self.http(verb, f"/radio/{quote(radio_id, safe='')}/{what}", body, ok=done, err=err)

    def start_radio(self, radio_id: str, ok: Ok | None = None, err: Err | None = None) -> None:
        """``POST /radio/{id}/start``: answers at once; connecting happens on the engine's own
        thread and comes back in ``radio`` events. Needs no video stream."""
        self._radio_call("POST", radio_id, "start", None, ok, err)

    def stop_radio(self, radio_id: str, ok: Ok | None = None, err: Err | None = None) -> None:
        """``POST /radio/{id}/stop``."""
        self._radio_call("POST", radio_id, "stop", None, ok, err)

    def radio_now_playing(
        self, radio_id: str, song: str, ok: Ok | None = None, err: Err | None = None
    ) -> None:
        """``POST /radio/{id}/metadata {"song"}``: answers once the server took it, 409 when it
        refused (or isn't there to ask)."""
        self._radio_call("POST", radio_id, "metadata", {"song": song}, ok, err)

    # ---- uploads (castwright/castwright#858) ----
    #
    # Over the socket. The `upload` event carries a whole job when one is made or changes
    # state, and `{id, progress}` at most once a second while one uploads.

    def _no_uploads(self, why: Any) -> bool:
        """Whether ``why`` says this engine can't upload: too old ("no method"), or built or
        run without an uploader (404 "no uploads")."""
        return is_unknown_method(str(why)) or getattr(why, "code", None) == 404

    def fetch_uploads(self) -> None:
        """``uploads.list``: the jobs and the configured destinations."""

        def took(r: Any) -> None:
            if not isinstance(r, dict):
                r = {}
            old = {j.get("id"): j for j in (self.state["uploads"] or {}).get("jobs", [])}
            jobs = []
            for j in r.get("jobs") or []:
                if isinstance(j, dict) and "id" in j:
                    was = old.get(j["id"], {})
                    jobs.append({**j, **{k: was[k] for k in ("progress_at", "rate") if k in was}})
            self.state["uploads"] = {
                "available": True,
                "jobs": jobs,
                "running": r.get("running"),
                "live": bool(r.get("live")),
                "destinations": [
                    d for d in r.get("destinations") or [] if isinstance(d, dict) and "id" in d
                ],
                "problems": [str(p) for p in r.get("problems") or []],
            }
            self.state["uploads_why"] = None
            self.changed.emit("uploads")

        def failed(why: Any) -> None:
            if self._no_uploads(why):
                self.state["uploads"] = {
                    "available": False,
                    "jobs": [],
                    "running": None,
                    "live": False,
                    "destinations": [],
                    "problems": [],
                }
                self.state["uploads_why"] = None
            else:
                self.state["uploads_why"] = str(why)
            self.changed.emit("uploads")

        self.call("uploads.list", ok=took, err=failed)

    def _take_upload_job(self, job: Any) -> None:
        """One whole job, from an event or a reply: it replaces the one with its id (keeping
        this booth's speed reading), or goes on top as the newest."""
        if not isinstance(job, dict) or "id" not in job:
            return
        up = self.state["uploads"]
        if up is None or not up.get("available"):
            # An event before the list came: the list will have it.
            return
        jobs = up["jobs"]
        for i, j in enumerate(jobs):
            if j.get("id") == job["id"]:
                keep = {k: j[k] for k in ("progress_at", "rate") if k in j}
                if job.get("state") != "uploading":
                    keep = {}
                jobs[i] = {**job, **keep}
                break
        else:
            jobs.insert(0, dict(job))
        if job.get("state") in ("preparing", "uploading"):
            up["running"] = job["id"]
        elif up.get("running") == job["id"]:
            up["running"] = None
        self.changed.emit("uploads")

    def _take_upload_progress(self, job_id: Any, progress: Any) -> None:
        if not isinstance(progress, dict):
            return
        sent, total = progress.get("sent"), progress.get("total")
        if not isinstance(sent, int) or not isinstance(total, int):
            return
        for j in (self.state["uploads"] or {}).get("jobs", []):
            if j.get("id") != job_id:
                continue
            now = self.now()
            then = j.get("progress_at")
            before = (j.get("progress") or {}).get("sent")
            if isinstance(then, (int, float)) and isinstance(before, int) and now > then:
                if sent >= before:
                    seen = (sent - before) / (now - then)
                    rate = j.get("rate")
                    j["rate"] = seen if rate is None else rate * 0.5 + seen * 0.5
                else:
                    # It started over (a site that can't resume): read the speed afresh.
                    j.pop("rate", None)
            j["progress"] = {"sent": sent, "total": total}
            j["progress_at"] = now
            self.changed.emit("uploads")
            return

    def _take_upload_event(self, d: Any) -> None:
        if not isinstance(d, dict):
            return
        if "job" in d:
            self._take_upload_job(d["job"])
        elif "progress" in d:
            self._take_upload_progress(d.get("id"), d["progress"])
        elif "removed" in d:
            self._drop_upload_job(d["removed"])

    def _drop_upload_job(self, job_id: Any) -> None:
        """A job ``uploads.queue`` replaced (castwright/castwright#884): its row goes."""
        up = self.state["uploads"]
        if up is None or not up.get("available"):
            return
        jobs = up["jobs"]
        kept = [j for j in jobs if j.get("id") != job_id]
        if len(kept) == len(jobs):
            return
        up["jobs"] = kept
        if up.get("running") == job_id:
            up["running"] = None
        self.changed.emit("uploads")

    def _upload_call(
        self, method: str, params: dict[str, Any], ok: Ok | None, err: Err | None
    ) -> None:
        def done(r: Any) -> None:
            if isinstance(r, dict):
                self._take_upload_job(r.get("job"))
            if ok:
                ok(r)

        self.call(method, params, ok=done, err=err)

    def retry_upload(self, job_id: int, ok: Ok | None = None, err: Err | None = None) -> None:
        """``uploads.retry``: a failed or cancelled job goes back in line. 409 for one that's
        done."""
        self._upload_call("uploads.retry", {"id": job_id}, ok, err)

    def cancel_upload(self, job_id: int, ok: Ok | None = None, err: Err | None = None) -> None:
        """``uploads.cancel``: a queued job is cancelled at once; a running one stops and comes
        back cancelled in an ``upload`` event. 409 for one that has ended."""
        self._upload_call("uploads.cancel", {"id": job_id}, ok, err)

    def queue_upload(
        self,
        stream: int | None = None,
        destination: str | None = None,
        ok: Ok | None = None,
        err: Err | None = None,
    ) -> None:
        """``uploads.queue``: an ended stream (the newest without ``stream``) to every enabled
        destination, or the one named. Answers ``{queued, skipped}``; the new jobs come in
        ``upload`` events."""
        params: dict[str, Any] = {}
        if stream is not None:
            params["stream"] = stream
        if destination is not None:
            params["destination"] = destination
        self.call("uploads.queue", params, ok=ok, err=err)

    def list_recaps(self, ok: Ok, err: Err | None = None) -> None:
        """``recaps.list``: the streams with a saved recap, newest first (the live one on top,
        marked ``live``). For picking a stream to upload; not kept in the state."""
        self.call("recaps.list", ok=ok, err=err)

    # ---- stream markers (castwright/castwright#687) ----

    def _take_marker(self, m: Any) -> None:
        if isinstance(m, dict) and "id" in m:
            self.state["marker"] = m
            self.changed.emit("marker")

    def add_marker(
        self, note: str | None = None, ok: Ok | None = None, err: Err | None = None
    ) -> None:
        """``markers.add {note?}``: marks this moment of the stream, and asks Twitch for its
        own marker. It answers once Twitch has; 409 off air, 400 for a note over 140
        characters."""

        def done(r: Any) -> None:
            if isinstance(r, dict):
                self._take_marker(r.get("marker"))
            if ok:
                ok(r)

        self.call("markers.add", {"note": note} if note else {}, ok=done, err=err)

    # ---- YouTube's waiting screen (castwright/castwright#512) ----

    def retry_youtube(self, ok: Ok | None = None, err: Err | None = None) -> None:
        """``live.youtube-retry``: tries again now to put each YouTube broadcast on air. The
        reply says what it did per destination (``{"youtube": [{output, result}]}``), or
        ``{"restarted": true}`` when it started over from finding the broadcasts. Then asks
        for ``/live`` again, so the rows move without waiting for the next poll."""

        def done(r: Any) -> None:
            self.refresh_live()
            if ok:
                ok(r)

        self.call("live.youtube-retry", {}, ok=done, err=err)

    # ---- Twitch ad breaks (castwright/castwright#870) ----

    def _take_ads(self, d: Any) -> None:
        """The ad state, whole. Anything that isn't one leaves an engine without them (None)."""
        good = isinstance(d, dict) and isinstance(d.get("live"), bool)
        self.state["ads"] = d if good else None
        self.changed.emit("ads")

    def fetch_ads(self) -> None:
        """``ads.get``. An older engine answers "no method" (``GET /ads`` 404s): ``ads`` stays
        None."""
        self.call("ads.get", ok=self._take_ads, err=lambda _w: self._take_ads(None))

    def snooze_ad(self, ok: Ok | None = None, err: Err | None = None) -> None:
        """``ads.snooze``: pushes Twitch's next break back. It answers with the state after the
        snooze; 409 when it's refused (off air, nothing scheduled, no snoozes left, a sign-in
        without ``channel:manage:ads``), 404 without a Twitch sign-in."""

        def done(r: Any) -> None:
            if isinstance(r, dict):
                self._take_ads(r)
            if ok:
                ok(r)

        self.call("ads.snooze", {}, ok=done, err=err)

    # ---- End stream (castwright/castwright#878) ----

    def _take_end_stream(self, d: Any, emit: bool = True) -> None:
        """The End stream state, whole. Anything that isn't one leaves an engine without it."""
        good = isinstance(d, dict) and isinstance(d.get("configured"), bool)
        self.state["end_stream"] = d if good else None
        if emit:
            self.changed.emit("end_stream")

    def fetch_end_stream(self) -> None:
        """``end-stream.get``. An older engine answers "no method": ``end_stream`` stays None."""
        self.call(
            "end-stream.get", ok=self._take_end_stream, err=lambda _w: self._take_end_stream(None)
        )

    def end_stream_configured(self) -> bool:
        """Whether End stream runs a configured sequence here, rather than just stopping."""
        es = self.state["end_stream"]
        return isinstance(es, dict) and es.get("configured") is True

    def end_stream_run(self) -> dict[str, Any] | None:
        """The sequence's last run, running or over; None when there's been none."""
        es = self.state["end_stream"]
        run = es.get("run") if isinstance(es, dict) else None
        return run if isinstance(run, dict) else None

    def end_stream_running(self) -> bool:
        run = self.end_stream_run()
        return run is not None and run.get("state") == "running"

    def end_stream(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        ok: Ok | None = None,
        err: Err | None = None,
    ) -> None:
        """``end-stream.<action>``: ``start``, ``skip``, ``cancel``, ``raid {target}`` or
        ``raid-skip``. Each answers with the whole state; 409 when it doesn't fit (one running
        already, nothing to end, a step mid-call, not asking for a raid target), 400 for a
        raid target that isn't a Twitch login."""

        def done(r: Any) -> None:
            if isinstance(r, dict):
                self._take_end_stream(r)
            if ok:
                ok(r)

        self.call(f"end-stream.{action}", params or {}, ok=done, err=err)

    # ---- treats (booth#93) ----

    def _take_treats(self, d: Any) -> None:
        """The queue, whole. Anything else leaves an engine without one (None)."""
        good = isinstance(d, dict) and all(isinstance(d.get(k), list) for k in ("treats", "pools"))
        self.state["treats"] = d if good else None
        self.changed.emit("treats")

    def fetch_treats(self) -> None:
        self.call("treats.queue.get", ok=self._take_treats, err=lambda _w: self._take_treats(None))

    def change_treats(
        self,
        what: str,
        params: dict[str, Any],
        ok: Callable[[], None] | None = None,
        err: Err | None = None,
    ) -> None:
        """``treats.queue.<what>``. Every one answers with the queue as it is after it."""

        def done(r: Any) -> None:
            self._take_treats(r)
            if ok:
                ok()

        self.call(f"treats.queue.{what}", params, ok=done, err=err)

    # ---- goals (castwright/castwright#224) ----

    def _take_goals(self, d: Any, emit: bool = True) -> None:
        """``goals.get``'s payload, whole. Anything that isn't one leaves an engine without
        goals (None)."""
        if isinstance(d, dict) and isinstance(d.get("goals"), list):
            self.state["goals"] = {
                "goals": [g for g in d["goals"] if isinstance(g, dict) and "id" in g],
                "presets": [p for p in d.get("presets") or [] if isinstance(p, dict)],
                "rates": d.get("rates") if isinstance(d.get("rates"), dict) else {},
            }
        else:
            self.state["goals"] = None
        if emit:
            self.changed.emit("goals")

    def _take_goal(self, g: Any) -> None:
        """One goal from a ``goals.set`` reply, in case its ``goals`` event is slow."""
        gs = self.state["goals"]
        if gs is None or not isinstance(g, dict) or "id" not in g:
            return
        for i, old in enumerate(gs["goals"]):
            if old.get("id") == g["id"]:
                gs["goals"][i] = g
                break
        else:
            gs["goals"].append(g)
        self.changed.emit("goals")

    def set_goal(self, spec: dict[str, Any], ok: Ok | None = None, err: Err | None = None) -> None:
        """``goals.set``: a new goal without ``id``, else that goal replaced. ``ok`` gets the
        goal as the engine keeps it."""

        def done(r: Any) -> None:
            g = r.get("goal") if isinstance(r, dict) else None
            self._take_goal(g)
            if ok:
                ok(g)

        self.call("goals.set", spec, ok=done, err=err)

    def reset_goal(self, goal_id: str, ok: Ok | None = None, err: Err | None = None) -> None:
        """``goals.reset``: back to zero, counting from now. The ``goals`` event redraws."""
        self.call("goals.reset", {"id": goal_id}, ok=ok, err=err)

    def delete_goal(self, goal_id: str, ok: Ok | None = None, err: Err | None = None) -> None:
        def done(r: Any) -> None:
            gs = self.state["goals"]
            if gs is not None:
                before = len(gs["goals"])
                gs["goals"] = [g for g in gs["goals"] if g.get("id") != goal_id]
                if len(gs["goals"]) != before:
                    self.changed.emit("goals")
            if ok:
                ok(r)

        self.call("goals.delete", {"id": goal_id}, ok=done, err=err)

    # ---- sign-in (castwright/castwright#270) ----

    def sign_in(self, platform: str, err: Err | None = None) -> None:
        """Starts a sign-in on the engine. The code comes back in the reply and, for every
        booth, as an ``accounts`` event; both land in ``state["sign_in"]``. The engine keeps
        the token; the booth never sees one."""
        self.call(
            "accounts.sign-in",
            {"platform": platform},
            ok=lambda r: self._take_sign_in(r if isinstance(r, dict) else {}, platform),
            err=err,
        )

    def cancel_sign_in(self, platform: str, err: Err | None = None) -> None:
        """Cancels a waiting sign-in. The ``accounts`` event (``cancelled``) closes the code
        screen on every booth; a reply saying nothing was waiting closes it here."""

        def ok(r: Any) -> None:
            nothing = isinstance(r, dict) and r.get("cancelled") is False
            if nothing and self.state["sign_in"].pop(platform, None) is not None:
                self.changed.emit("accounts")

        self.call("accounts.cancel", {"platform": platform}, ok=ok, err=err)

    @staticmethod
    def _waiting(d: dict[str, Any]) -> dict[str, Any] | None:
        code, uri = d.get("user_code"), d.get("verification_uri")
        if not isinstance(code, str) or not isinstance(uri, str):
            return None
        left = d.get("expires_in")
        left = left if isinstance(left, int | float) and left >= 0 else 0
        return {
            "user_code": code,
            "verification_uri": uri,
            "expires_in": left,
            "deadline": time.monotonic() + left,
            "message": d.get("message") or "",
        }

    def _take_sign_in(self, d: dict[str, Any], platform: str | None = None) -> None:
        """An ``accounts`` event, or the reply to ``accounts.sign-in``."""
        platform = d.get("platform") if isinstance(d.get("platform"), str) else platform
        if not platform:
            return
        s = self.state
        if d.get("state") == "waiting":
            w = self._waiting(d)
            if w is None:
                return
            old = s["sign_in"].get(platform)
            if old and old["user_code"] == w["user_code"]:
                # The same code again (a second booth asked): its clock hasn't restarted.
                w["deadline"] = min(old["deadline"], w["deadline"])
            s["sign_in"][platform] = w
            s["sign_in_result"].pop(platform, None)
        else:
            s["sign_in"].pop(platform, None)
            s["sign_in_result"][platform] = {
                "state": str(d.get("state") or "error"),
                "message": d.get("message") or "",
                "account": d.get("account"),
            }
        self.changed.emit("accounts")

    def _take_status_sign_ins(self, status: Any, whole: bool = False) -> None:
        """A waiting code from ``status.platforms.<p>.sign_in``, for a booth that connected
        mid-sign-in. Only the ``accounts`` events (and ``hello``, ``whole``) close one: a
        ``status`` sent just before the code went out mustn't."""
        platforms = status.get("platforms") if isinstance(status, dict) else None
        if not isinstance(platforms, dict):
            return
        for platform, p in platforms.items():
            waiting = p.get("sign_in") if isinstance(p, dict) else None
            if isinstance(waiting, dict) and (whole or platform not in self.state["sign_in"]):
                w = self._waiting(waiting)
                if w is not None:
                    self.state["sign_in"][platform] = w
                    if not whole:
                        self.changed.emit("accounts")

    def _take_active_theme(self, result: Any) -> None:
        tid = result.get("id") if isinstance(result, dict) else None
        if isinstance(tid, str) and tid != self.state["active_theme"]:
            self.state["active_theme"] = tid
            self.changed.emit("active_theme")

    def _take_stats(self, result: Any) -> None:
        if isinstance(result, dict):
            self.state["stats"] = result
            self.changed.emit("stats")

    def refresh_live(self) -> None:
        """Asks for ``/live`` again. The ``live`` event only comes when going live changes,
        but what rides along with it (the YouTube readers and their quota) moves on its own."""

        def took(result: Any) -> None:
            if isinstance(result, dict):
                self.take_live(result)

        self.call("live.get", ok=took)

    # ---- recording (castwright/castwright#783) ----

    def take_live(self, live: Any, emit: bool = True) -> None:
        """Keeps ``/live`` as the engine sent it (``live.get``, ``live.set``, the ``live``
        and ``record`` events) and the recording clock in step with it."""
        self.state["live"] = live if isinstance(live, dict) else None
        self.record_clock.take(self.state["live"], self.now())
        if emit:
            self.changed.emit("live")

    @property
    def record_pause_supported(self) -> bool:
        """Whether this engine pauses recordings: its ``/live`` says ``recording_paused``,
        and it hasn't answered ``record.pause`` with "no method"."""
        live = self.state["live"]
        return (
            not self.record_pause_missing and isinstance(live, dict) and "recording_paused" in live
        )

    @property
    def recording(self) -> bool:
        live = self.state["live"]
        return isinstance(live, dict) and bool(live.get("recording"))

    @property
    def recording_paused(self) -> bool:
        live = self.state["live"]
        return self.recording and live.get("recording_paused") is True

    def recording_elapsed(self, now: float | None = None) -> float | None:
        """Seconds recorded, paused time left out; None when nothing is recording."""
        self.record_clock.take(self.state["live"], self.now())
        return self.record_clock.elapsed(self.now() if now is None else now)

    def pause_recording(self, paused: bool, ok: Ok | None = None, err: Err | None = None) -> None:
        """``record.pause`` or ``record.resume``. The reply is ``/live`` plus ``changed``
        (false when it was that way already); 409 with nothing recording. The ``record`` event
        that follows a change says the same, so taking both changes nothing twice. An engine
        without the methods says "no method": the control goes for good on this engine."""

        def done(r: Any) -> None:
            if isinstance(r, dict):
                self.take_live({k: v for k, v in r.items() if k != "changed"})
            if ok:
                ok(r)

        def failed(why: str) -> None:
            if is_unknown_method(why):
                self.record_pause_missing = True
                self.changed.emit("live")
            if err:
                err(why)

        self.call("record.pause" if paused else "record.resume", {}, ok=done, err=failed)

    def reset_stats(self, err: Err | None = None) -> None:
        """Zeroes this session's stats counters on the engine (for every booth)."""
        self.call("stats.reset", ok=self._take_stats, err=err)

    # ---- stream events ----

    def _take_counts(self, result: Any) -> None:
        values = result.get("values") if isinstance(result, dict) else None
        if not isinstance(values, dict):
            return
        self.state["counts"] = {k: v.get("value") for k, v in values.items() if isinstance(v, dict)}
        self.changed.emit("counts")

    def _add_stream_events(self, events: Any, whole: bool = False) -> bool:
        """Adds the events the list doesn't have yet, keeping it in id order, and replaces the
        ones it has with the engine's copy (a tick may have changed, or a moderator taken the
        message). With ``whole``, ``events`` is everything the engine has from its first id to
        its last (a ``hello`` or a fresh read), so an event in that range it no longer serves
        was removed while this booth wasn't listening, and goes. True if anything was taken."""
        if not isinstance(events, list):
            return False
        events = [e for e in events if isinstance(e, dict) and isinstance(e.get("id"), int)]
        st = self.state["stream"]
        took = added = False
        if whole and events:
            ids = {e["id"] for e in events}
            lo, hi = min(ids), max(ids)
            kept = [e for e in st["events"] if e["id"] in ids or not lo <= e["id"] <= hi]
            took = len(kept) != len(st["events"])
            st["events"] = kept
        mine = st["events"]
        by_id = {e.get("id"): e for e in mine}
        for e in events:
            took = True
            have = by_id.get(e["id"])
            if have is not None:
                have.clear()
                have.update(e)
            else:
                by_id[e["id"]] = e
                mine.append(e)
                added = True
        if added:
            mine.sort(key=lambda e: e["id"])
        return took

    def _remove_stream_events(self, d: Any) -> bool:
        """A moderator's removal (``stream.removed``): the ``hidden`` events leave the list,
        and the ``messages`` events lose their text but stay, the way a fresh read shows them
        (``message_removed``). True if anything here changed."""
        if not isinstance(d, dict):
            return False
        hidden = {i for i in d.get("hidden") or [] if isinstance(i, int)}
        stripped = {i for i in d.get("messages") or [] if isinstance(i, int)}
        st = self.state["stream"]
        before = len(st["events"])
        st["events"] = [e for e in st["events"] if e.get("id") not in hidden]
        changed = len(st["events"]) != before
        for e in st["events"]:
            if e.get("id") in stripped and not e.get("message_removed"):
                e.pop("message", None)
                e["message_removed"] = True
                changed = True
        return changed

    def _link_recipients(self, d: Any) -> bool:
        """``stream.linked``: gift recipients that came before their gift now name it
        (``gift_of``), the way their own events would have. True if any here changed."""
        if not isinstance(d, dict) or not isinstance(d.get("gift"), int):
            return False
        ids = {i for i in d.get("recipients") or [] if isinstance(i, int)}
        changed = False
        for e in self.state["stream"]["events"]:
            if e.get("id") in ids and e.get("gift_of") != d["gift"]:
                e["gift_of"] = d["gift"]
                changed = True
        return changed

    # ---- the alert queue (castwright/castwright#278) ----

    def _take_alerts(self, d: Any, emit: bool = True) -> None:
        """The queue's state, from ``hello``, a ``stream.alerts`` event or a reply."""
        self.state["alerts"] = d if isinstance(d, dict) else None
        if emit:
            self.changed.emit("alerts")

    def alerts(self, pause: bool | None = None, skip: bool = False, err: Err | None = None) -> None:
        """Holds or lets go of the alert queue, or ends the alert on screen, for every
        client. The reply is the new state; the event that follows says the same."""
        params: dict[str, Any] = {}
        if pause is not None:
            params["pause"] = pause
        if skip:
            params["skip"] = True
        self.call("stream-events.alerts", params, ok=self._take_alerts, err=err)

    def replay_alert(self, event_id: int, err: Err | None = None) -> None:
        """Plays a hit list event's alert again. The engine never records or counts it."""
        self.call("stream-events.replay", {"id": event_id}, ok=self._take_alerts, err=err)

    def _take_totals(self, d: dict[str, Any]) -> bool:
        """The totals and leaderboards. True when a new stream started: its hit list starts
        empty. One that ends keeps its list, so there's still time to thank people."""
        st = self.state["stream"]
        session = d.get("session")
        new = session is not None and session != st["session"]
        if new:
            st["events"] = []
        st["session"] = session
        st["totals"] = d.get("totals")
        st["leaderboard"] = d.get("leaderboard") or []
        st["all_time"] = d.get("all_time") or []
        return new

    def _take_stream_hello(self, snap: Any) -> None:
        """``hello``'s stream events. On a reconnect to the same stream the list keeps what
        it has, and a fresh ``stream-events.get`` fills the gap the hello's last 50 may not
        cover and drops what a moderator removed meanwhile."""
        if not isinstance(snap, dict):
            self.state["stream"] = empty_stream()
            return
        st = self.state["stream"]
        same = snap.get("session") == st["session"]
        last = max((e["id"] for e in st["events"]), default=None)
        if not same:
            st["events"] = []
        self._take_totals(snap)
        live = snap.get("session") is not None
        self._add_stream_events(snap.get("events"), whole=live)
        if same and last is not None and live:
            self._fetch_events()

    def _fetch_events(self) -> None:
        """The engine's newest events, up to :data:`GAP_LIMIT`, as a fresh read."""
        session = self.state["stream"]["session"]

        def ok(result: Any) -> None:
            st = self.state["stream"]
            if not isinstance(result, dict) or session != result.get("session"):
                return
            if session == st["session"] and self._add_stream_events(
                result.get("events"), whole=True
            ):
                self.changed.emit("stream")

        self.call("stream-events.get", {"limit": GAP_LIMIT}, ok=ok)

    def ack_stream_event(self, event_id: int, ack: bool, err: Err | None = None) -> None:
        """Ticks an event off the hit list (or back on), here at once and then everywhere
        through the engine. A test event off air isn't kept by the engine, so its tick stays
        here only; any other refusal puts the tick back."""
        ev = next((e for e in self.state["stream"]["events"] if e.get("id") == event_id), None)
        if ev is None:
            return
        before = bool(ev.get("ack"))
        ev["ack"] = ack
        self.changed.emit("stream")

        def failed(why: str) -> None:
            if ev.get("test") and self.state["stream"]["session"] is None:
                return
            ev["ack"] = before
            self.changed.emit("stream")
            if err:
                err(why)

        self.call("stream-events.ack", {"id": event_id, "ack": ack}, err=failed)

    def _take_audio(self, audio: Any) -> None:
        if isinstance(audio, dict) and isinstance(audio.get("strips"), list):
            self.state["audio"] = audio
            self.changed.emit("audio")

    def refresh_audio(self, done: Callable[[], None] | None = None) -> None:
        """Reads the mixer again (``audio.get``). On an engine from before the ``@mix`` meter
        push, the buses' meters and how far each strip is ducked come only from there. ``done``
        runs once it's answered or failed."""

        def ok(audio: Any) -> None:
            self._take_audio(audio)
            if done:
                done()

        self.call("audio.get", ok=ok, err=lambda _why: done() if done else None)

    def _take_profiles(self, p: Any) -> None:
        if not isinstance(p, dict):
            self.state["profile"] = None
            return
        self.state["profile"] = p.get("active")
        if isinstance(p.get("profiles"), list):
            self.state["profiles"] = [
                {"id": x.get("id"), "name": x.get("name") or x.get("id")}
                for x in p["profiles"]
                if isinstance(x, dict) and x.get("id")
            ]

    def _take_program(self, program: Any) -> None:
        if program:
            self.state["program"] = program
            self.changed.emit("program")

    def _take_catalog(self, catalog: Any) -> None:
        if catalog:
            self.state["catalog"] = catalog
            self.changed.emit("program")

    # ---- names ----

    def unit_name(self, unit_id: str) -> str:
        for u in self.state["catalog"].get("units", []):
            if u.get("id") == unit_id:
                return u.get("name") or unit_id
        return unit_id

    def scene_name(self, scene_id: str) -> str:
        for sc in self.state["catalog"].get("scenes", []):
            if sc.get("id") == scene_id:
                return sc.get("name") or scene_id
        return scene_id
