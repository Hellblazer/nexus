# SPDX-License-Identifier: AGPL-3.0-or-later
"""Is a migrated cluster the cluster that was migrated? Asked before the swap (nexus-3rc7t.11).

:func:`take_manifest` records, on the source cluster with its server up and the engine stopped, what the target must
reproduce. :func:`validate_target` runs the target on a private server (:mod:`~nexus.db.pg_upgrade.private_server`)
and checks, in every database that accepts connections:

* each extension is at its control file's default version, and none the source had is missing;
* ``amcheck``: every btree index, and every GIN index where the server has ``gin_index_check``. An index it flags is
  rebuilt with ``REINDEX``, checked again and reported as repaired;
* every table holds the source's row count, also per tenant and collection, and no valid index is missing;
* exact nearest-neighbour search returns the source's results for query vectors drawn from stored embeddings, in the
  largest (tenant, collection) groups and in the default tenant's largest group of every embedding model;
* each HNSW index, the per-collection ones included, recalls enough of the exact top :data:`RECALL_K`, and
  ``EXPLAIN`` shows the search going through that index. One the planner passes over is measured with the table's
  other HNSW indexes dropped inside a rolled-back transaction; one the search still does not use fails as
  unmeasured. Enough is :data:`HNSW_RECALL_THRESHOLD`, or :data:`HNSW_RECALL_ALLOWANCE` under what the same index
  recalled on the source for the same queries, whichever is lower. :func:`take_manifest` measures that with no DDL,
  so an index the source's planner passes over gets no figure there; it, and any other the source could not measure,
  is held to the threshold.

The verdict names every failure; the checks go on past the first. A check that had nothing to examine is a failure.
Tables, vector columns and indexes are read from the catalog, not named here, so an engine layout change needs no
change in this module. The only writes to the target are ``CREATE``/``DROP EXTENSION amcheck`` and ``REINDEX``;
the index drops above are never committed.
"""
from __future__ import annotations

import math
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

import structlog

from nexus.bounded_subprocess import run_bounded
from nexus.db.pg_provision import _sql_literal
from nexus.db.pg_upgrade.private_server import (
    LOG_NAME,
    PrivateServer,
    PrivateServerError,
    PsqlRunner,
    QueryRunner,
    RunnerError,
    SqlError,
)

_log = structlog.get_logger(__name__)

# ── what is accepted, fixed before anything was measured (nexus-3rc7t.11 notes) ──────────────────────────────────

#: Mean recall@10 against exact search on the same rows that is enough for one HNSW index, whatever it did before.
HNSW_RECALL_THRESHOLD: float = 0.95
#: How far under its own recall on the source an index may land, when that is under the threshold.
HNSW_RECALL_ALLOWANCE: float = 0.02
#: ``hnsw.ef_search`` the recall is measured at: the engine's serving floor (``PgSession.DEFAULT_EF_SEARCH_FLOOR``).
HNSW_EF_SEARCH: int = 600
RECALL_K: int = 10
#: Query vectors drawn from each HNSW index's own rows.
HNSW_QUERIES_PER_INDEX: int = 20

#: The exact-search comparison: the largest (tenant, collection) groups of each vector column, this many queries each.
#: On a column that records each row's embedding model, :data:`EVIDENCE_TENANT`'s largest group of every model is
#: compared too: the engine smoke needs that evidence for a model the running engine cannot embed.
MAX_GROUPS_PER_COLUMN: int = 10
EVIDENCE_TENANT: str = "default"
#: A ``nexus.catalog_collections`` row (alias ``cc``) the engine serves: what its stats route lists. The superseded
#: columns are read through ``to_jsonb`` because a source schema need not have them.
SERVING_COLLECTION_SQL: str = (
    "cc.lifecycle_state = 'live' AND COALESCE(to_jsonb(cc) ->> 'superseded_by', '') = ''"
    " AND to_jsonb(cc) ->> 'superseded_by_id' IS NULL"
)
QUERIES_PER_GROUP: int = 5
EXACT_K: int = 10
#: Rows read past :data:`EXACT_K`, so a tie at the tenth place is seen whole.
EXACT_MARGIN: int = 5
#: Two cosine distances this close are one distance: the two pgvector builds need not round the last bit alike.
DISTANCE_TOLERANCE: float = 1e-6

_COSINE = "vector_cosine_ops"
_OPERATORS: Mapping[str, str] = {
    _COSINE: "<=>", "vector_l2_ops": "<->", "vector_ip_ops": "<#>", "vector_l1_ops": "<+>",
}
#: With these off, the only ordered path left is an index scan that returns rows in distance order.
_PROBE_SETTINGS: Mapping[str, str] = {
    "enable_seqscan": "off", "enable_bitmapscan": "off", "enable_sort": "off", "hnsw.ef_search": str(HNSW_EF_SEARCH),
}


class ManifestError(Exception):
    """The source cannot be recorded as it is being read."""


# ── the manifest ──────────────────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class QueryCase:
    """One exact search and what it returned on the source. *grouping* is the collection column, when the table has
    a tenant and collection to filter on."""

    table: str
    column: str
    type_schema: str
    grouping: str | None
    tenant: str | None
    collection: str | None
    query: str
    top: list[tuple[str, float]]


