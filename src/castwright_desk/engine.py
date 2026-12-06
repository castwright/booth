"""The desk's link to one engine: the API's WebSocket (``/ws``), its calls and events, and the
state they keep. It mirrors the Tauri desk's ``engine.ts``, so both desks read the engine the
same way.

Calls go over the socket as ``{"id", "method", "params"}`` and come back as ``{"id",
"result"}`` or ``{"id", "error"}``. Events come as ``{"event", "data"}``; ``hello`` carries the
whole picture when the socket opens. The per-profile layouts go over HTTP
(``GET``/``PUT /profiles/{profile}/layout``), with the token as a bearer header.
"""

from __future__ import annotations

import json
import logging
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

Ok = Callable[[Any], None]
Err = Callable[[str], None]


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
        "meters": {},
        "preflight": None,
        # The active profile's id, and the profiles the engine has ({id, name}).
        "profile": None,
        "profiles": [],
        # The profile whose stored layout last changed, from a `profile.layout` event.
        "layout_changed": None,
        # The active stream type's layout key: shown instead of the profile's while set.
        "stream_type_layout": None,
    }


class _Pending:
    __slots__ = ("err", "ok", "timer")

    def __init__(self, ok: Ok | None, err: Err | None, timer: QTimer) -> None:
        self.ok, self.err, self.timer = ok, err, timer


class Engine(QObject):
    """One engine connection that keeps itself up.

    ``changed`` says what changed, so panels only redraw what they show: ``phase``, ``all``,
    ``program``, ``live``, ``preflight``, ``audio``, ``meters``, ``status``, ``profile``,
    ``layout``, ``edited`` or ``themes``.
    """

    changed = Signal(str)

    def __init__(
        self,
        conn: Connection,
        socket_factory: Callable[[QObject], Any] = _make_socket,
        reachable: Callable[[str, Callable[[bool], None]], None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.conn = conn
        self.state = empty_state()
        self.phase = CONNECTING
        self._socket_factory = socket_factory
        self._reachable = reachable or self._reachable_http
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

        # Never got in. If the engine answers anyway, it's the token: don't hammer it, ask.
        def answered(up: bool) -> None:
            if self._stopped or self._ws is not None or self._retry.isActive():
                return
            if up:
                self._set_phase(UNAUTHORIZED)
            else:
                self._schedule_retry()

        self._reachable(self.conn.url, answered)

    def _schedule_retry(self) -> None:
        self._set_phase(RECONNECTING)
        self._retry.start(self._retry_ms)
        self._retry_ms = min(self._retry_ms * 2, RETRY_MAX_MS)

    def _reachable_http(self, url: str, done: Callable[[bool], None]) -> None:
        """Whether anything answers on ``/health``, to tell a wrong token from an engine
        that's down."""
        req = QNetworkRequest(QUrl(url + "/health"))
        req.setTransferTimeout(3000)
        reply = self._net.get(req)

        def finished() -> None:
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            reply.deleteLater()
            done(status is not None)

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
    ) -> None:
        """One HTTP call to the engine with the token, JSON in and out."""
        req = QNetworkRequest(QUrl(self.conn.http_url(path)))
        req.setRawHeader(b"Authorization", f"Bearer {self.conn.token}".encode())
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
                    err(str(message or text))
            elif ok:
                ok(value)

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
        """The layout the desk should show instead of the profile's: the stream type's."""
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
                    p.err(str(e.get("message", e) if isinstance(e, dict) else e))
            elif p.ok:
                p.ok(m.get("result"))
            return

        s, d, event = self.state, m.get("data"), m.get("event")
        if not isinstance(d, dict):
            d = {}
        if event == "hello":
            s["catalog"] = d.get("catalog") or s["catalog"]
            s["program"] = d.get("program")
            s["live"] = d.get("live")
            s["audio"] = d.get("audio")
            s["status"] = d.get("status")
            self._take_profiles(d.get("profiles"))
            st = d.get("stream_type")
            s["stream_type_layout"] = st.get("layout") if isinstance(st, dict) else None
            self.changed.emit("all")
        elif event == "program.scene":
            if s["program"] is not None:
                s["program"]["scene"] = d.get("scene")
            self.changed.emit("program")
        elif event == "live":
            s["live"] = d
            self.changed.emit("live")
        elif event == "preflight":
            s["preflight"] = d
            self.changed.emit("preflight")
        elif event == "audio.strip":
            for strip in (s["audio"] or {}).get("strips", []):
                if strip.get("source") == d.get("source"):
                    strip.update(d)
            self.changed.emit("audio")
        elif event == "audio.meters":
            s["meters"] = d
            self.changed.emit("meters")
        elif event == "status":
            s["status"] = d
            self.changed.emit("status")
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
        elif event == "profile.layout":
            s["layout_changed"] = d.get("profile")
            self.changed.emit("layout")
        elif event == "scene.edited":
            self.changed.emit("edited")
            self.call("program.get", ok=self._take_program)
            self.call("catalog.get", ok=self._take_catalog)
            # An edit can add or remove an audio source, and with it a mixer strip.
            self.call("audio.get", ok=self._take_audio)

    def _take_audio(self, audio: Any) -> None:
        if isinstance(audio, dict) and isinstance(audio.get("strips"), list):
            self.state["audio"] = audio
            self.changed.emit("audio")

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
