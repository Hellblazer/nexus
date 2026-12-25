# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""HttpScratchStore — thin HTTP client for the RDR-152 Java T1 scratch service.

Drop-in replacement for :class:`~nexus.db.t1.T1Database`.

Activated when ``NX_STORAGE_BACKEND_T1=service`` (or global
``NX_STORAGE_BACKEND=service``).  Requires ``NX_T1_SESSION`` to be set; that
env var replaces the old ``NX_T1_HOST`` / ``NX_T1_PORT`` Chroma discovery
mechanism (RDR-152 bead nexus-gmiaf.13).

Config
------
NX_SERVICE_HOST  — service host (default: 127.0.0.1)
NX_SERVICE_PORT  — service port (required when using service backend)
NX_SERVICE_TOKEN — bearer token (required)
NX_T1_SESSION    — session identifier (required; replaces NX_T1_HOST/PORT)
NX_NEXUS_TENANT  — tenant to stamp on every request (default: "default")

SEARCH BEHAVIOR CHANGE
----------------------
``T1Database.search()`` was **semantic** (ChromaDB ONNX cosine similarity).
``HttpScratchStore.search()`` is **FTS** (Postgres tsvector, OR-query:
``plainto_tsquery('english', q)`` for prose stemming and
``plainto_tsquery('simple', q)`` for exact identifier/tag matching).

This is an intentional upgrade (see 152-FTS-tokenizer-DECISION in T2 project
memory ``rdr``).  Short exact-identifier queries still work via the ``simple``
branch.  Ranking is ts_rank (BM25-like), not cosine; results are still
ordered best-first.

``promote()`` is implemented: it fetches the T1 entry from the service, runs
the same Jaccard overlap detection used by the Chroma path (via the shared
:func:`~nexus.db.t1._find_promote_overlap_candidates` helper), writes to T2,
and returns a :class:`~nexus.types.PromotionReport`.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections.abc import Callable
from typing import Any, TYPE_CHECKING

import httpx
import structlog

from nexus._log_safe_url import log_endpoint

if TYPE_CHECKING:  # nexus-b8a5a: return-shape parity — the annotation was
    # `object` while this method's own docstring said PromotionReport.
    from nexus.types import PromotionReport

_log = structlog.get_logger(__name__)

# ── Constants ──────────────────────────────────────────────────────────────────

#: Default tenant matching TenantConstants.DEFAULT_TENANT in the Java service.
DEFAULT_TENANT: str = "default"

#: Env var carrying the per-session TOKEN sent in the X-Nexus-T1-Session header
#: (RDR-152 bead nexus-gmiaf.32.4). In the transitional bootstrap (no minted token)
#: this is the bare session id, used as both the header value and the body session_id.
_SESSION_ENV: str = "NX_T1_SESSION"

#: Env var carrying the session IDENTIFIER (body session_id + flush-title). Distinct from
#: the token once minting is active; falls back to NX_T1_SESSION when unset (bootstrap).
_SESSION_ID_ENV: str = "NX_T1_SESSION_ID"

#: Header carrying the per-session token; the service hashes it to resolve (tenant, session).
_HEADER_T1_SESSION: str = "X-Nexus-T1-Session"

#: Sentinel prefix raised for HTTP 401 (the require-minted-session gate,
#: nexus-h8rf6 T1-401 finding). ``nexus.commands.scratch._clean_service_errors``
#: keys its actionable minted-token guidance on THIS marker — never on ad-hoc
#: substring matching (wave review: a wording change would silently degrade the
#: guidance to the generic branch). Change the marker, the raise sites below,
#: and the detection together; tests/test_scratch_cmd_service_errors.py pins
#: the coupling end-to-end.
SESSION_UNAUTHORIZED_MARKER: str = "HttpScratchStore: unauthorized T1 session (HTTP 401)"

#: The 401 text of a store that sends no session token (the identity scope). It deliberately does NOT contain
#: :data:`SESSION_UNAUTHORIZED_MARKER`: the session-lease and MCP-reconnect advice keyed on that marker names a cause
#: (a dead session token) this store cannot have (nexus-hczdo).
IDENTITY_UNAUTHORIZED_MARKER: str = "HttpScratchStore: unauthorized identity scratch (HTTP 401)"

#: Appended to SESSION_UNAUTHORIZED_MARKER when the post-401 self-heal was
#: attempted but found nothing fresher to adopt (no lease, expired, or
#: unchanged) -- the ADOPTED/DECLINED distinction the owner-death guidance in
#: ``mcp.core._mcp_tool_error`` branches on (nexus-fe96p: that guidance used
#: to assert owner death unconditionally, which was measured false when the
#: heal actually succeeded and the retry failed for an unrelated reason).
HEAL_DECLINED_SUFFIX: str = "(heal: declined -- no fresher token found)"

#: Appended to SESSION_UNAUTHORIZED_MARKER when the g5hzk SESSION-LEASE heal
#: (specifically -- the wrwb7 re-mint case carries HEAL_REMINT_SUFFIX) DID
#: adopt a fresh token and retried, but the retry itself still came back
#: unauthorized -- a materially different failure than HEAL_DECLINED_SUFFIX:
#: the token was live at the top of the retry, so the owner/refresh-loop are
#: not implicated (nexus-fe96p).
HEAL_ADOPTED_SUFFIX: str = "(heal: adopted a fresh token, retry still unauthorized)"

#: Appended when the g5hzk lease heal DECLINED but the nexus-wrwb7 data-token
#: re-mint healed the BEARER -- and the retry still came back unauthorized.
#: Distinct from HEAL_ADOPTED_SUFFIX so the guidance names the mechanism that
#: actually fired: both reviewers flagged that a shared ``healed`` bool let
#: the message credit g5hzk for a re-mint heal (the inference-as-fact class
#: this bead exists to fix, one level down).
HEAL_REMINT_SUFFIX: str = "(heal: re-minted the data-token bearer, retry still unauthorized)"

#: Appended when the registered ``session_recovery`` hook (nexus-k9sec) handed
#: back a token -- freshly minted by this process, or a sibling recoverer's
#: lease adopted; the store cannot tell which -- and the retry on it still came
#: back unauthorized. Distinct so the guidance names the mechanism that fired.
HEAL_RECOVERED_SUFFIX: str = "(heal: session recovery adopted a fresh token, retry still unauthorized)"

#: nexus-k9sec: how long a recovered token that still 401s suppresses further
#: recovery attempts. The latch clears sooner on any non-401 response. Without
#: a bound, a recovery that adopted a DEAD sibling lease would latch until a
#: success that nothing could produce; with it, one more attempt runs per
#: window, naming the dead token so the mint-or-borrow helper mints past it.
_RECOVERY_FUTILE_WINDOW_S: float = 60.0


# RDR-152 nexus-fjwxh: env-only resolution replaced by the centralized
# resolver (env halves -> ServiceRegistry lease -> fail loud), so the
# T2 service-mode default works wherever the supervisor is running.
# nexus-bgh2j: construction-time resolution gets the SAME evidence-gated
# bounded wait as the nine mixin adopters (call sites unchanged — only
# the alias target moved to the gated resolver).
from nexus.db.engine_errors.resend_rules import outcome_is_unknown, request_never_ran
from nexus.db.client_identity import client_identity_headers
from nexus.db.t2.bearer_transport import bearer_httpx_kwargs
from nexus.identity.token_header import identity_headers, retry_headers_after_401, superseded_from_response
from nexus.db.service_endpoint import (
    resolve_service_endpoint_with_evidence_gate as _resolve_endpoint,
)
from nexus.correlation import stamp_request


# ── Identity scope caps (RDR-253 Step 6) ───────────────────────────────────────