@dataclass
class DatabaseManifest:
    extensions: dict[str, str]
    tables: dict[str, int]
    groups: dict[str, list[tuple[str | None, str | None, int]]]
    indexes: list[tuple[str, str, str]]
    queries: list[QueryCase]
    #: HNSW index name to the recall it had on the source; an index that could not be measured there is absent.
    recall: dict[str, float] = field(default_factory=dict)


@dataclass
class SourceManifest:
    databases: dict[str, DatabaseManifest]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SourceManifest:
        databases = {}
        for name, db in data["databases"].items():
            databases[name] = DatabaseManifest(
                extensions=dict(db["extensions"]),
                tables=dict(db["tables"]),
                groups={t: [(a, b, n) for a, b, n in rows] for t, rows in db["groups"].items()},
                indexes=[(a, b, c) for a, b, c in db["indexes"]],
                queries=[QueryCase(**{**q, "top": [(k, d) for k, d in q["top"]]}) for q in db["queries"]],
                recall=dict(db.get("recall", {})),
            )
        return cls(databases)


# ── the verdict ───────────────────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Failure:
    check: str
    database: str
    subject: str
    detail: str
    #: A recall that was measured and came out under the bar, which a rebuilt index may answer. Every other
    #: ``hnsw_recall`` failure is a measurement that could not be made.
    low_recall: bool = False


@dataclass(frozen=True)
class Repair:
    database: str
    index: str
    error: str


@dataclass(frozen=True)
class Probe:
    database: str
    index: str
    used_index: str | None
    rows: int
    queries: int
    recall: float
    baseline: float | None = None


@dataclass
class ValidationVerdict:
    failures: tuple[Failure, ...] = ()
    repaired: tuple[Repair, ...] = ()
    probes: tuple[Probe, ...] = ()
    examined: dict[str, int] = field(default_factory=dict)
    notes: tuple[str, ...] = ()
    server_log: str = ""

    @property
    def ok(self) -> bool:
        return not self.failures

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, **asdict(self)}


class _Report:
    """Collects a verdict while the checks run."""

    def __init__(self) -> None:
        self.failures: list[Failure] = []
        self.repaired: list[Repair] = []
        self.probes: list[Probe] = []
        self.notes: list[str] = []
        self.examined: dict[str, int] = dict.fromkeys(
            ("databases", "extensions", "btree_indexes", "gin_indexes", "tables_counted", "groups_compared",
             "indexes_compared", "exact_queries", "hnsw_probed", "hnsw_empty"), 0,
        )

    def fail(self, check: str, database: str, subject: str, detail: str, *, low_recall: bool = False) -> None:
        _log.warning("pg_validate_failure", check=check, database=database, subject=subject, detail=detail)
        self.failures.append(Failure(check, database, subject, detail, low_recall))

    def verdict(self) -> ValidationVerdict:
        return ValidationVerdict(
            tuple(self.failures), tuple(self.repaired), tuple(self.probes), self.examined, tuple(self.notes),
        )


# ── SQL ───────────────────────────────────────────────────────────────────────────────────────────────────────
# Every statement starts with a tag naming it: it shows in the server log, and it is what a test's runner answers on.


def _tag(kind: str, subject: str = "") -> str:
    name = f"{kind}|{subject}" if subject else kind
    return f"/*nxv:{name.replace('*/', '* /')}*/"


def _user_schema(alias: str) -> str:
    return f"{alias}.nspname !~ '^pg_' AND {alias}.nspname <> 'information_schema'"


_HAS_COLUMN = (
    "EXISTS (SELECT 1 FROM pg_attribute h WHERE h.attrelid = c.oid AND h.attname = '{name}' AND NOT h.attisdropped)"
)
_COLLECTION_COLUMN = (
    "(SELECT g.attname FROM pg_attribute g WHERE g.attrelid = c.oid AND g.attname IN ('collection_id', 'collection')"
    " AND NOT g.attisdropped AND " + _HAS_COLUMN.format(name="tenant_id")
    + " ORDER BY g.attname = 'collection_id' DESC LIMIT 1)"
)
_RELATION = "format('%I.%I', n.nspname, c.relname)"
_FROM_CLASS = "pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
_FROM_INDEX = (
    "pg_index i JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
    " JOIN pg_am am ON am.oid = c.relam"
)


def _require_unfiltered_role(runner: QueryRunner) -> bool:
    """True when row security does not apply to the connected role, so counts and searches see every row."""
    rows = runner.rows(
        "postgres",
        f"{_tag('role')} SELECT rolsuper OR rolbypassrls AS ok FROM pg_roles WHERE rolname = current_user",
    )
    return bool(rows and rows[0]["ok"])


def _databases(runner: QueryRunner) -> list[str]:
    sql = f"{_tag('databases')} SELECT datname AS name FROM pg_database WHERE datallowconn ORDER BY datname"
    return [r["name"] for r in runner.rows("postgres", sql)]


def _extensions(runner: QueryRunner, database: str) -> list[dict[str, Any]]:
    return runner.rows(database, (
        f"{_tag('extensions')} SELECT e.extname AS name, e.extversion AS version, a.default_version,"
        " format('%I', n.nspname) AS schema FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace"
        " LEFT JOIN pg_available_extensions a ON a.name = e.extname ORDER BY e.extname"
    ))


