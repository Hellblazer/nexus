# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-f7dwp; scripts/data_effect_lint.py,conexus/PENDING_RELEASE.md,docs/tuple-space.md
# class: A
"""nexus-f7dwp: DATA EFFECT disclosure lint for Liquibase changesets.

THE GAP THIS CLOSES. A changeset that changes or deletes EXISTING rows
(tuples-003-2's DELETE of over-4096-byte tuple bodies, tuples-004-1's
irreversible NULL of consumed tuple bodies) was disclosed, before this
lint, only in its own ``<comment>`` prose, a commit message, and
``docs/tuple-space.md`` — no record a DEPLOYER reads carried it
mechanically. ``docs/wire-contract-pending.md`` rightly excludes these (no
wire change) and ``conexus/PENDING_RELEASE.md`` is plugin-only, so there
was no ledger this class of change belonged in at all. For the v0.1.118
engine-release handoff, both effects were stated to conexus only because a
human typed them in by hand.

THE CONVENTION THIS ENFORCES. Every changeset whose forward-running SQL
modifies or removes rows that could already exist on a deployed cluster
must carry a ``DATA EFFECT: ...`` sentence inside its ``<comment>``
element, naming what rows it touches and whether the effect is
reversible. See ``scripts/data_effect_lint.py``'s module docstring for
the full classification rules (what counts as data-effecting, why the
line lives inside ``<comment>`` rather than a floating XML comment, and
the deliberate `ON CONFLICT DO UPDATE` exclusion) — this test file only
wires that classifier to the real changelog tree and enforces it.

NON-VACUITY. ``test_real_changelog_has_data_effecting_changesets`` pins a
floor: the analyzer must find AT LEAST one data-effecting changeset in the
real corpus (63 measured 2026-09-13), so a classifier that silently
matched nothing would fail loudly here rather than passing by finding
nothing to check (the nexus-moht0 vacuous-gate doctrine).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from data_effect_lint import (
    CHANGELOG_DIR,
    DATA_EFFECT_MARKER,
    analyze_changelog,
    check_data_effect_structure,
    classify_changeset,
    extract_data_effect_text,
    has_data_effect_line,
    iter_changesets,
)

pytestmark = pytest.mark.lint


# ---------------------------------------------------------------------------
# Unit tests for the classifier itself
# ---------------------------------------------------------------------------


def test_has_data_effect_line_detects_marker():
    assert has_data_effect_line(f"some prose. {DATA_EFFECT_MARKER} deletes rows.")
    assert not has_data_effect_line("some prose with no marker at all.")
    assert not has_data_effect_line(None)
    assert not has_data_effect_line("")


@pytest.mark.parametrize(
    "sql,expected_kinds",
    [
        ("DELETE FROM nexus.widgets WHERE stale = true;", {"delete"}),
        ("UPDATE nexus.widgets SET name = 'x' WHERE id = 1;", {"update"}),
        ("TRUNCATE nexus.widgets;", {"truncate"}),
        ("DROP TABLE nexus.widgets;", {"drop_table"}),
        ("ALTER TABLE nexus.widgets DROP COLUMN stale;", {"drop_column"}),
        ("DROP SCHEMA scratch;", {"drop_schema"}),
        ("DROP SCHEMA IF EXISTS scratch CASCADE;", {"drop_schema"}),
        (
            "ALTER TABLE nexus.widgets ALTER COLUMN created_at TYPE timestamptz "
            "USING NULLIF(created_at, '')::timestamptz;",
            {"alter_type_using"},
        ),
    ],
)
def test_classify_sql_text_detects_each_data_effecting_shape(sql, expected_kinds):
    reasons = classify_changeset(sql, structured_tags=[])
    assert {r.kind for r in reasons} == expected_kinds


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE nexus.widgets (id int);",
        "ALTER TABLE nexus.widgets ADD COLUMN extra text;",
        "ALTER TABLE nexus.widgets ADD CONSTRAINT widgets_pk PRIMARY KEY (id);",
        "CREATE INDEX idx_widgets_id ON nexus.widgets (id);",
        "GRANT SELECT ON nexus.widgets TO PUBLIC;",
        "CREATE SCHEMA IF NOT EXISTS scratch;",
        "ALTER EXTENSION vector SET SCHEMA nexus;",
        "COMMENT ON SCHEMA scratch IS 'DROP SCHEMA scratch';",
        "ALTER TABLE nexus.widgets VALIDATE CONSTRAINT widgets_chk;",
        # Upsert of NEW/backfill rows -- deliberately NOT flagged (see module
        # docstring): statement-initial keyword is INSERT, not UPDATE.
        "INSERT INTO nexus.widgets (id, name) VALUES (1, 'x') "
        "ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name;",
    ],
)
def test_classify_sql_text_ignores_additive_and_upsert_shapes(sql):
    reasons = classify_changeset(sql, structured_tags=[])
    assert reasons == [], reasons


def test_classify_sql_text_ignores_function_body_dml():
    """A CREATE FUNCTION ... $$ ... $$ body's internal DML is exempt (runs
    later, at call time, under the caller's own context) -- mirrors
    test_changelog_rls_lint.py's identical function-body exemption."""
    sql = """
CREATE OR REPLACE FUNCTION nexus.widget_trash(wid text)
RETURNS void
LANGUAGE plpgsql
SECURITY INVOKER
AS $$
BEGIN
    UPDATE nexus.widgets SET deleted_at = NOW() WHERE id = wid;
END;
$$
"""
    reasons = classify_changeset(sql, structured_tags=[])
    assert reasons == [], reasons


