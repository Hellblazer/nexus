# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""MCP core tools: search, store, memory, scratch, collections, plans.

53 registered tools + 13 demoted (plain functions, no @mcp.tool();
the ten operator_* functions were demoted at nexus-ivi4s). The
RDR-182 consent-gated ``forensics``/``remediate`` pair (nexus-ykzbj.10/.11)
was deleted at nexus-lgdel — the chash-rekey upgrade rung it steered
operators toward no longer exists. Three of the 53 are the deprecated plan_save,
plan_search and plan_delete aliases of the answer_plan_* tools (nexus-sby49.4).
"""
from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import functools
import hashlib
import json
import re
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Annotated, Any

import structlog
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from nexus.corpus import (
    CollectionNotRegisteredError,
    _refuse_placeholder_subject,
    collection_content_type,
    collection_model,
    collection_owner,
    resolve_corpus,
    store_read_scope,
    t3_collection_name,
    t3_collection_names_for_read,
)
from nexus.catalog.rows.legacy_names import is_conformant_collection_name, split_candidate_collection_name
from nexus.catalog.rows.resolve import embedding_model_for
from nexus.db.t2.records import ReplySpec
from nexus.db.t3 import verify_collection_deep
from nexus import sensitivity as _sensitivity  # reads go through the module so one test patch reaches every entry point
from nexus.label_quote import unquote_label  # nexus-o5vbo: a quoted corpus part names a label exactly
from nexus.sensitivity import ReadSensitivity, bound_to
from nexus.sensitive_output import (
    BADGE as _SENSITIVE_BADGE,
    chunk_row_facts as _chunk_row_facts,
    first_sensitive_owner as _first_sensitive_owner,
    hit_facts as _hit_facts,
    hit_is_sensitive as _hit_is_sensitive,
    mcp_output_posture as _mcp_output_posture,
    stub_line as _stub_line,
    withheld_note as _withheld_note,
)
from nexus.dt_pages import DT_PDF_KEY, is_dt_pdf, pages_line, pages_lines_for_rows
from nexus.filters import parse_where_str as _parse_where_str
from nexus.config import load_config
from nexus.hook_registry import HookRegistry as _HookRegistry, LockedHookRegistry as _LockedHookRegistry, install_default_hooks as _install_default_hooks
# RDR-215 Approach items 1 and 4: the tool-tier registration mechanism for
# ported Claude Code hooks. HOOK_TOOLS carries one entry per port, starting
# with hook_auto_approve (bead nexus-q02nx.4). See nexus/mcp/hooks.py's
# module docstring for the full contract.
from nexus.mcp._sdk_patches import apply_sdk_patches as _apply_sdk_patches
from nexus.mcp._server_version import server_version as _server_version
from nexus.mcp._tool_failure import fail as _fail
from nexus.mcp._tool_failure import is_failure
from nexus.mcp.answer_chunks import cap_chunks, harvest_chunks  # GH #1667
from nexus.lua_runtime import library as _procedure_library
from nexus.lua_runtime.runner import (
    PROCEDURE_ERRORS as _PROCEDURE_ERRORS,
    describe_error as _describe_procedure_error,
    run_procedure as _run_procedure,
)
from nexus.mcp.hooks import register_hook_tools as _register_hook_tools
from nexus.plans.evidence import EvidenceRequest
from nexus.mcp_infra import (
    catalog_auto_link as _catalog_auto_link,
    get_catalog as _get_catalog,
    get_collection_counts as _get_collection_counts,
    # nexus-bc7ps: the fan-out's name source is the LIVE projection (a
    # quarantine / dormant / disputed collection is gc machinery, never a
    # search target). It keeps the `_get_collection_names` alias because that
    # name is the routing seam the MCP tests monkeypatch to inject a corpus.
    get_fanout_counts as _get_fanout_counts,
    get_live_collection_names as _get_collection_names,
    get_recent_search_traces as _get_recent_search_traces,
    get_t1 as _get_t1,
    get_t3 as _get_t3,
    inject_t1 as _inject_t1,
    inject_t3 as _inject_t3,
    invalidate_collections_cache as _invalidate_collections_cache,
    list_collections_or_not_ready,
    record_search_trace as _record_search_trace,
    reset_singletons as _reset_singletons,
    ServiceNotReadyError as _ServiceNotReadyError,
    flush_search_telemetry_at_exit as _flush_search_telemetry_at_exit,
    search_taxonomy as _search_taxonomy,
    search_telemetry_sink as _search_telemetry_sink,
    warm_search_path_in_background as _warm_search_path_in_background,
    t2_ctx as _t2_ctx,
    t2_index_write as _t2_index_write,
)
# RDR-200 Phase 0 (nexus-5mft0.1): pure (prompt, schema) builders hoisted
# out of the operator_* tools below, callable by both the tool and (RDR-200
# Phase 1) the continuation path. operator_requests.py is a leaf module
# (no nexus-internal imports) so this import carries no cycle risk.
# _CHECK_EVIDENCE_ITEM_SCHEMA is re-exported at this module's scope so
# nexus.plans.bundle's existing `from nexus.mcp.core import
# _CHECK_EVIDENCE_ITEM_SCHEMA` keeps resolving unchanged.
from nexus.mcp.operator_requests import (
    _CHECK_EVIDENCE_ITEM_SCHEMA,
    build_aggregate_request,
    build_check_request,
    build_compare_request,
    build_extract_request,
    build_filter_request,
    build_generate_request,
    build_groupby_request,
    build_rank_request,
    build_summarize_request,
    build_verify_request,
)
from nexus.metadata_schema import ttl_listing_label
from nexus.ttl import parse_ttl
from nexus.tuple_directory import (
    DirectoryResolutionError,
    RECORD_LOOKUP_TIMEOUT_S,
    check_from_address_is_own,
    check_reply_target,
    default_reply_from,
    no_session_id_message,
    resolve_default_sender,
    resolve_env_session_id,
    identity_alias_lookup,
    identity_record_lookup,
    identity_session_lookup,
    resolve_send,
)
# RDR-211 Phase 1 Step 3 (bead nexus-rplay.11): the session's subscription
# set (tuple_subscribe/tuple_unsubscribe/tuple_subscriptions below) and the
# instance-mailbox takeover it owns. Imported as a module, not individual
# names, so the tools below read as `_subscriptions.<fn>` next to their
# `_t2_ctx`/`_get_t1` sibling helpers.
from nexus.mcp import _shown_chunks  # nexus-2k66t.6: short chunk ids on search hits
from nexus.supersession import superseded_note as _superseded_note  # nexus-2k66t.6
from nexus.mcp import setup_tools as _setup_tools
from nexus.mcp import subscriptions as _subscriptions
# RDR-211 Phase 1 Step 3 (bead nexus-rplay.10), rewritten under RDR-213:
# the channel capability declaration and the lifespan waiter, which
# announces mail references and never claims them -- imported as a module
# for the same reason as `_subscriptions` just above.
from nexus.mcp import channel as _channel
from nexus.mcp import identity_seam  # RDR-253 Step 3: the guarded seam to the identity lease (an import failure never reaches the server)

if TYPE_CHECKING:
    from nexus.db.t2 import T2Database
    from nexus.db.t2.http_memory_store import ReplacePutResult
    from nexus.plans.lifecycle_stream import LifecycleStream
    from nexus.plans.primary_evidence import NamedSourceResolution, PrimaryEvidence
    from nexus.plans.request_coverage import RequestCoverage
    from nexus.plans.reserved_stream import ReservedStream
    from nexus.plans.run_summary import RunSummaryRecorder

#: Module logger for MCP tool handlers (nexus-yttqr). Read-path handlers return a
#: string to the agent rather than raising; before returning an error they must
#: ALSO emit a structured server-side log so a dead backing service is diagnosable.
_log = structlog.get_logger(__name__)

#: Substrings that mark a backing-service-unreachable failure. When an MCP tool
#: error matches, the agent-facing return carries an actionable remediation hint
#: instead of a bare exception repr. Kept narrow (no bare "connect") to avoid
#: false-positive hints on unrelated errors that merely mention connecting
#: (review 2026-06-23): ``ConnectionError``/``TimeoutError`` instances are matched
#: by type below; these markers catch string-only wrappers (e.g. httpx).
_CONNECTION_ERROR_MARKERS = (
    "connection refused", "cannot connect", "broken pipe", "connection reset",
    "max retries", "timed out", "no route to host", "connection aborted",
)


def _mcp_tool_error(tool: str, e: Exception) -> str:
    """Log an MCP tool-handler exception structured, return an agent-facing string.

    nexus-yttqr: the ~22 handlers in this module historically ended with
    ``return f"Error: {e}"`` and emitted NO server-side log — a dead service gave
    the agent a bare repr and left nothing to diagnose. This helper logs the
    exception with ``exc_info`` (traceback stays server-side, never leaks into the
    return string) and enriches the returned message with a remediation hint when
    the failure looks like the backing service is unreachable.

    The unreachable-service hint is gated narrowly: ``ConnectionError`` /
    ``TimeoutError`` instances, or a marker substring. Bare ``OSError`` (which
    includes ``PermissionError`` / ``FileNotFoundError`` — realistic on a locked
    SQLite file, NOT a daemon-down condition) is deliberately NOT treated as a
    connection failure, to avoid a misleading "restart the daemon" hint.

    nexus-ngcpo Finding/(d): a ``SESSION_UNAUTHORIZED_MARKER`` (a T1 401 --
    the live MCP session's minted token is stale/revoked) previously fell
    through to the bare ``f"Error: {e}"`` return with no reconnect guidance,
    unlike ``commands/scratch.py``'s ``_clean_service_errors``, which already
    gives the CLI path an actionable "reconnect the conexus MCP/extension"
    hint for the exact same marker. Checked BEFORE the connection-error
    branch below since the two are mutually exclusive failure shapes (a 401
    is not a connection failure) and the marker text is specific enough
    (contains "unauthorized") that ordering does not matter in practice.

    nexus-fe96p: the guidance below used to assert, UNCONDITIONALLY, that a
    401 reaching this point meant the self-heal "found no fresh token to
    adopt" and therefore "the owner incarnation is gone or its refresh loop
    died". Measured false on 2026-09-01 (mcp.log, session 49d1c3ab): the
    heal DID adopt a fresh session token from the lease and the retry still
    401'd, because the retry itself (a separate defect, now fixed) was
    sending a stale bearer. The message now branches on the heal-outcome
    suffix ``HttpScratchStore`` threads into the exception text, rather than
    stating one inference as observed fact for every case.
    """
    text = str(e)

    # nexus-p2m1x.35: the engine's 503 boot_floor (it is up and finishing its migration) for any tool that ends here, however the
    # client raised it. One warning without a traceback, and the text an agent can act on.
    from nexus.collection_errors import boot_floor_error_from_exception  # noqa: PLC0415 — deferred: only the error path pays

    if (floor := boot_floor_error_from_exception(e, surface="mcp")) is not None:
        _log.warning(f"mcp_{tool}_boot_floor", error=str(floor))
        return _fail(f"Error: {floor}")

    # nexus-5rs3i: a service that is not answering is a state, not a fault in this tool, so it
    # logs one warning without a traceback. The text already says it is not an empty store and
    # points to `nx doctor`; the generic "may be unreachable" hint below would repeat it.
    if isinstance(e, _ServiceNotReadyError):
        _log.warning(f"mcp_{tool}_service_not_ready", error=text)
        return _fail(f"Error: {text}")

    # GH #1686: the engine's identity fence (not_owner, identity_token_required, ...) refused a write. It is the caller's
    # to read, not a fault in this tool or the service, so one warning without a traceback and the plain reason.
    import httpx  # noqa: PLC0415 — deferred: only the error path pays

    if isinstance(e, httpx.HTTPStatusError):
        from nexus.identity.refusal import identity_refusal  # noqa: PLC0415 — deferred: only the error path pays

        if (refusal := identity_refusal(e)) is not None:
            _log.warning(f"mcp_{tool}_identity_refused", error=refusal)
            return _fail(f"Error: {refusal}")

    _log.error(f"mcp_{tool}_failed", error=text, exc_info=True)

    from nexus.db.http_scratch_store import (  # noqa: PLC0415 — deferred import; only paid on the (rare) error path
        HEAL_ADOPTED_SUFFIX,
        HEAL_DECLINED_SUFFIX,
        HEAL_RECOVERED_SUFFIX,
        HEAL_REMINT_SUFFIX,
        SESSION_UNAUTHORIZED_MARKER,
    )

    if SESSION_UNAUTHORIZED_MARKER in text:
        if HEAL_RECOVERED_SUFFIX in text:
            return (
                _fail(f"Error: {text}\n"
                "The borrowed T1 (scratch) session token was revoked (its owner "
                "exited), and this process re-minted its own token for the "
                "session -- the retry on the fresh token still "
                "failed authorization, so the token was not the cause. Reconnect "
                "the conexus MCP/extension; if the same failure recurs "
                "immediately, the service-side auth state needs direct "
                "investigation.")
            )
        if HEAL_ADOPTED_SUFFIX in text:
            return (
                _fail(f"Error: {text}\n"
                "The MCP session's T1 (scratch) session token had rotated, and "
                "the automatic self-heal DID adopt a fresh token "
                "and retry — the retry itself still failed authorization. The "
                "owner incarnation and its refresh loop are NOT implicated; a "
                "session token adopted but the request still failed "
                "authorization. Reconnect the conexus MCP/extension so the "
                "store is rebuilt from scratch; if the same failure recurs "
                "immediately after reconnecting, the service-side auth state "
                "needs direct investigation.")
            )
        if HEAL_REMINT_SUFFIX in text:
            return (
                _fail(f"Error: {text}\n"
                "The session-lease self-heal found nothing "
                "fresher, but the data-token re-mint DID mint a "
                "fresh bearer and retried — the retry still failed "
                "authorization. With the bearer freshly minted, the SESSION "
                "token in the lease is the likely stale credential (its owner "
                "may be gone or its refresh loop stopped — an inference, not "
                "an observation). Reconnect the conexus MCP/extension so a "
                "fresh session-scoped token is minted; a bare CLI self-heals "
                "on its next invocation.")
            )
        if HEAL_DECLINED_SUFFIX in text:
            return (
                _fail(f"Error: {text}\n"
                "The MCP session's T1 (scratch) session token is no longer valid, "
                "AND the automatic self-heal already failed: on this 401 the store "
                "re-read the owner-republished session lease and found no fresh "
                "token to adopt. "
                "That means the token's owner incarnation is gone or its refresh "
                "loop died — reconnect the conexus MCP/extension so a fresh "
                "session-scoped token is minted. A bare CLI self-heals on its "
                "next invocation; a live MCP session can adopt a rotated token "
                "from the lease but cannot MINT one mid-conversation.")
            )
        # No heal-outcome suffix present (an older/hand-built exception
        # string) — fall back to the stage-agnostic guidance rather than
        # guessing which case applies.
        return (
            _fail(f"Error: {text}\n"
            "The MCP session's T1 (scratch) session token is no longer valid. "
            "Reconnect the conexus MCP/extension so a fresh session-scoped "
            "token is minted. A bare CLI self-heals on its next invocation; a "
            "live MCP session can adopt a rotated token from the lease but "
            "cannot MINT one mid-conversation.")
        )
    if isinstance(e, (ConnectionError, TimeoutError)) or any(
        m in text.lower() for m in _CONNECTION_ERROR_MARKERS
    ):
        return (
            _fail(f"Error: {text}\n"
            "The nexus backing service may be unreachable — check the daemon is "
            "running with `nx doctor` (and `nx daemon service status`).")
        )
    if tool.startswith("tuple_"):
        from nexus.db.t2.http_tuple_store import UnknownSubspaceError  # noqa: PLC0415 — only on the error path

        if isinstance(e, UnknownSubspaceError):
            # nexus-3ceda.7: the probe battery's one stuck case. Told only the engine's text, an
            # agent reached for a tool that does not exist (3 runs of 3).
            return _fail(
                f"Error: {text}\n"
                "Call tuple_registry to list the registered subspace templates, then use a subspace that matches one."
            )
    return _fail(f"Error: {text}")


#: Generous backstop for an assembled MCP text result (nexus-2xjge audit).
#: Claude Code 2.1.91's harness-side ``_meta.maxResultSizeChars`` truncates
#: SILENTLY (no marker, house doctrine forbids that — see the bead), so this
#: module caps explicitly instead, with a visible trailing marker.
#:
#: Basis: none of this module's paginated text tools clamp the caller-
#: supplied ``limit`` (or, for ``store_list(docs=True)``/``memory_search``/
#: ``answer_plan_search``, some fetch the FULL matching set before any pagination
#: at all) — and the audit found the backing pgvector engine does not
#: either: ``PgVectorRepository#searchWithTokens``'s own javadoc states "No
#: upper bound is applied to nResults by design: the result-size caps the
#: Chroma path enforces ... fall away with pgvector." So ``MAX_QUERY_
#: RESULTS`` (300) — the value CLAUDE.md and this module's own comments
#: elsewhere document as the paging ceiling — is a ChromaDB-era quota that
#: no longer reaches the live query path; a caller-supplied ``limit`` can
#: scale a response arbitrarily. Value: a 300-row conceptual page x ~500
#: chars/row (the largest observed per-row shape, ``query()``'s bib-
#: enriched document block) ~= 150_000 chars; rounded up with real headroom
#: to 250_000 so no realistic paged response is ever touched.
_TEXT_RESULT_CAP_CHARS = 250_000


def _cap_text_result(text: str, tool: str, cap: "int | None" = None) -> str:
    """Truncate an assembled MCP text result WITH a visible trailing marker.

    House doctrine forbids silent truncation (nexus-2xjge): never returns
    something that merely LOOKS complete. The marker is unconditionally the
    last thing in the returned string — never prepended — so it can never
    be mistaken for part of the result and never collides with a leading-
    marker contract elsewhere (e.g. ``nx_answer``'s budget-exhaustion
    prefix, which callers key on via ``str.startswith``).

    ``cap`` defaults to ``None`` and is resolved against the *module*
    global ``_TEXT_RESULT_CAP_CHARS`` INSIDE the function body (not as a
    bound default parameter) so a test can ``monkeypatch.setattr(core,
    "_TEXT_RESULT_CAP_CHARS", N)`` and have it take effect immediately.
    """
    if cap is None:
        cap = _TEXT_RESULT_CAP_CHARS
    if len(text) <= cap:
        return text
    dropped = len(text) - cap
    return (
        f"{text[:cap]}"
        f"\n\n[{tool}: result capped at {cap} chars; {dropped} chars "
        f"dropped — narrow the query, lower limit, or page with offset=...]"
    )


#: Process-local HookRegistry constructed at MCP-server startup.
#: The MCP server is a long-running entry point — the registry's
#: lifecycle matches the server process. ``install_default_hooks``
#: wires the load-bearing default consumers (chash, taxonomy, manifest,
#: aspect-extraction).
#: LOCKED since nexus-dgvsz. Until the sync-tool offload, every sync
#: ``@mcp.tool()`` body ran on the one event-loop thread with no await point
#: inside it, so two store_put calls could not interleave and an unlocked
#: registry here was safe by construction. The offload runs those bodies on
#: real threads, which makes concurrent fires of the SAME hook reachable --
#: including the manifest hook's ``_sweep_superseded_vectors``, whose
#: client-side read-modify-write TOCTOU is the live hazard
#: :class:`LockedHookRegistry` documents (nexus-11gh6 / nexus-wxjr6) and the
#: reason the bulk indexer already wraps its own registry the same way.
#: Per-hook locks, so unrelated hooks never wait on each other and a
#: zero-match fire takes no lock at all.
_hooks = _LockedHookRegistry(_HookRegistry())
_install_default_hooks(_hooks)

# ── T1 session lifecycle (RDR-105 P4 → RDR-155 P4b) ─────────────────────────
#
# RDR-155 P4b: the chroma-backed T1 branches (env-inherit, isolated
# skip-spawn, owned spawn+publish — the former Branches 1-3) are retired
# with the chroma substrate. RDR-158 P3 (nexus-7bomn) then retired the
# non-service tail as well: Branch 0 — the SERVICE-backed T1 session path
# (mint / borrow / inherit a session token against the storage service) —
# is the ONLY path; a stranded =sqlite export hard-errors at the lifespan's
# validation call. NX_T1_ISOLATED is retired outright (nexus-4lkmz, T1 is
# PG-only) — setting it now hard-fails in nexus.db.t1, no opt-out.
#
# Cleanup is idempotent across three sites: the lifespan async finally
# (HTTP/SSE clean exit + clean stdin EOF on stdio), _sigterm_handler
# (stdio SIGTERM where anyio does not install a SIGTERM handler), and
# atexit (belt-and-braces). _SHUTDOWN_IN_FLIGHT prevents re-entry from
# a signal handler that interrupted an in-flight teardown.

import os as _os

#: nexus-5daww: module-scope state for the SERVICE-backed T1 session minted
#: by the lifespan Branch 0 (Postgres-service path). Populated with
#: ``{"session_id": ...}`` right after a successful mint, cleared by
#: :func:`_t1_session_shutdown`. Exists so the SIGTERM / atexit path
#: (which cannot resume the paused lifespan generator past its ``yield``)
#: can still revoke the minted token and clear its lease file instead of
#: leaking both.
_OWNED_T1_SESSION: dict[str, Any] = {}

#: nexus-k9sec: module-scope state for a T1 session this process BORROWED
#: (USE_LEASED, the mint-race loser, a deferred mint that found a fresh
#: lease, a handoff that borrowed) -- the counterpart of ``_OWNED_T1_SESSION``.
#: Keys: ``session_id``, ``config_dir``, ``loop`` (the lifespan's event loop,
#: for scheduling the refresh task from a tool worker thread once the
#: borrower recovers as owner). Empty for the owner, for an inherited-token
#: subprocess, and for a process with no resolvable session. Only a process
#: named here or in ``_OWNED_T1_SESSION`` may re-mint
#: (:func:`_recover_t1_session`); teardown keys on ``_OWNED_T1_SESSION`` alone,
#: so a borrower can neither revoke nor clear what it does not own.
_BORROWED_T1_SESSION: dict[str, Any] = {}

#: nexus-k9sec: every token THIS process minted for a session it owns,
#: ``{session_id: {token, ...}}`` (the mint, each refresh rotation, each
#: recovery mint). Teardown compares the published lease against this set, not
#: against ``NX_T1_SESSION``: the store's own 401 self-heal exports an adopted
#: lease token into that variable, so a displaced owner's env would already
#: name its successor's token and the comparison would pass for the wrong
#: reason. A token adopted from a sibling is deliberately NOT recorded.
_OWNED_T1_MINTED: dict[str, set[str]] = {}


def _note_t1_minted(session_id: str, token: str) -> None:
    """Record *token* as minted by this process for *session_id* (see
    :data:`_OWNED_T1_MINTED`)."""
    with _T1_ROLE_LOCK:
        _OWNED_T1_MINTED.setdefault(session_id, set()).add(token)


#: nexus-k9sec: guards the moves between the two role dicts above. A recovery
#: commits "I own this session now" only while its borrower record is still
#: there, and a handoff drops both records, and the two must not interleave
#: (a recovery for the OLD session finishing after the handoff cleared the
#: roles would otherwise set ownership of a session this process left).
#: Held for dict operations only, never across I/O.
_T1_ROLE_LOCK = threading.Lock()

#: nexus-k9sec: wall-clock budget for a recovery's mint-lock wait. The recovery
#: runs inside a tool call on a worker thread; a sibling recoverer holding the
#: flock through a slow mint must not wedge it.
_T1_BORROWER_RECOVERY_DEADLINE_S: float = 10.0

#: nexus-k9sec: per-session recovery bookkeeping,
#: ``{session_id: {"next_at": monotonic, "mints": [monotonic, ...]}}``. A
#: failed or completed recovery mint starts a cooldown of
#: ``_T1_RECOVERY_COOLDOWN_S`` before the next attempt, so a failing engine
#: costs one flock wait plus one mint round trip per cooldown rather than per
#: T1 call, and two processes that each think the other's token is dead cannot
#: rotate each other faster than once per cooldown. At most
#: ``_T1_RECOVERY_MAX_MINTS`` recovery mints per ``_T1_RECOVERY_WINDOW_S``:
#: the ping-pong bound.
_T1_RECOVERY_STATE: dict[str, dict[str, Any]] = {}
_T1_RECOVERY_COOLDOWN_S: float = 30.0
_T1_RECOVERY_MAX_MINTS: int = 3
_T1_RECOVERY_WINDOW_S: float = 600.0

#: Sticky flag set by :func:`_t1_shutdown` on first entry so a
#: signal arriving mid-cleanup (the production stdin-EOF + SIGTERM
#: race that produced spurious ``mcp_server_crashed`` events on every
#: clean shutdown post-4.12.0) can short-circuit instead of racing
#: the in-flight teardown. Once set, never cleared: shutdown is
#: one-shot per process.
_SHUTDOWN_IN_FLIGHT: bool = False

#: nexus-ngcpo Finding 1: the running Branch-0 (SERVICE-backed) T1 session
#: TOKEN refresh task -- Branch 0's counterpart to ``_T1_HEARTBEAT_TASK``
#: above. Created right after a successful mint (never for a
#: borrowed/inherited session -- see the borrow-path commentary in
#: ``_t1_lifespan`` for why only the minting OWNER ever refreshes),
#: cancelled in Branch 0's own ``finally`` BEFORE the session is closed
#: (mirrors the RDR-129 early-stop ordering already used for
#: ``_T1_HEARTBEAT_TASK``). ``None`` when no owned SERVICE session is live.
_T1_SESSION_REFRESH_TASK: Any = None

#: nexus-ngcpo: fraction of the minted token's ACTUAL TTL (from the mint
#: response's ``expires_in_seconds``, not an assumed constant) at which
#: Branch 0 proactively re-mints its own session token. Refreshing at half
#: the TTL gives a full half-TTL safety margin: even a single missed tick
#: (a transient service blip) still leaves an entire half-TTL window to
#: retry before the OLD token would actually expire.
_T1_SESSION_REFRESH_FRACTION: float = 0.5

#: Floor on the computed refresh interval so a very short token TTL (test
#: fixtures, or a future low-TTL server config) can never drive a
#: pathologically tight refresh loop. No ceiling is needed -- even the
#: server's 24h default TTL only yields a 12h interval.
_T1_SESSION_REFRESH_MIN_INTERVAL_S: float = 5.0

#: Defensive fallback TTL (seconds) used to size the refresh interval if a
#: mint response is somehow missing ``expires_in_seconds``. Mirrors the
#: service's ``SessionTokenHandler.DEFAULT_TTL_SECONDS`` (24h) and
#: ``nexus.db.t1._T1_SESSION_LEASE_DEFAULT_TTL_SECONDS``.
_T1_SESSION_DEFAULT_TTL_SECONDS: float = 86_400.0

#: nexus-brw1s (GH #1405, field report stevengharris): Branch 0's deferred-mint
#: state. Non-empty iff the storage service was unreachable when the lifespan
#: tried to mint the T1 session token — in which case the server STARTS ANYWAY
#: (the old behavior raised, the RuntimeError escaped the stdio TaskGroup, the
#: whole MCP server died, and Claude Code cached the dead connection for the
#: session's entire lifetime: every nexus tool gone because a SCRATCH
#: precondition failed). Keys: session_id, config_dir, loop (the lifespan's
#: event loop, for scheduling the refresh task from a tool worker thread).
#: Cleared on successful deferred mint or lifespan exit.
_DEFERRED_T1_MINT: dict[str, Any] = {}


def _start_t1_refresh_task(session_id: str, interval: float) -> None:
    """Create the refresh task on the CURRENT loop (module-level so the
    deferred-mint hook can schedule it via ``call_soon_threadsafe``)."""
    import asyncio  # noqa: PLC0415 — stdlib, branch-local

    global _T1_SESSION_REFRESH_TASK
    _T1_SESSION_REFRESH_TASK = asyncio.create_task(
        _t1_session_refresh_loop(session_id, interval)
    )


def _arm_t1_recovery() -> None:
    """Attach the recovery hook to the T1 store (nexus-k9sec). Armed whenever
    this process holds a session, as owner or borrower."""
    from nexus import mcp_infra  # noqa: PLC0415 — deferred to avoid import cycle at module load

    mcp_infra.set_t1_session_recovery_hook(_recover_t1_session)


def _note_t1_borrowed(session_id: str, config_dir: Any, loop: Any) -> None:
    """Record that this process bound T1 by BORROWING *session_id*'s lease
    (nexus-k9sec) and arm the recovery hook, so a 401 from the owner's
    revoked token re-mints instead of leaving T1 dead for the session."""
    with _T1_ROLE_LOCK:
        _BORROWED_T1_SESSION.clear()
        _BORROWED_T1_SESSION.update(session_id=session_id, config_dir=config_dir, loop=loop)
    _arm_t1_recovery()


def _clear_t1_borrowed() -> None:
    """Drop the borrower state and disarm the recovery hook (teardown, and a
    handoff that moves this process off the borrowed session)."""
    from nexus import mcp_infra  # noqa: PLC0415 — deferred to avoid import cycle at module load

    with _T1_ROLE_LOCK:
        _BORROWED_T1_SESSION.clear()
    mcp_infra.set_t1_session_recovery_hook(None)


def _recover_t1_session(session_id: str, dead_token: str) -> str | None:
    """This process's T1 token was rejected (HTTP 401): recover, or decline.

    nexus-k9sec (Sam's decision B, 2026-09-29). A process that bound T1 by
    borrowing the owner's lease shares the owner's token. The owner's teardown
    clears the lease and revokes the token (``POST /v1/sessions/close`` deletes
    the ``session_tokens`` row), so the borrower's next call is a 401
    (``AuthFilter`` ``session_not_minted``; the body is the same
    ``{"error":"unauthorized"}`` for every cause, so no client can tell) and,
    before this, T1 stayed dead for the rest of the session -- the
    /mcp-reconnect overlap's survivor lost scratch, and a crashed owner's lease
    kept naming a dead token.

    The process re-mints its own token for the SAME session id through the
    existing mint flock (:func:`nexus.db.t1._lock_guarded_mint_or_borrow`, with
    ``stale_token`` so a crashed owner's still-fresh lease is not re-adopted).
    A BORROWER that minted becomes the owner: ``_OWNED_T1_SESSION`` is set, its
    lease is published (inside the helper), the refresh loop starts, and its
    own teardown revokes and clears via :func:`_t1_session_shutdown`. If a
    sibling recoverer got there first, the caller adopts the sibling's fresh
    lease and keeps its role -- the single-minter rule holds, so N recoverers
    of one departed owner mint once.

    An OWNER recovers too: a 401 can reach a live owner (its token expired
    before its refresh tick, or a late or failed lease publish let a borrower
    displace it), and the displaced ex-owner's later revoke-by-session-id
    would otherwise kill the successor with no way back. The owner re-mints
    under the same flock and keeps its refresh loop.

    Bounded, because a 401 does not prove the token was the cause and two
    processes that each think the other's token is dead would otherwise rotate
    each other without end: a cooldown after every recovery mint, failed or
    completed (``_T1_RECOVERY_COOLDOWN_S``), and a cap on recovery mints per
    window (``_T1_RECOVERY_MAX_MINTS``). ``HttpScratchStore`` adds its own
    latch for a recovered token that still 401s. What remains: a live owner
    displaced by a borrower is displaced, and the two settle on whichever
    minted last (the other adopts that lease on its next 401); teardown
    revokes and clears only when the published lease still names the exiting
    owner's own token.

    Called from ``HttpScratchStore`` after the lease re-read and the bearer
    re-mint have both failed to cure the 401, on the calling tool's worker
    thread, at most once per failed request. Returns the token to adopt, or
    ``None`` to let the 401 stand: no session held for *session_id*, shutting
    down, inside the cooldown or over the cap, or the mint failed (logged).

    Rows: a revoke does NOT hide the session's scratch rows from a new token
    for the same id (they are keyed by tenant and session id, not by token;
    measured against the real engine). The owner's clean exit no longer
    deletes them either, so a recovering borrower inherits the pad. Nothing
    here migrates rows.
    """
    owner = _OWNED_T1_SESSION.get("session_id") == session_id
    state = dict(_BORROWED_T1_SESSION)
    if owner:
        # A rotation we did not see (the refresh loop, an earlier recovery):
        # hand back the live token when it differs from the rejected one.
        current = _os.environ.get("NX_T1_SESSION", "").strip()
        if current and current != dead_token:
            return current
    elif not state or state.get("session_id") != session_id:
        return None
    if _SHUTDOWN_IN_FLIGHT:
        return None

    now = time.monotonic()
    record = _T1_RECOVERY_STATE.setdefault(session_id, {"next_at": 0.0, "mints": []})
    record["mints"] = [t for t in record["mints"] if now - t < _T1_RECOVERY_WINDOW_S]
    if len(record["mints"]) >= _T1_RECOVERY_MAX_MINTS:
        _log.error(
            "t1_recovery_cap_reached", session_id=session_id,
            max_mints=_T1_RECOVERY_MAX_MINTS, window_s=_T1_RECOVERY_WINDOW_S,
        )
        return None
    if now < record["next_at"]:
        _log.info("t1_recovery_cooling_down", session_id=session_id, wait_s=round(record["next_at"] - now, 1))
        return None

    import nexus.config as _nexus_config  # noqa: PLC0415 — module attribute, not a by-value import (nexus-78blw ratchet)
    from nexus.db.t1 import (  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
        _lock_guarded_mint_or_borrow,
        clear_t1_session_lease_if_matches,
    )

    config_dir = _nexus_config.nexus_config_dir() if owner else state["config_dir"]
    _log.warning("t1_recovery_start", session_id=session_id, role="owner" if owner else "borrower")
    try:
        token, minted, mint_ttl = _lock_guarded_mint_or_borrow(
            session_id, config_dir,
            context="session recovery mint",
            deadline=time.monotonic() + _T1_BORROWER_RECOVERY_DEADLINE_S,
            stale_token=dead_token,
        )
    except Exception as exc:  # noqa: BLE001 — one attempt per cooldown; the caller's 401 stands
        record["next_at"] = time.monotonic() + _T1_RECOVERY_COOLDOWN_S
        _log.warning("t1_recovery_failed", session_id=session_id, error=str(exc))
        return None

    if not minted:
        # A sibling recoverer won the flock and published a fresh lease.
        if _os.environ.get("NX_T1_SESSION_ID", "").strip() == session_id:
            _os.environ["NX_T1_SESSION"] = token
        _log.info("t1_recovery_adopted_sibling_lease", session_id=session_id)
        return token

    became_owner = False
    with _T1_ROLE_LOCK:
        still_held = (
            _OWNED_T1_SESSION.get("session_id") == session_id
            if owner else _BORROWED_T1_SESSION.get("session_id") == session_id
        )
        if not _SHUTDOWN_IN_FLIGHT and still_held:
            # Env first, ownership second: a concurrent recovery that sees
            # ownership reads the live token from the env.
            _os.environ["NX_T1_SESSION"] = token
            _os.environ["NX_T1_SESSION_ID"] = session_id
            _OWNED_T1_MINTED.setdefault(session_id, set()).add(token)
            if not owner:
                _OWNED_T1_SESSION["session_id"] = session_id
                _BORROWED_T1_SESSION.clear()
                became_owner = True
            committed = True
        else:
            committed = False
    record["next_at"] = time.monotonic() + _T1_RECOVERY_COOLDOWN_S
    if not committed:
        # Teardown, or a handoff off this session, ran while the mint was in
        # flight: owning it now would set ownership after the revoke already
        # ran (the nexus-5daww leak class). Withdraw the lease we just
        # published; the token itself ages out on its TTL, the same backstop
        # the deferred-mint sentinel above relies on.
        _log.warning("t1_recovery_abandoned", session_id=session_id)
        try:
            clear_t1_session_lease_if_matches(session_id, config_dir, token)
        except Exception as exc:  # noqa: BLE001 — best-effort withdrawal
            _log.warning("t1_recovery_lease_withdraw_failed", session_id=session_id, error=str(exc))
        return None

    record["mints"].append(time.monotonic())
    if became_owner:
        ttl = mint_ttl if mint_ttl is not None else _T1_SESSION_DEFAULT_TTL_SECONDS
        interval = max(ttl * _T1_SESSION_REFRESH_FRACTION, _T1_SESSION_REFRESH_MIN_INTERVAL_S)
        try:
            state["loop"].call_soon_threadsafe(_start_t1_refresh_task, session_id, interval)
        except Exception as exc:  # noqa: BLE001 — refresh loss degrades to TTL expiry + 401 recovery, never fails a successful mint
            _log.warning("t1_recovery_refresh_not_scheduled", session_id=session_id, error=str(exc))
    _log.warning("t1_recovered", session_id=session_id, role="owner" if owner else "borrower->owner")
    return token


async def _end_borrowed_t1_lifespan() -> None:
    """Teardown for the lifespan branches that borrowed T1 (nexus-k9sec).

    Before recovery existed a borrower owned nothing, so these branches had no
    teardown. One that recovered is now the owner and must revoke and clear
    exactly as the minting branch does, through the same ``_OWNED_T1_SESSION``
    path. One that never recovered owns nothing and this is a no-op beyond
    dropping its borrower state."""
    _clear_t1_borrowed()
    if _OWNED_T1_SESSION:
        await _cancel_t1_session_refresh_task()
        _t1_shutdown()


class T1UnavailableThisProcessError(RuntimeError):
    """Raised (via the T1 pre-init hook) when this MCP process has no
    resolvable session id to bind a T1 session to.

    nexus-4lkmz decision 2 (LOCKED 2026-08-07): replaces the pre-fix
    behaviour of forcing ``NX_T1_ISOLATED=1`` — which, pre-retirement,
    silently handed this process a private in-process T1Database. That
    escape hatch is gone (T1 is PG-only); the honest replacement is a
    FAIL-LOUD, per-call, named error — never a shared identity (the
    nexus-rn3wo.1 security property this whole branch exists to
    preserve: an unresolvable-session MCP process must never be pulled
    into the SAME shared CLI-dedicated identity as every bare `nx
    scratch` invocation) and never a silent private store.

    Scoped to T1 ONLY, same "a T1-only failure must cost T1 only"
    posture as the deferred-mint hook above: every other nexus tool
    (search, memory, store, catalog) is unaffected, and the whole MCP
    server does not crash — only T1-touching calls raise, and every
    later call retries the same check (nothing is cached).
    """


#: The remedy half of the T1-unavailable error, split by host (nexus-wkjqm).
#: A server Claude Code started keeps the NX_SESSION_ID remedy. A server
#: Claude Desktop started (chat, Cowork; the account plugin's entry is not
#: editable, docs/desktop-deployment.md) cannot take it, so it is sent to
#: ``memory_put``; the variable stays for a self-configured server.
#: Each text is pinned by an equality test.
_T1_UNAVAILABLE_REMEDY_IN_CLAUDE_CODE: str = (
    "Remedy: set NX_SESSION_ID in this "
    "server's environment (the env block of its entry in the host's "
    "MCP configuration) to name the scratch scope, then restart the "
    "server; or run `nx doctor --check-t1`."
)
_T1_UNAVAILABLE_REMEDY_OUTSIDE_CLAUDE_CODE: str = (
    "Remedy: a Nexus server started by Claude Desktop (chat or Cowork) has "
    "no T1 scratch; use memory_put with a ttl for notes that carry across "
    "turns. A self-configured server can set NX_SESSION_ID to a UUID in "
    "its entry's environment, then restart; or run `nx doctor --check-t1`."
)


def _raise_t1_unavailable_this_process() -> None:
    """Pre-init hook body for the no-resolvable-session-id case.

    Registered by :func:`_t1_lifespan` Branch 0 in place of the retired
    ``NX_T1_ISOLATED=1`` force. Raises unconditionally — there is no
    mint to retry, since without a resolvable session id there is
    nothing to mint a token FOR (minting a shared "unknown" row would
    let concurrent unresolvable-session MCPs collide on the (tenant,
    session_id) UPSERT, each invalidating the other's token — the same
    hazard the surrounding code already documents).
    """
    from nexus.session import started_by_claude_code  # noqa: PLC0415 — deferred for startup cost; rare/branch-local failure path

    raise T1UnavailableThisProcessError(
        "T1 unavailable this process: no resolvable session id for this "
        "MCP server instance (neither NX_SESSION_ID nor "
        "CLAUDE_CODE_SESSION_ID resolved one, and no Claude ancestor's "
        "identity token file names one). This affects T1 scratch "
        "only — every other nexus tool (search, memory, store, catalog) "
        "is unaffected. A sub-agent that inherited a LIVE minted token "
        "from its parent is unaffected too (checked before this hook "
        "would ever be consulted). "
        + (
            _T1_UNAVAILABLE_REMEDY_IN_CLAUDE_CODE
            if started_by_claude_code()
            else _T1_UNAVAILABLE_REMEDY_OUTSIDE_CLAUDE_CODE
        )
    )


def _retry_deferred_t1_mint() -> None:
    """Complete a startup-deferred T1 session mint, on first T1 use.

    nexus-brw1s: registered with :func:`nexus.mcp_infra.set_t1_pre_init_hook`
    by the lifespan when the startup mint failed; runs in a tool worker thread
    under ``mcp_infra``'s T1 lock, BEFORE the T1 handle is first constructed.

    Success: the same flock-guarded mint-or-borrow the lifespan uses (so a
    concurrent recoverer's fresh lease is borrowed, never rotated — the
    nexus-jwqjm race discipline holds on this path too), the same env vars,
    the same ownership bookkeeping, and the refresh task scheduled onto the
    lifespan's loop from this thread. The hook then unregisters itself; the
    session behaves as if the mint had succeeded at startup.

    Failure: an actionable per-call error. Nothing is cached and the hook
    stays registered, so every subsequent T1-touching call retries — the walk
    to recovery is "start the service", not "restart your Claude session".
    Phase E require-minted is intact: there is still no bare-id fallback and
    no CLI-dedicated identity sharing; T1 is simply unavailable, loudly, per
    call, while every non-T1 tool keeps working.
    """
    state = dict(_DEFERRED_T1_MINT)
    if not state:
        return  # completed by a concurrent call while we waited on the lock
    _log = structlog.get_logger(__name__)
    from nexus.db.t1 import _lock_guarded_mint_or_borrow  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

    session_id = state["session_id"]
    try:
        token, minted_fresh, mint_ttl = _lock_guarded_mint_or_borrow(
            session_id, state["config_dir"]
        )
    except Exception as exc:
        _log.warning(
            "t1_deferred_mint_retry_failed", session_id=session_id, error=str(exc)
        )
        raise RuntimeError(
            "T1 scratch is unavailable: the storage service could not mint a "
            f"session token ({exc}). Start it (`nx daemon service start`) and "
            "retry — this failure affects T1 scratch only."
        ) from exc

    if not _DEFERRED_T1_MINT:
        # Shutdown sentinel (code review LOW-1): the lifespan finally CLEARED
        # the deferred state while this mint was in flight — the session is
        # tearing down. Committing now would set ownership AFTER the revoke
        # already ran (the nexus-5daww token-leak class) and schedule a refresh
        # task past its cancel. Abort instead: raise so get_t1() caches
        # nothing and constructs nothing (constructing env-less here would
        # route into the shared CLI-dedicated identity). The just-minted token
        # is left to the service's 24h TTL sweep — the same best-effort
        # backstop every other leaked-token path already relies on.
        _log.warning(
            "t1_deferred_mint_completed_after_shutdown", session_id=session_id
        )
        raise RuntimeError(
            "T1 session mint completed during MCP shutdown; discarding — the "
            "session is ending."
        )
    _os.environ["NX_T1_SESSION"] = token
    _os.environ["NX_T1_SESSION_ID"] = session_id
    if minted_fresh:
        _OWNED_T1_SESSION["session_id"] = session_id
        ttl = mint_ttl if mint_ttl is not None else _T1_SESSION_DEFAULT_TTL_SECONDS
        interval = max(
            ttl * _T1_SESSION_REFRESH_FRACTION, _T1_SESSION_REFRESH_MIN_INTERVAL_S
        )
        loop = state.get("loop")
        try:
            loop.call_soon_threadsafe(_start_t1_refresh_task, session_id, interval)
        except Exception as exc:  # noqa: BLE001 — refresh loss degrades to TTL expiry + 401 self-heal, never fails a successful mint
            _log.warning(
                "t1_deferred_mint_refresh_not_scheduled",
                session_id=session_id,
                error=str(exc),
            )
        _note_t1_minted(session_id, token)
        _arm_t1_recovery()
        _log.info("t1_session_isolation_minted", session_id=session_id, deferred=True)
    else:
        _note_t1_borrowed(session_id, state["config_dir"], state.get("loop"))
        _log.info("t1_session_leased_after_deferred_mint", session_id=session_id)

    _DEFERRED_T1_MINT.clear()
    from nexus import mcp_infra  # noqa: PLC0415 — deferred to avoid import cycle at module load

    mcp_infra.set_t1_pre_init_hook(None)
    # nexus-zl1jv: the lifespan skipped the channel waiter while this mint was
    # deferred; start it now, on the event loop (where the lifespan starts it),
    # after the T1 call that completed the mint has returned. Without this a
    # session that started with the service down never gets channel push.
    try:
        _schedule_channel_waiter(state["loop"])
    except Exception as exc:  # noqa: BLE001 — the waiter is best-effort delivery; the drain hook is the floor
        _log.warning("channel_waiter_not_scheduled_after_deferred_mint", error=str(exc))


async def _t1_session_refresh_loop(session_id: str, interval: float) -> None:
    """Periodically re-mint Branch 0's OWN SERVICE-backed T1 session token.

    nexus-ngcpo Finding 1: Branch 0 previously minted a session token ONCE
    at MCP startup (``HttpTokenStore.start_session``) and never again. The
    server's default token TTL is 24h (``SessionTokenHandler.
    DEFAULT_TTL_SECONDS``); any session alive past that wall-clock boundary
    -- a long dev session, a scheduled/cron agent (the ``schedule`` skill),
    a laptop-sleep-preserved session -- would have every subsequent T1
    put/get/search/list start 401ing for the rest of the process, with no
    self-heal on this path (contrast the CLI-dedicated path's
    ``_CliDedicatedScratchStore``, which retries once on a 401). This loop
    is the fix: mirrors Branch 3's ``_t1_heartbeat_loop`` re-assert pattern
    (RDR-149 P4), adapted to a token mint instead of a lease re-stamp.

    Re-minting is safe here SPECIFICALLY because this loop only ever
    re-mints the session id THIS process itself minted and recorded into
    ``_OWNED_T1_SESSION`` (started immediately after that mint, in the
    caller) -- never a borrowed/inherited session id. Re-minting a session
    id this process does NOT own would rotate (``HttpTokenStore.
    start_session`` is ``ON CONFLICT DO UPDATE``) another owner's live
    token out from under it -- exactly the hazard the nexus-5daww
    commentary elsewhere in this module documents at length. A borrow-path
    reader (the lease self-check below) does not start this loop AT
    STARTUP, both because it does not own the session and because two
    processes independently re-minting the SAME session id would race each
    other's mint.

    nexus-k9sec: a borrower whose owner exited becomes the owner
    (:func:`_recover_t1_session`) and starts this loop then, from the
    recovery's own mint under the mint flock; at that point ``_OWNED_T1_SESSION``
    names the id and the paragraph above holds for it too. Every token this
    loop mints is recorded in ``_OWNED_T1_MINTED`` so teardown can tell the
    lease is still this process's.

    Also republishes the lease file with the fresh token + a fresh expiry
    (nexus-ngcpo Finding 2/3) so sibling/detached readers -- the SessionEnd
    hook, a nested MCP that resolves the same session id -- keep seeing a
    live, borrowable lease for as long as this owner keeps refreshing. The
    "recovery" case (Finding 3: a lease nobody is refreshing any more) is
    therefore only ever reached once refreshing has ACTUALLY stopped, i.e.
    this owner process has died -- see ``read_t1_session_lease``'s
    freshness check and the borrow-path commentary below for how a
    subsequent reader detects that and mints fresh instead of borrowing a
    lease no one is maintaining.

    A tick that raises (a transient mint failure / network blip) is logged
    at warning and the loop continues -- one missed refresh still leaves
    roughly half the TTL as a safety margin before the OLD token actually
    expires. Only cancellation (clean shutdown, see
    ``_cancel_t1_session_refresh_task``) stops the loop.
    """
    import asyncio  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

    import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
    _rf_log = structlog.get_logger("nexus.mcp.core")
    while True:
        await asyncio.sleep(interval)
        try:
            from nexus.db.t2.http_token_store import HttpTokenStore  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
            with HttpTokenStore(prefer_data_token=True) as _ts:  # nexus-maf9l: armed boxes mint sessions with the data token
                _minted = _ts.start_session(session_id)
            _os.environ["NX_T1_SESSION"] = _minted["session_token"]
            _note_t1_minted(session_id, _minted["session_token"])
            try:
                from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
                from nexus.db.t1 import publish_t1_session_lease  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
                publish_t1_session_lease(
                    session_id,
                    _minted["session_token"],
                    nexus_config_dir(),
                    ttl_seconds=float(
                        _minted.get("expires_in_seconds") or _T1_SESSION_DEFAULT_TTL_SECONDS
                    ),
                )
            except Exception as _exc:  # noqa: BLE001 — boundary catch; best-effort lease republish, must not crash the refresh loop
                _rf_log.warning(
                    "t1_session_refresh_lease_publish_failed",
                    session_id=session_id, error=str(_exc),
                )
            _rf_log.info("t1_session_token_refreshed", session_id=session_id)
        except Exception as exc:  # noqa: BLE001 — never let a transient refresh failure kill the loop
            _rf_log.warning("t1_session_refresh_failed", session_id=session_id, error=str(exc))


async def _cancel_t1_session_refresh_task() -> None:
    """Cancel and await the T1 session refresh task if one is running. Idempotent."""
    import asyncio  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site
    import contextlib  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

    global _T1_SESSION_REFRESH_TASK
    task = _T1_SESSION_REFRESH_TASK
    _T1_SESSION_REFRESH_TASK = None
    if task is None:
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task


# ── T1 handoff-marker watcher (nexus-d76vc) ──────────────────────────────────
#
# The other half of the aj564 split-brain fix. The SessionStart hook
# (source=clear|resume, see nexus.hooks._write_t1_handoff_markers) writes
# ~/.config/nexus/t1_handoff.<mcp_pid> naming the transcript's NEW session
# id. This loop is a SEPARATE, independent poll -- deliberately not
# piggybacked on `_t1_session_refresh_loop` above, whose interval is half
# the token TTL (hours, by default) and which does not even run on the
# USE_INHERITED/USE_LEASED branches. A handoff needs to be noticed promptly
# regardless of which branch this MCP server's T1 routing took.

#: Poll interval for the handoff-marker watcher. Independent of (and much
#: tighter than) `_T1_SESSION_REFRESH_MIN_INTERVAL_S` above, which bounds a
#: token-TTL-driven interval measured in hours -- a user expects `/clear` or
#: `/resume` to take effect promptly, not after a multi-hour refresh tick.
_T1_HANDOFF_WATCH_INTERVAL_S: float = 5.0

#: This process's own start time, stamped at import (module import happens
#: once per MCP process, at or before `_t1_lifespan` first runs -- close
#: enough to "server start" for the freshness check below, and simpler than
#: threading an explicit timestamp through the lifespan's many branches).
#: A marker whose `written_at` predates this can only be a leftover from a
#: PRIOR process that happened to reuse this pid (or a clock going
#: backwards) -- never a legitimate handoff for THIS incarnation.
_T1_SERVER_START_TIME: float = time.time()

#: The running handoff-watch asyncio task, mirrors `_T1_SESSION_REFRESH_TASK`
#: above. Started unconditionally near the top of `_t1_lifespan` (every
#: routing branch gets a watcher); cancelled at every one of that function's
#: exit points.
_T1_HANDOFF_WATCH_TASK: Any = None

#: Wall-clock budget for the re-lease mint-or-borrow call (nexus-d76vc
#: fix-round IMPORTANT/event-loop-block finding, code-review-expert pass
#: 1). Bounds the flock-wait leg of `_lock_guarded_mint_or_borrow` (the
#: SAME `deadline=` parameter the by875-hardened CLI path already uses);
#: the mint HTTP call's own timeout, once started, is `mint_t1_session_
#: token`'s pre-existing behavior, unchanged by this bead either way.
_T1_HANDOFF_MINT_DEADLINE_S: float = 30.0

#: nexus-abyi9 (conexus-7hx5): consecutive-failure backoff for the re-lease
#: mint attempt itself, layered ON TOP OF the fixed `_T1_HANDOFF_WATCH_
#: INTERVAL_S` poll tick. Without this, a DETERMINISTIC mint failure (a
#: bad service credential presented under pass-through, e.g.) retries the
#: real network mint call every single 5s tick forever -- measured on the
#: operator box as 233 iterations / 21 min, enough to trip the edge's
#: credential-stuffing alarm (conexus-7hx5, T2 [23783]). The watch loop
#: itself keeps ticking every 5s regardless (cheap local file I/O only --
#: claim/reinstate never touches the network); this backoff instead gates
#: whether a given tick's claimed marker is allowed to attempt the actual
#: mint call, via `_T1_HANDOFF_NEXT_ATTEMPT_AT` below.
#:
#: Base matches the tick interval itself: `min(BASE * 2**(k-1), CAP)` for
#: the k-th consecutive failure gives 5, 10, 20, 40, 80, 160, 300(capped),
#: ... -- the first failure changes nothing (delay == the ordinary tick
#: interval), escalation only bites from the second failure on.
_T1_HANDOFF_BACKOFF_BASE_S: float = _T1_HANDOFF_WATCH_INTERVAL_S

#: Ceiling for the backoff delay. Nothing else in this module names a
#: fixed multi-minute interval that fits here: `_T1_SESSION_REFRESH_MIN_
#: INTERVAL_S` (5.0) is a FLOOR under an hours-scale token-TTL refresh,
#: not a ceiling for anything, so it is not reusable for this purpose.
#: Five minutes is the fixed number the bead's own framing ("the token-
#: refresh interval or 5 minutes, whichever the code's own constants make
#: coherent") resolves to once the token-refresh interval is seen to be
#: dynamic (`ttl * _T1_SESSION_REFRESH_FRACTION`, hours by default) rather
#: than a fixed constant this backoff could borrow directly.
_T1_HANDOFF_BACKOFF_CAP_S: float = 300.0

#: Consecutive re-lease mint FAILURES for the marker currently being
#: retried, keyed to `_T1_HANDOFF_BACKOFF_SESSION_ID` below -- reset to 0
#: on any successful re-lease, and also implicitly restarted (see
#: `_t1_handoff_tick`) whenever the marker being processed names a
#: DIFFERENT `new_session_id` than the one this streak was tracking: a
#: fresh handoff (a subsequent `/clear`) deserves an immediate first
#: attempt, never an inherited backoff from an unrelated prior marker.
_T1_HANDOFF_CONSECUTIVE_FAILURES: int = 0

#: The `new_session_id` the two counters above are currently tracking a
#: failure streak for. `None` until the first failure of a streak.
_T1_HANDOFF_BACKOFF_SESSION_ID: str | None = None

#: `time.monotonic()` deadline before which the NEXT mint attempt for
#: `_T1_HANDOFF_BACKOFF_SESSION_ID` must not run. `0.0` (the default)
#: never blocks -- every session id starts eligible immediately.
_T1_HANDOFF_NEXT_ATTEMPT_AT: float = 0.0

#: Set once the "giving up" line (see `_t1_handoff_tick`) has been logged
#: for the CURRENT failure streak -- logged exactly once per streak, at
#: the point backoff first reaches the cap, never on every subsequent
#: capped retry. Reset alongside the two counters above.
_T1_HANDOFF_GIVE_UP_LOGGED: bool = False


def _start_t1_handoff_watch_task() -> None:
    """Create the handoff-watch task on the CURRENT (running) loop.

    Called synchronously from inside `_t1_lifespan`'s own async-generator
    body, so `asyncio.get_running_loop()` context already exists -- no
    `call_soon_threadsafe` indirection needed here (contrast
    `_start_t1_refresh_task`, which IS scheduled that way because its other
    caller, `_retry_deferred_t1_mint`, runs in a worker thread).
    """
    import asyncio  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

    global _T1_HANDOFF_WATCH_TASK
    _T1_HANDOFF_WATCH_TASK = asyncio.create_task(_t1_handoff_watch_loop())
    identity_seam.start()


async def _cancel_t1_handoff_watch_task() -> None:
    """Cancel and await the handoff-watch task if one is running. Idempotent."""
    import asyncio  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site
    import contextlib  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

    global _T1_HANDOFF_WATCH_TASK
    task = _T1_HANDOFF_WATCH_TASK
    _T1_HANDOFF_WATCH_TASK = None
    if task is None:
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task


# ── RDR-211 channel waiter (Phase 1 Step 3, bead nexus-rplay.10) ───────────
#
# Started at the SAME points `_start_t1_handoff_watch_task` is (right
# before each of `_t1_lifespan`'s yield points, once a session id is
# resolvable there) and cancelled alongside `_cancel_t1_handoff_watch_task`
# at every corresponding teardown. One waiter per process (one session per
# nx-mcp process); `nexus.mcp.channel`'s own `_ACTIVE` registry is the
# source of truth for "is one already running", so this pair is naturally
# idempotent across the lifespan's several yield sites.


def _waiter_session_id() -> str:
    """The waiter's session id: empty when none resolves, and also when
    `NX_SESSION_ID` is not a UUID (nexus-zl1jv). The lifespan must never
    raise on that; the tools that need the id refuse with the shape
    message instead."""
    try:
        return _current_subscription_session_id()
    except DirectoryResolutionError:
        return ""


#: Seconds between re-reads of Claude Code's session registry for this session's name, until the auras are loaded.
SESSION_NAME_POLL_S: float = 60.0


def _registry_name_reader(session_id: str) -> Callable[[], str | None]:
    """A reader of Claude Code's session registry for *session_id*'s name that logs a miss once per run of misses
    (INFO ``session_name_unresolved``), not on every re-read."""
    missed = False

    def _read() -> str | None:
        nonlocal missed
        name = _subscriptions.resolve_session_name(session_id, log_miss=not missed)
        missed = name is None
        return name

    return _read


def _watch_session_name(
    waiter: Any, on_name: Callable[[str | None], None], *,
    poll_s: float | None = None, clock: Any = None,
) -> threading.Thread | None:
    """Report this session's registry name to *on_name* (RDR-249: the aura loader loads once the registry names the
    session), at once and then every *poll_s* seconds on a daemon thread, until the loader says it has loaded
    (``on_name.loaded()``) or *waiter* is no longer the session's active one. Replaces the name lease's 60 s re-resolve
    (RDR-253 Phase 2 retired the lease itself: nothing is written to the engine here). Best-effort: a failed read is
    logged and the next poll tries again; None when the thread cannot start."""
    from nexus.clock import SYSTEM, wait as clock_wait  # noqa: PLC0415 -- deferred: startup cost, one call site

    clock = clock or SYSTEM
    poll = SESSION_NAME_POLL_S if poll_s is None else poll_s
    read = _registry_name_reader(waiter.session_id)
    done = getattr(on_name, "loaded", lambda: False)
    stop = threading.Event()

    def _run() -> None:
        wait_s = 0.0
        while not clock_wait(clock, stop, wait_s):
            wait_s = poll
            if done() or _channel.active_waiter(waiter.session_id) is not waiter:
                return
            try:
                on_name(read())
            except Exception as e:  # noqa: BLE001 -- background thread boundary; a failed read never ends the watch
                _log.warning("session_name_watch_failed", session_id=waiter.session_id, error=str(e))

    thread = threading.Thread(target=_run, name="nx-mcp-session-name-watch", daemon=True)
    try:
        thread.start()
    except Exception as e:  # noqa: BLE001 -- RuntimeError "can't start new thread": the auras simply do not load
        _log.warning("session_name_watch_not_started", session_id=waiter.session_id, error=str(e))
        return None
    return thread


def _aura_loader(waiter: Any, subs: Any) -> Callable[[str | None], None] | None:
    """The RDR-249 aura loader for *waiter*'s session, as a resolve callback; None when it cannot be built."""
    try:
        import asyncio  # noqa: PLC0415

        from nexus.auras.session import on_loop, start_for_waiter  # noqa: PLC0415 -- deferred: rare path

        return on_loop(start_for_waiter(waiter, subs, store_ctx=_t2_ctx), asyncio.get_running_loop())
    except Exception as e:  # noqa: BLE001 -- auras are optional; the waiter starts without them
        _log.warning("auras_loader_failed", session_id=subs.session_id, error=str(e))
        return None


def _schedule_channel_waiter(loop: Any) -> None:
    """Start the channel waiter on *loop* from another thread, in an empty context. The caller is a tool worker whose
    context carries its call (under Codex, the client thread); the waiter task copies the context it starts in, and the
    waiter serves the process, so it must not inherit one thread's identity."""
    loop.call_soon_threadsafe(_start_channel_waiter, context=contextvars.Context())


def _start_channel_waiter() -> None:
    """Start this session's channel waiter if a session id is resolvable
    and none is already running. Best-effort: the waiter is a delivery
    convenience (the `UserPromptSubmit` drain hook is the floor either
    way), so a startup failure here is logged and swallowed rather than
    breaking T1 or the rest of the server.

    Proactively loads the subscription set (bead nexus-rplay.11 left this
    lazy -- loaded only on the first `tuple_subscribe`/
    `tuple_unsubscribe`/`tuple_subscriptions` call): the waiter needs the
    list at server start, not on first tool call.

    `NX_MCP_PROBE=1` (RDR-213 MVV run 2, T2
    `nexus_rdr/213-mvv-run2-2026-09-17`, finding D1) is a hard skip,
    checked ONCE here at the waiter's one call site: `nx doctor`'s MCP
    entry-point probe (`src/nexus/health.py`'s `_probe_mcp_server`) spawns
    a short-lived `nx-mcp` child that inherits the REAL session's
    environment, session id included. Without this signal that child
    starts its OWN waiter under the SAME session id, and its teardown
    overwrites the live waiter's channel-status record with `alive:
    false` the instant the probe process exits. `_probe_mcp_server` sets
    the env var explicitly on the child it spawns; this is never a
    heuristic guessed from process lifetime, argv, or parentage.
    """
    if _os.environ.get("NX_MCP_PROBE") == "1":
        # Logged, never silent: if this variable ever leaks into a real
        # session's environment, the line below is the only trace of why
        # that session has no channel waiter.
        _log.info("channel_waiter_skipped_probe_process", pid=_os.getpid())
        return
    if _DEFERRED_T1_MINT:
        # nexus-zl1jv: the startup T1 mint failed and is deferred. With only
        # NX_SESSION_ID set the session id now resolves, and the `_get_t1()`
        # below would run the pre-init hook's mint retry on the LIFESPAN
        # thread, blocking startup on a service that is down. No waiter
        # started here before either (NX_T1_SESSION_ID was unset), so
        # skipping keeps that behaviour; the first scratch call brings T1 up
        # and `_retry_deferred_t1_mint` then schedules this function again.
        _log.info("channel_waiter_skipped_t1_mint_deferred")
        return
    session_id = _waiter_session_id()
    if not session_id or _channel.active_waiter(session_id) is not None:
        return
    try:
        from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

        t1, _ = _get_t1()
        subs = _subscriptions.get_or_load(t1, session_id, store_factory=_t2_ctx)
        waiter = _channel.ChannelWaiter(
            session_id, _t2_ctx, subs,
            state_dir=nexus_config_dir(),
        )
        _channel.register_active_waiter(waiter)
        waiter.start()
        if (on_name := _aura_loader(waiter, subs)) is not None:
            _watch_session_name(waiter, on_name)
    except Exception as e:  # noqa: BLE001 — best-effort; see docstring
        import structlog as _sl  # noqa: PLC0415 — rare/branch-local path; stdlib-adjacent import deferred to call site

        _sl.get_logger(__name__).warning(
            "channel_waiter_start_failed", session_id=session_id, error=str(e),
        )


async def _cancel_channel_waiter_task() -> None:
    """Cancel and await this session's channel waiter if one is running. Idempotent."""
    session_id = _waiter_session_id()
    if not session_id:
        return
    waiter = _channel.active_waiter(session_id)
    if waiter is None:
        return
    _channel.unregister_active_waiter(session_id)
    await waiter.cancel()


async def _t1_handoff_watch_loop() -> None:
    """Poll for a consumed T1 handoff marker every tick; re-lease on one.

    Runs for the server's entire lifetime once started (see
    `_start_t1_handoff_watch_task`'s call site in `_t1_lifespan`).  A tick
    that raises (marker corruption not already handled by
    `read_handoff_marker`'s own fail-safe parsing, a transient mint
    failure) is logged at warning and the loop continues — never let a
    single bad tick kill the watcher for the rest of the process
    lifetime (mirrors `_t1_session_refresh_loop`'s own error handling).
    """
    import asyncio  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

    import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
    _hw_log = structlog.get_logger("nexus.mcp.core")
    mcp_pid = _os.getpid()
    while True:
        await asyncio.sleep(_T1_HANDOFF_WATCH_INTERVAL_S)
        try:
            await _t1_handoff_tick(mcp_pid, _hw_log)
        except Exception as exc:  # noqa: BLE001 — never let a tick failure kill the watcher for the rest of the process lifetime
            _hw_log.warning("t1_handoff_watch_tick_failed", error=str(exc))


def _is_unauthorized_mint_failure(exc: BaseException) -> bool:
    """True when *exc* stringifies to an HTTP 401 from the mint call.

    ``mint_t1_session_token`` (``nexus.db.t1``) translates any exception
    from ``HttpTokenStore.start_session`` -- including httpx's
    ``HTTPStatusError`` on a non-2xx response -- into a ``RuntimeError``
    whose message embeds the original exception VERBATIM (``f"... failed
    for session {session_id!r}: {exc}"``), so no structured status code
    survives to this call site. httpx's default ``raise_for_status``
    message reads ``"Client error '401 Unauthorized' for url '...'"`` --
    checking that exact substring is the same pattern
    ``SESSION_UNAUTHORIZED_MARKER`` already uses elsewhere in this
    codebase (``nexus.db.http_scratch_store``) for the identical
    string-only-signal problem on a different call path.
    """
    return "401 Unauthorized" in str(exc)


async def _t1_handoff_tick(mcp_pid: int, log: Any) -> None:
    """One handoff-watch step: claim, verify, and either re-lease or reject.

    `async` (nexus-d76vc fix-round IMPORTANT/event-loop-block finding,
    code-review-expert pass 1): the re-lease mint-or-borrow below is
    blocking (flock + synchronous HTTP) and is offloaded to a worker
    thread via `asyncio.to_thread` so a stuck mint/lock cannot freeze the
    event loop -- and therefore every OTHER tool call this MCP server is
    serving -- for its duration. See that call site for the bounded
    `deadline=` this is paired with.

    Claim-first (nexus-d76vc fix-round IMPORTANT/TOCTOU finding): the
    live marker is atomically RENAMED to a tick-private claimed path
    (`claim_handoff_marker`) before any parsing. The prior shape read the
    live marker, processed it (a blocking, possibly slow mint), then
    unconditionally deleted whatever was CURRENTLY at the live path --
    silently dropping a second `/clear` that landed a fresh marker there
    mid-tick. Claiming first means this tick only ever touches the
    specific marker it claimed; a fresh live-path write during processing
    survives untouched for the next tick.

    Rejection posture (nexus-d76vc TESTS note, resolved): an
    ancestry-mismatched, malformed, or stale marker is DELETED (the
    claimed copy), not left in place. Leaving it would retry the SAME
    rejected marker on every subsequent tick forever with no way to
    distinguish "still invalid" from "a fresh legitimate marker just got
    written under the same name" — deleting means a spoof/stale marker
    gets exactly one silent rejection (loudly logged) and cannot wedge
    the watcher into repeatedly re-warning about a marker nobody will
    ever fix, while a GENUINELY new marker for the same pid (a real
    subsequent /clear) simply gets written fresh at the LIVE path and
    picked up on its own next tick.

    Re-lease steps, mirroring `_t1_lifespan`'s own MINT branch: mint-or-
    borrow a token for the new session id (the same flock-guarded helper,
    so a concurrent sibling MCP re-leasing the SAME new session id
    converges to one mint), stop refreshing the OLD lease BEFORE adopting
    the new identity (so the cancelled task can never race a re-mint
    against the swap), swap the env vars, clear any stale pre-init hook
    state (see the CRITICAL-fix comment at that call site below), drop
    the T1 singleton (so the NEXT tool call reconstructs against the new
    scope -- no per-call re-resolve, the scope only moves on a consumed
    marker, per MUST-HOLD 3), and — only if THIS call won the mint (never
    on a borrow, exactly like the original mint branch) — take ownership
    and start a fresh refresh loop for the new session id.

    Deliberately does NOT migrate or delete the old session's T1 rows or
    explicitly revoke its token: they strand under the old session id and age
    out via the T1 TTL sweep (design decision, nexus-d76vc bead body) —
    migrating would silently merge two conversations the user explicitly
    separated with `/clear`. The one thing it does with them is copy the rows
    flagged for T2 into T2 (nexus-mtheb.1); the rows themselves stay.

    Consecutive-failure backoff (nexus-abyi9, conexus-7hx5): a mint
    failure is NOT retried on the very next 5s tick unconditionally
    anymore. `_T1_HANDOFF_NEXT_ATTEMPT_AT` gates the actual mint call
    (not the tick itself, which keeps polling every 5s doing only cheap
    local claim/reinstate file I/O) behind an escalating per-streak delay
    -- 5s, 10s, 20s, 40s, ... capped at `_T1_HANDOFF_BACKOFF_CAP_S` (5
    min); a 401 specifically jumps straight to the cap on its FIRST
    failure, since a credential rejection is far more likely persistent
    than transient and a fast retry ladder for it is exactly the spray
    that trips the edge's credential-stuffing alarm (measured: 233
    unthrottled retries / 21 min). The marker is still REINSTATED on
    every failure, capped or not -- this backoff throttles the retry
    RATE, it never gives up on the handoff itself (JDR-001's "a rejected
    marker is ... never retried forever" governs a structurally invalid
    marker being deleted, a different code path from this one; a mint
    failure names a perfectly legitimate pending handoff that deserves to
    keep retrying, just slower). One `t1_handoff_release_giving_up` error
    line fires the first time a streak's backoff reaches the cap, naming
    the remedy -- never repeated for the same streak, so the alarm this
    bead exists to silence is not simply replaced with a slower alarm.
    The streak resets to a clean first-attempt on any successful re-lease
    or whenever the marker being processed names a session id different
    from the one the current streak is tracking.
    """
    from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
    from nexus.daemon.t1_handoff import (  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
        claim_and_read_handoff_marker,
        consume_claimed_marker,
        write_handoff_marker_if_absent,
    )

    config_dir = nexus_config_dir()

    # Claim and read run in worker threads. None: no marker (the silent steady state), a claim still blocked, or
    # a claimed file not yet readable (logged once there, kept); a malformed marker is (path, None).
    claimed = await claim_and_read_handoff_marker(mcp_pid, config_dir)
    if claimed is None:
        return
    claimed_path, marker = claimed
    if marker is None:
        log.warning(
            "t1_handoff_marker_rejected", reason="malformed_marker", mcp_pid=mcp_pid,
        )
        consume_claimed_marker(claimed_path)
        return

    from nexus.session import find_immediate_claude_pid  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

    # Re-derive OUR OWN ancestry independently rather than trusting the
    # marker's claimed claude_pid alone (MUST-HOLD rn3wo.1 / the writer's
    # own ancestry check is defense-in-depth, not the only check — see
    # nexus.hooks._write_t1_handoff_markers's docstring).
    own_claude_pid = find_immediate_claude_pid(start_pid=mcp_pid)
    if own_claude_pid <= 0 or own_claude_pid != marker.claude_pid:
        log.warning(
            "t1_handoff_marker_rejected",
            reason="ancestry_mismatch",
            mcp_pid=mcp_pid,
            marker_claude_pid=marker.claude_pid,
            own_claude_pid=own_claude_pid,
        )
        consume_claimed_marker(claimed_path)
        return

    new_session_id = marker.new_session_id
    if not new_session_id or new_session_id == "unknown":
        log.warning(
            "t1_handoff_marker_rejected",
            reason="malformed_session_id",
            mcp_pid=mcp_pid,
        )
        consume_claimed_marker(claimed_path)
        return

    if marker.written_at < _T1_SERVER_START_TIME:
        log.warning(
            "t1_handoff_marker_rejected",
            reason="stale_marker",
            mcp_pid=mcp_pid,
            written_at=marker.written_at,
            server_start=_T1_SERVER_START_TIME,
        )
        consume_claimed_marker(claimed_path)
        return

    old_session_id = _os.environ.get("NX_T1_SESSION_ID", "").strip() or None
    # Captured now, before any env swap below (nexus-r0d37 fix-round): the
    # token THIS process itself still holds for `old_session_id`, used
    # later to compare-then-delete its lease rather than blindly unlink
    # it -- see `clear_t1_session_lease_if_matches`'s docstring.
    old_session_token = _os.environ.get("NX_T1_SESSION", "").strip() or None
    await identity_seam.follow_marker(marker, log)
    if old_session_id == new_session_id:
        # Nothing to do (e.g. a re-tick that raced the previous one's own
        # consume, or a resume that lands back on the id already active).
        # Consume so the marker never lingers past the tick that saw it.
        consume_claimed_marker(claimed_path)
        return

    global _T1_HANDOFF_CONSECUTIVE_FAILURES, _T1_HANDOFF_BACKOFF_SESSION_ID
    global _T1_HANDOFF_NEXT_ATTEMPT_AT, _T1_HANDOFF_GIVE_UP_LOGGED

    if _T1_HANDOFF_BACKOFF_SESSION_ID != new_session_id:
        # A fresh handoff target (first marker ever seen for this session
        # id, or a DIFFERENT session id than whatever prior streak was
        # backing off) starts clean -- an unrelated marker's failures must
        # never delay this one's first attempt (nexus-abyi9).
        _T1_HANDOFF_CONSECUTIVE_FAILURES = 0
        _T1_HANDOFF_BACKOFF_SESSION_ID = new_session_id
        _T1_HANDOFF_NEXT_ATTEMPT_AT = 0.0
        _T1_HANDOFF_GIVE_UP_LOGGED = False

    now_mono = time.monotonic()
    if now_mono < _T1_HANDOFF_NEXT_ATTEMPT_AT:
        # Still inside this streak's backoff window: reinstate the marker
        # UNTOUCHED and defer to a later tick without attempting the mint
        # -- the network call (and, for a 401, the credential it presents)
        # is exactly what must not run faster than the backoff allows.
        # Silent, like the steady-state "no marker" tick: this is not a
        # new failure, just a scheduled deferral of one already logged.
        write_handoff_marker_if_absent(
            mcp_pid, new_session_id=marker.new_session_id,
            claude_pid=marker.claude_pid, config_dir=config_dir,
            clock=lambda: marker.written_at, identity=marker.identity, generation=marker.generation,
            token_file=marker.token_file,
        )
        consume_claimed_marker(claimed_path)
        return

    import asyncio  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

    from nexus.db.t1 import _lock_guarded_mint_or_borrow  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

    try:
        token, minted_fresh, mint_ttl = await asyncio.to_thread(
            _lock_guarded_mint_or_borrow,
            new_session_id, config_dir,
            context="T1 handoff re-lease",
            deadline=time.monotonic() + _T1_HANDOFF_MINT_DEADLINE_S,
        )
    except Exception as exc:  # noqa: BLE001 — a re-lease failure must not crash the watcher; the marker is REINSTATED (not left claimed-and-orphaned) so a transient failure retries next tick
        # nexus-abyi9 (conexus-7hx5): consecutive-failure backoff. A 401
        # is usually a persistent credential problem (a bad/mismatched
        # service token presented where a data token belongs), but a
        # token rotation mid-flight also 401s once, and a /clear handoff
        # stalled for the full cap on that would leave writes under the
        # old session id for five minutes (critique-w5gma-abyi9
        # 2026-09-11). So a 401 skips the free first retry and starts one
        # rung up the same ladder (10 s), reaching the cap on its sixth
        # consecutive failure; other error classes (a momentary network
        # blip, an unreachable engine) climb from the bottom.
        _T1_HANDOFF_CONSECUTIVE_FAILURES += 1
        if _is_unauthorized_mint_failure(exc):
            delay = min(
                _T1_HANDOFF_BACKOFF_BASE_S
                * (2 ** _T1_HANDOFF_CONSECUTIVE_FAILURES),
                _T1_HANDOFF_BACKOFF_CAP_S,
            )
        else:
            delay = min(
                _T1_HANDOFF_BACKOFF_BASE_S
                * (2 ** (_T1_HANDOFF_CONSECUTIVE_FAILURES - 1)),
                _T1_HANDOFF_BACKOFF_CAP_S,
            )
        _T1_HANDOFF_NEXT_ATTEMPT_AT = now_mono + delay
        log.warning(
            "t1_handoff_release_failed",
            mcp_pid=mcp_pid, new_session_id=new_session_id, error=str(exc),
            consecutive_failures=_T1_HANDOFF_CONSECUTIVE_FAILURES,
            next_attempt_in_s=delay,
        )
        if delay >= _T1_HANDOFF_BACKOFF_CAP_S and not _T1_HANDOFF_GIVE_UP_LOGGED:
            # Give-up line: logged exactly ONCE per failure streak, the
            # first time backoff reaches the cap -- not on every
            # subsequent capped retry, which would just be the same
            # spam this bead exists to stop, one tier slower.
            _T1_HANDOFF_GIVE_UP_LOGGED = True
            log.error(
                "t1_handoff_release_giving_up",
                mcp_pid=mcp_pid, new_session_id=new_session_id,
                consecutive_failures=_T1_HANDOFF_CONSECUTIVE_FAILURES,
                retry_interval_s=_T1_HANDOFF_BACKOFF_CAP_S,
                remedy=(
                    f"T1 handoff re-lease has failed "
                    f"{_T1_HANDOFF_CONSECUTIVE_FAILURES} consecutive times "
                    f"for session {new_session_id!r} ({exc}). Retrying "
                    f"every {_T1_HANDOFF_BACKOFF_CAP_S:.0f}s -- the marker "
                    "is not abandoned. If this is a 401, check the service "
                    "credential presented on /v1/sessions/start (nx doctor "
                    "--check-t1); the handoff resumes automatically once "
                    "it mints."
                ),
            )
        # Re-instate at the LIVE path: having claimed the marker away
        # from the live name before attempting the mint, we must put it
        # back on failure or the handoff is lost forever (no future tick
        # ever re-examines the claimed-path name -- claim_handoff_marker
        # hands a claimed file back only after a failed READ). fix-round 2 (code-review-
        # expert IMPORTANT): this must NOT be an unconditional overwrite —
        # ordinary write_handoff_marker's last-write-wins policy is correct
        # for a genuine WRITER (its own write is always the newest truth
        # at the moment it happens) but backwards here: the reinstated
        # content is OLDER truth arriving late (the failed mint took real
        # wall-clock time), so if a second /clear published a genuinely
        # newer marker at the live path WHILE this mint was in flight, an
        # unconditional overwrite would let the STALE reinstate clobber
        # it — the exact data-loss class the claim-first design exists to
        # prevent, just relocated to this call site.
        # write_handoff_marker_if_absent is the no-clobber primitive:
        # publishes ONLY if the live path is still empty, atomically (no
        # separate exists-check-then-write TOCTOU window — see its
        # docstring). If it returns False, a newer marker already won;
        # drop the stale one loudly rather than silently.
        reinstated = write_handoff_marker_if_absent(
            mcp_pid, new_session_id=marker.new_session_id,
            claude_pid=marker.claude_pid, config_dir=config_dir,
            clock=lambda: marker.written_at, identity=marker.identity, generation=marker.generation,
            token_file=marker.token_file,
        )
        if not reinstated:
            log.warning(
                "t1_handoff_marker_reinstate_superseded",
                mcp_pid=mcp_pid,
                stale_new_session_id=marker.new_session_id,
            )
        consume_claimed_marker(claimed_path)
        return

    # Re-lease succeeded: this streak (if any) is over. Reset so a FUTURE
    # failure for a future marker starts its own backoff from scratch
    # rather than inheriting an already-escalated delay.
    _T1_HANDOFF_CONSECUTIVE_FAILURES = 0
    _T1_HANDOFF_BACKOFF_SESSION_ID = None
    _T1_HANDOFF_NEXT_ATTEMPT_AT = 0.0
    _T1_HANDOFF_GIVE_UP_LOGGED = False

    # Stop refreshing the OLD lease BEFORE adopting the new identity, so
    # the cancelled task can never race a re-mint against the swap below
    # (mirrors the ordering `_t1_lifespan`'s own teardown already uses:
    # cancel the refresh task before touching session state).
    #
    # nexus-r0d37 DEFECT 1: capture ownership of `old_session_id` BEFORE
    # clearing `_OWNED_T1_SESSION` below. If this process was the one
    # refreshing it, it is now the ONLY thing that was ever going to
    # refresh it -- cancelling the task above stops that for good, but
    # the published lease FILE for `old_session_id` is untouched and
    # still reads as "fresh" per its own stored `expires_at` (set at an
    # earlier mint/refresh). Without clearing it here, a LATER handoff
    # back to `old_session_id` (a `/resume` following this `/clear`, the
    # exact round trip the bead reports) reads that still-technically-
    # fresh lease and BORROWS it -- indistinguishable, from
    # `_lock_guarded_mint_or_borrow`'s point of view, from the genuine
    # "a live sibling MCP already owns and is refreshing this session"
    # case that borrowing exists for (see
    # `test_borrowed_lease_does_not_start_a_refresh_task`). A borrow
    # never starts a refresh loop (by design: re-minting a session this
    # process does not own would rotate another owner's live token out
    # from under it, `_t1_session_refresh_loop`'s own docstring) -- so
    # the resumed session ends up bound to a token nobody is renewing,
    # which silently expires once its ORIGINAL, pre-/clear TTL runs out
    # with no self-heal (the observed 401 roughly an hour after resume).
    #
    # Clearing the lease file here is a CLIENT-SIDE-only action -- no
    # server-side revoke/close_session -- so it does not touch JDR-001's
    # "old session rows strand and age out via the T1 TTL sweep, never
    # revoke the token" decision; it only forces the NEXT reader of
    # `old_session_id` (a resume-back handoff, or an unrelated CLI
    # invocation) to mint fresh and take real, refreshed ownership again,
    # exactly as if no lease had ever been published for it. Best-effort:
    # a failure to clear just leaves an orphaned lease that self-heals
    # once its own TTL genuinely elapses, same as today.
    #
    # nexus-r0d37 fix-round finding 1: NOT an unconditional unlink --
    # that needs PERMANENT sole ownership (genuine process teardown),
    # which a handoff-away is not. Between this tick checking `_OWNED_T1_SESSION`
    # above and the delete running, a live sibling MCP process (another
    # window/host resolved to the SAME `old_session_id`) could
    # independently win `_lock_guarded_mint_or_borrow`'s flock and
    # publish a FRESH lease for it -- an unconditional delete here would
    # erase THAT sibling's live lease, not this process's stale one,
    # forcing its next reader to mint a competing token (the persistent
    # 401-rotation churn nexus-jwqjm's flock exists to prevent).
    # `clear_t1_session_lease_if_matches` closes that window: under the
    # SAME per-session flock the mint-or-borrow path uses, it deletes
    # the lease only if it still holds the exact token THIS process
    # published/refreshed (`old_session_token`, captured above before
    # any swap) -- a sibling's fresher lease is left untouched.
    #
    # Out of scope (by design, not an oversight): a sibling MCP HOST
    # process (e.g. `nx-mcp-catalog`) that only ever BORROWED
    # `old_session_id`'s lease -- never owned/refreshed it -- can be
    # transiently left without a borrowable lease between this clear and
    # its own next handoff tick or mint-or-borrow call; it self-heals by
    # minting fresh on its own next T1 touch (at most one
    # `_T1_HANDOFF_WATCH_INTERVAL_S` tick later for a handoff-watching
    # sibling). And a `/resume` into a BRAND-NEW process (no prior
    # handoff history, no `_OWNED_T1_SESSION` entry for the id it
    # inherits) is not covered by this fix at all -- it always mints or
    # borrows fresh at `_t1_lifespan` startup, never touching a lease
    # this function abandoned.
    # nexus-k9sec: the role swap is one step under ``_T1_ROLE_LOCK``, taken
    # BEFORE the lease clear and the task cancel. A recovery for the OLD
    # session that is mid-mint commits only while its role record is still
    # present, so once this block has dropped both records it can only abandon;
    # ownership and the token to compare are read under the same lock, so a
    # recovery that committed just before us is seen and cleaned up after,
    # instead of being dropped un-cleaned. Nothing awaits between here and the
    # end of the clear, so the refresh task cannot tick in between either.
    with _T1_ROLE_LOCK:
        was_owner = old_session_id is not None and (
            _OWNED_T1_SESSION.get("session_id") == old_session_id
        )
        minted_old = set(_OWNED_T1_MINTED.get(old_session_id, ())) if was_owner else set()
        _BORROWED_T1_SESSION.clear()
        _OWNED_T1_SESSION.clear()
        _OWNED_T1_MINTED.clear()
    if was_owner:
        try:
            from nexus.db.t1 import (  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
                clear_t1_session_lease_if_matches,
                read_t1_session_lease,
            )
            if minted_old:
                # Clear the lease only if it names a token THIS process minted
                # (the refresh loop rotates, a recovery re-mints); the
                # compare-and-delete below still guards against a sibling
                # publishing between this read and the delete.
                published = read_t1_session_lease(old_session_id, config_dir)
                expected = published if published in minted_old else ""
            else:
                # Ownership recorded without a mint record: the token this
                # tick captured from the env before any swap.
                expected = old_session_token or ""
            clear_t1_session_lease_if_matches(old_session_id, config_dir, expected)
        except Exception as exc:  # noqa: BLE001 — best-effort; a failed clear just leaves a lease that self-heals via its own TTL, must not crash the handoff
            log.warning(
                "t1_handoff_abandoned_lease_clear_failed",
                mcp_pid=mcp_pid, old_session_id=old_session_id, error=str(exc),
            )

    global _T1_SESSION_REFRESH_TASK
    if _T1_SESSION_REFRESH_TASK is not None:
        _T1_SESSION_REFRESH_TASK.cancel()
        _T1_SESSION_REFRESH_TASK = None

    # nexus-mtheb.9: the token the OLD session's flush will read it with. Read
    # here, after the refresh task is cancelled (that loop rewrites the env
    # token on every rotation, so nothing changes it past this line) and before
    # the env swap below overwrites it. `old_session_token` above was read at
    # the top of the tick and can be one rotation behind.
    flush_token = _os.environ.get("NX_T1_SESSION", "").strip() or old_session_token

    from nexus import mcp_infra  # noqa: PLC0415 — deferred to avoid import cycle at module load

    # nexus-d76vc fix-round CRITICAL (code-review-expert pass 1): a
    # successful re-lease means THIS process now has a good, resolvable
    # session id and a fresh token -- any pre-init hook (or brw1s
    # deferred-mint state) registered by an EARLIER lifespan branch is
    # now stale and must never fire again:
    #   - a stale brw1s `_retry_deferred_t1_mint` hook (registered when
    #     the storage service was unreachable at MCP startup, for the
    #     OLD pre-handoff session) would re-mint/borrow for that OLD
    #     session id on the very next `get_t1()` call and silently
    #     overwrite NX_T1_SESSION_ID back to it -- reverting this
    #     handoff with no error, the exact split-brain this bead exists
    #     to close.
    #   - a stale 4lkmz `_raise_t1_unavailable_this_process` hook
    #     (registered when this process started with no resolvable
    #     session id at all) would keep raising
    #     `T1UnavailableThisProcessError` forever, even though the
    #     handoff just supplied a perfectly good session.
    # A successful re-lease can never itself warrant RE-registering a
    # hook (it always leaves NX_T1_SESSION/NX_T1_SESSION_ID set to a
    # freshly minted-or-borrowed, live pair), so clearing unconditionally
    # is correct in every case, not just the two traced above -- there is
    # nothing to assert beyond that unconditional clear.
    #
    # fix-round 2 (code-review-expert LOW, hardening): this clear now
    # happens BEFORE the env-var swap below, not after. Neither `get_t1()`
    # (mcp_infra.py) nor this tick holds `_t1_lock` across the WHOLE
    # sequence — `get_t1()` only takes it around its own check-hook/
    # construct step — so a concurrent OS-thread tool call landing in the
    # gap between two of this function's statements can still observe a
    # PARTIALLY-applied release. Clearing the hook first closes the
    # specific window this review flagged (a concurrent get_t1() between
    # the swap and the clear would have seen the NEW env vars but still
    # run the STALE hook, which -- for the brw1s case -- reads and acts on
    # the OLD `_DEFERRED_T1_MINT["session_id"]`, not the new env, so it
    # would have reverted the swap moments after it happened). A narrower
    # residual remains structurally (a concurrent get_t1() landing BEFORE
    # this clear even starts still races it, since nothing here is
    # lock-held end-to-end) — accepted as low severity per review: it
    # requires a stale hook to still be registered AND a concurrent
    # first-ever T1 touch to land in a sub-millisecond window, and the
    # worst case is one extra failed/reverted call that self-heals on the
    # very next touch once this clear completes, not a standing split-brain.
    _DEFERRED_T1_MINT.clear()
    mcp_infra.set_t1_pre_init_hook(None)

    # nexus-kdxyv: the channel waiter and the subscription set are keyed by
    # session id and were built for the OLD one at spawn (or at the last
    # handoff). Left alone they park on the old mailbox for the rest of
    # this process, write their status under the old id, and are never cancelled at
    # teardown (which looks the waiter up by the CURRENT id). Cancel the
    # old waiter (its own `finally` records alive=false under the old id),
    # drop the old set from the cache, and start a waiter for the
    # new id once the env names it (below). `/branch` reaches here too
    # (source "fork" is a handoff source), which is what keeps the parent's
    # mail with the parent instead of pushed into the fork.
    #
    # Wrapped, like every other failure-prone step in this function: both
    # callees are exception-safe by inspection today (`cancel()` swallows its
    # task's teardown, `_release_directory_entry` swallows a write failure),
    # but a raise here would strand the handoff with the marker neither
    # consumed nor reinstated, and nothing would retry it. The delivery
    # consequence of a failure is bounded and self-healing -- a stale waiter
    # until the process ends -- which is strictly better than a wedged
    # session identity.
    if old_session_id is not None:
        try:
            old_waiter = _channel.active_waiter(old_session_id)
            if old_waiter is not None:
                _channel.unregister_active_waiter(old_session_id)
                await old_waiter.cancel()
            await asyncio.to_thread(_subscriptions.reset_cache, old_session_id)
        except Exception as exc:  # noqa: BLE001 — see above: never strand the handoff over delivery bookkeeping
            log.warning(
                "t1_handoff_channel_rekey_failed",
                mcp_pid=mcp_pid, old_session_id=old_session_id,
                new_session_id=new_session_id, error=repr(exc),
            )

    _os.environ["NX_T1_SESSION"] = token
    _os.environ["NX_T1_SESSION_ID"] = new_session_id

    # Freeze the NEW scope for subsequent T1 calls (MUST-HOLD 3): drop the
    # cached singleton so the next `get_t1()` call reconstructs against the
    # env vars just swapped above, then stays frozen there until the next
    # consumed marker -- never a per-call re-resolve.
    mcp_infra.reset_t1_for_release()

    # nexus-mtheb.1 / .9: the old session's flagged rows go to T2 NOW, right
    # after the swap and the singleton drop, before any of the new scope's
    # bookkeeping below. The rows themselves strand under the old id on purpose
    # (JDR-001), but a row the user flagged for T2 was promised to survive the
    # session, and this tick is the only code that sees the old scope move: the
    # SessionEnd hook for a /clear races the lease clear above and skips on
    # lease divergence, and the owner-exit flush runs under the NEW id by then.
    # The env is swapped, so a step below that raised (the mint bookkeeping,
    # the refresh task, the borrow hook) would leave a re-tick seeing old ==
    # new: it would consume the marker and the flagged rows would be lost for
    # good. Hence the flush sits ahead of all of them, and a raise there can no
    # longer skip it.
    # The flush reads the session it is GIVEN (the old id and its own token,
    # which nothing revokes at a handoff), not the T1 singleton, which is the
    # new scope by now; that is what lets it sit here rather than before the
    # swap. After the swap it also catches a row the old scope flagged in the
    # window a flush before the swap spent awaiting its worker thread. Placed
    # after the successful re-lease so a mint that is retried on a backoff
    # does not repeat it. Idempotent (an identical entry is not rewritten) and
    # time-ordered (an entry updated after the row was written is kept), so the
    # exit flush of a later session over the same row is a no-op. Never raises
    # and never blocks the handoff: bounded like the teardown flush, and run
    # off the event loop because it joins a worker thread.
    flushed = 0
    if old_session_id is not None:
        # The function never raises from its worker, but Thread.start() and
        # the structlog import sit outside the worker's own try, and the marker
        # is claimed and not yet consumed here: a raise would lose the handoff.
        try:
            flushed = await asyncio.to_thread(
                _flush_flagged_t1_entries, old_session_id,
                session_token=flush_token, op="t1_handoff_flush",
            )
        except Exception as exc:  # noqa: BLE001 — a failed flush must never strand the handoff; surfaced via log.warning
            log.warning(
                "t1_handoff_flush_raised", session_id=old_session_id, error=str(exc),
            )

    try:
        _start_channel_waiter()  # nexus-kdxyv: the new id's waiter, see above
    except Exception as exc:  # noqa: BLE001 — `_start_channel_waiter` already swallows its own failures; this is the same never-strand-the-handoff boundary as above
        log.warning(
            "t1_handoff_channel_start_failed",
            mcp_pid=mcp_pid, new_session_id=new_session_id, error=repr(exc),
        )

    if minted_fresh:
        _OWNED_T1_SESSION["session_id"] = new_session_id
        _note_t1_minted(new_session_id, token)
        _arm_t1_recovery()
        ttl = mint_ttl if mint_ttl is not None else _T1_SESSION_DEFAULT_TTL_SECONDS
        interval = max(
            ttl * _T1_SESSION_REFRESH_FRACTION, _T1_SESSION_REFRESH_MIN_INTERVAL_S
        )
        _T1_SESSION_REFRESH_TASK = asyncio.create_task(
            _t1_session_refresh_loop(new_session_id, interval)
        )
    else:
        # nexus-k9sec: a handoff that borrowed a live sibling's lease is a
        # borrower of the NEW session, with the same recovery as at startup.
        _note_t1_borrowed(new_session_id, config_dir, asyncio.get_running_loop())

    consume_claimed_marker(claimed_path)
    log.info(
        "t1_handoff_released",
        mcp_pid=mcp_pid,
        old_session_id=old_session_id,
        new_session_id=new_session_id,
        minted_fresh=minted_fresh,
        flushed_to_t2=flushed,
    )


def _tcp_probe_alive(host: str, port: int, timeout: float = 0.5) -> bool:
    """Return True if a TCP connection to ``(host, port)`` succeeds.

    Retained from the pre-RDR-105 module for use by ``nx doctor`` and
    other diagnostic surfaces that probe a chroma address without
    constructing a full ``T1Database``.
    """
    import socket  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (OSError, socket.timeout):
        return False


from contextlib import asynccontextmanager
from pathlib import Path as _Path


def _warn_if_harness_oauth_grant_present() -> None:
    """RDR-219 amendment detection (nexus-wauo1.35 / .38): log one warning,
    at nx-mcp startup, when ``NX_HARNESS_CLAUDE_OAUTH_TOKEN`` is present --
    LLM dispatch (every ``claude -p`` child this process starts) will
    authenticate under the harness's dispatch grant, not the operator's own
    login. This never logs the harness value, only that it is present.
    Absence is the common, unremarkable case and logs nothing.
    """
    from nexus.claude_child_env import HARNESS_OAUTH_TOKEN_ENV_VAR  # noqa: PLC0415 — deferred to avoid import-time cost; startup-only call site

    if _os.environ.get(HARNESS_OAUTH_TOKEN_ENV_VAR):
        _log.warning(
            "nx_mcp_harness_oauth_grant_active",
            detail=(
                "NX_HARNESS_CLAUDE_OAUTH_TOKEN is present -- LLM dispatch "
                "(claude -p children) will authenticate via the harness "
                "dispatch grant, not the operator's own login (RDR-219)."
            ),
        )


@asynccontextmanager
async def _t1_lifespan(_app: Any):
    """The MCP server lifespan: :func:`_t1_lifespan_body`, then the identity lease's shutdown.

    The body has four branches, each with its own yield and teardown; the identity shutdown wraps them all. It starts
    on its own thread when the body's yield returns, so it runs alongside the body's T1 teardown (and before the token
    revoke, which would cost it a 401 retry), and is awaited after it, up to its own deadline.
    """
    import asyncio  # noqa: PLC0415 — stdlib, deferred like this module's other lifespan imports

    started = False
    try:
        async with _t1_lifespan_body(_app):
            try:
                yield
            finally:
                started = True
                identity_seam.start_shutdown()
    finally:
        if not started:  # the body failed before or without yielding
            identity_seam.start_shutdown()
        await asyncio.to_thread(identity_seam.await_shutdown)


@asynccontextmanager
async def _t1_lifespan_body(_app: Any):
    """T1 session lifespan (RDR-105 P4, reshaped at RDR-155 P4b / RDR-158 P3).

    Branch 0 (service) is the only branch: route T1 through
    HttpScratchStore — mint / borrow / inherit a per-session token
    against the storage service; close the session + revoke the token on
    exit. The chroma-backed Branches 1-3 died with the chroma substrate,
    and the non-service plain-yield tail died with the =sqlite opt-out
    (RDR-158 P3, nexus-7bomn — a stranded export hard-errors at the
    validation call below).

    Cleanup is idempotent across three sites:

    * The lifespan ``async finally`` (HTTP/SSE transports and the
      clean-stdin-EOF path on stdio).
    * :func:`_sigterm_handler` (stdio SIGTERM where anyio does not
      install a SIGTERM handler).
    * :mod:`atexit` (belt-and-braces for clean SystemExit paths).
    """
    # Branch 0 (RDR-152 bead nexus-gmiaf.13): Postgres service path.
    # NX_STORAGE_BACKEND_T1=service (or global NX_STORAGE_BACKEND=service)
    # routes T1 through HttpScratchStore. Chroma is NOT spawned. On exit the
    # OWNER drains its flagged rows to T2, revokes its token and clears its
    # lease (`_t1_shutdown`); the scratch rows themselves are left for the
    # engine's scheduled sweep (24h TTL, run every 6h), so a surviving
    # borrower keeps its pad (nexus-k9sec).
    # RDR-158 P3 (nexus-7bomn): validation only — the non-service tail of
    # this lifespan died with the =sqlite opt-out; a stale
    # NX_STORAGE_BACKEND[_T1]=sqlite export hard-errors here with the
    # pre-Postgres runbook pointer instead of being silently ignored.
    from nexus.db.storage_mode import storage_backend_for  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
    storage_backend_for("t1")
    import structlog as _structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
    _svc_log = _structlog.get_logger(__name__)
    _svc_log.info("t1_service_path_active", backend="service")

    # RDR-219 amendment (nexus-wauo1.38): one startup warning when this
    # process is running under a harness's dispatch grant, unconditional
    # (before the T1 routing-branch split below) so it fires exactly once
    # per nx-mcp start regardless of which branch this session resolves to.
    _warn_if_harness_oauth_grant_present()

    # nexus-h5olw: daily install ping, daemon thread, never blocks;
    # opt-out via NX_NO_TELEMETRY=1 / `nx telemetry off`.
    from nexus.install_ping import ping_in_background  # noqa: PLC0415 — startup cost
    ping_in_background()

    # nexus-vpa9q: do a first search's cheap cold steps (version probe, routing listing, warm
    # connections) now, on a daemon thread; opt-out via NX_MCP_SEARCH_WARMUP=0.
    _warm_search_path_in_background()

    # nexus-d76vc: start the T1 handoff-marker watcher UNCONDITIONALLY,
    # before the routing decision below picks a branch. A handoff can
    # arrive at any point after this server starts -- including onto a
    # process that started with USE_INHERITED/USE_LEASED (no mint, no
    # refresh task of its own) or even the no-resolvable-session branch
    # further down -- so the watcher's lifetime must not depend on which
    # branch fires. See ``_t1_handoff_watch_loop``'s own docstring for the
    # full re-lease protocol; cancelled at every exit point below
    # (mirrors the multiple yield/return sites this lifespan already has).
    _start_t1_handoff_watch_task()

    # nexus-veh77 round 2: the MCP connect-readiness marker (nexus.mcp.
    # connect_marker), resolved and published UNCONDITIONALLY -- independent
    # of which T1 routing branch fires below, and in particular independent
    # of whether T1 mint succeeds at all. See that module's docstring for
    # the enumerated "connects fine, T1 lease never published" cases this
    # replaces a T1-lease-keyed readiness signal to fix. Resolved via the
    # SAME function every T1-routing branch below uses for its own session
    # id (`resolve_session_id`), so this marker's session id is
    # byte-identical to whatever `_decision.session_id` would be -- and to
    # the SessionStart hook payload's own `session_id` field, which is what
    # `nexus.hooks.mcp_connect_wait` polls for.
    from nexus.session import resolve_session_id  # noqa: PLC0415 — deferred for startup cost; mirrors resolve_t1_routing_tiers's own per-call import below
    _connect_marker_session_id = resolve_session_id() or ""
    if _connect_marker_session_id == "unknown":
        _connect_marker_session_id = ""

    def _mark_connected() -> None:
        """Best-effort, idempotent: publish this session's connect marker.

        Never allowed to fail the lifespan -- a publish failure here costs
        only the barrier's own fail-open timeout, exactly as a T1 mint
        failure costs only T1.
        """
        if not _connect_marker_session_id:
            return
        try:
            from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred for startup cost
            from nexus.mcp.connect_marker import publish_mcp_connect_marker  # noqa: PLC0415 — deferred for startup cost

            publish_mcp_connect_marker(_connect_marker_session_id, nexus_config_dir())
        except Exception as exc:  # noqa: BLE001 — best-effort marker publish must never fail the lifespan
            _svc_log.warning(
                "mcp_connect_marker_publish_failed",
                session_id=_connect_marker_session_id, error=str(exc),
            )

    def _unmark_connected() -> None:
        """Best-effort teardown counterpart to :func:`_mark_connected`."""
        if not _connect_marker_session_id:
            return
        try:
            from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred for startup cost
            from nexus.mcp.connect_marker import clear_mcp_connect_marker  # noqa: PLC0415 — deferred for startup cost

            clear_mcp_connect_marker(_connect_marker_session_id, nexus_config_dir())
        except Exception:  # noqa: BLE001 — best-effort cleanup must never fail teardown
            pass

    # nexus-1si7z: tiers 1-2 (inherited-wins, then borrow-a-fresh-lease)
    # are the SAME decision get_t1_database() makes for the bare-CLI/
    # detached-process path (db/t1.py) -- both now call the ONE shared
    # implementation so they cannot silently diverge again. See
    # resolve_t1_routing_tiers's docstring for the full "why one
    # function, why not tier 3 too" reasoning.
    #
    # nexus-5daww (round-4 CRITICAL, USE_INHERITED case): an inherited,
    # ALREADY-LIVE token in NX_T1_SESSION -- e.g. a nested `nx-mcp`
    # subprocess spawned by operators.dispatch.claude_dispatch's
    # tool-granting env (_build_dispatch_env copies the PARENT's
    # os.environ verbatim except for a few explicitly-stripped keys;
    # NX_T1_SESSION/NX_T1_SESSION_ID were not among them) -- must be used
    # AS-IS: never re-minted (HttpTokenStore.start_session is ON
    # CONFLICT DO UPDATE and rotates, which would invalidate the owning
    # ancestor's live token out from under it) and never torn down by
    # this process on exit (it does not own the session).
    #
    # nexus-5daww defense-in-depth (USE_LEASED case): even without a
    # DIRECTLY-inherited NX_T1_SESSION (e.g.
    # operators.dispatch._build_dispatch_env's ephemeral/owned modes now
    # strip it -- see dispatch.py), the resolved session id may already
    # have a LIVE lease published by an ancestor's Branch 0 mint
    # (nexus-c8yvj's publish_t1_session_lease/read_t1_session_lease --
    # the SAME mechanism the SessionEnd hook and get_t1_database()'s
    # detached-process path already use to reach a live MCP session
    # without re-minting). Consult it BEFORE minting so a nested MCP
    # that resolves the SAME session id as a live ancestor (NX_SESSION_ID
    # is intentionally still passed through dispatch for attribution)
    # borrows the existing token instead of rotating it out from under
    # that ancestor.
    #
    # nexus-ngcpo Finding 2 (USE_LEASED / MINT split): resolve_t1_routing_
    # tiers's read_t1_session_lease call refuses to return a STALE lease
    # (past its stored expiry) -- MINT with a real session_id therefore
    # means either "no lease was ever published" OR "one was published
    # but nobody has refreshed it since it went stale" (i.e. its
    # original owner is presumably no longer alive/refreshing -- see
    # `_t1_session_refresh_loop`). Either way the mint branch below both
    # mints a fresh token for THIS process AND takes ownership
    # (`_OWNED_T1_SESSION`, refresh task, teardown) -- the Finding-3
    # "orphaned lease" recovery: it happens lazily, on the next BRANCH-0
    # process that resolves this session id and finds the lease no
    # longer trustworthy, not via any active monitoring.
    #
    # SCOPE OF THIS RECOVERY (do not overstate it): this is the
    # Branch-0-to-Branch-0 case only. `get_t1_database()`'s CLI/
    # detached-path tier-3 (its own MINT branch) does NOT retry-mint
    # against the resolved session id on a stale lease -- it falls
    # straight through to the disjoint, permanent CLI-dedicated identity
    # instead (by design -- see resolve_t1_routing_tiers's docstring).
    # So a detached SessionEnd-hook grandchild that finds a stale lease
    # does NOT reconnect to the original session's T1 state via this
    # mechanism; it silently degrades to the SAME best-effort "flush
    # skipped" outcome `hooks.session_end_flush` already documents as an
    # accepted, pre-existing race window. Only a fresh Branch-0 MCP
    # restart for the same session id gets the recovery described here.
    #
    # nexus-k9sec: "does NOT claim ownership" below holds at STARTUP only. A
    # borrower whose owner exits gets a 401 and re-mints its own token,
    # becoming the owner from then on (`_recover_t1_session`); the
    # single-minter rule survives because the re-mint runs under the same
    # flock and a losing recoverer adopts the winner's lease. An owner whose
    # own token 401s recovers the same way, bounded by a cooldown and a cap,
    # and an owner's teardown leaves a successor's lease alone (JDR-001
    # § borrower recovery carries the remaining tradeoff).
    #
    # nexus-ngcpo Finding 3 (USE_LEASED specifically): when the lease IS
    # fresh we deliberately do NOT claim ownership here (no
    # `_OWNED_T1_SESSION`, no refresh task) -- a fresh lease means its
    # original owner is presumably still alive and actively refreshing
    # it (this is what makes it fresh), so this borrowing process
    # piggybacks on that owner's lifecycle rather than starting a
    # SECOND, competing refresh loop for the same session id (which
    # would race the real owner's own re-mint -- see
    # `_t1_session_refresh_loop`'s docstring). The formerly-"accepted"
    # residual here -- a long-lived borrower's one-shot token copy going
    # stale when the owner rotates -- is now HANDLED, reactively, one
    # layer down: HttpScratchStore._refresh_session_token_from_lease
    # re-reads this lease on a 401 and retries once (nexus-g5hzk). The
    # original acceptance rested on two premises the 2026-07-14 live
    # incident falsified: borrowers are NOT always short-lived (a
    # same-session RESUMED PEER MCP borrows and lives for hours), and
    # the refresh cadence is NOT >=12h (the deployed server TTL was 1h,
    # a 30-min rotation -- the borrower went dark 4 minutes after
    # borrowing). Re-READ on 401 (never re-mint) is exactly the remedy
    # this comment used to defer.
    from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
    from nexus.db.t1 import T1RoutingAction, resolve_t1_routing_tiers  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

    _decision = resolve_t1_routing_tiers(nexus_config_dir())

    if _decision.action == T1RoutingAction.USE_INHERITED:
        _svc_log.info(
            "t1_session_inherited_no_mint",
            session_id=_os.environ.get("NX_T1_SESSION_ID", "").strip(),
        )
        _start_channel_waiter()
        _mark_connected()
        yield
        await _cancel_channel_waiter_task()
        await _cancel_t1_handoff_watch_task()
        _unmark_connected()
        _clear_t1_borrowed()  # nexus-k9sec: a handoff may have borrowed a session
        return

    if _decision.action == T1RoutingAction.USE_LEASED:
        import asyncio  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

        _os.environ["NX_T1_SESSION"] = _decision.session_token
        _os.environ["NX_T1_SESSION_ID"] = _decision.session_id
        _svc_log.info("t1_session_leased_no_mint", session_id=_decision.session_id)
        # nexus-k9sec: armed BEFORE the channel waiter below constructs the
        # T1 store, so the store is born with the recovery hook attached.
        _note_t1_borrowed(_decision.session_id, nexus_config_dir(), asyncio.get_running_loop())
        _start_channel_waiter()
        _mark_connected()
        try:
            yield
        finally:
            await _cancel_channel_waiter_task()
            await _cancel_t1_handoff_watch_task()
            _unmark_connected()
            await _end_borrowed_t1_lifespan()
        return

    # T1RoutingAction.MINT. Phase D (bead nexus-gmiaf.32.4): mint a
    # per-session token at session start. Set NX_T1_SESSION to the
    # minted secret (the X-Nexus-T1-Session header value) and
    # NX_T1_SESSION_ID to the session id (body + flush-title).
    # Sub-agents inherit both via os.environ.
    #
    # Phase E (bead nexus-gmiaf.32.5): the server now REQUIRES a minted
    # session token (a present-but-non-live X-Nexus-T1-Session is a 401
    # — the transitional bootstrap session path is retired). So a mint
    # failure can no longer degrade to a bare session id (it would 401
    # on every scratch op). With a resolvable session id, mint failure
    # is FATAL: we fail loud rather than ship a broken or silently
    # session-unscoped T1 (no silent fallback for a security-boundary
    # input).
    _t1_session_id = _decision.session_id or ""

    # nexus-1si7z review (code-review-expert): no `or _t1_session_id ==
    # "unknown"` leg here -- resolve_t1_routing_tiers's own MINT branch
    # already collapses a resolved-but-"unknown" candidate_id to None
    # before returning (see its docstring/body), so `_decision.session_id`
    # can only ever be a real id or None by the time it reaches here;
    # checking for the literal string "unknown" again was dead code left
    # over from before the tiers-1-2 extraction, when this file resolved
    # the session id itself instead of consuming an already-normalized
    # T1RoutingDecision.
    if not _t1_session_id:
        # No resolvable session id — do NOT mint a shared "unknown" row (concurrent
        # MCPs would collide on the (tenant, session_id) UPSERT, each invalidating
        # the other's token). We leave NX_T1_SESSION untouched: a sub-agent that
        # inherited a LIVE minted token from its parent keeps working (require-minted
        # is satisfied by the inherited token).
        #
        # nexus-rn3wo.1 (code-review HIGH finding): with no inherited token, T1
        # scratch used to be "unavailable this process" because the pre-rn3wo.1
        # get_t1_database() had no fallback and HttpScratchStore() raised on first
        # use with neither env var set (fail-loud). Since rn3wo.1, get_t1_database()
        # treats "both env vars unset" as "bare CLI, mint my own CLI-dedicated
        # session" — which would silently pull an unresolvable-session MCP process
        # into the SAME shared CLI-dedicated identity as every bare `nx scratch`
        # invocation, a session-isolation regression across a boundary this code
        # explicitly treats as security-relevant.
        #
        # nexus-4lkmz decision 2 (LOCKED 2026-08-07): the pre-fix remedy forced
        # NX_T1_ISOLATED=1, redirecting into a private in-process T1Database.
        # That leg is deleted outright (T1 is PG-only). The honest replacement:
        # register a pre-init hook that FAILS LOUD, per call, with a named error
        # ("T1 unavailable this process") — never a shared identity, never a
        # silent private store. Mirrors the deferred-mint hook's "a T1-only
        # failure costs T1 only" posture: the MCP server starts and serves
        # every non-T1 tool normally; only T1-touching calls raise.
        _t1_session_id = ""
        from nexus import mcp_infra as _mcp_infra_unresolved  # noqa: PLC0415 — deferred to avoid import cycle at module load

        _mcp_infra_unresolved.set_t1_pre_init_hook(_raise_t1_unavailable_this_process)
        _svc_log.warning(
            "t1_session_unresolved", reason="no_resolvable_session",
            msg="no session id to mint; T1 scratch uses an inherited token if "
            "live, else T1 is unavailable this process (fail-loud on first "
            "use) — every other nexus tool is unaffected")
    else:
        from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
        from nexus.db.t1 import _lock_guarded_mint_or_borrow  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

        _t1_config_dir = nexus_config_dir()

        # nexus-1si7z follow-up review (code-review-expert): the try below is
        # scoped to ONLY the mint-or-borrow call, deliberately -- an earlier
        # draft also wrapped the env-var writes / structlog info call /
        # ownership-dict update in the same except, so a (highly unlikely)
        # failure in one of THOSE would still have been mis-reported as a
        # mint failure via the RuntimeError's "T1 session token mint failed"
        # framing. Narrowing the try means _exc below is unambiguously
        # _lock_guarded_mint_or_borrow's own RuntimeError (propagated
        # unchanged from mint_t1_session_token), never anything else.
        #
        # nexus-jwqjm: routes through the flock-guarded mint-or-borrow
        # helper instead of calling mint_t1_session_token directly -- two
        # simultaneous stale-lease recoverers for the SAME session_id
        # previously both minted, each rotating the other's token via the
        # server's ON CONFLICT DO UPDATE, causing persistent 401 churn.
        # The helper serializes the mint-or-borrow critical section so
        # exactly one recoverer mints and every other borrows the
        # winner's published lease. See T2
        # nexus/design-jwqjm-t1-mint-race-flock.md.
        try:
            _t1_token, _t1_minted_fresh, _t1_mint_ttl = _lock_guarded_mint_or_borrow(
                _t1_session_id, _t1_config_dir
            )
        except Exception as _exc:  # noqa: BLE001 — boundary catch: ANY startup mint failure (unreachable, unresolvable endpoint, HTTP) defers rather than killing the whole MCP server
            # nexus-brw1s (GH #1405, field report stevengharris): DEFER the
            # mint — NEVER crash the server. This used to raise, the
            # RuntimeError escaped the stdio TaskGroup, the whole MCP
            # server died, and Claude Code cached the dead connection
            # (~/.claude/mcp-needs-auth-cache.json) for the session's
            # entire lifetime — EVERY nexus tool gone, including search/
            # memory/store/catalog which never touch T1, because a scratch
            # precondition could not reach a service that was merely not
            # up YET. That inverted the blast radius: a T1-only failure
            # must cost T1 only.
            #
            # Phase E require-minted is NOT weakened (the reason the old
            # code failed loud): there is still no bare-id fallback and no
            # CLI-dedicated identity sharing. The fail-loud moved from
            # process-fatal to PER-CALL: mcp_infra.get_t1() consults the
            # registered hook before first construction, which either
            # completes this mint (service came up — same flock/borrow
            # discipline, same ownership, refresh task scheduled onto this
            # loop) or raises an actionable error for that call alone,
            # retried on the next. Same altitude as the RDR-185
            # preconditions contract: never hard-block on a network probe
            # of a possibly-down process.
            import asyncio  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

            _svc_log.warning(
                "t1_session_mint_deferred", session_id=_t1_session_id,
                error=str(_exc),
                msg="storage service unreachable at MCP start; the server "
                "starts anyway — T1 session mint retries on first scratch "
                "use, and this deferral affects T1 scratch only (in cloud "
                "mode T3 carries its own probe-cache limitation, "
                "nexus-5t1jp). Start the service with "
                "`nx daemon service start`.")
            _DEFERRED_T1_MINT.update(
                session_id=_t1_session_id,
                config_dir=_t1_config_dir,
                loop=asyncio.get_running_loop(),
            )
            from nexus import mcp_infra as _mcp_infra  # noqa: PLC0415 — deferred to avoid import cycle at module load

            _mcp_infra.set_t1_pre_init_hook(_retry_deferred_t1_mint)
            _t1_token, _t1_minted_fresh, _t1_mint_ttl = None, False, None

        if _DEFERRED_T1_MINT:
            # Deferred: fall through to the shared yield/teardown below.
            # The finally unregisters the hook; if the deferred mint
            # completed mid-session, the retry hook already recorded
            # ownership and started the refresh task, and the shared
            # teardown (cancel-refresh, close-session, shutdown) handles
            # both outcomes identically.
            pass
        elif not _t1_minted_fresh:
            # nexus-jwqjm: a concurrent recoverer already won the mint race
            # and published a fresh lease while we waited on the lock --
            # borrow it exactly like the USE_LEASED branch above: no
            # ownership, no refresh task, no teardown participation.
            _os.environ["NX_T1_SESSION"] = _t1_token
            _os.environ["NX_T1_SESSION_ID"] = _t1_session_id
            _svc_log.info(
                "t1_session_leased_after_mint_race", session_id=_t1_session_id
            )
            import asyncio  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

            _note_t1_borrowed(_t1_session_id, _t1_config_dir, asyncio.get_running_loop())
            _start_channel_waiter()
            _mark_connected()
            try:
                yield
            finally:
                await _cancel_channel_waiter_task()
                await _cancel_t1_handoff_watch_task()
                _unmark_connected()
                await _end_borrowed_t1_lifespan()
            return

        else:
            _os.environ["NX_T1_SESSION"] = _t1_token
            _os.environ["NX_T1_SESSION_ID"] = _t1_session_id
            _svc_log.info("t1_session_isolation_minted", session_id=_t1_session_id)
            # nexus-5daww: track for `_t1_shutdown`'s Branch-0
            # handling so a raw SIGTERM / atexit (which cannot resume
            # this paused generator past `yield`) still revokes the
            # token and clears the lease file instead of leaking both.
            _OWNED_T1_SESSION["session_id"] = _t1_session_id
            _note_t1_minted(_t1_session_id, _t1_token)
            _arm_t1_recovery()  # nexus-k9sec: an owner whose token 401s recovers too

            # nexus-c8yvj / nexus-jwqjm: the lease publish (so a DETACHED
            # process with no inherited env -- most notably the SessionEnd
            # hook, nexus.hooks.session_end_flush -- can reach this SAME
            # session via nexus.db.t1.read_t1_session_lease instead of
            # falling into the disjoint CLI-dedicated identity) now happens
            # INSIDE _lock_guarded_mint_or_borrow, under the same lock that
            # guards the mint itself -- best-effort there too (a publish
            # failure never fails an already-successful mint).
            #
            # nexus-ngcpo Finding 1: start the periodic refresh task now that
            # we own this session id (`_OWNED_T1_SESSION` was set just above,
            # right after the mint succeeded). Refresh at half the token's
            # ACTUAL TTL (not an assumed constant) so a missed tick still
            # leaves a full half-TTL safety margin -- see
            # `_t1_session_refresh_loop`'s docstring for why re-minting is
            # safe here specifically (we only ever refresh our OWN id).
            # nexus-jwqjm: `_t1_mint_ttl` is the SAME value
            # `_lock_guarded_mint_or_borrow` used for its own publish call,
            # returned directly on the mint path -- never a post-hoc re-read
            # of the lease file (code-review-expert Medium finding, round 1:
            # a re-read could observe a stale/unrelated file if the publish
            # inside the helper silently failed). `_t1_mint_ttl` is only
            # ``None`` on the borrow path, which returns above before
            # reaching here, so it is always a float by this point.
            _mint_ttl = (
                _t1_mint_ttl if _t1_mint_ttl is not None else _T1_SESSION_DEFAULT_TTL_SECONDS
            )
            import asyncio  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site
            _refresh_interval = max(
                _mint_ttl * _T1_SESSION_REFRESH_FRACTION, _T1_SESSION_REFRESH_MIN_INTERVAL_S
            )
            global _T1_SESSION_REFRESH_TASK
            _T1_SESSION_REFRESH_TASK = asyncio.create_task(
                _t1_session_refresh_loop(_t1_session_id, _refresh_interval)
            )

    _start_channel_waiter()
    _mark_connected()
    try:
        yield
    finally:
        # RDR-211 (bead nexus-rplay.10), rewritten under RDR-213: cancel
        # the channel waiter before anything else in this teardown -- it
        # holds no lock and no claim any more (RDR-213 deleted the
        # waiter's claim entirely; bead nexus-q82tk deleted its T1
        # write-back with the board cursor), but its background task can
        # still be mid-`tick()`, parked on a `wait()` through the T2
        # context this teardown is about to invalidate a few lines below
        # (the drain and revoke in `_t1_shutdown()`). `await`ing its
        # cancellation here, first, is the same "cancel before close so
        # it cannot race the session-close call" ordering this same
        # `finally` block already applies to the T1 session refresh task
        # and the handoff watcher just below.
        await _cancel_channel_waiter_task()
        # nexus-veh77 round 2: clear the connect marker early in teardown,
        # same reasoning -- it is decoupled from T1 by design, so it need
        # not wait on any T1-specific cleanup below.
        _unmark_connected()
        # nexus-brw1s: clear any startup-deferred mint state + unregister
        # the retry hook so nothing dangles past this lifespan. No-op when
        # the deferred mint completed mid-session (the hook cleared both)
        # and when nothing was ever deferred. This teardown assumes
        # tool-call QUIESCENCE (anyio drains handlers before __aexit__);
        # the one window that survives that assumption — a first-ever T1
        # mint in flight in a worker thread across this clear — is closed
        # by the hook's post-mint shutdown sentinel, which re-checks this
        # state before committing ownership or scheduling a refresh.
        _DEFERRED_T1_MINT.clear()
        _clear_t1_borrowed()  # nexus-k9sec: a deferred mint that borrowed, or a handoff that did
        from nexus import mcp_infra as _mcp_infra_fin  # noqa: PLC0415 — deferred to avoid import cycle at module load
        _mcp_infra_fin.set_t1_pre_init_hook(None)
        # Cancel the refresh task BEFORE closing the session (mirrors
        # the RDR-129 early-stop ordering already used for
        # `_T1_HEARTBEAT_TASK` in Branch 3 below) so it cannot race a
        # re-mint against the session-close call just below. A no-op
        # when no session was ever minted (borrow path, or the
        # no-resolvable-session branch) since the task is only created
        # in the mint branch above.
        await _cancel_t1_session_refresh_task()
        # nexus-d76vc: cancel the handoff watcher too — started
        # unconditionally right after the storage-backend validation
        # above, regardless of which branch this lifespan took.
        await _cancel_t1_handoff_watch_task()
        # Teardown: route the flagged-row drain, the session-token close and
        # the lease clear through the SAME idempotent
        # `_t1_shutdown()` used by Branch 3 and the SIGTERM /
        # atexit paths (nexus-5daww). Before this fix the lease-clear +
        # token-close lived ONLY here -- inline, reachable solely via a
        # normal `async with` exit -- so a raw SIGTERM (the documented
        # NORMAL stdio shutdown path; `_sigterm_handler` calls
        # `os._exit(0)` right after `_t1_shutdown()` without ever
        # resuming this paused generator past `yield`) leaked BOTH an
        # unrevoked, still-valid server-side session token AND its 0600
        # lease file on every SIGTERM'd session.
        #
        # nexus-k9sec: the scratch ROWS are no longer deleted here. This
        # branch used to call `HttpScratchStore.close_session()` first, which
        # (a) emptied the pad before `_t1_shutdown`'s flagged-row drain ran, so
        # flagged notes were lost on exactly this clean-exit path, and (b)
        # deleted the pad out from under a surviving borrower, which decision
        # B keeps alive. The SIGTERM path, the documented normal stdio
        # shutdown, never deleted rows either, and the engine's scheduled
        # sweep (`NexusService.runScheduledSweep`, SWEEP_TTL_HOURS = 24)
        # reaps what nobody claims. `_t1_shutdown` is a no-op unless this
        # process OWNS the session, so a deferred-mint or handoff borrower
        # that reaches this finally touches nothing of the owner's.
        _t1_shutdown()
    return



def _t1_session_shutdown() -> None:
    """Close the SERVICE-backed T1 session token and clear its lease file.

    nexus-5daww: Branch-0 counterpart to the chroma cleanup below. Reads
    ``_OWNED_T1_SESSION["session_id"]`` (populated by
    ``_t1_lifespan``'s Branch 0 right after a successful mint) and,
    if present, clears the published lease file then revokes the token
    server-side. Called from :func:`_t1_shutdown` so SIGTERM / atexit
    cleanup -- which cannot resume the paused lifespan generator past its
    ``yield`` -- still runs this instead of leaking an unrevoked token plus
    its 0600 lease file. Idempotent: clears ``_OWNED_T1_SESSION`` on entry
    so a second call is a no-op.
    """
    session_id = _OWNED_T1_SESSION.get("session_id")
    if not session_id:
        return
    _OWNED_T1_SESSION.clear()

    # nexus-ngcpo review follow-up: the clean async-generator `finally` path
    # already awaits `_cancel_t1_session_refresh_task()` before reaching
    # here; this SIGTERM/atexit path previously did not, an asymmetry with
    # no observed impact (`_sigterm_handler` calls `os._exit(0)` immediately
    # after, so there is no event-loop turn left for a pending refresh tick
    # to race this cleanup) but worth closing for parity. `Task.cancel()` is
    # synchronous and safe to call without awaiting from this non-async path.
    global _T1_SESSION_REFRESH_TASK
    if _T1_SESSION_REFRESH_TASK is not None:
        _T1_SESSION_REFRESH_TASK.cancel()
        _T1_SESSION_REFRESH_TASK = None

    import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
    _log = structlog.get_logger(__name__)

    # nexus-mgu1k: drain flagged scratch entries to T2 BEFORE the lease and
    # the session token go. The detached SessionEnd flush used to do this,
    # racing this very teardown on the same stdin EOF, and it lost every time
    # measured (6 of 6 session_end events, 2026-09-27/28): by the time it ran,
    # the lease below was unlinked and the token revoked, so the rows were
    # unreachable. The owner drains first; the SessionEnd flush stays as a
    # best-effort second chance (running both is safe: a flush writes a row
    # only when no T2 entry exists or the row is newer than the entry, so the
    # second flush of the same row is a no-op).
    _flush_flagged_t1_entries(session_id)

    minted_here = _OWNED_T1_MINTED.pop(session_id, None)
    if not minted_here:
        # Ownership recorded without a mint record (a test's, or a path that
        # predates this bookkeeping): fall back to the process env.
        env_token = _os.environ.get("NX_T1_SESSION", "").strip()
        minted_here = {env_token} if env_token else set()

    # The revoke is bounded the same way as the flush: HttpTokenStore's client
    # waits up to 30 s plus a 12 s rebind retry, and this runs in the SIGTERM
    # handler's synchronous chain (critique of cf234888a). An abandoned revoke
    # leaves the token to expire on its own TTL.
    token_outcome: dict[str, str] = {}

    def _revoke() -> None:
        try:
            from nexus.db.t2.http_token_store import HttpTokenStore  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
            with HttpTokenStore(prefer_data_token=True) as _ts:  # nexus-maf9l
                _ts.close_session(session_id)
            token_outcome["ok"] = ""
            _log.info("t1_session_token_closed", session_id=session_id)
        except Exception as _exc:  # noqa: BLE001 — boundary catch; failure surfaced via log.warning, must not crash caller
            token_outcome["error"] = str(_exc)
            _log.warning("t1_session_token_close_failed", session_id=session_id, error=str(_exc))

    revoke_started = False

    def _bounded_revoke() -> None:
        nonlocal revoke_started
        revoke_started = True
        revoker = threading.Thread(target=_revoke, name="t1-token-revoke", daemon=True)
        revoker.start()
        revoker.join(_TEARDOWN_FLUSH_TIMEOUT_S)
        if not token_outcome:
            _log.warning(
                "t1_session_token_close_incomplete", session_id=session_id,
                timeout_s=_TEARDOWN_FLUSH_TIMEOUT_S,
            )

    # nexus-k9sec: revoke and clear only what is still OURS. The revoke is by
    # (tenant, session_id), so it kills whichever token the session holds. If
    # the published lease names a different token than this process's own, a
    # successor owner (a borrower that recovered while this owner looked dead,
    # or a same-id process that started in the window) has taken the session;
    # revoking would strand it, with the lease it published wiped besides.
    # nexus-g5mir: the compare, the lease unlink (nexus-c8yvj: lease first, so
    # a stale lease is never read once the session has ended) and the revoke
    # run under the session's mint lock, so a successor cannot mint between
    # the compare and the revoke.
    try:
        import nexus.config as _nexus_config  # noqa: PLC0415 — module attribute, not a by-value import (nexus-78blw ratchet)
        from nexus.db import t1 as _t1  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

        outcome = _t1.end_owned_t1_session_lease(
            session_id, _nexus_config.nexus_config_dir(), minted_here, _bounded_revoke,
        )
    except Exception as _exc:  # noqa: BLE001 — boundary catch; best-effort cleanup, must not crash teardown
        _log.warning("t1_session_lease_clear_failed", session_id=session_id, error=str(_exc))
        if not revoke_started:
            _bounded_revoke()
        return
    if outcome == _t1.T1TeardownOutcome.DISPLACED:
        _log.warning(
            "t1_session_teardown_displaced", session_id=session_id,
            msg="another process owns this session's token now; leaving its "
            "lease and token alone",
        )
    elif outcome == _t1.T1TeardownOutcome.LEFT_TO_HOLDER:
        _log.warning(
            "t1_session_teardown_lock_held", session_id=session_id,
            msg="another process is minting this session; leaving its lease "
            "and token alone",
        )


#: Upper bound on each networked teardown step, the flush and the token
#: revoke (nexus-mgu1k). Chosen, not measured: no harness SIGTERM-to-SIGKILL
#: grace is documented, so the worst case for the whole teardown is two of
#: these, not a figure checked against a real grace period.
_TEARDOWN_FLUSH_TIMEOUT_S: float = 5.0


def _open_t1_for_flush(session_id: str, session_token: str | None = None) -> Any:
    """A scratch store bound to *session_id* itself, for the flush to read.

    Never the T1 singleton (nexus-mtheb.9): the singleton is whatever scope
    this process holds now, and a handoff moves it. The store is built from
    the id the flush is GIVEN and that session's own token, which nothing
    revokes at a handoff. The token comes from, in order, the caller's
    *session_token*, the process env when it still names *session_id*, and
    the session's published lease; with none of those there is nothing to
    read the session with, and this raises rather than reaching for another
    scope. The caller closes the store."""
    from nexus.db.http_scratch_store import HttpScratchStore  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

    token = (session_token or "").strip() or None
    if token is None and _os.environ.get("NX_T1_SESSION_ID", "").strip() == session_id:
        token = _os.environ.get("NX_T1_SESSION", "").strip() or None
    if token is None:
        import nexus.config as _nexus_config  # noqa: PLC0415 — module attribute, not a by-value import (nexus-78blw ratchet)
        from nexus.db.t1 import read_t1_session_lease  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

        token = read_t1_session_lease(session_id, _nexus_config.nexus_config_dir())
    if token is None:
        raise RuntimeError(
            f"no token for T1 session {session_id!r} (none given, none in the env "
            "for it, no fresh lease): its flagged rows cannot be read"
        )
    # export_adopted_token=False: a 401 on a dead *session_token* makes this
    # store adopt the session's fresh lease token, and the default would write
    # it to NX_T1_SESSION. After a handoff swap that env names the NEW scope.
    return HttpScratchStore(
        session_id=session_id, _session_token=token, export_adopted_token=False,
    )


def _flush_flagged_t1_entries(
    session_id: str, *, session_token: str | None = None, op: str = "t1_teardown_flush",
    open_store: Callable[[], Any] | None = None,
) -> int:
    """Write the flagged T1 scratch entries of session *session_id* to T2;
    return how many are in T2 as a result. Never raises: a teardown step must
    not stop the lease clear and token revoke that follow it (nexus-mgu1k).
    *op* names the caller's write in the T2 write log: the teardown by default,
    ``t1_handoff_flush`` for the session handoff (nexus-mtheb.1). *open_store*
    hands over the store to read instead of opening one (a Codex thread tree's
    own, nexus-hxa24): it is read and closed here like an opened one.

    Reads the session it is given, never the T1 singleton (nexus-mtheb.9): a
    store is built for *session_id* with *session_token* (see
    :func:`_open_t1_for_flush` for the fallbacks), so the flush is right
    whichever scope the singleton holds when it runs, which is what lets the
    handoff tick flush after it has swapped scopes. A flush is time-ordered
    (:func:`nexus.mcp_infra.flush_rows_to_t2`): a row is written when no T2 entry
    exists or the row is newer than the entry's last update; an entry updated
    after the row was written (a user edit) is kept, logged at warning and
    counted as ``kept`` in the summary event, and the returned count excludes it.

    Only the session's OWNER and the SessionEnd hook flush. A borrower MCP's
    exit flushes nothing, by design: a borrower exit is not a session end (the
    owner still holds the session and its rows, and flushes them at its own
    exit; the SessionEnd hook covers the rest), and the borrower holds no
    ownership record, so :func:`_t1_session_shutdown` returns before reaching
    this function for it.

    Bounded as a whole: this runs inside _sigterm_handler's synchronous
    chain, and a slow or unreachable engine must not delay the lease clear
    and token revoke past the harness's shutdown grace, which would turn
    SIGTERM into SIGKILL and skip both (the nexus-c8yvj leak). Every network
    step (resolving the store, listing flagged entries, the T2 writes) runs
    in one daemon thread joined for at most _TEARDOWN_FLUSH_TIMEOUT_S; work
    still in flight at the bound is abandoned to that thread."""
    import structlog  # noqa: PLC0415 — branch-local logging in a best-effort teardown path
    _log = structlog.get_logger(__name__)
    outcome: dict[str, Any] = {}

    def _work() -> None:
        try:
            from nexus.mcp_infra import flush_rows_to_t2, t2_index_write  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

            store = open_store() if open_store is not None else _open_t1_for_flush(session_id, session_token)
            try:
                entries = list(store.flagged_entries())
            finally:
                close = getattr(store, "close", None)
                if close is not None:
                    close()
            outcome["pending"] = len(entries)
            if not entries:
                outcome["flushed"] = 0
                return

            # The write callback still returns the flushed count alone (the
            # shape every caller and test stub of t2_index_write relies on);
            # the kept count rides out beside it for the summary line.
            kept: list[int] = []

            def _write(db) -> int:
                counts = flush_rows_to_t2(db, entries, op=op, log=_log)
                kept.append(counts.kept)
                return counts.flushed

            outcome["flushed"] = t2_index_write(_write, op=op)
            _log.info(
                "t1_teardown_flush_complete", session_id=session_id, op=op,
                flushed=outcome["flushed"], kept=sum(kept), pending=outcome["pending"],
            )
        except Exception as exc:  # noqa: BLE001 — boundary catch; best-effort teardown, failure surfaced via log.warning
            outcome["error"] = str(exc)
            # Logged here, not by the caller, so an outcome that arrives after
            # the bound is recorded whenever the process lives long enough to
            # reach this line: the lifespan finally and atexit paths do. The
            # SIGTERM path does not, since _sigterm_handler calls os._exit right
            # after the teardown and that kills this thread (review of
            # a956bb57f; critique of 822d9dcec).
            _log.warning("t1_teardown_flush_failed", session_id=session_id, op=op, error=str(exc))

    worker = threading.Thread(target=_work, name="t1-teardown-flush", daemon=True)
    worker.start()
    worker.join(_TEARDOWN_FLUSH_TIMEOUT_S)
    if "flushed" in outcome:
        return outcome["flushed"]
    if "error" not in outcome:
        _log.warning(
            "t1_teardown_flush_incomplete", session_id=session_id, op=op,
            pending=outcome.get("pending"), timeout_s=_TEARDOWN_FLUSH_TIMEOUT_S,
        )
    return 0


def _t1_shutdown() -> None:
    """Close the SERVICE-backed T1 session token + lease (Branch 0,
    nexus-5daww) via :func:`_t1_session_shutdown`.

    RDR-155 P4b: the chroma leg (stop server, rmtree tmpdir, reset
    ``_t1_state.T1_ADDR``) died with the owned-chroma Branch 3; this is
    now the single idempotent teardown for the Branch-0 session state.

    Idempotent. Called from three sites (lifespan async finally,
    :func:`_sigterm_handler`, :mod:`atexit`); whichever fires first does
    the work, the others find ``_OWNED_T1_SESSION`` empty and
    short-circuit. ``_SHUTDOWN_IN_FLIGHT`` prevents re-entry from a
    signal handler that interrupted an in-flight teardown: once set,
    never cleared.
    """
    global _SHUTDOWN_IN_FLIGHT
    if _SHUTDOWN_IN_FLIGHT:
        return
    if not _OWNED_T1_SESSION:
        return
    _SHUTDOWN_IN_FLIGHT = True
    _t1_session_shutdown()


def _exit_teardown() -> None:
    """The process-exit teardown shared by :func:`_sigterm_handler` and :mod:`atexit`: the identity lease's shutdown
    runs alongside :func:`_t1_shutdown` (the flagged-row drain and token revoke, each bounded on its own) and is awaited
    after it, up to its own deadline. Starting it first and awaiting it last keeps it from delaying the data-bearing T1
    steps."""
    identity_seam.start_shutdown()
    _t1_shutdown()
    _remove_aura_state_files()
    identity_seam.await_shutdown()


def _remove_aura_state_files() -> None:
    """Remove this server's loaded-aura state files (RDR-252 Step 4). ``os._exit`` in :func:`_sigterm_handler` skips
    the ``atexit`` removal the writer registers, so the teardown both paths share does it too. Never raises."""
    try:
        from nexus.auras import session as _aura_session  # noqa: PLC0415 -- deferred: exit path

        _aura_session.remove_own_state_files()
    except Exception as exc:  # noqa: BLE001 -- an exit path must not be stopped by a leftover file
        _log.warning("aura_state_remove_on_exit_failed", error=str(exc))


def _sigterm_handler(_signo: int, _frame: Any) -> None:
    """Run the shutdown path (:func:`_exit_teardown`: the identity lease's
    shutdown alongside :func:`_t1_shutdown`) then exit.

    When invoked while the lifespan finally is already running cleanup
    (stdin-EOF + SIGTERM race observed in production after 4.12.0
    default-on shipped), ``_SHUTDOWN_IN_FLIGHT`` is already True and
    we return immediately so the in-flight teardown completes cleanly.
    Otherwise (SIGTERM-only path with no prior stdin EOF) we drive the
    shutdown ourselves and ``os._exit(0)`` to terminate.

    Why ``os._exit`` instead of ``sys.exit``: ``sys.exit`` raises
    ``SystemExit``, which propagates through anyio's TaskGroup and
    gets logged as ``mcp_server_crashed`` even though the actual
    shutdown succeeded. ``os._exit`` terminates the process
    immediately without raising; chroma is already cleaned up at
    this point so there is nothing left to coordinate.
    """
    if _SHUTDOWN_IN_FLIGHT:
        # Lifespan / atexit is already running shutdown. Don't
        # interfere -- they hold the cleanup contract for this exit.
        return

    # nexus-vpa9q: os._exit skips atexit, so drain queued search
    # telemetry here (bounded) before the process goes.
    _flush_search_telemetry_at_exit()
    _exit_teardown()
    _os._exit(0)


def _install_exit_handlers(
    register: Callable[[Callable[[], None]], Any] | None = None,
    set_signal: Callable[[int, Any], Any] | None = None,
    get_signal: Callable[[int], Any] | None = None,
) -> None:
    """Register :func:`_exit_teardown` with :mod:`atexit` and
    :func:`_sigterm_handler` for SIGTERM, SIGINT and, where the platform
    has it, SIGHUP. Called once by :func:`main`; see the comment there for
    why all of them are needed. SIGHUP is a terminal hangup: a tmux
    ``kill-server``, a closed terminal window or a dropped ssh session
    hangs up the session's pty, and the kernel sends SIGHUP to its
    foreground process group, this server included. Its default action
    ends the process with no teardown, so the T1 token and its lease file
    were left behind until they lapsed (measured on a scratch-HOME session,
    nexus-xwijj). An inherited ignore is kept: a
    session started under ``nohup`` ignores SIGHUP, and this server, its
    child, must outlive a hangup with it rather than die alone.
    *register* and *set_signal* default to ``atexit.register`` and
    ``signal.signal``; a test passes its own instead of patching the
    stdlib modules for the whole process."""
    import atexit  # noqa: PLC0415 — stdlib, deferred to the one call site
    import signal  # noqa: PLC0415 — stdlib, deferred to the one call site

    register = register or atexit.register
    set_signal = set_signal or signal.signal
    get_signal = get_signal or signal.getsignal
    register(_exit_teardown)
    set_signal(signal.SIGTERM, _sigterm_handler)
    set_signal(signal.SIGINT, _sigterm_handler)
    hangup = getattr(signal, "SIGHUP", None)  # POSIX only; Windows has no SIGHUP
    if hangup is not None and get_signal(hangup) is not signal.SIG_IGN:
        set_signal(hangup, _sigterm_handler)


# nexus-20iee (retired by nexus-sgmyl): mcp 1.x's FastMCP Settings model was a
# pydantic-settings BaseSettings with an unresolved forward reference, so it
# needed a model_rebuild() here to silence IncompleteFieldDefinitionWarning.
# mcp 2.x's Settings is a plain pydantic BaseModel; the warning cannot fire and
# tests/test_mcp_settings_warnings.py keeps watching for it.

# nexus-rjmyk: correct the SDK's cancellation response BEFORE the server
# exists, so no request can be cancelled through the unpatched path. Answering
# a cancelled request makes the client drop the whole stdio transport (ten
# measured teardowns), and the module refuses to patch a shape it cannot
# verify, so it self-retires if upstream ever fixes it.
#: Kept so ``main()`` can REPORT what happened here once logging exists.
#: This call is at import time by necessity — the offload patch replaces
#: ``Tool.from_function``, and the ``@mcp.tool()`` decorators that call it run
#: at import too — but ``configure_logging`` does not run until main(). So the
#: statuses logged from inside this call reach no handler and vanish, which is
#: exactly the invisibility the move from DEBUG to INFO was supposed to end and
#: did not: the level changed, the timing did not (nexus-dgvsz).
_SDK_PATCH_RESULTS: dict[str, str] = _apply_sdk_patches()

mcp = MCPServer("nexus", version=_server_version(), lifespan=_t1_lifespan)

# nexus-2nxoo: the per-call `mcp_tool_call` event (tool name + sorted `_meta`
# keys; INFO the first time a key-set is seen in this process, DEBUG after) is a
# `tools/call` entry in the constructed server's middleware chain (nexus-sgmyl:
# mcp 2.x; it wrapped `request_handlers` on 1.x). Never raises; main() reports
# the status.
from nexus.mcp._tool_call_log import install_tool_call_log as _install_tool_call_log  # noqa: E402 — needs the constructed server

_SDK_PATCH_RESULTS["tool_call_log"] = _install_tool_call_log(mcp)
# nexus-3ceda.3: opt-in stack sampling of a slow tools/call (NX_MCP_SLOW_CALL_S); "off" when unset.
from nexus.mcp._slow_call_watchdog import install_slow_call_watchdog as _install_slow_call_watchdog  # noqa: E402

if (_slow_status := _install_slow_call_watchdog(mcp)) != "off":  # off reports nothing, not "not applied"
    _SDK_PATCH_RESULTS["slow_call_watchdog"] = _slow_status

# RDR-215: register any ported hook_<name> tool-tier tools -- see
# nexus/mcp/hooks.py for the registration table (HOOK_TOOLS).
_register_hook_tools(mcp)

_DEFAULT_PAGE_SIZE = 10

# Minimum effective timeout for claude -p subagent tools. Planning and
# enrichment agents have been observed passing 180s / 300s overrides
# that re-trigger the class of false-positive timeouts v4.5.3 raised
# the defaults to prevent (see bead nexus-7sbf). The floor clamps
# caller-supplied values upward so agents can raise but not lower
# the effective budget.
_SUBAGENT_TIMEOUT_FLOOR = 300.0


def _clamp_subagent_timeout(requested: float, tool_name: str) -> float:
    """Clamp a caller-supplied subagent timeout to the floor.

    Emits a structured warning when a caller's requested timeout is
    below the floor so the override is visible in logs without
    blocking the call.
    """
    if requested < _SUBAGENT_TIMEOUT_FLOOR:
        import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
        structlog.get_logger().warning(
            "subagent_timeout_clamped",
            tool=tool_name,
            requested=requested,
            floor=_SUBAGENT_TIMEOUT_FLOOR,
        )
        return _SUBAGENT_TIMEOUT_FLOOR
    return requested


def _subprocess_tool_grant() -> tuple[dict[str, Any], list[str]]:
    """Build the (mcp_servers, allowed_tools) grant for tool-needing
    operator subprocesses. nexus-mawqw / Fix B.

    The agent-replacement tools (``nx_enrich_beads``, ``nx_plan_audit``)
    do open-ended codebase exploration that cannot be pre-fetched, so
    their ``claude -p`` child must be able to call nx MCP read tools plus
    the built-in file tools. We pass the conexus MCP servers *inline* via
    ``--mcp-config`` (claude_dispatch's ``mcp_servers``) so they clear the
    post-CC-2.1.162 pending-approval gate, and allowlist them by server
    key plus the read-only built-ins.

    Server keys here become the child's tool-name prefix
    (``mcp__nexus__search`` etc.), independent of the parent plugin's
    ``mcp__plugin_conexus_nexus__*`` naming — the child gets its own
    fresh, explicitly-trusted server registration.

    ``CLAUDE_PLUGIN_ROOT`` is threaded through from the current env so
    the spawned ``nx-mcp`` resolves the same plugin root as the parent;
    omitted when unset (CLI / non-plugin contexts) so we never inject a
    literal ``${...}`` placeholder.
    """
    # RDR-243 review r1 F4: the nested servers are LLM-bound by construction. The posture rides the env block of the
    # server registration itself, so it does not depend on Claude Code handing the parent's environment on (A5).
    env: dict[str, str] = {_sensitivity.POSTURE_ENV: "llm_bound"}
    plugin_root = _os.environ.get("CLAUDE_PLUGIN_ROOT")
    if plugin_root:
        env["CLAUDE_PLUGIN_ROOT"] = plugin_root

    server_env = {"env": env}
    mcp_servers: dict[str, Any] = {
        "nexus": {"command": "nx-mcp", "args": [], **server_env},
        "nexus_catalog": {"command": "nx-mcp-catalog", "args": [], **server_env},
    }
    allowed_tools = [
        "Read", "Grep", "Glob",
        "mcp__nexus", "mcp__nexus_catalog",
    ]
    return mcp_servers, allowed_tools


# nexus-mawqw / Fix A: cap how much we pre-fetch + inline into the tidy
# prompt. 30 entries at 2 KB each keeps the prompt well under any context
# pressure while covering the realistic consolidation working set.
_TIDY_MAX_ENTRIES = 30
_TIDY_MAX_CHARS_PER_ENTRY = 2000


def _tidy_prefetch(topic: str, collection: str, *, sensitivity: ReadSensitivity) -> tuple[str, int, str, bool, int]:
    """Retrieve + hydrate the entries to consolidate, server-side.

    nexus-mawqw / Fix A. The MCP server holds direct T3 access, so the
    ``tidy`` retrieval runs in-process here and the hydrated entries are
    inlined into the prompt. The ``claude -p`` child then does LLM-only
    dedup/summarise with NO tools, making ``nx_tidy`` immune to the
    post-CC-2.1.162 MCP-server-approval gate that broke the old
    subprocess-calls-MCP-tools design.

    Returns ``(entries_block, n_entries, reason, genuine_miss, withheld)``. ``reason`` is
    ``""`` when entries were retrieved, and otherwise says WHY there are none.
    ``genuine_miss`` is True for EXACTLY ONE branch — the collection really had
    nothing near the topic — so the caller can never report a failure as an
    empty result.

    ``sensitivity`` (RDR-243 Phase 2, nexus-rfvyy.7.9; census row 15) is the read posture ``nx_tidy`` took once on
    its own thread, and has no default. Both reads below go through the internal helpers behind ``search`` and
    ``store_get_many`` with it, so under ``exclude`` the engine drops sensitive chunks from the search and the
    hydration. On top of that the catalog is asked about every matched chunk: a chunk with a sensitive owner is
    removed before it is hydrated, and ``withheld`` counts them (it is the catalog check's count: chunks the
    engine already dropped are not visible to this function). A catalog that cannot say withholds every match.
    ``withheld`` is 0 under ``include``.

    nexus-1obui: this previously collapsed six distinct outcomes to ``("", 0)``
    — search raised, search returned an unstructured payload, zero ids, hydrate
    raised, hydrate returned a structured error, zero non-empty bodies — and the
    caller rendered all six as "nothing to consolidate". A T3 outage mid-tidy was
    indistinguishable from a genuinely empty topic, and a threshold drop (the
    common case, since consolidation wants a WIDER net than lookup does) read as
    proof the collection held nothing. Every branch now names itself.
    """
    try:
        hits = _search_render(
            query=topic,
            corpus=collection,
            limit=_TIDY_MAX_ENTRIES,
            structured=True,
            sensitivity=sensitivity,
        )
    except Exception as exc:  # noqa: BLE001 — best-effort path; must not crash caller
        import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
        structlog.get_logger().debug("tidy_prefetch_search_failed", exc_info=True)
        return "", 0, f"retrieval FAILED ({type(exc).__name__}: {exc})", False, 0
    if not isinstance(hits, dict):
        # search() returns a human-readable string on no-match / error.
        return "", 0, f"retrieval returned an unstructured payload: {str(hits)[:300]}", False, 0
    ids = hits.get("ids") or []
    if not ids:
        # nexus-1obui: the uro6c threshold diagnostic now rides along on the
        # structured zero-hit, so a drop can be reported as a drop.
        reason = hits.get("no_results_reason") or "no entries matched the topic"
        dropped = bool(hits.get("threshold_dropped"))
        if dropped:
            reason = f"RETRIEVAL THRESHOLD DROPPED every candidate — {reason}"
        return "", 0, str(reason), not dropped, 0
    cols = hits.get("chunk_collections") or hits.get("collections") or [collection]
    withheld = 0
    if sensitivity == "exclude":
        from nexus.doc_sensitivity import SensitivityUnknown, flagged_owners_of_chashes  # noqa: PLC0415 — deferred: light, used only under the scope

        try:
            refused = set(flagged_owners_of_chashes([str(i) for i in ids]))
        except SensitivityUnknown as exc:
            # RDR-243 review r1 F6: a catalog outage is not a finding that the entries are sensitive. Nothing is
            # sent to the model (fail closed), and the caller is told the check could not run, as a failure.
            _log.warning("tidy_prefetch_sensitivity_unknown", matched=len(ids), error=exc.detail)
            return "", 0, (
                f"the sensitivity check was unavailable ({exc.detail}); nothing was consolidated, "
                "so the collection's contents for this topic are UNKNOWN"
            ), False, 0
        if refused:
            _log.info("tidy_prefetch_sensitive_withheld", withheld=len(refused), matched=len(ids))
            per_id_cols = len(cols) == len(ids)
            keep = [k for k, i in enumerate(ids) if str(i) not in refused]
            withheld = len(ids) - len(keep)
            ids = [ids[k] for k in keep]
            if per_id_cols:
                cols = [cols[k] for k in keep]
            if not ids:
                return "", 0, f"all {withheld} matching entries are withheld as sensitive", True, withheld

    try:
        # The prefetch reads ``contents`` only; skip the owner lookup behind ``source_notes``.
        with without_source_notes():
            hydrated = _store_get_many_impl(
                ids,
                cols,
                max_chars_per_doc=_TIDY_MAX_CHARS_PER_ENTRY,
                structured=True,
                sensitivity=sensitivity,
            )
    except Exception as exc:  # noqa: BLE001 — best-effort path; must not crash caller
        import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
        structlog.get_logger().debug("tidy_prefetch_hydrate_failed", exc_info=True)
        return "", 0, (
            f"matched {len(ids)} entries but HYDRATION FAILED "
            f"({type(exc).__name__}: {exc})"
        ), False, withheld
    if isinstance(hydrated, dict) and hydrated.get("error"):
        # store_get_many caught an internal error and returned it as a
        # structured field rather than raising. Surface it at DEBUG so a
        # T3 outage during tidy is diagnosable instead of vanishing.
        import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
        structlog.get_logger().debug(
            "tidy_prefetch_hydrate_error", error=hydrated["error"],
        )
    contents = hydrated.get("contents") if isinstance(hydrated, dict) else None
    if not contents:
        err = hydrated.get("error") if isinstance(hydrated, dict) else None
        return "", 0, (
            f"matched {len(ids)} entries but HYDRATION RETURNED NO CONTENT"
            + (f" ({err})" if err else "")
        ), False, withheld
    blocks: list[str] = []
    for i, (doc_id, raw) in enumerate(zip(ids, contents), start=1):
        # nexus-c0sdc: store_get_many truncates at _TIDY_MAX_CHARS_PER_ENTRY.
        # Before nexus-lugwx it appended a bare "…" with no marker, so the
        # tool-free child saw an ellipsis mid-sentence and concluded the
        # ENTRY was broken — tidy told operators to re-ingest healthy 6-9 KB
        # documents. Silent truncation is against house doctrine
        # (nexus-2xjge) and it inverts tidy's purpose for exactly the entries
        # most worth consolidating. The body now carries the marker from the
        # cut itself; the header repeats it so the prompt's caveat has a
        # header to point at.
        raw = raw or ""
        display_truncated = raw.endswith(
            display_truncation_marker(_TIDY_MAX_CHARS_PER_ENTRY)
        )
        body = raw.strip()
        if not body:
            continue
        header = f"--- Entry {i} (id={doc_id})"
        if display_truncated:
            header += (
                f" [TRUNCATED FOR DISPLAY at {_TIDY_MAX_CHARS_PER_ENTRY} chars"
                " — a display limit, NOT a defect in the stored entry]"
            )
        blocks.append(f"{header} ---\n{body}")
    if not blocks:
        return "", 0, (
            f"matched and hydrated {len(ids)} entries but every body was EMPTY"
        ), False, withheld
    return "\n\n".join(blocks), len(blocks), "", False, withheld


# ── Tier-discipline telemetry (Phase 1A nexus-kren) ─────────────────────────


# nexus-pyzk7: telemetry is best-effort (a failed write must never break a tool
# call), but a SILENT drop is the exact bug this bead fixes. When the persist
# raises — service 5xx/timeout, or a backend with no such store — log ONCE per
# table so the loss is visible in the process log instead of vanishing.
_telemetry_drop_warned: set[str] = set()


def _warn_telemetry_drop(table: str, exc: BaseException) -> None:
    if table in _telemetry_drop_warned:
        return
    _telemetry_drop_warned.add(table)
    import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
    structlog.get_logger(__name__).warning(
        "telemetry_write_dropped",
        table=table,
        error=f"{type(exc).__name__}: {exc}",
        note="telemetry row not persisted (best-effort); subsequent drops for "
             "this table are suppressed this process (per-table suppression "
             "shipped in nexus-pyzk7).",
    )


def _record_tier_write(
    *,
    tool: str,
    tier: str,
    agent: str | None = None,
    project: str | None = None,
    target_title: str | None = None,
) -> None:
    """Append one row to ``tier_writes`` recording a tier-write call.

    Best-effort: any exception is swallowed. Telemetry must NEVER break
    the hot path of the calling tool. ``session_id`` is resolved by
    :func:`nexus.session.resolve_session_id`; rows from a process
    with no bound Claude session are attributed to ``"unknown"`` so
    operators can grep for the sentinel and rows are never lost.

    Phase 1A of the tier-discipline restoration initiative
    (memory: tier-discipline-audit-2026-05-06). Issue #594 / nexus-9e9a
    routed the resolution chain through ``resolve_session_id``
    so this site agrees with the T1 chunk store and the SessionEnd
    launcher on attribution.

    Lazy imports inside this function so monkey-patches of
    ``nexus.mcp_infra.t2_ctx`` in tests are picked up at call time
    rather than frozen at module-import time.
    """
    try:
        from datetime import datetime, timezone  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

        from nexus.mcp_infra import t2_ctx  # noqa: PLC0415 — circular-dep avoidance (mcp package import deferred)
        from nexus.session import resolve_session_id  # noqa: PLC0415 — circular-dep avoidance (lifecycle module imports mcp at top)

        from nexus.mcp.thread_identity import call_tree_session_id  # noqa: PLC0415 — a Codex thread tree's session

        session_id = call_tree_session_id() or resolve_session_id() or "unknown"
        ts = datetime.now(timezone.utc).isoformat()
        with t2_ctx() as t2:
            # nexus-pyzk7: route through the telemetry store, which persists
            # via the service (POST /v1/telemetry/tier_writes/record) — no raw
            # ``.conn`` reach, no silent drop. The SQLite branch this comment
            # used to name went away with the T2 stores (RDR-158 P4).
            t2.telemetry.record_tier_write(
                session_id=session_id, ts=ts, tool=tool, tier=tier,
                agent=agent, project=project, target_title=target_title,
            )
    except Exception as exc:  # noqa: BLE001 — best-effort telemetry, must not crash caller (warned once via _warn_telemetry_drop)
        # Best-effort. Telemetry breaking a tool call is the worst kind of
        # regression — but warn once so the drop is visible, not silent.
        _warn_telemetry_drop("tier_writes", exc)


# ── Post-store hooks (process-local registry constructed above) ─────────────
#
# RDR-095 + symmetric-fire follow-up: every storage event (MCP ``store_put``
# or CLI bulk ingest) fires the three chains on a ``HookRegistry`` threaded
# top-down from the entry point. For MCP the entry point is module load
# time (long-running server process); ``_hooks`` is constructed above and
# ``_install_default_hooks`` wires the load-bearing default consumers:
#
# * Three batch hooks (chash dual-write, taxonomy assign, manifest write)
#   for the cross-cutting catalog / index correctness work.
# * One document hook (RDR-089 aspect-extraction enqueue) which writes to
#   aspect_extraction_queue (microsecond-scale) and lazy-spawns a
#   background worker that drains the queue and invokes the synchronous
#   extract_aspects.
#
# Registration order within the batch chain is load-bearing: chash
# dual-write must precede taxonomy assignment so chash rows exist before
# topic assignment runs.

# ── Registered tools ─────────────────────────────────────────────────────────


def _append_fanout_excluded_note(text: str, excluded: list[str]) -> str:
    """Append a one-line footer naming collections the default fan-out
    floor excluded (nexus-rbhci review finding: silent exclusion reads as
    a genuine miss -- the same class of problem ``_no_results_message``'s
    nexus-pebfx.8 failed-collections note already solves for backend
    errors). Appended AFTER any ``_cap_text_result`` truncation, same as
    that function's own capped-result marker, so it is never itself
    truncated away. No-op when nothing was excluded.
    """
    if not excluded:
        return text
    return f"{text}\n[excluded below fan-out floor: {', '.join(excluded)}]"


def _chash_allow_dropped(diagnostics: list) -> int:
    """Rows a document-confined search dropped because the engine returned them outside ``chash_allow`` (nexus-jypmj:
    the engine ignored the key). 0 for an unconfined search."""
    return sum(int(getattr(d, "chash_allow_dropped", 0) or 0) for d in diagnostics or ())


def _chash_allow_note(diagnostics: list) -> str:
    """The sentence that tells a reader the engine did not honour the document filter, or ""."""
    n = _chash_allow_dropped(diagnostics)
    if not n:
        return ""
    return (
        f"Note: {n} row(s) the engine returned were outside the document filter (chash_allow) and were dropped; "
        "the engine did not apply the filter on this call."
    )


def _failed_collections_note(diagnostics: list) -> str:
    """The "N collection(s) excluded by service errors" sentence, or ""
    when nothing was excluded (nexus-vply6 fix round 2, point 2 — Sam's
    scope ruling: this must reach the model's TEXT regardless of whether
    the overall call returned zero or partial results). Pure function of
    the diagnostics list populated by ``search_cross_corpus(diagnostics_out=...)``.

    Split out of ``_no_results_message`` (which still uses it for the
    zero-results case) so the non-empty-results success paths in
    ``search``/``query`` can append the SAME sentence — pre-fix this note
    only ever reached a caller on a total-zero-results call, so a genuine
    partial degrade (real hits from the healthy majority, one collection
    quietly skipped) told the model nothing was excluded at all.
    """
    if not diagnostics:
        return ""
    failed = diagnostics[0].failed_collections
    if not failed:
        return ""
    return (
        f"Note: {len(failed)} collection(s) were excluded by service "
        "errors and NOT searched: "
        + "; ".join(f"{c}: {e}" for c, e in failed.items())
    )


def _no_results_message(diagnostics: list, *, base: str = "No results.") -> str:
    """Surface a threshold-drop instead of a silent zero-hit (nexus-uro6c).

    When the distance threshold dropped EVERY candidate of some collection
    (``SearchDiagnostics.worst_offender``), report the closest dropped
    distance + the threshold that blocked it, so the caller can relax the
    ``threshold`` knob rather than conclude "nothing matched". Falls back to
    *base* when nothing was dropped — a genuine miss (raw candidate count 0).

    Pure function of the diagnostics list populated by
    ``search_cross_corpus(diagnostics_out=...)``; the engine itself never
    emits this (MCP does not write stderr).
    """
    if not diagnostics:
        return base
    # nexus-pebfx.8: collections the backend refused to serve were skipped,
    # not searched — a zero-hit must say so or it reads as a genuine miss.
    failed_note = _failed_collections_note(diagnostics)
    suffix = f" {failed_note}" if failed_note else ""
    allow_note = _chash_allow_note(diagnostics)  # nexus-jypmj: every row the engine returned was outside the filter
    if allow_note:
        suffix += f" {allow_note}"
    worst = diagnostics[0].worst_offender()
    if worst is None:
        return base + suffix
    name, threshold, top_distance = worst
    thr = f"{threshold:.4f}" if threshold is not None else "the per-corpus default"
    return (
        f"{base} Closest candidate was dropped at distance {top_distance:.4f} "
        f"(threshold {thr}, collection {name}). Re-run with "
        f"threshold={top_distance + 0.05:.2f} (or higher) to include it."
        + suffix
    )


def _structured_no_results(diagnostics: list, *, base: str = "No results.") -> dict:
    """Zero-hit STRUCTURED payload that carries the uro6c diagnostic (nexus-1obui).

    ``_no_results_message`` has surfaced a threshold drop on the prose path since
    nexus-uro6c, expressly so a caller can "relax the ``threshold`` knob rather
    than conclude 'nothing matched'". ``structured=True`` discarded it and
    returned bare empty lists, so every programmatic consumer — ``nx_tidy``, the
    plan-runner step-output contract, anything reading ``ids``/``distances`` —
    could not tell "the threshold dropped every candidate" from "this topic is
    genuinely absent". Measured 2026-08-27: ``nx_tidy`` reported "nothing to
    consolidate" on a topic whose two nearest entries had been dropped at 0.629
    and 0.645, and which a plain prose ``search`` returned.

    Additive only. The seven populated-branch keys keep their exact shape and meaning, so
    existing consumers are unaffected; the new keys are present on zero-hit
    payloads for callers that want to discriminate.
    """
    worst = diagnostics[0].worst_offender() if diagnostics else None
    out: dict = {
        "ids": [], "tumblers": [], "distances": [], "hybrid_scores": [],
        "collections": [], "chunk_collections": [], "chunk_text_hash": [],
        "no_results_reason": _no_results_message(diagnostics, base=base),
        # A caller must not have to parse prose to branch on this.
        "threshold_dropped": worst is not None,
    }
    if _chash_allow_dropped(diagnostics):
        out["chash_allow_dropped"] = _chash_allow_dropped(diagnostics)
    if worst is not None:
        name, threshold, top_distance = worst
        out["closest_dropped"] = {
            "collection": name,
            "threshold": threshold,
            "distance": top_distance,
            "retry_threshold": round(top_distance + 0.05, 2),
        }
    return out


# Note: catalog server also registers a "search" tool. No collision — Claude Code
# disambiguates by server prefix (mcp__plugin_conexus_nexus__search vs
# mcp__plugin_conexus_nexus-catalog__search).
def _search_render(
    query: str,
    corpus: str = "knowledge,code,docs",
    limit: int = 10,
    offset: int = 0,
    where: str = "",
    cluster_by: str = "",
    topic: str = "",
    structured: bool = False,
    threshold: float | None = None,
    lexical: bool = False,
    *,
    sensitivity: ReadSensitivity,
) -> "str | dict":
    """Business logic for the ``search`` MCP tool. Paged results (``offset=N`` for next page).

    ``sensitivity`` (RDR-243 Phase 2, nexus-rfvyy.7.8) is required and has no default: the ``search`` tool
    reads :func:`nexus.sensitivity.read_sensitivity` once on its own thread and hands the value down, so the
    retrieval's worker threads never consult the ContextVar. It is part of the page-cache key.

    Private render function — NOT ``@mcp.tool()``-decorated. This is what
    plan-runner, ``nx doc cite`` (``_phase5_search``), and every direct
    in-process caller import and call; its ``str``/``dict`` return contract
    (keyed on the ``structured`` bool) is unchanged from before nexus-6jlki
    and must stay that way; the wire-facing ``search()`` wrapper below only
    enforces the page cap and passes the result through (nexus-099mn).

    Ranking: with ``cluster_by=""`` (the default), results are ranked by
    ``hybrid_score`` — vector similarity blended with ``frecency_score``
    (code__ collections, honouring the ``.nexus.yml`` ``[tuning]`` weights
    resolved from THIS MCP SERVER PROCESS'S OWN LAUNCH DIRECTORY, not the
    repo the caller may be asking about, and the ``search.hybrid_default``
    flag) plus the RDR-055 bibliographic quality boost (knowledge__/docs__/
    rdr__ collections with citation metadata) — via
    ``search_engine.apply_ranking_boosts``, the same function ``nx search``
    calls. ``distances`` in ``structured=True`` output is always the raw
    vector distance, unaffected by the boost — only result ORDER changes.

    ``cluster_by="semantic"`` is DIFFERENT: it preserves the cluster-grouped
    display order ``search_cross_corpus`` produced (topic/Ward clustering,
    each cluster's own internal ordering), full stop — the hybrid/bib boost
    is still computed but its reordering is fully discarded to keep same-
    cluster results contiguous for the text renderer, so in this mode the
    boost's REORDERING has no effect on what the caller sees, in either
    text or ``structured=True`` output. The scores themselves ARE visible as
    of nexus-la5pr — ``hybrid_scores`` in the structured dict, ``s=`` in the
    text render — so in this mode a caller can see a page whose order does
    not follow them, which is the point of this paragraph. Use
    ``cluster_by=""`` when boosted ranking matters.

    File diversity (nexus-0bmhd, 2026-09-01): a text render (``structured=
    False``) caps display to at most 2 chunks per file
    (``search_engine.apply_file_diversity_cap``) so one large file cannot
    fill an entire page — a reordering applied to display order only,
    never to ``hybrid_score``. ``structured=True`` (the plan-runner's
    machine/precision signal) always sees the uncapped, fully-ranked
    order. ``cluster_by="semantic"`` skips the cap in both modes, to keep
    same-cluster results contiguous for the renderer.

    Args:
        query: Search query string
        corpus: Corpus prefixes or collection names, comma-separated. "all" for everything.
        limit: Page size (default 10)
        offset: Skip N results for pagination (default 0)
        where: Metadata filter (KEY=VALUE, comma-separated). Ops: = >= <= > < !=
        cluster_by: "semantic" for topic/Ward clustering (default), empty to disable
        topic: Pre-filter to documents in this topic label (from nx taxonomy discover)
        structured: Return the ``{ids, tumblers, distances, hybrid_scores, collections,
            chunk_collections, chunk_text_hash}`` dict (plus ``also_in``/``also_in_ids`` when a
            row stands for identical chunks in other collections, and ``next_offset`` when more
            rows may follow; GH #1524) instead of human-readable string.  Used by the plan runner so ``$stepN.ids``
            references resolve to actual chunk IDs.
        threshold: Override the per-collection distance threshold uniformly
            (raw cosine distance, lower is stricter). Pass ``float('inf')``
            to disable filtering entirely. ``None`` (default) uses per-corpus
            config thresholds. RDR-087 Phase 1.1 workaround for silent
            threshold-drop on dense-prose collections.
    """
    try:
        from nexus.config import get_tuning_config, is_local_mode, load_config  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
        from nexus.filters import sanitize_query  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
        from nexus.rerank_budget import RerankBudget  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
        from nexus.search_engine import (  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
            apply_file_diversity_cap,
            apply_ranking_boosts,
            benign_held_degrades as _benign_held_degrades,
            boost_window_size,
            engine_held_slots as _engine_held_slots,
            flag_displayed_contradictions,
            restore_held_slots as _restore_held_slots,
            search_cross_corpus,
        )

        cfg = load_config()
        if cfg.get("search", {}).get("query_sanitizer", True):
            query = sanitize_query(query)

        t3 = _get_t3()
        # nexus-z4j8d review finding 2: route through the shared
        # _resolve_corpus_target helper instead of carrying this file's
        # own inline copy of the same "all"-expansion + t3_collection_name
        # (nexus-hmxi) + resolve_corpus logic -- one implementation
        # instead of two that can drift (query()'s plain-corpus branch was
        # exactly that drift: nexus-z4j8d fix 1).
        fanout_excluded = []
        target = _resolve_corpus_target(corpus, t3, excluded_out=fanout_excluded)

        if not target:
            return f"No collections match corpus {corpus!r}"

        where_dict = _parse_where_str(where)

        # nexus-e4srp: page-turn cache. Each stateless page call re-embeds the
        # query server-side and re-fetches every earlier page's rows. Instead:
        # over-fetch a small lookahead window on a fresh retrieval identity and
        # serve subsequent pages from it (one query embed per burst). The
        # cached list is post-sort, so cached pages are byte-identical to what
        # the uncached path would render.
        need = offset + limit
        fetch_n = need + limit * _PAGE_LOOKAHEAD_PAGES
        # nexus-cbg2s: the boosts normalise over this many nearest rows, not
        # over however deep the pool happens to be, so the page does not move
        # with the fetch depth. Fixed by the page size alone (never by offset),
        # so every page of one query is cut from the same ordering.
        boost_window = boost_window_size(limit)
        # ``lexical`` MUST be in this tuple. It changes WHICH rows are
        # retrieved, so a lexical call that reused a vector-only page would be
        # served silently-wrong results inside the 120s TTL.
        # Found by the RDR-217 enrichment pass before the parameter existed.
        #
        # The document confinement's chunk-hash restriction (nexus-jypmj,
        # ``active_chash_allow``) changes WHICH rows come back just as
        # ``lexical`` does, so it is in the key: a confined call must never
        # be served an unconfined page (or another document's), and an
        # unconfined call must never be served the confined one. A digest of
        # the sorted set, with ``None`` (no restriction) distinct from an
        # empty list (a restriction that admits nothing).
        from nexus.plans.document_confinement import active_chash_allow  # noqa: PLC0415 — leaf stdlib module; deferred like this function's other imports

        _allow = active_chash_allow()
        allow_key = None if _allow is None else hashlib.sha256("\n".join(sorted(_allow)).encode()).hexdigest()
        # RDR-134 Step 7: a plan step's topic route changes which rows come back too, so a routed call and an
        # unrouted one never share a page.
        from nexus.plans.topic_route_scope import active_topic_route  # noqa: PLC0415 — leaf module, deferred like the one above

        _route = active_topic_route()
        route_key = None if _route is None else json.dumps(_route, sort_keys=True)
        cache_key = (
            query, tuple(target), where or "", cluster_by or "",
            topic or "", threshold, lexical, boost_window, allow_key, route_key, sensitivity,
        )
        clustered = bool(cluster_by)
        # Always pass taxonomy for topic grouping + topic boost (RDR-070).
        # Wrapped in context manager to avoid connection leak.
        # nexus-uro6c: capture threshold-filter diagnostics so a silent
        # zero-hit can surface the closest dropped candidate (the MCP tool
        # turns it into an actionable message; the engine still emits no stderr).
        diag: list = []
        #: nexus-zdzm5: set when a lexical call's server rerank degraded, so
        #: its lexical rows went back to vector-distance order (RDR-188 Gap 2:
        #: a degrade is surfaced, never only logged).
        rerank_note: str | None = None
        # RDR-243 review r1 F8: an ``exclude`` read bypasses the page-turn cache, both ways. A page cached before a
        # document was flagged (the flag can be set from another process) would otherwise be served under
        # ``exclude`` for up to the TTL. Page turns under ``exclude`` re-run the retrieval.
        use_page_cache = sensitivity != "exclude"
        # GH #1524: the page is cut from the collapsed list (one row per identical chunk across
        # collections, the best-ranked kept and the others named on it, as query() does), but the page
        # cache holds the rows as fetched: its "exhausted" test compares that count with the fetch
        # depth, and a collapsed count would read a full window as the end of the corpus. When the
        # collapse leaves fewer rows than the page needs and the engine was not exhausted, fetch
        # again, deeper (critique of 0f2e04cae).
        raw_n = 0
        # nexus-nnhwh: the refetch rounds below are one client search, so they spend one rerank budget.
        rerank_budget = RerankBudget.for_search(cfg, local_mode=is_local_mode())
        for _round in range(_COLLAPSE_REFETCH_ROUNDS + 1):
            cached = _page_cache_get(cache_key, need) if (use_page_cache and _round == 0) else None
            #: nexus-ml9vu: the row-preferred model resolver the retrieval builds,
            #: handed to the boosts so the calibration reads the same rows.
            model_of_out: list = []
            if cached is not None:
                results, diag, rerank_note = cached
            else:
                results = None
            if results is None:
                diag = []
                rerank_note = None
                # nexus-zdzm5 (RDR-217 A2): a lexical row's vector distance is
                # usually the worst in its window, and RDR-217 forbids ordering
                # across the two legs by distance. Only the server rerank scores
                # rows on their text, and this path never asked for it, so
                # lexical=true changed the page's scores and not its rows. Ask
                # for it whenever lexical is on (the CLI already reranks the
                # multi-collection case; see search_cmd.py).
                lexical_rerank = lexical and bool(getattr(t3, "supports_server_rerank", False))
                rerank_meta: dict = {}
                # ``telemetry`` wired for RDR-087 Phase 2.2 hot-path logging;
                # opt-out via ``telemetry.search_enabled=false`` in .nexus.yml.
                # nexus-vpa9q: telemetry and taxonomy both go through the pooled
                # shared T2 client; no per-call T2Database.
                results = search_cross_corpus(
                    query, target, n_results=fetch_n, t3=t3, where=where_dict,
                    cluster_by=cluster_by or None,
                    catalog=_get_catalog(),
                    # nexus-2k66t.6: this tool shows the superseded mark in both modes (the text line, the
                    # dict's superseded_by), so it is the one caller that demotes
                    link_boost=False, mark_superseded=True,
                    taxonomy=_search_taxonomy(),
                    topic=topic or None,
                    threshold_override=threshold,
                    lexical=lexical,
                    telemetry=_search_telemetry_sink(),
                    diagnostics_out=diag,
                    rerank=lexical_rerank,
                    rerank_meta_out=rerank_meta if lexical_rerank else None,
                    content_chars=_MCP_CONTENT_CHARS,
                    # nexus-ann50: measured without server rerank only; a reranked
                    # page is pool-sensitive (nexus-abdp2), so it keeps the full k.
                    per_collection_k_cap=None if lexical_rerank else _MCP_PER_COLLECTION_K,
                    model_of_out=model_of_out,
                    sensitivity=sensitivity,
                    rerank_budget=rerank_budget,
                )
                # hybrid scoring + RDR-055 E2 quality boost — parity
                # with the CLI (search_cmd.py), which has applied both since
                # RDR-055 / the frecency-scoring work. Before this fix the MCP
                # path ranked by raw vector distance only and never read
                # frecency_score or bib_citation_count at all.
                _cluster_order = [_row_key(r) for r in results] if clustered else None
                # RDR-243 Phase 3 fix r1 (nexus-rfvyy.8): rows the engine held back from a text-exporting reranker keep
                # the slot it merged them into; read before apply_ranking_boosts re-sorts the list.
                held_slots = _engine_held_slots(results) if lexical_rerank else []
                results = apply_ranking_boosts(
                    results,
                    hybrid=cfg.get("search", {}).get("hybrid_default", False),
                    tuning=get_tuning_config(),
                    catalog=_get_catalog(),
                    window=boost_window,
                    model_of=model_of_out[-1] if model_of_out else None,
                )
                if lexical_rerank:
                    # Same consumption as the CLI's: scored rows lead in server
                    # relevance order; rows beyond the engine's rerank cap follow
                    # in boosted order, since the two scales differ. RDR-210
                    # Technical Design 12 (nexus-hf29s): when a collection
                    # DEGRADED and others were scored, "scored rows lead" would
                    # sink the degraded family's rows, so every row stays in the
                    # calibrated hybrid_score order apply_ranking_boosts set.
                    # An all-sensitive collection's "no rerank performed" degrade is the engine holding every row back,
                    # not a failure: it is not a degrade here (fix r1, review S2) and does not flip the page to the
                    # calibrated order.
                    benign = _benign_held_degrades(rerank_meta, results)
                    degraded = sorted(c for c, m in rerank_meta.items() if m.get("degraded") and c not in benign)
                    scored = [r for r in results if "rerank_score" in r.metadata]
                    partial_rerank = bool(degraded) and bool(scored)
                    if partial_rerank:
                        # apply_ranking_boosts already ordered the rows (calibrated
                        # window order, then distance order past the window).
                        pass
                    else:
                        for r in scored:
                            r.hybrid_score = float(r.metadata["rerank_score"])
                        scored.sort(key=lambda r: float(r.metadata["rerank_score"]), reverse=True)
                        held_ids = {id(r) for _slot, r in held_slots}
                        # Held rows return to the engine's slots (a sensitive top-1 stays top-1).
                        results = _restore_held_slots(
                            scored + [r for r in results if "rerank_score" not in r.metadata and id(r) not in held_ids],
                            held_slots,
                        )
                    if benign and not degraded:
                        rerank_note = (
                            f"{len(benign)} collection(s) not reranked: every candidate row is sensitive and is held "
                            "back from the reranker"
                        )
                    if degraded:
                        # nexus-nnhwh: rerank stopped for this search (budget, engine deadline or ONNX queue); the whole page is unscored.
                        budget_spent = any(rerank_meta[c].get("rerank_budget_spent") for c in degraded)
                        rerank_note = (
                            ("rerank stopped for this search (see search.rerank_budget_seconds), so " if budget_spent else "")
                            + f"lexical rerank degraded in {len(degraded)} collection(s) "
                            f"({', '.join(degraded[:3])}{', ...' if len(degraded) > 3 else ''}); "
                            + (
                                "all rows are in calibrated distance order"
                                if partial_rerank or budget_spent
                                else "their lexical rows are in vector-distance order and may be cut"
                            )
                        )
                if clustered:
                    # apply_ranking_boosts sorts by hybrid_score globally, which
                    # would scatter same-cluster results apart — the text
                    # renderer below assumes cluster labels appear CONTIGUOUSLY
                    # (the `current_cluster` grouping further down). Boosted
                    # hybrid_score values are kept on each result; only the
                    # display ORDER is restored to the cluster-grouped order
                    # search_cross_corpus produced.
                    # By row, not by id (nexus-tko2w): a chunk several documents hold comes back
                    # once per document with the same id and a different ``doc_id``, and an
                    # id-keyed map would keep one of the two and return it twice.
                    _by_row: dict[tuple, list] = {}
                    for r in results:
                        _by_row.setdefault(_row_key(r), []).append(r)
                    results = [_by_row[k].pop(0) for k in _cluster_order if _by_row.get(k)]
                    if lexical_rerank:
                        # The restore above would put a lexical row back in its
                        # distance position (review finding on a463fa4ce). Keep
                        # clusters contiguous, but order the clusters by their
                        # best rerank score and each cluster's rows by score,
                        # scored rows first.
                        def _score(r) -> float:
                            if partial_rerank:
                                # Mixed scales: the calibrated hybrid_score orders
                                # every row (Technical Design 12, nexus-hf29s).
                                return r.hybrid_score
                            s = r.metadata.get("rerank_score")
                            return float(s) if s is not None else float("-inf")

                        groups: dict[str, list] = {}
                        for r in results:
                            # Topic grouping labels rows _topic_label, Ward
                            # clustering _cluster_label (search_engine.py).
                            key = r.metadata.get("_cluster_label") or r.metadata.get("_topic_label", "")
                            groups.setdefault(key, []).append(r)
                        ordered = sorted(groups.values(), key=lambda g: max(_score(r) for r in g), reverse=True)
                        results = [r for g in ordered for r in sorted(g, key=_score, reverse=True)]
                # Non-clustered results are now ranked by hybrid_score
                # (apply_ranking_boosts' own sort) rather than raw distance.
                if use_page_cache:
                    _page_cache_put(cache_key, results, fetch_n, diag, note=rerank_note)
            raw_n = len(results)
            exhausted = raw_n < fetch_n if cached is None else _page_cache_exhausted(cache_key)
            collapsed = _collapse_identical_chunk_results(results)
            if len(collapsed) >= need or exhausted or _round == _COLLAPSE_REFETCH_ROUNDS:
                break
            fetch_n = 2 * max(fetch_n, 0 if cached is None else _page_cache_depth(cache_key))
        results = collapsed
        if not results:
            if structured:
                return _structured_no_results(diag)
            return _append_fanout_excluded_note(_no_results_message(diag), fanout_excluded)

        # nexus-0bmhd: render-layer file-diversity cap. `results` was just
        # cached above (fresh path) or read back unmodified (cache-HIT
        # path, `cached = _page_cache_get(...)`) — never cap THAT list and
        # never cache the capped list, or a later structured=True read of
        # the same cache_key would see the capped order. `structured=True`
        # is the plan-runner's machine/precision signal (nx_answer
        # auto-injects it for every retrieval step, plans/runner.py
        # ~1383): it gets the true ranked order, uncapped. `clustered`
        # (`cluster_by="semantic"`) is skipped too — its display order is
        # cluster-grouped and the renderer below assumes cluster labels
        # appear contiguously; interleaving a file cap into that order
        # would break the grouping the renderer relies on.
        display_results = (
            results if (structured or clustered)
            else apply_file_diversity_cap(results, window=boost_window)
        )

        # Apply pagination. ``total`` is the number of rows the pool holds after
        # the threshold, which depends on how many rows were fetched (per-collection
        # k, and the page lookahead), so "of N" still varies with k even though the
        # page above it does not (nexus-cbg2s). It was never a corpus-wide count.
        total = len(display_results)
        page = display_results[offset:offset + limit]
        if not page:
            _off_msg = f"No results at offset {offset} (total {total})."
            if structured:
                return _structured_no_results(diag, base=_off_msg)
            return _append_fanout_excluded_note(_off_msg, fanout_excluded)

        # Record search trace for RDR-061 E2 retrieval feedback correlation.
        # Non-fatal — session may be unavailable in test contexts.
        try:
            t1, _ = _get_t1()
            session_id = t1.session_id if hasattr(t1, "session_id") else ""
            if session_id:
                _record_search_trace(
                    session_id,
                    query,
                    [(r.id, r.collection) for r in page],
                )
        except Exception:  # noqa: BLE001 — best-effort path; failure logged via log.debug, must not crash caller
            import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
            structlog.get_logger().debug("relevance_trace_record_failed", exc_info=True)

        # RDR-243 Phase 3 (nexus-rfvyy.8.2): the output posture, over the rows of THIS page after every boost, cap and
        # slice (what the reader would see). Under withhold a sensitive row keeps its slot in the text render as a stub
        # and leaves the structured one; under flag it is shown with a badge.
        posture = _OutputPosture.for_facts([_result_facts(r) for r in page])

        # Structured return for plan-runner step output contract.
        # Resolves $stepN.ids / $stepN.collections / $stepN.distances refs.
        # RDR-086 Phase 3.1: chunk_text_hash forwarded per-result so callers
        # can build chash:<hex> citations without a second fetch.
        #
        # Review #7: ``collections`` is dedup'd (plan-runner contract) while
        # ``chunk_collections`` is per-result aligned with ``ids`` so
        # consumers that need per-chunk origin (e.g. ``nx_answer``) get
        # the right collection for every hit, not just the top result.
        if structured:
            # nexus-vply6 fix round 2, point 2: "warnings" is additive and
            # CONDITIONAL via the ``**`` spread below -- absent entirely
            # when there is nothing to warn about (a spread's keys are not
            # statically knowable, so test_mcp_tool_description_lint.py's
            # AST-literal derivation never sees it as part of this dict's
            # documented shape, and test_search_structured_true_wire_call_
            # unchanged's "no new keys" pin keeps passing for the clean
            # case). Present only when a collection was excluded, so the
            # plan-runner's own step-output envelope ($stepN.warnings)
            # carries the SAME note the CLI/text surfaces get, even though
            # real results (from the healthy majority) are still returned.
            # MUST stay a literal ``return {...}`` (not a named
            # intermediate variable) -- _ast_return_keys only recognizes a
            # dict literal directly at the return statement.
            shown = posture.keep(page)  # RDR-243 Phase 3: a withheld row leaves the structured result (counted below)
            return {
                "ids": [r.id for r in shown],
                # nexus-kkqv7: search_cross_corpus attaches the catalog
                # tumbler as ``doc_id`` (_attach_doc_ids_from_catalog);
                # nothing sets ``tumbler``, so this read every row as "".
                "tumblers": [r.metadata.get("tumbler") or r.metadata.get("doc_id", "") for r in shown],
                "distances": [float(r.distance) for r in shown],
                # The page is ORDERED by hybrid_score, so withholding it left
                # the consumer reading one number and being served another
                # (nexus-la5pr). The two answer different questions and both
                # are needed: distance is absolute and comparable across
                # queries, hybrid_score is min-max normalised WITHIN this
                # result window, so the best of two poor hits scores 1.0 and
                # so does a lone poor one. A caller wanting a relevance floor
                # has to read distance; a caller wanting to know why this row
                # is above that one has to read hybrid_score.
                "hybrid_scores": [float(r.hybrid_score) for r in shown],
                # Sorted like query()'s: list(set) was nondeterministic and
                # read as if aligned with ids (zdzm5 F8).
                "collections": sorted({r.collection for r in shown}),
                "chunk_collections": [r.collection for r in shown],
                "chunk_text_hash": [
                    r.metadata.get("chunk_text_hash", "") for r in shown
                ],
                **({"warnings": [w for w in (_failed_collections_note(diag), rerank_note, _chash_allow_note(diag)) if w]}
                   if (_failed_collections_note(diag) or rerank_note or _chash_allow_note(diag)) else {}),
                **({"chash_allow_dropped": _chash_allow_dropped(diag)} if _chash_allow_dropped(diag) else {}),
                # GH #1524: aligned with ``ids``; present only when a row stands for a chunk other
                # collections hold too, so a page with no copies keeps its documented shape.
                **({"also_in": [list(r.metadata.get("also_in", [])) for r in shown],
                    "also_in_ids": [list(r.metadata.get("also_in_ids", [])) for r in shown]}
                   if any(r.metadata.get("also_in") or r.metadata.get("also_in_ids") for r in shown) else {}),
                # The text footer's "next"/"may have more", for a caller of the dict: present when more
                # rows may follow this page, so a page the collapse left short is never read as the end.
                **({"next_offset": offset + len(page)}
                   if (offset + len(page) < total or not exhausted) else {}),
                # nexus-2k66t.6: aligned with ``ids``; present only when a row's documents are all superseded (it is
                # ranked lower for it), "superseded by <title> (linked <date>)" there and "" elsewhere.
                **({"superseded_by": [_superseded_note(r.metadata) for r in shown]}
                   if any(_superseded_note(r.metadata) for r in shown) else {}),
                **posture.structured_keys(),
            }

        # nexus-onn7s: the reader instruction leads every text render, and
        # each result carries what is already stored about its age and
        # expiry (context_annotations); the contradiction flag stays on the
        # title line where it has always been.
        from nexus.context_annotations import hit_annotation_line, reader_instruction  # noqa: PLC0415 — deferred; keeps core's import surface flat

        # Contradiction flag (RDR-057 Phase 3a; search latency, nexus-92q1p follow-up,
        # Sam 2026-10-08). Computed HERE, on `page`: the rows in final display order after
        # apply_ranking_boosts, the topic boost, the file-diversity cap and the offset/limit
        # slice, so a row a boost lifted onto the page is considered and a row the page
        # dropped is not. Not on the cached list (every page turn renders its own slice)
        # and not for structured output, which carries no flag. One get-embeddings call
        # per collection that holds a mixed-agent pair on this page, none otherwise.
        if cfg.get("search", {}).get("contradiction_check", False):
            if posture.withholding:
                # A withheld row is not compared: the check reads its embedding, and a flag on a row beside it would
                # say something about what the stub hides. The rows keep their places.
                _clean = iter(flag_displayed_contradictions(
                    [r for i, r in enumerate(page) if not posture.withheld(i)], t3,
                ))
                page = [r if posture.withheld(i) else next(_clean) for i, r in enumerate(page)]
            else:
                page = flag_displayed_contradictions(page, t3)

        lines: list[str] = [reader_instruction(sensitive_shown=posture.shown_sensitive)]
        current_cluster: str | None = None
        _tainted_headers = _headers_naming_withheld_rows(page, posture)
        _pages_named: set[str] = set()  # nexus-1gmnm: one route line per DEVONthink PDF
        for _idx, r in enumerate(page):
            if posture.withheld(_idx):
                # RDR-243 Phase 3: the hit's slot holds one line and nothing else of it (no cluster label, title,
                # path, age note or snippet).
                lines.append(posture.stub(_idx))
                continue
            # Emit cluster header when group changes
            # Topic grouping sets _topic_label, Ward clustering
            # _cluster_label; a header prints for either (critique, 29fab0df4).
            cluster_label = r.metadata.get("_cluster_label") or r.metadata.get("_topic_label", "")
            if cluster_label in _tainted_headers:
                # RDR-243 Phase 3 (nexus-rfvyy.1): the header is, or may be, derived from a withheld row beside it.
                cluster_label = _WITHHELD_HEADER
            if clustered and cluster_label and cluster_label != current_cluster:
                if current_cluster is not None:
                    lines.append("")  # blank separator between clusters
                lines.append(f"── {cluster_label} ──")
                current_cluster = cluster_label
            # nexus-fv2u4: the catalog title only. The row's title is the last writer's
            # (another document's path:lines on a shared chunk) and is never a label.
            title = r.metadata.get("_display_title", "")
            # nexus-1qed: the catalog-resolved _display_path. The row's source_path is the last
            # writer's file, not this document's, and is no longer read (nexus-6pfgb.49).
            source = r.metadata.get("_display_path", "")
            # Both numbers, because the order comes from the second one.
            # `d=` is the raw vector distance (absolute, lower is better);
            # `s=` is the hybrid score this page was sorted by (relative to
            # the boost window, the nearest max(30, 3*limit) rows of the pool,
            # higher is better; nexus-cbg2s). Printing only `d=` while
            # sorting by `s=` is what nexus-la5pr was filed about.
            dist = f"d={r.distance:.4f} s={r.hybrid_score:.3f}"
            label = title or source or r.id
            # RDR-169 Phase B fix round 1 (reference-only chunks, content=None):
            # coerced to "" at the SearchResult boundary (search_engine.py), but
            # guarded again here too (defense-in-depth -- this render code should
            # never assume upstream never regresses).
            snippet = (r.content or "")[:200].replace("\n", " ")
            flag = " [CONTRADICTS ANOTHER RESULT]" if r.metadata.get("_contradiction_flag") else ""
            # nexus-6pfgb.11: the age and expiry are the owning documents' own,
            # resolved with the display title; the chunk row's are the last writer's.
            note = hit_annotation_line(r.metadata)
            note_line = f"\n  {note}" if note else ""
            if r.metadata.get("also_in"):  # GH #1524: the same chunk, in the other collections
                note_line += f"\n  also in: {', '.join(r.metadata['also_in'])}"
            badge = f" {_SENSITIVE_BADGE}" if posture.flagged(_idx) else ""
            _doc = r.metadata.get(DT_PDF_KEY, "")
            if _doc and not posture.flagged(_idx) and _doc not in _pages_named:
                _pages_named.add(_doc)
                if _pages := pages_line(_doc):
                    note_line += f"\n  {_pages}"
            # nexus-2k66t.6 (1a): a short chunk id store_get_many resolves, so the hit is fetchable without a
            # structured re-run.
            # The row id is what store_get_many looks up; the metadata chash only when the id is not a full chash.
            _chash = str(r.id) if _CHASH_SHAPE.fullmatch(str(r.id)) else str(r.metadata.get("chunk_text_hash") or "")
            _short = _shown_chunks.short_id(_chash)
            if _short:
                _shown_chunks.record([(_chash, r.collection)])
            id_part = f" id={_short}" if _short else ""
            lines.append(f"[{dist}]{badge}{id_part} {label}{flag}{note_line}\n  {snippet}")

        if _withheld_line := posture.note_line():
            lines.append(f"\n{_withheld_line}")

        # nexus-vply6 fix round 2, point 2: the SAME note the zero-results
        # path (_no_results_message) already carries, now ALSO reaching the
        # model on a call that DID return results -- a partial degrade
        # (real hits from the healthy majority, one collection quietly
        # skipped) must not read as a clean, complete search.
        _warning_line = _failed_collections_note(diag)
        if _warning_line:
            lines.append(f"\n[{_warning_line}]")
        if rerank_note:
            lines.append(f"\n[{rerank_note}]")

        # Pagination footer
        shown_end = offset + len(page)
        if shown_end < total:
            lines.append(f"\n--- showing {offset + 1}-{shown_end} of {total}. next: offset={shown_end}")
        elif not exhausted:  # whether the fetch held the whole pool, not the collapsed count (GH #1524)
            lines.append(f"\n--- showing {offset + 1}-{shown_end}. may have more: offset={shown_end}")
        else:
            lines.append(f"\n--- showing {offset + 1}-{shown_end} of {total} (end)")

        return _append_fanout_excluded_note(
            _cap_text_result("\n\n".join(lines), "search"), fanout_excluded,
        )
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("search", e)


# Wire shape (nexus-099mn, shakeout F13). ``structured_output=False`` keeps
# FastMCP from auto-wrapping the ``str | dict`` return as
# ``structuredContent: {"result": ...}`` (nexus-r90ao). Default mode returns
# the text only. From nexus-6jlki to nexus-099mn it also sent a
# ``structuredContent`` envelope, and Claude Code shows a tool result's
# structuredContent in place of its text, so the model read a JSON dump with
# the render escaped inside it. ``structured=True`` returns the bare dict the
# plan runner reads (``$stepN.ids``/``$stepN.tumblers``/``$stepN.distances``).
@mcp.tool(
    title="Semantic Search",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def search(
    query: Annotated[str, Field(description="Search query text.")],
    corpus: Annotated[str, Field(
        description=(
            "Corpus prefixes or full collection names, comma-separated; \"all\" for "
            "every corpus. A label that is itself a wildcard word is named with double quotes "
            "inside the value: '\"all\"'. \"knowledge\" means every live knowledge__* subject "
            "collection, the same scope store_get/store_list give it."
        ),
    )] = "knowledge,code,docs",
    limit: Annotated[int, Field(description="Page size, at most 300.")] = 10,
    offset: Annotated[int, Field(description="Results to skip, for pagination.")] = 0,
    where: Annotated[str, Field(
        description="Metadata filter as KEY=VALUE[,KEY=VALUE...]; operators = >= <= > < !=.",
    )] = "",
    cluster_by: Annotated[str, Field(
        description="\"semantic\" to cluster results by topic; \"\" (default) disables clustering.",
    )] = "",
    topic: Annotated[str, Field(
        description="Restrict to documents in this topic label (see `nx taxonomy discover`).",
    )] = "",
    structured: Annotated[bool, Field(
        description=(
            "Return the {ids, tumblers, distances, hybrid_scores, collections, "
            "chunk_collections, chunk_text_hash} dict instead of the human-readable "
            "string (plus also_in and also_in_ids, aligned with ids, when a row stands for "
            "identical chunks in other collections, and next_offset when more rows may "
            "follow); the plan runner uses this so $stepN.ids resolves."
        ),
    )] = False,
    threshold: Annotated[float | None, Field(
        description=(
            "Override the per-collection distance cutoff uniformly (raw cosine "
            "distance, lower is stricter); float('inf') disables filtering. "
            "None (default) uses per-corpus config thresholds."
        ),
    )] = None,
    lexical: Annotated[bool, Field(
        description=(
            "Also search the engine's exact-text indexes (full-text + trigram) "
            "and ADD those hits to the vector results, rather than replacing "
            "them. Use for a rare identifier or exact token a semantic search "
            "misses: measured 0.167 -> 0.698 precision@10 on rare tokens, with "
            "one token invisible to vector search entirely. Lexical hits are "
            "exempt from the distance threshold, since a lexically-matched row "
            "whose vector distance is large is exactly the target. Refuses on a "
            "backend without the route rather than silently returning "
            "vector-only rows. Unrelated to the CLI's --hybrid, which only "
            "re-ranks."
        ),
    )] = False,
) -> "str | dict":
    """Semantic search across T3 chunks; returns matching text fragments, not whole documents.

    Use `query` instead when the question is which DOCUMENTS match, not which
    passages. Use `search_metadata_scoped`, `search_aspect_scoped`, or
    `search_graph_hop` when the search should be scoped by catalog metadata,
    an extracted aspect field, or graph neighbours, respectively.

    Returns a ranked, human-readable list of chunks by default; each hit's
    `id=` is a short chunk id `store_get_many` accepts. With
    `structured=True` it returns the `{ids, tumblers, distances,
    hybrid_scores, collections, chunk_collections, chunk_text_hash}` dict
    instead. `distances` is the raw vector distance (absolute, lower is
    better), `hybrid_scores` is what the page was SORTED by (min-max
    normalised within this result window, higher is better, so the best of
    two poor hits scores 1.0 and so does a lone poor one -- read `distances`
    for a relevance floor).

    Constraints:
    - Paged: `limit` <= 300 per call; advance with `offset`.
    - `corpus="knowledge"` means every `knowledge__*` subject collection,
      the same scope the store read tools give `collection="knowledge"`.
    - `cluster_by` defaults to "" (no clustering).
    - The text and `structured=True` can disagree on ranking order within a
      page: text applies a per-file diversity cap, the dict does not.
    - A hit whose documents are all superseded ranks lower and says so: a
      line in the text, `superseded_by` (aligned with `ids`) in the dict.
    - Identical chunk text in several collections is returned once, with the
      other collections named: `also in:` in the text; `also_in` and
      `also_in_ids` (collections, their documents; aligned with `ids`) in the
      dict when a row has copies. A sensitive copy makes the row sensitive.
    - The dict has `next_offset` while more rows may follow; absent on the
      last page. A short page can still have one.
    """
    # nexus-zdzm5: the documented page cap was not enforced; limit=301
    # returned 301 rows (118 KB). Refuse, and say how to page instead.
    # (The description's old "up to 256 characters" query limit was never
    # enforced by anything and the engine embeds longer queries, and nx_answer
    # passes whole questions here, so that claim is dropped, not enforced.)
    from nexus.db.limits import MAX_QUERY_RESULTS  # noqa: PLC0415 — deferred, matches this module's convention

    if not 1 <= limit <= MAX_QUERY_RESULTS:
        msg = (f"limit must be between 1 and {MAX_QUERY_RESULTS}, got {limit}. "
               "Page with offset for more.")
        return _fail({"error": msg}) if structured else _fail(f"Error: {msg}")
    return _search_render(
        query, corpus=corpus, limit=limit, offset=offset, where=where,
        cluster_by=cluster_by, topic=topic, structured=structured,
        threshold=threshold, lexical=lexical,
        sensitivity=_sensitivity.read_sensitivity(),  # RDR-243 Phase 2: read once, here, on the tool's own thread
    )


#: nexus-e4srp: single-entry page-turn cache for the ``search`` tool. Page
#: bursts are same-identity, seconds apart; one entry with a short TTL covers
#: them without holding stale results past content changes. Thread-safe via
#: the lock (MCP tools can run concurrently).
_PAGE_LOOKAHEAD_PAGES = 2
#: GH #1524: extra, deeper fetches when collapsing identical chunks leaves a page short.
_COLLAPSE_REFETCH_ROUNDS = 2

#: nexus-tao37: the MCP search and query tools show at most 300 characters of a row
#: (search's snippet is 200, query's is 300), so they ask the engine for no more.
_MCP_CONTENT_CHARS: int = 300
#: nexus-ann50: the MCP search tool's per-collection k on the route (default 60/120
#: for page 1). At 40 the 30 nearest rows matched k=300 on every measured query and
#: a search took ~0.5 s less (T2 nexus/ann50-k-sweep-2026-10-09).
_MCP_PER_COLLECTION_K: int = 40
_PAGE_CACHE_TTL_S = 120.0
_page_cache_lock = threading.Lock()
_page_cache: dict[str, Any] = {}


def _page_cache_get(key: tuple, need: int) -> tuple[list, list, str | None] | None:
    """``(results, diagnostics)`` when the entry matches *key*, is TTL-fresh,
    and its fetch covered the needed window (or exhausted the corpus).

    Diagnostics ride the cache (batch-f1655f55 critique): a cached zero-hit
    must render the same nexus-uro6c closest-dropped-candidate hint as the
    uncached path — serving ``[]`` with empty diagnostics silently degraded
    the message to a bare "No results."."""
    with _page_cache_lock:
        if _page_cache.get("key") != key:
            return None
        if time.monotonic() - _page_cache.get("at", 0.0) > _PAGE_CACHE_TTL_S:
            return None
        results = _page_cache.get("results") or []
        fetched = _page_cache.get("fetch_n", 0)
        exhausted = len(results) < fetched   # corpus smaller than the ask
        if fetched >= need or exhausted:
            # The degrade note is read under the same lock as the entry it
            # belongs to (a separate read could see a newer entry's).
            return results, _page_cache.get("diag") or [], _page_cache.get("note")
        return None


def _page_cache_depth(key: tuple) -> int:
    """The fetch depth of the cached entry for *key*, 0 when there is none: a refetch goes deeper
    than the entry it replaces, never shallower (GH #1524)."""
    with _page_cache_lock:
        return int(_page_cache.get("fetch_n", 0)) if _page_cache.get("key") == key else 0


def _page_cache_exhausted(key: tuple) -> bool:
    """Whether the cached entry for *key* holds the whole pool: its fetch came back short of the depth
    it asked for. A cache hit whose collapsed rows fall short of a page needs no refetch then (GH #1524)."""
    with _page_cache_lock:
        if _page_cache.get("key") != key:
            return False
        return len(_page_cache.get("results") or []) < _page_cache.get("fetch_n", 0)


def _page_cache_put(
    key: tuple, results: list, fetch_n: int, diag: list, note: str | None = None,
) -> None:
    with _page_cache_lock:
        _page_cache.clear()
        _page_cache.update({
            "key": key, "results": results, "fetch_n": fetch_n,
            "diag": diag, "note": note, "at": time.monotonic(),
        })


def _page_cache_invalidate() -> None:
    """Drop the page-turn cache after a same-process write (batch-f1655f55
    critique): a ``store_put``/``store_delete`` inside the TTL window must
    not leave a page burst serving pre-write results. Cross-process writes
    (CLI indexing) remain bounded by the TTL — this cache lives in the MCP
    process, whose write surface is exactly these tools."""
    with _page_cache_lock:
        _page_cache.clear()


def _reset_page_cache_for_tests() -> None:
    with _page_cache_lock:
        _page_cache.clear()


#: Minimum row count for a collection to count as "healthy" within its own
#: bare-prefix fan-out group ("code", "knowledge,code,docs", "all"). This
#: is NOT a flat per-collection cutoff: it only ever excludes a collection
#: that is both below the floor AND sharing its prefix with at least one
#: collection at or above it -- see ``_resolve_corpus_target``'s docstring
#: for why. Deliberately small: this targets collections too thin to be
#: worth the fan-out cost beside a real sibling, not merely small ones --
#: a real but modest corpus (dozens of chunks) clears it easily, and a
#: two-file repo (which produces well over 3 chunks in practice) stays
#: searchable. Naming a collection explicitly (an exact ``__``-qualified
#: corpus, or the short 2-segment form) always searches it regardless of
#: this floor; see the "__" branch below, which never consults it.
#:
#: CHUNKS, deliberately, not documents (review finding, nexus-rbhci): this
#: counts what ``list_collections()`` reports -- tombstone-filtered vector
#: rows -- not catalog document counts, even though the bead that requested
#: this floor spoke of "document-count" and cited document-level evidence
#: (code__1-4's "1 doc"). A genuine document-count source exists
#: (``HttpCatalogClient.collection_doc_counts()``, one batched call) and
#: was considered and rejected: it requires ``get_catalog()`` to be
#: non-None (local/no-catalog installs would see EVERY count as unknown,
#: turning this floor off entirely rather than degrading), and its
#: ``physical_collection`` keys cover only catalog-registered documents --
#: a T3 collection with no catalog entry at all (a real, named category in
#: this codebase, see ``classify_t3_orphan_collections``) would never get a
#: count and would always fail open, which is exactly backwards: an
#: orphaned collection is disproportionately likely to be the kind of thin,
#: noisy collection this floor exists to catch. Chunk counts, by contrast,
#: come from the exact ``list_collections()`` call already made below for
#: every live collection unconditionally, with no dependency on catalog
#: state -- uniform coverage over a metric that is a less precise proxy,
#: preferred here over precise coverage of only part of the corpus.
_FANOUT_MIN_COLLECTION_CHUNK_COUNT = 3

#: How fresh the chunk counts must be when they are PRINTED (``store_list``'s "N entries"). Only
#: the fan-out floor tolerates the 15 minute counts window (Sam, 2026-10-08); printed sizes keep
#: the 60 s freshness they always had, on their own constant so a names-TTL change cannot loosen
#: them.
_PRINTED_COUNTS_MAX_AGE: float = 60.0


def _fanout_exclusions_for_group(fanned_out: list[str], counts: dict[str, int]) -> set[str]:
    """Pure function: which members of one bare-prefix fan-out group are
    excluded by the sibling-relative floor (nexus-rbhci).

    Shared by :func:`_resolve_corpus_target` (per live search/query call)
    and the ``nx doctor`` fan-out-floor census (informational, across every
    live prefix at once) so the two can never drift apart -- a census that
    computed this rule independently could report collections as excluded
    that a live search would actually still reach, or vice versa.

    A collection is excluded only when it is BOTH below
    :data:`_FANOUT_MIN_COLLECTION_CHUNK_COUNT` AND at least one *other*
    collection sharing the group is at or above it -- a thin collection
    riding beside a populous sibling is pure fan-out noise (it never
    contributes a hit, only search cost), but a thin collection with no
    healthy sibling is simply what that corpus currently holds, and
    dropping it would silently empty the search (concretely: a fresh
    install's first note lands alone in ``knowledge__knowledge`` at 1
    chunk -- a flat floor would make the very first search on the default
    corpus return nothing). A group of size < 2 is therefore never
    touched, and a group where every member is below the floor is left
    alone too -- there is no healthy sibling to make any of them noise BY
    COMPARISON.

    *counts* is looked up via plain ``.get()``: a missing key (unknown
    count) is treated identically to a present-but-negative one -- see
    :func:`nexus.mcp_infra.get_collection_counts`'s docstring, which
    normalizes ``HttpVectorClient``'s ``-1`` failed-per-collection-count
    sentinel out of the dict entirely so callers here never see it. Either
    way, an unknown count fails OPEN (kept) and never itself counts as the
    "healthy sibling" that would justify excluding someone else.
    """
    if len(fanned_out) < 2:
        return set()
    healthy_sibling_exists = any(
        (c := counts.get(name)) is not None and c >= _FANOUT_MIN_COLLECTION_CHUNK_COUNT
        for name in fanned_out
    )
    if not healthy_sibling_exists:
        return set()
    return {
        name for name in fanned_out
        if (c := counts.get(name)) is not None and c < _FANOUT_MIN_COLLECTION_CHUNK_COUNT
    }


def _resolve_corpus_target(
    corpus: str, t3: Any, *, excluded_out: list[str] | None = None,
) -> list[str]:
    """Resolve a comma-separated corpus/collection spec to collection names.

    Mirrors the ``search`` tool's routing: ``all`` expands to every live
    prefix; a ``__``-qualified part is a collection name; a bare part is a
    corpus prefix resolved against the live collection list.

    A part in double quotes names the label inside exactly (nexus-o5vbo,
    :mod:`nexus.label_quote`): ``"all"`` is the label ``all``, not the
    wildcard, and ``"code"`` is the label ``code``, not the content-type
    fan-out. A quoted label with no ``__`` is looked up by exact name only;
    one with ``__`` resolves as the same name would unquoted. An unquoted
    part reads exactly as before.

    Within one bare-prefix part's fan-out, a collection is dropped per
    :func:`_fanout_exclusions_for_group` (nexus-rbhci) -- see that
    function's docstring for the full rule. An explicitly named collection
    (the ``"__" in part`` branch) is never subject to this floor at all.

    *excluded_out*, when given a list, has every excluded collection name
    APPENDED to it (review finding: exclusion was previously invisible to
    the caller). ``search()``/``query()`` pass this so their rendered
    result can name what was skipped, the same way ``_no_results_message``
    already names backend-failed collections (nexus-pebfx.8).

    Counts come from :func:`nexus.mcp_infra.get_fanout_counts`, which never
    waits on the full listing: cached counts of any age are used and
    refreshed in the background, and a cold cache gives none, so that call
    excludes nothing (an unknown count fails open). Names come from the
    cheap routing listing (nexus-vpa9q).
    """
    # nexus-bc7ps: fan-out is ROUTING; a quarantine / dormant / disputed
    # collection is gc machinery, never a search target, whether reached by
    # fan-out or named explicitly (the `__` branch below applies the same
    # rule). The cache behind this stays complete for get_collection_row's
    # identity reads.
    # nexus-mz9jv review M3: a bare-prefix part (and "all") sizes its fan-out, so on a cold cache ask
    # for the counts FIRST: that is one full listing, where names first and counts second were a
    # routing listing plus a full one.
    def _names_a_collection(token: str) -> bool:
        # RDR-204 Phase 3 (nexus-ft04v.26), class (a): *token* is a user-typed --corpus TOKEN, not
        # necessarily an existing collection -- the row-based collection_owner would raise
        # CollectionNotRegisteredError on a bare "code" or a legacy "docs__foo" that has no row under
        # that exact string. split_candidate_collection_name(token)[1] != token is the STRING-SHAPE
        # substitute for a raw "__" in token test (see its docstring) -- this is the same class of
        # candidate-string site as nexus.corpus.t3_collection_name's own ct/rest split.
        return split_candidate_collection_name(token)[1] != token

    # nexus-vpa9q: the floor reads counts without waiting on the full listing (see
    # get_fanout_counts); names come from the cheap routing listing.
    counts_up_front: dict[str, int] | None = None
    if corpus == "all" or any(
        bare and not quoted and not _names_a_collection(bare)
        for bare, quoted in (unquote_label(part.strip()) for part in corpus.split(","))
    ):
        counts_up_front = _get_fanout_counts()
    all_names = _get_collection_names()
    if corpus == "all":
        seen: list[str] = []
        for n in all_names:
            prefix = _collection_family_prefix(n)
            if prefix and prefix not in seen:
                seen.append(prefix)
        corpus = ",".join(seen) if seen else "knowledge,code,docs,rdr"
    target: list[str] = []
    for part in corpus.split(","):
        part, quoted = unquote_label(part.strip())
        if not part:
            continue
        if quoted and not _names_a_collection(part):
            # nexus-o5vbo: a quoted dunder-free label is that exact label: never "all", a content-type
            # fan-out or a label-pattern prefix.
            target.extend(n for n in all_names if n == part)
            continue
        # *part* is a user-typed --corpus TOKEN: see _names_a_collection above.
        if _names_a_collection(part):
            # nexus-50uw6 (RDR-210 Phase 4 Step 1): a shorthand name stands for
            # every live model sibling of the corpus, found by catalog row.
            # A fully-qualified name is still exactly that one collection.
            from nexus.db.http_vector_client import is_live_collection_row  # noqa: PLC0415 — circular-dep avoidance (http_vector_client)
            from nexus.mcp_infra import get_collection_row  # noqa: PLC0415 — circular-dep avoidance (mcp package import deferred)
            for name in t3_collection_names_for_read(part, t3=t3):
                # nexus-bc7ps (Sam, 2026-09-16: an explicit corpus name is LLM
                # navigation, never a human choice): a registered non-live
                # collection named explicitly is excluded exactly like a fan-out
                # member. A name with no cached row is unregistered, not non-live.
                # refresh=False: _get_collection_names() above already warmed
                # this cache; a second fetch here would be a second round trip.
                row = get_collection_row(name, refresh=False)
                if row is not None and not is_live_collection_row(row):
                    _log.info(
                        "corpus_explicit_non_live_excluded",
                        collection=name,
                        lifecycle_state=row.get("lifecycle_state"),
                        corpus_part=part,
                    )
                    if excluded_out is not None:
                        excluded_out.append(name)
                    continue
                target.append(name)
        else:
            fanned_out = resolve_corpus(part, all_names)
            counts = counts_up_front if counts_up_front is not None else _get_fanout_counts()
            excluded = _fanout_exclusions_for_group(fanned_out, counts)
            for name in fanned_out:
                if name in excluded:
                    _log.debug(
                        "corpus_fanout_excluded_below_floor",
                        collection=name,
                        count=counts.get(name),
                        floor=_FANOUT_MIN_COLLECTION_CHUNK_COUNT,
                        corpus_part=part,
                    )
                    if excluded_out is not None:
                        excluded_out.append(name)
                    continue
                target.append(name)
    return list(dict.fromkeys(target))


def _collection_family_prefix(name: str) -> str:
    """Best-effort corpus-family label for *name*, for the two purely
    informational groupings in this module (the ``corpus="all"`` prefix
    expansion above, and the planner's collection-name hint sampler
    below) -- never for a correctness-sensitive read.

    RDR-204 Phase 3 repoint (nexus-ft04v.26): tries the row-based
    ``collection_content_type``/``collection_owner`` (correct for the
    overwhelming common case, since *name* comes from the SAME
    row-cache-backed list :func:`nexus.mcp_infra.get_collection_names`
    returns) but degrades to treating *name* as its OWN singleton family
    when it has no catalog row -- a stats-listed collection with no row
    is possible only in the pre-ghost-sweep window (RDR §Technical Design
    step 3) or a genuinely orphaned entry; neither is worth failing an
    "all" corpus expansion or a planner hint over. Mirrors
    ``_group_collections_by_model``'s "no info -> own singleton group,
    never guessed and never dropped" precedent for the model axis.
    """
    try:
        return name if collection_owner(name) == name else collection_content_type(name)
    except CollectionNotRegisteredError:
        return name


def _group_collections_by_model(target: list[str]) -> list[list[str]]:
    """Group a resolved collection list by embedding model (nexus-3l6gz).

    A combined-query service call embeds the query string ONCE and ranks
    every listed collection's chunks against that single query vector; the
    service's ``requireHomogeneousDim`` guard only checks vector DIMENSION,
    not embedding MODEL, so a multi-prefix corpus spanning two same-dimension
    models (e.g. ``voyage-code-3`` + ``voyage-context-3``, both 1024-dim)
    silently embeds the query with only the first collection's model and
    mis-ranks/drops every other model's chunks (root cause: nexus-3l6gz).

    RDR-204 Phase 3 repoint (nexus-ft04v.26): groups by the catalog row's
    ``embedding_model`` COLUMN (:func:`nexus.corpus.collection_model`)
    instead of a name parsed via :func:`embedding_model_for_collection_name`
    -- a collection whose stored vectors' model disagrees with what its
    name says (the exact drift GH #667 came from) is now grouped by what
    it actually IS, closing the same authority gap as ``resolve_corpus``.
    A collection with no catalog row is kept in its OWN singleton group
    keyed by its raw collection name — never guessed into an inferred
    model group and never silently dropped, exactly like the prior
    not-conformant fallback.

    Preserves ``target``'s relative ordering both across and within groups.
    """
    groups: dict[str, list[str]] = {}
    for name in target:
        try:
            key = collection_model(name) or name
        except CollectionNotRegisteredError:
            key = name
        groups.setdefault(key, []).append(name)
    return list(groups.values())


def _group_calibration_factor(group: list[str]) -> float:
    """The cross-model distance factor for one model-homogeneous *group*
    (RDR-210 Technical Design 12): the group's model is its catalog row's
    ``embedding_model`` (the same authority :func:`_group_collections_by_model`
    groups by), and a group with no row falls to the model its name carries,
    never to a guess from the prefix."""
    from nexus.corpus import embedding_model_for_collection_calibrated  # noqa: PLC0415 — deferred for startup cost (rare/branch-local)
    from nexus.scoring import _calibration_factor_for_model  # noqa: PLC0415 — deferred for startup cost (rare/branch-local)

    try:
        model = collection_model(group[0])
    except CollectionNotRegisteredError:
        model = embedding_model_for_collection_calibrated(group[0])
    return _calibration_factor_for_model(model)


def _distance_key(row: dict) -> float:
    """Sort key for combined-query merge rows: missing OR ``None`` -> +inf.

    ``row.get("distance", ...)`` alone only covers a MISSING key — a row
    carrying an explicit ``None`` distance (server anomaly) would still
    reach the sort as ``None`` and raise ``TypeError`` when compared against
    a ``float``. Centralized here so every merge-sort site (the two
    model-group merges below, and ``search_topic_scoped``'s pre-existing
    per-collection merge) hardens uniformly instead of drifting per-site.

    nexus-znwc2: the sentinel is ``+inf`` (sorts LAST), not 0.0 — a
    distance-less row promoted to best-match silently corrupted relevance
    in every service-mode merge whenever a field was stripped in transit.
    """
    d = row.get("distance")
    return d if d is not None else float("inf")


def _reported_distances(rows: list[dict]) -> list[float | None]:
    """The emitted structured ``distances`` list: missing/None stays ``None``.

    nexus-znwc2 / nexus-3809x: never fabricate 0.0 (a perfect-match score)
    for a stripped field — and never emit ``float('inf')`` either: the MCP
    text serializer renders it as the bare ``Infinity`` token (invalid JSON,
    breaks strict clients) while pydantic's structuredContent turns the same
    value into ``null``. ``+inf`` lives ONLY inside :func:`_distance_key`'s
    sort ordering; the emitted value for an unknown distance is an honest,
    JSON-safe ``None``, logged loud.
    """
    distances = [r.get("distance") for r in rows]
    missing = sum(1 for d in distances if d is None)
    if missing:
        _log.warning(
            "structured_rows_missing_distance",
            missing=missing, total=len(rows),
            consequence="emitting null distances (never a fabricated 0.0)",
        )
    return distances


def _grouped_combined_query(
    target: list[str],
    call: Callable[[list[str]], list[dict]],
    *,
    t3: Any = None,
) -> list[dict]:
    """Run *call* once per embedding-model group in *target*, merge the results.

    nexus-3l6gz / nexus-hg745: a combined-query service call embeds the
    query string ONCE and ranks every listed collection's chunks against
    that single query vector, so a call spanning collections from more than
    one embedding model silently mis-ranks/drops the non-first model's
    chunks. This splits *target* into model-homogeneous groups via
    :func:`_group_collections_by_model`, invokes *call* once per group (the
    single shared shape now used by ``search_metadata_scoped``,
    ``search_graph_hop``, and ``query()``'s service-mode catalog branch —
    extracted so the loop-and-merge logic has one hardening point instead of
    drifting across per-site copies), and concatenates the per-group rows
    ordered distance-ascending across groups. Each group individually
    arrives distance-ascending from the service, but the concatenation
    across groups is NOT itself globally sorted, so callers must NOT rely on
    ordering until after this merge sort.

    All-or-nothing by design: *call* is invoked synchronously per group with
    no per-iteration try/except beyond the classification below, so a
    later group's exception propagates immediately and the caller gets NO
    partial result set from only the groups that happened to succeed first
    — matching ``search_topic_scoped``'s existing (uncaught) per-collection
    loop.

    Merge order (RDR-210 Technical Design 12, nexus-hf29s): when *target*
    spans more than one embedding model, rows are ordered by CALIBRATED
    distance, the raw distance times the model's factor from
    :func:`nexus.scoring._calibration_factor_for_model` (the same table
    ``apply_hybrid_scoring`` pools over). Raw cosine distance is not
    comparable across models: a bge hit and a Voyage hit at the same raw
    distance are not equally relevant, so a raw-distance sort sinks one
    family. The rows' own ``distance`` is left as the engine reported it.
    A single-model target sorts on raw distance, as before (one common
    factor cannot change the order).

    *t3* (nexus-vply6 fix round 2, point 3 — "every read path names it
    identically") is passed through to
    :func:`nexus.errors.classify_vector_service_error`, which re-raises a
    group's ``VectorServiceError`` as
    :class:`~nexus.errors.SearchEmbeddingProfileMismatchError` when its text
    is the engine's model-unavailable marker — the SAME named error
    :func:`nexus.search_engine.search_cross_corpus` raises for the plain
    ``search``/``query`` tools, closing the gap where this combined-query
    fan-out reached the identical engine 422 but surfaced it as a raw,
    unclassified message. *t3* is optional (best-effort ``serving_mode``
    diagnostic only) so existing test callers that pass only ``target`` and
    ``call`` keep working unchanged.
    """
    from nexus.db.http_vector_client import VectorServiceError  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
    from nexus.errors import classify_vector_service_error  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

    groups = _group_collections_by_model(target)
    # One factor per group, applied only when more than one group merges.
    factors = (
        [_group_calibration_factor(g) for g in groups] if len(groups) > 1 else None
    )
    keyed: list[tuple[float, dict]] = []
    for i, group in enumerate(groups):
        try:
            group_rows = call(group)
        except VectorServiceError as exc:
            raise classify_vector_service_error(
                exc, collections=group, t3=t3,
            ) from exc
        factor = 1.0 if factors is None else factors[i]
        keyed.extend((_distance_key(r) * factor, r) for r in group_rows)
    keyed.sort(key=lambda kr: kr[0])
    return [r for _, r in keyed]


def _dedup_by_id(rows: list[dict]) -> list[dict]:
    """Collapse *rows* to one row per ``id``, keeping the best (lowest) distance,
    then one row per identical chunk across collections (GH #1524).

    Assumes *rows* is already globally distance-ascending (e.g. the output
    of :func:`_grouped_combined_query`) so the FIRST occurrence of an id is
    its best. Does NOT truncate — callers that need the pre-truncation count
    (e.g. ``query()``'s "N of M documents" footer) call this directly; callers
    that only need the final page call :func:`_dedup_by_id_keep_best`.
    """
    seen: set[str] = set()
    deduped: list[dict] = []
    for r in rows:
        rid = r.get("id", "")
        if rid in seen:
            continue
        seen.add(rid)
        deduped.append(r)
    return _collapse_identical_chunk_rows(deduped)


def _absorb_dropped_copy_sensitivity(kept: dict, dropped: Mapping[str, Any]) -> bool:
    """A dropped copy of the kept chunk that is sensitive makes the kept one sensitive: the text is the
    same chunk, so the output posture (RDR-243) must judge it as the sensitive copy, and the copy's
    collection and id stay out of ``also_in`` (review of 0f2e04cae). *kept* is a row or a result's
    metadata, mutated in place; returns whether the dropped copy was sensitive."""
    sensitive, owners = _hit_facts(dropped)
    if not sensitive:
        return False
    kept["sensitive"] = True
    merged = list(kept.get("sensitive_owners") or [])
    merged += [o for o in owners if o not in merged]
    kept["sensitive_owners"] = merged
    return True


def _collapse_identical_chunk_rows(rows: list[dict]) -> list[dict]:
    """GH #1524 (nexus-20uv3): a chunk is content-addressed, so the same text
    indexed in five collections (the RDR template's README, byte-identical
    in every repo that ships it) is ONE chash in five collections and ranked
    first five times. Keep the best-ranked row per non-empty ``chash`` and
    record the other collections on it as ``also_in`` (distinct, in rank
    order). Rows with no chash are never collapsed."""
    kept_by_chash: dict[str, dict] = {}
    out: list[dict] = []
    for r in rows:
        chash = r.get("chash", "") or ""
        if not chash:
            out.append(r)
            continue
        kept = kept_by_chash.get(chash)
        if kept is None:
            kept_by_chash[chash] = r
            out.append(r)
            continue
        if _absorb_dropped_copy_sensitivity(kept, r):
            continue
        other = r.get("collection", "")
        if other and other != kept.get("collection", ""):
            also = kept.setdefault("also_in", [])
            if other not in also:
                also.append(other)
        # The dropped row is a DIFFERENT document (its own tumbler) holding
        # the same chunk; name it, so a reader can tell "same text, other
        # document" from "same document, other collection" (critique [25095]).
        rid = r.get("id", "")
        if rid and rid != kept.get("id", ""):
            ids = kept.setdefault("also_in_ids", [])
            if rid not in ids:
                ids.append(rid)
    return out


def _collapse_identical_chunk_results(results: list) -> list:
    """The :func:`_collapse_identical_chunk_rows` rule for ``SearchResult``
    lists (the plain query path): keyed on ``metadata["chunk_text_hash"]``,
    the other collections recorded as ``metadata["also_in"]``.

    nexus-tko2w: a row in the kept row's collection that names a different
    owning document (a label filter's per-owner expansion) is that document's
    hit, so it is kept, once per owner, not folded into the first owner's card.
    """
    kept_by_chash: dict = {}
    owners_kept: set = set()
    out: list = []
    for r in results:
        chash = (r.metadata or {}).get("chunk_text_hash", "") or ""
        if not chash:
            out.append(r)
            continue
        kept = kept_by_chash.get(chash)
        if kept is None:
            kept_by_chash[chash] = r
            owners_kept.add((chash, _row_key(r)[2]))
            out.append(r)
            continue
        owner = _row_key(r)[2]
        if (
            r.collection == kept.collection and owner
            and owner != _row_key(kept)[2]
        ):
            if (chash, owner) not in owners_kept:
                owners_kept.add((chash, owner))
                out.append(r)
            continue
        if _absorb_dropped_copy_sensitivity(kept.metadata, r.metadata or {}):
            continue
        if r.collection and r.collection != kept.collection:
            also = kept.metadata.setdefault("also_in", [])
            if r.collection not in also:
                also.append(r.collection)
        # The dropped copy's identity: its own id when it differs, else the document it speaks for.
        # A search row's id is the chunk id, the same for identical text in every collection, so the
        # copy is told apart by its owning document (review of 9661bcc29).
        other_id = r.id if (r.id and r.id != kept.id) else (owner if owner and owner != _row_key(kept)[2] else "")
        if other_id:
            ids = kept.metadata.setdefault("also_in_ids", [])
            if other_id not in ids:
                ids.append(other_id)
    return out


def _dedup_by_id_keep_best(rows: list[dict], limit: int) -> list[dict]:
    """:func:`_dedup_by_id` then truncate to *limit*.

    Truncates AFTER the dedup: each model group may independently
    contribute up to the caller's fetch size, so the merged/deduped set can
    exceed *limit* even though no single group did.
    """
    return _dedup_by_id(rows)[:limit]


# HISTORY (RDR-156 P4 Decision 5, catalog-008; nexus-3l6gz/nexus-hg745
# multi-model merge; nexus-zekpl tracks a tumbler-aware hydration path).
# The single-statement unification of the ``query`` tool's catalog-routing
# dance: ``nexus.search_metadata_scoped_<dim>`` joins the chunk table to the
# catalog manifest + documents and filters by catalog metadata in one query
# (HNSW survives the join). The ``catalog_documents.corpus`` filter the SQL
# function supports is NOT exposed here (``corpus`` is the collection-routing
# arg); add it explicitly if needed. Multi-model merge: when *corpus*
# resolves to collections spanning more than one embedding model (e.g.
# ``code`` + ``docs`` -> voyage-code-3 + voyage-context-3), this tool issues
# one combined-query call PER model group and merges via
# :func:`_grouped_combined_query`, ALL-OR-NOTHING (a group's exception
# aborts the whole merge, no partial results).
@mcp.tool(
    title="Metadata-Scoped Combined Search",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def search_metadata_scoped(
    query: Annotated[str, Field(description="Search query text.")],
    corpus: Annotated[str, Field(
        description=(
            "Corpus prefixes or full collection names, comma-separated; \"all\" for all. "
            "A label that is itself a wildcard word is named with double quotes inside the value: '\"all\"'."
        ),
    )] = "knowledge,code,docs",
    limit: Annotated[int, Field(description="Max rows returned, after per-document dedup.")] = 10,
    content_type: Annotated[str, Field(description="Catalog content_type filter; \"\" = no filter.")] = "",
    author: Annotated[str, Field(
        description="Catalog author substring filter, case-insensitive; \"\" = no filter.",
    )] = "",
    year: Annotated[int, Field(description="Catalog year filter; 0 = no filter.")] = 0,
    subtree: Annotated[str, Field(
        description=(
            "Tumbler-prefix scope, e.g. \"1.2\" matches the descendants of 1.2 "
            "(root-exclusive); \"\" = no filter."
        ),
    )] = "",
    where: Annotated[str, Field(
        description=(
            "Chunk-metadata equality filter, KEY=VALUE comma-separated "
            "(e.g. \"lang=java,kind=fn\"); \"\" = no filter. Equality only."
        ),
    )] = "",
    structured: Annotated[bool, Field(
        description="Return {ids, tumblers, distances, collections, contents, chashes} instead of text.",
    )] = False,
) -> "str | dict":
    """Vector search over T3 chunks, filtered by catalog metadata in one query.

    Use this instead of `query`'s catalog-routing params when ranked vector
    search and metadata filtering must combine in one call. Use
    `search_aspect_scoped` to filter by an extracted `document_aspects`
    field instead of catalog metadata.

    Returns one row per matching document (deduped to its best-distance
    chunk) as a human-readable list, or
    `{ids, tumblers, distances, collections, contents, chashes}` when
    `structured=True`.

    Constraints:
    - Requires an HttpVectorClient-backed T3 (every install, local or cloud);
      returns an error string only against the legacy
      in-memory test double.
    - `ids`/`tumblers` in the structured result are document tumblers, not
      chunk hashes — use the returned `contents`/`chashes`, not
      `store_get_many`'s chash-keyed hydration, to read the matched text.
    - `where` is equality-only; comparison operators are rejected.
    - When `corpus` spans more than one embedding model, distances merge
      across model-specific vector spaces and cross-model ordering can carry
      a systematic bias.
    """
    try:
        from nexus.db.http_vector_client import is_service_backed  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

        t3 = _get_t3()
        if not is_service_backed(t3):
            return (_fail("Error: search_metadata_scoped requires an HttpVectorClient-backed "
                    "T3 (unavailable only against the in-memory test double)"))
        target = _resolve_corpus_target(corpus, t3)
        if not target:
            return f"No collections match corpus {corpus!r}"
        # Parse the KEY=VALUE,... where string into a typed equality dict (applied as
        # JSONB containment on chunk metadata). search_metadata_scoped is EQUALITY-ONLY
        # (matches the service `where` semantics); reject comparison operators LOUDLY
        # rather than silently mis-parsing them (a raw split would turn "bib_year>=2020"
        # into the bogus key "bib_year>" and drop the filter — nexus-889ff review).
        where_map: dict | None = None
        if where.strip():
            from nexus.filters import parse_where_str  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

            parsed = parse_where_str(where)
            if parsed and (
                "$and" in parsed or "$or" in parsed
                or any(isinstance(v, dict) for v in parsed.values())
            ):
                return (_fail("Error: search_metadata_scoped `where` is equality-only "
                        "(KEY=VALUE, comma-separated); comparison operators "
                        "(>=, <=, >, <, !=) are not supported in service mode"))
            where_map = parsed or None
        # nexus-3l6gz / nexus-hg745: one combined-query call per
        # embedding-model group, ALL-OR-NOTHING (a group's exception
        # propagates and aborts the whole merge — no silent partial
        # results). Each group is asked for up to `limit` rows (not
        # limit/n_groups) so a group's true top-N isn't truncated away
        # before the merge decides the global top-N. See
        # _grouped_combined_query for the full contract.
        sensitivity = _sensitivity.read_sensitivity()  # RDR-243 Phase 2: once, on the tool's thread; the lambda below only closes over it
        rows = _grouped_combined_query(target, lambda group: t3.search_metadata_scoped(
            query, group,
            content_type=content_type or None,
            author=author or None,
            year=(year or None),
            subtree=(subtree or None),
            where=(where_map or None),
            n_results=limit,
            sensitivity=sensitivity,
        ), t3=t3)
        # Metadata-scoped is document-level: the function returns one row per
        # matching CHUNK, so a multi-chunk document repeats its tumbler. Collapse
        # to one row per id, keeping the best (nearest) distance, and truncate
        # to `limit` AFTER the merge (see _dedup_by_id_keep_best).
        rows = _dedup_by_id_keep_best(rows, limit)
        # RDR-243 Phase 3 (nexus-rfvyy.8.2): the output posture over these rows.
        posture = _OutputPosture.for_facts([_row_facts(r) for r in rows])
        if structured:
            # id IS the document tumbler for metadata-scoped (document-level).
            shown = posture.keep(rows)  # a withheld row leaves the structured result (counted below)
            ids = [r.get("id", "") for r in shown]
            return {
                "ids": ids,
                "tumblers": ids,
                "distances": _reported_distances(shown),
                "collections": [r.get("collection", "") for r in shown],
                # contents inline so plan steps can summarize directly via
                # $stepN.contents WITHOUT store_get_many hydration (which is
                # chash-keyed and would miss these document tumblers).
                # RDR-169 Gap 2 remainder (bead nexus-4k1vz): (x or "") not
                # x.get(..., "") -- the default only fires when the key is
                # ABSENT, and a reference-only row's "content" key is
                # PRESENT with value None (vectors-016-combined-query-
                # retention.xml), which .get(k, "") would pass through as
                # a literal None rather than coercing to "".
                "contents": [(r.get("content") or "") for r in shown],
                # matched-chunk chash per row — the repoint wires this into the
                # structured chunk_text_hash (RDR-086 chash-citations).
                "chashes": [r.get("chash", "") for r in shown],
                **posture.structured_keys(),
            }
        if not rows:
            return "No documents found."
        return _scoped_rows_text(rows, posture, "search_metadata_scoped")
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("search_metadata_scoped", e)


# HISTORY (RDR-156 P4 Decision 5; nexus-sa14p: topic membership is
# chunk-level). ``nexus.search_topic_scoped_<dim>`` joins the chunk table to
# ``topic_assignments`` on chunk chash and ranks by vector distance,
# resolved across every collection in *corpus* (topics are per-collection —
# a label belongs to one collection's taxonomy, so the multi-collection
# loop is usually single-hit). The merge is per-collection-limit-then-merge-
# then-truncate, which is lossless for the global top-N: a row ranked limit+1
# in its own collection has limit better rows ahead of it.
@mcp.tool(
    title="Topic-Scoped Combined Search",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def search_topic_scoped(
    query: Annotated[str, Field(description="Search query text.")],
    topic: Annotated[str, Field(description="Topic label (see `nx taxonomy discover`).")],
    corpus: Annotated[str, Field(
        description=(
            "Corpus prefixes or full collection names, comma-separated; \"all\" for all. "
            "A label that is itself a wildcard word is named with double quotes inside the value: '\"all\"'."
        ),
    )] = "knowledge,code,docs",
    limit: Annotated[int, Field(description="Max rows returned.")] = 10,
    structured: Annotated[bool, Field(
        description="Return {ids, tumblers, distances, collections, contents} for the plan runner.",
    )] = False,
) -> "str | dict":
    """Vector search restricted to chunks already assigned to a topic label.

    Use `search(topic=...)` instead when you want ranked semantic search
    with a topic pre-filter and don't need chunk-level ids; use this tool
    only when the caller needs the structured chunk-chash ids directly.
    Returns a human-readable ranked list, or
    `{ids, tumblers, distances, collections, contents}` (`tumblers` is always empty —
    results are chunk-level, not document-level) when `structured=True`.

    Constraints:
    - Requires an HttpVectorClient-backed T3 (every install, local or cloud).
    - `ids` are chunk hashes, not document tumblers.
    - A topic label present in more than one collection searches each
      one; the results are the global nearest `limit` rows across them.
    """
    try:
        from nexus.db.http_vector_client import VectorServiceError, is_service_backed  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
        from nexus.errors import classify_vector_service_error  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

        t3 = _get_t3()
        if not is_service_backed(t3):
            return (_fail("Error: search_topic_scoped requires an HttpVectorClient-backed "
                    "T3 (unavailable only against the in-memory test double)"))
        target = _resolve_corpus_target(corpus, t3)
        if not target:
            return f"No collections match corpus {corpus!r}"
        # nexus-vply6 fix round 2, point 3: this loop is ALL-OR-NOTHING
        # exactly like _grouped_combined_query (no per-iteration recovery,
        # the SAME shape that function's own docstring compares itself
        # against) — classify a collection's VectorServiceError into the
        # SAME named error every other combined-query tool now raises for
        # this engine 422, rather than letting it propagate raw.
        sensitivity = _sensitivity.read_sensitivity()  # RDR-243 Phase 2: once, on the tool's thread
        # GH #1667 follow-up C: the merge goes through _grouped_combined_query, which orders rows
        # across model groups on the calibrated scale (a model whose distances run tighter,
        # voyage-code-3, cannot crowd out the rest; single-model targets keep raw order, and the
        # reported distances stay raw). The per-collection call stays the topic tool's own shape.
        def _topic_rows(group: list[str]) -> list[dict]:
            rows: list[dict] = []
            for col in group:
                try:
                    rows.extend(t3.search_topic_scoped(query, topic, col, n_results=limit, sensitivity=sensitivity))
                except VectorServiceError as exc:
                    raise classify_vector_service_error(
                        exc, collections=[col], t3=t3,
                    ) from exc
            return rows

        merged = _grouped_combined_query(target, _topic_rows, t3=t3)[:limit]
        # RDR-243 Phase 3 (nexus-rfvyy.8.2): the output posture over these rows (chunk-level: the id is the chash).
        posture = _OutputPosture.for_facts([_row_facts(r) for r in merged])
        if structured:
            # Chunk-level: ids are chunk chashes; no document tumbler.
            shown = posture.keep(merged)  # a withheld row leaves the structured result (counted below)
            return {
                "ids": [r.get("id", "") for r in shown],
                "tumblers": ["" for _ in shown],
                "distances": _reported_distances(shown),
                "collections": [r.get("collection", "") for r in shown],
                # contents inline so plan steps summarize via $stepN.contents
                # without hydration (topic ids are chunk chashes).
                # RDR-169 Gap 2 remainder (bead nexus-4k1vz): (x or "") not
                # x.get(..., "") -- see the metadata-scoped tool's identical
                # comment above.
                "contents": [(r.get("content") or "") for r in shown],
                **posture.structured_keys(),
            }
        if not merged:
            return f"No chunks found for topic {topic!r}."
        return _scoped_rows_text(merged, posture, "search_topic_scoped")
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("search_topic_scoped", e)


@mcp.tool(
    title="Graph-Hop Combined Search",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
# HISTORY (RDR-156 P4 follow-on Decision 5, bead nexus-houg9). The
# single-statement unification of the ``query`` tool's ``follow_links``
# dance: ``nexus.search_graph_hop_<dim>`` joins the unified ``nexus.chunks``
# table (post-RDR-191; the function keeps its ``_<dim>`` suffix, but the
# table it joins is no longer a per-dim shard), replacing the app-side
# graphBFS + per-collection search + re-join. Each row carries the MATCHED
# chunk's ``chash`` so the `query()` repoint populates the RDR-086
# ``chunk_text_hash`` from it, never a per-doc manifest guess. `where`
# matches `search_metadata_scoped`'s equality-only semantics (nexus-7ndh3
# critique; nexus-889ff pattern for the loud rejection of comparison ops).
def search_graph_hop(
    query: Annotated[str, Field(description="Search query text.")],
    seeds: Annotated[list[str] | str, Field(
        description="Seed document tumbler(s) to traverse from (a list, or a single string).",
    )],
    corpus: Annotated[str, Field(
        description=(
            "Corpus prefixes or full collection names, comma-separated; \"all\" for all. "
            "A label that is itself a wildcard word is named with double quotes inside the value: '\"all\"'."
        ),
    )] = "knowledge,code,docs",
    limit: Annotated[int, Field(description="Max rows returned, after per-document dedup.")] = 10,
    link_type: Annotated[str, Field(
        description="Catalog link_type filter; \"\" (default) follows every edge type.",
    )] = "",
    depth: Annotated[int, Field(description="BFS depth, clamped to [1,3].")] = 1,
    direction: Annotated[str, Field(description="Traversal direction: \"out\", \"in\", or \"both\".")] = "both",
    where: Annotated[str, Field(
        description=(
            "Chunk-metadata equality filter, KEY=VALUE comma-separated; "
            "\"\" = no filter. Equality only."
        ),
    )] = "",
    structured: Annotated[bool, Field(
        description="Return {ids, tumblers, distances, collections, contents, chashes} instead of text.",
    )] = False,
) -> "str | dict":
    """Vector search restricted to documents reachable from seed tumblers by a graph hop.

    Use this instead of `query`'s `follow_links` parameter when the traversal
    result should also be vector-ranked in one call; use `traverse` when you
    only need the reachable id set with no ranking. Runs a `WITH RECURSIVE`
    BFS over catalog links from `seeds` to `depth` hops, then vector-ranks
    the reachable documents.

    Returns one row per matching document (deduped to its best-distance
    chunk) as a human-readable list, or
    `{ids, tumblers, distances, collections, contents, chashes}` when
    `structured=True`.

    Constraints:
    - Requires an HttpVectorClient-backed T3 (every install, local or cloud).
    - `where` is equality-only; comparison operators are rejected.
    - When `corpus` spans more than one embedding model, distances merge
      across model-specific vector spaces and cross-model ordering can carry
      a systematic bias.
    """
    try:
        from nexus.db.http_vector_client import is_service_backed  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

        t3 = _get_t3()
        if not is_service_backed(t3):
            return (_fail("Error: search_graph_hop requires an HttpVectorClient-backed "
                    "T3 (unavailable only against the in-memory test double)"))
        seed_list = [seeds] if isinstance(seeds, str) else list(seeds)
        seed_list = [s for s in seed_list if s]
        if not seed_list:
            return "No seeds provided."
        target = _resolve_corpus_target(corpus, t3)
        if not target:
            return f"No collections match corpus {corpus!r}"
        # EQUALITY-ONLY, like search_metadata_scoped: the SQL predicate is JSONB
        # containment, which cannot express comparison operators. Reject LOUDLY
        # rather than letting an operator dict silently containment-fail to zero
        # rows (nexus-889ff pattern; nexus-7ndh3 critique).
        where_dict = _parse_where_str(where)
        if where_dict and (
            "$and" in where_dict or "$or" in where_dict
            or any(isinstance(v, dict) for v in where_dict.values())
        ):
            return (_fail("Error: search_graph_hop `where` is equality-only "
                    "(KEY=VALUE, comma-separated); comparison operators "
                    "(>=, <=, >, <, !=) are not supported in service mode"))
        # nexus-3l6gz / nexus-hg745: one combined-query call per
        # embedding-model group, ALL-OR-NOTHING (a group's exception
        # propagates and aborts the whole merge — no silent partial
        # results). Each group is asked for up to `limit` rows (not
        # limit/n_groups) so a group's true top-N isn't truncated away
        # before the merge decides the global top-N. See
        # _grouped_combined_query for the full contract.
        sensitivity = _sensitivity.read_sensitivity()  # RDR-243 Phase 2: once, on the tool's thread
        rows = _grouped_combined_query(target, lambda group: t3.search_graph_hop(
            query, seed_list, group,
            link_type=(link_type or None),
            depth=depth,
            direction=direction,
            where=(where_dict or None),
            n_results=limit,
            sensitivity=sensitivity,
        ), t3=t3)
        # Document-level: collapse to one row per tumbler, keeping the best
        # (nearest) distance, and truncate to `limit` AFTER the merge (see
        # _dedup_by_id_keep_best).
        rows = _dedup_by_id_keep_best(rows, limit)
        # RDR-243 Phase 3 (nexus-rfvyy.8.2): the output posture over these rows.
        posture = _OutputPosture.for_facts([_row_facts(r) for r in rows])
        if structured:
            shown = posture.keep(rows)  # a withheld row leaves the structured result (counted below)
            ids = [r.get("id", "") for r in shown]
            return {
                "ids": ids,
                "tumblers": ids,
                "distances": _reported_distances(shown),
                "collections": [r.get("collection", "") for r in shown],
                # contents inline so plan steps summarize via $stepN.contents WITHOUT
                # store_get_many hydration (which is chash-keyed and would miss tumblers).
                # RDR-169 Gap 2 remainder (bead nexus-4k1vz): (x or "") not
                # x.get(..., "") -- the default only fires when the key is
                # ABSENT, and a reference-only row's "content" key is
                # PRESENT with value None (vectors-016-combined-query-
                # retention.xml), which .get(k, "") would pass through as
                # a literal None rather than coercing to "".
                "contents": [(r.get("content") or "") for r in shown],
                # the matched chunk's chash per row — rzqto wires this into the
                # structured chunk_text_hash (RDR-086 chash-citations).
                "chashes": [r.get("chash", "") for r in shown],
                **posture.structured_keys(),
            }
        if not rows:
            return "No documents found."
        return _scoped_rows_text(rows, posture, "search_graph_hop")
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("search_graph_hop", e)


# HISTORY (RDR-156 Decision 5, bead nexus-ubnwk). Unifies the ``search`` +
# ``operator_filter(source="aspects")`` two-step app-side path for the case
# where the aspect predicate is selective: that two-step path filters AFTER
# the vector top-N truncation and can silently miss a distant match the
# aspect predicate would otherwise have kept. This tool applies
# field/pattern/min_confidence/where INSIDE the same statement as the
# vector rank, so selectivity gates the scan instead of the truncation.
#
# DOC_ID PRECONDITION: a document with no ``document_aspects`` row, or whose
# row's ``doc_id`` is still NULL, never joins and is excluded — by design.
# This does NOT retire ``operator_filter(source="aspects")`` (keyed on
# ``source_uri``, not ``doc_id`` — it sees rows this tool cannot, and vice
# versa); both remain available.
#
# REAL COVERAGE OF THE doc_id BACKFILL (structural, by corpus, not edge-case
# drift): the backfill attributes a row only when
# ``document_aspects.source_uri`` is byte-for-byte equal to the catalog
# document's own ``source_uri``. Holds for file-keyed corpora
# (``code__``/``docs__``/``rdr__``). Does NOT hold for ``knowledge__``
# collections (the dominant aspects corpus): the catalog's ``source_uri``
# there is derived from the document TITLE
# (``src/nexus/catalog/store_hook.py``), while the aspect extractor's
# ``source_uri`` is built from ``source_path``
# (``src/nexus/aspect_readers.py``, often itself a content-hash string) —
# two different identity fields for the same document family. The large
# majority of ``knowledge__`` ``document_aspects`` rows therefore stay
# ``doc_id`` NULL and only become visible to this tool as they are
# RE-EXTRACTED under nexus-x1de2's go-forward stamping (does not
# retroactively fix legacy rows). Gap-fill for the ``knowledge__`` family
# is tracked as nexus-bocft.
@mcp.tool(
    title="Aspect-Scoped Combined Search",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def search_aspect_scoped(
    query: Annotated[str, Field(description="Search query text.")],
    corpus: Annotated[str, Field(
        description=(
            "Corpus prefixes or full collection names, comma-separated; \"all\" for all. "
            "A label that is itself a wildcard word is named with double quotes inside the value: '\"all\"'."
        ),
    )] = "knowledge,code,docs",
    limit: Annotated[int, Field(description="Max rows returned, after per-document dedup.")] = 10,
    field: Annotated[str, Field(
        description=(
            "One of: problem_formulation, proposed_method, experimental_datasets, "
            "experimental_baselines, experimental_results. \"\" = no field-text "
            "filter (confidence/where only)."
        ),
    )] = "",
    pattern: Annotated[str, Field(
        description="Substring to match (case-insensitive) within `field`; ignored when `field` is \"\".",
    )] = "",
    min_confidence: Annotated[float, Field(description="Aspects confidence floor, inclusive; 0.0 = no floor.")] = 0.0,
    where: Annotated[str, Field(
        description=(
            "Chunk-metadata equality filter, KEY=VALUE comma-separated; \"\" = no "
            "filter. Orthogonal to the aspects predicate, not a substitute for it."
        ),
    )] = "",
    structured: Annotated[bool, Field(
        description="Return {ids, tumblers, distances, collections, contents, chashes} instead of text.",
    )] = False,
) -> "str | dict":
    """Vector search over T3 chunks, filtered by an extracted `document_aspects` field.

    Use this instead of `search` followed by an aspects filter step in a
    plan when the aspect predicate is selective — that two-step path filters
    after vector truncation and can miss a distant match this tool would keep.
    Use `search_metadata_scoped` to filter by catalog metadata instead of an
    extracted aspect.

    Returns one row per matching document (deduped to its best-distance
    chunk) as a human-readable list, or
    `{ids, tumblers, distances, collections, contents, chashes}` when
    `structured=True`.

    Constraints:
    - Requires an HttpVectorClient-backed T3 (every install, local or cloud).
    - Excludes any document with no `document_aspects` row or a NULL
      `doc_id` there — by design, not a bug; coverage is uneven across
      corpora (weakest for knowledge collections, the notes and papers
      stored with `store_put`).
    - `field` must be one of the five allowlisted columns; an unrecognized
      value is rejected before the network call.
    - `ids`/`tumblers` in the structured result are document tumblers, not
      chunk hashes.
    """
    try:
        from nexus.db.http_vector_client import HttpVectorClient, is_service_backed  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

        t3 = _get_t3()
        if not is_service_backed(t3):
            return (_fail("Error: search_aspect_scoped requires an HttpVectorClient-backed "
                    "T3 (unavailable only against the in-memory test double)"))
        if field and field not in HttpVectorClient.ASPECT_SCOPED_FIELD_ALLOWLIST:
            return (_fail(f"Error: search_aspect_scoped field {field!r} is not a known "
                    f"aspect field; allowed: "
                    f"{sorted(HttpVectorClient.ASPECT_SCOPED_FIELD_ALLOWLIST)}"))
        target = _resolve_corpus_target(corpus, t3)
        if not target:
            return f"No collections match corpus {corpus!r}"
        where_map: dict | None = None
        if where.strip():
            from nexus.filters import parse_where_str  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

            parsed = parse_where_str(where)
            if parsed and (
                "$and" in parsed or "$or" in parsed
                or any(isinstance(v, dict) for v in parsed.values())
            ):
                return (_fail("Error: search_aspect_scoped `where` is equality-only "
                        "(KEY=VALUE, comma-separated); comparison operators "
                        "(>=, <=, >, <, !=) are not supported in service mode"))
            where_map = parsed or None
        # nexus-3l6gz / nexus-hg745: one combined-query call per embedding-model
        # group, ALL-OR-NOTHING. See _grouped_combined_query for the full contract.
        sensitivity = _sensitivity.read_sensitivity()  # RDR-243 Phase 2: once, on the tool's thread
        rows = _grouped_combined_query(target, lambda group: t3.search_aspect_scoped(
            query, group,
            field=(field or None),
            pattern=(pattern or None),
            min_confidence=(min_confidence or None),
            where=(where_map or None),
            n_results=limit,
            sensitivity=sensitivity,
        ), t3=t3)
        # Document-level: the function returns one row per matching CHUNK, so a
        # multi-chunk document repeats its tumbler. Collapse to one row per id,
        # keeping the best (nearest) distance, and truncate to `limit` AFTER the
        # merge (see _dedup_by_id_keep_best).
        rows = _dedup_by_id_keep_best(rows, limit)
        # RDR-243 Phase 3 (nexus-rfvyy.8.2): the output posture over these rows.
        posture = _OutputPosture.for_facts([_row_facts(r) for r in rows])
        if structured:
            shown = posture.keep(rows)  # a withheld row leaves the structured result (counted below)
            ids = [r.get("id", "") for r in shown]
            return {
                "ids": ids,
                "tumblers": ids,
                "distances": _reported_distances(shown),
                "collections": [r.get("collection", "") for r in shown],
                # RDR-169 Gap 2 remainder (bead nexus-4k1vz): (x or "") not
                # x.get(..., "") -- the default only fires when the key is
                # ABSENT, and a reference-only row's "content" key is
                # PRESENT with value None (vectors-016-combined-query-
                # retention.xml), which .get(k, "") would pass through as
                # a literal None rather than coercing to "".
                "contents": [(r.get("content") or "") for r in shown],
                "chashes": [r.get("chash", "") for r in shown],
                **posture.structured_keys(),
            }
        if not rows:
            return "No documents found."
        return _scoped_rows_text(rows, posture, "search_aspect_scoped")
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("search_aspect_scoped", e)


# nexus-descendants-seed-cap: defensive ceiling on the graph-hop seed list
# query() materializes client-side from an explicit `subtree` scope
# (ab7907fb follow-on — descendants() itself no longer truncates a large
# subtree, so this is the next place an unbounded list could reach the
# wire). There is no dedicated per-request cap on POST
# /v1/vectors/search-graph-hop's `seeds` array server-side (it binds as a
# single Postgres array parameter, not a per-item IN-list, so the
# resolve_many-style 32767-bind-limit rationale does not directly apply).
#
# Substantive critique finding 3 (T2 nexus/chroma-residue-C2-durability-
# critique-2026-08-10): the original 1000 was a borrowed number ("it seemed
# safe") that caps the plan's own flagship reproduction subtree
# (4,797 documents, ~5x the old cap) — the exact scale this fix was written
# for. Measured before raising it (this repo has no live large-linked
# corpus in test fixtures, so the measurement is of what CAN be ruled out,
# not a live breaking point): JSON-encoding a synthetic seeds array is
# trivial at every size that matters — n=1000 -> 11KB/0.04ms, n=5000 ->
# 59KB/0.19ms, n=10000 -> 119KB/0.35ms, n=20000 -> 249KB/0.65ms (measured
# 2026-08-10, python3 json.dumps on this endpoint's exact wire shape) — so
# request-body size/encode cost is not a limiting factor anywhere near this
# range. Combined with the two source-verified facts above (no server-side
# per-request cap on this endpoint; seeds bind as ONE array parameter, not
# per-item, so no bind-limit concern), the only real unknown is server-side
# BFS compute cost, which scales with the REACHABLE EDGE set (bounded
# separately by CatalogRepository.MAX_GRAPH_NODES=500, service/**), not
# directly with the seed count — and that was not measured here (no live
# large-graph corpus available in this environment; a synthetic/nonexistent-
# tumbler seed list would only measure IN-list lookup overhead against empty
# results, not real BFS fanout, so it would not be a meaningful proxy).
# 6000 is chosen as a deliberate, disclosed safety valve — not "no cap" —
# sized to clear the known real workload (4,797) with >25% headroom, while
# still bounding the pathological case (a `subtree` prefix that resolves to
# tens of thousands of descendants) that disclosure alone does not protect
# against. MUST stay paired with disclosure (`seed_scope` below) — a cap
# that silently drops seeds reintroduces the exact silent-truncation class
# ab7907fb fixed one layer down. Revisit with a real measurement if a
# corpus this size ever lands in test fixtures.
_MAX_GRAPH_HOP_SEEDS = 6000


# HISTORY. Multi-model corpus (nexus-3l6gz/nexus-hg745): when a catalog
# param is set AND *corpus* spans more than one embedding model, the
# catalog-param branch issues one combined-query call per model group and
# merges (see :func:`_grouped_combined_query`) — same ALL-OR-NOTHING and
# cross-model distance caveats as `search_metadata_scoped`/`search_graph_hop`.
# Catalog-param path (nexus-rzqto; RDR-156 P4.2c/nexus-2bqpn deleted the old
# app-side local/Chroma fallback dance) routes through the same combined-query
# SQL functions as those two tools and carries only
# (id, content, distance, collection, chash) — no frecency/bib_citation_count
# to boost with, unlike the plain corpus path's `hybrid_score` blend
# (vector distance + frecency_score, honouring `.nexus.yml` [tuning] weights
# resolved from THIS MCP SERVER PROCESS'S OWN LAUNCH DIRECTORY + the RDR-055
# bibliographic quality boost, via `search_engine.apply_ranking_boosts`).
@mcp.tool(
    title="Catalog-Aware Document Query",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def query(
    question: Annotated[str, Field(description="Natural-language research question.")],
    corpus: Annotated[str, Field(
        description=(
            "Corpus prefix or full collection name; \"all\" for every corpus. "
            "A label that is itself a wildcard word is named with double quotes inside the value: '\"all\"'. "
            "Empty (default) means every knowledge__* collection when no catalog "
            "param is set; with one (author, content_type, follow_links, "
            "subtree), the content_type's own corpus when it names one "
            "(code, docs, rdr, knowledge) and follow_links is unset, otherwise "
            "every corpus, since the "
            "catalog filter does the narrowing. An explicit corpus always applies."
        ),
    )] = "",
    where: Annotated[str, Field(
        description=(
            "Metadata filter, KEY=VALUE comma-separated (e.g. \"tags=arch\"). "
            "Comparison operators (one condition per field) are supported only when "
            "no catalog param is set; combined with one, `where` is equality-only."
        ),
    )] = "",
    limit: Annotated[int, Field(description="Maximum documents to return.")] = 10,
    author: Annotated[str, Field(description="Filter to documents by this author (catalog metadata).")] = "",
    content_type: Annotated[str, Field(
        description="Filter to documents of this type (code, paper, rdr, knowledge; catalog metadata).",
    )] = "",
    follow_links: Annotated[str, Field(
        description=(
            "Follow catalog links of this type from matched documents (e.g. "
            "\"cites\", \"implements\"). Linked collections merge with seed "
            "collections, ranked together by distance."
        ),
    )] = "",
    depth: Annotated[int, Field(description="BFS depth for `follow_links` traversal.")] = 1,
    subtree: Annotated[str, Field(description=(
        "Search only documents in this subtree: a tumbler prefix of one or two segments (e.g. \"1.1\") or a "
        "registered owner name. A document address of three or more segments is refused."
    ))] = "",
    structured: Annotated[bool, Field(description="Return the structured dict instead of the human-readable string.")] = False,
) -> "str | dict":
    """Document-level semantic search: which documents match, not which passages.

    Groups chunk hits by source document and returns the best-matching
    snippet per document, with metadata (title, year, citations, page
    count). Use `search` instead when you need matching text fragments, not
    document identity. Use `author`/`content_type`/`follow_links`/`subtree`
    to route through the catalog for a metadata- or graph-scoped query.

    Returns a human-readable ranked list capped at `limit` (a footer line
    names the total match count when more exist), or a structured dict when
    `structured=True`.

    Constraints:
    - With no catalog param, `corpus` defaults to "knowledge" only, not
      code/docs; with one, it defaults to the content_type's own corpus
      when that names one and `follow_links` is unset, else every corpus.
    - Every catalog param requires an initialized catalog plus an
      HttpVectorClient-backed T3 (every install, local or cloud); it errors rather than falling back without one.
    - With a catalog param set, `where` is equality-only; without one,
      comparison operators are supported, one condition per field.
    - Ranking differs by path: the plain corpus path boosts by frecency and
      bibliographic quality; the catalog-param path ranks by raw vector
      distance only.
    """
    # RDR-243 Phase 2 (nexus-rfvyy.7.8): the posture is read once, here, on the tool's own thread, and every read
    # below (the combined queries, the lambdas their fan-out runs, search_cross_corpus) is handed the value.
    sensitivity = _sensitivity.read_sensitivity()
    try:
        from nexus.config import get_tuning_config, load_config  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
        from nexus.filters import sanitize_query  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
        from nexus.search_engine import apply_ranking_boosts, search_cross_corpus  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

        cfg = load_config()
        if cfg.get("search", {}).get("query_sanitizer", True):
            question = sanitize_query(question)

        t3 = _get_t3()

        # nexus-descendants-seed-n1 / substantive critique finding 2: declared
        # here (not inside `if has_catalog_params:`) so it is ALWAYS defined
        # by the time the structured-result/text-form code below reads it —
        # a plain corpus-based query (no catalog params at all) must see
        # None, not a NameError. RDR-156 P4.2c (nexus-2bqpn) deleted its
        # sole producer (the app-side follow_links dance in local/Chroma
        # mode); this is permanently None now, kept only for that reason.
        graph_batch_info: dict | None = None
        has_catalog_params = author or content_type or follow_links or subtree
        # nexus-p5ei5: the old default "knowledge" also applied to the
        # catalog path, so content_type="rdr" searched knowledge__* only and
        # reported that no document matched the catalog filters, which was
        # false. The catalog filter narrows server-side; the default corpus
        # there is every corpus.
        if not corpus.strip():
            if not has_catalog_params:
                corpus = "knowledge"
            elif content_type in ("code", "docs", "rdr", "knowledge") and not follow_links:
                # A content type that names a corpus narrows to it: the same
                # rows, without querying every other corpus's collections.
                # Not with follow_links: the hop's targets can live in any
                # corpus (code cites an RDR), and content_type filters only
                # the seeds.
                corpus = content_type
            else:
                corpus = "all"

        if has_catalog_params:
            from nexus.catalog.tumbler import Tumbler  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
            cat = _get_catalog()
            if cat is None:
                return _fail("Error: catalog not initialized — catalog params (author, content_type, follow_links, subtree) require 'nx catalog setup'")

            # GH #1527 (nexus-qiah5): a registered owner NAME is accepted
            # wherever a subtree tumbler is; the owner table maps it.
            if subtree:
                from nexus.catalog.owner_scope import OwnerScopeError, resolve_owner_scope  # noqa: PLC0415 — deferred, branch-local
                try:
                    subtree = resolve_owner_scope(cat, subtree)
                except OwnerScopeError as exc:
                    return _fail(f"Error: subtree {exc}")
            # Guard: document-level subtree address (3+ segments) cannot have descendants
            if subtree:
                subtree_depth = len(subtree.split("."))
                if subtree_depth >= 3:
                    return _fail(f"Error: subtree '{subtree}' is a document-level address — use an owner prefix (e.g., '{'.'.join(subtree.split('.')[:2])}') to search a subtree")

            # ── CATALOG-PARAM PATH (nexus-rzqto; dance deleted nexus-2bqpn) ──
            # Catalog params route through the combined-query SQL functions
            # (search_metadata_scoped / search_graph_hop), which perform the
            # catalog-metadata join server-side and return document-level rows
            # (id=tumbler, content, distance, collection, chash). RDR-156
            # P4.2c deleted the app-side catalog-dance + search_cross_corpus
            # fallback that used to run when the combined path couldn't be
            # used — this is now the ONLY catalog-param path. Two
            # preconditions the dance used to silently absorb are now loud
            # rejects instead:
            #
            #   1. Non-service T3 (local/Chroma-shaped substrate): the
            #      combined-query functions live in the pgvector Postgres
            #      only. Production T3 is always HttpVectorClient post-
            #      RDR-158; non-service is the InMemoryVectorClient unit-test
            #      substrate.
            #   2. An operator-shaped `where` ($and/$or/any comparison
            #      operator, e.g. {"k": {"$gte": ...}}): the SQL predicate on
            #      both combined-query functions is JSONB containment
            #      (equality-only) — an operator shape would silently
            #      containment-fail to zero rows if allowed through.
            #
            # bib richness (nexus-rzqto): the combined functions return only
            # (id=tumbler, content, distance, collection, chash), so the text
            # form re-hydrates title/author/year AND bib_year/bib_authors/
            # bib_venue/bib_citation_count per tumbler from CatalogEntry — the
            # Java catalog already serializes the bib_* columns
            # (CatalogRepository.docRowFromRecord), surfaced onto CatalogEntry.
            from nexus.db.http_vector_client import is_service_backed  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
            if not is_service_backed(t3):
                return (
                    _fail("Error: query catalog params (author, content_type, "
                    "follow_links, subtree) require an HttpVectorClient-backed "
                    "T3 (unavailable only against the in-memory test double)")
                )
            _where_dict = _parse_where_str(where)
            _operator_where = bool(_where_dict) and (
                "$and" in _where_dict or "$or" in _where_dict
                or any(isinstance(v, dict) for v in _where_dict.values())
            )
            if _operator_where:
                return (
                    _fail("Error: query catalog params (author, content_type, "
                    "follow_links, subtree) combined with an operator-shaped "
                    "`where` ($and/$or, or a comparison operator like "
                    "{'k': {'$gte': ...}}) are not supported — the combined-"
                    "query path supports equality-only `where` with catalog "
                    "params. Use (a) an equality-only `where`, (b) the "
                    "`search` tool (chunk-level, retains full operator "
                    "support), or (c) drop the catalog params.")
                )
            # Broad corpus target: the SQL functions filter by catalog
            # metadata internally, so pass the full corpus set.
            target = _resolve_corpus_target(corpus, t3)
            if not target:
                return f"No collections match corpus {corpus!r}"

            where_dict = _where_dict  # equality-only here: the operator-where guard above loud-rejects operator shapes
            fetch_n = limit * 10

            _no_docs_msg = (
                f"No documents found matching catalog filters "
                f"(author={author!r}, content_type={content_type!r}, "
                f"subtree={subtree!r}, follow_links={follow_links!r}) "
                f"in corpus {corpus!r}"
            )

            # Disclosure envelope for a capped subtree seed list
            # (nexus-descendants-seed-cap) — stays None unless the
            # follow_links+subtree arm below actually runs; surfaced in
            # both the text and structured responses so a cap is never
            # silent.
            seed_scope: dict | None = None

            if follow_links:
                # Graph-hop path: seeds resolved app-side, BFS in SQL.
                seed_tumblers: list[str] = []
                if subtree:
                    desc = cat.descendants(subtree)
                    all_seed_tumblers = [d["tumbler"] for d in desc if d.get("tumbler")]
                    seed_tumblers = all_seed_tumblers[:_MAX_GRAPH_HOP_SEEDS]
                    seed_scope = {
                        "total": len(all_seed_tumblers),
                        "used": len(seed_tumblers),
                        "truncated": len(all_seed_tumblers) > _MAX_GRAPH_HOP_SEEDS,
                    }
                elif author or content_type:
                    if content_type and not author:
                        seed_entries_svc = cat.by_content_type(content_type)
                    else:
                        seed_entries_svc = cat.find_all(author, content_type=content_type or None)
                        seed_entries_svc = [
                            r for r in seed_entries_svc
                            if author.lower() in (r.author or "").lower()
                        ]
                    all_seed_tumblers = [str(r.tumbler) for r in seed_entries_svc if r.tumbler]
                    # Same cap and disclosure as the subtree branch above:
                    # find_all (nexus-3bafq) made the author seed list
                    # complete, so a broad author or content_type could hand
                    # the graph hop an unbounded seed list.
                    seed_tumblers = all_seed_tumblers[:_MAX_GRAPH_HOP_SEEDS]
                    seed_scope = {
                        "total": len(all_seed_tumblers),
                        "used": len(seed_tumblers),
                        "truncated": len(all_seed_tumblers) > _MAX_GRAPH_HOP_SEEDS,
                    }
                else:
                    # follow_links only: use question as catalog seed
                    seed_results_svc = cat.find(question)
                    seed_tumblers = [str(r.tumbler) for r in seed_results_svc[:5] if r.tumbler]

                # nexus-3l6gz / nexus-hg745: route through
                # _grouped_combined_query — a single client call cannot
                # rank a corpus spanning more than one embedding model
                # against one query vector (this branch is query()'s
                # canonical entry point and reproduced the exact
                # nexus-3l6gz symptom via corpus="all"/"code,docs" +
                # author/content_type/follow_links/subtree before this
                # fix). ALL-OR-NOTHING: a group's exception aborts the
                # whole merge, matching search_metadata_scoped /
                # search_graph_hop above.
                if not seed_tumblers:
                    # No graph seeds resolved — fall through to
                    # search_metadata_scoped over the broad target
                    # (mirrors the now-deleted dance's fallback to broad
                    # search when no seed collections resolved).
                    rows = _grouped_combined_query(
                        target, lambda group: t3.search_metadata_scoped(
                            question, group,
                            content_type=content_type or None,
                            author=author or None,
                            subtree=(subtree or None),
                            where=(where_dict or None),
                            n_results=fetch_n,
                            sensitivity=sensitivity,
                        ), t3=t3)
                else:
                    rows = _grouped_combined_query(
                        target, lambda group: t3.search_graph_hop(
                            question, seed_tumblers, group,
                            link_type=(follow_links or None),
                            depth=depth,
                            where=(where_dict or None),
                            n_results=fetch_n,
                            sensitivity=sensitivity,
                        ), t3=t3)
            else:
                # Metadata-scoped path: catalog filters pushed into SQL.
                rows = _grouped_combined_query(
                    target, lambda group: t3.search_metadata_scoped(
                        question, group,
                        content_type=content_type or None,
                        author=author or None,
                        subtree=(subtree or None),
                        where=(where_dict or None),
                        n_results=fetch_n,
                        sensitivity=sensitivity,
                    ), t3=t3)

            # Dedup: one row per tumbler, keeping best (lowest) distance.
            # deduped_svc (pre-truncation) feeds the "N of M documents"
            # header/footer below; rows is the truncated display page.
            deduped_svc = _dedup_by_id(rows)
            rows = deduped_svc[:limit]

            if not rows:
                if structured:
                    empty_result: dict = {
                        "ids": [], "tumblers": [], "distances": [],
                        "hybrid_scores": [],
                        "collections": [], "chunk_collections": [],
                        # also_in/also_in_ids were missing here while the
                        # populated dict below carries them: a zero-hit call
                        # returned a NARROWER shape than a populated one, so a
                        # consumer reading them unconditionally got a KeyError
                        # only when a query happened to match nothing. Same
                        # class as the hybrid_scores line above, found while
                        # adding it (nexus-la5pr).
                        "also_in": [], "also_in_ids": [],
                        "chunk_text_hash": [],
                    }
                    if seed_scope is not None:
                        empty_result["seed_scope"] = seed_scope
                    return empty_result
                if seed_scope is not None and seed_scope["truncated"]:
                    return (
                        f"[WARNING: graph-hop seed list capped at "
                        f"{seed_scope['used']} of {seed_scope['total']} "
                        f"documents — results may be INCOMPLETE. Narrow "
                        f"`subtree`, `author` or `content_type`, or split "
                        f"into multiple queries.]\n{_no_docs_msg}"
                    )
                return _no_docs_msg

            # RDR-243 Phase 3 (nexus-rfvyy.8.2): the output posture over this page's rows.
            posture_svc = _OutputPosture.for_facts([_row_facts(r) for r in rows])
            if structured:
                shown_svc = posture_svc.keep(rows)  # a withheld row leaves the structured result (counted below)
                tumblers_svc = [r.get("id", "") for r in shown_svc]
                result: dict = {
                    "ids": tumblers_svc,
                    "tumblers": tumblers_svc,
                    "distances": _reported_distances(shown_svc),
                    # Present and EMPTY, deliberately. This path reads rows
                    # straight from the service and never runs
                    # apply_hybrid_scoring, so there is no hybrid score to
                    # report -- these rows are ordered by distance alone.
                    # Emitting [] rather than omitting the key keeps one
                    # shape across both query paths, so a consumer can read
                    # it unconditionally; emitting zeros would be inventing
                    # a score that was never computed.
                    "hybrid_scores": [],
                    # sorted distinct across rows
                    "collections": sorted({r.get("collection", "") for r in shown_svc}),
                    # per-row aligned (RDR-086 / review #7)
                    "chunk_collections": [r.get("collection", "") for r in shown_svc],
                    # GH #1524: the other collections the same chunk was found in.
                    "also_in": [list(r.get("also_in", [])) for r in shown_svc],
                    "also_in_ids": [list(r.get("also_in_ids", [])) for r in shown_svc],
                    # HIGH-1: chash per matched chunk row, not a manifest guess
                    "chunk_text_hash": [r.get("chash", "") for r in shown_svc],
                }
                # nexus-descendants-seed-cap: disclose a capped subtree
                # seed list — never silent (see _MAX_GRAPH_HOP_SEEDS).
                if seed_scope is not None:
                    result["seed_scope"] = seed_scope
                result.update(posture_svc.structured_keys())
                return result

            # Text form: re-hydrate per tumbler from the catalog.
            parts_note = []
            if author:
                parts_note.append(f"author={author!r}")
            if content_type:
                parts_note.append(f"content_type={content_type!r}")
            if subtree:
                parts_note.append(f"subtree={subtree!r}")
            if follow_links:
                parts_note.append(f"follow_links={follow_links!r}")
            routing_note_svc = (
                f"[Catalog routing: {', '.join(parts_note)} -> {len(target)} collections]"
            )
            header_svc = (
                f"Found {len(rows)} documents "
                f"(from {len(deduped_svc)} across {len(target)} collections)"
            )
            lines_svc: list[str] = []
            if seed_scope is not None and seed_scope["truncated"]:
                # nexus-descendants-seed-cap: never silent — see
                # _MAX_GRAPH_HOP_SEEDS.
                lines_svc.append(
                    f"[WARNING: graph-hop seed list capped at "
                    f"{seed_scope['used']} of {seed_scope['total']} "
                    f"documents — results may be INCOMPLETE. Narrow "
                    f"`subtree`, `author` or `content_type`, or split into "
                    f"multiple queries.]"
                )
            lines_svc.append(f"{routing_note_svc}\n{header_svc}")
            lines_svc.append(_READER_INSTRUCTION_LINE(posture_svc.shown_sensitive))
            lines_svc.append("")
            # nexus-6pfgb.12 (RF-10): one batched resolve and one batched manifest read for every row
            # of the page, where each row used to make a round trip of each kind.
            entries_svc, chunk_counts_svc = _catalog_rows_batch(cat, [row.get("id", "") for row in rows])
            for i, row in enumerate(rows, 1):
                if posture_svc.withheld(i - 1):
                    # RDR-243 Phase 3: the card is one line; no title, bibliography, snippet or collection.
                    lines_svc.append(posture_svc.stub(i - 1))
                    lines_svc.append("")
                    continue
                tumbler_str = row.get("id", "")
                dist = f"{row.get('distance', 0.0):.4f}"
                # Re-hydrate from catalog
                entry_svc = entries_svc.get(tumbler_str)
                title_svc = (entry_svc.title if entry_svc else tumbler_str or "")[:70]
                # Prefer bib_* (RDR-101
                # enrichment), fall back to the plain author/year fields.
                bib_year_svc = (entry_svc.bib_year or entry_svc.year) if entry_svc else 0
                bib_authors_svc = (entry_svc.bib_authors or entry_svc.author) if entry_svc else ""
                bib_venue_svc = entry_svc.bib_venue if entry_svc else ""
                bib_citation_count_svc = entry_svc.bib_citation_count if entry_svc else 0
                chunk_count_svc = chunk_counts_svc.get(tumbler_str, 0)
                snippet_svc = row.get("content", "")[:300].replace("\n", " ")
                collection_svc = row.get("collection", "")

                lines_svc.append(f"{i}. [{dist}] {_SENSITIVE_BADGE + ' ' if posture_svc.flagged(i - 1) else ''}{title_svc}")
                bib_svc: list[str] = []
                if bib_year_svc:
                    bib_svc.append(str(bib_year_svc))
                if bib_authors_svc:
                    bib_svc.append(bib_authors_svc[:60])
                if bib_venue_svc:
                    bib_svc.append(bib_venue_svc[:30])
                if bib_citation_count_svc:
                    bib_svc.append(f"{bib_citation_count_svc} citations")
                if bib_svc:
                    lines_svc.append(f"   {' · '.join(bib_svc)}")
                _note_svc = _annotation_line_for_entry(entry_svc)
                if _note_svc:
                    lines_svc.append(f"   {_note_svc}")
                if chunk_count_svc:
                    lines_svc.append(f"   [{chunk_count_svc} chunks]")
                if is_dt_pdf(entry_svc) and not posture_svc.flagged(i - 1) and (_pages := pages_line(tumbler_str)):
                    lines_svc.append(f"   {_pages}")
                lines_svc.append(f"   {collection_svc}")
                if row.get("also_in"):
                    _ids_svc = row.get("also_in_ids") or []
                    lines_svc.append(f"   also in: {', '.join(row['also_in'])}"
                                     + (f" (documents {', '.join(_ids_svc)})" if _ids_svc else ""))
                lines_svc.append(f"   {snippet_svc}")
                lines_svc.append("")

            if _withheld_svc := posture_svc.note_line():
                lines_svc.append(_withheld_svc)
            if len(deduped_svc) > limit:
                lines_svc.append(
                    f"\n--- showing 1-{len(rows)} of {len(deduped_svc)} documents. "
                    f"Results are capped at limit={limit}."
                )
            return _cap_text_result("\n".join(lines_svc), "query")

        # routing_note stays "" — RDR-156 P4.2c (nexus-2bqpn) deleted the
        # only branch that ever set it (the catalog_collections-driven
        # dance, whose catalog_collections variable is gone too); every
        # query reaching here is the plain corpus-based path.
        routing_note = ""
        # nexus-z4j8d: resolve *corpus* through the same helper the
        # combined-query tools (search_metadata_scoped, search_graph_hop,
        # search_topic_scoped, search_aspect_scoped, and this function's
        # own catalog-param branch above) already share, instead of a
        # hand-rolled copy. The prior copy skipped the ``__``-qualified
        # branch's ``t3_collection_name`` promotion (nexus-hmxi), so a
        # 2-segment legacy/prefix corpus (e.g. ``knowledge__art``) that
        # ``search()`` resolves to a live collection reached the engine
        # verbatim here and 400'd as "not four-segment conformant".
        fanout_excluded_q: list[str] = []
        target = _resolve_corpus_target(corpus, t3, excluded_out=fanout_excluded_q)

        if not target:
            return f"No collections match corpus {corpus!r}"

        where_dict = _parse_where_str(where)

        # Over-fetch chunks to ensure good document coverage
        fetch_n = limit * 10
        # nexus-uro6c: capture threshold-filter diagnostics to surface a
        # threshold drop on a zero-hit (same rationale as the search tool).
        qdiag: list = []
        #: nexus-ml9vu: the row-preferred model resolver the retrieval builds,
        #: handed to the boosts so the calibration reads the same rows.
        model_of_out: list = []
        results = search_cross_corpus(
            question, target, n_results=fetch_n, t3=t3, where=where_dict,
            catalog=_get_catalog(),
            link_boost=True,
            taxonomy=_search_taxonomy(),
            telemetry=_search_telemetry_sink(),
            diagnostics_out=qdiag,
            model_of_out=model_of_out,
            content_chars=_MCP_CONTENT_CHARS,
            # nexus-tnwm2: query groups by document and orders by
            # hybrid_score; it never reads _topic_label or _cluster_label.
            # The inherited default ("semantic") made topic grouping look
            # up every topic's label, one GET /topics/by_id each (the
            # engine has no batched route): 7 serial round trips, ~1.6 s
            # on the managed cloud. The topic BOOST does not depend on
            # cluster_by and still runs.
            cluster_by=None,
            sensitivity=sensitivity,
        )
        # hybrid scoring + RDR-055 E2 quality boost — parity
        # with the CLI (search_cmd.py). Chunk-level ranking (and, below,
        # the per-document "best chunk" pick + document ordering) is now by
        # hybrid_score, not raw distance; previously this tool never read
        # frecency_score or bib_citation_count at all.
        results = apply_ranking_boosts(
            results,
            hybrid=cfg.get("search", {}).get("hybrid_default", False),
            tuning=get_tuning_config(),
            catalog=_get_catalog(),
            model_of=model_of_out[-1] if model_of_out else None,
        )
        if not results:
            if structured:
                empty_result: dict = {
                    "ids": [], "tumblers": [], "distances": [],
                    "hybrid_scores": [],
                    "collections": [], "chunk_collections": [],
                    # See the sibling empty shape above: also_in/also_in_ids
                    # were absent here too (nexus-la5pr).
                    "also_in": [], "also_in_ids": [],
                    "chunk_text_hash": [],
                }
                if graph_batch_info is not None:
                    empty_result["graph_scope"] = graph_batch_info
                return empty_result
            no_results_msg = _no_results_message(qdiag, base="No documents found.")
            if graph_batch_info is not None and graph_batch_info["possibly_incomplete"]:
                no_results_msg = (
                    f"[WARNING: link-graph traversal for {graph_batch_info['batches_at_cap']} "
                    f"of {graph_batch_info['batches_total']} seed batch(es) may be "
                    f"INCOMPLETE (hit the per-request node cap) — catalog routing via "
                    f"follow_links may have missed collections. Narrow `subtree` or "
                    f"split into multiple queries.]\n{no_results_msg}"
                )
            return _append_fanout_excluded_note(no_results_msg, fanout_excluded_q)

        # GH #1524: one row per identical chunk across collections.
        results = _collapse_identical_chunk_results(results)

        if structured:
            page = results[:limit]
            # RDR-243 Phase 3 (nexus-rfvyy.8.2): a withheld hit leaves the structured result, counted below.
            posture_q = _OutputPosture.for_facts([_result_facts(r) for r in page])
            page = posture_q.keep(page)
            structured_result: dict = {
                "ids": [r.id for r in page],
                # nexus-kkqv7: search_cross_corpus attaches the catalog
                # tumbler as ``doc_id`` (_attach_doc_ids_from_catalog);
                # nothing sets ``tumbler``, so this read every row as "".
                "tumblers": [r.metadata.get("tumbler") or r.metadata.get("doc_id", "") for r in page],
                "distances": [float(r.distance) for r in page],
                # This page came out of apply_ranking_boosts, which sorts
                # descending by hybrid_score -- so a structured caller was
                # being handed an order it could not explain from the one
                # number it got (nexus-la5pr). This is the machine path
                # nx_answer's plan runner consumes, which is exactly the
                # audience that cannot squint at a text render instead.
                "hybrid_scores": [float(r.hybrid_score) for r in page],
                # H1 (nexus-rzqto): sorted for deterministic ordering across
                # local and service modes.
                "collections": sorted({r.collection for r in page}),
                # Review #7: per-result aligned list for consumers
                # that need per-chunk origin (e.g. nx_answer envelope).
                "chunk_collections": [r.collection for r in page],
                # GH #1524: per-result list of the OTHER collections the same
                # chunk (by chash) was found in; empty for a unique chunk.
                "also_in": [list((r.metadata or {}).get("also_in", [])) for r in page],
                "also_in_ids": [list((r.metadata or {}).get("also_in_ids", [])) for r in page],
                # RDR-086 Phase 3.2: chunk_text_hash forwarded for chash
                # citation authoring at the document layer.
                "chunk_text_hash": [
                    r.metadata.get("chunk_text_hash", "") for r in page
                ],
            }
            if _chash_allow_dropped(qdiag):
                structured_result["chash_allow_dropped"] = _chash_allow_dropped(qdiag)
                structured_result["warnings"] = [_chash_allow_note(qdiag)]
            if graph_batch_info is not None:
                # nexus-descendants-seed-n1 / substantive critique finding 2:
                # disclose possible graph-traversal truncation — never
                # silent. graph_batch_info's sole producer (the app-side
                # follow_links dance in local/Chroma mode) was deleted at
                # RDR-156 P4.2c (nexus-2bqpn); this stays None for every
                # live caller now, kept only so a plain corpus-based query
                # never sees a NameError.
                structured_result["graph_scope"] = graph_batch_info
            structured_result.update(posture_q.structured_keys())
            return structured_result

        # Group by document. RDR-108 Phase 4b (nexus-kosc): post-Phase-3 chunks no longer carry
        # ``doc_id`` in their metadata; ``search_cross_corpus`` stamps the owning document on every hit
        # (``doc_id``, ``chunk_count``, ``_owner_doc_ids``, the owners' bibliography and agreed facts)
        # from the lookups it already makes. nexus-6pfgb.12 (RDR-236 Phase 2): this reads those stamps
        # and makes NO catalog call of its own (it used to repeat ``docs_for_chashes`` and fetch the
        # manifests again, RF-10). Fall back to the legacy metadata keys (``content_hash``, ``title``,
        # ``_display_path``, chunk id; never the row's ``source_path``, nexus-6pfgb.49) for chunks the catalog could not resolve
        # (catalog absent, orphan chunks, pre-Phase-A chunks).
        from nexus.context_annotations import OWNER_BIB_KEY, OWNER_CHUNK_COUNT_KEY, OWNER_FACTS_KEY  # noqa: PLC0415 — deferred; keeps core's import surface flat

        docs: dict[str, dict] = {}  # doc_key → {meta, snippets, best_distance}
        # RDR-243 Phase 3 (nexus-rfvyy.8.2): one catalog read resolves the stub's owner for every sensitive hit that
        # names none. A document card is sensitive when any hit that contributes to it is.
        result_marks = _sensitive_marks([_result_facts(r) for r in results])
        for r, _mark in zip(results, result_marks):
            meta = r.metadata
            doc_key = (
                meta.get("doc_id")
                or meta.get("content_hash")
                or meta.get("_display_path")
                or r.id
            )
            if doc_key not in docs:
                docs[doc_key] = {
                    "title": meta.get("_display_title") or meta.get("_display_path") or doc_key[:40],
                    "collection": r.collection,
                    "distance": r.distance,
                    # tracks the "best chunk"/doc-order key —
                    # hybrid_score (vector + frecency + quality boost), not
                    # raw distance. ``distance`` above stays the winning
                    # chunk's raw vector distance for display.
                    "hybrid_score": r.hybrid_score,
                    # RDR-169 Phase B fix round 1: see the sibling guard above.
                    "snippet": (r.content or "")[:300].replace("\n", " "),
                    # nexus-6pfgb.12: the document's OWN bibliography and age facts, stamped from the
                    # page's one owner lookup. The chunk row's bib_*, indexed_at and ttl_days are the
                    # last writer's and are not read: a document that states none shows none.
                    "bib_year": (meta.get(OWNER_BIB_KEY) or {}).get("bib_year", ""),
                    "bib_authors": (meta.get(OWNER_BIB_KEY) or {}).get("bib_authors", ""),
                    "bib_citation_count": (meta.get(OWNER_BIB_KEY) or {}).get("bib_citation_count", ""),
                    "bib_venue": (meta.get(OWNER_BIB_KEY) or {}).get("bib_venue", ""),
                    # nexus-onn7s: what the annotation line reads (the first, best-scoring hit's owners'
                    # agreed facts; disagreeing owners state nothing).
                    "owner_facts": meta.get(OWNER_FACTS_KEY) or {},
                    # nexus-voy5: the manifest row count of the owning document (RDR-108 D2), stamped
                    # on the hit when the catalog resolved it; the legacy chunk key only when the
                    # stamp is absent (an unresolved hit). A stale row's chunk_count never wins.
                    "chunk_count": (
                        meta[OWNER_CHUNK_COUNT_KEY] if OWNER_CHUNK_COUNT_KEY in meta
                        else meta.get("chunk_count", "")
                    ),
                    # page_count / has_formulas are not in ALLOWED_TOP_LEVEL:
                    # normalize() drops them, so the read always returned "".
                    # Removed in nexus-59j0 cleanup. nexus-1oguj later
                    # promoted extraction_method to canonical (it IS in
                    # ALLOWED_TOP_LEVEL for PDF chunks now) — it was not
                    # re-added here since this grouped-doc summary wasn't in
                    # that fix's scope, not because it's still dropped.
                    "also_in": list(meta.get("also_in", [])),
                    "also_in_ids": list(meta.get("also_in_ids", [])),
                    "marks": [],
                    "pages_of": meta.get(DT_PDF_KEY, ""),
                }
            elif r.hybrid_score > docs[doc_key]["hybrid_score"]:
                # Better matching chunk — update snippet
                docs[doc_key]["distance"] = r.distance
                docs[doc_key]["hybrid_score"] = r.hybrid_score
                # RDR-169 Phase B fix round 1: see the sibling guard above.
                docs[doc_key]["snippet"] = (r.content or "")[:300].replace("\n", " ")
            if _mark is not None:
                docs[doc_key]["marks"].append(_mark)

        # Sort by best match hybrid_score (), limit
        all_docs = sorted(docs.values(), key=lambda d: d["hybrid_score"], reverse=True)
        sorted_docs = all_docs[:limit]
        total = len(all_docs)
        posture_q = _OutputPosture.of(
            [_first_sensitive_owner(d["marks"]) if d["marks"] else None for d in sorted_docs],
        )

        header = f"Found {len(sorted_docs)} documents (from {len(results)} chunks across {len(target)} collections)"
        lines: list[str] = []
        if graph_batch_info is not None and graph_batch_info["possibly_incomplete"]:
            # nexus-descendants-seed-n1 / substantive critique finding 2:
            # never silent. See the structured branch above for why
            # graph_batch_info is now always None (RDR-156 P4.2c).
            lines.append(
                f"[WARNING: link-graph traversal for "
                f"{graph_batch_info['batches_at_cap']} of "
                f"{graph_batch_info['batches_total']} seed batch(es) may be "
                f"INCOMPLETE (hit the per-request node cap) — catalog "
                f"routing via follow_links may have missed collections. "
                f"Narrow `subtree` or split into multiple queries.]"
            )
        lines.append(f"{routing_note}\n{header}" if routing_note else header)
        lines.append(_READER_INSTRUCTION_LINE(posture_q.shown_sensitive))
        lines.append("")
        for i, d in enumerate(sorted_docs, 1):
            if posture_q.withheld(i - 1):
                # RDR-243 Phase 3: the card is one line; no title, bibliography, collection or snippet.
                lines.append(posture_q.stub(i - 1))
                lines.append("")
                continue
            # `sorted_docs` is ordered by hybrid_score (see the sort above),
            # and both numbers were already sitting in this dict -- one
            # printed, one discarded. `d=` is the raw vector distance
            # (absolute, lower is better); `s=` is what the order came from
            # (relative to this result window, higher is better). nexus-la5pr.
            dist = f"d={d['distance']:.4f} s={d['hybrid_score']:.3f}"
            title = d["title"][:70]
            header_parts = [f"[{dist}] {_SENSITIVE_BADGE + ' ' if posture_q.flagged(i - 1) else ''}{title}"]
            # Bibliographic metadata
            bib_parts: list[str] = []
            if d["bib_year"]:
                bib_parts.append(str(d["bib_year"]))
            if d["bib_authors"]:
                authors = d["bib_authors"][:60]
                bib_parts.append(authors)
            if d["bib_venue"]:
                bib_parts.append(d["bib_venue"][:30])
            if d["bib_citation_count"]:
                bib_parts.append(f"{d['bib_citation_count']} citations")
            # Technical metadata
            tech_parts: list[str] = []
            if d["chunk_count"]:
                tech_parts.append(f"{d['chunk_count']} chunks")

            lines.append(f"{i}. {' | '.join(header_parts)}")
            if bib_parts:
                lines.append(f"   {' · '.join(bib_parts)}")
            _note = _annotation_line_for_doc(d)
            if _note:
                lines.append(f"   {_note}")
            if tech_parts:
                lines.append(f"   [{' · '.join(tech_parts)}]")
            if not posture_q.flagged(i - 1) and (_pages := pages_line(d["pages_of"])):
                lines.append(f"   {_pages}")
            lines.append(f"   {d['collection']}")
            if d.get("also_in"):
                _ids = d.get("also_in_ids") or []
                lines.append(f"   also in: {', '.join(d['also_in'])}"
                             + (f" (documents {', '.join(_ids)})" if _ids else ""))
            lines.append(f"   {d['snippet']}")
            lines.append("")

        if _withheld_q := posture_q.note_line():
            lines.append(_withheld_q)
        if total > limit:
            lines.append(f"\n--- showing 1-{len(sorted_docs)} of {total} documents. Results are capped at limit={limit}.")

        return _append_fanout_excluded_note(
            _cap_text_result("\n".join(lines), "query"), fanout_excluded_q,
        )
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("query", e)


def _catalog_rows_batch(cat: Any, tumblers: list[str]) -> tuple[dict[str, Any], dict[str, int]]:
    """``({tumbler: CatalogEntry}, {tumbler: manifest row count})`` for the rows of one ``query`` page
    (nexus-6pfgb.12, RF-10): one ``resolve_many`` and one ``get_manifests`` however many rows. A catalog
    without the batch methods falls back to one call per row, and any failure degrades the display
    (no entry, no count), never the tool. A tumbler the catalog does not know is absent from both."""
    from nexus.catalog.tumbler import Tumbler  # noqa: PLC0415 — deferred; keeps core's import surface flat

    ids = sorted({t for t in tumblers if t})
    entries: dict[str, Any] = {}
    counts: dict[str, int] = {}
    if not ids:
        return entries, counts
    resolve_many = getattr(cat, "resolve_many", None)
    if resolve_many is not None:
        try:
            entries = {t: e for t, e in (resolve_many(ids) or {}).items() if e is not None}
        except Exception:  # noqa: BLE001 — graceful degradation; the rows print without catalog facts
            entries = {}
    else:
        for t in ids:
            try:
                if (e := cat.resolve(Tumbler.parse(t))) is not None:
                    entries[t] = e
            except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
                continue
    get_manifests = getattr(cat, "get_manifests", None)
    batch: dict | None = None
    if get_manifests is not None:
        try:
            batch = get_manifests(ids)
        except Exception:  # noqa: BLE001 — graceful degradation; per-row loop below
            batch = None
    if batch is not None:
        counts = {t: len(m) for t, m in batch.items()}
    else:
        for t in ids:
            try:
                counts[t] = len(cat.get_manifest(t))
            except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
                continue
    return entries, counts


def _READER_INSTRUCTION_LINE(sensitive_shown: bool = False) -> str:  # noqa: N802 — reads as the constant it wraps
    """nexus-onn7s: the response-level reader instruction for ``query``. *sensitive_shown* (RDR-243 Phase 3,
    nexus-rfvyy.8.2) joins the sensitivity clause, and only then; otherwise the text is the constant, unchanged."""
    from nexus.context_annotations import reader_instruction  # noqa: PLC0415 — deferred; keeps core's import surface flat

    return reader_instruction(sensitive_shown=sensitive_shown)


# ── RDR-243 Phase 3 (nexus-rfvyy.8.2): the MCP output posture ────────────────────────────────────────────────
#
# Every MCP read tool hands what it prints to the session model. A hit the engine flags ``sensitive`` is, by
# default, replaced by ONE line (``[sensitive] <tumbler>: content withheld``) and counted; ``sensitivity.mcp_output:
# flag`` shows it with a badge and the reader clause instead. The decision is the config key's alone (read from the
# global config, fail-closed; nexus.sensitive_output) and never a tool argument. The rendering pieces live in
# nexus.sensitive_output so the CLI and the catalog surfaces print a sensitive hit the same way.

#: One hit's facts: ``(engine says sensitive or an owner is named, sensitive owners already known, chash)``.
_HitFacts = tuple[bool, tuple[str, ...], str]

_CHASH_SHAPE = re.compile(r"[0-9a-f]{64}")


def _result_facts(r: Any) -> _HitFacts:
    """:data:`_HitFacts` of a ``SearchResult``: its metadata carries the engine's ``sensitive`` and the
    ``sensitive_owners`` search attached from the chash-positions route."""
    meta = r.metadata or {}
    sensitive, owners = _hit_facts(meta)
    chash = meta.get("chunk_text_hash") or (r.id if _CHASH_SHAPE.fullmatch(str(r.id)) else "")
    return sensitive, owners, str(chash)


def _row_facts(row: dict) -> _HitFacts:
    """:data:`_HitFacts` of a raw engine row (the combined-query tools, a store-get entry)."""
    sensitive, owners = _hit_facts(row)
    chash = row.get("chash") or (row.get("id") if _CHASH_SHAPE.fullmatch(str(row.get("id", ""))) else "")
    return sensitive, owners, str(chash or "")


def _sensitive_marks(facts: list[_HitFacts]) -> list[str | None]:
    """Per hit: ``None`` for a clean one, else the tumbler its stub line names (``""`` when none resolves).

    A sensitive hit whose owners search did not attach (the manifest path, a raw engine row) is resolved in ONE
    catalog read for the whole page. The read is best effort: a catalog that cannot answer leaves the tumbler
    out, which the stub allows; it never un-flags the hit."""
    need = sorted({chash for sensitive, owners, chash in facts if sensitive and not owners and chash})
    resolved: dict[str, list[str]] = {}
    if need:
        try:
            from nexus import doc_sensitivity  # noqa: PLC0415 — deferred for startup cost, as the other sensitivity readers

            resolved = doc_sensitivity.flagged_owners_of_chashes(need)
        except Exception as exc:  # noqa: BLE001 — the stub names no tumbler when the catalog cannot answer; the hit stays withheld
            _log.info("sensitive_owner_lookup_failed", chashes=len(need), error=f"{type(exc).__name__}: {exc}"[:200])
    return [
        _first_sensitive_owner(owners or resolved.get(chash, ())) if sensitive else None
        for sensitive, owners, chash in facts
    ]


@dataclasses.dataclass(frozen=True)
class _OutputPosture:
    """What a read tool does with each hit of one page: ``marks[i]`` is ``None`` for a clean hit, else the tumbler
    for its stub (``""`` when none resolves). ``withholding`` is the config's decision, taken only when the page
    holds a sensitive hit, so a clean page never reads the config and renders as it always did."""

    marks: tuple[str | None, ...]
    withholding: bool

    @classmethod
    def of(cls, marks: list[str | None]) -> _OutputPosture:
        tup = tuple(marks)
        return cls(tup, any(m is not None for m in tup) and _mcp_output_posture() == "withhold")

    @classmethod
    def for_facts(cls, facts: list[_HitFacts]) -> _OutputPosture:
        return cls.of(_sensitive_marks(facts))

    def withheld(self, i: int) -> bool:
        return self.withholding and self.marks[i] is not None

    def flagged(self, i: int) -> bool:
        """Hit *i* is shown with its content and a badge (``flag``)."""
        return not self.withholding and self.marks[i] is not None

    @property
    def count(self) -> int:
        return sum(1 for i in range(len(self.marks)) if self.withheld(i))

    @property
    def shown_sensitive(self) -> bool:
        """A sensitive hit is shown with its content: the reader clause applies."""
        return not self.withholding and any(m is not None for m in self.marks)

    def stub(self, i: int) -> str:
        return _stub_line(self.marks[i] or "")

    def note_line(self) -> str:
        """The sentence that states how many hits were withheld, or ``""`` when none was."""
        return f"[{_withheld_note(self.count)}]" if self.count else ""

    def keep(self, items: list) -> list:
        """*items* (aligned with the marks) without the withheld ones."""
        return [x for i, x in enumerate(items) if not self.withheld(i)] if self.withholding else items

    def structured_keys(self) -> dict:
        """The additive keys a structured result carries: the count under withhold, a per-hit flag under ``flag``.
        Empty for a clean page, so a clean page's shape is what it was."""
        if self.withholding:
            return {"sensitive_withheld": self.count}
        if any(m is not None for m in self.marks):
            return {"sensitive": [m is not None for m in self.marks]}
        return {}


#: What a cluster header reads when its label is, or may be, derived from a withheld row.
_WITHHELD_HEADER = "label withheld"


def _headers_naming_withheld_rows(page: list, posture: _OutputPosture) -> frozenset[str]:
    """The cluster-header labels a text render must not print because a withheld row names, or may name, them.

    A Ward cluster (``_cluster_label``) is labelled by its best member's catalog title, path or id, so the label
    that equals a withheld row's own is that title. A topic label (``_topic_label``) comes from the taxonomy, built
    from the topic's members: until topic terms leave sensitive members out, a topic with a withheld row on the
    page is treated as derived from it. Empty unless the posture is withholding."""
    if not posture.withholding:
        return frozenset()
    tainted: set[str] = set()
    for i, r in enumerate(page):
        if not posture.withheld(i):
            continue
        meta = r.metadata or {}
        derived = meta.get("_display_title") or meta.get("_display_path") or r.id
        if meta.get("_cluster_label") and meta["_cluster_label"] == derived:
            tainted.add(derived)
        if meta.get("_topic_label") and not meta.get("_cluster_label"):
            tainted.add(meta["_topic_label"])
    return frozenset(tainted)


def _sensitive_reader_clause() -> str:
    from nexus.context_annotations import SENSITIVE_READER_CLAUSE  # noqa: PLC0415 — deferred; keeps core's import surface flat

    return SENSITIVE_READER_CLAUSE


def _scoped_rows_text(rows: list[dict], posture: _OutputPosture, tool: str) -> str:
    """The text render shared by the four combined-query tools: one block per row, a withheld row as its stub."""
    blocks: list[str] = []
    pages = pages_lines_for_rows(  # nexus-1gmnm: never beside a sensitive row
        ["" if posture.withheld(i) or posture.flagged(i) else str(r.get("id", "")) for i, r in enumerate(rows)],
        _get_catalog,
    )
    for i, r in enumerate(rows):
        if posture.withheld(i):
            blocks.append(posture.stub(i))
            continue
        badge = f" {_SENSITIVE_BADGE}" if posture.flagged(i) else ""
        blocks.append(
            f"[{r.get('collection', '')}] {r.get('id', '')} (dist={r.get('distance', 0.0):.4f}){badge}"
            + (f"\n{pages[i]}" if pages[i] else "")
            + f"\n{r.get('content') or ''}"
        )
    if posture.shown_sensitive:
        blocks.insert(0, _sensitive_reader_clause())
    if note := posture.note_line():
        blocks.append(note)
    return _cap_text_result("\n\n".join(blocks), tool)


def _annotation_line_for_doc(d: dict) -> str:
    """nexus-onn7s: the per-document annotation for ``query``'s grouped path, from the owners' agreed
    facts the doc dict carries (nexus-6pfgb.12: never the chunk row's, which is the last writer's).
    ``bib_year`` is already printed on the bib line, so it is not repeated here."""
    from nexus.context_annotations import annotation_line  # noqa: PLC0415 — deferred; keeps core's import surface flat

    return annotation_line({k: v for k, v in (d.get("owner_facts") or {}).items() if k != "bib_year"})


def _annotation_line_for_entry(entry) -> str:
    """nexus-onn7s: the per-document annotation for ``query``'s catalog-
    routed path, from the catalog row (``indexed_at``, ``index_state``).
    The year is printed on the bib line already."""
    if entry is None:
        return ""
    from nexus.context_annotations import annotation_line  # noqa: PLC0415 — deferred; keeps core's import surface flat

    return annotation_line(
        {"indexed_at": getattr(entry, "indexed_at", "")},
        index_state=getattr(entry, "index_state", None),
    )


# HISTORY. Empty-title semantics (nexus-sdp0u): re-putting the same
# (collection, title) pair reconciles onto the existing document (manifest
# replaced, not duplicated) instead of minting a sibling. The old chunk is
# swept in the same request: put_note writes the chunks and the manifest as
# ONE write_manifest_many with sweep=True (RDR-223), and the engine deletes
# what the new manifest dropped in its own transaction after the manifest
# commits. The sweep keeps a dropped chunk that another manifest row (a
# tombstoned owner's included) or a live note's own identity still names. If
# the sweep errors (a gate or statement timeout), the old chunk stays in T3
# but raw search and get no longer return it: it has no live own-collection
# manifest row, so live(c) hides it (RDR-192). The engine reaper then moves
# it to a quarantine-* collection and deletes it after the retention window
# (nexus-2x9xa; docs/operations/engine-reaper.md). Those timings are
# defaults: a chunk must have been ownerless for 30 days, the pass runs
# hourly, and the retention is 14 days (NX_REAPER_QUARANTINE_RETENTION_DAYS).
# The move is conditional: the pass refuses a collection that fails the
# floor (a large reapable fraction) or the census (any legacy-unmanifested
# chunk). `nx t3 quarantine restore` returns the bytes, but the chunk stays
# hidden unless a live owner exists or reattach writes a manifest row.
# When the sweep did delete chunks the result carries a second line,
# "Superseded: N chunk(s) removed: [...]", from the engine's sweep_detail
# swept_chashes (RDR-192 Step 13, nexus-wbfpw.25); a first put, an identical
# re-put and a swept-nothing re-put read exactly as before. When the sweep
# errored instead (sweep_skipped), the second line says it did not finish and
# the replaced chunks were not removed (note_write.superseded_line); a resend
# after a lost acknowledgement prints neither, since its own sweep removed
# nothing and the first attempt's answer is gone. Placeholder
# refusal is nexus-0fw11: there is no default subject, because "default"
# is what minted `knowledge__knowledge`. `agent` attribution defaulting to
# the "mcp" marker (never blank, never the indexer's own "nexus-indexer"
# default) is nexus-4ftd7, load-bearing for
# `search_engine._flag_contradictions`'s agent-diversity precondition
# (RDR-057 Phase 3a), which can only ever fire between two DIFFERENT
# non-empty `source_agent` values.
@mcp.tool(
    title="Store Knowledge Document",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def store_put(
    content: Annotated[str, Field(
        description=(
            "Text to store, capped at 16,384 UTF-8 bytes (~3,000-4,000 words). "
            "Split an oversized note into titled parts "
            "(e.g. \"my-note (1/2)\", \"(2/2)\") with the same tags instead of "
            "one oversized call."
        ),
    )],
    collection: Annotated[str, Field(
        description=(
            "REQUIRED. The bare subject area the note belongs to (e.g. "
            "\"distributed-systems\"), never a four-segment name or model "
            "token. Reuse an existing subject before minting one (see "
            "`nx collection list`); placeholders default/knowledge/notes/"
            "tmp/test are refused. Rules: "
            "(https://github.com/Hellblazer/nexus/blob/main/docs/collections.md)."
        ),
    )],
    title: Annotated[str, Field(
        description=(
            "Document title (recommended). Non-empty makes catalog identity "
            "stable: re-putting the same (collection, title) replaces the "
            "document's manifest rather than duplicating it. Empty "
            "registers an untitled document; a repeated untitled put of the "
            "same text reuses it, and it never adopts a titled note."
        ),
    )] = "",
    tags: Annotated[str, Field(description="Comma-separated tags.")] = "",
    category: Annotated[str, Field(
        description=(
            "Document category for filtered queries (e.g. \"rdr_postmortem\"); "
            "stamped on chunk metadata for where={\"category\": \"<value>\"} filtering."
        ),
    )] = "",
    ttl: Annotated[str, Field(description="Time-to-live: \"Nd\" (days), \"Nw\" (weeks), or \"permanent\".")] = "permanent",
    agent: Annotated[str, Field(
        description=(
            "Optional subagent/role attribution (e.g. \"developer\"). Falls back "
            "to the NX_AGENT env var, then the \"mcp\" marker."
        ),
    )] = "",
    session: Annotated[str, Field(
        description="Deprecated: accepted and ignored. A write stores no session id.",
    )] = "",
    entity_key: Annotated[str, Field(
        description=(
            "Optional stable identifier this document names, such as \"CUST-0018\", stamped into the "
            "catalog document's metadata (never a chunk's). At most 256 characters, no control "
            "characters, and refused on a code__ collection (by content type, whatever its label). Unset: a collection configured with an "
            "entity-key pattern stamps the title when the whole title matches it. A re-put without "
            "it removes the stored key."
        ),
    )] = "",
    sensitive: Annotated[bool, Field(
        description=(
            "Mark the document sensitive: it is kept from every model-bound surface. "
            "One-way: no parameter clears it. Refused in cloud mode, where every collection embeds "
            "through Voyage and this tool cannot acknowledge that."
        ),
    )] = False,
) -> str:
    """Store content as a permanent T3 knowledge document.

    Use `memory_put` instead for a project-scoped T2 note with a shorter
    lifetime; use `scratch` for an ephemeral, session-only T1 note.

    Returns "Stored: <id> -> <collection>" (for a split note, the first
    chunk's id, plus "(N chunks, split to the embedding model's token
    window)"), or an explicit error — a failed catalog/manifest write
    rolls the chunk back, never a partial "Stored:".

    Constraints:
    - `content` is capped at 16,384 UTF-8 bytes (~3,000-4,000 words).
    - On a collection whose embedding model has a small token window
      (bge-base-en-v1.5 at 512 tokens, MiniLM at 256; both local mode), a
      note longer than the window is stored as several chunks under one
      catalog document. Voyage collections never split.
    - `collection` must be a bare subject area, never a placeholder or a
      pre-rendered four-segment/model-token name.
    - A non-empty `title` reconciles onto the existing (collection, title)
      document instead of duplicating it. An empty title registers an
      untitled document; a repeated untitled put of the same text reuses
      it, and it never adopts a titled note.
    - `ttl` accepts "Nd", "Nw", or "permanent" (default).
    - `entity_key` is optional and never changes the stored chunks.
    """
    try:
        if not content:
            return _fail("Error: content is required")
        days = parse_ttl(ttl)
        # nexus-tk070.p6b fix-pass (nexus-24rof, RDR-194 D5): pass None
        # through verbatim rather than coercing to 0 — parse_ttl already
        # rejects "0d"/"0w" input (ValueError), so `days` is either None
        # (permanent) or a positive int here; t3.put now rejects an
        # explicit 0 itself as defense-in-depth, but this MCP path can
        # never reach it.
        ttl_days = days
        # nexus-4ftd7: resolve actor attribution HERE (mirrors memory_put's
        # own inline resolution) rather than leaving it to T3Database.put,
        # which — unlike HttpMemoryStore.put's resolve_attribution — has no
        # env-fallback chain of its own and would otherwise persist a bare
        # empty string for every MCP write with no explicit agent.
        agent_arg = agent.strip() or _os.environ.get("NX_AGENT", "").strip() or "mcp"
        # nexus-6pfgb.4: `session` stays an accepted argument (wire shape) but no chunk row
        # carries a session_id any more; nothing read it.
        # nexus-0fw11: refuse a placeholder subject BEFORE any engine contact.
        # ``_get_t3()`` runs the managed-engine floor probe in cloud mode, and
        # an unreachable or below-floor engine would otherwise answer first
        # and mask the refusal (the same check t3_collection_name repeats
        # below, where it is too late to be the first thing a caller sees).
        if not is_conformant_collection_name(collection):
            _refuse_placeholder_subject(collection)
        if sensitive:
            # RDR-243 item 8: this tool has no way to acknowledge an external embedder, and every cloud
            # collection embeds through Voyage, so cloud mode refuses before any engine contact. Then item 3:
            # an engine that cannot hold the flag stops the write here, before the T3 handle, the register
            # call and any embedding (it would drop the flag without an error).
            from nexus.sensitive_write import (  # noqa: PLC0415 — deferred: only a flagged put needs it
                cloud_refusal_text,
                require_sensitive_engine,
            )

            from nexus.config import is_local_mode  # noqa: PLC0415 — deferred: config is heavy

            if not is_local_mode():
                return _fail(f"Error: store_put: {cloud_refusal_text('store_put(sensitive=True)')}")
            try:
                require_sensitive_engine("store_put(sensitive=True)")
            except RuntimeError as exc:
                return _fail(f"Error: store_put: {exc}")
        t3 = _get_t3()
        # nexus-hmxi: pass t3 so the resolver grandfathers an existing
        # legacy 2-segment collection ahead of the auto-promoted
        # conformant shape, matching the read-path behaviour and
        # preventing put/list/search split-brain.
        # for_write=True (nexus-35ok4): this tool WRITES new content —
        # a genuinely new corpus mints strictly (raises loud if
        # local.embed_model is voyage-shaped with no key configured).
        col_name = t3_collection_name(collection, t3=t3, for_write=True)
        routed_note = ""
        if sensitive:
            # RDR-243 Q3 (local mode): a Voyage collection is not written to; the bge collection of the
            # same subject is. No acknowledgement exists on this tool.
            from nexus.sensitive_write import (  # noqa: PLC0415 — deferred: only a flagged put needs it
                ExternalEmbedderRefusedError,
                refuse_external_existing_note,
                resolve_sensitive_collection,
            )

            try:
                # A live note of this title in the Voyage collection would be left unflagged beside a new
                # note in the sibling; this tool has no acknowledgement, so it refuses.
                refuse_external_existing_note(col_name, title, ack=False, what="store_put(sensitive=True)")
                routed = resolve_sensitive_collection(col_name, ack=False, what="store_put(sensitive=True)")
            except ExternalEmbedderRefusedError as exc:
                return _fail(f"Error: store_put: {exc.message}")
            if routed != col_name:
                routed_note = f"\nsensitive: {col_name} embeds with Voyage AI; stored in {routed}, which embeds on this machine."
                col_name = routed

        # RDR-101 Phase 3 PR δ Stage B.5: pre-register the catalog entry
        # so the T3 chunk can carry the resulting tumbler as ``doc_id``
        # at write-time. Same pattern as the CLI ``nx store put`` (B.4).
        # chunk_chroma_id mirrors ``T3Database.put``'s natural-id
        # derivation (chunk_text_hash[:32] per RDR-108 D1 / nexus-kmb6;
        # for single-chunk MCP docs chunk_text == content).
        # nexus-8g79.10 (V1): catalog_store_hook now lives under
        # nexus.catalog (lower layer). MCP infra no longer reaches up into
        # commands/ for this helper. single_chunk_manifest_metadata (GH
        # #1370 Defect 4b) computes the same natural id AND the chunk
        # metadata the manifest-write batch hook needs; it must run
        # unconditionally (not just on the catalog-present path) since
        # fire_batch below needs real metadatas regardless of catalog_doc_id.
        from nexus.catalog.note_write import (  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
            UNCERTAIN,
            failure_message,
            fire_note_chains,
            put_note,
            stamp_note,
            superseded_line,
        )

        # RDR-223 P2.2 (nexus-z0o2p.12): a note's pieces and its manifest
        # are ONE write_manifest_many request, so a chunk can no longer land
        # without its owner and a failed request leaves the previous
        # manifest intact. put_note owns the whole caller protocol (register
        # the catalog document, begin the index-run fence, write, settle the
        # outcome: fail the fence, remove the row this call minted or put back
        # the identity stamp it changed) so nx store put, nx memory promote
        # and the recovery import run the same sequence. This tool only words
        # the result.
        from nexus.errors import NoteUriEngineTooOldError  # noqa: PLC0415 — deferred import; only the refusal branch needs it
        from nexus.sensitive_write import ExternalEmbedderRefusedError, SensitiveFlagNotSetError  # noqa: PLC0415 — deferred import; only the refusal branch needs it

        try:
            outcome = put_note(
                content=content, collection=col_name, title=title, tags=tags,
                category=category, source_agent=agent_arg,
                ttl_days=ttl_days, entity_key=entity_key, sensitive=sensitive,
            )
        except SensitiveFlagNotSetError as exc:
            # RDR-243: the existing document could not be marked, so nothing was written to it.
            return _fail(f"Error: store_put: {exc}")
        except ExternalEmbedderRefusedError as exc:
            # RDR-243: the note is flagged sensitive in the catalog and this collection embeds with Voyage.
            return _fail(f"Error: store_put: {exc.message}")
        except NoteUriEngineTooOldError as exc:
            # RDR-231 (nexus-bivz3.13): the serving engine cannot hold a note's nx-note:// URI. Raised
            # before the register and the write, so nothing changed; the message carries the remedy.
            # An expected refusal, worded here, not an MCP tool fault with a traceback.
            _log.warning("mcp_store_put_note_uri_engine_too_old", error=str(exc))
            return _fail(f"Error: store_put: {exc}")
        pieces = outcome.pieces
        doc_id = outcome.doc_id
        catalog_doc_id = outcome.catalog_doc_id
        # One wording of every outcome that did not store (note_write.failure_message): the table
        # nx store put, nx memory promote and the recovery import read too. A client-side refusal
        # (profile mismatch, missing Voyage key, retired collection) leads with its own remedy, a
        # refusal the engine made carries the metadata-refresh qualifier, and a status this tool does
        # not know is never "Stored".
        message = failure_message(outcome, subject="content", check="store_get", surface="mcp")
        if message is not None:
            if outcome.status == UNCERTAIN:
                # An uncertain note may have landed, or may still commit: a cached page burst or
                # collection list built before it is stale for as long as the note exists, whether or
                # not this call could confirm it (nexus-z0o2p.35, M5). A refusal changes nothing.
                _page_cache_invalidate()
                _invalidate_collections_cache()
            return _fail(f"Error: store_put: {message}")

        # A committed write makes any cached page burst stale — drop it so a
        # same-identity search re-fetches (batch-f1655f55 critique).
        _page_cache_invalidate()
        # nexus-rbhci review finding: a collection whose count just crossed
        # _FANOUT_MIN_COLLECTION_CHUNK_COUNT (or a brand-new collection)
        # must be visible to the default fan-out immediately, not up to
        # _COLLECTION_COUNTS_TTL seconds later.
        _invalidate_collections_cache()
        # Auto-link from T1 scratch link-context.
        # nexus-a414: replace prior bare-except with named-exception capture
        # so unexpected errors surface at WARNING instead of silently passing.
        # The auto-link path itself stays non-fatal to store_put — the
        # WARNING makes the failure visible without aborting the user's
        # write. Specific skip-count observability lives one layer down in
        # _catalog_auto_link.
        try:
            n = _catalog_auto_link(catalog_doc_id)
        except Exception as auto_link_exc:  # noqa: BLE001 — boundary catch; failure surfaced via log.warning, must not crash caller
            import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
            structlog.get_logger().warning(
                "store_put_auto_link_failed",
                tumbler=catalog_doc_id,
                error=type(auto_link_exc).__name__,
                detail=str(auto_link_exc)[:200],
            )
        else:
            if n:
                import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
                structlog.get_logger().debug(
                    "store_put_auto_linked", doc_id=doc_id, link_count=n,
                )
        # All three post-store chains fire from every storage event (RDR-095 symmetric-fire
        # follow-up) via the process-local ``_hooks`` registry constructed at module load, through
        # the one firing every note producer shares (note_write.fire_note_chains): fire_single per
        # piece; fire_batch over every piece without the manifest hook (the one request above
        # already wrote the manifest; the completion stamp follows the chains); fire_document once with the whole
        # content and the CATALOG tumbler (nexus-w8lg1 / RDR-172: the aspect queue's doc_id carries a
        # composite FK to catalog_documents(tumbler), so a chunk hash would 500 the service enqueue
        # and the best-effort hook would swallow it). It is a plain synchronous call: store_put is
        # `def`, the offload comes from _sdk_patches._patch_sync_tool_offload wrapping what gets
        # REGISTERED (nexus-dgvsz), never from an await or asyncio.to_thread here (RDR-089).
        fire_note_chains(outcome, content, hooks=_hooks)
        # The completion stamp, LAST (RDR-223, nexus-z0o2p.34): a kill in a chain above leaves the
        # fence 'indexing', so the next put of the note redoes the write and fires the chains again.
        # A stamp the engine refuses, or that fails, leaves it 'indexing' too and is worded like any
        # other uncertain outcome.
        outcome = stamp_note(outcome)
        # The note is stored and its chains fired whatever the stamp did, so the relevance log and the
        # tier write below are recorded either way; only the reply differs.
        stamp_message = failure_message(outcome, subject="content", check="store_get", surface="mcp")
        # RDR-061 E2: log relevance correlation for the most recent search in
        # this session. Only the newest trace is used to minimize noise —
        # older traces are unlikely to have driven this store_put.
        try:
            t1, _ = _get_t1()
            session_id = t1.session_id if hasattr(t1, "session_id") else ""
            traces = _get_recent_search_traces(session_id) if session_id else []
            if traces:
                latest = traces[-1]
                rows = [
                    (latest["query"], chunk_id, chunk_col, "stored", session_id)
                    for chunk_id, chunk_col in latest["chunks"]
                ]
                with _t2_ctx() as db:
                    db.log_relevance_batch(rows)
        except Exception:  # noqa: BLE001 — best-effort path; failure logged via log.debug, must not crash caller
            import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
            structlog.get_logger().debug("relevance_log_store_failed", exc_info=True)
        _record_tier_write(
            tool="store_put", tier="T3",
            target_title=title or doc_id,
        )
        # A write that did not store returned above, before any of this post-store work ran; a note
        # whose STAMP failed is stored, so it is recorded above and reported here.
        if stamp_message is not None:
            return _fail(f"Error: store_put: {stamp_message}")
        split_note = (
            f" ({len(pieces)} chunks, split to the embedding model's token window)"
            if len(pieces) > 1 else ""
        )
        stored = f"Stored: {doc_id} -> {col_name}{split_note}{routed_note}"
        # RDR-192 Step 13: a second line, only when the re-put's sweep removed chunks or did not finish.
        superseded = superseded_line(outcome)
        return f"{stored}\n{superseded}" if superseded else stored
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("store_put", e)


@mcp.tool(
    title="Retrieve Knowledge Document",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def store_get(
    doc_id: Annotated[str, Field(
        description=(
            "64-char content-hash document id (from store_list/store_put/search), "
            "or an exact title."
        ),
    )],
    collection: Annotated[str, Field(
        description=(
            "Collection name or subject prefix. \"knowledge\" (default) means "
            "every live knowledge__* collection, the same scope as search/"
            "query's corpus=\"knowledge\"; a subject reads every live model "
            "sibling of its corpus; a conformant four-segment name is that one "
            "collection."
        ),
    )] = "knowledge",
) -> str:
    """Retrieve one T3 document's full content and metadata, by id or title.

    Use after `store_list`, `search`, or `query` to read the complete
    document those return only fragments or metadata of.

    Returns the document's id, collection, title, tags, index date, and
    full content as text. A note that `store_put` split comes back whole,
    rebuilt in position order, with a "Chunks: N" line.

    Constraints:
    - `doc_id` is either a 64-char content-hash (any chunk of a split note
      works) or an exact title; a title shared by one split note's chunks
      resolves to that note.
    - `collection="knowledge"` (default) looks in every knowledge__*
      collection, as `search` does; a title found in more than one names
      those collections instead of guessing, and passing one of them as
      `collection=` reads that one.
    - A title matching more than one document returns the candidate ids
      instead of content; pass a content-hash to disambiguate.
    """
    try:
        if not doc_id:
            return _fail("Error: doc_id is required")
        t3 = _get_t3()
        sensitivity = _sensitivity.read_sensitivity()  # RDR-243 Phase 2 (nexus-rfvyy.7.8): once, on the tool's thread
        # nexus-mgqs8: the bare name spans every knowledge collection; any
        # other name is one collection and behaves exactly as before.
        scope = _read_scope(t3, collection)
        col_name = scope[0]
        # 64 lowercase hex chars is the canonical id (RDR-180 full digest);
        # 32 is a legacy half-digest reference, no longer resolvable
        # (nexus-lgdel.l1 retired chash_alias) but still hash-SHAPED, so
        # never a title. Anything else is tried as an exact title.
        looks_like_hash = len(doc_id) in (32, 64) and all(c in "0123456789abcdef" for c in doc_id)
        entry = None
        also_titled: list[str] = []  # nexus-xkc4n: the other collections holding a title an exact name narrowed
        if looks_like_hash or len(scope) == 1:
            for candidate in scope:
                entry = t3.get_by_id(candidate, doc_id, sensitivity=sensitivity)
                if entry is not None:
                    col_name = candidate
                    break
        if entry is None and not looks_like_hash:
            from nexus.catalog.store_hook import split_note_text  # noqa: PLC0415 — deferred for startup cost, as in store_put

            matches = [(c, found) for c in scope if (found := t3.find_ids_by_title(c, doc_id))]
            if len(matches) > 1:
                # nexus-xkc4n: naming one of the collections the message below lists
                # picks it, also a sibling whose name the read resolver expands again.
                named = [m for m in matches if m[0] == collection.strip()]
                if named:
                    also_titled = [c for c, _ in matches if c != named[0][0]]
                    matches = named
            if len(matches) > 1:
                return (
                    f"Title {doc_id!r} matches documents in {len(matches)} collections: "
                    + ", ".join(c for c, _ in matches)
                    + ". Pass one as collection=, or a 64-char content-hash."
                )
            if matches:
                col_name, ids = matches[0]
                # nexus-spujb: every chunk of a split note carries its title,
                # so several ids can be ONE note rather than an ambiguity.
                split = split_note_text(t3, col_name, ids, sensitivity=sensitivity) if len(ids) > 1 else None
                if split is not None:
                    entry = t3.get_by_id(col_name, split[0], sensitivity=sensitivity)
                elif len(ids) == 1:
                    entry = t3.get_by_id(col_name, ids[0], sensitivity=sensitivity)
                else:
                    return (
                        f"Multiple documents with title {doc_id!r} in {col_name}: "
                        + ", ".join(ids[:5]) + (" …" if len(ids) > 5 else "")
                        + ". Pass a 64-char content-hash to disambiguate."
                    )
        if entry is None and not looks_like_hash:
            # nexus-sis0m.5: the chunk row's title is its last writer's, so a
            # note whose text another note wrote later is found only through
            # its catalog document.
            from nexus.catalog.store_hook import catalog_chashes_for_title  # noqa: PLC0415 — deferred for startup cost, as in store_put

            found = [(c, docs) for c in scope if (docs := catalog_chashes_for_title(c, doc_id))]
            if len(found) > 1 and (named := [f for f in found if f[0] == collection.strip()]):
                also_titled = [c for c, _ in found if c != named[0][0]]
                found = named  # nexus-xkc4n, as for the chunk-title matches above
            if len(found) == 1 and len(found[0][1]) == 1:
                col_name, (chashes,) = found[0]
                entry = t3.get_by_id(col_name, chashes[0], sensitivity=sensitivity)
                if entry is not None and len(chashes) > 1:
                    split = split_note_text(t3, col_name, chashes, sensitivity=sensitivity)
                    if split is not None:
                        entry = t3.get_by_id(col_name, split[0], sensitivity=sensitivity) or entry
            elif found:
                return (
                    f"Title {doc_id!r} names {sum(len(d) for _c, d in found)} documents"
                    + (f" in {len(found)} collections" if len(found) > 1 else "")
                    + ". Pass one collection=, or a 64-char content-hash."
                )
        if entry is None:
            where = col_name if len(scope) == 1 else f"any of {len(scope)} knowledge collections"
            return f"Not found: {doc_id!r} in {where} (pass a 64-char content-hash from store_list/store_put/search, or an exact title)"
        # nexus-6pfgb.13 (RDR-236 Phase 2): the chunk row's title, tags, ttl_days and indexed_at are its
        # last writer's, which names the wrong note when two share this text and a deleted one after
        # its writer is removed. Each is the OWNING note's own, read from its catalog entry
        # (``note_display``): asked by title, that note's; asked by id, the live documents holding the
        # chunk (tags their union, the date and the expiry only where they agree). The row speaks only
        # where no catalog value exists and the chunk has at most one owner. ONE owner lookup serves
        # the whole display (it was three reads: holders, tags, degraded pages).
        from nexus.catalog.store_hook import extraction_lines, live_owner_entries, note_display  # noqa: PLC0415 — deferred for startup cost, as in store_put

        owner_map = live_owner_entries(col_name, [entry["id"]])
        owners = None if owner_map is None else owner_map.get(entry["id"], [])
        # RDR-243 Phase 3 (nexus-rfvyy.8.2): the output posture. The engine's flag on the row, or a live owner the
        # catalog flags, makes the note sensitive; withheld, nothing of it (id, collection, title, tags, body) is
        # printed beyond the stub.
        # An unreadable catalog (owners None) is sensitive, as in store_list (nexus-rfvyy.8 fix r1).
        _sens, _sens_owners = _chunk_row_facts(entry.get("sensitive"), owners)
        posture = _OutputPosture.for_facts([(_sens, _sens_owners, str(entry["id"]))])
        if posture.withheld(0):
            return "\n".join([posture.stub(0), posture.note_line()])
        shown = note_display(
            owners, row=entry, row_title=entry.get("title", ""), row_tags=entry.get("tags", ""),
            row_ttl_days=entry.get("ttl_days"), row_indexed_at=entry.get("indexed_at") or "",
            title=None if looks_like_hash else doc_id,
        )
        title, tags, indexed_at = shown.title, shown.tags, shown.indexed
        # nexus-6pfgb.16 (RDR-236 Phase 2): the extractor, the quality-gate override and the text source are
        # DOCUMENT facts, read from the owning documents' catalog meta (the lines below). The chunk row's
        # ``extraction_method`` is the last writer's: a clean re-index of one PDF left its method on rows
        # another PDF still owns. Absence is "unknown" (nexus-0qc4b), so a document with no catalog
        # value prints no line.
        # nexus-spujb: a note split to its model's token window reads back whole.
        from nexus.catalog.store_hook import split_note_text  # noqa: PLC0415 — deferred for startup cost, as in store_put

        split = split_note_text(t3, col_name, [entry["id"]], sensitivity=sensitivity)
        # nexus-zdzm5: the ID line names the NOTE (its first chunk, the id
        # store_put reported), not whichever of its chunks the caller passed.
        note_id = split[0] if split is not None else entry["id"]
        lines: list[str] = [f"ID:         {note_id}", f"Collection: {col_name}"]
        if title:
            lines.append(f"Title:      {title}")
        if tags:
            lines.append(f"Tags:       {tags}")
        if indexed_at:
            lines.append(f"Indexed:    {indexed_at}")
        if shown.ttl not in ("permanent", "unknown"):
            lines.append(f"TTL:        {shown.ttl}")
        lines.extend(extraction_lines(owners, title=None if looks_like_hash else doc_id))
        if owners is not None:
            # RDR-237: the pages the ladder settled below MinerU's first rung, read from the catalog
            # document(s) holding this chunk (one line each) from the owners already in hand.
            from nexus.catalog.store_hook import degraded_pages_lines  # noqa: PLC0415 — deferred for startup cost, as in store_put

            lines.extend(degraded_pages_lines(
                col_name, entry["id"],
                owners=[o for o in owners if looks_like_hash or (getattr(o, "title", "") or "") == doc_id],
            ))
        if split is not None:
            lines.append(f"Chunks:     {split[2]} (split to the embedding model's token window)")
        if also_titled:
            lines.append(f"Also titled in: {', '.join(also_titled)}")
        lines.append("")
        lines.append(split[1] if split is not None else entry.get("content", ""))
        if posture.flagged(0):
            lines[0:0] = [_SENSITIVE_BADGE, _sensitive_reader_clause()]
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("store_get", e)


def _read_scope(t3, collection: str) -> list[str]:
    """The collections a store read tool looks in for *collection*.

    Bare ``"knowledge"`` means every live ``knowledge__*`` collection, the
    scope ``search`` and ``query`` give ``corpus="knowledge"`` (nexus-mgqs8,
    Sam's ruling 2026-09-13), so a note ``search`` found is found again by
    ``store_get`` with the same literal. The legacy ``knowledge__knowledge``
    placeholder is one member of that scope and stays reachable by its full
    name. Anything else resolves to its one collection, as before.
    """
    # The rule lives in corpus.store_read_scope, shared with the nx store verbs
    # (nexus-2y8yw); the name source is looked up here at call time.
    return store_read_scope(
        collection, t3=t3, knowledge_collections=lambda: resolve_corpus("knowledge", _get_collection_names()),
    )


_CHASH_ID = re.compile(r"[0-9a-f]{64}")

#: Whether ``store_get_many(structured=True)`` computes ``source_notes``. On by default (the wire
#: contract); an in-process caller that never reads the notes turns it off with
#: :func:`without_source_notes`, so a call it makes does not pay the owner ``resolve_many``. A
#: context variable and not a tool parameter: the MCP schema must not move (nexus-6pfgb.11).
_SOURCE_NOTES_ON: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "nexus_store_get_many_source_notes", default=True,
)


@contextlib.contextmanager
def without_source_notes() -> Iterator[None]:
    """Within the block, ``store_get_many(structured=True)`` returns ``source_notes`` all ``""``
    and makes no owner ``resolve_many``. For in-process callers that build their own provenance
    (the plan runner's tumbler hydration) or never read it (the ``nx_tidy`` prefetch)."""
    token = _SOURCE_NOTES_ON.set(False)
    try:
        yield
    finally:
        _SOURCE_NOTES_ON.reset(token)

#: What one ``store_get_many(structured=True)`` call learned from the catalog, handed to an in-process
#: caller that needs the same facts, so it does not ask the catalog again (nexus-6pfgb.50, RF-10).
@dataclasses.dataclass
class OwnerLookups:
    """``asked`` is False until the call reaches the owner lookup (so a call that failed or was
    stubbed leaves the caller on its own lookup). ``owner_rows`` is ``chash_positions`` grouped by
    chash, tenant-wide and unfiltered (``None``: the catalog could not answer). ``entries`` are the
    owner entries the source-notes read resolved (``doc_id`` -> ``CatalogEntry``), which covers the
    owners in each chunk's own collection when notes are on, and none when they are off."""

    asked: bool = False
    owner_rows: dict[str, list[dict]] | None = None
    entries: dict[str, Any] = dataclasses.field(default_factory=dict)


_OWNER_LOOKUPS: contextvars.ContextVar[OwnerLookups | None] = contextvars.ContextVar(
    "nexus_store_get_many_owner_lookups", default=None,
)


@contextlib.contextmanager
def capturing_owner_lookups() -> Iterator[OwnerLookups]:
    """Within the block, ``store_get_many(structured=True)`` records the owner rows and entries it
    fetched into the yielded :class:`OwnerLookups`. The wire result is unchanged. For the plan
    runner's chash path, which classifies the same chunks by their owners right after hydrating
    them (nexus-6pfgb.50).

    One ``store_get_many`` call per block is the contract. ``asked`` and ``owner_rows`` are
    overwritten by each call while ``entries`` accumulates, so a second call in the same block would
    pair the second call's rows with the first call's entries. The contextvar is reset on every exit,
    a raise included, so nothing captured leaks into a following step."""
    lookups = OwnerLookups()
    token = _OWNER_LOOKUPS.set(lookups)
    try:
        yield lookups
    finally:
        _OWNER_LOOKUPS.reset(token)


def owner_rows_for_chashes(chashes: list[str]) -> dict[str, list[dict]] | None:
    """The live manifest rows owning each chash-shaped id in *chashes*, by chash, in one
    ``chash_positions`` batch: ``{}`` when none is chash-shaped, ``None`` when the catalog
    cannot answer. For a caller that holds chashes no ``store_get_many`` hydrated (the plan
    runner's repaired evidence, nexus-z1d0l.1.3)."""
    return _owner_rows_by_chash(list(chashes), [True] * len(chashes))


#: Whether ``store_get_many(structured=True)`` reads each chunk's section type from its owners'
#: manifest rows. On by default; a caller that holds every label already turns it off with
#: :func:`without_owner_section_types` (nexus-sx1t0). With the source notes off as well, the call makes
#: no owner lookup at all.
_OWNER_SECTION_TYPES_ON: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "nexus_store_get_many_owner_section_types", default=True,
)


@contextlib.contextmanager
def without_owner_section_types() -> Iterator[None]:
    """Within the block, ``store_get_many(structured=True)`` returns each chunk row's own stored
    ``section_type`` (``section_type_basis`` ``"stored"``) and makes no ``chash_positions`` call for
    it. For a caller that takes every label from the owning document's own manifest row (the plan
    runner's tumbler hydration, when no document in the batch is a legacy one)."""
    token = _OWNER_SECTION_TYPES_ON.set(False)
    try:
        yield
    finally:
        _OWNER_SECTION_TYPES_ON.reset(token)


#: Sentinel: "fetch the owner rows yourself" (``None`` is a fetch that failed).
_FETCH_OWNER_ROWS: Any = object()


def _owner_rows_by_chash(chunk_ids: list[str], found: list[bool]) -> dict[str, list[dict]] | None:
    """The catalog's live manifest rows holding each found, chash-shaped chunk id, by chash
    (one ``chash_positions`` round trip for the whole batch).

    ``{}`` when no id is chash-shaped (nothing to ask). ``None`` when the catalog cannot answer
    (no handle, an engine that predates the route, a failed call): the callers then keep what
    they had before owners were consulted. Shared by :func:`resolve_owner_section_types` and
    :func:`resolve_owner_source_notes` so one hydration asks once.
    """
    wanted = [cid for cid, ok in zip(chunk_ids, found) if ok and _CHASH_ID.fullmatch(cid or "")]
    if not wanted:
        return {}
    try:
        lookup = getattr(_get_catalog(), "chash_positions", None)
        rows = lookup(list(dict.fromkeys(wanted))) if lookup else None
    except Exception:  # noqa: BLE001 — best-effort owner lookup; each caller documents its fallback
        _log.debug("store_get_many_owner_rows_failed", exc_info=True)
        return None
    if not isinstance(rows, list):
        return None
    by_chash: dict[str, list[dict]] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("chash"):
            by_chash.setdefault(row["chash"], []).append(row)
    return by_chash


def resolve_owner_source_notes(
    chunk_ids: list[str],
    found: list[bool],
    collections: list[str],
    *,
    owner_rows: Any = _FETCH_OWNER_ROWS,
) -> list[str]:
    """The ``[source: ...]`` note of each hydrated chunk, from the catalog documents that own it
    (nexus-6pfgb.11, census row 1).

    A T3 chunk row is one per chash, so the title, indexed date, year and expiry on it are the
    last writer's, which names the wrong document for the other owners of a shared chunk (and the
    note is read by operator prompts). ``store_get_many`` is handed chunk ids and no document, so
    the rule is, per chunk, over its live owners in the collection it was found in:

    * every owner states the same value for a field: that value;
    * owners disagree on a field, or one lacks it: the field is left out, except the title, where
      the note lists the owners' titles, quoted, and counts untitled owners
      (:func:`~nexus.context_annotations.note_facts`);
    * no owner resolves (a chunk with no manifest row, a non-chash id, a catalog that cannot
      answer), more owners than :data:`~nexus.context_annotations.OWNER_RESOLVE_CAP`, or an owner
      the manifest names that ``resolve_many`` did not return (so "every owner agrees" cannot be
      checked): the note names the collection only. The chunk row's values are never a fallback.

    A missing id gets ``""``. Two catalog round trips cover the whole batch (``chash_positions``,
    shared with the section-type read, then ``resolve_many``), never one per chunk.
    """
    from nexus.context_annotations import (  # noqa: PLC0415 — deferred; keeps core's import surface flat
        OWNER_RESOLVE_CAP,
        entry_facts,
        note_facts,
        source_note,
    )

    notes = [source_note({}, collection=collections[i]) if ok else "" for i, ok in enumerate(found)]
    wanted = [i for i, cid in enumerate(chunk_ids) if found[i] and _CHASH_ID.fullmatch(cid or "")]
    if not wanted:
        return notes
    if owner_rows is _FETCH_OWNER_ROWS:
        owner_rows = _owner_rows_by_chash(chunk_ids, found)
    if not owner_rows:
        return notes
    owners_of: dict[int, list[str]] = {}
    for i in wanted:
        docs = list(dict.fromkeys(
            row["doc_id"] for row in owner_rows.get(chunk_ids[i], ())
            if row.get("doc_id") and (not row.get("collection") or row["collection"] == collections[i])
        ))
        if docs and len(docs) <= OWNER_RESOLVE_CAP:
            owners_of[i] = docs
    if not owners_of:
        return notes
    try:
        entries = _get_catalog().resolve_many(sorted({d for docs in owners_of.values() for d in docs}))
    except Exception:  # noqa: BLE001 — best-effort provenance; the collection-only note is the documented fallback
        _log.debug("store_get_many_owner_entries_failed", exc_info=True)
        return notes
    if not isinstance(entries, dict):
        return notes
    if (lookups := _OWNER_LOOKUPS.get()) is not None:
        lookups.entries.update({d: e for d, e in entries.items() if e is not None})
    for i, docs in owners_of.items():
        if any(entries.get(d) is None for d in docs):
            # The manifest lists only live rows, so an owner with no entry is an anomaly (a
            # skipped page, a race), not a tombstone: an owner that could disagree went unheard.
            continue
        live = [
            entries[d] for d in docs
            if (getattr(entries[d], "physical_collection", "") or "") in ("", collections[i])
        ]
        facts = note_facts([entry_facts(e) for e in live])
        notes[i] = source_note(facts, collection=collections[i])
    return notes


def _row_key(r) -> tuple:
    """The identity of one search row: its chunk id, collection and the owning document it
    speaks for (a per-document expansion repeats the id once per document)."""
    return (r.id, r.collection, r.metadata.get("doc_id"), r.metadata.get("position"))


#: How a chunk's ``section_type`` was decided, the parallel list ``store_get_many(structured=True)``
#: returns as ``section_type_basis`` (nexus-sx1t0). ``section_types[i] == ""`` alone cannot tell these
#: apart: ``"stored"`` with an empty value is an unstamped chunk, ``"ambiguous"`` is owners that disagree.
SECTION_BASIS_MISSING = "missing"  # the id was not found
SECTION_BASIS_STORED = "stored"  # the chunk row's own value: no owner, or only legacy owners, answered
SECTION_BASIS_AGREED = "agreed"  # every owner wrote a label and they all agree (possibly an empty one)
SECTION_BASIS_AMBIGUOUS = "ambiguous"  # owners disagree, or written and legacy owners are mixed


def resolve_owner_section_types(
    chunk_ids: list[str],
    found: list[bool],
    collections: list[str],
    stored: list[str],
    *,
    owner_rows: Any = _FETCH_OWNER_ROWS,
) -> list[str]:
    """:func:`resolve_owner_section_types_with_basis` without the basis (the labels alone)."""
    return resolve_owner_section_types_with_basis(
        chunk_ids, found, collections, stored, owner_rows=owner_rows,
    )[0]


def resolve_owner_section_types_with_basis(
    chunk_ids: list[str],
    found: list[bool],
    collections: list[str],
    stored: list[str],
    *,
    owner_rows: Any = _FETCH_OWNER_ROWS,
) -> tuple[list[str], list[str]]:
    """The ``section_type`` of each hydrated chunk, read from the catalog manifest of the
    documents that own it (nexus-tko2w, RDR-108).

    A T3 chunk row is one per chash, so the ``section_type`` on it is whichever owning
    document wrote last. The label of a chunk is a fact about its position in ONE document;
    the manifest row carries it, and ``labels_written`` says whether the row's label is that
    document's own answer (a row written before catalog-046, or by a client that predates it,
    is ``labels_written`` false: its NULL means "never recorded"). ``store_get_many`` is handed
    chunk ids and no document, so the chash does not name one occurrence. The rule, per chunk,
    over the live owners in the collection the chunk was found in:

    * no owner (a note, a chunk with no manifest row, an engine without the route): the chunk
      row's own *stored* value, the answer this field always gave;
    * every owner is legacy: the stored value too, until a re-index writes the manifest;
    * every owner is written and they all AGREE: that label ("" when all of them wrote an empty
      one: the chunk row's value is another document's and does not apply);
    * anything else, owners that DISAGREE or a mix of written and legacy owners: ``""``. The
      label is ambiguous for a bare chunk id, and an empty type is the value every filter on it
      treats as "keep" (the plan runner drops only a chunk whose type is exactly ``imports``).

    Best-effort: a catalog that is unreachable, or an engine that predates the
    ``chash_positions`` route, leaves every entry on its stored value.

    Returns ``(labels, basis)``, aligned with *chunk_ids*. ``basis[i]`` is one of the
    ``SECTION_BASIS_*`` values and says which rule above produced ``labels[i]``, so a caller can tell
    an unstamped chunk (``"stored"``, ``""``) from an ambiguous one (``"ambiguous"``, ``""``), which
    the label alone cannot (nexus-sx1t0).
    """
    basis = [SECTION_BASIS_STORED if ok else SECTION_BASIS_MISSING for ok in found]
    wanted = [i for i, cid in enumerate(chunk_ids) if found[i] and _CHASH_ID.fullmatch(cid or "")]
    if not wanted:
        return stored, basis
    if owner_rows is _FETCH_OWNER_ROWS:
        owner_rows = _owner_rows_by_chash(chunk_ids, found)
    if owner_rows is None:
        return stored, basis
    by_chash = owner_rows
    out = list(stored)
    for i in wanted:
        owners = [
            row for row in by_chash.get(chunk_ids[i], ())
            if not row.get("collection") or row["collection"] == collections[i]
        ]
        written = [bool(row.get("labels_written")) for row in owners]
        if not owners or not any(written):
            continue  # no owner, or only legacy owners: the stored value stands
        labels = {str(row.get("section_type") or "") for row in owners}
        if all(written) and len(labels) == 1:
            out[i], basis[i] = next(iter(labels)), SECTION_BASIS_AGREED
        else:
            out[i], basis[i] = "", SECTION_BASIS_AMBIGUOUS
    return out, basis


def _unique_preserve_order(ids: Iterable[str]) -> list[str]:
    """Dedupe an id sequence while keeping first-seen order.

    ``store_get_many``'s batched fan-out fix groups ids per candidate
    collection before issuing one batched fetch; a caller-supplied id
    list may repeat the same id at multiple positions (e.g. duplicate
    references in a single hydration request), and fetching it twice in
    the same batch would be wasted round-trip payload for no semantic
    gain — the result is looked up back out of a dict, so duplicates
    resolve identically either way.
    """
    seen: set[str] = set()
    out: list[str] = []
    for doc_id in ids:
        if doc_id not in seen:
            seen.add(doc_id)
            out.append(doc_id)
    return out


def _batched_get_by_ids(
    t3: Any, col_name: str, ids: list[str], *, sensitivity: ReadSensitivity,
) -> dict[str, dict]:
    """Batch-fetch ``ids`` from ``col_name`` in one (paged) round trip.

    ``sensitivity`` (RDR-243 Phase 2, nexus-rfvyy.7.8) is required and goes to the batch and to the per-id
    fallback alike. A refused ``exclude`` read (:class:`~nexus.db.http_vector_client.SensitivityExcludeUnavailable`)
    propagates: it is not a "batch failed, try each id" case, and reading it as one would turn a refusal into a
    list of missing documents.

    Delegates to ``_ServiceCollectionStub.get(ids=...)``, which already
    pages internally at ``QUOTAS.MAX_RECORDS_PER_WRITE`` (300 — smaller
    than the ``/v1/vectors/store-get`` route's own ``MAX_BATCH_IDS=1000``
    ceiling, nexus-hdx2u) and fails loud on an engine-reported truncation.
    Reshapes the Chroma-style ``{ids, documents, metadatas}`` response into
    the same flat ``{id, content, **meta}`` shape ``HttpVectorClient.get_by_id``
    returns, keyed by id, so callers can do the same ``entry.get("content")``
    lookups as the single-id path.

    BLAST RADIUS (code review T2 nexus/store-get-many-code-review-2026-08-21
    [23303] Item 1): this is NOT equivalent in failure profile to the prior
    per-id loop's ``except Exception: entry = None``, even though the
    OUTCOME SHAPE (a caught exception degrades to "not found", never raises)
    matches. Pre-fix, a transient failure cost exactly one id. Here, a
    single failed request can blank up to ``QUOTAS.MAX_RECORDS_PER_WRITE``
    (300) ids as missing in one shot — ``_post`` has no retry, and
    ``_ServiceCollectionStub.get``'s per-page loop discards already-fetched
    pages when a later page in the same call raises. Two mitigations:
      1. The failure is logged LOUD (below) naming the collection and the
         id count, so "these documents don't exist" and "the batch call to
         fetch them failed" are distinguishable in the log — the pre-fix
         silent-degrade-to-None-per-id was already indistinguishable in
         THIS respect (a single missing id looked the same either way), but
         silently blanking up to 300 at once without any signal is exactly
         the silent-fallback-for-a-correctness-problem shape this repo bans.
      2. A batch failure falls back to a per-id retry
         (:func:`_fallback_get_by_ids_individually`, reusing
         ``HttpVectorClient.get_by_id`` directly) rather than giving up on
         the whole batch — this restores the OLD blast radius (a genuinely
         transient blip now costs one id again, since the retry is a fresh
         request per id) for exactly the failure path; the happy path stays
         batched.

    Uses ``get_or_create_collection`` rather than ``get_collection`` on
    purpose: the latter does its own existence pre-check via a
    ``list_collections(routing=True)`` round trip before returning the stub, which
    would tax exactly the fan-out this fix removes (one extra call per
    candidate collection per hydration request). ``get_by_id``, the path
    this replaces on the happy path, never pre-checked existence either —
    it POSTed directly and let a missing/unreachable collection surface as
    a caught exception, which is the behaviour preserved here (now via the
    per-id fallback rather than a blanket "nothing found here").
    """
    if not ids:
        return {}
    from nexus.db.http_vector_client import SensitivityExcludeUnavailable  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

    try:
        result = t3.get_or_create_collection(col_name).get(ids=ids, sensitivity=sensitivity)
    except SensitivityExcludeUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 — batch-level failure; falls back to per-id retry below, never raises to the caller
        _log.error(
            "store_get_many_batch_fetch_failed",
            collection=col_name,
            id_count=len(ids),
            error=str(exc),
        )
        return _fallback_get_by_ids_individually(t3, col_name, ids, sensitivity=sensitivity)

    out_ids = result.get("ids") or []
    docs = result.get("documents") or []
    metas = result.get("metadatas") or []
    flags = result.get("sensitives")
    id_to_entry: dict[str, dict] = {}
    for i, rid in enumerate(out_ids):
        meta = metas[i] if i < len(metas) else {}
        entry: dict[str, Any] = {
            "id": rid,
            "content": docs[i] if i < len(docs) else "",
        }
        if isinstance(meta, dict):
            entry.update(meta)
        if isinstance(flags, list) and i < len(flags):
            entry["sensitive"] = flags[i] is True  # RDR-243 Phase 3: the engine's flag, set after the metadata
        id_to_entry[rid] = entry
    return id_to_entry


def _fallback_get_by_ids_individually(
    t3: Any, col_name: str, ids: list[str], *, sensitivity: ReadSensitivity,
) -> dict[str, dict]:
    """Per-id retry after a whole-batch fetch failure.

    Deliberately NOT a general retry framework — no backoff, no attempt
    cap beyond "try once per id," reuses the existing single-id
    ``HttpVectorClient.get_by_id`` path verbatim. Its only job is to
    restore the pre-fix blast radius for the failure case: one bad id
    costs one id again, instead of the whole (up to 300-id) batch going
    missing on one flaky request. If the underlying failure is systemic
    (the service is actually down) every one of these calls fails too and
    the ids end up missing anyway — no worse than the batch path, and the
    per-id calls fail fast (connection-level errors, not slow timeouts).
    """
    from nexus.db.http_vector_client import SensitivityExcludeUnavailable  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

    id_to_entry: dict[str, dict] = {}
    for doc_id in ids:
        try:
            entry = t3.get_by_id(col_name, doc_id, sensitivity=sensitivity)
        except SensitivityExcludeUnavailable:
            raise
        except Exception:  # noqa: BLE001 — per-id graceful degradation, mirrors the pre-fix loop exactly
            entry = None
        if entry is not None:
            id_to_entry[doc_id] = entry
    return id_to_entry


def display_truncation_marker(cap: int) -> str:
    """The suffix ``store_get_many`` appends after the ellipsis when it cuts a
    document at ``cap`` chars (nexus-lugwx). Self-describing where the model
    reads it, so a cut is never mistaken for a defect in the stored document.
    Callers that want to know whether a body was cut test ``endswith`` on
    this, never on the ellipsis alone."""
    return (
        f" [TRUNCATED FOR DISPLAY at {cap} chars"
        " — a display limit, NOT a defect in the stored document]"
    )


# HISTORY. RDR-079 hydration primitive; RDR-097 P1.0/P1.1 added
# `limit_per_source`. `section_types` in the structured result is
# RDR-200 Phase 1c (nexus-4jj40): each entry is the hydrated chunk's
# `section_type` metadata (e.g. "imports" for an import/package-only
# chunk). The truncation marker text is nexus-lugwx: a cut body ends in
# an ellipsis plus `display_truncation_marker(cap)` so a reader never
# mistakes the cut for a defect.
@mcp.tool(
    title="Batch-Retrieve Documents",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def store_get_many(
    ids: Annotated[str | list, Field(
        description=(
            "Document ids to fetch: a comma-separated string, a flat list[str] "
            "(single-stream), or a list[list[str]] (parallel-stream, pairs with "
            "a list[int] limit_per_source). A short id a text search printed (id=...) works; in a flat "
            "list with collections at its default and no limit_per_source it is looked up where that search found it."
        ),
    )],
    collections: Annotated[str | list, Field(
        description=(
            "Target collection name(s): a single name, comma-separated string, or "
            "list. \"knowledge\" (default) means every live knowledge__* "
            "collection, as in search/query. In single-stream "
            "form a list aligned 1:1 with ids routes per-id; in parallel-stream "
            "form a list aligned 1:1 with the outer ids length routes each "
            "stream to its own collection."
        ),
    )] = "knowledge",
    *,
    max_chars_per_doc: Annotated[int, Field(description="Per-document truncation cap, in characters.")] = 4000,
    structured: Annotated[bool, Field(
        description=(
            "Return {contents, missing, section_types, section_type_basis, source_notes} instead of the "
            "human-readable string; section_types aligns 1:1 with contents/ids "
            "(\"\" when missing, unstamped, or when the documents that own the "
            "chunk disagree on its section type); section_type_basis aligns with "
            "it and says which: missing, stored, agreed or ambiguous."
        ),
    )] = False,
    limit_per_source: Annotated[int | list[int] | None, Field(
        description=(
            "Cap input ids before hydration. None (default) = no truncation; "
            "int truncates every stream to its first N entries; list[int] "
            "(parallel-stream ids only) truncates each stream to its own cap "
            "and must match the stream count."
        ),
    )] = None,
) -> str | dict:
    """Batch-hydrate document content by id in one call.

    Use this instead of repeated `store_get` calls when resolving many ids
    at once (e.g. a plan step's `$stepN.ids` results). Returns a
    human-readable "Hydrated N/M docs" listing with each document's content
    under an `[id]` line and a trailing `Missing: ...` line, or, when
    `structured=True`, `{contents, missing, section_types, section_type_basis,
    source_notes}` (`section_type_basis` is one of missing, stored, agreed or
    ambiguous per entry, so an empty section type from an unstamped chunk
    ("stored") differs from one whose owning documents disagree
    ("ambiguous"); `source_notes` is one provenance line per entry: the collection it was
    found in, plus the catalog documents' titles and the indexed date, year and
    expiry they agree on; a date the owners disagree on, or that no owner
    states, is left out), or
    `{contents, missing, error}` as an error result if the batch fetch
    itself failed.

    Constraints:
    - `ids` accepts a comma-separated string, a flat list, or a list of
      lists paired with a matching `limit_per_source` for per-stream
      collection routing.
    - `collections="knowledge"` (default) looks in every knowledge__*
      collection, as `search` does.
    - Each document body is capped at `max_chars_per_doc`; a cut body ends
      with an explicit truncation marker, never a silent cut.
    - Ids are chunk ids, so a note that `store_put` split comes back as its
      separate pieces; use `store_get` for the whole note.
    """
    from nexus.db.http_vector_client import SensitivityExcludeUnavailable  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

    try:
        # nexus-2k66t.6 (1a): a short id a text search printed becomes its full chash, looked up in the collection
        # it was shown from when the caller left collections at the default.
        ids, unresolved, homes = _shown_chunks.expand(ids)
        if collections == "knowledge" and limit_per_source is None:
            ids, collections = _shown_chunks.route(ids, homes, "knowledge")
            homes = {}  # routed: a missing id was looked up where it was shown, so there is nowhere else to point
        out = _store_get_many_impl(
            ids=ids, collections=collections, max_chars_per_doc=max_chars_per_doc, structured=structured,
            limit_per_source=limit_per_source,
            sensitivity=_sensitivity.read_sensitivity(),  # RDR-243 Phase 2 (nexus-rfvyy.7.8): once, on the tool's own thread
            mcp_posture=True,  # RDR-243 Phase 3: this tool prints to the session model
        )
        if unresolved or homes:
            if isinstance(out, dict):
                if notes := _shown_chunks.notes_for(unresolved, out.get("missing") or (), homes):
                    out["id_notes"] = notes  # additive: present only when a short id came back missing
            elif "Missing:" in out:
                # The text names missing ids on its last "Missing:" line (the first ten); a short id that
                # resolved on its own is not on it and gets no note.
                missing_line = out.rsplit("Missing:", 1)[1].split("\n", 1)[0]
                named = {t.strip().split(" ")[0] for t in missing_line.split(",")}
                out = "\n".join([out, *_shown_chunks.notes_for(unresolved, named, homes)])
        return out
    except SensitivityExcludeUnavailable as e:
        # RDR-243 review r1 F2: the impl lets a refused read propagate to its in-process callers; this MCP
        # boundary is where it becomes a tool error, and it says what was refused.
        _log.error("mcp_store_get_many_sensitivity_refused", error=str(e))
        if structured:
            return _fail({
                "contents": [], "missing": [], "sensitivity_refused": True,
                "error": f"store_get_many refused (SensitivityExcludeUnavailable): {e}",
            })
        return _mcp_tool_error("store_get_many", e)


def _store_get_many_impl(
    ids: str | list,
    collections: str | list = "knowledge",
    *,
    max_chars_per_doc: int = 4000,
    structured: bool = False,
    limit_per_source: int | list[int] | None = None,
    sensitivity: ReadSensitivity,
    mcp_posture: bool = False,
) -> str | dict:
    """The body of the ``store_get_many`` tool, with the read posture as an argument.

    ``mcp_posture`` (RDR-243 Phase 3, nexus-rfvyy.8.2) applies the MCP output posture (withhold or flag a row the
    engine marks sensitive). Only the tool sets it: an in-process caller that holds its own read posture reads the
    rows as before.

    RDR-243 Phase 2 (nexus-rfvyy.7.9). The tool reads :func:`nexus.sensitivity.read_sensitivity` once on its
    own thread and calls this; an in-process caller that already holds the posture (the plan runner's
    hydration, ``nx_tidy``'s prefetch) calls it directly, so it never goes through the tool function and the
    model-facing schema never grows a ``sensitivity`` parameter. ``sensitivity`` has no default.

    A refused ``exclude`` read (:class:`~nexus.db.http_vector_client.SensitivityExcludeUnavailable`) PROPAGATES
    (RDR-243 review r1 F2). Turning it into ``{"contents": [], "error": ...}`` made the plan runner treat a read it
    was refused as zero evidence and answer "no evidence". The ``store_get_many`` tool is the boundary that renders it."""
    from nexus.db.http_vector_client import SensitivityExcludeUnavailable  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

    try:
        # Detect parallel-stream form: ids is a non-empty list of lists.
        parallel_form = (
            isinstance(ids, list)
            and len(ids) > 0
            and all(isinstance(stream, list) for stream in ids)
        )

        # Validate limit_per_source shape early.
        if isinstance(limit_per_source, int) and not isinstance(limit_per_source, bool):
            if limit_per_source < 0:
                raise ValueError(
                    f"limit_per_source must be non-negative, got {limit_per_source}"
                )
        elif isinstance(limit_per_source, list):
            if not parallel_form:
                raise ValueError(
                    "limit_per_source as list[int] requires parallel-stream "
                    "ids (list[list[str]]); got single-stream ids"
                )
            if len(limit_per_source) != len(ids):
                raise ValueError(
                    f"limit_per_source list length {len(limit_per_source)} "
                    f"must equal ids stream count {len(ids)}"
                )
            if any(
                (not isinstance(n, int)) or isinstance(n, bool) or n < 0
                for n in limit_per_source
            ):
                raise ValueError(
                    "limit_per_source list entries must be non-negative ints"
                )
        elif limit_per_source is not None:
            raise ValueError(
                "limit_per_source must be int, list[int], or None; "
                f"got {type(limit_per_source).__name__}"
            )

        id_list: list[str]
        coll_list: list[str]

        if parallel_form:
            # Build typed streams.
            streams: list[list[str]] = [
                [str(x) for x in stream if x] for stream in ids
            ]

            # Truncate per limit_per_source.
            if isinstance(limit_per_source, int):
                streams = [s[:limit_per_source] for s in streams]
            elif isinstance(limit_per_source, list):
                streams = [s[:limit_per_source[i]] for i, s in enumerate(streams)]

            # Parse collections input.
            if isinstance(collections, list):
                coll_input = [str(c) for c in collections if c]
            else:
                coll_input = [
                    s.strip()
                    for s in str(collections or "knowledge").split(",")
                    if s.strip()
                ]
            if not coll_input:
                coll_input = ["knowledge"]

            if len(coll_input) == len(streams):
                # Per-stream collection routing: flatten ids and build
                # a parallel coll_list aligned 1:1 with id_list. The
                # downstream loop then takes the existing 1:1 branch.
                id_list = []
                coll_list = []
                for i, s in enumerate(streams):
                    id_list.extend(s)
                    coll_list.extend([coll_input[i]] * len(s))
            else:
                # Broadcast: every id may try every collection in coll_input.
                id_list = [doc_id for stream in streams for doc_id in stream]
                coll_list = coll_input

        else:
            if isinstance(ids, list):
                id_list = [str(i) for i in ids if i]
            else:
                id_list = [s.strip() for s in str(ids or "").split(",") if s.strip()]

            if isinstance(limit_per_source, int):
                id_list = id_list[:limit_per_source]

            if isinstance(collections, list):
                coll_list = [str(c) for c in collections if c]
            else:
                coll_list = [
                    s.strip()
                    for s in str(collections or "knowledge").split(",")
                    if s.strip()
                ]
            if not coll_list:
                coll_list = ["knowledge"]

        t3 = _get_t3()
        contents: list[str] = []
        missing: list[str] = []

        # nexus fan-out fix: batch the per-collection lookups instead of one
        # HTTP round trip per (id, candidate-collection) pair — the prior
        # loop called ``t3.get_by_id`` (single-id POST to
        # ``/v1/vectors/store-get``) once per id per candidate collection,
        # even though that route accepts batches (MAX_BATCH_IDS=1000,
        # nexus-hdx2u) and ``_ServiceCollectionStub.get(ids=...)`` already
        # pages a batch internally at ``QUOTAS.MAX_RECORDS_PER_WRITE``
        # (300 — the smaller of the two ceilings). This is on the
        # ``nx_answer`` hot path (``plans/runner.py``'s auto-hydration runs
        # it on every operator step that carries ids).
        #
        # Semantics preserved exactly:
        #   * per-id routing (``len(coll_list) == len(id_list)``): each id
        #     is looked up in exactly its assigned collection — batched by
        #     grouping ids per collection.
        #   * broadcast routing (the else branch): each id is tried against
        #     every candidate collection in order, first match wins — batched
        #     by resolving the STILL-UNRESOLVED ids per candidate collection,
        #     one batch call per collection instead of one call per
        #     (id, collection) pair.
        #   * a per-collection batch call failing outright (network error,
        #     unknown collection, ...) NEVER crashes the caller — but is
        #     NOT the same blast radius as the old per-id
        #     ``except Exception: entry = None``. Pre-fix, one failure cost
        #     one id. Here a single failed request could otherwise blank up
        #     to 300 ids as "missing" in one shot (a whole
        #     ``QUOTAS.MAX_RECORDS_PER_WRITE`` page), indistinguishable from
        #     genuine absence. ``_batched_get_by_ids`` closes that gap: it
        #     logs the failure loud (collection + id count) and falls back
        #     to a per-id retry, restoring the old one-id blast radius for
        #     the failure path specifically — see that function's docstring
        #     for the full rationale (nexus/store-get-many-code-review-
        #     2026-08-21 [23303] Item 1).
        #   * result order and per-doc truncation are unchanged.
        per_id_routing = len(coll_list) == len(id_list)
        entries: list[dict | None] = [None] * len(id_list)
        # nexus-onn7s: the collection each entry was found in, for the
        # source note; aligned with ``entries``.
        entry_collections: list[str] = [""] * len(id_list)

        # nexus-mgqs8: every candidate resolves to a LIST of collections
        # (_read_scope); a bare "knowledge" is the whole knowledge scope.
        # Per-id routing gives each id its own candidate's list; broadcast
        # gives every id the candidates' lists concatenated in order. The
        # routing decision above is still made on the caller's list, never
        # the expanded one. Lookup runs in rounds: round r tries the r-th
        # collection of each still-unresolved id's list, batched per
        # collection, so a one-collection list is the single lookup it
        # always was and broadcast keeps its first-match-wins order.
        scope_cache: dict[str, list[str]] = {}

        def _scope(cand: str) -> list[str]:
            if cand not in scope_cache:
                scope_cache[cand] = _read_scope(t3, cand)
            return scope_cache[cand]

        if per_id_routing:
            candidates = [_scope(cand) for cand in coll_list]
        else:
            shared = _unique_preserve_order(c for cand in coll_list for c in _scope(cand))
            candidates = [shared] * len(id_list)
        remaining_idxs = list(range(len(id_list)))
        depth = 0
        while remaining_idxs:
            idxs_by_collection: dict[str, list[int]] = {}
            for idx in remaining_idxs:
                if depth < len(candidates[idx]):
                    idxs_by_collection.setdefault(candidates[idx][depth], []).append(idx)
            if not idxs_by_collection:
                break
            for col_name, idxs in idxs_by_collection.items():
                batch_ids = _unique_preserve_order(id_list[idx] for idx in idxs)
                id_to_entry = _batched_get_by_ids(t3, col_name, batch_ids, sensitivity=sensitivity)
                for idx in idxs:
                    found = id_to_entry.get(id_list[idx])
                    if found is not None:
                        entries[idx] = found
                        entry_collections[idx] = col_name
            remaining_idxs = [idx for idx in remaining_idxs if entries[idx] is None]
            depth += 1

        # nexus-4jj40 (RDR-200 Phase 1c evidence hygiene, Sam's decision
        # 3): ``section_types`` rides along on the SAME per-id/broadcast
        # fetch that already resolves ``contents`` -- ``entry`` already
        # carries the chunk's full T3 metadata (``_batched_get_by_ids``
        # merges it in), so this is zero extra round trips. Aligned 1:1
        # with ``contents``/``missing``; "" for a missing id or a chunk
        # whose metadata carries no ``section_type`` at all. Populated
        # unconditionally (not gated on `structured`) so callers cannot
        # observe stale data by mixing modes.
        section_types: list[str] = []
        posture = _OutputPosture.for_facts(
            [_row_facts(e) if e is not None else (False, (), "") for e in entries],
        ) if mcp_posture else _OutputPosture.of([None] * len(entries))
        for idx, (doc_id, entry) in enumerate(zip(id_list, entries)):
            if entry is None:
                missing.append(doc_id)
                contents.append("")
                section_types.append("")
                continue
            if posture.withheld(idx):
                # RDR-243 Phase 3: one line stands for the row; nothing of its text, title or owners is printed.
                contents.append(posture.stub(idx))
                section_types.append("")
                continue

            body = str(entry.get("content") or "")
            if max_chars_per_doc > 0 and len(body) > max_chars_per_doc:
                # nexus-lugwx: say so AT the cut. A bare ellipsis reads as a
                # broken document to every tool-free consumer downstream
                # (nx_tidy, the plan runner's operators); marking here means
                # no caller has to re-detect the cut (nexus-2xjge doctrine).
                body = (
                    body[:max_chars_per_doc] + "…"
                    + display_truncation_marker(max_chars_per_doc)
                )
            contents.append(body)
            section_types.append(str(entry.get("section_type") or ""))

        if structured:
            # nexus-tko2w: the stored value above is the chunk row's, the last writer's; the
            # label is read from the owning documents' manifest rows (only the structured
            # result carries it, so only that mode pays the lookup).
            found_flags = [entry is not None and not posture.withheld(i) for i, entry in enumerate(entries)]
            notes_on, section_on = _SOURCE_NOTES_ON.get(), _OWNER_SECTION_TYPES_ON.get()
            lookups = _OWNER_LOOKUPS.get()
            # nexus-sx1t0: with both owner reads switched off and no caller capturing the rows, the
            # call makes no owner lookup at all.
            owner_rows = (
                _owner_rows_by_chash(id_list, found_flags)
                if notes_on or section_on or lookups is not None else None
            )
            if lookups is not None:
                lookups.asked, lookups.owner_rows = True, owner_rows
            if section_on:
                section_types, section_type_basis = resolve_owner_section_types_with_basis(
                    id_list, found_flags, entry_collections, section_types, owner_rows=owner_rows,
                )
            else:
                section_type_basis = [SECTION_BASIS_STORED if ok else SECTION_BASIS_MISSING for ok in found_flags]
            # nexus-onn7s: ``source_notes`` rides the same fetch, same alignment, same "" for
            # a missing id -- one line per chunk naming its document, collection and dates,
            # which the plan runner prefixes onto the hydrated content an operator prompt sees.
            # nexus-6pfgb.11: the document and its dates are the OWNING documents' (the same
            # rows as the section types), not the chunk row's, which is the last writer's.
            source_notes = (
                resolve_owner_source_notes(
                    id_list, found_flags, entry_collections, owner_rows=owner_rows,
                )
                if notes_on else [""] * len(id_list)
            )
            return {
                "contents": contents, "missing": missing,
                "section_types": section_types,
                "source_notes": source_notes,
                # nexus-sx1t0: how each section type was decided (SECTION_BASIS_*). An additive key:
                # ``section_types`` keeps its meaning, and "" there is an unstamped chunk when the basis
                # is "stored" and owners that disagree when it is "ambiguous".
                "section_type_basis": section_type_basis,
                **posture.structured_keys(),
            }

        # nexus-z4j8d: the human-readable mode of a HYDRATION tool must
        # render the hydrated content, not just a count -- pre-fix this
        # branch returned only "Hydrated N/N docs", making
        # structured=True effectively mandatory to see any text. `entries`
        # (still in scope, index-aligned with id_list/contents) is the
        # reliable found/missing signal -- checking it directly instead of
        # reconstructing a set from `missing` avoids misattribution if
        # id_list carries a duplicate id.
        lines = [f"Hydrated {len(contents) - len(missing)}/{len(id_list)} docs"]
        if posture.shown_sensitive:
            lines.append(_sensitive_reader_clause())
        blocks = [
            posture.stub(idx) if posture.withheld(idx)
            else f"[{doc_id}]{' ' + _SENSITIVE_BADGE if posture.flagged(idx) else ''}\n{body}"
            for idx, (doc_id, entry, body) in enumerate(zip(id_list, entries, contents))
            if entry is not None
        ]
        if blocks:
            lines.append("")
            lines.append("\n\n".join(blocks))
        if _withheld_many := posture.note_line():
            lines.append(_withheld_many)
        if missing:
            missing_line = f"Missing: {', '.join(missing[:10])}"
            if len(missing) > 10:
                # nexus-2xjge doctrine: never a silent drop -- name the
                # count of ids elided past the first 10.
                missing_line += f" (+{len(missing) - 10} more)"
            lines.append(missing_line)
        # nexus-z4j8d review finding 1 (CRITICAL): this branch can now
        # return real document bodies (max_chars_per_doc has no upper
        # bound, limit_per_source defaults to no cap) -- cap it like every
        # other text-returning tool in this file instead of relying on the
        # MCP host's silent truncation.
        return _cap_text_result("\n".join(lines), "store_get_many")
    except SensitivityExcludeUnavailable:
        raise
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        if structured:
            # Structured callers (plan-runner hydration) get a dict, not a string —
            # but the failure must still be logged server-side (nexus-yttqr): a silent
            # swallow here is exactly the diagnostic hole this bead closes.
            _log.error("mcp_store_get_many_failed", error=str(e), exc_info=True)
            return _fail({"contents": [], "missing": [], "error": f"store_get_many failed: {e}"})
        return _mcp_tool_error("store_get_many", e)


@mcp.tool(
    title="List Collection Documents",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def store_list(
    collection: Annotated[str, Field(
        description=(
            "Collection name or subject prefix. \"knowledge\" (default) lists "
            "the knowledge subjects (every live knowledge__* collection, as in "
            "search/query) with their entry counts; name one to list its entries."
        ),
    )] = "knowledge",
    limit: Annotated[int, Field(description="Page size.")] = 20,
    offset: Annotated[int, Field(description="Entries to skip, for pagination.")] = 0,
    docs: Annotated[bool, Field(
        description=(
            "Show unique documents instead of individual chunks, deduplicated "
            "by content_hash with title/chunk count/page count/extraction "
            "method. Ignores offset/limit — scans the full collection."
        ),
    )] = False,
) -> str:
    """List entries in one T3 collection, paged by chunk or deduplicated by document.

    Use `store_get`/`store_get_many` afterward to read a listed entry's full
    content. Use `search`/`query` instead when you want ranked, relevant
    entries rather than every entry in a known collection.

    Returns a paged, human-readable listing; advance with `offset`.

    Constraints:
    - `collection="knowledge"` (default) lists the knowledge subject
      collections and their entry counts, the scope `search` uses; name one
      to page its entries.
    - `docs=True` scans the whole collection and ignores `limit`/`offset`.
    """
    try:
        t3 = _get_t3()
        # nexus-mgqs8: the bare name spans every knowledge collection, so it
        # lists the subjects rather than paging one collection's entries.
        scope = _read_scope(t3, collection)
        # Only the bare name lists subjects. A named collection pages its own entries
        # even when it has live siblings (nexus-50uw6): the picked name leads the scope,
        # and the siblings are named below the header, so naming any one of them pages it.
        if len(scope) > 1 and collection.strip() == "knowledge":
            # The sizes are printed, so keep the 60 s freshness they always had; only the
            # fan-out floor tolerates the 15 minute counts window.
            counts = _get_collection_counts(max_age=_PRINTED_COUNTS_MAX_AGE)
            lines = [
                f"{len(scope)} knowledge collections "
                "(pass one as collection= to list its entries):"
            ]
            lines.extend(f"  {name}  {counts.get(name, '?')} entries" for name in scope)
            return _cap_text_result("\n".join(lines), "store_list")
        col_name = scope[0]
        try:
            info = t3.collection_info(col_name)
            total = info["count"]
        except KeyError:
            return f"Collection not found: {col_name}"
        # Named for the siblings the read scope holds (nexus-50uw6), also on an empty
        # page and in the docs view: an empty pick is the case they matter most (nexus-9ts7n).
        also = (
            f"  also in this corpus: {', '.join(scope[1:])} (pass one as collection= to page it)"
            if len(scope) > 1 else ""
        )
        if total == 0:
            return f"No entries in {col_name}." + (f"\n{also}" if also else "")

        if docs:
            listed = _store_list_docs(t3, col_name, total)
            if not also:
                return listed
            head, _, rest = listed.partition("\n")
            return f"{head}\n{also}" + (f"\n{rest}" if rest else "")

        page = t3.list_store(col_name, limit=limit, offset=offset)
        if not page:
            # total is the STORED count (every physical row); the page is live
            # rows. After deletes, or for a collection of unowned chunks (RDR-192
            # live(c)), the two differ, so an empty page is not an offset error.
            return (
                f"No entries at offset {offset} ({total} stored; none are live "
                f"at this offset)."
            )
        # nexus-wbfpw.35: `total` is the collection's STORED chunk count while the
        # rows listed are live ones; name it rather than imply live (same wording
        # as `nx store list`, nexus-sis0m.3).
        lines: list[str] = [
            f"{col_name}  (showing {offset + 1}-{offset + len(page)}; {total} stored)"
        ]
        if also:
            lines.append(also)
        # nexus-6pfgb.13 (RDR-236 Phase 2): each chunk's title, tags, expiry and index date are its
        # OWNING note's own (``note_display``), from ONE owner lookup for the whole page; the row's are
        # the last writer's. The row speaks only for a chunk with no catalog value and at most one
        # owner: an unowned chunk, or an indexed file's tags until Phase 3's generated columns.
        from nexus.catalog import store_hook as _store_hook  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule)

        owner_map = _store_hook.live_owner_entries(col_name, [e.get("id", "") for e in page])
        # RDR-243 Phase 3 (nexus-rfvyy.1): a sensitive note's title is content. A chunk is sensitive when the row says
        # so or a live owner the catalog flags holds it (the read store_get does); a withheld chunk's line is the
        # stub in the same slot, and the page says how many.
        _page_facts: list[_HitFacts] = []
        for e in page:
            # An unreadable catalog (owner_map None) is "could not look", not "no owner": every row is withheld, as
            # the document view treats it (nexus-rfvyy.8 fix r1, review B1).
            _sens, _owners = _chunk_row_facts(
                e.get("sensitive"), None if owner_map is None else owner_map.get(e.get("id", ""), []),
            )
            _page_facts.append((_sens, _owners, str(e.get("id", ""))))
        posture = _OutputPosture.for_facts(_page_facts)
        for _idx, e in enumerate(page):
            if posture.withheld(_idx):
                lines.append(f"  {posture.stub(_idx)}")
                continue
            doc_id = e.get("id", "")  # RDR-180: full id — the list->get handle must round-trip
            shown = _store_hook.note_display(
                None if owner_map is None else owner_map.get(doc_id, []),
                row=e, row_title=e.get("title") or "", row_tags=e.get("tags") or "",
                row_ttl_days=e.get("ttl_days"), row_indexed_at=e.get("indexed_at") or "",
            )
            title = shown.title[:40]
            tag_str = f"  [{shown.tags}]" if shown.tags else ""
            badge = f"  {_SENSITIVE_BADGE}" if posture.flagged(_idx) else ""
            lines.append(f"  {doc_id}  {title:<40}  {shown.ttl:<24}  {shown.indexed}{tag_str}{badge}")
        if posture.shown_sensitive:
            lines.insert(1, _sensitive_reader_clause())
        if _withheld_line := posture.note_line():
            lines.append(_withheld_line)
        shown_end = offset + len(page)
        # A full page is the live signal that more rows may follow; the stored
        # total can exceed the live rows and point at an empty page. "Full" is
        # against the page the engine can actually serve: it clamps one
        # /v1/vectors/get page to MAX_QUERY_RESULTS, so limit=500 returns 300 and
        # comparing against 500 would call a full page the end.
        from nexus.db.limits import MAX_QUERY_RESULTS  # noqa: PLC0415 — deferred, matches this module's convention

        if len(page) >= min(limit, MAX_QUERY_RESULTS):
            lines.append(
                f"--- showing {offset + 1}-{shown_end} ({total} stored). next: offset={shown_end}"
            )
        else:
            lines.append(f"--- showing {offset + 1}-{shown_end} (end)")
        return _cap_text_result("\n".join(lines), "store_list")
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("store_list", e)


def _store_list_docs(t3, col_name: str, total: int) -> str:
    """Document-level view: group chunks by the catalog manifest.

    The grouping itself is
    :func:`nexus.catalog.store_hook.group_documents`, shared with
    ``commands/store.py``'s ``_list_documents`` — see there for why grouping
    by each chunk row's own ``content_hash`` was wrong, and for the two
    independent copies of that mistake this replaces.

    Per-doc chunk count is derived from the grouping — entries written by
    ``store_put`` don't set a ``chunk_count`` metadata field (only the PDF
    indexer does), so reading it from metadata produced ``?`` for everything.
    The page-count column is omitted entirely when no document carries it,
    rather than showing ``?p`` for non-PDF entries.

    Fail-open: when the catalog cannot be read, the per-chunk grouping is
    still printed, with a line saying the view is degraded.
    """
    from nexus.catalog.store_hook import group_documents  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule)

    docs, degraded = group_documents(t3, col_name, total)
    if not docs:
        return f"No documents in {col_name}."

    # page_count is not in ALLOWED_TOP_LEVEL — dropped by normalize() so
    # the read always returned empty; removed in nexus-59j0. nexus-1oguj
    # later promoted extraction_method to canonical, but this compact
    # list table wasn't extended to show it (store_get's single-document
    # display is; see there for the per-chunk value).
    lines = [f"{col_name}  ({len(docs)} documents, {total} chunks)"]
    if degraded:
        lines.append(
            f"  NOTE: grouped by chunk, not by manifest — {degraded}. "
            "A split note appears as one row per piece."
        )
    # RDR-243 Phase 3 (nexus-rfvyy.1): a sensitive document's title and handle are content; its row is the stub.
    # The listing is sorted by title, so a stub left in place would show where its title falls among the others;
    # the sensitive rows go last (a stable sort keeps the title order within each group).
    docs = sorted(docs, key=lambda d: d.sensitive)
    posture = _OutputPosture.of([doc.key if doc.sensitive else None for doc in docs])
    for i, doc in enumerate(docs, 1):
        if posture.withheld(i - 1):
            lines.append(f"  {i:3d}. {posture.stub(i - 1)}")
            continue
        # The full content-hash (RDR-180) is the doc_id that store_get
        # accepts. Surfaced whole so the list -> get flow round-trips; see
        # DocumentListing.handle.
        title = (doc.title or "untitled")[:50]
        # nexus-6pfgb.13: the document's own index date (the catalog column); a chunk-keyed row with no
        # catalog document shows its chunk row's.
        indexed = (doc.indexed_at or doc.entry.get("indexed_at") or "")[:10]
        badge = f"  {_SENSITIVE_BADGE}" if posture.flagged(i - 1) else ""
        lines.append(f"  {i:3d}. {doc.handle}  {title:<50}  {doc.chunks:>4} chunks  {indexed}{badge}")
    if posture.shown_sensitive:
        lines.insert(1, _sensitive_reader_clause())
    if _withheld_line := posture.note_line():
        lines.append(_withheld_line)
    return _cap_text_result("\n".join(lines), "store_list")


def _verify_t2_write_landed(
    *, project: str, title: str, content: str, row_id: object,
) -> tuple[str, str]:
    """Re-read a just-written T2 row and report whether it ACTUALLY landed.

    nexus-zra63 (nexus-piqm5 Layer 2). ``db.put`` returning a row id proves
    the call returned, not that a row exists: a store that silently no-ops
    hands back the same success shape as one that wrote. Layer 1
    (the SubagentStop transcript scan, since deleted) caught writes
    that REPORTED failure by reading the agent's transcript; it structurally
    could not see this case,
    because the transcript records the success string. So the only way to tell
    them apart is to read the value back.

    Modelled on :func:`nexus.catalog.store_hook` 's manifest verification
    (nexus-b6enc F2, "never trust a silent path"), which writes, re-reads, and
    treats an unavailable verifier as a hard stop rather than a pass.

    THREE-STATE, and the third state is the point. A read-back needs a live
    read path, so when the store is unreachable the check cannot run -- and a
    check that reports SUCCESS when persistence is unavailable is the same
    defect one level up, which nexus-piqm5 explicitly forbids. ``unreachable``
    is therefore neither ``verified`` nor a failure; the caller is told the
    write is unconfirmed in both directions.

    Returns ``(verdict, detail)`` with verdict one of ``verified`` /
    ``missing`` / ``mismatch`` / ``unreachable``.
    """
    try:
        with _t2_ctx() as db:
            landed, _candidates = db.resolve_title(project=project, title=title)
    except Exception as exc:  # noqa: BLE001 — verifier outage is a VERDICT, not a crash; see three-state note above
        return "unreachable", f"{type(exc).__name__}: {exc}"

    if landed is None:
        return "missing", (
            f"re-read of {project}/{title} found NO row, after a write that "
            f"reported success as id {row_id}"
        )
    got = landed.get("content")
    if got != content:
        return "mismatch", (
            f"re-read of {project}/{title} returned {len(got or '')} chars "
            f"but {len(content)} were written; a concurrent upsert of the same "
            f"(project, title) is one possible cause"
        )
    return "verified", ""


# HISTORY: `ttl` default REVERSED 2026-09-12 (nexus-473mx, Sam's ruling) —
# omitting `ttl` now means permanent, not 30 days. A live-store census that
# day found 1,183 of 2,269 TTL-bearing T2 rows carrying exactly 30 (expiry
# by omission, not decision); the whole tenant was swept to permanent to
# stop the loss. `ttl=0` is RETIRED (RDR-194 D5, nexus-tk070.p6a): the
# engine itself now rejects `ttl<=0` with a 400 for every caller, this tool
# included — no more MCP-only "0 means permanent" coercion. `agent`
# attribution is nexus-9clx (Phase 1B), letting `nx tier-status` slice
# writes by persisting agent. NOTE: conexus/skills and agent-template
# copies of this default (flagged nexus-cnzei's audit finding C2) are out
# of this bead's scope — this docstring is the corrected source of truth.
@mcp.tool(
    title="Store Memory Entry",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def memory_put(
    content: Annotated[str, Field(description="Text content to store.")],
    project: Annotated[str, Field(description="Project namespace (e.g. \"nexus\", \"nexus_active\").")],
    title: Annotated[str, Field(description="Entry title, unique within the project.")],
    tags: Annotated[str, Field(description="Comma-separated tags.")] = "",
    ttl: Annotated[int | None, Field(
        description=(
            "Time-to-live in days. None (default) is PERMANENT — omitting "
            "ttl no longer expires the entry. An integer expires the row in "
            "that many days, extended by reads (effective ttl grows with "
            "access count). 0 or negative is rejected with an error."
        ),
    )] = None,
    agent: Annotated[str, Field(
        description="Optional subagent/role attribution (e.g. \"developer\"). Falls back to NX_AGENT env, then null.",
    )] = "",
    session: Annotated[str, Field(
        description="Optional explicit session_id override. Falls back to the parent's session resolution chain.",
    )] = "",
    replaces: Annotated[str, Field(
        description=(
            "Exact title of an entry in the same project to quarantine in the same write "
            "(not deleted: `nx memory restore <id>` brings it back, id in the result). "
            "Its content is returned and a `replaces: <old title>` line is appended. "
            "Audit records (by tag or title) are refused. A later plain put to the old "
            "title overwrites the quarantined row. Empty means none."
        ),
    )] = "",
) -> str:
    """Store a T2 memory entry; upserts by (project, title).

    Use `store_put` instead for permanent T3 knowledge; use `scratch` for
    ephemeral T1 session notes.

    Returns "Stored: [<row_id>] <project>/<title> (ttl: ...)" once the
    write is verified readable, or an explicit error/unverified notice.

    Constraints:
    - Upserts on the exact (project, title) pair.
    - `ttl=None` (the default) is permanent; `ttl<=0` is rejected.
    - `memory_get` shows the stored ttl on its `TTL:` line.
    """
    # RDR-238: bound before the try so the error path below can tell whether a replace landed.
    replaced: ReplacePutResult | None = None
    try:
        if not content:
            return _fail("Error: content is required")
        # Translate empty strings to None so MemoryStore.put's
        # fall-back chain (NX_AGENT env, resolve_session_id) takes
        # over rather than persisting literal empty strings.
        agent_arg = agent if agent else None
        # Resolve session at the MCP layer so NX_SESSION_ID env wins
        # over MemoryStore's fall-back. Subagents carry NX_SESSION_ID set
        # by claude_dispatch (RDR-094). When it is unset the store resolves
        # the session through ``resolve_session_id``: CLAUDE_CODE_
        # SESSION_ID, then the process's own identity token file. An MCP
        # server Claude Code did not start has neither (nexus-xs7fp), so
        # such a server's write carries no session (nexus-d8yul).
        if session:
            session_arg: str | None = session
        else:
            import os as _os  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site
            session_arg = _os.environ.get("NX_SESSION_ID", "").strip() or None
        # RDR-238 K1: the store appends the lineage line, so the row that lands is
        # not ``content``. ``landed_content`` is what was actually sent, and is what
        # the read-back below compares against.
        landed_content = content
        with _t2_ctx() as db:
            if replaces:
                replaced = db.put_replacing(
                    project=project,
                    title=title,
                    content=content,
                    replaces=replaces,
                    tags=tags,
                    ttl=ttl,
                    agent=agent_arg,
                    session=session_arg,
                )
                row_id = replaced.id
                landed_content = replaced.sent_content
            else:
                row_id = db.put(
                    project=project,
                    title=title,
                    content=content,
                    tags=tags,
                    # nexus-tk070.p6a: no coercion — ttl flows verbatim. A ttl<=0
                    # is rejected by the engine's own boundary validation
                    # (MemoryHandler.requirePositiveOrNullTtl -> 400), surfaced to
                    # the caller via _mcp_tool_error below, never swallowed here.
                    ttl=ttl,
                    agent=agent_arg,
                    session=session_arg,
                )
        _record_tier_write(
            tool="memory_put", tier="T2",
            agent=agent_arg, project=project, target_title=title,
        )
        # nexus-zra63 (piqm5 Layer 2): verify the row is READABLE before
        # claiming it was stored. See _verify_t2_write_landed for why a
        # returned row id is not evidence and why "unreachable" is its own
        # verdict rather than a pass.
        verdict, detail = _verify_t2_write_landed(
            project=project, title=title, content=landed_content, row_id=row_id,
        )
        if verdict == "unreachable":
            return (
                f"Stored (UNVERIFIED): [{row_id}] {project}/{title}\n"
                f"The write reported success but could NOT be read back: the "
                f"verification path is unavailable ({detail}). This is neither "
                f"a confirmed success nor a confirmed failure — re-read before "
                f"relying on this entry."
                + _replaced_note(project, replaced)
            )
        if verdict != "verified":
            # Raised, not returned, so it funnels through _mcp_tool_error and
            # carries the shared "Error: " prefix — which is also what Layer 1's
            # transcript scan keys on, so a silent no-op becomes visible to BOTH
            # layers instead of only this caller.
            raise RuntimeError(
                f"memory_put reported success but the row did not land "
                f"({verdict}): {detail}"
            )
        return (
            f"Stored: [{row_id}] {project}/{title} (ttl: {_render_ttl(ttl)})"
            + _replaced_note(project, replaced)
        )
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        # Once put_replacing returned, the target is quarantined. Whatever fails after that (a verify
        # verdict, the tier-write record) must still tell the writer which row it quarantined and how
        # to restore it. A failure inside put_replacing leaves `replaced` None.
        return _mcp_tool_error("memory_put", e) + _replaced_note(project, replaced)


def _quarantined_hint(db: T2Database, project: str, title: str) -> str:
    """When no live row has *title*, say so if a quarantined row has that exact title.

    A replace or an expiry hides a row from every read, so a later reader holding its
    old title sees a plain not-found. The hint names the id and the restore command.
    Read only, and best effort: a failed lookup leaves the plain not-found.
    """
    from nexus.db.t2.http_memory_store import quarantined_row_hint  # noqa: PLC0415 — deferred: keeps the MCP server's import cost off the startup path
    try:
        row = db.memory.find_quarantined(project=project, title=title)
    except Exception:  # noqa: BLE001 — a hint must not turn a not-found into an error; logged
        _log.debug("memory_get_quarantine_hint_failed", project=project, title=title, exc_info=True)
        return ""
    return "\n" + quarantined_row_hint(row) if row is not None else ""


def _replaced_note(project: str, replaced: ReplacePutResult | None) -> str:
    """Which row a replace quarantined, how to restore it, and what it held (RDR-238)."""
    if replaced is None:
        return ""
    return (
        f"\nReplaced (quarantined, not deleted): {project}/{replaced.replaced_title} [{replaced.replaced_id}]"
        f"\nRestore it: nx memory restore {replaced.replaced_id}"
        f"\nIts content:\n{replaced.replaced_content}"
    )


def _render_ttl(ttl: object) -> str:
    """``permanent`` for a NULL ttl, else ``<n> days`` (nexus-sv152)."""
    if ttl is None or ttl == "":
        return "permanent"
    try:
        return f"{int(ttl)} days"
    except (TypeError, ValueError):
        return str(ttl)


@mcp.tool(
    title="Retrieve Memory Entry",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def memory_get(
    project: Annotated[str, Field(description="Project namespace.")],
    title: Annotated[str, Field(
        description="Entry title, exact or unique prefix. Leave empty to list all entries (titles only).",
    )] = "",
) -> str:
    """Retrieve one T2 memory entry, or list a project's entry titles.

    Use `memory_search` instead when you don't already know the title. Title
    resolution is exact-then-prefix: an unmatched exact title falls back to
    a unique prefix match; an ambiguous prefix returns the candidate list
    instead of guessing.

    With `title` empty, returns titles only for the project — call again
    with a specific title to get content.
    """
    try:
        with _t2_ctx() as db:
            if title:
                entry, candidates = db.resolve_title(
                    project=project, title=title, chosen=True,
                )
                if entry is not None:
                    return (
                        f"[{entry['id']}] {entry['project']}/{entry['title']}\n"
                        f"Tags: {entry.get('tags', '')}\n"
                        f"Updated: {entry.get('timestamp', '')}\n"
                        # nexus-sv152: the stored ttl is otherwise invisible to
                        # every read surface, and memory_put's default is 30 days.
                        f"TTL: {_render_ttl(entry.get('ttl'))}\n\n"
                        f"{entry['content']}"
                    )
                if candidates:
                    lines = [
                        f"Ambiguous title prefix: {len(candidates)} entries "
                        f"match {title!r} in project {project!r}",
                    ]
                    for c in candidates:
                        lines.append(f"  [{c['id']}] {c['title']}")
                    lines.append(
                        "Re-call with the full title or a longer prefix.",
                    )
                    return "\n".join(lines)
                return f"Not found: {project}/{title}" + _quarantined_hint(db, project, title)
            else:
                entries = db.list_entries(project=project)
                if not entries:
                    return f"No entries for project {project!r}."
                lines: list[str] = [f"{project}  ({len(entries)} entries — titles only, call with title to get content)"]
                for e in entries:
                    lines.append(f"  [{e['id']}] {e['title']}  ({e.get('timestamp', '')[:10]})")
                return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("memory_get", e)


@mcp.tool(
    title="Delete Memory Entry",
    annotations={"readOnlyHint": False, "destructiveHint": True},
    structured_output=False,
)
def memory_delete(
    project: Annotated[str, Field(description="Project namespace.")],
    title: Annotated[str, Field(description="Exact entry title to delete.")],
) -> str:
    """Permanently delete one T2 memory entry by exact (project, title).

    Returns "Deleted: <project>/<title>", or "Not found: ..." if no entry
    matched. There is no undo — re-store with `memory_put` to recreate.
    """
    try:
        if not project or not title:
            return _fail("Error: project and title are required")
        with _t2_ctx() as db:
            deleted = db.delete(project=project, title=title)
        if deleted:
            return f"Deleted: {project}/{title}"
        return f"Not found: {project}/{title}"
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("memory_delete", e)


@mcp.tool(
    title="Search Memory Entries",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def memory_search(
    query: Annotated[str, Field(
        description=(
            "Plain-text search query, matched against title, content, and "
            "tags. Not a query grammar — no operators. A query made entirely "
            "of English stopwords (e.g. \"and\") can only match through titles "
            "and tags, which keep stopwords; when nothing matches that way it "
            "is reported as an error, not a silent empty result."
        ),
    )],
    project: Annotated[str, Field(description="Optional project filter; \"\" searches every project.")] = "",
    limit: Annotated[int, Field(description="Page size.")] = 20,
    offset: Annotated[int, Field(description="Results to skip, for pagination.")] = 0,
) -> str:
    """Full-text search across T2 memory entries.

    Use `memory_get` instead once you know the exact or prefix title. Use
    `scratch` search for T1 session-local notes, or `search`/`query` for
    permanent T3 knowledge.

    Returns a paged, human-readable list of matching entries with a
    200-char content snippet each; advance with `offset`.
    """
    if limit < 1:
        return _fail(f"Error: limit must be 1 or more, got {limit}.")
    if offset < 0:
        return _fail(f"Error: offset must be 0 or more, got {offset}.")
    try:
        with _t2_ctx() as db:
            page, total = db.search_page(query, project=project or None, limit=limit, offset=offset)
        if not total:
            return "No results."
        if not page:
            return f"No results at offset {offset} (total {total})."
        lines: list[str] = []
        for r in page:
            snippet = r["content"][:200].replace("\n", " ")
            lines.append(f"[{r['id']}] {r['project']}/{r['title']}\n  {snippet}")
        shown_end = offset + len(page)
        if shown_end < total:
            lines.append(f"\n--- showing {offset + 1}-{shown_end} of {total}. next: offset={shown_end}")
        else:
            lines.append(f"\n--- showing {offset + 1}-{shown_end} of {total} (end)")
        return _cap_text_result("\n\n".join(lines), "memory_search")
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("memory_search", e)


@mcp.tool(
    title="Consolidate Memory Entries",
    annotations={"readOnlyHint": False, "destructiveHint": True},
    structured_output=False,
)
def memory_consolidate(
    action: Annotated[str, Field(description="One of \"find-overlaps\", \"merge\", \"flag-stale\".")],
    project: Annotated[str, Field(description="T2 project namespace to operate on.")],
    min_similarity: Annotated[float, Field(description="Jaccard similarity threshold for find-overlaps.")] = 0.7,
    idle_days: Annotated[int, Field(description="Staleness threshold, in days, for flag-stale.")] = 30,
    keep_id: Annotated[int, Field(description="Entry id to keep when merging.")] = 0,
    delete_ids: Annotated[str, Field(description="Comma-separated entry ids to delete during merge.")] = "",
    merged_content: Annotated[str, Field(description="Replacement content for the kept entry during merge.")] = "",
    limit: Annotated[int, Field(description="Max pairs returned for find-overlaps.")] = 50,
    dry_run: Annotated[bool, Field(description="For merge, preview without writing to T2.")] = False,
    confirm_destructive: Annotated[bool, Field(
        description="Required when a merge would delete more than one entry.",
    )] = False,
) -> str:
    """Find, merge, or flag T2 memory entries within one project.

    Use `find-overlaps` to locate near-duplicate entries by Jaccard
    similarity, `merge` to keep one entry and delete the rest, or
    `flag-stale` to list entries idle past `idle_days`.

    Returns a human-readable summary of the pairs found, the merge outcome,
    or the stale-entry list.

    Constraints:
    - `merge` deleting more than one entry requires `confirm_destructive=True`.
    - `merge` with `dry_run=True` previews the outcome without writing.
    """
    try:
        if action == "find-overlaps":
            if not project:
                return _fail("Error: project is required for find-overlaps")
            with _t2_ctx() as db:
                pairs = db.find_overlapping_memories(
                    project=project,
                    min_similarity=min_similarity,
                    limit=limit,
                )
            if not pairs:
                return f"No overlapping memories in {project!r} (min_similarity={min_similarity})"
            lines = [f"Found {len(pairs)} overlapping pair(s) in {project!r}:"]
            for a, b in pairs:
                lines.append(f"  [{a['id']}] {a['title']}  ↔  [{b['id']}] {b['title']}")
            return "\n".join(lines)

        elif action == "merge":
            if keep_id <= 0 or not delete_ids or not merged_content:
                return _fail("Error: merge requires keep_id>0, delete_ids, and merged_content")
            try:
                del_ids = [int(x.strip()) for x in delete_ids.split(",") if x.strip()]
            except ValueError:
                return _fail("Error: delete_ids must be comma-separated integers")
            if not del_ids:
                return _fail("Error: delete_ids must contain at least one integer ID")
            if keep_id in del_ids:
                return _fail(f"Error: keep_id ({keep_id}) must not appear in delete_ids")
            # Safety gate: merges deleting more than one entry require
            # explicit confirmation. Dry-run returns a preview without
            # modifying T2 (matches catalog_link_bulk's pattern).
            if dry_run:
                with _t2_ctx() as db:
                    keep_entry = db.get(id=keep_id)
                if keep_entry is None:
                    return _fail(f"Error: keep_id {keep_id} not found")
                preview = (
                    f"[DRY RUN] Would merge:\n"
                    f"  keep: [{keep_id}] {keep_entry['title']}\n"
                    f"  delete: {del_ids}\n"
                    f"  new content: {merged_content[:200]}"
                )
                return preview
            if len(del_ids) > 1 and not confirm_destructive:
                return (
                    _fail(f"Error: would delete {len(del_ids)} entries — set "
                    f"confirm_destructive=True to proceed, or dry_run=True to preview")
                )
            with _t2_ctx() as db:
                db.merge_memories(
                    keep_id=keep_id,
                    delete_ids=del_ids,
                    merged_content=merged_content,
                )
            return f"Merged: kept [{keep_id}], deleted {del_ids}"

        elif action == "flag-stale":
            if not project:
                return _fail("Error: project is required for flag-stale")
            with _t2_ctx() as db:
                stale = db.flag_stale_memories(project=project, idle_days=idle_days)
            if not stale:
                return f"No stale entries in {project!r} (idle > {idle_days} days)"
            lines = [f"Stale entries in {project!r} (idle > {idle_days} days):"]
            for e in stale:
                last = e.get("last_accessed") or e.get("timestamp", "")
                lines.append(f"  [{e['id']}] {e['title']}  last: {last[:10]}")
            return "\n".join(lines)

        else:
            return _fail(f"Error: unknown action {action!r}. Use: find-overlaps, merge, flag-stale")
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("memory_consolidate", e)


@mcp.tool(
    title="Session Scratch Pad",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def scratch(
    action: Annotated[str, Field(description="One of \"put\", \"search\", \"list\", \"get\", \"delete\".")],
    content: Annotated[str, Field(description="Content to store (for \"put\").")] = "",
    query: Annotated[str, Field(description="Search query (for \"search\"): an entry holding any of its words matches, the ones holding more come first.")] = "",
    tags: Annotated[str, Field(description="Comma-separated tags: stored with \"put\"; for \"search\", keep only entries carrying every one (query may then be empty).")] = "",
    entry_id: Annotated[str, Field(description="Entry id or unique prefix (for \"get\", \"delete\"); \"get\" takes several, comma-separated, and returns them all.")] = "",
    limit: Annotated[int, Field(description="Max results for \"search\"/\"list\".")] = 10,
    agent: Annotated[str, Field(
        description="Optional subagent/role attribution for \"put\" (e.g. \"developer\"). Falls back to NX_AGENT env.",
    )] = "",
    persist: Annotated[bool, Field(
        description="For \"put\": flag the entry so it is copied to T2 at session end or session handoff.",
    )] = False,
    scope: Annotated[str, Field(
        description=(
            "\"session\" (default): this session's scratch. \"identity\": the scratch of this session's identity, "
            "which survives /clear and restart; a delegated child reads its parent's and cannot write it."
        ),
    )] = "session",
) -> str:
    """T1 session scratch pad: ephemeral notes, kept for this session by default (`scope="identity"` keeps them across /clear and restart).

    Use `memory_put`/`memory_search` instead for anything that must survive
    past this session; use `store_put` for permanent T3 knowledge. Use
    `scratch_manage` to flag an entry for persistence or promote it to T2.
    Put with `persist=true` to flag the entry as it is written: a flagged
    entry is copied to T2 (project `scratch_sessions`) when the session ends
    or moves to a new session id (`/clear`, `/resume`, `/branch`).

    For "search"/"list", returns a human-readable list capped at `limit`
    with a footer when more entries exist; other actions return a single
    status or content line.
    """
    opened = None
    try:
        if scope == "identity":
            if persist:
                return _fail("Error: persist flags an entry for the session-end flush, which never runs for identity "
                             "scratch; use scratch_manage(action=\"promote\", scope=\"identity\") to copy an entry to T2")
            from nexus.identity.scratch_scope import identity_scratch  # noqa: PLC0415 — deferred: identity scope only

            # No session store: the identity scope needs no T1 session, so this works when the session's lease does not
            # resolve (nexus-hczdo).
            t1 = opened = identity_scratch()
            prefix = "[identity] "
        elif scope != "session":
            return _fail(f"Error: unknown scope {scope!r}. Use: session, identity")
        else:
            t1, isolated = _get_t1()
            prefix = "[T1 isolated] " if isolated else ""

        if action == "put":
            if not content:
                return _fail("Error: content is required for put")
            agent_arg = agent if agent else ""  # T1.put falls back to NX_AGENT env
            doc_id = t1.put(content=content, tags=tags, agent=agent_arg, persist=persist)
            _record_tier_write(
                tool="scratch_put", tier="T1",
                agent=agent_arg or None,
                target_title=tags or doc_id,
            )
            return f"{prefix}Stored: {doc_id}"

        elif action == "search":
            if not query and not tags:
                return _fail("Error: query is required for search (or tags)")
            results = t1.search(query, n_results=limit, **({"tags": tags} if tags else {}))
            if not results:
                return f"{prefix}No results."
            lines: list[str] = []
            for r in results:
                snippet = r["content"][:200].replace("\n", " ")
                lines.append(f"{prefix}[{r['id'][:8]}] {snippet}")
            if len(results) >= limit:
                lines.append(f"\n--- showing {len(results)} results (limit={limit}). Increase limit to see more.")
            return _cap_text_result("\n".join(lines), "scratch")

        elif action == "list":
            entries = t1.list_entries()
            if not entries:
                return f"{prefix}No scratch entries."
            total = len(entries)
            entries = entries[:limit]
            lines = []
            for e in entries:
                snippet = e["content"][:80].replace("\n", " ")
                tags_str = f"  [{e.get('tags', '')}]" if e.get("tags") else ""
                lines.append(f"{prefix}[{e['id'][:8]}] {snippet}{tags_str}")
            if total > limit:
                lines.append(f"\n--- showing {limit} of {total} entries. Increase limit to see all.")
            return _cap_text_result("\n".join(lines), "scratch")

        elif action == "get":
            if not entry_id:
                return _fail("Error: entry_id is required for get")
            wanted_ids = [i.strip() for i in entry_id.split(",") if i.strip()]
            if len(wanted_ids) > 1:
                parts = []
                for one in wanted_ids:
                    found = t1.get(one)
                    if found:
                        parts.append(f"=== {found['id']} ===\n{found['content']}")
                        continue
                    # nexus-zpw6: name the candidates of an ambiguous prefix, as the single-id path does.
                    candidates = t1.resolve_prefix_candidates(one)
                    if len(candidates) > 1:
                        listed = ", ".join(c[:8] for c in candidates[:5])
                        more = "" if len(candidates) <= 5 else f" (+{len(candidates) - 5} more)"
                        note = (f"Ambiguous prefix {one!r}; matches: {listed}{more}. "
                                f"Pass a longer prefix or full UUID.")
                    else:
                        note = f"Not found: {one}"
                    parts.append(f"=== {one} ===\n{note}")
                return _cap_text_result(f"{prefix}" + "\n\n".join(parts), "scratch")
            if wanted_ids:
                entry_id = wanted_ids[0]  # "abc," is the one id "abc"
            entry = t1.get(entry_id)
            if entry is None:
                # nexus-zpw6: surface candidate list when the prefix
                # was ambiguous so the operator can disambiguate
                # instead of staring at "Not found" while the entry
                # IS there under a 9-char-prefix sibling.
                candidates = t1.resolve_prefix_candidates(entry_id)
                if len(candidates) > 1:
                    listed = ", ".join(c[:8] for c in candidates[:5])
                    more = "" if len(candidates) <= 5 else f" (+{len(candidates) - 5} more)"
                    return (
                        f"{prefix}Ambiguous prefix {entry_id!r}; "
                        f"matches: {listed}{more}. Pass a longer prefix or full UUID."
                    )
                return f"{prefix}Not found: {entry_id}"
            return f"{prefix}{entry['content']}"

        elif action == "delete":
            if not entry_id:
                return _fail("Error: entry_id is required for delete")
            deleted = t1.delete(entry_id)
            if deleted:
                return f"{prefix}Deleted: {entry_id}"
            # nexus-zpw6: same disambiguation surface as get.
            candidates = t1.resolve_prefix_candidates(entry_id)
            if len(candidates) > 1:
                listed = ", ".join(c[:8] for c in candidates[:5])
                more = "" if len(candidates) <= 5 else f" (+{len(candidates) - 5} more)"
                return (
                    f"{prefix}Ambiguous prefix {entry_id!r}; "
                    f"matches: {listed}{more}. Pass a longer prefix or full UUID."
                )
            return f"{prefix}Not found or not owned: {entry_id}"

        else:
            return _fail(f"Error: unknown action {action!r}. Use: put, search, list, get, delete")
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("scratch", e)
    finally:
        if opened is not None:
            opened.close()


@mcp.tool(
    title="Manage Scratch Entry",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def scratch_manage(
    action: Annotated[str, Field(description="One of \"flag\", \"promote\".")],
    entry_id: Annotated[str, Field(description="Scratch entry id.")],
    project: Annotated[str, Field(description="T2 project namespace: the promote target (required for \"promote\"), and the flush destination for \"flag\" (default scratch_sessions).")] = "",
    title: Annotated[str, Field(description="T2 entry title: the promote target (required for \"promote\"), and the flush title for \"flag\".")] = "",
    scope: Annotated[str, Field(
        description="\"session\" (default) or \"identity\" (the identity's scratch: promote only, never flag).",
    )] = "session",
) -> str:
    """Flag a T1 scratch entry for persistence, or promote it to a T2 memory entry.

    Use this once a `scratch` note turns out to matter past the current
    session; the entry is otherwise ephemeral and does not survive it.

    Returns a status line naming the flag or promotion outcome.
    """
    opened = None
    try:
        if scope == "identity":
            if action == "flag":
                return _fail("Error: flag marks an entry for the session-end flush, which never runs for identity scratch; "
                             "use action=\"promote\" to copy it to T2")
            from nexus.identity.scratch_scope import identity_scratch  # noqa: PLC0415 — deferred: identity scope only

            t1 = opened = identity_scratch()                   # no session store: see scratch above (nexus-hczdo)
            prefix = "[identity] "
        elif scope != "session":
            return _fail(f"Error: unknown scope {scope!r}. Use: session, identity")
        else:
            t1, isolated = _get_t1()
            prefix = "[T1 isolated] " if isolated else ""

        if action == "flag":
            # `scratch list` prints an 8-character prefix and the engine matches
            # the id exactly, so a prefix is resolved here, as `get` and
            # `delete` resolve theirs (nexus-mtheb.1).
            full_id = entry_id
            candidates = t1.resolve_prefix_candidates(entry_id)
            if len(candidates) == 1:
                full_id = candidates[0]
            elif len(candidates) > 1:
                listed = ", ".join(c[:8] for c in candidates[:5])
                return _fail(
                    f"Error: ambiguous prefix {entry_id!r}; matches: {listed}. "
                    "Pass a longer prefix or full UUID."
                )
            t1.flag(full_id, project=project, title=title)
            return f"{prefix}Flagged: {full_id}"

        elif action == "promote":
            if not project or not title:
                return _fail("Error: project and title are required for promote")
            with _t2_ctx() as t2:
                report = t1.promote(entry_id, project=project, title=title, t2=t2)
            return f"{prefix}Promoted: {entry_id} -> {project}/{title} (action={report.action})"

        else:
            return _fail(f"Error: unknown action {action!r}. Use: flag, promote")
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("scratch_manage", e)
    finally:
        if opened is not None:
            opened.close()


@mcp.tool(
    title="List T3 Collections",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def collection_list() -> str:
    """List every T3 collection with its document count and embedding model.

    Use `catalog_list` (the catalog server) instead for catalog-registered
    documents filtered by owner or content_type. Returns one line per
    collection, sorted by name.
    """
    try:
        cols = list_collections_or_not_ready(_get_t3(), routing=False)
        if not cols:
            return "No collections found."
        lines: list[str] = []
        for c in sorted(cols, key=lambda x: x["name"]):
            # The listing row is the registry row: its own model first, the name only when it carries none.
            model = embedding_model_for(c["name"], row_resolver=lambda _n, row=c: row)
            lines.append(f"{c['name']}  {c['count']:>6} docs  ({model})")
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("collection_list", e)


# HISTORY. Verb-dimensional library design is RDR-078; the required-verb
# refusal is nexus-fiovt (a NULL-verb plan pollutes the library — 77/116
# rows on the 2026-07-05 audit — false-matches non-verb-filtered nx_answer
# questions via FTS, and is un-runnable by the plan runner). Save-time
# schema validation is nexus-vtp8h (the drift audit's plan 138 was a
# bead-dump that matched at 0.66-0.70 then crashed the runner on an
# unknown tool).
@mcp.tool(
    title="Save Answer Plan",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def answer_plan_save(
    query: Annotated[str, Field(description="The original natural-language question the plan answers.")],
    plan_json: Annotated[str, Field(
        description=(
            "JSON string of the execution plan: "
            "{\"steps\": [...], \"tools_used\": [...], \"outcome_notes\": \"...\"}."
        ),
    )],
    verb: Annotated[str, Field(
        description=(
            "REQUIRED retrieval verb (e.g. research, analyze, query, review, "
            "debug, document). A verb-less save is refused."
        ),
    )] = "",
    answer_kind: Annotated[str, Field(
        description=(
            "REQUIRED kind of answer the plan serves: lookup, synthesis, discovery/listing, comparison, "
            "audit, debug, or unknown. A save with none is refused. nx_answer serves a saved plan only "
            "for a request of this same kind and only from the project that saved it; unknown serves "
            "nothing. A plan whose last step is not an operator (it ends in search, query, memory_get "
            "and the like) cannot claim lookup, synthesis, comparison, audit or debug. That check reads "
            "the last step only, so the kind is still your claim."
        ),
    )] = "",
    project: Annotated[str, Field(description=(
        "The repository's name (e.g. \"nexus\"), not a worktree's. A saved plan serves only sessions of "
        "this project, in its repository's directory or a linked worktree of it; a save with none serves no "
        "request, and one that is not this session's project says so."
    ))] = "",
    outcome: Annotated[str, Field(description="Plan outcome: \"success\" or \"partial\".")] = "success",
    tags: Annotated[str, Field(description=(
        "Comma-separated tags (e.g. operation types used). The provenance tags `grown` and "
        "`builtin-template` are removed: only the grow site and the seed loader set them."
    ))] = "",
    ttl: Annotated[int | None, Field(description="Time-to-live in days. None (default) is permanent.")] = None,
    scope_tags: Annotated[str, Field(
        description=(
            "Comma-separated scope-tag string (e.g. \"rdr__,code__\"; each tag is a collection-name prefix, case-insensitive). "
            "Empty infers from plan_json's retrieval steps."
        ),
    )] = "",
) -> str:
    """Save an answer plan (a reusable retrieval plan) to the T2 answer-plan library.

    Use beads + `memory_put` instead for implementation, pipeline, or
    phased-execution plans — this library is for retrieval plans only,
    matched to a verb-shaped intent by `nx_answer`'s plan-match gate.

    Returns "Saved plan: [<id>] <query>" (with a note when the plan will
    serve nothing), or a refusal naming why.

    Constraints:
    - `verb` and `answer_kind` are required (lookup, synthesis,
      discovery/listing, comparison, audit, debug, unknown). The kind is
      stored as a `saved` declaration, your own unreviewed claim; an
      `answer_kind` key inside `plan_json` is replaced by it.
    - `nx_answer` serves the plan only for a request of that kind, from
      `project` (the repository's name; a linked worktree of it counts),
      never for an unknown-kind request. Unknown kind, or no `project`,
      serves nothing; the reply warns when `project` is not this session's.
    - A plan whose last step is retrieval-only (search, query, memory_get,
      not an operator such as summarize) is refused when it claims lookup,
      synthesis, comparison, audit or debug. Only the last step is read:
      search then rank passes, and the kind remains your claim.
    - `plan_json` needs a non-empty `steps` list, each step naming a tool.
    - `source`, `owner` and `project` are reserved for `nx_answer`'s
      evidence request: listing one in a binding, or referencing it as
      `$name` in a step's args, is refused.
    - The tags `grown` and `builtin-template` are removed from `tags`
      (the reply names them): only the grow site and seed loader earn them.
    - These rules bind when the eligibility gate enforces; it runs in
      shadow on a failed or skipped extraction, an unreseeded library, or
      the kill switch.
    """
    try:
        if not query or not plan_json:
            return _fail("Error: query and plan_json are required")
        # nexus-fiovt: refuse verb-less writes. The plan library is
        # verb-dimensional; a NULL-verb plan pollutes it (77/116 rows on the
        # 2026-07-05 audit) — it can false-match non-verb-filtered nx_answer
        # questions via FTS and is un-runnable by the retrieval plan runner.
        # Every legitimate writer (nx_answer's grow path, seeds) sets a verb.
        if not verb.strip():
            return _fail(
                "Plan not saved: a 'verb' is required (a retrieval verb such as "
                "research / analyze / query / review / debug / document). Verb-less "
                "plans pollute the verb-dimensional retrieval-plan-match library. "
                "Implementation / pipeline / phased-execution plans belong in beads "
                "+ T2 memory (memory_put), not the plan library."
            )
        # nexus-vtp8h: refuse non-executable plan_json at the door. The
        # drift audit's plan 138 was a bead-dump that MATCHED at 0.66-0.70
        # then crashed the runner (unknown tool '') — save-time validation
        # kills the class before it can pollute the match library.
        from nexus.plans.schema import PlanTemplateSchemaError, validate_plan_steps  # noqa: PLC0415 — deferred import; rare/branch-local path
        from nexus.plans.answer_kind import (  # noqa: PLC0415 — deferred import; rare/branch-local path
            SHAPE_VETOED_KINDS,
            PlanAnswerKind,
            saved_plan_json,
            terminal_is_retrieval_only,
        )

        try:
            parsed_plan = json.loads(plan_json)
        except (TypeError, ValueError) as exc:
            return _fail(
                f"Plan not saved: plan_json is not valid JSON ({exc}). The "
                "plan library stores executable retrieval plans only."
            )
        try:
            validate_plan_steps(parsed_plan, require_steps=True)
        except PlanTemplateSchemaError as exc:
            from nexus.plans.evidence import ReservedBindingError  # noqa: PLC0415 — deferred import; rare/branch-local path

            if isinstance(exc.__cause__, ReservedBindingError):
                # The message already names the reserved key and says it is
                # nx_answer's evidence request; the generic "executable
                # plans" tail below would misdescribe a well-formed plan.
                return _fail(f"Plan not saved: {exc}")
            return _fail(
                f"Plan not saved: {exc}. The plan library stores executable "
                "retrieval plans (a non-empty steps list, each step with a "
                "tool); implementation / phased plans belong in beads + T2 "
                "memory (memory_put)."
            )
        # nexus-jypmj.4: a $stepN.field inside other text or an object is never substituted,
        # so the plan would fail at run time (nexus-jypmj.1.19). Refuse it at the door.
        from nexus.plans.runner import find_embedded_step_ref, operator_arg_reason  # noqa: PLC0415 — deferred import; rare/branch-local path

        embedded = find_embedded_step_ref(parsed_plan)
        if embedded is not None:
            return _fail(
                f"Plan not saved: {embedded.ref} sits where the runner will not substitute it "
                f"({embedded.reason})."
            )
        # nexus-z1d0l.1.11: a verify step with no claim is refused when the runner reaches it.
        if (claimless := operator_arg_reason(parsed_plan)) is not None:
            return _fail(f"Plan not saved: {claimless}.")
        # nexus-0vh80 (Sam, 2026-11-03): a saved plan declares the kind of answer it serves, so it is never
        # unattested. Required like the verb; "unknown" is a legal answer and serves nothing. Checked after the
        # plan itself, so a plan that is refused for its own fault is refused for that, not for a missing kind.
        _kinds = ", ".join(k.value for k in PlanAnswerKind)
        if not answer_kind:
            return _fail(
                f"Plan not saved: an 'answer_kind' is required, one of {_kinds}. It says what kind of answer "
                "the plan serves; nx_answer serves a saved plan only for a request of that kind and only from "
                "the project that saved it. Pass unknown if no kind fits (it then serves nothing)."
            )
        try:
            _declared_kind = PlanAnswerKind(answer_kind)
        except ValueError:
            return _fail(f"Plan not saved: answer_kind {answer_kind!r} is not one of {_kinds}.")
        # nexus-0vh80: the shape veto. A plan whose last step hands back what it retrieved is a listing at best;
        # claiming lookup, synthesis, comparison, audit or debug with it is how plans 598 and 599 won lookups
        # and answered with raw ids (nexus-rflvp). Reads the declared steps only; it guesses no kind from them.
        if _declared_kind in SHAPE_VETOED_KINDS and terminal_is_retrieval_only(parsed_plan):
            _last = parsed_plan["steps"][-1].get("tool")
            return _fail(
                f"Plan not saved: answer_kind {_declared_kind.value!r} needs a plan that ends in an operator "
                f"(summarize, generate, extract and the like); this one ends in {_last!r}, which hands back what "
                "it retrieved. Declare discovery/listing or unknown, or add the step that puts the answer together."
            )
        # RDR-232 Phase 2 (nexus-jypmj.2.1, nexus-0vh80): answer_plan_save writes the declaration, and only from the
        # caller's argument: provenance `saved`, the saver's own unreviewed claim. Only the seed loader declares
        # curated and only the nx_answer grow site declares grown, so an embedded key (valid, malformed or an
        # unrelated one of the same name) is replaced, never stored or trusted.
        from nexus.plans.answer_kind import ANSWER_KIND_KEY  # noqa: PLC0415 — deferred import; rare/branch-local path

        _declaration_replaced = isinstance(parsed_plan, dict) and ANSWER_KIND_KEY in parsed_plan
        plan_json_to_store = saved_plan_json(plan_json, _declared_kind)
        # nexus-3ihve: the provenance tags are claims only the grow site and the seed loader may make
        # (both call the plan library directly, never this tool). A caller's `grown` would read as
        # grown provenance to anything keyed on the tag, so it is removed, logged and named in the reply.
        from nexus.plans.eligibility import strip_reserved_tags  # noqa: PLC0415 — deferred import; rare/branch-local path

        tags_to_store, _tags_removed = strip_reserved_tags(tags)
        if _tags_removed:
            _log.warning(
                "answer_plan_save_reserved_tags_removed",
                removed=list(_tags_removed), kept=tags_to_store, query=query[:80],
            )
        # nexus-j5geq: route through the T2 daemon (plans.save_plan is in
        # _WRITE_OPS; the daemon serialises the write through its single WAL
        # writer, eliminating the "database is locked" races seen 2026-06-11).
        _sc_tags = scope_tags or None
        row_id = _t2_index_write(
            lambda db: db.plans.save_plan(
                query=query,
                plan_json=plan_json_to_store,
                outcome=outcome,
                tags=tags_to_store,
                project=project,
                ttl=ttl,
                scope_tags=_sc_tags,
                verb=verb.strip(),
            )
        )
        _record_tier_write(
            tool="answer_plan_save", tier="plan",
            project=project, target_title=query[:80],
        )
        saved = f"Saved plan: [{row_id}] {query[:80]}"
        if _declaration_replaced:
            saved += f" (embedded answer_kind field replaced by the declared kind, {_declared_kind.value}, saved)"
        if _declared_kind is PlanAnswerKind.UNKNOWN:
            saved += " (answer_kind unknown: this plan serves no request; save it again with a kind to have it served)"
        else:
            from nexus.plans.eligibility import project_names  # noqa: PLC0415 — deferred import; rare/branch-local path

            _session_names = project_names((_nx_answer_session_project(), *_nx_answer_session_project_aliases()))
            _saving = project_names(project)
            if not _saving:
                saved += (
                    f" (no project given: a saved {_declared_kind.value} plan serves only a request from the project "
                    "that saved it, so this one serves no request until it is saved again with a project)"
                )
            elif not _saving & _session_names:
                saved += (
                    f" (project {project.strip()!r} is not this session's project, "
                    f"{', '.join(sorted(_session_names)) or 'unknown'}: the plan serves only sessions of "
                    f"{project.strip()!r}, the repository's name, and none here)"
                )
        if _tags_removed:
            saved += f" (reserved tags removed: {', '.join(_tags_removed)}; only the grow site and the seed loader set them)"
        return saved
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("answer_plan_save", e)


@mcp.tool(
    title="Search Answer Plans",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def answer_plan_search(
    query: Annotated[str, Field(description="Search query, matched against plan query text and tags.")],
    project: Annotated[str, Field(description="Optional project filter (e.g. \"nexus\").")] = "",
    limit: Annotated[int, Field(description="Maximum results to return.")] = 5,
    offset: Annotated[int, Field(description="Results to skip, for pagination.")] = 0,
) -> str:
    """Search the T2 answer-plan library for similar saved retrieval plans, for a human to browse.

    Use `nx_answer`'s own plan-match gate instead when you want a plan
    executed automatically rather than reviewed by a person.

    Returns a paged, human-readable list with outcome, tags, scope, and a
    plan preview; a footer names the next `offset` when more results exist.
    """
    try:
        with _t2_ctx() as db:
            # The engine's plan search takes a limit and no offset, so ask for everything up to the end of
            # this page plus one row (to detect more) and slice the front off below.
            # any_lexeme=True (nexus-vi8fp decision C): this is a HUMAN
            # browsing surface — a person judges the list — so it gets the
            # any-lexeme recall fallback plan_match deliberately does not.
            results = db.search_plans(
                query, limit=offset + limit + 1, project=project, any_lexeme=True,
            )
        if offset:
            results = results[offset:]
        has_more = len(results) > limit
        results = results[:limit]
        if not results:
            return "No matching plans."
        lines: list[str] = []
        for r in results:
            plan_preview = r["plan_json"][:100].replace("\n", " ")
            scope_display = r.get("scope_tags") or "(agnostic)"
            lines.append(
                f"[{r['id']}] {r['query'][:60]}\n"
                f"  outcome={r['outcome']}  tags={r['tags']}\n"
                f"  scope={scope_display}\n"
                f"  plan: {plan_preview}..."
            )
        shown_end = offset + len(results)
        if has_more:
            lines.append(f"\n--- showing {offset + 1}-{shown_end}. may have more: offset={shown_end}")
        return _cap_text_result("\n\n".join(lines), "answer_plan_search")
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("answer_plan_search", e)


@mcp.tool(
    title="Delete Answer Plan",
    annotations={"readOnlyHint": False, "destructiveHint": True},
    structured_output=False,
)
def answer_plan_delete(
    plan_id: Annotated[int, Field(description="Numeric plan id to delete (from `answer_plan_search` or `nx answer-plan list`).")],
) -> str:
    """Permanently delete one answer-plan library entry by id.

    The counterpart to `answer_plan_save`: removes a throwaway or incorrect entry
    (e.g. a shakeout probe) without direct DB access.

    Returns a confirmation naming the deleted plan's query, or an error if
    the id does not exist.
    """
    try:
        with _t2_ctx() as db:
            row = db.plans.get_plan(plan_id)
            if row is None:
                return _fail(f"Not found: plan id {plan_id}")
            removed = db.plans.delete_plan(plan_id)
        if not removed:
            # get_plan→delete_plan race: another caller deleted it first.
            return _fail(f"Not found: plan id {plan_id} (already deleted)")
        label = row.get("name") or row.get("query") or "(unnamed)"
        return f"Deleted plan id={plan_id}: {label[:80]}"
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("answer_plan_delete", e)


# nexus-sby49.4 (Sam, 2026-11-25): the plan-library tools were renamed so an implementation plan cannot be
# mistaken for what they hold, which is only the retrieval plans `nx_answer` matches. The old names stay for
# one client release: each runs its answer_plan_* twin and adds a line saying it is deprecated and naming the
# new tool. They are removed in the release after that one.
def _deprecated_plan_alias(old: str, target: Callable[..., str]) -> Callable[..., str]:
    """The old-name twin of `target`: same parameters and result, plus one deprecation line."""
    note = (
        f"Deprecated: `{old}` is now `{target.__name__}`. The old name works for one more client "
        "release and is then removed."
    )

    @functools.wraps(target)
    def alias(*args: Any, **kwargs: Any) -> str:
        result = target(*args, **kwargs)
        text = f"{result}\n\n{note}"
        return _fail(text) if is_failure(result) else text

    alias.__name__ = alias.__qualname__ = old
    alias.__doc__ = f"{note}\n\n{target.__doc__ or ''}"
    return alias


plan_save = mcp.tool(
    title="Save Answer Plan (deprecated name)",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)(_deprecated_plan_alias("plan_save", answer_plan_save))
plan_search = mcp.tool(
    title="Search Answer Plans (deprecated name)",
    annotations={"readOnlyHint": True},
    structured_output=False,
)(_deprecated_plan_alias("plan_search", answer_plan_search))
plan_delete = mcp.tool(
    title="Delete Answer Plan (deprecated name)",
    annotations={"readOnlyHint": False, "destructiveHint": True},
    structured_output=False,
)(_deprecated_plan_alias("plan_delete", answer_plan_delete))


# ── Procedure library (RDR-240 Technical Design 3, bead nexus-qo7ie.31) ──────
# ``procedure_run`` calls ``run_procedure`` and nothing else: the lookup, the header, the
# argument check, the static check and the limits all run inside RDR-242's ``run_script``
# (tests/test_procedure_front_doors_lint.py pins the body). The description lists the
# SHIPPED procedures, read once from the packaged root when this module is imported: a
# listing that also read the server's own repo root would run ``git`` at import, and a repo
# procedure is listed by ``nx run --list`` instead. Flip that here if the listing should
# follow the repo root (``procedures(cwd=Path.cwd())``).

#: The cap on a ``procedure_run`` result, in characters. RDR-240 TD5 pages a result at 768 KB
#: under RDR-242's 1 MB result cap, and JSON text of that is longer than 768 K characters; the
#: default 250,000-character cap of ``_cap_text_result`` would cut every full page.
_PROCEDURE_RESULT_CAP_CHARS = 1_100_000


def _procedure_run_description() -> str:
    head = (
        "Run a library procedure: a reviewed Lua script that reads state through read-only "
        "verbs and returns a JSON value. It builds a record or an answer; the write, if "
        "there is one, stays with the caller (`memory_put` and the other tools).\n\n"
        "Use it when a procedure below covers the task, instead of improvising the steps.\n\n"
        "Returns the procedure's JSON result as text, or an error as `<kind>: <detail>` "
        "(kinds: args, header, name, static_check, lua, result, limit, worker, busy, "
        "unavailable, repo).\n\n"
        "Constraints: `args` holds exactly the arguments the procedure's header declares; "
        "`now` and `repo` are filled by the host and are refused if passed. A checkout's own "
        "`.nexus/procedures` run only when the server starts with NX_PROCEDURES_REPO_ROOT=1; "
        "`nx run --list` shows what runs there.\n\n"
        "Shipped procedures:"
    )
    try:
        shipped = _procedure_library.procedures(cwd=None)
    except OSError:
        return head + "\n(the shipped procedures could not be read; run `nx run --list`)"
    return head + "".join(f"\n- {p.name}: {p.summary}" for p in shipped)


@mcp.tool(
    title="Run Library Procedure",
    description=_procedure_run_description(),
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def procedure_run(
    name: Annotated[str, Field(description="Procedure name, `[a-z][a-z0-9_]{0,63}`, as listed in this tool's description or by `nx run --list`.")],
    args: Annotated[dict[str, Any], Field(description="The procedure's arguments by name, typed as its header declares (`string`, `integer`, `number`, `boolean`).")] = {},  # noqa: B006 — never mutated; pydantic copies a default
) -> str:
    try:
        result = _run_procedure(name, args)
        return _cap_text_result(json.dumps(result, ensure_ascii=False), "procedure_run", _PROCEDURE_RESULT_CAP_CHARS)
    except _PROCEDURE_ERRORS as e:
        return _fail(_describe_procedure_error(e))
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _fail(_mcp_tool_error("procedure_run", e))




# ── Tuple space tools (RDR-205 Phase 2 Step 2, bead nexus-em75s.10; ─────────
# RDR-206 Phase 2 added tuple_renew and tuple_ack's reply argument, bead
# nexus-h61dl.9; RDR-211 Phase 1 Step 3 added the tenth, tuple_release,
# bead nexus-rplay.9) ─────────────────────────────────────────────────────
# Ten MCP tools over nexus.db.t2.http_tuple_store.HttpTupleStore
# (nexus-em75s.9). ``structured_output=False`` is declared explicitly on
# EVERY one of the ten tools below, regardless of return-annotation
# shape (nexus-em75s.12 review fix — this comment previously claimed it
# was set only where the annotation is a union or a list, which the code
# never did: ``tuple_out``/``tuple_ack``/``tuple_nack``/``tuple_release``
# return a bare ``str`` and ``tuple_registry``/``tuple_stats``/
# ``tuple_renew`` a bare ``dict``, and all of them carry the same explicit
# ``structured_output=False``).
# RDR-211's other two new client operations, ``wait`` and ``park_stats``,
# deliberately get NO tool here (Sam's decision, RDR-211 Open Question 6):
# the session MCP server's own lifespan waiter and a later doctor-row bead
# are their only intended callers.
# RDR-211 Phase 1 Step 3 (bead nexus-rplay.10) added ``tuple_channel_probe``,
# the gate's probe fallback; RDR-213 deleted it outright along with the
# gate it existed to satisfy (bead nexus-gomuo.1) -- the waiter announces
# a reference and the session claims it with ``tuple_in`` above, no probe
# round trip involved.
# The real rule is the nexus-r90ao registration census
# (``tests/test_mcp_wire_shapes.py``): every ``@mcp.tool()`` must declare
# ``structured_output=`` explicitly, so a future signature edit to a
# union/list return can never silently reintroduce FastMCP's auto-wrap
# with no test noticing — see ``tuple_registry``'s and ``tuple_stats``'s
# own inline comments below, and the ``search`` tool's docstring above,
# for the full nexus-6jlki/nexus-r90ao auto-wrap rule this declares
# against. ``rd``/``in_`` cover their own non-blocking probe case via
# ``timeout_s=0`` (the default): there are no separate
# ``tuple_rdp``/``tuple_inp`` tools.


def _tuple_row_to_dict(row: Any, *, fresh_claim: bool = False) -> dict[str, Any]:
    """*fresh_claim*: the row ``tuple_in`` just claimed. The engine set its lease a
    moment ago, so it is ``claimed`` by definition; relabelling it against this box's
    clock would call a brand-new claim ``lapsed`` whenever the client runs ahead of
    the engine by more than the lease."""
    out = {
        "id": row.id,
        "subspace": row.subspace,
        "template": row.template,
        "keys": row.keys,
        "dims": row.dims,
        "body": row.body,
        # nexus-5fpkh: a claim whose lease has passed reads "lapsed", computed here at
        # read time; the engine's lazy reclaim and the stored state are untouched, and
        # claimant / lease_until stay so the stale holder is still visible.
        "claim_state": row.claim_state if fresh_claim else row.effective_claim_state(),
        "claimant": row.claimant,
        "lease_until": row.lease_until,
        "attempts": row.attempts,
        "consumed_at": row.consumed_at,
        "consumed_by": row.consumed_by,
        "expires_at": row.expires_at,
        "created_at": row.created_at,
        # bead nexus-vsipz (RDR-213 engine half, review round): additive --
        # lets a session inspecting a mailbox row via tuple_rd/tuple_in see
        # its own announce budget, which was previously visible only to
        # ChannelWaiter internally.
        "announced_at": row.announced_at,
        "announce_count": row.announce_count,
    }
    # nexus-ztwp4 (F3 step 2): the session id the engine stamped on `out`. Null =
    # no stamp: no live minted session at write time, a reply row written by an engine before nexus-g2ckl (v0.1.163), or a row that predates the column;
    # the key is OMITTED when the engine renders no such key, so a consumer can
    # tell "no stamp" from "this engine cannot say".
    if row.sender_session_known:
        out["sender_session"] = row.sender_session
    return out


def _tuple_census_to_dict(c: Any) -> dict[str, Any]:
    return {
        "subspace": c.subspace,
        "total": c.total,
        "available": c.available,
        "claimed": c.claimed,
        # nexus-5fpkh: of `claimed`, the claims whose lease has passed (not yet reclaimed).
        "lapsed": c.lapsed,
        "dead": c.dead,
        "consumed": c.consumed,
        "expired_unpurged": c.expired_unpurged,
        "oldest_created_at": c.oldest_created_at,
        "newest_created_at": c.newest_created_at,
    }


@mcp.tool(
    title="Write Tuple",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def tuple_out(
    subspace: Annotated[str, Field(
        description="The concrete subspace to write into (resolves to a registered template — see `tuple_registry`).",
    )],
    keys: Annotated[dict[str, str], Field(description="The template's pinned key fields (required, non-empty).")],
    dims: Annotated[dict[str, str] | None, Field(description="Optional dimension fields the template declares.")] = None,
    body: Annotated[str | None, Field(
        description="Optional tuple payload — a short message or signal, not a document (see size limits below).",
    )] = None,
    nonce: Annotated[str | None, Field(
        description=(
            "Caller-minted nonce, its own parameter: never a key or a dim. Required "
            "when the template's id_from is keys+nonce (mailbox/<address>, "
            "board/<topic>, board/ci/<topic>, queue/<name>, "
            "aspects, session/state; notice/memory/<project> is engine-only: a client write is refused, 403 reserved_template); omit "
            "for a keys-only one (lock/<resource>). An id ingredient only, never echoed "
            "back on a read."
        ),
    )] = None,
    ttl_seconds: Annotated[int | None, Field(
        description="Optional explicit TTL, capped at the template's retention ceiling.",
    )] = None,
    delay_s: Annotated[int | None, Field(
        description="Whole seconds before the tuple can be claimed; at most the template's retention.",
    )] = None,
    mode: Annotated[str | None, Field(
        description="`replace` rewrites the same-id task (keys+nonce templates only); the result adds the outcome.",
    )] = None,
) -> str:
    """Write a tuple into the shared tuple space (`out`).

    The tuple space is a coordination and metadata store, not a value
    store. Keep `body` a short message or signal. Put longer content in T2
    (`memory_put`) or T3 (`store_put`) and pass a reference here (a
    project/title or a document id), not the content itself.

    A `kind=ack` row on a `board/ci/<topic>--owner` subspace gets `from` set
    to the caller's own identity id whatever `dims` says (a hint: the engine
    counts the sender session); a caller with no identity is refused.

    Idempotent by construction: the tuple id is derived from the
    template's `id_from` fields only, so a retry lands on the same tuple.
    Returns the tuple id, lowercase hex. On a keys+nonce template a nonce
    names one write: the same nonce with a different body or dims is
    refused as `NonceReuseConflict`, naming the id; mint a fresh nonce for
    a new message. With `mode="replace"` a repeat of the nonce rewrites the
    task instead, and the result is `<id> <outcome>` (`created`, `replaced`
    or `dirtied`).

    Size limits (refused with the `TooLarge` typed error before any write):
    - `body`: at most 4096 bytes UTF-8 (a template may set a lower cap; the
      `board/<topic>`'s is 1024).
    - Each `keys`/`dims` value: at most 256 bytes UTF-8.
    - `subspace`: at most 256 bytes UTF-8.
    - `nonce`: at most 128 bytes UTF-8.
    """
    try:
        if mode == "replace":
            tuple_id, outcome = _t2_index_write(
                lambda db: db.tuples.out_replace(
                    subspace, keys, dims, body, nonce=nonce or "",
                    ttl_seconds=ttl_seconds, delay_s=delay_s,
                ),
                op="tuple_out",
            )
            return f"{tuple_id} {outcome}"
        tuple_id = _t2_index_write(
            lambda db: db.tuples.out(
                subspace, keys, dims, body, nonce=nonce, ttl_seconds=ttl_seconds,
                delay_s=delay_s, mode=mode,
            ),
            op="tuple_out",
        )
        return tuple_id
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("tuple_out", e)


@mcp.tool(
    title="Read Tuples",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def tuple_rd(
    subspace: Annotated[str, Field(description="The concrete subspace to read.")],
    keys_pattern: Annotated[dict[str, str] | None, Field(
        description="Optional key-equality filter (subset match); empty reads the whole subspace.",
    )] = None,
    n: Annotated[int, Field(description="Max rows to return.")] = 1,
    since_created_at: Annotated[str, Field(
        description="The created_at of the last row of a prior read; resumes after it. Pair with since_id; "
                    "leave both empty to read from the start.",
    )] = "",
    since_id: Annotated[str, Field(
        description="The id (64 hex characters) of that same row; never a made-up value. See since_created_at.",
    )] = "",
    from_created_at: Annotated[str, Field(
        description="The created_at of a row to start AT: it is returned first, then the rows after it. "
                    "Pair with from_id; not with since. A board notice prints this read for its posts.",
    )] = "",
    from_id: Annotated[str, Field(
        description="The id of that same row (64 hex characters). See from_created_at.",
    )] = "",
    through_created_at: Annotated[str, Field(
        description="With from_*: the created_at of the row to stop AT, inclusive. Pair with through_id.",
    )] = "",
    through_id: Annotated[str, Field(
        description="The id of that same row (64 hex characters). See through_created_at.",
    )] = "",
    timeout_s: Annotated[int, Field(
        description="Seconds to park when nothing matches immediately; 0 (default) never blocks. "
                    "At most 25 by default (the engine's NX_TUPLE_TIMEOUT_CAP_SECONDS); a longer value is refused, not clamped.",
    )] = 0,
) -> list[dict]:
    """Read a subspace without claiming rows (`rd`); use `tuple_in` instead to claim one.

    A probe (never blocks) when `timeout_s=0` (the default); parks up to
    `timeout_s` seconds when nothing matches immediately. The engine
    refuses a `timeout_s` above its cap (25 s by default), so a longer
    wait is a loop of parks. Matches on equality over whatever subset of the pinned
    keys `keys_pattern` supplies.

    Returns a list of matching tuples, including dead-lettered rows
    (dead-lettering is a claim state, not an exclusion). `claim_state` is
    null (unclaimed), `claimed`, `lapsed` (a claim whose `lease_until` is
    before this client's clock; the claimant and `lease_until` are the
    stale holder's) or `dead`.
    `since_created_at` and `since_id` come from a returned row, together.
    `from_created_at` and `from_id` name one row to start at, inclusive, and
    `through_created_at` and `through_id` one row to stop at, inclusive; with
    no `since` and no `from`, the read starts at the OLDEST row, not the newest.
    """
    # nexus-1d6pz.11.2: the inclusive from/through read a board notice prints.
    try:
        if bool(through_created_at) != bool(through_id):
            from nexus.db.t2.http_tuple_store import SchemaViolationError  # noqa: PLC0415 — rare/branch-local path
            raise SchemaViolationError(
                "through_created_at and through_id come as a pair, both from one row (its created_at and its id)"
            )
        if through_created_at and not from_created_at:
            from nexus.db.t2.http_tuple_store import SchemaViolationError  # noqa: PLC0415 — rare/branch-local path
            raise SchemaViolationError("through_created_at/through_id bound a from_created_at/from_id read")
        if bool(from_created_at) != bool(from_id):
            from nexus.db.t2.http_tuple_store import SchemaViolationError  # noqa: PLC0415 — rare/branch-local path
            raise SchemaViolationError(
                "from_created_at and from_id come as a pair, both from one row (its created_at and its id)"
            )
        if from_created_at and (since_created_at or since_id):
            from nexus.db.t2.http_tuple_store import SchemaViolationError  # noqa: PLC0415 — rare/branch-local path
            raise SchemaViolationError(
                "pass from_created_at/from_id (start at a row) or since_created_at/since_id "
                "(resume after a row), not both"
            )
        if from_created_at:
            if timeout_s:
                from nexus.db.t2.http_tuple_store import SchemaViolationError  # noqa: PLC0415 — rare/branch-local path
                raise SchemaViolationError("from_created_at reads what is there; it does not park (timeout_s=0)")
            from nexus.db.t2.http_tuple_store import check_from_read  # noqa: PLC0415 — rare/branch-local path
            start = (from_created_at, from_id)
            through = (through_created_at, through_id) if through_created_at else None
            check_from_read(n, start, through)  # refused before any storage is opened
            with _t2_ctx() as db:
                rows = db.tuples.rd_from(subspace, keys_pattern, n=n, start=start, through=through)
            return [_tuple_row_to_dict(r) for r in rows]
        if bool(since_created_at) != bool(since_id):
            # bead nexus-o9gt2: one half used to be silently ignored, reading from the start.
            from nexus.db.t2.http_tuple_store import SchemaViolationError  # noqa: PLC0415 — rare/branch-local path
            raise SchemaViolationError(
                "since_created_at and since_id come as a pair, both from one row of a prior read "
                "(its created_at and its id); pass both, or neither to read from the start"
            )
        since = (since_created_at, since_id) if since_created_at and since_id else None
        with _t2_ctx() as db:
            rows = db.tuples.rd(
                subspace, keys_pattern, n=n, since=since, timeout_s=timeout_s,
            )
        return [_tuple_row_to_dict(r) for r in rows]
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _fail([{"error": _mcp_tool_error("tuple_rd", e).removeprefix("Error: ")}])


@mcp.tool(
    title="Claim Tuple",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def tuple_in(
    subspace: Annotated[str, Field(description="The concrete subspace to claim from.")],
    keys_pattern: Annotated[dict[str, str], Field(description="Every pinned key the template declares, exact match.")],
    claimant: Annotated[str, Field(description="This caller's identity (mailbox/agent id).")],
    lease_s: Annotated[int, Field(
        description="Claim lease length in seconds; refused above the template's max_lease_seconds.",
    )],
    timeout_s: Annotated[int, Field(
        description="Seconds to park when nothing matches immediately; 0 (default) never blocks. "
                    "At most 25 by default (the engine's NX_TUPLE_TIMEOUT_CAP_SECONDS); a longer value is refused, not clamped.",
    )] = 0,
) -> dict | None:
    """Claim a tuple from a subspace (`in`); use `tuple_rd` instead for a non-destructive read.

    A probe (never blocks) when `timeout_s=0` (the default); parks up to
    `timeout_s` seconds when nothing matches immediately; the engine
    refuses a `timeout_s` above its cap (25 s by default), so a longer
    wait is a loop of parks. Unlike
    `tuple_rd`, every key in `keys_pattern` must be pinned (no subset
    match) and dead-lettered rows are never returned.

    Returns `{"tuple": {...}, "claim_id": "..."}` on a claim, `None` on a
    probe miss. Ack or nack the claim with `tuple_ack`/`tuple_nack` — the
    row stays claimed and unavailable to others until then or until the
    lease lapses.
    """
    try:
        result = _t2_index_write(
            lambda db: db.tuples.in_(
                subspace, keys_pattern, claimant=claimant, lease_s=lease_s,
                timeout_s=timeout_s,
            ),
            op="tuple_in",
        )
        if result is None:
            return None
        row, claim_id = result
        return {"tuple": _tuple_row_to_dict(row, fresh_claim=True), "claim_id": claim_id}
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _fail({"error": _mcp_tool_error("tuple_in", e).removeprefix("Error: ")})


_REPLY_FIELDS: frozenset[str] = frozenset(ReplySpec.__dataclass_fields__)


def _default_reply_from(reply: dict[str, Any] | None) -> dict[str, Any] | None:
    return default_reply_from(reply, resolve_default_sender)


def _reply_spec_from_tool_arg(reply: dict[str, Any] | None) -> ReplySpec | None:
    """Turn ``tuple_ack``'s ``reply`` object into a :class:`ReplySpec`.

    Refuses rather than ignores (RDR-206): a ``nonce`` key, because the
    engine sets the reply's nonce and a caller believing it chose one is the
    divergence the engine's own refusal exists to prevent; any other unknown
    key, because a misspelt ``body`` dropped here would ack the request with
    a reply the caller never meant to send; and a missing ``subspace`` or
    ``keys``. All of these raise before the ack is sent, so the request
    stays claimed.
    """
    if reply is None:
        return None
    if not isinstance(reply, dict):
        raise ValueError(f"reply must be an object, got {type(reply).__name__}")
    if "nonce" in reply:
        raise ValueError(
            "reply must not carry a nonce: the engine sets it to the request's tuple id"
        )
    unknown = sorted(set(reply) - _REPLY_FIELDS)
    if unknown:
        raise ValueError(
            f"reply has unknown field(s) {unknown}; allowed: {sorted(_REPLY_FIELDS)}"
        )
    if not reply.get("subspace"):
        raise ValueError("reply.subspace is required")
    if not reply.get("keys"):
        raise ValueError("reply.keys is required and must be non-empty")
    for field in ("keys", "dims"):
        if reply.get(field) is not None and not isinstance(reply[field], dict):
            raise ValueError(f"reply.{field} must be an object, got {type(reply[field]).__name__}")
    return ReplySpec(**reply)


@mcp.tool(
    title="Ack Tuple Claim",
    # Acknowledging a claim is the normal end of reading mail; Codex prompts for a destructive hint and cancels the call in exec.
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def tuple_ack(
    claim_id: Annotated[str, Field(description="The claim id returned by `tuple_in`.")],
    claimant: Annotated[str, Field(description="Must match the identity that made the claim.")],
    reply: Annotated[dict[str, Any] | None, Field(
        description=(
            "Optional reply object written atomically with the ack, e.g. "
            "{\"subspace\": \"mailbox/<addr>\", \"keys\": {\"to\": \"<addr>\"}, "
            "\"dims\": {\"kind\": \"ack\"}, \"body\": \"...\"}. Fields: subspace "
            "and keys (required), dims/body/ttl_seconds (optional). No nonce — "
            "the engine sets it to the request's tuple id. A mailbox reply with no "
            "dims.from uses the bound identity when available. Standalone hosts require it."
        ),
    )] = None,
) -> str:
    """Consume a claimed tuple (`ack`), optionally writing a reply in the same transaction.

    A row that `tuple_out` with mode=replace rewrote while it was claimed
    is not consumed by this ack: it goes back to available carrying the
    new body.

    Pass `reply` to write a reply as the request is consumed; both commit
    together or not at all. The reply's target must resolve to a
    keys+nonce template (e.g. a mailbox address); a keys-only target (e.g.
    `lock/<resource>`) is refused. A reply that fails validation leaves
    the request still claimed and still ackable — nothing is written on
    either side. A reply to `mailbox/<identity id>` for an identity the
    engine has no record of, or to `mailbox/<session id>` (which nothing
    reads), is refused before the ack; the message says this call did not
    ack the request, so ack it again with a corrected reply or with none.

    The reply's `body` has the same size limit as `tuple_out`: at most
    4096 bytes UTF-8 (a template may set lower), `subspace` at most 256
    bytes, each `keys`/`dims` value at most 256 bytes. Put longer content
    in T2 (`memory_put`) or T3 (`store_put`) and reply with a reference,
    not the content itself.
    """
    try:
        spec = _reply_spec_from_tool_arg(_default_reply_from(reply))
        if spec is not None:  # nexus-6n1kh: refuse a reply mail cannot reach (unknown identity, session id), before the ack
            check_reply_target(
                spec.subspace, spec.keys, claim_id, identity_record_lookup(timeout=RECORD_LOOKUP_TIMEOUT_S),
                identity_session_lookup(timeout=RECORD_LOOKUP_TIMEOUT_S),
            )
        reply_id = _t2_index_write(
            lambda db: db.tuples.ack(claim_id, claimant, reply=spec), op="tuple_ack",
        )
        msg = f"Acked claim {claim_id}"
        if reply_id:
            msg += f" with reply {reply_id}"
        return msg
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged). Deliberately broad: ReplyNotWrittenError (nexus-h61dl.9) is NOT a TupleError by design, and must still land here rather than raise through the wire.
        return _mcp_tool_error("tuple_ack", e)


@mcp.tool(
    title="Nack Tuple Claim",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def tuple_nack(
    claim_id: Annotated[str, Field(description="The claim id returned by `tuple_in`.")],
    claimant: Annotated[str, Field(description="Must match the identity that made the claim.")],
    retry_after_s: Annotated[int | None, Field(
        description="Whole seconds to hold the task back before it can be claimed again.",
    )] = None,
    dead: Annotated[bool, Field(
        description=(
            "Dead-letter the task at once instead of returning it to available. If the task was "
            "replaced while claimed, it is requeued with the new body and attempts reset instead."
        ),
    )] = False,
) -> str:
    """Release a claimed tuple back to available (`nack`).

    Use `tuple_ack` instead once the claimed work is done. Counts an
    attempt toward the template's `max_attempts` (dead-lettered at the
    cap). Returns a confirmation naming the claim.
    """
    try:
        _t2_index_write(
            lambda db: db.tuples.nack(
                claim_id, claimant, retry_after_s=retry_after_s, dead=dead,
            ),
            op="tuple_nack",
        )
        return f"Nacked claim {claim_id}"
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("tuple_nack", e)


@mcp.tool(
    title="Renew Tuple Claim",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def tuple_renew(
    claim_id: Annotated[str, Field(description="The claim id returned by `tuple_in`.")],
    claimant: Annotated[str, Field(description="Must match the identity that made the claim.")],
    lease_s: Annotated[int, Field(
        description=(
            "New lease length in seconds from now. Refused above the "
            "template's max_lease_seconds; inside that, clipped to the "
            "tuple's remaining expiry."
        ),
    )],
) -> dict:
    """Extend a live claim's lease (`renew`) before it lapses.

    Returns `{"lease_until": "<ISO-8601>"}`, the engine's own new value —
    never recomputed locally, and can be earlier than `now + lease_s` when
    clipped to the tuple's own expiry. Refused on a lapsed claim rather
    than resurrecting it. Does not touch `attempts` — a renew is the
    holder keeping the message, not a delivery given back.
    """
    try:
        lease_until = _t2_index_write(
            lambda db: db.tuples.renew(claim_id, claimant, lease_s), op="tuple_renew",
        )
        return {"lease_until": lease_until.isoformat()}
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _fail({"error": _mcp_tool_error("tuple_renew", e).removeprefix("Error: ")})


@mcp.tool(
    title="Release Tuple Claim",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def tuple_release(
    claim_id: Annotated[str, Field(description="The claim id returned by `tuple_in`.")],
    claimant: Annotated[str, Field(description="Must match the identity that made the claim.")],
) -> str:
    """Hand a claimed tuple back (`release`): the row returns to
    available with its attempt count unchanged and is NOT consumed -- a
    hand-back that is not a failure. Use `tuple_nack` instead when the work genuinely failed and
    should count toward the template's `max_attempts`; `nack` counts one.

    Returns a confirmation naming the claim. Refused on a lapsed claim
    (`ClaimNotFound`) rather than resurrecting it, and on a claim held by
    another claimant (`ClaimOwnership`).
    """
    try:
        _t2_index_write(
            lambda db: db.tuples.release(claim_id, claimant), op="tuple_release",
        )
        return f"Released claim {claim_id}"
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("tuple_release", e)


@mcp.tool(
    title="Tuple Template Registry",
    annotations={"readOnlyHint": True},
    # nexus-r90ao registration census (tests/test_mcp_wire_shapes.py): every
    # @mcp.tool() must declare structured_output= explicitly. A bare,
    # unparameterized `-> dict` is never auto-wrapped by the pinned FastMCP
    # today regardless of this value (the nexus-6jlki/nexus-r90ao rule this
    # bead's own notes cite) -- declared anyway so a future signature edit
    # can't silently reintroduce a wrap with no test noticing.
    structured_output=False,
)
def tuple_registry(
    doc: Annotated[bool, Field(description="Also return each template's doc block (summary, writers, readers, fields, body, example).")] = False,
) -> dict:
    """The boot-loaded tuple-space template set.

    Use `tuple_list` instead to see which concrete subspaces currently
    hold rows. Returns `{digest, sources, templates: [...]}`; `digest`
    changes whenever a template file changes, `sources` names the
    directories loaded. With `doc` true each template that has one
    carries its `doc` block, as the engine serves it.
    """
    try:
        with _t2_ctx() as db:
            return db.tuples.registry(doc=doc)
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _fail({"error": _mcp_tool_error("tuple_registry", e).removeprefix("Error: ")})


@mcp.tool(
    title="List Tuple Subspaces",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
# a scalability research pass over this design, bead nexus-xapt8: paged, default limit=100
# rather than unbounded. Deliberately bounded (not merely capped for the
# engine's own protection) -- an agent calling this tool with no arguments
# gets the result inlined into its own context, and the live tenant's
# subspace count is already double digits and growing roughly 10/day, so
# an unbounded default would put an ever-larger, unbounded blob into
# context on every unqualified call. The footer entry names the next
# cursor so a caller that genuinely needs everything can still walk it.
def tuple_list(
    prefix: Annotated[str, Field(description="Optional subspace-name prefix filter (e.g. \"mailbox/\"; subspaces are slash-separated).")] = "",
    limit: Annotated[int, Field(description="Max subspaces to return per page.")] = 100,
    after: Annotated[str, Field(description="Subspace-name cursor from a prior truncated page's footer.")] = "",
) -> list[dict]:
    """List concrete tuple subspaces that currently exist, each with its row census.

    Use `tuple_registry` instead to see the template definitions rather
    than live subspaces. Returns one census row per subspace
    (`subspace, total, available, claimed, lapsed, dead, consumed,
    expired_unpurged, oldest_created_at, newest_created_at`; `lapsed` is
    the part of `claimed` whose lease has passed on the engine's clock), paged: a
    truncated page appends a `_pagination` entry with `next_cursor` -- the
    catalog tools' own convention for a `list[dict]`-shaped paged result --
    pass that back as `after` to continue. Bounded to 100 by default
    (rather than unbounded) so an unqualified call cannot dump an
    ever-growing subspace list into the caller's own context; a caller
    that genuinely wants everything pages through with `after`.
    """
    try:
        with _t2_ctx() as db:
            rows, next_cursor = db.tuples.subspace_list(prefix or None, limit=limit, after=after or None)
        out = [_tuple_census_to_dict(c) for c in rows]
        if next_cursor:
            out.append({"_pagination": {"next_cursor": next_cursor}})
        return out
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _fail([{"error": _mcp_tool_error("tuple_list", e).removeprefix("Error: ")}])


@mcp.tool(
    title="Tuple Subspace Stats",
    annotations={"readOnlyHint": True},
    # See tuple_registry's comment above: declared explicitly to satisfy
    # the nexus-r90ao registration census even though a bare `-> dict`
    # return needs no suppression today.
    structured_output=False,
)
def tuple_stats(
    subspace: Annotated[str, Field(description="The exact subspace name to census.")],
) -> dict:
    """Get the row census for one exact tuple subspace.

    Use `tuple_list` instead to enumerate subspaces by prefix. Returns
    `{subspace, total, available, claimed, lapsed, dead, consumed,
    expired_unpurged, oldest_created_at, newest_created_at}`. `total`
    counts rows not yet consumed; consumed rows are counted only in
    `consumed`. `lapsed` is the part of `claimed` whose lease has passed
    on the engine's clock.
    """
    try:
        with _t2_ctx() as db:
            c = db.tuples.subspace_stats(subspace)
        return _tuple_census_to_dict(c)
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _fail({"error": _mcp_tool_error("tuple_stats", e).removeprefix("Error: ")})


@mcp.tool(
    title="Send Mailbox Message",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def mailbox_send(
    to: Annotated[str, Field(
        description=(
            "Destination: an identity id (\"i\" + digits), an agent id "
            "(\"a\" + 16 hex chars), or a seat's name, resolved at send "
            "time through its alias. A session id is refused: mail goes "
            "to the receiver's identity."
        ),
    )],
    body: Annotated[str | None, Field(
        description="The message text (required; not `message`); same size limit as tuple_out's body.",
    )] = None,
    kind: Annotated[str | None, Field(
        description="Optional message kind dimension, passed through unchanged to the mailbox tuple.",
    )] = None,
    correlation_id: Annotated[str | None, Field(
        description="Optional correlation id dimension, passed through unchanged to the mailbox tuple.",
    )] = None,
    from_address: Annotated[str | None, Field(
        description=(
            "Optional sender override -- this session's own id, its own "
            "identity, or an agent id. Defaults to this server's own "
            "identity when bound, else its current session."
        ),
    )] = None,
) -> dict:
    """Send a message to an identity, an agent, or a seat's NAME, resolved at send time.

    Use this instead of a raw `tuple_out` to `mailbox/<address>` whenever
    `to` might be a name rather than an address already known to be an
    identity or agent id -- `tuple_out` does no resolution and writes to the
    address it is given, while this tool resolves a name through `alias/<name>`
    first. Returns
    `{"tuple_id": "...", "to": "...", "address_kind": "...", "from": "...", "notice": "..."}`; `notice` is
    present only when `to` was a renamed seat's old name, still delivering in its 7-day grace.

    An identity id (`i` and digits) goes straight to `mailbox/<id>`; an agent
    id to `mailbox/<agent id>`. A name resolves through `alias/<name>` to the
    seat's identity, whose mailbox holds the mail until the seat binds. A session id is
    refused, naming the identity the session is bound to when the engine
    knows it: a session id changes at every `/clear`, so mail is addressed to
    the identity, which does not. A name no seat holds, and an identity id
    the engine has no record of, are refused (nothing is written); an
    ephemeral identity is reached by its id, never its display name. A retired alias past its 7-day grace is refused with "renamed to
    <new> on <date>". `from_address`, when given, must be an
    agent id, this server's own session id or its own identity (any other session id or identity is
    refused; `from` is a claim). With no `from_address`, the sender
    defaults to this server's own identity when it is bound (so a reply to
    the message reaches it), else its own current session, and is refused
    when neither can be resolved. A missing or blank `body` is refused too.
    Each refusal writes nothing. An engine that has the identity check also
    refuses a raw `tuple_out` to an identity id it has no record of; an older
    engine accepts it.
    """
    if body is None or not body.strip():
        # nexus-eva4x: the MCP server drops an unknown argument, so text sent as `message`
        # (SendMessage's field) arrives here as body=None and used to go out as an empty note.
        return _fail({"error": (
            "mailbox_send needs a body: put the message text in `body` "
            "(an argument named `message` is ignored); nothing was sent"
        )})
    try:
        from_id = (
            check_from_address_is_own(from_address) if from_address
            else resolve_default_sender()
        )

        target = resolve_send(
            to, identity_alias_lookup(), identity_session_lookup(), identity_record_lookup(timeout=RECORD_LOOKUP_TIMEOUT_S),
        )

        def _send(db: Any) -> tuple[str, str, str, str]:
            address, address_kind = target.address, target.address_kind
            dims: dict[str, str] = {"from": from_id, "address_kind": address_kind}
            if kind:
                dims["kind"] = kind
            if correlation_id:
                dims["correlation_id"] = correlation_id
            tuple_id = db.tuples.out(
                f"mailbox/{address}", {"to": address}, dims, body, nonce=str(uuid.uuid4()),
            )
            return tuple_id, address, address_kind, target.notice

        tuple_id, address, address_kind, notice = _t2_index_write(_send, op="mailbox_send")
        if notice:  # RDR-253 Step 5: a retired alias inside its 7-day grace
            return {"tuple_id": tuple_id, "to": address, "address_kind": address_kind, "from": from_id, "notice": notice}
        return {"tuple_id": tuple_id, "to": address, "address_kind": address_kind, "from": from_id}
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _fail({"error": _mcp_tool_error("mailbox_send", e).removeprefix("Error: ")})


@mcp.tool(
    title="Peek Mailbox",
    annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def mailbox_peek() -> str:
    """Look at this session's pending mail: message references and sender labels, never a body. Takes no arguments; a call that passes one is refused.

    Returns one `Nexus mailbox reference <id> <sender label>` line per new message (inside the UserPromptSubmit hook
    response), or empty text when there is nothing new. Read and acknowledge a message with `tuple_in` and `tuple_ack`;
    reading it there is what takes it off the list. The prompt hook calls this; a call from you moves the same cursor,
    so the next prompt will not list references you saw here. The logic is `nexus.mcp.mail_peek`.
    """
    from nexus.mcp import mail_peek as _mail_peek  # noqa: PLC0415 -- the module reads identity and the engine only when called

    return _mail_peek.peek()


from nexus.mcp.mail_peek import refuse_arguments as _refuse_peek_arguments  # noqa: E402 -- the tool is registered just above

_refuse_peek_arguments(mcp)


def _current_subscription_session_id() -> str:
    """The session id `tuple_subscribe`/`tuple_unsubscribe`/
    `tuple_subscriptions` scope the subscription set to.

    Deliberately the environment tiers only (`NX_T1_SESSION_ID`, then
    `NX_SESSION_ID`), NOT `resolve_default_from` (mailbox_send's own
    resolution, which reads the session marker first, from
    `nexus.session_marker`): the subscription set already IS the thing
    that owns this session's identity for T1 scoping (the env var the MCP
    lifespan's T1 mint sets) -- one lookup, not two disagreeing ones.
    `NX_SESSION_ID` is the fallback for a host with no Claude Code session
    (nexus-zl1jv); the lifespan's mint writes `NX_T1_SESSION_ID`, so it
    wins whenever T1 came up. Raises `DirectoryResolutionError` for an
    `NX_SESSION_ID` that is not a UUID; the three tools surface it as their
    error, and the lifespan's waiter goes through `_waiter_session_id`.
    Under Codex a thread's call is scoped by that thread's session id
    (`thread_identity.call_session_id`; the server has no `NX_SESSION_ID`).
    """
    from nexus.mcp.thread_identity import call_session_id  # noqa: PLC0415 — deferred, matches the tools' lazy imports

    return call_session_id() or resolve_env_session_id()


@mcp.tool(
    title="Subscribe To Tuple Subspace",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def tuple_subscribe(
    subspace: Annotated[str, Field(
        description=(
            "A board topic (`board/<topic>`). A `mailbox/<name>` is refused: mail "
            "goes to the session's identity, which needs no subscribe call."
        ),
    )],
) -> str:
    """Add `subspace` to this session's MCP server's subscription list.

    The server waits on its board topics and its identity's mailbox
    (`mailbox/<identity id>`, once the session is bound to an identity) and pushes what arrives through the Claude Code
    channel. The notification carries a REFERENCE only (subspace, tuple id),
    never the body or a claim; the session claims the row itself with
    `tuple_in`, which returns the body with the claim (no `tuple_rd` first).
    With the plugin's hooks loaded, the notification fires `UserPromptSubmit`
    and the drain hook claims, acks and renders the body with that prompt, so
    the session claims only rows it did not render. `tuple_subscriptions`
    lists the set. Only board topics and the identity mailbox are delivered: a
    queue or a lock is refused naming `in`, and so is any `mailbox/<name>`
    (there is no name lease). At most 32 board topics.

    A board subscription starts 30 seconds before the subscribe call (clock
    skew): posts from then on are pushed, at most 100 per wait, one
    notification per wait naming the count, the first and last tuple id and
    the `tuple_rd` call that reads them; older posts are read with `tuple_rd`.
    Mail sent to the mailbox before the subscribe is delivered too, until it
    is claimed or expires, each row announced at most 5 times
    (`max_announces`, 150 s apart).

    A `/resume` (same session id) restores this list; a `/clear` (new session
    id) starts clean.
    """
    try:
        session_id = _current_subscription_session_id()
        if not session_id:
            raise ValueError(no_session_id_message())
        with _t2_ctx() as db:
            templates = (db.tuples.registry() or {}).get("templates", [])
        t1, _ = _get_t1()
        subs = _subscriptions.get_or_load(t1, session_id, store_factory=_t2_ctx)
        subs.subscribe(subspace, templates=templates)
        _subscriptions.persist(t1, subs)
        return f"Subscribed {subspace}"
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("tuple_subscribe", e)


@mcp.tool(
    title="Unsubscribe From Tuple Subspace",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
def tuple_unsubscribe(
    subspace: Annotated[str, Field(description="A subspace previously added via `tuple_subscribe`.")],
) -> str:
    """Remove `subspace` from this session's MCP server's subscription list.

    The identity's mailbox can never be unsubscribed -- it is the
    floor's address. Unsubscribing a board topic, or a subspace not
    currently subscribed, is a plain removal (a no-op when it was never
    subscribed).
    """
    try:
        session_id = _current_subscription_session_id()
        if not session_id:
            raise ValueError(no_session_id_message())
        t1, _ = _get_t1()
        subs = _subscriptions.get_or_load(t1, session_id, store_factory=_t2_ctx)
        subs.unsubscribe(subspace)
        _subscriptions.persist(t1, subs)
        if subspace in subs.aura_topics():
            # RDR-249 TD3: an aura's hold is its own; the session's unsubscribe never removes it.
            return f"Unsubscribed {subspace}; an aura still holds it, so its posts are evaluated and not announced"
        return f"Unsubscribed {subspace}"
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("tuple_unsubscribe", e)


@mcp.tool(
    title="List Tuple Subscriptions",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def tuple_subscriptions() -> list[dict]:
    """List this session's MCP server's subscription set.

    The identity's mailbox first (none while the session is bound to no
    identity), then subscribed board topics. There is no cursor: the engine keeps
    every subspace's delivery position (a row stamp for a mailbox, a
    per-subscriber stamp for a board). A board entry carries `since`,
    the time of the subscribe call; push delivery starts 30 seconds
    before it (a clock-skew margin).
    """
    try:
        session_id = _current_subscription_session_id()
        if not session_id:
            raise ValueError(no_session_id_message())
        t1, _ = _get_t1()
        subs = _subscriptions.get_or_load(t1, session_id, store_factory=_t2_ctx)
        return subs.entries()
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _fail([{"error": _mcp_tool_error("tuple_subscriptions", e).removeprefix("Error: ")}])


# ── Demoted tools (plain functions, no @mcp.tool()) ──────────────────────────


def store_delete(doc_id: str, collection: str = "knowledge") -> str:
    """Delete a T3 knowledge entry by document ID.

    Deletes from the one collection *collection* resolves to. When the id is
    not there but a collection a read of *collection* looks in holds it, the
    answer names the collection to pass.

    Args:
        doc_id: Document ID to delete (from store_list or store_put output)
        collection: Collection name or prefix (default: knowledge)
    """
    try:
        if not doc_id:
            return _fail("Error: doc_id is required")
        t3 = _get_t3()
        col_name = t3_collection_name(collection, t3=t3)
        # nexus-b6enc C4: delete asymmetry — a store_put-origin catalog row
        # (knowledge, no file_path) keyed on this chunk id must not survive
        # with a stale chunk_count once the T3 chunk is gone. delete_document
        # tombstones that catalog row. CORRECTED (nexus-3ck2g): this comment
        # previously claimed delete_document cascades the manifest rows —
        # false. The engine soft-tombstones only; document_chunks + the T3
        # chunks survive until `nx catalog purge-trash` reclaims them, and
        # since catalog-026 the sweep honors the --older-than-days grace
        # window (row, manifest, and chunks go together once it passes —
        # see store_hook.store_delete_catalog_cleanup's docstring for the
        # full rationale; nexus-kcm6c corrected the stale not-age-gated
        # claim that used to live here). Cleanup failure here is
        # surfaced, never silent.
        #
        # nexus-c53hy (RDR-191 P2 round-2 fix): resolve-and-VERIFY before
        # cleanup. store_delete_catalog_cleanup resolved purely by chash
        # when this landed (collection-scoped since nexus-r3cdg), with no
        # check that doc_id is actually in col_name -- a bogus/
        # stale doc_id, or one paired with the wrong collection, would
        # otherwise get cleanup run unconditionally and could tombstone a
        # live, unrelated document that owns this exact chash under a
        # DIFFERENT collection. A collection-scoped existence check first
        # closes that off before any catalog mutation happens.
        # RDR-243 Phase 2: existence only, nothing is returned to the model, and a delete must find a sensitive chunk
        if t3.get_by_id(col_name, doc_id, sensitivity="include") is None:
            # nexus-jald5: the read tools look further than a delete does; say which
            # collection of the read scope holds the id, as nx store delete does.
            # Best effort: a failing probe leaves the plain answer.
            try:
                holder = next(
                    (s for s in _read_scope(t3, collection) if s != col_name and t3.get_by_id(s, doc_id, sensitivity="include") is not None),
                    None,
                )
            except Exception:  # noqa: BLE001 — the hint only improves a not-found answer; it must not replace it
                holder = None
            hint = f"; it is in {holder}: pass collection={holder!r}" if holder else ""
            return f"Not found: {doc_id!r} in {col_name}{hint}"

        # nexus-o8dil.5 (RDR-191 F10c follow-up): cleanup now runs BEFORE
        # the T3 delete, not after. PgVectorRepository#delete's anti-join
        # refuses to delete a chash any LIVE manifest row still
        # references — including this entry's OWN not-yet-tombstoned
        # manifest row. Cleaning up first lets the delete actually succeed
        # for the common single-owner case; the old delete-then-cleanup
        # order left the manifest row live at delete time, so a
        # legitimate entry's delete was silently refused by the anti-join
        # and misreported as "Not found" even though the entry
        # demonstrably existed. Now gated on the existence check above,
        # and scoped to col_name as a second defense-in-depth layer.
        from nexus.catalog.store_hook import store_delete_catalog_cleanup  # noqa: PLC0415 — deferred for startup cost
        tumbler, cleanup_error = store_delete_catalog_cleanup(doc_id, expected_collection=col_name)

        deleted = t3.delete_by_id(col_name, doc_id)
        if deleted:
            _page_cache_invalidate()
            # nexus-rbhci review finding: see the store_put call site.
            _invalidate_collections_cache()
            if cleanup_error:
                return (
                    f"Deleted: {doc_id} from {col_name} (WARNING: catalog "
                    f"row {tumbler or '?'} NOT removed: {cleanup_error} — "
                    f"a stale catalog entry may survive; run "
                    f"'nx catalog reconcile')"
                )
            return f"Deleted: {doc_id} from {col_name}"
        # Existence was confirmed a moment ago, so this is NOT a plain
        # "not found" -- either a genuine race (something else deleted it
        # concurrently) or the delete hit the anti-join because cleanup
        # above declined to act (e.g. an ambiguous chash shared with
        # another live document). Distinguish from the true not-found
        # case above; cleanup for this id has already run.
        return (
            f"Entry {doc_id!r} existed in {col_name} moments ago but the "
            "delete did not remove it — likely anti-join-protected by "
            "another live reference, or a concurrent modification. Any "
            "catalog cleanup for it has already run; check "
            "'nx catalog reconcile'."
        )
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("store_delete", e)


def collection_info(name: str) -> str:
    """Get detailed information about a T3 collection, including a sample of entries.

    Args:
        name: Fully-qualified collection name (e.g. "knowledge__notes", "code__myrepo")
    """
    try:
        db = _get_t3()
        try:
            info = db.collection_info(name)
        except KeyError:
            return f"Collection not found: {name!r}"
        qry_model = idx_model = embedding_model_for(name)
        count = info.get("count", 0)
        lines: list[str] = [
            f"Collection:  {name}",
            f"Documents:   {count}",
            f"Index model: {idx_model}",
            f"Query model: {qry_model}",
        ]
        meta = info.get("metadata", {})
        if meta:
            lines.append(f"Metadata:    {meta}")

        # Peek: show first few entry titles for discoverability
        if count > 0:
            peek = db.list_store(name, limit=5, offset=0)
            if peek:
                # RDR-243 Phase 3 fix r1 (nexus-rfvyy.8): a sample title is a note's title, content to the session
                # model: a sensitive note (the row's flag, a live owner the catalog flags, or an unreadable catalog)
                # is the stub, as in store_list.
                from nexus.catalog import store_hook as _store_hook  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule)

                owner_map = _store_hook.live_owner_entries(name, [e.get("id", "") for e in peek])
                posture = _OutputPosture.for_facts([
                    (*_chunk_row_facts(e.get("sensitive"), None if owner_map is None else owner_map.get(e.get("id", ""), [])),
                     str(e.get("id", "")))
                    for e in peek
                ])
                lines.append("")
                if posture.shown_sensitive:
                    lines.append(_sensitive_reader_clause())
                lines.append("Sample entries:")
                for i, e in enumerate(peek):
                    if posture.withheld(i):
                        lines.append(f"  - {posture.stub(i)}")
                        continue
                    # The title is the OWNING document's own, from the catalog (RDR-236 Phase 4 Step 1: a
                    # chunk row carries none); the row's is the fallback only for a chunk with no live
                    # owner, as in store_list.
                    _shown = _store_hook.note_display(
                        None if owner_map is None else owner_map.get(e.get("id", ""), []),
                        row=e, row_title=e.get("title") or "", row_tags="", row_ttl_days=None,
                        row_indexed_at="",
                    )
                    title = (_shown.title or "untitled")[:60]
                    lines.append(f"  - {title}" + (f"  {_SENSITIVE_BADGE}" if posture.flagged(i) else ""))
                if note := posture.note_line():
                    lines.append(note)

        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("collection_info", e)


def collection_verify(name: str) -> str:
    """Verify a collection's retrieval health via known-document probe.

    Args:
        name: Fully-qualified collection name (e.g. "knowledge__notes")
    """
    try:
        db = _get_t3()
        try:
            result = verify_collection_deep(db, name)
        except KeyError:
            return f"Collection not found: {name!r}"
        lines = [
            f"Collection: {name}",
            f"Status:     {result.status}",
            f"Documents:  {result.doc_count}",
        ]
        if result.distance is not None:
            lines.append(f"Probe distance: {result.distance:.4f} ({result.metric})")
        if result.probe_hit_rate is not None:
            lines.append(f"Probe hit rate: {result.probe_hit_rate:.0%}")
        if result.probe_doc_id:
            lines.append(f"Probe doc: {result.probe_doc_id}")
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — MCP tool boundary catch; error surfaced to caller via _mcp_tool_error (logged)
        return _mcp_tool_error("collection_verify", e)


# ── Operator functions (demoted, no @mcp.tool()) ────────────────────────────
#
# nexus-ivi4s (2026-10-04): the ten operator_* functions are NOT on the MCP
# surface. Each spawns a ``claude -p`` subprocess on the user's credentials and
# together they cost every session ~4k tokens of schema, so a session reaches
# them only through ``nx_answer`` / plan execution. The plan runner resolves a
# step with ``getattr(nexus.mcp.core, "operator_<verb>")`` in-process
# (``plans/runner.py`` ``_default_dispatcher``), which never touched the MCP
# registry, so demotion changes what a model can call and nothing else.
# Do not re-add ``@mcp.tool()`` here without revisiting that decision.


def _pin_default_model(model: "str | None") -> "str | None":
    """nexus-ek8tr (critic Critical, T2 [23233]): a DIRECT tool call with
    no ``model=`` — an MCP client invoking an operator, or the nx_tidy /
    nx_plan_audit / nx_enrich_beads heavy tools — must still dispatch at
    the EXPLICIT strong pin, never inherit the box CLI default bare.
    Caller-supplied models always win; the ``=0`` kill switch restores
    bare dispatch everywhere. Plan-routed dispatches arrive with an
    explicit model from the runner, so this never fires on that path.
    Note the direct-call contract is unchanged in tier terms: direct
    operator calls were always "strong by default" — this makes the
    strong identity explicit instead of inherited."""
    import os as _os  # noqa: PLC0415 — trivial stdlib; keeps helper self-contained

    if model is not None or _os.environ.get("NX_OPERATOR_MODEL_TIERING") == "0":
        return model
    from nexus.operators.model_tiers import STRONG_DEFAULT_ALIAS  # noqa: PLC0415 — default-path pin (nexus-ek8tr)

    return STRONG_DEFAULT_ALIAS


#: Shared Field descriptions for the operator_* tools (all dispatch to a
#: `claude -p` subprocess with the same timeout/model contract). Kept as
#: constants so every operator states the same thing about them, rather
#: than N independently-drifting copies. HISTORY: the 300s default
#: replaced 120s, which was hitting false timeouts on real multi-step
#: analytical input. The `model` override is RDR-196 .p2c (nexus-nyry9.16):
#: a no-op unless `plan_run`'s NX_OPERATOR_MODEL_TIERING opt-in threads one
#: in; not consulted on any default path.
_OPERATOR_TIMEOUT_DESC = (
    "Seconds before the subprocess is killed. Default 300s handles "
    "multi-step analytical workloads reliably."
)
_OPERATOR_MODEL_DESC = (
    "Opt-in --model override, pass-through to the dispatch subprocess. "
    "None (default) is a no-op; only plan_run's tiering opt-in sets it."
)


@bound_to("nx_answer_operators")
async def operator_extract(
    inputs: Annotated[str, Field(description="Items to extract from (plain text or a JSON array string).")],
    fields: Annotated[str, Field(description="Comma-separated field names to extract.")],
    timeout: Annotated[float, Field(description=_OPERATOR_TIMEOUT_DESC)] = 300.0,
    model: Annotated[str | None, Field(description=_OPERATOR_MODEL_DESC)] = None,
) -> dict:
    """Extract named structured fields from each input item, via an LLM subprocess.

    Use `operator_filter` instead when you need a keep/reject decision, or
    `operator_rank`/`operator_compare` for ordering or comparison. Returns
    one record per input item with the requested fields populated.
    """
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time

    prompt, schema = build_extract_request(inputs, fields)
    return await claude_dispatch(
        prompt, schema, timeout=timeout, model=_pin_default_model(model),
        operator="operator_extract",
    )


@bound_to("nx_answer_operators")
async def operator_rank(
    items: Annotated[str, Field(description="Items to rank (plain text or a JSON array string).")],
    criterion: Annotated[str, Field(description="Natural-language ranking criterion.")],
    timeout: Annotated[float, Field(description=_OPERATOR_TIMEOUT_DESC)] = 300.0,
    model: Annotated[str | None, Field(description=_OPERATOR_MODEL_DESC)] = None,
) -> dict:
    """Rank items by a natural-language criterion, via an LLM subprocess.

    Use `operator_filter` instead for a keep/reject decision rather than an
    ordering. Returns a `ranked` list: the items in ranked order, best
    first. No per-item rationale is returned.
    """
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time

    prompt, schema = build_rank_request(items, criterion)
    return await claude_dispatch(
        prompt, schema, timeout=timeout, model=_pin_default_model(model),
        operator="operator_rank",
    )


# HISTORY (nexus-km5i): two-sided mode. List/dict values in items/items_a/
# items_b are JSON-serialized before prompt interpolation so the LLM sees
# clean JSON instead of Python repr output.
@bound_to("nx_answer_operators")
async def operator_compare(
    items: Annotated[str, Field(
        description="Items to compare, one-sided mode (plain text or a JSON array string); ignored if items_a/items_b are set.",
    )] = "",
    focus: Annotated[str, Field(description="Optional aspect to focus the comparison on; scopes both modes.")] = "",
    timeout: Annotated[float, Field(description=_OPERATOR_TIMEOUT_DESC)] = 300.0,
    *,
    items_a: Annotated[str, Field(description="Side A items for a two-sided compare.")] = "",
    items_b: Annotated[str, Field(description="Side B items for a two-sided compare.")] = "",
    label_a: Annotated[str, Field(description="Human-readable label for side A.")] = "A",
    label_b: Annotated[str, Field(description="Human-readable label for side B.")] = "B",
    model: Annotated[str | None, Field(description=_OPERATOR_MODEL_DESC)] = None,
) -> dict:
    """Compare items within one set, or across two sets, via an LLM subprocess.

    Use `operator_rank` instead for a single ordered list rather than a
    free-text comparison. One-sided mode (pass `items` only) compares
    entries within a set; two-sided mode (pass `items_a` and `items_b`)
    compares across sets and reports shared axes and divergences.
    """
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time

    prompt, schema = build_compare_request(
        items, focus, items_a=items_a, items_b=items_b,
        label_a=label_a, label_b=label_b,
    )
    return await claude_dispatch(
        prompt, schema, timeout=timeout, model=_pin_default_model(model),
        operator="operator_compare",
    )


@bound_to("nx_answer_operators")
async def operator_summarize(
    content: Annotated[str, Field(description="Text to summarize.")],
    cited: Annotated[bool, Field(description="Include a citations list in the output.")] = False,
    timeout: Annotated[float, Field(description=_OPERATOR_TIMEOUT_DESC)] = 300.0,
    model: Annotated[str | None, Field(description=_OPERATOR_MODEL_DESC)] = None,
) -> dict:
    """Summarize content, optionally with citations, via an LLM subprocess.

    Use `operator_generate` instead for a templated output form rather than
    a summary. Returns a summary string, with a citations list when
    `cited=True`.
    """
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time

    prompt, schema = build_summarize_request(content, cited)
    return await claude_dispatch(
        prompt, schema, timeout=timeout, model=_pin_default_model(model),
        operator="operator_summarize",
    )


@bound_to("nx_answer_operators")
async def operator_generate(
    template: Annotated[str, Field(description="Named template or description of the desired output form.")],
    context: Annotated[str, Field(description="Source material or context to generate from.")],
    cited: Annotated[bool, Field(description="Include a citations list in the output.")] = False,
    timeout: Annotated[float, Field(description=_OPERATOR_TIMEOUT_DESC)] = 300.0,
    model: Annotated[str | None, Field(description=_OPERATOR_MODEL_DESC)] = None,
) -> dict:
    """Generate output in a named template's form from source context, via an LLM subprocess.

    Use `operator_summarize` instead when you want a plain summary rather
    than a specific output form. Returns the generated text, with a
    citations list when `cited=True`.
    """
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time

    prompt, schema = build_generate_request(template, context, cited)
    return await claude_dispatch(
        prompt, schema, timeout=timeout, model=_pin_default_model(model),
        operator="operator_generate",
    )


# HISTORY (RDR-088 Phase 1, Paper §D.4 Filter operator; RDR-089 follow-up
# added the SQL fast path). Composable with `operator_extract`,
# `operator_rank`, and retrieval tools via `plan_run`.
@bound_to("nx_answer_operators")
async def operator_filter(
    items: Annotated[str, Field(
        description=(
            "Items to filter (plain text or a JSON array string). Include an "
            "id field per item when rationale round-tripping matters. The "
            "SQL fast path additionally needs collection and source_path "
            "per item."
        ),
    )],
    criterion: Annotated[str, Field(
        description=(
            "Natural-language keep condition (e.g. \"peer-reviewed only\", "
            "\"published after 2023\"). Drives aspect-field inference on the "
            "SQL path unless aspect_field overrides."
        ),
    )],
    timeout: Annotated[float, Field(description=_OPERATOR_TIMEOUT_DESC + " Applies to the LLM path only.")] = 300.0,
    source: Annotated[str, Field(
        description=(
            "Execution mode. \"auto\" (default) tries the SQL fast path "
            "first, falls back to the LLM path on prerequisite failure. "
            "\"aspects\" forces SQL (empty result with rationale on failed "
            "prerequisites, never a silent LLM fallback). \"llm\" skips SQL."
        ),
    )] = "auto",
    aspect_field: Annotated[str, Field(
        description=(
            "Explicit document_aspects column to filter on (e.g. "
            "\"experimental_datasets\", \"extras.venue\"), disabling "
            "heuristic inference for this call."
        ),
    )] = "",
    model: Annotated[str | None, Field(description=_OPERATOR_MODEL_DESC + " LLM path only.")] = None,
) -> dict:
    """Filter items by a natural-language criterion, keeping a subset with a per-item rationale.

    Use `search_aspect_scoped` instead when the predicate is a selective
    filter over an ALREADY-INDEXED aspect field at retrieval time; this
    tool filters arbitrary prior-step results with a natural-language
    predicate, not a retrieval-time metadata filter.

    Returns the kept items with a keep/reject reason each.

    Constraints:
    - The SQL fast path (`source="auto"`/`"aspects"`) requires each item to
      carry `collection` + `source_path` and a resolvable aspect column;
      otherwise it falls back to (or, under `"aspects"`, refuses in favor
      of) the LLM path.
    - `model` only affects the LLM path — the SQL fast path never dispatches.
    """
    from nexus.operators.aspect_sql import try_filter  # noqa: PLC0415 — rare/branch-local path; SQL fast-path import deferred to call time
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time

    sql_result = try_filter(
        items, criterion, source=source, aspect_field=aspect_field,
    )
    if sql_result is not None:
        # RDR-196 .p1b (Gap 5, nexus-nyry9.8): minimal marker so plan_run
        # can record source="sql" for this step instead of the default
        # is_operator_tool()-inferred "llm" -- popped off the dict by
        # plan_run before the result reaches step_outputs, so it never
        # leaks into a $stepN.field reference. The LLM-fallback branch
        # below needs no matching marker: plan_run's default inference
        # already says "llm" for any operator-tool dispatch absent this
        # override.
        return {**sql_result, "_dispatch_source": "sql"}

    prompt, schema = build_filter_request(items, criterion)
    return await claude_dispatch(
        prompt, schema, timeout=timeout, model=_pin_default_model(model),
        operator="operator_filter",
    )


@bound_to("nx_answer_operators")
async def operator_check(
    items: Annotated[str, Field(
        description=(
            "Items to check for consistency (plain text or a JSON array "
            "string). Each entry should carry an id field; evidence entries "
            "key item_id against these ids."
        ),
    )],
    check_instruction: Annotated[str, Field(
        description=(
            "Natural-language claim or consistency question to evaluate "
            "across the items (e.g. \"do all papers agree on the baseline "
            "numbers?\")."
        ),
    )],
    timeout: Annotated[float, Field(description=_OPERATOR_TIMEOUT_DESC)] = 300.0,
    model: Annotated[str | None, Field(description=_OPERATOR_MODEL_DESC)] = None,
) -> dict:
    """Check a claim's consistency across N peer items, via an LLM subprocess.

    Use `operator_verify` instead for a single claim against a single
    evidence source (1-to-1, not 1-to-N). Returns a versioned, host-bound
    payload `{schema_version: 1, ok: bool, evidence: list[item], rejected:
    list[str], uncovered: list[str], requires_review: bool}` so plan steps
    can branch deterministically on `ok`. Each item is `{item_id, quote,
    role, state, span, tumbler, chash, collection}`: role is one of
    "supports", "contradicts", "neutral"; state is "bound", "unattributed",
    "unresolved" or "ambiguous". The model supplies only item_id, quote and
    role; the host tests the quote against the item's own text and writes
    state, span and the source fields, and a value the model puts in them
    is never read. An item_id outside the supplied items is dropped and
    listed in `rejected`; `uncovered` lists items no supports or contradicts
    item names. Only a "bound" item is a valid witness; a direct call has no
    known source, so its quotes come back "unattributed" at best.
    `requires_review` is true when any item is not bound or the verdict is
    not backed by bound support.
    """
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time
    from nexus.operators.witness import bind, binding_deferred, records_from_check_items  # noqa: PLC0415 — deferred; keeps core's import surface flat

    prompt, schema = build_check_request(items, check_instruction)
    raw = await claude_dispatch(
        prompt, schema, timeout=timeout, model=_pin_default_model(model),
        operator="operator_check",
    )
    if binding_deferred():
        return raw  # the plan runner holds the records and binds once
    return bind(raw, records_from_check_items(items), "check")


@bound_to("nx_answer_operators")
async def operator_verify(
    claim: Annotated[str, Field(
        description="A single assertion to verify (e.g. \"the paper reports 2048 GPU-hours for training\").",
    )],
    evidence: Annotated[str, Field(
        description=(
            "The source material to verify the claim against — a section text, "
            "extracted passage, or document body, not a collection of items."
        ),
    )],
    timeout: Annotated[float, Field(description=_OPERATOR_TIMEOUT_DESC)] = 300.0,
    model: Annotated[str | None, Field(description=_OPERATOR_MODEL_DESC)] = None,
) -> dict:
    """Verify a single claim against a single evidence source, via an LLM subprocess.

    Use `operator_check` instead when the claim must hold across N peer
    items rather than one evidence source. Returns a versioned, host-bound
    payload `{schema_version: 1, verified: bool, reason: str, evidence:
    list[item], rejected: list[str], requires_review: bool, citations:
    list[str]}`. Each item has the same shape and rules as `operator_check`'s
    (`{item_id, quote, role, state, span, tumbler, chash, collection}`); the
    evidence is one item, `e1`, so the model cites item_id "e1" and the host
    tests each quote against the evidence text. A direct call has no known
    source, so a quote comes back "unattributed" at best; only a "bound"
    item is a valid witness. `citations` is deprecated: the host derives it
    as the quotes of bound and unattributed items, and it goes at
    schema_version 2.
    """
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time
    from nexus.operators.witness import bind, binding_deferred, records_from_verify_evidence  # noqa: PLC0415 — deferred; keeps core's import surface flat

    prompt, schema = build_verify_request(claim, evidence)
    raw = await claude_dispatch(
        prompt, schema, timeout=timeout, model=_pin_default_model(model),
        operator="operator_verify",
    )
    if binding_deferred():
        return raw  # the plan runner holds the records and binds once
    return bind(raw, records_from_verify_evidence(evidence), "verify")


# HISTORY (RDR-093 Phase 1, Paper §D.4 GroupBy operator). Group
# cardinality on the SQL path: scalar columns produce one group per unique
# value; JSON-array columns unroll across array values (a paper with two
# datasets appears in two groups); `extras.<key>` maps via `json_extract`.
# The inline-items contract is load-bearing for the bundled
# groupby -> aggregate path (RDR-093 Gate finding C-1): a single
# `claude -p` dispatch has no host-side retrieval, so aggregate must see
# resolvable content inside the bundle prompt — reverting to id-references
# would break it. Cardinality cap `_OPERATOR_MAX_INPUTS=100` (RDR-093 S-1,
# generalised nexus-3j6b) is enforced by the plan runner's auto-hydration;
# a fired cap attaches a `{truncated, original_count, kept_count}` block.
@bound_to("nx_answer_operators")
async def operator_groupby(
    items: Annotated[str, Field(
        description=(
            "Items to partition (plain text or a JSON array string). Include "
            "an id field per item for round-trip composability with "
            "downstream operators (e.g. aggregate)."
        ),
    )],
    key: Annotated[str, Field(
        description=(
            "Natural-language partition expression: a structured field name, "
            "an inferred property, or a derived attribute. Need not surface "
            "verbatim in the items."
        ),
    )],
    timeout: Annotated[float, Field(description=_OPERATOR_TIMEOUT_DESC + " Applies to the LLM path only.")] = 300.0,
    source: Annotated[str, Field(
        description=(
            "Execution mode. \"auto\" (default) tries the SQL fast path "
            "first, falls back to the LLM path on prerequisite failure. "
            "\"aspects\" forces SQL (a stub group on failed prerequisites, "
            "never a silent LLM fallback). \"llm\" skips SQL."
        ),
    )] = "auto",
    aspect_field: Annotated[str, Field(
        description="Explicit document_aspects column override, disabling heuristic inference.",
    )] = "",
    model: Annotated[str | None, Field(description=_OPERATOR_MODEL_DESC + " LLM path only.")] = None,
) -> dict:
    """Partition items into groups by a natural-language key.

    Use with `operator_aggregate` to form the canonical
    `filter -> groupby -> aggregate` analytic pipeline. Returns groups, each
    carrying its label (`key_value`) and full item dicts inline (not
    id-only references); items the operator cannot confidently assign land
    in a `key_value="unassigned"` group.

    Constraints:
    - The SQL fast path (`source="auto"`/`"aspects"`) requires each item to
      carry `collection` + `source_path` and a resolvable aspect column;
      otherwise it falls back to (or, under `"aspects"`, refuses in favor
      of) the LLM path.
    - `model` only affects the LLM path.
    """
    from nexus.operators.aspect_sql import try_groupby  # noqa: PLC0415 — rare/branch-local path; SQL fast-path import deferred to call time
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time

    sql_result = try_groupby(
        items, key, source=source, aspect_field=aspect_field,
    )
    if sql_result is not None:
        # RDR-196 .p1b (Gap 5, nexus-nyry9.8): minimal marker so plan_run
        # can record source="sql" for this step instead of the default
        # is_operator_tool()-inferred "llm" -- popped off the dict by
        # plan_run before the result reaches step_outputs, so it never
        # leaks into a $stepN.field reference. The LLM-fallback branch
        # below needs no matching marker: plan_run's default inference
        # already says "llm" for any operator-tool dispatch absent this
        # override.
        return {**sql_result, "_dispatch_source": "sql"}

    prompt, schema = build_groupby_request(items, key)
    return await claude_dispatch(
        prompt, schema, timeout=timeout, model=_pin_default_model(model),
        operator="operator_groupby",
    )


# HISTORY (RDR-093 Phase 2, Paper §D.4 Aggregate operator; RDR-089
# follow-up added the SQL fast path). Items arrive pre-hydrated inside
# each group's `items` array per `operator_groupby`'s C-1 inline-items
# contract — no runner-side nested-id hydration is required. Group
# isolation (the prompt instructs the model to summarise USING ONLY the
# items in each group) was verified 0% cross-group leakage on adversarial
# fixtures with overlapping vocabulary (Spike B, bead nexus-rojs).
@bound_to("nx_answer_operators")
async def operator_aggregate(
    groups: Annotated[str, Field(
        description=(
            "A JSON-serialized list[{key_value, items: list[dict]}] from a "
            "prior groupby step. Items are dicts (inline), not id references."
        ),
    )],
    reducer: Annotated[str, Field(
        description=(
            "Natural-language reduction instruction (e.g. \"winning baseline "
            "by reported metric\", \"most-cited method\", \"earliest "
            "publication\")."
        ),
    )],
    timeout: Annotated[float, Field(description=_OPERATOR_TIMEOUT_DESC + " Applies to the LLM path only.")] = 300.0,
    source: Annotated[str, Field(
        description=(
            "Execution mode. \"auto\" (default) recognizes a small SQL "
            "reducer vocabulary (count, count distinct, avg/min/max "
            "confidence) and falls back to the LLM path otherwise. "
            "\"aspects\" forces SQL and stubs unrecognized reducers. "
            "\"llm\" skips SQL."
        ),
    )] = "auto",
    aspect_field: Annotated[str, Field(
        description="Explicit document_aspects column override; currently unused by the aggregate fast path.",
    )] = "",
    model: Annotated[str | None, Field(description=_OPERATOR_MODEL_DESC + " LLM path only.")] = None,
) -> dict:
    """Reduce each group from `operator_groupby` to a per-group summary.

    Pairs with `operator_groupby` to form the canonical
    `filter -> groupby -> aggregate` analytic pipeline. Returns one summary
    per group with the group's `key_value` preserved verbatim.

    Constraints:
    - The SQL fast path (`source="auto"`) recognizes only a small reducer
      vocabulary (count, count distinct, avg/min/max confidence); anything
      else falls back to the LLM path.
    - `model` only affects the LLM path.
    """
    from nexus.operators.aspect_sql import try_aggregate  # noqa: PLC0415 — rare/branch-local path; SQL fast-path import deferred to call time
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time

    sql_result = try_aggregate(
        groups, reducer, source=source, aspect_field=aspect_field,
    )
    if sql_result is not None:
        # RDR-196 .p1b (Gap 5, nexus-nyry9.8): minimal marker so plan_run
        # can record source="sql" for this step instead of the default
        # is_operator_tool()-inferred "llm" -- popped off the dict by
        # plan_run before the result reaches step_outputs, so it never
        # leaks into a $stepN.field reference. The LLM-fallback branch
        # below needs no matching marker: plan_run's default inference
        # already says "llm" for any operator-tool dispatch absent this
        # override.
        return {**sql_result, "_dispatch_source": "sql"}

    prompt, schema = build_aggregate_request(groups, reducer)
    return await claude_dispatch(
        prompt, schema, timeout=timeout, model=_pin_default_model(model),
        operator="operator_aggregate",
    )


# ── traverse (RDR-078 P3) ─────────────────────────────────────────────────────

#: Depth cap for traverse steps (SC-4).
_TRAVERSE_MAX_DEPTH: int = 3


@mcp.tool(
    title="Walk Catalog Link Graph",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def traverse(
    seeds: Annotated[list[str] | str, Field(
        description="One or more tumbler strings (e.g. [\"1.1\", \"1.2\"]), or a single string.",
    )],
    link_types: Annotated[list[str] | None, Field(
        description=(
            "Explicit catalog link types to follow (\"implements\", \"cites\", ...). Mutually exclusive with purpose. "
            "With neither this nor purpose, the engine follows its default set (cites, implements, relates, contains, "
            "supersedes, describes, quotes, comments, formalizes, same-as); name implements-heuristic or a custom type here."
        ),
    )] = None,
    purpose: Annotated[str, Field(
        description="Named alias for a link-type set (e.g. \"find-implementations\"). Mutually exclusive with link_types.",
    )] = "",
    depth: Annotated[int, Field(description="BFS depth, capped at 3.")] = 1,
    direction: Annotated[str, Field(description="Traversal direction: \"out\", \"in\", or \"both\".")] = "both",
    policy: Annotated[dict | None, Field(
        description=(
            "Optional traversal evidence policy: {allowed_collections, allowed_owners, "
            "preserve_seed_documents, max_documents, max_chunks, require_link_role}. Absent: the legacy "
            "result, unchanged."
        ),
    )] = None,
) -> dict:
    """Walk the catalog link graph from seed tumblers.

    Use `search_graph_hop` instead when the reachable set should also be
    vector-ranked in one call. Takes `link_types` or `purpose`, never both.

    Returns `{"tumblers": [...], "ids": [...], "collections": [...],
    "warning": "..."}`: the reachable document tumblers, their manifests'
    chunk ids (chashes) and their collections; `warning` only when set.
    `$stepN.ids` with `$stepN.collections` hydrates
    through `store_get_many`. An unknown `purpose`, or no seed that parses
    as a tumbler, is an error result carrying a `warning`; on success a
    `warning` names unparsed seeds or a failed manifest lookup.

    Constraints:
    - `ids` is capped at 300; when capped, `ids_truncated` carries the
      total and kept counts. `tumblers` is not capped.

    Without a `policy` the result is in graph order. With a `policy`,
    it runs after the walk, before manifest expansion:
    documents outside `allowed_collections` are dropped, the rest ranked by
    link role, distance, then tumbler, and non-seeds capped at
    `max_documents`; only retained manifests are read and `max_chunks` is
    shared per document. The result adds `chunk_collections` (one per id)
    and `traversal`: walked, retained and dropped counts,
    `possibly_truncated` (the engine caps a walk at 500 nodes, so a
    response that size is never contained), `widened` and `scope_conflict`.
    A policy that cannot be applied returns no graph evidence and a
    `warning`, never an unrestricted walk.
    """
    from nexus.plans.purposes import resolve_purpose  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
    from nexus.plans import traversal_policy as _tp  # noqa: PLC0415 — deferred, like this function's other imports

    # RDR-232 section 3: a policy that does not parse is a policy failure, decided before any walk.
    parsed_policy = None
    if policy is not None:
        try:
            parsed_policy = _tp.TraversalPolicy.from_wire(policy)
        except _tp.TraversalPolicyError as exc:
            return _traverse_policy_failed(f"{type(exc).__name__}: {exc}")

    # SC-16: mutual exclusion.
    if link_types and purpose:
        return _fail({"error": "traverse: specify link_types OR purpose, not both"})

    # Normalise seeds to a list.
    if isinstance(seeds, str):
        seeds = [seeds] if seeds else []

    if not seeds:
        return {"tumblers": [], "ids": [], "collections": []}

    # Resolve link types.
    if purpose:
        resolved = resolve_purpose(purpose)
        if not resolved:
            # nexus-4jwr0 (Sam, 2026-10-25): an unknown purpose is a failure,
            # not an empty walk; the client sees isError, in-process callers
            # the same dict.
            return _fail({
                "tumblers": [], "ids": [], "collections": [],
                "warning": f"traverse: unknown purpose {purpose!r}",
            })
        effective_types: list[str] = resolved
    elif link_types:
        effective_types = list(link_types)
    else:
        effective_types = []

    depth = min(depth, _TRAVERSE_MAX_DEPTH)

    catalog = _get_catalog()
    if catalog is None:
        return _fail({"error": "traverse: catalog not available"})

    from nexus.catalog.tumbler import Tumbler  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

    seed_tumblers = []
    unparsed: list[str] = []
    for s in seeds:
        try:
            seed_tumblers.append(Tumbler.parse(s))
        except Exception:  # noqa: BLE001 — an unparseable seed is reported below, never raised
            unparsed.append(s)

    # nexus-4jwr0: no seed that parses is a caller error, not an empty graph.
    # Seeds that parse still walk when others do not; the warning names the rest.
    if not seed_tumblers:
        return _fail({
            "tumblers": [], "ids": [], "collections": [],
            "warning": f"traverse: no seed parses as a tumbler: {unparsed!r}",
        })
    warnings: list[str] = []
    if unparsed:
        warnings.append(f"traverse: dropped unparseable seeds {unparsed!r}")

    kw = dict(depth=depth, direction=direction, link_types=effective_types or None)
    if parsed_policy is not None:
        # nexus-jypmj.1.13: hand the engine the scope as a predicate it applies before its node cut.
        scope_filter = _engine_scope_filter(
            catalog, parsed_policy.allowed_collections, require_link_role=parsed_policy.require_link_role,
        )
        if scope_filter is not None:
            kw["scope_filter"] = scope_filter
    def walk(walk_kw: dict) -> Any:
        if len(seed_tumblers) == 1:
            return catalog.graph(seed_tumblers[0], **walk_kw)
        return catalog.graph_many(seed_tumblers, **walk_kw)

    result = walk(kw)
    if (
        parsed_policy is not None and "scope_filter" in kw and parsed_policy.require_link_role != "factual"
        and isinstance(result, dict) and isinstance(result.get("scope_filter"), dict)
        and result["scope_filter"].get("applied") is True and not isinstance(result.get("node_walk"), dict)
    ):
        # nexus-jypmj.18: the predicate ran (the marker says so) but the reply carries no node_walk, so a node behind
        # a removed relay would score as ``related`` and a role-filtering policy would drop it. The capability probe
        # said the engine sends one: a replica that predates it, or a rollback inside the probe's cache window.
        # Walk once more without the predicate and narrow by scope on the client, as an engine without node_walk is.
        _log.warning("traverse_node_walk_missing_rewalk", role=parsed_policy.require_link_role)
        kw = {k: v for k, v in kw.items() if k != "scope_filter"}
        result = walk(kw)

    nodes = result.get("nodes") or []
    if parsed_policy is not None:
        marker = result.get("scope_filter") if isinstance(result, dict) else None
        return _traverse_with_policy(
            catalog, nodes, result.get("edges") or [], seed_tumblers, parsed_policy,
            direction=direction, warnings=warnings,
            # The marker is the only evidence the predicate ran: a 200 from an engine that ignored the key
            # carries none, and then the walk is reported as the old engine's.
            engine_scope=marker if isinstance(marker, dict) and marker.get("applied") is True else None,
            node_walk=result.get("node_walk") if isinstance(result.get("node_walk"), dict) else None,
        )
    tumblers = [str(n.tumbler) for n in nodes if hasattr(n, "tumbler")]
    collections = sorted({
        n.physical_collection
        for n in nodes
        if hasattr(n, "physical_collection") and n.physical_collection
    })

    # Resolve chunk IDs from each node's CATALOG MANIFEST.
    #
    # nexus-bm8dd: this used to ask T3 for `ids_for_source(collection,
    # file_path)`. Chunk metadata has carried no source_path since RDR-102 D2
    # removed it from the schema, so that where-filter matched nothing and every
    # traverse returned ids=[] — silently, because the per-node except swallowed
    # it and an empty list is a legitimate answer. The manifest is the addressing
    # RDR-108 replaced it with: documents.tumbler -> document_chunks.chash, one
    # batched round-trip for every node instead of one T3 query per node.
    chunk_ids: list[str] = []
    if tumblers:
        try:
            seen_ids: set[str] = set()
            for rows in catalog.get_manifests(tumblers).values():
                for row in rows:
                    chash = getattr(row, "chash", "") or ""
                    if chash and chash not in seen_ids:
                        seen_ids.add(chash)
                        chunk_ids.append(chash)
        except Exception as exc:  # noqa: BLE001 — ids are an enrichment; the walk still answers
            # nexus-4jwr0: the tumblers still come back, but an empty ids from a
            # failed lookup must not read as documents with no chunks.
            _log.warning("traverse_manifest_lookup_failed", error=str(exc), exc_info=True)
            chunk_ids = []
            warnings.append(f"traverse: chunk ids unavailable, manifest lookup failed: {type(exc).__name__}: {exc}")

    # nexus-zdzm5: the docstring said ids was always empty while it carried
    # every manifest chash of every reachable document, uncapped (1,196 ids,
    # 86 KB, from one two-hop walk in the 7.64.1 shakeout). Cap it, and say so.
    from nexus.db.limits import MAX_QUERY_RESULTS  # noqa: PLC0415 — deferred, like this function's other imports

    out: dict = {"tumblers": tumblers, "ids": chunk_ids[:MAX_QUERY_RESULTS],
                 "collections": collections}
    if len(chunk_ids) > MAX_QUERY_RESULTS:
        out["ids_truncated"] = {"total": len(chunk_ids), "kept": MAX_QUERY_RESULTS}
    if warnings:
        out["warning"] = "; ".join(warnings)
    return out


def _live_collection_names(catalog: Any) -> tuple[str, ...]:
    """The live registered collection names, read through ``catalog`` once per plan run (nexus-jypmj.19).

    Inside a plan run (:func:`~nexus.plans.traversal_policy.registry_listing_scope`, opened by ``plan_run``) the
    steps share one listing, every corpus prefix included, so a multi-step run reads the registry once. Nothing
    outlives the run: a later run, after an index or ``store_put`` registered a collection, reads it afresh. A
    cache keyed on the catalog handle would not work, since ``_get_catalog()`` returns a new handle per call.
    Outside a run (a direct ``traverse``) every call reads. A failed read raises and keeps nothing. Routing reads
    the live view only (nexus-bc7ps): a quarantine-<name> row must not reach the predicate.
    """
    from nexus.plans import traversal_policy as tp  # noqa: PLC0415 — deferred, like traverse's other imports

    def read() -> tuple[str, ...]:
        return tuple(sorted({
            str(row["name"]) for row in catalog.list_collections(lifecycle_state="live")
            if isinstance(row, dict) and row.get("name")
        }))

    listing = tp.active_registry_listing()
    return read() if listing is None else listing.get(read)


def _engine_scope_filter(catalog: Any, scope: Any, *, require_link_role: str = "factual") -> "dict | None":
    """The ``scope_filter`` predicate for the engine's ``/traverse``, or ``None`` when none can or need be sent.

    None for an unrestricting scope (none, ``all``), for a catalog that does not advertise
    ``catalog_graph_scope_filter_supported`` (an engine, or an edge that trims ``/version``, without the
    predicate; a catalog handle with no probe at all; a test double: only a real ``True`` counts), and for a
    scope that cannot be expressed as one request. A subtree is sent as its tumbler prefix and one full
    collection name as itself. A corpus prefix is resolved against the registry to the registered collections
    it admits (``ScopeConstraint.admits``, the one place the prefix rule lives), so the engine only ever compares
    names. A registry that cannot be read, or one that names more collections than the engine accepts, sends
    nothing: the walk is then the old engine's and is disclosed as such.

    A single-role policy (*require_link_role* other than ``factual``) sends the predicate only to an engine that
    advertises ``catalog_graph_node_walk_supported`` (nexus-jypmj.18). The predicate removes an out-of-scope relay
    and its edges, so without the engine's per-node depth and role a node reached only through one scores as
    ``related`` and a role-filtering policy drops it (G06: 25 of 30 in-scope documents). Such a policy walks
    unfiltered on an older engine and narrows by scope client-side, as it did before the predicate existed.
    """
    from nexus.plans import traversal_policy as tp  # noqa: PLC0415 — deferred, like traverse's other imports

    if not tp.is_scoped(scope):
        return None
    try:
        probe = getattr(catalog, "supports_graph_scope_filter", None)
        supported = callable(probe) and probe() is True
    except Exception as exc:  # noqa: BLE001 — a capability probe never fails the walk; the old-engine path is the answer
        _log.warning("traverse_scope_filter_probe_failed", error=str(exc))
        return None
    if not supported:
        return None
    if require_link_role != "factual":
        try:
            walk_probe = getattr(catalog, "supports_graph_node_walk", None)
            carries_walk = callable(walk_probe) and walk_probe() is True
        except Exception as exc:  # noqa: BLE001 — a capability probe never fails the walk; the unfiltered walk is the answer
            _log.warning("traverse_node_walk_probe_failed", error=str(exc))
            carries_walk = False
        if not carries_walk:
            return None
    if scope.kind == "subtree":
        return {"subtree": scope.value}
    if scope.kind == "collection":
        return {"collections": [scope.value]}
    try:
        names = sorted(n for n in _live_collection_names(catalog) if scope.admits(n))
    except Exception as exc:  # noqa: BLE001 — no predicate we could not build is sent; the walk is disclosed as unscoped-by-engine
        _log.warning("traverse_scope_filter_registry_failed", scope=scope.value, error=str(exc))
        return None
    if len(names) > tp.MAX_SCOPE_FILTER_COLLECTIONS:
        _log.warning("traverse_scope_filter_too_many_collections", scope=scope.value, collections=len(names))
        return None
    return {"collections": names}


def _traverse_policy_failed(reason: str, *, warnings: list[str] | None = None) -> dict:
    """The graph stream a failed traversal policy leaves: nothing, with a warning (RDR-232 s3).

    The primary and vector streams are the caller's other steps and keep running; this one never
    falls back to an unrestricted walk. ``contained`` is False so no diagnostic reads it as safe.
    """
    _log.warning("traverse_policy_failed", reason=reason)
    return {
        "tumblers": [], "ids": [], "collections": [], "chunk_collections": [],
        "traversal": {"policy_applied": False, "policy_failed": True, "contained": False, "reason": reason},
        "warning": "; ".join([*(warnings or []), f"traverse: traversal policy failed ({reason}); graph evidence omitted"]),
    }


def _traverse_with_policy(
    catalog: Any, nodes: list, edges: list, seeds: list, policy: Any,
    *, direction: str, warnings: list[str], engine_scope: "dict | None" = None, node_walk: "dict | None" = None,
) -> dict:
    """``traverse`` under a :class:`~nexus.plans.traversal_policy.TraversalPolicy` (RDR-232 s3).

    Order is the contract: the policy selects documents from the walk BEFORE any manifest is read,
    so out-of-scope documents cannot spend the chunk budget, then the budget is split per document.
    """
    from nexus.plans import traversal_policy as tp  # noqa: PLC0415 — deferred, like traverse's other imports

    try:
        kinds: "dict[str, str] | None" = None
        if policy.allowed_owners:
            # nexus-jypmj.1.18: the owner filter applies to project-owned collections only, the same rule the
            # vector stream applies; traversal_policy is stdlib-only, so the kind of each walked collection
            # is read here by the one seam the vector filter uses.
            from nexus.plans.owner_narrowing import collection_kind  # noqa: PLC0415 — deferred, like traverse's other imports

            kinds = {c: collection_kind(c) for c in {str(getattr(n, "physical_collection", "") or "") for n in nodes}}
        selection = tp.select_documents(
            nodes, edges, seeds, policy, direction=direction, collection_kinds=kinds, engine_scope=engine_scope,
            node_walk=node_walk,
        )
    except Exception as exc:  # noqa: BLE001 — any policy failure omits the graph stream; it never widens
        return _traverse_policy_failed(f"{type(exc).__name__}: {exc}", warnings=warnings)
    report = selection.report
    if report["possibly_truncated"]:
        # The count nexus-jypmj.1.12 reads over a window of live traffic: the engine's own
        # graph_node_limit log carries no caller, this one does (the policy scope).
        _log.warning(
            "traverse_graph_node_cap", nodes=report["nodes_walked"], cap=tp.MAX_GRAPH_NODES,
            caller_scope=policy.allowed_collections.value,
        )
        warnings.append(
            f"traverse: the engine returned {report['nodes_walked']} nodes, its {tp.MAX_GRAPH_NODES}-node cap; "
            "the walk is possibly truncated and is not reported as contained"
        )
    if report["secondary_omitted"]:
        warnings.append(
            "traverse: the engine cut this scoped walk at its node cap without the scope predicate "
            "(catalog_graph_scope_filter_supported absent, its scope_filter marker missing from the reply, or a "
            "single-role policy on an engine without catalog_graph_node_walk_supported), "
            "so the cut may have spent its slots on out-of-scope documents; secondary graph evidence omitted, "
            "only the seed documents are returned"
        )

    manifests: dict[str, list] = {}
    if selection.kept:
        try:
            manifests = {str(k): v for k, v in catalog.get_manifests(list(selection.kept)).items()}
        except Exception as exc:  # noqa: BLE001 — ids are an enrichment; the retained documents still answer
            _log.warning("traverse_manifest_lookup_failed", error=str(exc), exc_info=True)
            warnings.append(f"traverse: chunk ids unavailable, manifest lookup failed: {type(exc).__name__}: {exc}")
    pairs, total = tp.allocate_chunks(
        selection.kept,
        {doc: [getattr(r, "chash", "") or "" for r in rows] for doc, rows in manifests.items()},
        policy.max_chunks,
    )
    out: dict = {
        "tumblers": list(selection.kept),
        "ids": [chash for _doc, chash in pairs],
        "collections": sorted({c for c in selection.collections.values() if c}),
        "chunk_collections": [selection.collections[doc] for doc, _chash in pairs],
    }
    if total > len(pairs):
        out["ids_truncated"] = {"total": total, "kept": len(pairs)}
    out["traversal"] = report
    if warnings:
        out["warning"] = "; ".join(warnings)
    return out


# ── nx_answer helpers (RDR-080) ───────────────────────────────────────────────

#: Maximum inputs passed to an operator before auto-inserting a rank winnow.
_OPERATOR_MAX_INPUTS: int = 100

#: Minimum confidence for a plan_match result to count as a hit.
_PLAN_MATCH_MIN_CONFIDENCE: float = 0.40

#: JSON schema for the inline plan-miss planner.
_PLANNER_SCHEMA: dict = {
    "type": "object",
    "required": ["steps"],
    "properties": {
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["tool", "args"],
                "additionalProperties": False,
                "properties": {
                    "tool": {"type": "string"},
                    "args": {"type": "object"},
                },
            },
        },
    },
    "additionalProperties": False,
}

#: Retrieval-scoping guidance included in the inline-planner prompt,
#: right after the question and the live collection-name hint (RDR-200
#: Phase 1b, nexus-rl59s). Measured cause this closes: composed
#: retrieval steps reached the caller's primary source on only 7-9 of
#: 24 gate questions, against 24/24 for a flat search that (a) named
#: the collection holding the question's artifact and (b) rephrased
#: the query as content-shaped text instead of the raw question (T2
#: ``nexus/gate-result-rdr200-phase1b-2026-09-01``). This block states
#: both fixes as imperative rules, in the order the planner should
#: apply them: scope first, then phrase the query, then prefer narrow
#: steps over one broad one.
_PLANNER_SCOPING_RULES = """\
Retrieval scoping rules — apply BEFORE writing any retrieval step:

1. If the question NAMES an artifact — a paper or author, an RDR
   number, a file path or module, a spec — emit ONE retrieval step PER
   NAMED ARTIFACT, scoped to the collection that holds it:
     * a paper or author      -> the matching knowledge__ collection,
       matched BY NAME from the "Available collection names" list above.
     * "RDR-NNN"               -> an rdr__ collection.
     * "src/..." or a module  -> a code__ collection.
     * documentation           -> a docs__ collection.
   When no single collection is obvious, use
   corpus="knowledge,code,docs,rdr" (the four-prefix default) instead
   of guessing one collection.

2. NEVER pass the question text itself as `query`/`question`. Write a
   CONTENT-SHAPED query instead — the terms a matching passage would
   actually contain: the paper's title or section topic, the
   function/class name, the RDR's subject. For a multi-part question,
   emit SEPARATE retrieval steps with SEPARATE content-shaped queries,
   one per part.

3. Prefer TWO scoped searches over one broad one. Hydrate
   (store_get_many) each retrieval step's results before reasoning
   over them.
"""

#: Tool-signature hint text included in the inline-planner prompt so the
#: LLM generates args that match the actual MCP tool contracts.  Without
#: this, the planner typically emits ``operator_extract(corpus=..., query=...)``
#: — tokens the tool's signature doesn't accept — and the step fails with
#: ``missing required argument 'inputs'/'fields'``.
_PLANNER_TOOL_REFERENCE = """\
Use ONLY these tools (bare names; the runner maps them to MCP calls).

=== Retrieval tools ===
Each returns {"ids": [...], "tumblers": [...], "distances": [...], "collections": [...]}.
THEY DO NOT RETURN CONTENT. To get text, chain into store_get_many.

  search(query, corpus="knowledge,code,docs,rdr", limit=10, topic="", where="")
      - `query` is a CONTENT-SHAPED search string — never the raw
        question text (see "Retrieval scoping rules" above).
      - `corpus` accepts "all" (also admits quarantine-* — avoid unless
        you mean it), a single collection name (e.g.
        "knowledge__dt-papers"), a prefix (rdr/knowledge/code/docs), OR
        a comma-separated list of prefixes/collection names — e.g.
        "knowledge,code,docs,rdr", the four-prefix default this runner
        falls back to when nothing else scopes the step. Prefer a
        named collection over the default whenever the question names
        a specific artifact.
      - Output: {ids, tumblers, distances, collections}

  query(question, corpus="knowledge,code,docs,rdr", limit=10, author="", content_type="",
        subtree="", follow_links="", depth=1)
      - `question` is a CONTENT-SHAPED search string — same rule as
        `search`'s `query`, never the raw question text.
      - Document-level retrieval with catalog-aware routing.
      - Output: {ids, tumblers, distances, collections}
      - `corpus` accepts the same forms as `search` above: "all", a
        prefix, a full collection name, or a comma-separated list.
      - Scope filter guidance: prefer `corpus=<collection>`
        for project scoping. The `author` filter matches the catalog
        `author` column, which is rarely populated for RDR/docs; setting
        `author=<repo-name>` almost always returns zero rows. Only use
        `author=` when you know the catalog has it (e.g. knowledge docs
        where an explicit author tag was registered). The same caveat
        applies to `content_type=`: it matches exact values like
        `"rdr"`, `"code"`, `"prose"`, `"knowledge"`, not free-form tags.

  traverse(seeds, link_types=[...] OR purpose="<name>", depth=1, direction="both")
      - Walk catalog edges from seed tumblers.
      - `seeds` is a list of tumbler strings. Specify EITHER link_types
        (e.g. ["implements"]) OR purpose ("find-implementations",
        "decision-evolution", "reference-chain", "documentation-for") —
        never both. Depth capped at 3.
      - Output: {tumblers, ids, collections}

=== Content hydration ===
  store_get_many(ids=[...], collections="knowledge")
      - Batch hydration — turn IDs into actual text.
      - `ids` MUST come from a prior retrieval step: ids=$step1.ids
      - `collections` MUST come from a prior retrieval step:
        collections=$step1.collections
      - Output: {contents: [str, ...], missing: [str, ...]}

=== Operators (LLM-backed) ===
Each takes hydrated text as input: pass $stepN.contents, never raw tumblers.
`check` and `verify` (listed last) also take `ids` + `collections` straight
from a retrieval step; the runner hydrates them and keeps each item's source.

  extract(inputs, fields)
      - `inputs` is a JSON array of content strings. Pass $stepN.contents
        where step N was store_get_many.
      - `fields` is a comma-separated string like "topic,decision,year".
      - Output: {extractions: [dict, ...]}

  rank(items, criterion)
      - `items` is a JSON array. `criterion` is a string.
      - Output: {ranked: [...]}

  compare(items, focus="")
      - `items` is a JSON array.  `focus` is an optional axis.
      - Output: {comparison: str or {dict}}

  summarize(content, cited=false)
      - `content` is a SINGLE string (not a list).  Pass one of:
          * $stepN.contents when step N is store_get_many (runner will
            auto-join the list into a single string).
          * A literal string.
      - Output: {summary: str}

  generate(template, context, cited=false)
      - `template` is a natural-language instruction; `context` follows
        the rules of summarize.content: one $stepN.field reference, a
        JSON list of them, or a literal string with no reference in it.
        To pass several sources write context=[$step3.contents,
        $step4.contents], never one string that quotes them.
      - Output: {output: str}

  check(check_instruction, ids, collections, items)
      - Tests a claim across the retrieved items. Feed it ids=$step1.ids and
        collections=$step1.collections (the runner hydrates them and keeps
        each item's source); `check_instruction` is the claim or question.
        Instead of ids, `items` may be a JSON array of hydrated texts
        (items=$stepN.contents); the items then carry no source of their own.
      - Output: {ok, evidence: [{item_id, quote, role, state, span,
        tumbler, chash, collection}], rejected, uncovered, requires_review}.
        Only an evidence item whose state is "bound" is a valid witness.

  verify(claim, ids, collections)
      - Tests ONE claim against the retrieved passages. `claim` is the
        assertion to test and is REQUIRED: a verify step with ids and no
        claim fails the plan, it is never filled in for you. Its evidence is
        `ids` (or `evidence` text, or the output of the operator step right
        before it, unless that step is a check or verify); a verify step with
        none of these fails the plan too.
      - Output: {verified, reason, evidence: [same items as check],
        rejected, requires_review, citations}.

=== Correct chain patterns ===

Pattern A (search → hydrate → operate):
  step1: search(query="<content-shaped terms>", corpus="knowledge__dt-papers")
                                               → {ids, tumblers, collections}
  step2: store_get_many(ids=$step1.ids,
                        collections=$step1.collections)
                                               → {contents, missing}
  step3: summarize(content=$step2.contents)    → {summary}

Pattern B (operator auto-hydration shortcut):
  step1: search(query="<content-shaped terms>", corpus="knowledge,code,docs,rdr")
  step2: summarize(ids=$step1.ids,
                   collections=$step1.collections)
    # Runner auto-calls store_get_many for you when an operator step
    # receives `ids` + `collections`.  Skips the explicit hydration step.

=== Step-output reference plumbing ===
  $stepN.<field> — e.g. $step1.ids, $step2.contents.  Never $stepN alone.
  The <field> must be one the tool actually returns (see output contracts
  above).  A mismatch fails with PlanRunStepRefError.
  An argument value is EITHER exactly one $stepN.<field> reference OR a JSON
  list of such references.  Never put a reference inside other text
  ("Code: $step3.contents") or inside an object ({"a": "$step3.contents"}):
  the runner does not substitute it, and the run fails with
  PlanRunStepRefError before any step dispatches.

=== Forbidden tools ===
  Do NOT emit mcp__plugin_conexus_nexus-catalog__* names — use traverse.
  Do NOT emit Read, Grep, Bash, Write, or web_* — they are not part of
  the plan dispatcher.
"""


def _nx_answer_match_is_hit(
    confidence: float | None,
    threshold: float = _PLAN_MATCH_MIN_CONFIDENCE,
) -> bool:
    """Return True when a plan_match confidence qualifies as a hit.

    ``confidence is None`` (FTS5 sentinel, RF-11) is always a hit.
    Numeric confidence must be >= *threshold*. RDR-092 Phase 2 Option A
    makes the threshold caller-overridable: the default tracks the
    RDR-079 P5 calibration (0.40), and verb skills that have validated
    a stricter floor (0.50 per R9) can pin it per-call.
    """
    if confidence is None:
        return True
    return confidence >= threshold


def _nx_answer_normalize_scope(scope: str) -> tuple[str, str | None]:
    """Normalize the ``nx_answer`` *scope* argument; return
    ``(normalized_scope, warning_or_None)``.

    RDR-137 followup (nexus-n1908): ``scope`` is a SINGLE corpus prefix
    (``"knowledge"``) or catalog subtree (``"1.2"``). A comma-list like
    ``"rdr,code,docs"`` is malformed — it filters retrieval to a
    literal collection named ``"rdr,code,docs"`` (which matches
    nothing), and the empty retrieval then lets the operator
    subprocess synthesize a confident off-topic answer from its
    ambient SessionStart hook context. Treating an unparseable
    comma-scope as "no scope" (broad search) turns a silent wrong
    answer into a correct broad answer plus an operator-visible
    warning. Whitespace-only scope normalizes to ``""`` as well.
    """
    s = (scope or "").strip()
    if "," in s:
        return "", (
            f"scope {scope!r} is a comma-list; scope expects a single "
            f"corpus prefix or catalog subtree. Treating as unscoped "
            f"(broad search). Pass one scope token to filter."
        )
    return s, None


def _nx_answer_is_empty_retrieval(steps: "list") -> bool:
    """Return True when a plan's retrieval steps collectively returned
    zero evidence.

    RDR-137 followup (nexus-n1908): when a plan HAS retrieval steps
    (steps carrying an ``ids`` or ``tumblers`` list) but every one of
    them came back empty, the final synthesis step (a ``generate`` /
    ``summarize`` ``claude -p`` subprocess) is at risk of latching onto
    its ambient SessionStart hook context and confidently answering an
    unrelated "describe my environment" instead of signalling the
    miss. Detecting zero-evidence lets ``nx_answer`` return an explicit
    no-match message instead of the misleading synthesis.

    Conservative by construction (never over-fires on the canonical
    query path): only considers a plan "retrieval-bearing" when at
    least one step exposes an ``ids`` or ``tumblers`` key. A pure
    ``generate`` plan (no retrieval) is exempt — it legitimately
    synthesizes without evidence.
    """
    had_retrieval = False
    total_evidence = 0
    for step_out in steps:
        if not isinstance(step_out, dict):
            continue
        # RDR-232 (nexus-jypmj.1.3): a step skipped for a scope conflict is a
        # retrieval step that contributed nothing, whatever else its output holds.
        if isinstance(step_out.get("scope_conflict"), dict):
            had_retrieval = True
        ids = step_out.get("ids")
        tumblers = step_out.get("tumblers")
        if isinstance(ids, list):
            had_retrieval = True
            total_evidence += len(ids)
        if isinstance(tumblers, list):
            had_retrieval = True
            total_evidence += len(tumblers)
    return had_retrieval and total_evidence == 0


def _nx_answer_reserved_stream_is_evidence(stream: "ReservedStream | None") -> bool:
    """Whether the runner merged a reserved primary stream into a reduction (RDR-232, nexus-jypmj.1.8).

    The empty-retrieval guard looks at the retrieval steps' ids and tumblers only. A resolved source
    whose vector and graph streams found nothing still feeds the reducer its primary chunks and T2
    records, so a merged, non-empty reserved stream is evidence and the reducer's answer stands. A
    stream no operator consumed (``merged`` false) reached no reducer and is not.
    """
    from nexus.plans.reserved_stream import reserved_stream_is_evidence  # noqa: PLC0415 — deferred; matches this module's convention

    return reserved_stream_is_evidence(stream)


def _nx_answer_scope_conflict_sentence(diagnostics: Any) -> str:
    """``scope conflict: step 1 (search) declares corpus 'code', ...`` for the no-match
    text, or ``""`` when no step conflicted (RDR-232 section 2a, nexus-jypmj.1.3)."""
    from nexus.plans.evidence import scope_conflict_clauses  # noqa: PLC0415 — deferred; matches this module's convention

    clauses = scope_conflict_clauses(diagnostics)
    return f"scope conflict: {'; '.join(clauses)}" if clauses else ""


def _plan_retrieval_step_basis(plan_json: str | dict | None) -> list[dict[str, Any]]:
    """Render *plan_json*'s retrieval-shaped steps as ``{step, tool,
    corpus, query}`` dicts, in step order.

    nexus-ivv4d (RDR-200 Phase 1c): the zero-evidence fallback is the one
    outcome where the matched plan's own parameters — which corpus each
    retrieval step scoped to, what it searched for — ARE the finding, and
    the return carried none of them. Every other degenerate shape leaks
    at least step vocabulary (a budget-warning ``basis:`` string) or
    collections (a listing reroute); this renders the same kind of
    signal for the zero-evidence path specifically.

    Reads the STEP DECLARATIONS from the matched plan template (unresolved
    ``$binding`` placeholders included) rather than the executed runner
    output — a zero-evidence run's step outputs carry no corpus/query
    fields at all (that is the defect), so the template is the only place
    this information exists. ``query`` is read from either the ``query``
    (``search``-shaped tools) or ``question`` (``query``-shaped tool) args
    key. Best-effort: any malformed ``plan_json`` yields ``[]`` rather than
    raising — this is diagnostic text, never load-bearing.
    """
    if isinstance(plan_json, str):
        try:
            plan = json.loads(plan_json)
        except (json.JSONDecodeError, TypeError):
            return []
    elif isinstance(plan_json, dict):
        plan = plan_json
    else:
        return []
    if not isinstance(plan, dict):
        return []
    steps = plan.get("steps")
    if not isinstance(steps, list):
        return []
    from nexus.plans.runner import _CORPUS_QUERY_TOOLS  # noqa: PLC0415 — deferred; matches this module's convention

    basis: list[dict[str, Any]] = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        tool = step.get("tool")
        # nexus-x79ne code review (T2 [24198]): excludes ``store_get_many``
        # — a hydration call with no corpus/query args of its own, whose
        # inclusion here rendered a misleading ``corpus='' query=''`` line
        # that reads as a missing-scope defect rather than "not applicable".
        if not isinstance(tool, str) or tool not in _CORPUS_QUERY_TOOLS:
            continue
        args = step.get("args") if isinstance(step.get("args"), dict) else {}
        corpus = args.get("corpus", "")
        query = args.get("query")
        if query is None:
            query = args.get("question", "")
        basis.append({
            "step": index,
            "tool": tool,
            "corpus": str(corpus) if corpus is not None else "",
            "query": str(query) if query is not None else "",
        })
    return basis


def _render_retrieval_step_basis_text(plan_json: str | dict | None) -> str:
    """Human-readable ``step0=search(corpus='rdr', query='...')`` join of
    :func:`_plan_retrieval_step_basis`, for the zero-evidence fallback
    message (nexus-ivv4d). Returns a named placeholder rather than an
    empty string when the plan has no retrieval-shaped steps, so the
    absence itself is visible rather than reading as an omission bug.
    """
    basis = _plan_retrieval_step_basis(plan_json)
    if not basis:
        return "(no retrieval-shaped steps in plan)"
    return "; ".join(
        f"step{b['step']}={b['tool']}(corpus={b['corpus']!r}, query={b['query']!r})"
        for b in basis
    )


def _render_zero_evidence_step_basis_text(
    *, resolved_step_args: "list[dict[str, Any]] | None", plan_json: str | dict | None,
) -> str:
    """Prefer the RUNNER'S resolved corpus/query per step over the static
    plan template (nexus-ivv4d code review, T2 [24198]).

    A plan template that leaves ``corpus`` unset does not mean "no
    corpus" — the runner fills it in at dispatch time via a
    plan-scope -> caller-scope -> ``_PLAN_STEP_DEFAULT_CORPUS``
    fall-through (``nexus.plans.runner``: ``_apply_scope_to_args`` ->
    ``_apply_caller_scope_to_args`` -> ``_apply_default_corpus_to_args``).
    :func:`_render_retrieval_step_basis_text` reading the STATIC template
    alone rendered ``corpus=''`` for exactly the corpus-scoping-failure
    class this diagnostic exists to expose — the runner's own
    ``PlanResult.resolved_step_args`` (captured post-fall-through, at
    dispatch time, before the tool call — a zero-evidence result
    envelope's own ``collections`` field is empty in exactly this case,
    so it can never substitute) is the ground truth when available.

    Falls back to the static-template renderer only when
    *resolved_step_args* is empty/``None`` — e.g. a ``PlanResult`` from
    before this field existed, or a run whose only steps were
    operator/bundle steps with no isolated corpus/query-shaped dispatch
    at all.

    Defensive ``isinstance`` check (not a bare truthy/``None`` check,
    same posture as ``_budget_exhausted_response``'s own guard): a bare
    ``MagicMock``'s unconfigured ``.resolved_step_args`` attribute is
    itself a (truthy, non-``None``, non-iterable-as-a-list) ``MagicMock``
    — a test double built before this field existed must fall back
    cleanly, never raise.
    """
    if isinstance(resolved_step_args, list) and resolved_step_args:
        return "; ".join(
            f"step{a.get('step_index')}={a.get('tool', '')}"
            f"(corpus={str(a.get('corpus') or '')!r}, "
            + (f"subtree={str(a['subtree'])!r}, " if a.get("subtree") else "")
            + f"query={str(a.get('query') or '')!r})"
            + (" [skipped]" if a.get("skipped") else "")
            for a in resolved_step_args
        )
    return _render_retrieval_step_basis_text(plan_json)


#: Common English stop-words stripped when synthesizing a grown plan's
#: ``name`` from the question. Kept narrow on purpose; aggressive
#: filtering drops the content words R10 needs for match-text signal.
_GROWN_PLAN_NAME_STOP_WORDS: frozenset[str] = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "to", "of", "for", "in", "on", "at", "by", "with", "from", "about",
    "and", "or", "but", "so", "as",
    "how", "what", "why", "when", "where", "who", "which",
    "do", "does", "did", "can", "could", "should", "would", "will",
    "this", "that", "these", "those",
    "i", "we", "you", "they", "it", "he", "she",
})


def _infer_grown_plan_verb(
    *,
    caller_dimensions: dict[str, Any] | None,
    plan_json: str,
) -> str:
    """Three-tier verb cascade for a grown plan. RDR-092 Phase 0b.

    Tier 1: caller-supplied ``dimensions["verb"]``.
    Tier 2: operator-shape inference from ``plan_json.steps``:
        compare step → analyze; extract+rank → analyze;
        traverse+search+summarize → research.
    Tier 3: ``"research"`` fallback.
    """
    if caller_dimensions:
        pinned = caller_dimensions.get("verb")
        if isinstance(pinned, str) and pinned.strip():
            return pinned.strip().lower()
    try:
        plan = json.loads(plan_json) if isinstance(plan_json, str) else plan_json
    except (json.JSONDecodeError, TypeError):
        return "research"
    steps = plan.get("steps") if isinstance(plan, dict) else None
    if not isinstance(steps, list):
        return "research"
    tools = {
        step.get("tool", "").strip().lower()
        for step in steps if isinstance(step, dict)
    }
    tools.discard("")
    if "compare" in tools:
        return "analyze"
    if {"extract", "rank"}.issubset(tools):
        return "analyze"
    if {"traverse", "search", "summarize"}.issubset(tools):
        return "research"
    return "research"


def _infer_grown_plan_name(
    question: str, *, max_words: int = 5,
) -> str:
    """Kebab-case name from first 3-5 content words of *question*.

    RDR-092 Phase 0b. Drops a narrow set of common English stop-words
    (see :data:`_GROWN_PLAN_NAME_STOP_WORDS`), lowercases the rest, and
    joins up to *max_words* tokens with ``-``. Empty / whitespace-only
    input returns ``"grown-plan"`` so a grown row always has an
    identifier.
    """
    import re  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

    tokens = re.findall(r"[a-zA-Z0-9][a-zA-Z0-9_]*", question.lower())
    content = [t for t in tokens if t not in _GROWN_PLAN_NAME_STOP_WORDS]
    take = content[:max_words] if content else tokens[:max_words]
    return "-".join(take) or "grown-plan"


#: nexus-93cc6 D2: bounds on the generalizer's output. Shorter than a
#: sentence is degenerate; longer than this is prompt-injection-shaped or
#: runaway prose — either way the fail-soft contract says drop it and keep
#: today's verbatim-question match text.
_GROWN_MATCH_DESCRIPTION_MIN_CHARS: int = 40
#: v2 (pipeline measurement, 2026-08-31): v1's 1200 admitted 700-1000-char
#: abstract essays that scored BELOW the verbatim baseline at the 0.55
#: floor (14/24 vs 15/24) — verbose prose dilutes cosine. The winning
#: hand-written shape is ~300 chars, mostly example questions; 600 is the
#: hard quality gate, the prompt asks for 400.
_GROWN_MATCH_DESCRIPTION_MAX_CHARS: int = 600

_GROWN_MATCH_DESCRIPTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"description": {"type": "string"}},
    "required": ["description"],
}


@bound_to("nx_answer_plan_helpers")
async def _generalize_grown_match_description(
    *, question: str, plan_json: str,
) -> "str | None":
    """Generalized match-text description for a grown plan (nexus-93cc6 D2).

    One tool-free, cheap-tier ``claude_dispatch`` producing the shape the
    93cc6 spike validated (T2 [23880]): a 2-3 sentence statement of what
    the plan ANSWERS, followed by 4-6 short paraphrase exemplars — the
    builtin-template match-text shape, which measured +17pp paraphrase
    recall at the grown floor with zero precision cost against the
    verbatim-question baseline.

    FAIL-SOFT BY CONTRACT: every failure path — dispatch error, timeout,
    empty or out-of-bounds output — returns ``None``, which downstream
    means "synthesize match_text from the verbatim question", exactly
    today's behavior. The generalizer can only ever ADD recall; it must
    never block or delay-fail a grow (the grow itself is already
    best-effort), and it never touches the ``query`` column (the
    verbatim-repeat bypass keys on it).
    """
    try:
        from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — deferred: heavy import, grow path only

        steps_hint = plan_json[:1500]
        # Prompt v2 (measured, 2026-08-31): v1 asked for "2-3 sentences ...
        # then examples" and haiku wrote abstract essays that scored BELOW
        # the verbatim baseline; the compact exemplar-dense register is
        # what the spike validated. The examples ARE the match surface.
        prompt = (
            "Write a match-text description for a saved retrieval plan.\n\n"
            "The plan was grown from this question:\n"
            f"  {question}\n\n"
            "Its retrieval steps (JSON, truncated):\n"
            f"  {steps_hint}\n\n"
            "Produce ONE plain-text paragraph of AT MOST 400 characters: "
            "one short sentence stating what the plan answers, then 5-7 "
            "short paraphrased example questions users might ask, separated "
            "by question marks — the example questions must make up most of "
            "the text. Use concrete domain words from the question and "
            "steps; never abstract phrasing like 'best practices' or "
            "'guidance'. No markdown, no preamble, and do not repeat the "
            "original question verbatim."
        )
        result = await claude_dispatch(
            prompt,
            _GROWN_MATCH_DESCRIPTION_SCHEMA,
            # 45s, measured (2026-09-01): 20s killed all six live probe
            # dispatches mid-generation (claude -p subprocess startup +
            # generation wall, not bare API latency); 60s succeeded 6/6 and
            # 45s itself measured 5/6 with the sixth degrading fail-soft —
            # the accepted trade for a tighter wall bound.
            # This timeout IS the wall-time bound the reviewers asked to
            # see accounted: it extends a plan-miss SUCCESS run (already
            # 80-100s) by the dispatch wall, once per NOVEL question, and
            # only when a plan is actually being grown. Fire-and-forget
            # was considered and rejected (the no-fire-and-forget
            # directive; a detached task dies silently with the process).
            timeout=45.0,
            # Cheap alias on purpose: this is a bounded reformulation task,
            # the same tier the check/verify operators default to
            # (nexus-3mea3 precedent).
            model="haiku",
            operator="plan_grow_generalize",
        )
        description = str(result.get("description") or "").strip()
        if not (
            _GROWN_MATCH_DESCRIPTION_MIN_CHARS
            <= len(description)
            <= _GROWN_MATCH_DESCRIPTION_MAX_CHARS
        ):
            _log.info(
                "plan_grow_generalize_out_of_bounds",
                length=len(description),
            )
            return None
        _log.info(
            "plan_grow_generalize_ok",
            length=len(description),
        )
        return description
    except Exception:  # noqa: BLE001 — fail-soft by contract; the grow proceeds with the verbatim question
        _log.info("plan_grow_generalize_failed", exc_info=True)
        return None


def _nx_answer_classify_plan(match: Any) -> str:
    """Classify a matched plan: ``"single_query"`` | ``"needs_operators"``.

    nexus-nyry9.5 (RDR-196 .r5 review-fix, critic CRITICAL, T2
    review-nexus-nyry9.5): the prior three-way split additionally
    returned a third, retrieval-only literal for a multi-step plan
    with no operator tool call, and that bucket was exempt from
    ``nx_answer``'s ``budget_seconds`` deadline. A census of all 17
    real shipped builtin plans (``conexus/plans/builtin/*.yml``) found
    ZERO that classify that way — 2 are ``single_query``, 15 end in an
    operator — and the bucket's only "proof" of liveness was a
    hand-built ``plan_json`` fed directly to this function, never
    routed through a real ``plan_match()``. Per this bead's own
    no-live-test-from-a-real-match-means-dead rule, the bucket is
    deleted: everything that is not the single-step ``query()`` fast
    path now classifies as ``needs_operators`` and is budget-bound like
    any other ``plan_run`` execution, regardless of whether it actually
    contains an operator tool call. The name is a mild misnomer for a
    would-be-retrieval-only plan under this binary split — it now means
    "goes through Step 4 plan_run", not literally "contains an operator
    step" — kept as the surviving literal because callers/tests already
    key on it.

    nexus-h33x8.6 a4 fold-in (history, no longer load-bearing for
    classification since the two non-single_query cases collapsed):
    this used to distinguish plans by
    :func:`nexus.plans.bundle.is_operator_tool` — the authoritative
    operator-detection set ``plan_run``/``segment_steps`` actually
    dispatch against, broader than ``_OPERATOR_TOOL_MAP``'s bare names.
    """
    try:
        plan = json.loads(match.plan_json)
    except (json.JSONDecodeError, TypeError):
        return "needs_operators"
    steps = plan.get("steps") or []
    if len(steps) == 1 and steps[0].get("tool") == "query":
        return "single_query"
    return "needs_operators"


def _nx_answer_is_single_query(match: Any) -> bool:
    return _nx_answer_classify_plan(match) == "single_query"


def _fast_path_step_record(elapsed_ms: int, *, ok: bool) -> Any:
    """The single-query fast path's one ``query`` call as a ``sql`` StepRecord: no prompt ran, so its cost is the
    known zero ``plan_run`` records for a ``sql`` step (0 tokens, 0.0 USD, no cache dimension)."""
    from nexus.plans.runner import StepRecord  # noqa: PLC0415 — core imports the runner lazily

    return StepRecord(step_index=0, operator="query", source="sql", model=None, input_tokens=0, output_tokens=0,
                      cost_usd=0.0, elapsed_ms=elapsed_ms, ok=ok)


def _nx_answer_needs_operators(match: Any) -> bool:
    """Does this plan contain a genuine operator (``claude -p``) step?

    nexus-nyry9.5 (RDR-196 .r5 review-fix): DECOUPLED from
    ``_nx_answer_classify_plan`` — that function's return value now
    drives ONLY the single_query-fast-path-vs-everything-else split
    (its own docstring explains why classification stopped being
    operator-aware: the deadline exemption the distinction used to
    carry was deleted, and with it the reason to make the classifier
    itself operator-aware). This predicate is not consulted anywhere in
    ``nx_answer``'s own control flow — it exists purely so callers
    (tests) can ask "does this plan actually dispatch claude -p",
    independent of the fast-path/budget question, the same way it
    always could before the collapse.
    """
    from nexus.plans.bundle import is_operator_tool  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
    try:
        plan = json.loads(match.plan_json)
    except (json.JSONDecodeError, TypeError):
        return False
    steps = plan.get("steps") or []
    return any(is_operator_tool(step.get("tool", "")) for step in steps)


def _maybe_unwrap_output_envelope(text: str, *, max_depth: int = 3) -> str:
    """GH #555: unwrap nested ``{"output": "..."}`` envelopes.

    The ``operator_generate`` schema emits ``{"output": <prose>}``;
    when an ``extract -> generate`` bundle's terminal step receives a
    prior step's envelope as its ``context`` argument, claude -p has
    been observed emitting a recursive ``{"output": "{\\"output\\":
    \\"...\\"}"}`` shape (the model treats the envelope as raw text
    and re-wraps). This helper repeatedly tries to JSON-parse *text*;
    if the parse yields a single-key ``{"output": <str>}`` dict, it
    pulls the inner string and tries again. Bounded by *max_depth*
    so a malformed payload cannot infinite-loop.

    Returns *text* unchanged when:
      - it does not parse as JSON, OR
      - the parse yields anything other than a single-key dict
        whose only key is ``"output"`` and whose value is a string.

    Cheap (single ``json.loads`` per depth) and safe (the strict
    shape check guarantees no false unwraps on legitimate JSON).
    """
    current = text
    for _ in range(max(0, max_depth)):
        if not current or not current.lstrip().startswith("{"):
            break
        try:
            parsed = json.loads(current)
        except (json.JSONDecodeError, ValueError):
            break
        if (
            isinstance(parsed, dict)
            and len(parsed) == 1
            and "output" in parsed
            and isinstance(parsed["output"], str)
        ):
            current = parsed["output"]
            continue
        break
    return current


def _step_record_to_wire(step: Any) -> dict[str, Any]:
    """One :class:`~nexus.plans.runner.StepRecord` -> the wire shape
    ``POST /v1/telemetry/nx_answer_runs/record``'s optional ``steps[]``
    element expects (RDR-196 .p1c/.p1d; field names mirror
    ``TelemetryHandler.parseNxAnswerSteps`` verbatim). ``run_id`` is
    deliberately dropped — the engine assigns it server-side from the
    parent row inserted in the SAME transaction (``StepRecord``'s own
    docstring, runner.py).
    """
    return {
        "step_index":    step.step_index,
        "operator":      step.operator,
        "source":        step.source,
        "model":         step.model,
        "input_tokens":  step.input_tokens,
        "output_tokens": step.output_tokens,
        # nexus-ndoke: input_tokens is 2 on a CACHED prompt — the real size is
        # in one of these two. Omitting them is what made every per-plan cost
        # aggregate a mixture of cache-warm and cache-cold runs. getattr with a
        # None default so a StepRecord from an older in-flight object (or a
        # test double built before these fields existed) serialises as absent
        # rather than raising: absent is the engine's nullable column, and a
        # telemetry write must never crash its caller.
        "cache_read_input_tokens":
            getattr(step, "cache_read_input_tokens", None),
        "cache_creation_input_tokens":
            getattr(step, "cache_creation_input_tokens", None),
        "cost_usd":      step.cost_usd,
        "elapsed_ms":    step.elapsed_ms,
        "ok":            step.ok,
        "bundled_steps": list(step.bundled_steps),
    }


def _run_cost_usd(step_records: list[Any] | None, out_of_step_cost_usd: float | None = None) -> float | None:
    """The cost of one ``nx_answer`` run: every step's known cost plus the run's out-of-step dispatch cost
    (the inline planner's, nexus-jypmj.1.20, and the structured request extraction's, nexus-jypmj.9), or
    ``None`` when none is known, never a fabricated zero.

    The envelope's ``cost_usd`` and the stored ``nx_answer_runs.cost_usd`` both come from here, so
    they cannot disagree. *out_of_step_cost_usd* is the out-of-step dispatch share (``_out_of_step_cost_usd``),
    stored beside the run cost as ``nx_answer_runs.out_of_step_cost_usd``: ``None`` when no out-of-step call
    ran (a plan-match hit with extraction off or skipped).
    """
    known = [s.cost_usd for s in (step_records or []) if getattr(s, "cost_usd", None) is not None]
    if out_of_step_cost_usd is not None:
        known.append(out_of_step_cost_usd)
    return sum(known) if known else None


def _out_of_step_cost_usd(usage_sink: list[Any]) -> float | None:
    """The summed known cost of the dispatches captured in *usage_sink* (the inline planner's, and the
    structured request extraction's, nexus-jypmj.9), or ``None`` when none was captured or none reported a
    cost (a plan-match hit that made no extraction call dispatches nothing)."""
    known = [u.cost_usd for u in usage_sink if getattr(u, "cost_usd", None) is not None]
    return sum(known) if known else None


def _nx_answer_record_run(
    telemetry: Any,
    *,
    question: str,
    plan_id: int | None,
    matched_confidence: float | None,
    step_count: int,
    final_text: str,
    step_records: list[Any] | None,
    duration_ms: int,
    trace: bool,
    out_of_step_cost_usd: float | None = None,
    run_summary: "RunSummaryRecorder | None" = None,
    summary_outcome: str = "recorded",
    answer_text: str | None = None,
) -> None:
    """Persist one ``nx_answer_runs`` row (+ its ``step_records``, when any)
    via the telemetry store. Redacts when ``trace=False``.

    *answer_text* (nexus-ix3fj) is the run's FULL final text when the caller cuts *final_text* before this call; the
    summary records its length and class, so a payload cut at 2000 characters is still classified whole. ``None``
    means *final_text* is the whole text.

    *run_summary* (RDR-232 Phase 3, nexus-jypmj.3.5) is the call's summary recorder: when given, the run
    summary rides on the same ``/record`` write (with the stamp that finds the row again), under the store's
    capability rule, and the recorder is told what became of it. *summary_outcome* names the arm in the
    summary (``planner_failure``, ``handoff``). ``None`` keeps this write exactly as it was.

    nexus-pyzk7: routes through ``telemetry.record_nx_answer_run`` (the
    service's POST /v1/telemetry/nx_answer_runs/record), not a raw
    ``.conn`` the service lacks.

    ``cost_usd`` (RDR-196 .p1d, nexus-nyry9.10 — replaces 9 former
    hardcoded-zero-cost literals, one per call site): the SUM of every step's
    ``cost_usd`` that is not ``None``, PLUS *out_of_step_cost_usd* when the run
    made an out-of-step call (the inline planner on a plan miss, nexus-jypmj.1.20,
    or the request extraction, nexus-jypmj.9; neither is a step's, so the run
    cost may exceed the step sum), or ``None`` when no step and no out-of-step
    call reports a known cost — an empty *step_records* with no
    out-of-step cost trivially falls into the latter
    (sum of nothing is "unknown", never a fabricated zero). This is
    deliberately a BLANKET rule, not case-by-case: a call site with
    genuinely zero steps still gets ``None`` here rather than an invented
    ``0.0``. The single-step fast path, which bypasses ``plan_run``, used to
    be one; it now records its one ``query`` as a ``sql``-source StepRecord
    (:func:`_fast_path_step_record`, the known zero a ``sql`` step records),
    so its run cost reads ``0.0`` plus any out-of-step cost (nexus-7fku2.2.3:
    the unknown cost stopped the RDR-134 A/B's spend guard).
    """
    q = question if trace else "[redacted]"
    text = final_text if trace else "[redacted]"
    steps = step_records or []
    cost_usd = _run_cost_usd(steps, out_of_step_cost_usd)
    wire_steps = [_step_record_to_wire(s) for s in steps] or None
    summary = None
    created_at = None
    extra: dict[str, Any] = {}
    if run_summary is not None:
        summary = run_summary.prepare(
            telemetry, outcome=summary_outcome, plan_id=plan_id, step_count=step_count,
            duration_ms=duration_ms, cost_usd=cost_usd,
            answer_text=final_text if answer_text is None else answer_text,
        )
        if summary is not None:
            created_at = _utc_now_iso()
            extra = {"run_summary": summary, "created_at": created_at}
    if out_of_step_cost_usd is not None:
        extra["out_of_step_cost_usd"] = out_of_step_cost_usd  # nexus-jypmj.5: absent when no out-of-step call ran, never 0.0
    try:
        telemetry.record_nx_answer_run(
            question=q, plan_id=plan_id, matched_confidence=matched_confidence,
            step_count=step_count, final_text=text, cost_usd=cost_usd,
            duration_ms=duration_ms, steps=wire_steps, **extra,
        )
    except Exception as exc:  # noqa: BLE001 — best-effort telemetry, must not crash caller (warned once via _warn_telemetry_drop)
        # Best-effort, but warn once so a service-mode drop is visible (the call
        # sites also swallow; this makes the failure mode observable). nexus-pyzk7.
        _warn_telemetry_drop("nx_answer_runs", exc)
        if run_summary is not None:
            run_summary.settle(
                telemetry, summary, question=q, created_at=created_at, sent=False, error=exc,
                final_text=text, duration_ms=duration_ms, step_count=step_count,
            )
        return
    if run_summary is not None:
        run_summary.settle(
            telemetry, summary, question=q, created_at=created_at, sent=summary is not None,
            final_text=text, duration_ms=duration_ms, step_count=step_count,
        )


def _utc_now_iso() -> str:
    """The instant a run record is stamped with, as ISO-8601 UTC (RDR-203: stamped once, before the first attempt)."""
    from datetime import datetime, timezone  # noqa: PLC0415 — stdlib import deferred to call site

    return datetime.now(timezone.utc).isoformat()


def _nx_answer_report_summary(telemetry: Any, *, ok: bool) -> "dict[str, Any] | None":
    """The summary of an ``nx_answer_report`` row: the report's verdict and nothing about the run it reports
    (the report cannot know that run's ``trace`` setting, so it carries no text at all). ``None`` when the
    engine does not keep a run summary; the store would drop it anyway, this keeps the drop logged once."""
    from nexus.plans.run_summary import RunSummaryRecorder  # noqa: PLC0415 — deferred; matches this module's convention

    recorder = RunSummaryRecorder(trace=False, readback=False, kind="continuation_report")
    return recorder.prepare(telemetry, outcome="report_ok" if ok else "report_failed", plan_id=None, step_count=0, duration_ms=0, cost_usd=None)


#: Literal no-result texts the single-step reroute path can synthesize. Kept as
#: an explicit set rather than a substring/emptiness heuristic: an answer that
#: merely MENTIONS "no results" is a real answer, and a heuristic that demoted
#: it would swap one wrong signal for another.
_EMPTY_ANSWER_TEXTS: frozenset[str] = frozenset({
    "no results.",
    "no results",
    "",
})


class PlanBindingUnsatisfiableError(ValueError):
    """A matched plan requires a typed binding nothing can supply.

    Raised instead of guessing. The alternative — binding ``""`` so the
    filter coerces to no-filter — restores results but lets a plan that
    MEANT to be type-scoped silently widen to the whole corpus, which is
    a data-correctness fallback of exactly the kind the project forbids.
    """

    def __init__(self, *, binding: str, plan_id: int, plan_name: str) -> None:
        self.binding = binding
        self.plan_id = plan_id
        self.plan_name = plan_name
        # nexus-0yrjr review: ONE definition of the taxonomy, in
        # nexus.plans.schema. It was briefly duplicated here — the same
        # two-hand-typed-constants drift the project already paid for
        # once (REQUIRED_ENGINE_VERSION / PINNED_SERVICE_TAG,
        # nexus-b6qlf). The matcher's offer-time gate and this run-time
        # refusal MUST agree, so they read the same object. Imported at
        # call time to match this module's deferred-import convention.
        from nexus.plans.schema import TYPED_BINDING_DOMAINS  # noqa: PLC0415 — deferred; matches this module's convention

        domain = TYPED_BINDING_DOMAINS.get(binding)
        hint = f" Its domain is {domain}." if domain else ""
        super().__init__(
            f"plan {plan_id} ({plan_name}) requires the binding "
            f"'{binding}', which has an enumerated or numeric domain and "
            f"was not supplied by the caller or by a plan default.{hint} "
            f"nx_answer will not infer it from the question text — doing "
            f"so filters the retrieval to nothing. Either call plan_run "
            f"directly with an explicit '{binding}', or treat this as a "
            f"mis-match: a plan requiring '{binding}' should not have been "
            f"selected for a question that does not specify one."
        )


def _nx_answer_caller_bindings(
    *,
    question: str,
    scope: str,
    bindings: dict[str, Any] | None,
) -> tuple[dict[str, Any], frozenset[str]]:
    """Build ``nx_answer``'s run bindings and declare what it can supply.

    Returns ``(run_bindings, available)``. ``available`` is handed to
    ``plan_match`` so it never offers a plan this call cannot run
    (nexus-0yrjr); ``run_bindings`` is what the runner receives. The two
    are derived together so they cannot disagree — a binding declared
    available but not bound would let the matcher offer a plan that then
    fails at dispatch.

    ``intent`` and ``_nx_scope`` are owned by ``nx_answer`` and applied
    last, so a caller cannot shadow the question or redirect the scope
    through *bindings*.

    ``None``-valued entries are dropped rather than declared: a null
    slips through JSON tool arguments easily, and treating it as supplied
    would reopen the offer-a-plan-that-cannot-run hole from the other
    side.

    ``source``, ``owner`` and ``project`` are the caller's evidence request
    (RDR-232, ``nexus.plans.evidence``), not plan bindings: they are removed
    here, before the run bindings and the availability set exist, so they
    never reach plan binding resolution or ``plan_match``. They are read
    separately by :func:`_nx_answer_evidence_request`.
    """
    # Typed bindings the question itself supplies, derived FIRST so an
    # explicit caller value always overrides one that was inferred
    # (nexus-7y4v0 follow-through). Without this, a plan requiring a typed
    # value is permanently unofferable to nx_answer, which binds only
    # `intent` — and the two templates in that state, find-by-author and
    # type-scoped-search, were written for question shapes that CARRY the
    # value they need. A template unreachable for the question it exists
    # to serve is an unreachable feature, not a safe default.
    #
    # Derivation is deliberately stubborn: an ambiguous question derives
    # nothing and the plan stays unofferable, which is today's behaviour.
    # A WRONG typed filter is the harmful outcome — schema.py records
    # plan 14 returning zero results on a bad content_type while the same
    # query without it returned the right paper first.
    from nexus.plans.binding_infer import infer_typed_bindings  # noqa: PLC0415 — deferred; matches this module's convention

    from nexus.plans.evidence import RESERVED_BINDINGS, split_reserved  # noqa: PLC0415 — deferred; matches this module's convention

    run: dict[str, Any] = dict(infer_typed_bindings(question))
    plan_bindings, _reserved = split_reserved(bindings)
    run.update(plan_bindings)
    for _name in RESERVED_BINDINGS:
        run.pop(_name, None)
    # The internal run bindings are nx_answer's own: a caller binding of the same name must not reach the
    # runner as the scope or the owner narrowing (nexus-jypmj.1.18; _nx_owners is set from the evidence
    # request after this, _nx_scope just below).
    from nexus.plans.owner_narrowing import OWNERS_BINDING  # noqa: PLC0415 — deferred; matches this module's convention

    run.pop(OWNERS_BINDING, None)
    run.pop("_nx_scope", None)
    run["intent"] = question
    if scope:
        run["_nx_scope"] = scope
    return run, frozenset(run)


def _nx_answer_owner_binding(request: EvidenceRequest) -> dict[str, str]:
    """The ``_nx_owners`` run binding for *request*: ``{}`` unless it carries an explicit, resolved owner
    qualifier (RDR-232, nexus-jypmj.1.18). Only an owner or project binding, or a catalog-subtree scope
    that serves as the qualifier, narrows the secondary streams; a corpus scope alone, an owner that
    resolution inferred, and a conflicting or unresolved qualifier do not."""
    from nexus.plans.owner_narrowing import OWNERS_BINDING, owners_binding_value, request_owners  # noqa: PLC0415 — deferred; matches this module's convention

    value = owners_binding_value(request_owners(request))
    return {OWNERS_BINDING: value} if value else {}


def _nx_answer_seconds_left(ceiling: float, deadline: float | None) -> float:
    """Seconds an evidence step may take: its fixed *ceiling*, or what is left of ``nx_answer``'s own
    absolute ``time.monotonic()`` *deadline* if that is shorter (never negative)."""
    left = ceiling if deadline is None else min(ceiling, deadline - time.monotonic())
    return max(left, 0.0)


def _nx_answer_split_kind_hint(
    dimensions: dict[str, Any] | None,
) -> "tuple[dict[str, Any] | None, Any]":
    """``(dimensions, hint)``: the caller's answer-kind hint taken out of *dimensions* (RDR-232 Phase 2,
    nexus-jypmj.2.2). ``dimensions`` is a hard superset filter over plans, and no plan carries an
    ``answer_kind`` dimension, so the hint must not reach ``plan_match``; it is read by the request
    coverage and nothing else. *dimensions* is returned untouched (same object) when it holds no hint."""
    if not dimensions or "answer_kind" not in dimensions:
        return dimensions, None
    rest = {k: v for k, v in dimensions.items() if k != "answer_kind"}
    hint = dimensions["answer_kind"]
    return (rest or None), hint


@bound_to("nx_answer_plan_helpers")
async def _nx_answer_request_coverage(
    *,
    question: str,
    scope: str,
    evidence_request: EvidenceRequest,
    explicit_kind: object,
    deadline: float | None,
    trace: bool,
    usage_sink: "list[Any] | None" = None,
) -> "RequestCoverage":
    """Build the request's :class:`~nexus.plans.request_coverage.RequestCoverage` before ``plan_match``.

    RDR-232 Phase 2 (nexus-jypmj.2.2): the result is reported (envelope, evidence diagnostics, one log event),
    decides whether the T2 lifecycle stream is read, and its answer kind is the request kind the answer-kind
    eligibility gate judges plan candidates by (nexus-jypmj.2.3; enforcing by default since nexus-jypmj.2.8, in
    shadow when ``NX_ANSWER_KIND_ELIGIBILITY=0`` or the extraction below is off). The deterministic first pass
    runs in-process and is timed on its own.
    The structured extraction (``NX_ANSWER_STRUCTURED_EXTRACT``, on by default, ``0`` turns it off) makes at most one
    direct dispatch under its own timeout, inside *deadline*, with its latency and cost in the coverage's
    ``extraction`` report. Never raises: a failure leaves the first-pass result.

    *usage_sink* (nexus-jypmj.9) is the run's out-of-step dispatch sink (``nx_answer``'s ``_out_of_step_usage_sink``):
    the extraction call's usage is added to it, so the run's ``cost_usd`` (envelope and stored row, through
    ``_run_cost_usd``) and the budget's running spend count the call like they count the inline planner's.
    """
    from dataclasses import replace  # noqa: PLC0415 — stdlib, branch-local
    from nexus.plans.request_coverage import (  # noqa: PLC0415 — deferred; matches this module's convention
        ExtractionReport,
        derive_request_coverage,
        extraction_enabled,
        extraction_model,
        extraction_timeout,
        log_fields,
        structured_extract,
    )

    started = time.monotonic()
    coverage = derive_request_coverage(
        question, scope=scope, evidence_request=evidence_request, explicit_kind=explicit_kind,
    )
    coverage = replace(coverage, derive_ms=int((time.monotonic() - started) * 1000))
    if extraction_enabled(_os.environ):
        left = _nx_answer_seconds_left(float("inf"), deadline)
        timeout = min(extraction_timeout(_os.environ), left)
        sink: list = []

        async def _dispatch(prompt: str, schema: dict, *, timeout: float, usage_sink: list) -> dict:
            from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — deferred; operator dispatch is a call-time import here

            # dispatch spends its timeout once per phase (first byte, then the rest), so twice the setting in
            # the worst case; an absolute deadline at now + timeout (or the answer's own, if sooner) holds the
            # whole call to the timeout and lets dispatch's own kill path end the claude -p tree.
            own = time.monotonic() + timeout
            return await claude_dispatch(
                prompt, schema, timeout=timeout, usage_sink=usage_sink,
                model=extraction_model(_os.environ),  # always explicit: haiku unless the setting names another
                operator="request_coverage_extract", deadline=own if deadline is None else min(own, deadline),
            )

        from nexus.operators.dispatch import _TIMEOUT_CLEANUP_GRACE_SECONDS  # noqa: PLC0415 — deferred, as above

        coverage = await structured_extract(
            coverage, question, dispatch=_dispatch, timeout=timeout, enabled=True, usage_sink=sink,
            seconds_left=left, cleanup_grace=_TIMEOUT_CLEANUP_GRACE_SECONDS + 1.0,
        )
        if usage_sink is not None:
            usage_sink.extend(sink)  # a call that failed after the model answered was still billed
    else:
        coverage = replace(coverage, extraction=ExtractionReport("disabled"))
    # A logger fetched per call (as nx_answer does), so a test's log capture sees the event.
    fields = _nx_answer_isolated("coverage_log", None, log_fields, coverage, trace=trace)
    if fields is not None:
        structlog.get_logger().info("nx_answer_request_coverage", **fields)
    return coverage


async def _nx_answer_evidence_request(
    *,
    bindings: dict[str, Any] | None,
    scope: str,
    deadline: float | None = None,
) -> EvidenceRequest:
    """Read the caller's evidence request from the reserved bindings and scope.

    RDR-232 Phase 1 (nexus-jypmj.1.2). The catalog is consulted only when
    ``owner`` or ``project`` is a name rather than a tumbler; the lookup is
    the same owner-name resolution ``scope`` uses. Never raises: a failure
    is carried in the returned request and disclosed in the envelope.

    The lookup is blocking catalog I/O, so a request that names an owner or project runs in a worker thread
    (a call with no reserved binding touches neither the catalog nor a thread). It is bounded by
    ``PrimaryEvidenceCaps.max_seconds`` and *deadline* (``nx_answer``'s own, absolute ``time.monotonic()``):
    no lookup starts past it, and a lookup that has not returned by then makes the qualifier ``unresolved``
    with the deadline as the reason, never a guess (nexus-jypmj.1.9 code review F2).
    """
    import asyncio  # noqa: PLC0415 — stdlib, branch-local
    from nexus.plans.evidence import (  # noqa: PLC0415 — deferred; matches this module's convention
        OwnerNameError,
        build_evidence_request,
        catalog_name_lookup,
        split_reserved,
    )
    from nexus.plans.primary_evidence import DEFAULT_CAPS  # noqa: PLC0415 — deferred; matches this module's convention

    _, reserved = split_reserved(bindings)
    if not reserved:
        def _none_named(name: str) -> str:
            raise OwnerNameError("no owner or project was named")  # unreachable: no reserved binding, no lookup

        return build_evidence_request(bindings, scope=scope, name_lookup=_none_named)
    ceiling = DEFAULT_CAPS.max_seconds
    end = time.monotonic() + _nx_answer_seconds_left(ceiling, deadline)
    stopped = (
        f"the owner lookup stopped at the deadline (at most {ceiling:g} s, or the answer's own budget if that "
        "was shorter)"
    )

    def _lookup(name: str) -> str:
        # Lazy: a tumbler-shaped owner needs no catalog at all. No lookup starts past the deadline.
        if time.monotonic() >= end:
            raise OwnerNameError(stopped)
        return catalog_name_lookup(_get_catalog())(name)

    def _build() -> EvidenceRequest:
        return build_evidence_request(bindings, scope=scope, name_lookup=_lookup)

    try:
        return await asyncio.wait_for(asyncio.to_thread(_build), timeout=max(end - time.monotonic(), 0.0))
    except asyncio.TimeoutError:
        def _hung(name: str) -> str:  # noqa: ARG001
            raise OwnerNameError(stopped)

        return build_evidence_request(bindings, scope=scope, name_lookup=_hung)


def _nx_answer_source_stage_deadline(deadline: float | None) -> float:
    """The one absolute ``time.monotonic()`` deadline the active-project stage and the named-source stage share
    (nexus-jypmj.2.4): ``PrimaryEvidenceCaps.max_seconds`` from now, or the answer's own *deadline* if that is
    sooner. Each stage bounds itself by what is left of it, so together they stay within one budget instead of
    each taking a full ceiling."""
    from nexus.plans.primary_evidence import DEFAULT_CAPS  # noqa: PLC0415 — deferred; matches this module's convention

    ceiling = time.monotonic() + DEFAULT_CAPS.max_seconds
    return ceiling if deadline is None else min(ceiling, deadline)


def _nx_answer_settle_inference(request: EvidenceRequest, named: "NamedSourceResolution | None") -> EvidenceRequest:
    """Make the envelope say what the resolver did with an inferred owner.

    The active-project tier infers an owner BEFORE resolution. The resolver may set it aside: the project holds
    no such number, its owner could not be probed, or the question's title pointed at another project's
    document. If no source ended up resolved or ambiguous under it, the envelope must not go on saying the
    owner was ``inferred`` and the tier ``applied`` (nexus-jypmj.2.4). Pure; the request comes back unchanged
    unless an inference was made and no source kept it.
    """
    if request.owner.status != "inferred" or named is None or any(s.inferred for s in named.sources):
        return request
    from dataclasses import replace  # noqa: PLC0415 — stdlib, branch-local
    from nexus.plans.evidence import OwnerResolution  # noqa: PLC0415 — deferred; matches this module's convention

    tier = dict(request.active_project or {})
    tier["applied"] = False
    tier["reason"] = (
        "the session's project was inferred and then set aside during resolution: it holds no such document, "
        "its owner could not be checked, or the question's title pointed at another project's document "
        "(each source's detail says which)"
    )
    return replace(request, owner=OwnerResolution("none"), active_project=tier)


def _nx_answer_library_check(cache: Any) -> "Any":
    """The plan library's builtin check (a ``BuiltinCheck``), or ``None`` when it cannot be known.

    The rows are normally already in hand: the T1 plan cache examined them when it last populated (at most
    90 s ago), so a request costs no T2 call. A request with no check from the cache (T1 unreachable, the
    matcher then reads FTS5; or a cache that has not populated) lists the active plans, and that result is
    reused for ``LIBRARY_CHECK_TTL_S`` (an unreadable one too), so a process without a cache does not list the
    library on every request.
    """
    from nexus.plans.eligibility import BuiltinCheck, check_builtins, memoized_library_check  # noqa: PLC0415 — deferred; matches this module's convention

    check = getattr(cache, "library_check", None)
    if isinstance(check, BuiltinCheck):
        return check

    def _list_and_check() -> "Any":
        try:
            rows = _t2_index_write(lambda db: db.plans.list_active_plans(), op="plan_library_precondition")
        except Exception as exc:  # noqa: BLE001 — a library that cannot be listed is "unreadable", and that is reused for the bound too
            structlog.get_logger().warning("nx_answer_library_check_unreadable", error=type(exc).__name__)
            return None
        return check_builtins(rows) if isinstance(rows, list) else None

    return memoized_library_check(_list_and_check)


def _nx_answer_library_precondition(filt: Any, cache: Any) -> None:
    """Run the answer-kind gate in shadow when the library holds a builtin without its declaration.

    RDR-232 section 1: a builtin seeded before declarations existed is unattested until a reseed, and the gate
    is not enabled before every builtin carries its declaration. Only an enforcing request is checked (a filter
    already in shadow keeps its own ``shadow_reason`` and costs no lookup). Only builtin rows a reseed can fix
    count, so an orphan the seed loader leaves in place cannot hold the library in shadow. A library that cannot
    be read leaves the gate enforcing (the cost of an unreadable library is recall, not a wrong-shape answer)
    and the envelope says ``library_check`` ``unreadable``. Never raises. The upgrade ladder reconciles builtins
    on upgrade (``upgrade_ladder.preconditions._plan_library_report``), so an upgraded install does not trip this.
    """
    from nexus.plans.eligibility import warn_library_not_reseeded  # noqa: PLC0415 — deferred; matches this module's convention

    if not filt.enforce:
        return
    check = _nx_answer_isolated("library_precondition", None, _nx_answer_library_check, cache)
    filt.note_library(check)
    if check is None or not check.undeclared:
        return
    filt.degrade_to_shadow("library_not_reseeded")
    warn_library_not_reseeded(check)


def _nx_answer_isolated(stage: str, default: Any, fn: "Callable[..., Any]", /, *args: Any, **kwargs: Any) -> Any:
    """``fn(*args, **kwargs)``, or *default* if it raises (nexus-jypmj.2 follow-up, code review I2).

    The pre-match disclosure stages (request coverage, question sources, active project, eligibility
    fallback) are pure helpers that promise never to raise, and that promise is each helper's own. This
    wrapper is the call site's: a fault in one leaves that stage at its default and the answer goes on. The
    log carries the stage name and the exception TYPE only, never its text (which can quote the question).
    """
    try:
        return fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001 — a disclosure stage never fails an answer
        _log.warning("nx_answer_pre_match_stage_failed", stage=stage, error=type(exc).__name__)
        return default


def _nx_answer_question_sources(request: EvidenceRequest, coverage: "RequestCoverage") -> EvidenceRequest:
    """Feed the RDR ids the question names into named-source resolution (RDR-232 Phase 2, nexus-jypmj.2.4).

    Until this stage only a ``source`` binding reached :func:`_nx_answer_named_sources`; an RDR id that
    appeared only in the question was recorded by the request coverage (``source_origin`` ``question``) and
    never resolved, so the incident call as filed (``scope="rdr"``, ``content_type``, no ``source``) stayed
    unresolved whatever the active-project tier did. Those sources now take the same tiers as a binding: the
    explicit ``owner``/``project``, the owner scope, then the session's project.

    A ``source`` binding wins and replaces them (:meth:`EvidenceRequest.with_question_sources`). They are not
    an owner: ``request.owner`` is untouched here, so the ``_nx_owners`` run binding, built from the
    explicit bindings before this stage, is unchanged. At most ``QUESTION_SOURCE_CAP`` are resolved; the
    rest are named in the resolution's ``dropped`` list. Pure: no catalog call, never raises.
    """
    if coverage.source_origin != "question":
        return request
    return _nx_answer_isolated(
        "question_sources", request, request.with_question_sources, coverage.named_sources, coverage.source_ranges,
    )


def _nx_answer_session_project() -> str:
    """The project this ``nx_answer`` call runs in: the session's directory name, ``""`` if there is none.

    The one reading both sides of the saved-plan rule use (nexus-0vh80): the grow site files a grown plan under it,
    and the eligibility filter compares a saved plan's project with it. ``nx-mcp`` is started in the session's
    project directory (``nexus.plans.active_project``), so under Claude Code this is the project's name; a host that
    starts it elsewhere gets that directory's name, and a saved plan then serves nothing there (it fails closed).
    """
    from nexus.mcp.client_workspace import project_dir as _project_dir  # noqa: PLC0415 — deferred; the thread's root under Codex

    try:
        return _project_dir().name
    except OSError:
        return ""


def _nx_answer_session_project_aliases() -> tuple[str, ...]:
    """The other name a saved plan may be filed under for this session: the primary checkout's.

    A session in a linked worktree (``nexus-wt/<session>``) has its own directory name, while a plan is saved under
    the repository's (``nexus``), so a saved plan serves the session when its project equals either (nexus-0vh80).
    ``()`` when the session is not in a git checkout or git cannot say. Grown plans are still filed under
    :func:`_nx_answer_session_project` alone.
    """
    from nexus.plans.active_project import primary_checkout_name  # noqa: PLC0415 — deferred; matches this module's convention

    try:
        from nexus.mcp.client_workspace import project_dir as _project_dir  # noqa: PLC0415 — deferred; the thread's root under Codex

        name = primary_checkout_name(str(_project_dir()))
    except OSError:
        return ()
    return (name,) if name else ()


async def _nx_answer_active_project(
    request: EvidenceRequest,
    project_names: list[str] | tuple[str, ...],
    *,
    scope: str,
    deadline: float | None = None,
) -> EvidenceRequest:
    """The active-project tier of named-source resolution (RDR-232 Phase 2, nexus-jypmj.2.4, A5).

    Resolution order: an explicit ``owner``/``project`` binding, then a catalog-subtree ``scope``, then the
    session's project (:mod:`nexus.plans.active_project`). *request* comes back unchanged, with no catalog
    call, unless it names an RDR source and no explicit tier qualified it. Otherwise the tier is consulted and
    its outcome is on ``request.active_project``: when the session's project is reliable and the question's
    text does not name another one, the request's owner becomes ``inferred``. An inferred owner qualifies
    source resolution only; it is applied after the ``_nx_owners`` run binding was built, and
    ``request_owners`` ignores it, so it narrows no secondary stream by itself (nexus-jypmj.1.18); the one-source
    rule (``nexus.plans.single_source``) narrows to the document it chose when no other project carries the number.

    *project_names* are the words the question puts where a project name could stand. Only a registered owner
    name counts as one (case-insensitively), so ``in detail`` is no project and ``the conexus RDR-084`` is.

    The detection reads git and the catalog, so it runs in a worker thread bounded by
    ``PrimaryEvidenceCaps.max_seconds`` and *deadline*; the caller passes the stage deadline it shares with the
    named-source resolution, so the two together stay within one budget. The catalog is not touched until the
    host's project variable and directories agree. It never raises; a failure is "no reliable active
    project" with the reason in the envelope.
    """
    from nexus.plans.evidence import ScopeConstraint, scope_subtree  # noqa: PLC0415 — deferred; matches this module's convention

    if request.owner.status != "none" or scope_subtree(scope) is not None:
        return request
    if ScopeConstraint.parse(scope).kind == "collection":
        return request  # a collection name carries its own owner: the scope tier, not a session guess
    if not any(s.kind == "rdr" for s in request.sources):
        return request  # a tumbler names its document outright; there is nothing for a project to qualify
    import asyncio  # noqa: PLC0415 — stdlib, branch-local
    from dataclasses import replace  # noqa: PLC0415 — stdlib, branch-local
    from nexus.plans import active_project as _ap  # noqa: PLC0415 — deferred; matches this module's convention
    from nexus.plans.primary_evidence import DEFAULT_CAPS  # noqa: PLC0415 — deferred; matches this module's convention

    def _detect() -> "tuple[_ap.ActiveProject, frozenset[str] | None]":
        # The catalog is fetched inside detect_active_project, after the environment and directories agree.
        active = _ap.detect_active_project(None, get_catalog=_get_catalog)
        # Nothing to vouch for when the question has no candidate word. With candidates, an unreadable registry
        # is None, and the tier then declines (a name check that did not run is not a pass, nexus-jypmj.2.4).
        registered: frozenset[str] | None = frozenset()
        if active.reliable and project_names:
            try:
                registered = _ap.registered_owner_names(_get_catalog(), ttl=_ap.OWNER_NAMES_TTL_S)
            except Exception as exc:  # noqa: BLE001 — no registry means no name can be vouched for
                _log.warning("nx_answer_active_project_registry_unavailable", error=type(exc).__name__)
                registered = None
        return active, registered

    registered: frozenset[str] | None = frozenset()
    try:
        active, registered = await asyncio.wait_for(
            asyncio.to_thread(_detect), timeout=_nx_answer_seconds_left(DEFAULT_CAPS.max_seconds, deadline),
        )
    except asyncio.TimeoutError:
        active = _ap.ActiveProject(False, reason="the lookup of the session's project stopped at the deadline")
    except Exception as exc:  # noqa: BLE001 — the disclosure stage never raises
        _log.warning("nx_answer_active_project_failed", error=type(exc).__name__)
        active = _ap.ActiveProject(False, reason=f"the session's project could not be determined ({type(exc).__name__})")
    tier = _nx_answer_isolated(
        "active_project", None, _ap.apply_active_project,
        request.owner, active, scope=scope, project_names=project_names, registered=registered,
    )
    if tier is None:
        return request
    return replace(request, owner=tier.owner, active_project=tier.to_wire())


async def _nx_answer_named_sources(
    request: EvidenceRequest, *, deadline: float | None = None,
    title_hints: dict[str, list[str]] | None = None, trace: bool = True,
) -> NamedSourceResolution | None:
    """:func:`_nx_answer_named_sources_stage`, made total: the stage never raises into ``nx_answer``. A failure
    anywhere in it (an import, the catalog handle, the worker thread) leaves every named source ``unresolved``
    with the exception's TYPE as the reason (never its text), and the answer goes on.

    With ``trace=False`` the stage's failure logs leave out the id of a source read from the question text (the
    caller's wording); the id of a source the caller bound is logged as before (nexus-jypmj.2 follow-up, S5)."""
    if not request.sources:
        return None
    from nexus.plans.primary_evidence import redacted_source_logs  # noqa: PLC0415 — deferred; matches this module's convention

    try:
        with redacted_source_logs(not trace and request.source_origin == "question"):
            return await _nx_answer_named_sources_stage(request, deadline=deadline, title_hints=title_hints)
    except Exception as exc:  # noqa: BLE001 — the disclosure stage never fails an answer
        _log.warning("nx_answer_named_sources_failed", error=type(exc).__name__)
        from dataclasses import replace as _replace  # noqa: PLC0415 — stdlib, branch-local
        from nexus.plans.primary_evidence import (  # noqa: PLC0415 — deferred; matches this module's convention
            DEFAULT_CAPS,
            NamedSourceResolution,
            question_source_caps,
        )

        caps = question_source_caps(DEFAULT_CAPS) if request.source_origin == "question" else DEFAULT_CAPS
        return _replace(
            NamedSourceResolution.failed(request.sources, type(exc).__name__, caps=caps),
            origin=request.source_origin, ranges=request.source_ranges,
        )


async def _nx_answer_named_sources_stage(
    request: EvidenceRequest, *, deadline: float | None = None,
    title_hints: dict[str, list[str]] | None = None,
) -> NamedSourceResolution | None:
    """Resolve the request's named sources (RDR-232 Phase 1, nexus-jypmj.1.4).

    ``None`` when no source was named, with no catalog call. The resolution is
    bounded (``PrimaryEvidenceCaps``) and never raises; what it could not
    resolve is disclosed in the envelope and the text. Reading the resolved
    document's chunks happens where the primary stream is merged (nexus-jypmj.1.6),
    not here, so a call that never reaches a reduction pays for the lookup only.

    The catalog calls (an owner probe and at most two capped finds per source) and, where sibling files share an
    RDR number, up to ``max_frontmatter_lookups`` aspect-row or file reads per number are blocking, so they run
    in a worker thread, bounded by
    ``PrimaryEvidenceCaps.max_seconds`` and *deadline* (``nx_answer``'s own, absolute ``time.monotonic()``):
    the resolution starts no call past it, and one that has not returned by then is abandoned (a thread
    cannot be cancelled; it ends after its current call) and every source is ``unresolved`` with the
    deadline as the reason (nexus-jypmj.1.9 code review F2).

    *title_hints* (source value to the titles the question gives it) act only as a veto on an inferred
    qualifier (nexus-jypmj.2.4). The ranges the question named by their ends ride on the result for disclosure.
    """
    if not request.sources:
        return None
    import asyncio  # noqa: PLC0415 — stdlib, branch-local
    from dataclasses import replace as _replace  # noqa: PLC0415 — stdlib, branch-local
    from nexus.plans.primary_evidence import (  # noqa: PLC0415 — deferred; matches this module's convention
        DEFAULT_CAPS,
        NamedSourceResolution,
        question_source_caps,
        recorded_frontmatter_id,
        resolve_named_sources,
    )

    # nexus-jypmj.2.4: RDR ids read from the question are held to QUESTION_SOURCE_CAP; a binding keeps the resolver's cap.
    origin = request.source_origin
    caps = question_source_caps(DEFAULT_CAPS) if origin == "question" else DEFAULT_CAPS

    def _resolve() -> NamedSourceResolution:
        try:
            cat = _get_catalog()
        except Exception as exc:  # noqa: BLE001 — a missing catalog is disclosed as an unresolved source
            _log.warning("nx_answer_named_sources_catalog_unavailable", error=str(exc))
            cat = None
        # Sibling files of one RDR number are told apart by the frontmatter id the aspect row records (nexus-xho6c).
        # Each read is given what is left of the budget as its timeout and is not retried at that clamp.
        ids = recorded_frontmatter_id(lambda doc_id, timeout: _t2_index_write(
            lambda db: db.document_aspects.get_by_doc_id(doc_id, timeout=timeout, retry_read_timeout=False),
            op="rdr_frontmatter_id",
        ))
        return _replace(resolve_named_sources(
            request.sources, request.owner, cat=cat, caps=caps, deadline=deadline, frontmatter_id=ids,
            title_hints=title_hints,
        ), origin=origin, ranges=request.source_ranges)

    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_resolve), timeout=_nx_answer_seconds_left(caps.max_seconds, deadline),
        )
    except asyncio.TimeoutError:
        _log.warning("nx_answer_named_sources_deadline", sources=len(request.sources))
        return _replace(
            NamedSourceResolution.deadline_hit(request.sources, caps=caps), origin=origin, ranges=request.source_ranges,
        )


async def _nx_answer_lifecycle_stream(
    resolution: NamedSourceResolution | None,
    *,
    deadline: float | None = None,
) -> "LifecycleStream | None":
    """Read the resolved RDR sources' T2 lifecycle records (RDR-232, nexus-jypmj.1.7, A7).

    ``None`` when no source was named, with no catalog or T2 call. The reads are exact
    ``get(project, title)`` calls through the shared ``_t2_index_write`` transport (the process's one
    pooled ``T2Database``, keyed by the endpoint and bearer, so the tenant binding is the one every
    other ``nx_answer`` T2 access has) rather than a fresh ``T2Database`` of eight pools per call,
    bounded by ``LifecycleCaps``; blocking I/O, so it runs in a worker thread. *deadline* is
    ``nx_answer``'s own absolute ``time.monotonic()`` deadline: the thread cannot be cancelled, so each
    read is given what is left of the budget as its timeout and is not retried at that clamp. It never
    raises: a T2 that cannot be reached is reported per source.
    """
    if resolution is None or not resolution.sources:
        return None
    import asyncio  # noqa: PLC0415 — stdlib, branch-local
    from nexus.plans.lifecycle_stream import LifecycleStream, read_lifecycle_stream  # noqa: PLC0415 — deferred; matches this module's convention

    try:
        cat = _get_catalog()
    except Exception as exc:  # noqa: BLE001 — a missing catalog leaves the project undetermined, which is disclosed
        _log.warning("nx_answer_lifecycle_catalog_unavailable", error=str(exc))
        cat = None

    def _get(project: str, title: str, timeout: float) -> "dict[str, Any] | None":
        # db.memory.get, not the facade's get: only the store takes a per-call timeout.
        return _t2_index_write(
            lambda db: db.memory.get(project=project, title=title, timeout=timeout, retry_read_timeout=False),
            op="lifecycle_get",
        )

    def _read() -> "LifecycleStream | None":
        return read_lifecycle_stream(resolution, cat=cat, t2_get=_get, deadline=deadline)

    try:
        return await asyncio.to_thread(_read)
    except Exception as exc:  # noqa: BLE001 — an unreadable T2 is disclosed, never a failed answer
        _log.warning("nx_answer_lifecycle_stream_failed", error=str(exc))
        return LifecycleStream.unavailable(resolution, f"{type(exc).__name__} opening T2")


def _manifest_sampler(cat: Any) -> "Callable[[list[str], int], Any] | None":
    """The catalog's per-document manifest row limit (nexus-jypmj.6), or ``None`` when it has none to offer:
    the catalog must advertise ``catalog_manifest_row_limit_supported`` (a real ``True``: a handle with no
    probe, a test double and an edge that trims ``/version`` all read as an engine without it) and expose
    ``get_manifests_sampled``. The named-source read then keeps its smallest-first order."""
    if cat is None:
        return None
    try:
        probe = getattr(cat, "supports_manifest_row_limit", None)
        sample = getattr(cat, "get_manifests_sampled", None)
        if callable(probe) and callable(sample) and probe() is True:
            return sample
    except Exception as exc:  # noqa: BLE001 — a capability probe never fails the read; the old path is the answer
        _log.warning("nx_answer_manifest_sampler_probe_failed", error=str(exc))
    return None


async def _nx_answer_chash_allow_supported() -> bool:
    """Whether the engine applies ``chash_allow`` on its search routes (``GET /version``'s
    ``vector_search_chash_allow_supported``, nexus-jypmj), read BEFORE any request carries the key: an engine
    without the flag answers 200 and ignores it (a collection-wide answer), and the cloud edge trims ``/version`` to
    an allowlist. The probe is a (cached) HTTP read, so it runs in a worker thread. Never raises: a client with no
    probe (an in-memory test client), a failed probe and a flag that is not a JSON ``true`` all read as unsupported,
    the direction in which no secondary step is dispatched."""
    import asyncio  # noqa: PLC0415 — stdlib, branch-local

    def _probe() -> bool:
        probe = getattr(_get_t3(), "supports_chash_allow", None)
        return callable(probe) and probe() is True

    try:
        return bool(await asyncio.to_thread(_probe))
    except Exception as exc:  # noqa: BLE001 — a capability probe never fails an answer; unsupported is the safe reading
        _log.warning("nx_answer_chash_allow_probe_failed", error=type(exc).__name__)
        return False


async def _nx_answer_primary_stream(
    resolution: NamedSourceResolution | None,
    lifecycle: "LifecycleStream | None" = None,
    *,
    deadline: float | None = None,
    one_source: bool = False,
    narrowed: bool = False,
) -> "tuple[PrimaryEvidence | None, ReservedStream | None]":
    """Read the resolved named sources and build the reserved stream (RDR-232, nexus-jypmj.1.6).

    Uses the resolution ``nx_answer`` already holds (``select_primary_evidence``, not
    ``gather_primary_evidence``, so no source is resolved twice). ``(None, None)`` when no source
    resolved, so a run without one is byte-identical to before. The read is blocking catalog and
    T3 I/O, so it runs in a worker thread; it never raises, and a failure is disclosed as an
    unread source (``PrimaryEvidence.error``), not a failed answer.

    The read is bounded by ``PrimaryEvidenceCaps.max_seconds`` and *deadline* (``nx_answer``'s own, absolute
    ``time.monotonic()``): it starts no fetch past it, and a read that has not returned by then is abandoned (a
    thread cannot be cancelled) with ``deadline`` on ``caps_hit``; the answer proceeds without the chunks
    (nexus-jypmj.1.9 code review F2).

    *lifecycle* (nexus-jypmj.1.7) supplies the T2 records of a resolved RDR; they lead the reserved
    share, ahead of the chunks, and do not depend on the T3 read: a failed chunk read still yields a
    stream of the records.

    *one_source* and *narrowed* are ``RequestCoverage.names_one_source`` and whether the run narrowed its secondary
    streams to that source (nexus-4xmpv): the item cap and the reserved share are read from them, once, here.
    """
    if resolution is None or not resolution.resolved():
        return None, None
    import asyncio  # noqa: PLC0415 — stdlib, branch-local
    from nexus.plans.primary_evidence import PrimaryEvidence, select_primary_evidence, t3_chunk_fetcher  # noqa: PLC0415 — deferred; matches this module's convention
    from nexus.plans.reserved_stream import ReservedStream  # noqa: PLC0415 — deferred; matches this module's convention

    records = lifecycle.reserved_items() if lifecycle is not None else ()
    try:
        cat = _get_catalog()
        fetch = t3_chunk_fetcher(_get_t3(), sensitivity=_sensitivity.read_sensitivity())

        def _read() -> "PrimaryEvidence":
            # The capability probe is a (cached) HTTP read, so it runs here with the rest of the blocking I/O.
            return select_primary_evidence(
                resolution, cat=cat, fetch_chunks=fetch, deadline=deadline, manifest_sampler=_manifest_sampler(cat),
                one_source=one_source, narrowed=narrowed,
            )

        evidence = await asyncio.wait_for(
            asyncio.to_thread(_read),
            timeout=_nx_answer_seconds_left(resolution.caps.max_seconds, deadline),
        )
    except asyncio.TimeoutError:
        _log.warning("nx_answer_primary_evidence_deadline")
        evidence = PrimaryEvidence(caps_hit=("deadline",), caps=resolution.caps)
    except Exception as exc:  # noqa: BLE001 — an unreadable source is disclosed, never a failed answer
        _log.warning("nx_answer_primary_evidence_failed", error=str(exc))
        evidence = PrimaryEvidence(error=type(exc).__name__, caps=resolution.caps)
    from nexus.plans.reserved_stream import RESERVED_SHARE_MAX, RESERVED_SHARE_NARROWED  # noqa: PLC0415 — deferred; matches this module's convention

    return evidence, ReservedStream.from_evidence(
        evidence, extra=records, share_max=RESERVED_SHARE_NARROWED if narrowed else RESERVED_SHARE_MAX,
    )


def _autoalias_bindings(
    *,
    required: list[str],
    run_bindings: dict[str, Any],
    defaults: dict[str, Any],
    question: str,
    plan_id: int,
    plan_name: str,
    plan_json: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fill unsupplied required bindings from *question*; refuse typed ones.

    The alias exists because library plans declaring
    ``required_bindings: [concept]`` (or ``area``, ``topic``, ...) failed
    at dispatch with ``missing required bindings`` even though ``$intent``
    already carried the equivalent value. It mirrors the inline-planner
    fallback, whose constructed plans get every binding filled from the
    question text. That remains correct for free text.

    A TYPED binding cannot be derived from a question, so an unsatisfied
    one raises
    :class:`PlanBindingUnsatisfiableError` rather than being guessed. The
    raise happens before any binding is handed to the runner, so a plan
    never executes half-bound.

    Caller-supplied values and plan defaults are never overwritten, and
    either one satisfies a typed binding.

    "Typed" must mean the same thing here as it does in the matcher's own
    gate, or a plan the matcher would refuse to offer gets its structural
    filter stuffed with prose the moment something else offers it. Since
    nexus-7y4v0 that means BOTH the name test and the usage test: a
    binding a plan feeds into a typed argument slot is typed whatever it
    is called (``debug-default`` declares ``failing_path`` and passes it
    as ``subtree: $failing_path``). *plan_json* is optional only so a
    caller without the plan text still gets the name test; omitting it
    re-opens exactly the hole nexus-7y4v0 closed.
    """
    from nexus.plans.schema import TYPED_FILTER_BINDINGS, typed_by_usage  # noqa: PLC0415 — deferred; matches this module's convention

    typed = TYPED_FILTER_BINDINGS | typed_by_usage(plan_json)
    out = dict(run_bindings)
    for req in required:
        if req in out or req in defaults:
            continue
        if req in typed:
            raise PlanBindingUnsatisfiableError(
                binding=req, plan_id=plan_id, plan_name=plan_name,
            )
        out[req] = question
    return out


def _nx_answer_text_is_empty(text: str) -> bool:
    """True when *text* is one of the synthesized no-result placeholders.

    nexus-yg49g. Deliberately EXACT-match, not "startswith" or "contains":
    over-matching would record a genuine answer discussing empty results as a
    failure, which is the same class of wrong signal in the other direction.
    """
    return text.strip().lower() in _EMPTY_ANSWER_TEXTS


def _nx_answer_empty_retrieval_outcome(steps: Any) -> bool | None:
    """The outcome to count for a zero-evidence plan run (RDR-232, nexus-jypmj.1.3).

    ``False`` (a failure, nexus-yg49g) when a retrieval step ran and found nothing. ``None``
    (no verdict) when EVERY retrieval step was skipped for a conflict between the plan's corpus
    and the caller's scope: that is the caller's error, and counting it would feed plan hygiene.
    """
    retrieval = [
        s for s in (steps or ())
        if isinstance(s, dict)
        and (isinstance(s.get("scope_conflict"), dict)
             or isinstance(s.get("ids"), list) or isinstance(s.get("tumblers"), list))
    ]
    if retrieval and all(isinstance(s.get("scope_conflict"), dict) for s in retrieval):
        return None
    return False


def _nx_answer_record_outcome(plan_id: int, *, success: bool) -> None:
    """Bump ``success_count`` or ``failure_count`` for a library-matched plan.

    No-op for ``plan_id == 0`` (synthetic inline-planner Match). Swallows
    library errors — telemetry must never break the user-facing path.
    """
    if not plan_id:
        return
    try:
        # nexus-m20mf P2: routed through the shared T2 singleton — a
        # single db.* method call, so it is safe whole in the closure.
        _t2_index_write(
            lambda db: db.plans.increment_run_outcome(plan_id, success=success),
            op="run_outcome",
        )
    except Exception:  # noqa: BLE001 — boundary catch; failure surfaced via log.warning, must not crash caller
        import structlog as _slog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
        _slog.get_logger().warning(
            "nx_answer_plan_outcome_increment_failed",
            plan_id=plan_id, success=success, exc_info=True,
        )


def _nx_answer_ensure_run_started(db: Any, plan_id: int | None, early_bump_fired: bool) -> None:
    """RDR-203 D5 (nexus-dt2tu.3): the deferred ``increment_run_started``
    bump. Issued immediately before any direct ``_nx_answer_record_run``
    write, so ``run_start`` is deferred rather than dropped when the
    early run-start site (``nx_answer``'s ``if best.plan_id:`` guard)
    skipped it — never doubled when it did not.

    No-ops when *plan_id* is null or zero (no library row to count
    against), **or** when *early_bump_fired* is already True. Both
    halves of that condition are load bearing (round-2 plan-audit
    finding): a ``plan_id``-only no-op double-counts the case round 2
    found — a non-supporting engine, a D6-survivor arm, where the early
    site already bumped ``use_count`` and this call would bump it again
    for the same run.

    Takes the CALLER's ``db`` directly (never a fresh
    ``_t2_index_write`` context of its own) — the caller is expected to
    invoke this INSIDE its own ``with _t2_ctx() as db:`` block, before
    the record write, so this call needs no context of its own and a
    failure here surfaces via THIS function's own catch rather than a
    second T2 context on a path this RDR exists to keep to one. Owns its
    own boundary catch (never re-raises) so a run_start failure keeps
    the named warning the pre-P3 early site produced instead of
    vanishing into the caller's outer silent swallow, and the record
    write that follows still proceeds.
    """
    if not plan_id or early_bump_fired:
        return
    try:
        db.plans.increment_run_started(plan_id)
    except Exception:  # noqa: BLE001 — boundary catch; failure surfaced via log.warning, must not crash caller
        import structlog as _slog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
        _slog.get_logger().warning(
            "nx_answer_plan_use_increment_failed",
            plan_id=plan_id, exc_info=True,
        )


def _nx_answer_record_complete(
    db: Any,
    *,
    question: str,
    plan_id: int | None,
    matched_confidence: float | None,
    step_count: int,
    final_text: str,
    step_records: list[Any] | None,
    duration_ms: int,
    trace: bool,
    success: bool | None,
    composite_supported_at_start: bool,
    early_bump_fired: bool,
    out_of_step_cost_usd: float | None = None,
    run_summary: "RunSummaryRecorder | None" = None,
    answer_text: str | None = None,
) -> None:
    """RDR-203 P1/P3 choke point: the ``nx_answer_runs`` record and the plan
    outcome-counter bump for ONE converting arm, issued as ONE function
    call instead of the two (P1) or three (pre-P1) separate statements
    every converting arm used to make. Replaces that pair/triple at the
    ten converting arms; the two D6 survivors (the planner-failure arm,
    and the RDR-200 continuation handoff) keep calling the lower-level
    functions directly and do not route through here.

    *composite_supported_at_start* and *early_bump_fired* are the D5
    per-call capability record, read ONCE at ``nx_answer``'s run-start
    site and passed down unchanged — this function never re-reads the
    store's shared cached flag, which is what keeps a sibling call's
    mid-call downgrade from changing THIS call's arithmetic
    (`test_mid_call_flag_flip_does_not_change_this_calls_bump_count`).

    **composite_supported_at_start == True**: one POST to
    ``/v1/telemetry/nx_answer_runs/complete`` (D1/D2) replaces the
    (record, outcome) pair entirely — the engine bumps ``use_count`` and
    the outcome counter itself, in the same transaction as the run row,
    when *plan_id* is usable. ``created_at`` is stamped ONCE here, at
    payload construction, before the first attempt (RDR-203
    Idempotency) — :meth:`HttpTelemetryStore.record_nx_answer_run_complete`
    builds one payload dict from it and hands that SAME dict to
    ``_post``, which reuses it verbatim across any gateway retry
    (`test_gateway_retry_reuses_one_created_at_stamp`).

    A **404** from that POST is D5's downgrade guard: the cached probe
    said supported and the running engine now disagrees (a supporting
    engine was replaced by a non-supporting one under this process).
    The store's cache is flipped for FUTURE calls
    (:meth:`HttpTelemetryStore._downgrade_nx_answer_run_complete_support`),
    and THIS call completes from its own per-call record: the composite
    route and an already-fired early bump are unreachable together by
    construction (D5's routing argument), so *early_bump_fired* is
    guaranteed False here and the deferred
    ``_nx_answer_ensure_run_started`` genuinely bumps ``use_count`` —
    then the record, then the outcome, in that order
    (`test_404_downgrade_issues_deferred_run_start_then_record_then_outcome`).
    Any OTHER failure (429, a 5xx that survives the gateway retry, a
    transport error) is a transport failure, not a probe correction, and
    keeps today's drop-and-warn handling — the whole composite write is
    dropped, exactly as a single ``_nx_answer_record_run`` failure is
    dropped today, never silently converted into the three-call
    fallback.

    **composite_supported_at_start == False** (the degradation path,
    byte-for-byte today's behaviour plus one addition): the deferred
    ``_nx_answer_ensure_run_started`` call is issued first (RDR-203
    residual A1) — a structural no-op on the ordinary path, since the
    early run-start site already fired it whenever *plan_id* was usable
    (that is exactly what *composite_supported_at_start == False* meant
    at the run-start site too) — then the record, then the independent
    outcome bump, in that order.

    The record half uses the caller's already-open ``db`` (from
    ``with _t2_ctx() as db:`` or a ``_t2_index_write`` closure — residual
    5 leaves each arm's choice of the two untouched); so does the
    deferred run-start helper, by design (its own docstring). The
    outcome half of the degradation path does NOT reuse that ``db``: it
    issues its own independent ``_t2_index_write(op="run_outcome")``
    call, byte-identical in shape to ``_nx_answer_record_outcome``'s own
    body above. This is deliberate, not an oversight (P1 round-2 review
    finding, T2 nexus/code-review-nexus-dt2tu-1-p1 [24711] and
    nexus/critique-nexus-dt2tu-1-p1 [24713]): a first cut of this
    function called ``db.plans.increment_run_outcome(...)`` directly
    against the passed-in ``db``, which silently removed the outcome
    bump's ability to reach ``_service_t2_write_locked``'s connectivity
    classifier on all ten arms — for the nine ``_t2_ctx()`` arms the
    write ran against a database that never touches the shared
    singleton at all, and for the Step 6 arm the failure was caught by
    THIS function's own boundary catch before
    ``_service_t2_write_locked``'s except-clause ever saw it. Routing
    the outcome bump through its own ``_t2_index_write`` call restores
    that path exactly: a connectivity failure there is classified and
    can evict/rebuild the shared singleton BEFORE this function's catch
    swallows it, precisely as ``_nx_answer_record_outcome`` behaved
    before this bead. Nesting one ``_t2_index_write`` call inside
    another (the Step 6 arm's shape, since its own outer call already
    wraps the whole ``_nx_answer_record_complete`` invocation) is safe:
    ``mcp_infra._default_t2_slot``'s resolution lock (nexus-w1ip) is
    released before ``write_fn`` runs, so the inner call's brief
    re-acquisition never deadlocks
    against the outer one. The 404 fallback's own outcome bump reuses
    this exact shape for the same reason.

    **success is None** (RDR-232 nexus-jypmj.1.3): the run is recorded and counted in
    ``use_count`` but no outcome is counted. A run whose every retrieval step conflicted with the
    CALLER's scope is the caller's error, not a plan failure, and a failure count would feed plan
    hygiene and the always-failing skip. The composite route carries a verdict, so a verdictless
    run takes the per-call record path on either capability, as the 404 fallback does.

    **answer_text** (nexus-ix3fj): the run's FULL final text when the caller cuts *final_text* to 2000 characters
    before this call. The run summary records its length and class (``final_chars``, ``answer_class``), so a raw
    payload over the cut is still classified whole. ``None`` means *final_text* is the whole text.

    **run_summary** (RDR-232 Phase 3, nexus-jypmj.3.5): the call's summary recorder. The summary rides on
    the SAME write (``/complete``, or ``/record`` on the degradation path and the 404 fallback), prepared
    once so both attempts carry the one object and one stamp; the store sends it only to an engine that
    advertises ``nx_answer_run_summary_supported``. After the write the recorder reads the row back when the
    call is structured and sets its persistence state; a readback is a GET, never a second write. None of this
    can raise into the caller. ``None`` keeps every write exactly as it was.

    This REPRODUCES the source functions' bodies rather than delegating
    to them, so each keeps its own behaviour precisely:

    - redaction (residual 9): ``trace=False`` replaces both ``question``
      and ``final_text`` with ``"[redacted]"``, mirroring
      ``_nx_answer_record_run`` above.
    - ``cost_usd`` (residual 9): the sum of every step's known cost, or
      ``None`` when none is known — never a fabricated ``0.0``, mirroring
      ``_nx_answer_record_run`` above.
    - the outcome bump no-ops on a falsy ``plan_id`` (residual 11),
      covering the synthetic inline-planner id ``0``, mirroring
      ``_nx_answer_record_outcome`` above.

    Every write in this function keeps an INDEPENDENT boundary catch,
    exactly as today: one failure never blocks a sibling write, and
    nothing here ever reaches the caller (residual 11 — losing a catch
    would turn a best-effort telemetry failure into a crashed answer).

    On the degradation path this stays two POSTs, no wire change, in
    this fixed record-then-outcome order (RDR-203 P1). Eight of the ten
    converting arms already posted in this order pre-P1; at the
    empty-retrieval guard arm and the Step 6 success arm that order was
    a normalisation — those two arms posted the outcome BEFORE the
    record pre-P1 (residual 8), the one wire-visible difference P1 made.
    """
    q = question if trace else "[redacted]"
    text = final_text if trace else "[redacted]"
    steps = step_records or []
    cost_usd = _run_cost_usd(steps, out_of_step_cost_usd)
    wire_steps = [_step_record_to_wire(s) for s in steps] or None
    # RDR-232 Phase 3: prepared once, before either attempt, so a 404 fallback re-sends the same summary
    # under the same stamp. None when there is no recorder, the engine cannot take it, or it could not be built.
    summary = None
    stamp: str | None = None
    if run_summary is not None:
        summary = run_summary.prepare(
            db.telemetry, outcome="unscored" if success is None else "success" if success else "failure",
            plan_id=plan_id, step_count=step_count, duration_ms=duration_ms, cost_usd=cost_usd,
            answer_text=final_text if answer_text is None else answer_text,
        )

    if composite_supported_at_start and success is not None:
        import httpx  # noqa: PLC0415 — rare/branch-local path; only the composite route needs the 404-vs-other-failure distinction

        # RDR-203 Idempotency: stamped ONCE, here, before the first
        # attempt — never inside a retry loop. See docstring.
        created_at = stamp = _utc_now_iso()
        try:
            db.telemetry.record_nx_answer_run_complete(
                question=q, plan_id=plan_id, matched_confidence=matched_confidence,
                step_count=step_count, final_text=text, cost_usd=cost_usd,
                duration_ms=duration_ms, created_at=created_at, steps=wire_steps,
                success=success, **({"run_summary": summary} if summary is not None else {}),
                **({"out_of_step_cost_usd": out_of_step_cost_usd} if out_of_step_cost_usd is not None else {}),
            )
            if run_summary is not None:
                run_summary.settle(
                    db.telemetry, summary, question=q, created_at=created_at, sent=summary is not None,
                    final_text=text, duration_ms=duration_ms, step_count=step_count,
                )
            return
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                # 429 / 5xx surviving the gateway retry / any other status:
                # a transport failure, not a probe correction. Drop the
                # whole composite write, exactly as a single
                # _nx_answer_record_run failure is dropped today.
                _warn_telemetry_drop("nx_answer_runs", exc)
                if run_summary is not None:
                    run_summary.settle(
                        db.telemetry, summary, question=q, created_at=created_at, sent=False, error=exc,
                        final_text=text, duration_ms=duration_ms, step_count=step_count,
                    )
                return
            # D5 404 downgrade guard: the cached probe said supported and
            # the running engine now disagrees. Flip the cache for FUTURE
            # calls, then complete THIS call from its own per-call
            # record -- early_bump_fired is guaranteed False here (the
            # composite route and an already-fired early bump are
            # unreachable together, by construction), so the deferred
            # run_start below genuinely bumps use_count.
            try:
                db.telemetry._downgrade_nx_answer_run_complete_support()
            except Exception:  # noqa: BLE001 — best-effort cache flip, must not crash the fallback it enables
                pass
        except Exception as exc:  # noqa: BLE001 — best-effort telemetry, must not crash caller (warned once via _warn_telemetry_drop)
            _warn_telemetry_drop("nx_answer_runs", exc)
            if run_summary is not None:
                run_summary.settle(
                    db.telemetry, summary, question=q, created_at=created_at, sent=False, error=exc,
                    final_text=text, duration_ms=duration_ms, step_count=step_count,
                )
            return

    # Degradation path: byte-for-byte today's (pre-composite) behaviour,
    # plus the deferred run_start bump (RDR-203 D5/residual A1) -- a
    # structural no-op in the ordinary case, since the early run-start
    # site already fired it whenever plan_id was usable. Also the 404
    # downgrade guard's fallback for THIS call, falling through from
    # above with early_bump_fired == False.
    _nx_answer_ensure_run_started(db, plan_id, early_bump_fired)
    extra: dict[str, Any] = {}
    if summary is not None:
        stamp = stamp or _utc_now_iso()
        extra = {"run_summary": summary, "created_at": stamp}
    if out_of_step_cost_usd is not None:
        extra["out_of_step_cost_usd"] = out_of_step_cost_usd  # nexus-jypmj.5
    try:
        db.telemetry.record_nx_answer_run(
            question=q, plan_id=plan_id, matched_confidence=matched_confidence,
            step_count=step_count, final_text=text, cost_usd=cost_usd,
            duration_ms=duration_ms, steps=wire_steps, **extra,
        )
        if run_summary is not None:
            run_summary.settle(
                db.telemetry, summary, question=q, created_at=stamp, sent=summary is not None,
                final_text=text, duration_ms=duration_ms, step_count=step_count,
            )
    except Exception as exc:  # noqa: BLE001 — best-effort telemetry, must not crash caller (warned once via _warn_telemetry_drop)
        _warn_telemetry_drop("nx_answer_runs", exc)
        if run_summary is not None:
            run_summary.settle(
                db.telemetry, summary, question=q, created_at=stamp, sent=False, error=exc,
                final_text=text, duration_ms=duration_ms, step_count=step_count,
            )

    if plan_id and success is not None:
        try:
            # Own independent _t2_index_write call, NOT the record half's
            # `db` above — see the docstring's eviction-classifier note.
            _t2_index_write(
                lambda db: db.plans.increment_run_outcome(plan_id, success=success),
                op="run_outcome",
            )
        except Exception:  # noqa: BLE001 — boundary catch; failure surfaced via log.warning, must not crash caller
            import structlog as _slog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
            _slog.get_logger().warning(
                "nx_answer_plan_outcome_increment_failed",
                plan_id=plan_id, success=success, exc_info=True,
            )


#: Max historical plans injected as few-shot examples into the inline
#: planner on a miss (nexus-mhyf3 / CacheRAG R1). Three balances prompt
#: cost against the demonstrated lift.
#: nexus-rl59s (critique [24066] S1): the collection-name hint used to be
#: ``sorted(available)[:20]``, which on a 63-collection install is 100%
#: code__/docs__ (they sort first) and never shows a knowledge__ or rdr__
#: name -- the two families the scoping rules ask the planner to name.
#: Round-robin across prefixes instead so every family is represented.
_PLANNER_COLLECTION_HINT_MAX = 24


def _sample_collection_names_by_prefix(names: list[str], limit: int) -> list[str]:
    """Return up to *limit* names, round-robin across ``<prefix>__`` families
    (each family's names in sorted order), so no family is starved by
    alphabetical truncation. Deterministic: families and names sorted."""
    by_prefix: dict[str, list[str]] = {}
    for n in sorted(set(names)):
        family = _collection_family_prefix(n)
        by_prefix.setdefault(family, []).append(n)
    out: list[str] = []
    queues = [by_prefix[k] for k in sorted(by_prefix)]
    i = 0
    while len(out) < limit and any(queues):
        q = queues[i % len(queues)]
        if q:
            out.append(q.pop(0))
        i += 1
    return out


_PLANNER_FEW_SHOT_MAX = 3
#: Per-example plan-JSON character cap so a pathological stored plan can't
#: blow the planner prompt budget.
_PLANNER_FEW_SHOT_PLAN_CHARS = 1200
#: Soft similarity floor for using a near-miss as an exemplar. Set BELOW the
#: 0.40 hit gate (every match reaching the miss path is below the caller's
#: effective threshold) but high enough to exclude near-random plans: a
#: dissimilar exemplar teaches the planner the wrong structure and is worse
#: than zero-shot (review finding). FTS5 fallback matches (confidence=None)
#: are keyword hits, not semantic similarity, and are excluded outright.
_PLANNER_FEW_SHOT_MIN_CONFIDENCE = 0.25
#: Cap on the rendered example question (the stored plan ``description`` /
#: ``query`` column). Collapsed to a single line + truncated so an
#: agent-authored description cannot inject prompt instructions or crowd the
#: budget (review finding).
_PLANNER_FEW_SHOT_DESC_CHARS = 200


def _format_plan_few_shot(matches: "list | None") -> str:
    """Render the top similar historical plans as few-shot examples.

    nexus-mhyf3 (CacheRAG R1): on a plan MISS the near-miss ``matches``
    are still the nearest stored plans by similarity. Feeding the
    sufficiently-similar ones to the inline planner as
    ``Question -> {"steps": [...]}`` examples is the single highest-leverage
    cache mechanism in CacheRAG's ablation.

    Only matches with a cosine confidence >= ``_PLANNER_FEW_SHOT_MIN_CONFIDENCE``
    are used; FTS5-fallback matches (``confidence is None``) are excluded
    (keyword overlap is not structural similarity). Returns ``""`` when no
    usable example exists so the planner falls back to the prior zero-shot
    prompt unchanged. Only the ``steps`` of each example are shown — the
    exact shape the planner must emit. The example question is collapsed to
    one line and truncated to neutralise prompt-injection via a stored
    description.
    """
    import json as _json  # noqa: PLC0415 — branch-local stdlib import; deferred to miss path

    if not matches:
        return ""
    examples: list[str] = []
    for m in matches:
        if len(examples) >= _PLANNER_FEW_SHOT_MAX:
            break
        conf = getattr(m, "confidence", None)
        if conf is None or conf < _PLANNER_FEW_SHOT_MIN_CONFIDENCE:
            continue
        description = (getattr(m, "description", "") or "").strip()
        # Collapse ALL whitespace (incl. newlines) to single spaces, then
        # truncate — neutralises injection + bounds the prompt cost.
        description = " ".join(description.split())[:_PLANNER_FEW_SHOT_DESC_CHARS]
        raw = getattr(m, "plan_json", "") or ""
        try:
            plan = _json.loads(raw)
        except (ValueError, TypeError):
            continue
        steps = plan.get("steps") if isinstance(plan, dict) else None
        if not description or not isinstance(steps, list) or not steps:
            continue
        rendered = _json.dumps({"steps": steps})
        if len(rendered) > _PLANNER_FEW_SHOT_PLAN_CHARS:
            continue
        examples.append(f"Question: {description}\nPlan: {rendered}")
    if not examples:
        return ""
    body = "\n\n".join(examples)
    return (
        "Here are similar questions that were previously answered with these "
        "plans. Use them as a guide for tool choice and step structure; adapt "
        "to THIS question rather than copying verbatim:\n\n"
        f"{body}\n\n"
    )


#: The most text the request coverage may add to the planner's prompt (RDR-232 Phase 2 step 3), and the most
#: facets and constraints it lists. The prompt is model input, not a log; it is never logged.
_PLANNER_REQUEST_MAX_CHARS = 600
_PLANNER_REQUEST_MAX_ITEMS = 6
_PLANNER_REQUEST_ITEM_CHARS = 90


def _nx_answer_planner_request_block(coverage: "RequestCoverage | None") -> str:
    """What the request asks for, as prompt lines (RDR-232 Phase 2 step 3, critique S2): its answer kind, its
    facets as a short list and its constraints, so the inline planner builds steps that cover every clause
    instead of planning blind. Empty (the prompt is exactly the pre-Phase-2 one) when there is no coverage or
    it holds nothing beyond ``unknown``. Capped at ``_PLANNER_REQUEST_MAX_CHARS``; a facet or constraint
    past ``_PLANNER_REQUEST_MAX_ITEMS`` is counted, not listed. Never raises."""
    if coverage is None:
        return ""
    try:
        def _clip(text: str) -> str:
            text = " ".join(str(text).split())
            return text if len(text) <= _PLANNER_REQUEST_ITEM_CHARS else text[:_PLANNER_REQUEST_ITEM_CHARS - 1] + "…"

        def _listed(label: str, items: "tuple[Any, ...]") -> str:
            if not items:
                return ""
            shown = "; ".join(_clip(i.text) for i in items[:_PLANNER_REQUEST_MAX_ITEMS])
            more = len(items) - _PLANNER_REQUEST_MAX_ITEMS
            return f"{label}: {shown}" + (f" (and {more} more)" if more > 0 else "") + "\n"

        lines = ""
        if coverage.answer_kind and coverage.answer_kind != "unknown":
            lines += f"The request asks for a {coverage.answer_kind} answer.\n"
        lines += _listed("Cover each of these", tuple(coverage.facets))
        lines += _listed("The answer must also respect", tuple(coverage.constraints))
        return lines[:_PLANNER_REQUEST_MAX_CHARS]
    except Exception as exc:  # noqa: BLE001 — a prompt hint never fails the planner
        _log.warning("nx_answer_planner_request_block_failed", error=type(exc).__name__)
        return ""


async def _claimed_verify_plan(
    plan_json: str, prompt: str, plan_from: Callable[[str], Awaitable[str]], *, may_retry: bool,
) -> str:
    """*plan_json*, once no operator step in it lacks an author-supplied argument (a verify's claim or evidence, a
    check's check_instruction; nexus-z1d0l.1.11, nexus-iy2ep) and, after a retry, it holds no embedded step ref.

    ``plan_run`` refuses a verify step with no claim when it reaches it, after the steps before it
    are paid for, and the host never invents a claim. So the planner is asked once more with the
    step named, unless *may_retry* is false (the embedded-ref retry already asked: one retry per
    answer). A plan that still has one raises ``ValueError`` here, before any step runs: nx_answer
    reports it as a planner failure, and nothing is searched, answered or grown. The step is never
    dropped, because the answer would then pass for a checked one.
    """
    from nexus.plans.runner import find_embedded_step_ref, find_operator_arg_defect, operator_arg_reason  # noqa: PLC0415 — deferred; runner is heavy and this is the planner path

    import structlog as _slog4  # noqa: PLC0415 — branch-local logging in fallback/best-effort path

    log = _slog4.get_logger()
    defect = find_operator_arg_defect(plan_json)
    if defect is None:
        return plan_json
    index, why = defect
    if may_retry:
        log.warning("nx_answer_planner_verify_claim_retry", step=index + 1)
        try:
            retried = await plan_from(
                prompt
                + f"\n\nYour previous plan cannot run: {why}. The host never invents an operator's "
                + "claim, evidence or instruction. Give every verify step a claim and its evidence (ids, or "
                + "evidence text), and every check step a check_instruction (text, or a reference such as "
                + "$stepN.output from a generate step or $stepN.summary from a summarize step), or leave the step out."
            )
        except Exception as exc:  # noqa: BLE001 — the retry is best-effort; the first plan's refusal below stands
            log.warning(
                "nx_answer_planner_verify_claim_retry_failed",
                error_type=type(exc).__name__, error=str(exc)[:200],
            )
        else:
            plan_json = retried
    reason = operator_arg_reason(plan_json)
    if reason is None and (embedded := find_embedded_step_ref(plan_json)) is not None:
        # nexus-iy2ep: the retried plan is a new plan, so it is scanned for the embedded-ref defect too.
        reason = f"step reference {embedded.ref!r}: {embedded.reason}"
    if reason is None:
        return plan_json
    raise ValueError(f"planner plan cannot run: {reason}; no step was run")


@bound_to("nx_answer_plan_helpers")
async def _nx_answer_plan_miss(
    question: str,
    *,
    scope: str = "",
    max_steps: int = 6,
    few_shot_matches: "list | None" = None,
    coverage: "RequestCoverage | None" = None,
    enforce_eligibility: bool = False,
) -> Any:
    """Decompose *question* into a plan via claude_dispatch, execute it,
    and return a synthetic Match for plan_run.

    *coverage* (RDR-232 Phase 2, nexus-jypmj.2.3) is the request's derived coverage and
    *enforce_eligibility* is the caller's eligibility filter's ``enforce`` (the caller read the gate once
    for the whole request; this function does not re-read it). With both, the near-miss plans offered as
    few-shot examples are only those the request's answer kind may use: a rejected shape must not teach
    the planner its structure. Without either, the examples are those passed in.
    """
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time
    from nexus.plans.match import Match  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
    corpus_hint = f" Focus on the '{scope}' corpus." if scope else ""

    # Give the planner the actual collection names it can search against.
    # Without this, the LLM writes `corpus="knowledge,code,docs"` — generic
    # tokens that may not match any collection in the caller's sandbox.
    try:
        available = _get_collection_names()
    except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
        available = []
    corpus_names_hint = ""
    if available:
        shown = _sample_collection_names_by_prefix(available, _PLANNER_COLLECTION_HINT_MAX)
        corpus_names_hint = (
            f"\n\nAvailable collection names in this environment: "
            f"{', '.join(shown)}"
            + (f" (and {len(available) - len(shown)} more)" if len(available) > len(shown) else "")
            + ".  Pass collection names to `search` via `corpus=<name>` — "
            "bare prefixes like 'knowledge' or 'code' will miss if no "
            "collection actually starts with that prefix."
        )

    # nexus-mhyf3 (CacheRAG R1): inject the nearest stored plans as few-shot
    # examples. On a miss these near-miss matches are still the most similar
    # historical plans; demonstrating their structure measurably lifts plan
    # quality over the prior zero-shot prompt.
    from nexus.plans import eligibility as _eligibility  # noqa: PLC0415 — deferred, rare/branch-local (nexus-jypmj.2.3)

    if coverage is not None and enforce_eligibility:
        few_shot_matches = _eligibility.eligible_matches(
            _eligibility.coerce_kind(coverage.answer_kind), few_shot_matches,
            1 if coverage.names_one_source else 0,
            (_nx_answer_session_project(), *_nx_answer_session_project_aliases()),
        )
    few_shot_block = _format_plan_few_shot(few_shot_matches)
    if few_shot_block:
        import structlog as _slog2  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
        # One "\nPlan: " per example: each example is rendered as
        # "Question: <one-line desc>\nPlan: <json>" and the description is
        # whitespace-collapsed (no embedded "\nPlan: "), so this counts
        # examples exactly.
        _slog2.get_logger().info(
            "nx_answer_planner_few_shot",
            examples=few_shot_block.count("\nPlan: "),
        )

    prompt = (
        f"Decompose this question into a retrieval-and-analysis plan "
        f"with at most {max_steps} steps:{corpus_hint}\n\n"
        f"{few_shot_block}"
        f"Question: {question}\n"
        f"{_nx_answer_planner_request_block(coverage)}"
        f"{corpus_names_hint}\n\n"
        f"{_PLANNER_SCOPING_RULES}\n\n"
        f"{_PLANNER_TOOL_REFERENCE}\n"
        f"Return the plan as {{\"steps\": [...]}} where each step is "
        f"{{\"tool\": \"<bare name>\", \"args\": {{...}}}}."
    )

    # Inline planner timeout: 300s — decomposing a question into a
    # plan is heavier than a single operator call (multi-step reasoning,
    # tool-choice enumeration). 120s was hitting the timeout on
    # non-trivial questions. Callers of nx_answer see the miss path
    # as a hang when this trips.
    #
    # nexus-wr5o: claude -p occasionally returns malformed JSON despite
    # --output-format json --json-schema (transient model output drift,
    # partial stream, null structured_output on first attempt). One retry
    # on OperatorOutputError catches the transient case; OperatorError
    # (subprocess non-zero) and OperatorTimeoutError do NOT retry — those
    # are not transient. Halved timeout on retry so a single hang doesn't
    # double total wall time.
    from nexus.operators.dispatch import OperatorOutputError as _OpOutputError  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time
    # RDR-196 .p2c (nexus-nyry9.16): opt-in ``model=`` override for the
    # inline planner's own dispatch, gated on the SAME
    # ``NX_OPERATOR_MODEL_TIERING`` env var that gates
    # ``plans/runner.py``'s per-operator tiering — the two are exercised
    # together by the .p2c A/B (baseline: env unset, no override, argv
    # unchanged; candidate: env set, planner dispatches at the "cheap"
    # tier alias). Unset (default) is a complete no-op — ``model=None``
    # appends no ``--model`` flag, byte-identical to every pre-.p2c call.
    #
    # RDR-196 .p2d (nexus-nyry9.17): the planner is UNMEASURED, not HOLD-
    # by-decision — the .p2c candidate arm never ran. It does NOT join the
    # cheap flip. UPDATED by nexus-ek8tr (2026-08-21, superseding the
    # "default path leaves _planner_model at None" wording that used to
    # sit here): the default path now pins STRONG_DEFAULT_ALIAS
    # explicitly (see the branch below); only the ``== "0"`` kill switch
    # leaves the dispatch bare. The TIER question stays open
    # (nexus-i8to5) — the pin names the incumbent, it does not choose a
    # tier.
    # nexus-ek8tr (2026-08-21): the default path now pins the planner to
    # STRONG_DEFAULT_ALIAS explicitly instead of inheriting the box CLI
    # default bare — same dispatch, same model in practice, no longer an
    # accident. Kill switch "0" restores the bare pre-tiering dispatch.
    # The planner's TIER remains UNMEASURED (Sam decision, nexus-i8to5);
    # this pins the incumbent, it does not change it.
    _planner_model: str | None = None
    if _os.environ.get("NX_OPERATOR_MODEL_TIERING") == "1":
        from nexus.operators.model_tiers import resolve_model_for_tier  # noqa: PLC0415 — rare/branch-local path; measurement-only opt-in

        _planner_model = resolve_model_for_tier("cheap")
    elif _os.environ.get("NX_OPERATOR_MODEL_TIERING") != "0":
        from nexus.operators.model_tiers import STRONG_DEFAULT_ALIAS  # noqa: PLC0415 — rare/branch-local path; default-path pin (nexus-ek8tr)

        _planner_model = STRONG_DEFAULT_ALIAS

    async def _plan_from(planner_prompt: str) -> str:
        """One planner round trip, normalized to the dispatchable tools, as ``plan_json`` text."""
        payload = None
        last_output_error: _OpOutputError | None = None
        for attempt in range(2):
            attempt_timeout = 300.0 if attempt == 0 else 150.0
            try:
                payload = await claude_dispatch(
                    planner_prompt, _PLANNER_SCHEMA, timeout=attempt_timeout,
                    model=_planner_model, operator="planner",
                )
                break
            except _OpOutputError as exc:
                last_output_error = exc
                import structlog as _slog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
                _slog.get_logger().warning(
                    "nx_answer_planner_output_error",
                    attempt=attempt + 1,
                    error=str(exc)[:300],
                )
        if payload is None:
            # Both attempts hit OperatorOutputError. Re-raise the second one
            # (most recent diagnostic) so the caller's error string carries
            # the most-actionable snippet.
            assert last_output_error is not None
            raise last_output_error
        steps = payload.get("steps", []) if isinstance(payload, dict) else []
        if not steps:
            raise ValueError("planner returned empty plan")

        # RDR-189 P1 (nexus-z1d0l.1.4): ``check`` and ``verify`` are dispatchable (the runner's
        # ``_OPERATOR_TOOL_MAP`` carries both) and return the host-bound witness payload, so the
        # planner may emit them; before this a witness step was dropped and no ad-hoc plan could
        # reach one.
        _ALLOWED_TOOLS = {
            "search", "query", "traverse", "store_get_many",
            "extract", "rank", "compare", "summarize", "generate",
            "check", "verify",
        }
        # The LLM planner emits either the bare operator name ("extract") or
        # the resolved MCP tool name ("operator_extract" / full prefix form).
        # Normalize all three to the bare form the dispatcher's _OPERATOR_TOOL_MAP
        # expects as a key.
        _TOOL_ALIASES = {
            "grep": "search", "read": "search", "bash": "search",
            "find": "search", "glob": "search",
            "web_search": "search", "web_fetch": "search",
            # operator_* → bare op name (the runner dispatcher remaps back)
            "operator_extract": "extract",
            "operator_rank": "rank",
            "operator_compare": "compare",
            "operator_summarize": "summarize",
            "operator_generate": "generate",
            "operator_check": "check",
            "operator_verify": "verify",
        }
        # Catalog tools the LLM might reach for — map to the closest allowed
        # tool (traverse covers link walks; search covers catalog_search use
        # cases).  Prevents silent `planner_step_dropped` when the planner
        # hasn't fully internalised the "no catalog_* in plans" rule.
        _CATALOG_TOOL_REDIRECTS = {
            "link_query": "traverse",
            "links": "traverse",
            "catalog_search": "search",
            "catalog_show": "query",
            "catalog_list": "query",
            "catalog_resolve": "traverse",
            "catalog_stats": None,  # nothing plan-step-worthy to redirect to
        }
        _TOOL_ALIASES.update({
            k: v for k, v in _CATALOG_TOOL_REDIRECTS.items() if v is not None
        })
        import structlog as _slog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
        _plog = _slog.get_logger()
        normalized = []
        dropped: list[str] = []
        for step in steps:
            raw_tool = step.get("tool", "")
            bare = raw_tool.rsplit("__", 1)[-1] if raw_tool.startswith("mcp__") else raw_tool
            # nexus-iy2ep: a planned "Verify" or "Check" is the operator, not a tool to drop silently (dropping a
            # verify step would let the answer pass for a checked one); the allowlist is all lower case.
            bare = _TOOL_ALIASES.get(bare.lower(), bare.lower() if bare.lower() in _ALLOWED_TOOLS else bare)
            if bare not in _ALLOWED_TOOLS:
                _plog.warning("planner_step_dropped", raw_tool=raw_tool, bare=bare)
                dropped.append(raw_tool or bare or "?")
                continue
            step["tool"] = bare
            normalized.append(step)

        if not normalized:
            # Search review I-5: surface the dropped tools in the error so the
            # caller's "planner failed" message can explain why (e.g. the LLM
            # picked Bash / grep / WebFetch which aren't dispatchable).
            detail = ", ".join(sorted(set(dropped))) if dropped else "(no tools at all)"
            raise ValueError(
                f"planner returned only non-dispatchable tools: {detail}"
            )
        return json.dumps({"steps": normalized})

    plan_json = await _plan_from(prompt)
    # nexus-jypmj.4: a $stepN.field inside other text or an object is never substituted, so plan_run
    # would refuse this plan after the planner was paid for. Say what is wrong and ask once more. The
    # retry is the same prompt with the error text appended (concatenation: the text carries a token
    # from the planner's own output, so it is never a format string). A second bad plan goes on to
    # plan_run, which refuses it as it did before; the retry's cost lands in the ambient usage sink.
    from nexus.plans.runner import find_embedded_step_ref  # noqa: PLC0415 — deferred; runner is heavy and this is the planner path

    embedded = find_embedded_step_ref(plan_json)
    if embedded is not None:
        import structlog as _slog3  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
        _slog3.get_logger().warning(
            "nx_answer_planner_step_ref_retry", ref=embedded.ref, reason=embedded.reason[:200],
        )
        try:
            plan_json = await _plan_from(
                prompt
                + "\n\nYour previous plan was refused before it ran: "
                + str(embedded)[:200]
                + "\nReturn the plan again with every argument exactly one $stepN.<field> reference, "
                + "a list of them, or a literal with no reference in it."
            )
        except Exception as exc:  # noqa: BLE001 — the retry is best-effort; the first plan stands and plan_run refuses it by name
            # A retry that times out, returns unusable output or an empty plan must not replace the
            # real refusal with its own error: keep the first plan, whose embedded ref plan_run
            # reports exactly as it did before the retry existed.
            _slog3.get_logger().warning(
                "nx_answer_planner_step_ref_retry_failed",
                error_type=type(exc).__name__, error=str(exc)[:200],
            )
    plan_json = await _claimed_verify_plan(plan_json, prompt, _plan_from, may_retry=embedded is None)
    return Match(
        plan_id=0,
        name="ad-hoc",
        description=question,
        confidence=None,
        dimensions={},
        tags="ad-hoc",
        plan_json=plan_json,
        required_bindings=["intent"],
        optional_bindings=[],
        default_bindings={"intent": question},
        parent_dims=None,
    )


# ── RDR-084 helpers ───────────────────────────────────────────────────────────


def _load_ad_hoc_ttl() -> int:
    """Return the TTL (days) applied to auto-saved ad-hoc plans.

    Reads ``.nexus.yml#plans.ad_hoc_ttl`` via :func:`nexus.config.load_config`
    with a 30-day fallback. A config load failure also falls back to 30
    — the growth feature is best-effort and must never block ``nx_answer``.
    """
    try:
        config = load_config()
    except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
        return 30
    plans_section = config.get("plans") if isinstance(config, dict) else None
    if not isinstance(plans_section, dict):
        return 30
    value = plans_section.get("ad_hoc_ttl", 30)
    try:
        return int(value)
    except (TypeError, ValueError):
        return 30


# ── RDR-080 orchestration tools ───────────────────────────────────────────────

#: nexus-h33x8.6 a4: default wall-clock budget for nx_answer's PLAN-
#: EXECUTION phase (Step 4, the ``plan_run`` call). ``None`` = no budget
#: enforced — the pre-a4 behavior, relying only on each operator's own
#: (typically 300s) internal timeout. Kept as a named constant per the
#: "do not change default behavior silently" constraint: every existing
#: caller that doesn't pass ``budget_seconds`` gets exactly this value.
_NX_ANSWER_DEFAULT_BUDGET_SECONDS: float | None = None

#: nexus-nyry9.2 (RDR-196 .r2): sentinel for ``budget_exhausted_at_step``
#: when the budget is exhausted BEFORE any plan step executes -- i.e.
#: during Step 1 (the plan-match gate and, on a miss, the inline
#: LLM planner's own claude -p round trip). Prior to this fix that
#: phase ran wholly outside ``budget_seconds`` (deadline was computed
#: at call entry but never consulted until ``plan_run``), so a slow
#: planner could burn the caller's entire budget and nx_answer would
#: still go on to execute the now-late plan. Deliberately 0 rather
#: than a re-purposed ``-1`` or ``plan_run``'s own 1-indexed step
#: numbering (:mod:`nexus.plans.runner`, always >= 1): 0 can never
#: collide with a real step index, so a marker reading "step 0 of M"
#: is unambiguous evidence that zero plan steps ran.
_NX_ANSWER_BUDGET_EXHAUSTED_PRE_PLAN: int = 0

#: RDR-196 .p1e review-fix round 2 (code-review-expert T2 [23115]):
#: the STABLE PREFIX of the budget-exhausted partial-answer marker text
#: -- the single emitter below (``_budget_exhausted_response``) builds
#: the full marker as
#: ``f"{NX_ANSWER_BUDGET_EXHAUSTED_MARKER_PREFIX} ({kind}) after step
#: {N} of {M} — partial answer]"`` (``kind`` is ``"time"`` or ``"cost"``
#: -- RDR-196 .p3c, nexus-nyry9.21: the USD budget reuses this exact
#: marker rather than a second shape); only this prefix is a stable,
#: shared contract (kind/N/M vary per run, so the full string is never
#: itself a constant). ``commands/answer_runs.py``'s ``_row_is_failed`` imports
#: THIS constant to recognize a budget-exhausted row's ``final_text``
#: rather than retyping the literal -- a second hand-typed copy would
#: silently drift the moment either side's wording changed (exactly the
#: duplication this module's docstring notes elsewhere have avoided by
#: keeping the marker to one emitter; the read side needs the prefix
#: too, so it is exported as a named constant instead of inlined here).
NX_ANSWER_BUDGET_EXHAUSTED_MARKER_PREFIX: str = "[budget exhausted"


def _non_answer_prefix() -> str:
    """``NON_ANSWER_NOTICE_PREFIX``, imported on first use (deferred like its
    other consumer, ``_error_result``)."""
    from nexus.plans.answer_shape import NON_ANSWER_NOTICE_PREFIX  # noqa: PLC0415 — deferred: only reached when a notice is composed

    return NON_ANSWER_NOTICE_PREFIX


def _insufficient_evidence_prefix() -> str:
    """``INSUFFICIENT_EVIDENCE_NOTICE_PREFIX``, imported on first use (RDR-232 nexus-jypmj.3.3)."""
    from nexus.plans.answer_shape import INSUFFICIENT_EVIDENCE_NOTICE_PREFIX  # noqa: PLC0415 — deferred: only reached when a notice is composed

    return INSUFFICIENT_EVIDENCE_NOTICE_PREFIX


def _exact_key_join_prefix() -> str:
    """``EXACT_KEY_JOIN_NOTICE_PREFIX``, imported on first use (RDR-147, nexus-irndi)."""
    from nexus.plans.answer_shape import EXACT_KEY_JOIN_NOTICE_PREFIX  # noqa: PLC0415 — deferred: only reached when a notice is composed

    return EXACT_KEY_JOIN_NOTICE_PREFIX


#: RDR-200 §Telemetry (nexus-4e75w.5). Handoff-row marker — the SAME
#: "a stable prefix, followed by call-specific detail" convention as
#: ``NX_ANSWER_BUDGET_EXHAUSTED_MARKER_PREFIX`` above. Written by
#: ``nx_answer`` itself, BEFORE the envelope ever returns to a caller
#: (RDR-200 R2 — the ordering rule that keeps telemetry from going
#: dark). Full text shape: ``f"{PREFIX} continuation_id={id}]"``.
#: ``commands/answer_runs.py``'s four-way split imports THIS constant
#: rather than retyping the literal, matching the budget-marker's own
#: precedent for why (a hand-typed second copy silently drifts).
NX_ANSWER_CONTINUATION_MARKER_PREFIX: str = "[continuation handed off"

#: RDR-200 §Telemetry. Completion-REPORT marker — written by
#: ``nx_answer_report``, a SECOND, independent append (never a mutation
#: of the handoff row; the telemetry log is append-only by doctrine).
#: Paired with a handoff row at READ time
#: (``commands/answer_runs.py``) by matching the ``continuation_id``
#: embedded in both markers' text. A report row is a REPORT EVENT, not
#: a run — ``commands/answer_runs.py``'s four-way split excludes any row
#: carrying this prefix entirely, never counting it as executed/failed/
#: handed-off/degenerate. Full text shape:
#: ``f"{PREFIX} continuation_id={id} ok={ok}] {excerpt}"``.
NX_ANSWER_CONTINUATION_REPORT_MARKER_PREFIX: str = "[continuation completed"


# HISTORY (RDR-080 P1). Internal flow: (1) plan-match gate — on a hit,
# execute the matched plan; on a miss, dispatch an inline LLM planner to
# decompose the question and execute the resulting plan; (2) single-step
# guard — a matched plan with exactly one `query` step reroutes to
# `query()` directly; (3) execute via `plan_run`; (4) record run metrics
# to T2 `nx_answer_runs`.
#
# Plan choice (RDR-196 Phase 3, nexus-nyry9.20): on every plan-match hit,
# among the contiguous prefix of candidates within
# PLAN_CHOICE_CONFIDENCE_BAND of the best raw confidence, the one with the
# lowest PREDICTED cost from its step shape is chosen (ties break by
# matcher position); outside that prefix, confidence wins regardless of
# cost. Logged as an `nx_answer_plan_choice` structlog event and in the
# structured envelope's `plan_choice` field.
#
# Latency (re-measured nexus-h33x8.6 DO 1-3 from the nx_answer_runs T2
# table, executed plans only, n=142; corrects an earlier docstring that
# overstated the fast end ~45x by counting zero-step error rows as
# successes): p50 80.1s, p95 217.1s, p99 316.7s, mean 97.7s; 0.7% finish
# under 5s, 88.7% take >= 30s, 33.8% take >= 2min. Each operator step spawns a `claude -p` subprocess with a
# 300-second timeout and an ~11s substrate bootstrap floor; a plan-match
# miss adds an inline-planner round trip (also up to 300s) on top. The
# single-step `query()` fast path (mean ~2s) fires only for a matched plan
# that is exactly one `tool: query` step. `plan_run` emits per-step
# `nx_answer_step_start`/`nx_answer_step_complete` structlog events so a
# caller tailing the MCP log sees progress in real time.
#
# budget_usd enforcement (RDR-196 .p3c, gated on
# `budget_default.BUDGET_ENFORCEMENT_ENABLED`): a non-positive value is a
# loud bounds error before any dispatch (0 does not mean unlimited). Once
# Step 1 resolves a plan, its predicted cost is compared against the
# REMAINING budget as a WARN-and-run pre-flight check, not a refusal (Sam's
# round-2 decision, docs/rdr/rdr-196-cost-aware-nx-answer.md § Phase 3) —
# the step-shape cost estimate has no real per-plan discriminating power in
# the live population, so exceeding it warns rather than blocks. The REAL
# enforcement is a mid-run stop-line: `plan_run` sums MEASURED per-step
# costs and stops the segment AFTER the one that would exceed the cap, so
# the run total can overshoot `budget_usd` by up to that final segment's
# cost — documented contract, not a bug. A tripped budget (either axis)
# returns the same `[budget exhausted ...]` marker, `(cost)` or `(time)`
# naming which axis.
#
# budget_seconds (nexus-h33x8.6 a4) bounds ONLY the plan-execution phase
# (Step 4), measured from this call's start. The plan-miss inline-planner
# phase is checked immediately after Step 1 (nexus-nyry9.2 fix — it used to
# dispatch before any deadline check and pay its cost regardless of
# budget); an already-exhausted budget at that point returns the
# exhaustion marker at step 0. There is no "retrieval-only" plan exemption
# from the deadline (nexus-nyry9.5 deleted it — no shipped builtin plan
# was ever found to route into that bucket): every non-single_query plan
# is budget-bound at Step 4.
@mcp.tool(
    title="Multi-Step Knowledge Answer",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
@bound_to("nx_answer_operators")
async def nx_answer(
    question: Annotated[str, Field(description="Natural-language question to answer.")],
    scope: Annotated[str, Field(
        description=(
            "Catalog subtree or corpus filter (e.g. \"1.2\" or \"knowledge\"). "
            "A corpus scope narrows the corpus a plan declares (a plan entry under "
            "the scope is kept, \"all\" becomes the scope); a retrieval step whose "
            "corpus has nothing under the scope is skipped and reported in the "
            "envelope's scope_diagnostics. A catalog subtree is a filter, never a corpus: "
            "it filters every query and search_metadata_scoped step, whatever its corpus "
            "(outcome subtree_filtered). A step on a tool with no subtree filter "
            "(search, search_topic_scoped, search_graph_hop, search_aspect_scoped) runs "
            "unscoped, and so does any step under a document-level address such as "
            "1.2.4686; both are named in the answer text and in scope_diagnostics "
            "(outcome subtree_not_applied)."
        ),
    )] = "",
    context: Annotated[str, Field(description="Supplementary caller-supplied context for the plan matcher.")] = "",
    max_steps: Annotated[int, Field(description="Cap on plan DAG size, passed to the inline planner on a plan-match miss.")] = 6,
    budget_usd: Annotated[float | None, Field(
        description=(
            "Soft per-call cost guidance in USD, not a hard limit — an "
            "over-estimate warns rather than refuses. None (default) uses "
            "the derived default budget. A non-positive value is refused "
            "with an error before any dispatch."
        ),
    )] = None,
    budget_seconds: Annotated[float | None, Field(
        description=(
            "Optional hard wall-clock budget for the plan-execution phase "
            "only, measured from this call's start. None (default) enforces "
            "no budget. When it trips, retrieved results plus any partial "
            "operator text are returned instead of blocking further."
        ),
    )] = _NX_ANSWER_DEFAULT_BUDGET_SECONDS,
    trace: Annotated[bool, Field(description="When False, redacts the question and final_text in the run log.")] = True,
    dimensions: Annotated[dict[str, Any] | None, Field(
        description=(
            "Dimensional filter for the plan-match gate, e.g. "
            "{\"verb\": \"research\"}. Unset considers every active plan. "
            "The key answer_kind (lookup, synthesis, discovery/listing, comparison, audit, "
            "debug) is a hint about the answer you want, not a filter."
        ),
    )] = None,
    structured: Annotated[bool, Field(
        description=(
            "Return an envelope dict ({final_text, chunks, plan_id, "
            "step_count, answer_shape, ...}) instead of a bare string. "
            "The envelope's plan_id is the matched library plan or, on a "
            "miss, the plan this call grew and saved; 0 when no row exists "
            "(for example ttl 0, a failed save, or a run that ended before a plan was grown)."
        ),
    )] = False,
    min_confidence: Annotated[float | None, Field(
        description=(
            "Per-call plan-match confidence floor override, in [0.0, 1.0]. "
            "None (default) uses the global floor."
        ),
    )] = None,
    force_dynamic: Annotated[bool, Field(
        description="Skip the plan-match gate entirely and route directly to the inline LLM planner.",
    )] = False,
    bindings: Annotated[dict[str, Any] | None, Field(
        description=(
            "Caller-supplied plan bindings (e.g. {\"content_type\": \"rdr\"}) "
            "that reach the plan runner and are advertised to the matcher as "
            "available, making type-scoped builtin plans reachable. The keys "
            "source (an RDR id such as RDR-<number>, or a catalog tumbler), owner "
            "(a tumbler or registered owner name) and project (a registered "
            "owner name such as ART) are reserved: they name the document the "
            "question is about and which project's it is, are never plan "
            "bindings, and are reported back in the envelope's "
            "evidence_request. With no owner, project or subtree scope, an "
            "RDR number that several projects hold is qualified by the "
            "session's own project when the server knows it reliably "
            "(Claude Code sets CLAUDE_PROJECT_DIR); the result is marked "
            "inferred, and a title or a registered project name in the "
            "question that contradicts it blocks the inference. Claude "
            "Desktop and Cowork start the server without that variable, so "
            "nothing is inferred there: pass owner or project to choose."
        ),
    )] = None,
    continuation: Annotated[bool | None, Field(
        description=(
            "None (default) uses the policy default (currently off). False "
            "forces the full headless run. True requests continuation mode: "
            "live for an eligible plan cut, in which case this call stops "
            "before the terminal suffix and the caller must complete the "
            "reduction and report it via nx_answer_report. When no "
            "envelope can be produced the plan is not re-run: an empty "
            "prefix returns the no_evidence answer, and any other failure "
            "returns answer_shape \"error\" with continuation null and "
            "the reason in final_text. Use continuation=False for a "
            "headless answer."
        ),
    )] = None,
) -> "str | dict":
    """Answer a knowledge question via plan-match-first, multi-step retrieval.

    Use `search`/`query` directly for a single-step, known-shape lookup:
    this tool reduces from many documents and is NOT sub-second
    (p50 ~80s, p95 ~217s). Matches a saved plan (an inline planner grows
    one on a miss), runs it, and returns the answer.

    Returns the final step's output as a string, or with `structured=True`
    an envelope (`{final_text, chunks, plan_id, step_count, answer_shape,
    coverage, run_summary, ...}`). `plan_id` is the matched plan or, on a
    miss, the plan this call grew and saved; 0 when no row exists.

    Constraints:
    - `budget_usd` is a soft cost guide (warns, can overshoot);
      `budget_seconds` is a hard wall-clock cap on plan execution only.
    - A corpus or collection `scope` narrows each retrieval step's plan-
      declared corpus; a step with nothing under it is skipped and named
      in `scope_diagnostics` (text mode: a `[scope conflict: ...]` line).
    - `continuation=True` needs a matching `nx_answer_report` call.
    - The coverage check is on by default: it adds model calls (latency,
      about 0.02 USD a run) and can withhold
      an answer as "uncovered". `NX_ANSWER_COVERAGE=0` turns it off.
    - `answer_shape` says what `final_text` is. Prose follows for
      "answered" and "insufficient_evidence" (opens with
      `[insufficient-evidence: <n> unresolved]`, names each unsettled
      part, then answers). Any other value ("uncovered" included) is
      a one-line notice, never the raw payload.
    - `run_summary.persistence` (persisted, dropped, unsupported,
      unverified, not_recorded): only "persisted" means the engine kept
      the run's coverage summary.
    - Text mode opens a degraded answer with `[budget exhausted ...]`,
      `[non-answer: <shape>]` or `[insufficient-evidence: ...]`. A
      merged exact-key join puts `[exact-key join: ...]` first.
    """
    import time  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site
    import structlog as _slog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
    from types import SimpleNamespace  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site (nexus-nyry9.2 pre-Step-2 budget stand-in)

    # GH #1527 (nexus-qiah5): ``scope`` may name a registered owner; resolve
    # it to the owner's tumbler once, here, so the plan-run binding and the
    # single-step fast path see the same value. A corpus name (the other
    # documented form) matches no owner and passes through unchanged.
    if scope:
        from nexus.catalog.owner_scope import OwnerScopeError, resolve_owner_scope  # noqa: PLC0415 — deferred, branch-local
        _scope_cat = _get_catalog()
        if _scope_cat is not None:
            try:
                scope = resolve_owner_scope(_scope_cat, scope, strict=False)
            except OwnerScopeError as exc:
                return _fail(f"Error: scope {exc}")

    from nexus.mcp_infra import get_t1_plan_cache  # noqa: PLC0415 — circular-dep avoidance (mcp package import deferred)
    from nexus.plans.budget_default import (  # noqa: PLC0415 — deferred for startup cost; call-time import so a test's monkeypatch on the module attribute is honored every call (RDR-196 .p3c, nexus-nyry9.21)
        BUDGET_ENFORCEMENT_ENABLED as _budget_enforcement_enabled,
        DERIVED_BUDGET_USD as _derived_budget_usd,
    )
    from nexus.plans.cost_estimate import (  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
        PLAN_CHOICE_CONFIDENCE_BAND,
        PlanCostEstimate,
        choose_within_band,
        estimate_plan_cost,
        get_cached_price_table,
    )
    from nexus.plans import eligibility as _eligibility  # noqa: PLC0415 — call-time module read so a test's patch of the constant is honored (RDR-232 nexus-jypmj.2.3)
    from nexus.plans.request_coverage import extraction_enabled as _extraction_enabled  # noqa: PLC0415 — deferred; the gate follows the extraction switch (nexus-jypmj.2.8)
    from nexus.plans.request_coverage import SKIPPED_OUTCOME as _EXTRACTION_SKIPPED_OUTCOME  # noqa: PLC0415 — deferred, as below
    from nexus.plans.request_coverage import FAILED_OUTCOMES as _EXTRACTION_FAILED_OUTCOMES  # noqa: PLC0415 — deferred; a failed extraction runs the gate in shadow for its request (nexus-x3eoc)
    from nexus.plans.request_coverage import note_extraction_outcome as _note_extraction_outcome  # noqa: PLC0415 — deferred; the process-level signal of a failing extraction (nexus-jypmj.16)
    from nexus.plans.matcher import plan_match as _plan_match  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
    from nexus.plans.runner import plan_run as _plan_run  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
    from nexus.plans.verb_infer import infer_verb as _infer_verb  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

    _log = _slog.get_logger()
    start = time.monotonic()
    # RDR-203 D5 (nexus-dt2tu.3): the per-call composite-capability record,
    # initialised to False HERE, at call entry -- not at the run-start site
    # further down, which assigns rather than introduces them. The
    # planner-failure arm (below, well upstream of the run-start site)
    # records a run on ITS OWN failure path and reads these two names; a
    # name first bound at the run-start site would be unbound on that
    # path, and the arm's own `try: ... except Exception: pass` would
    # swallow the resulting UnboundLocalError and silently stop recording
    # planner-failure runs. See `test_planner_failure_arm_upstream_of_run_start_still_records`.
    composite_supported_at_start = False
    early_bump_fired = False
    # RDR-196 Phase 3 Step 1 (nexus-nyry9.20, code-review round 1
    # dormancy item, T2 nyry9.20-code-review-2026-08-21): captured by
    # Step 1 below when it resolves a plan-match hit, read by `_result`'s
    # closure to populate the structured envelope's `plan_choice` field.
    # Declared here (bound to None) so every `_result(...)` call site --
    # including ones on paths that never reach Step 1's hit branch, e.g.
    # the inline-planner-miss error path -- has a defined value to read;
    # a closure that only got assigned inside one conditional branch
    # would raise on any call from an earlier-returning path.
    _plan_choice_info: "dict | None" = None
    # nexus-90gyo: the answer-shape verdict for the plan path (see
    # ``nexus.plans.answer_shape``). ``None`` on every path that never
    # reached final_text extraction (errors, misses, the single-step
    # fast path, a continuation handoff); a shape value string once the
    # plan path classified its result. Read by `_result`'s closure.
    _answer_shape: "str | None" = None
    # nexus-h33x8.6 a4: anchored at call entry (not at plan_run's own
    # start) so "budget_seconds" reads as "answer me within N seconds
    # total", matching caller intuition. Threaded through to plan_run
    # unconditionally at Step 4 below (nexus-nyry9.5, RDR-196 .r5: the
    # deadline exemption a prior classify_plan bucket used to carry was
    # deleted — see that function's own docstring).
    deadline = start + budget_seconds if budget_seconds is not None else None

    # RDR-196 .p3c (nexus-nyry9.21): USD budget enforcement state, all
    # declared here (bound to inert defaults) for the same reason
    # `_plan_choice_info` is above -- every `_result(...)` call site,
    # including ones on paths that resolve before pricing ever runs,
    # must see a defined value. `effective_budget_usd` is computed just
    # before Step 1 below (after `_result` is defined, alongside the
    # `min_confidence` bounds check) -- the caller's `budget_usd` when
    # supplied, else the derived default, but ONLY when
    # `BUDGET_ENFORCEMENT_ENABLED` -- the single gate for ALL
    # enforcement (bounds check, pre-flight refusal, mid-run stop).
    effective_budget_usd: "float | None" = None
    #: Captures the run's out-of-step dispatch usage: the inline planner's
    #: own claude_dispatch (D5 / nexus-nyry9.21, closing the .r2 gap for the
    #: USD axis) via the ambient sink wrapped around the Step 1 miss-path
    #: dispatch below, and the structured request extraction's call
    #: (nexus-jypmj.9). Stays empty (spend 0.0) on a plan-match HIT that made
    #: no extraction call. Its sum is the run's ``out_of_step_cost_usd``
    #: (stored, nexus-jypmj.5), in the run's cost_usd and the budget's running spend.
    _out_of_step_usage_sink: list = []
    #: Set once, in the pre-Step-2 budget check below, to
    #: `effective_budget_usd` minus whatever the planner already spent.
    #: Threaded into `plan_run` at Step 4 as `budget_usd_remaining`.
    #: `None` whenever enforcement is inactive for this call -- mirrors
    #: `deadline`'s own "only pass the kwarg when set" discipline.
    _budget_remaining_usd: "float | None" = None
    #: RDR-196 .p3c round-2 (Sam's decision on the critic's CRITICAL, T2
    #: p3c-critique-2026-08-21) / round-3 (critic Significant, T2
    #: p3c-critique round 3): the ONE accumulator for every budget
    #: WARNING this call can produce -- D4's no-estimate case, the
    #: demoted over-cap pre-flight (was a hard refusal; the step-shape
    #: estimator has no per-plan discriminating power in the live
    #: population, see `_emit_budget_warning`'s own docstring below),
    #: and the mid-run unknown-cost blind-spot signal (critic
    #: Significant 1). Each entry is a ``{"kind": ..., "detail": ...}``
    #: dict, not a formatted string -- round 3 made this
    #: MACHINE-READABLE (critic Significant: "over-cap fires on every
    #: tight-budget call; no-estimate/unknown-cost are rare
    #: cost-tracking-quality anomalies" -- a caller/`.22` needs to tell
    #: those apart without grepping prose) so `_result`'s closure below
    #: can derive BOTH the human leading text line(s) AND a structured
    #: `budget_warnings` list from the SAME data, never two
    #: independently-maintained shapes. A list, not a single dict:
    #: independent warning kinds can co-occur in one call (e.g. a
    #: no-estimate pre-flight warning AND an unknown-cost blind spot
    #: found during execution) and must not silently overwrite each
    #: other. Read by `_result`'s closure so EVERY exit path this call
    #: can take after a warning is emitted carries all of them, in both
    #: shapes.
    _budget_warning_entries: "list[dict[str, str]]" = []
    #: nexus-4h0oh follow-up (code-review T2 [24199]): 1-indexed plan-
    #: step positions from a real ``PlanResult.dropped_reduce_steps``
    #: (see that field's own docstring in ``plans/runner.py``) — read by
    #: ``_result``'s closure directly, the SAME "closure-scoped
    #: accumulator, never a per-call-site parameter" pattern
    #: ``_budget_warning_entries`` above uses, so every exit path this
    #: call can take after a real ``plan_run`` call carries it without
    #: threading a new kwarg through every one of ``_result``'s many
    #: call sites. Stays ``[]`` on every path that never reaches a real
    #: ``PlanResult`` (single-step fast path, any error before Step 4,
    #: a stub result) — the same "no plan_run, nothing to drop" reading
    #: ``step_records``'s own default in ``_result`` already gives.
    _dropped_reduce_steps: "list[int]" = []
    #: RDR-232 section 2a (nexus-jypmj.1.3): the per-step scope diagnostics
    #: (``PlanResult.scope_diagnostics``, or the fast path's one entry), read by
    #: ``_result``'s closure on every exit path exactly like ``_dropped_reduce_steps``
    #: above. A path whose own text already names the conflict (the no-match
    #: notice) suppresses the extra notice line: ``_result`` checks the text.
    _scope_diagnostics: "list[dict[str, Any]]" = []

    def _set_scope_diagnostics(plan_result: Any) -> None:
        # Defensive isinstance: a MagicMock result's unconfigured attribute is a
        # truthy non-list (same landmine as ``_dropped_reduce_steps`` below).
        diag = getattr(plan_result, "scope_diagnostics", None)
        _scope_diagnostics[:] = (
            [d for d in diag if isinstance(d, dict)] if isinstance(diag, list) else []
        )
        # RDR-232 Phase 3 (nexus-jypmj.3.5): called right after every plan_run, so it is also where the run
        # summary notes that the run reached its terminal reduction and takes the coverage assessment.
        _run_summary.observe_plan_result(plan_result)

    # RDR-137 followup (nexus-n1908): normalize a malformed comma-list
    # scope to broad search (with a warning) so it doesn't filter
    # retrieval to nothing and trigger the ambient-context synthesis
    # failure. Done before any scope use (plan_match scope_preference,
    # plan-miss planner, grown-plan scope_tags).
    _scope_given = scope
    scope, _scope_warning = _nx_answer_normalize_scope(scope)
    if _scope_warning:
        _log.warning("nx_answer_scope_normalized", detail=_scope_warning)
    # nexus-jypmj.1.8 (code review F6, nexus-n1908): the caller asked for a scope and the run is NOT scoped.
    # The log line alone was silent to the caller; the text and the envelope say it too.
    _scope_normalized: "dict[str, str] | None" = (
        {"given": _scope_given.strip(), "applied": scope, "reason": _scope_warning} if _scope_warning else None
    )

    # nexus-0yrjr: derive the run bindings and the availability set
    # together, AFTER scope normalization so ``_nx_scope`` carries the
    # normalized value. The matcher is told exactly what this call can
    # bind, so it never offers a plan that cannot run — and a caller
    # supplying ``content_type`` / ``author`` makes the type-scoped
    # builtins reachable again.
    _caller_run, _caller_available = _nx_answer_caller_bindings(
        question=question, scope=scope, bindings=bindings,
    )
    # RDR-232 Phase 1 (nexus-jypmj.1.2): the reserved bindings source,
    # owner and project were removed from the run above; read them here as
    # the caller's evidence request. Disclosed in the envelope.
    _evidence_request = await _nx_answer_evidence_request(
        bindings=bindings, scope=scope, deadline=deadline,
    )
    # nexus-jypmj.1.18: an explicit owner also narrows the secondary streams (vector corpus, traversal).
    _caller_run.update(_nx_answer_owner_binding(_evidence_request))
    # RDR-232 Phase 2 (nexus-jypmj.2.2): what the request asks for, derived BEFORE plan_match in a stage of
    # its own. A caller's answer-kind hint rides in `dimensions` and is taken out here, since `dimensions` is a
    # hard filter over plans and none carries that key. Reported in the envelope and the evidence diagnostics.
    # Its answer kind is the request kind the eligibility gate judges plans by (below); the other plan-visible
    # use is the lifecycle-stream read.
    dimensions, _kind_hint = _nx_answer_split_kind_hint(dimensions)
    _request_coverage = await _nx_answer_request_coverage(
        question=question, scope=scope, evidence_request=_evidence_request, explicit_kind=_kind_hint,
        deadline=deadline, trace=trace,
        usage_sink=_out_of_step_usage_sink,  # nexus-jypmj.9: the extraction call is part of the run's cost and budget spend
    )
    # nexus-jypmj.1.4: resolve the named sources inside the owner qualifier
    # (bounded; nothing is guessed). The primary stream that reads the
    # resolved documents is merged at the runner (nexus-jypmj.1.6).
    # nexus-jypmj.2.4: an RDR id that only the question names takes the same path as a `source` binding (a
    # binding wins). It adds no owner, and the `_nx_owners` binding above was built without it.
    _evidence_request = _nx_answer_question_sources(_evidence_request, _request_coverage)
    # nexus-jypmj.2.4: the third tier, after the explicit owner/project and the owner scope: the session's
    # project, only when it is reliable and nothing explicit qualified an RDR source. Applied after the
    # `_nx_owners` binding above, so an inferred owner narrows no stream by itself; the one-source rule below narrows to
    # the document an inferred owner chose only when no other project carries the number (nexus-jypmj).
    # The two stages share ONE budget (PrimaryEvidenceCaps.max_seconds, or the answer's own deadline if sooner).
    from nexus.plans.request_coverage import project_name_candidates  # noqa: PLC0415 — deferred; matches this module's convention

    _source_deadline = _nx_answer_source_stage_deadline(deadline)
    _evidence_request = await _nx_answer_active_project(
        _evidence_request, _nx_answer_isolated("project_names", (), project_name_candidates, question or ""),
        scope=scope, deadline=_source_deadline,
    )
    _title_hints: dict[str, list[str]] = {}
    for _hint in _request_coverage.source_hints:
        if _hint.kind == "title":
            _title_hints.setdefault(_hint.source, []).append(_hint.text)
    _named_sources = await _nx_answer_named_sources(
        _evidence_request, deadline=_source_deadline, title_hints=_title_hints or None, trace=trace,
    )
    _evidence_request = _nx_answer_settle_inference(_evidence_request, _named_sources)
    # A source the resolver resolved to exactly one document has nothing left to tell apart, so its
    # "no project qualifier" ambiguity (derived before resolution) is withdrawn. One the active project
    # chose among documents that other projects also hold keeps a distinct `source_inferred` line instead.
    # One the session's project could not hold (`fallback`) was resolved to ANOTHER project's document by
    # elimination, not confirmed by any qualifier: its line stays (nexus-jypmj.2.4, confirmation N1).
    if _named_sources is not None:
        def _withdraw_unqualified() -> "RequestCoverage":
            return _request_coverage.without_unqualified_for(
                (s.ref.value for s in _named_sources.resolved() if not s.fallback),
                inferred_over={
                    s.ref.value: (
                        f"{s.ref.value} was resolved to {s.tumbler} by the session's project, inferred; "
                        f"{s.foreign} document(s) in other projects carry the same number"
                    )
                    for s in _named_sources.resolved() if s.inferred and s.foreign
                },
            )

        _request_coverage = _nx_answer_isolated("withdraw_unqualified", _request_coverage, _withdraw_unqualified)
    # RDR-232 section 2a (nexus-4xmpv, nexus-jypmj; Sam, 2026-10-30): a synthesis or unknown request that names exactly
    # ONE source reads that DOCUMENT. Once it resolved to one document, the run's scope binding becomes the document's
    # collection (defense in depth; the caller's own document address is kept) and its owner binding the document's
    # owner, and the runner's section 2a and owner narrowing apply them to EVERY retrieval step of EVERY plan. The
    # document itself is the run's DocumentConfinement, built once the primary read has the manifest's chunk hashes
    # (below): the engine's chunk filter on search/query, the document's address on traverse, and no dispatch for a step
    # that cannot be confined. Replaces the strategy deny-list.
    # ``_step_scope`` is the scope the steps run under (the collection, or the caller's document address); ``scope``
    # stays what the caller gave (plan matching, the inline planner's corpus hint, plan growth and the envelope's
    # ``scope`` read that: the planner is not handed a collection name, so a plan it grows does not pin the next
    # question to this document's collection). The envelope's ``effective_scope`` is the document's tumbler.
    # ``None`` when the request is not one the rule concerns; a fault in the derivation is an ``applied: false`` verdict.
    from nexus.plans.owner_narrowing import OWNERS_BINDING as _OWNERS_BINDING  # noqa: PLC0415 — deferred; matches this module's convention
    from nexus.plans.single_source import (  # noqa: PLC0415 — deferred; matches this module's convention
        derive_single_source_narrowing as _derive_single_source,
        unavailable_single_source_narrowing as _unavailable_single_source,
    )

    _single_source = _nx_answer_isolated(
        "single_source_narrowing", _unavailable_single_source(_request_coverage, scope), _derive_single_source,
        _request_coverage, _named_sources, scope,
    )
    _step_scope = scope
    _engine_filter = False
    if _single_source is not None and _single_source.applied:
        # Asked only for a run that is confined: the capability probe is a (cached) HTTP read.
        _engine_filter = await _nx_answer_chash_allow_supported()
        _single_source = _single_source.with_confinement("engine_filter" if _engine_filter else "steps_not_run")
        _step_scope = _single_source.step_scope
        _caller_run["_nx_scope"] = _step_scope
        _caller_run[_OWNERS_BINDING] = _single_source.owner
    # RDR-232 Phase 2 (nexus-jypmj.2.3): the answer-kind eligibility filter for this request. Handed to
    # plan_match, which asks it of every branch's candidates; enforcing unless NX_ANSWER_KIND_ELIGIBILITY turns
    # the gate off (nexus-jypmj.2.8; shadow: the filter counts what it would exclude and excludes nothing).
    # The gate also runs in shadow while the structured extraction is switched off (the measured failing regime
    # is the gate on deterministic kinds alone) and, for just that request, when its extraction call failed
    # (timeout, error, answer outside the schema; nexus-x3eoc, Sam 2026-10-31) or was skipped for lack of time
    # (skipped_deadline, extraction_skipped): it still judges and reports what the answer-kind rows would exclude
    # and excludes none of them, but the one-source rule (nexus-4xmpv) keeps excluding (`enforced_reasons`). A
    # library that still holds undeclared builtins degrades it just before plan_match (below). The reason that
    # applies first wins: disabled_by_setting, extraction_disabled, extraction_failed, extraction_skipped,
    # library_not_reseeded.
    # Reported in the envelope as `plan_eligibility`, always present.
    _gate_on = _eligibility.eligibility_enforced(_os.environ)
    _extract_on = _extraction_enabled(_os.environ)
    _extract_failed = _extract_on and _request_coverage.extraction.outcome in _EXTRACTION_FAILED_OUTCOMES
    # skipped_deadline: the call was needed and left out for lack of budget, so the request is on its first-pass kind
    # exactly as after a failed call (Sam 2026-10-31); it is not a failure for the health counter (FAILED_OUTCOMES).
    _extract_skipped = _extract_on and _request_coverage.extraction.outcome == _EXTRACTION_SKIPPED_OUTCOME
    _plan_eligibility = _eligibility.EligibilityFilter(
        _request_coverage.answer_kind, _request_coverage.kind_decision,
        enforce=_gate_on and _extract_on and not _extract_failed and not _extract_skipped,
        shadow_reason=(
            "disabled_by_setting" if not _gate_on else "extraction_disabled" if not _extract_on
            else "extraction_failed" if _extract_failed else "extraction_skipped" if _extract_skipped else None
        ),
        # nexus-4xmpv: a synthesis or unknown request that names exactly one source does not admit citation-traversal;
        # the count is RequestCoverage.names_one_source, the one place that decides it.
        named_source_count=1 if _request_coverage.names_one_source else 0,
        # nexus-0vh80: a saved plan serves only the project that saved it. The request's project is the session's,
        # the name a grown plan is filed under below (the server runs in the session's project directory).
        project=_nx_answer_session_project(),
        project_aliases=_nx_answer_session_project_aliases(),
    )
    # nexus-jypmj.16: a failed extraction leaves THIS request on its first-pass kind and runs its gate in shadow
    # (nexus-x3eoc); a run of failures in one process is that regime every time, so it warns once per process,
    # while the gate would otherwise enforce (its setting is on and the extraction is not switched off).
    _nx_answer_isolated(
        "extraction_health", False, _note_extraction_outcome, _request_coverage.extraction.outcome,
        gate_enforcing=_gate_on and _extract_on,
    )
    # Set by the single_query fast path, which has no primary evidence stream: the
    # named-source notice then says so instead of implying the document was read.
    _single_query_fast_path = False
    # nexus-jypmj.1.6: the named sources' primary evidence and the stream the runner merges. Set
    # just before plan_run, never on the single_query fast path (it has no operator step).
    _primary_evidence: "PrimaryEvidence | None" = None
    _reserved_stream: "ReservedStream | None" = None
    # nexus-jypmj.1.7: the T2 lifecycle records of a resolved RDR source, read just before plan_run.
    _lifecycle: "LifecycleStream | None" = None
    # nexus-jypmj.1.8: what the first evidence-consuming operator was handed (the runner's hydration
    # reports it), and the inputs of the run's evidence diagnostics, built once at the first envelope.
    from nexus.plans.evidence_diagnostics import ReducerInputRecorder, reducer_input_scope  # noqa: PLC0415 — deferred; matches this module's convention

    _reducer_recorder = ReducerInputRecorder()
    _diag_inputs: "dict[str, Any]" = {}
    _diag_cache: "list[dict[str, Any] | None]" = []

    def _set_evidence_inputs(plan_result: Any, plan_json: Any, plan_id: int, *, reducer_expected: bool = True) -> None:
        # Defensive isinstance, same landmine as _set_scope_diagnostics: a MagicMock result's
        # unconfigured attribute is a truthy non-list.
        steps = getattr(plan_result, "steps", None)
        resolved = getattr(plan_result, "resolved_step_args", None)
        _diag_inputs.clear()
        _diag_inputs.update(
            steps=list(steps) if isinstance(steps, list) else [], plan_json=plan_json, plan_id=plan_id,
            resolved_args=list(resolved) if isinstance(resolved, list) else [],
            reducer_expected=reducer_expected,
        )
        _diag_cache.clear()

    def _evidence_diagnostics_now() -> "dict[str, Any] | None":
        # Built once, at the first envelope the call returns after a run, and logged once.
        if not _diag_inputs:
            return None
        if _diag_cache:
            return _diag_cache[0]
        from nexus.plans.evidence import ScopeConstraint  # noqa: PLC0415 — deferred; matches this module's convention
        from nexus.plans.evidence_diagnostics import (  # noqa: PLC0415 — deferred; matches this module's convention
            build_evidence_diagnostics,
            log_evidence_diagnostics,
            plan_tools,
        )

        try:
            diag = build_evidence_diagnostics(
                steps=_diag_inputs["steps"], tools=plan_tools(_diag_inputs["plan_json"]),
                scope=ScopeConstraint.parse(_step_scope), scope_diagnostics=_scope_diagnostics,
                resolved_args=_diag_inputs["resolved_args"], recorder=_reducer_recorder,
                reserved=_reserved_stream, primary=_primary_evidence, lifecycle=_lifecycle,
                named_sources=_named_sources, reducer_expected=_diag_inputs["reducer_expected"],
                dropped_scope=_scope_normalized["given"] if _scope_normalized else "",
                owner_resolution=_evidence_request.owner.to_wire(),
                request_coverage=_request_coverage.diagnostics_summary(),
            )
            log_evidence_diagnostics(diag, plan_id=_diag_inputs["plan_id"])
        except Exception as exc:  # noqa: BLE001 — diagnostics never fail an answer
            _log.warning("nx_answer_evidence_diagnostics_failed", error=str(exc))
            diag = None
        _diag_cache[:] = [diag]
        return diag

    # RDR-232 Phase 3 (nexus-jypmj.3.5): the run summary every telemetry write of this call carries. It reads
    # the call's live state when a record is written (the request coverage can be re-derived, the
    # diagnostics are built once a run has finished); a structured call asks for the readback.
    from nexus.plans.run_summary import RunSummaryInputs, RunSummaryRecorder  # noqa: PLC0415 — deferred; matches this module's convention

    def _run_summary_inputs() -> "RunSummaryInputs":
        return RunSummaryInputs(
            request=_request_coverage, eligibility=_plan_eligibility.to_wire(),
            diagnostics=_evidence_diagnostics_now(), scope_diagnostics=list(_scope_diagnostics),
        )

    _run_summary = RunSummaryRecorder(trace=trace, readback=structured, inputs=_run_summary_inputs)

    def _coverage_switch_on() -> bool:
        # The envelope's `coverage` reason for a run no boundary assessed: read now, from the same switch that decided the boundary.
        from nexus.plans.switches import coverage_enabled as _enabled  # noqa: PLC0415 — deferred; matches this module's convention

        return _enabled(_os.environ)

    # RDR-086 Phase 3.3: envelope builder. String mode returns the text
    # directly; structured mode wraps it into the documented envelope.
    def _result(text: str, *, plan_id: int = 0, step_count: int = 0,
                chunks: "list | None" = None,
                budget_exhausted_at_step: "int | None" = None,
                step_records: "list | None" = None,
                continuation: "dict | None" = None) -> "str | dict":
        # RDR-196 .p3c (nexus-nyry9.21), extended round 2 / round 3:
        # single emitter for every budget WARNING, both shapes. Reads
        # the closure list `_budget_warning_entries` (declared near the
        # top of this function, appended to by `_emit_budget_warning`,
        # never overwritten) so EVERY exit path this call can take
        # after ANY warning is emitted — success, a later error, the
        # exhaustion marker itself — carries all of them, never
        # silently dropped for a structured=False caller. The human
        # text line shape is UNCHANGED from round 2:
        # ``[budget warning (kind): detail]``, one per entry, joined.
        _budget_warning_text = (
            "\n".join(
                f"[budget warning ({e['kind']}): {e['detail']}]"
                for e in _budget_warning_entries
            )
            if _budget_warning_entries else None
        )
        # RDR-196 .p3c round 3 (code review Medium, co-occurrence bug
        # found via the new test): when the exhaustion marker is ALSO
        # present, it must stay the LEADING line — commands/answer_runs.
        # py's `_row_is_failed` keys on
        # ``final_text.startswith(NX_ANSWER_BUDGET_EXHAUSTED_MARKER_
        # PREFIX)``, which an unconditional warning-first prepend would
        # break the moment a warning and an exhaustion co-occur (now a
        # real possibility since a warned run PROCEEDS to execute
        # instead of being refused). Prepend in the normal case
        # (unchanged from round 2); append after the marker when one is
        # present, so the marker's prefix contract always holds.
        # nexus-2xjge: final_text is the last plan step's raw output —
        # unbounded when that step is e.g. operator_generate (an LLM call
        # with no code-level output cap) or a custom-grown plan whose
        # final tool is not one of the ones _cap_text_result already
        # guards. Cap here too, defense in depth. The cap is applied to
        # the RAW text BEFORE warning composition (critique finding,
        # review-2g8y7-2xjge-critique [23267]): capping the composed
        # string could slice an end-appended warning off in the
        # exhausted+warned+oversized co-occurrence, silently dropping it
        # for a structured=False caller — the exact contract round 3
        # exists to keep. The composed result may therefore exceed the
        # cap by the warning text's length; warnings are line-sized and
        # the never-dropped contract outranks the cap's exactness.
        _pre_cap_chars = len(text)
        text = _cap_text_result(text, "nx_answer")
        truncated_chars = (
            _pre_cap_chars - _TEXT_RESULT_CAP_CHARS
            if _pre_cap_chars > _TEXT_RESULT_CAP_CHARS else None
        )
        # nexus-4h0oh follow-up (code-review T2 [24199]): a one-line
        # text-mode notice naming the discarded parallel-branch step
        # positions, read from the SAME closure-scoped accumulator
        # pattern as `_budget_warning_entries` above (see
        # `_dropped_reduce_steps`'s own declaration). Folded into the
        # SAME prepend/append composition as the budget-warning line so
        # the two notices stack correctly and neither displaces the
        # exhaustion marker's required leading position — generalising
        # the existing two-branch logic rather than duplicating it.
        _dropped_reduce_text = (
            "[dropped reduce-step branches (evidence retrieved and "
            "reduced but never referenced by the final step): "
            + ", ".join(str(i) for i in _dropped_reduce_steps) + "]"
            if _dropped_reduce_steps else None
        )
        # RDR-232 (nexus-jypmj.1.3): steps skipped for a scope conflict are
        # disclosed AFTER classify_answer_shape ran (that happens before this
        # closure is called), so the shape is unchanged by the notice.
        from nexus.plans.evidence import (  # noqa: PLC0415 — deferred; matches this module's convention
            scope_conflict_clauses,
            scope_conflict_notice,
            scope_unapplied_clauses,
            scope_unapplied_notice,
        )

        _scope_clauses = scope_conflict_clauses(_scope_diagnostics)
        _scope_notice = (
            None if all(c in text for c in _scope_clauses)
            else scope_conflict_notice(_scope_diagnostics)
        )
        # nexus-jypmj.1.16: steps a catalog-subtree scope could not filter ran unscoped; the caller sees
        # that in the text, not only in the structured envelope.
        _unapplied_notice = (
            None if all(c in text for c in scope_unapplied_clauses(_scope_diagnostics))
            else scope_unapplied_notice(_scope_diagnostics)
        )
        _scope_normalized_text = (
            f"[scope: {_scope_normalized['given']!r} is a comma-list; scope takes one corpus prefix or catalog "
            "subtree, so this run was NOT scoped (broad search). Pass one scope token to filter.]"
            if _scope_normalized else None
        )
        # nexus-jypmj.2.4: an ambiguous source with no active project to break the tie says why none applied.
        _active = _evidence_request.active_project
        _active_notice = (
            f"[evidence request: no active project was applied to the ambiguous source: {_active['reason']}]"
            if _active and not _active.get("applied") and _evidence_request.owner.status == "none"
            and _named_sources is not None and any(s.status == "candidates" for s in _named_sources.sources)
            else None
        )
        _extra_lines = [
            line for line in (
                _budget_warning_text, _dropped_reduce_text, _scope_normalized_text, _scope_notice,
                _unapplied_notice,
                *_evidence_request.disclosures(),
                *(_primary_evidence.disclosures() if _primary_evidence else ()),
                *(_reserved_stream.disclosures() if _reserved_stream else ()),
                *(_lifecycle.disclosures() if _lifecycle else ()),
                *(
                    _named_sources.disclosures(
                        owner_failure_disclosed=_evidence_request.owner.status in ("conflict", "unresolved"),
                        primary_stream=not _single_query_fast_path,
                    ) if _named_sources else ()
                ),
                _active_notice,
                _single_source.disclosure() if _single_source is not None else None,
            )
            if line
        ]
        _extra_text = "\n".join(_extra_lines) if _extra_lines else None
        if not _extra_text:
            _text = text
        elif text.startswith(
            (NX_ANSWER_BUDGET_EXHAUSTED_MARKER_PREFIX, _non_answer_prefix(), _insufficient_evidence_prefix(), _exact_key_join_prefix())
        ):
            # The tool contract: a degraded text answer STARTS with its
            # marker. The markers (budget exhausted, non-answer, and the
            # partial answer's insufficient-evidence notice, RDR-232
            # nexus-jypmj.3.3, and the exact-key-join notice, RDR-147,
            # which opens a partial answer ahead of that one) keep the leading position and the extra
            # notices (budget warnings, dropped reduce steps, evidence-
            # request disclosures) follow.
            _text = f"{text}\n{_extra_text}"
        else:
            _text = f"{_extra_text}\n{text}"
        # nexus-jypmj.1.8 (code review F1): the diagnostics are built and logged in BOTH modes, before the
        # text return, so the default (text) call emits the nx_answer_evidence_diagnostics event too. Only the
        # structured envelope carries the object.
        _diagnostics = _evidence_diagnostics_now()
        if not structured:
            return _text
        # RDR-196 .p1e (nexus-nyry9.11): per-step breakdown in the
        # structured envelope, same field names as the wire (reuses
        # _step_record_to_wire — the exact dict TelemetryHandler's
        # nx_answer_steps route expects, so a caller sees one shape
        # whether it reads the envelope or `nx answer-runs --json`).
        # ``[]`` when no step executed (an error/miss path before plan_run ever ran, or a fast-path scope
        # conflict); the single-step fast path records its one query as a ``sql`` step (nexus-7fku2.2.3).
        # ``cost_usd`` comes from _run_cost_usd, the function
        # _nx_answer_record_run uses too: every step's non-None cost plus
        # the run's out-of-step dispatch cost (inline planner on a plan miss,
        # request extraction), or None when neither is known — never a fabricated 0.0.
        _steps = step_records or []
        cost_usd = _run_cost_usd(_steps, _out_of_step_cost_usd(_out_of_step_usage_sink))
        _capped_chunks, _chunks_truncated = cap_chunks(chunks)
        return {
            "final_text": _text,
            "chunks": _capped_chunks,
            # GH #1667: distinct ids the 50-entry cap dropped; always present (0 when none).
            "chunks_truncated": _chunks_truncated,
            "plan_id": plan_id,
            "step_count": step_count,
            # nexus-h33x8.6 a4 / RDR-196 marker convention: always present
            # (None on every non-budget-exhausted path) so callers can
            # rely on the key rather than checking membership.
            "budget_exhausted_at_step": budget_exhausted_at_step,
            "steps": [_step_record_to_wire(s) for s in _steps],
            "cost_usd": cost_usd,
            # nexus-2xjge: always present (None when final_text was not
            # capped), same "always present" convention as
            # budget_exhausted_at_step above — a caller relies on the key,
            # never membership-checks it.
            "truncated_chars": truncated_chars,
            # RDR-196 .p3c round 3 (critic Significant, T2 p3c-critique
            # round 3) / round 4 (a THIRD shape carrying the same
            # information — the joined-prose `budget_estimate_warning`
            # field this diff shipped in round 3 — was itself the exact
            # defect class this bead's marker-convergence rule exists to
            # prevent, caught before it ever landed; deleted, not kept
            # for "back-compat" that never existed since the field never
            # shipped). MACHINE-READABLE: over-cap fires chronically on
            # any tight-budget call and is fundamentally different from
            # the rare no-estimate / unknown-cost cost-tracking-quality
            # anomalies; a caller (`.22`, `nx answer-runs`) needs to tell
            # them apart by `kind` without parsing prose. Derived from
            # `_budget_warning_entries` (the SAME accumulator the leading
            # text line above is also built from — exactly two shapes,
            # never three). Always present, ``[]`` (not None) when
            # empty, same "always present" convention as
            # `budget_exhausted_at_step` above and the same empty-list
            # convention as `chunks`.
            "budget_warnings": list(_budget_warning_entries),
            # nexus-4h0oh follow-up (code-review T2 [24199]): 1-indexed
            # plan-step positions of executed operator ("reduce") steps
            # whose output the terminal step never referenced — see
            # `_dropped_reduce_steps`'s own declaration and
            # `PlanResult.dropped_reduce_steps`'s docstring in
            # plans/runner.py for the full contract. Always present,
            # ``[]`` (not None) when empty, same convention as
            # `budget_warnings`/`chunks` above.
            "dropped_reduce_steps": list(_dropped_reduce_steps),
            # RDR-196 Phase 3 Step 1 (nexus-nyry9.20): the Step 1 plan-
            # choice decision, when it ran (None on force_dynamic, a
            # plan-miss, or any error path before Step 1's hit branch —
            # a closure read of `_plan_choice_info`, always defined, see
            # its declaration near the top of this function). Shape when
            # present: {candidates, candidate_count, chosen_plan_id,
            # predicted_cost_usd, basis} — the SAME per-candidate dicts
            # the nx_answer_plan_choice structlog event carries, so a
            # caller reading the envelope and one tailing the log see one
            # shape.
            "plan_choice": _plan_choice_info,
            # RDR-200 Phase 1b/1c (nexus-4e75w.4/.5): always present, same
            # "a caller relies on the key, never membership-checks it"
            # convention as budget_exhausted_at_step / truncated_chars
            # above. ``None`` on every call that is not a real
            # continuation handoff (including every call for the whole of
            # Phase 1b, and every post-go-live call whose envelope could not
            # be produced: the plan is not re-run) — a real envelope dict ONLY on the handoff
            # path below, and ONLY after the handoff telemetry row has
            # already been written (RDR-200 R2).
            "continuation": continuation,
            # nexus-90gyo: what final_text structurally IS — "answered",
            # or one of the non-answer shapes (hydration_dump,
            # extractions_only, ranking_only, operator_payload, retrieval_only, listing,
            # empty), or, set by _error_result (nexus-f9kxd), error /
            # planner_error / no_evidence. RDR-232 Phase 3 (nexus-jypmj.3.3)
            # adds "insufficient_evidence" (a partial answer: the text opens
            # with the [insufficient-evidence: <n> unresolved] notice, then the
            # prose) and "uncovered" (evidence that covered no facet; a
            # non-answer). A caller must not read final_text as prose unless
            # this is "answered" or "insufficient_evidence". None on the remaining
            # unclassified paths: the single-step fast path, a continuation
            # handoff, and the budget-exhausted marker (which carries its
            # own prefix).
            "answer_shape": _answer_shape,
            # RDR-232 Phase 1 (nexus-jypmj.1.4): how each named source
            # resolved: {sources: [{source, status, tumbler, candidates,
            # detail, ...}], dropped, catalog_calls}. None when no source
            # was named.
            "named_sources": _named_sources.to_wire() if _named_sources else None,
            # nexus-4xmpv: the one-source rule's verdict ({applied, source, collection, owner, caller_scope,
            # effective_scope, reason}); ``None`` when the request is not one it concerns.
            "single_source_narrowing": _single_source.to_wire() if _single_source is not None else None,
            # RDR-232 Phase 1 (nexus-jypmj.1.6): the primary evidence read from the resolved
            # sources (per-document coverage, selected items by position, caps hit) and what the
            # runner did with it (merged step, secondary items cut or deduplicated, reserved
            # items an intermediate operator dropped). None when no source resolved or the run
            # had no reduction to feed (the single_query fast path).
            "primary_evidence": _primary_evidence.to_wire() if _primary_evidence else None,
            "reserved_stream": _reserved_stream.report() if _reserved_stream else None,
            # RDR-232 Phase 1 (nexus-jypmj.1.7, A7): the T2 lifecycle records (metadata and latest
            # gate record) of a resolved RDR source: {sources: [{source, status, project, rdr_number,
            # detail}], records: [{source, project, title, kind, chars, chars_full, kept, truncated}],
            # reads, chars, caps_hit, caps}. None when no source was named or the run took the
            # single_query fast path.
            "lifecycle_stream": _lifecycle.to_wire() if _lifecycle else None,
            # RDR-232 Phase 1 (nexus-jypmj.1.2): the caller's evidence
            # request read from the reserved bindings (source, owner,
            # project) and a subtree scope: {source, source_error, owner:
            # {status, tumbler, contributions, detail}}. Always present,
            # None when no reserved binding was passed.
            "evidence_request": _evidence_request.to_wire(),
            # RDR-232 Phase 2 (nexus-jypmj.2.2): what the request asks for, derived before
            # plan_match: {answer_kind, kind_decision, facets, constraints, named_sources, source_origin,
            # source_hints, explicit_scope, current_code_requested, ambiguities, wants_lifecycle_stream,
            # extraction: {outcome, calls, timeout_s, latency_ms, cost_usd}, derive_ms}. Its answer kind is
            # the request kind the eligibility gate (below) judges plans by; the rest is reported only.
            # Always present.
            "request_coverage": _request_coverage.to_wire(),
            # RDR-232 Phase 2 (nexus-jypmj.2.3): answer-kind eligibility of the plan candidates: {request_kind,
            # kind_decision, enforced, branches: {cosine, category_route, fts: {examined, excluded, reasons}},
            # excluded_total, excluded_plan_ids, returned: {total, eligible}, selected: {plan_id, eligible,
            # kind, provenance, reason}, fallback_reason}. With the gate off (`enforced` false) it reports
            # what the gate would exclude; nothing was. Always present; `selected` is None for an inline plan.
            "plan_eligibility": _plan_eligibility.to_wire(),
            # RDR-232 section 2a (nexus-jypmj.1.3): one entry per corpus-taking
            # retrieval step the caller's scope reached: {step_index, tool,
            # plan_corpus, caller_scope, scope_kind, outcome, resolved_corpus}.
            # outcome "conflict" means the step was skipped; see
            # PlanResult.scope_diagnostics. Always present, [] when the caller
            # gave no scope or the call never reached a retrieval step.
            "scope_diagnostics": [dict(d) for d in _scope_diagnostics],
            # nexus-jypmj.1.8 (code review F6): {given, applied, reason} when the caller's scope was a comma-list
            # and the run went unscoped (nexus-n1908); None otherwise. Always present.
            "scope_normalized": dict(_scope_normalized) if _scope_normalized else None,
            # RDR-232 Phase 1 (nexus-jypmj.1.8): per-stream corpus counts, the reducer input by stream
            # and collection, and the deterministic source and scope checks. Envelope and logs only
            # until Phase 3 persists a run summary. Always present; None when no retrieval ran
            # (an error before the plan, a plan-miss refusal).
            "evidence_diagnostics": _diagnostics,
            # RDR-232 Phase 3 (nexus-jypmj.3.5): what became of the run summary, with the coverage state the
            # call RETURNED and the one PERSISTED apart: {version, persistence (persisted | dropped |
            # unsupported | unverified | not_recorded), detail, returned_coverage_state, persisted_coverage_state,
            # digest}. `persisted` means the row was read back with the same version and digest; HTTP 200
            # proves nothing against an engine that predates the column. Always present.
            "run_summary": _run_summary.to_wire(),
            # RDR-232 Phase 3 (nexus-jypmj.3.6, section 4): the coverage object, always present: the run's
            # CoverageResult wire at the FINAL state the call returned (the one run_summary reports), or an
            # `unassessed` object with its reason (switch_off | no_facets | terminal_reduction_not_reached |
            # boundary_not_run) when no boundary assessed the run. Ids, states and counts only; never evidence
            # or facet text; trace=False also blanks the source labels. Same shape as continuation.coverage.
            "coverage": _run_summary.coverage_wire(
                enabled=_coverage_switch_on(), facets=len(_request_coverage.facets),
            ),
        }

    # nexus-f9kxd: single emitter for every error return. The tool contract
    # says a degraded answer is marked -- ``[non-answer: <shape>]`` in text,
    # a non-"answered" ``answer_shape`` when structured -- and the error
    # paths returned bare text with ``answer_shape=None``, so a caller could
    # not tell a failure from an answer without parsing prose.
    def _error_result(text: str, *, shape: str = "error", **kwargs: Any) -> "str | dict":
        nonlocal _answer_shape
        from nexus.plans.answer_shape import NON_ANSWER_NOTICE_PREFIX  # noqa: PLC0415 — deferred: error paths only
        _answer_shape = shape
        return _result(f"{NON_ANSWER_NOTICE_PREFIX} {shape}] {text}", **kwargs)

    # nexus-h33x8.6 a4 / nexus-nyry9.2 (RDR-196 .r2): single shared
    # emitter for the budget-exhausted marker. Called from TWO sites —
    # Step 4's post-``plan_run`` check (a real ``PlanResult``) and the
    # pre-Step-2 check below (a synthetic stand-in used when Step 1 —
    # the plan-match gate, and on a miss, the inline planner — already
    # spent the whole budget before any plan step ran). Kept as ONE
    # function so there is exactly one place that builds the marker
    # text, per the "one emitter, both shapes" constraint. Returns
    # ``None`` when ``result`` carries no budget-exhausted marker, in
    # which case the caller falls through to its own next step.
    def _budget_exhausted_response(result: Any) -> "str | dict | None":
        # Defensive isinstance check (not a bare truthy/None check): a bare
        # MagicMock's unconfigured ``.budget_exhausted_at_step`` attribute is
        # itself a (truthy, non-None) MagicMock, which would misfire here
        # for any test double that doesn't set the attribute explicitly.
        _budget_step = getattr(result, "budget_exhausted_at_step", None)
        if not isinstance(_budget_step, int):
            return None
        # RDR-196 .p3c (nexus-nyry9.21) D3: which budget axis tripped --
        # "time" (the shipped budget_seconds mechanism) or "cost" (this
        # bead's budget_usd mechanism), reusing this SAME emitter rather
        # than adding a second marker shape. Defaults to "time" for any
        # PlanResult / stand-in that predates this field (every real
        # caller from before .p3c only ever exhausted on time) or a test
        # double that doesn't set it -- never raises on a missing/odd
        # attribute, same defensive posture as `_budget_step` above.
        _budget_kind = getattr(result, "budget_exhausted_kind", None)
        if _budget_kind not in ("time", "cost"):
            _budget_kind = "time"
        # code-review Important (T2 code-review-nexus-h33x8.6-a4-a2-
        # 2026-08-19): use PlanResult.total_planned_steps -- the field
        # a4 added to runner.py specifically so callers don't re-parse
        # match.plan_json -- rather than re-parsing it here. Falls back
        # to a re-parse only for a test double / older PlanResult (or
        # the pre-Step-2 stand-in) that doesn't carry the field
        # (defaults to 0, falsy).
        # nexus-nyry9.2 review (code-review-nexus-nyry9.2-2026-08-20):
        # guard the re-parse fallback the same way
        # ``_nx_answer_classify_plan`` guards its own ``json.loads`` of
        # ``match.plan_json`` (:5724-5727) — a corrupted library-matched
        # plan row reaching this fallback (e.g. via the pre-Step-2
        # stand-in below, whose own guarded parse already defaulted to
        # 0) must still produce the marker, not raise out of the tool.
        try:
            total_planned = (
                getattr(result, "total_planned_steps", 0)
                or len(json.loads(best.plan_json).get("steps") or [])
            )
        except (json.JSONDecodeError, TypeError):
            total_planned = 0
        marker = (
            f"{NX_ANSWER_BUDGET_EXHAUSTED_MARKER_PREFIX} ({_budget_kind}) after step "
            f"{_budget_step} of {total_planned} — partial answer]"
        )
        # Harvest retrieved chunks the same way Step 5's structured path
        # does, so a partial answer still surfaces what was found. The
        # pre-Step-2 stand-in has no steps at all, so this is [].
        partial_chunks: list[dict] = harvest_chunks(result.steps)
        # The terminal step is where plan_run puts the OperatorTimeoutError
        # sentinel (isolated path) or the bundle's terminal slot (bundle
        # path) — both carry partial_text when a3's stream-json capture
        # produced anything. Absent for the pre-Step-2 stand-in (no
        # steps), leaving this "".
        last_step = result.steps[-1] if result.steps else {}
        partial_operator_text = (
            str(last_step.get("partial_text") or "")
            if isinstance(last_step, dict) else ""
        )

        lines = [marker]
        if partial_chunks:
            lines.append(
                f"Retrieved {len(partial_chunks)} chunk"
                f"{'s' if len(partial_chunks) != 1 else ''} before the "
                "budget ran out:"
            )
            for ch in partial_chunks[:10]:
                lines.append(f"  - {ch['id']} in {ch['collection']}")
            if len(partial_chunks) > 10:
                lines.append(f"  ... and {len(partial_chunks) - 10} more")
        else:
            lines.append("No retrieval results were captured before the budget ran out.")
        if partial_operator_text:
            lines.append("")
            lines.append(
                "Partial synthesis (incomplete, reconstructed from the "
                "interrupted operator call):"
            )
            lines.append(partial_operator_text)
        budget_final_text = "\n".join(lines)

        _log.info(
            "nx_answer_budget_partial_result",
            plan_id=best.plan_id,
            budget_exhausted_at_step=_budget_step,
            budget_exhausted_kind=_budget_kind,
            total_planned_steps=total_planned,
            chunk_count=len(partial_chunks),
            has_partial_operator_text=bool(partial_operator_text),
        )
        # nexus-nyry9.10 (RDR-196 .p1d): ``result`` here is EITHER a real
        # ``PlanResult`` (Step 4's post-plan_run check — real
        # ``step_records``) OR the pre-Step-2 ``SimpleNamespace`` stand-in,
        # which carries no ``step_records`` attribute at all. Defensive
        # isinstance check (not a bare ``getattr(..., [])`` — a MagicMock
        # test double's unconfigured ``.step_records`` is itself a
        # (truthy, non-list) MagicMock, same landmine
        # ``_budget_exhausted_response``'s own ``_budget_step`` guard
        # above already documents for this exact function).
        _step_records = getattr(result, "step_records", None)
        if not isinstance(_step_records, list):
            _step_records = []
        try:
            with _t2_ctx() as db:
                # nexus-yg49g doctrine: a budget-exhausted run did not
                # complete — counts as a failure so a chronically-timing-out
                # plan does not accrue a false success rate.
                _nx_answer_record_complete(
                    db, question=question, plan_id=best.plan_id,
                    matched_confidence=best.confidence, step_count=len(result.steps),
                    final_text=budget_final_text[:2000], answer_text=budget_final_text, step_records=_step_records,
                    duration_ms=int((time.monotonic() - start) * 1000), trace=trace,
                    success=False,
                    composite_supported_at_start=composite_supported_at_start,
                    early_bump_fired=early_bump_fired,
                    out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
                    run_summary=_run_summary,
                )
        except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
            pass
        return _result(
            budget_final_text, plan_id=best.plan_id, step_count=len(result.steps),
            chunks=partial_chunks if structured else None,
            budget_exhausted_at_step=_budget_step,
            step_records=_step_records,
        )

    def _emit_budget_warning(kind: str, detail: str) -> None:
        """RDR-196 .p3c round 2 (Sam's decision on the critic's CRITICAL,
        T2 p3c-critique-2026-08-21): single emitter for every budget
        WARNING this call can produce, parameterized by `kind` — the
        same convergence discipline `_budget_exhausted_response` above
        already applies to the exhaustion marker via ITS `kind`. Never
        grow a second, parallel warning mechanism; every new warning
        class calls this with a new `kind` string.

        Known kinds (as of this round): ``"no-estimate"`` (D4's
        original no-history/unpriceable path), ``"over-cap"`` (the
        pre-flight check DEMOTED from a hard refusal — .p3b's
        step-shape estimator has no per-plan discriminating power in
        the live population: a same-day 20-run measurement found all 4
        live plans predicting the IDENTICAL $0.90433 because
        bundle-dominant pricing always resolves to the same
        generate@opus ceiling, median actual/predicted 0.805, worst
        overestimate 11.2x — so a hard refusal at that number is a
        step function, not a per-plan judgement, and would wrongly
        refuse real runs costing a fraction of the estimate),
        ``"unknown-cost"`` (critic Significant 1: the mid-run running
        sum could not accumulate for one or more steps, so the cost
        check may have been blind for part of this run — the mid-run
        stop-line itself is UNCHANGED and still enforces on every
        MEASURED StepRecord cost; only the coverage gap needs
        surfacing, once per run). ``"excluded-collections"``
        (nexus-vply6 fix round 2, coordinator follow-up: the FIRST
        non-budget kind — a retrieval step returned real results but
        also skipped one or more collections due to a dimension-
        mismatch/embedding-profile issue; the detail is the SAME
        "N collection(s) were excluded by service errors..." sentence
        the CLI/MCP-text surfaces already render, read back off each
        executed step's own ``warnings`` output field. Confirms this
        emitter generalizes past "budget" in its literal name to "every
        warning this call can produce", exactly as this docstring's
        "never grow a second, parallel warning mechanism" rule intends).

        Appends rather than overwrites: independent kinds can co-occur
        in one call (e.g. a `"no-estimate"` pre-flight warning and an
        `"unknown-cost"` blind spot found during execution) and must
        not silently replace each other — `_result`'s closure derives
        BOTH the joined human text (unchanged shape from round 2) AND
        the round-3 machine-readable ``budget_warnings`` structured
        field from this SAME accumulator, never two independently
        maintained shapes.

        Stores a ``{"kind": kind, "detail": detail}`` dict (round 3,
        critic Significant: the joined-prose-only shape gave a caller
        no way to tell "over-cap fired again, as it does on every
        tight-budget call" apart from the rare no-estimate/unknown-cost
        cost-tracking-quality anomalies without grepping text) rather
        than a pre-formatted string — the ONE accumulator, not a
        parallel one.
        """
        _budget_warning_entries.append({"kind": kind, "detail": detail})

    # ── Step 1: plan-match gate ──────────────────────────────────────────
    # RDR-092 Phase 2 Option A: effective floor is the caller's override
    # when supplied, otherwise the RDR-079 P5 default (0.40). Bounds-
    # check the override so an agent caller passing a degenerate value
    # fails loudly (code-review S-4) instead of silently admitting
    # every match (negative) or rejecting every cosine match (> 1.0).
    if min_confidence is not None and not (0.0 <= min_confidence <= 1.0):
        return _error_result(
            f"min_confidence must be in [0.0, 1.0], got {min_confidence!r}"
        )
    # RDR-200 Phase 1a (nexus-4e75w.3): bounds-check the same way
    # min_confidence is checked immediately above — a degenerate value
    # fails loudly before any dispatch rather than being silently
    # coerced by a bare truthy check further down.
    if continuation is not None and not isinstance(continuation, bool):
        return _error_result(
            f"continuation must be a bool or None, got {continuation!r}"
        )
    effective_min_confidence = (
        min_confidence if min_confidence is not None
        else _PLAN_MATCH_MIN_CONFIDENCE
    )

    # RDR-196 .p3c (nexus-nyry9.21) D1: BUDGET_ENFORCEMENT_ENABLED gates
    # ALL budget_usd enforcement -- an explicit caller-supplied cap and
    # the derived default alike -- so flipping it back False is a true
    # rollback. Checked here (mirrors the min_confidence bounds check
    # immediately above) so a degenerate cap fails loudly, before any
    # dispatch, exactly like a degenerate min_confidence.
    if _budget_enforcement_enabled:
        if budget_usd is not None and budget_usd <= 0:
            return _error_result(f"budget_usd must be > 0, got {budget_usd!r}")
        effective_budget_usd = budget_usd if budget_usd is not None else _derived_budget_usd

    if force_dynamic:
        # RDR-090 P1.1: skip the plan-match gate entirely. The
        # dynamic-planner path below picks up matches=[].
        _log.info(
            "nx_answer_force_dynamic",
            question=question[:100] if trace else "[redacted]",
        )
        matches: list = []
    else:
        # Category route (T2 design-dimension-routed-category-plans-
        # 2026-08-21). A caller-pinned verb always wins — the five
        # scenario skills pass dimensions={"verb": ...} and must keep
        # selecting their own verb's plans. Otherwise derive one from
        # the question, which is what lets an unscoped nx_answer call
        # reach a builtin at all: builtins have been selected once in
        # four months, and every one of those misses came in through
        # this path with no verb attached.
        #
        # This travels as its OWN argument. Merging it into `dimensions`
        # would make it a hard filter over every candidate including
        # grown plans, whose verbs are only ever research/analyze, so a
        # derived debug/document verb would drop the entire live hit
        # rate.
        _pinned_verb = (dimensions or {}).get("verb")
        _category_verb = _pinned_verb or _infer_verb(question)
        try:
            # nexus-m20mf P2 (critique [24578] fix): get_t1_plan_cache's
            # OWN T1 reach (populate, an occasional T2 list + T1 write +
            # ONNX embed) stays OUTSIDE any T2-eviction-protected closure
            # — a T1-only failure there must never evict a healthy T2
            # singleton. This resolve is its own tiny closure (a bare
            # attribute access, cannot itself raise a connectivity error).
            _plans_store_for_cache = _t2_index_write(
                lambda db: db.plans, op="plan_match_cache_populate",
            )
            cache = get_t1_plan_cache(populate_from=_plans_store_for_cache)
            # nexus-jypmj.2.8: the gate is not enforced against a library that was never reseeded.
            _nx_answer_library_precondition(_plan_eligibility, cache)
            # _plan_match's OWN real T2 traffic (HttpPlanLibrary.get_plan
            # per candidate, increment_match_metrics on every match) must
            # run INSIDE the closure — the critique's finding was that a
            # bare `lambda db: db.plans` closure released the singleton's
            # refcount and _service_t2_write_locked's connectivity-error
            # classifier BEFORE this real HTTP work even started, so
            # neither a genuine failure here nor a concurrent sibling's
            # eviction were ever correctly attributed to this call.
            # NOT a residual: PlanSessionCache (the `cache` argument) is
            # ALSO HTTP-backed (a T1 ChromaDB collection), but its
            # `query()`/`remove()` (session_cache.py) each wrap their own
            # call in a broad `except Exception: ...` that swallows
            # EVERY failure (including a genuine connectivity error) and
            # returns a safe default (`[]` / `False`) — nothing from
            # those calls can ever propagate into this closure, so they
            # cannot trigger eviction here regardless of T1's health.
            # (code review [24602] correction: an earlier version of
            # this comment claimed the opposite -- see T2
            # nexus/dev-nexus-m20mf-p1-p2-critique-fold-round2 for the
            # correction record.)
            matches = _t2_index_write(
                lambda db: _plan_match(
                    question,
                    library=db.plans,
                    cache=cache,
                    dimensions=dimensions,
                    scope_preference=scope,
                    context={"user_context": context} if context else None,
                    min_confidence=effective_min_confidence,
                    n=5,
                    # nexus-0yrjr: declare what this call can actually
                    # bind so the matcher never offers a plan that cannot
                    # run. nx_answer supplies ``intent`` always and
                    # ``_nx_scope`` when the caller passed a scope; every
                    # free-text binding is aliased from the question, so
                    # only typed bindings can make a plan unrunnable.
                    available_bindings=_caller_available,
                    category_verb=_category_verb,
                    eligibility=_plan_eligibility,
                ),
                op="plan_match",
            )
        except Exception as exc:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
            return _error_result(f"Error during plan match: {exc}")

    _plan_hit = bool(matches) and _nx_answer_match_is_hit(
        matches[0].confidence, threshold=effective_min_confidence,
    )
    # RDR-232 Phase 2 (nexus-jypmj.2.3): why this call plans inline, if it does (reported in the envelope).
    _plan_eligibility.set_fallback(_nx_answer_isolated(
        "fallback_reason", None, _eligibility.fallback_reason,
        force_dynamic=bool(force_dynamic), matches=matches, hit=_plan_hit, filt=_plan_eligibility,
    ))
    if not _plan_hit:
        # Plan miss — inline LLM planner via claude_dispatch.
        _log.info(
            "nx_answer_plan_miss",
            question=question[:100] if trace else "[redacted]",
        )
        try:
            # RDR-196 .p3c (nexus-nyry9.21) D5: capture the planner's own
            # claude_dispatch cost via the ambient sink so it can be
            # seeded into the running USD spend below (.r2's gap on the
            # cost axis — the planner phase already charges against
            # budget_seconds via the deadline check further down).
            # Wrapped unconditionally (cheap contextvar set/reset); only
            # CONSUMED when budget enforcement is active.
            from nexus.operators.dispatch import (  # noqa: PLC0415 — deferred; matches this function's convention
                ambient_usage_sink as _ambient_usage_sink,
            )
            with _ambient_usage_sink(_out_of_step_usage_sink):
                best = await _nx_answer_plan_miss(
                    question, scope=scope, max_steps=max_steps,
                    few_shot_matches=matches, coverage=_request_coverage,
                    enforce_eligibility=_plan_eligibility.enforce,
                )
        except Exception as exc:  # noqa: BLE001 — boundary catch; failure surfaced via log.warning, must not crash caller
            elapsed_ms = int((time.monotonic() - start) * 1000)
            _log.warning("nx_answer_planner_failed", error=str(exc))
            try:
                with _t2_ctx() as db:
                    # RDR-203 D6: a structural no-op here (plan_id=None), but
                    # called anyway so the census test's preceded-by clause
                    # has no exception to carve out for this survivor.
                    _nx_answer_ensure_run_started(db, None, early_bump_fired)
                    _nx_answer_record_run(
                        db.telemetry, question=question, plan_id=None,
                        matched_confidence=matches[0].confidence if matches else None,
                        step_count=0, final_text=f"Planner error: {exc}",
                        step_records=[], duration_ms=elapsed_ms, trace=trace,
                        out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
                        run_summary=_run_summary, summary_outcome="planner_failure",
                    )
            except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
                pass
            # Search review I-5: propagate the planner's detail — e.g.
            # "planner returned only non-dispatchable tools: Bash, grep"
            # — so the user isn't left guessing why the inline path failed.
            reason = str(exc) or "unknown error"
            return _error_result(
                f"No matching plan found and inline planner failed: {reason}. "
                "Try rephrasing, or use search/query directly.",
                shape="planner_error",
            )
    else:
        best = matches[0]
        # RDR-196 Phase 3 Step 1 (nexus-nyry9.20; Sam's 2026-08-21 OPTION
        # (a) decision, superseding the RDR's original recorded-median
        # design after nexus-nyry9.3's .r3 census found zero plans with a
        # rankable recorded-history population): among above-floor
        # candidates within PLAN_CHOICE_CONFIDENCE_BAND of the best raw
        # confidence, prefer the cheapest PREDICTED cost (from step
        # shape, priced against Phase 1 telemetry with a static
        # fallback) instead of unconditionally taking matches[0].
        # RDR-100 fence: `matches` and every Match.confidence value are
        # untouched inputs from the plan-match gate above — this only
        # picks which already-computed candidate the runner executes.
        # Degrades to the pre-existing top-confidence choice (best stays
        # matches[0]) on any failure — cost ranking must never be able to
        # crash or block an otherwise-successful nx_answer call.
        #
        # UNCONDITIONAL (code-review round 1 dormancy item, T2
        # nyry9.20-code-review-2026-08-21): previously gated on
        # `len(matches) > 1`, which — per nexus-nyry9.3's .r3/.r1 census
        # — is almost never true on today's library (matches is usually
        # length 1), making the feature's activity rate unmeasurable.
        # choose_within_band handles a single-candidate list trivially
        # (one cheap estimate_plan_cost call, returns it unchanged), so
        # there is no meaningful cost to always computing + logging this.
        try:
            # nexus-m20mf P2 (critique [24578] fix): the real T2 traffic
            # (build_operator_price_table's query_nx_answer_runs GET, fired
            # whenever the process-local TTL cache is stale) now runs
            # INSIDE the closure -- the prior `lambda db: db.telemetry`
            # shape released the singleton's refcount before that GET ever
            # started, so neither a genuine failure here nor a concurrent
            # sibling's eviction were attributed to this call. Residual,
            # documented rather than silently accepted: get_cached_price_
            # table -> build_operator_price_table has its OWN internal
            # `except Exception: return OperatorPriceTable({})` (an
            # intentional degrade-to-empty-table contract, not a bug), so
            # a connectivity error is swallowed there before
            # _service_t2_write_locked's classifier can ever see it --
            # this closure is now structurally correct but eviction still
            # will not trigger from a failure at this specific site. No
            # narrower fix available without changing that function's
            # documented never-raises contract, which other callers rely on.
            _price_table = _t2_index_write(
                lambda db: get_cached_price_table(db.telemetry), op="price_table",
            )
            _chosen, _decision_log = choose_within_band(
                matches, _price_table, band=PLAN_CHOICE_CONFIDENCE_BAND,
            )
            _chosen_row = next(
                (r for r in _decision_log if r["plan_id"] == _chosen.plan_id), None,
            )
            _plan_choice_info = {
                "candidates": _decision_log,
                "candidate_count": len(matches),
                "chosen_plan_id": _chosen.plan_id,
                "predicted_cost_usd": _chosen_row["predicted_cost_usd"] if _chosen_row else None,
                "basis": _chosen_row["basis"] if _chosen_row else None,
            }
            _log.info(
                "nx_answer_plan_choice",
                candidate_count=len(matches),
                candidates=_decision_log,
                chosen_plan_id=_chosen.plan_id,
                top_confidence_plan_id=matches[0].plan_id,
                band=PLAN_CHOICE_CONFIDENCE_BAND,
            )
            best = _chosen
        except Exception:  # noqa: BLE001 — boundary catch; degrade to top-confidence match, must not crash caller
            _log.warning("nx_answer_plan_cost_ranking_failed", exc_info=True)

    # RDR-232 Phase 2 (nexus-jypmj.2.3): what was returned and which plan was selected, with its verdict.
    _plan_eligibility.record_returned(matches, best)
    if best.plan_id == 0:
        conf_str = "ad-hoc"
    elif best.confidence is None:
        conf_str = "fts5"
    else:
        conf_str = f"{best.confidence:.3f}"

    # nexus-use1: plan execution telemetry. Bump ``use_count`` + stamp
    # ``last_used`` before any execution path (single-step fast path OR
    # _plan_run). Skip plan_id=0 (synthetic inline-planner Match — no
    # library row to update). Downstream paths bump success/failure via
    # ``_nx_answer_record_outcome`` after their try/except completes.
    #
    # RDR-203 D5 (amended, plan-audit round 2 BLOCKS-PLANNING finding): the
    # capability question is asked ONCE per call, HERE, and the answer is
    # carried in the two entry-initialised booleans above -- read by every
    # terminating arm, NEVER re-read from the shared cached flag (that is
    # what makes a sibling call's mid-call downgrade unable to change this
    # call's arithmetic). The probe read and BOTH assignments sit OUTSIDE
    # the ``if best.plan_id:`` guard below, so they run on every call
    # INCLUDING a plan miss (``best.plan_id == 0``): a probe placed inside
    # the guard would leave ``composite_supported_at_start`` at its entry
    # default of False for every plan-miss call regardless of what the
    # engine supports, contradicting D1's null-or-zero-plan_id contract
    # and P2's ``zeroPlanIdWritesRunRowAndNoCounters``
    # (see `test_plan_miss_against_supporting_engine_takes_composite`).
    # Only the early ``increment_run_started`` bump stays inside the guard
    # -- there is no library row to bump on a plan miss.
    try:
        composite_supported_at_start = bool(
            _t2_index_write(
                lambda db: db.telemetry._supports_nx_answer_run_complete(),
                op="capability_probe",
            )
        )
    except Exception:  # noqa: BLE001 — capability probe must never crash the call; degrade to the pre-composite three-write path
        composite_supported_at_start = False
    # ``early_bump_fired`` is true exactly when the early site below is
    # about to issue ``increment_run_started``: a usable plan id AND an
    # engine that does not support the composite. A plan-miss call leaves
    # it False even against a non-supporting engine -- there is no
    # library row to count against, so nothing downstream should bump one
    # either.
    early_bump_fired = bool(best.plan_id) and not composite_supported_at_start
    if best.plan_id and not composite_supported_at_start:
        try:
            # nexus-m20mf P2: routed through the shared T2 singleton — a
            # single db.* method call, so it is safe whole in the closure.
            _t2_index_write(
                lambda db: db.plans.increment_run_started(best.plan_id),
                op="run_start",
            )
        except Exception:  # noqa: BLE001 — boundary catch; failure surfaced via log.warning, must not crash caller
            _log.warning(
                "nx_answer_plan_use_increment_failed",
                plan_id=best.plan_id, exc_info=True,
            )

    # nexus-nyry9.2 (RDR-196 .r2): classified once here and reused by
    # Step 2 below (previously computed twice) so the pre-Step-2 budget
    # check and the single-step guard agree on the same classification.
    plan_class = _nx_answer_classify_plan(best)
    if plan_class == "single_query" and _single_source is not None and _single_source.applied:
        # nexus-jypmj: the single_query fast path has no primary evidence stream and calls ``query`` outside the runner,
        # so it would read every project's documents. A run confined to one document goes through ``plan_run``, which
        # confines the plan's query step to the document (or does not run it) and reserves the primary read.
        _log.info("nx_answer_single_query_not_taken_document_confined", plan_id=best.plan_id)
        plan_class = "needs_operators"

    # ── Pre-Step-2 budget check (nexus-nyry9.2, RDR-196 .r2) ──────────────
    # Step 1 above — the plan-match gate, and on a miss, the inline LLM
    # planner's own claude -p round trip — is dispatched entirely BEFORE
    # this point. Before this fix that phase ran wholly outside
    # ``budget_seconds``: ``deadline`` was computed at call entry but
    # the first place it was ever consulted was inside ``plan_run``
    # (Step 4) — so a slow planner could burn the caller's whole budget
    # and nx_answer would still go on to execute the (now-late) plan.
    # Checked ONCE here, covering both the single-step fast path
    # (Step 2) and plan execution (Step 4), neither of which had a
    # deadline check of its own before this fix.
    #
    # nexus-nyry9.5 (RDR-196 .r5 review-fix): a deadline exemption for
    # a third classify_plan bucket used to apply here — DELETED along
    # with that bucket (see ``_nx_answer_classify_plan``) since it was
    # never demonstrated to route a real matched plan. Every
    # non-single_query plan is now budget-bound at this check like any
    # other.
    if deadline is not None and time.monotonic() >= deadline:
        # code-review Important (T2 nyry9.2-code-review-2026-08-20):
        # guard this the same way ``_nx_answer_classify_plan`` guards
        # its own parse of ``match.plan_json`` (:5724-5727) — a
        # corrupted library-matched plan row combined with an already-
        # exhausted budget must still flow to the marker, not raise
        # out of the MCP tool. Defaults to 0 (unknown step count) on a
        # malformed row; ``_budget_exhausted_response``'s own fallback
        # re-parse is guarded the same way for the same reason.
        try:
            total_planned = len(json.loads(best.plan_json).get("steps") or [])
        except (json.JSONDecodeError, TypeError):
            total_planned = 0
        _pre_plan_stub = SimpleNamespace(
            budget_exhausted_at_step=_NX_ANSWER_BUDGET_EXHAUSTED_PRE_PLAN,
            budget_exhausted_kind="time",
            steps=[],
            total_planned_steps=total_planned,
        )
        _budget_response = _budget_exhausted_response(_pre_plan_stub)
        if _budget_response is not None:
            return _budget_response

    # ── Pre-Step-2 USD budget check (nexus-nyry9.21, RDR-196 .p3c) ────────
    # D5: the planner's own dispatch cost (captured above via the ambient
    # sink around Step 1's miss path; empty/0.0 on a plan-match HIT,
    # which never dispatches a planner) is seeded into the running spend
    # BEFORE the remaining budget is computed — closes the same .r2-class
    # gap on the cost axis that the time check above already closed on
    # the wall-clock axis.
    if effective_budget_usd is not None:
        _planner_spent_usd = sum(
            u.cost_usd for u in _out_of_step_usage_sink if getattr(u, "cost_usd", None) is not None
        )
        _budget_remaining_usd = effective_budget_usd - _planner_spent_usd
        if _budget_remaining_usd <= 0:
            # D5: reuse the EXISTING pre-plan sentinel path rather than
            # inventing a new one — same stand-in shape as the time
            # check above, kind="cost" is the only difference.
            try:
                total_planned = len(json.loads(best.plan_json).get("steps") or [])
            except (json.JSONDecodeError, TypeError):
                total_planned = 0
            _pre_plan_stub = SimpleNamespace(
                budget_exhausted_at_step=_NX_ANSWER_BUDGET_EXHAUSTED_PRE_PLAN,
                budget_exhausted_kind="cost",
                steps=[],
                total_planned_steps=total_planned,
            )
            _budget_response = _budget_exhausted_response(_pre_plan_stub)
            if _budget_response is not None:
                return _budget_response
        else:
            # D4: pre-flight PRICE CHECK on the chosen/grown plan. Reuse
            # the PlanCostEstimate the .p3b plan-choice path already
            # computed for `best` on a plan-match HIT
            # (`_plan_choice_info["predicted_cost_usd"]`/`["basis"]` —
            # `best` IS `_chosen`, so these values are exactly what a
            # fresh `estimate_plan_cost(best.plan_json, ...)` call would
            # produce); price the grown plan fresh, with the same price
            # table, on a plan-miss / force_dynamic run, where no such
            # candidate estimate exists.
            if _plan_choice_info is not None:
                _plan_estimate_usd = _plan_choice_info.get("predicted_cost_usd")
                _plan_estimate_basis = _plan_choice_info.get("basis") or ""
            else:
                try:
                    with _t2_ctx() as _cost_db2:
                        _price_table2 = get_cached_price_table(_cost_db2.telemetry)
                    _estimate = estimate_plan_cost(best.plan_json, _price_table2)
                except Exception:  # noqa: BLE001 — boundary catch; degrade to "no estimate", must not crash caller
                    _estimate = PlanCostEstimate(usd=None, ms=None, basis="pricing-unavailable")
                _plan_estimate_usd = _estimate.usd
                _plan_estimate_basis = _estimate.basis
            # RDR-196 .p3c round 2 (Sam's decision on the critic's
            # CRITICAL, T2 p3c-critique-2026-08-21): DEMOTED from a hard
            # refusal to a WARNING. The bundle-dominant step-shape
            # estimator has NO per-plan discriminating power in the live
            # population — a same-day 20-run measurement found all 4
            # live plans predicting the IDENTICAL $0.90433 (bundle
            # pricing always resolves to the generate@opus ceiling),
            # median actual/predicted ratio 0.805 (systematic
            # over-estimate), worst overestimate 11.2x, only 3/20
            # under-predicted. A hard refusal at that number is a STEP
            # FUNCTION at $0.90433, not a per-plan judgement: under the
            # derived default cap (1.0530) it never fires; under any
            # caller-supplied budget_usd near real median spend
            # (~$0.70-0.80) it refused every real run deterministically
            # and wrongly, including runs that would truly land under
            # the cap. The mid-run stop-line below is UNCHANGED and
            # remains the real enforcement mechanism — it sums MEASURED
            # StepRecord costs rather than a step-shape guess, which is
            # exactly why it survives review while this predicted-cost
            # half does not. Re-enabling a hard refusal here is gated on
            # the estimator gaining real per-plan discrimination.
            if _plan_estimate_usd is not None and _plan_estimate_usd > _budget_remaining_usd:
                # code-review Medium 1 (T2 p3c-code-review-2026-08-21):
                # name BOTH the actual comparison operand (remaining,
                # which is what "exceeds" is checked against) and the
                # full original cap, plus the already-spent amount when
                # nonzero — the prior text labelled the full cap as
                # "the budget cap" while comparing against the smaller
                # remaining, so the headline clause could read as
                # numerically false whenever D5's planner spend was
                # nonzero (e.g. remaining $0.45 < estimate $0.50 <
                # full cap $1.0530 — "$0.50 exceeds $1.0530" is false
                # as literally stated).
                _emit_budget_warning(
                    "over-cap",
                    f"estimated plan cost ${_plan_estimate_usd:.4f} exceeds the "
                    f"remaining budget ${_budget_remaining_usd:.4f} "
                    f"(full cap ${effective_budget_usd:.4f}"
                    + (
                        f", ${_planner_spent_usd:.4f} already spent before plan execution)"
                        if _planner_spent_usd > 0 else ")"
                    )
                    + f". basis: {_plan_estimate_basis}. Running anyway — the "
                    "step-shape estimate has no per-plan discriminating power "
                    "in the live population; the mid-run cost check (measured, "
                    "not predicted) is the real enforcement.",
                )
            if _plan_estimate_usd is None:
                # D4: no-history / unpriceable plan — WARN, never refuse.
                _emit_budget_warning(
                    "no-estimate",
                    f"({_plan_estimate_basis}) — running without a pre-flight "
                    "cost check",
                )

    # ── Step 2: single-step guard ────────────────────────────────────────
    if plan_class == "single_query":
        _log.info("nx_answer_single_step_guard", plan_id=best.plan_id, confidence=conf_str)
        _fast_query_t0 = time.monotonic()  # reset just before the query: the step's own elapsed time
        try:
            from nexus.db.limits import MAX_QUERY_RESULTS  # noqa: PLC0415 — deferred; matches this module's convention
            from nexus.plans.runner import (  # noqa: PLC0415 — deferred; matches this module's convention
                PlanRunStepRefError,
                PlanRunUnresolvedVarError,
                resolve_step_bindings,
            )

            plan = json.loads(best.plan_json)
            raw_args = plan["steps"][0].get("args", {})
            # nexus-nyry9.5 (RDR-196 .r5): raw_args holds UNRESOLVED
            # ``$var`` placeholders for any template-authored plan --
            # every builtin plan, including the two single-query seeds
            # (conexus/plans/builtin/document-discovery.yml,
            # corpus-coverage-check.yml), declares
            # ``args: {question: $question, corpus: $corpus, limit:
            # $limit}``. The pre-fix code read this dict with plain
            # ``.get("question", question)`` -- since the KEY "question"
            # IS present, the fallback never fired, so the fast path
            # silently queried for the literal string "$question"
            # against corpus "$corpus" instead of the caller's real
            # text.
            #
            # nexus-nyry9.5 review-fix (code-review SIGNIFICANT, T2
            # review-nexus-nyry9.5): a required binding this plan
            # declares as TYPED (e.g. ``content_type``, ``author`` --
            # see ``TYPED_FILTER_BINDINGS``) that the caller did not
            # supply is refused rather than guessed -- explicit handling
            # here mirrors Step 4's dedicated
            # ``except PlanBindingUnsatisfiableError`` below (step_count=0,
            # logged) instead of falling through to the generic
            # ``except Exception`` further down (which used to record
            # step_count=1 and no telemetry event for this case, wrongly
            # implying one step actually ran).
            try:
                step_bindings = _autoalias_bindings(
                    required=best.required_bindings,
                    run_bindings=dict(_caller_run),
                    defaults=best.default_bindings or {},
                    question=question,
                    plan_id=best.plan_id,
                    plan_name=best.name or "",
                    plan_json=best.plan_json,
                )
            except PlanBindingUnsatisfiableError as exc:
                elapsed_ms = int((time.monotonic() - start) * 1000)
                _log.warning(
                    "nx_answer_plan_binding_unsatisfiable",
                    plan_id=best.plan_id, plan_name=best.name,
                    binding=exc.binding, confidence=best.confidence,
                )
                try:
                    with _t2_ctx() as db:
                        _nx_answer_record_complete(
                            db, question=question, plan_id=best.plan_id,
                            matched_confidence=best.confidence, step_count=0,
                            final_text=f"Error: {exc}", step_records=[],
                            duration_ms=elapsed_ms, trace=trace, success=False,
                            composite_supported_at_start=composite_supported_at_start,
                            early_bump_fired=early_bump_fired,
                            out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
                            run_summary=_run_summary,
                        )
                except Exception:  # noqa: BLE001 — graceful degradation; the refusal must still surface
                    pass
                return _error_result(str(exc), plan_id=best.plan_id, step_count=0)

            # Resolve the same way plan_run (Step 4 below) would: caller
            # bindings autoaliased from the question, merged over the
            # plan's own default_bindings with defaults first and caller
            # winning. Shared with plan_run via ``resolve_step_bindings``
            # (nexus-nyry9.5 review-fix, code-review SIGNIFICANT) so this
            # formula lives in exactly one place instead of two
            # independently-maintained copies.
            try:
                step_args = resolve_step_bindings(
                    raw_args,
                    default_bindings=best.default_bindings or {},
                    caller_bindings=step_bindings,
                )
            except (PlanRunUnresolvedVarError, PlanRunStepRefError) as exc:
                # nexus-pucte: this fast path bypasses plan_run (and its
                # pre-dispatch _validate_var_refs check) entirely by
                # design; resolve_step_bindings now runs the same check
                # itself. Mirrors the PlanBindingUnsatisfiableError
                # handling immediately above — refuse loudly rather than
                # let a $var with no default and no caller value reach
                # query() as a literal token string.
                # nexus-jypmj.4: it also raises PlanRunStepRefError for a
                # $stepN.field in the step's args (inside other text, or a
                # reference to a step that never ran); same refusal.
                elapsed_ms = int((time.monotonic() - start) * 1000)
                if isinstance(exc, PlanRunStepRefError):
                    _log.warning(
                        "nx_answer_single_query_step_ref",
                        plan_id=best.plan_id, plan_name=best.name,
                        ref=exc.ref, confidence=best.confidence,
                    )
                else:
                    _log.warning(
                        "nx_answer_single_query_unresolved_var",
                        plan_id=best.plan_id, plan_name=best.name,
                        var_name=exc.var_name, confidence=best.confidence,
                    )
                try:
                    with _t2_ctx() as db:
                        _nx_answer_record_complete(
                            db, question=question, plan_id=best.plan_id,
                            matched_confidence=best.confidence, step_count=0,
                            final_text=f"Error: {exc}", step_records=[],
                            duration_ms=elapsed_ms, trace=trace, success=False,
                            composite_supported_at_start=composite_supported_at_start,
                            early_bump_fired=early_bump_fired,
                            out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
                            run_summary=_run_summary,
                        )
                except Exception:  # noqa: BLE001 — graceful degradation; the refusal must still surface
                    pass
                return _error_result(str(exc), plan_id=best.plan_id, step_count=0)
            q = step_args.get("question", question)
            # nexus-rl59s (code review [24061] Critical): this fast path
            # bypasses plan_run, so the runner's fall-through default never
            # reached it and a corpus-agnostic single_query plan stayed on
            # query()'s bare "knowledge" default -- the degenerate class A
            # listings of the RDR-200 Phase 1b gate (q06/q08/q19).
            from nexus.plans.runner import _PLAN_STEP_DEFAULT_CORPUS  # noqa: PLC0415 — deferred; runner is heavy and this branch is rare
            # RDR-232 section 2a (nexus-jypmj.1.3): this fast path bypasses
            # plan_run, so the caller's scope is applied to the step's corpus
            # here, by the same rule (nexus.plans.evidence.narrow_corpus). A
            # corpus-prefix or collection scope narrows ``corpus`` and is NOT
            # passed as ``subtree`` (query() rejects a non-tumbler subtree as an
            # unknown owner). A catalog-subtree scope is a filter: it rides ``subtree``
            # whatever the plan's corpus (none, ``all`` or a list), exactly as the
            # runner sends it to a ``query`` step (nexus.plans.evidence.narrow_subtree,
            # nexus-jypmj.1.16), and a document-depth address is not passed at all. A
            # conflict skips the step: the no-match notice names it and query() is
            # never called.
            from nexus.plans.evidence import ScopeConstraint, narrow_corpus, narrow_subtree  # noqa: PLC0415 — deferred; matches this module's convention

            _single_query_fast_path = True
            _fast_scope = ScopeConstraint.parse(_step_scope)
            _fast_subtree = ""
            if _fast_scope.kind == "subtree":
                _fast_narrowing, _fast_subtree = narrow_subtree(
                    step_args.get("corpus") or None, _fast_scope, tool="query", takes_subtree=True,
                )
            else:
                _fast_narrowing = narrow_corpus(step_args.get("corpus") or None, _fast_scope)
            if _fast_scope.kind != "none":
                _scope_diagnostics.append(
                    _fast_narrowing.to_diagnostic(step_index=0, tool="query")
                )
            _fast_conflict = _fast_narrowing.conflict
            if _fast_conflict:
                _log.warning(
                    "nx_answer_single_query_scope_conflict",
                    plan_id=best.plan_id, plan_corpus=_fast_narrowing.plan_corpus,
                    caller_scope=_step_scope,
                )
                no_match = (
                    f"No matching evidence found for {question!r} in scope {_step_scope!r}. "
                    f"The plan's one retrieval step was skipped (plan_id={best.plan_id}); "
                    f"{_nx_answer_scope_conflict_sentence(_scope_diagnostics)} — pass a scope "
                    "the plan's corpus covers, or use search/query directly."
                )
            corpus = _fast_narrowing.corpus or _PLAN_STEP_DEFAULT_CORPUS
            # nexus-jypmj.1.18: the runner's owner narrowing, applied to the fast path's one corpus. A
            # corpus left with no collection of the owner skips the query, like a scope conflict.
            import asyncio  # noqa: PLC0415 — stdlib, branch-local
            from nexus.plans.owner_narrowing import OWNERS_BINDING, narrow_args_by_owner  # noqa: PLC0415 — deferred; matches this module's convention

            _fast_owner_marker: "dict[str, Any] | None" = None
            if not _fast_conflict:
                # The corpus expansion can be a cold T3 listing: off the event loop, like this call's other
                # blocking catalog reads (a copy of the context goes with it).
                _fast_owner_args, _fast_owner = await asyncio.to_thread(
                    narrow_args_by_owner, {"corpus": corpus}, _caller_run.get(OWNERS_BINDING),
                )
                if _fast_owner is not None:
                    _scope_diagnostics.append(_fast_owner.to_diagnostic(step_index=0, tool="query"))
                    if _fast_owner.conflict:
                        _fast_conflict = True
                        _log.warning(
                            "nx_answer_single_query_owner_conflict",
                            plan_id=best.plan_id, plan_corpus=corpus, owners=list(_fast_owner.owners),
                        )
                        _fast_owner_marker = {
                            "step_index": 0, "tool": "query", "plan_corpus": corpus,
                            "caller_scope": _fast_owner.scope.value, "scope_kind": "owner",
                            "owners": list(_fast_owner.owners),
                        }
                        no_match = (
                            f"No matching evidence found for {question!r}. The plan's one retrieval step was "
                            f"skipped (plan_id={best.plan_id}); "
                            f"{_nx_answer_scope_conflict_sentence(_scope_diagnostics)} — name an owner whose "
                            "collections the plan's corpus covers, or use search/query directly."
                        )
                    else:
                        corpus = str(_fast_owner_args["corpus"])
            fast_subtree = _fast_subtree
            try:
                limit = int(step_args.get("limit", 10))
            except (TypeError, ValueError):
                limit = 10
            # nexus-nyry9.5 review-fix (code-review IMPORTANT, T2
            # review-nexus-nyry9.5): clamp to the same ceiling every
            # other paging/query-result path in this codebase honours
            # (.claude/rules/external-service-limits.md § External service limits) -- a plan-supplied
            # or caller-influenced ``limit`` must not bypass it just
            # because this path skips ``plan_run``.
            limit = max(1, min(limit, MAX_QUERY_RESULTS))
            # RDR-086 review #4: exactly one ``query()`` call — the
            # previous structured path re-ran non-structured for
            # ``result_text`` (doubling the T3 round-trip) even though
            # the structured envelope already contains enough to
            # synthesize a result summary.
            _fast_query_t0 = time.monotonic()
            if _fast_conflict:
                chunks = []
                result_text = no_match
            elif structured:
                # GH #1523 (nexus-hfflc): the caller's scope is a catalog
                # subtree filter and rode only the plan-run path as the
                # _nx_scope binding; this fast path dropped it and answered
                # from every collection. Pass it through as query()'s own
                # subtree so both paths honour the same filter.
                q_struct = query(question=q, corpus=corpus, limit=limit, structured=True,
                                 subtree=fast_subtree)
                chunks: list[dict] = []
                if isinstance(q_struct, dict):
                    ids = q_struct.get("ids", [])
                    colls_list = q_struct.get("chunk_collections") or (
                        q_struct.get("collections") or []
                    )
                    hashes = q_struct.get("chunk_text_hash", [])
                    dists = q_struct.get("distances", [])
                    default_coll = colls_list[0] if colls_list else ""
                    for i, cid in enumerate(ids):
                        chunks.append({
                            "id": cid,
                            "chash": hashes[i] if i < len(hashes) else "",
                            # Per-chunk alignment when chunk_collections is
                            # available (Phase 3 surface fix); otherwise
                            # fall back to the first dedup'd collection.
                            "collection": (
                                colls_list[i]
                                if i < len(colls_list)
                                else default_coll
                            ),
                            "distance": dists[i] if i < len(dists) else None,
                        })
                # Synthesize a compact human-readable summary from the
                # envelope — no second query() required.
                if chunks:
                    lines = [
                        f"Found {len(chunks)} result"
                        f"{'s' if len(chunks) != 1 else ''} for {q!r}:",
                    ]
                    for ch in chunks[:5]:
                        lines.append(
                            f"  - {ch['id']} in {ch['collection']} "
                            f"(distance={ch['distance']:.3f})"
                            if ch["distance"] is not None
                            else f"  - {ch['id']} in {ch['collection']}"
                        )
                    if len(chunks) > 5:
                        lines.append(f"  ... and {len(chunks) - 5} more")
                    result_text = "\n".join(lines)
                else:
                    result_text = "No results."
            else:
                result_text = query(question=q, corpus=corpus, limit=limit, subtree=fast_subtree)
                chunks = []

            elapsed_ms = int((time.monotonic() - start) * 1000)
            # The fast path bypasses plan_run, so it records its one query here: a T3-only "sql" step, a known
            # zero cost (runner's convention), so the run's cost reads 0.0 rather than unknown. A scope conflict
            # ran nothing and records no step.
            _fast_steps = [] if _fast_conflict else [
                _fast_path_step_record(int((time.monotonic() - _fast_query_t0) * 1000), ok=True)]
            try:
                with _t2_ctx() as db:
                    # nexus-yg49g: outcome must reflect whether the run
                    # ANSWERED, not merely that it did not raise. This branch
                    # can hand back the literal string "No results." (built a
                    # dozen lines above), and recording that as a success is
                    # what let a plan be 100%-success and 0%-useful.
                    _nx_answer_record_complete(
                        db, question=question, plan_id=best.plan_id,
                        matched_confidence=best.confidence, step_count=1,
                        final_text=str(result_text)[:2000], answer_text=str(result_text), step_records=_fast_steps,
                        duration_ms=elapsed_ms, trace=trace,
                        # a scope conflict is the caller's error: the run counts no outcome
                        success=None if _fast_conflict else not _nx_answer_text_is_empty(str(result_text)),
                        composite_supported_at_start=composite_supported_at_start,
                        early_bump_fired=early_bump_fired,
                        out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
                        run_summary=_run_summary,
                    )
            except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
                pass
            if structured or _fast_conflict:
                # nexus-jypmj.1.8: the fast path's one query is the vector stream; it has no reducer. A text-mode
                # call ran query() without its structured output, so its references are unobserved and no event
                # is logged for it (a conflict needs none: nothing ran, and the log carries it).
                _set_evidence_inputs(
                    SimpleNamespace(
                        steps=[
                            {"ids": [], "tumblers": [], "scope_conflict": _fast_owner_marker or {
                                "step_index": 0, "tool": "query", "plan_corpus": _fast_narrowing.plan_corpus,
                                "caller_scope": _step_scope, "scope_kind": _fast_scope.kind}}
                            if _fast_conflict else {
                                "ids": [c["id"] for c in chunks],
                                "chunk_collections": [c["collection"] for c in chunks],
                                "chunk_text_hash": [c["chash"] for c in chunks],
                            }
                        ],
                        resolved_step_args=[],
                    ),
                    best.plan_json, best.plan_id, reducer_expected=False,
                )
            if _fast_conflict:
                return _error_result(
                    no_match, shape="no_evidence", plan_id=best.plan_id, step_count=1, chunks=chunks,
                )
            return _result(
                str(result_text),
                plan_id=best.plan_id,
                step_count=1,
                chunks=chunks,
                step_records=_fast_steps,
            )
        except Exception as exc:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
            elapsed_ms = int((time.monotonic() - start) * 1000)
            # the envelope and the telemetry row carry the same failed step, so neither reads its cost as unknown
            _failed_steps = [_fast_path_step_record(int((time.monotonic() - _fast_query_t0) * 1000), ok=False)]
            try:
                with _t2_ctx() as db:
                    _nx_answer_record_complete(
                        db, question=question, plan_id=best.plan_id,
                        matched_confidence=best.confidence, step_count=1,
                        final_text=f"Error: {exc}", step_records=_failed_steps,
                        duration_ms=elapsed_ms, trace=trace, success=False,
                        composite_supported_at_start=composite_supported_at_start,
                        early_bump_fired=early_bump_fired,
                        out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
                        run_summary=_run_summary,
                    )
            except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
                pass
            return _error_result(
                f"Error in single-step query: {exc}",
                plan_id=best.plan_id,
                step_count=1,
                step_records=_failed_steps,
            )

    # ── Step 3: seed link-context ────────────────────────────────────────
    try:
        scratch(
            action="put",
            content=json.dumps({"question": question, "scope": scope, "plan_id": best.plan_id}),
            tags="link-context",
        )
    except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
        pass

    # ── Step 4: execute plan ─────────────────────────────────────────────
    # nexus-zs1d Phase 1: propagate caller-supplied scope as the
    # ``_nx_scope`` binding so retrieval steps in library-matched plans
    # honour the caller's corpus intent. RDR-232 section 2a: a corpus-prefix or
    # collection scope narrows a plan-declared corpus (a conflict skips the
    # step) and fills in when the plan declares none.
    run_bindings = dict(_caller_run)

    # Auto-alias the question text into any required binding the plan
    # declares but the caller didn't pre-supply. This mirrors what the
    # inline-planner fallback already does — its constructed plans get
    # every binding filled from the question text. Without this, any
    # library plan with ``required_bindings: [concept]`` (or area,
    # topic, etc.) failed at dispatch with ``missing required
    # bindings: ['concept']`` even though ``$intent`` carried the
    # equivalent value. Skills that pre-extract entities (e.g.,
    # find-by-author with ``$author``) bypass this path by calling
    # ``plan_run`` directly with explicit bindings.
    #
    # A TYPED binding (content_type, author, ...) is refused rather than
    # guessed — see _autoalias_bindings. That is a loud failure by
    # design: the honest signal is "this plan should not have been
    # selected for this question", and inventing a value to keep the run
    # alive is what produced a zero-result answer that still recorded as
    # a success (nexus-0yrjr, nexus-yg49g).
    defaults = best.default_bindings or {}
    try:
        run_bindings = _autoalias_bindings(
            required=best.required_bindings,
            run_bindings=run_bindings,
            defaults=defaults,
            question=question,
            plan_id=best.plan_id,
            plan_name=best.name or "",
            plan_json=best.plan_json,
        )
    except PlanBindingUnsatisfiableError as exc:
        elapsed_ms = int((time.monotonic() - start) * 1000)
        _log.warning(
            "nx_answer_plan_binding_unsatisfiable",
            plan_id=best.plan_id, plan_name=best.name,
            binding=exc.binding, confidence=best.confidence,
        )
        try:
            with _t2_ctx() as db:
                # Counts as a failure so a chronically mis-matched plan
                # accrues a real failure rate and stops clearing
                # promote.py's threshold.
                _nx_answer_record_complete(
                    db, question=question, plan_id=best.plan_id,
                    matched_confidence=best.confidence, step_count=0,
                    final_text=f"Error: {exc}", step_records=[],
                    duration_ms=elapsed_ms, trace=trace, success=False,
                    composite_supported_at_start=composite_supported_at_start,
                    early_bump_fired=early_bump_fired,
                    out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
                    run_summary=_run_summary,
                )
        except Exception:  # noqa: BLE001 — graceful degradation; the refusal must still surface
            pass
        return _error_result(str(exc), plan_id=best.plan_id, step_count=0)

    # nexus-nyry9.5 (RDR-196 .r5 review-fix): the retrieval-only
    # deadline exemption that used to apply here was DELETED along with
    # the bucket itself (see ``_nx_answer_classify_plan``) — no real
    # matched plan was ever shown to land in it, so every plan execution
    # is now budget-bound the same way, whether or not it actually
    # contains an operator step.
    #
    # Only pass ``deadline=`` when it's actually set. Several existing
    # tests (and possibly external callers) patch ``plan_run`` with a
    # fixed ``(match, bindings)`` signature; forwarding an unconditional
    # ``deadline=None`` kwarg would TypeError against those and silently
    # degrade to "Error during plan execution" — exactly the "changed
    # default behavior" this parameter must not cause.
    _plan_run_kwargs: dict[str, Any] = {}
    # RDR-232 (nexus-jypmj.1.6): the reserved primary stream, passed only when a named source
    # resolved and yielded evidence (the same "only pass when set" rule as the kwargs below).
    # nexus-jypmj.1.7: the resolved RDR's T2 lifecycle records ride the same stream, ahead of the chunks.
    # RDR-232 Phase 2 (nexus-jypmj.2.2, step 8): the T2 stream is read only for a request that has a gate,
    # lifecycle or status facet. Before Phase 2 every resolved RDR source read it.
    _lifecycle = (
        await _nx_answer_lifecycle_stream(_named_sources, deadline=deadline)
        if _request_coverage.wants_lifecycle_stream else None
    )
    _primary_evidence, _reserved_stream = await _nx_answer_primary_stream(
        _named_sources, _lifecycle, deadline=deadline, one_source=_request_coverage.names_one_source,
        narrowed=_single_source is not None and _single_source.applied,
    )
    if _reserved_stream is not None:
        _plan_run_kwargs["reserved_stream"] = _reserved_stream
    # nexus-jypmj (Sam, 2026-10-30): the document confinement, from the manifest hashes the primary read held. The run
    # then confines every secondary step to the document; the verdict learns the primary read's S of M chunks and the
    # mode the run settled on (an engine with no chunk filter, or a document with no hashes, runs no secondary step).
    _document_confinement = None
    if _single_source is not None and _single_source.applied:
        from nexus.plans.document_confinement import build_confinement as _build_confinement  # noqa: PLC0415 — deferred; matches this module's convention

        _document_confinement = _build_confinement(
            tumbler=_single_source.tumbler, collection=_single_source.collection, evidence=_primary_evidence,
            engine_filter=_engine_filter,
        )
        _single_source = _single_source.with_primary(_primary_evidence, _document_confinement)
        _plan_run_kwargs["document_confinement"] = _document_confinement
    # RDR-232 Phase 3 (nexus-jypmj.3.3): the coverage boundary, built from the inputs this call already holds (the
    # ones `_evidence_diagnostics_now` hands build_evidence_diagnostics) and given to the runner, which assesses the
    # terminal reduction's evidence before dispatching it. It rides `_plan_run_kwargs`. With NX_ANSWER_COVERAGE off (on by default since nexus-jypmj.17) none
    # is passed: every run is then unassessed and this call is what it was before Phase 3. The single_query fast path
    # never gets here (no reduction).
    from nexus.plans.switches import (  # noqa: PLC0415 — deferred; matches this module's convention
        coverage_enabled as _coverage_enabled,
        pool_key_scan_enabled as _pool_key_scan_enabled,
        resolution_repair_enabled as _resolution_repair_enabled,
    )

    if _coverage_enabled(_os.environ):
        from nexus.plans.coverage_ledger import CoverageBoundary as _CoverageBoundary  # noqa: PLC0415 — deferred; matches this module's convention
        from nexus.plans.evidence import ScopeConstraint as _ScopeConstraint  # noqa: PLC0415 — as above

        _plan_run_kwargs["coverage_boundary"] = _CoverageBoundary(
            request=_request_coverage, scope=_ScopeConstraint.parse(_step_scope), named_sources=_named_sources,
            primary=_primary_evidence, lifecycle=_lifecycle, owner_resolution=_evidence_request.owner.to_wire(),
            dropped_scope=_scope_normalized["given"] if _scope_normalized else "",
            confinement=_document_confinement,
            # RDR-147 Step 4 (nexus-qpimy): the exact-key resolution branch of the one repair; on unless set to an off value (Phase 2, nexus-bwct4.2).
            resolution_repair=_resolution_repair_enabled(_os.environ),
            # RDR-250 (nexus-io7tw): the key scan of the search step's pool inside that branch; off unless set to an on value.
            pool_key_scan=_pool_key_scan_enabled(_os.environ),
        )
    if deadline is not None:
        _plan_run_kwargs["deadline"] = deadline
    # RDR-196 .p3c (nexus-nyry9.21) D5: same "only pass when set"
    # discipline as deadline above -- None whenever enforcement is
    # inactive for this call, so a caller/test double with a fixed
    # (match, bindings) signature and no budget_usd/enforcement in play
    # sees byte-identical behavior.
    if _budget_remaining_usd is not None:
        _plan_run_kwargs["budget_usd_remaining"] = _budget_remaining_usd

    # RDR-200 Phase 1a (nexus-4e75w.3): cut-selection. When the caller
    # opted in (``continuation=True``), classify the matched/grown plan's
    # continuation suffix and log the decision.
    # ``_cut``/``_continuation_steps`` default to None/[] so the
    # Phase 1c handoff block below (right after ``_result_step_records``
    # is computed) can check "did continuation=True actually classify a
    # cut" without a NameError when continuation is falsy.
    #
    # RDR-200 Phase 1c (nexus-4e75w.5): ``_continuation_engaged`` decides
    # whether THIS call's ``plan_run`` invocation stops before the
    # terminal suffix (the "stop-before-cut" mechanism,
    # ``continuation_cut_at_step`` threaded into ``_plan_run_kwargs``
    # below) — true only when the cut is handoff-eligible (SHAPE_A/
    # SHAPE_B, never NO_SUFFIX/MULTI_UNIT) AND go-live is armed
    # (``nexus.plans.continuation_envelope._CONTINUATION_GO_LIVE``).
    # Every other call (continuation False/None, a non-handoff-eligible
    # cut, or go-live not yet armed) leaves ``_plan_run_kwargs`` untouched
    # and reaches the SAME headless ``plan_run`` call below, unchanged.
    _cut: "ContinuationCut | None" = None
    _continuation_steps: list[dict] = []
    _continuation_engaged: bool = False
    if continuation:
        from nexus.plans.continuation import (  # noqa: PLC0415 — rare/branch-local path (Phase-1 opt-in only), avoids paying this import on every call
            CutShape as _CutShape,
            classify_continuation_cut,
        )

        try:
            _continuation_steps = json.loads(best.plan_json).get("steps") or []
        except (json.JSONDecodeError, TypeError):
            _continuation_steps = []
        _cut = classify_continuation_cut(_continuation_steps)
        _log.info(
            "nx_answer_continuation_cut",
            plan_id=best.plan_id,
            shape=_cut.shape.value,
            cut_at_step=_cut.cut_at_step,
            operators=list(_cut.operators),
            step_count=len(_continuation_steps),
        )
        if _cut.shape in (_CutShape.SHAPE_A, _CutShape.SHAPE_B):
            from nexus.plans.continuation_envelope import (  # noqa: PLC0415 — rare/branch-local path
                _CONTINUATION_GO_LIVE as _continuation_go_live,
            )

            if _continuation_go_live:
                _continuation_engaged = True
                _plan_run_kwargs["continuation_cut_at_step"] = _cut.cut_at_step

    async def _plan_run_recorded(*args: Any, **kwargs: Any) -> Any:
        with reducer_input_scope(_reducer_recorder):
            return await _plan_run(*args, **kwargs)

    try:
        result = await _plan_run_recorded(best, run_bindings, **_plan_run_kwargs)
    except Exception as exc:  # noqa: BLE001 — boundary catch; failure surfaced via log.warning, must not crash caller
        elapsed_ms = int((time.monotonic() - start) * 1000)
        _log.error("nx_answer_plan_run_error", plan_id=best.plan_id, error=str(exc))
        # RDR-196 .p1d critique fold (T2 [23092], nexus-nyry9.11): plan_run
        # now attaches the step_records completed BEFORE the raise to the
        # exception instance itself (runner.py's outer try/except) —
        # extract them here instead of the old hardcoded ``[]`` so a
        # FAILED run still records real per-step telemetry. Defensive
        # isinstance check, not a bare getattr default: an exception this
        # module raises directly (never touched runner.py's attach point)
        # correctly has no such attribute, and a MagicMock test double's
        # unconfigured attribute access is itself a truthy non-list
        # MagicMock — same landmine already documented on
        # ``_result_step_records`` above.
        _exc_step_records = getattr(exc, "step_records", None)
        if not isinstance(_exc_step_records, list):
            _exc_step_records = []
        try:
            with _t2_ctx() as db:
                _nx_answer_record_complete(
                    db, question=question, plan_id=best.plan_id,
                    matched_confidence=best.confidence,
                    step_count=len(_exc_step_records),
                    final_text=f"Error: {exc}", step_records=_exc_step_records,
                    duration_ms=elapsed_ms, trace=trace, success=False,
                    composite_supported_at_start=composite_supported_at_start,
                    early_bump_fired=early_bump_fired,
                    out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
                    run_summary=_run_summary,
                )
        except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
            pass
        return _error_result(
            f"Error during plan execution: {exc}",
            plan_id=best.plan_id,
            step_count=len(_exc_step_records),
            step_records=_exc_step_records,
        )
    # nexus-4h0oh follow-up (code-review T2 [24199]): set the closure
    # accumulator IMMEDIATELY after a successful plan_run call, BEFORE
    # ``_budget_exhausted_response(result)`` below has a chance to
    # build (and return) an envelope via ``_result`` — a partial run
    # that got budget-cut can still carry real dropped_reduce_steps
    # from the steps that DID execute, and that envelope must not read
    # a stale empty accumulator. Defensive isinstance check, same
    # landmine as ``_result_step_records``'s own comment below (a
    # MagicMock test double's unconfigured attribute access is a
    # truthy non-list MagicMock, not a raise).
    _dropped_reduce_steps = getattr(result, "dropped_reduce_steps", None)
    if not isinstance(_dropped_reduce_steps, list):
        _dropped_reduce_steps = []
    _set_scope_diagnostics(result)
    _set_evidence_inputs(result, best.plan_json, best.plan_id)
    # nexus-vply6 fix round 2 (coordinator follow-up, "never silent" for
    # the person reading the answer): a retrieval step's own structured
    # output carries an additive "warnings" list when
    # SearchDiagnostics.failed_collections was non-empty (search()'s
    # structured branch — see _search_render's "warnings" spread literal)
    # -- one collection skipped, real results still returned from the
    # healthy majority. result.steps already holds every executed step's
    # raw output dict (RDR-078 §Phase 1 contract); this reads it, it does
    # NOT add new StepRecord/T2 plumbing. Fed through the SAME
    # _emit_budget_warning accumulator every other run-level warning
    # uses, per that function's own docstring ("never grow a second,
    # parallel warning mechanism") -- so the note reaches BOTH final_text
    # (the "[budget warning (kind): detail]" line) and the structured
    # envelope's budget_warnings list, the one place every exit path this
    # call can take already threads a caller-visible warning through.
    # Same placement rule as _dropped_reduce_steps immediately above:
    # BEFORE _budget_exhausted_response has a chance to build and return
    # an envelope, so a budget-cut partial run still surfaces a warning
    # from a retrieval step that DID execute.
    _result_steps = getattr(result, "steps", None)
    if isinstance(_result_steps, list):
        for _step_output in _result_steps:
            if not isinstance(_step_output, dict):
                continue
            for _excluded_note in _step_output.get("warnings") or []:
                _emit_budget_warning("excluded-collections", _excluded_note)
    # nexus-yg49g: the success record USED to be here — before final_text is
    # even extracted (below) and ~60 lines before the empty-retrieval guard that
    # already knows the run produced nothing. It could not have been right: at
    # this point the outcome is literally not yet computed. Moved to the two
    # branches that DO know, further down.

    # RDR-196 .p3c round 2 (critic Significant 1, T2 p3c-critique-2026-08-21):
    # unknown-cost blind-spot signal. "Never fabricate a 0 for an unknown
    # cost_usd" is correct (StepRecord's own doctrine), but its corollary
    # is silent: the mid-run running sum cannot accumulate for a step
    # whose real cost was never captured, so `budget_usd_remaining`'s
    # check may have been blind for part of this run. Fail loud, per the
    # repo's own no-silent-fallbacks-for-correctness rule — once per
    # RUN, not once per step, through the single warning emitter. Only
    # meaningful when enforcement was actually active for this call
    # (`_budget_remaining_usd is not None`); an unenforced run was never
    # promising a cost guarantee to begin with. Checked BEFORE the
    # exhaustion-marker early-return below so the signal still surfaces
    # even on a run that also hit the exhaustion marker — the two are
    # independent observations (a run can be BOTH "stopped early on
    # measured cost" and "some earlier step's cost was never measured").
    if _budget_remaining_usd is not None:
        _unknown_cost_step_records = getattr(result, "step_records", None)
        if not isinstance(_unknown_cost_step_records, list):
            _unknown_cost_step_records = []
        _unknown_cost_count = sum(
            1 for r in _unknown_cost_step_records if getattr(r, "cost_usd", None) is None
        )
        if _unknown_cost_count:
            _emit_budget_warning(
                "unknown-cost",
                f"{_unknown_cost_count} of {len(_unknown_cost_step_records)} "
                "executed step(s) reported no cost_usd — the running spend "
                "could not include them, so the budget_usd_remaining check "
                "may not have caught an overrun for this run",
            )

    # ── nexus-h33x8.6 a4: budget-exhausted partial-result path ────────────
    # Runs BEFORE Step 5's normal extraction — a budget cutoff bypasses
    # the usual final-step-text logic and the empty-retrieval guard
    # entirely; both would either mis-extract the timeout sentinel or
    # wrongly report "no evidence" when evidence WAS retrieved. Shared
    # emitter — see ``_budget_exhausted_response`` above (nexus-nyry9.2,
    # RDR-196 .r2: this is the SAME function the pre-Step-2 check calls).
    _budget_response = _budget_exhausted_response(result)
    if _budget_response is not None:
        return _budget_response

    # nexus-nyry9.10 (RDR-196 .p1d): computed once here for both Step 5's
    # empty-retrieval-guard record and Step 6's success record below.
    # Defensive isinstance check, not a bare ``getattr(result,
    # "step_records", [])`` — several existing tests patch ``plan_run``
    # with a bare ``MagicMock()`` carrying only ``.steps`` (never
    # ``.step_records``), and a MagicMock's unconfigured attribute access
    # auto-creates a truthy, non-list MagicMock rather than raising, which
    # would defeat a plain ``getattr`` default.
    _result_step_records = getattr(result, "step_records", None)
    if not isinstance(_result_step_records, list):
        _result_step_records = []

    # ── RDR-200 Phase 1c (nexus-4e75w.5): continuation handoff decision ──
    # Only reached when ``_continuation_engaged`` — Phase 1a classified a
    # handoff-eligible cut AND go-live is armed, in which case ``result``
    # above is PREFIX-ONLY: plan_run's "stop-before-cut" mechanism
    # already stopped it before dispatching the cut's terminal suffix
    # (RDR-200 R2 — "the terminal suffix MUST NOT execute server-side
    # when it is being handed off"). Every other call (continuation
    # False/None, a non-handoff-eligible cut, or go-live not armed) skips
    # this block entirely and reaches Step 5 exactly as before.
    # RDR-232 Phase 3 (nexus-jypmj.3.2): a coverage boundary that skipped generation (nothing covered, even after
    # its one repair) leaves a COMPLETE run -- the cut did not fire -- so there is nothing to hand off and no
    # continuation-unavailable disclosure. ``isinstance`` rather than ``getattr``: a MagicMock result has a truthy ``coverage``.
    from nexus.plans.coverage_ledger import CoverageResult as _CoverageResult  # noqa: PLC0415 — deferred; matches this module's convention
    from nexus.plans.repair_stream import RepairSupplement as _RepairSupplement, supplement_scope  # noqa: PLC0415 — as above

    _run_coverage = getattr(result, "coverage", None)
    _run_coverage = _run_coverage if isinstance(_run_coverage, _CoverageResult) else None
    _run_supplement = getattr(result, "repair_supplement", None)
    _run_supplement = _run_supplement if isinstance(_run_supplement, _RepairSupplement) else None
    if _continuation_engaged and not (_run_coverage is not None and _run_coverage.skip_generation):
        _continuation_envelope: "dict | None" = None
        # nexus-z1d0l.4.2: the prefix above has already run, and an interleaved plan's prefix can hold a paid
        # LLM step (search->extract->search($step.ids)->generate: `extract` is prefix and pays for a real
        # claude -p subprocess). When no envelope comes out (assembly raises, assembly declines, or rendering
        # raises) the plan is NOT run again: the old fallback re-ran the whole plan, paid that step a second
        # time and lost the first run's spend from the budget account (CR-Important-1 / critic-F1, T2
        # [23951]/[23952]). The call records the prefix once and returns a disclosure that names the failure.
        # The paid-step counts below ride on the decision events so a failed hand-off's spend is visible.
        _prefix_billable_records = [
            r for r in _result_step_records
            if getattr(r, "source", None) in ("llm", "bundle")
        ]
        _prefix_paid_step_count = len(_prefix_billable_records)
        _continuation_rendered: str = ""
        _continuation_declines: list[tuple[str, str]] = []
        _continuation_rendering = False
        try:
            from nexus.plans.continuation_envelope import (  # noqa: PLC0415 — rare/branch-local path
                assemble_continuation_envelope,
                render_continuation_text,
            )
            from nexus.plans.runner import merge_bindings  # noqa: PLC0415 — rare/branch-local path

            _continuation_merged = merge_bindings(best.default_bindings, run_bindings)
            # nexus-jypmj.1.6: the continuation re-runs the runner's hydration, so it merges the
            # same reserved stream and the caller-side reduction sees the same evidence.
            from nexus.plans.reserved_stream import reserved_scope  # noqa: PLC0415 — rare/branch-local path

            # nexus-jypmj.3.2: and the repair evidence the boundary merged, so the hand-off prompt holds what the
            # ledger assessed; the envelope carries the same coverage state a headless run would report.
            with reserved_scope(_reserved_stream), supplement_scope(_run_supplement), reducer_input_scope(_reducer_recorder):
                _continuation_envelope = assemble_continuation_envelope(
                    cut=_cut, steps=_continuation_steps, bindings=_continuation_merged,
                    step_outputs=result.steps, plan_id=best.plan_id, run_id=None,
                    coverage=None if _run_coverage is None else _run_coverage.to_wire(redact=not trace),
                    fallback_reason_sink=_continuation_declines,
                )
            if _continuation_envelope is not None:
                # Finalization: the caller's instruction text. Rendered BEFORE the handoff row is written, so a
                # render failure is disclosed like an assembly failure and the call records exactly one row.
                _continuation_rendering = True
                _continuation_rendered = render_continuation_text(_continuation_envelope)
        except Exception as exc:  # noqa: BLE001 — a broken reconstruction must never strand a call whose prefix already stopped short of the suffix — disclosed to the caller exactly like an assembly-returns-None case, never a rerun
            _log.warning(
                "nx_answer_continuation_envelope_assembly_failed",
                plan_id=best.plan_id, error=str(exc),
                stage="rendered" if _continuation_rendering else "assembled",
            )
            _continuation_declines = [(
                "render_error" if _continuation_rendering else "assembly_error", f"{type(exc).__name__}: {exc}",
            )]
            _continuation_envelope = None

        if _continuation_envelope is not None:
            # ── HANDOFF: the row is written BEFORE this function ever
            # returns the envelope to the caller (RDR-200 R2 — the
            # ordering rule that keeps telemetry from going dark).
            # step_count/cost_usd cover ONLY the server-side-executed
            # prefix's real StepRecords — never the planned total, never
            # a fabricated cost for the caller-side reduction (RDR-200
            # §Telemetry: "cost_usd is the honest server-side sum").
            _continuation_elapsed_ms = int((time.monotonic() - start) * 1000)
            _continuation_id = _continuation_envelope["continuation_id"]
            _handoff_text = (
                f"{NX_ANSWER_CONTINUATION_MARKER_PREFIX} "
                f"continuation_id={_continuation_id}]"
            )
            try:
                with _t2_ctx() as db:
                    # RDR-203 D6 survivor 2 (the RDR-200 continuation
                    # handoff): deferred run_start before the record write,
                    # same db -- a no-op against a non-supporting engine
                    # (the early site already bumped), and against a
                    # supporting engine restores the bump the early site
                    # skipped, so use_count stays == success_count +
                    # failure_count for a handoff-heavy plan too (D4).
                    _nx_answer_ensure_run_started(db, best.plan_id, early_bump_fired)
                    _nx_answer_record_run(
                        db.telemetry, question=question, plan_id=best.plan_id,
                        matched_confidence=best.confidence,
                        step_count=len(result.steps),
                        final_text=_handoff_text, step_records=_result_step_records,
                        duration_ms=_continuation_elapsed_ms, trace=trace,
                        out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
                        run_summary=_run_summary, summary_outcome="handoff",
                    )
            except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
                pass
            _nx_answer_record_outcome(best.plan_id, success=True)
            return _result(
                _continuation_rendered, plan_id=best.plan_id,
                step_count=len(result.steps),
                step_records=_result_step_records,
                continuation=_continuation_envelope,
            )

        # ── NO ENVELOPE (nexus-z1d0l.4.2): the SQL fast path would have served the terminal step, the
        # evidence was empty, the prompt was oversized, or assembly/rendering raised. The prefix already
        # ran and the suffix never did, and the plan is not run again. An empty prefix takes Step 5's
        # empty-retrieval guard below, so the caller gets the no-match answer a headless run gives. Every
        # other case records the prefix once, with its step records and cost, and tells the caller why it
        # has no answer; a decline the plan's shape causes is not counted as the plan's failure.
        from nexus.mcp._nx_answer_continuation import (  # noqa: PLC0415 — rare/branch-local path
            DECLINE_NO_EVIDENCE, continuation_unavailable_text, decline_outcome, prefix_spend, stage_for,
        )

        _prefix_outputs = result.steps
        _decline_kind, _decline_reason = _continuation_declines[0] if _continuation_declines else ("unknown", "no reason was reported")
        _log.warning(
            "nx_answer_continuation_unavailable",
            plan_id=best.plan_id, kind=_decline_kind, stage=stage_for(_decline_kind), reason=_decline_reason, rerun=False,
            prefix_step_count=len(result.steps),
            prefix_paid_step_count=_prefix_paid_step_count,
            prefix_paid_cost_usd=prefix_spend(_result_step_records)[0],
        )
        if not (
            _decline_kind == DECLINE_NO_EVIDENCE
            and _nx_answer_is_empty_retrieval(_prefix_outputs)
            and not _nx_answer_reserved_stream_is_evidence(_reserved_stream)
        ):
            _unavailable_text = continuation_unavailable_text(
                kind=_decline_kind, reason=_decline_reason, step_records=_result_step_records,
                step_count=len(result.steps),
                out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
            )
            try:
                with _t2_ctx() as db:
                    _nx_answer_record_complete(
                        db, question=question, plan_id=best.plan_id,
                        matched_confidence=best.confidence,
                        step_count=len(result.steps),
                        final_text=f"Error: {_unavailable_text}"[:2000], answer_text=f"Error: {_unavailable_text}",
                        step_records=_result_step_records,
                        duration_ms=int((time.monotonic() - start) * 1000), trace=trace,
                        success=decline_outcome(_decline_kind),
                        composite_supported_at_start=composite_supported_at_start,
                        early_bump_fired=early_bump_fired,
                        out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
                        run_summary=_run_summary,
                    )
            except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
                pass
            return _error_result(
                _unavailable_text, plan_id=best.plan_id,
                step_count=len(result.steps), step_records=_result_step_records,
            )

    # ── Step 5: extract final answer ─────────────────────────────────────
    elapsed_ms = int((time.monotonic() - start) * 1000)
    final_step = result.steps[-1] if result.steps else {}
    # GH #555: include ``output`` (the operator_generate schema's
    # terminal field) and ``comparison`` (operator_compare) in the
    # text-key search so a generate-terminal plan returns its raw
    # prose instead of the JSON-encoded envelope. Pre-fix the search
    # ran ``("text", "summary", "answer")`` only; ``operator_generate``
    # emits ``{"output": "..."}`` so the search missed and fell
    # through to ``json.dumps(final_step)``, producing a wrapped
    # ``'{"output": "..."}'`` final_text. Plus on extract -> generate
    # bundles claude -p sometimes emits ``{"output": "<JSON-encoded
    # {output: prose}>"}`` (the bundle prompt confuses the model into
    # treating the prior step's envelope as its input string), so an
    # additional one-level recursive unwrap on a string-valued ``output``
    # that itself parses to ``{"output": ...}`` recovers the prose.
    text_key = next(
        (k for k in ("text", "summary", "answer", "output", "comparison")
         if k in final_step),
        None,
    )
    final_text = str(final_step.get(text_key, "")) if text_key else json.dumps(final_step)
    final_text = _maybe_unwrap_output_envelope(final_text)

    # RDR-086 Phase 3.3: harvest chunk refs from retrieval-op steps so the
    # envelope's ``chunks`` list carries id+chash+collection for every
    # retrieved chunk, ordered by final-step relevance. Review #7: prefer
    # the per-result ``chunk_collections`` list (Phase 3 fix) so every
    # chunk is tagged with its actual origin — not the first dedup'd
    # collection.
    envelope_chunks: list[dict] = harvest_chunks(result.steps) if structured else []

    # RDR-137 followup (nexus-n1908): empty-retrieval guard. If the plan
    # had retrieval steps but they collectively returned zero evidence,
    # the synthesized final_text is at risk of being a confident
    # off-topic answer built from the operator subprocess's ambient
    # SessionStart hook context. Return an explicit no-match message
    # (naming the scope so a malformed/over-narrow scope is visible)
    # instead of the misleading synthesis. Fires BEFORE plan-grow so we
    # never persist an ad-hoc plan that produced no evidence.
    # RDR-232 (nexus-jypmj.1.3): when the zero is partly or wholly the caller's
    # scope contradicting the plan's corpus, the no-match text below says so (it
    # is also the telemetry row's final_text); `_result` then adds no notice line.
    _conflict_part = _nx_answer_scope_conflict_sentence(_scope_diagnostics)
    _conflict_part = f"; {_conflict_part}" if _conflict_part else ""
    if _nx_answer_is_empty_retrieval(result.steps) and not _nx_answer_reserved_stream_is_evidence(_reserved_stream):
        _log.info(
            "nx_answer_empty_retrieval_guard",
            plan_id=best.plan_id,
            scope=scope or "(unscoped)",
        )
        # nexus-yg49g: counts as a FAILURE, not a success and not nothing.
        #
        # The store is strictly binary (success_count / failure_count; a third
        # "empty" column needs a Liquibase changeset + an engine tag), so the
        # choice is forced. Recording NOTHING was considered and rejected:
        # plans/promote.py gates on success/(success+failure) >= 0.80, so a plan
        # that always returns empty would keep a perfect 1.0 rate and still be
        # promoted — precisely the "preferentially promote plans that return
        # nothing quickly" outcome this bead was filed about.
        #
        # The lost distinction (errored vs found-nothing) is recoverable from
        # telemetry: _nx_answer_record_complete below stores the final_text,
        # and the structured event above marks this branch specifically.
        #
        # nexus-ivv4d: name plan_id + each retrieval step's tool/corpus/query
        # so WHICH plan-side factor produced the miss is readable from the
        # return text (and, since it feeds final_text below, the telemetry
        # row) instead of requiring a separate artifact correlation pass.
        # nexus-ivv4d code review (T2 [24198]): prefer the runner's
        # RESOLVED corpus/query (result.resolved_step_args) over the
        # static plan template — a template that leaves corpus unset
        # otherwise renders corpus='' for exactly the corpus-scoping
        # failure class this diagnostic exists to expose.
        no_match = (
            f"No matching evidence found for {question!r}"
            + (f" in scope {scope!r}" if scope else "")
            + f". The plan's retrieval steps returned zero results "
            f"(plan_id={best.plan_id}, basis: "
            f"{_render_zero_evidence_step_basis_text(resolved_step_args=getattr(result, 'resolved_step_args', None), plan_json=best.plan_json)})"
            f"{_conflict_part} — rephrase the question, correct/widen the scope, or use "
            "search/query directly."
        )
        try:
            with _t2_ctx() as db:
                # RDR-203 P1 residual 8: this arm posted outcome-then-record
                # today (the outcome fired above, before `no_match` even
                # existed). The choke point normalises every arm to
                # record-then-outcome, so this is the one wire-visible POST
                # reorder this phase makes.
                _nx_answer_record_complete(
                    db, question=question, plan_id=best.plan_id,
                    matched_confidence=best.confidence,
                    step_count=len(result.steps),
                    final_text=no_match[:2000], answer_text=no_match, step_records=_result_step_records,
                    duration_ms=elapsed_ms, trace=trace,
                    success=_nx_answer_empty_retrieval_outcome(result.steps),
                    composite_supported_at_start=composite_supported_at_start,
                    early_bump_fired=early_bump_fired,
                    out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
                    run_summary=_run_summary,
                )
        except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
            pass
        return _error_result(
            no_match, shape="no_evidence", plan_id=best.plan_id,
            step_count=len(result.steps), chunks=[],
            step_records=_result_step_records,
        )

    # nexus-90gyo / nexus-zy0kj: answer-shape gate. Past the empty-
    # retrieval guard the plan DID retrieve evidence, but that alone does
    # not make final_text an answer: a retrieval-only grown plan returns
    # the store_get_many payload (plan 488, run 706), an extract-terminal
    # plan returns bare extractions (plan 487). Both were recorded as
    # successes and grown as plans on 2026-09-06. Classify first; a
    # non-answer is recorded success=False (so the plan's failure rate is
    # real and promote.py / the always-failing skip can retire it), is
    # NEVER grown, and returns a one-line notice plus the chunks instead
    # of echoing the payload as if it were prose.
    from nexus.plans.answer_shape import (  # noqa: PLC0415 — deferred: plan path only
        NON_ANSWER_SHAPES as _NON_ANSWER_SHAPES,
        classify_answer_shape as _classify_answer_shape,
        render_non_answer_notice as _render_non_answer_notice,
        AnswerShape as _AnswerShape,
    )
    from nexus.plans.coverage_outcome import (  # noqa: PLC0415 — deferred: plan path only
        decide_outcome as _decide_outcome,
        has_merged_join as _has_merged_join,
        render_exact_key_join_notice as _render_exact_key_join_notice,
        render_insufficient_evidence as _render_insufficient_evidence,
    )

    # RDR-232 Phase 3 (nexus-jypmj.3.3): the post-generation half of the coverage-state table. The boundary
    # decided the state before generation; what generation returned decides whether a usable answer exists, and
    # this verdict is the one place the result's answer_shape, the plan counter outcome, the no-grow flag and the
    # final coverage state come from. `unassessed` (no boundary, the switch off, an assessor outage) is today's
    # behaviour unchanged. `result` is read here.
    _verdict_coverage = getattr(result, "coverage", None)
    _verdict_coverage = _verdict_coverage if isinstance(_verdict_coverage, _CoverageResult) else None
    _verdict = _decide_outcome(_verdict_coverage, _classify_answer_shape(final_text))
    if _verdict.coverage is not _verdict_coverage:
        _run_summary.observe_final_coverage(_verdict.coverage)  # the summary counts the state the call returned
    _shape = _verdict.shape
    _answer_shape = _shape.value
    if _shape in _NON_ANSWER_SHAPES:
        _log.info(
            "nx_answer_non_answer_shape",
            plan_id=best.plan_id,
            shape=_shape.value,
            step_count=len(result.steps),
            grown_candidate=best.plan_id == 0,
        )
        # Chunk refs for the notice are harvested in BOTH modes: a text-mode
        # caller never sees ``envelope_chunks`` (built only when structured),
        # so the notice itself must carry what was retrieved.
        _notice_refs: list[str] = []
        for _step_out in result.steps:
            if not isinstance(_step_out, dict):
                continue
            _ids = _step_out.get("ids")
            if not isinstance(_ids, list):
                continue
            _colls = _step_out.get("chunk_collections") or _step_out.get("collections") or []
            for _i, _cid in enumerate(_ids):
                _coll = _colls[_i] if _i < len(_colls) else (_colls[0] if _colls else "")
                _notice_refs.append(f"{_coll} chash:{_cid}".strip())
        notice = _render_non_answer_notice(
            _shape, plan_id=best.plan_id, step_count=len(result.steps),
            chunk_refs=_notice_refs,
            unread_items=_verdict.coverage.ledger.assessment.skipped_items if _verdict.coverage is not None else 0,
            total_items=_verdict.coverage.ledger.assessment.anchors_total if _verdict.coverage is not None else 0,
        )
        try:
            with _t2_ctx() as db:
                _nx_answer_record_complete(
                    db, question=question, plan_id=best.plan_id,
                    matched_confidence=best.confidence,
                    step_count=len(result.steps),
                    final_text=notice[:2000], answer_text=notice, step_records=_result_step_records,
                    duration_ms=elapsed_ms, trace=trace, success=False,
                    composite_supported_at_start=composite_supported_at_start,
                    early_bump_fired=early_bump_fired,
                    out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
                    run_summary=_run_summary,
                )
        except Exception:  # noqa: BLE001 — graceful degradation; the notice must still surface
            pass
        return _result(
            notice, plan_id=best.plan_id,
            step_count=len(result.steps),
            chunks=envelope_chunks if structured else None,
            step_records=_result_step_records,
        )

    # nexus-yg49g: SUCCESS — past the empty-retrieval guard, with final_text
    # extracted and an actual answer in hand. This is the only point in the
    # plan path where "the plan answered the question" is a statement the
    # code can make truthfully. RDR-203 P1 residual 4: the outcome bump for
    # THIS success is recorded together with the run row at Step 6 below,
    # past the RDR-084 plan-grow block — not here, where today's outcome
    # write actually fires. Two reasons: (1) it leaves the run-record
    # write's timing at Step 6 untouched for every call that reaches it,
    # library-matched or ad-hoc; (2) the plan-grow block below only runs
    # when `best.plan_id == 0`, which is exactly the condition under which
    # the outcome bump is already a no-op (`_nx_answer_record_complete`
    # skips it for a falsy plan_id) — so moving the bump past grow changes
    # no counter arithmetic, only the record-vs-outcome POST order the
    # census below pins (residual 8).

    # RDR-232 Phase 3 (nexus-jypmj.3.3): a partial answer is returned, with the marker notice ahead of it naming
    # the facets the evidence did not settle. It counts as a success (the matcher's always-failing skip must not
    # retire a plan that usually covers five of six facets) and is never grown (`_verdict.no_grow`, below).
    if _shape is _AnswerShape.INSUFFICIENT_EVIDENCE and _verdict.coverage is not None:  # only ever decided from a coverage result
        final_text = _render_insufficient_evidence(
            _verdict.coverage, {f.id: f.text for f in _request_coverage.facets}, final_text,
        )
    # RDR-147 (nexus-irndi): every answer from a run whose resolution branch merged a joined item says so, whatever the
    # final ledger (covered, partial, or uncovered with generation allowed by option 1); the line adds that the coverage
    # check did not confirm the answer only in the last case. It opens the text, ahead of the insufficient-evidence
    # notice on a partial answer. Counter outcome and no-grow flag are the verdict's.
    if _shape in (_AnswerShape.ANSWERED, _AnswerShape.INSUFFICIENT_EVIDENCE) and _verdict.coverage is not None and _has_merged_join(_verdict.coverage):
        final_text = _render_exact_key_join_notice(_verdict.coverage, final_text)

    _log.info(
        "nx_answer_complete",
        plan_id=best.plan_id,
        confidence=conf_str,
        step_count=len(result.steps),
        duration_ms=elapsed_ms,
    )

    # RDR-084: Save successful ad-hoc plans so the plan library compounds
    # with usage. scope=personal keeps growth isolated to the caller (the
    # project/global scopes are reached only via /conexus:plan-promote). TTL is
    # config-driven; 30-day default. Best-effort — a save failure never
    # affects the user's answer, and the T1 cache upsert is a separate
    # best-effort step inside the same guard.
    #
    # nexus-wvz8i F14: the save below is synchronous, so the saved row's id is
    # in hand before the envelope is built. _saved_grown_plan_id carries it to
    # the return; it stays 0 (the envelope's "no library row" sentinel) when
    # nothing was saved (ttl 0, a save failure, a library-matched run).
    _saved_grown_plan_id = 0
    # RDR-232 (nexus-jypmj.1.8): a reserved stream can carry an answer past the empty-retrieval guard above, but
    # that is the caller's evidence, not the plan's. A plan whose own retrieval steps found nothing is still
    # never grown (nexus-yg49g). Nor is a partial answer (RDR-232 nexus-jypmj.3.3): the no-grow flag is the verdict's.
    if best.plan_id == 0 and not _verdict.no_grow and not _nx_answer_is_empty_retrieval(result.steps):
        ttl_days = _load_ad_hoc_ttl()
        if ttl_days > 0:
            try:
                from pathlib import Path as _Path  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

                project_name = _nx_answer_session_project()
                # RDR-091 critic follow-up (nexus-dfok): anchor the grown
                # plan to the caller's scope. _infer_scope_tags cannot see
                # the runtime corpus injection from ``_nx_scope`` because
                # it only appears in bindings, not plan_json. Passing
                # scope_tags=scope explicitly captures the retrieval space
                # that produced this plan.
                # RDR-092 Phase 0b: R6 three-tier verb cascade populates
                # verb / name / dimensions so the grown row participates in
                # the dimensional identity index instead of landing as a
                # NULL-dimension legacy ghost.
                from nexus.plans.schema import canonical_dimensions_json  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)

                grown_verb = _infer_grown_plan_verb(
                    caller_dimensions=dimensions,
                    plan_json=best.plan_json,
                )
                grown_name = _infer_grown_plan_name(question)
                grown_dimensions = canonical_dimensions_json({
                    "verb": grown_verb,
                    "scope": "personal",
                    "strategy": grown_name,
                })
                # nexus-93cc6 D2: generalize the match text BEFORE the save —
                # a grown plan whose match_text is only its verbatim question
                # matches paraphrases at 62.5%; a generalized description +
                # exemplars measured +17pp with zero precision cost (T2
                # [23880]/[23881]). Fail-soft by contract: any generalizer
                # failure yields None and the save proceeds exactly as today.
                grown_match_description = await _generalize_grown_match_description(
                    question=question, plan_json=best.plan_json,
                )
                # nexus-j5geq: route through daemon (eliminates second WAL writer).
                _grow_scope_tags = scope or None
                # RDR-232 Phase 2 (nexus-jypmj.2.1, .2.3): record the grown plan's answer kind with grown
                # provenance. A kind is recorded only when the request route that produced the plan was
                # known: the route is the request's RequestCoverage (its kind and how it was decided). An
                # unknown kind, or a kind whose decision is "unknown", records the plan as unknown.
                from nexus.plans.answer_kind import grown_plan_json  # noqa: PLC0415 — deferred, rare/branch-local

                _grow_plan_json = grown_plan_json(
                    best.plan_json,
                    route_kind=_request_coverage.answer_kind,
                    route_source=_request_coverage.kind_decision,
                )
                _grow_project = project_name
                def _do_grow(db):
                    gid = db.plans.save_plan(
                        query=question,
                        plan_json=_grow_plan_json,
                        outcome="success",
                        tags="ad-hoc,grown",
                        project=_grow_project,
                        ttl=ttl_days,
                        scope="personal",
                        scope_tags=_grow_scope_tags,
                        verb=grown_verb,
                        name=grown_name,
                        dimensions=grown_dimensions,
                        match_description=grown_match_description,
                    )
                    # Feed the new plan into the T1 cosine cache so the next
                    # paraphrase can match without a SessionStart re-populate.
                    try:
                        cache = get_t1_plan_cache()
                        if cache is not None:
                            row = db.plans.get_plan(gid)
                            if row:
                                cache.upsert(row)
                    except Exception:  # noqa: BLE001 — best-effort path; failure logged via log.debug, must not crash caller
                        _log.debug("plan_grow_cache_upsert_failed", exc_info=True)
                    return gid
                grown_id = _t2_index_write(_do_grow)
                if isinstance(grown_id, int) and grown_id > 0:
                    _saved_grown_plan_id = grown_id
                _log.info(
                    "plan_grow_saved",
                    plan_id=grown_id,
                    ttl_days=ttl_days,
                    project=project_name,
                )
            except Exception as exc:  # noqa: BLE001 — boundary catch; failure surfaced via log.warning, must not crash caller
                _log.warning("plan_grow_save_failed", error=str(exc))

    # RDR-200 (nexus-4e75w.5): a continuation handoff, when one applies,
    # already returned early from the block above — Step 6 below only
    # ever records a genuine headless run (continuation False/None, a
    # non-handoff-eligible cut, or go-live not armed). A call whose envelope
    # could not be produced recorded its prefix run in the block above.

    # ── Step 6: record run + outcome ─────────────────────────────────────
    try:
        # nexus-m20mf P2 (critique [24578] fix) / RDR-203 P1: the whole
        # _nx_answer_record_complete call -- including its real
        # db.telemetry.record_nx_answer_run POST and the plan
        # outcome-counter bump -- runs INSIDE the closure, not just a
        # `lambda db: db.telemetry` attribute resolution. Residual,
        # documented rather than silently accepted: the choke point's
        # run-record half has its OWN internal
        # `except Exception: _warn_telemetry_drop(...)` around the POST
        # (deliberate: "best-effort telemetry, must not crash caller",
        # and the same choke point is called from several OTHER sites
        # whose `with _t2_ctx()` vs `_t2_index_write` closure choice this
        # bead leaves untouched, residual 5), so a connectivity error
        # there is still swallowed before
        # _service_t2_write_locked's classifier can see it -- eviction
        # will not trigger from a failure at this specific site.
        # Removing that internal swallow would need auditing every other
        # call site of the choke point, out of scope here.
        #
        # RDR-203 P1 residual 4/8: this is the merge site for the
        # (success outcome, Step-6 record) pair — see the comment above
        # the plan-grow block for why the outcome bump moves here rather
        # than the record moving earlier. The wire-visible effect is the
        # POST order: today outcome fires before grow and record fires
        # after; the choke point posts record then outcome, both here.
        _t2_index_write(
            lambda db: _nx_answer_record_complete(
                db, question=question, plan_id=best.plan_id,
                matched_confidence=best.confidence, step_count=len(result.steps),
                final_text=final_text[:2000], answer_text=final_text, step_records=_result_step_records,
                duration_ms=elapsed_ms, trace=trace, success=True,
                composite_supported_at_start=composite_supported_at_start,
                early_bump_fired=early_bump_fired,
                out_of_step_cost_usd=_out_of_step_cost_usd(_out_of_step_usage_sink),
                run_summary=_run_summary,
            ),
            op="record_run",
        )
    except Exception:  # noqa: BLE001 — graceful degradation; fallback value used, must not crash caller
        pass

    return _result(
        final_text,
        plan_id=best.plan_id or _saved_grown_plan_id,
        step_count=len(result.steps),
        chunks=envelope_chunks if structured else None,
        step_records=_result_step_records,
    )


# HISTORY (RDR-200). The nx_answer_runs log is append-only by doctrine —
# this writes a SECOND row carrying the same continuation_id in its own
# marker line, never touches the original handoff row; the two are paired
# at READ time by matching the id embedded in both markers' final_text and
# excluded from the run split entirely (never double-counts a run). Writes
# through the same telemetry route nx_answer itself uses — no schema change.
@mcp.tool(
    title="Report Continuation Completion",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
async def nx_answer_report(
    continuation_id: Annotated[str, Field(
        description=(
            "The id from the continuation.continuation_id field of the "
            "envelope nx_answer returned (or, in text mode, the id named in "
            "the rendered instruction's final line). Required — a report "
            "with no id cannot be paired."
        ),
    )],
    ok: Annotated[bool, Field(description="Whether the reduction completed successfully.")],
    final_text_excerpt: Annotated[str, Field(
        description="Accepted for compatibility and never stored: the report cannot tell whether the nx_answer run had trace=False.",
    )] = "",
) -> dict:
    """Report that an `nx_answer` continuation handoff was completed by the caller.

    Call this after finishing the reduction `nx_answer` handed off with
    `continuation=True`; it lets `nx answer-runs` report an honest
    unreported rate instead of treating every un-paired handoff as a
    silent failure. Best-effort: returns `{ok, recorded, continuation_id}`,
    or `{ok: False, recorded: False, error}` as an error result if the write
    itself failed.
    """
    # nexus-i9bzg: the excerpt is caller text, and every nx_answer arm
    # redacts caller text under trace=False. The handoff row of such a run is
    # itself "[redacted]", so nothing here can learn the run's trace setting:
    # the row keeps the marker only. No reader uses more than the marker.
    del final_text_excerpt
    final_text = (
        f"{NX_ANSWER_CONTINUATION_REPORT_MARKER_PREFIX} "
        f"continuation_id={continuation_id} ok={ok}]"
    )
    try:
        with _t2_ctx() as db:
            _report_question = f"nx_answer_report({continuation_id})"
            # RDR-232 Phase 3 (nexus-jypmj.3.5): the report row carries a minimal summary under the same
            # capability rule as every other /record path. The tool's own return shape is unchanged, so no
            # readback is asked for here.
            _report_summary = _nx_answer_report_summary(db.telemetry, ok=ok)
            _report_extra: dict[str, Any] = (
                {"run_summary": _report_summary, "created_at": _utc_now_iso()} if _report_summary is not None else {}
            )
            db.telemetry.record_nx_answer_run(
                question=_report_question,
                plan_id=None,
                matched_confidence=None,
                step_count=0,
                final_text=final_text[:2000],
                cost_usd=None,
                duration_ms=0,
                steps=None,
                **_report_extra,
            )
    except Exception as exc:  # noqa: BLE001 — best-effort telemetry, must not crash caller
        _warn_telemetry_drop("nx_answer_runs", exc)
        return _fail({"ok": False, "recorded": False, "continuation_id": continuation_id, "error": str(exc)})
    return {"ok": True, "recorded": True, "continuation_id": continuation_id}


# HISTORY (RDR-080 P3, replaces the knowledge-tidier agent; nexus-mawqw
# Fix A). Retrieves and hydrates matching entries server-side (one
# semantic search pass), inlines them into the prompt, then dispatches a
# TOOL-FREE claude -p to identify duplicates, contradictions, and outdated
# entries — the child can never trip the MCP-server-approval gate since it
# has no tools (the old prompt claimed store_put access the child never
# had).
@mcp.tool(
    title="Consolidate Knowledge Topic",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
@bound_to("nx_tidy")
async def nx_tidy(
    topic: Annotated[str, Field(description="The knowledge topic to consolidate (e.g. \"embedding quotas\").")],
    collection: Annotated[str, Field(
        description=(
            "T3 collection to search. \"knowledge\" (default) means every live "
            "knowledge__* collection, as in search/query; a bare subject name "
            "resolves like store_put's."
        ),
    )] = "knowledge",
    timeout: Annotated[float, Field(
        description="Subprocess timeout in seconds. Default 600s handles heavy LLM-only reasoning over a large inlined corpus.",
    )] = 600.0,
) -> str:
    """Find duplicate, contradictory, or outdated T3 knowledge entries on one topic.

    Read-only: reports a consolidated summary plus suggested actions, and
    performs no writes itself.

    Constraints:
    - Retrieval is one semantic-search pass capped at a fixed entry count;
      it does not expand the query or chase related terms. Best suited to
      note-shaped collections (roughly one chunk per entry). A hit cap is
      stated explicitly in the summary, never silently truncated.
    """
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time

    schema = {
        "type": "object",
        "required": ["summary", "actions"],
        "properties": {
            "summary": {"type": "string"},
            "actions": {"type": "array", "items": {"type": "object"}},
        },
    }
    # nexus-mawqw / Fix A: pre-fetch the entries server-side and inline
    # them. The child claude -p then consolidates LLM-only with NO tools,
    # so it can never trip the post-CC-2.1.162 MCP-server-approval gate.
    sensitivity = _sensitivity.read_sensitivity()  # RDR-243 Phase 2: once, on this thread; the prefetch takes it as an argument
    entries_block, n_entries, prefetch_reason, genuine_miss, withheld = _tidy_prefetch(
        topic, collection, sensitivity=sensitivity,
    )
    capped = n_entries >= _TIDY_MAX_ENTRIES
    if capped:
        import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path
        structlog.get_logger().info(
            "tidy_prefetch_capped",
            topic=topic, collection=collection, cap=_TIDY_MAX_ENTRIES,
        )
    if n_entries:
        entries_section = (
            f"\n\nHere are the {n_entries} retrieved entries to consolidate. "
            "Work ONLY from these entries; do NOT call any tools.\n\n"
            # nexus-c0sdc: without this the child reads a display ellipsis as
            # evidence the stored entry is corrupt and recommends re-ingesting
            # perfectly healthy documents.
            "An entry whose header says TRUNCATED FOR DISPLAY was shortened by "
            "the retrieval layer to fit this prompt. That is a DISPLAY LIMIT, "
            "never a data defect: the stored entry is intact. Do NOT report "
            "such an entry as truncated, corrupt, or cut off, and do NOT "
            "recommend re-ingesting it. Judge only the content you can see.\n\n"
            f"{entries_block}"
        )
    elif genuine_miss:
        entries_section = (
            "\n\nNo matching entries were retrieved from the collection "
            f"({prefetch_reason}). Report that there is nothing to consolidate. "
            "Do NOT call any tools."
        )
    else:
        # nexus-1obui: retrieval did not merely come back empty, it came back
        # BROKEN (threshold drop, search failure, hydration failure). Reporting
        # that as "nothing to consolidate" is the false-absence bug this bead
        # closes: an operator who trusts it writes the duplicate entry that
        # tidy exists to prevent. Say what actually happened instead.
        entries_section = (
            "\n\nRetrieval did NOT complete, so the collection's contents are "
            f"UNKNOWN — {prefetch_reason}. State plainly that this is a "
            "RETRIEVAL FAILURE and that no conclusion about duplicates or "
            "contradictions can be drawn. Do NOT say there is nothing to "
            "consolidate, and do NOT call any tools."
        )
    prompt = (
        "You are the `tidy` knowledge consolidation operator. You have NO "
        "tools available — all input is provided inline below. Identify "
        "duplicates, contradictions, and outdated entries among the provided "
        "entries, then produce a consolidated summary plus a list of "
        "suggested actions.\n\n"
        f"Consolidate knowledge entries about '{topic}' in collection "
        f"'{collection}'."
        f"{entries_section}"
    )
    payload = await claude_dispatch(prompt, schema, timeout=timeout, model=_pin_default_model(None))

    summary = payload.get("summary", "") if isinstance(payload, dict) else str(payload)
    actions = payload.get("actions", []) if isinstance(payload, dict) else []
    lines = [summary]
    if actions:
        lines.append(f"\n{len(actions)} action(s) suggested.")
    if capped:
        lines.append(
            f"\nNote: retrieval was capped at {_TIDY_MAX_ENTRIES} entries; "
            "the collection may contain additional matching content not seen "
            "by this consolidation pass."
        )
    if sensitivity == "exclude":
        # RDR-243 Phase 2 (census row 15): the summary says what was kept from the model. The engine's own filter
        # runs first and is not counted; this is the catalog check's count of matched entries it removed.
        lines.append(
            f"\nSensitive entries withheld from this pass: {withheld} (counted after the engine's own filter)."
        )
    if prefetch_reason and not genuine_miss:
        # Belt and braces: the child is instructed to report this, but the
        # tool's own return value must not depend on the model complying.
        lines.append(f"\nRETRIEVAL FAILURE — {prefetch_reason}")
    return "\n".join(lines)


# HISTORY (RDR-080 P3, replaces the plan-enricher agent). Requests below
# the 300s floor are clamped upward (nexus-7sbf) to prevent agent overrides
# from re-introducing false-positive timeouts; a structlog warning is
# emitted when clamping occurs.
@mcp.tool(
    title="Enrich Bead Context",
    annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    structured_output=False,
)
@bound_to("nx_enrich_beads")
async def nx_enrich_beads(
    bead_description: Annotated[str, Field(description="The bead's title and description to enrich.")],
    context: Annotated[str, Field(description="Optional additional context (e.g. audit findings).")] = "",
    timeout: Annotated[float, Field(
        description="Subprocess timeout in seconds. Default 300s; requests below a 300s floor are clamped up.",
    )] = 300.0,
) -> str:
    """Enrich a bead description with codebase execution context, via an LLM subprocess.

    Spawns a subprocess that searches the codebase for relevant file
    paths, code patterns, constraints, and test commands, then returns
    enriched markdown for the bead's description field.
    """
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time

    timeout = _clamp_subagent_timeout(timeout, "nx_enrich_beads")
    mcp_servers, allowed_tools = _subprocess_tool_grant()

    schema = {
        "type": "object",
        "required": ["enriched_description"],
        "properties": {
            "enriched_description": {"type": "string"},
            "key_files": {"type": "array", "items": {"type": "string"}},
            "test_commands": {"type": "array", "items": {"type": "string"}},
            "constraints": {"type": "array", "items": {"type": "string"}},
        },
    }
    prompt = (
        "You are the `enrich` bead enrichment operator. You have access "
        "to nx MCP tools (search, query) for codebase exploration. "
        "Analyze the bead description, search the codebase for relevant "
        "files, symbols, and patterns, then produce enriched markdown with "
        "key_files, test_commands, and constraints.\n\n"
        f"Enrich this bead with execution context:\n\n{bead_description}"
    )
    if context:
        prompt += f"\n\nAdditional context:\n{context}"

    payload = await claude_dispatch(
        prompt, schema, timeout=timeout,
        mcp_servers=mcp_servers, allowed_tools=allowed_tools,
        model=_pin_default_model(None),
    )
    return (
        payload.get("enriched_description", "")
        if isinstance(payload, dict) else str(payload)
    )


# HISTORY (RDR-080 P3, replaces the plan-auditor agent). Findings are
# classified and the loop terminates by construction (nexus-ll7zm): only a
# BLOCKS-PLANNING finding (would build the wrong thing, or can't execute as
# sequenced) can produce a NOT READY verdict; from round 3 onward NO
# verdict blocks — everything found becomes a residual to carry into
# implementation. The rules live in nexus.plans.audit_rounds and are
# enforced in Python, not requested in the prompt, because the failure
# this closes was a defect-finder being asked to judge when to stop
# finding defects (origin: a five-round audit loop against a real plan
# whose rounds 3-5 refined hypothetical CI semantics for a release cut
# that had never been performed). Timeout floor clamping is nexus-7sbf,
# same rationale as `nx_enrich_beads`.
@mcp.tool(
    title="Audit Plan Correctness",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
@bound_to("nx_plan_audit")
async def nx_plan_audit(
    plan_json: Annotated[str, Field(description="The plan to audit (JSON string or free-text description).")],
    context: Annotated[str, Field(description="Optional additional context (e.g. an RDR reference).")] = "",
    timeout: Annotated[float, Field(
        description="Subprocess timeout in seconds. Default 600s; requests below a 300s floor are clamped up.",
    )] = 600.0,
    round_number: Annotated[int, Field(
        description=(
            "Which audit round this is for THIS plan, counted by the caller "
            "(the tool is stateless). Leaving it at 1 forever reproduces the "
            "unterminated loop."
        ),
    )] = 1,
    budget_rounds: Annotated[int, Field(
        description=(
            "The effort budget the plan author declared up front. 0 means "
            "unstated. May only TIGHTEN the round cap, never widen it."
        ),
    )] = 0,
) -> str:
    """Audit a plan's file paths, dependencies, and assumptions against the codebase, via an LLM subprocess.

    Returns a human-readable verdict with blocking findings and residuals
    shown separately; residuals carry a recording instruction for the
    caller.

    Constraints:
    - Pass `round_number` (the tool has no memory between calls); from
      round 3 onward no finding can block, only accumulate as a residual.
    - `budget_rounds` can only lower the round cap below 3, never raise it.
    """
    from nexus.operators.dispatch import claude_dispatch  # noqa: PLC0415 — rare/branch-local path; operator dispatch deferred to call time
    from nexus.plans.audit_rounds import (  # noqa: PLC0415 — branch-local, keeps MCP import graph flat
        BLOCKS_PLANNING,
        CLASSIFICATION_PROMPT,
        VALID_CLASSIFICATIONS,
        render_audit_report,
        resolve_verdict,
        round_prompt,
    )

    timeout = _clamp_subagent_timeout(timeout, "nx_plan_audit")
    mcp_servers, allowed_tools = _subprocess_tool_grant()

    schema = {
        "type": "object",
        "required": ["verdict", "findings", "summary"],
        "properties": {
            "verdict": {"type": "string"},
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["classification"],
                    "properties": {
                        "severity": {"type": "string"},
                        "title": {"type": "string"},
                        "classification": {
                            "type": "string",
                            "enum": list(VALID_CLASSIFICATIONS),
                        },
                    },
                },
            },
            "summary": {"type": "string"},
        },
    }
    prompt = (
        "You are the `audit` plan validation operator. You have access "
        "to nx MCP tools (search, query) for codebase verification. "
        "Parse the plan, verify file paths exist, check dependency ordering, "
        "identify gaps or incorrect assumptions, then emit a structured verdict.\n\n"
        f"{round_prompt(round_number, budget_rounds)}\n\n"
        f"{CLASSIFICATION_PROMPT}\n\n"
        f"Audit this plan for correctness and codebase alignment:\n\n{plan_json}"
    )
    if context:
        prompt += f"\n\nContext:\n{context}"

    payload = await claude_dispatch(
        prompt, schema, timeout=timeout,
        mcp_servers=mcp_servers, allowed_tools=allowed_tools,
        model=_pin_default_model(None),
    )
    if isinstance(payload, dict):
        findings = payload.get("findings", [])
        if not isinstance(findings, list):
            # A malformed container must never read as a clean audit
            # (e.g. the timeout-drain partial-JSON path can hand back a
            # non-list). Synthesize a blocking finding instead of
            # emptying: same conservative direction as the per-finding
            # unclassified default.
            findings = [
                {
                    "classification": BLOCKS_PLANNING,
                    "severity": "error",
                    "title": (
                        "audit payload malformed: findings was "
                        f"{type(findings).__name__}, not a list — re-run "
                        "the audit; do not treat this round as clean"
                    ),
                }
            ]
        verdict, blocking, residual, reason = resolve_verdict(
            findings, round_number=round_number, budget_rounds=budget_rounds
        )
        _log.info(
            "nx_plan_audit_verdict",
            verdict=verdict,
            round_number=round_number,
            budget_rounds=budget_rounds,
            blocking_count=len(blocking),
            residual_count=len(residual),
            cap_converted=bool(reason),
        )
        return render_audit_report(
            verdict,
            blocking,
            residual,
            summary=payload.get("summary", ""),
            reason=reason,
            round_number=round_number,
        )
    return str(payload)


# HISTORY (RDR-126 §4). Removes BOTH OS autostart units — the storage-
# service unit, and any legacy com.nexus.t2 unit left behind by an install
# that predates the T2 daemon's retirement (nexus-i711w Stage 2 sub-stage
# B) — even though the T2 daemon this tool was originally written for no
# longer exists and nothing installs its unit any more; removing a stale
# one is why the removal half survives. There is likewise no first-run
# daemon auto-install left to undo.
@mcp.tool(
    title="Uninstall Nexus Daemon",
    annotations={"destructiveHint": True, "idempotentHint": True},
    structured_output=False,
)
def daemon_uninstall(
    confirm: Annotated[bool, Field(
        description="Must be true to actually remove anything. False (default) only describes what would be removed.",
    )] = False,
    remove_data: Annotated[bool, Field(
        description=(
            "When true (and confirm=true), ALSO deletes everything under the "
            "nexus CONFIG directory (~/.config/nexus/, or NEXUS_CONFIG_DIR), "
            "including the bundled Postgres cluster: every T3 chunk (all "
            "indexed code, docs, rdr and knowledge collections), T1, tuples "
            "and identities, plus notes, plans and the catalog. It also "
            "deletes the model cache (~/.cache/nexus/). Irreversible."
        ),
    )] = False,
) -> str:
    """Stop the nexus storage stack and remove its OS-level autostart units.

    Destructive and irreversible with `remove_data=True`; by default
    (`confirm=False`) this only describes what would be removed and does
    nothing.

    Returns a status message naming what was removed, or the dry-run
    description when `confirm=False`.

    Constraints:
    - Nothing is removed until `confirm=True`.
    - `confirm=True` also stops the background workers the stack stop leaves
      running (aspect workers, a topic labeling run, MinerU when nexus
      started it), found from their leases and pid files.
    - `remove_data=True` removes `~/.cache/nexus/` (the ONNX model cache)
      only after the stack is confirmed stopped, and never a model root set
      with `NX_ONNX_MODEL_DIR` outside it.
    - On Windows, `remove_data=True` also removes the `onnxruntime-java<n>`
      directories the engine's last run left in the temp directory (`TMP`,
      else `TEMP`), after the same confirmed stop.
    - `remove_data=True` does NOT touch `~/.local/share/nexus/` (the
      fastembed cache, and any relic Chroma directory from a pre-PG
      install) — remove that separately for a full wipe.
    """
    from nexus.daemon import installer  # noqa: PLC0415 — circular-dep avoidance (lifecycle module imports mcp at top)

    report = installer.uninstall_daemon(confirm=confirm, remove_data=remove_data)
    lines = [report.message]
    if report.warnings:
        lines.append("Warnings:")
        lines.extend(f"  - {w}" for w in report.warnings)
    return "\n".join(lines)


# ── Setup (RDR-228 Phase 2 Step 3) ────────────────────────────────────────────
#
# Registered ALWAYS, with the same names, arguments and descriptions as the
# plugin's stand-in server (conexus/launch/nx_standin.py): the stand-in is what
# the application connects to when there is no CLI, this server when there is, and
# a model that learned the tools from one must find them unchanged on the other.
# ``tests/mcp/test_setup_tools.py`` pins the two equal. The tools start the setup
# process (``NX_SETUP_SCRIPT``) and read its answer; see ``nexus.mcp.setup_tools``.
# Neither is auto-approved (``nexus.hooks.auto_approve``). ``mode`` is a plain
# string, not an enum, so a mode that is not offered gets the same sentence from both
# servers instead of a schema validation message.
@mcp.tool(
    title=_setup_tools.SETUP_TITLE,
    description=_setup_tools.SETUP_DESCRIPTION,
    structured_output=False,  # no annotations on any host but Codex (codex_profile.CODEX_ANNOTATIONS)
)
async def setup(
    mode: Annotated[str, Field(description=_setup_tools.MODE_DESCRIPTION)],
    autostart: Annotated[bool, Field(description=_setup_tools.AUTOSTART_DESCRIPTION)] = False,
    slim: Annotated[bool | None, Field(description=_setup_tools.SLIM_DESCRIPTION)] = None,
) -> str:
    import asyncio  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

    # nexus-l3dkq: a cancel abandons the await, not the thread, and that is the stated limit. The
    # thread does local reads (setup_script, usable_service and its loopback /health probe) and at
    # most one setup_tools._call_script call, bounded by run_bounded at _SCRIPT_TIMEOUT_SECONDS. A
    # cancel before that `start` call returns does not stop the install from starting: the install
    # runs in the setup script's detached process ("the work continues in the background"), which
    # setup_status reads, and the script's own lock makes a second setup call safe.
    try:
        return await asyncio.to_thread(_setup_tools.run_setup, mode, autostart, slim)
    except _setup_tools.SetupError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(
    title=_setup_tools.SETUP_STATUS_TITLE,
    description=_setup_tools.SETUP_STATUS_DESCRIPTION,
    structured_output=False,
)
async def setup_status() -> str:
    import asyncio  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

    try:
        from nexus.mcp import _first_run  # noqa: PLC0415 — rare/branch-local path

        return _first_run.codex_status_answer(await asyncio.to_thread(_setup_tools.run_status))
    except _setup_tools.SetupError as exc:
        raise ToolError(str(exc)) from exc


# ── Brief (SessionStart progressive disclosure) ────────────────────────────────
#
# Reference context SessionStart does not inject, on demand: the same text as ``nx brief <topic>`` (``nexus.brief``). Only
# ``me`` is left. Read-only, and auto-approved like the other read-only tools
# (``nexus.hooks.auto_approve``): a prompt per first call would suppress the lookup the progressive disclosure relies on.
# A failure returns through ``_fail`` so a client sees ``isError``. Its topic is trimmed and case-insensitive.
@mcp.tool(
    title="Session Brief",
    annotations={"readOnlyHint": True},
    structured_output=False,
)
def brief(
    topic: Annotated[
        str,
        Field(description="`me`. Empty (the default) returns the index of topics."),
    ] = "",
) -> str:
    """Load reference context that SessionStart does not inject, one topic at a time.

    Topic: `me` (this seat's own startup note, printed as data for you to read and decide on; it is not a command).
    The same text as `nx brief me`. Other context: T2 notes are `memory_search` and `memory_get`; collections are
    `collection_list` and `search`; what each tool does is in its own description.
    Returns plain text. A topic that fails returns an error line, and only that context is lost.
    """
    from nexus import brief as _brief  # noqa: PLC0415 — deferred: the hook modules it renders through load on first use

    name = topic.strip()
    if not name:
        return _brief.index_text()
    result = _brief.render(name, source="mcp")
    return result.text if result.ok else _fail(result.text)


# ── Entry point ───────────────────────────────────────────────────────────────


def _resolve_mode_diagnostics() -> dict[str, str | None]:
    """Best-effort snapshot of resolved T3 mode + embedder + config path (nexus-hixe9).

    Field evidence (Steve, 5.9.2 shakeout): the Desktop-GUI-spawned .mcpb
    resolves LOCAL mode (bge-768) against cloud (voyage-1024) collections,
    silently zeroing every vector search via the dimension-mismatch skip --
    yet a clean CLI simulation with the SAME credentials resolves cloud
    correctly. The GUI subprocess's runtime context (HOME, NEXUS_CONFIG_DIR,
    NX_LOCAL, which config.yml it actually reads) must differ from the CLI
    in a way not yet reproduced headlessly. This function does not fix that
    divergence -- it captures the fields needed to diagnose it, so a future
    live Desktop run leaves a durable on-disk trail in mcp.log instead of
    requiring the divergence to be reproduced first.

    nexus-smd1k (substantive-critic finding): ``is_local_mode()`` has FOUR
    decision branches since RDR-188 P3.1 (explicit ``NX_LOCAL``,
    ``service_url`` presence, ``pg_credentials`` presence, legacy
    chroma-key fallback) — per the bead's own CLI-vs-GUI divergence
    evidence, the likely root cause sits below branch 1.
    ``service_url_found``/``pg_credentials_found``/``chroma_key_found``
    evidence what each branch actually saw, as booleans ONLY — never the
    credential values. ``voyage_key_found`` is retained as INFORMATIONAL
    (nexus-9o6y2.16): since RDR-188 the voyage key has ZERO mode
    influence — it is engine-bootstrap/migration material; the boolean
    stays because a divergence report that shows it TRUE while mode
    flips would immediately falsify a suspected key-inference regression.

    Never raises: a diagnostic must not block MCP startup. On resolution
    failure returns ``{"mode": "unknown", "error": str(exc)}``.
    """
    try:
        from nexus.config import get_credential, is_local_mode, load_config, nexus_config_dir  # noqa: PLC0415 — deferred, rare/branch-local path

        local = is_local_mode()
        local_embedder = None
        if local:
            from nexus.db.local_ef import local_model_token  # noqa: PLC0415 — deferred, avoids a config.py<->local_ef.py import cycle

            local_embedder = local_model_token()
        return {
            "mode": "local" if local else "cloud",
            "local_embedder": local_embedder,
            "config_dir": str(nexus_config_dir()),
            "home": _os.environ.get("HOME", ""),
            "nx_local_env": _os.environ.get("NX_LOCAL", ""),
            "mode_record": str(
                (load_config().get("install", {}) or {}).get("mode", "") or ""
            ) or None,
            "service_url_found": bool(get_credential("service_url")),
            "pg_credentials_found": (nexus_config_dir() / "pg_credentials").is_file(),
            # Informational only — zero mode influence since RDR-188 P3.1.
            "voyage_key_found": bool(get_credential("voyage_api_key")),
        }
    except Exception as exc:  # noqa: BLE001 — diagnostic-only, must never block startup
        return {"mode": "unknown", "error": str(exc)}


#: The tools Claude Code loads eagerly (nexus-fbtyl). Claude Code reads
#: ``_meta["anthropic/alwaysLoad"]`` on each entry of ``tools/list``; a tool
#: flagged ``True`` has its schema in the first request and every other tool
#: is found through tool search. Measured on Claude Code 2.1.300 (T2
#: ``nexus/nexus-tools-eager-vs-deferred-ab-2026-10-14``): these eight matched
#: an all-eager server on tool choice and success with a 41% smaller first
#: request, while an all-deferred server lost the memory tasks.
#:
#: This only works while ``conexus/.mcp.json`` carries NO server-level
#: ``alwaysLoad`` key for ``nexus``: ``false`` overrides every flag below and
#: defers all tools. Pinned by ``tests/test_mcp_always_load.py``.
ALWAYS_LOAD_TOOLS: frozenset[str] = frozenset(
    {
        "search",
        "query",
        "memory_get",
        "memory_put",
        "memory_search",
        "scratch",
        "store_get",
        "store_put",
    }
)

_ALWAYS_LOAD_META_KEY = "anthropic/alwaysLoad"


def _apply_always_load(server: MCPServer, names: frozenset[str]) -> None:
    """Flag each tool in *names* ``alwaysLoad`` in its wire ``_meta``.

    Runs once, after every ``@mcp.tool()`` has registered. A name that is not
    a registered tool raises: a renamed core tool must fail at import, not
    silently drop out of the eager set.
    """
    tools = {t.name: t for t in server._tool_manager.list_tools()}
    missing = sorted(names - tools.keys())
    if missing:
        raise RuntimeError(f"ALWAYS_LOAD_TOOLS names unregistered tools: {missing}")
    for name in names:
        tool = tools[name]
        tool.meta = {**(tool.meta or {}), _ALWAYS_LOAD_META_KEY: True}


_apply_always_load(mcp, ALWAYS_LOAD_TOOLS)
from nexus.mcp.ci_push_claim import register_if_codex as _register_ci_push_claim  # noqa: E402 — Codex-only tool, before the profile shrinks specs

from nexus.mcp.ci_owner_ack import register_if_codex as _register_ci_owner_ack  # noqa: E402 — Codex-only tool, before the profile shrinks specs

_register_ci_push_claim(mcp)  # NX_MCP_HOST=codex only: a thread claims the push it made (nexus-o5x5r)
_register_ci_owner_ack(mcp)  # NX_MCP_HOST=codex only: a mail-woken thread acks the red it owns on the board (nexus-gpuil)
from nexus.mcp.codex_profile import apply_if_codex as _apply_codex_profile  # noqa: E402 — after every tool is registered

_apply_codex_profile(mcp)  # NX_MCP_HOST=codex: the tool set and spec sizes Codex's agent-plugin budget allows


def main():
    # nexus-jg99b: on Windows, take the stdio protocol off fd 0 before anything
    # can load a DLL that inspects stdin (OpenBLAS hangs under the loader lock
    # while the transport's read is pending). A no-op elsewhere; never raises.
    from nexus.mcp._win_stdin import isolate_stdin  # noqa: PLC0415 — entry-point only

    _stdin_isolation = isolate_stdin()

    # nexus-4xgfy (critique 38b7db3d C1): the dominant post-upgrade path is
    # a Claude session spawning THIS process with no bare `nx` invocation in
    # between — the finish trigger must fire here too. It is not report-only:
    # the finish pass stops stale worker processes it can respawn (the aspect
    # worker, MinerU), names the rest for a person, and can repair PG grants.
    # It never installs or restarts the engine or the storage service from here
    # (engine_report_only, P0 nexus-f3yqd): a Claude session starting must not
    # bounce the engine under the person's feet. It consumes the version stamp,
    # so a stale engine then waits for `nx upgrade`; `nx doctor` names it.
    try:
        from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred import
        from nexus.upgrade_finish import check_version_transition  # noqa: PLC0415 — deferred import

        _summary = check_version_transition(nexus_config_dir(), engine_report_only=True)
        if _summary:
            import structlog as _sl  # noqa: PLC0415 — deferred import

            _sl.get_logger(__name__).info("upgrade_finish", summary=_summary)
    except Exception:  # noqa: BLE001 — the trigger must never break server startup
        pass

    """Run the core MCP server on stdio transport.

    Lifecycle logging: emits ``mcp_server_starting``,
    ``mcp_server_stopping``, and ``mcp_server_crashed`` events to
    ``<config>/logs/mcp.log``. Without these, a silent crash leaves
    no on-disk trace and makes diagnosis dependent on Claude Code's
    captured stderr (which is not surfaced through any user-visible
    path).
    """
    import atexit  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site
    import os  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site
    import signal  # noqa: PLC0415 — rare/branch-local path; stdlib import deferred to call site

    import structlog  # noqa: PLC0415 — branch-local logging in fallback/best-effort path

    from nexus.logging_setup import configure_logging  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
    from nexus.mcp._first_run import (  # noqa: PLC0415 — circular-dep avoidance (mcp package import deferred)
        apply_embedder_notice,
        apply_setup_notice,
    )
    from nexus.mcp_infra import check_version_compatibility  # noqa: PLC0415 — circular-dep avoidance (mcp package import deferred)

    configure_logging("mcp")
    log = structlog.get_logger("nexus.mcp.core")
    if _stdin_isolation.step != "not-windows":
        (log.info if _stdin_isolation.isolated else log.warning)(
            "mcp_stdin_isolation",
            server="nx-mcp",
            isolated=_stdin_isolation.isolated,
            step=_stdin_isolation.step,
            error=_stdin_isolation.error,
        )

    # Report the import-time SDK patching NOW, because now is the first moment
    # a handler exists to receive it. Without this the statuses are computed
    # and dropped, and "is the patch live in this process?" stays an audit
    # rather than a grep (nexus-dgvsz).
    from nexus.mcp._sdk_patches import report_sdk_patches  # noqa: PLC0415 — deferred, entry-point only

    report_sdk_patches(log, _SDK_PATCH_RESULTS, server="nx-mcp", pid=os.getpid())

    log.info(
        "mcp_server_starting",
        server="nx-mcp",
        transport="stdio",
        pid=os.getpid(),
        ppid=os.getppid(),
    )
    # nexus-hixe9: durable on-disk trail of resolved mode/embedder/config
    # path for diagnosing runtime-context divergence between a GUI-spawned
    # .mcpb and a CLI simulation with the same credentials. See
    # _resolve_mode_diagnostics' docstring for the field evidence.
    log.info("mcp_server_mode_resolved", **_resolve_mode_diagnostics())
    # NO first-run daemon install here: RDR-126 P2's ensure_installed_and_running
    # installed the T2 daemon's autostart unit and started it, and both retired
    # with the daemon (nexus-i711w Stage 2 sub-stage B). It had already stopped
    # firing on any service-backed install (RDR-176 Phase 1), so nothing that ran
    # here still runs.
    # NO first-run banner here either: the RDR-126 §3 banner (instructions
    # injection + content-prepend fallback) was DELETED at nexus-37jha — it had
    # been producer-less since the deletion above, so both calls that used to
    # sit here were a no-op every boot. See nexus/mcp/_first_run.py's module
    # docstring for the supersession record.
    # nexus-g6vb4 (GH #1414): staleness self-detection — an in-place
    # `uv tool upgrade` replaces site-packages under this live process;
    # the first deferred import then fails with an opaque ImportError.
    # The hook warn-logs once and decorates import-shaped failures with
    # a "stale MCP host — restart" note. Never refuses a call; best-effort,
    # never blocks boot.
    # nexus-utpuw.12 / design point 6: one readlink at spawn. A shim-launched
    # process is silent by construction (the shim execs the generation the
    # pointer names); this fires only when something BYPASSED the shim and
    # bound to a generation that is no longer current. Informational —
    # the tree it is running is intact and converges at the next spawn.
    from nexus.upgrade_finish import spawn_tripwire  # noqa: PLC0415 — deferred import

    spawn_tripwire()
    from nexus.mcp._stale_host import install_stale_host_hook  # noqa: PLC0415 — circular-dep avoidance (mcp package import deferred)

    install_stale_host_hook(mcp)
    # RDR-243 Phase 2 Step 2.5 (nexus-rfvyy.7.10): a server a dispatched `claude -p` child launched carries
    # NX_SENSITIVITY_POSTURE=llm_bound; every tools/call then runs inside the sensitivity scope. A no-op otherwise.
    from nexus.mcp._sensitivity_posture import install_sensitivity_posture_hook  # noqa: PLC0415 — entry-point only

    install_sensitivity_posture_hook(mcp)
    # RDR-268: under NX_MCP_HOST=codex each tools/call is served under the identity of its client thread (_meta.threadId).
    from nexus.mcp.thread_identity import install_if_codex as _install_thread_identity  # noqa: PLC0415 — entry-point only

    _install_thread_identity(mcp)
    from nexus.mcp.client_workspace import install_if_codex as _install_client_workspace  # noqa: PLC0415 — entry-point only

    _install_client_workspace(mcp)
    # RDR-144 P5b: surface the embedder advisory to plugin/Desktop/Cowork-first
    # users who never run the Claude Code SessionStart hook. The MCP server
    # cannot print (stdout is JSON-RPC), so the notice rides the server
    # `instructions` delivered at initialize. Best-effort; never blocks boot.
    apply_embedder_notice(mcp)
    # RDR-228 Phase 2: say through the same channel when no usable service is
    # found, so a surface that never runs the plugin's session-start hook (a
    # Desktop conversation) still learns that the setup tool fixes it.
    apply_setup_notice(mcp)
    # The MCPServer lifespan finally is the design's primary cleanup
    # path; the signal handlers below are belt-and-braces for the
    # cases where the lifespan does not fire. Empirically, the SDK's
    # stdio transport on macOS does NOT have anyio install a
    # SIGTERM handler that propagates cancellation through the
    # lifespan async finally (RDR-094 spike, 2026-04-25). Without
    # our explicit handlers, SIGTERM kills the process silently,
    # atexit does NOT run (Python only fires atexit on clean exit),
    # and chroma orphans. The watchdog covers it eventually but
    # the MCP-owned cleanup path simply doesn't run. So we install
    # the signal handlers for SIGTERM, SIGINT and SIGHUP (a terminal
    # hangup, as a tmux kill-server sends; nexus-xwijj) to run
    # _exit_teardown (the identity shutdown alongside _t1_shutdown)
    # directly. atexit stays as the third
    # belt-and-braces for clean exits via stdin EOF / SystemExit.
    # Both steps are idempotent so all three paths can fire
    # without double-cleaning.
    _install_exit_handlers()
    try:
        check_version_compatibility()
        # RDR-211 Phase 1 Step 3 (bead nexus-rplay.10): mcp.run(transport=
        # "stdio") -- anyio.run(mcp.run_stdio_async) -- declares no
        # experimental capabilities (MCPServer calls
        # create_initialization_options() bare). channel.
        # run_stdio_with_channel runs the same lifespan, then serve_loop
        # (the handshake era only, nexus-w4l00; Server.run would also serve
        # the 2026-07-28 era, whose discover result has no channel
        # capability), declaring the "claude/channel" capability that makes
        # Claude Code register a channel listener (Phase 1 Step 0 spike).
        # Every other transport
        # (SSE, streamable-http) is untouched -- this substitution is
        # stdio-only, matching where nx-mcp actually runs.
        import anyio  # noqa: PLC0415 — rare/branch-local path; stdlib-adjacent import deferred to call site

        anyio.run(_channel.run_stdio_with_channel, mcp)
    except (KeyboardInterrupt, SystemExit):
        log.info("mcp_server_stopping", server="nx-mcp", reason="signal")
        raise
    except BaseException as exc:
        log.exception(
            "mcp_server_crashed",
            server="nx-mcp",
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
    else:
        log.info("mcp_server_stopping", server="nx-mcp", reason="exit")


if __name__ == "__main__":
    main()
