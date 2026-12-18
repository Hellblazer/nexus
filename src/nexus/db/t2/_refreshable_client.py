# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""RefreshableHttpStoreMixin — shared credential/connection-refresh shape for
T2 ``Http*Store`` classes (nexus-bikit).

LOCKED design: T2 ``nexus/design-bikit-refreshable-http-store-mixin.md``.
Full plan (audited via ``nx_plan_audit``): T2
``nexus/plan-bikit-refreshable-http-store-mixin.md``.
TDD harness this satisfies: ``tests/db/test_refreshable_client.py``
(nexus-bikit.2).

Problem this closes (substantive-critic, 2026-07-10): ~9 of the 10 T2
``Http*Store`` classes bake their bearer token into a per-instance header
dict / ``httpx.Client(headers=...)`` at ``__init__`` and never rebuild on a
401 or a supervisor-restart port change. Only :class:`~nexus.db.http_vector_client.HttpVectorClient`
(T3) is immune — it resolves the token FRESH per request off a shared,
auto-invalidating lease cache. This mixin ports that SHAPE (not the
``urllib`` error taxonomy — T2 stores use ``httpx``) to a shared T2 base so
each store class stops re-inventing (or omitting) the self-heal logic.

Design shape:

- Per-instance state only (``self._base_url``, ``self._tenant``,
  ``self._token``) — no module-level cache. Unlike
  :mod:`nexus.db.http_vector_client`'s process-wide singleton lease cache,
  each ``Http*Store`` instance owns its own credential/endpoint pair.
- ``self._client`` is a single ``httpx.Client`` kept alive for the mixin's
  entire lifetime — refreshing the endpoint never tears down or rebuilds it
  (avoids connection-pool churn). Critically, the client is constructed
  WITHOUT ``base_url=`` (see :meth:`RefreshableHttpStoreMixin.__init__` for
  why) so ``self._base_url`` stays a plain, freely reassignable string field
  and every request builds its own absolute URL.
- ``_auth_headers()`` builds the ``Authorization`` header fresh on every
  call from the CURRENT value of ``self._token`` — never baked once.
- ``_post`` / ``_get`` / ``_delete`` all route through the same ``_send``
  retry wrapper: on a retryable error (401, or a connection-refused/reset
  signature — see :func:`_is_retryable_endpoint_error`), invalidate and
  re-resolve the endpoint, then retry EXACTLY ONCE. A second failure
  propagates normally — no retry loops.
- When ``base_url`` is supplied explicitly but ``_token`` is not, only the
  token half is resolved (see :func:`_resolve_token_only`) — resolving the
  full endpoint in that case would wrongly require host/port to ALSO be
  independently resolvable.
"""

from __future__ import annotations

import hashlib
import threading
import time
from typing import Any

import httpx
import structlog

# nexus-1ytp6 / nexus-r46u9: the gateway-transient retry axis (schedule,
# codes, embed-write 504 floor, and embed-write-path classifier) is
# IMPORTED from the shared leaf module, not redefined -- one source of
# truth for the schedule its production incident (live 504, 2026-07-04)
# calibrated, and (nexus-r46u9) for the floor a second production incident
# (Voyage slowdown, duplicate re-embeds on the combined write) calibrated.
# Originally imported from http_vector_client.py directly (the T3
# reference implementation); moved to nexus.db.gateway_backoff once BOTH
# this mixin and http_vector_client needed the floor, so neither imports
# the other. tests/db/test_refreshable_client.py::test_gateway_constants_match_reference
# additionally pins this module's and http_vector_client's values equal
# against a future local-redefinition drift.
from nexus._log_safe_url import log_endpoint
from nexus.collection_errors import (
    RetiredNoSuccessorError,
    chunk_key_refused_error_from_body,
    label_reserved_error_from_body,
    retired_no_successor_error_from_body,
    superseded_write_error_from_body,
)
from nexus.db.client_identity import client_identity_headers
from nexus.db.engine_reasons import BOOT_FLOOR_REASON
from nexus.db.t2.bearer_transport import bearer_httpx_kwargs as _bearer_httpx_kwargs
from nexus.db.t2._remint_outcome import after_failed_retry, note_refusal_survived
from nexus.identity.token_header import request_with_identity, superseded_from_response
from nexus.db import gateway_hold
from nexus.db.request_gate import before_request
from nexus.db.gateway_backoff import (
    _EMBED_WRITE_504_BACKOFF_FLOOR_S,
    _GATEWAY_RETRY_CODES,
    _GATEWAY_RETRY_SLEEPS,
    _is_embed_server_side_write_path,
    boot_floor_is_permanent,
    _response_body,
    boot_floor_schedule,
    boot_floor_still_held,
    note_boot_floor_cleared,
    note_boot_floor_exhausted,
    retry_past_deadline,
)
from nexus.rate_brake import DEADLINE_OUTCOME_HEADER, parse_retry_after
from nexus.db.service_endpoint import (
    DEFAULT_LEASE_WAIT_BUDGET_S,
    CredentialOriginMismatchError,
    InsecureServiceTransportError,
    discover_lease_with_wait,
    guard_production_write,
    has_ever_resolved_lease,
    resolve_service_endpoint,
    select_service_token,
)

_log = structlog.get_logger(__name__)

#: Default tenant matching TenantConstants.DEFAULT_TENANT in the Java service.
DEFAULT_TENANT: str = "default"

#: Shared client timeout — matches the ~9 in-scope stores' hardcoded 30.0s.
#: ``http_aspect_queue`` is the one in-scope store with a public ``timeout``
#: kwarg on its own constructor (nexus-f2qvx.2): its ``__init__`` accepts
#: ``timeout`` and threads it through to ``super().__init__(..., timeout=timeout)``
#: below, so this default only applies when a caller (or subclass) does not
#: pass an explicit value.
_DEFAULT_TIMEOUT_S = 30.0

# ── Shared SSL context ──────────────────────────────────────────────────────
# One process-wide ssl.SSLContext for every httpx client (latency fix 2026-08-21; it also keeps a
# long-lived process working after its install tree is removed). Lives in nexus.db.t2.shared_ssl.


# ── Shared client injection (nexus-m20mf P3) ────────────────────────────────
#
# Explicit, PINNED pool limits for a shared client (design doc T2
# nexus/design-nexus-m20mf-single-t2-transport [24553], "risks" section):
# ``httpx.PoolTimeout`` is deliberately excluded from the retryable set
# above (re-resolving the endpoint cannot fix local pool exhaustion, and an
# immediate retry would pile onto the exhausted pool), so a shared client
# MUST be given generous-but-bounded limits rather than inherit httpx's
# defaults silently -- an unbounded pool defers the failure mode to a
# surprising place, and a too-small one turns routine concurrency into a
# loud (but avoidable) PoolTimeout.
#
# Sizing: T2Database composes 8 domain stores; a caller sharing ONE client
# across a facade wants at least 8 concurrent slots so no two stores ever
# contend for the same connection under ordinary sequential use. Doubled
# to 16 for headroom against a second facade instance in the same process
# (e.g. the aspect-worker background thread constructing its own T2Database
# concurrently with a foreground CLI command) or a batch caller running
# with ``serialize=False`` (the taxonomy batch hook, per the design doc's
# risk note). ``max_keepalive_connections`` is kept at half of
# ``max_connections`` (httpx's own default ratio) so idle connections don't
# starve the pool of room for new ones. ``keepalive_expiry`` matches the
# per-request timeout scale already used elsewhere in this module.
_SHARED_CLIENT_MAX_CONNECTIONS = 16
_SHARED_CLIENT_MAX_KEEPALIVE_CONNECTIONS = 8
_SHARED_CLIENT_KEEPALIVE_EXPIRY_S = 30.0

_SHARED_CLIENT_LIMITS = httpx.Limits(
    max_connections=_SHARED_CLIENT_MAX_CONNECTIONS,
    max_keepalive_connections=_SHARED_CLIENT_MAX_KEEPALIVE_CONNECTIONS,
    keepalive_expiry=_SHARED_CLIENT_KEEPALIVE_EXPIRY_S,
)


def build_shared_t2_client(
    *,
    timeout: float = _DEFAULT_TIMEOUT_S,
    limits: httpx.Limits | None = None,
) -> httpx.Client:
    """Build ONE ``httpx.Client`` a caller can inject into every T2 domain
    store it constructs (via ``client=`` on ``RefreshableHttpStoreMixin``
    or ``T2Database``), replacing 8 independent pools with 1.

    NOT constructed with ``base_url=`` or ``headers=`` -- same reasoning as
    ``RefreshableHttpStoreMixin.__init__`` (a supervisor restart can hand
    back a different port, and auth/tenant headers are per-request, never
    baked into the client). Uses the same process-wide shared SSL context
    as every other T2 client.

    The CALLER owns this client and is responsible for closing it exactly
    once, after every store it was injected into is done with it --
    ``RefreshableHttpStoreMixin.close()`` is a no-op on an injected client
    (see ``_owns_client``), by design: closing it from inside one store's
    ``close()`` would break every sibling store still holding a reference
    to the same pool.
    """
    return httpx.Client(
        timeout=timeout,
        limits=limits if limits is not None else _SHARED_CLIENT_LIMITS,
        **_bearer_httpx_kwargs(),  # nexus-ec37o: the proxy and CA come from config.yml, never the environment
    )


def _is_retryable_endpoint_error(exc: Exception) -> bool:
    """httpx-flavored analog of ``http_vector_client._is_retryable_endpoint_error``.

    Mirrors the SHAPE of the T3 vector client's classifier
    (``src/nexus/db/http_vector_client.py:194-213``), not its ``urllib``
    taxonomy — the T2 stores transport over ``httpx``:

    - HTTP 401: token rotated + republished (by this store's own retry, a
      sibling process, or an operator).
    - ``httpx.ConnectError``: the supervisor restarted and the old port is
      dead (connection refused), or the host is otherwise unreachable.
    - ``httpx.ConnectTimeout``: the supervisor restart's brief half-open
      socket window can hang the connect attempt rather than refusing it
      outright — same underlying cause as ``ConnectError``, different httpx
      exception (substantive-critic Critical finding, nexus-bikit.3 review:
      ``ConnectTimeout`` subclasses ``TimeoutException``, NOT ``ConnectError``,
      so it was silently unhandled without this explicit entry — verified via
      the actual httpx exception MRO, not assumed).
    - ``httpx.ReadError``: a TCP RST arriving mid-response-read; httpx
      classifies this as a network error distinct from
      ``RemoteProtocolError`` (which is httpx's own malformed-response-shape
      error). Same restart-window cause as the reset case below, different
      httpx exception (same review finding as ``ConnectTimeout`` above —
      ``ReadError`` subclasses ``NetworkError``, not ``RemoteProtocolError``).
    - ``httpx.ReadTimeout`` / ``httpx.WriteTimeout`` / ``httpx.WriteError``
      (nexus-1ytp6, decision-surface audit 2026-07-12): the read/write-phase
      siblings of the pairs above, enumerated from httpx's actual exception
      taxonomy rather than added reactively. A restart-window failure can
      manifest in the SAME phase as either a reset (``ReadError``/
      ``WriteError``) or a hang (``ReadTimeout``/``WriteTimeout``) — e.g. a
      proxy/LB that does not immediately propagate the backend's RST, or
      the JVM's shutdown drain leaving the socket open without writing.
      ``ReadTimeout`` is NOT a subclass of ``ReadError`` (they live under
      ``TimeoutException`` vs ``NetworkError``) — the identical non-subclass
      relationship that justified adding ``ConnectTimeout`` alongside
      ``ConnectError`` in the nexus-bikit.3 round.
    - ``httpx.CloseError`` (nexus-acp20 — found by the critique of the
      nexus-1ytp6 fix itself, the same sibling-enumeration miss recurring
      one member over): the FOURTH direct ``NetworkError`` sibling
      (Connect/Read/Write/Close). A restart-window failure closing the
      connection gets the same single self-heal retry as every other
      member of its family.
    - ``httpx.PoolTimeout`` is deliberately EXCLUDED: it signals LOCAL
      connection-pool exhaustion (too many concurrent in-flight requests on
      this client), not endpoint/credential staleness — re-resolving cannot
      fix it and an immediate retry would pile onto the exhausted pool.
      Pinned by ``test_pool_timeout_is_not_retryable``.
    - ``httpx.ProxyError`` is deliberately EXCLUDED: no nexus store
      topology (local supervisor lease, or direct managed ``service_url``)
      routes through a proxy, and re-resolving the ENDPOINT cannot fix a
      broken PROXY. Pinned by ``test_proxy_error_is_not_retryable``.
      Remaining taxonomy members are out of scope by kind, not omission:
      ``LocalProtocolError`` / ``UnsupportedProtocol`` (our own bug /
      config error), ``DecodingError`` / ``TooManyRedirects`` (response
      handling, not transport staleness).
    - ``httpx.RemoteProtocolError``: the supervisor SIGTERMs the JVM
      process group on restart, so a request IN FLIGHT at restart time can
      see the connection reset rather than refused. Callers that reach
      this classifier are retry-safe BY CONTRACT (nexus-tjvgf): the
      non-idempotent verbs (queue claims, ``mark_retry``,
      ``put_or_merge``) pass ``idempotent=False`` and bypass both retry
      axes entirely — the old blanket "every caller is idempotent" claim
      is retired; the opt-out is the mechanism that makes it true here.
    - Bare ``ConnectionRefusedError`` / ``ConnectionResetError``: defensive
      fallback in case a lower transport layer raises the raw OS error
      instead of httpx's wrapped exception type.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 401
    if isinstance(
        exc,
        (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.ReadError,
            httpx.ReadTimeout,
            httpx.WriteError,
            httpx.WriteTimeout,
            httpx.CloseError,
            httpx.RemoteProtocolError,
        ),
    ):
        return True
    # ConnectionAbortedError: how Windows reports a connection dropped
    # mid-request (WinError 10053), a sibling of ConnectionResetError (RDR-224).
    return isinstance(exc, (ConnectionRefusedError, ConnectionResetError, ConnectionAbortedError))


