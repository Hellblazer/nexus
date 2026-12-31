# SPDX-License-Identifier: AGPL-3.0-or-later
"""The evidence checker reads the native mac-arm64 and windows-x64 harness layouts (nexus-qouqu.1.21, RDR-272).

Each claim the linux-arm64 layout proves has to be borne by a file of the native layout; what a native harness
records nothing for is refused and listed.
"""
from __future__ import annotations

import json

import pytest

import engine_qualification_evidence as contents
from tests.scripts._q4_native_tree import MAC, WINDOWS, NativeTree

ARCHES = (MAC, WINDOWS)


def check(tree: NativeTree) -> dict:
    return contents.verify(tree.manifest, tree.root)


def refusal(tree: NativeTree) -> str:
    with pytest.raises(SystemExit) as caught:
        check(tree)
    return str(caught.value)


@pytest.fixture
def mac(tmp_path) -> NativeTree:
    return NativeTree(tmp_path, MAC)


@pytest.fixture
def windows(tmp_path) -> NativeTree:
    return NativeTree(tmp_path, WINDOWS)


@pytest.mark.parametrize("arch", ARCHES)
def test_a_complete_native_record_passes(tmp_path, arch):
    tree = NativeTree(tmp_path, arch)

    summary = check(tree)

    assert summary["platforms"] == [arch]
    assert summary["results"] == {f"{arch} {pair}": "pass" for pair in ("17/0.8.7", "17/1.0.0", "19/1.0.0")}
    assert (summary["pairs"], summary["cells"]) == (3, 3)
    assert summary["examined_nothing"] == []
    assert summary["held"] == []
    every = sum(len(dict.fromkeys(paths)) for areas in tree.areas.values() for paths in areas.values())
    assert summary["references"] == every


# One file of each stage a native harness has a record for, and each file the checker asks it to add, as
# (file, the claim or run refused); a harness's temporary names are reported by their glob.
GLOBS = {"latee5f6-out": "late*-out"}
MISSING = {
    MAC: (
        ("latee5f6-out", "recovery late.log"),
        ("paused-out", "recovery pause.log"),
        ("sibling.txt", "recovery sibling.log"),
        ("startup.json", "recovery unknown.log"),
        ("tenant.json", "service contracts.log"),
        ("contracts.log", "service contracts.log"),
        ("cohorts-cohort.jsonl", "search cohort.log"),
        ("sql-search.json", "search cases.log"),
        ("recovery.json", "database backup.log"),
        ("modules.json", "modules modules.log"),
        ("indexes.json", "indexes indexes.log"),
        ("exit.log", "recovery exit.log"),
        ("finish.log", "recovery finish.log"),
        ("baseline-initial.exact", "search cases.log"),
        ("writes-loaded.json", "writes run"),
        ("cohorts-service.json", "cohorts run"),
        ("service-loaded.json", "main run"),
    ),
    WINDOWS: (
        ("exit.log", "recovery exit.log"),
        ("busy.log", "recovery busy.log"),
        ("align.log", "modules align.log"),
        ("contracts.log", "service contracts.log"),
        ("baseline-changed.exact", "search cases.log"),
        ("hs1-loaded.json", "hs1 run"),
        ("extra19-service.json", "extra19 run"),
        ("service-loaded.json", "service run"),
    ),
}


@pytest.mark.parametrize(("arch", "name", "named"), [(a, n, w) for a, cases in MISSING.items() for n, w in cases])
def test_a_missing_stage_file_is_refused(tmp_path, arch, name, named):
    tree = NativeTree(tmp_path, arch)
    tree.remove(tree.pair_path("17/1.0.0", name))

    message = refusal(tree)

    assert f"{arch} 17/1.0.0 {named}" in message
    assert GLOBS.get(name, name) in message


@pytest.mark.parametrize(("name", "named"), [
    ("supplement/ws1-19.0-1.0.0.json", "recovery late.log"),
    ("supplement/hs1-19.0-1.0.0.json", "service pool.log"),
    ("supplement/ss1-19.0-1.0.0.json", "search supplement.log"),
    ("pause/pause1-19.0-1.0.0.json", "recovery pause.log"),
    ("19.0-1.0.0-worker.log", "recovery unknown.log"),
    ("19.0-1.0.0.json", "database recovery.log"),
    ("product-upgrade.log", "database audit-move.log"),
    ("hs1.log", "hs1 run"),
])
def test_a_missing_windows_report_is_refused(windows, name, named):
    windows.remove(f"{WINDOWS}/{name}")

    message = refusal(windows)

    assert named in message and name in message


def test_every_gap_is_listed_not_only_the_first(mac):
    mac.remove(mac.pair_path("17/0.8.7", "exit.log"))
    mac.remove(mac.pair_path("19/1.0.0", "busy.log"))

    message = refusal(mac)

    assert f"{MAC} 17/0.8.7 recovery exit.log" in message
    assert f"{MAC} 19/1.0.0 recovery busy.log" in message


