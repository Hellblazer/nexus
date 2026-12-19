# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.2, RDR-229; scripts/_census_rows.py
# class: A
"""The RDR-229 census ``--check`` modes compare rows without their line fields (nexus-zzbtl.2).

An edit above a census site moved its line and turned develop red 20 to 86 minutes after the push, though no site was added,
removed or changed. ``--check`` now compares the rows as multisets with the line fields stripped: a line-only drift prints
``CENSUS_LINES_STALE <n>`` and exits 0 (report only, owner release); any added, removed or changed non-line row still exits 1,
and two rows equal but for their line are two rows (count matters). ``--write`` still writes lines.

Every case runs the real script on a small tree under ``tmp_path``.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import _census_rows as census_rows

_REPO = Path(__file__).resolve().parent.parent
_SCRIPTS = _REPO / "scripts"
_RES = "service/src/test/resources/rdr229/"
_STALE = "CENSUS_LINES_STALE"


def _run(script: str, root: Path, *flags: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(_SCRIPTS / script), str(root), *flags], capture_output=True, text=True, timeout=300)


def _checks(root: Path) -> None:
    d = root / "service/src/main/resources/db/rdr229"
    d.mkdir(parents=True, exist_ok=True)
    (d / "p31-checks.tsv").write_text((_REPO / "service/src/main/resources/db/rdr229/p31-checks.tsv").read_text())


# ---- the shared helper ---------------------------------------------------------------------------------------------------------

_HEAD = "# a comment\nkind\tline\tname\n"


def _strip_line(row: tuple[str, ...]) -> tuple[str, ...]:
    return (row[0], "", row[2])


def test_a_row_that_differs_only_by_its_line_is_stale_not_different():
    ok, stale = census_rows.compare(_HEAD + "a\t1\tx\n", _HEAD + "a\t9\tx\n", _strip_line)
    assert (ok, stale) == (True, 1)


def test_identical_files_are_not_stale():
    assert census_rows.compare(_HEAD + "a\t1\tx\nb\t2\ty\n", _HEAD + "b\t2\ty\na\t1\tx\n", _strip_line) == (True, 0)


def test_a_red_census_prints_the_first_differing_rows_not_just_exit_1(tmp_path: Path, capsys) -> None:
    """A red that names no row sent the reader to re-run the census and diff it by eye. It prints the first five differing rows, normalised."""
    path = tmp_path / "census.tsv"
    path.write_text(_HEAD + "a\t1\tx\nb\t2\ty\n")
    fresh = _HEAD + "a\t9\tx\nb\t2\tCHANGED\n" + "".join(f"extra\t{i}\tz{i}\n" for i in range(8))
    assert census_rows.check_exit([(path, fresh, _strip_line)]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("CENSUS_DIFF ") and str(path) in out[0]
    assert out[1] == "  - committed only: b |  | y" and any("+ fresh only: b |  | CHANGED" in ln for ln in out)
    assert not any(ln.startswith(("  - committed only: a ", "  + fresh only: a ")) for ln in out), "a row that only moved is not a difference"
    assert len(out) == 1 + census_rows.MAX_DIFF_ROWS + 1 and out[-1].startswith("  ... ") and "more differing row" in out[-1]


def test_a_changed_header_or_comment_line_is_named(tmp_path: Path, capsys) -> None:
    path = tmp_path / "census.tsv"
    path.write_text(_HEAD + "a\t1\tx\n")
    assert census_rows.check_exit([(path, "# another comment\nkind\tline\tname\na\t1\tx\n", _strip_line)]) == 1
    assert "header/comment differs" in capsys.readouterr().out


def test_a_row_count_is_part_of_the_multiset():
    two = _HEAD + "a\t1\tx\na\t5\tx\n"
    one = _HEAD + "a\t5\tx\n"
    assert census_rows.compare(two, one, _strip_line)[0] is False
    assert census_rows.compare(one, two, _strip_line)[0] is False


def test_a_changed_non_line_field_is_different():
    assert census_rows.compare(_HEAD + "a\t1\tx\n", _HEAD + "a\t1\tz\n", _strip_line)[0] is False


def test_a_changed_header_or_comment_is_different():
    assert census_rows.compare(_HEAD + "a\t1\tx\n", "# other\nkind\tline\tname\na\t1\tx\n", _strip_line)[0] is False
    assert census_rows.compare(_HEAD + "a\t1\tx\n", "# a comment\nkind\tline\tlabel\na\t1\tx\n", _strip_line)[0] is False


def test_blanking_takes_only_the_digits_of_a_line_number():
    assert census_rows.blank_after_colon("vectors-069.xml:5376") == "vectors-069.xml:"
    assert census_rows.blank_after_colon("a:b:12") == "a:b:"
    assert census_rows.blank_after_colon("a:b") == "a:b" and census_rows.blank_after_colon("a:12x") == "a:12x"
    assert census_rows.blank_number("123") == "" and census_rows.blank_number("12x") == "12x" and census_rows.blank_number("-") == "-"
    assert census_rows.blank_number_list("10,20,30") == ",," and census_rows.blank_number_list("10,x") == "10,x"
    assert census_rows.blank_bracket_line("nexus.f [a.xml:98]") == "nexus.f [a.xml:]"
    assert census_rows.blank_bracket_line("nexus.f [a.xml:98x]") == "nexus.f [a.xml:98x]"


def test_a_cell_that_is_not_a_line_number_is_never_blanked_by_a_line_normaliser():
    # a line column holding text is a changed row, not a moved one
    norm = lambda r: (census_rows.blank_number(r[0]), r[1])
    assert census_rows.compare("k\tv\n12\tx\n", "k\tv\n12\tx\n", norm) == (True, 0)
    assert census_rows.compare("k\tv\n12\tx\n", "k\tv\nTWELVE\tx\n", norm)[0] is False


def test_only_the_primary_files_count_in_the_lines_stale_report(tmp_path, capsys):
    primary, sidecar = tmp_path / "p.tsv", tmp_path / "s.tsv"
    primary.write_text(_HEAD + "a\t1\tx\n")
    sidecar.write_text(_HEAD + "a\t1\tx\nb\t2\ty\n")
    rc = census_rows.check_exit([(primary, _HEAD + "a\t9\tx\n", _strip_line)],
                                [(sidecar, _HEAD + "a\t7\tx\nb\t8\ty\n", _strip_line)])
    assert rc == 0
    assert capsys.readouterr().out.splitlines() == ["CENSUS_LINES_STALE 1", "CENSUS_SIDECAR_STALE 2"]
    assert census_rows.check_exit([(primary, _HEAD + "a\t1\tx\n", _strip_line)], [(sidecar, _HEAD + "a\t7\tx\n", _strip_line)]) == 1


def test_moved_rows_above_the_alarm_line_print_the_alarm_and_still_exit_zero(tmp_path, capsys):
    line = census_rows.MOVED_ALARM_LINE
    primary = tmp_path / "p.tsv"
    for moved, fires in ((line, False), (line + 1, True)):
        primary.write_text(_HEAD + "".join(f"r{i}\t{i}\tx\n" for i in range(moved)))
        fresh = _HEAD + "".join(f"r{i}\t{i + 1000}\tx\n" for i in range(moved))
        assert census_rows.check_exit([(primary, fresh, _strip_line)], []) == 0
        out = capsys.readouterr().out.splitlines()
        assert out[0] == f"CENSUS_LINES_STALE {moved}"
        alarms = [o for o in out if o.startswith(census_rows.STALE_ALARM + " ")]
        if fires:
            assert alarms and alarms[0].startswith(f"{census_rows.STALE_ALARM} {moved} alarm_line={line} owner=release"), out
        else:
            assert not alarms, out


# ---- rdr229_p31_writer_census.py -----------------------------------------------------------------------------------------------

_TWO_IN_ONE_METHOD = '''package dev.nexus.service.db;
class Planted {
    void a(DSLContext ctx, String c) {
        var row = requireWritable(ctx, c);
        ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, "t").execute();
        ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, "u").execute();
    }
    void b(DSLContext ctx, String c) {
        var row = requireWritable(ctx, c);
        ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, "v").execute();
    }
}
'''


def _p31_tree(root: Path, planted: str = _TWO_IN_ONE_METHOD, fn_body: str | None = None) -> Path:
    java = root / "service/src/main/java/dev/nexus/service/db"
    java.mkdir(parents=True)
    (java / "CatalogRepository.java").write_text("class CatalogRepository { COLLECTION_SCOPED_TABLES = List.of()); }\n")
    (java / "TenantExport.java").write_text("class TenantExport { }\n")
    (java / "Planted.java").write_text(planted)
    _checks(root)
    cl = root / "service/src/main/resources/db/changelog"
    cl.mkdir(parents=True)
    includes = ""
    if fn_body is not None:
        (cl / "planted-fn.xml").write_text(fn_body)
        includes = '<include file="db/changelog/planted-fn.xml"/>'
    (cl / "db.changelog-master.xml").write_text(f"<databaseChangeLog>{includes}</databaseChangeLog>\n")
    return java / "Planted.java"


def _p31_written(tmp_path: Path, **kw) -> Path:
    planted = _p31_tree(tmp_path, **kw)
    proc = _run("rdr229_p31_writer_census.py", tmp_path, "--write")
    assert proc.returncode == 0, proc.stdout[-1500:] + proc.stderr[-1500:]
    return planted


def test_p31_a_fresh_census_checks_clean(tmp_path):
    _p31_written(tmp_path)
    proc = _run("rdr229_p31_writer_census.py", tmp_path, "--check")
    assert proc.returncode == 0 and _STALE not in proc.stdout, proc.stdout


def test_p31_a_blank_line_above_two_sites_is_stale_two_and_exit_zero(tmp_path):
    planted = _p31_written(tmp_path)
    text = planted.read_text()
    # between the first and the second statement of method a: the second statement and everything after it move down one line
    first = "        ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, \"t\").execute();\n"
    planted.write_text(text.replace(first, first + "\n", 1))
    census = tmp_path / (_RES + "p31-writer-census.tsv")
    before = census.read_text()
    proc = _run("rdr229_p31_writer_census.py", tmp_path, "--check")
    assert proc.returncode == 0, proc.stdout
    # the second statement of a and the one statement of b are below the blank line: two rows moved
    assert f"{_STALE} 2" in proc.stdout.splitlines(), proc.stdout
    assert census.read_text() == before, "--check writes nothing"


def test_p31_one_row_moved_prints_stale_one(tmp_path):
    planted = _p31_written(tmp_path, planted='''package dev.nexus.service.db;
class Planted {
    void a(DSLContext ctx, String c) {
        var row = requireWritable(ctx, c);
        ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, "t").execute();
    }
    void b(DSLContext ctx, String c) {
        var row = requireWritable(ctx, c);
        ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, "v").execute();
    }
}
''')
    text = planted.read_text()
    planted.write_text(text.replace("    void b(", "    // a comment\n    void b(", 1))
    proc = _run("rdr229_p31_writer_census.py", tmp_path, "--check")
    assert proc.returncode == 0 and f"{_STALE} 1" in proc.stdout.splitlines(), proc.stdout


def test_p31_write_after_a_shift_rewrites_the_lines_and_clears_the_report(tmp_path):
    planted = _p31_written(tmp_path)
    planted.write_text(planted.read_text().replace("class Planted {\n", "class Planted {\n\n", 1))
    assert _STALE in _run("rdr229_p31_writer_census.py", tmp_path, "--check").stdout
    assert _run("rdr229_p31_writer_census.py", tmp_path, "--write").returncode == 0
    proc = _run("rdr229_p31_writer_census.py", tmp_path, "--check")
    assert proc.returncode == 0 and _STALE not in proc.stdout, proc.stdout


def test_p31_an_added_writer_exits_one(tmp_path):
    planted = _p31_written(tmp_path)
    planted.write_text(planted.read_text().replace(
        "    void b(", "    void c(DSLContext ctx, String c) {\n        var row = requireWritable(ctx, c);\n"
        "        ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, \"w\").execute();\n    }\n    void b(", 1))
    assert _run("rdr229_p31_writer_census.py", tmp_path, "--check").returncode == 1


def test_p31_a_removed_writer_exits_one(tmp_path):
    planted = _p31_written(tmp_path)
    planted.write_text(planted.read_text().replace('        ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, "v").execute();\n', "", 1))
    assert _run("rdr229_p31_writer_census.py", tmp_path, "--check").returncode == 1


def test_p31_a_deleted_committed_row_exits_one(tmp_path):
    _p31_written(tmp_path)
    census = tmp_path / (_RES + "p31-writer-census.tsv")
    lines = census.read_text().splitlines(keepends=True)
    drop = next(i for i, ln in enumerate(lines) if "\tjooq\t" in ln)
    del lines[drop]
    census.write_text("".join(lines))
    assert _run("rdr229_p31_writer_census.py", tmp_path, "--check").returncode == 1


def test_p31_two_rows_equal_but_for_the_line_are_a_multiset(tmp_path):
    planted = _p31_written(tmp_path)
    census = tmp_path / (_RES + "p31-writer-census.tsv")
    rows = [ln.split("\t") for ln in census.read_text().splitlines() if "Planted.java" in ln]
    twins = [r for r in rows if r[10:] == ["require", "a"]]
    assert len(twins) == 2 and twins[0][:3] == twins[1][:3] and twins[0][3] != twins[1][3], rows
    # dropping the second of the two statements leaves one row where the file has two: an exit 1 a set comparison would miss
    planted.write_text(planted.read_text().replace('        ctx.insertInto(CHUNKS).set(CHUNKS.TENANT_ID, "u").execute();\n', "", 1))
    assert _run("rdr229_p31_writer_census.py", tmp_path, "--check").returncode == 1


_SQL_FN = '''<databaseChangeLog><changeSet id="f-1" author="t"><sql splitStatements="false">
CREATE OR REPLACE FUNCTION nexus.planted_fn(p text) RETURNS void LANGUAGE plpgsql AS $f$
BEGIN
    INSERT INTO nexus.chunks (collection) VALUES (p);
END $f$;
</sql></changeSet></databaseChangeLog>
'''


def test_p31_a_sql_function_row_keeps_its_bracketed_line_out_of_the_comparison(tmp_path):
    _p31_written(tmp_path, fn_body=_SQL_FN)
    census = tmp_path / (_RES + "p31-writer-census.tsv")
    assert "nexus.planted_fn [planted-fn.xml:" in census.read_text()
    fn = tmp_path / "service/src/main/resources/db/changelog/planted-fn.xml"
    fn.write_text(_SQL_FN.replace("<sql splitStatements=\"false\">\n", "<sql splitStatements=\"false\">\n\n\n", 1))
    proc = _run("rdr229_p31_writer_census.py", tmp_path, "--check")
    assert proc.returncode == 0 and f"{_STALE} 1" in proc.stdout.splitlines(), proc.stdout
    fn.write_text(_SQL_FN.replace("(collection)", "(collection, id)").replace("(p)", "(p, 1)"))
    # the table and the name column written are unchanged here, so this stays a line-free match
    assert _run("rdr229_p31_writer_census.py", tmp_path, "--check").returncode == 0


# ---- rdr229_p35c_java_reader_census.py -----------------------------------------------------------------------------------------

_READERS = '''package dev.nexus.service.db;
class Reader {
    void one(DSLContext ctx, String o) {
        ctx.selectOne().from(CHUNKS).where(CHUNKS.COLLECTION.eq(o)).fetch();
    }
    void two(DSLContext ctx, String o) {
        ctx.selectOne().from(CHUNKS).where(CHUNKS.COLLECTION.eq(o)).fetch();
    }
    void keyed(DSLContext ctx, String key) {
        DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, key);
    }
}
'''


def _p35c_written(root: Path, text: str = _READERS) -> Path:
    java = root / "service/src/main/java/dev/nexus/service/db"
    java.mkdir(parents=True)
    (java / "Reader.java").write_text(text)
    _checks(root)
    proc = _run("rdr229_p35c_java_reader_census.py", root, "--write")
    assert proc.returncode == 0, proc.stdout[-1500:] + proc.stderr[-1500:]
    return java / "Reader.java"


def test_p35c_a_shifted_reader_is_stale_by_exactly_the_rows_that_moved_and_exits_zero(tmp_path):
    reader = _p35c_written(tmp_path)
    reader.write_text(reader.read_text().replace("    void two(", "\n    void two(", 1))
    proc = _run("rdr229_p35c_java_reader_census.py", tmp_path, "--check")
    # one census row (two's) and the excluded row (keyed's) are below the blank line: the report counts the census row alone, and the sidecars
    # (two's anchor and keyed's excluded row) on their own line
    assert proc.returncode == 0, proc.stdout
    lines = proc.stdout.splitlines()
    assert f"{_STALE} 1" in lines and "CENSUS_SIDECAR_STALE 2" in lines, proc.stdout


def test_p35c_a_reader_added_removed_or_changed_exits_one(tmp_path):
    reader = _p35c_written(tmp_path)
    original = reader.read_text()
    read = "        ctx.selectOne().from(CHUNKS).where(CHUNKS.COLLECTION.eq(o)).fetch();\n    }\n    void keyed("
    reader.write_text(original.replace("    void two(", "    void three(DSLContext ctx, String o) {\n" + read.split("    void keyed(")[0] + "    void two(", 1))
    assert _run("rdr229_p35c_java_reader_census.py", tmp_path, "--check").returncode == 1
    reader.write_text(original.replace(read, "    }\n    void keyed(", 1))
    assert _run("rdr229_p35c_java_reader_census.py", tmp_path, "--check").returncode == 1
    reader.write_text(original.replace(read, read.replace(".eq(o)).fetch();", ".eq(o)).orderBy(CHUNKS.COLLECTION).fetch();"), 1))
    assert _run("rdr229_p35c_java_reader_census.py", tmp_path, "--check").returncode == 1


def test_p35c_the_census_has_two_rows_equal_but_for_their_line_and_dropping_one_exits_one(tmp_path):
    reader = _p35c_written(tmp_path)
    census = tmp_path / (_RES + "p35c-java-reader-census.tsv")
    rows = [ln.split("\t") for ln in census.read_text().splitlines() if ln.startswith("service/")]
    assert len(rows) == 2 and rows[0][2:] == rows[1][2:] and rows[0][1] != rows[1][1], rows
    read = "        ctx.selectOne().from(CHUNKS).where(CHUNKS.COLLECTION.eq(o)).fetch();\n    }\n    void keyed("
    reader.write_text(reader.read_text().replace(read, "    }\n    void keyed(", 1))
    assert _run("rdr229_p35c_java_reader_census.py", tmp_path, "--check").returncode == 1


def test_p35c_the_anchors_name_each_row_by_its_source_text(tmp_path):
    _p35c_written(tmp_path)
    anchors = tmp_path / (_RES + "p35c-java-reader-census-anchors.tsv")
    rows = [ln.split("\t") for ln in anchors.read_text().splitlines() if ln.startswith("service/")]
    assert len(rows) == 2
    assert {r[5] for r in rows} == {"ctx.selectOne().from(CHUNKS).where(CHUNKS.COLLECTION.eq(o)).fetch();"}


def _drop_row(path: Path, needle: str) -> None:
    lines = path.read_text().splitlines(keepends=True)
    keep = [ln for ln in lines if not (not ln.startswith("#") and needle in ln)]
    assert len(keep) == len(lines) - 1, f"{needle!r} must match exactly one row of {path.name}"
    path.write_text("".join(keep))


def test_p35c_a_removed_anchors_row_exits_one(tmp_path):
    _p35c_written(tmp_path)
    _drop_row(tmp_path / (_RES + "p35c-java-reader-census-anchors.tsv"), "\t7\tchunks\t")
    assert _run("rdr229_p35c_java_reader_census.py", tmp_path, "--check").returncode == 1


def test_p35c_a_removed_excluded_row_exits_one(tmp_path):
    _p35c_written(tmp_path)
    _drop_row(tmp_path / (_RES + "p35c-java-reader-census-excluded.tsv"), "jsonbGetAttribute")
    assert _run("rdr229_p35c_java_reader_census.py", tmp_path, "--check").returncode == 1


def test_p35c_a_changed_anchor_text_alone_is_a_sidecar_report_and_exits_zero(tmp_path):
    _p35c_written(tmp_path)
    anchors = tmp_path / (_RES + "p35c-java-reader-census-anchors.tsv")
    text = anchors.read_text()
    assert text.count("CHUNKS.COLLECTION.eq(o)") == 2
    anchors.write_text(text.replace("CHUNKS.COLLECTION.eq(o)", "CHUNKS.COLLECTION.eq(old)", 1))
    proc = _run("rdr229_p35c_java_reader_census.py", tmp_path, "--check")
    assert proc.returncode == 0, proc.stdout
    assert "CENSUS_SIDECAR_STALE 1" in proc.stdout.splitlines() and _STALE + " " not in proc.stdout, proc.stdout


def test_p35c_a_line_drift_with_a_real_row_change_together_exits_one(tmp_path):
    reader = _p35c_written(tmp_path)
    text = reader.read_text().replace("    void two(", "\n    void two(", 1)   # a drift ...
    text = text.replace("    void keyed(", "    void three(DSLContext ctx, String o) {\n        ctx.selectOne().from(CHUNKS).where(CHUNKS.COLLECTION.eq(o)).fetch();\n    }\n    void keyed(", 1)   # ... and a new reader
    reader.write_text(text)
    assert _run("rdr229_p35c_java_reader_census.py", tmp_path, "--check").returncode == 1


def test_p35c_an_anchors_file_and_a_census_that_disagree_on_a_key_exit_one(tmp_path):
    _p35c_written(tmp_path)
    census = tmp_path / (_RES + "p35c-java-reader-census.tsv")
    anchors = tmp_path / (_RES + "p35c-java-reader-census-anchors.tsv")
    clean = _run("rdr229_p35c_java_reader_census.py", tmp_path, "--check")
    assert clean.returncode == 0 and "CENSUS_ANCHORS_DISAGREE" not in clean.stdout
    # each file read on its own is a fresh run once lines are blanked; only the pair's agreement on the line tells them apart
    first = next(ln.split("\t")[1] for ln in census.read_text().splitlines() if ln.startswith("service/"))
    moved = str(int(first) + 40)
    census.write_text(census.read_text().replace("\t" + first + "\t", "\t" + moved + "\t", 1))
    proc = _run("rdr229_p35c_java_reader_census.py", tmp_path, "--check")
    assert proc.returncode == 1 and "CENSUS_ANCHORS_DISAGREE" in proc.stdout, proc.stdout
    # the other way round: the census restored, the anchors file carries the moved line
    census.write_text(census.read_text().replace("\t" + moved + "\t", "\t" + first + "\t", 1))
    assert _run("rdr229_p35c_java_reader_census.py", tmp_path, "--check").returncode == 0
    anchors.write_text(anchors.read_text().replace("\t" + first + "\t", "\t" + moved + "\t", 1))
    proc = _run("rdr229_p35c_java_reader_census.py", tmp_path, "--check")
    assert proc.returncode == 1 and "CENSUS_ANCHORS_DISAGREE" in proc.stdout, proc.stdout


# ---- rdr229_p35b_reader_census.py ----------------------------------------------------------------------------------------------

_P35B = '''<?xml version="1.0"?>
<databaseChangeLog><changeSet id="p-1" author="t"><sql splitStatements="false">
CREATE OR REPLACE FUNCTION nexus.planted(p_origin text) RETURNS bigint LANGUAGE plpgsql AS $f$
BEGIN
    PERFORM 1 FROM nexus.chunks c WHERE c.collection = p_origin;
    PERFORM 1 FROM nexus.chunks c WHERE c.collection = p_origin;
    RETURN 1;
END $f$;
</sql></changeSet></databaseChangeLog>
'''


def _p35b_written(root: Path) -> Path:
    res = root / "service/src/main/resources"
    (res / "db/changelog").mkdir(parents=True)
    _checks(root)
    (res / "db/changelog/db.changelog-master.xml").write_text('<databaseChangeLog><include file="db/changelog/planted.xml"/></databaseChangeLog>')
    planted = res / "db/changelog/planted.xml"
    planted.write_text(_P35B)
    proc = _run("rdr229_p35b_reader_census.py", root, "--write")
    assert proc.returncode == 0, proc.stdout[-1500:] + proc.stderr[-1500:]
    return planted


def test_p35b_a_shifted_statement_is_stale_and_exits_zero(tmp_path):
    planted = _p35b_written(tmp_path)
    planted.write_text(planted.read_text().replace("<databaseChangeLog><changeSet", "<databaseChangeLog>\n\n<changeSet", 1))
    proc = _run("rdr229_p35b_reader_census.py", tmp_path, "--check")
    assert proc.returncode == 0 and f"{_STALE} 2" in proc.stdout.splitlines(), proc.stdout


def test_p35b_a_statement_added_or_removed_exits_one_and_the_twins_count(tmp_path):
    planted = _p35b_written(tmp_path)
    original = planted.read_text()
    line = "    PERFORM 1 FROM nexus.chunks c WHERE c.collection = p_origin;\n"
    planted.write_text(original.replace(line, line + line, 1))
    assert _run("rdr229_p35b_reader_census.py", tmp_path, "--check").returncode == 1
    planted.write_text(original.replace(line, "", 1))
    assert _run("rdr229_p35b_reader_census.py", tmp_path, "--check").returncode == 1


# ---- rdr229_p35c_i8_census.py --------------------------------------------------------------------------------------------------

_P31_ROW = "taxonomy\ttopics\tservice/src/main/java/dev/nexus/service/db/TaxonomyRepository.java\t{line}\tinsert\tjooq\tcollection\tcollection_id\tyes\t\trequire\tm\n"
_P31_HEAD = "# c\nfamily\ttable\tfile_or_function\tline\top\tkind\tname_columns_written\tid_columns\thas_check\tnote\tregistry\tmethod\n"


def _i8_tree(root: Path, lines: tuple[int, ...]) -> Path:
    d = root / _RES
    d.mkdir(parents=True)
    census = d / "p31-writer-census.tsv"
    census.write_text(_P31_HEAD + "".join(_P31_ROW.format(line=n) for n in lines))
    return census


def test_i8_a_site_that_moved_is_stale_and_exits_zero(tmp_path):
    census = _i8_tree(tmp_path, (10, 20))
    assert _run("rdr229_p35c_i8_census.py", tmp_path, "--write").returncode == 0
    census.write_text(_P31_HEAD + "".join(_P31_ROW.format(line=n) for n in (10, 21)))
    proc = _run("rdr229_p35c_i8_census.py", tmp_path, "--check")
    assert proc.returncode == 0 and f"{_STALE} 1" in proc.stdout.splitlines(), proc.stdout


def test_i8_a_writer_with_a_new_table_exits_one(tmp_path):
    census = _i8_tree(tmp_path, (10,))
    assert _run("rdr229_p35c_i8_census.py", tmp_path, "--write").returncode == 0
    census.write_text(census.read_text() + _P31_ROW.format(line=30).replace("\ttopics\t", "\ttopic_assignments\t"))
    assert _run("rdr229_p35c_i8_census.py", tmp_path, "--check").returncode == 1


def test_i8_a_committed_census_that_is_absent_exits_one(tmp_path):
    _i8_tree(tmp_path, (10,))
    assert _run("rdr229_p35c_i8_census.py", tmp_path, "--check").returncode == 1
