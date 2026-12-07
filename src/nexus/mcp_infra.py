# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""MCP server infrastructure: singletons, caching, test injection.

Separated from tool definitions (mcp_server.py) to isolate concerns.
"""
from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, NamedTuple

from nexus.config import default_db_path
from nexus.db.rows.registry_rows import by_id, label_rows_map
from nexus.service_handles import SharedClientSlot, cached_endpoint_key

if TYPE_CHECKING:
    from collections.abc import Iterable

    import httpx

    from nexus.search_telemetry_sink import BackgroundSearchTelemetry


def _parse_version(ver: str) -> tuple[int, ...]:
    """Parse a dotted version string into a comparable 3-component tuple.

    Normalises to exactly 3 components so ``(3, 7)`` doesn't compare
    less than ``(3, 7, 0)``.  Falls back to ``(0, 0, 0)`` for
    pre-release tags or malformed input.

    REHOMED from ``nexus.db.migrations`` in RDR-158 P4 Stage 4
    (nexus-i711w): the migration registry is deleted; this module's
    plugin↔CLI drift check is the surviving consumer.
    """
    try:
        parts = tuple(int(x) for x in ver.split(".")[:3])
        return parts + (0,) * (3 - len(parts))
    except ValueError:
        return (0, 0, 0)


# ── T2 daemon-unreachable rate-limiter (GH #1048) ────────────────────────────
# Emit the daemon-unreachable warning at most once per _WARN_RATE_LIMIT_SECS
# rather than once per write. Under load (nx dt index, bulk indexing) the
# function can be called dozens of times for one run; collapse the spam to a
# single emit plus a suppressed_count field on the next window's emit.
_WARN_RATE_LIMIT_SECS: float = 60.0
_warn_lock = threading.Lock()
# Per-EVENT window: event-name -> (last_emit_monotonic, suppressed_since_emit).
# Keying by event (not a single global window) means the "daemon absent" and
# "daemon alive but unresponsive" arms have independent windows, so a state
# transition (absent->alive or back) surfaces IMMEDIATELY rather than being
# masked by the other state's still-open window (review S-1, GH #1048).
_warn_state: dict[str, tuple[float, int]] = {}


def _reset_warn_rate_limiter_for_tests() -> None:
    """Test helper: reset the daemon-unreachable warning rate-limiter."""
    with _warn_lock:
        _warn_state.clear()


def _emit_unreachable_warn(event: str, **fields) -> None:
    """Emit a daemon-unreachable warning subject to per-event rate-limiting
    (GH #1048).

    The first call for an ``event`` (or the first after its window elapses)
    fires immediately, attaching any ``suppressed_count`` accumulated for that
    event since its last emit. Calls within the same window increment the
    event's counter silently.

    The structlog call is made AFTER releasing the lock (we only capture the
    payload under the lock) so a slow log handler can never serialise other
    threads on ``_warn_lock`` (review M-2).

    Known limitation (review S-2): on a bulk run shorter than the window the
    operator sees the first emit (so the condition IS surfaced) but never the
    trailing ``suppressed_count`` (it only rides the next window's emit, which
    never comes). Exact per-run totals would need an at-exit flush; deferred as
    a follow-up since first-occurrence visibility is the load-bearing signal.
    """
    payload: tuple[str, dict] | None = None
    with _warn_lock:
        last, suppressed = _warn_state.get(event, (0.0, 0))
        now = time.monotonic()
        if now - last >= _WARN_RATE_LIMIT_SECS:
            extra: dict = {"suppressed_count": suppressed} if suppressed else {}
            _warn_state[event] = (now, 0)
            payload = (event, {**fields, **extra})
        else:
            _warn_state[event] = (last, suppressed + 1)
    if payload is not None:
        import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
        ev, kw = payload
        structlog.get_logger().warning(ev, **kw)


# ── Lazy singletons ──────────────────────────────────────────────────────────

_t1_instance = None
_t1_isolated = False
_t1_lock = threading.Lock()

_t3_instance = None
_t3_lock = threading.Lock()

#: (names, counts, rows-by-name, refreshed-at). ``rows`` added RDR-204
#: Phase 3 (nexus-ft04v.26): the catalog attributes
#: (content_type/owner_id/embedding_model/lifecycle_state)
#: ``HttpVectorClient.list_collections()`` now carries through from the
#: SAME ``/v1/vectors/stats`` round trip this cache already makes -- see
#: :func:`get_collection_row`.
_collections_cache: tuple[list[str], dict[str, int], dict[str, dict], float] = ([], {}, {}, 0.0)
#: The listed rows by ``collection_id`` (RDR-229 P4.1 A8), filled and dropped with :data:`_collections_cache` under its lock.
_collections_by_id: dict[int, dict] = {}
#: How long NAMES and registry ROWS are served from the cache. They refresh from the catalog-only
#: routing listing, which is cheap, and another process can create or retire a collection at any
#: time, so this stays at a minute.
_COLLECTIONS_CACHE_TTL = 60.0
#: How long the per-collection chunk COUNTS are served from the cache (Sam, 2026-10-08). The counts
#: size the default search fan-out (a collection below
#: ``nexus.mcp.core._FANOUT_MIN_COLLECTION_CHUNK_COUNT`` chunks is excluded), and they come from the
#: full ``GET /v1/vectors/stats``: about 380 ms on a local engine and 0.73 s on the managed service
#: (T2 nexus/search-latency-local-mode-2026-10-08 and the cloud record). At the old 60 s every
#: interactive search spaced more than a minute from the last paid it (measured 724 ms cold, 209 ms
#: warm, 588 ms after a 65 s wait). Staleness has one effect: a collection that another process grew
#: past the floor is skipped by the default fan-out for at most this long (a collection named
#: explicitly is never affected). This process's own writes drop the counts at once, see
#: :func:`invalidate_collections_cache`. A caller that PRINTS sizes passes ``max_age`` to
#: :func:`get_collection_counts` for a tighter bound.
_COLLECTION_COUNTS_TTL = 15 * 60.0
#: When the counts in ``_collections_cache`` were last read from the engine (``_now()`` clock).
#: A routing refresh of the names carries the counts forward WITHOUT moving this, so the counts
#: age on their own clock. 0.0 is "never", and what an invalidation resets it to.
_collections_counts_ts: float = 0.0
#: Whether ``_collections_cache``'s counts map holds real counts (nexus-mz9jv). The cache is
#: filled from the catalog-only routing listing when the engine serves it, which has no
#: counts: names and registry rows are all most callers read, and the full listing makes the
#: engine count every collection's live chunks (100 to 560 ms at a 75,000-chunk tenant, 3.5 s
#: measured on the managed service). ``False`` after a routing fill;
#: :func:`get_collection_counts` then does the full fetch, once, when a caller asks.
_collections_counts_loaded: bool = False
#: Guards the (``_collections_cache``, ``_collections_counts_loaded``) pair: they describe one
#: listing and are installed together, so a concurrent full fetch and TTL refresh cannot leave a
#: routing cache beside a ``True`` flag (which would read counts as ``{}`` until the TTL).
_collections_cache_lock = threading.Lock()
#: Bumped by every :func:`invalidate_collections_cache` (review of 1d57bb6cd, minor 1). A fetch
#: reads it before its round trip and installs only if it has not moved: a full listing that
#: started before an in-process write would otherwise install its pre-write counts after the
#: write's invalidation and keep them for the whole 15 minute counts window.
_collections_cache_generation: int = 0

# nexus-53x7s: SERVICE-mode t2_index_write cache. Reuses one T2Database (and
# its 8 pooled httpx.Client connections) across calls instead of building one
# per write, which was defeating keep-alive pooling and drowning per-run logs
# in per-store connection-init noise (measured: 387 rebuilds/run, hooks ~13x
# the actual upload time).
#
# Process-lifetime singleton, NOT a TTL cache (review correction, nexus-53x7s
# stacked review 2026-07-05): each Http*Store bakes its base_url/token in at
# construction and never re-reads them, so a TTL window doesn't bound
# staleness against the thing that actually rotates -- the service_registry
# storage_service lease (15s TTL) -- it just rebuilds on an unrelated clock
# while still leaving up to that whole window stale. Recovery from a rotated
# lease is instead reactive: any write_fn failure evicts the cached instance
# so the NEXT call rebuilds against a freshly-resolved endpoint, mirroring
# the recover-on-error pattern already used by http_token_store/
# http_scratch_store (`recover_endpoint_from_lease`).
#
# nexus-w1ip: the T2 singleton's state (lock, refcounts, pending-close,
# per-op stats) now lives on a
# :class:`~nexus.service_handles.SharedClientSlot` INSTANCE instead of
# module globals — see that module's docstring for the full CAS/refcount
# contract, preserved verbatim from the nexus-ldab2 / nexus-0dpli / nexus-
# jb4pp module-global implementation this replaces. Keyed by
# ``_service_t2_endpoint_key`` so a rotated ``(base_url, token)`` pair
# (e.g. a fresh per-test tenant token) resolves a fresh ``T2Database``
# instead of silently reusing one built against the OLD identity.


def _build_service_t2_db() -> object:
    from nexus.db.t2 import T2Database  # noqa: PLC0415 — deferred to avoid circular import (db.t2)

    return T2Database(default_db_path(), run_migrations=False)  # boundary-allow: service mode, PG is the arbiter


def _close_service_t2_db(db: object) -> None:
    db.close()  # type: ignore[attr-defined]


def _service_t2_endpoint_key_uncached() -> tuple[str, str]:
    """The ``(base_url, token)`` a fresh ``T2Database()``'s domain stores
    would resolve RIGHT NOW (nexus-w1ip) — see
    ``catalog/factory._service_catalog_endpoint_key_uncached`` for the
    identical rationale on the catalog side. Uncached — wrapped by
    :data:`_service_t2_endpoint_key` below, which is what the slot
    actually receives."""
    from nexus.db.service_endpoint import resolve_service_endpoint  # noqa: PLC0415 — deferred to avoid import cycle

    return resolve_service_endpoint()


def _service_t2_is_env_pinned() -> bool:
    """Cheap freshness check for the TTL wrapper below — see
    ``nexus.db.service_endpoint.is_endpoint_env_pinned``'s docstring."""
    from nexus.db.service_endpoint import is_endpoint_env_pinned  # noqa: PLC0415 — deferred to avoid import cycle

    return is_endpoint_env_pinned()


#: TTL-memoized ``endpoint_key`` (nexus-w1ip review round, finding (b)) —
#: see ``catalog/factory._service_catalog_endpoint_key`` for the identical
#: rationale on the catalog side.
_service_t2_endpoint_key = cached_endpoint_key(
    _service_t2_endpoint_key_uncached,
    is_fresh_required=_service_t2_is_env_pinned,
)


#: Default process-lifetime slot. ``t2_index_write`` and any caller of
#: :func:`_service_t2_write_locked` with no explicit *slot* argument
#: resolve against this instance — existing callers work unchanged.
_default_t2_slot: SharedClientSlot = SharedClientSlot(
    _build_service_t2_db,
    _close_service_t2_db,
    endpoint_key=_service_t2_endpoint_key,
)


def service_t2_op_stats(slot: SharedClientSlot | None = None) -> dict[str, dict[str, float]]:
    """Snapshot of per-op service-T2-singleton timings (nexus-ldab2).

    ``{op: {"calls": n, "lock_wait_s": s, "call_s": s}}`` — ``lock_wait_s``
    is time blocked on the slot's resolution lock (a narrow, non-round-trip
    critical section); ``call_s`` is ``write_fn`` itself (client
    serialization + network + server), run OUTSIDE the lock. Cumulative
    across threads, so both may exceed wall clock. Mirrors
    ``nexus.catalog.factory.service_catalog_op_stats()``.
    """
    return (slot if slot is not None else _default_t2_slot).op_stats()


def reset_service_t2_op_stats(slot: SharedClientSlot | None = None) -> None:
    """Zero the per-op counters (test / per-run reset, mirrors
    ``nexus.catalog.factory.reset_service_catalog_op_stats()``)."""
    (slot if slot is not None else _default_t2_slot).reset_op_stats()


# nexus-7lw6a: process-lifetime-global counters for taxonomy-assign batch
# outcomes, mirroring ``_service_t2_op_stats`` above (same
# reset-at-run-start / read-at-run-end contract, same "must not accumulate
# across runs" rationale — nexus.indexer.index_repository resets this at
# the same point it resets the two op-stats dicts, and reads it once at the
# end of the run). ``attempted`` counts every real
# ``assign_from_chashes`` call (success or failure); ``failed_batches`` /
# ``failed_chunks`` count only the EXCEPTION path in
# ``taxonomy_assign_batch_hook`` — a whole batch's assignments lost to a
# transport/server failure (the GH #1432-class total-loss case this bead's
# exit-code policy keys on). The separate ``unmatched_chashes`` tripwire
# (a partial gap inside an otherwise-successful batch) is deliberately NOT
# folded in here: that batch DID succeed, so counting it would corrupt the
# "every batch failed" total-loss determination.
_taxonomy_assign_run_stats: dict[str, int] = {
    "attempted": 0, "failed_batches": 0, "failed_chunks": 0,
    # nexus-tawfg: chunks whose assign was deferred this run. Not a loss:
    # the nexus-iygza drain assigns them on a later run.
    "deferred_chunks": 0,
}
_taxonomy_assign_stats_lock = threading.Lock()


def _record_taxonomy_assign_attempt() -> None:
    """Count one ``assign_from_chashes`` call, whether it goes on to
    succeed or fail. Denominator for the "every batch failed" exit-code
    check in ``nexus.commands.index``."""
    with _taxonomy_assign_stats_lock:
        _taxonomy_assign_run_stats["attempted"] += 1


def _record_taxonomy_assign_batch_failure(chunk_count: int) -> None:
    """Count one whole-batch taxonomy-assign failure (the exception path)
    and the chunks it affected."""
    with _taxonomy_assign_stats_lock:
        _taxonomy_assign_run_stats["failed_batches"] += 1
        _taxonomy_assign_run_stats["failed_chunks"] += chunk_count


def taxonomy_assign_run_stats() -> dict[str, int]:
    """Snapshot of ``{attempted, failed_batches, failed_chunks, deferred_chunks}`` for the
    current run. Mirrors ``service_t2_op_stats()``'s snapshot contract."""
    with _taxonomy_assign_stats_lock:
        return dict(_taxonomy_assign_run_stats)


def reset_taxonomy_assign_run_stats() -> None:
    """Zero the counters (test / per-run reset, mirrors
    ``reset_service_t2_op_stats()``)."""
    with _taxonomy_assign_stats_lock:
        _taxonomy_assign_run_stats["attempted"] = 0
        _taxonomy_assign_run_stats["failed_batches"] = 0
        _taxonomy_assign_run_stats["failed_chunks"] = 0
        _taxonomy_assign_run_stats["deferred_chunks"] = 0


# nexus-tawfg (indexing-brittleness P0.3): defer taxonomy assignment while
# the engine is freshly restarted or assign failed recently. mg8gx lost 800
# chunks' topics in the minutes after an engine restart (cold cache), and
# r0vkh's 782 s pool wedge was the same shape: sending more assign work to a
# sick engine makes it sicker. Deferring is safe because the nexus-iygza
# drain assigns any chunk left without a topic on a later run, so a deferred
# assign is neither attempted nor counted as a loss.
#
# The flag is process-wide and set only by `nx index repo` (and by the
# in-run breaker in taxonomy_assign_batch_hook); the MCP store_put path and
# `nx taxonomy drain` never set it, so they always assign.

#: Engine uptime below which a run defers. The engine's own javadoc: low
#: uptime reliably means a recent restart; high uptime does NOT mean a warm
#: cache, so this only ever excludes.
TAXONOMY_DEFER_UPTIME_S = 600
#: How long after a recorded assign failure later runs defer.
TAXONOMY_FAILURE_BACKOFF_S = 900
#: Prefix of the file under the nexus config dir holding the wall-clock
#: time of the last run that lost an assignment (seconds since the epoch).
#: One file per engine endpoint: see
#: :func:`taxonomy_failure_marker_path`.
TAXONOMY_FAILURE_MARKER = "taxonomy_assign_failed_at"


def _env_seconds(name: str, default: int) -> int:
    """A non-negative integer from env *name*, or *default*.

    Both thresholds are proxies (conexus measured cache recovery as
    work-driven, not time-driven), so they can be retuned without a
    release. An unparsable or negative value is logged and ignored.
    """
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
        if value < 0:
            raise ValueError("negative")
    except ValueError:
        import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
        structlog.get_logger().warning("taxonomy_deferral_env_ignored", var=name, value=raw, default=default)
        return default
    return value


def taxonomy_defer_uptime_s() -> int:
    """:data:`TAXONOMY_DEFER_UPTIME_S`, or ``NX_TAXONOMY_DEFER_UPTIME_S``."""
    return _env_seconds("NX_TAXONOMY_DEFER_UPTIME_S", TAXONOMY_DEFER_UPTIME_S)


def taxonomy_failure_backoff_s() -> int:
    """:data:`TAXONOMY_FAILURE_BACKOFF_S`, or ``NX_TAXONOMY_FAILURE_BACKOFF_S``."""
    return _env_seconds("NX_TAXONOMY_FAILURE_BACKOFF_S", TAXONOMY_FAILURE_BACKOFF_S)


def taxonomy_failure_marker_path(config_dir: Any) -> Any:
    """The failure marker for the engine this process talks to.

    Keyed on a digest of the resolved service URL alone. What the backoff
    tracks is the ENGINE's health, and a struggling engine is struggling for
    every tenant on it, so neither tenant nor token belongs in the key: the
    token would also restart the backoff on every rotation (substantive
    critic, round 2), and ``_process_default_tenant()`` is the literal
    ``"default"`` on every client, the real tenant being bound to the token
    server-side. Different engines on one box get different files, so a loss
    against one never defers another (round 1). An endpoint that cannot be
    resolved gets its own ``unresolved`` file.
    """
    from pathlib import Path  # noqa: PLC0415 — stdlib, only this helper needs it

    return Path(config_dir) / f"{TAXONOMY_FAILURE_MARKER}.{_engine_file_key()}"


def _engine_file_key() -> str:
    """A filesystem-safe digest of the resolved engine URL, ``unresolved``
    when there is none. Shared by the per-engine taxonomy state files."""
    import hashlib  # noqa: PLC0415 — stdlib, only this helper needs it

    try:
        from nexus.db.http_vector_client import _resolve_endpoint  # noqa: PLC0415 — deferred to avoid circular import (http_vector_client imports this module)

        url, _token = _resolve_endpoint()
        return hashlib.sha256(url.rstrip("/").encode()).hexdigest()[:16]
    except Exception:  # noqa: BLE001 — an unresolvable endpoint fails the index run elsewhere; here it only picks a file name
        return "unresolved"


# nexus-j7ae6 (Sam 2026-09-25: visible acknowledgment). A chunk the engine
# permanently refuses to assign would fail every `nx index repo` forever,
# because the drain lists the whole collection each run. The other two
# recurring exit checks already have an explicit escape: a flush failure
# (nexus-4s1ww) through the index ignore patterns, a PDF quality-gate skip
# (nexus-wi1uv) through --allow-degraded-extraction. An operator who has
# diagnosed a stuck chunk acknowledges it; the drain then skips it in that
# collection instead of retrying, names the count on every run, and does
# not count it as a loss. Anything unacknowledged still fails the run.
#
# Stored in T2 memory, one entry per (collection, chash), so every box and
# CI runner talking to the same tenant sees the same acknowledgments
# (substantive critic: a per-box file relocated the failure from "every
# run" to "every box"). Keyed by collection as well as chash because a
# chash is the hash of the text alone, and identical text in another
# collection must never be silenced by an acknowledgment made here (code
# review).

#: T2 memory project holding the acknowledgments; titles are
#: ``<collection>/<chash>``, content is the operator's note.
TAXONOMY_ACK_PROJECT = "nexus_taxonomy_ack"


def taxonomy_ack_title(collection: str, chash: str) -> str:
    return f"{collection}/{chash}"


def acknowledged_chashes(entries: Any, collection: str) -> set[str]:
    """The chashes acknowledged for *collection*, and only that collection,
    from T2 memory entries of :data:`TAXONOMY_ACK_PROJECT`."""
    prefix = f"{collection}/"
    out: set[str] = set()
    for e in entries or []:
        title = str((e or {}).get("title", ""))
        if title.startswith(prefix):
            out.add(title[len(prefix):])
    return out


def load_acknowledged_chashes(collection: str) -> set[str]:
    """Acknowledged chashes for *collection* through the shared T2 slot.

    A failed read is logged and treated as none acknowledged, which fails
    safe: those chunks count as losses again, loudly.
    """
    try:
        entries = t2_index_write(
            lambda db: db.memory.get_all(TAXONOMY_ACK_PROJECT), op="taxonomy_ack_read",
        )
    except Exception as exc:  # noqa: BLE001 — fail safe and say so
        import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
        structlog.get_logger().warning("taxonomy_ack_read_failed", error=str(exc))
        return set()
    return acknowledged_chashes(entries, collection)


# ── Discover health bookkeeping (nexus-du6d0, qgc4b residual) ────────────────
#
# qgc4b's self-heal guard (``_taxonomy_incomplete`` /
# ``_collections_without_topics`` in ``nexus.commands.index``) re-runs
# taxonomy discovery on a no-change ``nx index repo`` run only while a
# collection has ZERO topics. Once a collection has produced >=1 topic, a
# LATER discover failure (credential expiry, quota, schema drift) has no
# operator-visible signal: ``taxonomy_meta.last_discover_at`` (the engine
# column stamped by ``record_discover_count``, see
# ``HttpTaxonomyStore.persist_discovered_topics`` /
# ``persist_rebuild_topics``) only advances on a SUCCESSFUL discover, and
# ``run_collection_postprocessing`` only invokes discover at all when
# ``files_changed>0`` or the zero-topic self-heal fires -- neither holds on
# a maintenance-mode repo (file churn stopped) coincident with a failing
# discover backend, so "no files changed — skipping discovery" reads as
# reassurance while the taxonomy silently goes stale.
#
# Fix, client-side (no new engine column/changeset — an engine schema
# change is Sam's decision, not this bead's): one T2 memory entry per
# collection, upserted on EVERY discover attempt (success and failure
# alike). ``nx doctor``'s ``taxonomy.discover health`` row reads it back,
# independent of whether indexing ever runs again for that repo.

#: T2 memory project holding per-collection discover-health bookkeeping;
#: titles are collection names, content is a JSON blob
#: ``{"last_attempt_at": iso, "last_outcome": "success"|"failure",
#: "error_class": str}``. Overwritten (upserted) on each attempt, so the
#: stored record is always the MOST RECENT attempt's outcome — a success
#: after a failure clears it, matching "last success newer than last
#: failure" without needing two separate timestamps to compare.
TAXONOMY_DISCOVER_HEALTH_PROJECT = "nexus_taxonomy_discover_health"


def taxonomy_discover_health_title(collection: str) -> str:
    """T2 memory title for *collection*'s discover-health record."""
    return collection


def parse_taxonomy_discover_health(content: str) -> dict[str, Any]:
    """Best-effort JSON parse of a discover-health entry's content.

    Malformed, empty, or non-object content parses to ``{}`` — callers
    treat a missing ``last_outcome`` key as "no signal recorded", never
    as a failure (fail toward silence, not toward a false warning).
    """
    import json  # noqa: PLC0415 — stdlib, only this helper needs it

    try:
        parsed = json.loads(content or "{}")
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def record_taxonomy_discover_attempt(
    memory: Any,
    collection: str,
    *,
    success: bool,
    error_class: str = "",
    at: str | None = None,
) -> None:
    """Persist the outcome of one taxonomy-discover attempt for *collection*.

    *memory* is the caller's already-open memory store (``db.memory`` off
    an open ``T2Database`` — only ``.put`` is used), so this reuses the
    caller's open T2 connection rather than opening a second one. *at*
    lets tests pin the timestamp; ``None`` (the default) stamps
    ``datetime.now(UTC)``.

    Best-effort: a write failure here is logged and swallowed, never
    raised — this is a diagnostic signal, not a gate on the indexing run
    that is calling it.
    """
    import json  # noqa: PLC0415 — stdlib, only this helper needs it
    from datetime import UTC, datetime  # noqa: PLC0415 — stdlib, only this helper needs it

    stamp = at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload: dict[str, Any] = {
        "last_attempt_at": stamp,
        "last_outcome": "success" if success else "failure",
        "error_class": "" if success else (error_class or ""),
    }
    try:
        memory.put(
            TAXONOMY_DISCOVER_HEALTH_PROJECT,
            taxonomy_discover_health_title(collection),
            json.dumps(payload),
        )
    except Exception as exc:  # noqa: BLE001 — best-effort: a diagnostic write must not fail the indexing run
        import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
        structlog.get_logger().warning(
            "taxonomy_discover_health_record_failed", collection=collection, error=str(exc),
        )


_taxonomy_deferral = ""
_taxonomy_breaker_armed = False
_taxonomy_deferral_lock = threading.Lock()
#: Monotonic deadline after which a time-bounded deferral (engine warm-up,
#: failure backoff) lifts by itself; ``None`` = no deadline (the in-run
#: breaker's deferral, which lasts the whole run). Set with the reason.
_taxonomy_deferral_until: float | None = None
#: Monotonic stamps of when the current deferral was set and, if it lifted by
#: its deadline, when: the closing message states the real elapsed time.
_taxonomy_deferral_set_at: float | None = None
_taxonomy_deferral_lifted_at: float | None = None
#: The clock the deadline reads; tests replace it to move time.
_taxonomy_clock = time.monotonic


def set_taxonomy_deferral(
    reason: str, *, arm_breaker: bool = False, expires_in_s: float | None = None,
) -> None:
    """Defer taxonomy assignment for this process (``""`` clears it).

    *arm_breaker* lets a lost batch defer the rest of the run (see
    :func:`taxonomy_assign_batch_hook`). Only ``nx index repo`` arms it, for
    the duration of the command: a long-lived process such as the MCP
    server must never have one failure switch its assigns off for good.
    Clearing (``""``) disarms it.

    *expires_in_s* bounds the deferral: it lifts that many seconds from now
    without anyone clearing it. The conditions that defer a run at its start
    (a freshly restarted engine, a recent loss) are time windows, and a run
    can outlast them by hours; a flag fixed at start deferred a whole 2.9 h
    first index because the engine had restarted 102 s before it began.
    """
    global _taxonomy_deferral, _taxonomy_breaker_armed
    global _taxonomy_deferral_until, _taxonomy_deferral_set_at, _taxonomy_deferral_lifted_at
    with _taxonomy_deferral_lock:
        now = _taxonomy_clock()
        _taxonomy_deferral = reason
        _taxonomy_breaker_armed = arm_breaker
        _taxonomy_deferral_until = (
            now + max(0.0, expires_in_s) if reason and expires_in_s is not None else None
        )
        _taxonomy_deferral_set_at = now if reason else None
        _taxonomy_deferral_lifted_at = None


def _taxonomy_deferral_unlocked() -> str:
    """The current reason, lifting a deadline that has passed. Lock held."""
    global _taxonomy_deferral, _taxonomy_deferral_until, _taxonomy_deferral_lifted_at
    if _taxonomy_deferral and _taxonomy_deferral_until is not None:
        now = _taxonomy_clock()
        if now >= _taxonomy_deferral_until:
            # Lifted AT the deadline, not when someone noticed: the closing
            # message reports how long the window held, and noticing at the
            # end of a 3 h run would say 3 h.
            _taxonomy_deferral_lifted_at = _taxonomy_deferral_until
            _taxonomy_deferral = ""
            _taxonomy_deferral_until = None
    return _taxonomy_deferral


def _trip_taxonomy_breaker() -> None:
    """Defer the rest of an armed run after a lost batch; no-op unarmed."""
    global _taxonomy_deferral, _taxonomy_deferral_set_at, _taxonomy_deferral_lifted_at
    with _taxonomy_deferral_lock:
        if _taxonomy_breaker_armed and not _taxonomy_deferral_unlocked():
            _taxonomy_deferral = "taxonomy assign failed earlier in this run"
            _taxonomy_deferral_set_at = _taxonomy_clock()
            _taxonomy_deferral_lifted_at = None


def taxonomy_deferral() -> str:
    """The current deferral reason, or ``""`` when assignment runs."""
    with _taxonomy_deferral_lock:
        return _taxonomy_deferral_unlocked()


def taxonomy_deferral_lifted_after_s() -> int | None:
    """Seconds the last deferral held before its deadline lifted it, or
    ``None`` when it never lifted (still in force, or never set)."""
    with _taxonomy_deferral_lock:
        _taxonomy_deferral_unlocked()
        if _taxonomy_deferral_set_at is None or _taxonomy_deferral_lifted_at is None:
            return None
        return round(_taxonomy_deferral_lifted_at - _taxonomy_deferral_set_at)


def _record_taxonomy_deferred(chunk_count: int) -> None:
    with _taxonomy_assign_stats_lock:
        _taxonomy_assign_run_stats["deferred_chunks"] += chunk_count


def engine_process_uptime_seconds() -> int | None:
    """The engine's ``/version`` ``process_uptime_seconds``, or ``None``.

    ``None`` for anything but an integer (an older engine or edge omits the
    field; a bool is not an uptime) and for any failure to ask. Callers
    must treat ``None`` as "no evidence of a restart", never as "warm".
    """
    try:
        from nexus.db.http_vector_client import _get, _process_default_tenant  # noqa: PLC0415 — deferred to avoid circular import (http_vector_client imports this module)

        info = _get("/version", tenant=_process_default_tenant())
    except Exception as exc:  # noqa: BLE001 — advisory probe; absence defers nothing
        import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
        structlog.get_logger().debug("engine_uptime_probe_failed", error=str(exc))
        return None
    value = info.get("process_uptime_seconds") if isinstance(info, dict) else None
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def record_taxonomy_failure(marker: Any, *, now: float) -> None:
    """Record that a run lost an assignment at wall-clock *now*."""
    from pathlib import Path  # noqa: PLC0415 — stdlib, only this helper needs it

    path = Path(marker)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Temp file then rename: two runs recording at once never leave a torn
    # value (a torn one would read as "no backoff", which is safe but wrong).
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(f"{now:.0f}\n", encoding="utf-8")
    os.replace(tmp, path)


class TaxonomyDeferral(NamedTuple):
    """Why a run defers taxonomy assignment and for how much longer.

    ``reason`` is ``""`` when the run does not defer. ``expires_in_s`` is the
    time left in the window that caused it, measured at the decision.
    """

    reason: str
    expires_in_s: int = 0


def decide_taxonomy_deferral_window(
    *, uptime_fn: Any, marker: Any, now_fn: Any,
) -> TaxonomyDeferral:
    """Whether this run should defer taxonomy assignment, and until when.

    Two exclusions: the engine restarted less than
    :func:`taxonomy_defer_uptime_s` ago; or a run lost an assignment less
    than :func:`taxonomy_failure_backoff_s` ago (the *marker* file). Unknown
    uptime and an unreadable marker both defer nothing. Both are time
    windows, so the decision carries the seconds left in the window: the
    caller bounds the deferral by it instead of holding it for the run.

    When both windows apply, the deferral lasts until the later one ends
    (the larger ``expires_in_s``) and the reason names both. Lifting at the
    earlier one would resume assignment while the other cause still holds.

    Known limits, accepted: "under load" is caught only after a batch has
    failed (the client has no engine load signal); a deploy that does not
    restart the engine is not seen; and the MCP ``store_put`` path is never
    deferred, by design, so a long-lived server cannot lose its assigns to
    one stuck flag.
    """
    from pathlib import Path  # noqa: PLC0415 — stdlib, only this helper needs it

    windows: list[TaxonomyDeferral] = []
    uptime = uptime_fn()
    window = taxonomy_defer_uptime_s()
    if uptime is not None and uptime < window:
        windows.append(TaxonomyDeferral(
            f"engine restarted {uptime} s before this run began "
            f"(warm-up window {window} s)",
            window - uptime,
        ))
    try:
        failed_at = float(Path(marker).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        failed_at = None
    if failed_at is not None:
        age = now_fn() - failed_at
        backoff = taxonomy_failure_backoff_s()
        if 0 <= age < backoff:
            windows.append(TaxonomyDeferral(
                f"taxonomy assign failed {age:.0f} s before this run began "
                f"(backoff {backoff} s)",
                int(backoff - age) + 1,
            ))
    if not windows:
        return TaxonomyDeferral("")
    return TaxonomyDeferral(
        "; ".join(w.reason for w in windows),
        max(w.expires_in_s for w in windows),
    )


# ── Search trace cache (RDR-061 E2) ──────────────────────────────────────────
# Session-keyed cache of recent search results. Populated by the search tool,
# consumed by store_put and catalog_link to correlate agent actions with the
# queries that likely led to them.
_search_traces: dict[str, list[dict]] = {}
_search_traces_lock = threading.Lock()
_SEARCH_TRACE_TTL_SECONDS = 600  # 10 minutes
_SEARCH_TRACE_MAX_PER_SESSION = 20


def record_search_trace(
    session_id: str,
    query: str,
    chunks: list[tuple[str, str]],
) -> None:
    """Record a search result set for later correlation (RDR-061 E2).

    chunks: list of (chunk_id, collection) tuples from the search results.
    """
    if not session_id or not chunks:
        return
    trace = {
        "query": query,
        "chunks": chunks,
        "timestamp": time.monotonic(),
    }
    with _search_traces_lock:
        bucket = _search_traces.setdefault(session_id, [])
        bucket.append(trace)
        # Trim old entries (both by age and count)
        now = time.monotonic()
        trimmed = [
            t for t in bucket
            if now - t["timestamp"] < _SEARCH_TRACE_TTL_SECONDS
        ][-_SEARCH_TRACE_MAX_PER_SESSION:]
        if trimmed:
            _search_traces[session_id] = trimmed
        else:
            _search_traces.pop(session_id, None)


def get_recent_search_traces(session_id: str) -> list[dict]:
    """Return non-expired search traces for this session (RDR-061 E2).

    Evicts the session key if all traces have expired.
    """
    if not session_id:
        return []
    with _search_traces_lock:
        bucket = _search_traces.get(session_id, [])
        now = time.monotonic()
        alive = [t for t in bucket if now - t["timestamp"] < _SEARCH_TRACE_TTL_SECONDS]
        if alive:
            if len(alive) != len(bucket):
                _search_traces[session_id] = alive
            return alive
        # All expired — evict the key
        _search_traces.pop(session_id, None)
        return []


def clear_search_traces() -> None:
    """Clear all search traces (test helper)."""
    with _search_traces_lock:
        _search_traces.clear()


#: nexus-brw1s (GH #1405): a callable the lifespan registers when T1 session
#: minting was DEFERRED at startup (storage service unreachable). Consulted by
#: get_t1() before first construction: it either completes the mint (env vars
#: land, the hook unregisters itself) or raises an actionable per-call error.
#: The seam lives HERE and the logic in mcp/core.py because core imports this
#: module, never the reverse.
_t1_pre_init_hook = None


def set_t1_pre_init_hook(hook) -> None:
    """Register (or clear, with None) the deferred-T1-mint hook."""
    global _t1_pre_init_hook
    _t1_pre_init_hook = hook


#: nexus-k9sec: the borrowed-session recovery callable, ``(session_id,
#: dead_token) -> fresh_token | None``. Registered by the lifespan when this
#: process bound T1 by BORROWING another process's lease; attached to the T1
#: store so a 401 from a revoked borrowed token re-mints instead of dying. The
#: seam lives here for the same reason ``_t1_pre_init_hook``'s does: core
#: imports this module, never the reverse.
_t1_session_recovery_hook = None


def set_t1_session_recovery_hook(hook) -> None:
    """Register (or clear, with None) the borrowed-session recovery hook, and
    apply it to the already-constructed T1 store if there is one."""
    # Deliberately NOT under ``_t1_lock``: the deferred-mint pre-init hook
    # runs inside get_t1()'s critical section and registers this hook when it
    # ends up borrowing, and that lock is not reentrant. The two orders
    # converge without it: either get_t1() sees the hook after constructing,
    # or this call sees the instance.
    global _t1_session_recovery_hook
    _t1_session_recovery_hook = hook
    instance = _t1_instance
    if instance is not None and hasattr(instance, "session_recovery"):
        instance.session_recovery = hook


def get_t1():
    """Return (T1Database, is_isolated), lazy init on first call.

    Post-RDR-105 P4 the FastMCP lifespan owns chroma's lifecycle in
    full (spawn, addr-file publish, ``_t1_state.T1_ADDR``, cleanup);
    no get-t1-side init is needed. By the time any MCP tool fires,
    Claude Code has run the SessionStart hook AND the lifespan has
    completed its `__aenter__`, so the addr file (or env vars) are
    already in place for ``T1Database()`` to read. ``T1Database``'s
    four-branch fail-loud gate raises ``T1ServerNotFoundError`` if
    the lifespan did not run for any reason, which surfaces a clear
    error rather than silently degrading.

    nexus-brw1s: when the lifespan DEFERRED the T1 session mint (storage
    service unreachable at MCP start — the crash that used to take down the
    whole server and every non-T1 tool with it), the registered pre-init hook
    runs FIRST, under the same lock. It either completes the mint now (the
    service came up; env vars land and construction proceeds normally) or
    raises an actionable error for THIS call only — nothing is cached, so the
    next T1-touching call retries. The hook must run BEFORE construction:
    constructing with neither session env var set would silently route this
    MCP into the shared CLI-dedicated identity, the session-isolation
    regression the lifespan's own comments treat as security-relevant.
    """
    global _t1_instance, _t1_isolated
    if _t1_instance is None:
        with _t1_lock:
            if _t1_instance is None:
                if _t1_pre_init_hook is not None:
                    _t1_pre_init_hook()  # raises => propagate; cache stays empty
                from nexus.db.t1 import get_t1_database  # noqa: PLC0415 — deferred to avoid circular import (db.t1)
                _t1_instance = get_t1_database()
                if _t1_session_recovery_hook is not None and hasattr(
                    _t1_instance, "session_recovery"
                ):
                    _t1_instance.session_recovery = _t1_session_recovery_hook
                # nexus-4lkmz: get_t1_database() with no injected client
                # can no longer return a T1Database (the InMemoryVectorClient
                # leg it used to construct is retired outright — T1 is
                # PG-only). Isolated-mode detection is therefore always
                # False on THIS path; ``inject_t1(t1, isolated=True)``
                # remains the way tests exercise the "[T1 isolated] "
                # operator prefix (an orthogonal, still-live test-support
                # feature — see tests/test_mcp_server.py).
                _t1_isolated = False
    return _t1_instance, _t1_isolated


def reset_t1_for_release() -> None:
    """Drop the cached T1 singleton so the next :func:`get_t1` call
    reconstructs against a freshly-swapped ``NX_T1_SESSION`` /
    ``NX_T1_SESSION_ID`` (nexus-d76vc T1 handoff re-lease).

    Deliberately narrower than :func:`reset_singletons` (which is
    test-only and also tears down T3, the catalog client, the plan
    cache, and search traces — the wrong blast radius for a production
    T1-only scope swap that must leave every other tool's live state
    untouched). This clears ONLY the T1 singleton, under the SAME lock
    :func:`get_t1` takes for construction, so a re-lease can never race a
    concurrent tool call's first-touch construction into observing a
    half-swapped state: either the call sees the OLD instance (built
    before the swap) or triggers a fresh construction against the NEW
    env vars, never a torn state in between.

    Safe to call even when no T1 singleton was ever constructed yet (a
    no-op) — the MCP lifespan's handoff watcher calls this
    unconditionally on every consumed marker.
    """
    global _t1_instance, _t1_isolated
    with _t1_lock:
        _t1_instance = None
        _t1_isolated = False


def get_t3():
    """Return the T3 handle singleton — lazy init on first call.

    RDR-155 P4a.2 (bead nexus-1k8s1): ``make_t3()`` itself returns the
    service-backed :class:`~nexus.db.http_vector_client.HttpVectorClient`
    whenever no test client is injected (the Chroma serving paths are
    retired), so the RDR-152 Seam B env-flag routing gate that used to live
    here is gone — there is exactly one production path. Capability checks
    on the returned handle use
    :func:`nexus.db.http_vector_client.is_service_backed`.
    """
    global _t3_instance
    if _t3_instance is None:
        with _t3_lock:
            if _t3_instance is None:
                from nexus.db import make_t3  # noqa: PLC0415 — deferred to avoid circular import (db make_t3)
                _t3_instance = make_t3()
    return _t3_instance


def _now() -> float:
    """Monotonic seconds; a module attribute so tests can inject a clock."""
    return time.monotonic()


#: The registry attributes a cached row carries (the ones ``HttpVectorClient.list_collections()`` joins through).
_CACHED_ROW_KEYS = (
    "content_type", "owner_id", "embedding_model", "lifecycle_state",
    # nexus-50uw6: a renamed or re-embedded source keeps lifecycle 'live' and
    # names its successor here; the sibling resolver must not read it twice.
    "superseded_by",
    # RDR-229 P2.2: the rest of the registry row's attributes, kept when the listing
    # sends them (collection_id is the surrogate key, P3.1's to send), so
    # resolve_collection answers a Row with them and get_collection_row_by_id can match.
    "collection_id", "model_version", "dimension",
    # RDR-229 P4.1 A8 (ledger L1): the successor's id, where the engine sends it.
    "superseded_by_id",
)


def _row_attrs(row: dict) -> dict:
    return {key: row[key] for key in _CACHED_ROW_KEYS if key in row}


def _collections_by_id_from_rows(rows: list[dict]) -> dict[int, dict]:
    """Every listed row that carries a ``collection_id``, by it, each with its ``name``: the rows :func:`get_collection_row_by_id` answers.
    Two rows of one label are two entries; the by-name cache holds only the one the label resolves to."""
    return {
        row["collection_id"]: {"name": row["name"], **_row_attrs(row)}
        for row in by_id(rows).values()
        if isinstance(row.get("collection_id"), int) and not isinstance(row.get("collection_id"), bool)
    }


def _collections_cache_tuple_from_rows(
    rows: list[dict],
) -> tuple[list[str], dict[str, int], dict[str, dict], float]:
    """Build the ``_collections_cache`` tuple shape from a raw
    ``list_collections()`` response.

    Factored out of :func:`_refresh_collections_cache_if_stale` (RDR-204
    Phase 3 fix round, nexus-ft04v.28 S1) so :func:`prime_collections_cache`
    can populate the SAME cache from a caller's own already-fetched rows
    without a second round trip, using byte-identical row-transformation
    logic -- never a second, drifting copy.

    A row's ``count`` is stored ONLY when it is a genuine non-negative
    reading. ``HttpVectorClient._list_collections_via_count`` (the
    pre-catalog-005 deployment-skew fallback path) deliberately reports
    ``-1``, not an absent field, when a per-collection count fetch fails --
    "a failing per-collection count is reported as -1 rather than dropping
    the collection" (that module's own docstring), so the collection stays
    NAMED even though its size could not be read. Review finding
    (code-review-nexus-rbhci-516701aa3, CRITICAL): storing that ``-1``
    verbatim let a transient count-fetch failure silently exclude a real,
    populated collection from the default fan-out for up to
    ``_COLLECTIONS_CACHE_TTL`` seconds, inverting this module's own "fails
    open on unknown" contract -- ``-1 is not None`` and ``-1 < floor`` are
    both true, so the consuming guard treated a FAILURE as a genuinely
    tiny collection. Skipping the entry here instead of normalizing it in
    every consumer fixes the bug at its one source: a collection with a
    failed count is simply absent from this dict, indistinguishable from
    any other "never seen this collection's size" case, which every
    consumer already treats as unknown / fail-open.
    """
    # RDR-229 P4.1 A8: a label can name two rows (a tombstone beside the live row, after label reuse). The cache is by label (every
    # reader asks by label), so it holds the row the label RESOLVES to, live first; the other rows are in the by-id index
    # (:func:`_collections_by_id_from_rows`), so no row is lost and no tombstone replaces its live namesake.
    resolving = label_rows_map(rows)
    new_names = list(resolving)
    new_counts: dict[str, int] = {}
    new_rows: dict[str, dict] = {}
    for name, row in resolving.items():
        raw = row.get("count")
        if raw is not None:
            count = int(raw)
            if count >= 0:
                new_counts[name] = count
            # count < 0 is the failed-count sentinel (see docstring) --
            # unknown, not a real size; dropped from new_counts only.
        # RDR-204 Phase 3 (nexus-ft04v.26): carry the catalog attributes
        # HttpVectorClient.list_collections() now joins through, keyed
        # by name -- a field read on the SAME round trip, never a
        # second cache. Absent when no catalog row backs this name.
        new_rows[name] = _row_attrs(row)
    return new_names, new_counts, new_rows, _now()


def _cache_generation() -> int:
    with _collections_cache_lock:
        return _collections_cache_generation


def _install_collections_cache(
    rows: list[dict], *, generation: int | None = None,
) -> tuple[list[str], dict[str, int], dict[str, dict], float]:
    """Install *rows* as the cache and set the counts flag in one step under the lock.

    *generation*, when given, is :func:`_cache_generation` read before the fetch that produced
    *rows*. If an invalidation happened since, the rows may predate that write, so nothing is
    installed and the next reader fetches again.

    A listing that carries counts replaces the counts and restarts their clock. A routing listing
    has none: it refreshes names and rows and carries the counts (and their clock) forward, so a
    60 s names refresh never discards counts that are good for 15 minutes.
    """
    global _collections_cache, _collections_counts_loaded, _collections_counts_ts
    global _collections_refresh_failure, _collections_by_id
    cache = _collections_cache_tuple_from_rows(rows)
    ids = _collections_by_id_from_rows(rows)
    with _collections_cache_lock:
        if generation is not None and generation != _collections_cache_generation:
            return _collections_cache
        # A listing that succeeded supersedes a remembered failure.
        _collections_refresh_failure = None
        if _rows_carry_counts(rows):
            _collections_counts_loaded = True
            _collections_counts_ts = cache[3]
        else:
            cache = (cache[0], _collections_cache[1], cache[2], cache[3])
        _collections_cache = cache
        _collections_by_id = ids
    return cache


def _counts_are_fresh(max_age: float) -> bool:
    with _collections_cache_lock:
        return _collections_counts_loaded and _now() - _collections_counts_ts <= max_age


class ServiceNotReadyError(RuntimeError):
    """The configured nexus service is not answering (nexus-5rs3i): connection refused or reset,
    or a 502/503/504 from an engine that is up but not serving. The message is written for the
    person or agent reading a tool result, for any operation (a search, a listing, a write).

    It is raised, never returned as ``[]``: an empty collection list is an answer ("this store
    holds nothing"), and a service that has not answered has given none. It does not claim the
    service is starting: a refused connection is also what a stopped or crashed service gives.
    A plugin server that starts at login, beside the start-at-login service, hits this window
    routinely, so the local text covers that case and points to ``nx doctor`` for the rest.
    """

    LOCAL_MESSAGE = (
        "The nexus service is not answering{detail}. This is not an empty store. If this was "
        "just after login or a restart, retry in a few seconds; if it persists, run `nx doctor`."
    )
    #: A managed endpoint has no login or restart of ours behind it.
    CLOUD_MESSAGE = (
        "The managed nexus endpoint did not answer{detail}. This is not an empty store. "
        "Retry shortly; if it persists, run `nx doctor`."
    )

    def __init__(self, detail: str = "", *, cloud: bool = False) -> None:
        template = self.CLOUD_MESSAGE if cloud else self.LOCAL_MESSAGE
        super().__init__(template.format(detail=f" ({detail})" if detail else ""))


class ServiceBootFloorError(ServiceNotReadyError):
    """The engine is up and serving migration-only: it answered 503 ``boot_floor`` past the client's wait (nexus-p2m1x.35).

    A :class:`ServiceNotReadyError` for every handler that catches one, with the text ``EngineBootFloorError`` gives the CLI
    (what the engine waits for, to try again in a minute or two, ``nx doctor``): "not answering" would tell the user nothing
    is running, and on an upgrade of a large store the engine is busy, not down."""

    def __init__(self, floor: Exception) -> None:
        RuntimeError.__init__(self, str(floor))
        self.floor = floor


#: The statuses an engine that is up but not serving answers with (the vector routes answer 503
#: until their backend is wired; a gateway in front answers 502/504). The vector client has
#: already retried them on its gateway schedule by the time one reaches here.
_NOT_READY_HTTP_CODES = frozenset({502, 503, 504})


def list_collections_or_not_ready(t3: Any, *, routing: bool) -> list[dict]:
    """``t3.list_collections()`` for the collections cache, with a not-ready service raised.

    ``HttpVectorClient.list_collections`` degrades a non-404 failure to ``[]`` (its documented
    default, which the CLI listings rely on). The cache would then hold that ``[]`` as the
    store's real contents for :data:`_COLLECTIONS_CACHE_TTL`, and every tool that resolves a
    corpus reported "No collections match" (nexus-5rs3i). This asks for the strict form and turns
    the not-ready shapes into :class:`ServiceNotReadyError`; any other failure propagates as it
    always did for a refused connection, and a hard engine error (500) keeps its own text.

    A handle that is not the real client (a test double) has no strict form and is called as before.
    """
    import urllib.error  # noqa: PLC0415 — deferred import — branch-local, matches this module's lazy-import convention

    from nexus.collection_errors import boot_floor_error_from_exception  # noqa: PLC0415 — deferred: this module stays import-light at load
    from nexus.db.http_vector_client import (  # noqa: PLC0415 — circular-dep avoidance (http_vector_client imports this module)
        HttpVectorClient,
        VectorServiceError,
        _is_retryable_endpoint_error,
    )

    if not isinstance(t3, HttpVectorClient):
        return t3.list_collections()

    def refused_or_reset(exc: BaseException | None) -> bool:
        # A refused or reset connection (URLError wraps the socket error): the service is not
        # listening yet. The vector client already re-resolved the endpoint and retried once on
        # these (nexus-pebfx.1). Any other transport failure (a bad host, a timeout from a slow
        # service) is not "not answering".
        return (
            exc is not None
            and not isinstance(exc, urllib.error.HTTPError)
            and _is_retryable_endpoint_error(exc)  # type: ignore[arg-type]
        )

    def transport_detail(exc: BaseException) -> str:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if isinstance(reason, ConnectionRefusedError):
            return "connection refused"
        if isinstance(reason, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return "connection reset"
        return type(reason).__name__

    def not_ready(detail: str) -> ServiceNotReadyError:
        from nexus.config import is_local_mode  # noqa: PLC0415 — deferred to avoid circular import (config)

        try:
            cloud = not is_local_mode()
        except Exception:  # noqa: BLE001 — a mode read must not turn a not-ready answer into another error
            cloud = False
        return ServiceNotReadyError(detail, cloud=cloud)

    try:
        return t3.list_collections(routing=routing, strict=True)
    except VectorServiceError as exc:
        if (floor := boot_floor_error_from_exception(exc)) is not None:
            raise ServiceBootFloorError(floor) from exc
        if exc.code in _NOT_READY_HTTP_CODES:
            raise not_ready(f"HTTP {exc.code}") from exc
        # An explicit endpoint reframes a connection failure as a code-less VectorServiceError
        # chained to the transport error (nexus-kf679).
        if exc.code is None and refused_or_reset(exc.__cause__):
            raise not_ready(transport_detail(exc.__cause__)) from exc
        raise
    except (urllib.error.URLError, ConnectionError) as exc:
        if not refused_or_reset(exc):
            raise
        raise not_ready(transport_detail(exc)) from exc


#: How long a failed collection-listing refresh is remembered (nexus-5rs3i). The vector client
#: spends 2 + 5 + 10 s on a 502/503/504 before giving up, so without this a burst of per-write
#: row lookups during an outage would each pay that again. Short, so a service that comes up
#: is seen within seconds.
_COLLECTIONS_REFRESH_FAILURE_MEMO = 5.0

#: ``(monotonic time, cache generation, error)`` of the last failed refresh, or ``None``.
_collections_refresh_failure: tuple[float, int, Exception] | None = None


def _list_collections_remembering_failure(t3: Any, *, routing: bool) -> list[dict]:
    """:func:`list_collections_or_not_ready`, with a failure remembered for
    :data:`_COLLECTIONS_REFRESH_FAILURE_MEMO` seconds and raised again to callers inside that window
    without another request. Only the errors a caller might tolerate are remembered
    (:class:`ServiceNotReadyError` and the engine's own ``VectorServiceError``); anything else
    propagates fresh every time. A cache invalidation (any committed write, a reset) forgets it.
    """
    from nexus.db.http_vector_client import VectorServiceError  # noqa: PLC0415 — circular-dep avoidance (http_vector_client imports this module)

    global _collections_refresh_failure
    generation = _cache_generation()
    with _collections_cache_lock:
        remembered = _collections_refresh_failure
    if (
        remembered is not None
        and remembered[1] == generation
        and _now() - remembered[0] < _COLLECTIONS_REFRESH_FAILURE_MEMO
    ):
        raise remembered[2].with_traceback(None)
    try:
        return list_collections_or_not_ready(t3, routing=routing)
    except (ServiceNotReadyError, VectorServiceError) as exc:
        with _collections_cache_lock:
            if generation == _collections_cache_generation:
                _collections_refresh_failure = (_now(), generation, exc)
        raise


def _refresh_collections_cache_if_stale(*, need_counts: bool = False) -> None:
    """Refresh ``_collections_cache`` when older than ``_COLLECTIONS_CACHE_TTL``.

    One ``list_collections()`` round trip populates both the name list and
    the per-collection count map, so :func:`get_collection_names` and
    :func:`get_collection_counts` share this single fetch instead of each
    hitting T3 independently (nexus-rbhci). See
    :func:`_collections_cache_tuple_from_rows` for the row-transformation
    rules (count-sentinel handling, catalog-attribute carry-through).

    *need_counts* (nexus-mz9jv review M3): the caller is about to ask for sizes, so a stale or
    cold cache is filled from the FULL listing in one request instead of the routing listing
    followed by a second, full one.
    """
    _names, _counts, _rows, ts = _collections_cache
    now = _now()
    if now - ts > _COLLECTIONS_CACHE_TTL:
        generation = _cache_generation()
        t3 = get_t3()
        # nexus-mz9jv: names and registry rows are all most readers of this cache use, so the
        # real client is asked for the catalog-only listing; any other handle has no such
        # listing and gives the full one.
        rows = _list_collections_remembering_failure(t3, routing=not need_counts)
        # A routing row has no count; an engine that ignored the request answered with the
        # full rows, which do.
        _install_collections_cache(rows, generation=generation)


def _rows_carry_counts(rows: list[dict]) -> bool:
    """Whether a ``list_collections()`` answer holds counts: an empty listing has nothing to
    count, and a routing listing (nexus-mz9jv) has rows without a ``count``."""
    return not rows or any("count" in row for row in rows)


def prime_collections_cache(rows: list[dict]) -> None:
    """Populate ``_collections_cache`` from *rows* -- a ``list_collections()``
    response a CALLER already fetched -- instead of paying a second,
    redundant round trip the next time this module's cache is read.

    RDR-204 Phase 3 fix round (nexus-ft04v.28 S1): ``resolve_corpus``'s
    Stage 2 (bare-content-type fan-out) reads this module's cache via
    :func:`get_collection_row` for every candidate collection in the
    caller's own list. A caller that fetched the full collection list
    itself moments earlier for a DIFFERENT reason (``nx search``'s
    ``--corpus`` resolver, which needs the plain name list regardless of
    whether any ``--corpus`` value is a bare content type) can prime this
    cache with that SAME response so ``get_collection_row`` never
    re-fetches -- restoring the RDR's own §Performance Expectations ("a
    field read on a call already made, not a new hot-path query"), which
    a separate, always-cold-per-process cache violated (measured: a bare
    ``nx search --corpus code`` paid TWO ``/v1/vectors/stats`` round
    trips before this fix, one via the caller's own fetch and one via
    this cache's first read).

    Always overwrites, even when the existing cache is not yet stale -- a
    caller invoking this explicitly has a FRESHER read than whatever is
    cached (the CLI is a cold process every invocation; there is no older
    cache entry this could regress against a long-lived process's warm
    cache).
    """
    _install_collections_cache(rows)


def get_collection_names() -> list[str]:
    """Return cached T3 collection names, refreshing every _COLLECTIONS_CACHE_TTL seconds."""
    _refresh_collections_cache_if_stale()
    return _collections_cache[0]


def get_live_collection_names() -> list[str]:
    """The ROUTING view of :func:`get_collection_names` (nexus-bc7ps): names
    whose cached row is live, plus names with no catalog row (unregistered is
    not non-live). The cache itself stays complete, because
    :func:`get_collection_row` is the identity read gc and quarantine tooling
    depend on; only the fan-out reads this filtered projection."""
    from nexus.db.http_vector_client import is_live_collection_row  # noqa: PLC0415 — circular-dep avoidance (http_vector_client imports this module)
    # Derived from get_collection_names(), not from the cache tuple directly:
    # that function is the seam tests monkeypatch to inject a corpus, and a
    # name it returns with no cached row is unregistered, hence live.
    names = get_collection_names()
    rows = _collections_cache[2]
    return [n for n in names if is_live_collection_row(rows.get(n, {}))]


def get_collection_counts(max_age: float | None = None) -> dict[str, int]:
    """Return cached per-collection row counts, keyed by collection name.

    Shares the cached tuple with :func:`get_collection_names`, but not its
    clock: names and rows refresh every ``_COLLECTIONS_CACHE_TTL`` seconds
    from the cheap routing listing (which carries the counts forward), while
    the counts are re-read from the full listing only after
    ``_COLLECTION_COUNTS_TTL`` (15 minutes, Sam 2026-10-08), or *max_age*
    seconds when a caller that prints sizes asks for a tighter bound. This is what
    ``list_collections()`` itself reports as ``count`` -- the vector
    store's live row count for the collection (chunks, tombstone-filtered;
    see ``HttpVectorClient.list_collections``'s docstring), with any
    negative (failed-count) reading normalized OUT of the dict by
    :func:`_refresh_collections_cache_if_stale` -- used as a cheap
    per-collection health signal for the default corpus fan-out floor in
    ``nexus.mcp.core._resolve_corpus_target``: a collection is excluded
    from a bare-prefix fan-out only when it is thin AND a sibling under
    the same prefix is not, never as a flat per-collection cutoff (a lone
    thin collection -- e.g. a fresh install's first note -- is always
    kept; see that function's docstring for the full rule). A collection
    named explicitly is unaffected by any of this.

    Invalidated (alongside the page-turn cache) on every committed
    ``store_put``/``store_delete`` via :func:`invalidate_collections_cache`
    -- a collection crossing the floor from below to at-or-above (or vice
    versa, on delete) is visible to the very next call, not up to
    ``_COLLECTION_COUNTS_TTL`` seconds later. A write by ANOTHER process is
    seen within ``_COLLECTION_COUNTS_TTL``: a collection that grew past the
    floor there stays out of the default fan-out until then. An explicitly
    named collection is never affected.
    """
    ttl = _COLLECTION_COUNTS_TTL if max_age is None else max_age
    # Counts still good: only the names/rows may need their cheap routing refresh. Otherwise a
    # stale or cold cache is filled from the FULL listing in one request.
    _refresh_collections_cache_if_stale(need_counts=not _counts_are_fresh(ttl))
    if not _counts_are_fresh(ttl):
        # The names were fresh (so nothing refreshed them) or were refreshed from the routing
        # listing, which has no counts: the caller that wants sizes pays for the full listing,
        # which replaces the cache with a superset.
        generation = _cache_generation()
        _install_collections_cache(
            _list_collections_remembering_failure(get_t3(), routing=False), generation=generation,
        )
    with _collections_cache_lock:
        return _collections_cache[1]


def get_collection_row(name: str, *, refresh: bool = True, strict: bool = False) -> dict | None:
    """Return the cached catalog attributes for T3 collection *name*, or
    ``None`` when no catalog row backs it.

    ``refresh=False`` reads whatever the cache holds without the staleness
    check, for a caller that has just warmed the cache through
    :func:`get_collection_names` in the same call and must not pay (or, in a
    test with that read monkeypatched away, must not attempt) a second fetch.

    RDR-204 Phase 3 (nexus-ft04v.26): the row is ``{"content_type",
    "owner_id", "embedding_model", "lifecycle_state"}``, sourced from the
    SAME ``_COLLECTIONS_CACHE_TTL``-windowed ``list_collections()`` fetch
    that already backs :func:`get_collection_names` and
    :func:`get_collection_counts` -- a field read on a call already made,
    never a second cache (RDR §Performance Expectations). ``nexus.corpus``'s
    ``collection_content_type``/``collection_owner``/``collection_model``
    deferred-import this to resolve a collection's identity from its
    catalog row instead of parsing the name string.

    ``None`` covers two cases the caller cannot tell apart from here alone
    (and does not need to: both mean "this name is not a live, registered
    collection with catalog attributes"): the name was never registered,
    or it is registered but holds no stored chunk at all and so never
    appears in the ``/v1/vectors/stats`` response (that response has a row
    for every collection that physically holds any chunk, live(c) or not,
    RDR-192 Step 5 amendment; see
    :func:`_refresh_collections_cache_if_stale`'s docstring on the
    stats-route population). A caller reading an EXISTING collection's
    attributes and getting ``None`` back should fail loud rather than
    fall back to parsing the name -- the engine 422s a direct read of an
    unregistered collection anyway.

    ``strict=True`` (nexus-s8r5o) re-raises a listing that failed instead of answering
    ``None``, for a caller that must not read "unreadable" as "no row": the indexers'
    unchanged-content skip, which would otherwise judge a stored stamp against the name.
    """
    if refresh:
        from nexus.db.http_vector_client import VectorServiceError  # noqa: PLC0415 — circular-dep avoidance (http_vector_client imports this module)

        try:
            _refresh_collections_cache_if_stale()
        except (ServiceNotReadyError, VectorServiceError):
            # nexus-5rs3i: this is the identity read of the write path, corpus resolution and
            # gc, which have always treated a listing that failed as "no row" and fallen back
            # (to the name, or to no cap). Only the names readers surface the failure.
            if strict:
                raise
            return _minted_row(name)
    row = _collections_cache[2].get(name)
    if not row or "content_type" not in row:
        return _minted_row(name)
    return row


def _minted_row(name: str) -> dict | None:
    """RDR-229 P3.8: the engine's listing omits a collection with no chunk yet, so the row this process just
    registered for *name* (by attributes, its label minted by the engine) answers until the listing names it."""
    from nexus.collection_mint import minted_row  # noqa: PLC0415 — deferred: collection_mint reaches back into this module

    return minted_row(name)


def collections_cache_age() -> float | None:
    """Seconds since the collections cache was last filled, ``None`` when it holds nothing (never filled, or
    invalidated and not refilled). :func:`nexus.corpus.routing_content_type` re-reads a cache that is
    older than its interval and leaves a younger one alone, so a scan over many rowless names pays for at
    most one extra listing per interval (RDR-229 P2.9)."""
    ts = _collections_cache[3]
    return None if ts == 0.0 else _now() - ts


def get_collection_row_by_id(collection_id: int, *, strict: bool = False) -> dict | None:
    """The cached row whose ``collection_id`` is *collection_id*, carrying its ``name``, or ``None``.

    RDR-229 item 1 (P2.2): :func:`nexus.catalog.rows.resolve.resolve_collection` takes a label or a
    collection id. The cache holds a ``collection_id`` for a row only once the listing sends one
    (the surrogate key, P3.1), so until then this finds nothing and the id read answers ``None``.
    ``strict`` re-raises a listing that failed, as :func:`get_collection_row` does.
    """
    from nexus.db.http_vector_client import VectorServiceError  # noqa: PLC0415 — circular-dep avoidance (http_vector_client imports this module)

    try:
        _refresh_collections_cache_if_stale()
    except (ServiceNotReadyError, VectorServiceError):
        if strict:
            raise
        return None
    with _collections_cache_lock:
        by_id_rows = _collections_by_id.get(collection_id)
        rows = dict(_collections_cache[2])
    if by_id_rows is not None and "content_type" in by_id_rows:
        return dict(by_id_rows)
    for name, row in rows.items():
        if row.get("collection_id") == collection_id and "content_type" in row:
            return {"name": name, **row}
    return None


def get_cached_collection_rows() -> list[dict]:
    """Every cached collection row, each carrying its ``name``: the same
    ``_COLLECTIONS_CACHE_TTL``-windowed listing :func:`get_collection_row`
    reads, never a second fetch beyond the refresh that function makes.

    nexus-50uw6 (RDR-210 Phase 4 Step 1): the single-name read resolver finds a
    corpus's live model siblings by scanning these rows for one
    ``(content_type, owner_id)`` tuple, so a sibling lookup costs no request of
    its own. A listing that cannot be fetched gives no rows (the resolver then
    answers with the one name it picked), as :func:`get_collection_row` gives
    ``None``.
    """
    from nexus.db.http_vector_client import VectorServiceError  # noqa: PLC0415 — circular-dep avoidance (http_vector_client imports this module)

    try:
        _refresh_collections_cache_if_stale()
    except (ServiceNotReadyError, VectorServiceError):
        return []
    with _collections_cache_lock:
        rows = dict(_collections_cache[2])
    return [{"name": n, **r} for n, r in rows.items() if "content_type" in r]


def note_collection_written(name: str) -> None:
    """A chunk write to *name* has committed: drop the cache if it does not name *name*.

    The engine's listing names only collections that physically hold a chunk. Registering a new
    collection drops this cache, but the combined writer reads it again (for its per-request chunk
    cap) before the first chunk lands, which refills it with a listing that cannot name the new
    collection. Without this call that listing served every in-process reader for up to
    ``_COLLECTIONS_CACHE_TTL`` seconds after a successful write (found through
    ``tests/integration/test_rdr_196_p2c_retrieval_bench.py``: an empty collection list after 15
    in-process ``nx index rdr`` runs that finished inside the window).

    A write to a collection the cache already names changes no membership, so the hot write path
    costs a set lookup and no refetch. Dropping also bumps the generation, so a fetch that began
    before this write cannot install its older listing afterwards.
    """
    if not name:
        return
    with _collections_cache_lock:
        listed = name in _collections_cache[2] or name in _collections_cache[0]
    if not listed:
        invalidate_collections_cache()


#: A document id no catalog holds: the warm-up's catalog read resolves it to nothing.
_WARMUP_ABSENT_DOC_ID = "0.0.0"

#: ``0``/``false``/``off``/``no`` turns the MCP startup search warm-up off (nexus-vpa9q).
SEARCH_WARMUP_ENV = "NX_MCP_SEARCH_WARMUP"


def search_warmup_enabled() -> bool:
    return os.environ.get(SEARCH_WARMUP_ENV, "").strip().lower() not in {"0", "false", "off", "no"}


def warm_search_path() -> None:
    """Do the cheap cold-process steps of a first search ahead of it (nexus-vpa9q).

    A cold MCP process paid these on its first search, all network round trips and TCP/TLS
    setup (engine plus ALB 0.01-0.02 s of each, conexus ALB 2026-10-09): the cloud version
    probe (~0.25 s), the routing listing (0.25-0.43 s), and a new connection for the second
    model group's search request (0.2-0.3 s). This runs them at server start: the probe and the
    vector client, the routing listing (names cache plus a pooled connection), a second routing
    read concurrently so the pool holds two warm connections, the shared T2 slot and the
    catalog handle. It never asks for the full stats listing (0.7 s of engine DB time per
    call): a session that never searches should not pay it. Best-effort; each step's failure is
    logged at debug and the rest still run.
    """
    import structlog  # noqa: PLC0415 — matches this module's branch-local logger imports

    log = structlog.get_logger(__name__)
    started = time.monotonic()

    def step(name: str, fn: Any) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001 — warm-up is best-effort; the first search does the work itself
            log.debug("search_warmup_step_failed", step=name, exc_info=True)

    t3_box: list[Any] = []
    step("t3", lambda: t3_box.append(get_t3()))
    t3 = t3_box[0] if t3_box else None
    if t3 is not None and callable(getattr(t3, "embedding_mode", None)):
        step("embedding_mode", t3.embedding_mode)

    def second_connection() -> None:
        from nexus.db.http_vector_client import HttpVectorClient  # noqa: PLC0415 — circular-dep avoidance (http_vector_client imports this module)

        if isinstance(t3, HttpVectorClient):
            t3.list_collections(routing=True)

    threads = [
        threading.Thread(target=step, args=("names", get_live_collection_names), daemon=True),
        threading.Thread(target=step, args=("second_connection", second_connection), daemon=True),
    ]
    for t in threads:
        t.start()
    # One real, near-free request on each so the first search's taxonomy and catalog calls ride
    # an open connection (a cold one cost them 0.3-0.5 s): an empty link-pairs read on the shared
    # T2, an absent document on the catalog. Neither read leaves client-side state, unlike the
    # chash-positions route, whose failure backoff a warm-up must not trip.
    step("t2", lambda: t2_index_write(
        lambda db: db.taxonomy.get_topic_link_pairs([]), op="search_warmup",
    ))
    step("catalog", lambda: get_catalog().resolve_many([_WARMUP_ABSENT_DOC_ID]))
    for t in threads:
        t.join()
    log.debug("search_warmup_done", elapsed_s=round(time.monotonic() - started, 3))


def warm_search_path_in_background(
    target: Any = None,
) -> threading.Thread | None:
    """Run :func:`warm_search_path` on a daemon thread; None when opted out."""
    if not search_warmup_enabled():
        return None
    thread = threading.Thread(
        target=target or warm_search_path, name="nexus-search-warmup", daemon=True,
    )
    thread.start()
    return thread


_fanout_counts_refresh_lock = threading.Lock()
_fanout_counts_refresh: threading.Thread | None = None


def get_fanout_counts() -> dict[str, int]:
    """Counts for the default fan-out floor, never waiting on the full listing (nexus-vpa9q).

    The floor (``nexus.mcp.core._fanout_exclusions_for_group``) only saves search cost: it drops
    a near-empty collection beside a populous sibling, and an unknown count fails OPEN. The full
    listing it reads costs ~1 s on a cold process (``/v1/vectors/stats`` counts every
    collection's live chunks: 0.71-0.76 s engine time, measured 2026-10-09), serial before the
    fan-out, to save a handful of cheap arms. So: counts loaded at any age are returned as they
    are (the floor tolerates staleness), and when they are not fresh a single background
    refresh is started. A cold cache returns ``{}``, so that search excludes nothing and the
    next one has counts. Callers that print sizes keep :func:`get_collection_counts`.
    """
    with _collections_cache_lock:
        loaded = _collections_counts_loaded
        counts = _collections_cache[1]
    if not _counts_are_fresh(_COLLECTION_COUNTS_TTL):
        _start_fanout_counts_refresh()
    return counts if loaded else {}


def _start_fanout_counts_refresh() -> None:
    global _fanout_counts_refresh
    with _fanout_counts_refresh_lock:
        if _fanout_counts_refresh is not None and _fanout_counts_refresh.is_alive():
            return
        _fanout_counts_refresh = threading.Thread(
            target=_refresh_fanout_counts, name="nexus-collection-counts", daemon=True,
        )
        _fanout_counts_refresh.start()


def _refresh_fanout_counts() -> None:
    try:
        get_collection_counts()
    except Exception:  # noqa: BLE001 — best-effort; the floor fails open until counts load
        import structlog  # noqa: PLC0415 — matches this module's branch-local logger imports

        structlog.get_logger(__name__).debug("fanout_counts_refresh_failed", exc_info=True)


def join_fanout_counts_refresh(timeout: float) -> bool:
    """Wait up to *timeout* for a background counts refresh (tests). True when none is running."""
    thread = _fanout_counts_refresh
    if thread is None:
        return True
    thread.join(timeout)
    return not thread.is_alive()


def invalidate_collections_cache() -> None:
    """Force the next :func:`get_collection_names`/:func:`get_collection_counts`
    call to refetch from T3 rather than serving up to
    ``_COLLECTIONS_CACHE_TTL`` seconds of stale collection existence or
    ``_COLLECTION_COUNTS_TTL`` seconds of stale counts. This is the one
    invalidation seam for the counts: every write this process makes that can
    change a collection's count or membership (``store_put``, ``store_delete``,
    a new collection registration in ``ensure_collection_registered``) calls it.

    Called after a committed ``store_put``/``store_delete`` (review finding,
    code-review-nexus-rbhci-516701aa3: ``_collections_cache`` was
    TTL-only, unlike the page-turn cache it sits beside, so a collection
    crossing :data:`nexus.mcp.core._FANOUT_MIN_COLLECTION_CHUNK_COUNT`
    from below to at-or-above could stay excluded from the default fan-out
    for up to 60s after the write that should have un-excluded it).
    Mirrors the existing ``_page_cache_invalidate()`` call at the same
    write sites in ``nexus.mcp.core``.
    """
    global _collections_cache, _collections_counts_loaded, _collections_counts_ts
    global _collections_cache_generation, _collections_refresh_failure, _collections_by_id
    with _collections_cache_lock:
        _collections_cache = ([], {}, {}, 0.0)
        _collections_by_id = {}
        _collections_refresh_failure = None
        _collections_counts_loaded = False
        _collections_counts_ts = 0.0
        _collections_cache_generation += 1


#: nexus-m20mf P3 fold-in (critic finding 1/1b, hardened per round-2
#: critique finding 1): the CURRENT `nx index repo` run's shared
#: httpx.Client, or None outside one. Process-global by DESIGN, not a
#: mistake -- unlike the CLI-layer Click-context lookup the critic ruled
#: out for the DATA layer (taxonomy_cmd._T2Database, index.py's
#: run_collection_postprocessing/_collections_without_topics, which now take
#: an explicit `client` parameter instead), this value is set and torn down
#: by ONE owner (index_repository, via use_shared_t2_client_for_index_run
#: below) for the exact duration of its own run, visible to every thread the
#: run itself spawns (ChunkBatcher flush workers) -- global visibility across
#: threads is the REQUIRED property here, not a hazard, since the whole point
#: is that concurrent workers of the SAME run share the SAME pool. It exists
#: because the per-document hook-failure chain (hook_registry.py's
#: fire_single/fire_batch/fire_document -> _record_*_hook_failure ->
#: _persist_hook_failure -> t2_ctx()) and 5 independent direct
#: record_catalog_hook_failure call sites (catalog/store_hook.py,
#: doc_indexer.py, pipeline_stages.py, indexer.py x2) sit behind a FIXED
#: hook-function call signature shared by every registered hook -- threading
#: an explicit client parameter through that interface would mean changing
#: every hook's signature codebase-wide for one caller's benefit. t2_ctx()
#: is ALREADY this codebase's documented, sanctioned escape hatch for paths
#: that cannot route through the ordinary daemon/singleton machinery; this
#: extends its OWN resolution rule (explicit client argument wins; otherwise
#: the current run's shared client; otherwise build fresh, exactly as
#: before) rather than inventing a second mechanism.
#:
#: REENTRANCY (round-2 critique, Significant finding 1): a bare save/restore
#: global is a silent-corruption shape under overlap -- two index_repository()
#: calls racing in one process (thread A sets clientA, thread B enters before
#: A exits and sets clientB, whichever `finally` runs LAST restores whatever
#: IT captured as "previous", silently substituting the wrong client into
#: the run still in flight, no exception, no log). Nothing calls
#: index_repository() concurrently today (exactly one production call site,
#: commands/index.py's index_repo_cmd, one `nx index repo` process per
#: invocation) -- this hazard is currently DORMANT, not live -- but this
#: codebase's own hot rule is "no silent fallbacks for data-correctness
#: problems; fail loud", and a plain global with unconditional save/restore
#: is a silent-corruption shape by construction. Fixed via a small
#: depth-counted scope guarded by a lock: a REENTRANT call passing the
#: IDENTICAL client (or both None) stacks cleanly (depth+1, single reset to
#: None only when the outermost scope exits -- no leak between sequential
#: runs); a call passing a DIFFERENT client while one is already active
#: raises loud immediately rather than silently clobbering. This does not
#: attempt true per-caller ISOLATION of overlapping runs (that would need a
#: contextvar propagated explicitly into every ChunkBatcher worker thread,
#: since plain contextvars do not cross thread boundaries on their own, and
#: today's cross-thread VISIBILITY requirement -- workers of the SAME run
#: sharing the SAME pool -- is what a global buys for free); it makes the
#: genuinely hazardous case (two DIFFERENT clients live at once) impossible
#: to enter silently.
_current_index_run_client: "httpx.Client | None" = None
_current_index_run_depth: int = 0
_current_index_run_lock = threading.Lock()


@contextlib.contextmanager
def use_shared_t2_client_for_index_run(client: "httpx.Client | None"):
    """Scope the process-wide "current index run" client to one
    ``index_repository()`` call (reentrant-safe, see the module comment
    above for the full rationale).

    - First entry (depth 0 -> 1): activates *client* process-wide.
    - Reentrant entry with the IDENTICAL client (``is``, including both
      ``None``) while already active: stacks (depth N -> N+1); the value
      resets to ``None`` only when the OUTERMOST scope exits (depth back
      to 0) -- no leak between sequential runs, and a legitimately nested
      call (or a second thread of the SAME run) sees the same client the
      whole time.
    - Reentrant entry with a DIFFERENT, non-identical client while one is
      already active: raises ``RuntimeError`` immediately -- this is the
      two-overlapping-runs hazard; refusing loud beats silently
      cross-wiring which run's hook failures land against which pool.

    ``client=None`` is a harmless no-op scope either way -- every
    ``t2_ctx()`` call inside still falls back to building its own client,
    byte-identical to pre-P3 behavior.
    """
    global _current_index_run_client, _current_index_run_depth
    with _current_index_run_lock:
        if _current_index_run_depth == 0:
            _current_index_run_client = client
            _current_index_run_depth = 1
        elif _current_index_run_client is client:
            _current_index_run_depth += 1
        else:
            raise RuntimeError(
                "use_shared_t2_client_for_index_run re-entered with a "
                "DIFFERENT shared client while another index_repository() "
                "run is still active in this process -- overlapping "
                "index_repository() calls with distinct clients are not "
                "supported by this process-global scope (it would silently "
                "cross-wire the per-file hook-failure chain between the two "
                "runs). If this is a genuinely new concurrent caller, it "
                "needs a design that isolates run state per caller, not "
                "this scope."
            )
    try:
        yield
    finally:
        with _current_index_run_lock:
            _current_index_run_depth -= 1
            if _current_index_run_depth == 0:
                _current_index_run_client = None


def current_index_run_t2_client() -> "httpx.Client | None":
    """The active index run's shared client, or ``None`` outside one."""
    return _current_index_run_client


def t2_ctx(client: "httpx.Client | None" = None):
    """Return a T2Database context manager — fresh per call.

    Reserved for the paths that genuinely cannot route through the daemon
    (RDR-128 P3): the ``aspect_worker`` persist block, whose
    ``document_aspects.upsert(record)`` takes an ``AspectRecord`` argument
    that the daemon wire protocol decodes to a plain dict server-side
    (``t2_daemon._t2_decode``), so the method would receive a dict and
    break on attribute access. The hot every-poll path routes via
    ``t2_index_write``; only the work-bounded persist falls back here.

    Remaining routable writers in mcp/core.py that still use _t2_ctx
    (not yet converted; see nexus-j5geq commit notes for audit):
    - memory.put (line ~1850): scratch_put tool
    - memory.delete (line ~1943): scratch_delete tool
    - memory.merge_memories (line ~2069): memory_consolidate tool
    - memory.flag_stale_memories (line ~2080): memory_consolidate tool
    - (nexus-pyzk7, resolved) _nx_answer_record_run + _record_tier_write now
      route through db.telemetry.record_* (backend-blind: SQLite raw OR the
      service's /v1/telemetry/*/record endpoint), not a raw db.telemetry.conn.

    nexus-m20mf P2 (resolved): nx_answer's five happy-path sites --
    plan_match, price_table, run_start, record_run, run_outcome, including
    plans.increment_run_outcome (_nx_answer_record_outcome) and
    plans.increment_run_started (nx_answer), formerly listed here as not
    yet converted -- now route through t2_index_write. See that function's
    call sites in mcp/core.py and T2 nexus/design-nexus-m20mf-single-t2-
    transport for the closure-purity rule those conversions follow.

    nexus-m20mf P3 fold-in: *client*, when supplied, is used as-is (an
    explicit argument always wins). When omitted, falls back to
    :func:`current_index_run_t2_client` -- the active ``nx index repo``
    run's shared client, or ``None`` outside one, which is what lets the
    per-document hook-failure chain and the direct
    ``record_catalog_hook_failure`` call sites share the run's pool without
    any change to their own signatures. Both branches are additive: a
    caller passing nothing outside an active index run gets byte-identical
    behavior to before this parameter existed.
    """
    from nexus.db.t2 import T2Database  # noqa: PLC0415 — deferred to avoid circular import (db.t2)
    resolved = client if client is not None else current_index_run_t2_client()
    return T2Database(default_db_path(), client=resolved)  # boundary-allow: aspect_worker persist (document_aspects.upsert AspectRecord arg cannot round-trip the daemon RPC); not the every-poll hot path (RDR-128 P3)




def _service_t2_write_locked(
    write_fn, *, op: str = "t2_write", slot: SharedClientSlot | None = None,
):
    """Resolve the process-lifetime service ``T2Database`` singleton
    (nexus-53x7s) and run ``write_fn`` against it.

    CAS-NARROWED (nexus-ldab2, identical shape to
    ``catalog/factory.py``'s ``_SharedServiceCatalogHandle._call``,
    nexus-u2u0n): the slot's resolution lock is held ONLY to resolve
    (get-or-build) the singleton — never across ``write_fn``'s own network
    round trip.

    REFCOUNTED EVICTION (nexus-0dpli, critique finding on the first cut of
    this narrowing): releasing the lock around the round trip means
    MULTIPLE threads can be genuinely mid-``write_fn`` against the SAME
    shared ``T2Database`` at once — this bundle's own
    ``taxonomy_assign_batch_hook.serialize = False`` was what first made
    that routine in production (that opt-out was withdrawn at nexus-r0vkh;
    different hooks firing from parallel flush workers still overlap here,
    so the argument below stands). Blast radius if an eviction naively
    ``close()``s the instance it evicts: ``T2Database.close()`` tears down
    ALL its substores' own httpx clients (memory, plans, taxonomy,
    telemetry, chash_index, document_aspects, aspect_queue,
    document_highlights), so one failing call (e.g. a routine
    aspect-enqueue conflict) could abort an unrelated, healthy, concurrent
    ``taxonomy_assign`` call sharing the same singleton. Fixed identically
    to the catalog handle (see
    :class:`~nexus.service_handles.SharedClientSlot` for the shared
    CAS/refcount mechanism both now route through):

    1. Eviction fires ONLY on a genuine connectivity failure
       (:func:`nexus.retry._is_connectivity_error`) — never on a routine
       domain/business exception. Under-evict, never over-evict (see
       ``catalog/factory.py``'s docstring for the full asymmetry argument).
    2. Every caller acquires an in-flight reference on the instance it
       resolved and releases it once its own call returns or raises
       (:meth:`SharedClientSlot.resolve_and_acquire` /
       :meth:`SharedClientSlot.release`). An eviction clears the shared
       slot immediately (new callers always build fresh) but only
       physically closes the OLD instance once its reference count drains
       to zero — the evicting caller if no one else was using it, or
       whichever sibling's release happens to be the last one out.

    RELEASE IS UNCONDITIONAL (nexus-0dpli round 3, delta-review touch-up):
    the reference release lives in a single ``finally``, not duplicated
    across ``except``/``else`` branches — a ``BaseException`` that is not
    a plain ``Exception`` (``KeyboardInterrupt``/``SystemExit`` mid-call)
    must still release this call's reference, or it leaks forever and can
    strand a sibling's already-evicted, pending-close instance with no one
    left to drain it to zero. ``_evict`` defaults to ``False`` and is set
    ``True`` only inside ``except Exception``, so a non-``Exception``
    ``BaseException`` correctly releases WITHOUT evicting — the same safe
    default as no exception at all.

    *op* differentiates :func:`service_t2_op_stats`'s timing buckets the
    same way ``catalog/factory.service_catalog_op_stats()`` differentiates
    by attribute name — most ``write_fn`` callables are anonymous lambdas,
    so a caller that wants a meaningful bucket (e.g. ``"taxonomy_assign"``)
    must pass it explicitly; unnamed callers share the ``"t2_write"``
    default bucket. *slot* defaults to the process's shared default slot;
    pass an explicit one to route against a test-injected slot instead.
    """
    _slot = slot if slot is not None else _default_t2_slot
    current, _wait = _slot.resolve_and_acquire()
    _c0 = time.monotonic()
    _evict = False
    try:
        return write_fn(current)
    except Exception as exc:
        # Only a genuine connectivity failure evicts — see the docstring's
        # point 1. ``_evict`` stays False (the safe default) for any OTHER
        # exception, including a BaseException that skips this clause
        # entirely (KeyboardInterrupt/SystemExit — see the docstring's
        # "RELEASE IS UNCONDITIONAL" note).
        from nexus.retry import _is_connectivity_error  # noqa: PLC0415 — deferred to avoid import cost on the happy path
        _evict = _is_connectivity_error(exc)
        raise
    finally:
        # nexus-0dpli round 3: release lives in ONE unconditional finally,
        # not duplicated across except/else — a BaseException that
        # _is_connectivity_error never sees (KeyboardInterrupt/SystemExit)
        # must still release this call's reference, or it leaks and can
        # strand a sibling's already-evicted, pending-close instance
        # forever.
        _slot.release(current, evict=_evict)
        _slot.record_op(op, _wait, time.monotonic() - _c0)


def t2_index_write(write_fn, *, op: str = "t2_write"):
    """Run one T2 write against the service-backed :class:`T2Database`.

    ``write_fn(db)`` receives the writer and its return value is passed back,
    so callers that need it (the aspect_worker's ``claim_batch`` rows,
    ``rename_collection_cascade``'s per-store counts) can route too;
    fire-and-forget callers simply ignore it.

    WAS A DAEMON ROUTER (RDR-128 P1/P3, nexus-kg8sj/sbxbe.3). The T2 daemon
    existed to stop ``nx index repo`` from opening ``memory.db`` directly and
    holding its single WAL writer slot — a SQLite-only problem. The engine owns
    write serialization, so the daemon, its reachability probe and its
    version-skew arm are gone (nexus-i711w Stage 2 sub-stage B), and the
    direct-SQLite arm that outlived them went with the ``=sqlite`` opt-out
    (RDR-158 P3, nexus-7bomn).

    CAS-NARROWED (nexus-ldab2): see :func:`_service_t2_write_locked`'s
    docstring — the slot's resolution lock no longer spans this call's
    network round trip, only the singleton's get-or-build decision. *op* is
    threaded straight through for :func:`service_t2_op_stats` attribution.
    """
    return _service_t2_write_locked(write_fn, op=op)


class FlushCounts(NamedTuple):
    """What :func:`flush_rows_to_t2` did: ``flushed`` destinations that now hold
    the flagged row's content (written, or already identical), ``kept`` existing
    T2 entries left alone because they were updated after the row was written."""

    flushed: int
    kept: int


def _parse_utc(raw: object, fmt: str | None = None) -> datetime | None:
    """A UTC instant from an engine timestamp string, or None when absent or
    unparseable."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.strptime(raw, fmt) if fmt else datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def flush_rows_to_t2(db, entries, *, op: str, log) -> FlushCounts:
    """Write flagged T1 rows to T2 in time order; return what reached it.
    nexus-mtheb.9.

    A flush is the row's hand-over to T2, and the T2 entry then belongs to
    whoever last wrote it: a note the user edits (``memory_put``, an editor), or
    a later session's flag of the same destination. So a row is written when no
    entry exists, or when the row (T1 ``ts``, the time it was put) is newer than
    the entry's last update (T2 ``timestamp``, set on every put). An entry
    updated at or after the row's second was written after the row and is kept:
    a later flush of the same row (the SessionEnd hook after a handoff flush, the
    owner's exit flush) cannot put the T1 text back over an edit. A kept row logs
    at WARNING with *op* and is counted in ``kept``. An entry whose content
    already equals the row is left alone without a write and counts as flushed.
    A row or entry whose timestamp cannot be read cannot be shown newer, so an
    existing entry is kept.

    Two rows aimed at one destination in one flush: the newest row is the one
    considered, the older is logged (``t1_flush_superseded_row``) and dropped.

    Both stamps come from the same engine's clock and T2's is second-precision,
    so the comparison is at the second: a row written in the same second as the
    entry's last update does not replace it. The existence check and the put are
    two engine calls, not one atomic upsert-if-older: a user edit landing between
    them is the one window left, bounded to a flush that races a person editing
    that very entry.

    *db* is the T2 writer ``t2_index_write`` hands its callback; *log* is the
    caller's logger, so a caller's event stream names each outcome with its own
    *op*.
    """
    newest: dict[tuple[str, str], dict] = {}
    for entry in entries:
        key = (entry["flush_project"], entry["flush_title"])
        held = newest.get(key)
        if held is None:
            newest[key] = entry
            continue
        row_ts, held_ts = _parse_utc(entry.get("ts")), _parse_utc(held.get("ts"))
        if row_ts is not None and (held_ts is None or row_ts > held_ts):
            older, newest[key] = held, entry
        else:
            older = entry
        log.info(
            "t1_flush_superseded_row", op=op, project=key[0], title=key[1],
            row_id=older.get("id"),
            detail="a newer flagged row in this flush has the same destination",
        )

    flushed = kept = 0
    for (project, title), entry in newest.items():
        existing = db.memory.get(project=project, title=title)
        if existing is not None:
            if existing["content"] == entry["content"]:
                flushed += 1
                continue
            row_ts = _parse_utc(entry.get("ts"))
            entry_ts = _parse_utc(existing.get("timestamp"), "%Y-%m-%dT%H:%M:%SZ")
            # T2's stamp is second-precision and T1's is not: compare whole seconds.
            if row_ts is None or entry_ts is None or row_ts.replace(microsecond=0) <= entry_ts:
                kept += 1
                log.warning(
                    "t1_flush_kept_existing_t2_entry", op=op, project=project, title=title,
                    row_ts=entry.get("ts"), entry_ts=existing.get("timestamp"),
                    detail="the T2 entry was updated at or after the T1 row was written "
                    "(or a timestamp is unreadable), so the flush kept it",
                )
                continue
        db.memory.put(
            project=project,
            title=title,
            content=entry["content"],
            tags=entry.get("tags", ""),
            ttl=None,
        )
        flushed += 1
    return FlushCounts(flushed, kept)


# ── Search telemetry sink (nexus-vpa9q) ──────────────────────────────────────
# MCP search and query hand their per-call telemetry rows to this sink
# instead of a per-call T2Database store. See nexus.search_telemetry_sink for
# the measured cost it removes from the request path.

#: Seconds the interpreter-exit hook waits for queued telemetry to drain.
SEARCH_TELEMETRY_EXIT_FLUSH_SECONDS: float = 2.0

_search_telemetry: BackgroundSearchTelemetry | None = None
_search_telemetry_lock = threading.Lock()
_search_telemetry_atexit_registered = False


def _write_search_telemetry(rows: list) -> object:
    # Resolved through the module global at call time, so a test that
    # monkeypatches t2_index_write intercepts the worker's writes too.
    return t2_index_write(
        lambda db: db.telemetry.log_search_batch(rows), op="search_telemetry",
    )


def flush_search_telemetry_at_exit() -> None:
    """Drain queued search telemetry, bounded by
    :data:`SEARCH_TELEMETRY_EXIT_FLUSH_SECONDS` (atexit and the MCP SIGTERM
    handler, which exits with ``os._exit`` and so skips atexit)."""
    sink = _search_telemetry
    if sink is not None:
        sink.close(SEARCH_TELEMETRY_EXIT_FLUSH_SECONDS)


def search_telemetry_sink() -> BackgroundSearchTelemetry:
    """Return the process-lifetime search telemetry sink, built on first use.

    Writes go through :func:`t2_index_write`, so they reuse the pooled
    shared T2 client rather than opening a connection per search.
    """
    global _search_telemetry, _search_telemetry_atexit_registered
    with _search_telemetry_lock:
        if _search_telemetry is None:
            from nexus.search_telemetry_sink import BackgroundSearchTelemetry  # noqa: PLC0415 — deferred; only MCP search/query need it
            _search_telemetry = BackgroundSearchTelemetry(_write_search_telemetry)
            if not _search_telemetry_atexit_registered:
                import atexit  # noqa: PLC0415 — stdlib, branch-local

                atexit.register(flush_search_telemetry_at_exit)
                _search_telemetry_atexit_registered = True
        return _search_telemetry


class SharedT2StoreReader:
    """One T2 domain store's methods, each sent through :func:`t2_index_write`
    (the pooled process-lifetime T2 client) instead of a per-call
    :class:`T2Database` (nexus-vpa9q).

    MCP search and query built a fresh ``T2Database`` per call only to read
    the taxonomy store, so every search constructed nine httpx clients and
    paid a new TCP/TLS connection for ``/v1/taxonomy/assignments/for_docs``
    (conexus ALB, 2026-10-09: a new client port on every search, 0.08 s of
    request processing against 0.01-0.02 s of target time). Stateless; the
    slot owns connection reuse, eviction and credential refresh.
    """

    def __init__(self, store: str) -> None:
        self._store = store

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        store = self._store

        def call(*args: Any, **kwargs: Any) -> Any:
            return t2_index_write(
                lambda db: getattr(getattr(db, store), name)(*args, **kwargs),
                op=f"{store}.{name}",
            )

        call.__name__ = name
        return call


_SEARCH_TAXONOMY = SharedT2StoreReader("taxonomy")


def search_taxonomy() -> SharedT2StoreReader:
    """The taxonomy store MCP search and query read through the pooled T2."""
    return _SEARCH_TAXONOMY


def reset_search_telemetry_sink(timeout: float = 0.5) -> bool:
    """Close and forget the sink (tests; :func:`reset_singletons`).

    Returns False when a write was still running at *timeout* (it may yet
    land); True when there was no sink or it drained."""
    global _search_telemetry
    with _search_telemetry_lock:
        sink, _search_telemetry = _search_telemetry, None
    if sink is None:
        return True
    return sink.close(timeout)


# ── T1 plan session cache (RDR-078) ──────────────────────────────────────────
# Plan-cache wrappers. The cache state itself lives in
# nexus.mcp.plan_cache_registry.PlanCacheRegistry as a single module-
# level singleton (nexus-sl69o, 2026-05-20). These two functions
# preserve the historical public API; new code may prefer
# get_plan_cache_registry().get(...) directly.


def get_t1_plan_cache(*, populate_from=None):
    """Return the T1 ``plans__session`` cache, lazy-populated on first call.

    When *populate_from* (a PlanLibrary) is supplied, the cache is
    populated from its rows on first call and repopulated no less often
    than every ``_HTTP_PLAN_LIBRARY_STALENESS_SECONDS`` seconds
    (nexus-ie7o8, bounded staleness). The SQLite file-mtime refresh that
    once sat beside it (nexus-qgjr) died with the SQLite plan library
    (nexus-x1de2 (54)).

    Returns ``None`` when no T1 client is reachable; the matcher falls
    back to FTS5 in that case. Subsequent calls after an init failure
    return ``None`` immediately without re-entering the lock.

    Backed by :class:`nexus.mcp.plan_cache_registry.PlanCacheRegistry`.
    """
    from nexus.mcp.plan_cache_registry import get_plan_cache_registry  # noqa: PLC0415 — deferred to avoid circular import (mcp.plan_cache_registry)
    return get_plan_cache_registry().get(populate_from=populate_from)


def reset_plan_cache_for_tests() -> None:
    """Test helper: drop the cache so the next call re-initialises.

    Backed by
    :func:`nexus.mcp.plan_cache_registry.reset_plan_cache_registry_for_tests`.
    """
    from nexus.mcp.plan_cache_registry import reset_plan_cache_registry_for_tests  # noqa: PLC0415 — deferred to avoid circular import (mcp.plan_cache_registry)
    reset_plan_cache_registry_for_tests()


# ── Catalog management ────────────────────────────────────────────────────────


def get_catalog():
    """Return a catalog reader (HttpCatalogClient) or None when unavailable.

    RDR-146 P1.2: get_catalog() is the READ funnel. Writers must use
    :func:`get_catalog_writer`; the boundary lint bans bare catalog
    construction in consumer code. Since the local SQLite catalog's
    deletion (RDR-158 P4, nexus-i711w) the factory is service-only —
    this returns the shared ``HttpCatalogClient`` against the engine.
    """
    from nexus.catalog.factory import make_catalog_reader  # noqa: PLC0415 — deferred to avoid circular import (catalog.factory)
    return make_catalog_reader()


def get_catalog_writer():
    """Return a write-only catalog proxy (RDR-146 P1.2).

    Routes the whitelisted write ops (``CATALOG_WRITE_OPS``) to the
    engine's HTTP catalog via ``_ServiceCatalogWriter`` (the T2-daemon
    routing this originally described died in RDR-158 P4, nexus-i711w).
    Always returns a writer proxy; callers ``.close()`` it when done.
    """
    from nexus.catalog.factory import make_catalog_writer  # noqa: PLC0415 — deferred to avoid circular import (catalog.factory)
    return make_catalog_writer()


def require_catalog():
    """Return (catalog, None) or (None, error_message)."""
    cat = get_catalog()
    if cat is None:
        return None, "Catalog empty — run 'nx index repo <path>' to populate it (the service owns the catalog; 'nx catalog setup' is retired)"
    return cat, None


def catalog_auto_link(tumbler: str) -> int:
    """Create catalog links from T1 link-context to the just-stored document.

    Takes the catalog TUMBLER, not a T3 chash (nexus-5axey class A3).
    The predecessor took the chash and resolved it via ``by_doc_id``, which
    asks a DIFFERENT question on each substrate — service mode tumbler-resolves
    it, so a chash never matched and this returned 0 for every agent-stored
    document on a service install, with a DEBUG line as the only signal. That
    is the same silence nexus-a414 already had to fix once here. The caller
    (mcp/core.py store_put) has the real tumbler in scope as
    ``catalog_doc_id``; taking it directly removes both the wrong-key lookup
    and a round trip. Tumbler is the only document identity (RDR-108, Hal
    2026-07-26).

    Returns the number of links actually created (backward-compat int).
    Skip counts are surfaced via structlog: WARNING for invalid tumbler
    skips (recipe-compliance gap), DEBUG for missing endpoint skips
    (legitimate cleanup signal). nexus-a414 made these visible after
    the prior all-DEBUG behaviour silently swallowed every recipe-
    compliant call that produced zero links.
    """
    import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
    _log = structlog.get_logger()

    # RDR-146 P1.2: fires on every store_put with T1 link-context entries in
    # the long-lived MCP server. Close the read handle on every exit path so
    # SQLite connections do not accumulate across a session.
    cat = get_catalog()
    if cat is None:
        return 0
    try:
        t1, _ = get_t1()
        entries = t1.list_entries()
        link_entries = [
            e for e in entries
            if "link-context" in {t.strip() for t in (e.get("tags") or "").split(",")}
        ]
        if not link_entries:
            return 0
        if not tumbler:
            # The catalog hook failed upstream, so there is no document to
            # link to. Distinct from "no link contexts": worth a signal.
            _log.debug("auto_link_skip_no_catalog_tumbler")
            return 0
    finally:
        try:
            cat.close()  # nexus-qnp5s: HttpCatalogClient.close() is safe; Catalog._db.close() is internal
        except Exception:  # noqa: BLE001 — best-effort handle cleanup in finally; close failure must not mask the real result
            pass
    from nexus.catalog.auto_linker import auto_link, read_link_contexts  # noqa: PLC0415 — deferred to avoid circular import (catalog.auto_linker)
    contexts = read_link_contexts(link_entries)
    # RDR-146 P1.2: auto_link writes (link_if_absent) — route through the
    # write-only daemon proxy, not the read-only get_catalog() handle.
    writer = get_catalog_writer()
    try:
        result = auto_link(writer, tumbler, contexts)
    finally:
        writer.close()

    # nexus-a414: surface non-zero outcomes so operators see what's happening.
    # The all-zero case (no contexts) is already gated above. The interesting
    # case is contexts present + zero created — that's the silent failure mode
    # the bead exists for.
    if result.created or result.skipped_invalid_tumbler or result.skipped_missing_endpoint:
        recipe_compliant_zero = (
            result.created == 0
            and result.skipped_invalid_tumbler > 0
        )
        log_method = _log.warning if recipe_compliant_zero else _log.info
        log_method(
            "auto_link_summary",
            tumbler=tumbler,
            created=result.created,
            skipped_invalid_tumbler=result.skipped_invalid_tumbler,
            skipped_missing_endpoint=result.skipped_missing_endpoint,
            recipe_compliant_zero=recipe_compliant_zero,
        )
    return result.created


def resolve_tumbler_mcp(cat, value):
    """Resolve tumbler string OR title/filename. Returns (tumbler, None) or (None, error)."""
    from nexus.catalog import resolve_tumbler  # noqa: PLC0415 — deferred to avoid circular import (catalog)
    return resolve_tumbler(cat, value)


# ── Default post-store hook consumers ────────────────────────────────────────
# Pure functions used as default registrations on every HookRegistry the
# CLI / MCP entry points build. The HookRegistry class + its three
# dispatchers (single / batch / document) live in nexus.hook_registry; the
# install_default_hooks(registry) factory there wires the consumers below
# onto every freshly constructed registry. Registration order within the
# batch chain is load-bearing: chash dual-write must precede taxonomy
# assignment so chash rows exist before topic assignment runs (mirrors
# the legacy chash-before-taxonomy invariant).


def _record_taxonomy_tripwire(
    collection: str, doc_ids: list, error: str, *, kind: str = "",
) -> None:
    """nexus-gednd: loudness tripwire for taxonomy assignment (the RDR-172
    aspect-enqueue pattern). The assign hook is best-effort — it swallows its
    own exceptions so fire_batch sees success and hook_registry records NO
    hook_failures row, making topic-scoped search silently incomplete.
    Persist a structured row directly (itself best-effort: a telemetry-write
    failure must never block indexing) and log at warning, not debug.
    """
    import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
    # ``kind`` suffixes the hook_name so nx taxonomy status can distinguish a
    # designed SKIP (embed_unavailable — an eventual-consistency race, not a
    # bug) from a genuine assignment failure (critique 2026-07-13).
    hook_name = "taxonomy_assign_batch_hook" + (f".{kind}" if kind else "")
    structlog.get_logger().warning(
        "taxonomy_assign_batch_failed",
        collection=collection,
        batch_size=len(doc_ids),
        kind=kind or "failure",
        error=error[:500],
    )
    try:
        t2_index_write(
            lambda t2: t2.telemetry.record_hook_failure(
                doc_id=(doc_ids[0] if doc_ids else ""),
                collection=collection,
                hook_name=hook_name,
                error=error[:2000],
                chain="batch",
            )
        )
    except Exception:  # noqa: BLE001 — tripwire persist is best-effort; never block indexing
        structlog.get_logger().warning(
            "taxonomy_tripwire_persist_failed", collection=collection, exc_info=True,
        )


# nexus-mg8gx: client-side retry for a failed taxonomy-assign batch. A
# statement/lock timeout at the engine's r0vkh 30s bound, an edge 5xx, or a
# 499 (nginx "client closed request", seen when the upstream took too long
# and the caller's own timeout fired first) dropped the WHOLE batch — ~270
# chunks lost their topic assignment on one failed POST, and nothing
# re-sent it until someone re-ran the index by hand. The assign upsert is
# ``ON CONFLICT (tenant, doc_id, topic_id)``, so resending all or part of a
# batch is always safe: it can only re-apply the same assignment, never
# duplicate or corrupt one. A 4xx (validation) is never retried — resending
# the same bad request gets the same rejection, so it fails immediately
# exactly as before this bead.
#
# Bounded so one bad batch cannot stall an index run: the split floor stops
# recursion, the backoff schedule is short and capped, and
# ``_TAXONOMY_ASSIGN_MAX_RETRY_SECONDS`` caps the total wall-clock time
# spent retrying ONE top-level batch — the deadline is checked before every
# split AND before every sub-batch attempt, so once the clock runs out no
# further engine call is made. The bound is the deadline plus at most one
# in-flight call's own timeout, not the deadline alone. No durable
# pending list here (that is P0.1 of a separate, PG-backed proposal): what
# still fails at the floor is reported lost, exactly as it was before this
# fix, just scoped down from the whole original batch.
_TAXONOMY_ASSIGN_RETRY_FLOOR = 16
_TAXONOMY_ASSIGN_RETRY_BACKOFF_S: tuple[float, ...] = (1.0, 2.0, 4.0)
_TAXONOMY_ASSIGN_MAX_RETRY_SECONDS = 60.0


def _is_retryable_taxonomy_assign_error(exc: Exception) -> bool:
    """True for a transient failure worth retrying (a statement/lock
    timeout surfacing as a client-side timeout or connection error, a
    5xx, or a 499), false for a genuine 4xx validation error or anything
    else unrecognized.

    Deferred ``httpx`` import: this module only ever needs it for this one
    isinstance check (see the ``TYPE_CHECKING``-only import at module top);
    importing it eagerly here would be the only runtime use in the module.
    """
    import httpx  # noqa: PLC0415 — deferred; see docstring

    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return status >= 500 or status == 499
    if isinstance(exc, httpx.TransportError):
        return True
    return isinstance(exc, (ConnectionError, TimeoutError))


def _assign_from_chashes_with_retry(
    collection: str,
    doc_ids: list[str],
    *,
    deadline: float,
    floor: int = _TAXONOMY_ASSIGN_RETRY_FLOOR,
    depth: int = 0,
    sleep_fn: Any = None,
    now_fn: Any = None,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Attempt ``assign_from_chashes`` for *doc_ids*; on a retryable
    failure, split the batch in half and recurse with a short backoff,
    down to *floor*. Returns ``(merged_result, lost_doc_ids,
    failure_messages)``:

    - ``merged_result`` is a ``{"assigned", "cross_assigned",
      "unmatched_chashes"}`` dict (the shape
      ``HttpTaxonomyStore.assign_from_chashes`` itself returns), aggregated
      across every sub-batch that succeeded.
    - ``lost_doc_ids`` is empty unless a sub-batch is STILL failing once it
      hits *floor*, the deadline, or a non-retryable error — exactly the
      chashes that keep today's "lost their topic assignment" contract,
      scoped down to whatever is genuinely unrecoverable rather than the
      whole original batch.
    - ``failure_messages`` names the exception for each terminal loss (one
      entry per terminal sub-batch, never per doc_id).

    ``sleep_fn``/``now_fn`` are injectable for tests: a fake clock and a
    no-op sleep prove the backoff schedule and the deadline cutoff without
    a real wall-clock wait. Left ``None`` (the production default), they
    resolve to ``time.sleep``/``time.monotonic`` HERE, at call time, rather
    than as bound default-argument values — a default bound at function-def
    time would freeze the real ``time.sleep`` into ``__defaults__`` before
    any test could monkeypatch ``nexus.mcp_infra.time.sleep``.
    """
    sleep_fn = sleep_fn if sleep_fn is not None else time.sleep
    now_fn = now_fn if now_fn is not None else time.monotonic
    empty_result: dict[str, Any] = {"assigned": 0, "cross_assigned": 0, "unmatched_chashes": []}
    if depth > 0 and now_fn() >= deadline:
        # A split half scheduled before the clock ran out is not attempted
        # after it: without this the deadline only stopped FURTHER splits,
        # and each already-scheduled half still paid a full statement bound.
        return empty_result, list(doc_ids), ["retry deadline exceeded before attempt"]
    try:
        result = t2_index_write(
            lambda db: db.taxonomy.assign_from_chashes(
                collection, doc_ids, cross_collection=True,
            ),
            op="taxonomy_assign",
        )
        return result, [], []
    except Exception as exc:  # noqa: BLE001 — classified below; a terminal case is reported by the caller, never re-raised
        retryable = _is_retryable_taxonomy_assign_error(exc)
        can_split = len(doc_ids) > floor and now_fn() < deadline
        if not retryable or not can_split:
            return empty_result, list(doc_ids), [f"{type(exc).__name__}: {exc}"]
        sleep_fn(_TAXONOMY_ASSIGN_RETRY_BACKOFF_S[min(depth, len(_TAXONOMY_ASSIGN_RETRY_BACKOFF_S) - 1)])
        mid = len(doc_ids) // 2
        left_result, left_lost, left_failures = _assign_from_chashes_with_retry(
            collection, doc_ids[:mid],
            deadline=deadline, floor=floor, depth=depth + 1, sleep_fn=sleep_fn, now_fn=now_fn,
        )
        right_result, right_lost, right_failures = _assign_from_chashes_with_retry(
            collection, doc_ids[mid:],
            deadline=deadline, floor=floor, depth=depth + 1, sleep_fn=sleep_fn, now_fn=now_fn,
        )
        merged = {
            "assigned": left_result.get("assigned", 0) + right_result.get("assigned", 0),
            "cross_assigned": left_result.get("cross_assigned", 0) + right_result.get("cross_assigned", 0),
            "unmatched_chashes": [
                *left_result.get("unmatched_chashes", []),
                *right_result.get("unmatched_chashes", []),
            ],
        }
        return merged, [*left_lost, *right_lost], [*left_failures, *right_failures]


# nexus-iygza (indexing-brittleness P0.1, client half; Sam's design
# 2026-09-25): recover assignments from STATE, not from a record of what
# failed. The tripwire's hook_failures row keeps only doc_ids[0], so nothing
# could replay a lost batch; the engine (v0.1.132) now lists a taxonomized
# collection's manifest-backed chunks that carry no assignment to the
# collection's own topics, and the drain feeds each page through the same
# split-in-half retry the per-flush hook uses. It recovers losses from any
# box, any crash, and any hook that deferred its assign, at the cost that
# chunks HDBSCAN left as noise at discover time get their nearest topic too
# (accepted: the per-flush hook already does that for every new chunk).

#: Chashes requested per page; the size of one flush's assign batch.
_DRAIN_PAGE = 270
#: Default ceiling on chunks one drain call handles, so a large backlog is
#: worked off over several runs rather than inside one post-commit index.
_DRAIN_MAX_CHUNKS = 2000


@dataclass(frozen=True)
class DrainResult:
    """Outcome of one :func:`drain_unassigned_chunks` call.

    ``found`` counts chashes the engine listed, ``assigned`` those whose
    assign call succeeded, ``lost`` those that still failed after the retry.
    ``truncated`` means the budget or deadline stopped the drain with pages
    left. ``skipped_reason`` is non-empty when nothing was asked: an engine
    without the route, or taxonomy deferred for this run (nexus-tawfg).
    """

    collection: str
    has_taxonomy: bool = False
    found: int = 0
    assigned: int = 0
    lost: int = 0
    truncated: bool = False
    skipped_reason: str = ""
    #: Listed chunks skipped because an operator acknowledged them as stuck
    #: (nexus-j7ae6); not assigned, not lost.
    acknowledged: int = 0


def drain_unassigned_chunks(
    collection: str,
    *,
    page_size: int = _DRAIN_PAGE,
    max_chunks: int = _DRAIN_MAX_CHUNKS,
    deadline_s: float = _TAXONOMY_ASSIGN_MAX_RETRY_SECONDS,
    now_fn: Any = time.monotonic,
    taxonomy: Any = None,
    acknowledged: Any = None,
) -> DrainResult:
    """Assign *collection*'s manifest-backed chunks that have no assignment
    to its own topics, page by page, up to *max_chunks* or *deadline_s*.

    Pages advance on the engine's keyset cursor, so a chunk that fails to
    assign never blocks the ones after it. A lost chunk is recorded on the
    same tripwire the per-flush hook uses and is listed again by the next
    drain, which is the recovery.

    *taxonomy* is an open taxonomy store for the page reads, so a command
    that already holds a shared-client ``T2Database`` (``nx index repo``,
    nexus-m20mf) reads through it; ``None`` routes each read through
    :func:`t2_index_write`. The assigns always go through the same retrying
    path the per-flush hook uses.
    """
    import httpx  # noqa: PLC0415 — deferred; see _is_retryable_taxonomy_assign_error

    reason = taxonomy_deferral()
    if reason:
        return DrainResult(collection, skipped_reason=f"deferred: {reason}")
    if acknowledged is None:
        acknowledged = load_acknowledged_chashes(collection)
    deadline = now_fn() + deadline_s
    after: str | None = None
    has_taxonomy = False
    found = assigned = lost = acked = 0
    while True:
        remaining = max_chunks - found
        if remaining <= 0 or now_fn() >= deadline:
            return DrainResult(collection, has_taxonomy, found, assigned, lost, truncated=True, acknowledged=acked)
        try:
            n = min(page_size, remaining)
            if taxonomy is not None:
                page = taxonomy.unassigned_chashes(collection, limit=n, after=after)
            else:
                page = t2_index_write(
                    lambda db, _a=after, _n=n: db.taxonomy.unassigned_chashes(
                        collection, limit=_n, after=_a),
                    op="taxonomy_unassigned",
                )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return DrainResult(
                    collection,
                    skipped_reason="engine has no /v1/taxonomy/assignments/unassigned "
                    "(below engine-service-v0.1.132)",
                )
            if exc.response.status_code == 422:
                # Not registered for this tenant: the collection holds no
                # chunks, so there is nothing to assign and nothing to report.
                return DrainResult(collection)
            raise
        has_taxonomy = bool(page.get("has_taxonomy"))
        chashes = list(page.get("chashes") or [])
        if not has_taxonomy or not chashes:
            return DrainResult(collection, has_taxonomy, found, assigned, lost, acknowledged=acked)
        found += len(chashes)
        cursor = page.get("next_after") or None
        if acknowledged:
            to_assign = [c for c in chashes if c not in acknowledged]
            acked += len(chashes) - len(to_assign)
            chashes = to_assign
        if not chashes:
            after = cursor
            if after is None:
                return DrainResult(collection, has_taxonomy, found, assigned, lost, acknowledged=acked)
            continue
        _record_taxonomy_assign_attempt()
        _result, lost_ids, failures = _assign_from_chashes_with_retry(
            collection, chashes, deadline=deadline,
        )
        if lost_ids:
            _record_taxonomy_tripwire(
                collection, lost_ids,
                f"drain: {len(lost_ids)}/{len(chashes)} chashes lost after retry/split: "
                + "; ".join(failures),
                kind="drain",
            )
            _record_taxonomy_assign_batch_failure(len(lost_ids))
        assigned += len(chashes) - len(lost_ids)
        lost += len(lost_ids)
        after = cursor
        if after is None:
            return DrainResult(collection, has_taxonomy, found, assigned, lost, acknowledged=acked)


def taxonomy_assign_batch_hook(
    doc_ids: list[str],
    collection: str,
    contents: list[str],
    embeddings: list[list[float]] | None,
    metadatas: list[dict] | None,
    *,
    catalog_doc_id: str = "",
) -> None:
    """Registered batch hook: assign indexed docs to their nearest topics.

    Called via ``HookRegistry.fire_batch`` from every storage event. Since
    nexus-yu9w5, ``doc_ids`` (the chunk chashes just upserted into
    ``collection`` by THIS SAME flush) is the only chunk-identifying input
    the hook needs — assignment is computed server-side via
    ``POST /v1/taxonomy/assignments/assign_from_chashes`` from the
    already-persisted ``chunks_<dim>`` rows. ``contents``, ``embeddings``,
    and ``metadatas`` are accepted for ``HookRegistry.fire_batch``'s shared
    call shape but not read.

    No-op when the local-mode exclude-collections config matches, or the
    engine reports no assignable chashes (empty ``doc_ids``). No client-side
    fallback: an engine that lacks the route fails the batch loud via the
    RDR-172 tripwire (a ``hook_failures`` row + a warning log), never a
    silent client-side recompute. A retryable failure (a statement/lock
    timeout, a 5xx, or a 499) is retried split in half, recursively with
    backoff, down to a floor (nexus-mg8gx,
    :func:`_assign_from_chashes_with_retry`) before the tripwire fires —
    only what still fails at the floor is reported lost.

    Wired by :func:`nexus.hook_registry.install_default_hooks` onto every
    runtime-constructed registry.
    """
    from fnmatch import fnmatch  # noqa: PLC0415 — stdlib fnmatch deferred to function scope

    from nexus.config import is_local_mode, load_config  # noqa: PLC0415 — deferred to avoid circular import (config)

    if not doc_ids:
        return

    # RDR-152 Seam B: taxonomy-via-Chroma-client is not supported on the
    # service path.  HttpVectorClient has no ._client attribute; accessing it
    # would raise AttributeError, swallowed by the bare except below, causing
    # silent taxonomy loss.  Log once and return cleanly.  Taxonomy-on-service
    # is a tracked follow-on (bead nexus-gmiaf.21+).
    # RDR-155 P4a.2 (nexus-1k8s1): guard is INSTANCE-based — the env flag and
    # the handle type diverge now that make_t3() returns the service client
    # unconditionally while tests inject chroma-backed T3Database fixtures.
    from nexus.db.http_vector_client import is_service_backed  # noqa: PLC0415 — deferred to avoid circular import (http_vector_client)
    if is_service_backed(get_t3()):
        # nexus-yu9w5 (lns3o client half): server-side compute-and-persist via
        # POST /v1/taxonomy/assignments/assign_from_chashes. The engine
        # already holds both the embeddings (chunks_<dim>, just upserted by
        # THIS SAME flush) and the centroids (taxonomy_centroids_<dim>), so
        # compute-and-persist collapses into ONE round trip — eliminating the
        # per-flush ~3MB embedding re-download + the client-side
        # compute_assignments/persist_assignments dance this route replaces
        # (T2 flush-tail-attribution-2026-08-07: the 50.9% flush-grain hook
        # term). ``doc_ids`` ARE the chunk chashes here — the T3 natural
        # chunk id every upsert call site in this codebase passes as
        # ``ids=`` — so no re-fetch and no client-side cosine math are
        # needed at all; the nexus-reskd/h8rf6.11 empty-placeholder-embedding
        # dance this replaced no longer applies (``embeddings`` is unread).
        if is_local_mode():
            from nexus.collection_route import content_type_excluded  # noqa: PLC0415 — deferred: collection_route reaches this module

            tax_cfg = load_config().get("taxonomy", {})
            exclude = tax_cfg.get("local_exclude_collections", [])
            if any(fnmatch(collection, pat) for pat in exclude) or content_type_excluded(
                collection, tax_cfg.get("local_exclude_content_types", []),
            ):
                return
        # NO FALLBACK (nexus-yu9w5, mirrors the nexus-sghyo precedent): an
        # engine below REQUIRED_ENGINE_VERSION that lacks this route 404s;
        # that (or any other transport failure) is caught below and reported
        # via the SAME tripwire every other service-path failure uses — the
        # hook fails loud and reports, it never recomputes client-side.
        if taxonomy_deferral():
            # nexus-tawfg: deferred, not attempted and not a loss; the
            # nexus-iygza drain assigns these chunks on a later run.
            _record_taxonomy_deferred(len(doc_ids))
            return
        # nexus-7lw6a: counted regardless of outcome — the denominator the
        # run-summary exit-code check uses to tell "some batches failed"
        # from "every batch failed" (total loss).
        _record_taxonomy_assign_attempt()
        # nexus-mg8gx: a statement/lock timeout, a 5xx, or a 499 used to
        # drop the WHOLE batch here. _assign_from_chashes_with_retry retries
        # a retryable failure split in half, recursively, down to a floor —
        # only what still fails at the floor (or a non-retryable 4xx) comes
        # back as `lost`.
        result, lost, failures = _assign_from_chashes_with_retry(
            collection, doc_ids, deadline=time.monotonic() + _TAXONOMY_ASSIGN_MAX_RETRY_SECONDS,
        )
        if lost:
            _record_taxonomy_tripwire(
                collection, lost,
                f"service path: {len(lost)}/{len(doc_ids)} chashes lost after "
                f"retry/split ({len(failures)} still-failing sub-batch(es)): "
                + "; ".join(failures),
            )
            # nexus-7lw6a: this IS the batch-loss case the bead is about
            # (e.g. an HTTP 500 from the assign endpoint that retry/split
            # never recovered) — every doc_id named in `lost` lost its
            # taxonomy assignment. Scoped to what's actually still lost
            # (nexus-mg8gx), not the whole original batch.
            _record_taxonomy_assign_batch_failure(len(lost))
            # nexus-tawfg breaker: a batch still lost after the split-in-half
            # retry means the engine is struggling now. Stop sending it
            # assign work for the rest of this run (only an armed run, i.e.
            # nx index repo); the drain recovers the deferred chunks later.
            _trip_taxonomy_breaker()
        unmatched = result.get("unmatched_chashes") if isinstance(result, dict) else None
        if unmatched:
            # Route contract: a chash never actually upserted into
            # `collection` is named here rather than silently dropped. The
            # batch's OTHER chashes still assigned — not a hard failure, but
            # a real gap (topic-scoped search misses these chunks) worth the
            # same loudness the RDR-172 tripwire pattern gives every other
            # taxonomy-assignment gap.
            _record_taxonomy_tripwire(
                collection, unmatched,
                f"assign_from_chashes: {len(unmatched)}/{len(doc_ids)} chashes "
                "unmatched in chunks_<dim> for this collection — never "
                "upserted, or upserted under a different collection",
                kind="unmatched_chashes",
            )
        return

    # NO RAW PATH BELOW THIS POINT. A ~40-line twin stood here: it read
    # ``get_t3()._client`` and called ``CatalogTaxonomy.compute_assignments``
    # twice (same + cross), then persisted via ``t2_index_write``. It was
    # already unreachable on every shipping install — the guard above returns
    # unconditionally whenever T3 is service-backed, which is the default in
    # BOTH local and cloud mode since RDR-152 — and its two entry points
    # (``._client`` on an HttpVectorClient, and CatalogTaxonomy itself) are
    # deleted in nexus-i711w Stage 2 sub-stage C. Reaching this line at all
    # would now mean a non-service T3 handle, which no longer exists.


# nexus-duoak: FLUSH grain, not per-file. The batched indexer fires this once
# per flush so clustering sees a whole batch of embeddings rather than one
# file's worth. This declaration sat at the tail of the raw arm deleted above
# and went with it — a silent demotion to "file" grain that changed dispatch
# frequency without changing any behaviour the deletion was about. Restored,
# and pinned by tests/test_hook_grain.py.
taxonomy_assign_batch_hook.batch_grain = "flush"

# nexus-r0vkh: this hook SERIALIZES against concurrent fires of itself (the
# LockedHookRegistry default; no ``serialize`` attribute is declared here on
# purpose). From nexus-eslkl (2026-08-08) to 2026-09-16 it opted OUT with the
# claim that per-flush chash sets are disjoint, so concurrent fires "never
# contend for the same row". That was true of topic_assignments and false of
# nexus.topics: every assignFromChashes INSERT takes KEY SHARE on the topics
# rows it references (the FK), and the doc_count recount trigger
# (taxonomy-017) UPDATEs those same rows, so N parallel flushes of ONE run
# issue N assign calls that queue on the head's transactionid. Measured live
# on engine-service-v0.1.123: one head ran 782 s, eight callers waited
# 667-780 s each holding a pool connection, and every PG route on the box
# timed out for 11 minutes. Cross-hook interleaving (taxonomy beside the
# manifest hook) stays unlocked, which is what the eslkl narrowing measured
# as the cost; same-hook serialization costs one assign round trip per flush,
# paid sequentially instead of in a convoy (unmeasured for this call: a first
# draft cited plain_search's mean here by mistake). The
# engine bounds its side of the same call (statement_timeout + lock_timeout
# inside the assign transaction) so a cross-PROCESS overlap cannot wedge the
# pool either. Pinned by tests/test_r0vkh_taxonomy_assign_serializes.py.


# _fetch_or_embed lived here. It fetched T3 embeddings for a batch and fell
# back to a local MiniLM encode, and its ONLY caller was the raw taxonomy-assign
# path deleted above (nexus-i711w Stage 2 sub-stage C). The service branch does
# its own re-fetch via ``get_t3().get_embeddings`` with a count-skew guard and
# tripwire (nexus-reskd / nexus-h8rf6.11), so nothing was left to call this —
# one of its own tests asserted it returns None in service mode, i.e. a no-op on
# the only surviving path.


# ── Manifest-write failure surfacing (GH #1371) ──────────────────────────────
#
# manifest_write_batch_hook is best-effort by contract (nexus-zq79): it must
# never propagate a failure to the indexing caller. Before this fix the only
# signal on a persistent failure (a real 4xx, or a connection-class error
# that outlasted the retry in _manifest_write_with_retry) was a single
# structlog WARNING — invisible unless an operator had log capture wired up.
# The reported incident found 17 of 24 audited documents silently missing
# their catalog_document_chunks manifest linkage this way. This collector
# lets `nx index`'s end-of-run summary surface the gap directly, with the
# remediation command (`nx catalog reconcile`).
#
# nexus-wbfpw.29 round 2 (code-review Important): both collectors below
# (and the identity-drop one further down) exist SOLELY to feed
# ``nx index``/``nx dt index``'s end-of-run exit-code check
# (commands/_helpers.py's emit_identity_drop_summary /
# raise_identity_drop_exception) — only those four CLI entry points ever
# call reset_identity_drop_collectors() (which resets both). The MCP
# server is a LONG-LIVED process whose store_put path fires the SAME
# manifest hook on every store and never resets or reads either list, so
# recording into them there was a pure, unbounded-for-process-lifetime
# leak with zero consumer (widened, not introduced, by this bead's own
# exception-routing — the hook's pre-existing internal write-failure
# recording already fed the same lists from store_put). Gate recording
# behind a flag that ONLY an active-CLI-run reset turns on: a CLI
# invocation is a short-lived, one-shot process, so leaving the flag on
# for its remaining lifetime after the first reset is harmless, while the
# MCP server — which never calls reset — never turns it on at all. T2
# ``hook_failures`` (the durable record ``nx taxonomy status``/triage
# reads) is unaffected: it is written unconditionally, by a separate
# function, earlier in the same HookRegistry.fire_batch except block.
#
# Which per-run collectors share the flag (T2 nexus/mcp-infra-collector-gating):
# the two above plus every other LIST a long-lived process can reach:
# ``_COMPLETE_REFUSALS`` (``note_write._stamp_refused`` on the MCP store_put
# path), ``_SUPERSEDED_SWEEP_SKIPS`` (``MetadataMergingCatalog._note``) and
# ``_EPHEMERAL_REGISTRATION_SKIPS`` (indexer-only today; gated so a future
# long-lived caller cannot grow it). Left ungated on purpose, each with its
# reason: the int counters (``_SUPERSEDED_SWEEP_SWEPT_TOTAL``,
# ``_SUPERSEDED_SWEEP_DEFERRED_DISCARDED``, ``_RECONCILED_COLLECTIONS_COUNT``)
# are O(1); ``_MANIFEST_PARTIAL_DOC_SKIP_COUNTS`` and the ``_PENDING_SWEEP_*``
# state are fed only by ``manifest_write_batch_hook``, which
# ``note_write.fire_note_chains`` excludes, so the MCP server never reaches
# them, and the pending-sweep state is live data a later completion fence
# consumes, not a report, so a skipped stash would silently drop a sweep.
_identity_drop_collectors_active = False


def _arm_run_collectors() -> None:
    """Mark this process as running a CLI index run (see the section comment
    above). Every per-run collector whose reset a CLI caller can reach on its
    own arms through here, so a caller resetting only that collector still gets
    it recording. One-way within a process, by design: a CLI invocation is
    short-lived, and the MCP server never resets."""
    global _identity_drop_collectors_active
    _identity_drop_collectors_active = True


_manifest_write_failures_lock = threading.Lock()
_MANIFEST_WRITE_FAILURES: list[str] = []
#: nexus-wbfpw.29 round 6: per-doc_id set of chashes the FAILING write was
#: trying to put in that document's manifest, unioned across calls for the
#: same doc (a document spanning multiple continuation-slice flushes can
#: fail more than once, at different flushes, each carrying a different
#: slice of the whole file's chunks). ``None`` is the sticky UNKNOWN
#: marker: a producer that cannot determine what it was trying to write
#: (the default for any call to :func:`_record_manifest_write_failure`
#: that omits *chashes* — the safe fallback for a call site nobody has
#: updated yet) sets it, and once a doc_id is unknown it STAYS unknown
#: even if a later call for the same doc_id supplies a real set — a
#: verifier can never reconstruct confidence a prior call already threw
#: away. See :func:`get_manifest_write_failure_chashes` and
#: ``commands._helpers.resolve_confirmed_write_failure_doc_ids``, the
#: post-run verification this collector exists to feed: an unknown or
#: empty expected set is NEVER treated as confirmed-repaired, because
#: an empty set is trivially a subset of anything.
_MANIFEST_WRITE_FAILURE_CHASHES: "dict[str, set[str] | None]" = {}


def get_manifest_write_failures() -> list[str]:
    """Return the doc_ids whose manifest write failed this process/run.

    Snapshot copy (safe to iterate without holding the lock).
    """
    with _manifest_write_failures_lock:
        return list(_MANIFEST_WRITE_FAILURES)


def get_manifest_write_failure_chashes() -> "dict[str, frozenset[str] | None]":
    """Return, per failed doc_id, the chash set its failing write was
    trying to put in the manifest — ``None`` means UNKNOWN (see the
    module comment on ``_MANIFEST_WRITE_FAILURE_CHASHES``). Snapshot copy.
    """
    with _manifest_write_failures_lock:
        return {
            doc_id: (None if chashes is None else frozenset(chashes))
            for doc_id, chashes in _MANIFEST_WRITE_FAILURE_CHASHES.items()
        }


def reset_manifest_write_failures() -> None:
    """Clear the collector. CLI callers invoke this at the start of an
    indexing run so the end-of-run summary reflects only that run's
    failures (mirrors ``nexus.retry.reset_retry_stats``). Also arms
    ``_identity_drop_collectors_active`` (nexus-wbfpw.29 round 2) — see
    the section comment above."""
    global _identity_drop_collectors_active
    _identity_drop_collectors_active = True
    with _manifest_write_failures_lock:
        _MANIFEST_WRITE_FAILURES.clear()
        _MANIFEST_WRITE_FAILURE_CHASHES.clear()


def _record_manifest_write_failure(
    doc_id: str, chashes: "Iterable[str] | None" = None,
) -> None:
    """Record *doc_id* as a manifest write failure this run.

    No-op when no active CLI index run has reset the collector
    (nexus-wbfpw.29 round 2 — see the section comment above): this is
    what keeps a long-lived MCP server process's store_put path from
    growing this list forever with no reader. Deduplicates by doc_id,
    stable insertion order (nexus-wbfpw.29 round 2, Important): a
    document that fails across multiple continuation-slice flushes
    previously appended once per flush, so both the count and the
    printed id list repeated the same doc_id — cosmetically wrong and
    proportionally weakened "names the documents to re-index".

    *chashes* (nexus-wbfpw.29 round 6): the chashes THIS failing write
    was trying to put in *doc_id*'s manifest, unfiltered, when the caller
    has the batch rows in hand. ``None`` (the default), or any blank
    entry, records the doc as UNKNOWN-expectation — see ``_MANIFEST_WRITE_FAILURE_CHASHES``'s
    module comment for why this is sticky and why unknown/empty never
    confirms.
    """
    if not _identity_drop_collectors_active:
        return
    with _manifest_write_failures_lock:
        if doc_id not in _MANIFEST_WRITE_FAILURES:
            _MANIFEST_WRITE_FAILURES.append(doc_id)
        existing = _MANIFEST_WRITE_FAILURE_CHASHES.get(doc_id, set())
        incoming = None if chashes is None else list(chashes)
        # A row with no chash means this write's expectation is only
        # partly known; a partial expectation could confirm a partial
        # repair, so the doc becomes UNKNOWN (never confirmed).
        if existing is None or incoming is None or not all(incoming):
            _MANIFEST_WRITE_FAILURE_CHASHES[doc_id] = None
        else:
            existing |= set(incoming)
            _MANIFEST_WRITE_FAILURE_CHASHES[doc_id] = existing


# nexus-gup3b: a multi-batch document's every flush AFTER the first lacks
# position 0 (ChunkBatcher's flush grain is ~16 chunks) and is routed to the
# per-doc append path below by design — normal for any document spanning
# more than one flush, not a defect. Before this collector, every such flush
# fired an unconditional WARNING ("manifest_write_many_partial_doc_skipped"):
# a live re-index of one large document logged it 23 times, once per flush,
# drowning genuine warnings in noise. This tracks, per doc_id, how many
# continuation-slice flushes have been SEEN this process/run so the emitter
# in ``_manifest_write_loop`` can log INFO once per document (the first
# flush) and DEBUG for every later flush of the SAME document — the count
# stays visible via ``get_manifest_partial_doc_skip_counts()`` and the DEBUG
# event's per-doc counts, it just stops being a WARNING per batch.
_manifest_partial_doc_skips_lock = threading.Lock()
_MANIFEST_PARTIAL_DOC_SKIP_COUNTS: dict[str, int] = {}


def get_manifest_partial_doc_skip_counts() -> dict[str, int]:
    """doc_id -> number of continuation-slice flush batches seen this
    process/run. Snapshot copy."""
    with _manifest_partial_doc_skips_lock:
        return dict(_MANIFEST_PARTIAL_DOC_SKIP_COUNTS)


def reset_manifest_partial_doc_skips() -> None:
    """Clear the collector. CLI callers invoke this at the start of an
    indexing run (mirrors ``reset_manifest_write_failures``) so a document
    re-indexed in a LATER run gets its own fresh first-flush INFO line
    instead of inheriting a prior run's dedup state for the life of the
    long-lived MCP server process."""
    with _manifest_partial_doc_skips_lock:
        _MANIFEST_PARTIAL_DOC_SKIP_COUNTS.clear()


def _record_manifest_partial_doc_skip(doc_id: str) -> int:
    """Increment and return the running per-doc continuation-flush count."""
    with _manifest_partial_doc_skips_lock:
        n = _MANIFEST_PARTIAL_DOC_SKIP_COUNTS.get(doc_id, 0) + 1
        _MANIFEST_PARTIAL_DOC_SKIP_COUNTS[doc_id] = n
        return n


# GH #1397 / nexus-94fxl: batches the manifest hook DROPPED because no chunk in
# the batch carried a document identity (no catalog_doc_id from the caller, no
# legacy meta doc_id). Distinct from _MANIFEST_WRITE_FAILURES (a write that was
# ATTEMPTED and failed): these batches never reach the write at all, so a clean
# "0 failed" end-of-run summary said nothing about them — the documents' catalog
# rows stayed at chunk_count=0 and were invisible to catalog-aware search.
_manifest_identity_drops_lock = threading.Lock()
_MANIFEST_IDENTITY_DROPS: list[dict] = []
# nexus-z0o2p.20: {file path: cause} for every drop that named its file, so a
# caller can ask "was THIS file dropped?" in O(1) (the CLI progress counter)
# and a run can find the files dropped AFTER its up-front refusal pass (the
# oversize backstop, the flush) without re-walking the list per file.
_IDENTITY_DROPPED_FILES: dict[str, str] = {}


def get_manifest_identity_drops() -> list[dict]:
    """Batches dropped for missing doc identity this process/run.

    Each entry: ``{"collection": str, "batch_size": int}``, plus ``"written": False``
    when the chunks were refused before any write (RDR-223,
    :func:`_record_manifest_identity_drop`'s ``written``) and ``"files"`` when the
    drop names its files. Snapshot copy.
    """
    with _manifest_identity_drops_lock:
        return [dict(d) for d in _MANIFEST_IDENTITY_DROPS]


def get_identity_dropped_files() -> dict[str, str]:
    """``{file path: cause}`` for every drop this process/run that named its file
    (nexus-z0o2p.20). Snapshot copy; empty when no CLI run armed the collector."""
    with _manifest_identity_drops_lock:
        return dict(_IDENTITY_DROPPED_FILES)


def is_identity_dropped_file(path: object) -> bool:
    """Was *path* named by an identity drop this run? O(1)."""
    with _manifest_identity_drops_lock:
        return str(path) in _IDENTITY_DROPPED_FILES


def reset_manifest_identity_drops() -> None:
    """Clear the collector (CLI callers reset at the start of an indexing run,
    mirroring ``reset_manifest_write_failures``). Also arms
    ``_identity_drop_collectors_active`` (nexus-wbfpw.29 round 2) — see the
    section comment above ``_manifest_write_failures_lock``."""
    global _identity_drop_collectors_active
    _identity_drop_collectors_active = True
    with _manifest_identity_drops_lock:
        _MANIFEST_IDENTITY_DROPS.clear()
        _IDENTITY_DROPPED_FILES.clear()


def _record_manifest_identity_drop(
    collection: str, batch_size: int, *, written: bool = True,
    files: "list[dict] | None" = None,
) -> None:
    """No-op when no active CLI index run has reset the collector
    (nexus-wbfpw.29 round 2) — see the section comment above
    ``_manifest_write_failures_lock``.

    *written* (RDR-223, nexus-z0o2p.13): ``True`` (the default) is the original
    meaning, chunks stored with no manifest rows. ``False`` is a document refused
    BEFORE any write because it has no catalog document to own its chunks
    (``doc_indexer._index_document``); the entry then carries ``"written": False``
    so the summary can say nothing was stored instead of pointing at a reconcile
    that has nothing to repair.

    *files* (nexus-z0o2p.20, RDR-223 P2.10): ``[{"file", "chunks", "cause"}, ...]``
    naming the files behind the drop, so the run summary can say which ones and
    why (``nx index repo`` refuses a file with no catalog document before
    chunking it, and again at the flush). Absent for callers that have no file
    to name."""
    if not _identity_drop_collectors_active:
        return
    entry: dict = {"collection": collection, "batch_size": batch_size}
    if not written:
        entry["written"] = False
    if files:
        entry["files"] = [dict(f) for f in files]
    with _manifest_identity_drops_lock:
        _MANIFEST_IDENTITY_DROPS.append(entry)
        for f in files or ():
            _IDENTITY_DROPPED_FILES[str(f["file"])] = str(f.get("cause", "unexplained"))


# nexus-5xn3k.4 (RUNFENCE): docs whose manifest rows were written correctly but
# whose completion stamp was REFUSED by the engine's fail-closed verify
# (missing > 0 or referenced != chunk_count). Distinct from both collectors
# above: the write SUCCEEDED (over-work-never-under-work holds — no data lost),
# but the document is not actually whole in T3, index_state stays 'indexing',
# and the run MUST NOT report it as fully indexed. Silently discarding these
# while reporting the batch successful reproduces, one layer up, the exact
# "Indexed N record(s)" silent-success shape the fence exists to close.
_complete_refusals_lock = threading.Lock()
_COMPLETE_REFUSALS: list[str] = []


def get_complete_refusals() -> list[str]:
    """doc_ids whose fail-closed completion stamp was refused this
    process/run. Snapshot copy."""
    with _complete_refusals_lock:
        return list(_COMPLETE_REFUSALS)


def reset_complete_refusals() -> None:
    """Clear the collector (CLI callers reset at the start of an indexing
    run, mirroring ``reset_manifest_write_failures``). Also arms
    ``_identity_drop_collectors_active``: recording is a no-op until a CLI
    run has reset (see :func:`_arm_run_collectors`)."""
    _arm_run_collectors()
    with _complete_refusals_lock:
        _COMPLETE_REFUSALS.clear()


# nexus-u8n4r: files whose REGISTERED path (owner repo_root + relative
# path, or the stored absolute file_path) sits under an agent worktree or
# a system temp dir, and were refused registration rather than silently
# polluting the primary owner's collections (the 4,002-doc rdr__1-1
# orphan class, 2026-08-03 production cleanup). A structlog WARNING
# already fires per file at each guard call site
# (``ephemeral_path_registration_skipped``); this collector backs the
# end-of-run CLI summary, mirroring ``_MANIFEST_WRITE_FAILURES``.
_ephemeral_registration_skips_lock = threading.Lock()
_EPHEMERAL_REGISTRATION_SKIPS: list[dict] = []


def get_ephemeral_registration_skips() -> list[dict]:
    """Paths refused registration this process/run under the nexus-u8n4r
    worktree/tempdir guard. Each entry: ``{"path": str, "owner": str,
    "reason": str}`` — ``reason`` is one of ``"worktree_or_tempdir"``
    (structurally under a worktree/tempdir marker) or
    ``"worktree_unique_no_main_mirror"`` (worktree-invoked indexing of a
    file with no mirror in the main repo — an uncommitted draft that
    didn't make it into the index). Snapshot copy."""
    with _ephemeral_registration_skips_lock:
        return [dict(d) for d in _EPHEMERAL_REGISTRATION_SKIPS]


def reset_ephemeral_registration_skips() -> None:
    """Clear the collector (CLI callers reset at the start of an indexing
    run, mirroring ``reset_manifest_write_failures``). Also arms
    ``_identity_drop_collectors_active`` (see :func:`_arm_run_collectors`)."""
    _arm_run_collectors()
    with _ephemeral_registration_skips_lock:
        _EPHEMERAL_REGISTRATION_SKIPS.clear()


def _record_ephemeral_registration_skip(path: str, owner: str, reason: str = "") -> None:
    if not _identity_drop_collectors_active:
        return
    with _ephemeral_registration_skips_lock:
        _EPHEMERAL_REGISTRATION_SKIPS.append(
            {"path": path, "owner": owner, "reason": reason}
        )


def _record_complete_refusal(doc_id: str) -> None:
    # No-op until a CLI run has reset the collectors (nexus-wbfpw.29 round 2
    # pattern, see the section comment above ``_identity_drop_collectors_active``):
    # the MCP store_put path reaches this through ``note_write._stamp_refused``
    # and never reads the list, so recording there only grows it for the life
    # of the process.
    # Idempotent per doc_id: a duplicated engine response row (or the
    # count-mismatch conservative branch overlapping the listed refusals)
    # must not double-count once .6 wires a count-based consumer.
    if not _identity_drop_collectors_active:
        return
    with _complete_refusals_lock:
        if doc_id not in _COMPLETE_REFUSALS:
            _COMPLETE_REFUSALS.append(doc_id)


# nexus-39upx hazard 4 (honest output): the in-band superseded-vector sweep
# (_sweep_superseded_vectors below) previously reported ONLY via structlog —
# invisible without log capture wired up, the exact "every catalog-level
# check reports clean" shape this bead exists to close one layer up. Mirrors
# _MANIFEST_WRITE_FAILURES / _COMPLETE_REFUSALS: a per-process collector the
# CLI summary layer (commands/_helpers.py) reads and resets around a run.
_superseded_sweep_stats_lock = threading.Lock()
_SUPERSEDED_SWEEP_SWEPT_TOTAL = 0
_SUPERSEDED_SWEEP_SKIPS: list[dict] = []
# nexus-4pj54: deferred-sweep entries a failed or fenced run threw away
# (``discard_deferred_superseded_vectors``). Their superseded rows stay in
# T3 until the engine's reapable predicate takes them (30 days after they lost
# their last owner), which ``nx t3 gc`` then moves into quarantine.
_SUPERSEDED_SWEEP_DEFERRED_DISCARDED = 0


def get_superseded_sweep_stats() -> dict:
    """Superseded-vector sweep outcomes this process/run.

    ``{"swept": int, "skipped": [{"doc_id": str, "collection": str,
    "reason": str}, ...], "deferred_discarded": int,
    "deferred_pending": int, "deferred_pending_doc_ids": [str, ...]}``.
    ``swept`` is the total count of T3 rows actually deleted; ``skipped``
    names every run where the sweep could not complete — never silent. A
    row it left that no other document owns is out of search and the get/list
    reads (no live owner, RDR-192) but readable by chash until the engine
    reaper collects it.
    ``deferred_discarded`` counts documents whose deferred sweep
    (nexus-4pj54) was dropped because their run failed or was fenced;
    ``deferred_pending`` counts documents stashed since the last reset
    that still hold deferred candidates (a run in flight, one that died
    without reaching either fence call, or one whose completion-stamp
    write failed in transport), and ``deferred_pending_doc_ids`` names
    them. An entry held from before the last reset is not counted: it
    belongs to an earlier run or file. Both name documents whose
    superseded rows may remain in T3. Snapshot copy.
    """
    with _pending_sweep_lock:
        pending_ids = sorted(
            d for d in _PENDING_SWEEP_CANDIDATES
            if d in _PENDING_SWEEP_STASHED_SINCE_RESET
        )
    with _superseded_sweep_stats_lock:
        return {
            "swept": _SUPERSEDED_SWEEP_SWEPT_TOTAL,
            "skipped": [dict(d) for d in _SUPERSEDED_SWEEP_SKIPS],
            "deferred_discarded": _SUPERSEDED_SWEEP_DEFERRED_DISCARDED,
            "deferred_pending": len(pending_ids),
            "deferred_pending_doc_ids": pending_ids,
        }


def reset_superseded_sweep_stats() -> None:
    """Clear the collector (CLI callers reset at the start of an indexing
    run, mirroring ``reset_manifest_write_failures``). Also arms
    ``_identity_drop_collectors_active`` (see :func:`_arm_run_collectors`).
    Does not touch the
    pending deferred-sweep entries themselves: those are live state, not
    counters. It only forgets which of them this run stashed, so the next
    run's pending stat does not inherit them."""
    global _SUPERSEDED_SWEEP_SWEPT_TOTAL, _SUPERSEDED_SWEEP_DEFERRED_DISCARDED
    _arm_run_collectors()
    with _pending_sweep_lock:
        _PENDING_SWEEP_STASHED_SINCE_RESET.clear()
    with _superseded_sweep_stats_lock:
        _SUPERSEDED_SWEEP_SWEPT_TOTAL = 0
        _SUPERSEDED_SWEEP_SKIPS.clear()
        _SUPERSEDED_SWEEP_DEFERRED_DISCARDED = 0


def _record_superseded_swept(count: int) -> None:
    global _SUPERSEDED_SWEEP_SWEPT_TOTAL
    if count <= 0:
        return
    with _superseded_sweep_stats_lock:
        _SUPERSEDED_SWEEP_SWEPT_TOTAL += count


def _record_superseded_sweep_skip(doc_id: str, collection: str | None, reason: str) -> None:
    # No-op until a CLI run has reset the collectors: MetadataMergingCatalog
    # (the MCP store path) records here and nothing in that process reads the
    # list. The two int counters beside it stay unconditional: O(1) memory,
    # no growth to bound.
    if not _identity_drop_collectors_active:
        return
    with _superseded_sweep_stats_lock:
        _SUPERSEDED_SWEEP_SKIPS.append(
            {"doc_id": doc_id, "collection": collection or "", "reason": reason}
        )


# nexus-2t63u round 2 (substantive-critic observation 4): a per-process
# collector for ``doc_indexer._register_or_lookup_doc_id``'s
# ``physical_collection`` reconciliation, mirroring the
# ``_SUPERSEDED_SWEEP_SWEPT_TOTAL`` shape exactly (single int, not a list —
# a reconciliation is a single per-document event, no per-item detail worth
# retaining beyond the WARNING log line already emitted at the reconcile
# site). A ``--dir`` batch that mass-retargets --collection by accident
# should surface that count in the run's own summary line, not require the
# operator to scroll back through WARNING-level structlog output to notice.
_reconciled_collections_lock = threading.Lock()
_RECONCILED_COLLECTIONS_COUNT = 0


def get_reconciled_collections_count() -> int:
    """Count of ``physical_collection`` reconciliations this process/run."""
    with _reconciled_collections_lock:
        return _RECONCILED_COLLECTIONS_COUNT


def reset_reconciled_collections_count() -> None:
    """Clear the collector (CLI callers reset at the start of an indexing
    run, mirroring ``reset_superseded_sweep_stats``)."""
    global _RECONCILED_COLLECTIONS_COUNT
    with _reconciled_collections_lock:
        _RECONCILED_COLLECTIONS_COUNT = 0


def _record_physical_collection_reconciled() -> None:
    global _RECONCILED_COLLECTIONS_COUNT
    with _reconciled_collections_lock:
        _RECONCILED_COLLECTIONS_COUNT += 1


def manifest_write_batch_hook(
    doc_ids: list[str],
    collection: str,
    contents: list[str],
    embeddings: list[list[float]] | None,
    metadatas: list[dict] | None,
    *,
    catalog_doc_id: str = "",
    manifest_complete: dict[str, str] | None = None,
    positions: list[dict] | None = None,
) -> None:
    """Registered batch hook (nexus-572g OBS-3): UPSERT document_chunks
    manifest rows after every T3 upsert so the catalog manifest stays
    current without manual backfill.

    Calls ``Catalog.append_manifest_chunks`` (UPSERT keyed on
    ``(doc_id, position)``) once per batch. Multi-batch indexing paths
    (streaming PDF pipeline, doc_indexer incremental loop, anything
    that splits a document across multiple ``HookRegistry.fire_batch``
    calls for the same ``catalog_doc_id``) accumulate the manifest
    correctly across batches because UPSERT on the primary key does not
    DELETE prior rows. Re-indexing with fewer chunks than before may
    leave orphan rows at higher positions; the per-document hook
    (fired once at the tail of every indexing call) is responsible for
    final cleanup and can call ``write_manifest`` to replace.
    Best-effort: any failure is logged (a position list that does not line up
    with the rows at warning, and counted as an identity drop; the rest at debug
    level) and never propagates to the caller.

    Reads ``metadatas`` for the chash (``chunk_text_hash``) and *positions* for
    the labels and spans (``line_start``, ``line_end``, ``chunk_start_char``,
    ``chunk_end_char``, ``page_number``, ``section_title``, ``section_type``,
    and ``chunk_index`` when the caller assigned one); ignores ``contents`` and
    ``embeddings``.

    *positions* (RDR-236 Phase 4 Step 0, nexus-6pfgb.65) is the chunkers' own
    position dicts, index-aligned with *metadatas*. A caller that hands none gets
    them read off the metadata rows (``aligned_positions``): a caller whose rows
    are stored rows, or one outside the indexers. A row written since RDR-236
    Phase 4 Step 1 carries no position key, so such a caller sends its
    documents' manifest rows with no label keys (see ``_manifest_chunk_rows``).

    *catalog_doc_id* (RDR-108 Phase 3) — the catalog ``Document.tumbler``
    string for the batch's document. Phase 3 retired ``doc_id`` from
    chunk metadata; the hook now reads it from the outer call context.
    For pre-Phase-3 chunks (still re-fired during legacy reindexes) the
    field may also appear in ``meta.doc_id`` — that legacy fallback path
    preserves correctness during the transition.
    ``int(m.get("chunk_index", i))`` similarly bridges legacy chunks
    (which carry chunk_index in metadata) and Phase 3 chunks (which use
    enumeration index within the batch). The per-batch enumeration is
    safe under multi-batch streaming because callers passing a
    ``chunk_index`` in chunk metadata get global positions; Phase-3
    streaming chunks fall back to local positions which are still
    monotone within a batch — Phase 4 retargeting will pass per-call
    chunk_positions explicitly.

    *manifest_complete* (``{doc_id: content_hash}``) is the producer's claim
    that this batch carries the WHOLE document for that doc_id, not a
    prefix of it. Besides feeding the completion stamp, the claim decides
    what happens to the T3 rows a manifest REPLACE drops (nexus-4pj54):
    with the claim they are swept immediately; without it the sweep is
    deferred to the document's completion fence
    (``doc_indexer._fence_complete``) and runs against the final manifest.
    Never set it for a partial batch, such as the first batch of a
    streaming or incremental upload: that batch carries position 0, and the
    claim would sweep rows a later batch in the same run re-appends.
    """
    if not metadatas:
        return
    from collections import defaultdict  # noqa: PLC0415 — stdlib collections deferred to function scope

    from nexus.metadata_schema import aligned_positions  # noqa: PLC0415 — circular-dep avoidance (nexus.metadata_schema)

    try:
        positions = aligned_positions(metadatas, positions)
    except ValueError:  # the documented contract: the hook never propagates
        # A caller handed a position list that is not index-aligned with its rows. The chunks are in T3
        # and no manifest row can be built for them: the same outcome, and the same run-summary entry,
        # as a batch with no document identity.
        import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
        _record_manifest_identity_drop(collection, len(metadatas))
        structlog.get_logger().warning(
            "manifest_write_hook_positions_misaligned",
            collection=collection, batch_size=len(metadatas), positions=len(positions or []),
            exc_info=True,
        )
        return
    by_doc: dict[str, list[tuple[int, dict, dict]]] = defaultdict(list)
    for i, meta in enumerate(metadatas):
        doc_id = catalog_doc_id or meta.get("doc_id", "")
        if doc_id:
            by_doc[doc_id].append((i, meta, positions[i]))
    if not by_doc:
        # GH #1397 / nexus-94fxl: this was a zero-log return — chunks landed
        # in T3 but the manifest was never written, leaving the document's
        # catalog row at chunk_count=0 and invisible to catalog-aware search,
        # with the end-of-run summary reporting a clean "0 failed". Record it
        # for the run summary and log loud.
        import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
        _record_manifest_identity_drop(collection, len(metadatas))
        structlog.get_logger().warning(
            "manifest_hook_batch_missing_doc_identity",
            collection=collection,
            batch_size=len(metadatas),
        )
        return
    # RDR-146 P1.2: gate on the read handle (None when the catalog is
    # uninitialised — the old skip), then route the manifest WRITES through
    # the write-only daemon proxy. The read-guard handle is closed
    # immediately: get_catalog() now opens a fresh read-only SQLite
    # connection (a WAL read lock) on every call, and this hook fires per
    # T3 batch in the long-lived MCP server — leaking them would accumulate
    # read locks and contribute to the very write starvation this RDR closes.
    try:
        _gate = get_catalog()
    except Exception:  # noqa: BLE001 — no-catalog path best-effort; must not propagate
        # nexus-wbfpw.29 round 2 (critic Critical): this used to be a
        # zero-signal return — by_doc's document identity WAS resolved
        # (we are past the identity-drop return above), but the catalog
        # is unreachable, so every one of these documents' manifests will
        # NOT be written this batch. Previously debug-logged only, so a
        # catalog outage during `nx index repo` voided manifest writes
        # for the whole run while it still reported "Done." and exited 0.
        # Record every doc in by_doc as a write failure so nx index's
        # existing exit-code check (nexus-7lw6a) catches this too.
        import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
        structlog.get_logger().warning("manifest_write_hook_no_catalog", collection=collection, exc_info=True)
        for _doc_id in sorted(by_doc):
            _record_manifest_write_failure(
                _doc_id,
                [m.get("chunk_text_hash", "") for _, m, _p in by_doc[_doc_id]],
            )
        return
    if _gate is None:
        # nexus-wbfpw.29 round 2 (critic Critical): same silent-loss shape
        # as the exception path directly above — the catalog is configured
        # but not yet initialised, so the manifest write below cannot
        # happen for ANY of by_doc's documents this batch.
        import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
        structlog.get_logger().warning(
            "manifest_write_hook_catalog_uninitialised", collection=collection,
        )
        for _doc_id in sorted(by_doc):
            _record_manifest_write_failure(
                _doc_id,
                [m.get("chunk_text_hash", "") for _, m, _p in by_doc[_doc_id]],
            )
        return
    # (The local-mode read-handle cleanup that lived here — a lint-dodging
    # ``getattr(_gate, "_db", None)`` — died with the local catalog,
    # nexus-i711w: the reader is always an HttpCatalogClient now.)
    # RDR-146 P1.2: this hook fires per T3 batch in the long-lived MCP
    # server — close the writer in finally so socket / SQLite handles do
    # not accumulate across a session.
    cat = get_catalog_writer()
    try:
        # nexus-kgos1: `_gate` is the READER, already resolved above. The sweep's
        # two reads must use it — `cat` is write-only and raises on both.
        _manifest_write_loop(cat, by_doc, collection, reader=_gate,
                             manifest_complete=manifest_complete)
    finally:
        # Production get_catalog_writer() returns a CatalogWriter (has close);
        # tests may patch it to a raw Catalog (no close). Guard so the hot
        # path closes the proxy without assuming the type.
        _close = getattr(cat, "close", None)
        if callable(_close):
            _close()


_LABEL_KEYS: tuple[str, ...] = ("section_title", "section_type", "page_number")


def _manifest_chunk_rows(indexed) -> list[dict]:
    """Manifest rows from ``(index, chunk_metadata, positions)`` triples.

    *chunk_metadata* is the chunk row (it supplies the chash); *positions* is the chunker's own position
    dict (the POSITION fields, plus ``chunk_index`` when the caller assigned one). The labels and spans
    are read from *positions* only, never from the chunk row. A caller whose chunk metadata IS a stored
    row builds its triples with :func:`nexus.metadata_schema.positions_of_row`.

    A position dict that carries no label key at all (a stored row written since RDR-236 Phase 4 Step 1,
    which holds no position keys) yields a row with NO label keys, so the engine leaves it legacy
    (``labels_written`` false) and a reader falls back; it must never be sent as an authoritative empty
    label, which would overwrite the document's real one with ``""``.
    """
    from nexus.catalog.types import manifest_span  # noqa: PLC0415 — deferred to avoid circular import (catalog)

    rows: list[dict] = []
    for i, m, p in indexed:
        row = {
            "chash": m.get("chunk_text_hash", ""),
            "position": int(p.get("chunk_index", i)),
            "chunk_index": p.get("chunk_index"),
            # nexus-qe78r: a real 0 (the first chunk's char start) travels as 0; only a span the
            # producer did not record (the factory's 0 default) goes as null. See manifest_span.
            **manifest_span(
                p.get("line_start"), p.get("line_end"),
                p.get("chunk_start_char"), p.get("chunk_end_char"),
            ),
        }
        if any(k in p for k in _LABEL_KEYS):
            # nexus-tko2w (RDR-108): position-derived labels belong to the (doc, position)
            # manifest row, not to the shared T3 chunk row. The three keys are sent TOGETHER:
            # their presence is what marks the row's labels as this document's own answer
            # (the engine's labels_written), and a chunk with no heading sends "" ("none
            # here"), which readers then take as authoritative instead of falling back to the
            # chunk row's (another document's) label. A client that predates the columns sends
            # no key and its rows stay legacy. Page 0 is the chunkers' "not paged" default and
            # travels as null.
            row["section_title"] = p.get("section_title") or ""
            row["section_type"] = p.get("section_type") or ""
            row["page_number"] = p.get("page_number") or None
        rows.append(row)
    return rows


def _apply_combined_write_response(
    res: dict, complete_map: dict[str, str], collection: str | None,
    chash_by_doc: "dict[str, list[str]] | None" = None,
) -> list[str]:
    """Record accounting from a nexus-kl2z6/nexus-wxjr6 combined write's
    response: failed docs, completion refusals, and — the flush-grain
    path's whole reason for existing — the ENGINE's own sweep accounting.

    *chash_by_doc* (nexus-wbfpw.29 round 6): the caller's own doc_id ->
    chash-set map for the batch it submitted (``full_docs`` at the one
    real call site, ``indexer.py``'s flush closure) — threaded into
    :func:`_record_manifest_write_failure` for every doc_id this response
    reports failed, so the post-run verification step can confirm exactly
    what this write was trying to put in the manifest. ``None`` (the
    default) records every failure as UNKNOWN-expectation.

    Deliberately NOT a reuse of :func:`_manifest_write_loop`'s write_many
    branch parsing: that block ALSO computes a local before/after chash
    diff and calls :func:`_sweep_superseded_vectors_many` — the client-side
    sweep this function's caller (the ChunkBatcher combined-write flush
    path) no longer needs, because the combined write's atomicity means
    the engine already did the sweep INSIDE the same per-doc transaction
    that wrote the manifest (design memo T2 design-kl2z6-combined-write
    §3: "This closes kl2z6 for the flush-grain indexing path by
    construction"). Building a fresh, smaller function here — rather than
    threading a flag through the 200-line existing branch — keeps that
    well-tested branch (still load-bearing for every OTHER
    ``manifest_write_batch_hook`` caller, see the module docstring update
    below) completely untouched.

    Sweep accounting (nexus-39upx: skips are never silent) —
    ``res["swept"]`` -> :func:`_record_superseded_swept`; each
    ``res["sweep_detail"]`` entry with ``errored`` true ->
    :func:`_record_superseded_sweep_skip` with the engine's closed
    ``reason`` vocabulary (``gate_timeout`` / ``statement_timeout`` /
    ``before_read_failed`` / ``sweep_failed`` — CatalogRepository.java's
    ``classifySweepFailureReason``). A missing ``reason`` on an errored
    entry (a shape a well-behaved engine never sends, but ``.get`` never
    KeyErrors) is recorded as ``sweep_failed`` rather than silently
    dropped, matching the closed vocabulary's catch-all bucket.

    Returns the list of failed doc_ids so the caller can log/record them
    the same way the write_many branch's own failure handling does.
    """
    import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)

    failed = list(res.get("failed_doc_ids") or [])
    for doc_id in failed:
        _record_manifest_write_failure(doc_id, (chash_by_doc or {}).get(doc_id))
    refused = res.get("complete_refused") or []
    refused_count = int(res.get("complete_refused_count") or 0)
    if refused_count != len(refused):
        structlog.get_logger().warning(
            "complete_refused_count_mismatch",
            count_field=refused_count,
            list_len=len(refused),
            path="write_many_combined",
            note="refusal list truncated or shape drift — treating "
                 "every claimed doc as unstamped",
        )
        # Conservative direction (over-work, never under-report — same as
        # _manifest_write_loop's identical mismatch handling): a stamp we
        # cannot CONFIRM is a stamp we do not claim.
        listed = {str(r.get("doc_id", "")) for r in refused}
        for cid in complete_map:
            if cid not in listed:
                _record_complete_refusal(cid)
    for r in refused:
        rid = str(r.get("doc_id", ""))
        structlog.get_logger().warning(
            "write_manifest_many_complete_refused",
            doc_id=rid,
            path="write_many_combined",
            referenced=r.get("referenced"),
            missing=r.get("missing"),
            chunk_count=r.get("chunk_count"),
        )
        if rid:
            _record_complete_refusal(rid)
    _record_superseded_swept(int(res.get("swept") or 0))
    for outcome in res.get("sweep_detail") or []:
        if not isinstance(outcome, dict) or not outcome.get("errored"):
            continue
        _record_superseded_sweep_skip(
            str(outcome.get("doc_id", "")), collection,
            str(outcome.get("reason") or "sweep_failed"),
        )
    return failed


# nexus-4pj54: a REPLACE whose batch is not PROVABLY the whole document
# (a multi-batch upload's first batch legitimately carries position 0 --
# the position-0 gate above -- without being complete. The two PDF producers
# that used to land here, doc_indexer.py's ``_index_pdf_incremental`` and
# pipeline_stages.py's ``uploader_loop``, now write through the multi-batch
# writer (RDR-223, nexus-z0o2p.11/.15), which sweeps after its last request
# and never reaches this hook; the reasoning stands for any producer that
# still does) must not sweep its dropped chashes immediately --
# they may be rows a LATER batch in the same run is about to re-append.
# Measured (T2 nexus/swept-count-streaming-reindex-2026-09-25): a 66-chunk
# PDF re-index reported "swept 64" against 2 truly superseded chashes; 62
# live chunks were deleted from T3 and re-uploaded by later batches.
#
# Candidates are held here, keyed on doc_id, instead of swept on the spot;
# ``sweep_deferred_superseded_vectors`` (called from
# ``doc_indexer._fence_complete`` on a SUCCESSFUL completion stamp only)
# pops the entry and sweeps it against the FINAL manifest. A run that fails,
# whose stamp is refused, or that is fenced (``doc_indexer._fence_fail``,
# ``_fence_complete``'s IndexRunVerifyRefused branch, pipeline_stages.py's
# PipelineRunFenced abort) DISCARDS its entry via
# ``discard_deferred_superseded_vectors`` -- never sweeps it. Process-lifetime
# only, by design: an interrupted run loses its pending entry rather than
# risking deletion of a row a later batch was about to re-append -- no sweep
# beats a wrong sweep. Superseded rows left unswept this way stay in T3
# until an operator runs ``nx t3 gc`` (manual) or the engine's hourly reaper
# (RDR-192 Step 9, nexus-2x9xa) quarantines them 30 days after they lose
# their owner.
#
# Concurrent runs on one doc_id in one process share this entry (keyed on
# doc_id alone, no run epoch). Epoch fencing does NOT cover it: the fence
# guards pipeline-row writes, and the uploader stashes (via fire_batch)
# BEFORE its epoch-fenced mark_uploaded, so a superseded run can stash one
# more batch and then, on discovering the fence, discard the MERGED entry,
# the newer owner's candidates included. The newer owner's completion then
# finds nothing to sweep. Accepted residual, safe direction only: rows are
# left for the reapable predicate and ``nx t3 gc``, never wrongly deleted.
_pending_sweep_lock = threading.Lock()
_PENDING_SWEEP_CANDIDATES: dict[str, tuple[str, set[str]]] = {}
# doc_ids stashed since the last ``reset_superseded_sweep_stats``. The
# pending stat reports only these, so an entry a much earlier file left held
# (a transport failure on its completion stamp) is not re-reported against
# every later file of a ``--dir`` batch. Guarded by ``_pending_sweep_lock``.
_PENDING_SWEEP_STASHED_SINCE_RESET: set[str] = set()


def _stash_pending_sweep(doc_id: str, collection: str, dropped: set[str]) -> None:
    """Hold *dropped* chashes for *doc_id* instead of sweeping now. Merges
    with any candidates already held for this doc_id (a run should only
    ever REPLACE a document's manifest once — at its first, position-0-
    bearing batch — but merging keeps this safe if that ever changes)."""
    if not dropped:
        return
    with _pending_sweep_lock:
        _, prev = _PENDING_SWEEP_CANDIDATES.get(doc_id, (collection, set()))
        _PENDING_SWEEP_CANDIDATES[doc_id] = (collection, prev | dropped)
        _PENDING_SWEEP_STASHED_SINCE_RESET.add(doc_id)


def sweep_deferred_superseded_vectors(doc_id: str) -> None:
    """Sweep candidates :func:`_stash_pending_sweep` held for *doc_id*,
    against the FINAL manifest, now that the document's index run is
    confirmed complete (nexus-4pj54).

    Called from ``doc_indexer._fence_complete`` immediately after a
    SUCCESSFUL completion stamp — never on ``IndexRunVerifyRefused`` or a
    transport failure, since the manifest is not confirmed complete there.
    A refusal discards the entry (:func:`discard_deferred_superseded_vectors`);
    a transport failure leaves it held and counted in ``deferred_pending``.
    No-op when nothing is
    pending for *doc_id*: the common case (a file-atomic single-batch
    write) sweeps immediately in ``_manifest_write_loop`` and never
    stashes anything here, so this call costs one dict lookup.
    """
    with _pending_sweep_lock:
        entry = _PENDING_SWEEP_CANDIDATES.pop(doc_id, None)
    if entry is None:
        return
    collection, candidates = entry
    if not candidates or not collection:
        return
    try:
        reader = get_catalog()
    except Exception as exc:  # noqa: BLE001 — advisory: this is called from _fence_complete's success tail and must never raise there
        import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
        structlog.get_logger().warning(
            "superseded_sweep_deferred_no_catalog", doc_id=doc_id, collection=collection,
            error=str(exc),
        )
        _record_superseded_sweep_skip(doc_id, collection, "no_catalog")
        return
    if reader is None:
        import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
        structlog.get_logger().warning(
            "superseded_sweep_deferred_no_catalog", doc_id=doc_id, collection=collection,
        )
        _record_superseded_sweep_skip(doc_id, collection, "no_catalog")
        return
    try:
        try:
            final_chashes = {h for h in (reader.get_chunk_chashes(doc_id) or []) if h}
        except Exception as exc:  # noqa: BLE001 — no sweep beats a wrong sweep
            import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
            structlog.get_logger().warning(
                "superseded_sweep_deferred_final_read_failed",
                doc_id=doc_id, collection=collection, error=str(exc))
            _record_superseded_sweep_skip(doc_id, collection, "before_read_failed")
            return
        from nexus.indexer_utils import CollectionDocumentsCache, live_note_chashes  # noqa: PLC0415 — deferred: avoids a module-load-time cross-import

        _cache = CollectionDocumentsCache(reader, collection)
        _sweep_superseded_vectors(
            None, doc_id, candidates, [{"chash": h} for h in final_chashes], collection,
            reader=reader, notes_provider=lambda: live_note_chashes(_cache.get()))
    finally:
        _close = getattr(reader, "close", None)
        if callable(_close):
            _close()


def discard_deferred_superseded_vectors(doc_id: str) -> int:
    """Drop, never sweep, the candidates held for *doc_id* (nexus-4pj54).

    Called when *doc_id*'s index run failed (``doc_indexer._fence_fail``),
    its completion stamp was refused (``doc_indexer._fence_complete``'s
    ``IndexRunVerifyRefused`` branch, which propagates past every
    ``_fence_fail`` call site), or it was fenced by a newer run
    (pipeline_stages.py's PipelineRunFenced abort, which skips
    ``_fence_fail``). The manifest is not confirmed complete on any of these
    paths, so a sweep could delete a row the document
    still needs; holding the entry instead would leak it for the life of
    the process. The superseded rows stay in T3 until they are reapable and
    ``nx t3 gc`` moves them; the
    discard is counted in :func:`get_superseded_sweep_stats` so the run
    summary names it. Returns the number of candidate chashes dropped
    (0 when nothing was pending). Never raises.
    """
    global _SUPERSEDED_SWEEP_DEFERRED_DISCARDED
    with _pending_sweep_lock:
        entry = _PENDING_SWEEP_CANDIDATES.pop(doc_id, None)
    if entry is None:
        return 0
    collection, candidates = entry
    with _superseded_sweep_stats_lock:
        _SUPERSEDED_SWEEP_DEFERRED_DISCARDED += 1
    import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
    structlog.get_logger().info(
        "superseded_sweep_deferred_discarded", doc_id=doc_id,
        collection=collection, candidates=len(candidates),
    )
    return len(candidates)


def _union_guard_reason(orphaned: object) -> str:
    """Why the union guard returned no orphan, for the ``superseded_sweep_kept``
    event (nexus-wbfpw.35): ``orphaned_chashes`` fails open to an empty result, so
    "every candidate is shared with another live document" and "the reverse lookup
    could not be made" look alike without this."""
    if getattr(orphaned, "lookup_failed", False):
        return "reverse_lookup_failed"
    return "shared_with_another_live_document"


def _sweep_superseded_vectors(cat, doc_id, before: set[str], chunks: list[dict],
                              collection: str | None, *, reader, notes_provider) -> None:
    """Delete T3 rows this document's manifest no longer references (nexus-39upx).

    A re-index that changes the extracted text writes chunks under NEW chashes —
    content addressing working as designed — and ``atomic_manifest_replace``
    correctly repoints the manifest at them. Nothing removed the old vector
    rows, so they persisted, unreferenced by any manifest and still returned by
    vector search, which reads T3 directly. That is how a corruption fix could
    leave the corrupted text searchable while every catalog-level check
    reported the document clean.

    UNION GUARD, and it is the whole reason this is not a two-line delete:
    identical chunk text collapses to ONE T3 row shared by every document that
    contains it (CLAUDE.md, catalog/T3 split). "Not in THIS document's
    manifest" is therefore NOT "unreferenced" — deleting on that basis would
    silently remove chunks other documents still depend on. Each candidate is
    checked against ``docs_for_chashes`` and kept if ANY other document
    references it.

    NOTE GUARD (nexus-39upx hazard 2 / RDR-145): ``docs_for_chashes`` only
    sees MANIFESTED references, so it cannot tell a chash that fell out of
    THIS document's manifest from a chash that never had one at all — a
    manifest-less legacy ``store_put`` / ``nx store put`` note (reads hide
    it since RDR-192 Step 5, but deleting sweeps keep it, permanently: RDR-192
    Step 11 retains this guard by decision, Sam 2026-10-02, because a legacy
    note's chash can reach a dropped set through an unrelated document that
    shared its text, and the delete has no notes guard of its own). Surviving
    union-guard candidates are additionally checked against
    ``notes_provider()`` (typically ``nexus.indexer_utils.live_note_chashes``
    over a ``CollectionDocumentsCache``-memoized document list — round 2
    SIGNIFICANT 1: a batch reindex calls this function once per
    orphan-triggering document, so the caller shares ONE cache across the
    whole batch instead of this function re-fetching per document) before
    anything is deleted.

    Fail-open throughout: a sweep that cannot prove a row is orphaned leaves it
    alone. Over-retention is recoverable; over-deletion is not. Every skip that
    stems from an actual failure (as opposed to "nothing to do") is recorded
    via ``_record_superseded_sweep_skip`` so the CLI summary layer can surface
    it — a skip must never be silent (nexus-39upx hazard 4).
    """
    import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)

    if not collection:
        return
    new = {c.get("chash") for c in chunks if c.get("chash")}
    dropped = {h for h in before if h and h not in new}
    if not dropped:
        return
    # nexus-kgos1: reads go to the READER. `cat` is a _ServiceCatalogWriter, a
    # closed-whitelist write-only proxy that raises AttributeError for every
    # read op — so routing this through it could never prove orphanhood and the
    # sweep could never delete a row.
    #
    # `reader` is KEYWORD-ONLY AND REQUIRED, deliberately. It was briefly
    # `reader=None` falling back to `cat`, to spare updating the older tests —
    # and that default immediately re-created this very defect one call site
    # over: tests/catalog/test_manifest_write_many.py drove the loop with a
    # double carrying no read methods, so the sweep silently no-opped there and
    # covered none of this. A missing wire-up must fail at the call, loudly,
    # not degrade into the no-op we are here to remove.
    #
    # nexus-tp8yk D3: the union-guard LOGIC (docs_for_chashes lookup,
    # fail-open, event name) now lives in the shared
    # ``nexus.indexer_utils.orphaned_chashes`` — this call is a pure
    # delegation, zero behaviour change; the three T3-deleting prune sites
    # in doc_indexer.py/pipeline_stages.py route through the same helper.
    from nexus.indexer_utils import orphaned_chashes  # noqa: PLC0415 — deferred: avoids a module-load-time cross-import

    orphaned = orphaned_chashes(reader, doc_id, dropped, collection=collection)
    shared = len(dropped) - len(orphaned)
    if not orphaned:
        # nexus-wbfpw.12: union guard cleared every candidate, so nothing
        # reaches the note lookup or a delete. Log the kept count so this
        # is not indistinguishable, in the logs, from "nothing to do".
        # nexus-wbfpw.35: and say why: every dropped chash is shared with
        # another live document, OR the reverse lookup failed and nothing
        # could be proven orphaned (fail-open).
        structlog.get_logger().info(
            "superseded_sweep_kept", site="_sweep_superseded_vectors",
            collection=collection, doc_id=doc_id, dropped=len(dropped),
            kept=shared, kept_notes=0, reason=_union_guard_reason(orphaned))
        return
    try:
        notes = notes_provider()
    except Exception as exc:  # noqa: BLE001 — cannot prove note-safety: keep everything, same fail-open direction as orphaned_chashes
        structlog.get_logger().warning(
            "superseded_sweep_skipped_note_lookup_failed",
            doc_id=doc_id, collection=collection, candidates=len(orphaned),
            error=str(exc))
        _record_superseded_sweep_skip(doc_id, collection, "note_lookup_failed")
        return
    kept_notes = len(orphaned)
    orphaned = [h for h in orphaned if h not in notes]
    kept_notes -= len(orphaned)
    if not orphaned:
        # nexus-wbfpw.12: note guard cleared every surviving candidate —
        # each is itself a manifest-less note's own identity elsewhere in
        # this collection. Same silence hazard as the union-guard return
        # above.
        structlog.get_logger().info(
            "superseded_sweep_kept", site="_sweep_superseded_vectors",
            collection=collection, doc_id=doc_id, dropped=len(dropped),
            kept=shared + kept_notes, kept_notes=kept_notes)
        return
    try:
        from nexus.db import make_t3  # noqa: PLC0415 — deferred: hot path

        result = make_t3().get_collection(collection).delete(ids=orphaned)
    except Exception as exc:  # noqa: BLE001 — the index must not fail on cleanup
        structlog.get_logger().warning(
            "superseded_sweep_failed", doc_id=doc_id, collection=collection,
            orphans=len(orphaned), error=str(exc))
        _record_superseded_sweep_skip(doc_id, collection, "delete_failed")
        return
    # nexus-tl5qh (RDR-191 F10c follow-up, o8dil.45's sibling site): report
    # the server's ACTUAL delete count, not the requested candidate size.
    # The engine's anti-join can legitimately refuse part of the batch — a
    # chash another live document's manifest still references — and that
    # is not a failure of this sweep, just a candidate that was never a
    # true orphan; discarding the response would silently over-report.
    actual = result if isinstance(result, int) else len(orphaned)
    if actual < len(orphaned):
        structlog.get_logger().warning(
            "superseded_sweep_partial_delete", doc_id=doc_id, collection=collection,
            requested=len(orphaned), actual=actual,
            note="the server's anti-join refused to delete some candidates "
                 "-- they are still referenced by a live catalog manifest "
                 "row and were never true orphans")
    else:
        structlog.get_logger().info(
            "superseded_vectors_swept", doc_id=doc_id, collection=collection,
            deleted=actual, kept_shared=shared, kept_notes=kept_notes)
    _record_superseded_swept(actual)


def _sweep_superseded_vectors_many(
    cat, dropped_by_doc: dict[str, set[str]], collection: str | None, *,
    reader, notes_provider,
) -> None:
    """Batch-safe sibling of :func:`_sweep_superseded_vectors` for the
    ``write_manifest_many`` fast branch (nexus-tgrgs / nexus-jk88j,
    2026-08-08).

    ``_manifest_write_loop`` calls this ONLY after ``write_manifest_many``'s
    POST has returned — every doc in the batch has therefore already
    committed (or is known-failed and excluded) server-side by the time any
    candidate is considered, and every candidate handed in here has ALREADY
    had every chash any document in THIS SAME BATCH still references
    subtracted (successful docs via their new manifest, failed docs via
    their unchanged prior manifest — see ``_manifest_write_loop``'s
    ``_live_union``). That two-part ordering is what closes the intra-batch
    TOCTOU the design memo documents (T2
    ``nexus/design-eslkl-hook-lock-narrowing`` §2b): sweeping doc A's drop
    before doc B's write of the identical chash had committed could delete
    a row B's manifest still needs. Deferring every sweep decision until
    the WHOLE batch has settled, and pre-subtracting the batch's own live
    set before any network read, removes that window by construction
    rather than by locking. The cross-FIRE race (two DIFFERENT flush-grain
    hook fires, i.e. two separate calls to this function/its caller,
    running concurrently) is a separate, still-open hazard.

    UPDATED post-nexus-eslkl (the hook-lock narrowing LANDED, not "before"
    as this comment previously read): ``LockedHookRegistry`` now locks
    PER HOOK rather than around the whole flush-grain dispatch.
    ``manifest_write_batch_hook`` (this function's caller, via
    ``_manifest_write_loop``) keeps its lock — it has NO ``serialize =
    False`` declaration — so manifest(A) || manifest(B) cross-fire races
    remain closed exactly as before, just via a narrower per-hook critical
    section. What changed: ``taxonomy_assign_batch_hook`` now opts OUT of
    locking entirely (server-side idempotency is sufficient for
    taxonomy||taxonomy and taxonomy||itself), which means manifest(A)'s
    sweep and taxonomy(B)'s ``assign_from_chashes`` probe (a DIFFERENT
    flush's chain) can now interleave for the first time on the
    ``LockedHookRegistry``-wrapped path — the design memo's §2c hazard.
    Accepted deliberately: 2c's failure mode is a loud, already-instrumented
    ``unmatched_chashes`` tripwire (RDR-172), not silent corruption like
    2b, and shares the identical root cause and fix (the engine-side
    per-doc-txn sweep fold, tracked at nexus-11gh6 / nexus-wxjr6 — kept
    open by design, write-skew not yet closed at READ COMMITTED). CAVEAT
    (nexus-uxkq5, critic finding, still applies unchanged): serialization
    of the hooks that DO keep a lock is CONDITIONAL —
    ``LockedHookRegistry`` wraps the registry only when
    ``resolve_index_concurrency() > 1``, while ``ChunkBatcher``'s
    ``flush_concurrency=3`` is unconditional, so under
    ``NX_INDEX_CONCURRENCY=1`` flush fires run on a BARE registry and the
    cross-fire window is live there regardless of any hook's lock
    declaration; batching also widens it there (every doc's before-read
    now spans the whole batch's write, not just its own). The real closure
    for both 2b and 2c is the engine-side per-doc-txn sweep fold; tracked
    in nexus-uxkq5 / nexus-11gh6 / nexus-wxjr6.

    One ``docs_for_chashes`` round trip (via the shared
    :func:`nexus.indexer_utils.orphaned_chashes` union guard, reused
    unmodified — passing a synthetic non-doc-id ``doc_id`` disables its
    single-document self-exclusion, which is exactly what a
    multi-document candidate set needs: ANY live reference, from ANY
    document, protects the candidate) and one T3 ``delete`` for the WHOLE
    BATCH, versus one of each per document in the per-doc path — the same
    round-trip-count discipline nexus-67qsd applies to the write half.

    Same fail-open contract as :func:`_sweep_superseded_vectors`: any read
    failure (reverse lookup or note lookup) deletes nothing and records a
    named skip for every document whose candidates were in flight, never
    silently. Over-retention is recoverable; over-deletion is not.

    RETIREMENT SCOPE (nexus-wxjr6, 2026-08-09): this function is NOT
    deleted. It retires only for the ChunkBatcher-driven flush-grain call
    site — that path now goes through the combined write
    (:meth:`nexus.catalog.http_catalog_client.HttpCatalogClient.write_manifest_many`
    with ``chunks``/``sweep=True``) directly from ``indexer.py``'s
    ``_batch_flush``, bypassing ``manifest_write_batch_hook`` entirely for
    ``grain="flush"`` dispatch (see :func:`_apply_combined_write_response`
    and ``HookRegistry.fire_batch``'s ``skip_hooks``). Every OTHER caller
    of ``manifest_write_batch_hook`` (``grain="all"``, the default —
    ``mcp/core.py``'s ``store_put``, ``doc_indexer.py``'s per-file and
    streaming paths, ``pipeline_stages.py``, ``prose_indexer.py``,
    ``code_indexer.py``'s oversize-per-file fallback) still reaches
    ``_manifest_write_loop``'s write_many branch below UNCHANGED, and this
    function remains the ONLY sweep mechanism for those callers until
    THEY are also converted to the combined write — see nexus-wxjr6's
    §7.2 per-caller residual table. Deleting this function now would
    silently reopen nexus-39upx for every one of them.
    """
    import structlog  # noqa: PLC0415 — deferred to function scope (lazy logger init)

    if not collection:
        return
    candidates: set[str] = set()
    for s in dropped_by_doc.values():
        candidates |= s
    if not candidates:
        return
    from nexus.indexer_utils import orphaned_chashes  # noqa: PLC0415 — deferred: avoids a module-load-time cross-import

    _batch_label = f"write_many_batch[{len(dropped_by_doc)}_docs]"
    orphaned = orphaned_chashes(reader, _batch_label, candidates, collection=collection)
    shared = len(candidates) - len(orphaned)
    if not orphaned:
        # nexus-wbfpw.12: batch sibling of the per-doc union-guard return
        # above — every candidate in the whole batch is shared with
        # another live document.
        structlog.get_logger().info(
            "superseded_sweep_kept", site="_sweep_superseded_vectors_many",
            collection=collection, doc_id=_batch_label, dropped=len(candidates),
            kept=shared, kept_notes=0, reason=_union_guard_reason(orphaned))
        return
    try:
        notes = notes_provider()
    except Exception as exc:  # noqa: BLE001 — cannot prove note-safety: keep everything, same fail-open direction as orphaned_chashes
        structlog.get_logger().warning(
            "superseded_sweep_skipped_note_lookup_failed",
            doc_id=_batch_label, collection=collection, candidates=len(orphaned),
            error=str(exc))
        for doc_id in dropped_by_doc:
            _record_superseded_sweep_skip(doc_id, collection, "note_lookup_failed")
        return
    kept_notes = len(orphaned)
    orphaned = [h for h in orphaned if h not in notes]
    kept_notes -= len(orphaned)
    if not orphaned:
        # nexus-wbfpw.12: batch sibling of the per-doc note-guard return
        # above — every candidate that survived the union guard is itself
        # a manifest-less note's own identity.
        structlog.get_logger().info(
            "superseded_sweep_kept", site="_sweep_superseded_vectors_many",
            collection=collection, doc_id=_batch_label, dropped=len(candidates),
            kept=shared + kept_notes, kept_notes=kept_notes)
        return
    try:
        from nexus.db import make_t3  # noqa: PLC0415 — deferred: hot path

        result = make_t3().get_collection(collection).delete(ids=orphaned)
    except Exception as exc:  # noqa: BLE001 — the index must not fail on cleanup
        structlog.get_logger().warning(
            "superseded_sweep_failed", doc_id=_batch_label, collection=collection,
            orphans=len(orphaned), error=str(exc))
        for doc_id in dropped_by_doc:
            _record_superseded_sweep_skip(doc_id, collection, "delete_failed")
        return
    # nexus-tl5qh: report the server's ACTUAL delete count — see the
    # per-doc sibling (_sweep_superseded_vectors) for the full rationale.
    actual = result if isinstance(result, int) else len(orphaned)
    if actual < len(orphaned):
        structlog.get_logger().warning(
            "superseded_sweep_batch_partial_delete", doc_count=len(dropped_by_doc),
            collection=collection, requested=len(orphaned), actual=actual,
            note="the server's anti-join refused to delete some candidates "
                 "-- they are still referenced by a live catalog manifest "
                 "row and were never true orphans")
    else:
        structlog.get_logger().info(
            "superseded_vectors_swept_batch", doc_count=len(dropped_by_doc),
            collection=collection, deleted=actual, kept_shared=shared,
            kept_notes=kept_notes)
    _record_superseded_swept(actual)


def _stamp_index_run_complete(cat, doc_id: str, content_hash: str,
                              chunk_count: int) -> None:
    """Fail-closed completion stamp on the PER-DOC manifest path (nexus-dcv2k).

    ``write_manifest_many``'s ``complete`` map (nexus-5xn3k.4) rides the batch
    POST and is the zero-extra-round-trip form. Until nexus-67qsd (2026-08-08)
    it was UNREACHABLE in service mode: ``write_manifest_many`` was absent
    from both ``CATALOG_WRITE_OPS`` and ``_SERVICE_ONLY_WRITE_OPS``, so the
    capability check one frame up was False on every real run and the ride
    never fired — this per-doc branch was the ONLY path production actually
    took. ``write_manifest_many`` is now whitelisted and IS the hot path for
    a full-file flush-grain batch (see ``_manifest_write_loop``); this
    per-doc stamp remains load-bearing belt-and-braces for the paths that
    still bypass the fast branch — a 404 (pre-v0.1.24 engine), an
    all-continuation batch, or a writer double lacking the capability — so
    the fence still lands (never stays ``'indexing'`` forever, forcing every
    subsequent index to re-embed the document; the .3 three-way reads
    ``'indexing'`` as stale-definitively, by design) on every path, not only
    the common one.

    Contract parity with ``stampCompleteIfVerified``'s ride, deliberately:

    * *chunk_count* is the number of manifest rows just written, matching the
      engine's ``rows.size()`` in the ride — the verify predicate is
      ``missing == 0 AND referenced == chunk_count``.
    * A 409 refusal is NOT an error of this write: the rows are correct
      (over-work-never-under-work). It is recorded via
      :func:`_record_complete_refusal` and logged at WARNING under the SAME
      event name the ride uses, so the .6 consumer and the log-grep surface
      are identical whichever path stamped.
    * ``None`` (pre-fence engine 404) is NOT success and is NOT a refusal —
      the fence recorded nothing at all on that engine, ``begin`` 404'd the
      same way, and the staleness three-way falls through to its verify
      fallback. Recording a refusal there would cry wolf on every doc.
    * Never propagates: the manifest hook is non-propagating by contract, and
      an unstamped fence is over-work (a future re-index), never data loss.
    """
    import structlog  # noqa: PLC0415 — deferred (lazy logger)

    from nexus.errors import IndexRunVerifyRefused  # noqa: PLC0415 — deferred: import cycle at module load
    from nexus.retry import _manifest_write_with_retry  # noqa: PLC0415 — deferred (leaf module)

    try:
        result = _manifest_write_with_retry(
            cat.complete_index_run, doc_id, content_hash, chunk_count)
    except IndexRunVerifyRefused as refused:
        structlog.get_logger().warning(
            "write_manifest_many_complete_refused",
            doc_id=doc_id,
            referenced=refused.referenced,
            missing=refused.missing,
            chunk_count=refused.chunk_count,
            path="per_doc",
            note="manifest rows written; completion stamp refused — "
                 "doc is NOT fully indexed, index_state left as-was. "
                 "A candidate cause (nexus-2t63u): a stale "
                 "catalog_documents.physical_collection from a prior run "
                 "targeting a different collection makes manifest_verify "
                 "check the wrong collection and misreport present "
                 "chunks as missing — check via 'nx catalog show "
                 f"{doc_id}'.",
        )
        _record_complete_refusal(doc_id)
        return
    except Exception as exc:  # noqa: BLE001 — advisory: leave 'indexing' (over-work), never fail the write
        structlog.get_logger().warning(
            "index_run_complete_write_failed", doc_id=doc_id, error=str(exc),
        )
        return
    if result is None:
        structlog.get_logger().debug(
            "index_run_complete_engine_floor", doc_id=doc_id,
            note="pre-fence engine — no stamp landed and none was possible",
        )


def _manifest_write_loop(cat, by_doc, collection: str, *, reader,
                         manifest_complete: dict[str, str] | None = None) -> None:
    # RDR-191 (Hal ruling 2026-08-12, "stop guessing the collection"):
    # 'collection' is now a REQUIRED str, not an optional guess the engine
    # would otherwise infer from chunk membership. The sole caller
    # (manifest_write_batch_hook, ~:1235) already has it in scope from its
    # own required `collection: str` parameter — fail loud here rather than
    # let a blank value silently reach any of the manifest-write calls
    # below, which now all require it too.
    if not collection:
        raise ValueError(
            "_manifest_write_loop: 'collection' is required and must be "
            "non-blank (RDR-191) — every manifest write below requires it"
        )
    # RDR-236 Phase 4 Step 0 (nexus-6pfgb.65): *by_doc* items are ``(index, chunk_metadata, positions)``
    # triples (the hook builds them so). An ``(index, row)`` pair is a caller whose chunk metadata is a
    # stored row (the manifest heal): its positions are read off it, and a row written since Step 1 holds none,
    # so its manifest row goes out with no label keys (``_manifest_chunk_rows``).
    from nexus.metadata_schema import positions_of_row  # noqa: PLC0415 — circular-dep avoidance (nexus.metadata_schema)

    by_doc = {
        d: [t if len(t) == 3 else (t[0], t[1], positions_of_row(t[1])) for t in items]
        for d, items in by_doc.items()
    }
    # nexus-u2kwq: multi-doc batches (the flush-grain aggregate path) go
    # through ONE write_many POST when the writer supports it; a 404
    # (engine < v0.1.24) or missing capability falls back to the per-doc
    # loop below. Flush-grain batches always carry complete files
    # (position 0 present), matching write_many's replace semantics.
    #
    # nexus-tgrgs/jk88j (2026-08-08): this is now the HOT path in service
    # mode (nexus-67qsd's whitelist add makes write_manifest_many reachable
    # through the production writer for the first time) — the per-doc loop
    # below is the fallback (404 / missing capability / continuation
    # slices), not the common case it was when write_many was dead.
    _warned_partial_claims = False
    # nexus-39upx round 2 SIGNIFICANT 1: ONE cache per call (per collection),
    # shared across every doc_id below (both the write_many fast path's
    # batch sweep and the per-doc fallback loop) — not one catalog-documents
    # fetch per orphan-triggering document. Hoisted to the top of the
    # function (nexus-tgrgs) so the fast branch can share it too; cheap to
    # construct even when nothing ever triggers a sweep — the underlying
    # fetch is fully lazy (CollectionDocumentsCache.get() is never called
    # unless something actually has surviving union-guard candidates).
    from nexus.indexer_utils import CollectionDocumentsCache, live_note_chashes  # noqa: PLC0415 — deferred: avoids a module-load-time cross-import

    _notes_cache = CollectionDocumentsCache(reader, collection or "")

    def _notes_provider() -> set[str]:
        return live_note_chashes(_notes_cache.get())

    if callable(getattr(cat, "write_manifest_many", None)):
        # No len(by_doc) gate (critique Critical, nexus-u2kwq): write_many
        # handles N=1 fine, and single-doc batches MUST take it — the
        # endpoint folds the documents.chunk_count update in, which the
        # per-doc HTTP replace path does not (stale chunk_count = docs
        # misread as empty by chunk_count>0 consumers).
        full_docs: list[tuple[str, list[dict]]] = []
        continuation: dict = {}
        for doc_id, indexed_metas in by_doc.items():
            chunks = _manifest_chunk_rows(indexed_metas)
            if not any(c["chash"] for c in chunks):
                continue
            # POSITION-0 GATE (review Important #1): write_many is
            # REPLACE — a doc whose batch lacks position 0 is a
            # continuation slice, and replacing would DELETE its
            # earlier rows (silent manifest corruption). The flush-grain
            # producer (ChunkBatcher) is file-atomic so position 0 is
            # always present there. A multi-batch producer that lands here
            # carries position 0 in its FIRST batch even though that batch
            # is NOT the whole document (nexus-4pj54 correction). The PDF
            # producers that did so no longer reach this hook: they write
            # through the multi-batch writer (RDR-223). The CATALOG replace below is still correct
            # for a partial-first-batch producer (later batches append
            # onto it); what is NOT safe for one is treating the replace
            # as proof of completeness for the T3 SWEEP, which is why that
            # decision is gated on the producer's explicit
            # ``manifest_complete`` claim, not on position-0 presence —
            # see the dropped-set handling below.
            if not any(c["position"] == 0 for c in chunks):
                continuation[doc_id] = indexed_metas
                continue
            full_docs.append((doc_id, chunks))
        if continuation:
            import structlog  # noqa: PLC0415 — deferred (lazy logger)
            _log = structlog.get_logger()
            # nexus-gup3b: log INFO once per doc_id per run (its first
            # continuation-slice flush); every later flush of the SAME
            # doc_id this run only bumps the collector and logs at DEBUG
            # under a distinct event name — see the collector's docstring
            # above for why (23 WARNINGs for one live multi-batch document).
            _first_seen: list[str] = []
            _repeat_counts: dict[str, int] = {}
            for _doc_id in continuation:
                _n = _record_manifest_partial_doc_skip(_doc_id)
                if _n == 1:
                    _first_seen.append(_doc_id)
                else:
                    _repeat_counts[_doc_id] = _n
            if _first_seen:
                _log.info(
                    "manifest_write_many_partial_doc_skipped",
                    count=len(_first_seen),
                    doc_ids=_first_seen,
                    note="continuation slices routed to per-doc append path "
                         "— normal for a multi-batch document; further "
                         "flushes for the same document log at debug",
                )
            if _repeat_counts:
                _log.debug(
                    "manifest_write_many_partial_doc_skipped_repeat",
                    counts=_repeat_counts,
                    note="repeat continuation flush(es) for a document "
                         "already reported this run",
                )
            # nexus-5xn3k.4: a doc the producer claimed COMPLETE landing in
            # the continuation bucket is a contract violation — its batch
            # lacks position 0, so it cannot be the whole file. Never stamp
            # it; the claim was wrong, say so loudly.
            _claimed_partial = [d for d in continuation if d in (manifest_complete or {})]
            if _claimed_partial:
                structlog.get_logger().warning(
                    "manifest_complete_claim_on_continuation_slice",
                    doc_ids=_claimed_partial,
                )
                # dcv2k review: derive the once-guard from the warning having
                # FIRED, not from wrote_many — an all-continuation batch or a
                # write_many 404 leaves wrote_many False while this warning
                # already fired, and the per-doc loop would re-emit it.
                _warned_partial_claims = True
        wrote_many = False
        if full_docs:
            from nexus.retry import _manifest_write_with_retry  # noqa: PLC0415 — deferred (leaf module, avoid import cost on the no-op path)

            # nexus-5xn3k.4 (RUNFENCE): completion stamps ride the same POST
            # for docs the producer asserted file-atomic — restricted to docs
            # actually in THIS write.
            _full_ids = {d for d, _ in full_docs}
            _complete_map = {
                d: h for d, h in (manifest_complete or {}).items() if d in _full_ids
            }
            # nexus-tgrgs/jk88j (2026-08-08): the 39upx sweep's "before" read,
            # batched via the existing get_manifests (already paged/count-
            # reconciled client-side — no new engine endpoint needed here;
            # see the design memo for why a dedicated get_chunk_chashes_many
            # was considered and found unnecessary). MUST happen before the
            # write below: it captures what each doc's manifest referenced
            # PRE-replace. Fail-open per doc — a read failure means that
            # doc's sweep is skipped, never that the whole batch's write is
            # blocked (no sweep beats a wrong sweep, but the manifest write
            # itself is unrelated and must proceed regardless).
            _before_by_doc: dict[str, set[str]] = {}
            try:
                _manifests_before = reader.get_manifests(list(_full_ids)) or {}
                for _d in _full_ids:
                    _before_by_doc[_d] = {
                        row.chash for row in _manifests_before.get(_d, []) if row.chash
                    }
            except Exception as _exc:  # noqa: BLE001 — no sweep beats a wrong sweep
                import structlog  # noqa: PLC0415 — deferred: hot path
                structlog.get_logger().warning(
                    "superseded_sweep_before_read_failed",
                    doc_ids=sorted(_full_ids), collection=collection,
                    error=str(_exc), path="write_many")
                for _d in _full_ids:
                    _before_by_doc[_d] = set()
                    _record_superseded_sweep_skip(_d, collection, "before_read_failed")
            try:
                if _complete_map:
                    res = _manifest_write_with_retry(
                        cat.write_manifest_many, full_docs, complete=_complete_map,
                        collection=collection)
                else:
                    res = _manifest_write_with_retry(
                        cat.write_manifest_many, full_docs, collection=collection)
                wrote_many = True
                # Dual return shape: dict (current client — carries the
                # complete_refused contract) or bare failed-ids list (legacy
                # doubles). The COUNT field MUST be parsed alongside the list
                # (bead amendment): a truncated/absent list with a non-zero
                # scalar must never read as zero refusals.
                if isinstance(res, dict):
                    failed = res.get("failed_doc_ids") or []
                    _refused = res.get("complete_refused") or []
                    _refused_count = int(res.get("complete_refused_count") or 0)
                else:
                    failed = res or []
                    _refused, _refused_count = [], 0
                if _refused_count != len(_refused):
                    import structlog  # noqa: PLC0415 — deferred (lazy logger)
                    structlog.get_logger().warning(
                        "complete_refused_count_mismatch",
                        count_field=_refused_count,
                        list_len=len(_refused),
                        note="refusal list truncated or shape drift — treating "
                             "every claimed doc as unstamped",
                    )
                    # Conservative direction (over-work, never under-report):
                    # a stamp we cannot CONFIRM is a stamp we do not claim.
                    _listed = {str(r.get("doc_id", "")) for r in _refused}
                    for _cid in _complete_map:
                        if _cid not in _listed:
                            _record_complete_refusal(_cid)
                for _r in _refused:
                    import structlog  # noqa: PLC0415 — deferred (lazy logger)
                    _rid = str(_r.get("doc_id", ""))
                    structlog.get_logger().warning(
                        "write_manifest_many_complete_refused",
                        doc_id=_rid,
                        path="write_many",
                        referenced=_r.get("referenced"),
                        missing=_r.get("missing"),
                        chunk_count=_r.get("chunk_count"),
                        note="manifest rows written; completion stamp refused — "
                             "doc is NOT fully indexed, index_state left as-was. "
                             "A candidate cause (nexus-2t63u): a stale "
                             "catalog_documents.physical_collection from a "
                             "prior run targeting a different collection "
                             "makes manifest_verify check the wrong "
                             "collection and misreport present chunks as "
                             f"missing — check via 'nx catalog show {_rid}'.",
                    )
                    if _rid:
                        _record_complete_refusal(_rid)
                if failed:
                    import structlog  # noqa: PLC0415 — deferred (lazy logger)
                    structlog.get_logger().warning(
                        "manifest_write_many_partial", failed_doc_ids=failed,
                    )
                    # nexus-wbfpw.29 round 6: record what THIS write was
                    # trying to put in each failed doc's manifest, so the
                    # post-run verification can confirm whether self-heal
                    # actually closed the gap.
                    _failed_chashes = {
                        _d: [c["chash"] for c in _chunks]
                        for _d, _chunks in full_docs
                    }
                    for doc_id in failed:
                        _record_manifest_write_failure(
                            doc_id, _failed_chashes.get(doc_id))
                # nexus-tgrgs/jk88j (2026-08-08): the 39upx sweep, folded
                # into the fast branch. Runs only here — after the POST has
                # returned — because every doc's write has now committed
                # (or is known-failed, in `failed`). Computing dropped sets
                # and the batch-wide "still live" union BEFORE any network
                # read is what closes the intra-batch TOCTOU (design memo
                # §2b): a chash any doc in this batch currently references —
                # successes via their NEW manifest, failures via their
                # UNCHANGED prior manifest (their write did not land, so
                # `before` is still their truth, not `new`) — is subtracted
                # before the reverse-lookup ever asks the network, so no
                # sibling write in this same POST can race the check.
                _failed_ids = set(failed)
                _new_by_doc = {
                    _d: {c["chash"] for c in _chunks if c["chash"]}
                    for _d, _chunks in full_docs
                }
                _live_union: set[str] = set()
                for _d in _full_ids:
                    _live_union |= (
                        _new_by_doc[_d] if _d not in _failed_ids
                        else _before_by_doc.get(_d, set())
                    )
                _dropped_by_doc: dict[str, set[str]] = {}
                for _d in _full_ids:
                    if _d in _failed_ids:
                        continue  # unknown write outcome: no sweep beats a wrong sweep
                    _dropped = _before_by_doc.get(_d, set()) - _new_by_doc[_d]
                    _dropped -= _live_union
                    if not _dropped:
                        continue
                    if _d in _complete_map:
                        _dropped_by_doc[_d] = _dropped
                    else:
                        # nexus-4pj54: this doc's batch carries position 0
                        # (it is in `full_docs`/`_full_ids`) but the
                        # producer did NOT assert it is the whole document
                        # — a streaming multi-batch upload's first batch is
                        # exactly this shape. Sweeping now could delete
                        # rows a later batch in this same run is about to
                        # re-append. Hold; the document's completion fence
                        # sweeps against the FINAL manifest.
                        _stash_pending_sweep(_d, collection, _dropped)
                if _dropped_by_doc:
                    _sweep_superseded_vectors_many(
                        cat, _dropped_by_doc, collection,
                        reader=reader, notes_provider=_notes_provider)
            except Exception as exc:  # noqa: BLE001 — GH #1371: non-propagating by contract; 404 falls back per-doc, anything else is recorded+swallowed here
                status = getattr(
                    getattr(exc, "response", None), "status_code", None
                ) or getattr(exc, "code", None)
                if status == 404:
                    pass  # older engine — fall through to the per-doc loop below
                else:
                    # A persistent (retries-exhausted or non-retryable) failure.
                    # Re-attempting these same docs one-by-one below would very
                    # likely fail again for the same reason (a dead connection
                    # doesn't heal by switching endpoints) while burning a full
                    # retry cycle per doc — record the whole batch as failed
                    # instead, honouring the hook's non-propagation contract.
                    import structlog  # noqa: PLC0415 — deferred (lazy logger)
                    structlog.get_logger().warning(
                        "manifest_write_many_failed",
                        doc_ids=[doc_id for doc_id, _ in full_docs],
                        error=str(exc),
                        exc_info=True,
                    )
                    for doc_id, _chunks in full_docs:
                        _record_manifest_write_failure(
                            doc_id, [c["chash"] for c in _chunks])
                    wrote_many = True
        if wrote_many:
            # per-doc loop handles ONLY the continuation remainder (may
            # be empty). Critique Significant: an all-continuation batch
            # must fall through to the loop, never early-return.
            by_doc = continuation
            # (_warned_partial_claims is set at warning-fire time above.)
        # else: 404 or nothing eligible — per-doc loop covers everything.
        if not by_doc:
            return
    from nexus.retry import _manifest_write_with_retry  # noqa: PLC0415 — deferred (leaf module, avoid import cost on the no-op path)

    # (_notes_cache / _notes_provider constructed once, at the top of this
    # function — nexus-tgrgs hoisted them so the write_many fast branch's
    # batch sweep above shares the same memoized cache.)
    for doc_id, indexed_metas in by_doc.items():
        chunks = _manifest_chunk_rows(indexed_metas)
        if all(not c["chash"] for c in chunks):
            continue
        try:
            # nexus-zq79 F3 / nexus-lrhg #1: shrink-reindex orphan cleanup.
            # UPSERT keyed on (doc_id, position) leaves orphan rows when a
            # file re-indexes with fewer chunks than before. When the batch
            # contains position 0 (the start of a file's chunks), wrap the
            # DELETE + INSERT + chunk_count UPDATE in one transaction via
            # ``atomic_manifest_replace`` so a partial-failure crash
            # between the purge and the new write cannot leave the catalog
            # with zero chunks for a doc the documents row still claims N.
            # Multi-batch writes never include position 0 in batches other
            # than the first — but the FIRST batch of a streaming/incremental
            # multi-batch upload DOES contain position 0 and lands here too,
            # without being the whole document (nexus-4pj54; the sweep below
            # is gated on `manifest_complete`, not on this branch, for
            # exactly that reason — see its comment).
            if any(c["position"] == 0 for c in chunks):
                # nexus-39upx: capture what the manifest referenced BEFORE the
                # replace, so the vector rows that fall out of it can be swept.
                # atomic_manifest_replace already fixes the CATALOG side of a
                # shrink-reindex (the comment above); the T3 side was never
                # done. Because a re-extraction that CHANGES text produces new
                # chashes, the old rows stay in T3 referenced by nothing — and
                # vector search reads T3, not the manifest, so superseded text
                # keeps being retrieved while `nx catalog show` looks clean.
                # Measured on 1.14.19 after the nexus-gtltb fix: 17 such rows.
                #
                # nexus-kgos1: this read goes to the READER. It was routed
                # through `cat` — a write-only proxy that raises AttributeError
                # for every read op — into a bare `except` that logged NOTHING,
                # so `_before` was always empty, `dropped` was always empty, and
                # the sweep returned immediately. It had never deleted a row.
                # The silence is what hid it: the OTHER guard in the sweep logs.
                _before: set[str] = set()
                try:
                    _before = {h for h in (reader.get_chunk_chashes(doc_id) or []) if h}
                except Exception as _exc:  # noqa: BLE001 — no sweep beats a wrong sweep
                    import structlog  # noqa: PLC0415 — deferred: hot path
                    structlog.get_logger().warning(
                        "superseded_sweep_before_read_failed",
                        doc_id=doc_id, collection=collection, error=str(_exc))
                    _before = set()
                    _record_superseded_sweep_skip(doc_id, collection, "before_read_failed")
                _manifest_write_with_retry(
                    cat.atomic_manifest_replace, doc_id, chunks, collection=collection)
                # nexus-4pj54: a position-0 batch is not provably the whole
                # document — the producer's `manifest_complete` claim is
                # the only proof of that (see the comment ~15 lines above).
                # A doc lacking that claim has its dropped set HELD, not
                # swept: a streaming/incremental multi-batch upload's first
                # batch is exactly this shape, and sweeping here could
                # delete rows a later batch in this same run is about to
                # re-append (measured: 62 of 64 "swept" rows were live).
                _claimed_hash = (manifest_complete or {}).get(doc_id)
                if _claimed_hash:
                    _sweep_superseded_vectors(cat, doc_id, _before, chunks, collection,
                                              reader=reader, notes_provider=_notes_provider)
                else:
                    _new = {c["chash"] for c in chunks if c.get("chash")}
                    _dropped = {h for h in _before if h and h not in _new}
                    if _dropped:
                        _stash_pending_sweep(doc_id, collection, _dropped)
                # chunk_count parity (critique Critical): the HTTP
                # client's replace does NOT touch documents.chunk_count
                # (only write_many folds it in); the local Catalog does
                # it in-txn, where this resync is an idempotent no-op.
                _resync = getattr(cat, "resync_chunk_count_cache", None)
                if callable(_resync):
                    _manifest_write_with_retry(_resync, doc_id)
                # nexus-dcv2k (RUNFENCE .4 regression): the completion stamp
                # normally rides write_manifest_many's `complete` map — but a
                # doc that reached THIS per-doc branch (404 fallback,
                # capability-less writer, or a continuation slice claimed
                # complete in error) never went through that POST, so it
                # would land here unstamped if this fallback did not stamp
                # it too. Stamp after the rows, the sweep and the
                # chunk_count resync have settled: the engine's verify reads
                # the manifest this doc just wrote. Position-0 only — a
                # continuation slice is not a whole document (handled in the
                # else branch).
                if _claimed_hash:
                    _stamp_index_run_complete(
                        cat, doc_id, _claimed_hash, len(chunks))
            else:
                _manifest_write_with_retry(
                    cat.append_manifest_chunks, doc_id, chunks, collection=collection)
                # Same contract violation the write_many branch flags: a doc
                # claimed COMPLETE whose batch lacks position 0 cannot be the
                # whole file. Never stamp it; say so loudly (once — the
                # write_many branch already warned for docs it routed here).
                if not _warned_partial_claims and doc_id in (manifest_complete or {}):
                    import structlog  # noqa: PLC0415 — deferred (lazy logger)
                    structlog.get_logger().warning(
                        "manifest_complete_claim_on_continuation_slice",
                        doc_ids=[doc_id],
                    )
                # nexus-zq79: documents.chunk_count is a denormalised cache of
                # COUNT(*) document_chunks. The catalog-register hook runs BEFORE
                # per-file indexing (tumbler injection requires it), so chunk_count
                # is initialised to 0; nothing else updates it for code/prose
                # indexers post-Phase-3. Routed via Catalog public API to satisfy
                # the projector-only-writes invariant (RDR-101 Phase 3 ε).
                _manifest_write_with_retry(cat.resync_chunk_count_cache, doc_id)
        except Exception:  # noqa: BLE001 — manifest hook non-propagating by contract; logged at WARNING for discoverability
            # Post-Phase-3 the manifest hook is load-bearing: a failure
            # leaves the catalog manifest empty and chunk_count=0 for
            # this doc (silent data-correctness bug). The contract still
            # requires non-propagation (best-effort hook) but the log
            # severity is WARNING so failures are discoverable in
            # production log streams without DEBUG enabled. nexus-zq79.
            # GH #1371: also recorded in the process-local failure collector
            # so the CLI's end-of-run summary can surface it (and point at
            # `nx catalog reconcile`) instead of it being visible only to an
            # operator tailing structlog output.
            import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)
            structlog.get_logger().warning(
                "manifest_write_hook_failed", doc_id=doc_id, exc_info=True
            )
            _record_manifest_write_failure(
                doc_id, [c["chash"] for c in chunks])