#: The identity scratch scope (``session_id`` of ``identity:<id>``) outlives a session, so its size is bounded here, in
#: the client: the engine holds no cap (an engine-side one can follow in a later engine release). A put over
#: :data:`IDENTITY_ENTRY_MAX_BYTES` is refused; a NON-pointer put is refused once the scope holds
#: :data:`IDENTITY_SCOPE_MAX_ENTRIES` non-pointer entries. The resume pointer (tag :data:`IDENTITY_RESUME_TAG`, content
#: head ``resume <stamp> | ``) has its own slot and is never refused for the count of the others; its own count is
#: bounded by the same number so a flood of pointers cannot stand in for the cap. Nothing is ever evicted: a refusal
#: leaves the scope as it was, and the caller deletes an entry to make room. The check reads the scope first, so two
#: writers racing can overshoot by a few entries; the bound is a guard against accumulation, not a transaction.
IDENTITY_ENTRY_MAX_BYTES: int = 2048
IDENTITY_SCOPE_MAX_ENTRIES: int = 20
IDENTITY_RESUME_TAG: str = "resume-pointer"
_IDENTITY_RESUME_HEAD = re.compile(r"^resume [0-9T:Z-]+ \| ")


class IdentityScratchCapError(RuntimeError):
    """An identity-scope put refused by a client-side cap (size or count); nothing was written or evicted."""


def is_resume_pointer(tags: str, content: str) -> bool:
    """True for the one entry shape that has the reserved slot: the tag AND the ``resume <stamp> | `` head."""
    return IDENTITY_RESUME_TAG in {t.strip() for t in (tags or "").split(",")} and bool(_IDENTITY_RESUME_HEAD.match(content or ""))


# ── HttpScratchStore ───────────────────────────────────────────────────────────


#: How long a replaced client stays open for requests already in flight on it: the request timeout
#: (``_build_client``'s 30 s) plus a margin. See :meth:`HttpScratchStore._replace_client`.
_PARKED_CLIENT_GRACE_S: float = 35.0


#: Most matches a tagged search asks the engine for (the engine's own MAX_QUERY_RESULTS).
_TAG_SEARCH_MAX_FETCH = 300


def normalize_tags(tags: "str | list[str] | None") -> list[str]:
    """The distinct, trimmed tag names of *tags* (a list, or one comma-separated string), in order."""
    if not tags:
        return []
    parts = tags.split(",") if isinstance(tags, str) else [p for t in tags for p in str(t).split(",")]
    return list(dict.fromkeys(p.strip() for p in parts if p.strip()))


def has_tags(entry: dict, wanted: list[str]) -> bool:
    """True when *entry*'s comma-separated ``tags`` field holds every name in *wanted* as a whole tag."""
    have = {t.strip() for t in str(entry.get("tags") or "").split(",")}
    return all(w in have for w in wanted)