def _tables(runner: QueryRunner, database: str) -> list[str]:
    """Every relation that holds rows of its own: tables, partition leaves and filled materialized views."""
    return [r["name"] for r in runner.rows(database, (
        f"{_tag('tables')} SELECT {_RELATION} AS name FROM {_FROM_CLASS}"
        f" WHERE (c.relkind = 'r' OR (c.relkind = 'm' AND c.relispopulated)) AND c.relpersistence <> 't'"
        f" AND {_user_schema('n')} ORDER BY 1"
    ))]


def _count(runner: QueryRunner, database: str, table: str) -> int:
    return runner.rows(database, f"{_tag('count', table)} SELECT count(*) AS n FROM ONLY {table}")[0]["n"]


def _grouped_tables(runner: QueryRunner, database: str) -> dict[str, str]:
    """Tables (partitioned parents, not their leaves) with a tenant and a collection, and the collection column."""
    rows = runner.rows(database, (
        f"{_tag('grouped_tables')} SELECT {_RELATION} AS name, {_COLLECTION_COLUMN} AS collection_column"
        f" FROM {_FROM_CLASS} WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition"
        f" AND {_HAS_COLUMN.format(name='tenant_id')}"
        f" AND ({_HAS_COLUMN.format(name='collection_id')} OR {_HAS_COLUMN.format(name='collection')})"
        f" AND {_user_schema('n')} ORDER BY 1"
    ))
    return {r["name"]: r["collection_column"] for r in rows}


def _groups(runner: QueryRunner, database: str, table: str, column: str) -> list[tuple[str | None, str | None, int]]:
    rows = runner.rows(database, (
        f"{_tag('groups', table)} SELECT tenant_id::text AS tenant, {column}::text AS collection, count(*) AS n"
        f" FROM {table} GROUP BY 1, 2 ORDER BY 1, 2"
    ))
    return [(r["tenant"], r["collection"], r["n"]) for r in rows]


def _indexes(runner: QueryRunner, database: str) -> list[tuple[str, str, str]]:
    rows = runner.rows(database, (
        f"{_tag('indexes')} SELECT {_RELATION} AS name, format('%I.%I', tn.nspname, t.relname) AS table_name,"
        f" am.amname AS am FROM {_FROM_INDEX} JOIN pg_class t ON t.oid = i.indrelid"
        " JOIN pg_namespace tn ON tn.oid = t.relnamespace"
        f" WHERE i.indisvalid AND c.relpersistence <> 't' AND {_user_schema('n')} ORDER BY 1"
    ))
    return [(r["name"], r["table_name"], r["am"]) for r in rows]


def _vector_columns(runner: QueryRunner, database: str) -> list[dict[str, Any]]:
    return runner.rows(database, (
        f"{_tag('vector_columns')} SELECT {_RELATION} AS table_name, format('%I', a.attname) AS column_name,"
        f" format('%I', tn.nspname) AS type_schema, {_COLLECTION_COLUMN} AS grouping,"
        f" {_HAS_COLUMN.format(name='embedding_model')} AS model_column"
        f" FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_type ty ON ty.oid = a.atttypid JOIN pg_namespace tn ON tn.oid = ty.typnamespace"
        " WHERE ty.typname = 'vector' AND c.relkind IN ('r', 'p') AND NOT c.relispartition AND a.attnum > 0"
        f" AND NOT a.attisdropped AND c.relpersistence <> 't' AND {_user_schema('n')} ORDER BY 1, 2"
    ))


def _key_expression(runner: QueryRunner, database: str, table: str, column: str) -> str:
    """SQL that names a row of *table* the same way on both clusters: its primary key, else its vector's digest."""
    rows = runner.rows(database, (
        f"{_tag('pk', table)} SELECT format('%I', a.attname) AS name FROM pg_index i"
        " CROSS JOIN LATERAL unnest(i.indkey::int2[]) WITH ORDINALITY AS k(attnum, position)"
        " JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum"
        f" WHERE i.indrelid = {_sql_literal(table)}::regclass AND i.indisprimary ORDER BY k.position"
    ))
    if not rows:
        return f"md5({column}::text)"
    return f"jsonb_build_array({', '.join(r['name'] for r in rows)})::text"


def _vector(type_schema: str, text: str) -> str:
    return f"{_sql_literal(text)}::{type_schema}.vector"


def _nonzero(type_schema: str, column: str) -> str:
    """A row a cosine search can rank: it has a vector, and the vector is not all zeros."""
    return f"{column} IS NOT NULL AND {type_schema}.vector_norm({column}) > 0"


def _group_filter(grouping: str | None, tenant: str | None, collection: str | None) -> str:
    if grouping is None:
        return "TRUE"
    parts = [
        f"{name} IS NULL" if value is None else f"{name} = {_sql_literal(value)}"
        for name, value in (("tenant_id", tenant), (grouping, collection))
    ]
    return " AND ".join(parts)


def _ranked(rows: list[dict[str, Any]]) -> list[tuple[str, float]]:
    return [(r["k"], float(r["d"])) for r in rows]


def _exact_top(
    runner: QueryRunner, database: str, case_table: str, column: str, type_schema: str, where: str, key: str,
    query: str,
) -> list[tuple[str, float]]:
    """The nearest rows by cosine distance, ties broken by key. The ``+ 0`` makes the sort key one that no index
    can serve, so the answer is exact whatever the planner would prefer."""
    distance = f"({column} OPERATOR({type_schema}.<=>) {_vector(type_schema, query)})"
    return _ranked(runner.rows(database, (
        f"{_tag('exact', f'{case_table}.{column}')} SELECT {key} AS k, {distance}::float8 AS d FROM {case_table}"
        f" WHERE {_nonzero(type_schema, column)} AND {where}"
        f" ORDER BY {distance} + 0, 1 LIMIT {EXACT_K + EXACT_MARGIN}"
    )))


