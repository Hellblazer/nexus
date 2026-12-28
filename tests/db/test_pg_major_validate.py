# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validation of a migrated PostgreSQL cluster before the swap (nexus-3rc7t.11): the unit half.

No server and no engine. The cluster is a table of canned answers behind the query runner the product injects; every
query names itself with a ``/*nxv:<kind>|<subject>*/`` tag, which is what the fake dispatches on. The half that runs a
real PostgreSQL 19 is ``test_pg_major_validate_live.py``.
"""
from __future__ import annotations

import copy
import contextlib
import json
import re
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nexus.db.pg_upgrade import private_server as ps
from nexus.db.pg_upgrade import validate as v
from tests._module_seam import setattr_in

_TAG = re.compile(r"/\*nxv:([a-z0-9_]+)(?:\|(.*?))?\*/")

DB = "nexus"
TABLE = "nexus.chunks"
LEAF = "nexus.chunks_leaf"
EMB = "embedding"
COLUMN = f"{TABLE}.{EMB}"
BTREE = "nexus.chunks_pkey"
GIN = "nexus.chunks_trgm"
HNSW = "nexus.chunks_leaf_embedding_idx"
PCI = "nexus.pci_chunks_leaf_7"

#: Twelve rows at distances far enough apart that no two are a tie.
RANKED = [{"k": f"[{i}]", "d": i / 100} for i in range(12)]


class Cluster:
    """A query runner over canned answers. ``answers[(database, kind, subject)]`` is a list of rows, an exception to
    raise, or a callable taking the cluster."""

    def __init__(self) -> None:
        self.answers: dict[tuple[str, str, str], Any] = {}
        self.executed: list[tuple[str, str]] = []
        self.read: list[tuple[str, str, str]] = []
        self.settings: list[dict] = []
        self.dropped: list[tuple[str, tuple[str, ...]]] = []

    def set(self, kind: str, value: Any, *, subject: str = "", database: str = DB) -> None:
        self.answers[(database, kind, subject)] = value

    def _answer(self, database: str, sql: str) -> Any:
        tag = _TAG.search(sql)
        assert tag, f"query without a tag: {sql[:80]}"
        kind, subject = tag.group(1), tag.group(2) or ""
        self.read.append((database, kind, subject))
        for key in ((database, kind, subject), ("*", kind, subject)):
            if key in self.answers:
                value = self.answers[key]
                if callable(value):
                    value = value(self)
                if isinstance(value, BaseException):
                    raise value
                return value
        raise AssertionError(f"the fake cluster has no answer for {database} {kind} {subject!r}")

    def rows(self, database: str, sql: str, settings: dict | None = None, *, without_indexes: tuple = ()) -> list[dict]:
        self.settings.append(dict(settings or {}))
        self._note_dropped(sql, without_indexes)
        return copy.deepcopy(self._answer(database, sql))

    def explain(self, database: str, sql: str, settings: dict | None = None, *, without_indexes: tuple = ()) -> list:
        self.settings.append(dict(settings or {}))
        self._note_dropped(sql, without_indexes)
        return copy.deepcopy(self._answer(database, sql))

    def _note_dropped(self, sql: str, without_indexes: tuple) -> None:
        if without_indexes:
            self.dropped.append((_TAG.search(sql).group(1), tuple(without_indexes)))

    def execute(self, database: str, sql: str) -> None:
        self.executed.append((database, sql))
        if _TAG.search(sql):
            tag = _TAG.search(sql)
            key = (database, tag.group(1), tag.group(2) or "")
            value = self.answers.get(key)
            if callable(value):
                value = value(self)
            if isinstance(value, BaseException):
                raise value


def _plan(index: str) -> list:
    name = index.split(".")[-1]
    return [{"Plan": {"Node Type": "Limit", "Plans": [{"Node Type": "Index Scan", "Index Name": name}]}}]


def healthy() -> Cluster:
    """One vector table with one HNSW leaf index, one btree and one GIN index; every check passes."""
    c = Cluster()
    for database in ("*",):
        c.set("role", [{"ok": True}], database=database)
        c.set("server_version", [{"num": 190000}], database=database)
    c.set("databases", [{"name": DB}], database="postgres")
    c.set("extensions", [
        {"name": "pg_trgm", "version": "1.6", "default_version": "1.6", "schema": "nexus"},
        {"name": "vector", "version": "1.0.0", "default_version": "1.0.0", "schema": "nexus"},
    ])
    c.set("tables", [{"name": TABLE}, {"name": "nexus.catalog_documents"}])
    c.set("count", [{"n": 12}], subject=TABLE)
    c.set("count", [{"n": 3}], subject="nexus.catalog_documents")
    c.set("grouped_tables", [{"name": TABLE, "collection_column": "collection_id"}])
    c.set("groups", [{"tenant": "t1", "collection": "7", "n": 12}], subject=TABLE)
    c.set("indexes", [
        {"name": BTREE, "table_name": TABLE, "am": "btree"},
        {"name": GIN, "table_name": TABLE, "am": "gin"},
        {"name": HNSW, "table_name": LEAF, "am": "hnsw"},
    ])
    c.set("vector_columns", [{"table_name": TABLE, "column_name": EMB, "type_schema": "nexus",
                              "grouping": "collection_id"}])
    c.set("pk", [{"name": "tenant_id"}, {"name": "chash"}], subject=TABLE)
    c.set("pk", [{"name": "tenant_id"}, {"name": "chash"}], subject=LEAF)
    c.set("vector_groups", [{"tenant": "t1", "collection": "7", "n": 12}], subject=COLUMN)
    c.set("sample", [{"k": "[0]", "v": "[1,0]"}, {"k": "[1]", "v": "[0,1]"}], subject=COLUMN)
    c.set("exact", RANKED, subject=COLUMN)
    c.set("btree", [{"name": BTREE}])
    c.set("gin", [{"name": GIN}])
    c.set("amcheck_installed", [{"installed": False}])
    c.set("amcheck_schema", [{"schema": "public"}])
    c.set("has_gin_check", [{"present": True}])
    c.set("btree_check", [{"checked": True}], subject=BTREE)
    c.set("gin_check", [{"checked": True}], subject=GIN)
    c.set("hnsw_indexes", [{"name": HNSW, "table_name": LEAF, "column_name": EMB, "opclass": "vector_cosine_ops",
                            "type_schema": "nexus", "predicate": None}])
    c.set("hnsw_rows", [{"n": 12}], subject=HNSW)
    c.set("hnsw_sample", [{"k": "[0]", "v": "[1,0]"}], subject=HNSW)
    c.set("hnsw_exact", RANKED, subject=HNSW)
    c.set("hnsw_ann", RANKED, subject=HNSW)
    c.set("hnsw_explain", _plan(HNSW), subject=HNSW)
    return c


@pytest.fixture
def manifest() -> v.SourceManifest:
    return v.take_manifest(healthy())


def _failed(verdict: v.ValidationVerdict) -> set[tuple[str, str]]:
    return {(f.check, f.subject) for f in verdict.failures}


def _checks(verdict: v.ValidationVerdict) -> set[str]:
    return {f.check for f in verdict.failures}


# ── manifest ───────────────────────────────────────────────────────────────────


def test_manifest_records_counts_groups_indexes_and_exact_results(manifest: v.SourceManifest) -> None:
    db = manifest.databases[DB]
    assert db.extensions == {"pg_trgm": "1.6", "vector": "1.0.0"}
    assert db.tables == {TABLE: 12, "nexus.catalog_documents": 3}
    assert db.groups == {TABLE: [("t1", "7", 12)]}
    assert set(db.indexes) == {(BTREE, TABLE, "btree"), (GIN, TABLE, "gin"), (HNSW, LEAF, "hnsw")}
    assert [q.query for q in db.queries] == ["[1,0]", "[0,1]"]
    assert db.queries[0].top[:2] == [("[0]", 0.0), ("[1]", 0.01)]


def test_the_default_tenant_is_sampled_once_for_every_embedding_model() -> None:
    c = healthy()
    c.set("vector_columns", [{"table_name": TABLE, "column_name": EMB, "type_schema": "nexus",
                              "grouping": "collection_id", "model_column": True}])
    largest = [{"tenant": "default", "collection": str(i), "n": 100 - i} for i in range(v.MAX_GROUPS_PER_COLUMN)]
    c.set("vector_groups", largest, subject=COLUMN)
    c.set("model_groups", [largest[0], {"tenant": "default", "collection": "99", "n": 1}], subject=COLUMN)

    queries = v.take_manifest(c).databases[DB].queries

    sampled = [q.collection for q in queries]
    assert set(sampled) == {str(i) for i in range(v.MAX_GROUPS_PER_COLUMN)} | {"99"}
    assert len(sampled) == 2 * (v.MAX_GROUPS_PER_COLUMN + 1)  # the group in both lists is sampled once


def test_manifest_survives_json(manifest: v.SourceManifest) -> None:
    again = v.SourceManifest.from_dict(json.loads(json.dumps(manifest.to_dict())))
    assert again == manifest


def test_manifest_refuses_a_role_that_row_security_applies_to() -> None:
    c = healthy()
    c.set("role", [{"ok": False}], database="*")
    with pytest.raises(v.ManifestError, match="superuser"):
        v.take_manifest(c)


def test_exact_queries_order_by_an_expression_no_index_can_serve() -> None:
    c = healthy()
    seen: list[str] = []
    original = c.rows

    def spy(database: str, sql: str, settings: dict | None = None, **kwargs: Any) -> list[dict]:
        seen.append(sql)
        return original(database, sql, settings, **kwargs)

    c.rows = spy
    v.take_manifest(c)
    exact = [s for s in seen if "/*nxv:exact|" in s]
    assert exact and all("+ 0" in s and "OPERATOR(nexus.<=>)" in s and "::nexus.vector" in s for s in exact)


# ── healthy ────────────────────────────────────────────────────────────────────


def test_a_healthy_target_passes_and_says_what_it_examined(manifest: v.SourceManifest) -> None:
    c = healthy()
    verdict = v.validate(c, manifest)
    assert verdict.ok, verdict.failures
    assert verdict.examined == {
        "databases": 1, "extensions": 2, "btree_indexes": 1, "gin_indexes": 1, "tables_counted": 2,
        "groups_compared": 1, "indexes_compared": 3, "exact_queries": 2, "hnsw_probed": 1, "hnsw_empty": 0,
    }
    assert [(p.index, p.used_index, p.recall) for p in verdict.probes] == [(HNSW, HNSW, 1.0)]
    assert verdict.repaired == ()
    sql = [s for _, s in c.executed]
    assert any("CREATE EXTENSION" in s and "amcheck" in s for s in sql)
    assert any("DROP EXTENSION amcheck" in s for s in sql)
    assert json.loads(json.dumps(verdict.to_dict()))["ok"] is True


def test_an_amcheck_that_was_already_installed_is_left_installed(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("amcheck_installed", [{"installed": True}])
    assert v.validate(c, manifest).ok
    assert not any("DROP EXTENSION" in s for _, s in c.executed)


def test_a_drop_of_amcheck_that_fails_is_a_failure(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("drop_amcheck", ps.SqlError("cannot drop", "2BP01"))
    verdict = v.validate(c, manifest)
    assert ("amcheck", "DROP EXTENSION amcheck") in _failed(verdict)


# ── role, extensions, databases ────────────────────────────────────────────────


def test_a_role_that_row_security_applies_to_fails_before_any_other_check(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("role", [{"ok": False}], database="*")
    verdict = v.validate(c, manifest)
    assert not verdict.ok and _checks(verdict) == {"role"}
    assert c.executed == []


@pytest.mark.parametrize("vector_row, subject", [
    ({"name": "vector", "version": "0.8.7", "default_version": "1.0.0", "schema": "nexus"}, "vector"),
    ({"name": "vector", "version": "1.0.0", "default_version": None, "schema": "nexus"}, "vector"),
])
def test_an_extension_not_at_its_control_default_fails(manifest, vector_row, subject) -> None:
    c = healthy()
    c.set("extensions", [{"name": "pg_trgm", "version": "1.6", "default_version": "1.6", "schema": "nexus"}, vector_row])
    assert ("extensions", subject) in _failed(v.validate(c, manifest))


def test_an_extension_the_source_had_and_the_target_lacks_fails(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("extensions", [{"name": "vector", "version": "1.0.0", "default_version": "1.0.0", "schema": "nexus"}])
    assert ("extensions", "pg_trgm") in _failed(v.validate(c, manifest))


def test_a_database_the_source_had_and_the_target_lacks_fails(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("databases", [], database="postgres")
    verdict = v.validate(c, manifest)
    assert ("databases", DB) in _failed(verdict)


# ── counts and index inventory ─────────────────────────────────────────────────


def test_a_row_count_that_differs_fails(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("count", [{"n": 11}], subject=TABLE)
    verdict = v.validate(c, manifest)
    [failure] = [f for f in verdict.failures if f.check == "counts"]
    assert failure.subject == TABLE and "12" in failure.detail and "11" in failure.detail


def test_a_table_the_target_lacks_fails(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("tables", [{"name": TABLE}])
    assert ("counts", "nexus.catalog_documents") in _failed(v.validate(c, manifest))


@pytest.mark.parametrize("rows, fails", [(0, False), (2, True)])
def test_an_extra_table_on_the_target_fails_only_when_it_holds_rows(manifest, rows, fails) -> None:
    c = healthy()
    c.set("tables", [{"name": TABLE}, {"name": "nexus.catalog_documents"}, {"name": "nexus.extra"}])
    c.set("count", [{"n": rows}], subject="nexus.extra")
    assert (("counts", "nexus.extra") in _failed(v.validate(c, manifest))) is fails


@pytest.mark.parametrize("groups", [
    [{"tenant": "t1", "collection": "7", "n": 11}, {"tenant": "t1", "collection": "8", "n": 1}],
    [],
])
def test_a_tenant_and_collection_count_that_differs_fails(manifest, groups) -> None:
    c = healthy()
    c.set("groups", groups, subject=TABLE)
    assert ("counts", f"{TABLE} by tenant and collection") in _failed(v.validate(c, manifest))


def test_an_index_the_source_had_and_the_target_lacks_fails(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("indexes", [{"name": BTREE, "table_name": TABLE, "am": "btree"},
                      {"name": GIN, "table_name": TABLE, "am": "gin"}])
    assert ("indexes", HNSW) in _failed(v.validate(c, manifest))


# ── amcheck and REINDEX ────────────────────────────────────────────────────────


def _flagged_until_reindexed(index: str):
    def answer(cluster: Cluster):
        if any(f"REINDEX INDEX {index}" in s for _, s in cluster.executed):
            return [{"checked": True}]
        return ps.SqlError(f"index {index} is corrupted", "XX002")

    return answer


@pytest.mark.parametrize("kind, index", [("btree_check", BTREE), ("gin_check", GIN)])
def test_an_index_amcheck_flags_is_reindexed_rechecked_and_reported(manifest, kind, index) -> None:
    c = healthy()
    c.set(kind, _flagged_until_reindexed(index), subject=index)
    verdict = v.validate(c, manifest)
    assert verdict.ok, verdict.failures
    [repair] = verdict.repaired
    assert (repair.database, repair.index) == (DB, index) and "corrupted" in repair.error


@pytest.mark.parametrize("kind, index", [("btree_check", BTREE), ("gin_check", GIN)])
def test_an_index_still_flagged_after_reindex_fails(manifest, kind, index) -> None:
    c = healthy()
    c.set(kind, ps.SqlError("still corrupted", "XX002"), subject=index)
    verdict = v.validate(c, manifest)
    assert ("amcheck", index) in _failed(verdict) and verdict.repaired == ()


def test_a_reindex_that_fails_is_a_failure(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("btree_check", ps.SqlError("corrupted", "XX002"), subject=BTREE)
    c.set("reindex", ps.SqlError("could not create unique index", "23505"), subject=BTREE)
    verdict = v.validate(c, manifest)
    [failure] = [f for f in verdict.failures if f.check == "amcheck"]
    assert "could not create unique index" in failure.detail


def test_a_19_server_without_gin_index_check_fails(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("has_gin_check", [{"present": False}])
    assert ("amcheck", GIN) in _failed(v.validate(c, manifest))


def test_a_server_older_than_18_records_gin_as_not_checked(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("server_version", [{"num": 170012}], database="*")
    c.set("has_gin_check", [{"present": False}])
    verdict = v.validate(c, manifest)
    assert verdict.ok and verdict.examined["gin_indexes"] == 0
    assert any(GIN in note for note in verdict.notes)


# ── exact search ───────────────────────────────────────────────────────────────


def test_exact_search_that_returns_another_row_fails(manifest: v.SourceManifest) -> None:
    c = healthy()
    changed = copy.deepcopy(RANKED)
    changed[2] = {"k": "[99]", "d": 0.02}
    c.set("exact", changed, subject=COLUMN)
    verdict = v.validate(c, manifest)
    assert _checks(verdict) == {"exact_search"}
    assert all(COLUMN in f.subject and "collection_id=7" in f.subject for f in verdict.failures)


def _top(*pairs: tuple[str, float]) -> list[tuple[str, float]]:
    return list(pairs)


@pytest.mark.parametrize("source, target, same", [
    # identical
    (_top(("a", 0.0), ("b", 0.1), ("c", 0.2)), _top(("a", 0.0), ("b", 0.1), ("c", 0.2)), True),
    # two rows within float noise of each other may come back in either order
    (_top(("a", 0.1), ("b", 0.1000001), ("c", 0.3)), _top(("b", 0.1), ("a", 0.1000001), ("c", 0.3)), True),
    # the same swap between rows that are not a tie is a difference
    (_top(("a", 0.1), ("b", 0.2), ("c", 0.3)), _top(("b", 0.1), ("a", 0.2), ("c", 0.3)), False),
    # a moved distance is a difference even with the same keys
    (_top(("a", 0.1), ("b", 0.2)), _top(("a", 0.1), ("b", 0.25)), False),
    # a shorter result is a difference
    (_top(("a", 0.1), ("b", 0.2)), _top(("a", 0.1)), False),
    # a tie cut by the limit: which of the tied rows made it is not compared
    (_top(("a", 0.1), ("b", 0.2), ("c", 0.3), ("d", 0.3)), _top(("a", 0.1), ("b", 0.2), ("c", 0.3), ("e", 0.3)), True),
    # both NaN (a zero vector) count as equal
    (_top(("a", float("nan"))), _top(("a", float("nan"))), True),
])
def test_ranking_comparison(source, target, same) -> None:
    assert (v.ranking_difference(source, target, k=3, limit=4) is None) is same


# ── HNSW recall and EXPLAIN ────────────────────────────────────────────────────


def _ann(hits: int) -> list[dict]:
    """Ten results after self, *hits* of them inside the exact top ten."""
    good = RANKED[1:1 + hits]
    bad = [{"k": f"[x{i}]", "d": 0.9} for i in range(10 - hits)]
    return [RANKED[0], *good, *bad]


def test_recall_below_the_threshold_fails_and_names_the_index(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("hnsw_ann", _ann(9), subject=HNSW)
    verdict = v.validate(c, manifest)
    [failure] = [f for f in verdict.failures if f.check == "hnsw_recall"]
    assert failure.subject == HNSW and "0.9" in failure.detail and str(v.HNSW_RECALL_THRESHOLD) in failure.detail
    assert verdict.probes[0].recall == pytest.approx(0.9)
    assert failure.low_recall


def test_recall_counts_a_tied_row_as_a_hit(manifest: v.SourceManifest) -> None:
    c = healthy()
    tied = copy.deepcopy(RANKED)
    tied[10] = {"k": "[other-row-at-the-same-distance]", "d": RANKED[10]["d"]}
    c.set("hnsw_ann", tied, subject=HNSW)
    verdict = v.validate(c, manifest)
    assert verdict.ok and verdict.probes[0].recall == 1.0


def test_recall_is_measured_at_the_declared_ef_search(manifest: v.SourceManifest) -> None:
    c = healthy()
    assert v.validate(c, manifest).ok
    assert any(s.get("hnsw.ef_search") == str(v.HNSW_EF_SEARCH) and s.get("enable_seqscan") == "off"
               for s in c.settings)


def test_a_plan_that_uses_no_hnsw_index_fails(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("hnsw_explain", [{"Plan": {"Node Type": "Sort", "Plans": [{"Node Type": "Seq Scan"}]}}], subject=HNSW)
    assert ("explain", HNSW) in _failed(v.validate(c, manifest))


def _planner_takes_the_sibling(alone: str, isolated_hits: int = 12) -> Cluster:
    """A leaf with its parent's HNSW index and a per-collection one the planner passes over. *alone* is what the
    plan uses once the sibling is dropped, and *isolated_hits* what a search then finds."""
    c = healthy()
    c.set("hnsw_indexes", [
        {"name": HNSW, "table_name": LEAF, "column_name": EMB, "opclass": "vector_cosine_ops",
         "type_schema": "nexus", "predicate": None},
        {"name": PCI, "table_name": LEAF, "column_name": EMB, "opclass": "vector_cosine_ops",
         "type_schema": "nexus", "predicate": "(collection_id = '7'::bigint)"},
    ])
    for kind, value in (("hnsw_rows", [{"n": 12}]), ("hnsw_sample", [{"k": "[0]", "v": "[1,0]"}]),
                        ("hnsw_exact", RANKED), ("hnsw_ann", RANKED), ("hnsw_explain", _plan(HNSW)),
                        ("hnsw_isolated_explain", _plan(alone)), ("hnsw_isolated_ann", _ann(isolated_hits))):
        c.set(kind, value, subject=PCI)
    c.set("hnsw_root", [{"name": "nexus.chunks_embedding_idx"}], subject=HNSW)
    return c


def test_an_index_the_planner_passes_over_is_measured_with_the_other_dropped(manifest: v.SourceManifest) -> None:
    c = _planner_takes_the_sibling(PCI)

    verdict = v.validate(c, manifest)

    assert verdict.ok, verdict.failures
    assert {p.index: p.used_index for p in verdict.probes} == {HNSW: HNSW, PCI: PCI}
    # The sibling is a partition's index, so what is dropped is the root of its tree.
    assert set(c.dropped) == {
        ("hnsw_isolated_explain", ("nexus.chunks_embedding_idx",)),
        ("hnsw_isolated_ann", ("nexus.chunks_embedding_idx",)),
    }
    assert any(PCI in note and "rolled-back" in note for note in verdict.notes)


def test_a_passed_over_index_is_never_credited_with_its_siblings_recall(manifest: v.SourceManifest) -> None:
    """The sibling answers perfectly; the index itself, searched alone, does not."""
    verdict = v.validate(_planner_takes_the_sibling(PCI, isolated_hits=3), manifest)

    assert _failed(verdict) == {("hnsw_recall", PCI)}
    assert next(p for p in verdict.probes if p.index == PCI).recall < v.HNSW_RECALL_THRESHOLD


def test_an_index_that_cannot_be_measured_fails_by_name(manifest: v.SourceManifest) -> None:
    verdict = v.validate(_planner_takes_the_sibling(HNSW), manifest)

    assert _failed(verdict) == {("hnsw_recall", PCI)}
    assert "unmeasured" in verdict.failures[0].detail and not verdict.failures[0].low_recall
    assert [p.index for p in verdict.probes] == [HNSW] and verdict.examined["hnsw_probed"] == 1


def test_an_empty_hnsw_index_is_counted_not_probed(manifest: v.SourceManifest) -> None:
    c = healthy()
    empty = dict(c.answers[(DB, "hnsw_indexes", "")][0], name="nexus.empty_idx")
    c.set("hnsw_indexes", [c.answers[(DB, "hnsw_indexes", "")][0], empty])
    c.set("hnsw_rows", [{"n": 0}], subject="nexus.empty_idx")
    verdict = v.validate(c, manifest)
    assert verdict.ok and verdict.examined["hnsw_probed"] == 1 and verdict.examined["hnsw_empty"] == 1


def test_an_operator_class_the_check_cannot_probe_fails(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("hnsw_indexes", [{"name": HNSW, "table_name": LEAF, "column_name": EMB, "opclass": "halfvec_cosine_ops",
                            "type_schema": "nexus", "predicate": None}])
    verdict = v.validate(c, manifest)
    assert ("hnsw_recall", HNSW) in _failed(verdict) and not any(f.low_recall for f in verdict.failures)


@pytest.mark.parametrize("kind,answer", [
    ("hnsw_rows", ps.SqlError("could not read block 3", "XX001")),
    ("hnsw_exact", []),
], ids=["sql-error", "no-query-measured"])
def test_a_recall_that_could_not_be_measured_is_not_marked_low(manifest: v.SourceManifest, kind, answer) -> None:
    c = healthy()
    c.set(kind, answer, subject=HNSW)
    verdict = v.validate(c, manifest)
    assert ("hnsw_recall", HNSW) in _failed(verdict) and not any(f.low_recall for f in verdict.failures)


# ── vacuity and aborts ─────────────────────────────────────────────────────────


def test_vector_rows_with_no_hnsw_index_examined_fail(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("hnsw_indexes", [])
    verdict = v.validate(c, manifest)
    assert ("hnsw_recall", "non-vacuity") in _failed(verdict)
    assert not any(f.low_recall for f in verdict.failures)


def test_vector_rows_with_no_recorded_query_fail(manifest: v.SourceManifest) -> None:
    manifest.databases[DB].queries.clear()
    verdict = v.validate(healthy(), manifest)
    assert ("exact_search", "non-vacuity") in _failed(verdict)


def test_an_empty_manifest_fails() -> None:
    c = healthy()
    c.set("databases", [], database="postgres")
    verdict = v.validate(c, v.SourceManifest(databases={}))
    assert ("databases", "non-vacuity") in _failed(verdict)


def test_every_failure_is_named(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("count", [{"n": 1}], subject=TABLE)
    c.set("btree_check", ps.SqlError("corrupted", "XX002"), subject=BTREE)
    c.set("hnsw_ann", _ann(0), subject=HNSW)
    c.set("extensions", [{"name": "vector", "version": "0.8.2", "default_version": "1.0.0", "schema": "nexus"},
                         {"name": "pg_trgm", "version": "1.6", "default_version": "1.6", "schema": "nexus"}])
    assert {"counts", "amcheck", "hnsw_recall", "extensions"} <= _checks(v.validate(c, manifest))


def test_a_query_the_server_refuses_is_a_failure_of_that_check_and_the_rest_run(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("count", ps.SqlError("could not read block 3", "XX001"), subject=TABLE)
    verdict = v.validate(c, manifest)
    assert ("counts", TABLE) in _failed(verdict)
    assert verdict.examined["hnsw_probed"] == 1


def test_a_server_that_goes_away_ends_the_validation_as_failed(manifest: v.SourceManifest) -> None:
    c = healthy()
    c.set("btree_check", ps.RunnerError("server closed the connection unexpectedly"), subject=BTREE)
    verdict = v.validate(c, manifest)
    assert not verdict.ok and ("runner", DB) in _failed(verdict)
    assert verdict.examined.get("hnsw_probed", 0) == 0


# ── the psql runner ────────────────────────────────────────────────────────────


def _done(code: int = 0, out: str = "", err: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["psql"], code, out, err)


def _runner(run) -> ps.PsqlRunner:
    return ps.PsqlRunner(Path("/b/psql"), port=6000, user="su", password="s3cret", run=run)


def test_the_runner_reads_one_json_row_a_line_and_keeps_the_password_off_argv(monkeypatch) -> None:
    monkeypatch.setenv("PGHOSTADDR", "10.0.0.1")
    monkeypatch.setenv("PGSERVICE", "live")
    seen: dict = {}

    def run(argv, **kw):
        seen.update(argv=argv, **kw)
        return _done(out='{"n":1}\n{"n":2}\n')

    assert _runner(run).rows("nexus", "SELECT 1", {"enable_seqscan": "off"}) == [{"n": 1}, {"n": 2}]
    assert "s3cret" not in " ".join(seen["argv"])
    assert seen["env"]["PGPASSWORD"] == "s3cret"
    assert "PGHOSTADDR" not in seen["env"] and "PGSERVICE" not in seen["env"]
    assert "SET enable_seqscan = 'off';" in seen["input"] and "SET row_security = 'off';" in seen["input"]
    assert seen["argv"][seen["argv"].index("-p") + 1] == "6000"


@pytest.mark.parametrize("code, error", [(3, ps.SqlError), (2, ps.RunnerError), (1, ps.RunnerError)])
def test_the_runner_separates_a_refused_statement_from_a_lost_server(code, error) -> None:
    stderr = "psql:<stdin>:4: ERROR:  XX002: item order invariant violated\n"
    with pytest.raises(error) as caught:
        _runner(lambda argv, **kw: _done(code, err=stderr)).execute("nexus", "SELECT 1")
    if error is ps.SqlError:
        assert caught.value.sqlstate == "XX002" and "item order" in str(caught.value)


def test_a_statement_that_times_out_is_a_runner_error() -> None:
    def run(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)

    with pytest.raises(ps.RunnerError, match="did not finish"):
        _runner(run).execute("nexus", "SELECT 1")


# ── the private server ─────────────────────────────────────────────────────────


class Control:
    """Stands in for pg_ctl."""

    def __init__(self, *, running: bool = False, start_code: int = 0, stop_code: int = 0) -> None:
        self.running, self.start_code, self.stop_code = running, start_code, stop_code
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        verb = next(a for a in argv if a in ("status", "start", "stop"))
        if verb == "status":
            return _done(0 if self.running else 3)
        if verb == "start":
            if self.start_code:
                Path(argv[argv.index("-l") + 1]).write_text("FATAL:  could not load library\n")
                return _done(self.start_code, err="pg_ctl: could not start server")
            self.running = True
            return _done()
        if not self.stop_code:
            self.running = False
        return _done(self.stop_code, err="pg_ctl: server does not shut down" if self.stop_code else "")


@pytest.fixture
def cluster_dir(tmp_path: Path) -> Path:
    pgdata = tmp_path / "postgres.next"
    pgdata.mkdir()
    (pgdata / "PG_VERSION").write_text("19\n")
    return pgdata


def _server(cluster_dir: Path, tmp_path: Path, control: Control, **kw) -> ps.PrivateServer:
    bins = SimpleNamespace(pg_ctl=Path("/b/pg_ctl"), psql=Path("/b/psql"))
    return ps.PrivateServer(bins, cluster_dir, tmp_path / "work", run=control, **kw)


def test_the_private_server_listens_on_its_own_port_and_socket_and_stops_on_exit(cluster_dir, tmp_path) -> None:
    control = Control()
    ports = iter([5433, 41999])
    with pytest.raises(KeyError):
        with _server(cluster_dir, tmp_path, control, avoid_ports=[5433], port_finder=lambda: next(ports)) as server:
            assert server.port == 41999
            socket_dir = server.socket_dir
            assert socket_dir is None if sys.platform == "win32" else socket_dir.is_dir()
            raise KeyError("body failed")
    start = next(c for c in control.calls if "start" in c)
    options = start[start.index("-o") + 1]
    assert "-p 41999" in options and "listen_addresses=127.0.0.1" in options
    assert ("unix_socket_directories=" if socket_dir is None else str(socket_dir)) in options
    assert "autovacuum=off" in options
    assert any("stop" in c for c in control.calls) and not control.running
    assert socket_dir is None or not socket_dir.exists()


def test_the_private_server_never_attaches_to_a_running_cluster(cluster_dir, tmp_path) -> None:
    control = Control(running=True)
    with pytest.raises(ps.PrivateServerError, match="already running"):
        with _server(cluster_dir, tmp_path, control):
            pytest.fail("entered")
    assert control.running and not any("stop" in c for c in control.calls)


def test_a_start_that_fails_reports_the_log_and_keeps_it(cluster_dir, tmp_path) -> None:
    control = Control(start_code=1)
    with pytest.raises(ps.PrivateServerError, match="could not load library"):
        with _server(cluster_dir, tmp_path, control):
            pytest.fail("entered")
    assert (tmp_path / "work" / "private-server.log").is_file()


def test_a_server_that_will_not_stop_is_an_error(cluster_dir, tmp_path) -> None:
    control = Control(stop_code=1)
    with pytest.raises(ps.PrivateServerError, match="still running"):
        with _server(cluster_dir, tmp_path, control):
            pass


def test_validate_target_returns_a_verdict_when_the_server_does_not_start(cluster_dir, tmp_path, manifest) -> None:
    verdict = v.validate_target(
        SimpleNamespace(pg_ctl=Path("/b/pg_ctl"), psql=Path("/b/psql")), cluster_dir, manifest,
        user="su", password="p", workdir=tmp_path / "work", run=Control(start_code=1),
    )
    assert not verdict.ok and _checks(verdict) == {"server"}
    assert verdict.server_log == str(tmp_path / "work" / "private-server.log")


# ── stopping on a signal ──────────────────────────────────────────────────────


@pytest.fixture
def seen_by_the_earlier_handler(monkeypatch: pytest.MonkeyPatch):
    """Install a SIGTERM/SIGHUP handler that records what it found, as the process's own would be found."""
    found: list[tuple[int, bool, bool]] = []
    state: dict[str, Any] = {}
    previous = {}

    def handler(signum: int, _frame: object) -> None:
        found.append((signum, state["control"].running, state["server"].socket_dir.exists()))

    for signum in (signal.SIGTERM, signal.SIGHUP):
        previous[signum] = signal.signal(signum, handler)
    yield found, state
    for signum, old in previous.items():
        signal.signal(signum, old)