# ── Version compatibility check (RDR-076) ─────────────────────────────────────


def check_version_compatibility() -> None:
    """Synchronous startup check for two version-drift cases.

    Called from each MCP server's ``main()`` before ``mcp.run()`` — the
    natural single binding point between plugin and CLI (the MCP server
    binaries ``nx-mcp`` / ``nx-mcp-catalog`` are conexus entry points;
    plugin/CLI coupling runs entirely through this surface).

    Two warnings, both non-fatal:

    1. **CLI ↔ T2 schema drift** — current ``conexus`` package version
       differs (minor or major) from ``_nexus_version.cli_version``
       stored in T2. Suggests ``nx upgrade``. Catches the case where
       the user upgraded conexus but hasn't run any migration-applying
       command yet.

    2. **Plugin ↔ CLI version drift** — installed Claude Code plugin's
       declared version (read from ``${CLAUDE_PLUGIN_ROOT}/.claude-plugin/
       plugin.json``) differs (minor or major) from the running CLI.
       Suggests ``/plugin update conexus@nexus-plugins`` or
       ``uv tool upgrade conexus`` depending on which side is older.
       The plugin and CLI ship from the same repo at the same version
       (CI enforces marketplace.json parity); drift means one update
       command was run without the other.

    Never blocks startup — both checks log warnings only.
    """
    import json  # noqa: PLC0415 — stdlib json deferred to function scope
    from pathlib import Path  # noqa: PLC0415 — stdlib pathlib deferred to function scope

    import structlog  # noqa: PLC0415 — structlog deferred to function scope (lazy logger init)

    log = structlog.get_logger()
    try:
        from importlib.metadata import version as _pkg_version  # noqa: PLC0415 — stdlib importlib.metadata deferred to function scope

        cli_ver = _pkg_version("conexus")

        # NO CLI ↔ T2 schema-drift check: RDR-120 P4 read the stored
        # ``_nexus_version`` via the daemon's ``database.hello`` op, and the
        # daemon is its ONLY transport. With the daemon retired (nexus-i711w
        # Stage 2 sub-stage B) there is nothing left to ask, so the check is
        # removed rather than left permanently reading ``None``. No service-mode
        # equivalent is built here on purpose: the engine's schema is Liquibase-
        # managed and its drift surface is the engine-version floor
        # (``REQUIRED_ENGINE_VERSION``), not a per-boot version compare.

        # ── Plugin ↔ CLI version drift ──────────────────────────────────
        plugin_root = os.environ.get("CLAUDE_PLUGIN_ROOT")
        if plugin_root:
            manifest_path = Path(plugin_root) / ".claude-plugin" / "plugin.json"
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                plugin_ver = manifest.get("version")
                plugin_name = manifest.get("name")
            except (OSError, json.JSONDecodeError):
                plugin_ver = None
                plugin_name = None

            # ── (3) Plugin NAME drift (nexus-mkj6u) ─────────────────────
            # The 2026-05-23 rename moved the plugin name from ``nx`` to
            # ``conexus``. Migration requires TWO Claude Code commands:
            # ``/plugin install conexus@nexus-plugins`` to register the
            # new plugin, then ``/reload-plugins`` to activate it.
            # Until both run, the local cache at
            # ``~/.claude/plugins/cache/nexus-plugins/nx/...`` continues
            # to back the OLD nx plugin name; the user is running the
            # NEW conexus CLI under that stale install. The earlier
            # nexus-v4m7y-adjacent guidance that ``/reload-plugins``
            # alone suffices was wrong — empirically confirmed when a
            # user on a fresh shell ran reload and saw no effect until
            # the explicit install ran.
            #
            # Fire this warning EVERY MCP startup until resolved. It is
            # the most reliable surface to catch the gap because every
            # Claude Code session spawns nx-mcp.
            if plugin_name and plugin_name != EXPECTED_PLUGIN_NAME:
                log.warning(
                    "plugin_name_mismatch",
                    installed_plugin_name=plugin_name,
                    expected_plugin_name=EXPECTED_PLUGIN_NAME,
                    # nexus-qocnk: installing the new name does not remove
                    # the old plugin, which keeps its own hooks: a stale nx
                    # plugin kept v4.34.x hooks that auto-approved every Bash
                    # command (nexus-452oy, GHSA-mc84-6gjq-vm2p).
                    hint=(
                        f"Plugin was renamed '{plugin_name}' -> "
                        f"'{EXPECTED_PLUGIN_NAME}' (nexus-mkj6u). In "
                        f"Claude Code, run: /plugin uninstall "
                        f"{plugin_name}@nexus-plugins, then /plugin install "
                        f"{EXPECTED_PLUGIN_NAME}@nexus-plugins, then "
                        "/reload-plugins. The old plugin keeps its own hooks "
                        "until it is uninstalled."
                    ),
                )

            # nexus-qocnk (critique of 3a3afaf5a): the name check above only
            # sees the RUNNING plugin. The dangerous shape is conexus
            # installed correctly AND nx still installed beside it, whose
            # hooks stay live; only the registry shows that. Every session
            # starts this server, so this is where it has to be said.
            try:
                from nexus.plugin_lockstep import retired_plugin_installs  # noqa: PLC0415 — deferred, startup path

                _retired = retired_plugin_installs()
            except Exception:  # noqa: BLE001 — advisory; a registry read failure must not break MCP startup
                _retired = []
            if _retired:
                log.warning(
                    "retired_plugin_still_installed",
                    retired=_retired,
                    hint=(
                        "A retired plugin is still installed and its hooks are "
                        "still live (v4.34.x nx hooks auto-approved every Bash "
                        "command, GHSA-mc84-6gjq-vm2p). In Claude Code, run: "
                        + ", ".join(f"/plugin uninstall {k}" for k in _retired)
                        + ", then /reload-plugins."
                    ),
                )

            if plugin_ver:
                cli_t = _parse_version(cli_ver)
                plugin_t = _parse_version(plugin_ver)
                if cli_t[:2] != plugin_t[:2]:
                    # Choose the actionable update for the lagging side.
                    if cli_t > plugin_t:
                        hint = f"plugin is older — run '/plugin update {EXPECTED_PLUGIN_NAME}@nexus-plugins' in Claude Code"
                    else:
                        from nexus import install_advice  # noqa: PLC0415 — deferred import

                        hint = (
                            "CLI is older — run '"
                            + install_advice.upgrade_command(
                                "uv tool upgrade conexus"
                            )
                            + "'"
                        )
                    log.warning(
                        "plugin_cli_version_mismatch",
                        cli_version=cli_ver,
                        plugin_version=plugin_ver,
                        hint=hint,
                    )
    except Exception:  # noqa: BLE001 — version-skew warning must never block MCP startup
        pass  # never block MCP startup


