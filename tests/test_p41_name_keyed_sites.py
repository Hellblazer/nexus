# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P4.1 A8 fix round (nexus-p2m1x.35): the name-keyed ``{name: row}`` maps over a listing, run on a live row and a tombstone of ONE label.

After label reuse a listing holds two rows of a label, the tombstone usually after the live one. A dict keyed by name keeps the last, so a
live collection read as its tombstone (count 0, the tombstone's content type). Each test feeds one site the rows in that order, and the
marker ``retired_no_successor`` the engine sends for a tombstone with no live successor. The sites are the ones the A8 critique found
(S1) and the places that printed the marker as a label (S3).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

X = "knowledge__shared__bge-base-en-v15-768__v1"
NO_SUCC = "retired_no_successor"

LIVE = {"name": X, "collection_id": 7, "count": 120, "stored_count": 120, "content_type": "knowledge", "lifecycle_state": "live",
        "superseded_by": "", "embedding_model": "bge-base-en-v15-768", "owner_id": "shared"}
TOMB = {"name": X, "collection_id": 3, "count": 0, "stored_count": 4, "content_type": "code", "lifecycle_state": "live",
        "superseded_by": NO_SUCC, "superseded_by_id": 3, "embedding_model": "bge-base-en-v15-768", "owner_id": "shared"}
ROWS = [LIVE, TOMB]    # the tombstone last: a name-keyed dict keeps it
TOMB_K = {**TOMB, "content_type": "knowledge"}   # a tombstone of the same type: the sites that group or filter by type see it as a twin


class _T3:
    def __init__(self, rows=ROWS):
        self.rows = rows
        self.opened: list[str] = []

    def list_collections(self, *a, **k):
        return [dict(r) for r in self.rows]

    def get_or_create_collection(self, name):
        self.opened.append(name)
        raise RuntimeError("stop after the open")


def test_check_embeddings_probes_the_live_collection_of_a_shared_label(monkeypatch, capsys):
    from nexus import doctor_embeddings as de  # noqa: PLC0415

    t3 = _T3()
    monkeypatch.setattr("nexus.db.make_t3", lambda: t3)
    with pytest.raises(SystemExit):
        de.run_check_embeddings(sample=5, collections=(), seed=1)
    out = capsys.readouterr().out
    assert t3.opened == [X], (t3.opened, out)
    assert "not applicable" not in out


def test_check_assignments_probes_the_live_collection_of_a_shared_label(monkeypatch, capsys):
    from nexus import doctor_assignments as da  # noqa: PLC0415

    class _Taxo:
        def close(self):
            pass

    t3 = _T3()
    monkeypatch.setattr("nexus.db.make_t3", lambda: t3)
    monkeypatch.setattr("nexus.db.t2.http_taxonomy_store.HttpTaxonomyStore", _Taxo)
    with pytest.raises(SystemExit):
        da.run_check_assignments(sample=5, collections=(), seed=1)
    out = capsys.readouterr().out
    assert t3.opened == [X], (t3.opened, out)
    assert "not applicable" not in out


def test_the_fanout_floor_census_counts_the_live_row_of_a_shared_label(monkeypatch, capsys):
    from nexus.commands import doctor  # noqa: PLC0415

    sibling = {**LIVE, "name": "knowledge__other__bge-base-en-v15-768__v1", "collection_id": 8, "count": 500}
    monkeypatch.setattr("nexus.db.make_t3", lambda: _T3([sibling, LIVE, TOMB_K]))
    doctor._report_fanout_floor_census()
    out = capsys.readouterr().out
    assert "no collections currently excluded" in out, out


def test_the_search_probe_reads_the_content_type_of_the_live_row_of_a_shared_label(cloud_mode):
    # Cloud posture, so the expected model is the Voyage canonical of the content type (GH #1702: a local bge install expects bge).
    from nexus.corpus import canonical_embedding_model  # noqa: PLC0415
    from nexus.doctor_search import _model_for_rows  # noqa: PLC0415

    assert canonical_embedding_model("knowledge") != canonical_embedding_model("code"), "the control: the two types call for different models"
    assert _model_for_rows([LIVE, TOMB])(X) == canonical_embedding_model("knowledge")


def test_store_list_of_the_knowledge_corpus_counts_the_live_row_of_a_shared_label(monkeypatch):
    from click.testing import CliRunner  # noqa: PLC0415

    from nexus.cli import main  # noqa: PLC0415

    # a second live knowledge collection, so the bare listing prints per-collection sizes instead of paging one
    other = {**LIVE, "name": "knowledge__other__bge-base-en-v15-768__v1", "collection_id": 8, "count": 9}
    monkeypatch.setattr("nexus.commands.store._t3", lambda: _T3([LIVE, TOMB, other]))
    res = CliRunner().invoke(main, ["store", "list"])
    assert f"{X}  120 entries" in res.output, res.output


def test_the_expiry_sweep_scans_a_shared_label_once_and_by_its_live_row(monkeypatch):
    from nexus.db import http_vector_client as hvc  # noqa: PLC0415
    from nexus.db.expire_sweep import sweep_expired  # noqa: PLC0415

    scanned: list[str] = []

    def fake_post(path, body, **kw):
        scanned.append(body["collection"])
        return {"ids": [], "metadatas": []}

    monkeypatch.setattr(hvc, "_post", fake_post)
    monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", lambda: None)
    client = SimpleNamespace(list_collections=lambda routing=False: [dict(LIVE), dict(TOMB_K)], _tenant="t")
    sweep_expired(client)
    assert scanned == [X]


# ---- the marker is never printed as a label (S3) ----------------------------------------------------------------------------


def test_shape_audit_says_a_marker_collection_has_no_successor_and_names_no_related_collection():
    from nexus.collection_shape import gather_facts, run_checks  # noqa: PLC0415

    catalog = [{**TOMB, "name": X, "content_type": "knowledge"}]
    stats = [{"name": X, "stored_count": 4, "count": 0, "dim": 768, "collection_id": 3}]
    facts = gather_facts(catalog_rows=catalog, stats_rows=stats, doc_counts={})
    found = [f for f in run_checks(facts, write_model_for=lambda ct: "bge-base-en-v15-768") if f.check == "superseded-live"]
    assert len(found) == 1, found
    (f,) = found
    assert NO_SUCC not in f.message and "no successor" in f.message, f.message
    assert f.related == "" and NO_SUCC not in f.action


def test_shape_audit_still_names_a_real_successor():
    from nexus.collection_shape import gather_facts, run_checks  # noqa: PLC0415

    catalog = [{**TOMB, "superseded_by": "knowledge__new__bge-base-en-v15-768__v1", "superseded_by_id": 9, "content_type": "knowledge"}]
    stats = [{"name": X, "stored_count": 4, "count": 0, "dim": 768}]
    facts = gather_facts(catalog_rows=catalog, stats_rows=stats, doc_counts={})
    (f,) = [f for f in run_checks(facts, write_model_for=lambda ct: "bge-base-en-v15-768") if f.check == "superseded-live"]
    assert "superseded by knowledge__new__bge-base-en-v15-768__v1" in f.message
    assert f.related == "knowledge__new__bge-base-en-v15-768__v1"


def _reembed_world(monkeypatch, row, job, target_row):
    class _Reader:
        def get_collection(self, name):
            return row if name == row["name"] else target_row

    class _Db:
        def reembed_status(self):
            return [job]

    monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", lambda: _Reader())
    monkeypatch.setattr("nexus.commands.collection._require_local_engine", lambda db: None)
    monkeypatch.setattr("nexus.reembed_job.profile_models", lambda reader: {"knowledge": "bge-base-en-v15-768"})
    return _Db()


JOB = {"job_id": "j1", "state": "done", "disposition": "kept_tombstoned", "source_collection": X,
       "target_collection": "knowledge__gone__bge-base-en-v15-768__v1"}


def test_a_kept_source_whose_target_was_deleted_is_still_named_a_kept_source_under_the_marker(monkeypatch):
    """The engine says the marker where it said the dead target's label. ``NAME --to MODEL`` must still give the kept-source message
    (reembed_job.superseded_by_target, the rule ``--all`` uses), not the generic refusal."""
    import click  # noqa: PLC0415

    from nexus.commands.collection import _reembed_cross_model  # noqa: PLC0415

    row = {**TOMB, "content_type": "knowledge"}
    db = _reembed_world(monkeypatch, row, JOB, None)
    with pytest.raises(click.ClickException) as exc:
        _reembed_cross_model(db, X, "bge-base-en-v15-768", dry_run=True, yes=True, keep_source=False, force_delete=False, token_cap=None)
    assert "superseded source of a re-embed job that kept it" in exc.value.message


def test_a_kept_source_whose_target_was_retaken_live_is_not_a_kept_source(monkeypatch):
    import click  # noqa: PLC0415

    from nexus.commands.collection import _reembed_cross_model  # noqa: PLC0415

    row = {**TOMB, "content_type": "knowledge"}
    target_live = {"name": JOB["target_collection"], "collection_id": 11, "superseded_by": "", "lifecycle_state": "live",
                   "content_type": "knowledge"}
    db = _reembed_world(monkeypatch, row, JOB, target_live)
    with pytest.raises(click.ClickException) as exc:
        _reembed_cross_model(db, X, "bge-base-en-v15-768", dry_run=True, yes=True, keep_source=False, force_delete=False, token_cap=None)
    assert "superseded source of a re-embed job that kept it" not in exc.value.message


def test_the_not_current_refusal_says_no_successor_not_superseded_by_the_marker(monkeypatch):
    import click  # noqa: PLC0415

    from nexus.commands.collection import _reembed_cross_model  # noqa: PLC0415

    row = {**TOMB, "content_type": "knowledge"}
    db = _reembed_world(monkeypatch, row, {**JOB, "disposition": "kept_by_flag"}, None)
    with pytest.raises(click.ClickException) as exc:
        _reembed_cross_model(db, X, "bge-base-en-v15-768", dry_run=True, yes=True, keep_source=False, force_delete=False, token_cap=None)
    assert NO_SUCC not in exc.value.message and "no successor" in exc.value.message, exc.value.message