# ── taking the manifest ───────────────────────────────────────────────────────────────────────────────────────


def take_manifest(runner: QueryRunner) -> SourceManifest:
    """Record the source cluster. Its server is up and nothing writes to it (the engine is stopped). *runner* must
    connect as a role row security does not apply to; raises :class:`ManifestError` when it does not. No DDL runs on
    the source, not even inside a transaction that is rolled back."""
    if not _require_unfiltered_role(runner):
        raise ManifestError("the source must be read as a superuser: row security hides rows from any other role")
    databases: dict[str, DatabaseManifest] = {}
    for database in _databases(runner):
        grouped = _grouped_tables(runner, database)
        databases[database] = DatabaseManifest(
            extensions={e["name"]: e["version"] for e in _extensions(runner, database)},
            tables={t: _count(runner, database, t) for t in _tables(runner, database)},
            groups={t: _groups(runner, database, t, column) for t, column in grouped.items()},
            indexes=_indexes(runner, database),
            queries=_query_cases(runner, database),
            recall=_baseline_recall(runner, database),
        )
    _log.info(
        "pg_validate_manifest_taken", databases=len(databases),
        queries=sum(len(d.queries) for d in databases.values()),
    )
    return SourceManifest(databases)


def _vector_groups(runner: QueryRunner, database: str, column: Mapping[str, Any]) -> list[dict[str, Any]]:
    table, name, schema, grouping = (column[k] for k in ("table_name", "column_name", "type_schema", "grouping"))
    select = f"tenant_id::text AS tenant, {grouping}::text AS collection" if grouping else (
        "NULL::text AS tenant, NULL::text AS collection"
    )
    tail = "GROUP BY 1, 2" if grouping else "HAVING count(*) > 0"
    groups = runner.rows(database, (
        f"{_tag('vector_groups', f'{table}.{name}')} SELECT {select}, count(*) AS n FROM {table}"
        f" WHERE {_nonzero(schema, name)} {tail} ORDER BY 3 DESC, 1, 2 LIMIT {MAX_GROUPS_PER_COLUMN}"
    ))
    if not grouping or not column.get("model_column"):
        return groups
    # For the chunks of a model to be evidence, the group sampled has to be a collection the engine serves.
    serving = "" if (table, grouping) != ("nexus.chunks", "collection_id") else (
        f" AND {grouping} IN (SELECT cc.collection_id FROM nexus.catalog_collections cc"
        f" WHERE cc.tenant_id = {_sql_literal(EVIDENCE_TENANT)} AND {SERVING_COLLECTION_SQL})"
    )
    by_model = runner.rows(database, (
        f"{_tag('model_groups', f'{table}.{name}')} SELECT DISTINCT ON (embedding_model) {select}, count(*) AS n"
        f" FROM {table} WHERE {_nonzero(schema, name)} AND tenant_id = {_sql_literal(EVIDENCE_TENANT)}"
        f" AND {grouping} IS NOT NULL{serving} GROUP BY embedding_model, tenant_id, {grouping}"
        f" ORDER BY embedding_model, count(*) DESC, {grouping}"
    ))
    taken = {(g["tenant"], g["collection"]) for g in groups}
    return groups + [g for g in by_model if (g["tenant"], g["collection"]) not in taken]


def _query_cases(runner: QueryRunner, database: str) -> list[QueryCase]:
    cases: list[QueryCase] = []
    for column in _vector_columns(runner, database):
        table, name, schema, grouping = (column[k] for k in ("table_name", "column_name", "type_schema", "grouping"))
        groups = _vector_groups(runner, database, column)
        if not groups:
            continue
        key = _key_expression(runner, database, table, name)
        for group in groups:
            where = _group_filter(grouping, group["tenant"], group["collection"])
            sample = runner.rows(database, (
                f"{_tag('sample', f'{table}.{name}')} SELECT {key} AS k, {name}::text AS v FROM {table}"
                f" WHERE {_nonzero(schema, name)} AND {where} ORDER BY md5({key}), 1 LIMIT {QUERIES_PER_GROUP}"
            ))
            cases.extend(
                QueryCase(
                    table, name, schema, grouping, group["tenant"], group["collection"], row["v"],
                    _exact_top(runner, database, table, name, schema, where, key, row["v"]),
                )
                for row in sample
            )
    return cases


# ── comparing results ─────────────────────────────────────────────────────────────────────────────────────────


def _same_distance(a: float, b: float) -> bool:
    if math.isnan(a) or math.isnan(b):
        return math.isnan(a) and math.isnan(b)
    return abs(a - b) <= DISTANCE_TOLERANCE