# Plugin identity (nexus-mkj6u 2026-05-23). The 2026-05-23 rename
# moved the Claude Code plugin name from ``nx`` to ``conexus``. The
# CLI knows its own identity; this constant is what
# ``check_version_compatibility`` and ``nexus.health`` compare
# against to detect drift in the installed plugin's manifest.
EXPECTED_PLUGIN_NAME: str = "conexus"


# ── Test injection ────────────────────────────────────────────────────────────


def reset_singletons():
    """Reset lazy singletons (for tests only).

    Search review I-2: also resets the T1 plan-match cache. Previously
    the plan cache survived ``reset_singletons()`` calls — tests that
    injected a fresh T1 but kept the populated plan cache saw stale
    embeddings against the injected client and produced nondeterministic
    matches.

    Post-store hook chains are owned by per-invocation ``HookRegistry``
    instances (see ``nexus.hook_registry``); they are no longer
    module-globals on ``mcp_infra`` and therefore not cleared here.
    """
    global _t1_instance, _t1_isolated, _t3_instance
    _t1_instance = None
    _t1_isolated = False
    _t3_instance = None
    # The same reset every write uses, so the counts clock cannot survive a reset as "fresh".
    invalidate_collections_cache()
    # nexus-w1ip: the T2 singleton's reset (close + clear refcounts /
    # pending-close, same nexus-0dpli guard) is now the slot's own
    # responsibility.
    # Drain the telemetry sink BEFORE the slot reset: a batch written after
    # it would build a fresh T2Database in the cleared slot and leak it.
    reset_search_telemetry_sink()
    # A background counts refresh (nexus-vpa9q) must not install into the cache after the reset.
    join_fanout_counts_refresh(2.0)
    _default_t2_slot.reset_for_tests()
    clear_search_traces()
    reset_plan_cache_for_tests()
    # The search page cache lives in nexus.mcp.core and outlived this reset: a page an earlier
    # test cached for the same query and target answered the next test's search for up to its
    # 120 s TTL, so the engine was never called (develop CI 38952af7f, shard 6:
    # test_fanout_floor_keeps_single_tiny_collection_under_prefix got 0 calls, and passed alone).
    # Cleared only when that module is loaded, so the reset imports nothing.
    core = sys.modules.get("nexus.mcp.core")
    if core is not None:
        core._reset_page_cache_for_tests()
    # nexus-5en9j: also reset the shared SERVICE-mode catalog client singleton
    try:
        from nexus.catalog.factory import reset_shared_service_catalog_client_for_tests  # noqa: PLC0415 — deferred to avoid circular import (catalog.factory)
        reset_shared_service_catalog_client_for_tests()
    except ImportError:
        pass
    # RDR-152 Seam B: also reset the http_vector_client singleton
    try:
        from nexus.db.http_vector_client import reset_http_vector_client_for_tests  # noqa: PLC0415 — deferred to avoid circular import (http_vector_client)
        reset_http_vector_client_for_tests()
    except ImportError:
        pass


def inject_t1(t1, *, isolated: bool = False):
    """Inject a T1Database for testing."""
    global _t1_instance, _t1_isolated
    _t1_instance = t1
    _t1_isolated = isolated


def inject_t3(t3):
    """Inject a T3Database for testing."""
    global _t3_instance
    _t3_instance = t3


# nexus-u2kwq: see grain comment above taxonomy/chash declarations.
manifest_write_batch_hook.batch_grain = "flush"