@pytest.mark.skipif(sys.platform == "win32", reason="SIGHUP and the private server's socket directory are POSIX")
@pytest.mark.parametrize("signum", ["SIGTERM", "SIGHUP"])
@pytest.mark.parametrize("moment", ["start", "body", "stop"])
def test_a_signal_stops_the_server_before_it_is_passed_on(
    cluster_dir, tmp_path, seen_by_the_earlier_handler, signum: str, moment: str,
) -> None:
    found, state = seen_by_the_earlier_handler
    number = getattr(signal, signum)
    earlier = signal.getsignal(number)

    class Signalled(Control):
        def __call__(self, argv, **kw):
            done = super().__call__(argv, **kw)
            if moment in ("start", "stop") and moment in argv:
                signal.raise_signal(number)
            return done

    control = state["control"] = Signalled()
    server = state["server"] = _server(cluster_dir, tmp_path, control)

    # A signal during the final stop interrupts nothing: it is only held until the server is gone.
    with contextlib.nullcontext() if moment == "stop" else pytest.raises(KeyboardInterrupt):
        with server:
            if moment == "body":
                signal.raise_signal(number)
            assert moment != "start", "the start was signalled and must not reach the body"

    assert found == [(number, False, False)], "the server and its socket directory go before the signal is passed on"
    assert signal.getsignal(number) is earlier


