# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The T1 session-token refresh loop of the MCP server that owns a session.

Started and cancelled by :mod:`nexus.mcp.core` (``_t1_session_refresh_loop``), which passes in the record of the
tokens this process minted and the fallback TTL.
"""
from __future__ import annotations

import asyncio
import os
from collections.abc import Callable

import structlog

#: nexus-lyfv5: the first delay after a failed refresh mint; it doubles with each further failure.
RETRY_BASE_S: float = 30.0
#: The longest delay between attempts while the mint keeps failing. A mint that fails every time (a refused
#: credential) must not hammer the edge (nexus-abyi9).
RETRY_CAP_S: float = 900.0

_rf_log = structlog.get_logger("nexus.mcp.core")


async def refresh_session_token(
    session_id: str,
    interval: float,
    *,
    note_minted: Callable[[str, str], None],
    default_ttl_s: float,
) -> None:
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
    at warning and the loop continues, sooner than the ordinary interval:
    ``RETRY_BASE_S``, doubling to ``RETRY_CAP_S``, never above *interval*
    (nexus-lyfv5). The OLD token usually still has about half its TTL, but
    not when the engine applied the mint and the reply was lost: that mint
    already replaced it, so it is dead, and the next T1 401 recovers through
    ``nexus.mcp.core._recover_t1_session``. Only cancellation (clean shutdown, see
    ``nexus.mcp.core._cancel_t1_session_refresh_task``) stops the loop.
    """
    failures = 0
    delay = interval
    while True:
        await asyncio.sleep(delay)
        try:
            from nexus.db.t2.http_token_store import HttpTokenStore  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
            with HttpTokenStore(prefer_data_token=True) as _ts:  # nexus-maf9l: armed boxes mint sessions with the data token
                _minted = _ts.start_session(session_id)
            os.environ["NX_T1_SESSION"] = _minted["session_token"]
            note_minted(session_id, _minted["session_token"])
            try:
                from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
                from nexus.db.t1 import publish_t1_session_lease  # noqa: PLC0415 — deferred for startup cost (heavy nexus submodule, rare/branch-local)
                publish_t1_session_lease(
                    session_id,
                    _minted["session_token"],
                    nexus_config_dir(),
                    ttl_seconds=float(
                        _minted.get("expires_in_seconds") or default_ttl_s
                    ),
                )
            except Exception as _exc:  # noqa: BLE001 — boundary catch; best-effort lease republish, must not crash the refresh loop
                _rf_log.warning(
                    "t1_session_refresh_lease_publish_failed",
                    session_id=session_id, error=str(_exc),
                )
            failures, delay = 0, interval
            _rf_log.info("t1_session_token_refreshed", session_id=session_id)
        except Exception as exc:  # noqa: BLE001 — never let a transient refresh failure kill the loop
            failures += 1
            delay = min(interval, RETRY_CAP_S, RETRY_BASE_S * 2 ** min(failures - 1, 10))
            _rf_log.warning(
                "t1_session_refresh_failed", session_id=session_id, error=str(exc), retry_in_s=delay,
            )
