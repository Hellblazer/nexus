# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stand-in engines the failure checks point a Nexus client at (RDR-268 Phase 3, nexus-c6t9v).

``StubIdentityEngine`` answers the identity routes and ``tuples/out`` of the real engine, with a token life the caller sets.
It can also hang (take the request and never answer), go down (503) and hold the mail a peer sent, so one engine serves the
lapsed-lease, hung-engine and mail-pending checks. Ports are always 0; nothing here is reachable beyond loopback.
"""
from __future__ import annotations

import hashlib
import json
import re
import socket
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from phase3_lapse import IDENTITY_TOKEN_HEADER, EngineRequest, Issued

#: The engine's answer when a request is held (hang mode): there is no HTTP status, the connection just stays open.
HELD = 0
#: Held for ``slow_s`` and then answered 502 (slow502 mode): the shape of a gateway that gives up after the client's deadline.
SLOW_BAD_GATEWAY = -1
#: The owner-only mailbox read of RDR-268 Step 4 (``src/nexus/mcp/mail_peek.py``, engine v0.1.213): exactly this POST route.
PEEK_ROUTE = "/v1/tuples/mailbox_peek"
READ_ROUTE = re.compile(r"/v1/tuples/mailbox_peek$")
#: One window of the answer (``mail_peek.MAX_REFERENCES``).
MAX_REFERENCES = 8
#: The consuming tuple routes the explicit workflow uses: a claim takes a message off the pending list, an ack consumes it.
CLAIM_ROUTES = ("/v1/tuples/in", "/v1/tuples/inp")
READ_ONLY_ROUTES = ("/v1/tuples/rd", "/v1/tuples/rdp")
ACK_ROUTE = "/v1/tuples/ack"
_EPOCH = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)


@dataclass
class Mail:
    """One message a peer sent through ``tuples/out``: who to, who from, and whether a claim or an ack took it.

    ``id`` is 64 hex, as every real tuple id is, and ``created_at`` rises with each message, so the peek cursor
    ``(created_at, id)`` orders them. ``state`` is ``pending``, ``claimed`` (a ``tuple_in``) or ``acked``.
    """

    id: str
    to: str
    sender: str | None
    body: Any
    at_s: float
    created_at: str = ""
    state: str = "pending"
    claim_id: str | None = None

    @property
    def consumed(self) -> bool:
        return self.state != "pending"


def recipient_of(body: Mapping[str, Any] | None) -> str:
    """The identity a ``tuples/out`` body is addressed to: ``keys.to`` of a ``mailbox_send`` (``{"subspace": "mailbox/<addr>",
    "keys": {"to": <addr>}}``), else the tail of the subspace."""
    keys = (body or {}).get("keys")
    to = keys.get("to") if isinstance(keys, Mapping) else None
    if isinstance(to, str) and to:
        return to
    subspace = (body or {}).get("subspace")
    if isinstance(subspace, str) and subspace:
        return subspace.rsplit("/", 1)[-1]
    return ""


def tuple_id(n: int, to: str) -> str:
    """The 64-hex id of the n-th message: a hash, so no check can mistake it for a counter."""
    return hashlib.sha256(f"phase3-mail-{n}-{to}".encode()).hexdigest()


def created_at(n: int) -> str:
    return (_EPOCH + timedelta(seconds=n)).isoformat(timespec="microseconds")


class StubIdentityEngine:
    """A stand-in for the identity and tuple routes of the engine (nexus-c6t9v.3.9 and .3.10).

    The real engine's token life is the constant ``IdentityTokenStore.TTL_SECONDS`` (3600 s) and the client takes the life
    from the engine's answer (``identity_token_expires_in_seconds``), so a stand-in that answers a few seconds makes the real
    ``nx-mcp-codex`` lapse its lease in real time. It answers the session lookup (404), the mint of an ephemeral identity (the
    first is ``identity``, later ones ``i102`` ...), ``bind`` (a fresh token for that identity), ``renew``, ``tuples/out`` and
    the mailbox read (:data:`READ_ROUTE`); anything else is a 404 and is listed in :attr:`unrouted`. Like the engine
    it refuses (401) a request that carries an expired or unknown identity token.

    ``mode`` is ``ok``, ``down`` (identity, tuple and version routes answer 503), ``hang`` (the request is recorded, held open
    and never answered; leaving hang mode releases the held requests) or ``slow502`` (held ``slow_s`` seconds, then 502).
    Every request is recorded (:attr:`requests`), every token issued (:attr:`issued`) and every message sent (:attr:`mail`).
    The clock is injected so a test steps it.

    The mailbox read is ``POST /v1/tuples/mailbox_peek`` as ``mail_peek.py`` calls it: it answers exactly
    ``{"messages": [...]}``, at most eight, oldest first, each with exactly ``id``, ``created_at``, ``from`` and
    ``sender_session``, after the ``since`` cursor when the body has one, and only the messages of the token's identity that no
    claim or ack has taken. ``GET /version`` answers ``mailbox_peek_supported`` as :attr:`peek_supported` says.
    """

    def __init__(self, *, life_s: float, clock: Callable[[], float] = time.monotonic, identity: str = "i101",
                 hold_s: float = 30.0, slow_s: float = 2.5) -> None:
        self.life_s = life_s
        self.clock = clock
        self.identity = identity
        self.hold_s = hold_s
        self.slow_s = slow_s
        self.peek_supported = True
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
        assert value in ("ok", "down", "hang", "slow502"), value
        self._mode = value
        if value in ("hang", "slow502"):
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
            if self._mode == "slow502":
                return SLOW_BAD_GATEWAY, {}
            if self._mode == "down" and route.startswith(("/v1/identity", "/v1/tuples", "/version")):
                return 503, {"error": "engine_down"}
            if method == "GET" and route == "/version":
                return 200, {"version": "phase3-stand-in", "mailbox_peek_supported": self.peek_supported}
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
                return 200, self._store(now, owner, body)
            if method == "POST" and READ_ROUTE.fullmatch(route):
                return 200, {"messages": self._window(owner, body)}
            if method == "POST" and route in READ_ONLY_ROUTES + CLAIM_ROUTES + (ACK_ROUTE,):
                return self._tuple_verb(route, owner, body or {})
            self.unrouted.append(f"{method} {route}")
            return 404, {"error": "unrouted"}

    def _store(self, now: float, owner: str | None, body: Mapping[str, Any] | None) -> dict[str, Any]:
        to = recipient_of(body)
        ident = tuple_id(len(self.mail) + 1, to)
        self.mail.append(Mail(ident, to, owner, body, now, created_at(len(self.mail) + 1)))
        return {"id": ident, "tuple_id": ident}

    def _window(self, owner: str | None, body: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        """The pending messages of ``owner`` after the ``since`` cursor, oldest first, at most one window."""
        since = (body or {}).get("since")
        cursor = (since.get("created_at"), since.get("id")) if isinstance(since, Mapping) else None
        rows = [m for m in self.mail if m.to == owner and not m.consumed and (cursor is None or (m.created_at, m.id) > cursor)]
        return [{"id": m.id, "created_at": m.created_at, "from": m.sender, "sender_session": None} for m in rows[:MAX_REFERENCES]]

    def _row(self, m: Mail) -> dict[str, Any]:
        sent = m.body if isinstance(m.body, Mapping) else {}
        return {"id": m.id, "subspace": f"mailbox/{m.to}", "keys": {"to": m.to}, "created_at": m.created_at, "body": sent.get("body"),
                "dims": {"from": m.sender}}

    def _selected(self, body: Mapping[str, Any]) -> list[Mail]:
        """The pending mailbox rows the request's subspace and key pattern select, whoever asks: the client sends ``rd`` with no
        identity token (``token_header.is_fenced`` fences only the claim, ack and mailbox verbs), so the engine's ``rd`` has no owner."""
        subspace = str(body.get("subspace", ""))
        pattern = body.get("keys_pattern") or {}
        want = pattern.get("to") if isinstance(pattern, Mapping) else None
        return [m for m in self.mail if subspace == f"mailbox/{m.to}" and not m.consumed and (want is None or want == m.to)]

    def _mine(self, owner: str | None, body: Mapping[str, Any]) -> list[Mail]:
        """The owner's pending messages that the request's subspace and key pattern select (a claim serves only its own mailbox)."""
        return [m for m in self._selected(body) if m.to == owner]

    def _tuple_verb(self, route: str, owner: str | None, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """The engine's tuple wire (``TupleHandler``): ``rd`` answers ``{"tuples": [...]}`` (a descending read also echoes ``order``
        and ``limit``), ``in`` answers ``{"tuple": row | null, "claim_id": id | null}``."""
        if route in READ_ONLY_ROUTES:
            n = max(1, int(body.get("n") or 1))
            rows = self._selected(body)
            if desc := body.get("order") == "desc":
                rows = rows[::-1]
            return 200, {"tuples": [self._row(m) for m in rows[:n]], **({"order": "desc", "limit": n} if desc else {})}
        if route in CLAIM_ROUTES:
            rows = self._mine(owner, body)
            if not rows:
                return 200, {"tuple": None, "claim_id": None}
            rows[0].state, rows[0].claim_id = "claimed", f"claim-{rows[0].id[:12]}"
            return 200, {"tuple": self._row(rows[0]), "claim_id": rows[0].claim_id}
        claimed = next((m for m in self.mail if m.claim_id and m.claim_id == body.get("claim_id") and m.to == owner), None)
        if claimed is None:
            return 404, {"error": "unknown_claim"}
        claimed.state = "acked"
        return 200, {"ok": True}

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

    def unrouted_since(self, count: int) -> list[str]:
        """The routes the stand-in did not serve after the first ``count`` (take ``len(engine.unrouted)`` before a window)."""
        with self._lock:
            return list(self.unrouted[count:])

    def deliver(self, to: str, sender: str, body: str) -> str:
        """A message from ``sender`` put straight into ``to``'s mailbox, with no tool (the harness's own seed); returns its id."""
        with self._lock:
            return self._store(self.clock(), sender, {"subspace": f"mailbox/{to}", "keys": {"to": to}, "body": body})["id"]

    def token_identity(self, token: str | None) -> str | None:
        with self._lock:
            return next((i.identity for i in self.issued if i.token == token), None)

    def peeks_since(self, since_s: float) -> list[EngineRequest]:
        """The mailbox reads that arrived at or after ``since_s``."""
        with self._lock:
            return [r for r in self.requests if r.at_s >= since_s and r.method == "POST" and r.path.split("?")[0] == PEEK_ROUTE]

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
                if code == SLOW_BAD_GATEWAY:
                    engine._release.wait(engine.slow_s)
                    code, out = 502, {"error": "bad_gateway"}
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