@pytest.mark.skipif(sys.platform == "win32", reason="SIGHUP is POSIX")
def test_an_ignored_hangup_stays_ignored(cluster_dir, tmp_path) -> None:
    previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        control = Control()
        with _server(cluster_dir, tmp_path, control):
            signal.raise_signal(signal.SIGHUP)
            assert control.running
    finally:
        signal.signal(signal.SIGHUP, previous)


def test_a_statement_without_an_index_is_rolled_back() -> None:
    scripts: list[str] = []

    def run(argv, **kw):
        scripts.append(kw["input"])
        return _done(out='{"one": 1}\n')

    assert _runner(run).rows("nexus", "SELECT 1 AS one", without_indexes=("nexus.a", "nexus.b")) == [{"one": 1}]
    assert scripts[0].index("BEGIN;") < scripts[0].index("DROP INDEX nexus.a;\nDROP INDEX nexus.b;")
    assert scripts[0].rstrip().endswith("ROLLBACK;")


def _recalling(percent: int) -> Cluster:
    """:func:`healthy` with an HNSW index whose ten queries find *percent* of their hundred true neighbours."""
    c = healthy()
    c.set("hnsw_sample", [{"k": "[0]", "v": "[1,0]"}] * 10, subject=HNSW)
    each, extra = divmod(100 - percent, 10)
    misses = iter([each + (i < extra) for i in range(10)])

    def search(_: Cluster) -> list[dict]:
        rows = copy.deepcopy(RANKED[:11])
        for row in rows[1:1 + next(misses)]:
            row["d"] = 0.9
        return rows

    c.set("hnsw_ann", search, subject=HNSW)
    return c