def test_classify_sql_text_does_not_exempt_do_block_dml():
    """A DO $$ ... $$ anonymous block executes IMMEDIATELY at migration time
    (the taxonomy-004-1 ground-truth shape) -- its DML must be scanned like
    top-level SQL, not treated as an exempt function body."""
    sql = """
DO $$
BEGIN
    DELETE FROM nexus.widgets WHERE stale = true;
END $$;
"""
    reasons = classify_changeset(sql, structured_tags=[])
    assert {r.kind for r in reasons} == {"delete"}


# --- nexus-679v1: destructive DDL/DML issued as dynamic SQL inside a DO block --


@pytest.mark.parametrize(
    "sql,expected",
    [
        # EXECUTE <literal>
        ("DO $$ BEGIN EXECUTE 'DELETE FROM nexus.widgets WHERE stale'; END $$;", {("delete", "nexus.widgets")}),
        ("DO $$ BEGIN EXECUTE 'UPDATE nexus.widgets SET n = 1'; END $$;", {("update", "nexus.widgets")}),
        ("DO $$ BEGIN EXECUTE 'TRUNCATE nexus.widgets'; END $$;", {("truncate", "nexus.widgets")}),
        ("DO $$ BEGIN EXECUTE 'DROP TABLE nexus.widgets'; END $$;", {("drop_table", "nexus.widgets")}),
        (
            "DO $$ BEGIN EXECUTE 'ALTER TABLE nexus.widgets DROP COLUMN stale'; END $$;",
            {("drop_column", "nexus.widgets")},
        ),
        # EXECUTE format(<literal>, ...): a table named at run time keeps only
        # its static schema qualifier, never the placeholder
        (
            "DO $$ BEGIN EXECUTE format('DROP TABLE IF EXISTS nexus.%I', t); END $$;",
            {("drop_table", "nexus")},
        ),
        (
            "DO $$ BEGIN EXECUTE format('DELETE FROM %I.%I WHERE k = %L', s, t, 'x'); END $$;",
            {("delete", "")},
        ),
        # a command concatenated from literals and run-time operands
        (
            "DO $$ BEGIN EXECUTE 'ALTER TABLE ' || quote_ident(t) || ' DROP COLUMN stale'; END $$;",
            {("drop_column", "")},
        ),
        # inside a loop, inside a nested BEGIN ... EXCEPTION block, with USING
        (
            "DO $$ DECLARE t text; BEGIN FOREACH t IN ARRAY ARRAY['a','b'] LOOP BEGIN "
            "EXECUTE format('TRUNCATE nexus.%I', t) USING 1; "
            "EXCEPTION WHEN insufficient_privilege THEN RAISE NOTICE 'skip'; END; END LOOP; END $$;",
            {("truncate", "nexus")},
        ),
        # an escaped quote inside the dynamic text
        (
            "DO $$ BEGIN EXECUTE 'DELETE FROM nexus.widgets WHERE k = ''x'''; END $$;",
            {("delete", "nexus.widgets")},
        ),
        # case-insensitive
        ("DO $$ BEGIN execute 'drop table nexus.widgets'; END $$;", {("drop_table", "nexus.widgets")}),
        # DROP SCHEMA, as a literal and with the name known only at run time
        ("DO $$ BEGIN EXECUTE 'DROP SCHEMA scratch'; END $$;", {("drop_schema", "scratch")}),
        # a wholly run-time name behind IF EXISTS is no name, never the word IF
        ("DO $$ BEGIN EXECUTE format('DROP TABLE IF EXISTS %I', t); END $$;", {("drop_table", "")}),
        ("DO $$ BEGIN EXECUTE format('ALTER TABLE IF EXISTS %I DROP COLUMN c', t); END $$;", {("drop_column", "")}),
        ("DO $$ BEGIN EXECUTE format('DROP SCHEMA IF EXISTS %I CASCADE', s); END $$;", {("drop_schema", "")}),
    ],
)
def test_classify_detects_destructive_dynamic_sql_in_a_do_block(sql, expected):
    reasons = classify_changeset(sql, structured_tags=[])
    assert {(r.kind, r.table) for r in reasons} == expected, reasons


