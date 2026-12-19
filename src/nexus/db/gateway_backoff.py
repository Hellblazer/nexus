# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Shared gateway-transient-retry backoff shape (nexus-1ytp6 / nexus-r46u9).

T3 (``http_vector_client.py``'s ``_request``) and T2/catalog
(``db/t2/_refreshable_client.py``'s ``RefreshableHttpStoreMixin``)
round-trip through two different HTTP transports (urllib vs httpx)
against the SAME managed edge, and both need the SAME 502/503/504
backoff shape. Originally ``http_vector_client.py`` owned the schedule
and the mixin imported it from there (nexus-1ytp6, a one-directional
dependency); nexus-r46u9 moved it to THIS leaf module (imports nothing
from ``nexus.db``, so neither of the two callers imports the other)
once the embed-write 504 floor below turned out to be needed in BOTH
places — a Voyage slowdown produces the identical premature-re-embed
hazard whether the write reaches the engine via
``/v1/vectors/upsert-chunks`` (T3) or via the catalog's
combined-write ``/v1/catalog/manifest/write_many`` (T2/catalog).
``http_vector_client.py`` keeps thin re-exports of the old
underscore-prefixed names for the tests that reference them that way;
``db/t2/_refreshable_client.py`` imports straight from here.
"""
from __future__ import annotations

import threading
from typing import Any

#: Backoff schedule for gateway-transient HTTP codes (502/503/504). Found by
#: the nexus-duoak.4 scaling sweep: concurrent CCE upsert batches slow
#: server-side embedding past the gateway timeout, and a single unretried 504
#: killed an entire ``nx index repo`` run. Upserts are idempotent
#: (content-addressed), so bounded retry is safe for every /v1 call family.
_GATEWAY_RETRY_SLEEPS: tuple[float, ...] = (2.0, 5.0, 10.0)
_GATEWAY_RETRY_CODES = frozenset({502, 503, 504})

#: RDR-270: how many times one call resends a ``search_fanout_exhausted`` 503. The engine cut the search at its fan-out budget (20 s by
#: default), so each attempt can cost that whole budget again, and at production bounds a slow or cold collection answers it every time;
#: the 2/5/10 s ladder would spend four budgets. One resend (paced by the longer of the ladder's next step, 2 s on a first refusal, and the response's ``Retry-After``) rides out a busy moment of permits.
SEARCH_FANOUT_MAX_RESENDS: int = 1

#: RDR-229 P4.0 (nexus-p2m1x.34): how long a client keeps asking through a ``boot_floor`` 503, in total. The engine serves
#: migration-only until a fresh or restarted install has finished its first boot's background work (seconds on a fresh
#: install); the refusal is a known, bounded wait and not an overloaded edge, so it is not given the 17 s the ordinary
#: schedule allows. Past this the typed error reaches the caller (``collection_errors.EngineBootFloorError``).
BOOT_FLOOR_WAIT_S = 60.0
_BOOT_FLOOR_DEFAULT_STEP_S = 5.0   # the engine's own Retry-After (BootFloor.RETRY_AFTER_SECONDS)
_BOOT_FLOOR_MAX_STEP_S = 30.0


#: What the engine's ``missing`` names when no wait lifts the floor: an allow-listed move over a table that is not empty needs the data-move
#: worker's pg_background library (or another worker library) and the install has none. The engine names it only after its worker has met such
#: a move and either read a row of the table, or, where row security narrowed its read (one database role), found blocks in the table's storage;
#: it never names it on a probe error, with the empty-store switch off or for a move off its allow-list, so a floor that is closed for a
#: transient reason never carries these.
BOOT_FLOOR_PERMANENT_MISSING = frozenset({"pg_background", "data_move_libraries"})


def retry_past_deadline(timed_out: bool, hook_left: float | None, attempt_s: float | None) -> bool:
    """Whether the self-heal re-send of an attempt that timed out is skipped: the caller minted a hook deadline
    (``data_token.mint_deadline``, *hook_left* seconds still left) and it cannot hold another attempt of *attempt_s*
    seconds. With no deadline minted it is never skipped. An attempt that timed out has spent its whole timeout, so a
    re-send under a deadline of that same size would outlive it by a full timeout (RDR-268 Step 5).

    A skipped timeout also skips the re-resolve of the endpoint and the invalidation of the token that come with the re-send:
    the error is raised as it is. *attempt_s* is the read timeout, which bounds the whole attempt only where the connect,
    write and pool timeouts equal it, as they do for every store in the tree (a bare number or ``httpx.Timeout(n)``)."""
    return timed_out and hook_left is not None and hook_left <= (attempt_s or 0.0)


def _response_body(response: Any) -> bytes:
    """A response's body, ``b""`` when it cannot be read (a streamed one that was never read)."""
    try:
        return response.content
    except Exception:  # noqa: BLE001 — httpx.ResponseNotRead: no body to read
        return b""


def boot_floor_is_permanent(raw_body: bytes | str | None) -> bool:
    """Whether a ``boot_floor`` 503 body names a cause no wait lifts (:data:`BOOT_FLOOR_PERMANENT_MISSING`): the client raises at
    once instead of asking for a minute. An unreadable body is not permanent. Never raises."""
    import json  # noqa: PLC0415 — deferred import: only a boot_floor 503 reads its body

    try:
        body = json.loads(raw_body) if raw_body else None
    except (ValueError, TypeError):
        return False
    missing = body.get("missing") if isinstance(body, dict) else None
    return isinstance(missing, list) and any(m in BOOT_FLOOR_PERMANENT_MISSING for m in missing if isinstance(m, str))


#: nexus-p2m1x.35 (fix round 2): the endpoints at which a call has waited out a ``boot_floor`` 503 and given up. A member means one thing:
#: "the next call to this endpoint that meets a floor 503 reads ``/v1/status`` once before it waits its own window". It refuses nothing by
#: itself, is never read before a call has sent its request and got its own floor 503, and has no timer. It is set only by a call that
#: exhausted a floor retry, and cleared by a ``held: true`` status or by any success on a route the floor refuses, so it never outlives the
#: floor it saw. Held under a lock: the MCP server runs tool calls on threads.
_boot_floor_seen_at: set[str] = set()
_boot_floor_lock = threading.Lock()

#: How long the ``/v1/status`` read before a floor retry may take: one GET on a route the floor does not refuse, made once, outside the
#: gateway retry.
_FLOOR_STATUS_TIMEOUT_S = 3.0

#: The route families the engine's boot floor refuses (``BootFloorFilter.REFUSED_PREFIXES`` and ``SERVING``; a prefix matches the path or
#: the path followed by ``/``). A client copy: a route outside it serves under the floor (T2 memory, plans, scratch, tuples, status), so a
#: success there says nothing about the floor.
_FLOOR_REFUSED_PREFIXES: tuple[str, ...] = (
    "/v1/vectors", "/v1/catalog", "/v1/taxonomy", "/v1/aspects", "/v1/chash", "/v1/remap", "/v1/pipeline",
    "/v1/telemetry/relevance", "/v1/telemetry/search", "/v1/telemetry/rename_collection", "/v1/telemetry/hook_failures",
    "/v1/telemetry/import", "/v1/telemetry/import_batch", "/v1/admin/chunk-keys", "/v1/tenant",
)
_FLOOR_SERVING_PREFIXES: tuple[str, ...] = ("/v1/catalog/rdr229_completion_counts",)


def _under(path: str, prefixes: tuple[str, ...]) -> bool:
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def is_boot_floor_refused_path(path: str) -> bool:
    """Whether the engine's boot floor refuses *path* (a query string is ignored)."""
    path = path.split("?", 1)[0]
    return _under(path, _FLOOR_REFUSED_PREFIXES) and not _under(path, _FLOOR_SERVING_PREFIXES)


def _key(endpoint: str) -> str:
    """The endpoint as a key: the vector client and the T2 clients each know it as a URL, and a trailing slash must not split them."""
    return endpoint.rstrip("/")


def boot_floor_seen(endpoint: str) -> bool:
    """Whether a call to *endpoint* exhausted its retry on a ``boot_floor`` 503 and nothing has cleared it."""
    with _boot_floor_lock:
        return _key(endpoint) in _boot_floor_seen_at


def note_boot_floor_exhausted(endpoint: str) -> None:
    """A call to *endpoint* gave up after waiting out a ``boot_floor`` 503: later calls read ``/v1/status`` before they wait."""
    with _boot_floor_lock:
        _boot_floor_seen_at.add(_key(endpoint))


def note_boot_floor_cleared(endpoint: str, path: str) -> None:
    """The engine at *endpoint* served *path*: when the floor refuses that route the floor is gone, and the mark with it."""
    if is_boot_floor_refused_path(path):
        with _boot_floor_lock:
            _boot_floor_seen_at.discard(_key(endpoint))


def reset_boot_floor_seen() -> None:
    """Test hook: forget every floor seen (process state, like the gateway hold)."""
    with _boot_floor_lock:
        _boot_floor_seen_at.clear()


def _fetch_engine_status() -> dict | None:
    """``GET /v1/status`` once, or ``None`` when it cannot be read. A seam: tests replace it."""
    from nexus.db.http_engine_status import fetch_engine_status  # noqa: PLC0415 — deferred: this leaf module imports nothing from nexus.db at load

    return fetch_engine_status(timeout=_FLOOR_STATUS_TIMEOUT_S)


def note_boot_floor_from_status(status: dict | None) -> bool:
    """For a caller that has just read ``/v1/status`` and found the floor up for the stamp window (``boot_floor.held`` false, ``missing``
    naming ``gate3_latch``, which lasts hours on a large store): mark the engine's own endpoint as a floor seen, so that its first
    collection call reads ``/v1/status`` and fails at once, where it would wait a whole window (``nx doctor`` makes dozens of
    collection calls). Returns whether it marked. Marks nothing for a held floor, a status with no ``boot_floor`` (an engine with
    no floor), a floor that waits on anything else (the first readiness read 36 s after a start, a restart, the short name-key
    drop move: those lift within the window, or no wait lifts them, and the calls wait as they always did), an unreadable status
    or an endpoint that cannot be resolved. Never raises."""
    floor = status.get("boot_floor") if isinstance(status, dict) else None
    if not (isinstance(floor, dict) and floor.get("held") is False and isinstance(floor.get("missing"), list)):
        return False
    if "gate3_latch" not in floor["missing"]:
        return False
    try:
        from nexus.db.service_endpoint import resolve_service_endpoint_with_evidence_gate  # noqa: PLC0415 — deferred: this leaf module imports nothing from nexus.db at load

        base_url, _token = resolve_service_endpoint_with_evidence_gate()
    except Exception:  # noqa: BLE001 — no endpoint, no mark: the calls wait as they always did
        return False
    note_boot_floor_exhausted(base_url)
    return True


def boot_floor_still_held(endpoint: str) -> bool:
    """For a call that has just got its own ``boot_floor`` 503 from *endpoint* and is about to wait: should it fail at once?

    True only when a call to *endpoint* waited out a floor before AND one ``GET /v1/status`` says ``boot_floor.held`` is false with a
    ``missing`` list (the floor is still up, and a window was already spent on it). A ``held: true`` status clears the mark. Anything
    else, an unreadable status included, changes nothing and the call waits as it always did. The caller re-raises its own 503. Never
    raises."""
    if not boot_floor_seen(endpoint):
        return False
    try:
        status = _fetch_engine_status()
    except Exception:  # noqa: BLE001 — an unreadable status is "no evidence", never a refusal
        return False
    floor = status.get("boot_floor") if isinstance(status, dict) else None
    held = floor.get("held") if isinstance(floor, dict) else None
    if held is True:
        with _boot_floor_lock:
            _boot_floor_seen_at.discard(_key(endpoint))
        return False
    return held is False and isinstance(floor.get("missing"), list)


def boot_floor_schedule(retry_after: float | None) -> tuple[float | None, ...]:
    """The retry sleeps for a ``boot_floor`` 503: the response's ``Retry-After`` (5 s when it names none, at least 1 s and at
    most 30 s) repeated until their sum reaches :data:`BOOT_FLOOR_WAIT_S`, then ``None`` (the loops' "no more retries")."""
    step = _BOOT_FLOOR_DEFAULT_STEP_S if retry_after is None else min(max(retry_after, 1.0), _BOOT_FLOOR_MAX_STEP_S)
    return (*([step] * max(1, int(BOOT_FLOOR_WAIT_S // step))), None)

#: The edge's OWN upstream request-timeout bound for the embed-write
#: routes below, as measured at the time this floor was added (conexus,
#: 2026-09-14). A 504 on one of those routes means the edge cut the
#: request off at this bound while the engine's SYNCHRONOUS server-side
#: embed was still running, not that the engine gave up.
#:
#: Sizing evidence (bead nexus-r46u9, a Voyage-slowdown incident): a
#: 64-chunk CCE ``/v1/vectors/upsert-chunks`` batch (matching
#: ``http_vector_client._CCE_UPSERT_CHUNK_CAP``) took ~35s server-side
#: under that slowdown and finished successfully every one of 44 times
#: measured — so the RESIDUAL work remaining after the edge's cutoff was
#: only ~5s in that particular storm (35s - 30s). That 5s is NOT what
#: :data:`_EMBED_WRITE_504_BACKOFF_FLOOR_S` below is sized to: the
#: residual scales with how bad the slowdown is, not a fixed 5s. The
#: floor is instead sized so a batch taking up to TWICE this bound
#: (60s total server-side) finishes before the first resend arrives —
#: cutoff at 30s, plus a 30s floored sleep, = 60s elapsed.
#:
#: conexus PR #358 (merged, not yet deployed as of this comment) raises
#: the edge's upstream bound for these same three routes to 55s. That
#: lengthens the REQUEST before a 504 can fire at all — it does not
#: change the RESIDUAL after a 504, which is what the floor below exists
#: to cover — so the floor does NOT move when that deploys, and stays
#: derived from THIS constant (the bound this floor was actually sized
#: against), not the pending 55s one. Per conexus's explicit ask: this is
#: also not a reason to raise ``http_vector_client._CCE_UPSERT_CHUNK_CAP``
#: — a longer edge bound is headroom for an existing slowdown, not a
#: license for bigger batches.
_EDGE_UPSTREAM_BOUND_S = 30.0

#: nexus-r46u9: floor (seconds) for a gateway-retry sleep that follows a 504
#: on a server-side-embedding write route (see
#: :data:`_EMBED_SERVER_SIDE_WRITE_PATH_SUFFIXES` below). DERIVED from
#: :data:`_EDGE_UPSTREAM_BOUND_S` (see that constant's docstring for the
#: sizing evidence and why PR #358's pending edge-bound bump does not move
#: this value) rather than a bare literal, so "how long until the edge
#: could 504" and "how long to wait before resending" stay visibly tied
#: at the definition site. 77 of the incident's 101 edge timeouts were on
#: the combined write (``/v1/catalog/manifest/write_many`` with inline
#: chunks) specifically — the headline number, and why this floor is
#: shared rather than T3-only. Upserts/writes here are content-addressed
#: (idempotent), so a duplicate resend is not data corruption -- just
#: wasted Voyage cost/time during the exact slowdown that caused the 504
#: in the first place, which this floor gives the in-flight attempt real
#: headroom to finish before a duplicate is fired. Applies to 504 only --
#: 502/503 (and 504 on every other route) keep the schedule above
#: unchanged; see :func:`is_embed_server_side_write_path`.
_EMBED_WRITE_504_BACKOFF_FLOOR_S = _EDGE_UPSTREAM_BOUND_S

#: Path suffixes (matched by ``path.endswith``, the same convention
#: ``http_vector_client._T3_WRITE_PATH_SUFFIXES`` uses) for routes where the
#: engine performs a SYNCHRONOUS server-side embed as part of the write
#: itself -- exactly the routes :data:`_EMBED_WRITE_504_BACKOFF_FLOOR_S`
#: exists for. FOUR such routes (RDR-223 P2.0 added ``/manifest/append`` and
#: ``/manifest/append_many``, listed after the two below, with the same
#: conditional as write_many), spanning both HTTP clients:
#:
#:   * ``/v1/vectors/upsert-chunks``   -- ``http_vector_client.py``,
#:     ``HttpVectorClient.upsert_chunks``. Always embeds.
#:   * ``/v1/catalog/manifest/write_many`` -- ``catalog/http_catalog_client.py``,
#:     ``HttpCatalogClient.write_manifest_many`` (the "combined write",
#:     RDR-195/nexus-kl2z6/nexus-wxjr6). CONDITIONAL: embeds only when the
#:     POST body carries a non-empty top-level ``chunks`` list --
#:     ``write_manifest_many`` sets ``body["chunks"]`` on the first page
#:     ONLY, and only when the caller supplied chunks. A manifest-only
#:     write_many page never triggers a server-side embed and finishes
#:     well under the edge's ~30s cutoff, so it structurally cannot 504
#:     for this reason and must not pay the floor. See
#:     :func:`is_embed_server_side_write_path` for how that conditionality
#:     is applied.
_EMBED_SERVER_SIDE_WRITE_PATH_SUFFIXES: tuple[str, ...] = (
    "/upsert-chunks",
    "/manifest/write_many",
    # RDR-223 P2.0 (nexus-z0o2p.10): append and append_many carry the same optional inline
    # ``chunks`` and embed them synchronously in the request, so they share write_many's
    # conditional (embeds only when the body carries a non-empty ``chunks``).
    "/manifest/append",
    "/manifest/append_many",
)

#: The routes whose embed is CONDITIONAL on the body carrying a non-empty ``chunks`` list.
_CHUNKS_CONDITIONAL_SUFFIXES: tuple[str, ...] = (
    "/manifest/write_many",
    "/manifest/append",
    "/manifest/append_many",
)


def _is_embed_server_side_write_path(path: str, body: dict | None = None) -> bool:
    """True when a 504 on *path* means the engine may still be finishing a
    synchronous server-side embed for THIS request, and so should be given
    :data:`_EMBED_WRITE_504_BACKOFF_FLOOR_S` before a retry re-sends it.

    *body* is the outgoing POST body/payload dict. Only the T2/catalog
    client's ``_once_with_gateway_retry`` (``db/t2/_refreshable_client.py``,
    which forwards ``kwargs.get("json")``) ever passes it, and only
    ``/manifest/write_many`` reads it — to tell a chunk-carrying
    combined-write page (embeds) from a manifest-only page (does not); see
    :data:`_EMBED_SERVER_SIDE_WRITE_PATH_SUFFIXES`'s docstring.
    ``http_vector_client.py``'s ``_request`` never reaches
    ``/manifest/write_many`` at all (that route is catalog-only) and never
    passes *body*, matching the default: the classifier never consults it
    for ``/upsert-chunks`` either, since it always embeds
    regardless of body content. The T2 client's own ``_post`` always
    populates ``kwargs["json"]`` before this function is ever called for a
    write_many page, so no LIVE caller reaches ``/manifest/write_many``
    with *body* unset — there is deliberately no special case for that
    combination here.
    """
    if not any(path.endswith(suffix) for suffix in _EMBED_SERVER_SIDE_WRITE_PATH_SUFFIXES):
        return False
    if path.endswith(_CHUNKS_CONDITIONAL_SUFFIXES):
        return bool(body and body.get("chunks"))
    return True


# ── nexus-ll31n: never auto-retry a non-idempotent mutating sweep ──────────
#
# Route suffixes for mutating, NON-idempotent sweep/maintenance operations
# -- an anti-join MOVE/DELETE, not a content-addressed upsert. Every OTHER
# /v1 write this module retries is safe to resend: upsert-chunks
# is keyed on chunk content hash, so a duplicate resend just re-writes the
# SAME rows to the SAME result. These three instead MUTATE MEMBERSHIP (rows
# leave/enter a collection via an anti-join over current state), so a
# retry after the first attempt already committed server-side (only the
# RESPONSE was lost at the edge -- exactly what a 502/503/504 signals) does
# NOT repeat the same effect: its own anti-join now finds a different,
# usually much smaller (often zero) row set, and reports THAT as the
# outcome.
#
# Measured 2026-09-16 (the owner-1.1 cleanup): a completed 41,032-row move
# read as a failure this way, and a genuinely still-committing collection's
# retry hit the RDR-191 per-collection sweep gate the FIRST call still
# held, getting back an opaque 500 -- misread as a rollback for five
# minutes.
#
# THE DEEPER PROBLEM SURVIVES REMOVING THIS RETRY: from outside,
# committed/in-flight/rolled-back look identical without an idempotency
# key or a structured 409 naming the in-flight run, and the engine exposes
# neither for these routes today. That is engine (Java service) API work,
# tracked separately as a follow-up, not something this client-side leaf
# module can invent unilaterally. This constant closes only the half that
# IS purely client-side: never blindly resend one of these on a gateway
# code. A caller sees the genuine 502/503/504 (and, per its own retry
# policy, may re-run the sweep or audit afterward) instead of an
# auto-retried response that may already be stale.
_NON_IDEMPOTENT_SWEEP_PATH_SUFFIXES: tuple[str, ...] = (
    "/gc/quarantine-orphans",
    "/gc/restore-rereferenced",
    "/gc/expire-quarantine",
    "/gc/quarantine-restore",
)


def is_non_idempotent_sweep_path(path: str) -> bool:
    """True when *path* is a mutating sweep/maintenance route that must
    never be auto-retried on a gateway-transient code (nexus-ll31n) --
    see :data:`_NON_IDEMPOTENT_SWEEP_PATH_SUFFIXES` for why.
    """
    return any(path.endswith(suffix) for suffix in _NON_IDEMPOTENT_SWEEP_PATH_SUFFIXES)
