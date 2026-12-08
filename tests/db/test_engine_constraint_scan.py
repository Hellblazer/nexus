# SPDX-License-Identifier: AGPL-3.0-or-later
"""The changelog scan that the fake-engine constraint parity test stands on (nexus-clfse.3).

It runs on a synthetic changelog directory, so each rule has a case of its own, and each skip the scan makes (a rollback,
a comment, a dollar-quoted body, another schema, a ``--`` inside a string) has a case that goes red when the skip is
removed: the planted statement is one the scan would otherwise read as a constraint of the table under test.
"""
from __future__ import annotations

from pathlib import Path

from tests._engine_constraint_scan import (
    DO_DDL_PREFIX, TWIN_SOURCE, _TWIN_ENTRY, _sql_statements, _twin_indexes, _twin_source_text, scan,
)

_PLANT = "ALTER TABLE nexus.t ADD CONSTRAINT planted CHECK (x > 0);"


def _changelog(tmp_path: Path, *files: tuple[str, str]) -> Path:
    """Each file is one changeset whose ``<sql>`` is the given text; *its* comment, XML comment and rollback each carry a
    ``<sql>`` with a planted constraint on the table the tests look at, which the scan must never read."""
    includes = "".join(f'<include file="db/changelog/{name}"/>' for name, _ in files)
    (tmp_path / "db.changelog-master.xml").write_text(
        f'<databaseChangeLog><!-- <include file="db/changelog/ghost.xml"/> -->{includes}</databaseChangeLog>')
    for name, sql in files:
        (tmp_path / name).write_text(
            f"<databaseChangeLog><!-- <sql>{_PLANT}</sql> --><changeSet id='a' author='t'>"
            f"<comment><sql>{_PLANT}</sql></comment><sql>{sql}</sql>"
            f"<rollback><sql>{_PLANT}</sql></rollback></changeSet></databaseChangeLog>")
    return tmp_path


def test_create_table_and_alter_replay_to_the_net_set(tmp_path: Path) -> None:
    changelog = _changelog(
        tmp_path,
        ("a.xml", """
            CREATE TABLE nexus.t (
                tenant_id TEXT NOT NULL,
                name      TEXT NOT NULL DEFAULT 'x',
                note      TEXT,
                CONSTRAINT t_pk PRIMARY KEY (tenant_id, name),
                CONSTRAINT t_note_chk CHECK (note IN ('a', 'b;c'))
            );
            CREATE UNIQUE INDEX t_name_uq ON nexus.t (tenant_id, name) WHERE note IS NULL;
            -- ALTER TABLE nexus.t ADD CONSTRAINT commented_out UNIQUE (note);
        """),
        ("b.xml", """
            ALTER TABLE nexus.t ALTER COLUMN note SET NOT NULL;
            ALTER TABLE nexus.t DROP CONSTRAINT t_pk;
            ALTER TABLE nexus.t ADD CONSTRAINT t_pk2 PRIMARY KEY (tenant_id, name), ADD COLUMN extra INT NOT NULL;
            ALTER TABLE nexus.t ADD CONSTRAINT t_fk FOREIGN KEY (tenant_id) REFERENCES nexus.parent (tenant_id);
            ALTER TABLE nexus.t NO FORCE ROW LEVEL SECURITY;
        """),
        ("c.xml", """
            ALTER TABLE nexus.t DROP CONSTRAINT t_note_chk;
            ALTER TABLE nexus.t ALTER COLUMN note DROP NOT NULL;
            DROP INDEX IF EXISTS nexus.t_name_uq;
        """),
    )
    result = scan({"t"}, changelog)
    assert set(result.of("t")) == {
        "t:notnull:tenant_id", "t:notnull:name", "t:notnull:extra", "t:pk:t_pk2", "t:fk:t_fk",
    }
    assert result.unparsed == []
    assert result.files == 3


def test_a_planted_constraint_in_a_rollback_a_comment_or_an_xml_comment_is_never_read(tmp_path: Path) -> None:
    """Every file carries ``planted`` inside a ``<rollback>``, a ``<comment>`` and an XML comment, each wrapping a
    ``<sql>``. Drop any of the three strips and ``t:check:planted`` appears."""
    result = scan({"t"}, _changelog(tmp_path, ("a.xml", "CREATE TABLE nexus.t (a TEXT NOT NULL);")))
    assert set(result.of("t")) == {"t:notnull:a"}


