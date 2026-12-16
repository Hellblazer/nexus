# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx doctor --check-search``: the expected model follows the install's embedding posture (GH #1702).

The probe expected ``voyage-code-3`` or ``voyage-context-3`` for every collection, so a local install on the bundled
bge-768 embedder read every collection as ``model_drift``. The expected model is the one this install embeds with for
the collection's content type (``corpus.resolve_read_embedding_model``): bge-768 in local mode with the bge profile,
Voyage in local mode with the voyage profile and in cloud mode (RDR-210). RDR-210 lets bge and Voyage collections
coexist, so for a content type either family's model is consistent: the posture's own, the Voyage canonical, or the
local bge token. Any other model (voyage-code-3 on a docs row) is drift.

A collection whose row has no content type and whose label names none (an engine-minted ``c<id>``) has no model the
probe can derive, so it is not judged: it reports neither drift nor an error, it is counted, and when every examined
collection is unjudged the model check did not run, which exits 2.
"""
from __future__ import annotations

import json

import pytest

from tests.test_doctor_search_models import _check_search, _check_search_raw, _row

_BGE = "bge-base-en-v15-768"

_BGE_NAMES = {
    "code": f"code__1-17__{_BGE}__v1",
    "docs": f"docs__1-9__{_BGE}__v1",
    "rdr": f"rdr__1-2__{_BGE}__v1",
    "knowledge": f"knowledge__1-5__{_BGE}__v1",
}


@pytest.fixture
def local_bge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NX_STORAGE_BACKEND_VECTORS", raising=False)
    monkeypatch.setattr("nexus.config.is_local_mode", lambda: True)
    monkeypatch.setattr("nexus.config.local_embed_profile", lambda: "bge")


@pytest.fixture
def local_voyage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("nexus.config.is_local_mode", lambda: True)
    monkeypatch.setattr("nexus.config.local_embed_profile", lambda: "voyage")


# ── a local bge install ──────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("local_bge")
def test_bge_collections_of_every_content_type_on_a_local_bge_install_are_not_model_drift(monkeypatch, capsys) -> None:
    rows = [_row(name, ct) for ct, name in _BGE_NAMES.items()]
    outcomes, code, _ = _check_search(monkeypatch, capsys, rows, {name: _BGE for name in _BGE_NAMES.values()})
    assert outcomes == {name: "matched" for name in _BGE_NAMES.values()}
    assert code == 0


@pytest.mark.usefixtures("local_bge")
def test_bge_named_collections_whose_rows_carry_no_content_type_are_not_model_drift(monkeypatch, capsys) -> None:
    rows = [_row(name, None) for name in _BGE_NAMES.values()]
    outcomes, code, _ = _check_search(monkeypatch, capsys, rows, {name: _BGE for name in _BGE_NAMES.values()})
    assert outcomes == {name: "matched" for name in _BGE_NAMES.values()}
    assert code == 0


@pytest.mark.usefixtures("local_bge")
def test_a_voyage_collection_on_a_local_bge_install_is_matched_and_a_wrong_model_is_drift(monkeypatch, capsys) -> None:
    # A store may hold both families (RDR-210): the Voyage canonical for the content type is consistent on a bge install.
    code_col, docs_col, wrong = "code__1-3__voyage-code-3__v1", "docs__1-4__voyage-context-3__v1", "docs__1-6__voyage-code-3__v1"
    rows = [_row(code_col, "code"), _row(docs_col, "docs"), _row(wrong, "docs"), _row(_BGE_NAMES["rdr"], "rdr")]
    meta = {code_col: "voyage-code-3", docs_col: "voyage-context-3", wrong: "voyage-code-3", _BGE_NAMES["rdr"]: _BGE}
    outcomes, code, _ = _check_search(monkeypatch, capsys, rows, meta)
    assert outcomes == {code_col: "matched", docs_col: "matched", wrong: "model_drift", _BGE_NAMES["rdr"]: "matched"}
    assert code == 2


@pytest.mark.usefixtures("local_bge")
def test_a_model_of_neither_family_on_a_local_bge_install_is_model_drift(monkeypatch, capsys) -> None:
    name = "knowledge__1-5__minilm-l6-v2-384__v1"
    outcomes, code, _ = _check_search(monkeypatch, capsys, [_row(name, "knowledge")], {name: "minilm-l6-v2-384"})
    assert (outcomes, code) == ({name: "model_drift"}, 2)


@pytest.mark.usefixtures("local_bge")
def test_a_quarantine_twin_on_a_local_bge_install_is_judged_by_its_origin_type(monkeypatch, capsys) -> None:
    twin = f"quarantine-docs__1-2__{_BGE}__v1"
    row = _row(twin, "docs", count=0, stored_count=7, lifecycle_state="quarantine")
    outcomes, code, _ = _check_search(monkeypatch, capsys, [row], {twin: _BGE})
    assert (outcomes, code) == ({twin: "matched"}, 0)


# ── a c<id> label ────────────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("local_bge")
def test_a_c_id_knowledge_collection_on_a_local_bge_install_reads_its_model_from_the_row(monkeypatch, capsys) -> None:
    rows = [_row("c268", "knowledge")]
    assert _check_search(monkeypatch, capsys, rows, {"c268": _BGE})[:2] == ({"c268": "matched"}, 0)
    assert _check_search(monkeypatch, capsys, rows, {"c268": "voyage-code-3"})[:2] == ({"c268": "model_drift"}, 2)


@pytest.mark.usefixtures("local_bge")
def test_a_c_id_label_with_no_content_type_is_neither_drift_nor_an_error(monkeypatch, capsys) -> None:
    # No content type on the row and none in the label: nothing to derive the expected model from, so no verdict. A judged
    # sibling keeps the check a pass; alone, the check judged nothing (below).
    rows = [_row("c268", None), _row(_BGE_NAMES["docs"], "docs")]
    for registered in (_BGE, "voyage-context-3"):
        outcomes, code, _ = _check_search(monkeypatch, capsys, rows, {"c268": registered, _BGE_NAMES["docs"]: _BGE})
        assert (outcomes, code) == ({"c268": "matched", _BGE_NAMES["docs"]: "matched"}, 0), registered


# ── a local voyage install, and cloud ────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("local_voyage")
def test_a_voyage_profile_install_accepts_an_older_bge_collection_and_still_flags_a_wrong_model(monkeypatch, capsys) -> None:
    voyage_docs, bge_docs, wrong = "docs__1-9__voyage-context-3__v1", f"docs__1-8__{_BGE}__v1", "docs__1-7__voyage-code-3__v1"
    rows = [_row(voyage_docs, "docs"), _row(bge_docs, "docs"), _row(wrong, "docs")]
    meta = {voyage_docs: "voyage-context-3", bge_docs: _BGE, wrong: "voyage-code-3"}
    outcomes, code, _ = _check_search(monkeypatch, capsys, rows, meta)
    assert outcomes == {voyage_docs: "matched", bge_docs: "matched", wrong: "model_drift"}
    assert code == 2


@pytest.mark.usefixtures("cloud_mode")
def test_a_bge_collection_in_cloud_mode_is_matched_and_a_wrong_model_is_drift(monkeypatch, capsys) -> None:
    # A self-hosted service_url that runs bge reads as cloud mode; its bge collections are consistent.
    bge_col, wrong = _BGE_NAMES["knowledge"], "knowledge__1-6__voyage-code-3__v1"
    rows = [_row(bge_col, "knowledge"), _row(wrong, "knowledge")]
    outcomes, code, _ = _check_search(monkeypatch, capsys, rows, {bge_col: _BGE, wrong: "voyage-code-3"})
    assert outcomes == {bge_col: "matched", wrong: "model_drift"}
    assert code == 2


# ── collections that cannot be judged ────────────────────────────────────────────────────────────────────────────────────


def _model_check(monkeypatch, capsys, rows, meta, *, json_out=True):
    out, code, _ = _check_search_raw(monkeypatch, capsys, rows, meta, json_out=json_out)
    if not json_out:
        return out, code
    retrieval = next(p for p in json.loads(out)["probes"] if p["probe"] == "retrieval_quality")
    return retrieval["model_check"], code


@pytest.mark.usefixtures("local_bge")
def test_unjudged_collections_are_counted_and_one_judged_collection_keeps_the_check_a_pass(monkeypatch, capsys) -> None:
    rows = [_row("c268", None), _row("c269", None), _row(_BGE_NAMES["docs"], "docs")]
    meta = {"c268": _BGE, "c269": "voyage-context-3", _BGE_NAMES["docs"]: _BGE}
    counts, code = _model_check(monkeypatch, capsys, rows, meta)
    assert counts == {"judged": 1, "unjudged": 2, "ran": True}
    assert code == 0
    text, _ = _model_check(monkeypatch, capsys, rows, meta, json_out=False)
    assert "Model check: 1 judged, 2 unjudged" in text
    assert "NOT RUN" not in text


@pytest.mark.usefixtures("local_bge")
def test_when_every_collection_is_unjudged_the_model_check_is_not_a_pass(monkeypatch, capsys) -> None:
    rows = [_row("c268", None), _row("c269", None)]
    meta = {"c268": _BGE, "c269": "voyage-context-3"}
    counts, code = _model_check(monkeypatch, capsys, rows, meta)
    assert counts == {"judged": 0, "unjudged": 2, "ran": False}
    assert code == 2
    text, _ = _model_check(monkeypatch, capsys, rows, meta, json_out=False)
    assert "0 judged, 2 unjudged" in text and "NOT RUN" in text and "not a pass" in text


@pytest.mark.usefixtures("cloud_mode")
def test_a_cloud_install_whose_collections_carry_no_content_type_is_not_a_pass(monkeypatch, capsys) -> None:
    rows = [_row("c12", None)]
    counts, code = _model_check(monkeypatch, capsys, rows, {"c12": "voyage-context-3"})
    assert counts == {"judged": 0, "unjudged": 1, "ran": False}
    assert code == 2


@pytest.mark.usefixtures("local_voyage")
def test_a_voyage_profile_install_whose_collections_carry_no_content_type_is_not_a_pass(monkeypatch, capsys) -> None:
    counts, code = _model_check(monkeypatch, capsys, [_row("c12", None)], {"c12": "voyage-context-3"})
    assert (counts["ran"], code) == (False, 2)


@pytest.mark.usefixtures("local_bge")
def test_an_install_with_no_collections_has_nothing_to_judge_and_is_not_flagged(monkeypatch, capsys) -> None:
    counts, code = _model_check(monkeypatch, capsys, [], {})
    assert counts == {"judged": 0, "unjudged": 0, "ran": True}
    assert code == 0