class HttpScratchStore:
    """T1Database drop-in that delegates to the RDR-152 Java HTTP service.

    SEARCH BEHAVIOR CHANGE: ``search()`` uses FTS (Postgres tsvector) rather
    than vector/cosine (ChromaDB ONNX).  See module docstring for details.

    Uses a keep-alive :class:`httpx.Client` connection pool.

    Args:
        base_url:   Optional URL override (``http://<host>:<port>``).
                    When supplied, host/port env-vars are ignored; token
                    env-var is still required.
        tenant:     Tenant to stamp on every request (default: ``DEFAULT_TENANT``).
        session_id: Optional session identifier override.  When ``None``,
                    resolved from ``NX_T1_SESSION`` env var.
        export_adopted_token: When True (the default), a session token this
                    store adopts after a 401 (re-read from the lease, or a
                    recovered one) is also written to ``NX_T1_SESSION``, so
                    subprocess children spawn with the live token. A store
                    bound to a session OTHER than the process's current scope
                    (the handoff flush reads the old session after the swap)
                    passes False: its token belongs to that session alone and
                    must never replace the env token of the scope the process
                    now holds (nexus-mtheb.9).
        send_session_token: When True (the default), every request carries
                    ``X-Nexus-T1-Session``. The identity scope (``identity:<id>``)
                    needs no session: the engine admits a request with no such
                    header, reads the scope open and fences its writes on the
                    identity token alone. A store bound to it passes False, so it
                    works with no session lease (a ``/clear`` start has none for
                    its new session id yet) and the session-token self-heal rungs
                    (lease re-read, borrowed-session recovery) are no-ops
                    (nexus-hczdo). The bearer re-mint and the identity-token
                    401 retry stay.
    """

    def __init__(
        self,
        base_url: str | None = None,
        tenant: str = DEFAULT_TENANT,
        *,
        session_id: str | None = None,
        _token: str | None = None,
        _session_token: str | None = None,
        export_adopted_token: bool = True,
        send_session_token: bool = True,
    ) -> None:
        self._export_adopted_token = export_adopted_token
        self._send_session_token = send_session_token
        # nexus-wrwb7: whether the CALLER explicitly pinned the bearer (a
        # test fixture pointing at a fake server) -- tracked BEFORE the
        # env/lease-resolution fallback below overwrites the local, same
        # contract as RefreshableHttpStoreMixin's _token_pinned. A pinned
        # token is never silently swapped for a self-minted data token.
        self._token_pinned = _token is not None

        if base_url is not None:
            if _token is None:
                _token = os.environ.get("NX_SERVICE_TOKEN", "")
                if not _token:
                    raise RuntimeError(
                        "NX_SERVICE_TOKEN is required when NX_STORAGE_BACKEND_T1=service."
                    )
            self._base_url = base_url.rstrip("/")
        else:
            self._base_url, token = _resolve_endpoint()
            _token = token

        self._tenant = tenant
        # session_id (body + flush-title) and session_token (header) are distinct once
        # minting is active (Phase D). Back-compat: with only NX_T1_SESSION set, both
        # collapse to the bare session id (the pre-minting bootstrap posture).
        env_id = os.environ.get(_SESSION_ID_ENV, "").strip()
        env_token = os.environ.get(_SESSION_ENV, "").strip()
        self._session_id: str = session_id or env_id or env_token
        if not self._session_id:
            raise RuntimeError(
                f"{_SESSION_ENV} (or {_SESSION_ID_ENV}) is required when "
                "NX_STORAGE_BACKEND_T1=service. Set it to the session shared across siblings."
            )
        if not send_session_token and not self._session_id.startswith("identity:"):
            # The engine admits a header-less call only for the identity scope (reads open, writes fenced on the identity
            # token). For any other session id it would take the body's id unchecked, dropping the session gate.
            raise ValueError(
                f"send_session_token=False is for an identity scope (session_id 'identity:<id>'), not {self._session_id!r}"
            )
        # The minted session token (resolves to a live session_tokens row) is sent
        # as the X-Nexus-T1-Session header; the AuthFilter require-minted gate 401s a
        # header that does not resolve. Production mints via the MCP lifespan and
        # exports NX_T1_SESSION; a direct caller (or a test) injects via _session_token.
        # Falls back to the bare session id only in the pre-minting bootstrap posture.
        self._session_token: str = _session_token or env_token or self._session_id

        self._headers = {
            "Authorization": f"Bearer {_token}",
            "X-Nexus-Tenant": tenant,
            "Content-Type": "application/json",
            # RDR-223 Phase 3 Step 2 (nexus-z0o2p.24): names this client to the engine's logs.
            **client_identity_headers(),
        }
        if send_session_token:
            self._headers[_HEADER_T1_SESSION] = self._session_token
        # nexus-wrwb7 (RDR-005 2a self-minting): substitute a self-minted
        # data token for the Authorization header above when a mint_token
        # credential is configured. No-op (byte-identical to pre-existing
        # behavior) when unconfigured or the bearer was explicitly pinned.
        self._apply_data_token_override()
        self._client = self._build_client()
        # nexus-g5hzk review H1: guards the 401 self-heal's read-check-
        # mutate-rebuild sequence. Latent under the current single-event-loop
        # MCP dispatch (sync tool bodies never interleave), but the RDR-105
        # contract invites concurrent subagent fan-out through one store, and
        # the sibling T2 singleton already carries the same guard (its
        # slot's resolution lock, ``mcp_infra._default_t2_slot``,
        # nexus-w1ip) for exactly this close()-under-a-live-caller class.
        self._refresh_lock = threading.Lock()
        # Replaced clients still open for requests in flight (see _replace_client), and their lock. Both are
        # set here, before any send: built lazily, a second thread could take the lock and find no list.
        self._parked: list[tuple[float, httpx.Client]] = []
        self._parked_lock = threading.Lock()
        # nexus-r0d37 defect 2: set when a data-token re-mint healed the
        # bearer and the retry still 401'd; cleared by the next non-401
        # response. See _remint_data_token_and_rebuild.
        self._remint_futile = False
        # nexus-k9sec: the session recovery hook, ``(session_id, dead_token)
        # -> fresh_token | None``. None (the default) for every store that
        # holds no session of its own: a bare CLI, an inherited-token
        # subprocess. The MCP lifespan attaches it (via ``mcp_infra``) when
        # this process owns or borrowed a session. ``_recovery_futile_at`` is
        # the ``_remint_futile`` twin: set (monotonic) when a recovered token
        # still 401'd, cleared by the next non-401 or after
        # ``_RECOVERY_FUTILE_WINDOW_S``, so a token that was never the cause
        # is not re-minted per call.
        self.session_recovery: Callable[[str, str], str | None] | None = None
        self._recovery_futile_at: float | None = None
        _log.info(
            "http_scratch_store.init",
            base_url=log_endpoint(self._base_url),  # host[:port]: a service_url can carry user:password@ (nexus-q26w1)
            tenant=tenant,
            session_id=self._session_id,
        )

    # ── Session ────────────────────────────────────────────────────────────────

    @property
    def session_id(self) -> str:
        """The session identifier used to scope all scratch entries."""
        return self._session_id

    def close(self) -> None:
        """Close the keep-alive connection pool (idempotent). The store stays closed: :meth:`_send` reopens only
        a client the store lost, never one its owner shut."""
        self._closed_by_owner = True
        self._client.close()
        self._close_parked(everything=True)
        _log.debug("http_scratch_store.closed")

    def _apply_data_token_override(self) -> None:
        """nexus-wrwb7: substitute a self-minted data token for
        ``self._headers["Authorization"]`` when a ``mint_token`` credential
        is configured. See ``RefreshableHttpStoreMixin._apply_data_token_override``
        (the T2 twin of this method) for the full rationale; this store does
        not ride that mixin (bespoke bearer-header caching), so the same
        treatment is applied directly here.

        Skipped when the bearer was explicitly pinned at construction. A
        mint failure (``DataTokenMintError``) propagates uncaught -- a
        half-provisioned install must surface, never silently keep the
        static/lease token as though nothing were configured.
        """
        # getattr default True (not False): an instance constructed via
        # __new__() bypassing __init__ (a real test pattern in this
        # codebase, e.g. tests/test_scratch_cmd_service_errors.py) has no
        # _token_pinned attribute at all -- treat that as "pinned" (do
        # nothing) rather than crash with AttributeError or, worse, silently
        # assume unpinned and attempt a mint against whatever partial state
        # such an instance happens to carry.
        if getattr(self, "_token_pinned", True):
            return
        from nexus.db.data_token import get_data_token_manager  # noqa: PLC0415 — deferred to avoid circular import

        token = get_data_token_manager().bearer_for(self._base_url, self._tenant)
        if token is not None:
            self._headers["Authorization"] = f"Bearer {token}"

    def _current_authorization_header(self) -> str:
        """Return the CURRENT ``Authorization`` header value, resolved
        FRESH on every call (critic S4, nexus-ssqk9) rather than only the
        construction-time-cached ``self._headers["Authorization"]``.

        Mirrors ``http_vector_client._request_once``'s per-request
        ``bearer_for()`` call (T3) -- the design of record's <20%-TTL
        PROACTIVE refresh is otherwise vestigial for this store: without
        this, a live long-running ``HttpScratchStore`` only ever refreshes
        REACTIVELY, after a 401 (:meth:`_remint_data_token_and_rebuild`),
        which stays as a fallback below for the case a token is rejected
        between two calls to this method (an out-of-band revoke).

        Cheap when unconfigured or pinned: ``DataTokenManager.bearer_for``
        returns ``None`` immediately with zero network call in that case
        (or is never invoked at all here), so this adds no per-request cost
        for the ~every install that has not opted into self-minting.
        """
        # getattr defaults (not direct attribute access): an instance built
        # via HttpScratchStore.__new__(HttpScratchStore) bypassing __init__
        # (the exact pattern tests/test_scratch_cmd_service_errors.py uses,
        # setting ONLY self._client) has neither _token_pinned NOR _headers
        # -- default to pinned/no-op (True) and an empty header dict rather
        # than crash with AttributeError, mirroring
        # _apply_data_token_override's identical defensive contract.
        static_headers = getattr(self, "_headers", {})
        if getattr(self, "_token_pinned", True):
            return static_headers.get("Authorization", "")
        from nexus.db.data_token import get_data_token_manager  # noqa: PLC0415 — deferred to avoid circular import

        token = get_data_token_manager().bearer_for(self._base_url, self._tenant)
        if token is not None:
            return f"Bearer {token}"
        return static_headers.get("Authorization", "")

    def _authorized_headers(self, payload: dict[str, Any], *, write: bool = True) -> dict[str, str]:
        """The headers every request here carries: the bearer, resolved fresh, plus (RDR-253 Step 3) the identity
        token of this process's Claude ancestor on a WRITE to the IDENTITY scope (``session_id`` of ``identity:<id>``).
        Only a write is fenced: the engine answers an identity-scope read to anyone (``ScratchHandler.effectiveSession``),
        and a token the engine cannot resolve is a 401 from ``AuthFilter`` before any handler runs, so a read must never
        carry one (an unresolvable token in the file would refuse a read the engine allows). A session-scope request never
        carries it either. Built once per attempt so a retry never drops the token: a fenced write is refused, never
        downgraded."""
        headers = {"Authorization": self._current_authorization_header()}
        if write and str(payload.get("session_id", "")).startswith("identity:"):
            headers.update(identity_headers())
        return headers

    @staticmethod
    def _raise_if_generation_superseded(resp: httpx.Response) -> None:
        """RDR-253 Step 3: a ``409 generation_superseded`` is the stop-writing signal, typed and naming the holder."""
        if (lost := superseded_from_response(resp)) is not None:
            raise lost

    def _remint_data_token_and_rebuild(self, sent_bearer: str = "") -> bool:
        """On a 401 that the session-token refresh did not resolve, try
        invalidating + re-minting the self-minted data token (RDR-005 2a)
        and rebuild the client with the fresh header.

        Returns ``False`` (nothing to do, the original 401 stands) when no
        ``mint_token`` credential is configured or the bearer was pinned.
        A configured-but-failing mint raises ``DataTokenMintError`` --
        fail loud, never leave the caller with a misleading
        ``SESSION_UNAUTHORIZED_MARKER`` when the real problem is a bad or
        revoked mint credential.

        *sent_bearer* is the ``Authorization`` value the failed request
        actually carried, and this method is SINGLE-FLIGHTED on it under
        ``self._refresh_lock`` exactly as
        :meth:`_refresh_session_token_from_lease` is single-flighted on
        *sent_token* (nexus-r0d37 defect 2): a caller whose bearer has
        already been replaced retries on the winner's token instead of
        invalidating it and minting a competing replacement.

        What each guard is worth, MEASURED (tests/db/test_http_scratch_store
        .py::TestRemintSingleFlight) rather than reasoned about -- the first
        reading of this bug had the emphasis wrong. With both guards
        removed, 7 maximally concurrent callers mint 2, because
        ``_mint_guarded``'s non-blocking flock coalesces true racers; but 4
        STAGGERED callers mint 4, one per call, because a caller arriving
        after the previous one finished is legitimately cold and alone, and
        its ``invalidate`` deletes the token the previous caller just
        published (the compare-and-delete matches). Nothing bounds that, and
        trickling arrivals over a stale-session window are the shape the
        live incident had: seven scratch calls tripped the managed edge's
        mint rate limit (429) on 2026-09-13. So ``_remint_futile`` below is
        what ends the storm; this single-flight takes the concurrent case
        from 2 mints to 1.

        The second guard is ``self._remint_futile``: once a re-mint has
        healed the bearer and the retry STILL came back 401, the bearer was
        never the problem (the live case is a stale T1 session id, which no
        data token can satisfy), so every later call in that window skips
        the re-mint and lets the 401 stand with
        :data:`HEAL_DECLINED_SUFFIX`. Cleared by the next successful
        response, so the skip lasts exactly as long as the condition does.
        """
        # See _apply_data_token_override's matching getattr for why the
        # default is True (pinned/no-op), not False.
        if getattr(self, "_token_pinned", True):
            return False
        from nexus.db.data_token import get_data_token_manager  # noqa: PLC0415 — deferred to avoid circular import

        manager = get_data_token_manager()
        if not manager.is_configured():
            return False
        # getattr defaults: an instance built via __new__ bypassing __init__
        # (the tests/test_scratch_cmd_service_errors.py pattern) has neither
        # attribute -- mirror _current_authorization_header's contract rather
        # than crash on the error path.
        if getattr(self, "_remint_futile", False):
            return False
        lock = getattr(self, "_refresh_lock", None)
        if lock is None:
            return self._invalidate_and_rebuild(manager)
        with lock:
            if getattr(self, "_remint_futile", False):
                return False
            if sent_bearer and self._current_authorization_header() != sent_bearer:
                # Another thread re-minted while we waited on the lock (or
                # mid-request). Retry on its token instead of invalidating
                # the fresh one and minting a competing replacement -- the
                # losing-thread branch _refresh_session_token_from_lease
                # already takes for the session token.
                return True
            return self._invalidate_and_rebuild(manager)

    def _invalidate_and_rebuild(self, manager: Any) -> bool:
        """Invalidate the cached data token, re-mint, and rebuild the client.

        Split out of :meth:`_remint_data_token_and_rebuild` so the guards
        there read as guards; the body below is unchanged behavior. Callers
        hold ``self._refresh_lock`` where one exists.
        """
        manager.invalidate(self._base_url, self._tenant)
        token = manager.bearer_for(self._base_url, self._tenant)
        if token is None:
            return False

        def set_bearer() -> None:
            self._headers["Authorization"] = f"Bearer {token}"

        self._rebuild_with(set_bearer)
        _log.warning("http_scratch_store.data_token_remint_on_401")
        return True

    def _note_bearer_accepted(self, resp: httpx.Response) -> None:
        """Clear the :meth:`_remint_data_token_and_rebuild` futility flag once
        any response comes back non-401 (nexus-r0d37 defect 2).

        A 404 counts: the bearer and the session both resolved, the entry
        merely was not there. Scoping the skip to the window where the
        condition actually holds is what keeps it a rate-limit guard rather
        than a permanent disabling of a heal that does work in other
        failure modes.
        """
        if resp.status_code != 401:
            if getattr(self, "_remint_futile", False):
                self._remint_futile = False
            self._recovery_futile_at = None

    def _rebind_from_lease(self) -> bool:
        """nexus-om64x: on connection-refused (supervisor restarted on a new
        port; our env port is stale), re-resolve the endpoint from the
        ServiceRegistry lease and rebuild the client. Returns True if rebound to
        a NEW endpoint, False otherwise (genuine outage — let the error stand).

        nexus-7dsgp (GH #1405 defect 1): passes
        ``DEFAULT_LEASE_WAIT_BUDGET_S`` so a retry landing in the
        supervisor-respawn gap (old lease expired, new lease not yet
        published) polls for up to 12s instead of giving up on the first
        miss — this is the ONLY caller of ``recover_endpoint_from_lease``
        on this store, so the bounded wait applies exactly once per
        ``_post``/``_post_raw`` call, never stacked.
        """
        from nexus.db.service_endpoint import (  # noqa: PLC0415 — deferred to avoid circular import
            DEFAULT_LEASE_WAIT_BUDGET_S,
            recover_endpoint_from_lease,
        )

        failed_url = self._base_url
        recovered = recover_endpoint_from_lease(
            failed_url, wait_budget_s=DEFAULT_LEASE_WAIT_BUDGET_S
        )
        if recovered is None:
            return False
        new_url, new_token = recovered

        def rebind() -> None:
            self._base_url = new_url
            if new_token:
                self._headers["Authorization"] = f"Bearer {new_token}"
            # nexus-wrwb7: re-apply AFTER the static-token half above -- when a
            # mint_token credential is configured, the data token takes
            # precedence over whatever the lease republished, exactly as at
            # construction.
            self._apply_data_token_override()

        # Under the lock like the other heal paths: two concurrent rebinds would
        # each swap, and one fresh client would leak. The lease wait above stays
        # outside it, so a rebind never holds up the 401 heals for 12 s.
        lock = getattr(self, "_refresh_lock", None)
        if lock is None:
            self._rebuild_with(rebind)
        else:
            with lock:
                if self._base_url != failed_url:
                    return True  # another thread already rebound; retry on its client
                self._rebuild_with(rebind)
        _log.warning("http_scratch_store.rebind", old=log_endpoint(failed_url), new=log_endpoint(new_url))
        return True

    def _refresh_session_token_from_lease(self, sent_token: str) -> bool:
        """nexus-g5hzk: on a 401, re-read the session lease republished by the
        token OWNER and adopt its token if it differs from ours.

        The borrow path (``t1_session_inherited_no_mint``) caches the owner's
        token string once at startup; the owner's refresh loop re-mints on a
        half-TTL cadence and ``start_session`` is ON CONFLICT DO UPDATE — every
        re-mint ROTATES the server-side token, stranding every borrower on a
        string that no longer resolves (live incident 2026-07-14: a resumed
        session 401'd four minutes after borrowing and stayed dark all day
        while its elder incarnation kept rotating). The owner republishes the
        lease file with each rotation, so the fresh token is on disk — re-read
        and retry once. Never MINTS: the nexus-ngcpo single-minter ownership
        rule stands; when the owner is genuinely gone the lease ages out and
        this returns False, letting the 401 stand.

        *sent_token* is the token the failed request actually carried: under
        concurrent 401s (review H1) the losing thread finds the winner already
        healed the shared store — current token != sent — and retries on the
        healed client instead of spuriously raising.

        Returns True when a retry is worthwhile (a differing token was adopted,
        or another thread already adopted one); False on no lease / unreadable
        / expired / unchanged.
        """
        session_id = getattr(self, "_session_id", "")
        if not session_id or not getattr(self, "_send_session_token", True):
            return False
        with self._refresh_lock:
            if self._session_token != sent_token:
                # Another thread healed the store while we waited on the
                # lock (or mid-request) — just retry with its work.
                return True
            try:
                from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred to avoid circular import
                from nexus.db.t1 import read_t1_session_lease  # noqa: PLC0415 — deferred to avoid circular import

                fresh = read_t1_session_lease(session_id, nexus_config_dir())
            except Exception as exc:  # noqa: BLE001 — best-effort self-heal; the original 401 stands
                # read_t1_session_lease handles "no lease" internally (None) —
                # reaching here means the self-heal ITSELF broke; leave a trail.
                _log.warning(
                    "http_scratch_store.session_token_refresh_failed",
                    session_id=session_id, error=str(exc),
                )
                return False
            if not fresh or fresh == self._session_token:
                return False
            _log.warning(
                "http_scratch_store.session_token_refreshed_from_lease",
                session_id=session_id,
            )
            self._adopt_session_token(fresh, session_id)
            return True

    def _adopt_session_token(self, fresh: str, session_id: str) -> None:
        """Swap in *fresh* as this store's session token and rebuild the
        client. Callers hold ``self._refresh_lock``. A no-op for a store that sends no
        session token."""
        if not getattr(self, "_send_session_token", True):
            return

        def adopt() -> None:
            self._session_token = fresh
            self._headers[_HEADER_T1_SESSION] = fresh

        self._rebuild_with(adopt)
        # Subprocess children resolve NX_T1_SESSION at spawn — hand them
        # the live token, not the stranded one. Review M1: export the id
        # alongside when absent, so a later ctor's fallback chain
        # (session_id or NX_T1_SESSION_ID or NX_T1_SESSION) can never
        # collapse the TOKEN into a session id. Skipped for a store that is
        # not the process's own scope (``export_adopted_token=False``).
        if self._export_adopted_token:
            os.environ[_SESSION_ENV] = fresh
            os.environ.setdefault(_SESSION_ID_ENV, session_id)

    def _recover_borrowed_session(self, sent_token: str) -> bool:
        """nexus-k9sec: the token this store borrowed is dead (HTTP 401 after
        the lease re-read and the bearer re-mint both failed to cure it) --
        ask the registered ``session_recovery`` hook for a fresh one.

        The hook (``mcp.core._recover_t1_session``) owns the policy:
        it re-mints under the session's mint flock and takes ownership, or
        adopts a sibling recoverer's fresh lease, or declines (this process
        is not a borrower). This method only single-flights it under
        ``self._refresh_lock`` -- a caller whose token was already replaced
        retries on the winner's -- and adopts what comes back.

        One attempt per failed request: a hook that returns ``None`` or
        raises is a plain miss (the 401 stands), and one that returned a token
        which then still 401'd latches ``_recovery_futile_at`` until a request
        succeeds. Returns True when a retry is worthwhile.
        """
        hook = getattr(self, "session_recovery", None)
        session_id = getattr(self, "_session_id", "")
        lock = getattr(self, "_refresh_lock", None)
        if hook is None or not session_id or lock is None or not getattr(self, "_send_session_token", True):
            return False
        if self._recovery_is_futile():
            return False
        with lock:
            if self._session_token != sent_token:
                return True  # another thread already healed the store
            if self._recovery_is_futile():
                return False
            try:
                fresh = hook(session_id, self._session_token)
            except Exception as exc:  # noqa: BLE001 — recovery is best-effort; the original 401 stands
                _log.warning(
                    "http_scratch_store.session_recovery_failed",
                    session_id=session_id, error=str(exc),
                )
                return False
            if not fresh or fresh == self._session_token:
                return False
            _log.warning(
                "http_scratch_store.session_token_recovered",
                session_id=session_id,
            )
            self._adopt_session_token(fresh, session_id)
            return True

    def _recovery_is_futile(self) -> bool:
        """True while a recovered token that still 401'd suppresses recovery
        (see ``_RECOVERY_FUTILE_WINDOW_S``)."""
        at = getattr(self, "_recovery_futile_at", None)
        return at is not None and time.monotonic() - at < _RECOVERY_FUTILE_WINDOW_S

    def _retry_after_session_recovery(
        self, path: str, payload: dict[str, Any], resp: httpx.Response, heal_suffix: str, *, write: bool = True,
    ) -> tuple[httpx.Response, str]:
        """Last rung of the 401 ladder (after the lease re-read and the bearer
        re-mint): a borrowed session whose owner exited gets one recovery
        attempt and one retry. Returns the (possibly new) response and the
        suffix naming what ran."""
        if resp.status_code != 401 or self._edge_refusal(path, resp) is not None:
            return resp, heal_suffix
        if not self._recover_borrowed_session(getattr(self, "_session_token", "")):
            return resp, heal_suffix
        try:
            resp = self._send(
                path, json=payload,
                headers=self._authorized_headers(payload, write=write),
            )
        except httpx.HTTPError as exc:
            raise self._retry_failed("session-recovery retry ", path, exc, write=write) from exc
        return resp, f" {HEAL_RECOVERED_SUFFIX}"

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
        # RDR-167 Step 2 (nexus-dngtz.1.3): the headers above are baked, so the correlation id is stamped
        # per request instead (set to the bound id, removed when none is bound); every build, the rebind
        # after a lease change included, goes through this method and so carries the hook.
        # verify= is the process-wide SSL context the T2 stores share: the CA bundle inside the install
        # generation is read once per process, so a rebuild after that generation was removed cannot fail
        # (2026-11-21: a rebuild re-read the vanished bundle, raised a pathless ENOENT, and every later
        # scratch call failed "client has been closed"). A failing first read names the bundle's path.
        return httpx.Client(
            base_url=self._base_url, headers=self._headers, timeout=30.0,
            **bearer_httpx_kwargs(),  # nexus-ec37o: the proxy and CA come from config.yml, never the environment
            event_hooks={"request": [stamp_request]},
        )

    def _replace_client(self) -> None:
        """Swap in a freshly built client: build FIRST. Closing first stranded the store on a closed client
        whenever the build raised (2026-11-21), and the store is a process-wide singleton in the MCP server,
        so every later call failed until a restart. A failed build now raises with the old client in place.

        The old client is PARKED, not closed: another thread may have a request in flight on it, and closing
        its pool under that request fails it mid-read. It is closed once it is older than the request timeout
        (at a later swap or send, see :meth:`_close_parked`) or when the owner calls :meth:`close`."""
        fresh = self._build_client()
        old, self._client = self._client, fresh
        self._close_parked()
        lock = self._parked_guard()
        with lock:
            self._parked.append((time.monotonic(), old))

    def _parked_guard(self) -> Any:
        """The lock over ``self._parked``; ``__init__`` sets both, and a store built with ``__new__`` gets them here."""
        if getattr(self, "_parked_lock", None) is None:  # a store built with __new__ (test seam) only
            self._parked = []  # the list before the lock: a thread that sees the lock always finds the list
            self._parked_lock = threading.Lock()
        return self._parked_lock

    def _close_parked(self, *, everything: bool = False) -> None:
        """Close the replaced clients no request can still be using: those parked longer than the request
        timeout, or all of them when the owner closes the store."""
        lock = self._parked_guard()
        now = time.monotonic()
        with lock:
            due = [c for at, c in self._parked if everything or now - at >= _PARKED_CLIENT_GRACE_S]
            self._parked = [(at, c) for at, c in self._parked if c not in due]
        for client in due:
            try:
                client.close()
            except Exception:  # noqa: BLE001 — closing a replaced pool is best effort
                pass

    def _rebuild_with(self, mutate: Callable[[], None]) -> None:
        """Apply *mutate* (a new token, header or base URL) and swap in a client built from the result. If
        *mutate* or the build raises, the store's token, headers and base URL are put back, so the client
        still in place never disagrees with the state the next heal reads."""
        saved = (self._base_url, dict(self._headers), getattr(self, "_session_token", None))
        try:
            mutate()
            self._replace_client()
        except BaseException:
            self._base_url, self._headers = saved[0], saved[1]
            if saved[2] is not None:
                self._session_token = saved[2]
            raise

    def _live_client(self) -> httpx.Client:
        """The client to send on: rebuilt once when it was closed under the store (anything but the owner's
        :meth:`close`), so a lost client costs one rebuild instead of the rest of the process."""
        client = self._client
        if getattr(client, "is_closed", False) is not True or getattr(self, "_closed_by_owner", False):
            return client
        lock = getattr(self, "_refresh_lock", None)
        if lock is None:
            self._replace_client()
        else:
            with lock:
                if self._client is client:  # another thread may have rebuilt it while we waited
                    self._replace_client()
        _log.warning("http_scratch_store.client_reopened", session_id=getattr(self, "_session_id", ""))
        return self._client

    def _send(self, path: str, *, json: dict[str, Any], headers: dict[str, str]) -> httpx.Response:
        """POST on the live client. A client closed between the check and the send (a concurrent heal swapped
        it) gets one retry on the replacement; httpx raises a plain RuntimeError for a closed client."""
        self._close_parked()
        client = self._live_client()
        try:
            return client.post(path, json=json, headers=headers)
        except httpx.StreamError:
            raise  # a RuntimeError subclass raised AFTER bytes went out: never replay the request
        except RuntimeError:
            if getattr(client, "is_closed", False) is not True or getattr(self, "_closed_by_owner", False):
                raise
            return self._live_client().post(path, json=json, headers=headers)

    def close_session(self) -> int:
        """Delete all scratch entries for this session. Returns count deleted.

        Called from MCP lifespan on exit for promptness.  The service also
        runs a periodic TTL sweep (default 24 h) as a crash-safety backstop.
        Idempotent: double-close returns 0, not an error.
        """
        resp = self._post("/v1/t1/session/close", {"session_id": self._session_id})
        return int(resp.get("deleted", 0))

    # ── Write ──────────────────────────────────────────────────────────────────

    def put(
        self,
        content: str,
        tags: str = "",
        persist: bool = False,
        flush_project: str = "",
        flush_title: str = "",
        agent: str = "",
    ) -> str:
        """Store *content* in T1 scratch. Returns the entry UUID.

        Interface matches :meth:`T1Database.put` exactly.

        If *persist* is ``True`` the entry is pre-flagged for SessionEnd
        flush.  Auto-destination when no explicit project/title:
        ``scratch_sessions`` / ``{session_id}_{id}``.
        """
        import uuid as _uuid_mod  # noqa: PLC0415 — deferred import — branch-local, avoids module-load cost
        if self._session_id.startswith("identity:"):
            self._check_identity_caps(content, tags)
        doc_id = str(_uuid_mod.uuid4())
        if persist:
            flush_project = flush_project or "scratch_sessions"
            flush_title = flush_title or f"{self._session_id}_{doc_id}"
        if not agent:
            agent = os.environ.get("NX_AGENT", "")

        payload: dict[str, Any] = {
            "id": doc_id,
            "session_id": self._session_id,
            "content": content,
            "tags": tags,
            "agent": agent or None,
            "flagged": persist,
            "flush_project": flush_project or None,
            "flush_title": flush_title or None,
        }
        resp = self._post("/v1/t1/put", payload)
        return str(resp["id"])

    def _check_identity_caps(self, content: str, tags: str) -> None:
        """Refuse an identity-scope put the client-side caps forbid (see :data:`IDENTITY_ENTRY_MAX_BYTES`)."""
        size = len(content.encode("utf-8"))
        if size > IDENTITY_ENTRY_MAX_BYTES:
            raise IdentityScratchCapError(
                f"identity scratch entries are capped at {IDENTITY_ENTRY_MAX_BYTES} bytes; this one is {size}")
        pointer = is_resume_pointer(tags, content)
        held = [e for e in self.list_entries()
                if is_resume_pointer(str(e.get("tags") or ""), str(e.get("content") or "")) == pointer]
        if len(held) >= IDENTITY_SCOPE_MAX_ENTRIES:
            kind = "resume pointers" if pointer else "entries"
            raise IdentityScratchCapError(
                f"the identity scratch scope holds {len(held)} {kind}, the cap is {IDENTITY_SCOPE_MAX_ENTRIES}; "
                "delete one first (nothing is evicted for you)")

    # ── Read ───────────────────────────────────────────────────────────────────

    def get(self, id: str) -> dict | None:
        """Return the entry dict for *id*, or None if not found / wrong session.

        *id* may be the full UUID or a unique session-owned prefix (uses
        resolve_prefix_candidates internally when a full-UUID miss occurs).

        BEHAVIOR CHANGE: semantics shift from ChromaDB cosine to column-filter.
        The entry is scoped to ``(tenant, session_id)`` via Postgres RLS +
        WHERE; cross-session access returns None.
        """
        # Try exact id first
        resp_data = self._post_raw("/v1/t1/get", {"id": id, "session_id": self._session_id})
        if resp_data.get("found") is False:
            # Prefix fallback: find full id
            candidates = self.resolve_prefix_candidates(id)
            if len(candidates) == 1:
                resp_data = self._post_raw(
                    "/v1/t1/get", {"id": candidates[0], "session_id": self._session_id}
                )
            elif candidates:
                _log.warning(
                    "t1_http_get_ambiguous_prefix",
                    requested_id=id,
                    candidates=candidates,
                    session_id=self._session_id,
                )
                return None
            else:
                return None
        if resp_data.get("found") is False:
            return None
        return resp_data if resp_data else None

    def search(
        self, query: str, n_results: int = 10, tags: "str | list[str] | None" = None,
    ) -> list[dict]:
        """FTS search over content + tags, scoped to this session.

        BEHAVIOR CHANGE: was vector/cosine (ChromaDB ONNX); now FTS
        (Postgres tsvector: English stemmer + simple identifier config).
        An entry matches when it holds ANY word of *query* (nexus-k5dzn); the
        ones holding more of them come first (ts_rank, best first).

        *tags* (a list, or a comma-separated string): the entry must carry every
        one, as a whole tag. The field goes to the engine and the answer is
        filtered here again, because an engine from before the field existed
        ignores it and returns its best matches without regard to tags. So that
        a tagged entry ranked below untagged ones is still found, a search with
        tags asks the engine for ``max(5 * n_results, 100)`` matches (at most
        :data:`_TAG_SEARCH_MAX_FETCH`), filters them, and keeps the first
        *n_results*; an old engine can still miss a tagged entry that ranks
        below that many untagged ones. An empty *query* with tags lists the
        tagged entries, newest first, from :meth:`list_entries` (an engine of
        any age answers that).
        """
        wanted = normalize_tags(tags)
        if wanted and not query.strip():
            return [e for e in self.list_entries() if has_tags(e, wanted)][:n_results]
        fetch = min(max(5 * n_results, 100), _TAG_SEARCH_MAX_FETCH) if wanted else n_results
        payload: dict[str, Any] = {"query": query, "session_id": self._session_id, "limit": fetch}
        if wanted:
            payload["tags"] = wanted
        resp = self._post("/v1/t1/search", payload, mutates=False)
        results = resp.get("results", [])
        return [e for e in results if has_tags(e, wanted)][:n_results] if wanted else results

    def list_entries(self) -> list[dict]:
        """Return all entries for this session (ordered ts desc)."""
        resp = self._post("/v1/t1/list", {"session_id": self._session_id}, mutates=False)
        return resp.get("entries", [])

    def flagged_entries(self) -> list[dict]:
        """Return all flagged entries for this session."""
        resp = self._post("/v1/t1/flagged", {"session_id": self._session_id}, mutates=False)
        return resp.get("entries", [])

    # ── Flag / unflag ──────────────────────────────────────────────────────────

    def flag(self, id: str, project: str = "", title: str = "") -> None:
        """Mark *id* for SessionEnd flush to T2.

        Auto-destination when *project*/*title* omitted:
        ``scratch_sessions`` / ``{session_id}_{id}``.

        Raises KeyError when the entry is not found.
        """
        flush_project = project or "scratch_sessions"
        flush_title = title or f"{self._session_id}_{id}"
        resp = self._post(
            "/v1/t1/flag",
            {
                "id": id,
                "session_id": self._session_id,
                "flush_project": flush_project,
                "flush_title": flush_title,
            },
        )
        if not resp.get("ok"):
            raise KeyError(f"No scratch entry: {id!r}")

    def unflag(self, id: str) -> None:
        """Remove the flush-on-SessionEnd marking from *id*.

        Raises KeyError when the entry is not found.
        """
        resp = self._post(
            "/v1/t1/unflag",
            {"id": id, "session_id": self._session_id},
        )
        if not resp.get("ok"):
            raise KeyError(f"No scratch entry: {id!r}")

    # ── Promote ────────────────────────────────────────────────────────────────

    def promote(
        self, id: str, project: str, title: str, t2: object,
    ) -> "PromotionReport":
        """Copy T1 entry *id* to T2 immediately. Returns a PromotionReport.

        *t2* is a ``T2Database`` (or any object exposing ``.put()`` and
        ``.memory`` — the shape the retired daemon-backed ``T2Client``
        also had, RDR-128 P3; the daemon died in RDR-158 P4).

        Overlap detection mirrors :meth:`T1Database.promote`: fetches the entry
        from the T1 service, runs :func:`~nexus.db.t1._find_promote_overlap_candidates`
        (same Jaccard threshold), writes to T2 regardless of overlap, and returns
        a ``PromotionReport`` with ``action="overlap_detected"`` or ``action="new"``.

        This path is valid on the service backend because promote is a write-through
        to T2 (not a T1 read-path), so there is no session-scoping concern unique to
        the service backend.

        Raises ``KeyError`` when the entry is not found in this session.
        """
        from nexus.db.t1 import _find_promote_overlap_candidates  # noqa: PLC0415 — deferred to avoid circular import
        from nexus.types import PromotionReport  # noqa: PLC0415 — deferred to avoid circular import

        entry = self.get(id)
        if entry is None:
            raise KeyError(f"No scratch entry: {id!r}")

        matches = _find_promote_overlap_candidates(entry["content"], project, t2)  # type: ignore[arg-type]
        if matches:
            best = matches[0]
            report = PromotionReport(
                action="overlap_detected",
                existing_title=best["title"],
                merged=False,
            )
        else:
            report = PromotionReport(action="new")
        t2.put(project=project, title=title, content=entry["content"], tags=entry.get("tags", ""))  # type: ignore[union-attr]
        return report

    # ── Delete / clear ─────────────────────────────────────────────────────────

    def delete(self, id: str) -> bool:
        """Delete a scratch entry by full UUID or unique session-owned prefix.

        Returns True when deleted, False when not found or not in this session.
        """
        # Prefix resolution for ergonomics (mirrors T1Database.delete)
        resolved = id
        if "-" not in id:
            # Looks like a short prefix; attempt resolution
            candidates = self.resolve_prefix_candidates(id)
            if len(candidates) == 1:
                resolved = candidates[0]
            elif candidates:
                _log.warning(
                    "t1_http_delete_ambiguous_prefix",
                    requested_id=id,
                    candidates=candidates,
                    session_id=self._session_id,
                )
                return False
            else:
                return False

        resp = self._post(
            "/v1/t1/delete",
            {"id": resolved, "session_id": self._session_id},
        )
        return bool(resp.get("deleted", False))

    def clear(self) -> int:
        """Remove all session entries. Returns the count deleted.

        Implemented via session-close + count.  Note: this ALSO invalidates
        the current session on the service side (all entries gone).  Callers
        that need to continue using the scratch store after clear() should
        create a fresh ``HttpScratchStore`` with a new session_id.
        """
        return self.close_session()

    def resolve_prefix_candidates(self, id: str) -> list[str]:
        """Return session-owned ids matching *id* as exact or prefix.

        Empty list when nothing matches; one-element list when a unique
        resolution exists; multi-element when ambiguous.
        """
        resp = self._post(
            "/v1/t1/resolve_prefix",
            {"prefix": id, "session_id": self._session_id},
            mutates=False,
        )
        return resp.get("ids", [])

    # ── HTTP helpers ───────────────────────────────────────────────────────────

    def _post(self, path: str, payload: dict[str, Any], *, mutates: bool = True) -> dict[str, Any]:
        """POST *payload* to *path* and return the parsed JSON body.

        Raises RuntimeError on non-2xx responses.

        ``mutates`` (nexus-a2qhz) defaults to ``True`` — most callers here
        (``put``, ``flag``, ``unflag``, ``delete``, ``clear``,
        ``close_session``) really are writes against T1. ``search``,
        ``list_entries``, ``flagged_entries``, and
        ``resolve_prefix_candidates`` (round-2 review fix — a pure
        disambiguation LOOKUP the MCP ``scratch`` tool's ``get``/``delete``
        fall back to on an ambiguous or missing exact id; misclassifying
        it as a write turned an ordinary "not found" UX into an uncaught
        ``ProductionWriteGuardError`` from a dev checkout) send a query
        over POST (the filter body doesn't fit a GET query string) and
        pass ``mutates=False``. ``_post_raw`` (``get``) never guards at
        all — it is read-only. This class is not a
        ``RefreshableHttpStoreMixin`` adopter (bespoke bearer-header-baked
        transport, same family as ``HttpTokenStore``), so it calls
        :func:`~nexus.db.service_endpoint.guard_production_write` directly.
        """
        if mutates:
            from nexus.db.service_endpoint import guard_production_write  # noqa: PLC0415 — deferred: only on the mutates=True branch, no circular import (service_endpoint imports no nexus.* modules)

            guard_production_write(self._base_url)
        sent_token = getattr(self, "_session_token", "")
        # critic S4 (nexus-ssqk9): resolve the Authorization header FRESH
        # for this request rather than the client's construction-time
        # default -- see _current_authorization_header's docstring.
        request_headers = self._authorized_headers(payload, write=mutates)
        try:
            resp = self._send(path, json=payload, headers=request_headers)
        except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError) as exc:
            # nexus-om64x: stale endpoint after a supervisor restart (connect-refused
            # OR TCP RST on a pooled in-flight connection) — re-resolve from the lease
            # and retry ONCE before failing. nexus-lyfv5: a write only when the request never left.
            if mutates and not request_never_ran(exc):
                raise self._outcome_unknown(path, exc) from exc
            if not self._rebind_from_lease():
                raise RuntimeError(f"HttpScratchStore: connect failed on {path}")
            try:
                resp = self._send(path, json=payload, headers=self._authorized_headers(payload, write=mutates))
            except httpx.HTTPError as retry_exc:
                if mutates and outcome_is_unknown(retry_exc):
                    raise self._outcome_unknown(path, retry_exc) from retry_exc
                raise RuntimeError(f"HttpScratchStore: connect failed on retry {path}: {retry_exc}") from retry_exc
        except httpx.HTTPError as exc:
            raise self._retry_failed("", path, exc, write=mutates) from exc
        heal_suffix = ""  # nexus-fe96p: only ever set inside the 401 branch below
        if resp.status_code == 401:
            # nexus-cmzib (critic kopmj): an EDGE-authored 401 short-circuits
            # BEFORE the self-heal chain — lease refresh / re-mint cannot fix
            # a rejection the application never saw, and the heal's retry
            # would just re-hit the edge. (conexus's edge audit says their
            # edge never authors a post-forward 401; this guards the class,
            # not the current topology.)
            edge = self._edge_refusal(path, resp)
            if edge is not None:
                raise RuntimeError(edge)
            # RDR-253 Step 3: a write that carried an identity token and got a 401 re-reads the token file once and
            # resends when it holds a different usable token (the server refreshed it, or the identity was rebound),
            # as the T2 stores and nx group do. It comes first: a stale identity token is no fault of the session
            # token or the bearer the ladder below would otherwise heal and blame.
            if (fresh := retry_headers_after_401(request_headers, path)) is not None:
                try:
                    resp = self._send(path, json=payload, headers=fresh)
                except httpx.HTTPError as exc:
                    raise self._retry_failed("identity-token retry ", path, exc, write=mutates) from exc
        if resp.status_code == 401:
            # nexus-g5hzk: the owner rotated the SESSION token; ours went
            # stale. Try that self-heal FIRST (unchanged precedence).
            healed = self._refresh_session_token_from_lease(sent_token)
            if healed:
                heal_suffix = f" {HEAL_ADOPTED_SUFFIX}"
            else:
                # nexus-wrwb7: the session-token refresh didn't resolve it --
                # if a mint_token credential is configured, the AUTHORIZATION
                # bearer (a self-minted data token) may be what actually went
                # stale. Try re-minting before giving up. The suffix records
                # WHICH mechanism healed (reviewer fold on nexus-fe96p).
                healed = self._remint_data_token_and_rebuild(
                    request_headers["Authorization"]
                )
                heal_suffix = f" {HEAL_REMINT_SUFFIX}" if healed else f" {HEAL_DECLINED_SUFFIX}"
            if healed:
                try:
                    # nexus-fe96p: resolve the Authorization header FRESH on
                    # the retry too -- the heal above may have rebuilt the
                    # client (re-baking self._headers), but self._headers
                    # only ever carries the Authorization value as of the
                    # LAST bearer-touching heal/ctor; a since-rotated bearer
                    # (RDR-005 self-minted data token) is only visible via
                    # _current_authorization_header(), same as the initial
                    # request above.
                    resp = self._send(
                        path, json=payload,
                        headers=self._authorized_headers(payload, write=mutates),
                    )
                except httpx.HTTPError as exc:
                    raise self._retry_failed("token-refresh retry ", path, exc, write=mutates) from exc
            # nexus-k9sec: still 401 with the bearer and the lease excluded --
            # the borrowed session token itself is dead (its owner exited).
            resp, heal_suffix = self._retry_after_session_recovery(
                path, payload, resp, heal_suffix, write=mutates
            )
        self._note_bearer_accepted(resp)
        if not resp.is_success:
            self._raise_if_generation_superseded(resp)
            edge = self._edge_refusal(path, resp)
            if edge is not None:
                raise RuntimeError(edge)
            if resp.status_code == 401:
                if heal_suffix.strip() == HEAL_REMINT_SUFFIX:
                    # nexus-r0d37 defect 2: the bearer was re-minted and the
                    # retry STILL 401'd, so the bearer was never the cause
                    # (the live case is a stale T1 session id, which no data
                    # token can satisfy). Skip the re-mint until a response
                    # comes back non-401, instead of minting once per call
                    # for as long as the session stays stale.
                    self._remint_futile = True
                elif heal_suffix.strip() == HEAL_RECOVERED_SUFFIX:
                    # nexus-k9sec: a recovered token that still 401s means the
                    # session token was not the cause; stop re-minting per call.
                    self._recovery_futile_at = time.monotonic()
                raise self._unauthorized_error(path, heal_suffix, resp.text)
            raise RuntimeError(
                f"HttpScratchStore: {path} returned HTTP {resp.status_code}: {resp.text[:200]}"
            )
        return resp.json()

    def _unauthorized_error(self, path: str, heal_suffix: str, text: str) -> RuntimeError:
        """The error for a 401 the whole ladder left standing. A store that sends a session token blames it
        (:data:`SESSION_UNAUTHORIZED_MARKER`, which the CLI and the MCP key their lease and reconnect advice on); one that
        sends none (the identity scope) names the bearer and the identity token instead."""
        if not getattr(self, "_send_session_token", True):
            return RuntimeError(
                f"{IDENTITY_UNAUTHORIZED_MARKER} on {path}{heal_suffix}: the bearer or the identity token was refused "
                f"(an identity scope sends no session token): {text[:200]}"
            )
        return RuntimeError(f"{SESSION_UNAUTHORIZED_MARKER} on {path}{heal_suffix}: {text[:200]}")

    @staticmethod
    def _edge_refusal(path: str, resp: httpx.Response) -> str | None:
        """nexus-cmzib: structured message when the EDGE (WAF) refused the
        request — never the raw HTML error page, and with the
        shell-substitution defang hint when the body carries the trigger.
        Checked BEFORE the 401 session-marker branch: an edge-authored
        refusal says nothing about the session token, and the marker's
        remint guidance would send the caller after the wrong cause."""
        from nexus.db.edge_refusal import edge_refusal_message  # noqa: PLC0415 — deferred to avoid import-cycle risk at module load

        try:
            request_body = resp.request.content.decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 — request-body access is diagnostics-only; never fail the error path over it
            request_body = ""
        return edge_refusal_message(
            f"HttpScratchStore {path}", resp.status_code, resp.headers, request_body,
        )

    @staticmethod
    def _outcome_unknown(path: str, exc: httpx.HTTPError) -> RuntimeError:
        """The error for a write whose reply was lost: the engine may have applied it, so it was not sent again."""
        return RuntimeError(f"HttpScratchStore: outcome unknown on {path}, not sent again: {type(exc).__name__}: {exc}")

    def _retry_failed(self, leg: str, path: str, exc: httpx.HTTPError, *, write: bool) -> RuntimeError:
        """The error for a send that ended in *exc*; *leg* names the retry it was, if it was one."""
        if write and outcome_is_unknown(exc):
            return self._outcome_unknown(leg + path, exc)
        return RuntimeError(f"HttpScratchStore: network error on {leg}{path}: {exc}")

    def _post_raw(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        """POST *payload* to *path* and return parsed JSON without raising on 404-class."""
        sent_token = getattr(self, "_session_token", "")
        # critic S4 (nexus-ssqk9): see _post's matching comment.
        request_headers = self._authorized_headers(payload, write=False)
        try:
            resp = self._send(path, json=payload, headers=request_headers)
        except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadError):
            # nexus-om64x: stale endpoint after a supervisor restart (connect-refused
            # OR TCP RST on a pooled in-flight connection) — re-resolve + retry once.
            if not self._rebind_from_lease():
                raise RuntimeError(f"HttpScratchStore: connect failed on {path}")
            try:
                resp = self._send(path, json=payload, headers=self._authorized_headers(payload, write=False))
            except httpx.HTTPError as exc:
                raise RuntimeError(f"HttpScratchStore: connect failed on retry {path}: {exc}") from exc
        except httpx.HTTPError as exc:
            raise RuntimeError(f"HttpScratchStore: network error on {path}: {exc}") from exc
        heal_suffix = ""  # nexus-fe96p: only ever set inside the 401 branch below
        if resp.status_code == 401:
            # nexus-cmzib (critic kopmj): edge-authored 401 short-circuits the
            # heal chain — see _post's matching comment.
            edge = self._edge_refusal(path, resp)
            if edge is not None:
                raise RuntimeError(edge)
            # nexus-g5hzk: rotated SESSION token — try that self-heal first.
            healed = self._refresh_session_token_from_lease(sent_token)
            if healed:
                heal_suffix = f" {HEAL_ADOPTED_SUFFIX}"
            else:
                # nexus-wrwb7: fall back to a data-token re-mint (see _post's
                # matching comment for the full rationale + suffix split).
                healed = self._remint_data_token_and_rebuild(
                    request_headers["Authorization"]
                )
                heal_suffix = f" {HEAL_REMINT_SUFFIX}" if healed else f" {HEAL_DECLINED_SUFFIX}"
            if healed:
                try:
                    # nexus-fe96p: see _post's matching comment -- resolve
                    # the Authorization header FRESH on the retry too.
                    resp = self._send(
                        path, json=payload,
                        headers=self._authorized_headers(payload, write=False),
                    )
                except httpx.HTTPError as exc:
                    raise RuntimeError(
                        f"HttpScratchStore: network error on token-refresh retry {path}: {exc}"
                    ) from exc
            # nexus-k9sec: still 401 with the bearer and the lease excluded --
            # the borrowed session token itself is dead (its owner exited).
            resp, heal_suffix = self._retry_after_session_recovery(
                path, payload, resp, heal_suffix, write=False
            )
        self._note_bearer_accepted(resp)
        if resp.status_code == 404:
            return {"found": False}
        if not resp.is_success:
            self._raise_if_generation_superseded(resp)
            edge = self._edge_refusal(path, resp)
            if edge is not None:
                raise RuntimeError(edge)
            if resp.status_code == 401:
                if heal_suffix.strip() == HEAL_REMINT_SUFFIX:
                    # nexus-r0d37 defect 2: the bearer was re-minted and the
                    # retry STILL 401'd, so the bearer was never the cause
                    # (the live case is a stale T1 session id, which no data
                    # token can satisfy). Skip the re-mint until a response
                    # comes back non-401, instead of minting once per call
                    # for as long as the session stays stale.
                    self._remint_futile = True
                elif heal_suffix.strip() == HEAL_RECOVERED_SUFFIX:
                    # nexus-k9sec: a recovered token that still 401s means the
                    # session token was not the cause; stop re-minting per call.
                    self._recovery_futile_at = time.monotonic()
                raise self._unauthorized_error(path, heal_suffix, resp.text)
            raise RuntimeError(
                f"HttpScratchStore: {path} returned HTTP {resp.status_code}: {resp.text[:200]}"
            )
        return resp.json()
