"""A fake engine that speaks the plugin API's admin side (castwright/castwright
``docs/plugin-api.md`` §5, §6, §10): ``plugins.*``, ``providers.*``, ``POST /tokens`` and the
``plugin.state`` / ``providers`` events, plus the event rules (``stream-events.actions*``,
castwright/castwright#683). It answers over a :class:`FakeSocket` as soon as a
call is sent, so the booth's real :class:`~castwright_booth.engine.Engine` client is what the
tests drive."""

from __future__ import annotations

import copy
import json
from typing import Any

from conftest import FakeSocket

#: Shaped like the engine's (`cwt_` + 64 hex) but made up here; never a real token.
SECRET = "cwt_" + "0badc0de" * 8
SINCE = "2026-12-08T19:58:12Z"

SLOTS = {
    "chat.twitch": "duplexchat",
    "chat.youtube": "duplexchat",
    "events.twitch": "engine",
    "events.youtube": "engine",
    "viewers.twitch": "engine",
    "viewers.youtube": "engine",
    "subs.twitch": "engine",
    "subs.youtube": "engine",
}

#: What echo's log holds: a plugin that printed things it shouldn't have.
ECHO_LOG = [
    "echo 1.0.0 starting",
    f"connecting with Authorization: Bearer {SECRET}",
    "GET /overlay?token=hunter2hunter2 200",
    'config: {"api_key": "sk-live-abcdef123456"}',
    "irc: PASS oauth:abcd1234efgh5678",
    "relay to rtmp://live.example/app/live_123456789_SECRETKEY",
    "said hello; offering 1 dock",
]


def plugin(pid, name, mode="managed", permissions=(), state="found", **kw) -> dict[str, Any]:
    return {
        "id": pid,
        "name": name,
        "version": kw.pop("version", "1.0.0"),
        "licence": kw.pop("licence", "MIT"),
        "mode": mode,
        "state": state,
        "reason": kw.pop("reason", None),
        "permissions": list(permissions),
        "granted": kw.pop("granted", []),
        "asked": kw.pop("asked", None),
        "enabled": state not in ("found", "invalid"),
        "offers": kw.pop("offers", {}),
        "base_url": kw.pop("base_url", None),
        **kw,
    }


def default_plugins() -> dict[str, dict[str, Any]]:
    echo = plugin(
        "echo",
        "Echo",
        permissions=["state:read", "chat:publish", "events:publish:twitch", "scenes:switch"],
        offers={
            "docks": [{"id": "dock", "name": "Echo dock", "path": "/dock"}],
            "actions": [
                {"id": "echo.say", "name": "Say"},
                {
                    "id": "echo.boom",
                    "name": "Boom",
                    "description": "An emote explosion",
                    "params": {
                        "type": "object",
                        "required": ["emote"],
                        "properties": {
                            "emote": {"type": "string", "description": "Which emote"},
                            "count": {"type": "integer"},
                        },
                    },
                },
            ],
        },
        base_url="http://127.0.0.1:3199",
    )
    relay = plugin(
        "relay",
        "Relay",
        mode="attached",
        permissions=["events:publish:external", "data:write:own"],
    )
    broken = plugin(
        "broken", "broken", state="invalid", reason='castwright-plugin.toml: `api` must be "1"'
    )
    return {p["id"]: p for p in (echo, relay, broken)}