@pytest.mark.parametrize(("before", "after", "passes"), [
    (90, 89, True), (90, 88, True), (90, 87, False),
    (100, 95, True), (100, 94, False),  # a good index is held to the threshold, not to what it was
    (None, 95, True), (None, 94, False),  # nothing measured on the source
])
def test_an_index_is_held_to_the_lower_of_the_threshold_and_its_own_recall_on_the_source(
    before: int | None, after: int, passes: bool,
) -> None:
    source = _recalling(100 if before is None else before)
    if before is None:
        source.set("hnsw_explain", _plan(BTREE), subject=HNSW)
    manifest = v.SourceManifest.from_dict(json.loads(json.dumps(v.take_manifest(source).to_dict())))
    assert manifest.databases[DB].recall == ({} if before is None else {HNSW: pytest.approx(before / 100)})

    verdict = v.validate(_recalling(after), manifest)

    assert _failed(verdict) == (set() if passes else {("hnsw_recall", HNSW)})
    [probe] = verdict.probes
    assert probe.recall == pytest.approx(after / 100)
    assert probe.baseline == (None if before is None else pytest.approx(before / 100))


def test_the_source_is_searched_as_it_stands_so_a_passed_over_index_gets_no_baseline() -> None:
    """No DDL on the source. The target measures the index alone and holds it to the threshold."""
    source = _planner_takes_the_sibling(PCI, isolated_hits=3)

    manifest = v.take_manifest(source)

    assert source.dropped == [] and source.executed == []
    assert not {kind for _, kind, _ in source.read} & {"hnsw_root", "hnsw_isolated_explain", "hnsw_isolated_ann"}
    assert manifest.databases[DB].recall == {HNSW: pytest.approx(1.0)}

    verdict = v.validate(_planner_takes_the_sibling(PCI, isolated_hits=3), manifest)

    assert _failed(verdict) == {("hnsw_recall", PCI)}
    assert next(p for p in verdict.probes if p.index == PCI).baseline is None


@pytest.mark.parametrize("moment", ["start", "stop"])
def test_windows_ctrl_c_is_delivered_only_after_shutdown(cluster_dir, tmp_path, monkeypatch, moment):
    setattr_in(monkeypatch, ps, "sys.platform", "win32")
    seen = []

    class Signalled(Control):
        def __call__(self, argv, **kw):
            if argv[-1] == moment:
                signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
            return super().__call__(argv, **kw)

    control = Signalled()

    def interrupt(_sig, _frame):
        seen.append(control.running)
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGINT, interrupt)
    try:
        with pytest.raises(KeyboardInterrupt):
            with _server(cluster_dir, tmp_path, control) as server:
                assert moment == "stop"
                assert server.socket_dir is None
        assert seen == [False]
        assert [call[-1] for call in control.calls if call[-1] != "status"] == ["start", "stop"]
        assert not control.running
    finally:
        signal.signal(signal.SIGINT, previous)
