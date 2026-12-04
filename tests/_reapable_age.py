# SPDX-License-Identifier: AGPL-3.0-or-later
"""Age seeded chunks past reapable(c)'s grace window, with substrate SQL.

RDR-192 Step 8 (nexus-wbfpw.16): ``gc_quarantine_orphans`` and its bounded twin
select candidates with ``nexus.chunk_is_reapable``, which honours a 30 day grace
window on ``nexus.chunks.last_written_at``. A test that seeds an orphan and then
expects a gc pass to quarantine it has to say the orphan is old. A seeded row
carries ``last_written_at = now()``, so :func:`age_chunks_past_grace` pushes it
back, the way ``tests/_chunk_seed.py`` builds the rows in the first place: by
substrate SQL, never a write route (a route would restamp it).

Since nexus-clfse.2 step 5 the UPDATEs are the seed file's counted ``pg_temp.nx_seed_age_chunks`` / ``nx_seed_age_orphans`` / ``nx_seed_age_quarantine``
(``service/src/test/resources/seed/nexus_seed.sql``), which raise when the rows moved are not the rows counted; this module reads the
counts, loads the file and makes the call.

Only ``last_written_at`` and the chunk's ``nexus.chunk_orphaned_at`` record (written by the
manifest triggers when a fixture drops an owner row) move: reapable(c) counts the grace from
the later of the two. ``created_at`` is write-once and some tests pin it.
"""
from __future__ import annotations

from tests._chunk_seed import _lit, _pg_state, _psql_superuser, ambient_tenant, seed_file_include

#: Comfortably past the engine's 30 day default grace window.
PAST_GRACE_DAYS = 40


def age_chunks_past_grace(collection: str, *, tenant: str | None = None,
                          days: int = PAST_GRACE_DAYS) -> int:
    """Push ``last_written_at`` of every chunk of *collection* back *days* days.

    Returns the number of rows aged, and raises when that is zero: a call that
    aged nothing would leave the gc pass it precedes a vacuous no-op, which the
    test would then misread as the grace window working.
    """
    tenant = tenant or ambient_tenant()
    state = _pg_state()
    where = f"tenant_id = {_lit(tenant)} AND collection = {_lit(collection)}"
    chunks = int(_psql_superuser(state, f"SELECT count(*) FROM nexus.chunks WHERE {where}"))
    if chunks == 0:
        raise AssertionError(
            f"age_chunks_past_grace: no chunk of {collection!r} for tenant {tenant!r}; "
            "seed the chunks first")
    orphans = int(_psql_superuser(state, f"SELECT count(*) FROM nexus.chunk_orphaned_at WHERE {where}"))
    interval = f"interval '{int(days)} days'"
    calls = f"SELECT pg_temp.nx_seed_age_chunks({_lit(tenant)}, {_lit(collection)}, {interval}, {chunks});\n"
    if orphans:
        calls += f"SELECT pg_temp.nx_seed_age_orphans({_lit(tenant)}, {_lit(collection)}, {interval}, {orphans});\n"
    _psql_superuser(state, seed_file_include() + calls)
    return chunks


def age_quarantine_past_expiry(quarantine_collection: str, *, tenant: str | None = None,
                               days: int = 20) -> int:
    """Push the ``quarantined_at`` stamp of every row in *quarantine_collection* back *days* days
    (the client expiry's cutoff is 14 by default). Returns the rows aged and raises on zero, for the
    same reason :func:`age_chunks_past_grace` does."""
    tenant = tenant or ambient_tenant()
    state = _pg_state()
    rows = int(_psql_superuser(
        state, f"SELECT count(*) FROM nexus.chunks WHERE tenant_id = {_lit(tenant)} AND collection = {_lit(quarantine_collection)}"))
    if rows == 0:
        raise AssertionError(
            f"age_quarantine_past_expiry: no row in {quarantine_collection!r} for tenant {tenant!r}")
    _psql_superuser(state, seed_file_include() + (
        f"SELECT pg_temp.nx_seed_age_quarantine({_lit(tenant)}, {_lit(quarantine_collection)}, "
        f"interval '{int(days)} days', {rows});\n"))
    return rows
