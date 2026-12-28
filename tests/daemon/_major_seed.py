# SPDX-License-Identifier: AGPL-3.0-or-later
"""Seed and inspect the real Liquibase schema for the PG17 → PG19 tests."""

import json
import re
from collections.abc import Callable
from typing import Any

from tests._chunk_seed import seed_file_include

_TENANT: str = "pg-major-upgrade"
_MODEL: str = "bge-base-en-v15-768"
_COLLECTION: str = "pg-major-upgrade-"
_COLLECTION_COUNT: int = 4
_ROWS_PER_COLLECTION: int = 2048
_ROWS: int = _COLLECTION_COUNT * _ROWS_PER_COLLECTION
_CENTRES: int = 64
_DIM: int = 768
_MIN_COPY_BYTES: int = 16 << 20
_GIN: str = "gin_major_upgrade_metadata"
_PCI: str = "pci_major_upgrade"
_LEAF_FILTER: str = f"tenant_id = '{_TENANT}' AND embedding_model = '{_MODEL}'"

# A smaller version of the spike's 64 centres with noise. Each centre is a
# different unit direction. Hash-derived jitter in every dimension keeps the
# vectors distinct, nonzero and deterministic without session-dependent RNG.
_SEED_CHUNKS: str = f"""
DO $register$
BEGIN
    FOR n IN 1..{_COLLECTION_COUNT} LOOP
        PERFORM pg_temp.nx_seed_collection(
            '{_TENANT}', '{_COLLECTION}' || n, 'knowledge', '{_COLLECTION}' || n, '{_MODEL}'
        );
    END LOOP;
END
$register$;

WITH fixture AS (
    SELECT n, '{_COLLECTION}' || ((n - 1) / {_ROWS_PER_COLLECTION} + 1) AS collection,
           'majorupgrade fixture chunk ' || n AS body,
           jsonb_build_object('cluster', (n - 1) % {_CENTRES}) AS metadata,
           translate(ARRAY(
               SELECT ((d = 1 + ((n - 1) % {_CENTRES}))::int
                       + hashint8(n::bigint * {_DIM} + d) / 107374182400.0)::real
               FROM generate_series(1, {_DIM}) AS dimensions(d)
               ORDER BY d
           )::text, '{{}}', '[]') AS embedding
    FROM generate_series(1, {_ROWS}) AS chunks(n)
), batches AS (
    SELECT collection,
           array_agg(encode(sha256(convert_to(body, 'UTF8')), 'hex') ORDER BY n) AS chashes,
           array_agg(body ORDER BY n) AS bodies,
           array_agg(embedding ORDER BY n) AS embeddings,
           array_agg(metadata ORDER BY n) AS metadata
    FROM fixture
    GROUP BY collection, (n - 1) / 128
)
SELECT sum(pg_temp.nx_seed_chunks(
    '{_TENANT}', collection, chashes, bodies, embeddings, metadata
))
FROM batches;
"""

# Use the actual tenant leaf from tuple routing. The partial index predicate
# and build parameters match the engine PCI builder's ID path.
_BUILD_INDEXES: str = f"""
DO $indexes$
DECLARE
    leaf regclass;
    fixture_collection record;
    index_name text;
BEGIN
    SELECT DISTINCT tableoid::regclass INTO STRICT leaf
    FROM nexus.chunks WHERE {_LEAF_FILTER};

    EXECUTE format('CREATE INDEX %I ON %s USING gin (metadata jsonb_path_ops)', '{_GIN}', leaf);
    FOR fixture_collection IN
        SELECT collection_id, name FROM nexus.catalog_collections
        WHERE tenant_id = '{_TENANT}' ORDER BY name
    LOOP
        index_name := CASE WHEN fixture_collection.name = '{_COLLECTION}1' THEN '{_PCI}'
            ELSE '{_PCI}_' || fixture_collection.collection_id END;
        EXECUTE format(
            'CREATE INDEX %I ON %s USING hnsw (embedding_768 nexus.vector_cosine_ops)'
            ' WITH (m = 16, ef_construction = 200) WHERE collection_id = %L',
            index_name, leaf, fixture_collection.collection_id
        );
    END LOOP;
    EXECUTE format('ANALYZE %s', leaf);
END
$indexes$;

WITH leaf AS (
    SELECT DISTINCT tableoid FROM nexus.chunks WHERE {_LEAF_FILTER}
), relations AS (
    SELECT tableoid AS oid FROM leaf
    UNION ALL
    SELECT reltoastrelid FROM pg_class JOIN leaf ON leaf.tableoid = pg_class.oid
    WHERE reltoastrelid <> 0
    UNION ALL
    SELECT indexrelid FROM pg_index JOIN leaf ON leaf.tableoid = indrelid
)
SELECT max(pg_relation_size(oid)) FROM relations;
"""