@pytest.mark.parametrize(
    "sql",
    [
        "GRANT EXECUTE ON FUNCTION nexus.f() TO nexus_svc;",
        "REVOKE EXECUTE ON FUNCTION nexus.f() FROM PUBLIC;",
        "CREATE TRIGGER t AFTER INSERT ON nexus.widgets FOR EACH ROW EXECUTE FUNCTION nexus.f();",
        "DO $$ BEGIN EXECUTE 'ALTER EXTENSION vector SET SCHEMA nexus'; END $$;",
        "DO $$ BEGIN EXECUTE 'ALTER TABLE nexus.widgets NO FORCE ROW LEVEL SECURITY'; END $$;",
        "DO $$ BEGIN EXECUTE 'SELECT count(*) FROM nexus.widgets' INTO n; END $$;",
        "DO $$ BEGIN EXECUTE format('CREATE INDEX i ON nexus.%I (id)', t); END $$;",
        # the destructive words are DATA, not a command: a notice and a
        # non-EXECUTE statement's literal
        "DO $$ BEGIN RAISE NOTICE 'DROP TABLE nexus.widgets'; END $$;",
        "INSERT INTO nexus.notes (body) VALUES ('EXECUTE ''DELETE FROM nexus.widgets''');",
    ],
)
def test_classify_ignores_non_destructive_or_non_dynamic_execute(sql):
    assert classify_changeset(sql, structured_tags=[]) == []


def test_staging_6_drop_landing_schema_is_classified_from_its_real_body():
    """The changeset that exposed the gap: it DROPs seven tables through
    EXECUTE format('DROP TABLE IF EXISTS staging.%I', t) in a DO block and the
    classifier used to report no data effect at all."""
    (cs,) = [
        c
        for c in iter_changesets(CHANGELOG_DIR, "staging-003-drop-landing-schema.xml")
        if c.changeset_id == "staging-6-drop-landing-schema"
    ]
    reasons = classify_changeset(cs.sql_text, cs.structured_tags)
    assert [r.kind for r in reasons] == ["drop_table", "drop_schema"], reasons
    assert "staging.%I" in reasons[0].statement
    assert reasons[1].table == "staging" and "only on an empty schema" in reasons[1].detail
    assert has_data_effect_line(cs.comment_text)
    assert check_data_effect_structure(cs.comment_text, reasons) == []


