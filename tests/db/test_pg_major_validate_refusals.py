# SPDX-License-Identifier: AGPL-3.0-or-later
"""The refusals of the validation before the swap that no healthy or damaged-data case reaches (nexus-3rc7t.11).

The fake cluster and its answers are ``test_pg_major_validate.py``'s.
"""
from __future__ import annotations

import pytest

from nexus.db.pg_upgrade import private_server as ps
from nexus.db.pg_upgrade import validate as v
from tests.db.test_pg_major_validate import (
    COLUMN,
    DB,
    EMB,
    HNSW,
    LEAF,
    RANKED,
    TABLE,
    Cluster,
    _failed,
    _plan,
    healthy,
    manifest,  # noqa: F401 - fixture
)

_LONELY = "nexus.lonely_idx"
_NO_VECTOR = [{"name": "pg_trgm", "version": "1.6", "default_version": "1.6", "schema": "nexus"}]


def _without_vectors() -> Cluster:
    """The healthy cluster with no ``vector`` extension, no vector column and no HNSW index."""
    c = healthy()
    c.set("extensions", _NO_VECTOR)
    c.set("vector_columns", [])
    c.set("hnsw_indexes", [])
    return c


def test_a_source_with_no_vector_database_is_refused() -> None:
    recorded = v.take_manifest(_without_vectors())

    verdict = v.validate(_without_vectors(), recorded)

    assert not verdict.ok
    assert _failed(verdict) == {("extensions", "non-vacuity")}


@pytest.mark.parametrize("kind,answer", [("hnsw_sample", []), ("hnsw_exact", RANKED[:1])],
                         ids=["no-query-drawn", "no-query-with-a-neighbour"])
def test_a_non_empty_index_with_no_usable_query_is_refused(
    manifest: v.SourceManifest, kind: str, answer: list,  # noqa: F811
) -> None:
    """Twelve rows indexed and nothing to measure: not an empty index, and not a pass."""
    c = healthy()
    first = c.answers[(DB, "hnsw_indexes", "")][0]
    c.set("hnsw_indexes", [first, dict(first, name=_LONELY)])
    for name, value in (("hnsw_rows", [{"n": 12}]), ("hnsw_sample", [{"k": "[0]", "v": "[1,0]"}]),
                        ("hnsw_exact", RANKED), ("hnsw_ann", RANKED), ("hnsw_explain", _plan(_LONELY))):
        c.set(name, value, subject=_LONELY)
    c.set(kind, answer, subject=_LONELY)

    verdict = v.validate(c, manifest)

    assert _failed(verdict) == {("hnsw_recall", _LONELY)}
    assert "no query could be measured" in verdict.failures[0].detail
    assert verdict.examined["hnsw_probed"] == 1 and verdict.examined["hnsw_empty"] == 0


_BY_GROUP = f"{TABLE} by tenant and collection"


def test_a_target_without_the_collection_column_is_refused(manifest: v.SourceManifest) -> None:  # noqa: F811
    c = healthy()
    c.set("grouped_tables", [])

    verdict = v.validate(c, manifest)

    assert _failed(verdict) == {("counts", _BY_GROUP)}
    assert "collection column is missing" in verdict.failures[0].detail


@pytest.mark.parametrize("kind,subject,failed", [
    ("groups", TABLE, ("counts", _BY_GROUP)),
    ("exact", COLUMN, ("exact_search", f"{TABLE}.{EMB} (tenant_id=t1, collection_id=7)")),
    ("hnsw_rows", HNSW, ("hnsw_recall", HNSW)),
    ("extensions", "", ("extensions", DB)),
    ("databases", "", ("runner", "postgres")),
], ids=["group-counts", "exact-search", "hnsw-probe", "a-whole-check", "the-database-list"])
def test_a_statement_the_server_refuses_is_named_and_is_not_a_pass(
    manifest: v.SourceManifest, kind: str, subject: str, failed: tuple[str, str],  # noqa: F811
) -> None:
    c = healthy()
    refused = ps.SqlError("permission denied", "42501")
    c.set(kind, refused, subject=subject, database="postgres" if kind == "databases" else DB)

    verdict = v.validate(c, manifest)

    assert not verdict.ok
    assert failed in _failed(verdict)
    assert any("42501" in f.detail for f in verdict.failures if (f.check, f.subject) == failed)


def test_the_leaf_of_the_healthy_cluster_is_what_these_cases_change() -> None:
    """The cases above replace answers of the healthy cluster; it passes untouched."""
    c = healthy()
    assert c.answers[(DB, "hnsw_indexes", "")][0]["table_name"] == LEAF
    assert v.validate(c, v.take_manifest(healthy())).ok
