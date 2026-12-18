# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fresh-boot allowance of P4.1's CONTINUE changesets (nexus-p2m1x.35): A1's eight VALIDATE ids and step 4's ten per-table ids.

Split out of ``tests/test_engine_windows_smoke.py``, which is at its size cap; the tests are unchanged.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import engine_windows_smoke as es
from tests.test_engine_windows_smoke import CHANGELOG


# P4.1 A1's eight VALIDATE changesets, then step 4's ten per-table changesets (Phase E; the eleventh, the retired queue's, records on a fresh install)
_P41_STEP4_WAITS = [f"rdr229-p41-step4-{t}" for t in (
    "taxonomy_centroids", "document_aspects", "topics", "taxonomy_meta", "document_highlights", "canary_query_ring", "catalog_documents",
    "chash_remap", "pdf_pipeline", "reembed_jobs")]
# then step 5's two changesets (Phase F, vectors-095): the name-lookup functions rewrite, which waits for the drop move, and the registry changeset, which waits for it, the drop move and step 4
_P41_STEP5_WAITS = ["rdr229-p41-step5-name-lookup-functions", "rdr229-p41-step5-catalog_collections"]
# then P4.G's quarantine-mover changeset (nexus-p2m1x.39, vectors-099), which waits for the drop move and the name-lookup functions changeset
_P4G_WAITS = ["rdr229-p4g-quarantine-mover-refuse-non-quarantine"]
_P41_VALIDATE_WAITS = [f"vectors-088-{n}" for n in (13, 14, 15, 16, 17, 18, 19, 21)] + _P41_STEP4_WAITS + _P41_STEP5_WAITS + _P4G_WAITS


def test_the_p41_a1_validate_waits_are_allowed_pending_on_a_fresh_boot() -> None:
    """nexus-p2m1x.35: RDR-229 P4.1 A1's VALIDATE changesets wait, behind CONTINUE preconditions, for their stamp move's on_complete, so a
    fresh install's first boot leaves exactly these eight unrecorded, and step 4's ten per-table changesets (Phase E) wait on their
    stamp move and the drop move. The smoke passes that, and a fresh set missing one more fails."""
    ids = es.changeset_ids(CHANGELOG)
    assert set(es.continue_list_ids(es.P41_CONTINUE_LIST)) == set(_P41_VALIDATE_WAITS)
    assert set(_P41_VALIDATE_WAITS) <= set(es.FRESH_BOOT_PENDING)
    # develop 260d84b787's fresh install: every deferral unrecorded, the eight A1 ids among them
    fresh = ids - set(es.FRESH_BOOT_PENDING)
    assert not set(_P41_VALIDATE_WAITS) & fresh
    assert "vectors-088-13" in es.check_applied(fresh, ids)
    with pytest.raises(es.SmokeError, match=r"did not apply 1 changeset\(s\): \['vectors-088-12'\]"):
        es.check_applied(fresh - {"vectors-088-12"}, ids)  # a changeset that is not a listed wait still fails


def test_removing_an_id_from_the_p41_list_makes_the_fresh_install_check_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The smoke's allowance is the file, not a copy of it: a list without vectors-088-13 does not allow it pending."""
    ids = es.changeset_ids(CHANGELOG)
    shortened = tmp_path / "p41-continue-changesets.txt"
    shortened.write_text("".join(f"{cid}\n" for cid in _P41_VALIDATE_WAITS if cid != "vectors-088-13"), encoding="utf-8")
    allow = es.fresh_boot_pending(es.P35B_CONTINUE_LIST, shortened)
    assert "vectors-088-13" not in allow and "vectors-088-14" in allow
    fresh_a1_missing = ids - set(_P41_VALIDATE_WAITS) - set(es.FRESH_BOOT_PENDING)
    with pytest.raises(es.SmokeError, match=r"did not apply 1 changeset\(s\): \['vectors-088-13'\]"):
        es.check_applied(fresh_a1_missing, ids, allow)
    es.check_applied(fresh_a1_missing, ids, es.fresh_boot_pending(es.P35B_CONTINUE_LIST, es.P41_CONTINUE_LIST))
