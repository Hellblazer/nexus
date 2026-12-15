# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stand-in engines the failure checks point a Nexus client at (RDR-268 Phase 3, nexus-c6t9v).

``StubIdentityEngine`` answers the identity routes and ``tuples/out`` of the real engine, with a token life the caller sets.
It can also hang (take the request and never answer), go down (503) and hold the mail a peer sent, so one engine serves the
lapsed-lease, hung-engine and mail-pending checks. Ports are always 0; nothing here is reachable beyond loopback.
"""
from __future__ import annotations

import json
import re
import socket
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from phase3_lapse import IDENTITY_TOKEN_HEADER, EngineRequest, Issued

#: The engine's answer when a request is held (hang mode): there is no HTTP status, the connection just stays open.
HELD = 0
#: PROVISIONAL. The owner-only mailbox read of RDR-268 Step 3 is not in this tree, so its route is a guess. A request the
#: stand-in does not route is listed in ``unrouted``, and a check that needed a read that went there reports the path and
#: skips as not implemented: it never passes on a read the stand-in could not have served.
READ_ROUTE = re.compile(r"/(mailbox|peek|owner)(/|$|\?)")
RECIPIENT_KEYS = ("to", "subspace", "space", "address")


@dataclass
class Mail:
    """One message a peer sent through ``tuples/out``: who to, who from, and whether anything consumed it."""

    id: str
    to: str
    sender: str | None
    body: Any
    at_s: float
    consumed: bool = False


def recipient_of(body: Mapping[str, Any] | None) -> str:
    """The identity a ``tuples/out`` body is addressed to (``mailbox/i102`` or ``i102``), whatever key carries it."""
    for key in RECIPIENT_KEYS:
        value = (body or {}).get(key)
        if isinstance(value, str) and value:
            return value.rsplit("/", 1)[-1]
    return ""


class StubIdentityEngine:
    """A stand-in for the identity and tuple routes of the engine (nexus-c6t9v.3.9 and .3.10).

    The real engine's token life is the constant ``IdentityTokenStore.TTL_SECONDS`` (3600 s) and the client takes the life
    from the engine's answer (``identity_token_expires_in_seconds``), so a stand-in that answers a few seconds makes the real
    ``nx-mcp-codex`` lapse its lease in real time. It answers the session lookup (404), the mint of an ephemeral identity (the
    first is ``identity``, later ones ``i102`` ...), ``bind`` (a fresh token for that identity), ``renew``, ``tuples/out`` and
    a provisional mailbox read (:data:`READ_ROUTE`); anything else is a 404 and is listed in :attr:`unrouted`. Like the engine
    it refuses (401) a request that carries an expired or unknown identity token.

    ``mode`` is ``ok``, ``down`` (identity and tuple routes answer 503) or ``hang`` (the request is recorded, held open and
    never answered; leaving hang mode releases the held requests). Every request is recorded (:attr:`requests`), every token
    issued (:attr:`issued`) and every message sent (:attr:`mail`). The clock is injected so a test steps it.
    """

    def __init__(self, *, life_s: float, clock: Callable[[], float] = time.monotonic, identity: str = "i101",
                 hold_s: float = 30.0) -> None:
        self.life_s = life_s
        self.clock = clock
        self.identity = identity
        self.hold_s = hold_s
        self.requests: list[EngineRequest] = []
        self.issued: list[Issued] = []
        self.mail: list[Mail] = []
        self.unrouted: list[str] = []
        self._mode = "ok"
        self._mints = 0
        self._lock = threading.Lock()
        self._release = threading.Event()

    @property
    def mode(self) -> str:
        return self._mode

    @mode.setter
    def mode(self, value: str) -> None:
        assert value in ("ok", "down", "hang"), value
        self._mode = value
        if value == "hang":
            self._release.clear()
        else:
            self._release.set()

    @property
    def down(self) -> bool:
        return self._mode == "down"

    @down.setter
    def down(self, value: bool) -> None:
        self.mode = "down" if value else "ok"

    # -- the routes, without a socket (a test calls this with a fake clock) ---------------------------------------------

    def handle(self, method: str, path: str, token: str | None, body: Mapping[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        now = self.clock()
        route = path.split("?")[0]
        with self._lock:
            event = (body or {}).get("event") if isinstance(body, Mapping) else None
            self.requests.append(EngineRequest(now, method, path, token, event if isinstance(event, str) else None,
                                               dict(body) if isinstance(body, Mapping) else None))
            if self._mode == "hang":
                return HELD, {}
            if self._mode == "down" and route.startswith(("/v1/identity", "/v1/tuples")):
                return 503, {"error": "engine_down"}
            owner: str | None = None
            if token is not None:
                known = next((i for i in self.issued if i.token == token), None)
                if known is None or now >= known.expires_at_s:
                    return 401, {"error": "identity_token_expired" if known else "identity_token_unknown"}
                owner = known.identity
            if route.startswith("/v1/identity/sessions/"):
                return 404, {"error": "unknown_session"}
            if method == "POST" and route == "/v1/identity":
                self._mints += 1
                return 200, self._view(now, self.identity if self._mints == 1 else f"i{100 + self._mints}")
            if method == "POST" and route.endswith("/bind"):
                return 200, self._view(now, route.split("/")[-2])
            if method == "POST" and route.endswith("/renew"):
                return 200, {"ok": True}
            if method == "POST" and route == "/v1/tuples/out":
                tuple_id = f"t-{len(self.mail) + 1}"
                self.mail.append(Mail(tuple_id, recipient_of(body), owner, body, now))
                return 200, {"id": tuple_id, "tuple_id": tuple_id}
            if READ_ROUTE.search(route):
                return 200, {"items": [{"id": m.id, "from": m.sender} for m in self.mail if m.to == owner and not m.consumed]}
            self.unrouted.append(f"{method} {route}")
            return 404, {"error": "unrouted"}

    def _view(self, now: float, identity: str) -> dict[str, Any]:
        token = f"tok-{len(self.issued) + 1}"
        self.issued.append(Issued(token, identity, now, now + self.life_s))
        return {"id": identity, "generation": 1, "state": "live", "kind": "ephemeral", "identity_token": token,
                "identity_token_expires_in_seconds": self.life_s}

    def latest_expiry(self) -> float | None:
        with self._lock:
            return max((i.expires_at_s for i in self.issued), default=None)

    def pending(self, to: str) -> list[Mail]:
        with self._lock:
            return [m for m in self.mail if m.to == to and not m.consumed]

    def attempts_since(self, since_s: float, until_s: float | None = None) -> list[EngineRequest]:
        """The requests that arrived at or after ``since_s`` (and before ``until_s``): connections the engine was asked on."""
        with self._lock:
            return [r for r in self.requests if r.at_s >= since_s and (until_s is None or r.at_s < until_s)]

    # -- the socket ----------------------------------------------------------------------------------------------------

    def __enter__(self) -> StubIdentityEngine:
        engine = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                return

            def _serve(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length)) if length else {}
                except ValueError:
                    body = {}
                code, out = engine.handle(self.command, self.path, self.headers.get(IDENTITY_TOKEN_HEADER), body)
                if code == HELD:
                    engine._release.wait(engine.hold_s)
                    self.close_connection = True
                    return
                data = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = _serve

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port: int = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._release.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


class SilentListener:
    """A local TCP port that accepts connections and never answers: a hung engine at the socket level. Port 0.

    ``accepted`` holds the clock time of every connection, so a check can show the client reached it.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.accepted: list[float] = []

    def __enter__(self) -> SilentListener:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port: int = self.sock.getsockname()[1]
        self._conns: list[socket.socket] = []
        self._stop = threading.Event()
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def _accept(self) -> None:
        self.sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
                self._conns.append(conn)
                self.accepted.append(self.clock())
            except (TimeoutError, OSError):
                continue

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        for conn in self._conns:
            conn.close()
        self.sock.close()


