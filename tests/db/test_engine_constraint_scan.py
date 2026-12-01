# SPDX-License-Identifier: AGPL-3.0-or-later
"""The changelog scan that the fake-engine constraint parity test stands on (nexus-clfse.3).

It runs on a synthetic changelog directory, so each rule has a case of its own; the parity test then reads the real one.
"""
from __future__ import annotations

from pathlib import Path

from tests._engine_constraint_scan import scan


def _changelog(tmp_path: Path, *files: tuple[str, str]) -> Path:
    includes = "".join(f'<include file="db/changelog/{name}"/>' for name, _ in files)
    (tmp_path / "db.changelog-master.xml").write_text(
        f"<databaseChangeLog><!-- <include file=\"db/changelog/ghost.xml\"/> -->{includes}</databaseChangeLog>")
    for name, sql in files:
        (tmp_path / name).write_text(
            "<databaseChangeLog><changeSet id='a' author='t'><comment>ALTER TABLE nexus.t ADD CONSTRAINT bogus CHECK (x)</comment>"
            f"<sql>{sql}</sql><rollback>DROP TABLE nexus.t;</rollback></changeSet></databaseChangeLog>")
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
            DO $f$ BEGIN EXECUTE 'ALTER TABLE nexus.t ADD CONSTRAINT dynamic UNIQUE (extra)'; END $f$;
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


def test_a_dropped_table_and_a_rename_of_a_tracked_table(tmp_path: Path) -> None:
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
