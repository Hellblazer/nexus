# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""HttpTokenStore — thin HTTP client over the RDR-152 token lifecycle endpoints.

The consumer of the ``/v1/tenants/*`` and ``/v1/service-tokens/*`` admin endpoints
(bead nexus-gmiaf.32.3). All SQL lives in the Java service; this client only marshals
requests and parses responses. Used by the ``nx tenant`` and ``nx service token`` CLI.

Config (same contract as the other service clients):
    NX_SERVICE_HOST  — service host (default: 127.0.0.1)
    NX_SERVICE_PORT  — service port (required)
    NX_SERVICE_TOKEN — bearer token used to authenticate the admin call. During the
        bootstrap window this is the shared NX_SERVICE_TOKEN the storage-service
        supervisor publishes; per-tenant minted tokens replace it once provisioned.

The raw minted token is returned ONLY in the issue/rotate/create response and is shown
once by the CLI; the service stores only its hash.
"""

from __future__ import annotations

import os
from typing import Any

import httpx
import structlog

from nexus._log_safe_url import log_endpoint

_log = structlog.get_logger(__name__)

#: Default tenant header value (matches TenantConstants.DEFAULT_TENANT in the service).
DEFAULT_TENANT: str = "default"


# RDR-152 nexus-fjwxh: env-only resolution replaced by the centralized
# resolver (env halves -> ServiceRegistry lease -> fail loud), so the
# T2 service-mode default works wherever the supervisor is running.
# nexus-bgh2j: construction-time resolution gets the SAME evidence-gated
# bounded wait as the nine mixin adopters (call sites unchanged — only
# the alias target moved to the gated resolver).
from nexus.db.client_identity import client_identity_headers
from nexus.db.t2.bearer_transport import bearer_httpx_kwargs
from nexus.db.service_endpoint import (
    resolve_service_endpoint_with_evidence_gate as _resolve_endpoint,
)
from nexus.correlation import stamp_request


class TokenAdminAuthError(httpx.HTTPStatusError):
    """nexus-xzeml: a 401/403 from the token-admin or session surface, with a
    message that names the endpoint, the credential that was sent, the
    engine's own reason, and the remedy. Subclasses ``HTTPStatusError`` so
    callers that already catch that (T1 session start/close) and read
    ``.response.status_code`` are unchanged; the CLI group renders it as one
    message instead of a traceback.

    ``str()`` is ONE line (parts joined by ``"; "``) because the session
    callers log it into single-line structlog records; the CLI prints
    :attr:`lines` one per row."""

    def __init__(self, lines: list[str], *, request: httpx.Request,
                 response: httpx.Response) -> None:
        self.lines = lines
        super().__init__("; ".join(line.strip() for line in lines),
                         request=request, response=response)


def _token_fingerprint(token: str) -> str:
    import hashlib  # noqa: PLC0415 — only on the error path

    return hashlib.sha256(token.encode()).hexdigest()[:8]


def _static_token_source(token: str) -> str:
    """Where a static bearer came from, matched by value so the answer is
    what was actually sent, not what resolution order suggests."""
    from nexus.config import get_credential  # noqa: PLC0415 — deferred to avoid circular import

    if token and os.environ.get("NX_SERVICE_TOKEN", "").strip() == token:
        return "NX_SERVICE_TOKEN env"
    if token and (get_credential("service_token") or "").strip() == token:
        return "service_token in config.yml"
    # Exhaustive because no production caller passes ``_token=`` explicitly
    # (tests do); a new explicit-token caller would need its own label here.
    return "the local supervisor lease"


def _endpoint_reason(resp: httpx.Response, token: str) -> str:
    try:
        parsed = resp.json()
    except ValueError:
        reason = resp.text
    else:
        # An edge or proxy may answer valid JSON that is not an object.
        reason = (str(parsed.get("error") or "") if isinstance(parsed, dict)
                  else str(parsed))
    # Redact BEFORE truncating: a cut landing inside the token would leave a
    # prefix that no longer matches it.
    if token:
        reason = reason.replace(token, "<redacted>")
    return " ".join(reason.split())[:200]


class HttpTokenStore:
    """Client for the token lifecycle admin endpoints.

    Args:
        base_url: Optional override for ``http://<host>:<port>``. When supplied the
            host/port env-vars are ignored; the token env-var is still required unless
            ``_token`` is passed explicitly.
        tenant:   Tenant header to stamp (the wildcard bootstrap token requires one).
        prefer_data_token: nexus-maf9l — the SESSION-lifecycle call sites
            (T1 session start/close in ``db/t1.py``, ``mcp/core.py``,
            ``operators/dispatch.py``) pass True so an ARMED pass-through
            box presents its minted DATA token instead of the static
            credential: there the static token is scope=mint-locked and the
            engine rejects it outside the mint surface, which killed every
            T1 session mint on the first armed box (RDR-005 step (d),
            2026-08-30) the moment its pre-armed leases expired. Mirrors
            the ``bearer_for``-beats-static contract every other store
            carries. The default False is LOAD-BEARING: the admin surface
            (``nx tenant`` / service-token verbs) 403s mint- and
            data-scoped bearers wholesale, so preferring a data token
            there would break admin flows. Unarmed boxes see no change
            (``bearer_for`` returns ``None``); a mint failure raises
            ``DataTokenMintError`` — the designed no-fallback path.
        timeout: seconds for each request (default 30); the doctor's held-canary read passes a short one.
    """

    def __init__(
        self,
        base_url: str | None = None,
        tenant: str = DEFAULT_TENANT,
        *,
        _token: str | None = None,
        prefer_data_token: bool = False,
        timeout: float = 30.0,
    ) -> None:
        self._timeout = timeout
        if base_url is not None:
            if _token is None:
                _token = os.environ.get("NX_SERVICE_TOKEN", "")
                if not _token:
                    raise RuntimeError("NX_SERVICE_TOKEN is required for token administration.")
            self._base_url = base_url.rstrip("/")
        else:
            self._base_url, token = _resolve_endpoint()
            _token = token
        self._tenant = tenant
        self._prefer_data_token = prefer_data_token
        self._using_data_token = False
        self._auth_token = _token or ""
        self._apply_data_token_preference()
        self._client = self._build_client()
        _log.debug("http_token_store.init", endpoint=log_endpoint(self._base_url))

    def _apply_data_token_preference(self) -> None:
        """Replace the static token with the manager's DATA token when
        ``prefer_data_token`` and minting is configured (``bearer_for``
        returns ``None`` otherwise — the unarmed no-op). Re-run after any
        event that overwrites ``_auth_token`` (endpoint rebind), so the
        preference survives it."""
        if not self._prefer_data_token:
            return
        from nexus.db.data_token import get_data_token_manager  # noqa: PLC0415 — deferred to avoid circular import

        token = get_data_token_manager().bearer_for(self._base_url, self._tenant)
        if token is not None:
            self._auth_token = token
            self._using_data_token = True

    def _build_client(self) -> httpx.Client:
        # RDR-198 (closed, declined): this client carries a BAKED
        # Authorization header, so it must NEVER be shared with another
        # store — doing so sends this domain's credential on the other
        # domain's requests. Twelve of the fourteen httpx stores build
        # auth per call and ARE safe to share; these two are the
        # exception. Guarded by
        # tests/test_constructor_baked_auth_clients_not_shared.py.
        # Converting to per-call auth was measured and declined: the
        # shared-pool benefit was 0.07% of an nx_answer call and the
        # indexer turned out not to construct stores per file at all
        # (T2 nexus_rdr/198-research-2, 198-research-3). Convert BEFORE
        # sharing, never after.
        headers = {
            "X-Nexus-Tenant": self._tenant,
            "Content-Type": "application/json",
            # RDR-223 Phase 3 Step 2 (nexus-z0o2p.24): names this client to the engine's logs.
            **client_identity_headers(),
        }
        if self._auth_token:
            # nexus-xzeml: a mint-armed box may resolve no static bearer; an
            # empty "Bearer " is an illegal header value, so send none and let
            # the endpoint's 401 name the problem.
            headers["Authorization"] = f"Bearer {self._auth_token}"
        # RDR-167 Step 2 (nexus-dngtz.1.3): the headers above are baked, so the correlation id is stamped
        # per request instead (set to the bound id, removed when none is bound); every build, the rebind
        # after a lease change included, goes through this method and so carries the hook.
        # verify= is the process-wide SSL context (see HttpScratchStore._build_client): the MCP lifespan opens
        # one of these per session-token refresh, and a per-client context re-read the CA bundle from an install
        # generation that may have been removed since the process started.
        return httpx.Client(
            base_url=self._base_url, headers=headers, timeout=self._timeout,
            **bearer_httpx_kwargs(),  # nexus-ec37o: the proxy and CA come from config.yml, never the environment
            event_hooks={"request": [stamp_request]},
        )

    def _replace_client(self) -> None:
        """Build the new client FIRST and close the old one after, so a failed build leaves the store on an
        open client rather than a closed one (the HttpScratchStore incident, 2026-11-21).

        Unlike HttpScratchStore, this closes the old client at once and its heal paths set the token or URL
        before the build, with no rollback and no lock. That is sound because every caller owns its store
        for one ``with HttpTokenStore(...) as store:`` block in one thread (the MCP lifespan's session-token
        refresh, t1's mint, operator dispatch, ``nx service``/``nx tenant``, backup, doctor): no other thread
        can have a request in flight on the old client, and a build that raises takes the whole store out of
        its ``with`` block. tests/test_http_token_store_single_owner.py pins that every construction in src
        is such a block; a long-lived or shared store needs the scratch store's parking and rollback first."""
        fresh = self._build_client()
        old, self._client = self._client, fresh
        try:
            old.close()
        except Exception:  # noqa: BLE001 — closing the replaced pool is best effort; the new one is in place
            pass

    def _rebind_from_lease(self) -> bool:
        """nexus-om64x: on connection-refused, re-resolve the endpoint from the
        ServiceRegistry lease (bypassing the stale env port) and rebuild the
        client. Returns True if rebound to a NEW endpoint, False otherwise.

        nexus-7dsgp (GH #1405 defect 1): passes
        ``DEFAULT_LEASE_WAIT_BUDGET_S`` so a retry landing in the
        supervisor-respawn gap polls for up to 12s instead of giving up on
        the first miss — the only caller of ``recover_endpoint_from_lease``
        on this store, so the wait applies exactly once per ``_post`` call.
        """
        from nexus.db.service_endpoint import (  # noqa: PLC0415 — deferred local import — avoids import-time cost / circular deps
            DEFAULT_LEASE_WAIT_BUDGET_S,
            recover_endpoint_from_lease,
        )

        recovered = recover_endpoint_from_lease(
            self._base_url, wait_budget_s=DEFAULT_LEASE_WAIT_BUDGET_S
        )
        if recovered is None:
            return False
        new_url, new_token = recovered
        _log.warning("http_token_store.rebind", old=log_endpoint(self._base_url), new=log_endpoint(new_url))
        self._base_url = new_url
        if new_token:
            self._auth_token = new_token
            self._using_data_token = False
        self._apply_data_token_preference()
        self._replace_client()
        return True

    def close(self) -> None:
        """Close the connection pool (idempotent)."""
        self._client.close()

    def __enter__(self) -> HttpTokenStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _post(self, path: str, body: dict[str, Any], *, mutates: bool = True) -> dict[str, Any]:
        """POST *body* to *path*.

        ``mutates`` (nexus-a2qhz) defaults to ``True`` since every write
        method on this class (``create_tenant``, ``issue_token``,
        ``rotate_token``, ``revoke_token``, ``start_session``,
        ``close_session``) calls this. ``list_tokens`` is the one read
        sent over POST (its filter body doesn't fit a GET query string)
        and passes ``mutates=False``. This class is not a
        ``RefreshableHttpStoreMixin`` adopter (bespoke bearer-header-baked
        transport), so it calls
        :func:`~nexus.db.service_endpoint.guard_production_write` directly
        rather than inheriting the mixin's wiring.

        A lost reply does not say whether the engine applied the request
        (nexus-lyfv5), so after ``ReadError`` or ``RemoteProtocolError`` only a
        read is sent again. A resent write could delete a session token minted
        in between, bring a closed session back, answer ``revoked: false`` for
        a revoke that happened, or leave a second live token. ``ConnectError``
        means no connection was made, so every call is sent again after it.
        Each session-mint caller handles a raised mint itself (the MCP server
        defers it, the handoff and the refresh loop back off, a 401 recovers).
        """
        if mutates:
            from nexus.db.service_endpoint import guard_production_write  # noqa: PLC0415 — deferred: only on the mutates=True branch, no circular import (service_endpoint imports no nexus.* modules)

            guard_production_write(self._base_url)
        try:
            resp = self._client.post(path, json=body)
        except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError) as exc:
            # nexus-om64x: stale endpoint (supervisor restarted on a new port; our
            # env port is dead). ConnectError = connect-refused (store reconnects
            # post-restart); RemoteProtocolError/ReadError = TCP RST on a connection
            # that was in flight when the JVM was SIGTERM'd. Re-resolve from the
            # lease and retry ONCE, a write only when it never left (see above).
            if (mutates and not isinstance(exc, httpx.ConnectError)) or not self._rebind_from_lease():
                raise
            resp = self._client.post(path, json=body)
        if (
            resp.status_code == 401
            and self._prefer_data_token
            and self._using_data_token
        ):
            # nexus-maf9l, the adopters' invalidate-and-reresolve contract:
            # one 401 on a DATA token means the cached token went stale
            # server-side (expiry, rotation); invalidate, re-mint via
            # bearer_for, rebuild the baked client, retry ONCE. A second
            # 401 raises. Static-token 401s stay loud immediately.
            from nexus.db.data_token import get_data_token_manager  # noqa: PLC0415 — deferred to avoid circular import

            manager = get_data_token_manager()
            manager.invalidate(self._base_url, self._tenant)
            self._using_data_token = False
            self._apply_data_token_preference()
            self._replace_client()
            resp = self._client.post(path, json=body)
        if resp.status_code in (401, 403):
            raise TokenAdminAuthError(
                self._auth_error_lines(path, resp), request=resp.request, response=resp
            )
        resp.raise_for_status()
        return resp.json()

    def _get(self, path: str) -> httpx.Response:
        """GET *path* with the same stale-endpoint recovery and 401/403 handling as :meth:`_post`; every other
        status, 404 included, is returned for the caller to read (a read never calls the production write guard)."""
        try:
            resp = self._client.get(path)
        except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError):
            if not self._rebind_from_lease():
                raise
            resp = self._client.get(path)
        if resp.status_code in (401, 403):
            raise TokenAdminAuthError(
                self._auth_error_lines(path, resp), request=resp.request, response=resp
            )
        return resp

    def chunks_leaves(self) -> dict[str, Any] | None:
        """The leaves of ``nexus.chunks`` that need attention, named: ``GET /v1/admin/chunks-leaves`` (nexus-i827c).

        The route is operator-only (the root token; ``/v1/status`` carries counts and names no leaf), so a tenant
        or mint credential raises :class:`TokenAdminAuthError` (403) and none at all a 401. ``None`` when the engine
        predates the route (404): a missing route is an older engine, never an error. Any other failure raises
        ``httpx.HTTPStatusError``. Returns the body: ``{"leaves_total", "needing_attention", "leaves": [{"leaf",
        "problems", "rows", "dead_rows", "last_autovacuum", "overdue_state", "pci_index_bytes", ...}], ...}``."""
        resp = self._get("/v1/admin/chunks-leaves")
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        body = resp.json()
        if not isinstance(body, dict):
            raise ValueError(f"GET /v1/admin/chunks-leaves answered {type(body).__name__}, not an object")
        return body

    def admin_storage(self) -> dict[str, Any] | None:
        """Disk headroom of the engine's database: ``GET /v1/admin/storage`` (nexus-6np86).

        Operator-only (the root token), so a tenant or mint credential raises :class:`TokenAdminAuthError` (403) and none
        at all a 401. ``None`` when the engine predates the route (404): a missing route is an older engine, never an
        error. Any other failure raises ``httpx.HTTPStatusError``. Returns the body: ``{"read_at", "databases": [{"name",
        "size_bytes", "current"}], "relations": {"available", "rows": [...]}, "wal": {"available", "bytes", "segments"}
        | {"available": false, "reason"}, "free_space": {"available", "exact", "path", "total_bytes", "usable_bytes",
        "free_bytes"} | {"available": false, "reason"}}``."""
        resp = self._get("/v1/admin/storage")
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        body = resp.json()
        if not isinstance(body, dict):
            raise ValueError(f"GET /v1/admin/storage answered {type(body).__name__}, not an object")
        return body

    def _auth_error_lines(self, path: str, resp: httpx.Response) -> list[str]:
        """nexus-xzeml: say which credential was refused and what to do,
        instead of httpx's bare "Client error '401 Unauthorized'"."""
        from nexus.config import get_credential  # noqa: PLC0415 — deferred to avoid circular import

        token = self._auth_token
        status = resp.status_code
        armed = bool((get_credential("mint_token") or "").strip())
        if self._using_data_token:
            sent = "a data token minted from mint_token"
        elif not token:
            sent = "no bearer (no static service_token is configured)"
        else:
            sent = (f"the static token from {_static_token_source(token)} "
                    f"(sha256 {_token_fingerprint(token)})")
        lines = [
            f"{status} {'Unauthorized' if status == 401 else 'Forbidden'} "
            f"from {log_endpoint(self._base_url)}{path}",
            f"  sent: {sent}",
        ]
        if reason := _endpoint_reason(resp, token):
            lines.append(f"  endpoint said: {reason}")
        if status == 401 and token and not self._using_data_token:
            lines.append("  the endpoint does not accept this token: it is expired, "
                         "revoked, or was issued for a different endpoint")
        if armed and not self._using_data_token:
            lines.append("  this box's other commands authenticate with data tokens "
                         "minted from mint_token; the token-admin surface refuses "
                         "those, so token administration here needs a live tenant "
                         "or operator token")
        if status == 403:
            lines.append("  remedy: use a credential allowed this operation (a tenant "
                         "token acts only on its own tenant; mint, data and "
                         "cross-tenant operations need the operator token)")
        elif self._using_data_token:
            lines.append("  remedy: the minted data token was refused; check mint_token "
                         "and mint_tenant (`nx doctor` reports the self-minting row)")
        elif (get_credential("service_url") or "").strip():
            lines.append("  remedy: set a live token with `nx config set service_token "
                         "<bearer>` or NX_SERVICE_TOKEN; on a managed endpoint, ask "
                         "its operator to issue one")
        else:
            # Local supervisor: config.yml's service_token is not read on
            # this path, only NX_SERVICE_TOKEN and the supervisor's lease.
            lines.append("  remedy: unset a stale NX_SERVICE_TOKEN, or restart the "
                         "supervisor (`nx daemon service start`) to republish its lease")
        return lines

    # ── Lifecycle verbs ─────────────────────────────────────────────────────────

    def create_tenant(self, name: str) -> dict[str, Any]:
        """Mint a new tenant's first token. Returns {tenant, token, token_hash}."""
        return self._post("/v1/tenants/create", {"name": name})

    def issue_token(
        self, tenant: str, label: str | None = None, ttl_seconds: int | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """Issue a bound token. Returns {tenant, token, token_hash}.

        ``scope`` (nexus-868dq): ``None`` preserves the server default
        (``tenant``); ``"mint"`` issues the data-token mint credential
        (operator-only server-side — the conexus-edge provisioning surface).
        """
        body: dict[str, Any] = {"tenant": tenant}
        if label is not None:
            body["label"] = label
        if ttl_seconds is not None:
            body["ttl_seconds"] = ttl_seconds
        if scope is not None:
            body["scope"] = scope
        return self._post("/v1/service-tokens/issue", body)

    def rotate_token(
        self, tenant: str, grace_seconds: int | None = None, scope: str | None = None,
    ) -> dict[str, Any]:
        """Zero-downtime rotate: issue a new token, grace-expire the old. Returns the new
        token (now including its ``scope``).

        ``scope`` (nexus-r3ur5): ``None`` auto-detects the tenant's single live scope,
        or raises ``httpx.HTTPStatusError`` (409) if the tenant holds live tokens of MORE
        THAN ONE scope -- pass an explicit scope to rotate just that one, leaving the
        tenant's other-scoped tokens untouched.
        """
        body: dict[str, Any] = {"tenant": tenant}
        if grace_seconds is not None:
            body["grace_seconds"] = grace_seconds
        if scope is not None:
            body["scope"] = scope
        return self._post("/v1/service-tokens/rotate", body)

    def revoke_token(self, selector: str) -> dict[str, Any]:
        """Revoke a token by hash or unique prefix. Returns {revoked, token_hash?}."""
        return self._post("/v1/service-tokens/revoke", {"selector": selector})

    def list_tokens(self, tenant: str | None = None) -> list[dict[str, Any]]:
        """List token rows (never plaintext). Returns the tokens array."""
        body: dict[str, Any] = {}
        if tenant is not None:
            body["tenant"] = tenant
        return self._post("/v1/service-tokens/list", body, mutates=False).get("tokens", [])

    # ── Session tokens (bead nexus-gmiaf.32.4) ────────────────────────────────

    def start_session(self, session_id: str, ttl_seconds: int | None = None) -> dict[str, Any]:
        """Mint the per-session token for SESSION_ID (tenant from the bearer). Returns
        {session_token, session_id, expires_in_seconds}; the raw token is set into
        NX_T1_SESSION by the caller and shown to no one."""
        body: dict[str, Any] = {"session_id": session_id}
        if ttl_seconds is not None:
            body["ttl_seconds"] = ttl_seconds
        return self._post("/v1/sessions/start", body)

    def close_session(self, session_id: str) -> dict[str, Any]:
        """Delete the per-session token for SESSION_ID. Returns {closed: <count>}."""
        return self._post("/v1/sessions/close", {"session_id": session_id})
