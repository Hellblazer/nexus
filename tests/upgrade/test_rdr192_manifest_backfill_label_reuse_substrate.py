# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-192 manifest backfill rung against the real engine when a retired row
holds chunks and the label has been reused (RDR-229 P4.1; nexus-3ufgc).

The unit file ``test_rdr192_manifest_backfill_label_reuse.py`` runs the rung over
the real client's listing with a modelled engine. This one runs it over the real
engine: the stats view, the by-label census and the completion ledger.

What the registry can hold depends on the engine's key. Until the P4.1 key swap
the registry's primary key is ``(tenant_id, name)``, so a tombstone and a live
namesake cannot coexist and only the tombstone-only label is reachable; after it
the live-label index (``superseded_by_id IS NULL``) lets a tombstone release its
label. The test seeds both and PROBES which world it is in (does the second
insert land?), asserts what that world holds, and, while label reuse is not
reachable, ends as an XFAIL naming why, never a pass that examined nothing.

One test, one tenant: new tenant-minting tests are counted against a zero
tolerance ceiling (``scripts/tenant_delta.py``).
"""
from __future__ import annotations

import pytest

from nexus.upgrade_ladder.http_store import HttpLadderStore
from nexus.upgrade_ladder.registry import LadderRegistry
from nexus.upgrade_ladder.rungs.rdr192_manifest_backfill import (
    RUNG_NAME,
    Rdr192ManifestBackfillRung,
    rdr192_backfill_complete,
)
from nexus.upgrade_ladder.runner import LadderRunner, RungOutcome
from tests.upgrade._substrate_sql import MODEL, lit, psql, register_collection, seed_chunk

_NO_SUCCESSOR = "retired_no_successor"


def _label(tag: str) -> str:
    return f"knowledge__3ufgc{tag}__{MODEL}__v1"


def _retire(tenant: str, label: str) -> None:
    """Make the (only) registry row of *label* a tombstone with no successor: its own id, the fixed marker."""
    psql(
        f"UPDATE nexus.catalog_collections SET superseded_by = {lit(_NO_SUCCESSOR)}, superseded_by_id = collection_id "
        f"WHERE tenant_id = {lit(tenant)} AND name = {lit(label)}"
    )


def _rows_of(tenant: str, label: str) -> int:
    return int(psql(f"SELECT count(*) FROM nexus.catalog_collections WHERE tenant_id = {lit(tenant)} AND name = {lit(label)}").strip())


def test_a_retired_row_holding_chunks_does_not_stall_the_rung_and_is_counted_when_unmeasurable(t2_service_env) -> None:
    tenant = t2_service_env
    gone, reused = _label("gone"), _label("reused")

    # A label whose only row is a tombstone holding a chunk: the engine resolves it to that tombstone, so the census measures it.
    seed_chunk(tenant, gone, "retired, no namesake", {})
    _retire(tenant, gone)

    # A label reused after retire: a tombstone holding a chunk, then a live namesake with none (an empty live row has no stats row,
    # so the listing carries the tombstone alone and the by-label census lands on the empty live row: scope 0).
    seed_chunk(tenant, reused, "retired, then reused", {})
    _retire(tenant, reused)
    register_collection(tenant, reused)
    reuse_reachable = _rows_of(tenant, reused) == 2

    assert rdr192_backfill_complete() is False
    with HttpLadderStore() as ledger:
        report = LadderRunner(LadderRegistry((Rdr192ManifestBackfillRung(),)), ledger).run()
        assert [r.outcome for r in report.runs] == [RungOutcome.RECORDED], report
        detail = ledger.completions()[RUNG_NAME].detail
    assert rdr192_backfill_complete() is True

    if reuse_reachable:
        # the tombstone-only label is read; the reused label's tombstone is counted, not read
        assert detail.startswith("census: collections=1 quarantine_skipped=0 tombstone_unmeasured=1 "), detail
        return
    # The key still holds one row per label: both labels are tombstone-only, each read once, nothing unmeasured.
    assert detail.startswith("census: collections=2 quarantine_skipped=0 tombstone_unmeasured=0 "), detail
    pytest.xfail(
        "label reuse is not reachable on this engine: catalog_collections still has one row per (tenant_id, name) (RDR-229 P4.1 key "
        "swap not applied), so the tombstone-beside-an-empty-live-namesake case was NOT exercised against the engine"
    )
