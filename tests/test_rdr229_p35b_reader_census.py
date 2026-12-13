# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: engine
# guards: nexus-p2m1x.24, RDR-229; service/src/main/resources/db/changelog
# class: A
"""RDR-229 P3.5b (nexus-p2m1x.24): the committed reader census is a fresh run of its script.

``service/src/test/resources/rdr229/p35b-reader-census.tsv`` lists every live SQL object (function, view, trigger,
policy) whose text reads a collection name column, so P3.5b's surface is known to be complete. A reader added or
redefined without a fresh run fails here; the engine test Rdr229P35bReaderCensusLiveCatalogTest compares the same
object set against pg_catalog of a migrated database, which catches an object this parse misses.
"""
from __future__ import annotations

import collections
import re
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).parent.parent
_SCRIPT = _REPO / "scripts" / "rdr229_p35b_reader_census.py"
_CENSUS = _REPO / "service" / "src" / "test" / "resources" / "rdr229" / "p35b-reader-census.tsv"


def _rows() -> list[list[str]]:
    lines = [ln for ln in _CENSUS.read_text().splitlines() if ln and not ln.startswith("#")]
    return [ln.split("\t") for ln in lines[1:]]


def test_the_committed_census_is_a_fresh_run():
    proc = subprocess.run([sys.executable, str(_SCRIPT), str(_REPO), "--check"], capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, (
        "the committed reader census differs from a fresh run; regenerate it with "
        f"`python3 scripts/rdr229_p35b_reader_census.py . --write`:\n{proc.stdout[-2000:]}{proc.stderr[-1000:]}"
    )


def test_the_census_names_the_readers_the_rdr_and_the_fork_run_name():
    rows = _rows()
    assert len(rows) > 200, f"only {len(rows)} census rows: the script stopped seeing the readers"
    objects = {(r[0], r[1]): r[5] for r in rows}
    # the five views P4.1's DROP COLUMN ... CASCADE dropped on the fork (T2 nexus_rdr/229-p32-fork-results-2026-11-20)
    for view in ("collection_health_meta", "collection_doc_counts", "collection_vector_stats", "topics_with_counts",
                 "live_chunks"):
        assert ("view", f"nexus.{view}") in objects, view
    # the two views the RDR names read a chunk-family table, so they read both shapes (form B, no CONTINUE)
    assert objects[("view", "nexus.collection_vector_stats")] == "B"
    assert objects[("view", "nexus.live_chunks")] == "B"
    # catalog-044's trigger fires on a name column, and its function matches catalog_collections.name
    assert ("trigger", "nexus.catalog_documents.catalog_documents_owner_to_collection") in objects
    owner_fn = [r for r in rows if r[1] == "nexus.catalog_documents_owner_to_collection"]
    assert {r[4] for r in owner_fn} >= {"catalog_collections.name", "physical_collection"}


def test_a_write_is_not_a_read():
    rows = _rows()
    # an INSERT's column list and an UPDATE's SET target are P3.1's writer census, never a reader row
    for r in rows:
        assert r[4] in {"collection", "physical_collection", "source_collection", "target_collection", "superseded_by",
                        "catalog_collections.name"} or r[4].startswith("metadata."), r


_DISPOSITIONS = _REPO / "service" / "src" / "test" / "resources" / "rdr229" / "p35b-reader-dispositions.tsv"
_VOCABULARY = {"id", "both", "label-kept", "parse-removed", "writer-kept", "name-kept", "id-twin", "no-caller", "unchanged-fallback",
               "child-name-stamp", "name-from-id-stamp"}
#: RDR-229 P3.7 (nexus-p2m1x.27, linda 2026-11-23): vectors-079's child-row name triggers, the only child-name-stamp objects.
_CHILD_NAME_STAMPS = {"nexus.catalog_document_chunks_name_from_chunk", "nexus.chunk_orphaned_at_name_from_chunk",
                      "nexus.topic_assignments_name_from_chunk"}
_TWIN = "_by_id"  # the id-path twin of a name-kept search function (linda 2026-11-22)
# P4.1 (nexus-p2m1x.35) redefines these views without their name arm, then drops the name columns with RESTRICT (linda 2026-11-22)
_P41_REDEFINE_VIEWS = {"nexus.collection_vector_stats", "nexus.live_chunks"}
# nexus-p2m1x.25 (linda 2026-11-24): a metadata-key row (name_column "metadata.<key>") may be n-a; it is refused on a column reader
_VOCABULARY = _VOCABULARY | {"n-a"}


def _dispositions() -> dict[tuple[str, str, str], tuple[str, str]]:
    lines = [ln for ln in _DISPOSITIONS.read_text().splitlines() if ln and not ln.startswith("#")]
    out: dict[tuple[str, str, str], tuple[str, str]] = {}
    for ln in lines[1:]:
        kind, obj, col, disposition, reason = (ln.split("\t") + [""] * 5)[:5]
        assert (kind, obj, col) not in out, f"two disposition rows for {kind} {obj} {col}"
        out[(kind, obj, col)] = (disposition, reason.strip())
    return out


_STEP5_DROP_LIST = _REPO / "service" / "src" / "test" / "resources" / "rdr229" / "p41-step5-drop-list.tsv"


_STEP4_FILE = _REPO / "service" / "src" / "main" / "resources" / "db" / "changelog" / "vectors-094-rdr229-p41-step4-continue.xml"


def _step5_dropped() -> set[str]:
    """``nexus.<name>`` of every function the P4.1 changesets drop: vectors-095's frozen list of 44 overloads (step 5) and the
    ``<table>_name_from_id`` functions vectors-094 drops with each name column (step 4). Their dispositions rows stay: the
    drop pin (Rdr229P41Step5FunctionDropPinTest) and the Java dispositions readers still name them."""
    names = {"nexus." + ln.split("(")[0] for ln in _STEP5_DROP_LIST.read_text().splitlines() if ln and not ln.startswith("#")}
    assert len(names) >= 41, f"non-vacuity: only {len(names)} dropped function names read from the step-5 drop list"
    step4 = set(re.findall(r"DROP\s+FUNCTION\s+IF\s+EXISTS\s+(nexus\.\w+_name_from_id)\(", _STEP4_FILE.read_text(), re.I))
    assert len(step4) >= 11, f"non-vacuity: only {len(step4)} name_from_id functions read from vectors-094"
    return names | {n.lower() for n in step4}


def test_every_census_reader_has_a_disposition_and_every_disposition_a_reader():
    readers = {(r[0], r[1], r[4]) for r in _rows()}
    disp = _dispositions()
    missing = sorted(readers - disp.keys())
    # a function vectors-095 drops leaves the census; its rows stay (D8 needs the six-argument signature on record), pinned both ways by
    # Rdr229P41Step5FunctionDropPinTest
    stale = sorted(k for k in disp.keys() - readers if not (k[0] == "function" and k[1] in _step5_dropped()))
    assert not missing, f"{len(missing)} census readers have no disposition, e.g. {missing[:10]}"
    assert not stale, f"{len(stale)} dispositions name no census reader: {stale[:10]}"


_WRITERS = _REPO / "service" / "src" / "test" / "resources" / "rdr229" / "p31-writer-census.tsv"


def _sql_writers() -> set[str]:
    """The SQL functions P3.1's writer census lists as writing a collection column (file_or_function is 'nexus.f [file:line]')."""
    out = set()
    for ln in _WRITERS.read_text().splitlines():
        f = ln.split("\t")
        if len(f) > 5 and f[5] == "sql_function":
            out.add(f[2].split(" ")[0])
    return out


def _rule_breaches(dispositions, forms, parses, writers=frozenset(), skip_dropped=False) -> list[str]:
    out = []
    for (kind, obj, col), (disposition, reason) in sorted(dispositions.items()):
        where = f"{kind} {obj} {col}"
        if skip_dropped and kind == "function" and obj in _step5_dropped():
            continue   # dropped by vectors-095: no census row, so no form to check the rule against; the drop pin owns these rows
        if disposition not in _VOCABULARY:
            out.append(f"{where}: {disposition!r} is not one of {sorted(_VOCABULARY)}")
        elif disposition == "label-kept" and col != "catalog_collections.name" and not col.startswith("metadata."):
            out.append(f"{where}: label-kept is only for a read of the registry label (linda 2026-11-22)")
        elif disposition == "label-kept" and not reason:
            out.append(f"{where}: label-kept needs a one-line reason")
        elif disposition == "label-kept" and col.startswith("metadata.") and not (reason.startswith("VIOLATING") or "nexus-p2m1x.35" in reason):
            out.append(f"{where}: label-kept on a metadata key needs the R1 reaper reason (nexus-p2m1x.35) or a VIOLATING reason (linda 2026-11-24)")
        elif disposition == "n-a" and not col.startswith("metadata."):
            out.append(f"{where}: n-a is only for a metadata-key row (name_column metadata.<key>), never a column reader (linda 2026-11-24)")
        elif disposition == "n-a" and not reason:
            out.append(f"{where}: n-a needs a reason")
        elif disposition == "both" and forms.get((kind, obj)) != "B":
            out.append(f"{where}: both is the form-B shape; a form-A reader reads the id")
        elif disposition == "parse-removed" and parses.get((kind, obj), "-") == "-":
            out.append(f"{where}: parse-removed on a body the census finds no parse in")
        elif disposition == "writer-kept" and (forms.get((kind, obj)) != "A" or obj not in writers):
            out.append(f"{where}: writer-kept is for a form A object that P3.1's writer census lists as a SQL writer")
        elif disposition == "writer-kept" and not reason:
            out.append(f"{where}: writer-kept needs a one-line reason")
        elif disposition == "name-kept" and (forms.get((kind, obj)) != "B" or f"{obj}{_TWIN}" not in reason):
            out.append(f"{where}: name-kept is for a form-B function whose reason names its twin {obj}{_TWIN}")
        elif disposition == "no-caller" and (forms.get((kind, obj)) != "B" or kind != "function" or not reason):
            out.append(f"{where}: no-caller is for a form B function with no engine caller, with its reason")
        elif disposition == "id-twin" and (not obj.endswith(_TWIN) or kind != "function"
                                           or dispositions.get((kind, obj[:-len(_TWIN)], col), ("", ""))[0] != "name-kept"):
            out.append(f"{where}: id-twin is for a function <name>{_TWIN} whose original <name> is name-kept")
        elif disposition == "child-name-stamp" and (kind != "function" or obj not in _CHILD_NAME_STAMPS or not reason):
            out.append(f"{where}: child-name-stamp is for one of vectors-079's three child-row name triggers, with its reason")
        elif disposition == "name-from-id-stamp" and (kind != "function" or not obj.endswith("_name_from_id") or not reason):
            out.append(f"{where}: name-from-id-stamp is for one of vectors-090's <table>_name_from_id trigger functions, with its reason")
    return out


def test_each_disposition_keeps_its_rule():
    rows = _rows()
    forms = {(r[0], r[1]): r[5] for r in rows}
    parses = {(r[0], r[1]): r[6] for r in rows}
    assert _rule_breaches(_dispositions(), forms, parses, _sql_writers(), skip_dropped=True) == []


def test_the_rules_refuse_what_they_name():
    forms = {("function", "f_a"): "A", ("view", "v_b"): "B"}
    parses = {("function", "f_a"): "-", ("view", "v_b"): "-"}
    bad = {
        ("function", "f_a", "collection"): ("label-kept", "a reason"),                  # label-kept off the registry label
        ("function", "f_a", "catalog_collections.name"): ("label-kept", ""),            # no reason
        ("view", "v_b", "collection"): ("rename", ""),                                  # not in the vocabulary
        ("function", "f_a", "physical_collection"): ("both", ""),                       # both on form A
        ("function", "f_a", "superseded_by"): ("parse-removed", ""),                    # no parse to remove
        ("view", "v_b", "physical_collection"): ("writer-kept", "a reason"),             # writer-kept on form B
        ("function", "f_a", "source_collection"): ("writer-kept", "a reason"),           # f_a is not a SQL writer
        ("function", "f_a", "target_collection"): ("name-kept", "f_a_by_id"),            # name-kept on form A
        ("view", "v_b", "superseded_by"): ("name-kept", "no twin named"),                 # name-kept without its twin
        ("function", "f_c_by_id", "collection"): ("id-twin", ""),                         # its original is not name-kept
        ("function", "f_a", "metadata.origin_collection"): ("n-a", ""),                  # n-a with no reason
        ("view", "v_b", "metadata.origin_collection"): ("label-kept", "no ruling cited"),  # label-kept on a key, no R1 or VIOLATING reason
        ("function", "f_d", "collection"): ("id-twin", ""),                               # not a <name>_by_id
        ("function", "f_d", "superseded_by"): ("n-a", "a reason"),                       # n-a on a column reader
    }
    assert len(_rule_breaches(bad, forms, parses, frozenset())) == len(bad)
    assert _rule_breaches({("function", "f_a", "collection"): ("writer-kept", "stamps an id")}, forms, parses,
                          frozenset({"f_a"})) == []
    good = {("function", "f_a", "catalog_collections.name"): ("label-kept", "looks up the user's label"),
            ("view", "v_b", "collection"): ("both", ""),
            ("function", "f_a", "metadata.origin_collection"): ("n-a", "a file's labels are mapped to fresh ids, no live read"),
            ("view", "v_b", "metadata.origin_collection"): ("label-kept", "R1 reaper ruling (nexus-p2m1x.35): holds until P4.1"),
            ("function", "f_g", "metadata.origin_collection"): ("label-kept", "VIOLATING: label match after the latch; P3.7 switches it to id")}
    assert _rule_breaches(good, forms, parses) == []
    twin_forms = {("function", "f_e"): "B", ("function", "f_e_by_id"): "B"}
    twins = {("function", "f_e", "collection"): ("name-kept", "the id path is nexus.f_e_by_id"),
             ("function", "f_e_by_id", "collection"): ("id-twin", "matches by id")}
    assert _rule_breaches(twins, twin_forms, {}) == []


def test_the_views_that_read_both_shapes_are_p41s_redefine_list():
    rows = _rows()
    form_b_views = {r[1] for r in rows if r[0] == "view" and r[5] == "B"}
    assert form_b_views == _P41_REDEFINE_VIEWS, (
        f"the form-B views are P4.1's redefine-first list (nexus-p2m1x.35); census has {sorted(form_b_views)}")
    both_views = {obj for (kind, obj, _c), (d, _r) in _dispositions().items() if kind == "view" and d == "both"}
    assert both_views == _P41_REDEFINE_VIEWS, f"views disposed 'both': {sorted(both_views)}"


def _live_rows() -> list[list[str]]:
    proc = subprocess.run([sys.executable, str(_SCRIPT), str(_REPO), "--live"], capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr[-1000:]
    lines = [ln for ln in proc.stdout.splitlines() if ln and not ln.startswith("#")]
    return [ln.split("\t") for ln in lines[1:]]


def test_after_p35b_a_form_a_object_reads_no_name_but_the_label_or_a_writers_stamp():
    """The whole-tree census, P3.5b's own changelogs included: a form A object's name reads are the registry label, or the
    writer-kept stamp resolve of an object P3.5b left unchanged. Anything else is a form A reader still keyed on the name."""
    live = _live_rows()
    # non-vacuity: 151 rows measured 2026-12-13, with the drop move's on_complete read as a definer (it was 236 before it replaced the survivor bodies)
    assert len(live) > 140, f"only {len(live)} live rows: --live stopped seeing the readers"
    # writer-kept; and vectors-090's W-B trigger functions (RDR-229 P4.1 A3a), which set the name they read, until P4.1 drops the column
    kept = {(k, o, c) for (k, o, c), (d, _r) in _dispositions().items() if d in ("writer-kept", "name-from-id-stamp")}
    bad = sorted({(r[0], r[1], r[4]) for r in live
                  if r[5] == "A" and r[4] != "catalog_collections.name" and (r[0], r[1], r[4]) not in kept})
    assert not bad, f"form A objects still read a name column after P3.5b: {bad}"
    assert not any(r[0] == "trigger" for r in live), "the catalog-044 trigger still fires on a name column after P3.5b"


_P35B_FILES = (_REPO / "service" / "src" / "main" / "resources" / "db" / "changelog" / "vectors-077-rdr229-p35b-readers-both.xml",
               _REPO / "service" / "src" / "main" / "resources" / "db" / "changelog" / "vectors-078-rdr229-p35b-readers-continue.xml",
               _REPO / "service" / "src" / "main" / "resources" / "db" / "changelog" / "vectors-084-rdr229-ann-query-by-id.xml")


def _redefined_by_p35b() -> set[tuple[str, str]]:
    """(kind, object) of every function, view and trigger vectors-077, 078 or 084 creates or replaces, comments stripped."""
    out: set[tuple[str, str]] = set()
    for f in _P35B_FILES:
        text = re.sub(r"<!--.*?-->", "", f.read_text(), flags=re.S)
        for m in re.finditer(r"CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+(nexus\.\w+)\s*\(", text, re.I):
            out.add(("function", m.group(1).lower()))
        for m in re.finditer(r"CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+(nexus\.\w+)", text, re.I):
            out.add(("view", m.group(1).lower()))
        for m in re.finditer(r"CREATE\s+TRIGGER\s+(\w+)[^;]*?\bON\s+(nexus\.\w+)", text, re.I | re.S):
            out.add(("trigger", f"{m.group(2).lower()}.{m.group(1).lower()}"))
    return out


def test_a_both_or_id_disposition_names_an_object_p35b_redefines():
    """critique S4 (2026-11-23): 'both' and 'id' claim a redefinition, so the object must be created or replaced in
    vectors-077/078; an object P3.5b leaves on its last definer (no match to redefine) is 'unchanged-fallback' with a reason."""
    redefined = _redefined_by_p35b()
    assert len(redefined) > 50, f"non-vacuity: only {len(redefined)} objects found in vectors-077/078"
    claims = {(k, o) for (k, o, _c), (d, _r) in _dispositions().items() if d in ("both", "id")}
    assert not sorted(claims - redefined), f"'both'/'id' on objects vectors-077/078 do not redefine: {sorted(claims - redefined)}"
    kept = {(k, o) for (k, o, _c), (d, r) in _dispositions().items() if d == "unchanged-fallback"}
    assert not sorted(kept & redefined), f"'unchanged-fallback' on objects vectors-077/078 do redefine: {sorted(kept & redefined)}"
    assert all(r for (_k, _o, _c), (d, r) in _dispositions().items() if d == "unchanged-fallback"), "unchanged-fallback needs a reason"


# critique S5 (2026-11-23): the live SQL objects that still read a collection name after P3.5b. The pin moves only with a reader added or
# removed, read first, and in the same commit as the change.
#
# History of the single pin this section held until 2026-12-13 (a count of every live object that reads any name column or the label):
# 129 -> 132 (RDR-229 P3.7, nexus-p2m1x.27; linda 2026-11-23): vectors-079's three child-row trigger functions (on
# catalog_document_chunks, chunk_orphaned_at and topic_assignments) read chunks.collection to stamp the child's name, by
# design until P4.1 drops the name keys.
# 132 -> 147 (RDR-229 P4.1 step 0, A3a, nexus-p2m1x.35): vectors-090's fifteen <table>_name_from_id trigger functions read (and set) the
# collection name column they stamp, by design until P4.1 step 4 drops the columns.
# 147 -> 136 (RDR-229 P4.1 step 4, vectors-094, nexus-p2m1x.35): the step drops eleven of those <table>_name_from_id functions with the name
# columns they stamp (39 census rows, 11 objects).
# 136 -> 92 (RDR-229 P4.1 step 5, Phase F, nexus-p2m1x.35): vectors-095 drops 44 overloads (the 41 name-kept and no-caller functions and the
# three D8 taxonomy_ann_query text ones); the scanner honours a DROP by name.
# That pin carried a note that P4.1 lowers it to 0. It could not reach 0, for two reasons the scanner had: it read changelogs only, never
# db/rdr229/p41-drop-on-complete.sql (which replaces 44 survivor bodies and the two form-B views and drops seven functions when the drop move
# completes), and it counted the ~40 dispositions rows that read the registry label catalog_collections.name, a column that stays.
#
# Re-measured 2026-12-13, Sam's ruling on ask rdr229-p35b-pin-target, option 1 ("count the on_complete as a definer, split the label reads into
# their own line, and pin each part at its measured value"); owner tamsin, bead nexus-p2m1x.35. The scanner now reads the on_complete as a definer
# (--live only) just before vectors-095-rdr229-p41-step5-name-lookup-functions.xml, which is gated on the drop move having completed and rewrites 20
# of the on_complete's objects after it. The pin is three lines, each over objects (kind, name) with at least one row of its part:
#   92 -> 74 objects in all; the parts overlap (an object can read the label and a metadata key), so they do not sum to the total.
#   * a NAME COLUMN (collection, physical_collection, source_collection, target_collection, superseded_by): 33 -> 3 objects. The three left are
#     not reads of a dropped column; each of their 6 rows is pinned by (object, column, row count) in _NOT_READS, so a real read added to one of them
#     is a different count. No real reader of a dropped column remains.
#   * the REGISTRY LABEL (catalog_collections.name, which stays): 84 -> 73 objects, a count. The 7 functions the on_complete drops and the survivors it
#     rewrites to a clean body leave this line. Of the 73 as measured: 14 have a label-kept dispositions row, 9 a both or id row, and 50 have no
#     dispositions row for the label (the *_by_id twins, taxonomy_*, chunk_sensitive*, the two views); nothing here enforces that split.
#   * a LABEL KEY of a jsonb column (metadata.origin_collection, the quarantine origin: the R1 reaper rows disposed label-kept): 8 -> 8 objects,
#     pinned by name in _LIVE_LABEL_KEY_READERS. The key is data in chunks.metadata, not a column, so the drop does not touch it.
_LIVE_LABEL_READERS_PIN = 73
_LIVE_LABEL_KEY_READERS = frozenset({
    ("function", "nexus.gc_expire_quarantine"), ("function", "nexus.gc_expire_quarantine_bounded"),
    ("function", "nexus.gc_restore_rereferenced"), ("function", "nexus.gc_restore_rereferenced_bounded"),
    ("function", "nexus.quarantine_reattach_plan"), ("function", "nexus.quarantine_restore_chunks"),
    ("function", "nexus.reaper_expire_client_quarantine"), ("function", "nexus.reaper_expire_quarantine")})
#: The name-column rows that are left, as (kind, object, column) -> row count. None is a read of a dropped column:
#: catalog_reconcile_commit  r.physical_collection / w.physical_collection of the staging table nexus.catalog_reconcile_rows and its temp table _rc_w
#:                           (catalog_documents.physical_collection is dropped at step 4; these columns are the staging table's own and stay), at
#:                           vectors-095-rdr229-p41-step5-name-lookup-functions.xml:605, :716, :825 and :910;
#: topics_recount_doc_count  `collection := r.collection` copies a column of topics_doc_count_drift's result row (the registry label by id) into the
#:                           function's own OUT parameter (p41-drop-on-complete.sql:5576; vectors-095 does not redefine it);
#: collection_vector_stats   `collection` in the outer SELECT is the subquery's `r.name AS collection` output column (p41-drop-on-complete.sql:5612).
_NOT_READS = {("function", "nexus.catalog_reconcile_commit", "physical_collection"): 4,
              ("function", "nexus.topics_recount_doc_count", "collection"): 1,
              ("view", "nexus.collection_vector_stats", "collection"): 1}


def _live_parts(live: list[list[str]]) -> tuple[collections.Counter, set[tuple[str, str]], set[tuple[str, str]]]:
    """(name-column rows per (kind, object, column), registry-label readers, label-key readers) of the live rows."""
    column = collections.Counter((r[0], r[1], r[4]) for r in live
                                 if r[4] != "catalog_collections.name" and not r[4].startswith("metadata."))
    label = {(r[0], r[1]) for r in live if r[4] == "catalog_collections.name"}
    key = {(r[0], r[1]) for r in live if r[4].startswith("metadata.")}
    return column, label, key


def test_the_live_name_readers_are_pinned_part_by_part():
    column, label, key = _live_parts(_live_rows())
    assert dict(column) == _NOT_READS, (
        f"the live name-column rows are not the known non-reads: {dict(column)}; a row added is a read to look at, a row gone a reader removed")
    assert len(label) == _LIVE_LABEL_READERS_PIN, (
        f"{len(label)} live SQL objects read catalog_collections.name (pin {_LIVE_LABEL_READERS_PIN}): the label stays, so a move here is a reader "
        "added or removed")
    assert key == _LIVE_LABEL_KEY_READERS, f"the metadata label-key readers moved: {sorted(key ^ _LIVE_LABEL_KEY_READERS)}"


def test_a_read_added_to_a_known_non_read_object_is_not_hidden_by_it():
    live = [["function", "nexus.catalog_reconcile_commit", "x.xml:1", "1", "physical_collection", "B"] for _ in range(5)]
    column, _label, _key = _live_parts(live)
    assert dict(column) != _NOT_READS and column[("function", "nexus.catalog_reconcile_commit", "physical_collection")] == 5


# ---- the metadata-key reads (nexus-p2m1x.25): the scanner on a planted changelog -----------------------------------------------

_PLANTED = """<?xml version="1.0"?>
<databaseChangeLog><changeSet id="p-1" author="t"><sql splitStatements="false">
CREATE OR REPLACE FUNCTION nexus.planted(p_origin text) RETURNS bigint LANGUAGE plpgsql AS $f$
BEGIN
    PERFORM 1 FROM nexus.chunks c WHERE c.metadata->>'origin_collection' = p_origin;
    PERFORM 1 FROM nexus.chunks c WHERE COALESCE((c.metadata)->'origin_collection', 'x') = 'y';
    PERFORM 1 FROM nexus.chunks c WHERE c.metadata #>> '{origin_collection}' = p_origin;
    PERFORM 1 FROM nexus.chunks c WHERE jsonb_extract_path_text(c.metadata, 'origin_collection') = p_origin;
    PERFORM 1 FROM nexus.chunks c WHERE jsonb_exists(c.metadata, 'origin_collection');
    PERFORM 1 FROM nexus.chunks c WHERE c.metadata ? 'origin_collection';
    PERFORM 1 FROM nexus.chunks c WHERE c.metadata->>'quarantined_at' IS NOT NULL;
    PERFORM 1 FROM nexus.chunks c WHERE c.metadata->>'origin_collection_id' IS NOT NULL;
    UPDATE nexus.chunks c SET metadata = c.metadata || jsonb_build_object('origin_collection', p_origin) WHERE c.tenant_id = 't';
    RETURN 1;
END $f$;
</sql></changeSet></databaseChangeLog>
"""


def test_the_scanner_finds_each_form_of_a_metadata_key_read(tmp_path):
    res = tmp_path / "service/src/main/resources"
    (res / "db/changelog").mkdir(parents=True)
    (res / "db/rdr229").mkdir(parents=True)
    (res / "db/rdr229/p31-checks.tsv").write_text((_REPO / "service/src/main/resources/db/rdr229/p31-checks.tsv").read_text())
    (res / "db/changelog/db.changelog-master.xml").write_text(
        '<databaseChangeLog><include file="db/changelog/planted.xml"/></databaseChangeLog>')
    (res / "db/changelog/planted.xml").write_text(_PLANTED)
    proc = subprocess.run([sys.executable, str(_SCRIPT), str(tmp_path), "--write"], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr[-1500:]
    out = tmp_path / "service/src/test/resources/rdr229/p35b-reader-census.tsv"
    rows = [ln.split("\t") for ln in out.read_text().splitlines() if ln and not ln.startswith("#")][1:]
    lines = _PLANTED.splitlines()
    hit = {int(r[2].split(":")[1]) for r in rows if r[1] == "nexus.planted" and r[4] == "metadata.origin_collection"}
    # one row per (statement, column): each read statement of the function is a row, the id key, another key and the jsonb_build_object WRITE are not
    want = {n for n, ln in enumerate(lines, 1) if "PERFORM" in ln and "origin_collection" in ln and "origin_collection_id" not in ln}
    assert len(want) == 6
    # statement_at is the line the statement starts on: its PERFORM, except the first, which starts at the BEGIN above it
    first = min(want)
    assert hit == (want - {first}) | {first - 1}, (hit, want, rows)
    assert "id-key reads (never rows) 1 in 1 objects" in proc.stdout, proc.stdout


# ---- the drop move's on_complete as a definer (nexus-p2m1x.35, Sam 2026-12-13): the scanner on a planted tree --------------------

_ON_COMPLETE = "db/rdr229/p41-drop-on-complete.sql"
#: the changeset gated on the drop move having completed: the census reads the on_complete just before it, so it wins over the on_complete
_AFTER_MOVE = "db/changelog/vectors-095-rdr229-p41-step5-name-lookup-functions.xml"
_FN = "CREATE OR REPLACE FUNCTION nexus.{name}({args}) RETURNS bigint LANGUAGE sql AS $f${body}$f$;"
_READS_NAME = "SELECT count(*) FROM nexus.chunks c WHERE c.collection = p"
_READS_ID = "SELECT count(*) FROM nexus.chunks c WHERE c.collection_id = 1"


def _fn(name: str, body: str, args: str = "p text") -> str:
    return _FN.format(name=name, args=args, body=body)


def _changelog(*statements: str) -> str:
    return ('<?xml version="1.0"?><databaseChangeLog><changeSet id="o-1" author="t"><sql splitStatements="false">\n'
            + "\n".join(statements) + "\n</sql></changeSet></databaseChangeLog>")


_PLANTED_CHANGELOG = _changelog(*(_fn(n, _READS_NAME) for n in ("replaced_clean", "replaced_dirty", "dropped", "untouched",
                                                                 "later_dirty", "later_clean")))
# the changeset gated on the drop move: it writes after the on_complete, so its bodies are the live ones
_PLANTED_AFTER_MOVE = _changelog(_fn("later_dirty", _READS_NAME), _fn("later_clean", _READS_ID))
# the on_complete: a clean body over one reader, a body that still reads the name over another (written clean in the changelog below), a DROP,
# a -- comment that names a CREATE and a DROP (neither is one), and the tail of a plain SQL file
_PLANTED_ON_COMPLETE = "\n".join([
    "-- CREATE OR REPLACE FUNCTION nexus.untouched(p text) would replace it; DROP FUNCTION IF EXISTS nexus.untouched(text) would drop it",
    _fn("replaced_clean", _READS_ID),
    _fn("replaced_dirty", _READS_NAME),
    _fn("later_dirty", _READS_ID),
    _fn("later_clean", _READS_NAME),
    "DROP FUNCTION IF EXISTS nexus.dropped(text);",
    "ALTER TABLE nexus.chunks DROP COLUMN collection RESTRICT;",
    ""])


def _run_census_on_a_planted_tree(tmp_path: Path, on_complete: str | None, *, live: bool = True, changelog: str = _PLANTED_CHANGELOG,
                                  after_move: str | None = _PLANTED_AFTER_MOVE):
    """Write a tree of the changelog (and the gated changeset when after_move is given, included after it) and the on_complete, run the
    script on it, and return the finished process."""
    res = tmp_path / "service/src/main/resources"
    (res / "db/changelog").mkdir(parents=True)
    (res / "db/rdr229").mkdir(parents=True)
    (res / "db/rdr229/p31-checks.tsv").write_text((_REPO / "service/src/main/resources/db/rdr229/p31-checks.tsv").read_text())
    includes = ["db/changelog/planted.xml"] + ([_AFTER_MOVE] if after_move is not None else [])
    (res / "db/changelog/db.changelog-master.xml").write_text(
        "<databaseChangeLog>" + "".join(f'<include file="{i}"/>' for i in includes) + "</databaseChangeLog>")
    (res / "db/changelog/planted.xml").write_text(changelog)
    if after_move is not None:
        (res / _AFTER_MOVE).write_text(after_move)
    if on_complete is not None:
        (res / _ON_COMPLETE).write_text(on_complete)
    return subprocess.run([sys.executable, str(_SCRIPT), str(tmp_path), "--live" if live else "--write"],
                          capture_output=True, text=True, timeout=120)


def _rows_of(proc) -> list[list[str]]:
    assert proc.returncode == 0, proc.stderr[-1500:]
    return [ln.split("\t") for ln in proc.stdout.splitlines() if ln and not ln.startswith("#")][1:]


def _planted_live(tmp_path: Path) -> dict[str, list[str]]:
    return {r[1]: r for r in _rows_of(_run_census_on_a_planted_tree(tmp_path, _PLANTED_ON_COMPLETE))}


def test_the_on_complete_replacing_a_reader_with_a_clean_body_leaves_no_reader(tmp_path):
    # a CREATE OR REPLACE there replaces the last definition
    assert "nexus.replaced_clean" not in _planted_live(tmp_path)


def test_the_on_complete_dropping_a_reader_removes_it(tmp_path):
    assert "nexus.dropped" not in _planted_live(tmp_path)


def test_the_on_complete_body_is_the_one_scanned(tmp_path):
    # the replacement still reads the name: the row that remains is the on_complete's own text, not the changelog's
    live = _planted_live(tmp_path)
    assert live["nexus.replaced_dirty"][2].startswith("p41-drop-on-complete.sql:"), live


def test_an_object_the_on_complete_does_not_define_keeps_its_changelog_definition(tmp_path):
    # a -- comment naming a CREATE and a DROP of nexus.untouched replaces and drops nothing
    live = _planted_live(tmp_path)
    assert live["nexus.untouched"][2].startswith("planted.xml:"), live
    assert set(live) == {"nexus.replaced_dirty", "nexus.untouched", "nexus.later_dirty"}, live


def test_a_changeset_gated_on_the_drop_move_writes_after_the_on_complete_and_wins(tmp_path):
    live = _planted_live(tmp_path)
    # the on_complete made later_dirty clean; the gated changeset reads the name again, and its body is the live one
    assert live["nexus.later_dirty"][2].startswith("vectors-095-rdr229-p41-step5-name-lookup-functions.xml:"), live
    # the on_complete made later_clean dirty; the gated changeset cleans it
    assert "nexus.later_clean" not in live, live


def test_a_tree_without_the_gated_changeset_reads_the_on_complete_last(tmp_path):
    proc = _run_census_on_a_planted_tree(tmp_path, _PLANTED_ON_COMPLETE, after_move=None)
    live = {r[1]: r for r in _rows_of(proc)}
    assert live["nexus.later_clean"][2].startswith("p41-drop-on-complete.sql:"), live


def test_the_baseline_does_not_read_the_on_complete(tmp_path):
    # the committed baseline is the surface before P3.5b; the on_complete is a --live definer only
    proc = _run_census_on_a_planted_tree(tmp_path, _PLANTED_ON_COMPLETE, live=False)
    assert proc.returncode == 0, proc.stderr[-1500:]
    out = (tmp_path / "service/src/test/resources/rdr229/p35b-reader-census.tsv").read_text()
    rows = [ln.split("\t") for ln in out.splitlines() if ln and not ln.startswith("#")][1:]
    assert {r[1] for r in rows} == {"nexus.replaced_clean", "nexus.replaced_dirty", "nexus.dropped", "nexus.untouched",
                                    "nexus.later_dirty", "nexus.later_clean"}, rows


def test_a_tree_without_the_on_complete_is_refused_not_read_without_it(tmp_path):
    proc = _run_census_on_a_planted_tree(tmp_path, None)
    assert proc.returncode != 0 and "p41-drop-on-complete.sql is missing" in (proc.stderr + proc.stdout), (proc.returncode, proc.stderr[-500:])


# the census keys a function by its name, so the on_complete is checked by signature: PG makes an overload of a CREATE OR REPLACE whose argument
# types differ, and a DROP FUNCTION of one signature leaves its siblings, where the census would drop the name
_OVERLOADS = _changelog(_fn("ov", _READS_NAME, "p text"), _fn("two", _READS_NAME, "p text"), _fn("two", _READS_NAME, "p integer"))


def _overload_run(tmp_path: Path, on_complete: str):
    return _run_census_on_a_planted_tree(tmp_path, on_complete, changelog=_OVERLOADS, after_move=None)


def test_a_create_or_replace_with_a_new_signature_is_refused(tmp_path):
    proc = _overload_run(tmp_path, _fn("ov", _READS_ID, "p text, q integer"))
    assert proc.returncode != 0 and "matches no signature an earlier definer gave" in proc.stderr + proc.stdout, (proc.returncode, proc.stderr[-500:])


def test_a_drop_of_one_of_several_overloads_is_refused(tmp_path):
    proc = _overload_run(tmp_path, "DROP FUNCTION IF EXISTS nexus.two(text);")
    assert proc.returncode != 0 and "names no single existing overload" in proc.stderr + proc.stdout, (proc.returncode, proc.stderr[-500:])


def test_a_drop_of_a_signature_that_does_not_exist_is_refused(tmp_path):
    proc = _overload_run(tmp_path, "DROP FUNCTION IF EXISTS nexus.ov(bigint);")
    assert proc.returncode != 0 and "names no single existing overload" in proc.stderr + proc.stdout, (proc.returncode, proc.stderr[-500:])


def test_the_same_signature_in_other_spellings_is_a_replacement_and_its_drop_is_allowed(tmp_path):
    # argument names, DEFAULT clauses and type aliases are no part of the signature
    changelog = _changelog(_fn("ov", _READS_NAME, "p text, q integer DEFAULT 1, r double precision"),
                           _fn("gone", _READS_NAME, "p timestamp with time zone, q int4[]"))
    on_complete = "\n".join([_fn("ov", _READS_ID, "a text, b int4, c float8"), "DROP FUNCTION IF EXISTS nexus.gone(timestamp with time zone, integer[]);"])
    live = {r[1] for r in _rows_of(_run_census_on_a_planted_tree(tmp_path, on_complete, changelog=changelog, after_move=None))}
    assert live == set()