class CallFailed(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class AnsweringSocket(FakeSocket):
    """A socket the fake engine answers on."""

    def __init__(self, engine: FakePluginEngine, parent=None) -> None:
        super().__init__(parent)
        self.engine = engine

    def sendTextMessage(self, text: str) -> int:
        n = super().sendTextMessage(text)
        self.engine.answer(json.loads(text))
        return n


class FakePluginEngine:
    def __init__(
        self, plugins=None, providers=None, has_plugins: bool = True, has_rules: bool = True
    ) -> None:
        self.plugins = plugins if plugins is not None else default_plugins()
        self.has_rules = has_rules
        #: The event rules, as `[[alerts.actions]]` holds them.
        self.rules: list[dict[str, Any]] = [
            {
                "id": "raid-echo",
                "kind": "raid",
                "min": 5,
                "plugin": "echo",
                "action": "echo.say",
                "params": {"text": "{user_login} raided with {viewers}"},
            },
            {"id": "ghost", "enabled": False, "kind": "follow", "plugin": "ghost", "action": "boo"},
        ]
        self.providers = dict(providers if providers is not None else SLOTS)
        self.has_plugins = has_plugins
        self.logs = {"echo": list(ECHO_LOG)}
        self.tokens: dict[str, list[str]] = {}
        self.sockets: list[AnsweringSocket] = []
        #: (method, params) of every call, and (verb, path, body) of every HTTP request.
        self.calls: list[tuple[str, Any]] = []
        self.requests: list[tuple[str, str, Any]] = []

    # ---- wiring ----

    def socket_factory(self, parent) -> AnsweringSocket:
        self.sockets.append(AnsweringSocket(self, parent))
        return self.sockets[-1]

    def send(self, m: dict[str, Any]) -> None:
        self.sockets[-1].textMessageReceived.emit(json.dumps(m))

    def emit(self, event: str, data: Any) -> None:
        self.send({"event": event, "data": data})

    def called(self, method: str) -> list[Any]:
        return [p for m, p in self.calls if m == method]

    # ---- the plugin list ----

    def entry(self, pid: str) -> dict[str, Any]:
        p = self.plugins[pid]
        v: dict[str, Any] = {"id": pid, "state": p["state"], "since": SINCE}
        if p["reason"]:
            v["reason"] = p["reason"]
        if p["state"] == "invalid":
            return v
        for k in ("name", "version", "licence", "mode", "permissions", "granted"):
            v[k] = copy.deepcopy(p[k])
        v["providing"] = [s for s, who in self.providers.items() if who == pid]
        v["provides"] = {}
        if p["state"] in ("running", "degraded"):
            if p["base_url"]:
                v["base_url"] = p["base_url"]
            docks = [
                {**d, "url": f"plugin://{pid}{d['path']}"} for d in p["offers"].get("docks", [])
            ]
            v["provides"] = {
                "sources": [],
                "docks": docks,
                "actions": copy.deepcopy(p["offers"].get("actions", [])),
            }
        return v

    def listing(self) -> dict[str, Any]:
        return {"plugins": [self.entry(pid) for pid in self.plugins]}

    def set_state(self, pid: str, state: str, reason: str | None = None) -> None:
        p = self.plugins[pid]
        p["state"], p["reason"] = state, reason
        data = {"id": pid, "state": state, "since": SINCE}
        if reason:
            data["reason"] = reason
        self.emit("plugin.state", data)

    def start(self, pid: str) -> None:
        p = self.plugins[pid]
        if p["mode"] == "attached":
            if p.get("token") is None:
                why = "attached, with no token yet: make one in the plugin manager"
                self.set_state(pid, "enabled", why)
            else:
                self.set_state(pid, "enabled", "waiting for it to connect")
            return
        self.set_state(pid, "starting")
        self.set_state(pid, "running")

    # ---- what the test makes happen ----

    def asks_for_more(self, pid: str, permissions: list[str]) -> None:
        """A rescan finds a manifest asking for more than was approved."""
        p = self.plugins[pid]
        p["permissions"] = list(permissions)
        asked = p["asked"] if p["asked"] is not None else p["granted"]
        if p["enabled"] and not set(permissions) <= set(asked):
            self.set_state(pid, "needs-approval", "it asks for more than was approved")

    def crashes(self, pid: str) -> None:
        self.set_state(pid, "backoff", "exited with status 2")

    def comes_back(self, pid: str, base_url: str | None = None) -> None:
        if base_url:
            self.plugins[pid]["base_url"] = base_url
        self.set_state(pid, "running")

    # ---- answering ----

    def answer(self, m: dict[str, Any]) -> None:
        if "method" not in m:
            return
        self.calls.append((m["method"], m.get("params")))
        try:
            result = self.handle(m["method"], m.get("params") or {})
        except CallFailed as e:
            self.send({"id": m["id"], "error": {"code": e.code, "message": e.message}})
        else:
            self.send({"id": m["id"], "result": result})

    def _known(self, pid: Any) -> dict[str, Any]:
        if pid not in self.plugins:
            raise CallFailed(404, f"no plugin `{pid}`")
        return self.plugins[pid]

    # ---- event rules ----

    def offered(self) -> list[dict[str, Any]]:
        """``plugins.actions``: the running plugins' actions."""
        out = []
        for pid, p in self.plugins.items():
            acts = p["offers"].get("actions") or []
            if p["state"] in ("running", "degraded") and acts:
                out.append({"id": pid, "name": p["name"], "actions": copy.deepcopy(acts)})
        return out

    def rule_listing(self) -> dict[str, Any]:
        running = {p["id"]: p for p in self.offered()}
        rules = []
        for i, r in enumerate(self.rules):
            v = copy.deepcopy(r)
            v["id"] = r.get("id") or f"{r['kind']}-{i + 1}"
            v["enabled"] = r.get("enabled", True)
            p = running.get(r["plugin"])
            why = None
            if r["plugin"] not in self.plugins:
                why = f"no plugin `{r['plugin']}` is installed"
            elif p is None:
                why = f"`{r['plugin']}` isn't running"
            elif not any(a["id"] == r["action"] for a in p["actions"]):
                why = f"`{r['plugin']}` doesn't offer `{r['action']}` right now"
            v["ready"] = why is None
            if why:
                v["why"] = why
            rules.append(v)
        return {"rules": rules, "plugins": self.offered()}

    KINDS = ("follow", "sub", "resub", "gift", "cheer", "raid", "redemption", "member")

    def handle_rules(self, method: str, params: dict[str, Any]) -> Any:
        if not self.has_rules:
            raise CallFailed(404, f"unknown method `{method}`")
        if method == "stream-events.actions":
            return self.rule_listing()
        if method == "stream-events.actions.set":
            problems = []
            for i, r in enumerate(params["rules"]):
                if set(r) & {"ready", "why"}:
                    problems.append(f"alerts.actions[{i}]: unknown field")
                if r.get("kind") not in self.KINDS:
                    problems.append(
                        f"alerts.actions[{i}].kind `{r.get('kind')}` isn't a stream event kind"
                    )
                if r.get("min") is not None and r.get("kind") in ("follow", "redemption"):
                    problems.append(f"alerts.actions[{i}].min: a {r['kind']} has no amount")
            if problems:
                raise CallFailed(400, "; ".join(problems))
            self.rules = copy.deepcopy(params["rules"])
            self.emit("scene.edited", {"change": {"op": {"op": "set-event-actions"}}})
            out = self.rule_listing()
            out["change"] = {"op": {"op": "set-event-actions"}}
            return out
        if method == "stream-events.actions.test":
            listing = self.rule_listing()["rules"]
            r = next((r for r in listing if r["id"] == params.get("rule")), None)
            if r is None:
                raise CallFailed(404, f"no event rule `{params.get('rule')}`")
            fired = {"rule": r["id"], "plugin": r["plugin"], "action": r["action"]}
            if r["ready"]:
                fired["params"] = r.get("params") or {}
                fired["result"] = {"echo": params.get("user_login")}
            else:
                fired["error"] = {"code": 503, "message": r["why"]}
            return {"event": {"kind": params["kind"], "test": True}, "fired": [fired]}
        raise CallFailed(404, f"unknown method `{method}`")

    def handle(self, method: str, params: dict[str, Any]) -> Any:
        if method.startswith("stream-events.actions"):
            return self.handle_rules(method, params)
        plugin_methods = method.startswith(("plugins.", "providers."))
        if plugin_methods and not self.has_plugins:
            raise CallFailed(404, f"unknown method `{method}`")
        if method in ("plugins.list", "plugins.rescan"):
            return self.listing()
        if method == "plugins.enable":
            p = self._known(params["id"])
            if p["state"] == "invalid":
                raise CallFailed(409, f"`{p['id']}`'s manifest is broken: {p['reason']}")
            if params.get("scopes") is not None:
                p["granted"] = [s for s in p["permissions"] if s in params["scopes"]]
            p["asked"], p["enabled"] = list(p["permissions"]), True
            if p["mode"] == "attached" and p["id"] in self.tokens:
                p["token"] = p["id"]
            self.start(p["id"])
            return self.entry(p["id"])
        if method == "plugins.grant":
            p = self._known(params["id"])
            p["granted"] = [s for s in p["permissions"] if s in params["scopes"]]
            p["asked"] = list(p["permissions"])
            if p["mode"] == "attached" and p["id"] in self.tokens:
                p["token"] = p["id"]
            if p["enabled"]:
                self.set_state(p["id"], "stopped")
                self.start(p["id"])
            return self.entry(p["id"])
        if method == "plugins.disable":
            p = self._known(params["id"])
            p["enabled"] = False
            self.set_state(p["id"], "found")
            return self.entry(p["id"])
        if method == "plugins.restart":
            p = self._known(params["id"])
            if p["state"] in ("found", "invalid", "needs-approval"):
                raise CallFailed(409, f"`{p['id']}` is {p['state']}; enable it first")
            self.set_state(p["id"], "stopped")
            self.start(p["id"])
            return self.entry(p["id"])
        if method == "plugins.log":
            self._known(params["id"])
            n = params.get("lines", 200)
            return {"lines": self.logs.get(params["id"], [])[-n:]}
        if method == "providers.get":
            return dict(self.providers)
        if method == "providers.set":
            for slot, who in params.items():
                if slot not in self.providers:
                    raise CallFailed(400, f"no provider slot `{slot}`")
                if slot.startswith("chat.") and who == "engine":
                    raise CallFailed(400, "the engine never reads chat")
                if who not in ("engine", "off") and who not in self.plugins:
                    raise CallFailed(400, f"no plugin `{who}`")
            self.providers.update(params)
            self.emit("providers", dict(self.providers))
            return dict(self.providers)
        raise CallFailed(404, f"unknown method `{method}`")

    def http(self, verb, path, body=None, ok=None, err=None, bearer=None) -> None:
        self.requests.append((verb, path, copy.deepcopy(body)))
        if verb == "POST" and path == "/tokens":
            if body["id"] in self.tokens and not body.get("replace"):
                err(f"a token `{body['id']}` exists; pass replace to make a new one")
                return
            self.tokens[body["id"]] = list(body["scopes"])
            ok({"id": body["id"], "scopes": body["scopes"], "created_ms": 1, "token": SECRET})
            self.emit(
                "tokens",
                {
                    "tokens": [
                        {"id": i, "scopes": s, "created_ms": 1} for i, s in self.tokens.items()
                    ]
                },
            )
        elif verb == "GET" and path == "/tokens":
            ok(
                {
                    "tokens": [
                        {"id": i, "scopes": s, "created_ms": 1} for i, s in self.tokens.items()
                    ]
                }
            )
        elif err is not None:
            err("Not Found")
