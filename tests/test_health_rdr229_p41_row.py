# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: engine
# guards: nexus-p2m1x.35, RDR-229; src/nexus/rdr229_completion_health.py
# class: A
"""RDR-229 P4.1 step 5 (Phase F, nexus-p2m1x.35): ``nx doctor``'s "RDR-229 P4.1" row, from the engine's ``rdr229_completion.p41`` object.

Split from ``test_health_rdr229_completion.py`` (its size cap). The row says where the changesets that wait for the drop move stand: nothing
before the drop move completes or once all have applied, information while a restart can apply them, a warning when they were skipped for another reason.
"""
from __future__ import annotations

from nexus.rdr229_completion_health import P41_LABEL, STEP5_REGISTRY_CHANGESET, check_rdr229_completion

_STEP4 = [f"rdr229-p41-step4-{t}" for t in ("topics", "taxonomy_meta", "chash_remap")]


def _status(p41: object) -> dict:
    field = {
        "gate1": True, "gate2": True, "gate3": True, "gates_holding": 3, "gates_total": 3, "summary": "all hold", "gate3_why": "",
        "gate3_latched": True, "id_index_invalid": False, "gate3_latch_pci_off": False, "labels_total": 16, "labels_incomplete": [],
        "checks_missing": [], "validate_waits": [], "rename_missing": "none",
    }
    if p41 is not None:
        field["p41"] = p41
    return {"rdr229_completion": field}


def _rows(p41: object):
    return [r for r in check_rdr229_completion(_status(p41), counts_reader=lambda: {}) if r.label == P41_LABEL]


def test_no_row_before_the_drop_move_completes_or_when_the_engine_says_nothing() -> None:
    assert _rows(None) == []
    assert _rows({"drop_move_complete": False, "restart_can_help": True, "missing": _STEP4}) == []


def test_no_row_once_every_listed_changeset_has_applied() -> None:
    assert _rows({"drop_move_complete": True, "restart_can_help": True, "missing": []}) == []


def test_a_restart_that_can_help_is_information_and_names_the_registry_changeset_apart() -> None:
    (row,) = _rows({"drop_move_complete": True, "restart_can_help": True, "missing": [*_STEP4, STEP5_REGISTRY_CHANGESET]})
    assert row.ok and not row.warn
    assert "4 changeset(s)" in row.detail and "3 table changeset(s)" in row.detail and "registry changeset" in row.detail
    assert "reuse of a retired collection's label" in row.detail


def test_changesets_skipped_for_another_reason_warn_and_say_where_to_look() -> None:
    (row,) = _rows({"drop_move_complete": True, "restart_can_help": False, "missing": [STEP5_REGISTRY_CHANGESET]})
    assert row.warn and not row.ok
    assert "registry changeset" in row.detail and "table changeset" not in row.detail
    assert any("skip message" in f for f in row.fix_suggestions)


def test_a_malformed_object_is_no_row() -> None:
    assert _rows("nope") == []
    assert _rows({"drop_move_complete": True, "restart_can_help": True, "missing": "x"}) == []