def closed_port() -> int:
    """A port with nothing listening: a refused engine."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def engine_env(state: str, port: int | None = None) -> dict[str, str]:
    """Environment that points a Nexus client at a stand-in engine on loopback. ``none`` leaves the endpoint unresolvable."""
    if state == "none":
        return {}
    return {"NX_SERVICE_HOST": "127.0.0.1", "NX_SERVICE_PORT": str(port), "NX_SERVICE_TOKEN": "phase3-unused",
            "NX_STORAGE_BACKEND": "service"}


def loopback_why(port: int) -> str:
    """The reason string for ``NX_ALLOW_PROD_WRITE``: a dev-checkout server refuses writes unless the caller says why they are
    safe. Only :func:`allow_write_env` builds it, and only for a stand-in this run started."""
    return f"phase3 stand-in engine on 127.0.0.1:{port}, started by this run"


def allow_write_env(engine: StubIdentityEngine | SilentListener) -> dict[str, str]:
    """``NX_ALLOW_PROD_WRITE`` for an endpoint that is a harness-started loopback stand-in, and no other. The argument's type is
    the guarantee: the stand-ins bind 127.0.0.1 on port 0 themselves, and a caller cannot name a port it did not start."""
    if not isinstance(engine, (StubIdentityEngine, SilentListener)) or not getattr(engine, "port", 0):
        raise TypeError("NX_ALLOW_PROD_WRITE is only set for a running harness stand-in engine")
    return {"NX_ALLOW_PROD_WRITE": loopback_why(engine.port)}