def _resolve_token_only(base_url: str, *, wait_budget_s: float = 0.0) -> str:
    """Resolve just the bearer token, WITHOUT requiring host/port to also
    be independently resolvable (nexus-bikit.4 adoption finding).

    A caller that supplies ``base_url`` explicitly (e.g. pointing a store
    at a fake/test server, or a pre-discovered endpoint) but omits
    ``_token`` should not be forced through the full
    :func:`resolve_service_endpoint` resolution — that function's
    local-supervisor leg (:func:`~nexus.db.service_endpoint.resolve_service_config`)
    unconditionally raises if ``NX_SERVICE_PORT`` is not resolvable via env
    or a supervisor lease, even though the caller already told us where to
    connect and only the token is missing. This broke real callers: three
    integration-test fixtures (``tests/db/test_http_memory_store_integration.py``,
    ``tests/db/test_mvv_memory_service.py``, and the since-deleted
    ``tests/db/test_memory_etl.py``)
    construct ``HttpMemoryStore(base_url=<explicit>, tenant=...)`` relying on
    ``NX_SERVICE_TOKEN`` alone, with no ``NX_SERVICE_PORT`` set in the parent
    process's environment (only in a subprocess env dict for the JVM child).

    *base_url* is the origin the credential must have been issued for
    (nexus-ec37o, :func:`~nexus.db.service_endpoint.select_service_token`);
    a mismatch raises :class:`~nexus.db.service_endpoint.CredentialOriginMismatchError`.

    Mirrors :func:`resolve_service_endpoint`'s ``service_url``-configured
    branch specifically: ``get_credential("service_token")`` (which itself
    checks ``NX_SERVICE_TOKEN`` env first, then ``config.yml``) then the
    supervisor lease token. This is NOT a general guarantee of returning
    the identical token :func:`resolve_service_endpoint` would have handed
    back in every case (substantive-critic + code-review-expert, both
    nexus-bikit.4 review round 1): when NO ``service_url`` credential is
    configured, :func:`resolve_service_endpoint` instead delegates to
    :func:`~nexus.db.service_endpoint.resolve_service_config`, whose token
    precedence is narrower (``os.environ["NX_SERVICE_TOKEN"]`` only, no
    ``config.yml`` fallback, then lease) — this function does NOT detect or
    branch on which leg would actually apply, so it can return a
    ``config.yml``-sourced token in a scenario where the full-resolution
    path would have ignored ``config.yml`` and fallen through to the
    lease or failed loud instead. Verified narrow in practice: every
    current call site sets ``NX_SERVICE_TOKEN`` via env, which short-
    circuits both orderings identically, so this divergence is not live
    today — but a future caller relying on a persisted ``config.yml``
    token with no ``NX_SERVICE_TOKEN`` env and no ``service_url``
    configured could observe a different resolution than going through
    :func:`resolve_service_endpoint` directly would have produced.

    ``wait_budget_s`` (nexus-7dsgp): threaded to
    :func:`~nexus.db.service_endpoint.discover_lease_with_wait` for the
    same bounded-wait mitigation as :func:`resolve_service_endpoint`'s
    local-supervisor leg — see :meth:`RefreshableHttpStoreMixin._invalidate_and_reresolve`,
    the only caller that passes a nonzero value.
    """
    # nexus-ec37o: a stored credential (saved service_token, supervisor lease
    # token, mint credential) goes only to the origin it was issued for, so a
    # base_url taken from the environment cannot pull one to another host.
    # Mismatch raises CredentialOriginMismatchError. A zero budget leaves the
    # lease read to select_service_token's own (the touch guard attributes the
    # peek to this function).
    lease = (lambda: discover_lease_with_wait(budget_s=wait_budget_s)) if wait_budget_s > 0 else None
    picked = select_service_token(base_url, lease=lease)
    if picked is not None and picked[1] == "mint_token":
        # nexus-xzeml: the data-token override supplies the bearer.
        return ""
    if picked is None:
        raise RuntimeError(
            "no service token is resolvable: base_url was supplied "
            "explicitly but no token was — set NX_SERVICE_TOKEN, run "
            "'nx config set service_token <bearer>', or start the "
            "supervisor with 'nx daemon service start' (publishes a "
            "discoverable lease)."
        )
    return picked[0]