def test_real_changelog_lists_staging_6_as_data_effecting():
    result = analyze_changelog()
    assert "staging-6-drop-landing-schema" in {f.changeset.changeset_id for f in result.data_effecting}


def test_structured_change_tags_are_detected():
    reasons = classify_changeset("", structured_tags=["delete", "dropColumn"])
    assert {r.kind for r in reasons} == {"structured:delete", "structured:dropColumn"}


def test_structured_modify_data_type_and_truncate_table_tags_are_detected():
    reasons = classify_changeset("", structured_tags=["modifyDataType", "truncateTable"])
    assert {r.kind for r in reasons} == {
        "structured:modifyDataType",
        "structured:truncateTable",
    }


def test_census_predicate_keeps_real_string_literals():
    """DataEffectReason.statement must carry the statement's REAL literal
    values, not the classifier's internal blanked-for-matching copy (nexus-
    f7dwp code-review finding): a census predicate built from a blanked
    '' loses the actual value a deployer needs to build a SELECT count(*)
    probe against."""
    sql = "UPDATE nexus.widgets SET status = 'archived' WHERE owner = 'legacy';"
    reasons = classify_changeset(sql, structured_tags=[])
    assert len(reasons) == 1
    assert reasons[0].statement == "UPDATE nexus.widgets SET status = 'archived' WHERE owner = 'legacy'"


@pytest.mark.parametrize(
    "sql,expected_kinds",
    [
        # nexus-kjecx (1): _DELETE_RE/_UPDATE_RE anchor at statement start,
        # so a CTE-led statement bypassed the classifier entirely.
        (
            "WITH stale AS (SELECT id FROM nexus.widgets WHERE flag) "
            "DELETE FROM nexus.widgets WHERE id IN (SELECT id FROM stale);",
            {"delete"},
        ),
        (
            "WITH stale AS (SELECT id FROM nexus.widgets WHERE flag) "
            "UPDATE nexus.widgets SET note = '' WHERE id IN (SELECT id FROM stale);",
            {"update"},
        ),
        # RECURSIVE, and a CTE body containing its own nested parens --
        # balanced-paren scanning, not a fixed-depth regex.
        (
            "WITH RECURSIVE tree AS ("
            "SELECT id FROM nexus.widgets WHERE parent_id IS NULL "
            "UNION ALL "
            "SELECT w.id FROM nexus.widgets w JOIN tree t ON (w.parent_id = t.id)"
            ") DELETE FROM nexus.widgets WHERE id IN (SELECT id FROM tree);",
            {"delete"},
        ),
        # Two CTEs, comma-separated.
        (
            "WITH a AS (SELECT 1), b AS (SELECT 2) "
            "DELETE FROM nexus.widgets WHERE id = 1;",
            {"delete"},
        ),
    ],
)
def test_classify_sql_text_detects_cte_led_dml(sql, expected_kinds):
    reasons = classify_changeset(sql, structured_tags=[])
    assert {r.kind for r in reasons} == expected_kinds, reasons


def test_classify_sql_text_reports_a_second_table_of_the_same_kind():
    """nexus-kjecx (2): reasons were deduplicated by KIND alone, so a second
    DELETE (or UPDATE, ...) on a DIFFERENT table in the same changeset left
    that second table unreported to check_data_effect_structure."""
    sql = (
        "DELETE FROM nexus.widgets WHERE stale = true; "
        "DELETE FROM nexus.gadgets WHERE stale = true;"
    )
    reasons = classify_changeset(sql, structured_tags=[])
    assert {r.kind for r in reasons} == {"delete"}
    assert {r.table for r in reasons} == {"nexus.widgets", "nexus.gadgets"}
    # A DATA EFFECT line naming only the first table must still be flagged
    # for the second, unmentioned one.
    comment = "DATA EFFECT: DELETEs nexus.widgets rows where stale is true; irreversible."
    problems = check_data_effect_structure(comment, reasons)
    assert any("nexus.gadgets" in p for p in problems), problems


