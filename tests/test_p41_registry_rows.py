# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P4.1 A8 (nexus-p2m1x.35), the client half of the wire: registry rows are keyed by ``collection_id`` and a label is an index.

Once label reuse lands (P4.1 step 5, Phase G) a tombstone and a live row can hold one label, and the engine's listings and stats send two
rows of that name. A client that keys rows by name silently keeps one of them. These tests pin the rule the client states in one place
(:mod:`nexus.db.rows.registry_rows`) and the sites that read it, each against the SAME rows an engine of today (no ids, one row per
label) and an engine after P4.1 (ids, shared labels, the ``retired_no_successor`` marker) send.
"""
from __future__ import annotations

import pytest

from nexus.db.rows.registry_rows import (
    NO_SUCCESSOR_LABEL,
    by_id,
    by_label,
    is_tombstone,
    label_row,
    label_rows_map,
    retired_labels,
    row_key,
)

LIVE = {"name": "code__a__m__v1", "collection_id": 7, "superseded_by": ""}
OLD = {"name": "code__a__m__v1", "collection_id": 3, "superseded_by": "code__b__m__v1", "superseded_by_id": 9}
DEAD = {"name": "code__a__m__v1", "collection_id": 2, "superseded_by": NO_SUCCESSOR_LABEL, "superseded_by_id": 2}


def test_the_marker_is_the_engines_fixed_text():
    assert NO_SUCCESSOR_LABEL == "retired_no_successor"


@pytest.mark.parametrize("row, tomb", [
    (LIVE, False),
    (OLD, True),
    (DEAD, True),
    ({"name": "x"}, False),                                   # an engine of today sends neither id key for a live row
    ({"name": "x", "superseded_by": "y"}, True),               # and the text alone for a tombstone
    ({"name": "x", "superseded_by": "", "superseded_by_id": None}, False),
    ({"name": "x", "superseded_by_id": 4}, True),              # the id alone names a tombstone
])
def test_is_tombstone_reads_the_id_where_present_and_the_text_otherwise(row, tomb):
    assert is_tombstone(row) is tomb


def test_row_key_is_the_id_when_the_row_has_one_and_the_name_otherwise():
    assert row_key(LIVE) == 7
    assert row_key({"name": "n"}) == "n"
    assert row_key({"name": "n", "collection_id": None}) == "n"


def test_by_id_keeps_every_row_of_a_shared_label():
    rows = by_id([LIVE, OLD, DEAD, {"name": "no-id"}])
    assert set(rows) == {7, 3, 2, "no-id"}


def test_a_label_lists_its_live_row_first_then_tombstones_newest_first():
    assert by_label([DEAD, OLD, LIVE])["code__a__m__v1"] == [LIVE, OLD, DEAD]


def test_label_row_is_the_live_row_else_the_newest_tombstone_else_none():
    assert label_row([DEAD, OLD, LIVE], "code__a__m__v1") is LIVE
    assert label_row([DEAD, OLD], "code__a__m__v1") is OLD
    assert label_row([DEAD, OLD], "other") is None


def test_label_rows_map_never_lets_a_tombstone_replace_the_live_row_of_its_label():
    for order in ([LIVE, OLD, DEAD], [DEAD, OLD, LIVE], [OLD, LIVE]):
        assert label_rows_map(order)["code__a__m__v1"] is LIVE


def test_retired_labels_leaves_out_a_label_that_has_a_live_row():
    other = {"name": "knowledge__x__m__v1", "collection_id": 5, "superseded_by": NO_SUCCESSOR_LABEL, "superseded_by_id": 5}
    assert retired_labels([LIVE, OLD, DEAD, other]) == {"knowledge__x__m__v1"}


def test_retired_labels_of_an_engine_of_today_is_the_old_set():
    rows = [{"name": "a", "superseded_by": "b"}, {"name": "b", "superseded_by": ""}]
    assert retired_labels(rows) == {"a"}


def test_the_marker_and_an_own_id_both_name_no_successor_and_neither_is_a_label():
    from nexus.db.rows.registry_rows import names_no_successor, successor_label  # noqa: PLC0415 — beside the other helpers' tests

    assert names_no_successor(DEAD) and names_no_successor({"name": "x", "collection_id": 4, "superseded_by": "gone", "superseded_by_id": 4})
    assert not names_no_successor(OLD) and not names_no_successor(LIVE)
    assert successor_label(DEAD) == "" and successor_label(LIVE) == ""
    assert successor_label(OLD) == "code__b__m__v1"