def ranking_difference(
    source: list[tuple[str, float]], target: list[tuple[str, float]], *, k: int = EXACT_K,
    limit: int = EXACT_K + EXACT_MARGIN,
) -> str | None:
    """Why *target* is not *source*'s ranking, or ``None`` when it is.

    Distances must agree position by position. Keys must agree too, except inside a run of rows at one distance,
    which may come back in any order; a run that reaches the query's *limit* is cut arbitrarily, so only its
    distances are compared.
    """
    if len(source) != len(target):
        return f"{len(target)} results, the source returned {len(source)}"
    for position, ((_, a), (_, b)) in enumerate(zip(source, target, strict=True), start=1):
        if not _same_distance(a, b):
            return f"result {position} is at distance {b!r}, the source's was at {a!r}"
    start = 0
    while start < min(k, len(source)):
        end = start + 1
        while end < len(source) and _same_distance(source[end - 1][1], source[end][1]):
            end += 1
        if not (end == len(source) == limit):
            expected, found = {key for key, _ in source[start:end]}, {key for key, _ in target[start:end]}
            if expected != found:
                return (
                    f"results {start + 1}-{end} are {sorted(found - expected)}, "
                    f"the source's were {sorted(expected - found)}"
                )
        start = end
    return None


# ── the checks ────────────────────────────────────────────────────────────────────────────────────────────────


def _check_extensions(runner: QueryRunner, database: str, source: DatabaseManifest, report: _Report) -> bool:
    """Returns True when the database has the ``vector`` extension."""
    present = {e["name"]: e for e in _extensions(runner, database)}
    for name, ext in present.items():
        report.examined["extensions"] += 1
        if ext["default_version"] is None:
            report.fail("extensions", database, name, "the new bundle has no control file for it")
        elif ext["version"] != ext["default_version"]:
            report.fail(
                "extensions", database, name,
                f"is at {ext['version']}, the control file's default is {ext['default_version']}",
            )
    for name in sorted(set(source.extensions) - set(present)):
        report.fail("extensions", database, name, "installed on the source, not on the target")
    return "vector" in present


def _check_amcheck(runner: QueryRunner, database: str, server_version: int, report: _Report) -> None:
    installed = runner.rows(database, (
        f"{_tag('amcheck_installed')} SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'amcheck')"
        " AS installed"
    ))[0]["installed"]
    if not installed:
        runner.execute(database, f"{_tag('create_amcheck')} CREATE EXTENSION amcheck SCHEMA public")
    try:
        schema = runner.rows(database, (
            f"{_tag('amcheck_schema')} SELECT format('%I', n.nspname) AS schema FROM pg_extension e"
            " JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'amcheck'"
        ))[0]["schema"]
        _check_btree(runner, database, schema, report)
        _check_gin(runner, database, schema, server_version, report)
    finally:
        if not installed:
            try:
                runner.execute(database, f"{_tag('drop_amcheck')} DROP EXTENSION amcheck")
            except SqlError as exc:
                report.fail("amcheck", database, "DROP EXTENSION amcheck", str(exc))


def _index_names(runner: QueryRunner, database: str, method: str) -> list[str]:
    """Every index of *method* with storage of its own, system catalogs and TOAST included."""
    return [r["name"] for r in runner.rows(database, (
        f"{_tag(method)} SELECT {_RELATION} AS name FROM {_FROM_INDEX} WHERE am.amname = '{method}'"
        " AND c.relkind = 'i' AND c.relpersistence <> 't' AND i.indisready AND i.indisvalid ORDER BY 1"
    ))]


def _check_btree(runner: QueryRunner, database: str, schema: str, report: _Report) -> None:
    for index in _index_names(runner, database, "btree"):
        report.examined["btree_indexes"] += 1
        check = (
            f"{_tag('btree_check', index)} SELECT {schema}.bt_index_check("
            f"{_sql_literal(index)}::regclass, true, true)"
        )
        _check_index(runner, database, index, check, report)


def _check_gin(runner: QueryRunner, database: str, schema: str, server_version: int, report: _Report) -> None:
    indexes = _index_names(runner, database, "gin")
    present = runner.rows(database, (
        f"{_tag('has_gin_check')} SELECT to_regprocedure("
        f"{_sql_literal(f'{schema}.gin_index_check(regclass)')}) IS NOT NULL AS present"
    ))[0]["present"]
    for index in indexes:
        if not present:
            if server_version >= 180000:
                report.fail("amcheck", database, index, "this server's amcheck has no gin_index_check")
            else:
                report.notes.append(f"{database}: GIN index {index} not checked, the server has no gin_index_check")
            continue
        report.examined["gin_indexes"] += 1
        check = f"{_tag('gin_check', index)} SELECT {schema}.gin_index_check({_sql_literal(index)}::regclass)"
        _check_index(runner, database, index, check, report)


def _check_index(runner: QueryRunner, database: str, index: str, check: str, report: _Report) -> None:
    """Run one amcheck statement; a flagged index is rebuilt and checked again. Nothing has been written by users to
    the target yet, so a rebuild loses nothing."""
    try:
        runner.execute(database, check)
        return
    except SqlError as exc:
        flagged = str(exc)
    _log.warning("pg_validate_index_flagged", database=database, index=index, error=flagged)
    try:
        runner.execute(database, f"{_tag('reindex', index)} REINDEX INDEX {index}")
        runner.execute(database, check)
    except SqlError as exc:
        report.fail("amcheck", database, index, f"flagged ({flagged}); after REINDEX: {exc}")
        return
    report.repaired.append(Repair(database, index, flagged))