@pytest.mark.parametrize(("arch", "file", "where"), [
    (MAC, "modules.json", "modules loaded.json"),
    (MAC, "writes-loaded.json", "writes run"),
    (WINDOWS, "hs1-loaded.json", "hs1 run"),
])
def test_another_module_digest_is_refused(tmp_path, arch, file, where):
    tree = NativeTree(tmp_path, arch)
    digest = tree.doc[arch]["17/1.0.0"]["loaded"]["vector"]
    tree.edit(tree.pair_path("17/1.0.0", file), digest, "sha256:" + "0" * 64)

    message = refusal(tree)

    assert f"{arch} 17/1.0.0 {where}" in message
    assert "digest" in message


@pytest.mark.parametrize(("arch", "file", "where"), [
    (MAC, "{pair}/service.json", "service engine.loaded"),
    (MAC, "{pair}/engine-mapped.txt", "service engine.loaded"),
    (MAC, "{pair}/supp-service.json", "supp run"),
    (WINDOWS, "19.0-1.0.0.json", "service engine.loaded"),
    (WINDOWS, "supplement/ws1-19.0-1.0.0.json", "ws1 run"),
    (WINDOWS, "pause/pause1-19.0-1.0.0.json", "pause run"),
    (WINDOWS, "{pair}/drills-service.json", "drills run"),
])
def test_another_engine_is_refused(tmp_path, arch, file, where):
    tree = NativeTree(tmp_path, arch)
    path = (tree.pair_path("19/1.0.0", file.split("/")[1]) if file.startswith("{pair}") else f"{arch}/{file}")
    tree.edit(path, tree.doc[arch]["19/1.0.0"]["engine"], "sha256:" + "0" * 64)

    message = refusal(tree)

    assert f"{arch} 19/1.0.0 {where}" in message
    assert "engine" in message


def test_a_windows_executable_that_is_not_the_assets_is_refused(windows):
    windows.edit_json(f"{WINDOWS}/19.0-1.0.0.json",
                      lambda doc: doc["service"].update(executable="sha256:" + "0" * 64))

    assert "the executable is not the one in" in refusal(windows)


@pytest.mark.parametrize("arch", ARCHES)
@pytest.mark.parametrize("area", ["database", "modules", "recovery", "service", "indexes", "search"])
def test_a_row_without_an_area_is_refused(tmp_path, arch, area):
    tree = NativeTree(tmp_path, arch)
    del tree.doc[arch]["19/1.0.0"]["evidence"][area]
    tree.save()

    assert f"{arch} 19/1.0.0 missing {area} evidence" in refusal(tree)


@pytest.mark.parametrize("arch", ARCHES)
def test_a_reference_the_claims_do_not_read_is_refused(tmp_path, arch):
    tree = NativeTree(tmp_path, arch)
    row = tree.doc[arch]["19/1.0.0"]["evidence"]
    row["recovery"] += " ; " + row["search"].split(" ; ")[-1]
    tree.save()

    assert "is not recovery evidence for this pair" in refusal(tree)


@pytest.mark.parametrize("arch", ARCHES)
def test_a_reference_given_twice_is_refused(tmp_path, arch):
    tree = NativeTree(tmp_path, arch)
    row = tree.doc[arch]["19/1.0.0"]["evidence"]
    row["recovery"] += " ; " + row["recovery"].split(" ; ")[0]
    tree.save()

    assert "is referenced twice" in refusal(tree)


@pytest.mark.parametrize("arch", ARCHES)
def test_a_reference_with_another_digest_is_refused(tmp_path, arch):
    tree = NativeTree(tmp_path, arch)
    row = tree.doc[arch]["19/1.0.0"]["evidence"]
    first, _, rest = row["database"].partition(" ; ")
    row["database"] = first[:-64] + "0" * 64 + " ; " + rest
    tree.save()

    assert "database: digest mismatch" in refusal(tree)


# A run log that has no failure line but never says this pair's run finished.
UNFINISHED = {
    MAC: (("probe.log", "^17.12/0.8.7 PASS$", "probe run"), ("matrix.log", "/p0/late", "main run"),
          ("cohorts.log", "^cohort passed 0 ", "cohorts run"), ("writes.log", "^17.12/0.8.7 ping", "writes run")),
    WINDOWS: (("database.log", "17.12-0.8.7 database complete", "database run"),
              ("service.log", "17.12-0.8.7 svc2 complete", "service run"),
              ("startup.log", "^17.12-0.8.7 passed", "startup run"),
              ("backup1.log", "^17.12-0.8.7 restored", "backup run"),
              ("hs1.log", "17.12-0.8.7 hs1 complete", "hs1 run"),
              ("pause/17.12-0.8.7-pause.log", "^PAUSED PASS", "pause run"),
              ("17.12-0.8.7-worker.log", "extra19 complete", "extra19 run")),
}