def test_classify_sql_text_still_dedups_a_true_repeat_on_the_same_table():
    sql = (
        "DELETE FROM nexus.widgets WHERE stale = true; "
        "DELETE FROM nexus.widgets WHERE also_stale = true;"
    )
    reasons = classify_changeset(sql, structured_tags=[])
    assert len(reasons) == 1
    assert reasons[0].table == "nexus.widgets"


def test_extract_table_populates_reason_table_field():
    cases = [
        ("DELETE FROM nexus.widgets WHERE stale = true;", "nexus.widgets"),
        ("UPDATE nexus.widgets SET name = 'x' WHERE id = 1;", "nexus.widgets"),
        ("TRUNCATE nexus.widgets;", "nexus.widgets"),
        ("DROP TABLE nexus.widgets;", "nexus.widgets"),
        ("ALTER TABLE nexus.widgets DROP COLUMN stale;", "nexus.widgets"),
        (
            "ALTER TABLE nexus.widgets ALTER COLUMN created_at TYPE timestamptz "
            "USING NULLIF(created_at, '')::timestamptz;",
            "nexus.widgets",
        ),
    ]
    for sql, expected_table in cases:
        reasons = classify_changeset(sql, structured_tags=[])
        assert len(reasons) == 1, (sql, reasons)
        assert reasons[0].table == expected_table, (sql, reasons)


@pytest.mark.parametrize(
    "sql,expected_table",
    [
        # nexus-kjecx: _extract_table no-op'd on DELETE FROM ONLY (a
        # partitioned/inherited-table qualifier) and on a quoted identifier.
        ("DELETE FROM ONLY nexus.widgets WHERE stale = true;", "nexus.widgets"),
        ('DELETE FROM "Widgets" WHERE stale = true;', "Widgets"),
        ("UPDATE ONLY nexus.widgets SET name = 'x' WHERE id = 1;", "nexus.widgets"),
        ("TRUNCATE ONLY nexus.widgets;", "nexus.widgets"),
    ],
)
def test_extract_table_handles_only_qualifier_and_quoted_identifiers(sql, expected_table):
    reasons = classify_changeset(sql, structured_tags=[])
    assert len(reasons) == 1, (sql, reasons)
    assert reasons[0].table == expected_table, (sql, reasons)


# ---------------------------------------------------------------------------
# extract_data_effect_text -- the wrapped-sentence extraction (nexus-f7dwp
# critic ship-blocker: a line-scan silently truncated 44/63 real lines)
# ---------------------------------------------------------------------------


def test_extract_data_effect_text_returns_full_wrapped_sentence():
    """The real house style: DATA EFFECT wraps across physical lines with
    leading indentation on the continuation. The old
    ``line for line in comment.splitlines() if MARKER in line`` extraction
    kept only the FIRST physical line -- this must return the whole
    sentence, whitespace-normalized."""
    comment = (
        "Backfills a column. DATA EFFECT: UPDATEs nexus.gadgets.note to ''\n"
        "            for every NULL row; reversible."
    )
    text = extract_data_effect_text(comment)
    assert text == "DATA EFFECT: UPDATEs nexus.gadgets.note to '' for every NULL row; reversible."


def test_extract_data_effect_text_stops_at_a_blank_line():
    comment = (
        "Some setup prose.\n\n"
        "DATA EFFECT: UPDATEs nexus.widgets.note; reversible.\n\n"
        "A trailing paragraph that must NOT be pulled in."
    )
    text = extract_data_effect_text(comment)
    assert text == "DATA EFFECT: UPDATEs nexus.widgets.note; reversible."