def test_an_include_inside_an_xml_comment_of_the_master_is_not_followed(tmp_path: Path) -> None:
    """The master names ``ghost.xml`` only inside a comment and no such file exists: reading it would raise."""
    assert scan({"t"}, _changelog(tmp_path, ("a.xml", "CREATE TABLE nexus.t (a TEXT);"))).files == 1


def test_a_dollar_quoted_body_is_not_a_statement_of_the_migration(tmp_path: Path) -> None:
    changelog = _changelog(tmp_path, ("a.xml", """
        CREATE TABLE nexus.t (a TEXT NOT NULL);
        CREATE FUNCTION nexus.f() RETURNS void LANGUAGE plpgsql AS $body$
        BEGIN
            PERFORM 1;
            ALTER TABLE nexus.t ADD CONSTRAINT in_function UNIQUE (a);
        END $body$;
    """))
    assert set(scan({"t"}, changelog).of("t")) == {"t:notnull:a"}


def test_another_schemas_table_of_the_same_name_is_not_the_tracked_table(tmp_path: Path) -> None:
    changelog = _changelog(tmp_path, ("a.xml", """
        CREATE TABLE nexus.t (a TEXT NOT NULL);
        CREATE TABLE staging.t (b TEXT NOT NULL, CONSTRAINT staging_pk PRIMARY KEY (b));
        ALTER TABLE staging.t ADD CONSTRAINT staging_chk CHECK (b <> '');
        ALTER TABLE staging.t ENABLE ROW LEVEL SECURITY;
        CREATE UNIQUE INDEX staging_idx ON staging.t (b);
    """))
    result = scan({"t"}, changelog)
    assert set(result.of("t")) == {"t:notnull:a"}
    assert result.unparsed == []


def test_a_double_dash_inside_a_string_does_not_swallow_the_statements_after_it(tmp_path: Path) -> None:
    changelog = _changelog(tmp_path, ("a.xml", """
        CREATE TABLE nexus.t (a TEXT NOT NULL, note TEXT DEFAULT '-- not a comment; really');
        ALTER TABLE nexus.t ADD CONSTRAINT after_dash UNIQUE (a);
    """))
    assert set(scan({"t"}, changelog).of("t")) == {"t:notnull:a", "t:unique:after_dash"}


def test_a_string_literal_is_kept_in_the_definition(tmp_path: Path) -> None:
    changelog = _changelog(tmp_path, ("a.xml", "CREATE TABLE nexus.t (k TEXT, CONSTRAINT k_chk CHECK (k IN ('a', 'b;c', 'it''s')));"))
    assert scan({"t"}, changelog).of("t")["t:check:k_chk"] == "CHECK (k IN ('a', 'b;c', 'it''s'))"


def test_the_first_statement_of_a_cdata_section_is_read(tmp_path: Path) -> None:
    changelog = _changelog(tmp_path, ("a.xml", "<![CDATA[CREATE TABLE nexus.t (a TEXT NOT NULL); ALTER TABLE nexus.t ADD CONSTRAINT c UNIQUE (a);]]>"))
    assert set(scan({"t"}, changelog).of("t")) == {"t:notnull:a", "t:unique:c"}
    assert _sql_statements("<changeSet><sql><![CDATA[SELECT 1; SELECT 2]]></sql></changeSet>") == ["SELECT 1", "SELECT 2"]


def test_xml_entities_outside_cdata_are_decoded_and_inside_it_left_alone() -> None:
    assert _sql_statements("<sql>SELECT 1 &lt;&gt; 2; <![CDATA[SELECT '&lt;']]></sql>") == ["SELECT 1 <> 2", "SELECT '&lt;'"]


def test_ddl_inside_a_do_block_on_a_tracked_table_is_listed_never_erased(tmp_path: Path) -> None:
    changelog = _changelog(tmp_path, ("a.xml", """
        CREATE TABLE nexus.t (a TEXT NOT NULL);
        DO $x$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'late_uq') THEN
                ALTER TABLE nexus.t ADD CONSTRAINT late_uq UNIQUE (a);
            END IF;
        END $x$;
        DO $y$ BEGIN ALTER TABLE nexus.other ADD CONSTRAINT o UNIQUE (a); END $y$;
        DO $z$ BEGIN ALTER TABLE nexus.t VALIDATE CONSTRAINT late_uq; END $z$;
    """))
    result = scan({"t"}, changelog)
    assert [stmt.startswith(DO_DDL_PREFIX) and "late_uq UNIQUE (a)" in stmt for _, stmt in result.unparsed] == [True]
    assert set(result.of("t")) == {"t:notnull:a"}