_DIGEST_CHUNKS: str = f"""
SET TIME ZONE 'UTC';
SET bytea_output = 'hex';
SET extra_float_digits = 3;
SELECT count(*), md5(string_agg(md5(row_to_json(c)::text), '' ORDER BY collection_id, chash))
FROM nexus.chunks c WHERE {_LEAF_FILTER};
"""


def _plan_nodes(node: dict[str, Any]) -> list[dict[str, Any]]:
    return [node, *(child for plan in node.get("Plans", ()) for child in _plan_nodes(plan))]


def _assert_index_scan(plan: str, index: str, rows: int) -> None:
    nodes = _plan_nodes(json.loads(plan)[0]["Plan"])
    assert any(node.get("Index Name") == index and node.get("Actual Rows") == rows for node in nodes), (
        f"expected {index} to return {rows} rows in the index scan:\n{plan}"
    )


def _check_indexes(sql: Callable[[str], str]) -> None:
    collection = sql(f"""
        SELECT collection_id FROM nexus.catalog_collections
        WHERE tenant_id = '{_TENANT}' AND name = '{_COLLECTION}1'
    """)
    assert collection.isdecimal(), f"missing or invalid seed collection id: {collection!r}"
    predicate = f"{_LEAF_FILTER} AND collection_id = {int(collection)}"
    hnsw = sql(f"""
        SET enable_seqscan = off;
        SET enable_sort = off;
        SET hnsw.ef_search = 100;
        EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF, FORMAT JSON)
        SELECT chash FROM nexus.chunks WHERE {predicate}
        ORDER BY embedding_768 OPERATOR(nexus.<=>)
            (SELECT embedding_768 FROM nexus.chunks WHERE {predicate} ORDER BY chash LIMIT 1)
        LIMIT 10;
    """)
    _assert_index_scan(hnsw, _PCI, 10)

    gin = sql(f"""
        SET enable_seqscan = off;
        SET enable_indexscan = off;
        EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF, FORMAT JSON)
        SELECT chash FROM nexus.chunks WHERE {_LEAF_FILTER} AND metadata @> '{{"cluster":0}}';
    """)
    _assert_index_scan(gin, _GIN, _ROWS // _CENTRES)


def seed(sql: Callable[[str], str]) -> None:
    """Populate an isolated Liquibase database using superuser psql over stdin."""
    count = sql("BEGIN;\n" + seed_file_include() + _SEED_CHUNKS + "\nCOMMIT;")
    assert count == str(_ROWS), f"seed wrote {count!r} chunks, expected {_ROWS}"

    largest = sql(_BUILD_INDEXES)
    assert largest.isdecimal() and int(largest) > _MIN_COPY_BYTES, (
        f"largest seeded relation has {largest!r} bytes, expected more than {_MIN_COPY_BYTES}"
    )
    _check_indexes(sql)


def digest(sql: Callable[[str], str]) -> str:
    """Digest every logical column of the seeded rows and recheck the index scans."""
    count, _, value = sql(_DIGEST_CHUNKS).partition("|")
    assert count == str(_ROWS) and re.fullmatch(r"[0-9a-f]{32}", value), (
        f"expected a chunk digest for {_ROWS} rows, got count={count!r} digest={value!r}"
    )
    _check_indexes(sql)
    return value