def test_extract_data_effect_text_stops_at_the_next_labelled_line():
    """Defensive: a second labelled paragraph sharing the same paragraph
    (no blank line) must not be absorbed into the DATA EFFECT text."""
    comment = (
        "DATA EFFECT: UPDATEs nexus.widgets.note; reversible.\n"
        "SEE ALSO: some other note that is not part of the effect."
    )
    text = extract_data_effect_text(comment)
    assert text == "DATA EFFECT: UPDATEs nexus.widgets.note; reversible."


def test_extract_data_effect_text_returns_none_without_marker():
    assert extract_data_effect_text("no marker here") is None
    assert extract_data_effect_text(None) is None


# ---------------------------------------------------------------------------
# check_data_effect_structure -- WHAT the DATA EFFECT sentence says, not
# just that it is present (critic Significant-1: a vacuous line passes
# has_data_effect_line today)
# ---------------------------------------------------------------------------


def test_structure_check_flags_missing_reversibility():
    reasons = classify_changeset("DELETE FROM nexus.widgets WHERE stale = true;", [])
    comment = "DATA EFFECT: DELETEs nexus.widgets rows where stale is true."
    problems = check_data_effect_structure(comment, reasons)
    assert any("reversib" in p for p in problems), problems


def test_structure_check_flags_missing_table_name():
    reasons = classify_changeset("DELETE FROM nexus.widgets WHERE stale = true;", [])
    comment = "DATA EFFECT: cleans up some stale rows; irreversible."
    problems = check_data_effect_structure(comment, reasons)
    assert any("nexus.widgets" in p for p in problems), problems


def test_structure_check_accepts_a_bare_table_spelling():
    """The corpus spells tables both schema-qualified and bare (e.g.
    "UPDATEs document_aspects.doc_id" with no "nexus." prefix) -- the bare
    spelling must satisfy the check too."""
    reasons = classify_changeset("DELETE FROM nexus.widgets WHERE stale = true;", [])
    comment = "DATA EFFECT: DELETEs widgets rows where stale is true; irreversible."
    assert check_data_effect_structure(comment, reasons) == []


def test_structure_check_passes_a_well_formed_line():
    reasons = classify_changeset("DELETE FROM nexus.widgets WHERE stale = true;", [])
    comment = "DATA EFFECT: DELETEs nexus.widgets rows where stale is true; irreversible."
    assert check_data_effect_structure(comment, reasons) == []


def test_structure_check_reports_missing_marker():
    reasons = classify_changeset("DELETE FROM nexus.widgets WHERE stale = true;", [])
    assert check_data_effect_structure("no marker here", reasons) == ["no DATA EFFECT: line"]


# ---------------------------------------------------------------------------
# Synthetic changelog tests
# ---------------------------------------------------------------------------


def _write_changelog(tmp_path: Path, changesets_xml: str) -> tuple[Path, Path]:
    changelog_dir = tmp_path / "changelog"
    changelog_dir.mkdir()
    child = changelog_dir / "synthetic-001.xml"
    child.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<databaseChangeLog\n'
        '    xmlns="http://www.liquibase.org/xml/ns/dbchangelog"\n'
        '    xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"\n'
        '    xsi:schemaLocation="http://www.liquibase.org/xml/ns/dbchangelog '
        'http://www.liquibase.org/xml/ns/dbchangelog/dbchangelog-4.4.xsd">\n'
        f"{changesets_xml}\n"
        "</databaseChangeLog>\n"
    )
    master = changelog_dir / "db.changelog-master.xml"
    master.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<databaseChangeLog\n'
        '    xmlns="http://www.liquibase.org/xml/ns/dbchangelog"\n'
        '    xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"\n'
        '    xsi:schemaLocation="http://www.liquibase.org/xml/ns/dbchangelog '
        'http://www.liquibase.org/xml/ns/dbchangelog/dbchangelog-4.4.xsd">\n'
        '    <include file="synthetic-001.xml"/>\n'
        "</databaseChangeLog>\n"
    )
    return changelog_dir, master