def _check_counts(runner: QueryRunner, database: str, source: DatabaseManifest, report: _Report) -> None:
    present = set(_tables(runner, database))
    for table in sorted(present | set(source.tables)):
        if table not in present:
            report.fail("counts", database, table, "the table is missing on the target")
            continue
        try:
            found = _count(runner, database, table)
        except SqlError as exc:
            report.fail("counts", database, table, str(exc))
            continue
        if table not in source.tables:
            if found:
                report.fail("counts", database, table, f"holds {found} rows and the source had no such table")
            continue
        report.examined["tables_counted"] += 1
        if found != source.tables[table]:
            report.fail("counts", database, table, f"source {source.tables[table]} rows, target {found}")

    grouped = _grouped_tables(runner, database)
    for table, recorded in source.groups.items():
        subject = f"{table} by tenant and collection"
        if table not in grouped:
            report.fail("counts", database, subject, "the table or its collection column is missing on the target")
            continue
        try:
            found_groups = _groups(runner, database, table, grouped[table])
        except SqlError as exc:
            report.fail("counts", database, subject, str(exc))
            continue
        report.examined["groups_compared"] += len(recorded)
        expected = {(a, b): n for a, b, n in recorded}
        actual = {(a, b): n for a, b, n in found_groups}
        wrong = sorted(
            (key for key in expected.keys() | actual.keys() if expected.get(key) != actual.get(key)), key=str,
        )
        if wrong:
            shown = ", ".join(f"{key}: source {expected.get(key, 0)}, target {actual.get(key, 0)}" for key in wrong[:5])
            report.fail("counts", database, subject, f"{len(wrong)} group(s) differ: {shown}")


def _check_index_inventory(runner: QueryRunner, database: str, source: DatabaseManifest, report: _Report) -> None:
    present = set(_indexes(runner, database))
    report.examined["indexes_compared"] += len(source.indexes)
    for name, table, method in sorted(set(source.indexes) - present):
        report.fail("indexes", database, name, f"the {method} index on {table} is missing or invalid on the target")


def _check_exact_search(runner: QueryRunner, database: str, source: DatabaseManifest, report: _Report) -> None:
    if not source.queries:
        if any(_vector_groups(runner, database, column) for column in _vector_columns(runner, database)):
            report.fail(
                "exact_search", database, "non-vacuity", "there are vectors and the source recorded no query",
            )
        return
    keys: dict[tuple[str, str], str] = {}
    for case in source.queries:
        subject = f"{case.table}.{case.column}"
        if case.grouping:
            subject += f" (tenant_id={case.tenant}, {case.grouping}={case.collection})"
        try:
            if (case.table, case.column) not in keys:
                keys[case.table, case.column] = _key_expression(runner, database, case.table, case.column)
            found = _exact_top(
                runner, database, case.table, case.column, case.type_schema,
                _group_filter(case.grouping, case.tenant, case.collection), keys[case.table, case.column], case.query,
            )
        except SqlError as exc:
            report.fail("exact_search", database, subject, str(exc))
            continue
        report.examined["exact_queries"] += 1
        difference = ranking_difference(case.top, found)
        if difference:
            report.fail("exact_search", database, subject, difference)


class _Unmeasured(Exception):
    """No recall could be taken for one HNSW index. *check* is the verdict's check that this fails on the target."""

    def __init__(self, check: str, detail: str) -> None:
        super().__init__(detail)
        self.check = check


def _hnsw_indexes(runner: QueryRunner, database: str) -> list[tuple[dict[str, Any], dict[str, str]]]:
    """Every HNSW index with the other HNSW indexes of its table, itself included, as bare name to qualified."""
    indexes = runner.rows(database, (
        f"{_tag('hnsw_indexes')} SELECT {_RELATION} AS name, format('%I.%I', tn.nspname, t.relname) AS table_name,"
        " format('%I', a.attname) AS column_name, oc.opcname AS opclass, format('%I', ons.nspname) AS type_schema,"
        f" pg_get_expr(i.indpred, i.indrelid) AS predicate FROM {_FROM_INDEX}"
        " JOIN pg_class t ON t.oid = i.indrelid JOIN pg_namespace tn ON tn.oid = t.relnamespace"
        " JOIN pg_opclass oc ON oc.oid = i.indclass[0] JOIN pg_namespace ons ON ons.oid = oc.opcnamespace"
        " LEFT JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]"
        " WHERE am.amname = 'hnsw' AND c.relkind = 'i' AND i.indisvalid AND c.relpersistence <> 't' ORDER BY 1"
    ))
    return [
        (index, {_relname(i["name"]): i["name"] for i in indexes if i["table_name"] == index["table_name"]})
        for index in indexes
    ]


def _baseline_recall(runner: QueryRunner, database: str) -> dict[str, float]:
    """What each HNSW index of the source recalls, searched as it stands: no sibling is dropped there. One that
    cannot be measured, or that the planner passes over, is left out, and the target's copy of it is then held to
    :data:`HNSW_RECALL_THRESHOLD`, which no baseline raises."""
    recall: dict[str, float] = {}
    for index, siblings in _hnsw_indexes(runner, database):
        try:
            probe = _measure(runner, database, index, siblings, isolate=False, notes=[])
        except (SqlError, _Unmeasured) as exc:
            _log.warning("pg_validate_no_baseline", database=database, index=index["name"], detail=str(exc))
            continue
        if probe:
            recall[index["name"]] = probe.recall
    return recall


