# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: engine
# guards: nexus-p2m1x.25, RDR-229; service/src/main/java
# class: A
"""RDR-229 P3.5c (nexus-p2m1x.25), census invariant I8: the stored-label census is a fresh run, covers every writer, and has no violation.

``service/src/test/resources/rdr229/p35c-i8-stored-label-census.tsv`` has one row per (writer, table) of the P3.1 writer census that writes
a collection name column, with the verdict ``holds`` (the writer files the locked registry row's CURRENT label) or ``n/a`` (not an id-addressed
write of a live collection's row). A writer added to the writer census without a row fails ``scripts/rdr229_p35c_i8_census.py``; a ``violates``
row cannot exist (the site is fixed in the change that finds it).
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).parent.parent
_SCRIPT = _REPO / "scripts" / "rdr229_p35c_i8_census.py"
_CENSUS = _REPO / "service" / "src" / "test" / "resources" / "rdr229" / "p35c-i8-stored-label-census.tsv"
_HEADER = ["writer", "table", "sites", "verdict", "basis"]


def _rows() -> list[list[str]]:
    lines = [ln for ln in _CENSUS.read_text().splitlines() if ln and not ln.startswith("#")]
    assert lines[0].split("\t") == _HEADER
    return [ln.split("\t") for ln in lines[1:]]


def test_the_committed_census_is_a_fresh_run():
    proc = subprocess.run([sys.executable, str(_SCRIPT), str(_REPO), "--check"], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, (
        "the I8 census differs from a fresh run over the writer census; regenerate it with "
        f"`python3 scripts/rdr229_p35c_i8_census.py . --write`:\n{proc.stdout[-1500:]}{proc.stderr[-800:]}"
    )


def test_every_row_has_a_verdict_and_a_basis_and_none_violates():
    rows = _rows()
    # 60 -> 44 (RDR-229 P4.1 step 5, Phase F, nexus-p2m1x.35): the 22 functions of vectors-095's name-lookup changeset are the live definers now, in the post-drop text that writes the id only, so
    # their name-column writer rows left the writer census this one is derived from; 41 rows measured on the integrated tree (Phase F on develop c5c7eeeede with the label reuse guard), the floor just under it
    # (Sam 2026-12-06, T2 nexus/sam-ruling-p41-shrink-floors-2026-12-06; was 44 on the Phase F tree, which measured 45)
    assert len(rows) >= 40, f"only {len(rows)} rows: the census stopped seeing the writers"
    for r in rows:
        assert len(r) == 5, r
        assert r[3] in {"holds", "holds-until-P4.1", "n/a"}, f"{r[0]} {r[1]}: verdict {r[3]!r} (a violation is fixed, never listed)"
        assert r[4].strip(), f"{r[0]} {r[1]}: no basis"
    assert len({(r[0], r[1]) for r in rows}) == len(rows), "a (writer, table) listed twice"


def test_the_writers_this_slice_fixed_or_pinned_hold():
    listed = {(r[0], r[1]) for r in _rows()}
    # These seven used to hold the verdict (they filed the locked row's current label). RDR-229 P4.1 A3b (nexus-p2m1x.35) made each write the
    # collection id only (the W-B trigger fills the name while the column exists), so the writer census lists no name column for them and
    # this census, which has one row per writer that WRITES a name column, no longer has a row: "holds" is vacuous, absence is the pin.
    for writer, table in [
        ("TaxonomyRepository.java", "topic_assignments"),
        ("TaxonomyRepository.java", "topics"),
        ("TaxonomyRepository.java", "taxonomy_meta"),
        ("CatalogRepository.java", "catalog_document_chunks"),
        ("ManifestReplace.java", "catalog_document_chunks"),
        ("PgVectorRepository.java", "chunks"),
        ("TaxonomyCentroidRepository.java", "taxonomy_centroids"),
    ]:
        assert (writer, table) not in listed, f"{writer} {table} writes a name column again: it needs a verdict row, and a reason it is not an id-only write"
    # nexus.assign_from_chashes_<dim> held it too, until vectors-095's name-lookup changeset made its post-drop text (id writes only) the live body: it writes no name column, so absence is the pin
    for dim in (384, 768, 1024):
        assert (f"nexus.assign_from_chashes_{dim}", "topic_assignments") not in listed, f"assign_from_chashes_{dim} writes a name column again"
    # With vectors-095's name-lookup changeset the last three writers that held the verdict (assign_from_chashes_<dim>) write the id only: absence is the pin (the loops above).
    # The three reaper functions hold it: the two expiry functions since A5 D2 (nexus-p2m1x.35: the caller's gate and FOR KEY SHARE hold, 149f413c71), the move
    # since the move took the gate exclusive and both labels' rows before its call (ReaperRepository#holdForTheMove, A5ReaperMoveLocksTest). No row is holds-until-P4.1.
    # The non-vacuity of the census is the row-count floor in the test above.
    verdicts = {r[0]: r[3] for r in _rows() if r[0].startswith("nexus.reaper_")}
    assert verdicts == {
        "nexus.reaper_expire_client_quarantine": "holds",
        "nexus.reaper_expire_quarantine": "holds",
        "nexus.reaper_quarantine_chunks": "holds",
    }, verdicts
    assert not [r[0] for r in _rows() if r[3] == "holds-until-P4.1"], "a row is holds-until-P4.1 again: it needs an owner and a lift condition"