def test_missing_data_effect_line_is_flagged(tmp_path):
    xml = """
    <changeSet id="cs-naked-delete" author="t">
        <comment>Deletes stale widgets, no disclosure line.</comment>
        <sql splitStatements="true">
DELETE FROM nexus.widgets WHERE stale = true;
        </sql>
    </changeSet>
    """
    changelog_dir, master = _write_changelog(tmp_path, xml)
    result = analyze_changelog(changelog_dir=changelog_dir, master_path=master)
    assert len(result.data_effecting) == 1
    assert len(result.missing_disclosure) == 1
    assert result.missing_disclosure[0].changeset.changeset_id == "cs-naked-delete"


def test_present_data_effect_line_is_accepted(tmp_path):
    xml = """
    <changeSet id="cs-disclosed-delete" author="t">
        <comment>Deletes stale widgets. DATA EFFECT: DELETEs nexus.widgets rows
            where stale = true; irreversible.</comment>
        <sql splitStatements="true">
DELETE FROM nexus.widgets WHERE stale = true;
        </sql>
    </changeSet>
    """
    changelog_dir, master = _write_changelog(tmp_path, xml)
    result = analyze_changelog(changelog_dir=changelog_dir, master_path=master)
    assert len(result.data_effecting) == 1
    assert result.missing_disclosure == []


def test_additive_changeset_needs_no_disclosure(tmp_path):
    xml = """
    <changeSet id="cs-additive" author="t">
        <comment>Adds a column, no data effect.</comment>
        <sql splitStatements="true">
ALTER TABLE nexus.widgets ADD COLUMN extra text;
        </sql>
    </changeSet>
    """
    changelog_dir, master = _write_changelog(tmp_path, xml)
    result = analyze_changelog(changelog_dir=changelog_dir, master_path=master)
    assert result.data_effecting == []
    assert result.missing_disclosure == []


def test_rollback_body_is_never_scanned(tmp_path):
    """DROP TABLE appearing only inside <rollback> must not be classified as
    a forward data effect -- rollback SQL never runs at migration time (the
    overwhelmingly common shape in the real corpus: a baseline changeset's
    rollback tears down what it just created)."""
    xml = """
    <changeSet id="cs-baseline" author="t">
        <comment>Creates a table, no data effect on the forward path.</comment>
        <sql splitStatements="true">
CREATE TABLE nexus.widgets (id int);
        </sql>
        <rollback>DROP TABLE IF EXISTS nexus.widgets CASCADE</rollback>
    </changeSet>
    """
    changelog_dir, master = _write_changelog(tmp_path, xml)
    result = analyze_changelog(changelog_dir=changelog_dir, master_path=master)
    assert result.data_effecting == []


# ---------------------------------------------------------------------------
# v0.1.117..v0.1.118 regression pin (bead nexus-f7dwp's own acceptance check)
# ---------------------------------------------------------------------------


def test_tuples_003_2_and_tuples_004_1_are_classified_and_disclosed():
    """The design's own acceptance check: tuples-003-2 (DELETE of oversized
    tuple bodies) and tuples-004-1 (UPDATE nulling consumed tuple bodies) --
    the exact two changesets nexus-f7dwp names as shipping between
    v0.1.117..v0.1.118 with no deploy-facing disclosure -- must both be
    classified as data-effecting AND carry the DATA EFFECT line today."""
    result = analyze_changelog()
    by_id = {
        f.changeset.changeset_id: f
        for f in result.data_effecting
        if f.changeset.changeset_id in ("tuples-003-2", "tuples-004-1")
    }
    assert set(by_id) == {"tuples-003-2", "tuples-004-1"}, (
        "tuples-003-2 and/or tuples-004-1 not classified as data-effecting "
        f"by the real-changelog walk: {sorted(f.changeset.changeset_id for f in result.data_effecting)}"
    )
    missing_ids = {f.changeset.changeset_id for f in result.missing_disclosure}
    assert not (missing_ids & {"tuples-003-2", "tuples-004-1"}), (
        "tuples-003-2 / tuples-004-1 lost their DATA EFFECT line: "
        f"{missing_ids & {'tuples-003-2', 'tuples-004-1'}}"
    )