def _resolve_endpoint_with_evidence_gate() -> tuple[str, str]:
    """``resolve_service_endpoint()``, with a bounded-wait retry gated on
    process-level evidence (nexus-7dsgp, critic round 1 CRITICAL).

    ``mcp_infra.t2_ctx()`` builds a FRESH ``RefreshableHttpStoreMixin``-backed
    store per call — there is no long-lived instance whose
    ``_invalidate_and_reresolve`` retry path (the mixin's ONLY other
    wait-aware call site) could ever fire for a resolution failure that
    happens at construction time itself. Every ``memory_delete`` /
    ``memory_put`` / T2Database-constructing MCP tool call in service mode
    goes through exactly this path, so a call landing in the 5-10s
    supervisor-respawn gap used to raise "endpoint is not resolvable"
    immediately with NO chance to retry at all — the T2 analog of the
    vector-client gap nexus-7dsgp's T3 half already closed.

    The fix is NOT "always wait" (that reintroduces the nexus-1091
    regression: a genuinely cold process — no supervisor running, ever —
    would pay the full 12s before its correct, unavoidable fail-loud, on
    EVERY T2Database construction). It is evidence-gated:
    :func:`~nexus.db.service_endpoint.has_ever_resolved_lease` records
    whether THIS process has EVER successfully discovered a live lease
    (via any store, any prior call). Positive evidence of a lease-based
    topology that was recently working makes the bounded wait a good bet;
    its absence means fail fast exactly as before — the identical
    evidence-gate principle the T3 fix already applies via its
    ``_lease_cache``, extended to the T2 family's fresh-per-call shape.

    Catches ONLY :class:`~nexus.db.service_endpoint.ServiceEndpointUnresolvableError`
    (code-review round 2, Medium), not bare ``RuntimeError`` — a plain
    ``except RuntimeError`` here would ALSO catch a malformed
    ``NX_SERVICE_PORT`` (a config-typo bug, not a respawn-gap symptom;
    retrying it burns 12s to reproduce the identical parse failure) and,
    if a future change ever threaded ``wait_budget_s`` through the
    managed-``service_url`` leg, would have silently retried that too —
    reintroducing exactly the "never for the managed-cloud URL path"
    violation this bead's other half was fixed to prevent. The subclass
    is raised at, and only at, the genuine not-resolvable site.
    """
    # nexus-bgh2j: the gate body now lives PUBLICLY in service_endpoint
    # (resolve_service_endpoint_with_evidence_gate) so the standalone
    # non-mixin stores share the identical logic — this wrapper survives
    # for its docstring and existing call sites.
    from nexus.db.service_endpoint import resolve_service_endpoint_with_evidence_gate  # noqa: PLC0415 — deferred to avoid circular import

    return resolve_service_endpoint_with_evidence_gate()


def _resolve_token_only_with_evidence_gate(base_url: str) -> str:
    """The ``_resolve_token_only`` analog of
    :func:`_resolve_endpoint_with_evidence_gate` — same evidence-gated
    bounded-wait retry, for the narrower ``base_url``-pinned-but-token-
    omitted construction path (see :func:`_resolve_token_only`'s
    docstring for when that shape occurs)."""
    try:
        return _resolve_token_only(base_url)
    except (CredentialOriginMismatchError, InsecureServiceTransportError):
        raise  # a refusal is final: waiting for a lease cannot change the origin
    except RuntimeError:
        if not has_ever_resolved_lease():
            raise
        return _resolve_token_only(base_url, wait_budget_s=DEFAULT_LEASE_WAIT_BUDGET_S)


class _EndpointRegistrar:
    """Zero-arg catalog-writer factory bound to one store's explicit
    endpoint, bearer and tenant, exposing that binding as ``scope``.

    ``registrar=self._catalog_registrar`` (below) passes an INSTANCE of
    this class, not a bare bound method — a bound method has nowhere to
    hang the extra ``scope`` attribute :func:`nexus.corpus.
    ensure_collection_registered`'s cache needs to key on (nexus-w1ip
    follow-up gap 1, critic review 2026-09-14: the cache was NAME-only,
    so a second store pinned to a SECOND engine registering an
    already-registered name in the SAME process short-circuited before
    ever calling ITS OWN registrar, and 422'd "not registered" on its
    own engine — reproducing this bead's target symptom via cache
    collision instead of ambient misrouting). ``getattr(registrar,
    "scope", None)`` is how the corpus-side cache reads it; a plain
    lambda/function (every ambient-default caller, unchanged) has no
    ``scope`` attribute and resolves to ``None`` — the ambient cache
    partition, byte-identical to pre-existing behaviour.

    Holds a REFERENCE to the store, not a snapshot of its
    ``_base_url``/``_token``/``_tenant`` at construction time — two
    reasons. First, "never baked once": every existing caller reads
    those three fields fresh per request (see this mixin's own module
    docstring); a registrar that froze them at construction would be
    the one place that didn't. Second, and why ``scope``/``__call__``
    use ``getattr(..., None)`` rather than direct attribute access: a
    store built via ``Store.__new__(Store)`` (bypassing ``__init__`` —
    a common test-double shortcut across this test suite, predating
    nexus-w1ip) has NO ``_base_url`` at all, and ``self._catalog_
    registrar`` is evaluated as a plain argument expression at every
    one of the 13 write-path call sites, unconditionally, on every
    call — so a hard attribute read here would turn "construct a
    registrar object" itself into a crash for any such test double,
    even one that never reaches an actual registration attempt. A
    missing ``_base_url`` degrades ``scope`` to ``None`` (the ambient
    cache partition) and ``__call__`` to the ambient default writer —
    exactly the pre-nexus-w1ip behaviour for a store that was never
    told its own endpoint, never a crash.
    """

    __slots__ = ("_store",)

    def __init__(self, store: "RefreshableHttpStoreMixin") -> None:
        self._store = store

    @property
    def scope(self) -> "tuple[str, str, str] | None":
        """``(base_url, tenant, bearer digest)`` — the cache-partition key
        for this registrar; ``None`` (the ambient partition) when the store
        has no ``_base_url`` of its own yet (see the class docstring).

        The bearer is part of the key because the declared tenant is
        advisory: the engine binds the tenant from the bearer (a root token
        binds ``default``, a mint-locked credential the tenant it was issued
        under; see ``nexus.db.data_token``, nexus-ssqk9). Two stores on one
        endpoint that declare one tenant can therefore be bound to two
        server tenants, and must not share a cache entry (nexus-dvgsf
        critic). A re-minted bearer changes the digest, which costs one
        idempotent re-registration per collection and never skips one."""
        if not self._pinned():
            return None
        base_url = getattr(self._store, "_base_url", None)
        tenant = getattr(self._store, "_tenant", None)
        if base_url is None or tenant is None:
            return None
        token = getattr(self._store, "_token", None) or ""
        return (base_url, tenant, hashlib.sha256(token.encode()).hexdigest()[:16])

    def _pinned(self) -> bool:
        """True only for a store constructed with an explicit ``base_url``.

        A store that resolved its endpoint from the environment writes to
        the ambient engine, so it registers through the ambient writer and
        the ambient cache partition, exactly as before nexus-w1ip. Routing
        it through the scoped partition missed every ambient cache entry
        and re-registered with re-derived fields, which an engine whose
        profile differs from the derivation refuses (nexus-dvgsf: the
        indexer's manifest write and the aspect queue failed in the
        local-service gate's seam-B round trip)."""
        return bool(getattr(self._store, "_base_url_pinned", False))

    def __call__(self) -> Any:
        base_url = getattr(self._store, "_base_url", None)
        if base_url is None or not self._pinned():
            # No endpoint of its own to register against (see class
            # docstring) -- behave exactly as if no registrar had been
            # passed at all.
            from nexus.catalog.factory import make_catalog_writer  # noqa: PLC0415 — deferred; avoids a cycle

            return make_catalog_writer()
        from nexus.catalog.factory import make_catalog_writer_for_endpoint  # noqa: PLC0415 — deferred; avoids a cycle

        return make_catalog_writer_for_endpoint(
            base_url=base_url,
            token=getattr(self._store, "_token", None) or "",
            tenant=getattr(self._store, "_tenant", None) or DEFAULT_TENANT,
            # The store's own pool (or a test's mocked transport), never a
            # second real client to the same host: the writer neither owns
            # nor closes an injected client (nexus-m20mf contract).
            client=getattr(self._store, "_client", None),
        )


def _hook_deadline_left() -> float | None:
    """Seconds left of the hook deadline the caller set (:func:`~nexus.db.data_token.mint_deadline`), or ``None``."""
    from nexus.db.data_token import deadline_left  # noqa: PLC0415 — deferred to avoid circular import

    return deadline_left()


