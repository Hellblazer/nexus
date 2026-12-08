# SPDX-License-Identifier: AGPL-3.0-or-later
"""The two queries ``nx doctor``'s RDR-229 rows carry, run against a real store (RDR-229 P3.1, nexus-p2m1x.17).

The engine's status field gives only COUNTS of the registry's dangling tombstones (a tombstone whose ``superseded_by``
names no row of its tenant) and of its self-id rows (a tombstone whose ``superseded_by_id`` is its own ``collection_id``:
retired, no successor), because ``/v1/status`` is unauthenticated. The doctor rows give the operator a read-only query that
lists those rows by name, to run as ``nexus_admin``. A query copied into a hint can drift from the schema, so each one runs
here on the substrate's registry, seeded with one self-id row, one dangling tombstone and the rows that must NOT match
(a live collection, a tombstone whose successor exists and carries its id), and must return exactly the seeded row.
"""
from __future__ import annotations

import subprocess
import uuid
from pathlib import Path

from nexus.rdr229_completion_health import DANGLING_QUERY, SELF_ID_QUERY
from tests._chunk_seed import _lit
from tests._engine_substrate import ensure_engine

_MODEL = "bge-base-en-v15-768"


def _psql(sql: str) -> list[list[str]]:
    state = ensure_engine()
    proc = subprocess.run(
        [str(Path(state["pg_bin"]) / "psql"), "-h", "127.0.0.1", "-p", str(state["pg_port"]), "-U", state["pg_user"],
         "-d", state["pg_dbname"], "-v", "ON_ERROR_STOP=1", "-A", "-t", "-F", "|", "-1", "-f", "-"],
        input=sql, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return [line.split("|") for line in proc.stdout.splitlines() if line.strip()]


def _ours(query: str, tenant: str) -> list[list[str]]:
    """What *query* returns for this test's tenant: the query text itself, unchanged, as a subselect."""
    return _psql(f"SELECT * FROM ({query.rstrip().rstrip(';')}) q WHERE q.tenant_id = {_lit(tenant)} ORDER BY 1, 2, 3;")


def test_each_query_returns_exactly_the_seeded_row_and_none_of_the_others() -> None:
    tag = uuid.uuid4().hex[:8]
    # A tenant of its own, seeded by the superuser and removed after: the test mints no tenant through the engine, so it adds
    # nothing to the tenant-minting ceiling.
    tenant = f"r7q-{tag}"

    def name(role: str) -> str:
        return f"knowledge__r7q{tag}{role}__{_MODEL}__v1"

    live, successor, stamped, self_id, dangling = (name(r) for r in ("live", "succ", "stamped", "selfid", "dangling"))
    names = [live, successor, stamped, self_id, dangling]

    def insert(n: str) -> str:
        return (
            "INSERT INTO nexus.catalog_collections (tenant_id, name, content_type, owner_id, embedding_model, lifecycle_state) "
            f"VALUES ({_lit(tenant)}, {_lit(n)}, 'knowledge', '1-1', {_lit(_MODEL)}, 'live');"
        )

    def retire(n: str, by: str, id_sql: str) -> str:
        return (
            f"UPDATE nexus.catalog_collections SET superseded_by = {_lit(by)}, superseded_by_id = {id_sql} "
            f"WHERE tenant_id = {_lit(tenant)} AND name = {_lit(n)};"
        )

    own_id = "collection_id"
    successor_id = f"(SELECT collection_id FROM nexus.catalog_collections WHERE tenant_id = {_lit(tenant)} AND name = {_lit(successor)})"
    # A tombstone's id may name any row (the CHECK only wants it non-null), so the dangling case points at the successor's id:
    # it is dangling by NAME and not a self-id row, and the self-id case names a live successor but carries its own id.
    seed = "\n".join([
        *(insert(n) for n in names),
        retire(stamped, successor, successor_id),        # a healthy tombstone: successor exists, id is the successor's
        retire(self_id, successor, own_id),              # self-id row: its successor exists by name, its id is its own
        retire(dangling, f"ghost{tag}", successor_id),   # dangling: no row of this tenant carries that name
    ])
    cleanup = f"DELETE FROM nexus.catalog_collections WHERE tenant_id = {_lit(tenant)} AND name IN ({', '.join(_lit(n) for n in names)});"
    _psql(seed)
    try:
        assert _ours(DANGLING_QUERY, tenant) == [[tenant, "knowledge", dangling]]
        assert _ours(SELF_ID_QUERY, tenant) == [[tenant, "knowledge", self_id]]
        # The unfiltered query runs as written (tenant, content type and name come first, ordered) and holds the seeded rows.
        assert [tenant, "knowledge", dangling] in _psql(DANGLING_QUERY.rstrip().rstrip(";") + ";")
        assert [tenant, "knowledge", self_id] in _psql(SELF_ID_QUERY.rstrip().rstrip(";") + ";")
    finally:
        _psql(cleanup)


import pytest  # noqa: E402 — beside the one test that parametrizes


@pytest.mark.parametrize("with_text_column", [True, False], ids=["column-present", "column-gone"])
def test_each_query_runs_on_both_registry_shapes(with_text_column: bool) -> None:
    """RDR-229 P4.1 A8 (nexus-p2m1x.35): step 5 drops ``catalog_collections.superseded_by`` and keeps ``superseded_by_id``. A hint query that
    names the column then fails with 42703 on the install the operator most needs it on. The queries are column-aware: run on a scratch copy of
    the registry in a schema of its own, rolled back, in both shapes with the SAME seeded rows (a live row, a self-id tombstone and a tombstone
    whose text names a row that does not exist).

    With the column the dangling query must list the dangling row (the control: its assertion can fail, so the empty answer below is a finding
    about the shape and not about the seed). Without the column no text names a missing row, so it lists nothing, and the self-id query still
    lists the retired row, which it finds by the id columns alone.
    """
    assert DANGLING_QUERY.count("nexus.catalog_collections") == 2 and SELF_ID_QUERY.count("nexus.catalog_collections") == 1
    tag = uuid.uuid4().hex[:8]
    tenant = f"r7p41-{tag}"
    scratch = f"p41shape{tag}"

    def on_scratch(query: str) -> str:
        return query.rstrip().rstrip(";").replace("nexus.catalog_collections", f"{scratch}.catalog_collections")

    cols = "tenant_id text, content_type text, name text, collection_id bigint, superseded_by_id bigint"
    if with_text_column:
        cols += ", superseded_by text NOT NULL DEFAULT ''"
    # (id, role, successor id, stored text): the stored text is a label, never the wire's marker; the self-id row names a row that exists
    rows = [(1, "live", "NULL", ""), (2, "selfid", "2", f"k{tag}live"), (3, "dangling", "1", f"ghost{tag}")]

    def seed_row(cid: int, role: str, sid: str, text: str) -> str:
        names = "tenant_id, content_type, name, collection_id, superseded_by_id" + (", superseded_by" if with_text_column else "")
        vals = f"{_lit(tenant)}, 'knowledge', {_lit(f'k{tag}{role}')}, {cid}, {sid}" + (f", {_lit(text)}" if with_text_column else "")
        return f"INSERT INTO {scratch}.catalog_collections ({names}) VALUES ({vals});"

    sql = "\n".join([
        f"CREATE SCHEMA {scratch};",
        f"CREATE TABLE {scratch}.catalog_collections ({cols});",
        *(seed_row(*r) for r in rows),
        f"SELECT 'dangling', * FROM ({on_scratch(DANGLING_QUERY)}) q;",
        f"SELECT 'selfid', * FROM ({on_scratch(SELF_ID_QUERY)}) q;",
        "ROLLBACK;",
    ])
    got = [line for line in _psql(sql) if line and line[0] in ("dangling", "selfid")]
    expected = [["selfid", tenant, "knowledge", f"k{tag}selfid"]]
    if with_text_column:
        expected.insert(0, ["dangling", tenant, "knowledge", f"k{tag}dangling"])
    assert got == expected, got