def _check_hnsw(runner: QueryRunner, database: str, source: DatabaseManifest, report: _Report) -> None:
    probed = 0
    for index, siblings in _hnsw_indexes(runner, database):
        name = index["name"]
        try:
            probe = _measure(runner, database, index, siblings, isolate=True, notes=report.notes)
        except SqlError as exc:
            report.fail("hnsw_recall", database, name, str(exc))
            continue
        except _Unmeasured as exc:
            report.fail(exc.check, database, name, str(exc))
            continue
        if probe is None:
            report.examined["hnsw_empty"] += 1
            continue
        probed += 1
        baseline = source.recall.get(name)
        report.examined["hnsw_probed"] += 1
        report.probes.append(replace(probe, baseline=baseline))
        required = HNSW_RECALL_THRESHOLD
        if baseline is not None:
            required = min(required, baseline - HNSW_RECALL_ALLOWANCE)
        if probe.recall < required - 1e-9:
            before = "not measured" if baseline is None else f"{baseline:.4f}"
            report.fail(
                "hnsw_recall", database, name,
                f"recall@{RECALL_K} {probe.recall:.4f} over {probe.queries} queries, below {required:.4f}"
                f" (on the source: {before})", low_recall=True,
            )
    if source.queries and not probed:
        report.fail("hnsw_recall", database, "non-vacuity", "there are vectors and no HNSW index was examined")


def low_on_source(baseline: float | None) -> bool:
    """Whether the source cluster itself answered an index under :data:`HNSW_RECALL_THRESHOLD`: the recall check
    compares the copy with the source, so it passes such an index."""
    return baseline is not None and baseline < HNSW_RECALL_THRESHOLD


def _relname(qualified: str) -> str:
    return qualified.rsplit(".", 1)[-1].strip('"')


def _drop_targets(runner: QueryRunner, database: str, indexes: Iterable[str]) -> tuple[str, ...]:
    """What ``DROP INDEX`` has to name to take each of *indexes* away: a partition's index goes with its whole tree."""
    targets: list[str] = []
    for index in indexes:
        oid = f"{_sql_literal(index)}::regclass"
        targets.append(runner.rows(database, (
            f"{_tag('hnsw_root', index)} SELECT {_RELATION} AS name FROM {_FROM_CLASS}"
            f" WHERE c.oid = COALESCE(pg_partition_root({oid}), {oid})"
        ))[0]["name"])
    return tuple(dict.fromkeys(targets))


def _measure(
    runner: QueryRunner, database: str, index: Mapping[str, Any], siblings: Mapping[str, str], *, isolate: bool,
    notes: list[str],
) -> Probe | None:
    """Recall and plan of one HNSW index, searched on its own table; ``None`` when it indexes no row. The queries are
    the same on any cluster that holds the same rows. *isolate* lets an index the planner passes over be measured
    with its siblings dropped and rolled back; without it such an index is unmeasured and no DDL is run."""
    name, table, column, opclass, schema, predicate = (
        index[k] for k in ("name", "table_name", "column_name", "opclass", "type_schema", "predicate")
    )
    if column is None or opclass not in _OPERATORS:
        raise _Unmeasured("hnsw_recall", f"cannot be probed (column {column}, operator class {opclass})")
    partial = f"({predicate})" if predicate else "TRUE"
    searchable = _nonzero(schema, column) if opclass == _COSINE else f"{column} IS NOT NULL"
    where = f"{searchable} AND {partial}"
    total = runner.rows(database, f"{_tag('hnsw_rows', name)} SELECT count(*) AS n FROM ONLY {table} WHERE {where}")
    total = total[0]["n"]
    if not total:
        return None
    key = _key_expression(runner, database, table, column)
    samples = runner.rows(database, (
        f"{_tag('hnsw_sample', name)} SELECT {key} AS k, {column}::text AS v FROM ONLY {table} WHERE {where}"
        f" ORDER BY md5({key}), 1 LIMIT {HNSW_QUERIES_PER_INDEX}"
    ))
    recalls: list[float] = []
    dropped: tuple[str, ...] = ()  # the other HNSW indexes, when the planner would take one of them instead
    ann = "hnsw_ann"
    for position, sample in enumerate(samples):
        distance = f"({column} OPERATOR({schema}.{_OPERATORS[opclass]}) {_vector(schema, sample['v'])})"
        select = f"SELECT {key} AS k, {distance}::float8 AS d FROM ONLY {table}"
        exact = _ranked(runner.rows(database, (
            f"{_tag('hnsw_exact', name)} {select} WHERE {where} ORDER BY {distance} + 0, 1 LIMIT {RECALL_K + 1}"
        )))
        search = f"{select} WHERE {partial} ORDER BY {distance} LIMIT {RECALL_K + 1}"
        if position == 0:
            plan = runner.explain(database, f"{_tag('hnsw_explain', name)} {search}", _PROBE_SETTINGS)
            taken = _hnsw_index_in(plan, siblings)
            if taken is None:
                raise _Unmeasured("explain", "the search plan uses no HNSW index; this one is unmeasured")
            if taken != name:
                if not isolate:
                    raise _Unmeasured("hnsw_recall", f"unmeasured: the plan takes {taken}")
                dropped = _drop_targets(runner, database, (i for i in siblings.values() if i != name))
                ann = "hnsw_isolated_ann"
                alone = runner.explain(
                    database, f"{_tag('hnsw_isolated_explain', name)} {search}", _PROBE_SETTINGS,
                    without_indexes=dropped,
                )
                if _hnsw_index_in(alone, {_relname(name): name}) is None:
                    raise _Unmeasured(
                        "hnsw_recall",
                        f"unmeasured: the plan takes {taken}, and does not use this index with {', '.join(dropped)}"
                        " dropped either",
                    )
                notes.append(
                    f"{database}: {name} measured with {', '.join(dropped)} dropped in a rolled-back transaction;"
                    f" the planner takes {taken} otherwise"
                )
        found = _ranked(runner.rows(
            database, f"{_tag(ann, name)} {search}", _PROBE_SETTINGS, without_indexes=dropped,
        ))
        # The query is a stored row; finding itself says nothing about the index, unless it is the only row.
        if total > 1:
            exact = [r for r in exact if r[0] != sample["k"]]
            found = [r for r in found if r[0] != sample["k"]]
        truth = exact[:RECALL_K]
        if truth:
            bound = truth[-1][1] + DISTANCE_TOLERANCE
            # By distance, not by key: a row tied with the tenth is as good an answer as the tenth.
            recalls.append(sum(d <= bound for _, d in found[:RECALL_K]) / len(truth))
    if not recalls:
        raise _Unmeasured("hnsw_recall", f"no query could be measured over {total} rows")
    recall = sum(recalls) / len(recalls)
    _log.info(
        "pg_validate_hnsw_probe", database=database, index=name, dropped=list(dropped), rows=total,
        queries=len(recalls), recall=round(recall, 4),
    )
    return Probe(database, name, name, total, len(recalls), recall)