def test_dropping_a_column_drops_the_constraints_that_involve_it(tmp_path: Path) -> None:
    """RDR-229 P4.1 drops ``pdf_pipeline.collection``: its NOT NULL, the UNIQUE and the partial index that name it and the
    CHECK that reads it go with it; a constraint on other columns stays."""
    changelog = _changelog(tmp_path, (
        "a.xml", """
        CREATE TABLE nexus.t (tenant_id TEXT NOT NULL, h TEXT NOT NULL, coll TEXT NOT NULL, other TEXT NOT NULL,
            CONSTRAINT t_doc_uq UNIQUE (tenant_id, h, coll), CONSTRAINT t_other_uq UNIQUE (tenant_id, other),
            CONSTRAINT t_chk CHECK ((NULLIF(coll, '') IS NULL) = (cid IS NULL)),
            CONSTRAINT t_str CHECK (other <> 'coll'),
            CONSTRAINT t_fk FOREIGN KEY (tenant_id, coll) REFERENCES nexus.parent (tenant_id, coll));
        CREATE UNIQUE INDEX t_part_uq ON nexus.t (tenant_id, h) WHERE coll = 'x';
        CREATE UNIQUE INDEX t_h_uq ON nexus.t (tenant_id, h);
        ALTER TABLE nexus.t DROP COLUMN coll;
        """))
    assert set(scan({"t"}, changelog).of("t")) == {
        "t:notnull:tenant_id", "t:notnull:h", "t:notnull:other", "t:unique:t_other_uq", "t:check:t_str", "t:unique_index:t_h_uq",
    }


def test_a_drop_of_one_column_leaves_a_constraint_that_only_names_the_columns_prefix(tmp_path: Path) -> None:
    changelog = _changelog(tmp_path, ("a.xml", "CREATE TABLE nexus.t (collection TEXT, collection_id BIGINT, CONSTRAINT t_uq UNIQUE (collection_id)); ALTER TABLE nexus.t DROP COLUMN collection;"))
    assert set(scan({"t"}, changelog).of("t")) == {"t:unique:t_uq"}


def test_a_rename_of_a_tracked_table_is_listed_as_unparsed(tmp_path: Path) -> None:
    changelog = _changelog(
        tmp_path,
        ("a.xml", "CREATE TABLE nexus.gone (a TEXT NOT NULL); CREATE TABLE nexus.kept (a TEXT NOT NULL);"),
        ("b.xml", "DROP TABLE IF EXISTS nexus.gone CASCADE; ALTER TABLE nexus.kept RENAME TO other;"),
    )
    result = scan({"kept", "gone"}, changelog)
    assert result.of("gone") == {}
    assert [stmt for _, stmt in result.unparsed] == ["ALTER TABLE nexus.kept RENAME TO other"]


def test_an_unnamed_constraint_is_keyed_by_its_columns(tmp_path: Path) -> None:
    changelog = _changelog(tmp_path, ("a.xml", "CREATE TABLE nexus.u (a TEXT PRIMARY KEY, b TEXT, UNIQUE (a, b));"))
    assert set(scan({"u"}, changelog).of("u")) == {"u:pk:unnamed(a)", "u:unique:unnamed(a,b)"}


def _twins(tmp_path: Path, entries: str) -> Path:
    src = tmp_path / "ArbiterTwins.java"
    src.write_text(f"public record ArbiterTwins(String table) {{ public static final List<ArbiterTwins> ALL = List.of({entries}); }}")
    return src