def _numeric_timeout(value: Any) -> float | None:
    """A per-call ``timeout=`` as seconds (an ``httpx.Timeout`` gives its read
    bound), or ``None`` when the call passed none (nexus-v1929 hold clamp)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    read = getattr(value, "read", None)
    return float(read) if isinstance(read, (int, float)) else None


class _RetiredNoSuccessorHttpError(RetiredNoSuccessorError, httpx.HTTPStatusError):
    """:class:`RetiredNoSuccessorError` as this transport raises it: also the ``httpx.HTTPStatusError`` this 409 was
    before the type existed, with its ``request`` and ``response``, so a caller that recovers from a 409 by catching the
    status error (or a ``VectorServiceError``) still does, and the CLI boundary sees the specific type."""

    def __init__(self, typed: RetiredNoSuccessorError, failure: httpx.HTTPStatusError) -> None:
        RetiredNoSuccessorError.__init__(self, typed.name, typed.collection_id, engine_body=typed.engine_body)
        httpx.HTTPStatusError.__init__(self, str(typed), request=failure.request, response=failure.response)


class RefreshableHttpStoreMixin:
    """Shared self-healing HTTP transport for T2 ``Http*Store`` classes.

    Subclasses call ``self._post(path, payload)`` / ``self._get(path,
    params)`` / ``self._delete(path, params)`` instead of touching
    ``self._client`` directly — every inline
    ``self._client.get/post/...`` call site is exactly the read-path 401 gap
    this mixin exists to close (see the locked plan's AUDIT REVISION #1).

    TEMPLATE NOTE for the f2qvx adoption sweep (substantive-critic
    observation, nexus-bikit.4 review): ``HttpMemoryStore``'s
    store-SPECIFIC status-code handling (``get()``'s 404-as-``None``,
    ``merge_memories()``'s 409-as-``KeyError``) lives in
    ``http_memory_store.py``, deliberately NOT in this mixin — those are
    THAT store's own API contract, not a general one. Do not copy those
    exact status codes/behaviors onto another store without first checking
    what ITS OWN pre-adoption code actually did for non-2xx responses; a
    different store's Java-side contract may use those same codes for
    something else entirely.
    """

    def __init__(
        self,
        base_url: str | None = None,
        tenant: str = DEFAULT_TENANT,
        *,
        _token: str | None = None,
        timeout: float = _DEFAULT_TIMEOUT_S,
        client: httpx.Client | None = None,
    ) -> None:
        # Track which halves were EXPLICITLY pinned by the caller (e.g. a
        # test constructing this store against a fake server) BEFORE the
        # env-resolution fallback below overwrites these locals -- a later
        # retry's re-resolve must never silently overwrite a deliberate pin
        # (substantive-critic Significant finding, nexus-bikit.3 review
        # round 1: the constructor's own "an explicitly-supplied half is
        # never overwritten" contract was not honored by
        # _invalidate_and_reresolve, which unconditionally re-resolved
        # both halves regardless of how the instance was constructed).
        self._base_url_pinned = base_url is not None
        self._token_pinned = _token is not None

        # Pinned contract (tests/db/test_refreshable_client.py): when
        # base_url is omitted, resolve BOTH halves via
        # resolve_service_endpoint() — confirmed stateless (reads
        # NX_SERVICE_HOST/PORT/TOKEN or NX_SERVICE_URL/TOKEN fresh per
        # call; no caching layer of its own). An explicitly-supplied half
        # is never overwritten by the resolved pair.
        #
        # When base_url IS supplied but _token is not, resolve ONLY the
        # token (nexus-bikit.4 adoption finding) — routing this case
        # through resolve_service_endpoint() too would incorrectly demand
        # that host/port ALSO be independently resolvable (env or a
        # supervisor lease), even though the caller already told us where
        # to connect. See _resolve_token_only()'s docstring for the three
        # real call sites this broke.
        if base_url is None:
            resolved_url, resolved_token = _resolve_endpoint_with_evidence_gate()
            base_url = resolved_url
            _token = _token or resolved_token
        elif _token is None:
            _token = _resolve_token_only_with_evidence_gate(base_url)

        self._base_url = base_url.rstrip("/")
        self._tenant = tenant
        self._token = _token
        # nexus-wrwb7: prefer a self-minted data token when a mint_token
        # credential is configured (RDR-005 2a self-minting). No-op (and
        # byte-identical to pre-existing behavior) when unconfigured, and
        # never applied over an explicitly test-pinned token.
        self._apply_data_token_override()

        # Deliberately NOT constructed with base_url=... — this is the
        # crux of the bead (design doc's "f2qvx half"). httpx.Client's
        # constructor-time base_url merges the ORIGINAL host:port into
        # every request; a supervisor restart hands back a DIFFERENT port
        # on re-resolve (see _invalidate_and_reresolve below), so
        # self._base_url must stay a plain, freely reassignable string
        # field, and every request must build its own absolute URL
        # (self._base_url + path) rather than lean on httpx to prefix a
        # base_url that was frozen at construction time. The httpx.Client
        # ITSELF still stays alive across a refresh (no pool teardown/
        # rebuild) — only the string field changes, and httpx's connection
        # pool keys per-host internally so a genuine host change simply
        # opens a new pool entry on the next request.
        #
        # timeout defaults to _DEFAULT_TIMEOUT_S (nexus-f2qvx.2 additive
        # change) — every pre-existing caller that does not pass timeout
        # explicitly gets the exact same 30.0s behavior as before this
        # kwarg existed. Only http_aspect_queue passes a non-default value
        # today (its own constructor's public timeout kwarg, threaded
        # through via super().__init__(..., timeout=timeout)).
        #
        # verify=the bearer SSL context (latency fix, 2026-08-21): reuses
        # the one process-wide SSL context instead of building a fresh one
        # per client -- see the module-level comment above. Harmless for a
        # plain http:// base_url (verify is simply unused when no TLS
        # handshake ever happens) and behaviorally identical to the default
        # verify=True for an https:// base_url (same trust store, same
        # verification).
        #
        # client= (nexus-m20mf P3, additive): a caller that already holds a
        # transport built via build_shared_t2_client() (or any other
        # pre-constructed httpx.Client) can inject it here so this store
        # shares that pool instead of opening its own. Nothing changes for
        # the 100% of existing callers that pass nothing -- construction is
        # byte-identical to before this kwarg existed. NOT a naive shared
        # httpx.BaseTransport: httpx.Client.close() closes its OWN
        # transport, so sharing a bare transport across independently-
        # closed Client instances would break every sibling the moment the
        # first one closes. Sharing the whole Client (and tracking
        # ownership below) is what makes close() safe to call from any one
        # store without affecting the others.
        if client is not None:
            # nexus-m20mf P3 fold-in (code-review Suggestion): client= and
            # timeout= are otherwise independent kwargs, and an injected
            # client's OWN baked-in timeout always wins -- a caller passing
            # both would get their timeout= silently ignored with no signal
            # at all. Fail loud instead: a caller that genuinely needs a
            # non-default timeout on a shared client must build that client
            # itself (build_shared_t2_client(timeout=...)) rather than pass
            # a timeout= this constructor cannot honor.
            if timeout != _DEFAULT_TIMEOUT_S:
                raise ValueError(
                    f"{type(self).__name__}: client= and a non-default "
                    f"timeout= ({timeout}) were both supplied -- the "
                    f"injected client's own timeout always wins, so this "
                    f"combination cannot mean what it looks like it means. "
                    f"Either omit timeout= (the client's own timeout "
                    f"applies), or build the shared client with the "
                    f"desired timeout instead: "
                    f"build_shared_t2_client(timeout={timeout})."
                )
            self._client = client
            self._owns_client = False
        else:
            self._client = httpx.Client(timeout=timeout, **_bearer_httpx_kwargs())  # nexus-ec37o
            self._owns_client = True

    def close(self) -> None:
        """Close the keep-alive connection pool (idempotent).

        A no-op when this store did not construct its own ``httpx.Client``
        (``client=`` was injected at construction, nexus-m20mf P3) -- the
        OWNER of an injected client is whoever built and passed it in, and
        that caller is responsible for closing it exactly once, after
        every store sharing it is done. Closing it here would tear down
        the pool out from under every sibling store still holding the same
        reference.
        """
        if self._owns_client:
            self._client.close()

    # ── Credential / endpoint refresh ───────────────────────────────────────

    def _apply_data_token_override(self) -> None:
        """Substitute a self-minted data token for the resolved
        ``self._token`` when a ``mint_token`` credential is configured
        (nexus-wrwb7, RDR-005 2a).

        Skipped when the caller EXPLICITLY pinned ``_token`` at
        construction (``self._token_pinned``) -- a test fixture pinning a
        token for a fake server must not have it silently swapped out.
        A mint FAILURE (:class:`~nexus.db.data_token.DataTokenMintError`)
        propagates uncaught -- a half-provisioned install (mint_token
        configured but bad/unreachable) must surface, never fall back
        silently to the stale/static token.

        ``getattr(..., True)`` (not a bare attribute access): an instance
        built via ``SomeAdopter.__new__(SomeAdopter)`` bypassing
        ``__init__`` -- a real, widely-used pattern across this mixin's
        nine adopters' test suites (``HttpCatalogClient``,
        ``HttpTaxonomyStore``, ``HttpTelemetryStore``,
        ``HttpDocumentAspectsStore``, etc.) -- has no ``_token_pinned``
        attribute at all. Defaulting to ``True`` (pinned/no-op) rather than
        crashing with ``AttributeError`` mirrors the identical fix applied
        to ``HttpScratchStore``'s bespoke copy of this method after the
        exact AttributeError surfaced live in
        ``tests/test_scratch_cmd_service_errors.py`` (nexus-wrwb7).
        """
        if getattr(self, "_token_pinned", True):
            return
        from nexus.db.data_token import get_data_token_manager  # noqa: PLC0415 — deferred to avoid circular import

        token = get_data_token_manager().bearer_for(self._base_url, self._tenant)
        if token is not None:
            self._token = token

    def _auth_headers(self) -> dict[str, str]:
        """Build the auth headers FRESH from the CURRENT cached token.

        Never baked once at ``__init__`` — this is what lets a same-instance
        retry (after :meth:`_invalidate_and_reresolve`) actually pick up a
        rotated credential instead of resending the same stale header.

        nexus-kqnlg: also proactively re-applies :meth:`_apply_data_token_override`
        on EVERY call, not just at construction and post-401 re-resolution.
        Without this, a long-lived instance (the aspect worker's singleton
        ``HttpAspectQueue`` is the measured case — see
        ``nexus.db.t2.http_aspect_queue.HttpAspectQueue.claim_batch``'s own
        docstring) only ever refreshed its cached ``self._token`` reactively,
        on a 401 via :meth:`_invalidate_and_reresolve`. ``DataTokenManager``
        already refuses to serve a token once less than
        :data:`~nexus.db.data_token._REFRESH_THRESHOLD` (20%) of its TTL
        remains (:meth:`~nexus.db.data_token.DataTokenManager._needs_refresh`)
        — but that check only ever ran again when something called
        :meth:`~nexus.db.data_token.DataTokenManager.bearer_for` a second
        time, which nothing did between construction and the first 401. The
        engine therefore 401'd an already-expired token, the worker
        re-minted reactively, and the retry succeeded — one wasted round
        trip plus WARN-level edge noise per expiry (measured: tokens
        presented 40s-4min past their own ``expires_at``). Mirrors
        ``http_vector_client._request_once``'s per-request
        ``get_data_token_manager().bearer_for(...)`` call — T3 never had
        this gap because it never caches a token across requests to begin
        with.

        Cheap on the common (fresh) path: ``bearer_for`` is a per-key
        ``threading.Lock`` acquire plus a dict lookup and an in-process TTL
        comparison when the cached entry is not yet due for refresh — it
        mints (a real HTTP round trip) ONLY when within the margin, exactly
        as it already does for every other caller. A no-op (returns
        immediately) for a pinned-token instance or an unconfigured install,
        identical to :meth:`_apply_data_token_override`'s own contract.
        """
        self._apply_data_token_override()
        return {
            "Authorization": f"Bearer {self._token}",
            "X-Nexus-Tenant": self._tenant,
            "Content-Type": "application/json",
            # RDR-223 Phase 3 Step 2 (nexus-z0o2p.24): names this client to the engine's logs.
            **client_identity_headers(),
        }

    def _invalidate_data_token_on_401(self, exc: httpx.HTTPStatusError) -> tuple[Any, bool, str, str]:
        """Apply the nexus-umue1 401 single-flight+futility guard (porting
        nexus-r0d37 defect 2's T1 fix to the shared ``DataTokenManager``),
        or fall back to the pre-existing unconditional invalidate when the
        guard does not apply.

        The guard applies only when a ``mint_token`` credential is
        configured AND this instance's token is not pinned
        (``self._token_pinned``) — a pinned instance never touched the
        manager's cache to begin with (see
        :meth:`_apply_data_token_override`), so there is nothing here for
        the guard to coordinate; falling through to the plain
        ``invalidate()`` call is a harmless no-op in that case exactly as
        it always has been.

        Returns ``(manager, reminted, key_base_url, key_tenant)``.
        ``manager`` is ``None`` when the guard did not apply — the caller
        must not call
        :meth:`~nexus.db.data_token.DataTokenManager.mark_remint_futile`
        in that case, since no manager-tracked mint happened for this
        call. ``reminted`` is ``True`` only when THIS call actually
        invalidated the manager's cached entry (see
        :meth:`~nexus.db.data_token.DataTokenManager.invalidate_if_current`)
        — the caller should mark the key futile if its own retry still
        401s.

        ``key_base_url``/``key_tenant`` (CRE Significant, nexus-umue1
        review round 2) are ``self._base_url``/``self._tenant`` CAPTURED
        HERE, before the caller's subsequent
        :meth:`_invalidate_and_reresolve` call can reassign
        ``self._base_url`` (the common not-pinned shape re-resolves it via
        ``resolve_service_endpoint()``, which has no caching of its own —
        a coincidental supervisor restart in this exact window would
        return a different host:port). The caller MUST use these
        returned values, never ``self._base_url``/``self._tenant`` again,
        for BOTH ends of this guard's bookkeeping — otherwise a
        still-401 retry's ``mark_remint_futile`` call could target a key
        that was never the subject of THIS call's ``invalidate_if_current``
        (mirrors T3's ``_stale_base_url`` local in
        ``http_vector_client.py``, which gets this right already).

        Either way the caller proceeds to :meth:`_invalidate_and_reresolve`
        and retries unconditionally: a skipped invalidate just means the
        retry resends the current (unchanged) cached token instead of a
        freshly minted one.
        """
        key_base_url = self._base_url
        key_tenant = self._tenant
        from nexus.db.data_token import get_data_token_manager  # noqa: PLC0415 — deferred to avoid circular import

        manager = get_data_token_manager()
        if not manager.is_configured() or getattr(self, "_token_pinned", True):
            manager.invalidate(key_base_url, key_tenant)
            return None, False, key_base_url, key_tenant
        sent_bearer = exc.response.request.headers.get("Authorization", "")
        # invalidate_if_current compares against the RAW token the cache
        # stores, never the "Bearer "-prefixed header value.
        sent_token = sent_bearer.removeprefix("Bearer ")
        reminted = manager.invalidate_if_current(key_base_url, key_tenant, sent_token)
        return manager, reminted, key_base_url, key_tenant

    def _note_data_token_response(self, resp: httpx.Response) -> None:
        """Clear the manager's remint-futility flag for this
        ``(base_url, tenant)`` once ANY response comes back non-401
        (nexus-umue1, porting nexus-r0d37 defect 2's T1
        ``_note_bearer_accepted`` to the shared ``DataTokenManager``). A
        404 counts — the bearer and tenant both resolved, the endpoint
        merely had nothing there. Scoping the clear to the window where
        the futility condition can actually hold is what keeps it a
        rate-limit guard rather than a permanent disabling of a heal that
        works in other failure modes.

        Skipped for a pinned-token instance (test fixture pattern): it
        never touches the manager's cache for this key in the first place
        (see :meth:`_apply_data_token_override`), so clearing here would
        be a stray write against a key this instance never actually uses.
        """
        if resp.status_code == 401:
            return
        if getattr(self, "_token_pinned", True):
            return
        from nexus.db.data_token import get_data_token_manager  # noqa: PLC0415 — deferred to avoid circular import

        manager = get_data_token_manager()
        if manager.is_configured():
            manager.clear_remint_futile(self._base_url, self._tenant)

    def _invalidate_and_reresolve(self) -> None:
        """Re-resolve credential/endpoint state and update the NON-PINNED
        cached field(s) only.

        Mirrors ``__init__``'s own 3-way resolution branch EXACTLY
        (substantive-critic Critical finding, nexus-bikit.4 review round
        1): the ``base_url``-pinned-but-``token``-not-pinned case must
        re-resolve via :func:`_resolve_token_only`, NOT the full
        :func:`resolve_service_endpoint` — the whole reason that helper
        exists is that full resolution wrongly demands host/port ALSO be
        independently resolvable. The construction-time fix
        (``__init__``'s ``elif _token is None: _token =
        _resolve_token_only()`` branch) was landing in this same review
        round without a matching update HERE, which would have left this
        exact retry path broken for exactly the callers the construction
        fix was meant to unblock: they'd construct successfully, then hit
        ``RuntimeError: nexus-service endpoint is not resolvable`` on the
        very first self-heal attempt.

        ``resolve_service_endpoint()``/``_resolve_token_only()`` have no
        caching of their own, so "invalidate" here just means "discard our
        stale instance field(s) and re-call the right resolver" — updating
        ``self._base_url`` (when not pinned) is what actually fixes the
        f2qvx connection-refused case (a header-only refresh would still
        be pointed at a dead port after a supervisor restart).

        Honors the constructor's own pin contract: a half that was
        EXPLICITLY supplied at ``__init__`` (``self._base_url_pinned`` /
        ``self._token_pinned``) is never silently overwritten here. If
        BOTH halves are pinned, there is nothing this retry could actually
        change — re-issuing the identical request would just fail
        identically, so this raises a clear error instead of a pointless
        (and potentially misleading, "it retried and still failed") retry.

        Budget arithmetic (nexus-7dsgp, GH #1405 defect 1 — "must not stack
        with existing retry wrappers into unbounded totals"): both
        resolution branches below pass
        ``wait_budget_s=DEFAULT_LEASE_WAIT_BUDGET_S`` (12s), bounding ONLY
        the added lease-republication wait. This method is called from
        ``_send`` AFTER the first ``_once_with_gateway_retry()`` attempt
        has already failed and BEFORE the second (retry) attempt, which
        itself may re-enter the gateway backoff loop
        (``_GATEWAY_RETRY_SLEEPS`` = 2+5+10 = 17s across up to 3 attempts,
        each bounded by the client's ``timeout`` — 30s default). Worst
        case for one ``_send`` call: first attempt (~30s connect timeout,
        no gateway loop for a connection-class error) + this method's 12s
        lease wait + second attempt (up to 30s connect timeout, or up to
        17s extra if it hits gateway-transient codes instead) — bounded at
        roughly the pre-existing 2x-attempt total plus a fixed 12s, never
        unbounded. This is a PER-CALL bound; the outer T1-CLI aggregate
        across multiple sequential calls is nexus-by875's scope, not this
        method's.
        """
        if self._base_url_pinned and self._token_pinned:
            raise RuntimeError(
                f"{type(self).__name__}: cannot self-heal — both base_url "
                "and token were explicitly pinned at construction (not "
                "resolved via resolve_service_endpoint()); a retryable "
                "failure against a fully pinned endpoint is not "
                "recoverable by re-resolving"
            )
        if self._base_url_pinned:
            # base_url pinned, token not -- mirror __init__'s matching
            # branch: resolve ONLY the token, never demand host/port also
            # be independently resolvable.
            self._token = _resolve_token_only(self._base_url, wait_budget_s=DEFAULT_LEASE_WAIT_BUDGET_S)
        else:
            base_url, token = resolve_service_endpoint(wait_budget_s=DEFAULT_LEASE_WAIT_BUDGET_S)
            self._base_url = base_url.rstrip("/")
            if not self._token_pinned:
                self._token = token
        # nexus-wrwb7: re-apply the data-token override AFTER re-resolving
        # the static half above -- self._send() already invalidated the
        # manager's cached entry for this (base_url, tenant) before calling
        # this method, so this mints fresh rather than replaying a stale one.
        self._apply_data_token_override()
        _log.info(
            "refreshable_http_store.reresolved",
            store=type(self).__name__,
            endpoint=log_endpoint(self._base_url),
        )

    # ── Public transport (subclasses call these, never self._client directly) ──

    @property
    def _catalog_registrar(self) -> "_EndpointRegistrar":
        """A catalog writer factory bound to THIS store's endpoint, bearer
        and tenant, for a registration that must land on the engine this
        store writes to.

        ``write_with_registration_retry`` / ``ensure_collection_registered``
        default to the process-wide shared catalog client, which resolves
        its endpoint from the ambient environment. A store constructed
        against an explicit ``base_url``/``_token`` (the chash integration
        harness, tenant tooling, any second engine) would then register on
        whichever engine the environment names and write to its own, and
        the write 422s "not registered". Before nexus-w1ip the shared client
        memoised whatever endpoint it first saw, which hid this by accident;
        the slot's endpoint-key eviction made it visible (local-service gate
        red, 2026-09-14). Every store on this mixin that pre-registers a
        collection passes ``registrar=self._catalog_registrar``.

        A PROPERTY, not a plain method: it must return an
        :class:`_EndpointRegistrar` instance (carrying ``.scope`` for the
        corpus-side cache, nexus-w1ip follow-up gap 1) each time it is
        read, not a bound method with nowhere to hang that attribute.
        Cheap and safe to read unconditionally (every one of the 13
        write-path call sites does, as a plain argument expression) —
        it stores a reference to THIS store, never a snapshot; see
        :class:`_EndpointRegistrar`'s own docstring for why it must not
        read ``self._base_url`` here.
        """
        return _EndpointRegistrar(self)

    def _post(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        idempotent: bool = True,
        timeout: float | None = None,
        retry_read_timeout: bool = True,
        mutates: bool = True,
    ) -> Any:
        """POST JSON *payload* to *path*; self-heals once on a retryable error.

        ``mutates`` (nexus-a2qhz) defaults to ``True`` — the safe direction,
        since most ``_post`` call sites across the adopter stores really are
        writes. A handful of callers send a READ (a search/query/lookup
        whose parameters do not fit a GET query string, e.g.
        ``HttpMemoryStore.search``, ``HttpCatalogClient.traverse``,
        ``HttpPlanLibrary.search_plans``) over POST; those pass
        ``mutates=False`` to exempt themselves from
        :func:`~nexus.db.service_endpoint.guard_production_write` (see
        :meth:`_send`). Never flip this for a call that writes.

        ``idempotent=False`` (nexus-tjvgf) disables BOTH retry axes for
        operations where a lost-response retry double-applies server-side
        (queue claims, counter increments, content-appending merges), with
        one carve-out: a definitive 401 still re-mints and retries once
        (nexus-ig3qe — the operation provably never executed) — see
        :meth:`_send`.

        ``timeout`` (nexus-y9t08) is an OPTIONAL per-request override —
        omitted (``None``, the default) means "no override", so the call
        rides the client-wide ``_DEFAULT_TIMEOUT_S`` exactly as before this
        kwarg existed. When supplied, it is forwarded to httpx's own
        per-request ``timeout=`` (``Client.request(..., timeout=...)``),
        which overrides the client-wide default for THIS call only — the
        underlying ``httpx.Client``'s constructor-time timeout, and every
        other call through this same instance, is untouched. This is the
        primitive a caller with one occasionally-slow endpoint (e.g. a
        synchronous server-side embed) reaches for instead of bumping the
        whole client's timeout, which would make a genuinely hung ordinary
        call take just as long to surface.

        ``retry_read_timeout`` (nexus-y9t08 CRITICAL 1 correction): default
        ``True`` preserves the existing self-heal behavior — a
        ``httpx.ReadTimeout`` on this call is retried exactly once, same
        as every other exception :func:`_is_retryable_endpoint_error`
        recognizes. Pass ``False`` to opt THIS call out of retrying a
        ``ReadTimeout`` specifically (every other retryable exception type
        — ``ConnectError``/``ConnectionRefusedError``/
        ``ConnectionResetError``/etc. — is unaffected by this flag and
        still retries normally). The combined-write chunk-carrying POST
        (``HttpCatalogClient.write_manifest_many``) is the only caller
        that passes ``False``, matching the predecessor
        ``HttpVectorClient.upsert_chunks`` path's deliberate exclusion of
        ALL timeouts from ITS retry classifier
        (``http_vector_client.py:779-784``) for the identical
        synchronous-server-side-embed shape, where a retried timeout
        starts a second, uncancelled embed on top of one that may still
        be running server-side.
        """
        kwargs: dict[str, Any] = {
            "json": payload,
            "idempotent": idempotent,
            "retry_read_timeout": retry_read_timeout, "mutates": mutates,
        }
        if timeout is not None:
            kwargs["timeout"] = timeout
        from nexus.registration_retry import post_with_registration_retry  # noqa: PLC0415 — RDR-229 P3.1: a write refused with the typed unregistered 422 re-registers once, here for every store
        return post_with_registration_retry(self, path, kwargs, mutates=mutates)

    def _get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        idempotent: bool = True,
        timeout: float | None = None,
        retry_read_timeout: bool = True,
    ) -> Any:
        """GET *path*; self-heals once on a retryable error.

        ``timeout`` (nexus-m20mf P3 fold-in, round-2 critique finding 2):
        the SAME optional per-request override :meth:`_post` has carried
        since nexus-y9t08 -- ``None`` (default) means "no override, ride
        the client-wide default exactly as before this kwarg existed".
        Added specifically so a caller needing a strict per-call cap (e.g.
        ``HttpAspectQueue``'s diagnostic queue-depth probe, which must
        never block longer than a couple of seconds even against a
        shared, longer-timeout client) can get one WITHOUT giving up a
        shared client -- see :meth:`_post`'s docstring for the full
        rationale, identical here.

        ``retry_read_timeout`` (nexus-8t9w8 fold-in): ``_post`` has
        carried this since nexus-y9t08 and ``_get`` had not -- an
        inconsistency this closes, not a new mechanism. Default ``True``
        preserves the existing self-heal behavior (a ``ReadTimeout``
        retries exactly once, same as any other retryable exception).
        Pass ``False`` when *timeout* is itself a shrinking, caller-
        computed remaining-budget clamp (``t2_prefix_scan``'s per-
        namespace snippet loop, mirroring the stamp-budget fix) --
        without it, a clamped-short call that times out gets retried
        with the SAME clamp value, silently doubling the wait against a
        budget that was deliberately shortened to avoid exactly that.
        See :meth:`_post`'s docstring for the full rationale.
        """
        kwargs: dict[str, Any] = {
            "params": params,
            "idempotent": idempotent,
            "retry_read_timeout": retry_read_timeout,
        }
        if timeout is not None:
            kwargs["timeout"] = timeout
        return self._send("GET", path, **kwargs)

    def _delete(self, path: str, params: dict[str, Any] | None = None, *, idempotent: bool = True) -> Any:
        """DELETE *path*; self-heals once on a retryable error.

        Mirrors ``_get``'s shape (no request body, query-string params) —
        added during ``HttpMemoryStore`` adoption (nexus-bikit.4) when its
        ``delete()`` method was found to still be calling
        ``self._client.delete(...)`` inline because the mixin had no
        ``_delete`` convenience method yet.
        """
        return self._send("DELETE", path, params=params, idempotent=idempotent)

    # ── Internal ─────────────────────────────────────────────────────────────

    def _send(
        self,
        method: str,
        path: str,
        *,
        idempotent: bool = True,
        retry_read_timeout: bool = True,
        mutates: bool = True,
        **kwargs: Any,
    ) -> Any:
        """One round-trip, with ONE re-resolve-and-retry on a retryable error.

        ``retry_read_timeout=False`` (nexus-y9t08): a caught
        ``httpx.ReadTimeout`` raises immediately, bypassing the self-heal
        retry below, WITHOUT changing how any other exception type in the
        except tuple is classified — see :meth:`_post`'s docstring for the
        narrow, single-caller rationale. Consumed here (never forwarded
        into ``**kwargs``, which flows all the way to
        ``httpx.Client.request(...)`` and would TypeError on an unknown
        kwarg).

        ``idempotent=False`` (nexus-tjvgf): the request is issued EXACTLY
        ONCE per credential — no gateway 502/503/504 backoff loop, no
        transport-error re-resolve-and-retry. For a non-idempotent
        server-side operation a lost RESPONSE after a successful apply
        means a retry double-applies (a re-claimed queue row orphaning the
        first claim; a retry-budget counter double-incremented toward
        premature terminal failure; a merge appending the same content
        twice). The caller sees the raise and owns recovery — every
        production call site of the opted-out verbs already sits under
        ``mcp_infra._service_t2_write_locked``, which evicts + rebuilds
        the store singleton on a genuine connectivity failure
        (``nexus.retry._is_connectivity_error`` —
        ``httpx.TransportError``/``ConnectionError``/``TimeoutError``, not
        "any raise": nexus-0dpli narrowed this so a routine business
        exception no longer evicts a healthy singleton out from under
        concurrent sibling callers), so no supervisor-restart resilience
        is lost by opting out.

        EXCEPTION carved out of the opt-out (nexus-ig3qe): a definitive
        HTTP **401** re-mints/re-resolves the credential and retries
        EXACTLY ONCE, even for non-idempotent verbs. The double-apply
        hazard the opt-out guards against requires the server to have
        POSSIBLY EXECUTED the operation — true for every lost-response
        transport shape, false for a 401: the engine's AuthFilter rejects
        the request BEFORE the handler runs, so a 401 response is proof
        the operation did NOT apply and a single retry with a fresh
        credential cannot double-claim/double-increment/double-append.
        Without this carve-out the long-running aspect worker's
        ``claim_batch`` hammered the managed engine with an expired data
        token forever (218 claim 401s measured by conexus on 2026-08-31
        alone — the token has a TTL and the opted-out path had no way to
        re-mint). Skipped when BOTH halves were explicitly pinned at
        construction (a test fixture against a fake server): re-resolving
        could not change anything, so the 401 propagates exactly as
        before. The retry attempt itself stays single-shot (no gateway
        loop) and a second 401 propagates — no loops.

        The never-executed claim is verified END TO END. Engine: stacked
        review 2026-08-31 — AuthFilter is the sole filter and always
        rejects before chain.doFilter. Edge: conexus verified per hop at
        their main f664387 (2026-08-31 exchange, recorded on
        conexus-07dz) — the ALB has no auth action (WAF blocks are 403),
        the CP AuthFilter's both 401 sites return without invoking
        downstream, EdgeProxyHandler authors zero 401s (post-forward
        failures map exhaustively to 502/504) and relays the engine's
        status verbatim, and the nginx TLS sidecar can author
        400/413/502/504 but never 401. So every observed 401 is either
        engine-authored-and-relayed or edge-authored strictly before
        forwarding — never executed, both ways. Blast radius if some
        future edge breaks this: one re-claimed queue row, recovered by
        ``reclaim_stale``.

        Mirrors ``http_vector_client._request``'s FULL two-axis shape
        (nexus-1ytp6 — the original port carried only the first axis):

        - Gateway axis (inner): 502/503/504 get a bounded backoff retry
          (``_GATEWAY_RETRY_CODES`` / ``_GATEWAY_RETRY_SLEEPS``, imported
          from the reference) on BOTH the initial attempt and the
          post-re-resolve attempt, exactly as the reference applies
          ``_once_with_gateway_retry`` on both sides of its invalidate.
        - Endpoint axis (outer): a retryable auth/connection error
          invalidates + re-resolves, then retries EXACTLY ONCE. A second
          failure (of ANY kind) propagates untouched — no retry loops.

        nexus-a2qhz: every non-``GET`` verb WITH ``mutates=True`` (the
        default — ``DELETE`` always, ``POST`` unless the caller passed
        ``mutates=False`` for a read-shaped POST) routes through
        :func:`~nexus.db.service_endpoint.guard_production_write` BEFORE
        this method's first network attempt — a dev-checkout process with
        no explicit ``NX_SERVICE_*`` override and no opt-in is refused
        here, before ``_request_once`` ever dials ``self._base_url``.
        Reads (``GET``, or a POST call site that declared ``mutates=False``)
        are never guarded.
        """
        if method != "GET" and mutates:
            guard_production_write(self._base_url)
        if not idempotent:
            try:
                return self._request_once(method, path, **kwargs)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 401:
                    raise
                if getattr(self, "_base_url_pinned", True) and getattr(self, "_token_pinned", True):
                    note_refusal_survived(exc.response)   # nexus-c6t9v.3.10
                    raise  # fully pinned: nothing a re-resolve could change
                # nexus-ig3qe: 401 = rejected by the auth layer BEFORE the
                # handler ran — the operation provably did not apply, so one
                # retry with a fresh credential is safe even here. See the
                # docstring's carve-out paragraph.
                _log.info(
                    "refreshable_http_store.non_idempotent_401_remint",
                    store=type(self).__name__,
                    method=method,
                    path=path,
                )
                manager, reminted, key_base_url, key_tenant = self._invalidate_data_token_on_401(exc)
                self._invalidate_and_reresolve()
                try:
                    return self._request_once(method, path, **kwargs)
                except httpx.HTTPStatusError as retry_exc:
                    after_failed_retry(retry_exc, manager, reminted, key_base_url, key_tenant)
                    raise
        try:
            return self._once_with_gateway_retry(method, path, **kwargs)
        except (
            httpx.HTTPStatusError,
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.ReadError,
            httpx.ReadTimeout,
            httpx.WriteError,
            httpx.WriteTimeout,
            httpx.CloseError,
            httpx.RemoteProtocolError,
            ConnectionRefusedError,
            ConnectionResetError,
            ConnectionAbortedError,
        ) as exc:
            if (isinstance(exc, httpx.ReadTimeout) and not retry_read_timeout) or (isinstance(exc, httpx.TimeoutException) and (
                    left := _hook_deadline_left()) is not None and retry_past_deadline(True, left, _numeric_timeout(  # c6t9v.1.12
                        kwargs["timeout"] if "timeout" in kwargs else getattr(getattr(self, "_client", None), "timeout", None)))):
                raise
            if not _is_retryable_endpoint_error(exc):
                raise
            _log.info(
                "refreshable_http_store.retry",
                store=type(self).__name__,
                method=method,
                path=path,
                reason=type(exc).__name__,
            )
            is_401 = isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 401
            if is_401:
                # nexus-umue1: single-flight + futility guard (porting nexus-r0d37 defect 2) -- see
                # _invalidate_data_token_on_401. key_base_url/key_tenant are CAPTURED there, before
                # _invalidate_and_reresolve() below can reassign self._base_url (CRE Significant, review
                # round 2) -- use them, never self._base_url/self._tenant again, in the closing except
                # block's mark_remint_futile call.
                manager, reminted, key_base_url, key_tenant = self._invalidate_data_token_on_401(exc)
            else:
                # nexus-wrwb7: drop any cached self-minted data token for this
                # exact (base_url, tenant) BEFORE re-resolving -- otherwise
                # _apply_data_token_override() inside _invalidate_and_reresolve
                # would just hand back the same (possibly 401-rejected) cached
                # token instead of re-minting. Harmless no-op when unconfigured
                # or nothing was cached. Connection-class errors keep this UNCONDITIONAL
                # invalidate; the nexus-umue1 guard applies only to a 401 (module docstring).
                key_base_url, key_tenant = self._base_url, self._tenant
                from nexus.db.data_token import get_data_token_manager  # noqa: PLC0415 — deferred to avoid circular import

                get_data_token_manager().invalidate(key_base_url, key_tenant)
                manager, reminted = None, False
            self._invalidate_and_reresolve()
            try:
                return self._once_with_gateway_retry(method, path, **kwargs)
            except httpx.HTTPStatusError as retry_exc:
                after_failed_retry(retry_exc, manager, reminted, key_base_url, key_tenant)
                raise

    def _once_with_gateway_retry(self, method: str, path: str, **kwargs: Any) -> Any:
        """One logical attempt, riding out gateway-transient 502/503/504s.

        Ported from ``http_vector_client._request``'s inner
        ``_once_with_gateway_retry`` (nexus-1ytp6): T2 and T3 resolve the
        SAME managed endpoint, so a T2 write during a redeploy window sees
        the same brief proxy 502/503 the reference's production incident
        (live 504, 2026-07-04) documented. All other HTTP errors propagate
        immediately — 4xx/500 are not transient.

        Idempotency caveat (nexus-tjvgf — the reference's "every caller is
        idempotent" claim does NOT transfer wholesale to this mixin's
        adopter set): MOST adopted-store operations are natural-id
        upserts/reads/deletes where a lost-response retry is safe, but
        ``HttpAspectQueue.claim_next``/``claim_batch`` (SELECT ... FOR
        UPDATE SKIP LOCKED + mark-in-progress), ``mark_retry`` (a
        server-side counter increment), and ``put_or_merge``'s merge
        branch (content append) are not. RESOLVED (nexus-tjvgf): those
        verbs pass ``idempotent=False`` and never reach this loop — this
        method may assume its caller's operation is retry-safe.

        nexus-r46u9: a 504 on a server-side-embedding write route
        (:func:`~nexus.db.gateway_backoff._is_embed_server_side_write_path`)
        floors EVERY scheduled sleep at
        :data:`~nexus.db.gateway_backoff._EMBED_WRITE_504_BACKOFF_FLOOR_S`
        (30s) instead of the raw schedule — identical reasoning, floor, and
        log EVENT NAME to ``http_vector_client._request``'s
        (``vector_gateway_retry_embed_write_504``, deliberately NOT this
        module's ``refreshable_http_store.*`` namespace, so the two layers'
        floored waits are one grep/log-query across both) — see that
        function's docstring. Applied here because the combined write
        (``/v1/catalog/manifest/write_many`` with inline ``chunks=``) was
        the HEADLINE failure mode of the production incident this floor
        exists for (77 of 101 edge timeouts). The outgoing JSON body
        (``kwargs.get("json")``) is passed to the classifier so a
        chunk-carrying write_many page floors and a manifest-only page
        does not (this client always passes the body; there is no
        body-unavailable case). 502/503 on any route, and 504 on any non-embed-write
        route, keep the unfloored schedule (and the unfloored
        ``refreshable_http_store.gateway_retry`` event name).
        """
        embed_write_path = _is_embed_server_side_write_path(path, kwargs.get("json"))
        slept_until: float | None = None
        schedule: tuple[float | None, ...] = (*_GATEWAY_RETRY_SLEEPS, None)
        on_floor_schedule = False   # RDR-229 P4.0: a boot_floor 503 swaps in the longer, Retry-After-paced schedule once
        i = -1   # the index into schedule, and the attempt count the log lines show less one
        while True:
            i += 1
            delay = schedule[i]
            # nexus-v1929: another process's 503 holds this one too, before every send.
            hold_url = getattr(self, "_base_url", "")
            if not isinstance(hold_url, str):
                hold_url = ""
            max_wait = _numeric_timeout(kwargs.get("timeout", getattr(getattr(self, "_client", None), "timeout", None)))
            hook_left = _hook_deadline_left()
            if hook_left is not None:
                # nexus-wfmfi: the hook's own deadline outranks the hold, and is passed
                # in as the budget so a slot the hook could not use is never claimed.
                max_wait = hook_left if max_wait is None else min(max_wait, hook_left)
            held_s = gateway_hold.wait_before_attempt(after=slept_until, max_wait=max_wait, url=hold_url)
            if held_s > 0.0:
                _log.info(
                    "refreshable_http_store.gateway_hold_wait",
                    store=type(self).__name__, path=path, attempt=i + 1, sleep_s=held_s,
                )
                time.sleep(held_s)
            try:
                result = self._request_once(method, path, **kwargs)
            except httpx.HTTPStatusError as exc:
                reason = gateway_hold.reason_from_body(_response_body(exc.response)) if exc.response.status_code == 503 else None
                if reason == BOOT_FLOOR_REASON and boot_floor_is_permanent(_response_body(exc.response)):
                    raise   # RDR-229 P4.0: the engine names a cause no wait lifts (pg_background); the typed error carries it to the CLI
                if reason == BOOT_FLOOR_REASON and not on_floor_schedule:
                    if boot_floor_still_held(hold_url):
                        raise
                    # RDR-229 P4.0: the engine is serving migration-only for a bounded while; keep asking at its Retry-After.
                    schedule = boot_floor_schedule(parse_retry_after(exc.response.headers))
                    on_floor_schedule, i = True, 0
                    delay = schedule[0]
                    _log.warning("refreshable_http_store.boot_floor_wait", store=type(self).__name__, path=path, note="engine boot floor: waiting for it to lift")
                if on_floor_schedule and delay is None:
                    note_boot_floor_exhausted(hold_url)   # nexus-p2m1x.35: the window is spent; later calls read /v1/status before they wait
                if exc.response.status_code not in _GATEWAY_RETRY_CODES or delay is None:
                    raise
                floored = exc.response.status_code == 504 and embed_write_path
                sleep_s = max(delay, _EMBED_WRITE_504_BACKOFF_FLOOR_S) if floored else delay
                # An engine deadline 503 is about this request, not an overloaded edge.
                if exc.response.status_code == 503 and not exc.response.headers.get(DEADLINE_OUTCOME_HEADER):
                    # nexus-v1929: the hold is shared with every client on this config dir.
                    # nexus-cphvg: an engine reason in the body (tenant_creation_busy) is
                    # about one tenant, not the edge, so it holds no one else.
                    sleep_s = gateway_hold.record_503(
                        sleep_s,
                        retry_after=parse_retry_after(exc.response.headers),
                        url=hold_url,
                        reason=reason,
                    )
                hook_left = _hook_deadline_left()
                if hook_left is not None and sleep_s >= hook_left:
                    # nexus-wfmfi: a caller with a hard deadline (the SubagentStart T2 scan) cannot
                    # use a retry that starts after it: hold plus slot reach about 60 s, so give up now.
                    _log.warning(
                        "refreshable_http_store.gateway_retry_past_deadline",
                        store=type(self).__name__, path=path, code=exc.response.status_code,
                        attempt=i + 1, sleep_s=sleep_s, left_s=hook_left,
                    )
                    raise
                _log.warning(
                    "vector_gateway_retry_embed_write_504" if floored
                    else "refreshable_http_store.gateway_retry",
                    store=type(self).__name__,
                    method=method,
                    path=path,
                    code=exc.response.status_code,
                    attempt=i + 1,
                    sleep_s=sleep_s,
                )
                slept_until = time.time() + sleep_s
                time.sleep(sleep_s)
            else:
                gateway_hold.record_success(url=hold_url)
                note_boot_floor_cleared(hold_url, path)   # nexus-p2m1x.35: the engine served a call, so a floor seen earlier is gone
                return result

    def _request_once(self, method: str, path: str, **kwargs: Any) -> Any:
        """One HTTP round-trip against the CURRENTLY resolved base_url.

        A successful response with an empty body (e.g. ``204 No Content`` —
        several T2 endpoints, such as ``HttpMemoryStore.merge_memories``'s
        ``/v1/memory/merge``, respond this way) returns ``None`` rather than
        calling ``resp.json()`` on empty content, which would raise
        ``json.JSONDecodeError`` (found during ``HttpMemoryStore`` adoption,
        nexus-bikit.4, when ``merge_memories`` was routed through ``_post``).
        """
        url = self._base_url + path
        # nexus-ldf2s: every attempt passes the request gate; RDR-253 Step 3: the identity token, one resend on a 401
        resp = request_with_identity(lambda h: self._client.request(method, url, headers=h, **kwargs), before_request, self._auth_headers, method, path)
        self._note_data_token_response(resp)
        self._raise_for_status(resp, path)
        if not resp.content:
            return None
        return resp.json()

    def _raise_for_status(self, resp: httpx.Response, op: str) -> None:
        """Raise a descriptive exception on non-2xx responses.

        Shape matches the existing per-store pattern (e.g.
        ``http_memory_store.py``'s ``_raise_for_status``) so callers of the
        stores that adopt this mixin see the same clean error they get
        today.
        """
        if resp.is_success:
            return
        # RDR-167 (nexus-dngtz.1.10): the client half of the cross-tier pair; the structlog processor stamps the bound
        # correlation_id, and path is the route, never a query or body. DEBUG, shown by -v: this runs on every attempt,
        # before a 401 re-mint and before callers that treat a 400/404/409 as control flow, so a louder level is noise.
        _log.debug("engine_request_failed", status=resp.status_code, path=op)
        # nexus-cmzib: an EDGE-refused request (WAF; positive Server-header
        # test) must never surface its raw HTML error page — render the
        # structured refusal, with the shell-substitution defang hint when
        # the request body carries the measured trigger.
        from nexus.db.edge_refusal import edge_refusal_message  # noqa: PLC0415 — deferred to avoid circular import

        try:
            request_body = resp.request.content.decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 — a streamed/absent request body is diagnostics-only; never fail the error path over it
            request_body = ""
        edge = edge_refusal_message(
            f"{type(self).__name__}.{op}", resp.status_code, resp.headers, request_body,
        )
        if edge is not None:
            raise httpx.HTTPStatusError(edge, request=resp.request, response=resp)
        try:
            detail = resp.json().get("error", resp.text)
        except Exception:  # noqa: BLE001 — boundary catch of undocumented third-party exceptions; non-fatal
            detail = resp.text
        failure = httpx.HTTPStatusError(
            f"{type(self).__name__}.{op} failed: HTTP {resp.status_code}: {detail}",
            request=resp.request,
            response=resp,
        )
        # nexus-mp8ys, nexus-i15oc: the engine refused a write to a retired collection
        # name: a chunk write (the combined write_many / append / append_many), or a
        # taxonomy, aspect, highlight or aspect-queue write. Typed, naming the
        # successor. The superseded and label_reserved types are not HTTPStatusErrors, and the retired
        # no-successor one is a 409 that no ladder retries (both key on 502/503/504 and request_in_flight), so none is resent.
        if resp.status_code == 422:
            # nexus-6pfgb.66 (RDR-236 Phase 4): the engine refused chunk metadata keys on a chunk write
            # (append, append_many, write_many). Typed and final, like the 409s below: not an HTTPStatusError.
            try:
                key_refused = chunk_key_refused_error_from_body(422, resp.json())
            except Exception:  # noqa: BLE001 — an unreadable body is never this error; the generic 422 stands
                key_refused = None
            if key_refused is not None:
                raise key_refused from failure
        if resp.status_code == 409:
            try:
                superseded = superseded_write_error_from_body(409, resp.json())
            except Exception:  # noqa: BLE001 — an unreadable body is never this error; the generic 409 stands
                superseded = None
            if superseded is not None:
                raise superseded from failure
            try:
                retired = retired_no_successor_error_from_body(409, resp.json())
            except Exception:  # noqa: BLE001 — an unreadable body is never this error; the generic 409 stands
                retired = None
            if retired is not None:  # RDR-229 R7: retired with no successor; a 409 either way, so no retry ladder resends it
                raise _RetiredNoSuccessorHttpError(retired, failure) from failure
            try:
                reserved = label_reserved_error_from_body(409, resp.json())
            except Exception:  # noqa: BLE001 — an unreadable body is never this error; the generic 409 stands
                reserved = None
            if reserved is not None:  # RDR-229 P3.7: a reserved label, refused whole; typed so no retry ladder resends it
                raise reserved from failure
            if (lost_seat := superseded_from_response(resp)) is not None:  # RDR-253 Step 3: stop writing, name the holder
                raise lost_seat from failure
        raise failure