def _hnsw_index_in(plan: Any, names: Mapping[str, str]) -> str | None:
    """The first of *names* (bare name to qualified) an index node of *plan* scans, or ``None``."""
    pending = [plan]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
        elif isinstance(node, dict):
            if node.get("Index Name") in names:
                return names[node["Index Name"]]
            pending.extend(node.values())
    return None


def validate(runner: QueryRunner, manifest: SourceManifest) -> ValidationVerdict:
    """Check the cluster behind *runner* against *manifest*. Returns a verdict naming every failure; a runner that
    stops answering ends the checks, as a failure."""
    report = _Report()
    database = "postgres"
    try:
        if not _require_unfiltered_role(runner):
            report.fail("role", database, "current_user", "row security applies to it: no count would mean anything")
            return report.verdict()
        server_version = runner.rows(
            database, f"{_tag('server_version')} SELECT current_setting('server_version_num')::int AS num",
        )[0]["num"]
        databases = _databases(runner)
        for name in sorted(set(manifest.databases) - set(databases)):
            report.fail("databases", name, name, "on the source, not on the target")
        compared = [name for name in databases if name in manifest.databases]
        if not compared:
            report.fail("databases", database, "non-vacuity", "no database of the source was found to examine")
            return report.verdict()
        has_vector = False
        for database in compared:
            source = manifest.databases[database]
            report.examined["databases"] += 1
            steps: list[tuple[str, Callable[[], Any]]] = [
                ("extensions", lambda: _check_extensions(runner, database, source, report)),
                ("amcheck", lambda: _check_amcheck(runner, database, server_version, report)),
                ("counts", lambda: _check_counts(runner, database, source, report)),
                ("indexes", lambda: _check_index_inventory(runner, database, source, report)),
                ("exact_search", lambda: _check_exact_search(runner, database, source, report)),
                ("hnsw_recall", lambda: _check_hnsw(runner, database, source, report)),
            ]
            for check, step in steps:
                try:
                    result = step()
                except SqlError as exc:
                    report.fail(check, database, database, str(exc))
                    continue
                if check == "extensions":
                    has_vector = has_vector or result
        if not has_vector:
            report.fail("extensions", database, "non-vacuity", "no database has the vector extension")
    except RunnerError as exc:
        report.fail("runner", database, database, f"validation stopped: {exc}")
    except SqlError as exc:
        report.fail("runner", database, database, f"the cluster could not be listed: {exc}")
    _log.info("pg_validate_done", failures=len(report.failures), repaired=len(report.repaired), **report.examined)
    return report.verdict()


def validate_target(
    bins: Any,
    pgdata: Path,
    manifest: SourceManifest,
    *,
    user: str,
    password: str,
    workdir: Path,
    avoid_ports: Iterable[int] = (),
    run: Callable[..., subprocess.CompletedProcess] = run_bounded,
) -> ValidationVerdict:
    """:func:`validate` on *pgdata*, run on a private server of the new binaries *bins* and stopped again.

    *user* is the cluster superuser; *avoid_ports* names the live cluster's port. The server's log stays at
    ``workdir``, named by the verdict's ``server_log``. A server that does not start, or does not stop, is a failure
    of the verdict: the caller must not swap the cluster in.
    """
    verdict: ValidationVerdict | None = None
    try:
        with PrivateServer(bins, pgdata, workdir, avoid_ports=avoid_ports, run=run) as server:
            runner = PsqlRunner(bins.psql, port=server.port, user=user, password=password)
            verdict = validate(runner, manifest)
    except PrivateServerError as exc:
        _log.warning("pg_validate_failure", check="server", detail=str(exc))
        verdict = verdict or ValidationVerdict()
        verdict.failures += (Failure("server", "", str(pgdata), str(exc)),)
    verdict.server_log = str(workdir / LOG_NAME)
    return verdict