def test_primary_key_using_index_takes_the_columns_of_the_changelogs_own_unique_index(tmp_path: Path) -> None:
    """The index is consumed (it is the constraint's index now), the key is the constraint's name, and the columns are the index's."""
    changelog = _changelog(tmp_path, ("a.xml", """
        CREATE TABLE nexus.t (tenant_id TEXT NOT NULL, cid BIGINT NOT NULL, old TEXT, CONSTRAINT t_old_pk PRIMARY KEY (tenant_id, old));
        CREATE UNIQUE INDEX t_id_uq ON nexus.t (tenant_id, cid);
        ALTER TABLE nexus.t DROP COLUMN old;
        ALTER TABLE nexus.t ADD CONSTRAINT t_pk PRIMARY KEY USING INDEX t_id_uq;
    """))
    result = scan({"t"}, changelog, twin_source=None)
    assert set(result.of("t")) == {"t:notnull:tenant_id", "t:notnull:cid", "t:pk:t_pk"}
    assert result.of("t")["t:pk:t_pk"] == "PRIMARY KEY (tenant_id, cid)"
    assert result.unparsed == []


def test_unique_using_index_is_a_unique_constraint_and_an_unnamed_form_takes_the_indexs_name(tmp_path: Path) -> None:
    changelog = _changelog(tmp_path, ("a.xml", """
        CREATE TABLE nexus.t (a TEXT, b TEXT);
        CREATE UNIQUE INDEX t_a_uq ON nexus.t (a);
        CREATE UNIQUE INDEX t_b_uq ON nexus.t (b);
        ALTER TABLE nexus.t ADD CONSTRAINT t_a_c UNIQUE USING INDEX t_a_uq;
        ALTER TABLE nexus.t ADD PRIMARY KEY USING INDEX t_b_uq;
    """))
    assert scan({"t"}, changelog, twin_source=None).of("t") == {"t:unique:t_a_c": "UNIQUE (a)", "t:pk:t_b_uq": "PRIMARY KEY (b)"}


def test_primary_key_using_index_of_a_runtime_built_twin_reads_its_columns_from_the_twin_source(tmp_path: Path) -> None:
    """vectors-094's indexes are built by IdUniqueIndexPass, never in a changelog: their columns come from ArbiterTwins."""
    changelog = _changelog(tmp_path, ("a.xml", """
        CREATE TABLE nexus.t (tenant_id TEXT NOT NULL, collection_id BIGINT NOT NULL);
        ALTER TABLE nexus.t ADD CONSTRAINT idx_t_id_uq PRIMARY KEY USING INDEX idx_t_id_uq;
    """))
    twins = _twins(tmp_path, '''
        new ArbiterTwins("t", "tenant_id, collection", "tenant_id, collection_id", null, "idx_t_id_uq"),
        new ArbiterTwins("t", "tenant_id, collection", "tenant_id, collection_id", null, null)''')
    result = scan({"t"}, changelog, twin_source=twins)
    assert result.of("t")["t:pk:idx_t_id_uq"] == "PRIMARY KEY (tenant_id, collection_id)"
    assert result.unparsed == []


def test_a_using_index_the_scan_cannot_resolve_is_listed_never_skipped(tmp_path: Path) -> None:
    """No index definition anywhere, a twin of another table, a partial index and an expression index each stay visible."""
    changelog = _changelog(tmp_path, ("a.xml", """
        CREATE TABLE nexus.t (a TEXT, b TEXT);
        CREATE UNIQUE INDEX t_part ON nexus.t (a) WHERE b IS NULL;
        CREATE UNIQUE INDEX t_expr ON nexus.t (lower(a));
        ALTER TABLE nexus.t ADD CONSTRAINT c1 PRIMARY KEY USING INDEX ghost_idx;
        ALTER TABLE nexus.t ADD CONSTRAINT c2 UNIQUE USING INDEX other_tables_idx;
        ALTER TABLE nexus.t ADD CONSTRAINT c3 UNIQUE USING INDEX t_part;
        ALTER TABLE nexus.t ADD CONSTRAINT c4 UNIQUE USING INDEX t_expr;
    """))
    twins = _twins(tmp_path, 'new ArbiterTwins("other", "a", "a", null, "other_tables_idx")')
    result = scan({"t"}, changelog, twin_source=twins)
    assert [stmt.split()[-1] for _, stmt in result.unparsed] == ["ghost_idx", "other_tables_idx", "t_part", "t_expr"]
    assert not [k for k in result.of("t") if k.split(":")[1] in ("pk", "unique")]