@pytest.mark.parametrize(("arch", "log", "line", "run"), [(a, *case) for a in ARCHES for case in UNFINISHED[a]])
def test_a_run_log_without_the_pairs_completion_line_is_refused(tmp_path, arch, log, line, run):
    tree = NativeTree(tmp_path, arch)
    tree.drop_lines(f"{arch}/{log}", line)

    message = refusal(tree)

    assert f"{arch} 17/0.8.7 {run}: " in message
    assert "lacks this pair's completion line" in message


# What the 1.0.5 native runs got wrong, each as one edit.
def test_a_mac_cluster_without_data_checksums_is_refused(mac):
    mac.edit(mac.pair_path("19/1.0.0", "database.txt"), "|on|C", "|off|C")

    assert "data checksums are off" in refusal(mac)


def test_a_mac_search_without_the_sparse_and_threshold_cases_is_refused(mac):
    def drop(doc):
        for results in doc.values():
            del results["sparse"], results["threshold"]

    mac.edit_json(mac.pair_path("19/1.0.0", "sql-search.json"), drop)

    message = refusal(mac)

    assert "no rebuilt-off sparse case" in message and "no rebuilt-off threshold case" in message


def test_a_filtered_search_that_lost_recall_is_refused(mac):
    mac.edit_json(mac.pair_path("17/1.0.0", "sql-search.json"),
                  lambda doc: doc["rebuilt-off"]["filtered"].update(recall=0.325))

    assert "rebuilt-off filtered recall is 0.325" in refusal(mac)


def test_an_unfiltered_listing_is_what_answers_the_unknown_module_check(tmp_path):
    mac, windows = NativeTree(tmp_path / "mac", MAC), NativeTree(tmp_path / "windows", WINDOWS)
    mac.edit_json(mac.pair_path("19/1.0.0", "modules.json"),
                  lambda doc: doc.update(mapped=[line for line in doc["mapped"] if "dyld" not in line]))
    windows.edit_json(f"{WINDOWS}/19.0-1.0.0.json", lambda doc: doc["modules"]["paths"].pop("ntdll"))

    for tree, arch in ((mac, MAC), (windows, WINDOWS)):
        (line,) = check(tree)["examined_nothing"]
        assert line.startswith(f"{arch} 19/1.0.0 ") and "examined nothing" in line


@pytest.mark.parametrize("path", [r"C:\elsewhere\lib\vector.dll", r"C:\build\hand\evil.dll"])
def test_a_windows_module_outside_the_runs_bundle_is_refused(windows, path):
    name = "vector" if path.endswith("vector.dll") else "evil"
    windows.edit_json(f"{WINDOWS}/19.0-1.0.0.json", lambda doc: doc["modules"]["paths"].update({name: path}))

    assert "modules modules.log" in refusal(windows)


def test_a_mac_module_outside_the_runs_bundle_is_refused(mac):
    mac.edit(mac.pair_path("19/1.0.0", "modules.json"), "bundle/lib/postgresql/vector.dylib",
             "other/lib/postgresql/vector.dylib")

    assert "vector is mapped outside the run's bundle" in refusal(mac)


def test_a_failure_line_in_a_native_run_log_is_refused(windows):
    windows.edit(f"{WINDOWS}/hs1.log", "17.12-0.8.7 hs1 complete\n",
                 "17.12-0.8.7 hs1 complete\nTraceback (most recent call last):\n")

    assert "hs1.log reports a failure" in refusal(windows)


def test_a_windows_search_matrix_extra_is_checked_against_its_engine_asset(windows):
    """The windows engine asset is the .txz, so the extra cells' engine is looked up under that name."""
    refs = windows._cell("cell-1024-17.12-0.8.7", "17.12/0.8.7", WINDOWS)
    cell = json.loads((windows.root / refs[0]["path"]).read_text())
    windows.doc["matrix_extra"] = {"cell_1024": {"completed": True, "failures": [], "refs": refs,
                                                 "summary": contents.files.matrix_summary(cell)}}
    windows.pin()

    assert check(windows)["cells"] == 4


def test_the_mac_harness_pause_drill_without_finalize_is_refused(mac):
    # pausedauto.py: the engine finishes the move itself, so there is no finalize call and no fifth row.
    path = mac.pair_path("19/1.0.0", "paused-out")
    mac.write(path, "late-commit|t|0|0|0|0\nERROR:  57014: canceling statement due to statement timeout\n"
                    "overlap returned success while paused and worker still blocked\nlate-commit|t|3|3|3|3\n"
                    "late-commit|t|4|4|4|4\ndone\nautomatic completion after exit PASS\n"
                    "late-commit|f|4|4|4|4\nreplay PASS\n")
    mac.pin()

    message = refusal(mac)

    assert "mac-arm64 19/1.0.0 recovery pause.log" in message and "late-commit rows differ" in message


def test_checksums_off_on_windows_is_a_database_gap_only(windows):
    def off(doc):
        doc["database"]["server"] = doc["database"]["server"].replace("\non\n", "\noff\n")

    windows.edit_json(f"{WINDOWS}/17.12-1.0.0.json", off)

    message = refusal(windows)

    assert "database database.log" in message and "data checksums are not on" in message
    assert "modules.log" not in message
