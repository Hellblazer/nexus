# SPDX-License-Identifier: AGPL-3.0-or-later
"""TDD for ``RefreshableHttpStoreMixin`` (nexus-bikit.2, step 1 of 1 for this bead).

LOCKED design: T2 ``nexus/design-bikit-refreshable-http-store-mixin.md``.
Full plan (audited via ``nx_plan_audit``): T2
``nexus/plan-bikit-refreshable-http-store-mixin.md``.

Problem this mixin fixes (substantive-critic, 2026-07-10): ~9 of the 10 T2
``Http*Store`` classes (``HttpMemoryStore``, ``HttpTaxonomyStore``, etc.) bake
their bearer token into ``self._headers`` / ``httpx.Client(headers=...)`` at
``__init__`` and never rebuild on a 401 or a supervisor-restart port change.
Only ``HttpVectorClient`` (T3) is immune — it resolves the token FRESH per
request off a shared, auto-invalidating lease cache
(``src/nexus/db/http_vector_client.py`` ``_is_retryable_endpoint_error``
194-213, ``_invalidate_endpoint`` 187-191, one-shot retry via
``_once_with_gateway_retry`` 294-347). This mixin ports that SHAPE (not the
urllib taxonomy — T2 stores use ``httpx``) to the T2 stores' shared base.

THIS BEAD DOES NOT IMPLEMENT THE MIXIN. ``nexus.db.t2._refreshable_client``
does not exist yet (that is nexus-bikit.3). Every test below imports it
LAZILY, inside the test body via ``_make_echo_store()`` below, precisely so
each test raises its own independent ``ImportError`` at CALL time rather than
one shared collection error masking all three test identities — the module
itself must still collect cleanly.

Pinned contract these tests lock in for bead .3 to satisfy (see ``docs/``
citations above for why this shape was chosen):

- ``RefreshableHttpStoreMixin.__init__(self, base_url: str | None = None,
  tenant: str = "default", *, _token: str | None = None) -> None`` — mirrors
  the constructor shape shared by 9/10 existing T2 store classes (design
  doc's own survey). When ``base_url``/``_token`` are omitted, resolves via
  ``nexus.db.service_endpoint.resolve_service_endpoint()`` (env-first, no
  caching of its own — confirmed by direct read of that module). NOTE: an
  optional ``timeout`` kwarg is NOT part of this pinned contract — only 1/9
  target classes (``http_aspect_queue``) exposes it publicly; the other 8
  hardcode ``timeout=30.0`` internally. Bead .3's implementer may add it or
  not; these tests do not depend on it either way.
- ``self._post(path: str, payload: dict) -> Any`` and
  ``self._get(path: str, params: dict | None = None) -> Any`` — both return
  parsed JSON on success, and BOTH must go through the SAME shared
  invalidate/retry mechanism (not just ``_post`` — see the read-path test
  below, added specifically because a ``_post``-only fix would still ship
  the read-path 401 bug this mixin exists to close).
- On a 401 OR a connection-refused/reset from either, the mixin invalidates
  its cached endpoint/credential, re-resolves FRESH via
  ``resolve_service_endpoint()``, and retries EXACTLY ONCE. A second failure
  propagates — no retry loops (mirrors
  ``TestSelfHeal.test_persistent_401_retries_exactly_once_then_raises`` in
  ``tests/db/test_t1_cli_dedicated_session.py``). Verified via exact
  ``_REQUEST_COUNT`` assertions on EVERY test below, including the
  connection-refused path — an unbounded retry loop must fail these tests,
  not just "eventually succeed."

Harness pattern generalized from (read-only reference, not edited by this
bead) ``tests/db/test_t1_cli_dedicated_session.py``: module-level mutable
fake-service state (``_FakeHandler`` / ``_free_port`` / threaded
``HTTPServer``), toggled mid-test to simulate rotation / persistent failure /
port churn. That file's session-token model doesn't apply here (the ~9
in-scope T2 stores use a single flat bearer, not a dual session-token
credential), so this harness is deliberately simpler: one mutable
``_VALID_BEARER`` + one ``_ALWAYS_401`` flag, no session-mint endpoint.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

#: nexus-m20mf P3 (shared-client injection) test seam: when set, ``do_POST``
#: signals it via ``_ECHO_ENTERED_EVENT`` (so a test can be sure the
#: request has actually reached the server and checked out its httpx
#: connection-pool slot) then blocks on this event before responding --
#: lets ``TestSharedClient`` hold a shared client's one pool slot open
#: from a background thread long enough for a concurrent request on the
#: SAME client to observe pool exhaustion deterministically. ``None``
#: (the reset-per-test default) is a complete no-op for every other test
#: in this file.
_HOLD_ECHO_EVENT: threading.Event | None = None
_ECHO_ENTERED_EVENT: threading.Event | None = None
#: nexus-m20mf P3 fold-in (critic item C3): one entry appended EVERY time a
#: request reaches ``_maybe_hold`` while ``_HOLD_ECHO_EVENT`` is armed --
#: unlike ``_ECHO_ENTERED_EVENT`` (a single one-shot signal), this lets a
#: test with MANY concurrent held requests poll ``len(_HELD_ECHO_COUNT)``
#: to know exactly how many are currently parked before releasing them all
#: at once via ``_HOLD_ECHO_EVENT.set()``.
_HELD_ECHO_COUNT: list[int] = []
_HELD_ECHO_COUNT_LOCK = threading.Lock()
#: nexus-m20mf P3 fold-in (code-review test gap): seconds to sleep before
#: responding to POST /v1/telemetry/hook_failures/record. 0.0 (the
#: reset-per-test default) is a no-op for every other test in this file.
_HOOK_FAILURE_RECORD_DELAY_S: float = 0.0
#: nexus-m20mf P3: X-Nexus-Tenant header value received on each /v1/echo
#: request, in arrival order -- lets a test prove auth/tenant headers are
#: still built PER REQUEST even when multiple stores share one headerless
#: httpx.Client.
_RECEIVED_TENANTS: list[str] = []

import httpx
import pytest

from nexus.daemon.service_registry import service_identity

from nexus.daemon.service_registry import ServiceRegistry
from tests._epipe_server import skip_on_windows
from tests._module_seam import module_time

# ── In-process fake service state (module-level, reset per test) ──────────────

_INITIAL_BEARER = "fake-initial-bearer-token"

_VALID_BEARER: str = _INITIAL_BEARER
_ALWAYS_401: bool = False
#: "METHOD /path" -> inbound request count, INCLUDING requests that 401 —
#: lets tests assert "retried exactly once" by counting round trips, not by
#: guessing at internal retry-loop implementation details.
_REQUEST_COUNT: dict[str, int] = {}
#: Queue of HTTP status codes to force on successive /v1/echo requests
#: (nexus-1ytp6 gateway-retry tests): each inbound request pops one code and
#: responds with it instead of the normal handling; an empty queue means
#: normal handling. Reset per test.
_GATEWAY_FAIL_QUEUE: list[int] = []

# ── nexus-wrwb7: self-minted data-token resolution-seam state ───────────────
#: The mint credential the fake service accepts on POST /v1/data-tokens/mint.
_MINT_CREDENTIAL = "test-mint-credential"
#: The most recently minted data token, or None before any mint. The echo
#: endpoint accepts EITHER this OR ``_VALID_BEARER`` -- mirrors the real
#: engine treating both the static service token and a live data token as
#: valid concurrently.
_MINTED_DATA_TOKEN: str | None = None
_MINT_CALLS: int = 0
#: When set, /v1/data-tokens/mint responds with this status instead of
#: minting -- used to test a mint failure surfacing loud.
_MINT_FORCE_STATUS: int | None = None
#: nexus-umue1 (Sam's decision, review round 2): when set to a SPECIFIC
#: token value, /v1/echo 401s a request carrying exactly that token even
#: though it would otherwise be accepted (matches _VALID_BEARER or is the
#: current _MINTED_DATA_TOKEN) -- models "this particular token was
#: revoked" independent of "what the most recent mint happened to be",
#: which _ALWAYS_401 cannot express (it 401s EVERY token, including a
#: fresh mint that should heal). None (the reset-per-test default) is a
#: no-op for every other test in this file.
_REJECT_TOKEN: str | None = None

#: nexus-hddw2: set (only) by test_concurrent_401s_remint_bounded before it
#: starts its threads. When armed, _FakeHandler._check_bearer holds a
#: request carrying EXACTLY this bearer at ``_ARRIVAL_GATE.wait()`` before
#: 401ing it -- see _ArrivalGate below. None (the reset-per-test default) is
#: a no-op for every other test in this file.
_ARRIVAL_GATE: "_ArrivalGate | None" = None
_ARRIVAL_GATE_BEARER: str | None = None


def _reset_fake_service_state() -> None:
    global _VALID_BEARER, _ALWAYS_401, _MINTED_DATA_TOKEN, _MINT_CALLS, _MINT_FORCE_STATUS
    global _HOLD_ECHO_EVENT, _ECHO_ENTERED_EVENT, _HOOK_FAILURE_RECORD_DELAY_S, _REJECT_TOKEN
    global _ARRIVAL_GATE, _ARRIVAL_GATE_BEARER
    _VALID_BEARER = _INITIAL_BEARER
    _ALWAYS_401 = False
    _REQUEST_COUNT.clear()
    _GATEWAY_FAIL_QUEUE.clear()
    _MINTED_DATA_TOKEN = None
    _MINT_CALLS = 0
    _MINT_FORCE_STATUS = None
    _HOLD_ECHO_EVENT = None
    _ECHO_ENTERED_EVENT = None
    _RECEIVED_TENANTS.clear()
    _HOOK_FAILURE_RECORD_DELAY_S = 0.0
    _REJECT_TOKEN = None
    _ARRIVAL_GATE = None
    _ARRIVAL_GATE_BEARER = None
    with _HELD_ECHO_COUNT_LOCK:
        _HELD_ECHO_COUNT.clear()


class _ArrivalGate:
    """nexus-hddw2: server-side rendezvous so N concurrent HTTP callers
    are concurrent BY CONSTRUCTION, not by assumption about client-side
    thread-start timing alone.

    ``threading.Barrier(threads_n)`` in the test only synchronizes when
    the N *client* threads START; it says nothing about whether their
    requests actually arrive at the server while the bearer is still
    stale. Under ``pytest -n auto`` on a loaded box, a thread can be
    scheduled far enough ahead that it completes its ENTIRE round trip
    (send, 401, re-mint, retry) before a sibling thread even resolves
    its own Authorization header -- at which point the sibling never
    contends for the guard with the original bearer at all. Measured
    2026-09-13 (nexus-58's run): 2 re-mints for 7 threads against an
    expected 1 (see nexus-hddw2).

    This gate closes that hole from the server side: it holds a request
    carrying the KNOWN stale bearer until ``n`` of them have arrived,
    then releases every held request together AND lets any further
    matching request through immediately (never blocking a THIRD wave).
    That "release the first N, pass the rest" shape -- not a strict
    ``threading.Barrier(n)`` -- is deliberate: MEASURED (not assumed)
    against this exact handler, a retrying caller can legitimately
    resolve the STILL-stale bearer a second time if its own
    ``bearer_for()`` call lands before the winner's re-mint has
    published a fresh token (the very race
    test_concurrent_401s_remint_bounded exists to exercise) -- an
    (N+1)th arrival carrying the identical stale bearer is a real,
    valid retry, not a test-harness bug, and a strict N-sized Barrier
    would time out on it instead of the storm it was built to gate.

    Since the bearer a request carries is fixed by the CLIENT before
    the request is ever sent, and none of the N INITIAL callers can
    have reacted to a 401 they have not yet received, holding the
    RESPONSE is sufficient to guarantee all N captured the identical
    stale bearer on their first attempt -- regardless of box load. A
    THREADED fake server (``_start_threaded_fake_server``) is required
    to host this at all: a plain single-threaded ``HTTPServer`` can
    never have more than one request in flight to hold.

    A bounded timeout protects against a genuine hang: if fewer than
    ``n`` ever arrive, every blocked ``wait()`` returns after
    ``timeout`` seconds and ``timed_out``/``arrived_at_timeout`` record
    exactly how many did, so the test fails loudly naming the count
    instead of silently measuring a smaller, non-N storm or hanging
    outright.
    """

    def __init__(self, n: int, timeout: float = 15.0) -> None:
        self.n = n
        self.timeout = timeout
        self._lock = threading.Lock()
        self._count = 0
        self._released = threading.Event()
        self.timed_out = False
        self.arrived_at_timeout = 0

    def wait(self) -> None:
        with self._lock:
            self._count += 1
            if self._count >= self.n:
                self._released.set()
        if self._released.wait(timeout=self.timeout):
            return
        with self._lock:
            if not self._released.is_set():
                self.timed_out = True
                self.arrived_at_timeout = self._count


class _FakeHandler(BaseHTTPRequestHandler):
    """Trivial flat-bearer echo service: POST/GET ``/v1/echo``.

    401s whenever ``_ALWAYS_401`` is set OR the ``Authorization`` header does
    not exactly match ``Bearer {_VALID_BEARER}`` — the single lever every
    test in this file drives one way or another.
    """

    def log_message(self, fmt, *args):  # noqa: A002 — matches BaseHTTPRequestHandler signature
        pass  # suppress test noise

    def parse_request(self) -> bool:
        self._request_body: bytes | None = None
        return super().parse_request()

    def _raw_body(self) -> bytes:
        """The request body, read off the socket once per request.

        Every response path drains it first (``_send``): a handler that answers
        401/404 before reading the body closes the connection with unread bytes
        in its receive buffer, and Windows turns that close into a TCP reset, so
        the client reads WinError 10053/10054 instead of the response."""
        if getattr(self, "_request_body", None) is None:
            length = int(self.headers.get("Content-Length", "0") or 0)
            self._request_body = self.rfile.read(length) if length else b""
        return self._request_body

    def _send(self, status: int, body: Any) -> None:
        self._raw_body()
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _record(self, method: str, path: str) -> None:
        key = f"{method} {path}"
        _REQUEST_COUNT[key] = _REQUEST_COUNT.get(key, 0) + 1

    def _check_bearer(self) -> bool:
        auth = self.headers.get("Authorization", "")
        if _REJECT_TOKEN is not None and auth == f"Bearer {_REJECT_TOKEN}":
            self._send(401, {"error": "revoked"})
            return False
        valid = {f"Bearer {_VALID_BEARER}"}
        if _MINTED_DATA_TOKEN:
            valid.add(f"Bearer {_MINTED_DATA_TOKEN}")
        if _ALWAYS_401 or auth not in valid:
            # nexus-hddw2: hold a request carrying the arrival gate's
            # known stale bearer until N have arrived -- see _ArrivalGate.
            # A no-op unless test_concurrent_401s_remint_bounded armed it.
            if _ARRIVAL_GATE is not None and auth == _ARRIVAL_GATE_BEARER:
                _ARRIVAL_GATE.wait()
            self._send(401, {"error": "unauthorized"})
            return False
        return True

    def _handle_mint(self) -> None:
        global _MINTED_DATA_TOKEN, _MINT_CALLS
        _MINT_CALLS += 1
        _ = json.loads(self._raw_body() or b"{}")
        if _MINT_FORCE_STATUS is not None:
            self._send(_MINT_FORCE_STATUS, {"error": "forced mint failure"})
            return
        auth = self.headers.get("Authorization", "")
        if auth != f"Bearer {_MINT_CREDENTIAL}":
            self._send(401, {"error": "invalid mint credential"})
            return
        _MINTED_DATA_TOKEN = f"minted-data-token-{_MINT_CALLS}"
        self._send(200, {"data_token": _MINTED_DATA_TOKEN, "expires_in_seconds": 300})

    def _maybe_hold(self) -> None:
        """nexus-m20mf P3 test seam -- see ``_HOLD_ECHO_EVENT``'s module
        comment. No-op unless a test has armed both events."""
        if _ECHO_ENTERED_EVENT is not None:
            _ECHO_ENTERED_EVENT.set()
        if _HOLD_ECHO_EVENT is not None:
            with _HELD_ECHO_COUNT_LOCK:
                _HELD_ECHO_COUNT.append(1)
            _HOLD_ECHO_EVENT.wait(timeout=10.0)

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0]
        self._record("POST", path)
        if path == "/v1/data-tokens/mint":
            self._handle_mint()
            return
        if path == "/v1/telemetry/hook_failures/record":
            # nexus-m20mf P3 fold-in (code-review test gap): a real route
            # for the ACTUAL endpoint HttpTelemetryStore.record_hook_failure
            # calls, so a pool-exhaustion test driving _persist_hook_failure
            # end to end sees genuine contention on a real, slow-responding
            # route -- not an instant 404 that resolves too fast for the
            # excess concurrent callers to ever queue long enough to hit
            # PoolTimeout. _HOOK_FAILURE_RECORD_DELAY_S (0.0 by default, a
            # no-op for every other test) holds each accepted connection
            # open for that long before responding 200.
            if _HOOK_FAILURE_RECORD_DELAY_S:
                time.sleep(_HOOK_FAILURE_RECORD_DELAY_S)
            _ = json.loads(self._raw_body() or b"{}")
            self._send(200, {"ok": True})
            return
        if path != "/v1/echo":
            self._send(404, {"error": "not found"})
            return
        if _GATEWAY_FAIL_QUEUE:
            code = _GATEWAY_FAIL_QUEUE.pop(0)
            self._send(code, {"error": f"forced {code}"})
            return
        if not self._check_bearer():
            return
        _RECEIVED_TENANTS.append(self.headers.get("X-Nexus-Tenant", ""))
        self._maybe_hold()
        body = json.loads(self._raw_body() or b"{}")
        self._send(200, {"echo": body})

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        self._record("GET", path)
        if path != "/v1/echo":
            self._send(404, {"error": "not found"})
            return
        if _GATEWAY_FAIL_QUEUE:
            code = _GATEWAY_FAIL_QUEUE.pop(0)
            self._send(code, {"error": f"forced {code}"})
            return
        if not self._check_bearer():
            return
        _RECEIVED_TENANTS.append(self.headers.get("X-Nexus-Tenant", ""))
        self._send(200, {"echo": "get-ok"})


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_fake_server() -> tuple[HTTPServer, int]:
    port = _free_port()
    server = HTTPServer(("127.0.0.1", port), _FakeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _start_threaded_fake_server() -> tuple[Any, int]:
    """nexus-m20mf P3 fold-in (critic item C3): a THREADED variant, used
    ONLY by the production-limit concurrency test below. The plain
    single-threaded ``_start_fake_server()`` above processes one
    connection at a time -- fine for every other test in this file (each
    needs at most ONE request held server-side to occupy a client-pool
    slot; a second store's request never needs to reach the server at
    all, since pool exhaustion is a client-side queuing decision made
    before the request is even sent). Proving MANY genuinely simultaneous
    holds (the realistic-concurrency and beyond-the-limit stress cases)
    needs the server to actually process >1 request concurrently, so this
    helper is kept separate rather than changing the shared fixture every
    other test in this file depends on."""
    from tests.db._fake_t2_server import DeepBacklogThreadingHTTPServer

    port = _free_port()
    server = DeepBacklogThreadingHTTPServer(("127.0.0.1", port), _FakeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def _stop_fake_server(server: HTTPServer) -> None:
    """Idempotent-per-instance stop. NEVER call twice on the SAME instance —
    ``HTTPServer.shutdown()`` on an already-stopped ``serve_forever`` loop
    blocks forever waiting for an ack no live loop will ever send. Callers
    that swap in a replacement server (the port-churn test) must repoint
    whatever holder the fixture teardown reads so the fixture's single
    teardown call targets only the CURRENTLY live instance."""
    server.shutdown()
    server.server_close()


def _config_dir() -> Path:
    # The autouse _isolate_config_dir fixture sets NEXUS_CONFIG_DIR per test.
    d = Path(os.environ["NEXUS_CONFIG_DIR"])
    d.mkdir(parents=True, exist_ok=True)
    return d


def _publish_lease(*, host: str = "127.0.0.1", port: int, token: str) -> None:
    reg = ServiceRegistry(dir=_config_dir(), tier="storage_service")
    reg.publish(
        service_identity(),
        endpoint={"host": host, "port": port, "token": token},
        version="test",
        owner_token="refreshable-client-test-owner",
    )


class _FakeServerHandle:
    """Mutable holder so a test can swap in a replacement server instance and
    the fixture's teardown still only ever stops the CURRENTLY live one."""

    def __init__(self, server: HTTPServer, port: int) -> None:
        self.server = server
        self.port = port


class _FakeMonotonicClock:
    """Injectable stand-in for ``DataTokenManager``'s ``clock`` kwarg
    (nexus-umue1 review round 2, Sam's decision on futility expiry) --
    lets a test advance the futility window deterministically instead of a
    real ``time.sleep(60)``. Mirrors ``tests/db/test_data_token.py``'s own
    ``_FakeClock`` (kept file-local rather than imported cross-file, per
    this repo's convention of test-file-local helper duplication)."""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self._now = start

    def __call__(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds


@pytest.fixture
def fake_service(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Start the fake flat-bearer service; point NX_SERVICE_* env at it.

    Mirrors ``tests/db/test_t1_cli_dedicated_session.py``'s ``fake_service``
    fixture shape but with no session-mint endpoint — this harness is for the
    single-flat-bearer T2 stores, not the T1 dual-credential model.
    """
    _reset_fake_service_state()
    handle = _FakeServerHandle(*_start_fake_server())

    monkeypatch.setenv("NX_SERVICE_HOST", "127.0.0.1")
    monkeypatch.setenv("NX_SERVICE_PORT", str(handle.port))
    monkeypatch.setenv("NX_SERVICE_TOKEN", _VALID_BEARER)
    monkeypatch.delenv("NX_SERVICE_URL", raising=False)

    yield handle

    _stop_fake_server(handle.server)


def _make_echo_store(**kwargs: Any) -> Any:
    """Lazily import the NOT-YET-BUILT mixin and build a minimal concrete
    store on top of it. Deferred inside this function (not at module import
    time) so each calling test raises its OWN ``ImportError`` rather than one
    shared collection-time failure masking all three tests' identities."""
    from nexus.db.t2._refreshable_client import RefreshableHttpStoreMixin

    class _EchoStore(RefreshableHttpStoreMixin):
        def echo_post(self, value: str) -> Any:
            return self._post("/v1/echo", {"value": value})

        def echo_get(self) -> Any:
            return self._get("/v1/echo")

    return _EchoStore(**kwargs)


# ── The 3 failing tests ─────────────────────────────────────────────────────


class TestRefreshableClientSelfHeal:
    def test_stale_bearer_selfheals_and_recovers(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A sibling process rotates/republishes the bearer token mid-session
        (e.g. a re-minted credential written to the shared config/lease this
        store's peers read). The store's cached/baked header goes stale, but
        the NEXT call on the SAME instance must self-heal — invalidate,
        re-resolve fresh (picking up the rotated env/credential), retry
        once, and succeed transparently. Not a caller-visible error."""
        store = _make_echo_store()

        baseline = store.echo_post("before rotation")
        assert baseline == {"echo": {"value": "before rotation"}}
        assert _REQUEST_COUNT["POST /v1/echo"] == 1

        global _VALID_BEARER
        _VALID_BEARER = "rotated-bearer-token"
        # The rotated credential is what a sibling process would have
        # re-published; NX_SERVICE_TOKEN is this harness's stand-in for that
        # shared credential source (resolve_service_endpoint() reads it
        # fresh, per service_endpoint.py's own docstring/design).
        monkeypatch.setenv("NX_SERVICE_TOKEN", _VALID_BEARER)

        result = store.echo_post("after rotation")
        assert result == {"echo": {"value": "after rotation"}}
        # 1 (baseline) + 1 (401 on the now-stale cached header)
        # + 1 (retry with the freshly re-resolved bearer) == 3.
        assert _REQUEST_COUNT["POST /v1/echo"] == 3, (
            "expected exactly one failed attempt (stale header) followed by "
            "one successful retry — not a lucky first-try success and not a "
            "retry loop"
        )

    def test_stale_bearer_selfheals_and_recovers_on_read_path(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The GET-path analog of test_stale_bearer_selfheals_and_recovers
        (substantive-critic Critical finding, nexus-bikit.2 review round 1):
        every prior bearer-rotation assertion in this file ran over _post
        only. A bikit.3 implementation that wires the invalidate/re-resolve/
        retry logic into _post but not _get would pass every other test in
        this file while shipping the exact read-path 401 bug this mixin
        exists to close -- this test closes that gap directly."""
        store = _make_echo_store()

        baseline = store.echo_get()
        assert baseline == {"echo": "get-ok"}
        assert _REQUEST_COUNT["GET /v1/echo"] == 1

        global _VALID_BEARER
        _VALID_BEARER = "rotated-bearer-token-read-path"
        monkeypatch.setenv("NX_SERVICE_TOKEN", _VALID_BEARER)

        result = store.echo_get()
        assert result == {"echo": "get-ok"}
        # 1 (baseline) + 1 (401 on the now-stale cached header)
        # + 1 (retry with the freshly re-resolved bearer) == 3.
        assert _REQUEST_COUNT["GET /v1/echo"] == 3, (
            "expected exactly one failed attempt (stale header) followed by "
            "one successful retry on the READ path — not a lucky first-try "
            "success and not a retry loop"
        )

    def test_persistent_401_retries_exactly_once_then_raises(
        self, fake_service
    ) -> None:
        """A genuinely broken credential (server always 401s regardless of
        the bearer sent) must fail after exactly one retry — not loop
        forever, and not swallow the failure silently."""
        global _ALWAYS_401
        _ALWAYS_401 = True

        store = _make_echo_store()

        with pytest.raises(Exception) as exc_info:  # noqa: PT011 — exception TYPE is bead .3's implementation decision, deliberately unpinned here
            store.echo_post("this will never succeed")

        message = str(exc_info.value).lower()
        assert "401" in message or "unauthorized" in message, (
            f"expected the auth failure to surface in the error, got: {exc_info.value!r}"
        )
        # Exactly one retry attempt (initial + one re-resolve-and-retry) —
        # not an unbounded retry loop.
        assert _REQUEST_COUNT["POST /v1/echo"] == 2

    def test_persistent_connection_refused_retries_exactly_once_then_raises(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The connection-error sibling of
        test_persistent_401_retries_exactly_once_then_raises (substantive-critic
        Significant finding, nexus-f2qvx.1 review round 1): a genuinely,
        permanently unreachable server -- not a port churn with a live
        replacement, nothing listening at all -- must fail after exactly one
        retry attempt, with the connection-class exception propagating to the
        caller. Endpoint is env-resolved (NOT constructor-pinned), matching the
        non-pinned re-resolution path this scenario actually exercises in
        production (a supervisor-restart that never comes back up, e.g. a
        crash-looping service).

        A connection-refused attempt never reaches ANY server (the OS rejects
        the SYN before any handler runs), so unlike the 401 case above,
        _REQUEST_COUNT can't observe the failed attempts server-side. Instead
        this instruments the store's own _request_once directly to prove
        "exactly one initial attempt + one retry, not a loop" -- the same
        non-vacuity bar the 401 test meets via server-side counting.

        The store is constructed AFTER env is repointed at the dead port
        (not before, then repointed) — the mixin caches self._base_url at
        construction time, so a store built against the live fake_service
        port and only repointed via env afterward would keep serving
        successfully off its already-resolved, still-live cached base_url
        and never touch the retry path at all.
        """
        # Start-then-stop yields a definitely-closed port without touching
        # fake_service's own live server, whose teardown must not be
        # double-stopped (see _stop_fake_server's docstring).
        dead_server, dead_port = _start_fake_server()
        _stop_fake_server(dead_server)
        monkeypatch.setenv("NX_SERVICE_PORT", str(dead_port))

        store = _make_echo_store()

        call_count = 0
        original_request_once = store._request_once

        def _counting_request_once(*args: Any, **kwargs: Any) -> Any:
            nonlocal call_count
            call_count += 1
            return original_request_once(*args, **kwargs)

        store._request_once = _counting_request_once

        with pytest.raises((httpx.ConnectError, ConnectionRefusedError)):
            store.echo_get()

        assert call_count == 2, (
            "expected exactly one initial attempt + one retry against the "
            "re-resolved (still-dead) endpoint, not a retry loop"
        )

    def test_connection_refused_reresolves_baseurl_and_retries_once(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The f2qvx half: after a supervisor-style restart the OLD port is
        dead (connection refused) and a NEW port is live. The store must
        re-resolve the NEW base_url on the next call — not just retry
        against the stale, now-dead port with a fresh header — and succeed."""
        store = _make_echo_store()

        baseline = store.echo_get()
        assert baseline == {"echo": "get-ok"}

        old_port = fake_service.port
        _stop_fake_server(fake_service.server)

        new_server, new_port = _start_fake_server()
        # Guard against the (vanishingly unlikely) case the OS immediately
        # reallocates the same ephemeral port — the test's premise requires
        # a GENUINELY different base_url to be resolved.
        attempts = 0
        while new_port == old_port and attempts < 5:
            _stop_fake_server(new_server)
            new_server, new_port = _start_fake_server()
            attempts += 1
        assert new_port != old_port, "could not allocate a distinct port for the port-churn lever"

        # Repoint the fixture's holder so its single teardown call targets
        # this NEW server, not the already-stopped old one.
        fake_service.server = new_server
        fake_service.port = new_port
        monkeypatch.setenv("NX_SERVICE_PORT", str(new_port))

        result = store.echo_get()
        assert result == {"echo": "get-ok"}
        # 1 (baseline, old port) + 1 (retry, reaching the NEW port). Unlike
        # the 401 case, a connection-refused attempt never reaches ANY
        # server (the OS rejects the SYN before any handler runs), so the
        # failed attempt against the dead old port is not itself recorded —
        # only successful requests are. This assertion was missing entirely
        # pre-fix (substantive-critic Critical finding, review round 1):
        # without it, `result == {"echo": "get-ok"}` alone can't distinguish
        # "genuinely re-resolved and retried once" from a mixin that gave up
        # early and returned stale/cached data, or one that kept retrying
        # the dead old port and got lucky some other way.
        assert _REQUEST_COUNT["GET /v1/echo"] == 2, (
            "expected exactly one successful request before the port churn "
            "and exactly one successful retry against the re-resolved new "
            "port afterward"
        )


class TestPinnedEndpointNeverSilentlyRepointed:
    """substantive-critic Significant finding, nexus-bikit.3 review round 1:
    the constructor's own documented contract ("an explicitly-supplied half
    is never overwritten") was not honored by _invalidate_and_reresolve,
    which unconditionally re-resolved both halves on any retryable failure
    regardless of how the instance was constructed. A fully-pinned instance
    (both base_url and token supplied explicitly, e.g. a test wiring a
    store directly against a fake server) now fails FAST with a clear
    RuntimeError on a retryable failure instead of silently repointing
    itself to whatever resolve_service_endpoint() finds in the ambient
    environment -- which could be a completely different, unrelated
    service the caller never asked for."""

    def test_fully_pinned_instance_raises_clean_error_instead_of_repointing(
        self, fake_service
    ) -> None:
        from nexus.db.t2._refreshable_client import RefreshableHttpStoreMixin

        class _EchoStore(RefreshableHttpStoreMixin):
            def echo_post(self, value: str) -> Any:
                return self._post("/v1/echo", {"value": value})

        # Pin BOTH halves explicitly to a bearer that is already wrong —
        # simulates a caller that deliberately bypassed env resolution.
        # Even though the AMBIENT environment (NX_SERVICE_TOKEN, set by the
        # fake_service fixture) has the actually-valid bearer, a fully
        # pinned instance must never fall back to it silently.
        store = _EchoStore(
            base_url=f"http://127.0.0.1:{fake_service.port}",
            _token="deliberately-wrong-pinned-bearer",
        )

        with pytest.raises(RuntimeError, match="cannot self-heal"):
            store.echo_post("this must not silently repoint")

    def test_base_url_pinned_token_omitted_selfheals_via_token_only_resolution(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """substantive-critic Critical finding, nexus-bikit.4 review round 1:
        __init__'s base_url-pinned-token-omitted branch was fixed to resolve
        ONLY the token via _resolve_token_only() (not the full
        resolve_service_endpoint(), which wrongly demands host/port also be
        independently resolvable) -- but _invalidate_and_reresolve() was NOT
        updated to match, so the retry path still called full resolution and
        would have failed the moment a base_url-pinned store needed to
        self-heal. This proves the RETRY path specifically, not just
        construction: deletes NX_SERVICE_HOST/NX_SERVICE_PORT from env (so
        full resolve_service_endpoint() would fail loud on the host/port
        side) while base_url stays pinned to the fake server and
        NX_SERVICE_TOKEN stays resolvable -- if _invalidate_and_reresolve()
        regresses back to calling the full resolver, this test fails with a
        host/port-unresolvable RuntimeError instead of a successful retry."""
        from nexus.db.t2._refreshable_client import RefreshableHttpStoreMixin

        class _EchoStore(RefreshableHttpStoreMixin):
            def echo_post(self, value: str) -> Any:
                return self._post("/v1/echo", {"value": value})

        store = _EchoStore(base_url=f"http://127.0.0.1:{fake_service.port}")

        baseline = store.echo_post("before rotation")
        assert baseline == {"echo": {"value": "before rotation"}}

        # Remove the host/port env the FULL resolver would need -- if the
        # retry path regresses to calling resolve_service_endpoint() instead
        # of _resolve_token_only(), this makes that regression fail loudly
        # rather than silently succeeding for an unrelated reason.
        monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
        monkeypatch.delenv("NX_SERVICE_PORT", raising=False)

        global _VALID_BEARER
        _VALID_BEARER = "rotated-bearer-pinned-base-url"
        monkeypatch.setenv("NX_SERVICE_TOKEN", _VALID_BEARER)

        result = store.echo_post("after rotation, host/port unresolvable")
        assert result == {"echo": {"value": "after rotation, host/port unresolvable"}}
        assert _REQUEST_COUNT["POST /v1/echo"] == 3, (
            "expected exactly one failed attempt (stale header) followed by "
            "one successful retry, self-healed via token-only resolution "
            "despite NX_SERVICE_HOST/PORT being unresolvable"
        )


class TestIsRetryableEndpointErrorClassifier:
    """Direct, deterministic unit tests of ``_is_retryable_endpoint_error``
    (substantive-critic Critical finding, nexus-bikit.3 review round 1): the
    classifier initially handled only ``httpx.ConnectError`` and
    ``httpx.RemoteProtocolError``, silently missing ``httpx.ConnectTimeout``
    (a ``TimeoutException`` subclass, NOT a ``ConnectError`` subclass) and
    ``httpx.ReadError`` (a ``NetworkError`` subclass, NOT a
    ``RemoteProtocolError`` subclass) -- verified via httpx's actual
    exception MRO, not assumed. A live end-to-end network-timeout
    reproduction would be slow/environment-dependent and non-deterministic
    (this project's convention is deterministic tests only), so these test
    the classifier function directly instead -- fast, exact, and precisely
    targets the gap the review found without needing a flaky live socket
    timeout."""

    def test_connect_timeout_is_retryable(self) -> None:
        import httpx

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error

        assert _is_retryable_endpoint_error(httpx.ConnectTimeout("timed out"))

    def test_read_error_is_retryable(self) -> None:
        import httpx

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error

        assert _is_retryable_endpoint_error(httpx.ReadError("reset mid-read"))

    def test_connect_error_is_retryable(self) -> None:
        import httpx

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error

        assert _is_retryable_endpoint_error(httpx.ConnectError("refused"))

    def test_remote_protocol_error_is_retryable(self) -> None:
        import httpx

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error

        assert _is_retryable_endpoint_error(httpx.RemoteProtocolError("reset"))

    def test_401_is_retryable(self) -> None:
        import httpx

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error

        request = httpx.Request("GET", "http://example.invalid/v1/echo")
        response = httpx.Response(401, request=request)
        exc = httpx.HTTPStatusError("401", request=request, response=response)
        assert _is_retryable_endpoint_error(exc)

    def test_404_is_not_retryable(self) -> None:
        """A genuine client error (not an auth/connection staleness signal)
        must propagate immediately, not trigger a pointless re-resolve+retry."""
        import httpx

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error

        request = httpx.Request("GET", "http://example.invalid/v1/echo")
        response = httpx.Response(404, request=request)
        exc = httpx.HTTPStatusError("404", request=request, response=response)
        assert not _is_retryable_endpoint_error(exc)

    def test_500_is_not_retryable(self) -> None:
        import httpx

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error

        request = httpx.Request("GET", "http://example.invalid/v1/echo")
        response = httpx.Response(500, request=request)
        exc = httpx.HTTPStatusError("500", request=request, response=response)
        assert not _is_retryable_endpoint_error(exc)

    # nexus-1ytp6 (decision-surface audit, 2026-07-12): the read/write-phase
    # TIMEOUT siblings were missing from the classifier. httpx MRO:
    # ConnectTimeout / ReadTimeout / WriteTimeout / PoolTimeout are all
    # direct siblings under TimeoutException; ReadTimeout is NOT a subclass
    # of ReadError (a NetworkError) -- the identical non-subclass
    # relationship that justified explicitly adding ConnectTimeout alongside
    # ConnectError in the nexus-bikit.3 round, applied one level over. A
    # restart-window hang (proxy/LB not propagating the backend RST, or the
    # JVM shutdown drain leaving the socket open without writing) manifests
    # as ReadTimeout/WriteTimeout rather than ReadError/WriteError.

    def test_read_timeout_is_retryable(self) -> None:
        import httpx

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error

        assert _is_retryable_endpoint_error(httpx.ReadTimeout("hang mid-read"))

    def test_write_timeout_is_retryable(self) -> None:
        import httpx

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error

        assert _is_retryable_endpoint_error(httpx.WriteTimeout("hang mid-write"))

    def test_write_error_is_retryable(self) -> None:
        # Write-phase RST sibling of ReadError -- same restart-window cause
        # (request body send hits the SIGTERM'd JVM's closed socket).
        import httpx

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error

        assert _is_retryable_endpoint_error(httpx.WriteError("reset mid-write"))

    def test_close_error_is_retryable(self) -> None:
        # nexus-acp20 (critique of the nexus-1ytp6 fix itself): CloseError is
        # the fourth direct NetworkError sibling (Connect/Read/Write/Close) --
        # a restart-window failure closing the connection gets the same
        # self-heal retry as every other member of its family.
        import httpx

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error

        assert _is_retryable_endpoint_error(httpx.CloseError("failed to close"))

    def test_proxy_error_is_not_retryable(self) -> None:
        """ProxyError is a proxy-topology failure -- no nexus store topology
        (local supervisor lease, or direct managed service_url) routes
        through a proxy, and re-resolving the ENDPOINT cannot fix a broken
        PROXY. Deliberate exclusion, pinned here (nexus-acp20)."""
        import httpx

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error

        assert not _is_retryable_endpoint_error(httpx.ProxyError("proxy refused"))

    def test_pool_timeout_is_not_retryable(self) -> None:
        """PoolTimeout is LOCAL connection-pool exhaustion (too many
        concurrent in-flight requests on this client), not an endpoint/
        credential staleness signal -- re-resolving the endpoint cannot fix
        it, and an immediate retry would pile onto the exhausted pool.
        Deliberate exclusion, asserted so a future blanket
        isinstance(exc, httpx.TimeoutException) widening trips this test."""
        import httpx

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error

        assert not _is_retryable_endpoint_error(httpx.PoolTimeout("pool exhausted"))


class TestGatewayTransientRetry:
    """nexus-1ytp6 (decision-surface audit, 2026-07-12): the mixin ported
    http_vector_client's endpoint-invalidate-and-retry-once axis but dropped
    its SECOND, orthogonal retry axis -- 502/503/504 gateway-transient codes
    with a bounded backoff (``_GATEWAY_RETRY_CODES`` / ``_GATEWAY_RETRY_SLEEPS``,
    src/nexus/db/http_vector_client.py:246-347). T2 and T3 resolve the SAME
    managed endpoint, and the reference's own comment documents a live
    production 504 on that service (2026-07-04) -- during a redeploy window a
    T2 write must ride out a brief proxy 502/503 exactly like a T3 write does.

    All tests monkeypatch ``_GATEWAY_RETRY_SLEEPS`` to zeros -- the schedule
    values themselves are pinned by ``test_gateway_constants_match_reference``,
    so no test ever actually sleeps.
    """

    def _zero_sleeps(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from nexus.db.t2 import _refreshable_client as mod

        monkeypatch.setattr(mod, "_GATEWAY_RETRY_SLEEPS", (0.0, 0.0, 0.0))

    def test_503_retried_until_success(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Two 503s then success: the caller sees the success, and the
        request count proves exactly three round trips (initial + 2 retries),
        not an immediate hard failure."""
        self._zero_sleeps(monkeypatch)
        _GATEWAY_FAIL_QUEUE.extend([503, 503])
        store = _make_echo_store()

        result = store.echo_post("gw")

        assert result == {"echo": {"value": "gw"}}
        assert _REQUEST_COUNT["POST /v1/echo"] == 3

    def test_502_and_504_also_retried(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._zero_sleeps(monkeypatch)
        _GATEWAY_FAIL_QUEUE.extend([502, 504])
        store = _make_echo_store()

        result = store.echo_post("gw2")

        assert result == {"echo": {"value": "gw2"}}
        assert _REQUEST_COUNT["POST /v1/echo"] == 3

    def test_gateway_retry_exhausted_raises(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Persistent 503: bounded, not infinite -- len(sleeps)+1 attempts
        total, then the HTTPStatusError propagates. Exactly 4 round trips
        (project convention: exact assertions, never >=)."""
        self._zero_sleeps(monkeypatch)
        _GATEWAY_FAIL_QUEUE.extend([503, 503, 503, 503])
        store = _make_echo_store()

        with pytest.raises(httpx.HTTPStatusError, match="503"):
            store.echo_post("gw3")

        assert _REQUEST_COUNT["POST /v1/echo"] == 4

    def test_v1929_another_process_hold_waits_before_the_first_send(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """nexus-v1929: a 503 another process recorded holds this store before it sends."""
        from nexus.db import gateway_hold
        from nexus.db.t2 import _refreshable_client as mod

        (_config_dir() / gateway_hold.HOLD_FILENAME).write_text(json.dumps(
            {"not_before": time.time() + 8.0, "strikes": 2, "last_503": time.time()}
        ))
        sleeps: list[float] = []
        module_time(monkeypatch, mod).sleep = lambda s: sleeps.append(s)
        store = _make_echo_store()

        assert store.echo_post("held") == {"echo": {"value": "held"}}
        assert len(sleeps) == 1 and 7.0 <= sleeps[0] <= 8.0 + gateway_hold.MAX_JITTER_S
        assert _REQUEST_COUNT["POST /v1/echo"] == 1

    def test_v1929_a_503_records_the_shared_hold_and_honours_its_strikes(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """nexus-v1929: three strikes already on the box make this store's first 503 wait 20s, not 2s."""
        from nexus.db import gateway_hold
        from nexus.db.t2 import _refreshable_client as mod

        hold = _config_dir() / gateway_hold.HOLD_FILENAME
        hold.write_text(json.dumps({"not_before": 0.0, "strikes": 3, "last_503": time.time()}))
        sleeps: list[float] = []
        module_time(monkeypatch, mod).sleep = lambda s: sleeps.append(s)
        _GATEWAY_FAIL_QUEUE.extend([503])
        store = _make_echo_store()

        assert store.echo_post("struck") == {"echo": {"value": "struck"}}
        assert len(sleeps) == 1 and 20.0 <= sleeps[0] <= 20.0 + gateway_hold.MAX_JITTER_S
        state = json.loads(hold.read_text())
        assert state["strikes"] == 4
        assert state["url"].startswith("http://127.0.0.1:")

    def test_v1929_a_success_clears_the_strikes_for_the_next_call(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """nexus-v1929: a lone store whose 503 ends in a success starts its next call at 2s, not 5s."""
        from nexus.db import gateway_hold
        from nexus.db.t2 import _refreshable_client as mod

        clock = [1_000_000.0]
        sleeps: list[float] = []

        def fake_sleep(s: float) -> None:
            sleeps.append(s)
            clock[0] += s

        proxy = module_time(monkeypatch, [mod, gateway_hold])
        proxy.time = lambda: clock[0]
        proxy.sleep = fake_sleep
        store = _make_echo_store()
        for value in ("one", "two"):
            _GATEWAY_FAIL_QUEUE.extend([503])
            assert store.echo_post(value) == {"echo": {"value": value}}
        assert sleeps == [2.0, 2.0]

    def test_v1929_the_hold_wait_is_clamped_to_the_call_timeout(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from nexus.db import gateway_hold
        from nexus.db.t2 import _refreshable_client as mod

        (_config_dir() / gateway_hold.HOLD_FILENAME).write_text(json.dumps(
            {"not_before": time.time() + 10.0, "strikes": 1, "last_503": time.time()}
        ))
        sleeps: list[float] = []
        module_time(monkeypatch, mod).sleep = lambda s: sleeps.append(s)
        store = _make_echo_store()

        assert store._once_with_gateway_retry("POST", "/v1/echo", json={"value": "x"}, timeout=3.0) == {"echo": {"value": "x"}}
        assert len(sleeps) == 1 and 0.0 < sleeps[0] <= 3.0  # a moment inside the call's own 3 s, not the hold's 10 s

    def test_wfmfi_the_hook_deadline_cuts_the_wait_on_another_processs_hold(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """nexus-wfmfi: inside a hook's deadline (the SubagentStart scan) a 20 s hold is waited out
        only to what the deadline has left, not to the call timeout's 30 s."""
        from nexus.db import gateway_hold
        from nexus.db.data_token import mint_deadline
        from nexus.db.t2 import _refreshable_client as mod

        (_config_dir() / gateway_hold.HOLD_FILENAME).write_text(json.dumps(
            {"not_before": time.time() + 20.0, "strikes": 1, "last_503": time.time()}
        ))
        sleeps: list[float] = []
        module_time(monkeypatch, mod).sleep = lambda s: sleeps.append(s)
        store = _make_echo_store()

        with mint_deadline(2.0):
            assert store._once_with_gateway_retry("POST", "/v1/echo", json={"value": "x"}, timeout=30.0) == {"echo": {"value": "x"}}
        assert len(sleeps) == 1 and 0.0 < sleeps[0] <= 2.0

    def test_wfmfi_a_hook_whose_deadline_ends_before_its_slot_takes_no_slot(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """nexus-wfmfi: the hook's deadline is the hold budget, so a hook that cannot
        wait for its slot leaves ``next_slot`` to the waiters that can."""
        from nexus.db import gateway_hold
        from nexus.db.data_token import mint_deadline
        from nexus.db.t2 import _refreshable_client as mod

        hold = _config_dir() / gateway_hold.HOLD_FILENAME
        hold.write_text(json.dumps({"not_before": time.time() + 20.0, "strikes": 1, "last_503": time.time()}))
        module_time(monkeypatch, mod).sleep = lambda s: None
        store = _make_echo_store()

        with mint_deadline(2.0):
            store._once_with_gateway_retry("POST", "/v1/echo", json={"value": "x"}, timeout=30.0)
        assert "next_slot" not in json.loads(hold.read_text())

    def test_wfmfi_a_retry_that_starts_after_the_hook_deadline_is_not_made(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """nexus-wfmfi: three strikes on the box make the ladder sleep 20 s; a scan with 5 s left raises
        the 503 at once (one round trip, no sleep) where it used to sleep the hold and the slot (about 60 s)."""
        from nexus.db import gateway_hold
        from nexus.db.data_token import mint_deadline
        from nexus.db.t2 import _refreshable_client as mod

        hold = _config_dir() / gateway_hold.HOLD_FILENAME
        hold.write_text(json.dumps({"not_before": 0.0, "strikes": 3, "last_503": time.time()}))
        sleeps: list[float] = []
        module_time(monkeypatch, mod).sleep = lambda s: sleeps.append(s)
        _GATEWAY_FAIL_QUEUE.extend([503])
        store = _make_echo_store()

        with mint_deadline(5.0), pytest.raises(httpx.HTTPStatusError, match="503"):
            store.echo_post("late")
        assert sleeps == []
        assert _REQUEST_COUNT["POST /v1/echo"] == 1

    def test_wfmfi_a_retry_that_fits_the_hook_deadline_is_still_made(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Control for the pin above: the same 20 s ladder sleep with 60 s left is slept and retried."""
        from nexus.db import gateway_hold
        from nexus.db.data_token import mint_deadline
        from nexus.db.t2 import _refreshable_client as mod

        hold = _config_dir() / gateway_hold.HOLD_FILENAME
        hold.write_text(json.dumps({"not_before": 0.0, "strikes": 3, "last_503": time.time()}))
        sleeps: list[float] = []
        module_time(monkeypatch, mod).sleep = lambda s: sleeps.append(s)
        _GATEWAY_FAIL_QUEUE.extend([503])
        store = _make_echo_store()

        with mint_deadline(60.0):
            assert store.echo_post("fits") == {"echo": {"value": "fits"}}
        assert len(sleeps) == 1 and sleeps[0] >= 20.0
        assert _REQUEST_COUNT["POST /v1/echo"] == 2

    def test_v1929_an_engine_deadline_503_holds_no_one_else(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """nexus-v1929: a 503 carrying the engine deadline header is about one request."""
        from nexus.db import gateway_hold
        from nexus.db.t2 import _refreshable_client as mod
        from nexus.rate_brake import DEADLINE_OUTCOME_HEADER

        module_time(monkeypatch, mod).sleep = lambda s: None
        store = _make_echo_store()
        calls: list[int] = []
        request = httpx.Request("POST", "http://svc/v1/echo")

        def fake_once(method: str, path: str, **kwargs: Any) -> Any:
            calls.append(1)
            if len(calls) == 1:
                response = httpx.Response(503, headers={DEADLINE_OUTCOME_HEADER: "refused"}, request=request)
                raise httpx.HTTPStatusError("503", request=request, response=response)
            return {"ok": True}

        monkeypatch.setattr(store, "_request_once", fake_once)
        assert store._once_with_gateway_retry("POST", "/v1/echo", json={}) == {"ok": True}
        assert not (_config_dir() / gateway_hold.HOLD_FILENAME).exists()

    def test_cphvg_a_hold_for_another_endpoint_does_not_hold_this_store(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """nexus-cphvg: a hold recorded for a different scheme://host:port is not this store's hold."""
        from nexus.db import gateway_hold
        from nexus.db.t2 import _refreshable_client as mod

        hold = _config_dir() / gateway_hold.HOLD_FILENAME
        hold.write_text(json.dumps({
            "not_before": time.time() + 20.0, "strikes": 2, "last_503": time.time(),
            "url": "https://api.example.com",
        }))
        sleeps: list[float] = []
        module_time(monkeypatch, mod).sleep = lambda s: sleeps.append(s)
        store = _make_echo_store()

        assert store.echo_post("elsewhere") == {"echo": {"value": "elsewhere"}}
        assert sleeps == []
        assert hold.exists()  # and this store's success did not clear the other endpoint's hold

    def test_cphvg_a_success_clears_only_this_stores_own_expired_hold(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from nexus.db import gateway_hold

        hold = _config_dir() / gateway_hold.HOLD_FILENAME
        store = _make_echo_store()

        def record(url: str) -> None:
            hold.write_text(json.dumps({
                "not_before": time.time() - 1.0, "strikes": 2, "last_503": time.time(), "url": url,
            }))

        record("https://api.example.com")  # another endpoint's, expired
        assert store.echo_post("a") == {"echo": {"value": "a"}}
        assert hold.exists()
        record(store._base_url)  # this store's own, expired
        assert store.echo_post("b") == {"echo": {"value": "b"}}
        assert not hold.exists()

    def test_cphvg_an_engine_reason_503_holds_no_one_else_but_is_still_retried(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """nexus-cphvg: tenant_creation_busy is about one tenant; its Retry-After still paces this caller."""
        from nexus.db import gateway_hold
        from nexus.db.t2 import _refreshable_client as mod

        sleeps: list[float] = []
        module_time(monkeypatch, mod).sleep = lambda s: sleeps.append(s)
        store = _make_echo_store()
        calls: list[int] = []
        request = httpx.Request("POST", "http://svc/v1/echo")

        def fake_once(method: str, path: str, **kwargs: Any) -> Any:
            calls.append(1)
            if len(calls) == 1:
                response = httpx.Response(
                    503, headers={"Retry-After": "4"},
                    content=b'{"error":"busy","reason":"tenant_creation_busy"}', request=request,
                )
                raise httpx.HTTPStatusError("503", request=request, response=response)
            return {"ok": True}

        monkeypatch.setattr(store, "_request_once", fake_once)
        assert store._once_with_gateway_retry("POST", "/v1/echo", json={}) == {"ok": True}
        assert sleeps == [4.0]
        assert not (_config_dir() / gateway_hold.HOLD_FILENAME).exists()

    def test_cphvg_an_edge_503_with_a_non_engine_body_still_holds(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from nexus.db import gateway_hold
        from nexus.db.t2 import _refreshable_client as mod

        module_time(monkeypatch, mod).sleep = lambda s: None
        store = _make_echo_store()
        calls: list[int] = []
        request = httpx.Request("POST", "http://svc/v1/echo")

        def fake_once(method: str, path: str, **kwargs: Any) -> Any:
            calls.append(1)
            if len(calls) == 1:
                response = httpx.Response(503, content=b"<html>503 Service Unavailable</html>", request=request)
                raise httpx.HTTPStatusError("503", request=request, response=response)
            return {"ok": True}

        monkeypatch.setattr(store, "_request_once", fake_once)
        assert store._once_with_gateway_retry("POST", "/v1/echo", json={}) == {"ok": True}
        assert (_config_dir() / gateway_hold.HOLD_FILENAME).exists()

    def test_500_is_not_gateway_retried(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """500 is a genuine server bug, not a gateway-transient -- exactly
        one round trip, immediate propagation (mirrors the reference's
        'all other HTTP errors propagate immediately' contract)."""
        self._zero_sleeps(monkeypatch)
        _GATEWAY_FAIL_QUEUE.append(500)
        store = _make_echo_store()

        with pytest.raises(httpx.HTTPStatusError, match="500"):
            store.echo_post("gw4")

        assert _REQUEST_COUNT["POST /v1/echo"] == 1

    def test_gateway_constants_match_reference(self) -> None:
        """The mixin's gateway-retry schedule must not silently drift from
        http_vector_client's (the reference whose production incident --
        live 504, 2026-07-04 -- calibrated these values)."""
        from nexus.db import http_vector_client as ref
        from nexus.db.t2 import _refreshable_client as mixin

        assert mixin._GATEWAY_RETRY_CODES == ref._GATEWAY_RETRY_CODES
        assert mixin._GATEWAY_RETRY_SLEEPS == ref._GATEWAY_RETRY_SLEEPS


class TestEmbedWrite504BackoffFloorWriteMany:
    """nexus-r46u9: the combined write (``/v1/catalog/manifest/write_many``
    with an inline ``chunks=`` field) was the HEADLINE failure mode of the
    duplicate-re-embed production incident -- 77 of 101 edge timeouts -- so
    it gets the SAME 504 floor as ``http_vector_client._request``'s
    ``/v1/vectors/upsert-chunks`` route, via the shared
    :mod:`nexus.db.gateway_backoff`. Mirrors
    ``tests/db/test_http_vector_client.py::TestEmbedWrite504BackoffFloor``.

    Unit-style (monkeypatches ``_request_once`` directly, no real HTTP
    round trip) because the fake server this file's other gateway tests use
    only serves ``/v1/echo`` -- exercising a write_many-shaped path needs
    only ``_once_with_gateway_retry`` itself, which is transport-agnostic.
    """

    def _http_error(self, code: int) -> "httpx.HTTPStatusError":
        request = httpx.Request("POST", "http://svc/v1/catalog/manifest/write_many")
        response = httpx.Response(code, request=request)
        return httpx.HTTPStatusError(f"{code}", request=request, response=response)

    def test_504_with_chunks_floors_every_sleep(
        self, fake_service, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from nexus.db.t2 import _refreshable_client as mod

        store = _make_echo_store()
        calls: list[int] = []
        sleeps: list[float] = []

        def fake_once(method, path, **kwargs):
            calls.append(1)
            if len(calls) < 3:
                raise self._http_error(504)
            return {"ok": True}

        monkeypatch.setattr(store, "_request_once", fake_once)
        module_time(monkeypatch, mod).sleep = lambda s: sleeps.append(s)
        result = store._once_with_gateway_retry(
            "POST", "/v1/catalog/manifest/write_many",
            json={"docs": [], "collection": "docs__o__x__v1", "chunks": [{"chash": "a"}]},
        )
        assert result == {"ok": True}
        assert len(calls) == 3
        assert sleeps == [mod._EMBED_WRITE_504_BACKOFF_FLOOR_S] * 2

    def test_504_without_chunks_keeps_default_schedule(
        self, fake_service, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A manifest-only write_many page (no chunks=, or an empty list)
        never triggers a server-side embed -- no floor."""
        from nexus.db.t2 import _refreshable_client as mod

        store = _make_echo_store()
        calls: list[int] = []
        sleeps: list[float] = []

        def fake_once(method, path, **kwargs):
            calls.append(1)
            if len(calls) < 3:
                raise self._http_error(504)
            return {"ok": True}

        monkeypatch.setattr(store, "_request_once", fake_once)
        module_time(monkeypatch, mod).sleep = lambda s: sleeps.append(s)
        result = store._once_with_gateway_retry(
            "POST", "/v1/catalog/manifest/write_many",
            json={"docs": [], "collection": "docs__o__x__v1"},
        )
        assert result == {"ok": True}
        assert sleeps == list(mod._GATEWAY_RETRY_SLEEPS[:2])

    def test_503_with_chunks_keeps_default_schedule(
        self, fake_service, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The floor is 504-specific -- a 503 on the same chunk-carrying
        body keeps the unfloored schedule."""
        from nexus.db.t2 import _refreshable_client as mod

        store = _make_echo_store()
        calls: list[int] = []
        sleeps: list[float] = []

        def fake_once(method, path, **kwargs):
            calls.append(1)
            if len(calls) < 3:
                raise self._http_error(503)
            return {"ok": True}

        monkeypatch.setattr(store, "_request_once", fake_once)
        module_time(monkeypatch, mod).sleep = lambda s: sleeps.append(s)
        result = store._once_with_gateway_retry(
            "POST", "/v1/catalog/manifest/write_many",
            json={"docs": [], "collection": "docs__o__x__v1", "chunks": [{"chash": "a"}]},
        )
        assert result == {"ok": True}
        assert sleeps == list(mod._GATEWAY_RETRY_SLEEPS[:2])

    def test_504_on_non_embed_t2_route_keeps_default_schedule(
        self, fake_service, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A path outside the embed-write set (e.g. an ordinary T2 write)
        never floors, chunks or not."""
        from nexus.db.t2 import _refreshable_client as mod

        store = _make_echo_store()
        calls: list[int] = []
        sleeps: list[float] = []

        def fake_once(method, path, **kwargs):
            calls.append(1)
            if len(calls) < 3:
                raise self._http_error(504)
            return {"ok": True}

        monkeypatch.setattr(store, "_request_once", fake_once)
        module_time(monkeypatch, mod).sleep = lambda s: sleeps.append(s)
        result = store._once_with_gateway_retry(
            "POST", "/v1/memory/put", json={"chunks": [{"chash": "a"}]},
        )
        assert result == {"ok": True}
        assert sleeps == list(mod._GATEWAY_RETRY_SLEEPS[:2])

    def test_floored_wait_logs_dedicated_event(
        self, fake_service, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from structlog.testing import capture_logs

        from nexus.db.t2 import _refreshable_client as mod

        store = _make_echo_store()
        calls: list[int] = []

        def fake_once(method, path, **kwargs):
            calls.append(1)
            if len(calls) < 2:
                raise self._http_error(504)
            return {"ok": True}

        monkeypatch.setattr(store, "_request_once", fake_once)
        module_time(monkeypatch, mod).sleep = lambda s: None
        with capture_logs() as logs:
            store._once_with_gateway_retry(
                "POST", "/v1/catalog/manifest/write_many",
                json={"docs": [], "collection": "docs__o__x__v1", "chunks": [{"chash": "a"}]},
            )
        floor_events = [e for e in logs if e["event"] == "vector_gateway_retry_embed_write_504"]
        assert len(floor_events) == 1
        assert floor_events[0]["path"] == "/v1/catalog/manifest/write_many"
        assert floor_events[0]["attempt"] == 1
        assert floor_events[0]["sleep_s"] == mod._EMBED_WRITE_504_BACKOFF_FLOOR_S

    def test_exhausted_retries_raise_original_with_floor(
        self, fake_service, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Exhaustion shape (attempt count, final raise) unchanged by the floor."""
        from nexus.db.t2 import _refreshable_client as mod

        store = _make_echo_store()
        calls: list[int] = []

        def fake_once(method, path, **kwargs):
            calls.append(1)
            raise self._http_error(504)

        monkeypatch.setattr(store, "_request_once", fake_once)
        module_time(monkeypatch, mod).sleep = lambda s: None
        with pytest.raises(httpx.HTTPStatusError):
            store._once_with_gateway_retry(
                "POST", "/v1/catalog/manifest/write_many",
                json={"docs": [], "collection": "docs__o__x__v1", "chunks": [{"chash": "a"}]},
            )
        assert len(calls) == 1 + len(mod._GATEWAY_RETRY_SLEEPS)


class TestReadTimeoutSelfHeal:
    """nexus-1ytp6: prove the newly classified timeout siblings actually
    trigger the self-heal path through ``_send`` (the classifier AND the
    except tuple must both include them -- a classifier-only fix would leave
    ``_send`` re-raising before ever consulting the classifier)."""

    def test_read_timeout_triggers_selfheal_retry(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = _make_echo_store()

        real_request_once = store._request_once
        calls: list[str] = []

        def _flaky_request_once(method: str, path: str, **kwargs: Any) -> Any:
            calls.append(method)
            if len(calls) == 1:
                raise httpx.ReadTimeout("hang mid-read")
            return real_request_once(method, path, **kwargs)

        monkeypatch.setattr(store, "_request_once", _flaky_request_once)

        result = store._post("/v1/echo", {"value": "rt"}, mutates=False)

        assert result == {"echo": {"value": "rt"}}
        assert len(calls) == 2

    def test_read_timeout_on_a_write_is_not_sent_again(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """nexus-lyfv5: the engine may have applied it."""
        store = _make_echo_store()
        calls: list[str] = []

        def _always_timeout(method: str, path: str, **kwargs: Any) -> Any:
            calls.append(method)
            raise httpx.ReadTimeout("hang mid-read")

        monkeypatch.setattr(store, "_request_once", _always_timeout)

        with pytest.raises(httpx.ReadTimeout):
            store.echo_post("rt")

        assert len(calls) == 1


class TestReadTimeoutRetryOptOut:
    """nexus-y9t08 CRITICAL 1: ``retry_read_timeout=False`` is the narrow,
    per-call opt-out from ``TestReadTimeoutSelfHeal``'s self-heal-on-
    ReadTimeout default. Matches the predecessor ``HttpVectorClient``
    path's deliberate exclusion of ALL timeouts from its own retry
    classifier (``http_vector_client.py:779-784`` — "TimeoutError is
    intentionally NOT in this retry classifier"). Every OTHER exception
    this classifier retries (ConnectionResetError et al.) is UNAFFECTED
    by this flag — see the second test below."""

    def test_read_timeout_not_retried_when_opted_out(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = _make_echo_store()
        calls: list[str] = []

        def _always_timeout(method: str, path: str, **kwargs: Any) -> Any:
            calls.append(method)
            raise httpx.ReadTimeout("hang mid-read")

        monkeypatch.setattr(store, "_request_once", _always_timeout)

        with pytest.raises(httpx.ReadTimeout):
            store._post("/v1/echo", {"value": "rt"}, retry_read_timeout=False)

        # Exactly ONE attempt — the self-heal retry never fires for this
        # call. (Contrast TestReadTimeoutSelfHeal's default-True test,
        # which sees 2.)
        assert len(calls) == 1

    def test_connection_reset_still_retries_when_read_timeout_opted_out(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Narrowness guard: the opt-out is ReadTimeout-specific, not a
        blanket 'never self-heal this call' switch."""
        store = _make_echo_store()
        real_request_once = store._request_once
        calls: list[str] = []

        def _flaky(method: str, path: str, **kwargs: Any) -> Any:
            calls.append(method)
            if len(calls) == 1:
                raise ConnectionResetError("reset by peer")
            return real_request_once(method, path, **kwargs)

        monkeypatch.setattr(store, "_request_once", _flaky)

        result = store._post("/v1/echo", {"value": "rt"}, retry_read_timeout=False, mutates=False)

        assert result == {"echo": {"value": "rt"}}
        assert len(calls) == 2

    def test_default_omits_opt_out_and_still_self_heals(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every OTHER catalog/T2 call site (the overwhelming majority)
        never passes ``retry_read_timeout`` at all — confirms the default
        (omitted) preserves ``TestReadTimeoutSelfHeal``'s exact behavior,
        not just a `True` value someone could pass explicitly."""
        store = _make_echo_store()
        real_request_once = store._request_once
        calls: list[str] = []

        def _flaky(method: str, path: str, **kwargs: Any) -> Any:
            calls.append(method)
            if len(calls) == 1:
                raise httpx.ReadTimeout("hang mid-read")
            return real_request_once(method, path, **kwargs)

        monkeypatch.setattr(store, "_request_once", _flaky)

        result = store._post("/v1/echo", {"value": "rt"}, mutates=False)

        assert result == {"echo": {"value": "rt"}}
        assert len(calls) == 2


class TestLeaseGapReresolveRetry:
    """nexus-7dsgp (GH #1405 defect 1): the retry path (``_invalidate_and_reresolve``)
    must opt into the bounded lease-wait mitigation, bounded and non-stacking,
    and never for the managed-cloud URL path.

    The deep poll-loop mechanics (mid-gap flip picked up, budget exhausted
    bounded, zero real sleep) are already proven with a fake clock against
    ``discover_lease_with_wait``/``resolve_service_endpoint`` directly in
    ``tests/db/test_service_endpoint_discovery.py``. These tests instead
    prove the WIRING: that this mixin's retry path actually reaches that
    mitigation with the right, bounded budget, exactly once, and that a
    managed endpoint never touches lease discovery at all.
    """

    def test_retry_passes_bounded_wait_budget_exactly_once(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The f2qvx port-churn scenario (env-resolved, not lease-resolved,
        so this stays fast — env fills both halves and the wait mechanism
        never activates) instrumented to prove ``_invalidate_and_reresolve``
        calls ``resolve_service_endpoint`` with a bounded, nonzero
        ``wait_budget_s`` — and exactly once, not stacked."""
        from nexus.db.t2 import _refreshable_client as rc

        store = _make_echo_store()
        baseline = store.echo_get()
        assert baseline == {"echo": "get-ok"}

        old_port = fake_service.port
        _stop_fake_server(fake_service.server)
        new_server, new_port = _start_fake_server()
        attempts = 0
        while new_port == old_port and attempts < 5:
            _stop_fake_server(new_server)
            new_server, new_port = _start_fake_server()
            attempts += 1
        assert new_port != old_port
        fake_service.server = new_server
        fake_service.port = new_port
        monkeypatch.setenv("NX_SERVICE_PORT", str(new_port))

        calls: list[float] = []
        real_resolve = rc.resolve_service_endpoint

        def _capturing_resolve(*, wait_budget_s: float = 0.0, **kw: Any) -> Any:
            calls.append(wait_budget_s)
            return real_resolve(wait_budget_s=wait_budget_s, **kw)

        monkeypatch.setattr(rc, "resolve_service_endpoint", _capturing_resolve)

        result = store.echo_get()
        assert result == {"echo": "get-ok"}
        assert calls == [rc.DEFAULT_LEASE_WAIT_BUDGET_S], (
            "expected exactly one re-resolve call, with the bounded, "
            "nonzero wait budget — not the pre-fix instant-miss default "
            "(0.0) and not stacked into multiple calls"
        )
        assert 0 < rc.DEFAULT_LEASE_WAIT_BUDGET_S < 60  # sane, finite bound

    def test_managed_cloud_path_never_touches_lease_discovery(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A managed ``NX_SERVICE_URL`` endpoint retries its connection
        exactly once on a genuine outage (pre-existing dual-review H1
        behavior, unchanged) but must NEVER touch lease discovery — the
        bead's "never for the managed-cloud URL path" contract, proven via
        a poison stub that fails the test if lease discovery is ever
        reached."""
        _reset_fake_service_state()
        server, port = _start_fake_server()
        monkeypatch.setenv("NX_SERVICE_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("NX_SERVICE_TOKEN", _INITIAL_BEARER)
        monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
        monkeypatch.delenv("NX_SERVICE_PORT", raising=False)

        from nexus.db import service_endpoint

        def _poison() -> tuple[str | None, str | None]:
            raise AssertionError(
                "discover_lease must never be reached for the managed-cloud URL path"
            )

        monkeypatch.setattr(service_endpoint, "discover_lease", _poison)

        store = _make_echo_store()
        assert store.echo_get() == {"echo": "get-ok"}  # sanity: managed path works

        _stop_fake_server(server)  # permanent outage — nothing to rebind to

        with pytest.raises(Exception):  # noqa: PT011 — connection-class exception, not pinned here
            store.echo_get()
        # If discover_lease had been reached, the poison stub above would
        # have raised AssertionError instead of letting the connection
        # error propagate — reaching this point proves it was never called.


@pytest.mark.t2_tenant
class TestConstructionTimeEvidenceGate:
    """nexus-7dsgp (critic round 1 CRITICAL): T2Database is built FRESH per
    call (``mcp_infra.t2_ctx()``) — a construction landing in the
    republication gap has NO ``_send()``-retry path to fall back on (this
    IS the only resolution attempt; ``_invalidate_and_reresolve`` is never
    reached because ``_send`` is never reached). Every ``memory_delete``/
    ``memory_put``/T2Database-constructing MCP tool call in service mode
    goes through exactly this path.

    ``_resolve_endpoint_with_evidence_gate`` closes the gap, but ONLY when
    ``has_ever_resolved_lease()`` is True (positive evidence THIS process
    already resolved a lease successfully at some point) — a genuinely
    cold process (no supervisor ever, the nexus-1091 regression class)
    must keep failing fast, zero wait. These tests pin both halves at the
    STORE-CONSTRUCTION level (``base_url=None``, the full resolution
    path) — the existing om64x-style tests all pass ``base_url=`` and
    bypass ``__init__``'s resolution entirely, which is why this gap
    was not caught earlier.
    """

    def test_prior_success_construction_waits_and_recovers(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Positive evidence (a prior successful lease resolution in this
        process) + the lease is absent on the first read, then appears —
        construction must wait and pick up the republished lease. Fake
        clock injected via discover_lease_with_wait — zero real sleep."""
        from nexus.db import service_endpoint as se

        monkeypatch.delenv("NX_SERVICE_URL", raising=False)
        monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
        monkeypatch.delenv("NX_SERVICE_PORT", raising=False)
        monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)

        # Positive evidence: this process has resolved a lease before
        # (e.g. an earlier, unrelated MCP tool call in this same process).
        monkeypatch.setattr(se, "_has_ever_resolved_lease", True)

        server, port = _start_fake_server()
        try:
            calls = {"n": 0}
            real_discover = se.discover_lease

            def _flaky_discover():
                calls["n"] += 1
                if calls["n"] < 2:
                    return (None, None)
                _publish_lease(port=port, token=_INITIAL_BEARER)
                return real_discover()

            monkeypatch.setattr(se, "discover_lease", _flaky_discover)

            fc_now = {"t": 0.0}

            def _fake_sleep(s: float) -> None:
                fc_now["t"] += s

            def _fake_clock() -> float:
                return fc_now["t"]

            real_dlw = se.discover_lease_with_wait

            def _dlw_with_fake_clock(**kw):
                kw["clock"] = _fake_clock
                kw["sleep"] = _fake_sleep
                return real_dlw(**kw)

            monkeypatch.setattr(se, "discover_lease_with_wait", _dlw_with_fake_clock)

            store = _make_echo_store()  # base_url=None -- full resolution path
            assert store._base_url == f"http://127.0.0.1:{port}"
            assert calls["n"] >= 2  # missed at least once before the lease landed
        finally:
            _stop_fake_server(server)

    def test_no_prior_success_construction_fails_instantly_no_wait(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The truly-cold twin: no prior success in this process (the
        autouse fixture resets the signal before every test) — a
        construction landing in the "gap" must fail loud IMMEDIATELY
        with ZERO wait. Poisoned discover_lease_with_wait proves it is
        never reached — this is the exact shape of the nexus-1091
        regression (a genuinely-cold caller must never pay the wait)."""
        from nexus.db import service_endpoint as se

        monkeypatch.delenv("NX_SERVICE_URL", raising=False)
        monkeypatch.delenv("NX_SERVICE_HOST", raising=False)
        monkeypatch.delenv("NX_SERVICE_PORT", raising=False)
        monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)

        assert se.has_ever_resolved_lease() is False  # sanity: autouse reset ran

        real_dlw = se.discover_lease_with_wait

        def _poison_nonzero_budget(*, budget_s: float = 0.0, **kw):
            # budget_s=0.0 is the NORMAL first-attempt call every
            # resolution makes (degrades to one immediate read, no wait —
            # see discover_lease_with_wait's own docstring); only a
            # NONZERO budget signals the wait-retry mitigation actually
            # fired, which must never happen with no prior-success
            # evidence (that would reintroduce the nexus-1091 cold-start
            # stall regression).
            if budget_s > 0:
                raise AssertionError(
                    "discover_lease_with_wait must never be called with a "
                    "nonzero budget with no prior-success evidence"
                )
            return real_dlw(budget_s=budget_s, **kw)

        monkeypatch.setattr(se, "discover_lease_with_wait", _poison_nonzero_budget)

        with pytest.raises(RuntimeError, match="not resolvable"):
            _make_echo_store()  # base_url=None -- full resolution path


class TestTokenOnlyConstructionTimeEvidenceGate:
    """nexus-7dsgp (code-review round 2, item 7): the fake-clock pair
    mirroring ``TestConstructionTimeEvidenceGate`` above, but for the
    narrower ``base_url=<pinned>``, ``_token=None`` construction branch
    (``_resolve_token_only_with_evidence_gate``) — a caller that supplies
    an explicit/pre-discovered ``base_url`` (e.g. a fixture pointing at a
    fake server) but relies on the lease for the TOKEN alone. Zero tests
    exercised this branch under the evidence gate before this bead.
    """

    def test_prior_success_token_only_waits_and_recovers(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Positive evidence + the lease token is absent on the first
        read, then appears — construction must wait and pick up the
        republished token. Fake clock injected via
        discover_lease_with_wait — zero real sleep."""
        from nexus.db import service_endpoint as se

        monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)
        monkeypatch.setattr(se, "_has_ever_resolved_lease", True)

        server, port = _start_fake_server()
        try:
            calls = {"n": 0}
            real_discover = se.discover_lease

            def _flaky_discover():
                calls["n"] += 1
                if calls["n"] < 2:
                    return (None, None)
                _publish_lease(port=port, token=_INITIAL_BEARER)
                return real_discover()

            monkeypatch.setattr(se, "discover_lease", _flaky_discover)

            fc_now = {"t": 0.0}

            def _fake_sleep(s: float) -> None:
                fc_now["t"] += s

            def _fake_clock() -> float:
                return fc_now["t"]

            real_dlw = se.discover_lease_with_wait

            def _dlw_with_fake_clock(**kw):
                kw["clock"] = _fake_clock
                kw["sleep"] = _fake_sleep
                return real_dlw(**kw)

            monkeypatch.setattr(se, "discover_lease_with_wait", _dlw_with_fake_clock)

            # base_url explicitly pinned, _token omitted -- the
            # _resolve_token_only branch, NOT the full-resolution one.
            store = _make_echo_store(base_url=f"http://127.0.0.1:{port}")
            assert store._token == _INITIAL_BEARER
            assert calls["n"] >= 2  # missed at least once before the token landed
        finally:
            _stop_fake_server(server)

    def test_no_prior_success_token_only_fails_instantly_no_wait(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The truly-cold twin: no prior success — construction must fail
        loud IMMEDIATELY with ZERO wait. No HTTP server needed: token
        resolution fails at __init__ time, before any request is ever
        attempted, so the pinned base_url is never actually dialed."""
        from nexus.db import service_endpoint as se

        monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)

        assert se.has_ever_resolved_lease() is False  # sanity: autouse reset ran

        real_dlw = se.discover_lease_with_wait

        def _poison_nonzero_budget(*, budget_s: float = 0.0, **kw):
            if budget_s > 0:
                raise AssertionError(
                    "discover_lease_with_wait must never be called with a "
                    "nonzero budget with no prior-success evidence"
                )
            return real_dlw(budget_s=budget_s, **kw)

        monkeypatch.setattr(se, "discover_lease_with_wait", _poison_nonzero_budget)

        with pytest.raises(RuntimeError, match="no service token is resolvable"):
            _make_echo_store(base_url="http://127.0.0.1:1")  # never dialed


class TestPostPerRequestTimeoutOverride:
    """nexus-y9t08: ``_post`` accepts an optional per-call ``timeout=``
    override that reaches httpx's per-request timeout WITHOUT touching the
    client-wide ``_DEFAULT_TIMEOUT_S`` (30.0s) baked into ``self._client`` at
    construction. This is the primitive the combined-write path
    (``HttpCatalogClient.write_manifest_many``'s ``chunks=`` branch) uses to
    get an embed-appropriate timeout for ONE call without bumping every
    other catalog call's timeout (see ``tests/catalog/test_manifest_write_many.py``
    ``TestWriteManifestManyCombinedTimeout`` for the catalog-level pin)."""

    def test_post_with_timeout_reaches_the_request(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = _make_echo_store()
        captured: list[dict[str, Any]] = []
        real_request_once = store._request_once

        def _capturing(method: str, path: str, **kwargs: Any) -> Any:
            captured.append(kwargs)
            return real_request_once(method, path, **kwargs)

        monkeypatch.setattr(store, "_request_once", _capturing)

        result = store._post("/v1/echo", {"value": "with-timeout"}, timeout=600.0)

        assert result == {"echo": {"value": "with-timeout"}}
        assert captured[-1].get("timeout") == 600.0

    def test_post_without_timeout_omits_the_override(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The default (no ``timeout=`` kwarg at the call site) must NOT
        inject a ``timeout`` key at all — httpx then falls back to the
        client-wide default (30.0s, ``_DEFAULT_TIMEOUT_S``). Asserting
        absence, not a specific value, is what makes this non-vacuous
        against a regression that starts always passing SOME timeout
        (which would silently convert every plain call into the (b)
        blanket-bump shape the bead explicitly rejected)."""
        store = _make_echo_store()
        captured: list[dict[str, Any]] = []
        real_request_once = store._request_once

        def _capturing(method: str, path: str, **kwargs: Any) -> Any:
            captured.append(kwargs)
            return real_request_once(method, path, **kwargs)

        monkeypatch.setattr(store, "_request_once", _capturing)

        result = store._post("/v1/echo", {"value": "no-timeout"})

        assert result == {"echo": {"value": "no-timeout"}}
        assert "timeout" not in captured[-1]


class TestGetPerRequestTimeoutOverride:
    """nexus-m20mf P3 fold-in (round-2 critique finding 2): ``_get`` gains
    the SAME optional per-call ``timeout=`` override ``_post`` has carried
    since nexus-y9t08 -- previously ``_get`` had none, which was the
    self-inflicted reason ``aspect_worker._best_effort_queue_depth`` was
    left unable to share a pool while keeping its strict 2s cap (its
    ONLY read was a GET via ``HttpAspectQueue.pending_count``, before the
    table retired in nexus-hbnml)."""

    def test_get_with_timeout_reaches_the_request(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = _make_echo_store()
        captured: list[dict[str, Any]] = []
        real_request_once = store._request_once

        def _capturing(method: str, path: str, **kwargs: Any) -> Any:
            captured.append(kwargs)
            return real_request_once(method, path, **kwargs)

        monkeypatch.setattr(store, "_request_once", _capturing)

        result = store._get("/v1/echo", timeout=2.0)

        assert result == {"echo": "get-ok"}
        assert captured[-1].get("timeout") == 2.0

    def test_get_without_timeout_omits_the_override(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Asserting ABSENCE (not a specific value) -- byte-identical to
        pre-existing ``_get`` behavior for every caller that passes
        nothing, matching ``_post``'s own regression pin."""
        store = _make_echo_store()
        captured: list[dict[str, Any]] = []
        real_request_once = store._request_once

        def _capturing(method: str, path: str, **kwargs: Any) -> Any:
            captured.append(kwargs)
            return real_request_once(method, path, **kwargs)

        monkeypatch.setattr(store, "_request_once", _capturing)

        result = store._get("/v1/echo")

        assert result == {"echo": "get-ok"}
        assert "timeout" not in captured[-1]


# ── nexus-wrwb7: mint_token resolution-seam (RDR-005 2a self-minting) ───────


class TestMintTokenResolutionSeam:
    """The T2 mixin half of the DataTokenManager resolution seam.

    Regression pin: every OTHER test in this file runs with NX_MINT_TOKEN
    unset, and passed unchanged after this wiring landed -- byte-identical
    behavior for unconfigured installs is exercised implicitly by the whole
    rest of the file, not just this class.
    """

    def _reset_manager(self):
        from nexus.db.data_token import reset_data_token_manager
        reset_data_token_manager()

    def test_unconfigured_never_calls_mint(self, fake_service) -> None:
        """No NX_MINT_TOKEN -> the manager is inert; zero mint calls, and
        the static service_token path is exactly what a pre-wrwb7 install
        saw."""
        self._reset_manager()
        store = _make_echo_store()

        result = store.echo_post("no mint configured")

        assert result == {"echo": {"value": "no mint configured"}}
        assert _MINT_CALLS == 0

    def test_mint_token_configured_presents_data_token(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A configured mint_token credential mints ONCE at construction and
        the minted data token -- not the static service_token -- is what
        authenticates the echo call."""
        monkeypatch.setenv("NX_MINT_TOKEN", _MINT_CREDENTIAL)
        self._reset_manager()
        try:
            store = _make_echo_store()

            result = store.echo_post("mint configured")

            assert result == {"echo": {"value": "mint configured"}}
            assert _MINT_CALLS == 1
            assert _MINTED_DATA_TOKEN is not None
        finally:
            self._reset_manager()

    def test_401_triggers_single_remint_then_succeeds(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The cached data token is rejected server-side (simulating an
        external revoke/rotation) -- the store invalidates the manager's
        cache entry, re-mints exactly once, and the retry succeeds."""
        monkeypatch.setenv("NX_MINT_TOKEN", _MINT_CREDENTIAL)
        self._reset_manager()
        try:
            store = _make_echo_store()

            baseline = store.echo_post("before revoke")
            assert baseline == {"echo": {"value": "before revoke"}}
            assert _MINT_CALLS == 1

            global _MINTED_DATA_TOKEN
            _MINTED_DATA_TOKEN = "revoked-elsewhere"  # simulate an out-of-band rotation

            result = store.echo_post("after revoke")

            assert result == {"echo": {"value": "after revoke"}}
            assert _MINT_CALLS == 2, "expected exactly one re-mint, not zero and not a loop"
            assert _REQUEST_COUNT["POST /v1/echo"] == 3, (
                "baseline (1) + rejected retry with the stale cached token (1) "
                "+ success with the freshly re-minted token (1)"
            )
        finally:
            self._reset_manager()

    def test_non_idempotent_401_remints_once_then_succeeds(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """nexus-ig3qe: the tjvgf opt-out's 401 carve-out, full-fidelity.

        The aspect worker's table ``claim_batch`` rode ``idempotent=False``
        (the table retired in nexus-hbnml; the carve-out it motivated stands); its
        data token expires on TTL while the worker runs. A 401 there is an
        auth-layer rejection BEFORE the handler runs (nothing applied), so
        the mixin re-mints and retries exactly once even on the
        non-idempotent path — measured absent, this was 218 claim 401s in
        one day (conexus-07dz). Same revoke shape as
        ``test_401_triggers_single_remint_then_succeeds`` above, but
        through the opted-out transport."""
        monkeypatch.setenv("NX_MINT_TOKEN", _MINT_CREDENTIAL)
        self._reset_manager()
        try:
            store = _make_echo_store()

            baseline = store._post("/v1/echo", {"value": "claim 1"}, idempotent=False)
            assert baseline == {"echo": {"value": "claim 1"}}
            assert _MINT_CALLS == 1

            global _MINTED_DATA_TOKEN
            _MINTED_DATA_TOKEN = "expired-on-ttl"  # engine no longer accepts the cached token

            result = store._post("/v1/echo", {"value": "claim 2"}, idempotent=False)

            assert result == {"echo": {"value": "claim 2"}}
            assert _MINT_CALLS == 2, "expected exactly one re-mint, not zero and not a loop"
            assert _REQUEST_COUNT["POST /v1/echo"] == 3, (
                "baseline (1) + rejected attempt with the stale cached token (1) "
                "+ success with the freshly re-minted token (1)"
            )
        finally:
            self._reset_manager()

    def test_persistent_mint_rejection_fails_loud_not_silent_fallback(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """mint_token IS configured but the credential itself is bad -- this
        must surface as a typed, loud failure, never a silent fallback to
        the static service_token (a half-provisioned install must be
        visible, not masked)."""
        from nexus.db.data_token import DataTokenMintError

        monkeypatch.setenv("NX_MINT_TOKEN", "wrong-credential")
        self._reset_manager()
        try:
            with pytest.raises(DataTokenMintError):
                _make_echo_store()
            assert _MINT_CALLS == 1
        finally:
            self._reset_manager()


class TestSharedSSLContext:
    """Latency fix (2026-08-21, direct instruction, not a bead): every
    ``httpx.Client()`` this mixin constructs eagerly builds its OWN
    ``ssl.SSLContext`` at construction time (``HTTPTransport.__init__`` ->
    ``httpx.create_ssl_context()`` -> ``ssl.create_default_context()``),
    UNCONDITIONALLY -- even for a plain ``http://`` ``base_url`` where TLS
    is never used. Measured before this fix: ``nx_answer`` builds 8 T2
    domain stores x 5 separate ``T2Database`` constructions = 40
    ``httpx.Client()``s per call, and ~90% of a ~0.4s steady-state call was
    this redundant SSL-context construction (40 raw
    ``ssl.create_default_context()`` calls measured at 0.347s; 40
    ``httpx.Client()`` constructions at 0.410s; the same 40 constructions
    sharing one pre-built context measured at 0.025s).

    Property under test: the underlying SSL context is built EXACTLY ONCE
    PER PROCESS, shared across every ``RefreshableHttpStoreMixin``-backed
    store -- not a timing number (this codebase already has one flaky
    timing assertion causing trouble;
    ``test_orchestration_has_no_blocking_calls`` in
    ``tests/test_nx_answer.py`` is explicitly out of scope for this fix).
    """

    def test_ssl_context_built_once_across_many_stores(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from nexus.db.t2 import bearer_transport, shared_ssl

        # Cold-cache state -- deterministic regardless of test order or
        # this module's own import history (the cache is process/module
        # -global by design, so a prior test in the same session must not
        # leave this test seeing a pre-warmed cache).
        monkeypatch.setattr(shared_ssl, "_slot", None)
        monkeypatch.setattr(bearer_transport, "_slot", None)
        # A bearer-carrying store builds its client on the bearer context (nexus-ec37o: certifi's bundle plus
        # network.ca_bundle of config.yml, nothing from the environment), so it is that context's builds
        # that are counted. Pinned to no extra bundle so the test does not depend on the ambient config.
        monkeypatch.setattr(bearer_transport, "network_settings", lambda: bearer_transport.NetworkSettings("", ""))

        builds: list[str] = []
        real_build_context = bearer_transport._build_context

        def _counting_build_context(ca_bundle: str) -> ssl.SSLContext:
            builds.append(ca_bundle)
            return real_build_context(ca_bundle)

        monkeypatch.setattr(bearer_transport, "_build_context", _counting_build_context)

        for _ in range(5):
            _make_echo_store(base_url="http://127.0.0.1:1", _token="tok")

        assert len(builds) == 1, (
            f"expected the bearer SSL context to be built exactly once "
            f"across 5 RefreshableHttpStoreMixin-backed store constructions "
            f"(one shared, process-wide SSL context); it was built {len(builds)} "
            f"times -- each store is still building its own"
        )

    def test_shared_context_is_the_same_object_across_stores(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Stronger than the call-count assertion above: every store's
        underlying ``httpx.Client`` must be handed the IDENTICAL
        ``ssl.SSLContext`` object (``is``, not just equal config) -- this
        is what actually eliminates the redundant construction cost, and
        it is the concurrency-relevant property (one immutable object read
        by many clients, never rebuilt or mutated per-store)."""
        from nexus.db.t2 import bearer_transport, shared_ssl

        monkeypatch.setattr(shared_ssl, "_slot", None)
        monkeypatch.setattr(bearer_transport, "_slot", None)

        stores = [_make_echo_store(base_url="http://127.0.0.1:1", _token="tok") for _ in range(3)]

        contexts = {id(store._client._transport._pool._ssl_context) for store in stores}
        assert len(contexts) == 1, (
            "expected every store's httpx.Client to share the identical "
            "ssl.SSLContext object; found "
            f"{len(contexts)} distinct objects across {len(stores)} stores"
        )


class TestSharedClient:
    """nexus-m20mf P3: additive shared-client injection through
    ``RefreshableHttpStoreMixin`` (design record T2
    nexus/design-nexus-m20mf-single-t2-transport [24553], option A).

    A caller holding a pre-built ``httpx.Client`` (via
    ``nexus.db.t2._refreshable_client.build_shared_t2_client()``) can pass
    it as ``client=`` to any mixin-backed store's constructor and get one
    shared connection pool instead of one-per-store. NOT a naive shared
    ``httpx.BaseTransport`` -- ``httpx.Client.close()`` closes its own
    transport, so sharing a bare transport across independently-closed
    ``Client`` instances would break every sibling the moment the first
    one closes (the design record's "risks" section, and the reason this
    mixin shares the whole ``Client`` and tracks ownership via
    ``_owns_client`` instead).
    """

    def test_default_construction_unchanged(self) -> None:
        """``client=None`` (the default -- every pre-existing caller) is
        byte-identical to construction before this kwarg existed: the
        store builds and OWNS its own ``httpx.Client``, and ``close()``
        actually closes it."""
        store = _make_echo_store(base_url="http://127.0.0.1:1", _token="tok")

        assert store._owns_client is True
        assert isinstance(store._client, httpx.Client)
        assert not store._client.is_closed

        store.close()

        assert store._client.is_closed, (
            "a default-constructed store's close() must still close its "
            "own httpx.Client -- this is the pre-existing contract and "
            "must not regress under the additive client= kwarg"
        )

    def test_client_with_non_default_timeout_raises(self) -> None:
        """``client=`` and a non-default ``timeout=`` together must fail
        loud (code-review Suggestion) -- an injected client's OWN baked-in
        timeout always wins, so silently accepting both would mean the
        caller's ``timeout=`` is quietly ignored with no signal at all.
        CAN FAIL: removing the raise (accepting both silently) makes this
        test fail on the missing ``pytest.raises``."""
        from nexus.db.t2._refreshable_client import (
            _DEFAULT_TIMEOUT_S,
            build_shared_t2_client,
        )

        shared = build_shared_t2_client()
        try:
            with pytest.raises(ValueError, match="timeout"):
                _make_echo_store(
                    base_url="http://127.0.0.1:1", _token="tok",
                    client=shared, timeout=_DEFAULT_TIMEOUT_S + 5.0,
                )
        finally:
            shared.close()

    def test_client_with_default_timeout_does_not_raise(self) -> None:
        """A caller passing ``client=`` WITHOUT an explicit ``timeout=``
        (the overwhelming majority shape -- e.g. every ``T2Database``
        domain store) must not be affected: the mixin's own
        ``timeout: float = _DEFAULT_TIMEOUT_S`` default equals the
        sentinel exactly, so no conflict is ever raised for the common
        case."""
        from nexus.db.t2._refreshable_client import build_shared_t2_client

        shared = build_shared_t2_client()
        try:
            store = _make_echo_store(base_url="http://127.0.0.1:1", _token="tok", client=shared)
            assert store._client is shared
        finally:
            shared.close()

    def test_injected_client_is_not_closed_by_store_close(self) -> None:
        """The OWNER of an injected client is whoever built and passed it
        in, never the store it was injected into. Falsify by removing the
        ``_owns_client`` guard from ``close()``: this test then fails
        because the second store's request after the first ``close()``
        would hit a closed client."""
        from nexus.db.t2._refreshable_client import build_shared_t2_client

        shared = build_shared_t2_client()
        store = _make_echo_store(base_url="http://127.0.0.1:1", _token="tok", client=shared)

        assert store._owns_client is False

        store.close()

        assert not shared.is_closed, (
            "close() on a store constructed with an injected client must "
            "be a no-op for that client -- only the injecting caller owns "
            "closing it"
        )

        # The shared client is still fully usable after the store's close()
        # -- proof this is not just "is_closed lies", but the pool itself
        # survived.
        shared.close()
        assert shared.is_closed

    def test_stores_share_one_pool_when_injected(self) -> None:
        """Multiple stores constructed with the SAME injected client must
        reference the IDENTICAL ``httpx.Client`` object (``is``, not just
        equal config) -- this is what actually collapses N pools to 1,
        the property ``test_shared_context_is_the_same_object_across_stores``
        already pins for the SSL context this mechanism builds on."""
        from nexus.db.t2._refreshable_client import build_shared_t2_client

        shared = build_shared_t2_client()
        stores = [
            _make_echo_store(base_url="http://127.0.0.1:1", _token="tok", client=shared)
            for _ in range(3)
        ]

        try:
            client_ids = {id(s._client) for s in stores}
            assert client_ids == {id(shared)}, (
                f"expected all 3 stores to share the identical injected "
                f"httpx.Client; found {len(client_ids)} distinct client "
                f"objects across {len(stores)} stores"
            )
            assert all(s._owns_client is False for s in stores)
        finally:
            shared.close()

    def test_auth_headers_still_per_request_under_a_shared_client(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A shared client is deliberately headerless (no ``headers=`` at
        construction, same reasoning as the mixin's own per-store client)
        -- ``_auth_headers()`` must still build the tenant/auth headers
        FRESH per request from each STORE's own state, never from anything
        baked into the shared transport. Two stores, two different
        tenants, one shared client: each request must carry ITS OWN
        store's tenant, in call order -- proof headers never leak or get
        pinned to whichever store happened to construct the client."""
        from nexus.db.t2._refreshable_client import build_shared_t2_client

        base_url = f"http://127.0.0.1:{fake_service.port}"
        shared = build_shared_t2_client()
        store_a = _make_echo_store(base_url=base_url, tenant="tenant-a", _token=_VALID_BEARER, client=shared)
        store_b = _make_echo_store(base_url=base_url, tenant="tenant-b", _token=_VALID_BEARER, client=shared)

        try:
            store_a.echo_post("from-a")
            store_b.echo_post("from-b")
            store_a.echo_get()

            assert _RECEIVED_TENANTS == ["tenant-a", "tenant-b", "tenant-a"], (
                f"expected each request to carry its OWN store's tenant "
                f"header under a shared client; server recorded "
                f"{_RECEIVED_TENANTS}"
            )
        finally:
            shared.close()

    def test_pool_limits_are_pinned_not_httpx_defaults(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``build_shared_t2_client()`` must set EXPLICIT ``httpx.Limits``
        rather than inherit httpx's own defaults (100 connections / 20
        keepalive) -- the design record's risk note: an unbounded shared
        pool defers connection-pool exhaustion to a surprising place
        instead of a deliberately chosen, tested bound.

        Behavioral check (code-review Suggestion): asserts on the
        ``httpx.Limits`` OBJECT actually passed to ``httpx.Client(...)``,
        not on httpx's private ``_transport._pool`` attributes -- fragile
        against httpx internals moving within the pinned version range.
        The companion ``test_shared_client_pool_exhaustion_raises_pool_
        timeout_not_hang`` already proves the limit is functionally real
        end-to-end; this test only needs to prove build_shared_t2_client()
        actually PASSES pinned values rather than silently omitting
        ``limits=`` and falling back to httpx's own defaults."""
        from nexus.db.t2._refreshable_client import (
            _SHARED_CLIENT_LIMITS,
            build_shared_t2_client,
        )

        captured_limits: list[httpx.Limits | None] = []
        orig_init = httpx.Client.__init__

        def _capturing_init(self: httpx.Client, *args: Any, **kwargs: Any) -> None:
            captured_limits.append(kwargs.get("limits"))
            orig_init(self, *args, **kwargs)

        monkeypatch.setattr(httpx.Client, "__init__", _capturing_init)

        shared = build_shared_t2_client()
        try:
            assert len(captured_limits) == 1
            passed = captured_limits[0]
            assert passed is not None, (
                "build_shared_t2_client() constructed httpx.Client() with "
                "no limits= at all -- falls back to httpx's own 100/20 "
                "defaults instead of the pinned, tested bound"
            )
            assert passed == _SHARED_CLIENT_LIMITS
            assert passed.max_connections == 16
            assert passed.max_keepalive_connections == 8
            assert passed.keepalive_expiry == 20.0  # below the engine's 30 s idle reaper
            # The whole point: pinned, not whatever httpx ships as default.
            assert passed != httpx.Limits()
        finally:
            shared.close()

    def test_shared_client_pool_exhaustion_raises_pool_timeout_not_hang(
        self, fake_service
    ) -> None:
        """Local connection-pool exhaustion on a SHARED client must
        surface as a loud, immediate ``httpx.PoolTimeout`` -- never a
        hang, and never a silent retry (``PoolTimeout`` is deliberately
        excluded from ``_is_retryable_endpoint_error``, pinned separately
        by ``test_pool_timeout_is_not_retryable`` above; this test proves
        the end-to-end behavior through two stores actually sharing one
        exhausted pool, not just the classifier function in isolation).

        Mechanism: a client with ``max_connections=1`` shared by two
        stores. Store A's request is held open server-side (via the
        ``_HOLD_ECHO_EVENT`` seam) so it never releases its one pool slot;
        store B's request on the SAME client must then fail fast once the
        client's own (short, test-only) pool timeout elapses -- bounded
        well below this test's own timeout, so a regression that turns
        this into a hang fails LOUD (a stuck join, not silence)."""
        global _HOLD_ECHO_EVENT, _ECHO_ENTERED_EVENT

        entered = threading.Event()
        hold = threading.Event()
        _ECHO_ENTERED_EVENT = entered
        _HOLD_ECHO_EVENT = hold

        base_url = f"http://127.0.0.1:{fake_service.port}"
        shared = httpx.Client(
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
            timeout=httpx.Timeout(5.0, pool=0.3),
        )
        store_a = _make_echo_store(base_url=base_url, _token=_VALID_BEARER, client=shared)
        store_b = _make_echo_store(base_url=base_url, _token=_VALID_BEARER, client=shared)

        holder_thread = threading.Thread(target=lambda: store_a.echo_post("hold-me"), daemon=True)
        try:
            holder_thread.start()
            # Wait for store A's request to actually reach the server and
            # check out the pool's ONLY connection slot -- deterministic
            # handshake, not a sleep-and-hope.
            assert entered.wait(timeout=5.0), (
                "store A's held request never reached the fake server -- "
                "test setup is broken, not the property under test"
            )

            with pytest.raises(httpx.PoolTimeout):
                store_b.echo_get()
        finally:
            hold.set()  # release store A's held request
            holder_thread.join(timeout=5.0)
            assert not holder_thread.is_alive(), (
                "holder thread did not finish after releasing the hold -- "
                "would otherwise leak a background thread across tests"
            )
            shared.close()

    def test_realistic_concurrency_at_flush_bound_never_hits_pool_limit(
        self,
    ) -> None:
        """nexus-m20mf P3 fold-in (critic item C3): at the REAL indexer
        concurrency bound (``indexer.FLUSH_CONCURRENCY``, currently 3 --
        the empirical ChunkBatcher flush-worker count, ``min(3,
        QUOTAS.MAX_CONCURRENT_WRITES)``), a client using the PRODUCTION
        pinned limits (``_SHARED_CLIENT_LIMITS``, ``max_connections=16``)
        never exhausts -- 3 concurrent connections comfortably fit in 16
        slots. This is "impossible by construction" at the realistic
        bound, not merely untested: a future regression that shrank
        ``_SHARED_CLIENT_MAX_CONNECTIONS`` below ``FLUSH_CONCURRENCY``
        would fail this test."""
        from nexus.db.t2._refreshable_client import _SHARED_CLIENT_LIMITS
        from nexus.indexer import FLUSH_CONCURRENCY

        assert FLUSH_CONCURRENCY < _SHARED_CLIENT_LIMITS.max_connections, (
            "the real indexer flush concurrency must stay comfortably "
            "under the shared client's pinned pool size -- if this ever "
            "fails, the 'impossible by construction' claim below no "
            "longer holds and the pool-exhaustion path needs revisiting"
        )

        server, port = _start_threaded_fake_server()
        try:
            base_url = f"http://127.0.0.1:{port}"
            shared = httpx.Client(
                limits=_SHARED_CLIENT_LIMITS, timeout=httpx.Timeout(5.0, pool=2.0),
            )
            try:
                stores = [
                    _make_echo_store(base_url=base_url, _token=_VALID_BEARER, client=shared)
                    for _ in range(FLUSH_CONCURRENCY)
                ]
                errors: list[BaseException] = []

                def _run(s: Any) -> None:
                    try:
                        s.echo_post("concurrent-flush-worker")
                    except BaseException as exc:  # noqa: BLE001 — captured for the assertion below, not swallowed
                        errors.append(exc)

                threads = [threading.Thread(target=_run, args=(s,)) for s in stores]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=10.0)
                    assert not t.is_alive(), "a flush-bound-concurrency request hung"

                assert errors == [], (
                    f"expected zero errors at the real FLUSH_CONCURRENCY "
                    f"={FLUSH_CONCURRENCY} against a 16-slot pool; got "
                    f"{errors!r}"
                )
            finally:
                shared.close()
        finally:
            _stop_fake_server(server)

    def test_pool_exhaustion_beyond_production_limit_is_caught_not_crashed(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """nexus-m20mf P3 fold-in (critic item C3, code-review test gap):
        push CONCURRENCY deliberately PAST the production pool size (16)
        through the ACTUAL best-effort hook-failure recording path
        (``hook_registry._persist_hook_failure`` -> ``mcp_infra.t2_ctx()``)
        and confirm the documented conclusion end to end: a
        ``PoolTimeout`` on this path is CAUGHT and logged
        (``hook_failure_persist_dropped``), never propagated to the
        caller and never a hang -- exactly the existing best-effort
        contract this function already carries for every OTHER persist
        failure mode, extended here to the shared-client-under-real-
        contention case the critic named.

        Code-review test gap fix: the fake server previously had NO route
        for ``/v1/telemetry/hook_failures/record`` (the real endpoint this
        path calls), so every request 404'd IMMEDIATELY -- fast enough
        that the excess concurrent callers never actually had to queue for
        a connection, and the caught exception was an ``HTTPStatusError``
        from the 404, not a ``PoolTimeout`` from real contention. The test
        passed with the shared-client mechanism reverted entirely (it
        never even exercised the pool). Fixed two ways: (1) a real route
        that SLEEPS before responding, so accepted connections stay
        checked out long enough for the pool to genuinely run out; (2) a
        PROBE phase that calls the underlying telemetry-store method
        DIRECTLY (bypassing ``_persist_hook_failure``'s swallow) so the
        test can assert on the ACTUAL exception type -- ``httpx.PoolTimeout``
        specifically, not merely "some exception".

        Mechanism: ``max_connections`` set BELOW the concurrency this test
        drives (not the full 16, to keep the test fast and deterministic
        rather than needing 17+ real threads) -- the PROPERTY under test
        (PoolTimeout is caught, not crashed) does not depend on the exact
        pool size, only on PoolTimeout actually firing under contention."""
        global _HOOK_FAILURE_RECORD_DELAY_S
        import nexus.hook_registry as hook_registry_mod
        from nexus.mcp_infra import t2_ctx, use_shared_t2_client_for_index_run

        server, port = _start_threaded_fake_server()
        try:
            monkey_env = {
                "NX_SERVICE_HOST": "127.0.0.1",
                "NX_SERVICE_PORT": str(port),
                "NX_SERVICE_TOKEN": _VALID_BEARER,
            }
            saved_env = {k: os.environ.get(k) for k in monkey_env}
            saved_url = os.environ.pop("NX_SERVICE_URL", None)
            os.environ.update(monkey_env)
            # Held long enough (0.6s) that a 0.3s pool timeout cannot be
            # outlasted by a connection freeing up mid-wait -- deterministic,
            # not a race against real network/server latency.
            _HOOK_FAILURE_RECORD_DELAY_S = 0.6
            try:
                n_concurrent = 6  # deliberately > max_connections=2

                # ── Phase 1: PROBE -- direct, unwrapped call, real exception type ──
                probe_pool = httpx.Client(
                    limits=httpx.Limits(max_connections=2, max_keepalive_connections=2),
                    timeout=httpx.Timeout(5.0, pool=0.3),
                )
                probe_errors: list[BaseException] = []

                def _probe(i: int) -> None:
                    try:
                        with t2_ctx(client=probe_pool) as t2:
                            t2.telemetry.record_hook_failure(
                                doc_id=f"probe-{i}", collection="code__test",
                                hook_name="stress_test_probe", error="boom",
                                chain="single",
                            )
                    except BaseException as exc:  # noqa: BLE001 — captured to assert its TYPE below, not swallowed
                        probe_errors.append(exc)

                try:
                    threads = [threading.Thread(target=_probe, args=(i,)) for i in range(n_concurrent)]
                    for t in threads:
                        t.start()
                    for t in threads:
                        t.join(timeout=10.0)
                        assert not t.is_alive(), "probe phase hung"
                finally:
                    probe_pool.close()

                pool_timeouts = [e for e in probe_errors if isinstance(e, httpx.PoolTimeout)]
                assert pool_timeouts, (
                    f"expected at least one REAL httpx.PoolTimeout among the "
                    f"{n_concurrent} unwrapped probe calls against a "
                    f"max_connections=2 pool holding each connection 0.6s "
                    f"(pool timeout 0.3s) -- got {probe_errors!r}. If this "
                    f"list is empty, the harness is not actually exercising "
                    f"pool exhaustion (e.g. the delay route regressed to an "
                    f"instant 404), which would make the wrapped assertion "
                    f"below pass for the wrong reason."
                )
                assert all(
                    isinstance(e, httpx.PoolTimeout) for e in probe_errors
                ), f"expected every probe error to be httpx.PoolTimeout specifically; got {[type(e).__name__ for e in probe_errors]}"

                # ── Phase 2: the ACTUAL best-effort wrapper never propagates ──
                small_pool = httpx.Client(
                    limits=httpx.Limits(max_connections=2, max_keepalive_connections=2),
                    timeout=httpx.Timeout(5.0, pool=0.3),
                )
                errors: list[BaseException] = []
                completed: list[int] = []

                def _record(i: int) -> None:
                    try:
                        hook_registry_mod._persist_hook_failure(
                            doc_id=f"doc-{i}", collection="code__test",
                            hook_name="stress_test_hook", error="boom",
                            chain="single",
                        )
                        completed.append(i)
                    except BaseException as exc:  # noqa: BLE001 — best-effort function must never raise; captured to PROVE it, not to swallow a real bug
                        errors.append(exc)

                # Instrumented so a REVERTED sharing mechanism (each
                # _persist_hook_failure call building its own unshared
                # client instead of picking up small_pool via
                # current_index_run_t2_client()) is caught here too: with
                # 6 independent unshared clients there is no pool
                # contention at all, every call succeeds trivially, and
                # `errors == []` below would pass for the WRONG reason
                # (code-review test-gap class) unless this also asserts
                # genuine sharing happened.
                client_construction_tally: list[int] = []
                orig_client_init = httpx.Client.__init__

                def _counting_client_init(self: httpx.Client, *args: Any, **kwargs: Any) -> None:
                    client_construction_tally.append(1)
                    orig_client_init(self, *args, **kwargs)

                monkeypatch.setattr(httpx.Client, "__init__", _counting_client_init)
                try:
                    with use_shared_t2_client_for_index_run(small_pool):
                        threads = [
                            threading.Thread(target=_record, args=(i,))
                            for i in range(n_concurrent)
                        ]
                        for t in threads:
                            t.start()
                        for t in threads:
                            t.join(timeout=10.0)
                            assert not t.is_alive(), (
                                "a hook-failure record under pool contention "
                                "hung instead of failing loud+caught"
                            )
                finally:
                    monkeypatch.undo()
                    small_pool.close()

                assert client_construction_tally == [], (
                    f"expected ZERO additional httpx.Client() constructions "
                    f"during phase 2 -- all {n_concurrent} concurrent "
                    f"_persist_hook_failure calls must share small_pool via "
                    f"current_index_run_t2_client(), not build their own; "
                    f"got {len(client_construction_tally)}, meaning the "
                    f"sharing mechanism was NOT actually exercised and the "
                    f"errors==[] assertion below would be vacuous (no real "
                    f"contention occurred)"
                )
                assert errors == [], (
                    f"_persist_hook_failure must NEVER propagate -- it is "
                    f"documented best-effort, and this is exactly the "
                    f"contention shape (shared client, more concurrent "
                    f"callers than pool slots, PROVEN above to actually "
                    f"raise httpx.PoolTimeout) that must degrade to a "
                    f"caught, logged drop rather than a crash. Got: {errors!r}"
                )
                # Every call site completed (either it actually persisted,
                # or it hit PoolTimeout and was silently caught) --
                # "completed" here means "the function returned", the whole
                # point of best-effort.
                assert len(completed) == n_concurrent
            finally:
                _HOOK_FAILURE_RECORD_DELAY_S = 0.0
                for k, v in saved_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
                if saved_url is not None:
                    os.environ["NX_SERVICE_URL"] = saved_url
        finally:
            _stop_fake_server(server)


# ── nexus-umue1: the 401 data-token re-mint is single-flighted + bounded ────
# (prophylactic port of nexus-r0d37 defect 2's T1 guard to the shared
# DataTokenManager -- T1's own tests are
# tests/db/test_http_scratch_store.py::TestRemintSingleFlight). Both guards
# now live in DataTokenManager itself (invalidate_if_current /
# mark_remint_futile / clear_remint_futile, tests/db/test_data_token.py),
# because T2's nine Http*Store instances (and T3) share ONE cached token per
# (base_url, tenant) key through that one manager -- these tests pin the
# CLIENT-SIDE wiring at both 401 call sites this mixin has: the general
# retry path (_send's idempotent branch, "site b") and the tjvgf/ig3qe
# non-idempotent carve-out (_send's ``idempotent=False`` branch, "site a").
#
# T1 MEASURED its own numbers rather than reasoning about them (the bead's
# own docstring corrects an earlier wrong-emphasis reading); these tests do
# the same for T2's shape rather than assuming T1's numbers transfer
# unchanged -- T2 layers invalidate_if_current on top of
# DataTokenManager.bearer_for's PRE-EXISTING _mint_guarded flock, which is a
# different coalescing mechanism than T1's own per-instance lock.


class TestRemintSingleFlight:
    """nexus-umue1."""

    def _reset_manager(self) -> None:
        from nexus.db.data_token import reset_data_token_manager

        reset_data_token_manager()

    def _configured_store(self, monkeypatch: pytest.MonkeyPatch) -> Any:
        """An UNPINNED echo store against the module fake service, with a
        mint_token credential configured -- ctor mints exactly once."""
        monkeypatch.setenv("NX_MINT_TOKEN", _MINT_CREDENTIAL)
        self._reset_manager()
        return _make_echo_store()

    # ── site (b): the general idempotent retry path ─────────────────────

    def test_staggered_401s_remint_exactly_once(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Discriminates the FUTILITY guard: N SEQUENTIAL calls that all
        401 regardless of bearer (the server 401s unconditionally --
        models a stale-session-shaped 401 no re-mint can fix) must
        re-mint only on the FIRST one.

        Mutation check: removing the ``self._futile.get(key)``
        short-circuit at the top of
        ``DataTokenManager.invalidate_if_current`` makes this test fail
        (every call would re-mint, 4 mints instead of 1) while
        test_concurrent_401s_remint_bounded below keeps passing.
        """
        global _ALWAYS_401
        try:
            store = self._configured_store(monkeypatch)
            baseline = _MINT_CALLS
            assert baseline == 1, "ctor mints exactly one bearer"

            _ALWAYS_401 = True
            for i in range(4):
                with pytest.raises(httpx.HTTPStatusError):
                    store.echo_post(f"call-{i}")

            assert _MINT_CALLS == baseline + 1, (
                f"4 staggered 401s must re-mint exactly ONCE (saw "
                f"{_MINT_CALLS - baseline} re-mints)"
            )
        finally:
            _ALWAYS_401 = False
            self._reset_manager()

    def test_concurrent_401s_remint_bounded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Discriminates the SINGLE-FLIGHT compare
        (``invalidate_if_current``'s ``cached.token != sent_token``
        check): N genuinely concurrent 401s against a THREADED fake
        server must not each independently invalidate-and-remint.

        Mutation check: replacing that compare with an unconditional pop
        makes this test fail (every thread invalidates its own sent
        token before checking, so the mint count scales with thread
        count) while test_staggered_401s_remint_exactly_once above keeps
        passing (its guard is the OTHER one).

        Arrival is made deterministic by an _ArrivalGate (nexus-hddw2):
        the fake server holds every /v1/echo request carrying the
        original stale bearer until all threads_n of them have arrived,
        then releases them together, so the N callers are concurrent BY
        CONSTRUCTION -- the client-side threading.Barrier below only
        needs to get all N threads INTO their call() bodies, not have
        them race the (already-threaded) server unaided.
        """
        global _ALWAYS_401, _ARRIVAL_GATE, _ARRIVAL_GATE_BEARER
        threads_n = 7
        server, port = _start_threaded_fake_server()
        try:
            monkeypatch.setenv("NX_SERVICE_HOST", "127.0.0.1")
            monkeypatch.setenv("NX_SERVICE_PORT", str(port))
            monkeypatch.setenv("NX_SERVICE_TOKEN", _VALID_BEARER)
            monkeypatch.delenv("NX_SERVICE_URL", raising=False)
            _reset_fake_service_state()
            store = self._configured_store(monkeypatch)
            baseline = _MINT_CALLS
            assert baseline == 1

            _ALWAYS_401 = True
            _ARRIVAL_GATE_BEARER = f"Bearer {store._token}"
            gate = _ArrivalGate(threads_n)
            _ARRIVAL_GATE = gate

            failures: list[BaseException] = []
            barrier = threading.Barrier(threads_n)

            def call() -> None:
                barrier.wait(timeout=10)
                try:
                    store.echo_post("storm")
                except httpx.HTTPStatusError:
                    pass  # every call 401s by construction; the COUNT is the assertion
                except BaseException as exc:  # noqa: BLE001 — surfaced below, never swallowed
                    failures.append(exc)

            threads = [threading.Thread(target=call) for _ in range(threads_n)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)

            # Non-vacuity (hddw2 critic pass): timed_out is only set inside the
            # gate's wait, so a gate that never engaged (a path or bearer match
            # gone stale) would leave it False and this test would pass on
            # scheduling luck again. Every held request must have arrived.
            assert gate._count >= gate.n, (
                f"the arrival gate saw {gate._count} of {gate.n} stale-bearer "
                f"requests: they never reached it, so this run proved nothing "
                f"about concurrent 401s"
            )
            assert not gate.timed_out, (
                f"arrival gate timed out after {gate.timeout}s: only "
                f"{gate.arrived_at_timeout}/{threads_n} concurrent requests "
                f"carrying the stale bearer arrived -- box too loaded to "
                f"produce genuine concurrency, or a client-side regression "
                f"stopped a caller from ever sending the original bearer"
            )
            assert not failures, f"unexpected non-401 failures: {failures}"
            assert all(not t.is_alive() for t in threads), "a worker thread hung"
            assert _MINT_CALLS == baseline + 1, (
                f"{threads_n} concurrent 401s must re-mint exactly ONCE "
                f"(saw {_MINT_CALLS - baseline} re-mints)"
            )
        finally:
            _ALWAYS_401 = False
            _ARRIVAL_GATE = None
            _ARRIVAL_GATE_BEARER = None
            self._reset_manager()
            _stop_fake_server(server)

    def test_futility_clears_once_a_call_stops_returning_401(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The skip lasts exactly as long as the condition: once a call
        stops 401ing, the NEXT genuine 401 (an out-of-band revoke) must
        re-mint normally again, never staying stuck futile forever."""
        global _ALWAYS_401, _MINTED_DATA_TOKEN
        try:
            store = self._configured_store(monkeypatch)

            _ALWAYS_401 = True
            with pytest.raises(httpx.HTTPStatusError):
                store.echo_post("first")
            after_first = _MINT_CALLS
            assert after_first == 2, "the first 401 must attempt the re-mint heal"

            with pytest.raises(httpx.HTTPStatusError):
                store.echo_post("second")
            assert _MINT_CALLS == after_first, "a known-futile re-mint must decline, not fire again"

            _ALWAYS_401 = False
            result = store.echo_post("healed")
            assert result == {"echo": {"value": "healed"}}

            _MINTED_DATA_TOKEN = "revoked-elsewhere"  # a genuine out-of-band rotation
            result2 = store.echo_post("after revoke")
            assert result2 == {"echo": {"value": "after revoke"}}
            assert _MINT_CALLS == after_first + 1, "a genuine post-heal 401 must re-mint"
        finally:
            _ALWAYS_401 = False
            self._reset_manager()

    # ── site (a): the tjvgf/ig3qe non-idempotent 401 carve-out ──────────

    def test_non_idempotent_staggered_401s_remint_exactly_once(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The SAME futility guard applies to the ``idempotent=False``
        carve-out (nexus-ig3qe) -- the aspect-worker claim path that
        motivated that carve-out is exactly the kind of long-running,
        many-call-in-a-row caller a stale-session storm would hit."""
        global _ALWAYS_401
        try:
            store = self._configured_store(monkeypatch)
            baseline = _MINT_CALLS
            assert baseline == 1

            _ALWAYS_401 = True
            for i in range(4):
                with pytest.raises(httpx.HTTPStatusError):
                    store._post("/v1/echo", {"value": f"claim-{i}"}, idempotent=False)

            assert _MINT_CALLS == baseline + 1, (
                f"4 staggered non-idempotent 401s must re-mint exactly ONCE "
                f"(saw {_MINT_CALLS - baseline} re-mints)"
            )
        finally:
            _ALWAYS_401 = False
            self._reset_manager()

    def test_non_idempotent_futility_clears_on_heal(
        self, fake_service, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        global _ALWAYS_401
        try:
            store = self._configured_store(monkeypatch)

            _ALWAYS_401 = True
            with pytest.raises(httpx.HTTPStatusError):
                store._post("/v1/echo", {"value": "claim-1"}, idempotent=False)
            after_first = _MINT_CALLS
            assert after_first == 2

            with pytest.raises(httpx.HTTPStatusError):
                store._post("/v1/echo", {"value": "claim-2"}, idempotent=False)
            assert _MINT_CALLS == after_first

            _ALWAYS_401 = False
            result = store._post("/v1/echo", {"value": "claim-3"}, idempotent=False)
            assert result == {"echo": {"value": "claim-3"}}
        finally:
            _ALWAYS_401 = False
            self._reset_manager()

    # ── guard scope: unconfigured / pinned instances see NO behavior change ──

    def test_unconfigured_install_never_touches_the_guard(
        self, fake_service, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """No mint_token configured -> the guard never engages; a
        persistent 401 propagates on every call, exactly as it always
        has (pre-existing, un-mint-related behavior, unaffected by
        nexus-umue1)."""
        global _ALWAYS_401
        self._reset_manager()
        try:
            store = _make_echo_store()
            _ALWAYS_401 = True
            for i in range(3):
                with pytest.raises(httpx.HTTPStatusError):
                    store.echo_post(f"call-{i}")
            assert _MINT_CALLS == 0
        finally:
            _ALWAYS_401 = False
            self._reset_manager()

    def test_pinned_token_store_never_touches_the_guard(
        self, fake_service, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A test-fixture-pinned ``_token`` never applies the data-token
        override (see ``_apply_data_token_override``), so the guard must
        not engage for it either -- both halves pinned means a 401 is
        simply not recoverable and raises immediately (pre-existing
        behavior)."""
        monkeypatch.setenv("NX_MINT_TOKEN", _MINT_CREDENTIAL)
        self._reset_manager()
        global _ALWAYS_401
        try:
            store = _make_echo_store(
                base_url=f"http://127.0.0.1:{os.environ['NX_SERVICE_PORT']}",
                _token=_VALID_BEARER,
            )
            _ALWAYS_401 = True
            with pytest.raises(RuntimeError, match="cannot self-heal"):
                store.echo_post("pinned")
            assert _MINT_CALLS == 0, "a fully pinned store never touches the mint manager"
        finally:
            _ALWAYS_401 = False
            self._reset_manager()

    def test_futile_mark_lands_on_the_original_key_when_base_url_drifts_mid_retry(
        self, fake_service, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """CRE Significant (nexus-umue1 review round 2):
        ``_invalidate_data_token_on_401`` must capture
        ``(self._base_url, self._tenant)`` ONCE, before
        ``_invalidate_and_reresolve()`` can reassign ``self._base_url`` --
        otherwise ``mark_remint_futile`` marks a key that was never the
        subject of the ``invalidate_if_current`` call whose
        ``reminted=True`` result is being used to justify the mark. Models
        a coincidental supervisor restart landing a NEW port between the
        401 and the retry.

        Mutation check: reverting to reading ``self._base_url`` AFTER
        ``_invalidate_and_reresolve()`` (in the closing except block)
        makes this test fail -- the mark lands on the DRIFTED base_url
        instead of the original one.
        """
        from nexus.db.data_token import get_data_token_manager
        from nexus.db.t2 import _refreshable_client as rc

        monkeypatch.setenv("NX_MINT_TOKEN", _MINT_CREDENTIAL)
        self._reset_manager()
        global _ALWAYS_401
        # A SECOND real server (same always-401-when-armed handler) to drift
        # onto -- the retry must reach a REAL server and get a REAL 401 for
        # the closing except block's mark_remint_futile branch to even fire;
        # a nonexistent drifted URL would raise a connection error instead
        # and never exercise the bug this test targets.
        drifted_server, drifted_port = _start_fake_server()
        try:
            store = _make_echo_store()
            original_base_url = store._base_url
            manager = get_data_token_manager()
            assert manager.is_configured()

            drifted_base_url = f"http://127.0.0.1:{drifted_port}"

            def _fake_resolve(*, wait_budget_s: float = 0.0):  # noqa: ARG001, ANN001
                return drifted_base_url, store._token

            monkeypatch.setattr(rc, "resolve_service_endpoint", _fake_resolve)

            _ALWAYS_401 = True
            with pytest.raises(httpx.HTTPStatusError):
                store.echo_post("drift")

            assert manager.is_remint_futile(original_base_url, store._tenant) is True, (
                "the ORIGINAL key (the one invalidate_if_current actually "
                "acted on) must be marked futile"
            )
            assert manager.is_remint_futile(drifted_base_url, store._tenant) is False, (
                "the DRIFTED key must never be marked -- it was never "
                "the subject of invalidate_if_current"
            )
        finally:
            _ALWAYS_401 = False
            self._reset_manager()
            _stop_fake_server(drifted_server)

    def test_critical1_transient_futility_heals_within_the_window(
        self, fake_service, monkeypatch: pytest.MonkeyPatch, tmp_path,
    ) -> None:
        """Critic Critical 1 (nexus-umue1 review round 2, Sam's decision):
        a fresh re-mint that ALSO 401s (e.g. a transient rejection during
        a key rotation) must not leave every T2 call 401ing until the
        cached token's own natural TTL-refresh point (up to ~48min at the
        default TTL) -- it must heal within one futility window.

        WOULD FAIL against the pre-fix (unbounded-futile) code: without
        expiry, the second phase's call would 401 forever regardless of
        how far the clock advances (mutation check (a) below reproduces
        exactly this).
        """
        from nexus.db.data_token import DataTokenManager
        import nexus.db.data_token as dt_mod

        global _ALWAYS_401, _REJECT_TOKEN
        monkeypatch.setenv("NX_MINT_TOKEN", _MINT_CREDENTIAL)
        self._reset_manager()
        clock = _FakeMonotonicClock()
        manager = DataTokenManager(clock=clock, mint_credential=lambda: _MINT_CREDENTIAL, config_dir=tmp_path)
        monkeypatch.setattr(dt_mod, "get_data_token_manager", lambda: manager)
        try:
            store = _make_echo_store()
            assert _MINT_CALLS == 1, "ctor mints exactly once"

            # Phase 1: a 401 whose guarded re-mint ALSO 401s -- proof (per
            # the old design) that the bearer was not the cause; marks the
            # key futile.
            _ALWAYS_401 = True
            with pytest.raises(httpx.HTTPStatusError):
                store.echo_post("first")
            _ALWAYS_401 = False
            assert _MINT_CALLS == 2, "cold-start mint + one guarded re-mint"

            # The token minted during phase 1's retry is now the one that
            # must be treated as "revoked" going forward -- the server
            # would happily accept a DIFFERENT fresh mint, but not this
            # cached one, modeling the transient-rejection shape exactly.
            _REJECT_TOKEN = _MINTED_DATA_TOKEN

            # Phase 2: within the window, the guard is futile -- the call
            # 401s WITHOUT attempting a re-mint (mint count unchanged).
            with pytest.raises(httpx.HTTPStatusError):
                store.echo_post("within-window")
            assert _MINT_CALLS == 2, "must not remint while the futility window is active"

            # Phase 3: advance the clock past the window -- the NEXT call
            # is allowed to remint once, and (since the fresh mint is not
            # in the reject list) that remint heals the call.
            clock.advance(60.0)
            result = store.echo_post("after-window")
            assert result == {"echo": {"value": "after-window"}}
            assert _MINT_CALLS == 3, "exactly one re-mint after the window elapses, and it heals"
        finally:
            _ALWAYS_401 = False
            _REJECT_TOKEN = None
            self._reset_manager()


class TestProactiveDataTokenRefresh:
    """nexus-kqnlg: ``_auth_headers()`` must proactively refresh a
    near-expiry data token BEFORE sending a request, not only react to a
    401 after the engine has already rejected it -- see that method's own
    docstring for the measured production symptom (a long-lived
    ``HttpAspectQueue`` presenting tokens 40s-4min past ``expires_at``).
    """

    def _reset_manager(self) -> None:
        from nexus.db.data_token import reset_data_token_manager

        reset_data_token_manager()

    def test_near_expiry_token_refreshes_before_request_no_401_round_trip(
        self, fake_service, monkeypatch: pytest.MonkeyPatch, tmp_path,
    ) -> None:
        """A token within DataTokenManager's own 20% pre-expiry margin
        (``_REFRESH_THRESHOLD``) is re-minted BEFORE the request goes out --
        proven by exactly ONE inbound request (never a 401 then a retry).

        WOULD FAIL against the pre-fix code: ``_auth_headers()`` returned
        ``self._token`` verbatim, so the stale ctor-minted token would be
        the only one ever sent -- no second mint call occurs until the
        engine 401s it.
        """
        from nexus.db.data_token import DataTokenManager
        import nexus.db.data_token as dt_mod

        monkeypatch.setenv("NX_MINT_TOKEN", _MINT_CREDENTIAL)
        self._reset_manager()
        clock = _FakeMonotonicClock()
        # wall_clock follows the fake clock: the refresh reads the lease the
        # first mint published (nexus-dncjg) and a real wall clock beside a
        # fake monotonic one would make that lease look 245s newer.
        class _MidRng:
            """Pins the per-manager refresh jitter (nexus-dncjg) to the
            nominal 20%: 55s left of 300s (18.3%) is due only above that."""

            def uniform(self, a: float, b: float) -> float:
                return (a + b) / 2

        manager = DataTokenManager(
            clock=clock, wall_clock=clock, mint_credential=lambda: _MINT_CREDENTIAL, config_dir=tmp_path,
            rng=_MidRng(),
        )
        monkeypatch.setattr(dt_mod, "get_data_token_manager", lambda: manager)
        try:
            store = _make_echo_store()
            assert _MINT_CALLS == 1, "ctor mints exactly once"

            # The fake mint grants expires_in_seconds=300; the manager's
            # own margin is 20% of that (60s remaining). Advance past it
            # (55s remaining) -- still short of actual expiry, which is
            # exactly the case the pre-fix code got wrong: a token that is
            # not yet expired, but close enough that it WILL be by the time
            # a slow request completes, must be refreshed now rather than
            # gambled on.
            clock.advance(245.0)

            result = store.echo_post("near-expiry")

            assert result == {"echo": {"value": "near-expiry"}}
            assert _MINT_CALLS == 2, (
                "expected exactly one proactive re-mint before the request, "
                f"saw {_MINT_CALLS} total mints"
            )
            assert _REQUEST_COUNT["POST /v1/echo"] == 1, (
                "the fresh token must be presented on the FIRST and ONLY "
                "request -- a 401-then-retry round trip means the refresh "
                "happened reactively, not proactively"
            )
        finally:
            self._reset_manager()

    def test_fresh_token_is_reused_no_extra_mint(
        self, fake_service, monkeypatch: pytest.MonkeyPatch, tmp_path,
    ) -> None:
        """A token well within its TTL is reused across many requests --
        the per-request proactive check must be a cheap cache hit, never an
        extra mint, on the common path."""
        from nexus.db.data_token import DataTokenManager
        import nexus.db.data_token as dt_mod

        monkeypatch.setenv("NX_MINT_TOKEN", _MINT_CREDENTIAL)
        self._reset_manager()
        clock = _FakeMonotonicClock()
        manager = DataTokenManager(clock=clock, mint_credential=lambda: _MINT_CREDENTIAL, config_dir=tmp_path)
        monkeypatch.setattr(dt_mod, "get_data_token_manager", lambda: manager)
        try:
            store = _make_echo_store()
            assert _MINT_CALLS == 1, "ctor mints exactly once"

            clock.advance(10.0)  # well under the 60s (20% of 300s) margin
            for i in range(3):
                result = store.echo_post(f"fresh-{i}")
                assert result == {"echo": {"value": f"fresh-{i}"}}

            assert _MINT_CALLS == 1, "a still-fresh token must never trigger an extra mint"
            assert _REQUEST_COUNT["POST /v1/echo"] == 3
        finally:
            self._reset_manager()

    def test_401_fallback_still_works_when_token_is_revoked_out_of_band(
        self, fake_service, monkeypatch: pytest.MonkeyPatch, tmp_path,
    ) -> None:
        """The reactive 401 self-heal path is a FALLBACK, not replaced by
        the proactive check: a token DataTokenManager still considers fresh
        (per its own TTL bookkeeping) can be revoked out of band (a key
        rotation, an operator action) -- the engine's 401 must still
        trigger an invalidate-and-remint-and-retry exactly as before."""
        from nexus.db.data_token import DataTokenManager
        import nexus.db.data_token as dt_mod

        global _REJECT_TOKEN
        monkeypatch.setenv("NX_MINT_TOKEN", _MINT_CREDENTIAL)
        self._reset_manager()
        clock = _FakeMonotonicClock()
        manager = DataTokenManager(clock=clock, mint_credential=lambda: _MINT_CREDENTIAL, config_dir=tmp_path)
        monkeypatch.setattr(dt_mod, "get_data_token_manager", lambda: manager)
        try:
            store = _make_echo_store()
            assert _MINT_CALLS == 1, "ctor mints exactly once"

            # No clock advance -- the manager still considers this token
            # fresh. The server nonetheless rejects THIS EXACT token,
            # modeling an out-of-band revocation the manager cannot know
            # about ahead of time.
            _REJECT_TOKEN = _MINTED_DATA_TOKEN

            result = store.echo_post("revoked-out-of-band")

            assert result == {"echo": {"value": "revoked-out-of-band"}}
            assert _MINT_CALLS == 2, "the 401 must still trigger exactly one reactive re-mint"
            assert _REQUEST_COUNT["POST /v1/echo"] == 2, (
                "one rejected attempt on the revoked token, one successful "
                "retry on the freshly re-minted one"
            )
        finally:
            _REJECT_TOKEN = None
            self._reset_manager()


class TestRemintSingleFlightCrossSurface:
    """nexus-umue1 Sam's decision follow-up (critic Critical 2): the
    coordination this bead ports into DataTokenManager lives in that ONE
    shared singleton, not in any store's or client's own state -- so two
    genuinely DIFFERENT T2 store CLASSES plus T3's module-level client, all
    resolving the SAME ``(base_url, tenant)`` key, must draw from the SAME
    cache/futility state. Every OTHER test in this file (and in T3's own
    TestRemintSingleFlightT3) hammers ONE store/endpoint repeatedly; this
    test is the one that spans stores/surfaces.
    """

    def _reset_manager(self) -> None:
        from nexus.db.data_token import reset_data_token_manager

        reset_data_token_manager()

    def test_two_t2_stores_plus_t3_share_one_key_one_mint_per_window(
        self, fake_service, monkeypatch: pytest.MonkeyPatch, tmp_path,
    ) -> None:
        import urllib.error
        from nexus.db.data_token import DataTokenManager
        import nexus.db.data_token as dt_mod
        import nexus.db.http_vector_client as hv
        from nexus.db.t2._refreshable_client import RefreshableHttpStoreMixin

        class _EchoStoreA(RefreshableHttpStoreMixin):
            def echo(self) -> Any:
                return self._get("/v1/echo")

        class _EchoStoreB(RefreshableHttpStoreMixin):
            def echo(self) -> Any:
                return self._get("/v1/echo")

        global _ALWAYS_401
        monkeypatch.setenv("NX_MINT_TOKEN", _MINT_CREDENTIAL)
        self._reset_manager()
        clock = _FakeMonotonicClock()
        manager = DataTokenManager(clock=clock, mint_credential=lambda: _MINT_CREDENTIAL, config_dir=tmp_path)
        monkeypatch.setattr(dt_mod, "get_data_token_manager", lambda: manager)
        # Point T3's independent endpoint resolution at the SAME fake
        # service T2's env-based resolution already targets, so both
        # surfaces genuinely share one (base_url, tenant) key.
        monkeypatch.setattr(
            hv, "_resolve_endpoint",
            lambda: (f"http://127.0.0.1:{fake_service.port}", _VALID_BEARER),
        )
        try:
            store_a = _EchoStoreA()
            assert _MINT_CALLS == 1, "store A's construction mints once (genuine cache miss)"
            store_b = _EchoStoreB()
            assert _MINT_CALLS == 1, "store B -- a DIFFERENT store class -- reuses the SAME cached token"

            _ALWAYS_401 = True
            with pytest.raises(httpx.HTTPStatusError):
                store_a.echo()
            assert _MINT_CALLS == 2, "store A's own guarded retry re-mints once"

            with pytest.raises(httpx.HTTPStatusError):
                store_b.echo()
            assert _MINT_CALLS == 2, "store B shares the now-futile key -- must not re-mint"

            with pytest.raises(urllib.error.HTTPError):
                hv._request("GET", "/v1/echo", tenant="default", timeout=5, body=None)
            assert _MINT_CALLS == 2, "T3 shares the same futile key too -- must not re-mint"

            clock.advance(60.0)
            with pytest.raises(httpx.HTTPStatusError):
                store_a.echo()
            assert _MINT_CALLS == 3, (
                "after the window elapses, exactly ONE more re-mint total "
                "across all three surfaces sharing the key"
            )
        finally:
            _ALWAYS_401 = False
            self._reset_manager()


class TestBrokenPipeNeverLeavesHttpx:
    """nexus-40fjk: a write after the restarting service's RST fails with EPIPE. httpx never lets it
    out as a ``BrokenPipeError``: httpcore wraps the failed write as ``WriteError``, swallows that
    one while writing request headers (a server may answer before it has read the request), then
    reads, and the reset connection surfaces as ``RemoteProtocolError`` or ``ReadError``. All of
    those are already in the T2/catalog client's retry set, so ``_request`` needs no
    ``BrokenPipeError`` entry. Over a real socket, with the EPIPE ordered by
    ``tests/_epipe_server.py``."""

    @skip_on_windows
    def test_an_epipe_reaches_the_client_as_a_retryable_httpx_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import httpcore._backends.sync as sync_backend

        from nexus.db.t2._refreshable_client import _is_retryable_endpoint_error
        from tests._epipe_server import order_rst_before_the_first_write_httpx, resetting_server

        writes: list[type[BaseException]] = []
        real_write = sync_backend.SyncStream.write

        def spy(self: object, buffer: bytes, timeout: float | None = None) -> None:
            try:
                real_write(self, buffer, timeout)  # type: ignore[arg-type]
            except Exception as exc:
                writes.append(type(exc.__cause__ or exc))
                raise

        monkeypatch.setattr(sync_backend.SyncStream, "write", spy)
        with resetting_server() as server:
            order_rst_before_the_first_write_httpx(monkeypatch, server)
            with httpx.Client() as client, pytest.raises(httpx.TransportError) as caught:
                client.get(f"{server.base_url}/v1/x")
        # Non-vacuity: the write really failed with EPIPE, and still no bare OSError came out.
        assert writes == [BrokenPipeError], writes
        assert not isinstance(caught.value, OSError)
        assert isinstance(caught.value, (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)), caught.value
        assert _is_retryable_endpoint_error(caught.value)
