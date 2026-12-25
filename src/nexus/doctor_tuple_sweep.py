# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``tuples.sweep_freshness`` doctor row (RDR-205 row 3, nexus-em75s.10), moved out of ``nexus.health`` at the file-size
cap. ``nexus.health`` imports :func:`_check_tuple_sweep_freshness` back and registers it; the helpers the other tuple rows
share (``_fmt_age``, ``_parse_tuple_timestamp`` and the rest) stay in ``nexus.health`` and are read from there on each call,
so a patch on ``nexus.health`` still reaches this row.
"""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nexus.health import HealthResult

_TUPLE_SWEEP_LABEL = "tuples.sweep_freshness"


def _check_tuple_sweep_freshness(
    creds_path: Path | None = None,
    psql_bin: Path | None = None,
    psql_runner=None,  # injectable for unit tests
) -> list[HealthResult]:
    """RDR-205 doctor row 3 (nexus-em75s.10): age of the last tuple sweep.

    Reads ``nexus.tuple_tenants.last_swept_at`` via the same local-only
    admin-psql path as row 2. The sweep's per-run "was the budget
    exhausted" cause (``TupleSweepIncompleteCause``,
    ``NexusService.java``) is a STRUCTURED LOG LINE
    (``event=tuple_sweep_run ... incomplete_cause=...``), not a persisted
    row this or any client can read back — ``nx doctor`` cannot see it,
    and this row says so rather than fabricating a verdict. What IS
    persisted and checked here is sweep RECENCY: the failure this row
    detects (RDR-205 §Phase 1 Step 5: "a run that scanned nothing at all,
    or a run that did not happen") shows up as a stale ``last_swept_at``
    regardless of which cause produced it.
    """
    from nexus.health import (  # noqa: PLC0415 — health imports this module
        _LOCAL_MODE_NOT_CONFIGURED_DETAIL,
        _TUPLE_ROUTE_FIRST_ENGINE_VERSION,
        _TUPLE_SWEEP_STALE_AGE_S,
        HealthResult,
        _fmt_age,
        _managed_not_probeable,
        _parse_tuple_timestamp,
        _run_psql,
        _tuple_route_predates_floor,
    )

    label = _TUPLE_SWEEP_LABEL
    route_predates_floor = _tuple_route_predates_floor()

    if creds_path is None:
        from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred to avoid circular import
        from nexus.db.pg_provision import CREDENTIALS_FILENAME  # noqa: PLC0415 — deferred to avoid circular import
        creds_path = nexus_config_dir() / CREDENTIALS_FILENAME

    if not creds_path.exists():
        from nexus.config import is_local_mode  # noqa: PLC0415 — deferred to avoid circular import
        if not is_local_mode():
            return [_managed_not_probeable(label)]
        return [HealthResult(label=label, ok=False, warn=True, detail=_LOCAL_MODE_NOT_CONFIGURED_DETAIL)]

    from nexus.db.pg_provision import (  # noqa: PLC0415 — deferred to avoid circular import
        _read_credentials,
        discover_pg_binaries,
        PgBinaryNotFoundError,
    )

    creds = _read_credentials(creds_path)
    host = "127.0.0.1"
    try:
        port = int(creds.get("PG_PORT", 0))
    except ValueError:
        port = 0
    if port <= 0:
        return [HealthResult(label=label, ok=False, warn=True, detail="pg_credentials missing PG_PORT; cannot connect")]

    db_url = creds.get("NX_DB_ADMIN_URL", "")
    dbname = "nexus"
    if "/" in db_url:
        dbname = db_url.rstrip("/").rsplit("/", 1)[-1] or "nexus"
    user = creds.get("NX_DB_ADMIN_USER", "nexus_admin")
    password = creds.get("NX_DB_ADMIN_PASS", "")

    if psql_bin is None:
        try:
            psql_bin = discover_pg_binaries().psql
        except PgBinaryNotFoundError as exc:
            return [HealthResult(label=label, ok=False, warn=True, detail=f"psql binary not found: {exc}")]

    exists_sql = "SELECT (to_regclass('nexus.tuple_tenants') IS NOT NULL);"
    proc = _run_psql(psql_bin, host, port, dbname, user, password, exists_sql, psql_runner=psql_runner)
    if proc.returncode != 0:
        stderr_snip = (proc.stderr or "").strip()[:300]
        return [HealthResult(
            label=label, ok=False, warn=True,
            detail=f"engine unreachable (psql exit {proc.returncode}): {stderr_snip}",
        )]
    table_exists = proc.stdout.strip() == "t"
    if not table_exists:
        if route_predates_floor:
            return [HealthResult(
                label=label, ok=True,
                detail=(
                    "informational — this engine predates nexus.tuple_tenants "
                    f"(REQUIRED_ENGINE_VERSION pins a floor at or below "
                    f"{_TUPLE_ROUTE_FIRST_ENGINE_VERSION}). This is "
                    "EXPECTED, not a defect."
                ),
            )]
        return [HealthResult(
            label=label, ok=False, warn=True,
            detail=(
                "UNKNOWN — the engine floor should carry nexus.tuple_tenants "
                "but it does not exist. Investigate the engine install; "
                "this is no longer the expected pre-route-floor gap."
            ),
        )]

    # nexus-xapt8: judged by MIN(last_swept_at) -- the LAGGARD tenant, not
    # MAX (the freshest). A per-tenant sweep age check that reports only the
    # most-recently-swept tenant's age can never surface a genuinely stale
    # tenant sitting behind a fresh one: in a multi-tenant deployment, MAX
    # reports OK for the whole row as long as ANY tenant was swept recently,
    # even if every other tenant has been stuck for days. MIN is the tenant
    # the sweep is failing FOR. The stale-tenant count is computed
    # server-side in the same query, against the same threshold this row
    # already applies to the laggard's own age, so "how many tenants are
    # stale" and "is the row itself a warning" can never disagree.
    # nexus-fban1: a tenant whose sweep fails every pass is never stamped, so
    # one with no stamp is aged from first_seen.
    sweep_sql = (
        "SELECT COUNT(*), "
        "COUNT(*) FILTER (WHERE last_swept_at IS NULL), "
        "MIN(COALESCE(last_swept_at, first_seen)), "
        "COUNT(*) FILTER (WHERE COALESCE(last_swept_at, first_seen) < "
        f"now() - interval '{_TUPLE_SWEEP_STALE_AGE_S} seconds') "
        "FROM nexus.tuple_tenants;"
    )
    proc = _run_psql(psql_bin, host, port, dbname, user, password, sweep_sql, psql_runner=psql_runner)
    if proc.returncode != 0:
        stderr_snip = (proc.stderr or "").strip()[:300]
        return [HealthResult(
            label=label, ok=False, warn=True,
            detail=f"engine unreachable (psql exit {proc.returncode}): {stderr_snip}",
        )]
    parts = proc.stdout.strip().split("|")
    if len(parts) != 4:
        return [HealthResult(
            label=label, ok=False, warn=True,
            detail=f"unexpected sweep-freshness query output: {proc.stdout!r}",
        )]
    total_s, never_s, oldest_s, stale_s = parts
    try:
        total = int(total_s) if total_s else 0
        never_swept = int(never_s) if never_s else 0
        stale_count = int(stale_s) if stale_s else 0
    except ValueError:
        return [HealthResult(
            label=label, ok=False, warn=True,
            detail=f"unparseable sweep-freshness counts: {proc.stdout!r}",
        )]

    if total == 0:
        return [HealthResult(label=label, ok=True, detail="no tuple tenants recorded yet")]

    oldest = _parse_tuple_timestamp(oldest_s or None)
    if oldest is None:
        return [HealthResult(
            label=label, ok=False, warn=True,
            detail=f"unparseable sweep-freshness timestamp: {proc.stdout!r}",
        )]

    age_s = (datetime.now(UTC) - oldest).total_seconds()
    if never_swept == total and age_s <= _TUPLE_SWEEP_STALE_AGE_S:
        return [HealthResult(
            label=label, ok=True,
            detail=(
                f"{total} tenant(s), none swept yet (normal for about a "
                "minute after engine startup, when the first pass runs, "
                "or before a new tenant's first visit). Budget-exhaustion state is not persisted by "
                "the engine (only logged); this row measures sweep "
                "recency only."
            ),
        )]
    detail = (
        f"{total} tenant(s), {never_swept} never swept, {stale_count} stale, "
        f"laggard sweep {_fmt_age(age_s)} ago. Budget-exhaustion state is "
        "not persisted by the engine (only logged); this row measures "
        "sweep recency only."
    )
    if age_s > _TUPLE_SWEEP_STALE_AGE_S:
        return [HealthResult(
            label=label, ok=False,
            detail=(
                f"the laggard tuple sweep was {_fmt_age(age_s)} ago, over the "
                f"{_fmt_age(_TUPLE_SWEEP_STALE_AGE_S)} slack budget: {detail}"
            ),
            fix_suggestions=[
                "Check the engine process is up and its sweep scheduler is running.",
                "If it is, search the engine log for event=tuple_sweep_arm_failed (the sweep arm that failed "
                "for the tenant) and event=identity_retention_row_failed (an identity retention could not "
                "lapse or remove).",
            ],
        )]
    return [HealthResult(label=label, ok=True, detail=detail)]