def test_the_real_vectors_094_promotions_resolve_to_the_id_keys() -> None:
    """The live tree: each USING INDEX promotion of vectors-094 lands as a primary key on the id columns, none is unparsed."""
    tables = {"taxonomy_meta", "canary_query_ring", "chash_remap"}
    assert TWIN_SOURCE.is_file(), f"{TWIN_SOURCE} is missing: the run-time twin indexes cannot be read"
    entries = _twin_source_text(TWIN_SOURCE).count("new ArbiterTwins(")
    twins, unread = _twin_indexes(TWIN_SOURCE)
    assert entries >= 10 and unread == [] and len(twins) == sum(1 for m in _TWIN_ENTRY.finditer(_twin_source_text(TWIN_SOURCE))
                                                                if m.group("idx") != "null"), "every ArbiterTwins entry is read"
    result = scan(tables)
    assert result.unparsed == []
    assert result.of("taxonomy_meta")["taxonomy_meta:pk:idx_taxonomy_meta_id_uq"] == "PRIMARY KEY (tenant_id, collection_id)"
    assert result.of("canary_query_ring")["canary_query_ring:pk:idx_canary_query_ring_id_digest_uq"] == \
        "PRIMARY KEY (tenant_id, collection_id, vector_digest)"
    assert "chash_remap:pk:idx_chash_remap_id_old_id_uq" in result.of("chash_remap")


def test_a_run_time_twin_index_of_a_tracked_table_is_a_unique_index_the_engine_holds(tmp_path: Path) -> None:
    """``idx_pdf_pipeline_id_uq`` is in no changelog; the engine builds it, so a fake of the table owes it."""
    changelog = _changelog(tmp_path, ("a.xml", "CREATE TABLE nexus.t (a TEXT NOT NULL, cid BIGINT NOT NULL);"))
    twins = _twins(tmp_path, '''
        new ArbiterTwins("t", "a", "a, cid", null, "idx_t_id_uq"),
        new ArbiterTwins("t", "a", "a", TOPICS_ROOT, "idx_t_part_uq"),
        new ArbiterTwins("t", "a", "a", null, null),
        new ArbiterTwins("elsewhere", "a", "a", null, "idx_elsewhere_uq")''')
    held = scan({"t"}, changelog, twin_source=twins).of("t")
    assert held["t:unique_index:idx_t_id_uq"] == "(a, cid)"
    assert held["t:unique_index:idx_t_part_uq"] == "(a) WHERE TOPICS_ROOT"
    assert not [k for k in scan({"t"}, changelog, twin_source=twins).constraints if "elsewhere" in k]


def test_a_twin_a_using_index_promotion_spent_is_not_listed_again(tmp_path: Path) -> None:
    changelog = _changelog(tmp_path, ("a.xml", """
        CREATE TABLE nexus.t (a TEXT NOT NULL);
        ALTER TABLE nexus.t ADD CONSTRAINT idx_t_id_uq PRIMARY KEY USING INDEX idx_t_id_uq;
    """))
    twins = _twins(tmp_path, 'new ArbiterTwins("t", "a", "a", null, "idx_t_id_uq")')
    assert set(scan({"t"}, changelog, twin_source=twins).of("t")) == {"t:notnull:a", "t:pk:idx_t_id_uq"}


def test_a_twin_entry_the_scan_cannot_read_and_a_missing_twin_source_are_listed(tmp_path: Path) -> None:
    changelog = _changelog(tmp_path, ("a.xml", "CREATE TABLE nexus.t (a TEXT NOT NULL);"))
    twins = _twins(tmp_path, '''
        new ArbiterTwins("t", "a", "a", null, "idx_t_ok_uq"),
        new ArbiterTwins("t", "a", someMethod(), null, "idx_t_odd_uq")''')
    result = scan({"t"}, changelog, twin_source=twins)
    assert [stmt.split("(")[1].split(",")[0] for _, stmt in result.unparsed] == ['"t"'] and "someMethod" in result.unparsed[0][1]
    assert "t:unique_index:idx_t_ok_uq" in result.of("t") and "t:unique_index:idx_t_odd_uq" not in result.of("t")
    missing = scan({"t"}, changelog, twin_source=tmp_path / "Gone.java")
    assert len(missing.unparsed) == 1 and "missing" in missing.unparsed[0][1]
