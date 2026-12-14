# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx t3 retire-keys`` and a retired ``taxonomy__`` collection (RDR-229 P4.3, bead nexus-p2m1x.39).

The engine no longer exempts a ``taxonomy__`` collection from the chunk-metadata allow-list, and its sweep reports
one as blocked with the reason ``taxonomy_collection_retired`` instead of rewriting its rows. The verb names that
reason and says what to do. The engine half is ``ChunkKeySweepTaxonomyIntegrationTest``; this file is the client's
rendering of what the engine answers, against the stub client of ``test_retire_keys``.
"""
from __future__ import annotations

from tests.test_retire_keys import TENANT, FakeClient, _apply, _dry_report, _run


class TestRetiredTaxonomyCollection:
    def test_a_retired_taxonomy_collection_is_blocked_with_what_happened_and_what_to_do(self) -> None:
        """RDR-229 P4.3 (nexus-p2m1x.39): the engine no longer exempts ``taxonomy__`` and blocks such a collection with its
        own reason. The verb names that reason and says what to do, in the dry run, the add and the left-alone line."""
        report = _dry_report()
        report["collections"].append({
            "collection": "taxonomy__centroids", "retired_key_rows": 3, "wrong_width_rows": 0, "sweepable_rows": 0,
            "legacy_unmanifested": None, "blocked": "taxonomy_collection_retired"})
        report["totals"]["blocked_rows"] = 3
        dry = _run(FakeClient(report), "--tenant", TENANT)
        assert dry.exit_code == 0, dry.output
        assert "taxonomy__centroids: 3 rows with a retired key" in dry.output
        assert "BLOCKED (taxonomy_collection_retired)" in dry.output
        assert "retired taxonomy collection" in dry.output and "nx collection delete" in dry.output

        done = _apply(5, done=True)
        done["blocked_collections"] = [{"collection": "taxonomy__centroids", "retired_key_rows": 3,
                                        "blocked": "taxonomy_collection_retired"}]
        client = FakeClient(report, applies=[done])
        applied = _run(client, "--tenant", TENANT, "--apply")
        assert "Left alone: taxonomy__centroids (taxonomy_collection_retired), 3 rows." in applied.output
        assert "nx collection delete" in applied.output

        FakeClient.add_result = {**FakeClient.add_result, "left_behind": [{"tenant": "cc-t", "blocked_collections": [
            {"collection": "taxonomy__centroids", "retired_key_rows": 3, "blocked": "taxonomy_collection_retired"}]}]}
        try:
            added = _run(FakeClient(_dry_report()), "--add-check", "--apply")
        finally:
            FakeClient.add_result = {**FakeClient.add_result, "left_behind": [{"tenant": "cc-blocked",
                "blocked_collections": [{"collection": "knowledge__x__m__v1", "retired_key_rows": 4,
                                         "blocked": "legacy_unmanifested"}]}]}
        assert "tenant cc-t: taxonomy__centroids (taxonomy_collection_retired), 3 rows" in added.output
        assert "nx collection delete" in added.output

    def test_another_blocked_reason_gets_no_taxonomy_advice(self) -> None:
        report = _dry_report()
        report["collections"][0]["blocked"] = "legacy_unmanifested"
        dry = _run(FakeClient(report), "--tenant", TENANT)
        assert "BLOCKED (legacy_unmanifested)" in dry.output
        assert "nx collection delete" not in dry.output