# ---------------------------------------------------------------------------
# The real changelog — exact assertion, mechanically enforced
# ---------------------------------------------------------------------------


def test_real_changelog_has_data_effecting_changesets():
    """Non-vacuity floor (nexus-moht0 doctrine): the analyzer must actually
    find data-effecting changesets in the real corpus, not silently match
    nothing. 63 measured 2026-09-13 across the full backfill; pinned as a
    floor (not exact) since new data-effecting changesets are expected to
    land over time and each must independently satisfy the test below."""
    result = analyze_changelog()
    assert len(result.data_effecting) >= 60, (
        "suspiciously few data-effecting changesets found "
        f"({len(result.data_effecting)}) -- possible classifier regression"
    )


def test_real_changelog_every_data_effecting_changeset_is_disclosed():
    """The tripwire itself: every data-effecting changeset in the ACTUAL
    service/src/main/resources/db/changelog/ tree must carry a DATA EFFECT
    line in its <comment>. A changeset landing here without one is a defect
    to fix in the SAME commit that adds the data-modifying SQL -- see
    scripts/data_effect_lint.py's module docstring for the convention and
    scripts/list_data_effects.py for the deploy-handoff reporting tool this
    line feeds."""
    result = analyze_changelog()
    assert result.missing_disclosure == [], (
        "changeset(s) modify or remove rows with no DATA EFFECT: line in "
        "their <comment> -- see nexus-f7dwp / scripts/data_effect_lint.py: "
        + ", ".join(
            f"{f.changeset.file}:{f.changeset.changeset_id} ({','.join(r.kind for r in f.reasons)})"
            for f in result.missing_disclosure
        )
    )


def test_real_changelog_every_data_effect_line_is_structurally_valid():
    """One layer down from presence: every DATA EFFECT line in the real
    changelog must also name every table its own reasons touch and state
    reversibility (check_data_effect_structure) -- critic Significant-1's
    "a vacuous line passes today" gap. 3 lines failed this the first time
    it was measured against the real corpus (2026-09-13: fk-001-2 missing
    reversibility; catalog-013-1b and catalog-025-0 missing a table name);
    all three were fixed in their <comment> elements the same day."""
    result = analyze_changelog()
    assert result.structurally_invalid == [], (
        "changeset(s) carry a DATA EFFECT line that doesn't name every "
        "table it touches or doesn't state reversibility -- see nexus-f7dwp "
        "/ scripts/data_effect_lint.py's check_data_effect_structure: "
        + ", ".join(
            f"{sp.finding.changeset.file}:{sp.finding.changeset.changeset_id} "
            f"({'; '.join(sp.problems)})"
            for sp in result.structurally_invalid
        )
    )


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))


def test_drop_schema_names_the_schema_and_says_whether_it_cascades():
    (plain,) = classify_changeset("DROP SCHEMA scratch;", structured_tags=[])
    assert (plain.kind, plain.table) == ("drop_schema", "scratch")
    assert "only on an empty schema" in plain.detail
    (cascade,) = classify_changeset('DROP SCHEMA IF EXISTS "Scratch" CASCADE;', structured_tags=[])
    assert (cascade.kind, cascade.table) == ("drop_schema", "Scratch")
    assert "takes every object in the schema" in cascade.detail
    # the DATA EFFECT sentence must name the schema and state reversibility
    assert check_data_effect_structure("DATA EFFECT: drops leftovers; irreversible.", [cascade]) == [
        "does not name table 'Scratch'"
    ]
    assert check_data_effect_structure("DATA EFFECT: drops schema Scratch; irreversible.", [cascade]) == []
