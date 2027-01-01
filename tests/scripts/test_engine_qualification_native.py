# SPDX-License-Identifier: AGPL-3.0-or-later
"""The evidence checker reads the native mac-arm64 and windows-x64 harness layouts (nexus-qouqu.1.21, RDR-272).

Each claim the linux-arm64 layout proves has to be borne by a file of the native layout, and one that is not is
refused and listed; ``not_checked`` names what the checker does not attempt.
"""
from __future__ import annotations

import json

import pytest

import engine_qualification_evidence as contents
from tests.scripts._q4_native_tree import (
    MAC,
    MAC_LOGS,
    WINDOWS,
    WINDOWS_LOGS,
    NativeTree,
    engine_archive,
    mixed_record,
)
from tests.scripts._q4_tree import sha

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
    assert (summary["pairs"], summary["cells"]) == (3, 6)  # three pair cells and three matrix_extra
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
        ("main-loaded.json", "main run"),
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
    ("supplement/ss2-19.0-1.0.0.json", "search supplement.log"),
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
    (WINDOWS, "{pair}/ws1-service.json", "ws1 run"),
    (WINDOWS, "{pair}/pause-service.json", "pause run"),
    (WINDOWS, "{pair}/drills-service.json", "drills run"),
])
def test_another_engine_is_refused(tmp_path, arch, file, where):
    tree = NativeTree(tmp_path, arch)
    path = (tree.pair_path("19/1.0.0", file.split("/")[1]) if file.startswith("{pair}") else f"{arch}/{file}")
    """A run's service record names the running executable; the report and the mac records, the asset."""
    text = (tree.root / path).read_text()
    engine = tree.doc[arch]["19/1.0.0"]["engine"]
    booted = engine if engine in text else "sha256:" + sha(engine_archive()[1])
    tree.edit(path, booted, "sha256:" + "0" * 64)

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


# run -> its log, for every run of each harness that leaves one.
LOGS = {
    MAC: {run: f"{log}.log" for run, log in MAC_LOGS.items()},
    WINDOWS: {**{run: f"{log}.log" for run, log in WINDOWS_LOGS.items()},
              "pause": "pause/17.12-0.8.7-pause.log", "extra19": "17.12-0.8.7-worker.log"},
}


@pytest.mark.parametrize(("arch", "run"), [(arch, run) for arch in ARCHES for run in LOGS[arch]])
def test_a_run_log_without_the_pairs_completion_line_is_refused(tmp_path, arch, run):
    tree = NativeTree(tmp_path, arch)
    tree.drop_lines(f"{arch}/{LOGS[arch][run]}", f"^{run} complete 17.12/0.8.7$")

    message = refusal(tree)

    assert f"{arch} 17/0.8.7 {run} run: " in message
    assert f"lacks this pair's completion line '{run} complete 17.12/0.8.7'" in message


@pytest.mark.parametrize("arch", ARCHES)
def test_the_drills_log_names_its_pair(tmp_path, arch):
    """Linux's own drill line; another pair's, or a bare one, says nothing about this pair."""
    tree = NativeTree(tmp_path, arch)
    path = tree.pair_path("17/0.8.7", "drills.log")
    tree.write(path, "extra PASS\nextra PASS 17.12/1.0.0\n")
    tree.pin()

    message = refusal(tree)

    assert f"{arch} 17/0.8.7 drills run: " in message
    assert "lacks this pair's completion line 'extra PASS 17.12/0.8.7'" in message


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
    windows.edit_json(f"{WINDOWS}/19.0-1.0.0.json", lambda doc: doc["modules"].update(
        mapped=[path for path in doc["modules"]["mapped"] if "ntdll" not in path]))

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
    windows.edit(f"{WINDOWS}/hs1.log", "hs1 complete 17.12/0.8.7\n",
                 "hs1 complete 17.12/0.8.7\nTraceback (most recent call last):\n")

    assert "hs1.log reports a failure" in refusal(windows)


@pytest.mark.parametrize("content", [None, b"not the released archive"], ids=["missing", "other-bytes"])
def test_a_windows_engine_asset_that_is_not_the_releases_is_refused(windows, content):
    """The booted executable's digest is read from the asset, so the asset has to be the release's."""
    (archive,) = (windows.root / WINDOWS / "assets").glob("nexus-service-*")
    archive.unlink() if content is None else archive.write_bytes(content)

    assert "is missing or not the release's" in refusal(windows)


def test_a_bare_assert_in_a_windows_task_is_refused(windows):
    """``str(AssertionError())`` is empty, so the failure key reads as passed; the log still shows the traceback."""
    windows.edit(f"{WINDOWS}/19.0-1.0.0-worker.log", "engine_late passed\n",
                 "Traceback (most recent call last):\n  assert rec['after'][2:]==['4']*5\nAssertionError\n")

    message = refusal(windows)

    assert "19.0-1.0.0-worker.log reports a failure" in message


@pytest.mark.parametrize("cell", ["pair", "matrix_extra"])
def test_a_windows_cell_records_the_executable_that_ran_not_the_asset(windows, cell):
    """The windows engine asset is the .txz; its boots report the digest of the executable inside it."""
    asset = windows.doc[WINDOWS]["19/1.0.0"]["engine"]
    directory = "cell-19.0-1.0.0" if cell == "pair" else "cell-1024-17.12-0.8.7"
    path = f"hnsw-matrix/results/{directory}/cell.json"
    windows.edit(path, "sha256:" + sha(engine_archive()[1]), asset)

    gaps = [line for line in refusal(windows).splitlines() if "ran a different engine" in line]

    named = "19/1.0.0" if cell == "pair" else "matrix_extra cell_1024_17.12-0.8.7"
    assert gaps and all(named in line for line in gaps), gaps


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

    assert "database database.log" in message and "data checksums are off, not on" in message
    assert "modules.log" not in message


# The driver's own rules: what holds a row, its references and the platform together (code review of 2fd3bede3a).
def row_change(tree: NativeTree, change) -> str:
    change(tree.doc[tree.arch]["19/1.0.0"])
    tree.save()
    return refusal(tree)


@pytest.mark.parametrize("arch", ARCHES)
@pytest.mark.parametrize(("change", "said"), [
    (lambda row: row.update(result="fail"), "result is 'fail'"),
    (lambda row: row.update(engine="sha256:" + "0" * 64), "used different engine bytes"),
    (lambda row: row["loaded"].pop("vector"), "incomplete runtime probes"),
    (lambda row: row.update(inventory=None), "a pass needs a signed inventory"),
    (lambda row: row["matrix"].update(oracle_hnsw_scans=99), "the matrix summary differs from its cell"),
], ids=["result", "engine", "loaded", "inventory", "matrix"])
def test_a_native_row_is_held_to_the_row_claims(tmp_path, arch, change, said):
    message = row_change(NativeTree(tmp_path, arch), change)

    assert f"{arch} 19/1.0.0" in message and said in message


@pytest.mark.parametrize("arch", ARCHES)
def test_a_row_that_leaves_out_a_file_its_claims_read_is_refused(tmp_path, arch):
    def change(row):
        row["evidence"]["recovery"] = " ; ".join(row["evidence"]["recovery"].split(" ; ")[1:])

    assert "the references are missing" in row_change(NativeTree(tmp_path, arch), change)


@pytest.mark.parametrize("arch", ARCHES)
def test_a_reference_that_is_not_a_file_with_a_digest_is_refused(tmp_path, arch):
    def change(row):
        row["evidence"]["search"] += " ; the run looked fine"

    assert "not a file reference with a digest" in row_change(NativeTree(tmp_path, arch), change)


def test_pairs_whose_ordered_results_differ_are_refused(tmp_path):
    mac, windows = NativeTree(tmp_path / "mac", MAC), NativeTree(tmp_path / "windows", WINDOWS)
    mac.edit(mac.pair_path("19/1.0.0", "http-search.log"), '"ordered": "e2', '"ordered": "f2')
    windows.edit_json(f"{WINDOWS}/19.0-1.0.0.json", lambda doc: doc["service"]["serving"].update(ordered="f" * 64))

    for tree, arch in ((mac, MAC), (windows, WINDOWS)):
        assert f"{arch}: the pairs' ordered results differ" in refusal(tree)


@pytest.mark.parametrize("arch", ARCHES)
def test_two_pairs_whose_bundle_directories_are_swapped_are_refused(tmp_path, arch):
    """Each listing is whole and its digests match; only the directory it maps from is the other pair's."""
    tree = NativeTree(tmp_path, arch)
    pairs = ("17/0.8.7", "17/1.0.0")
    first, second = (("b0", "b1") if arch == MAC else (tree.key(pairs[0]), tree.key(pairs[1])))
    for pair, ours, theirs in ((pairs[0], first, second), (pairs[1], second, first)):
        path = tree.root / tree.pair_path(pair, "align.log")
        old = f"/{ours}/bundle" if arch == MAC else rf"db2\{ours}\relocated"
        text = path.read_text()
        assert old in text
        path.write_text(text.replace(old, old.replace(ours, theirs)))
    tree.pin()

    message = refusal(tree)

    for pair in pairs:
        assert f"{arch} {pair} modules align.log: " in message
    assert "maps another pair's bundle" in message


def test_a_record_of_linux_and_a_native_platform_passes_with_cells_per_platform(tmp_path):
    tree = mixed_record(tmp_path / "root", tmp_path / "scratch")

    summary = contents.verify(tree.manifest, tree.root)

    assert sorted(summary["platforms"]) == ["linux-arm64", MAC]
    assert summary["pairs"] == 6


def test_a_native_platform_of_a_mixed_record_reads_its_own_cells(tmp_path):
    tree = mixed_record(tmp_path / "root", tmp_path / "scratch")
    path = f"hnsw-matrix/results/{MAC}/cell-19.0-1.0.0/plans.txt"
    (tree.root / path).unlink()
    tree.pin()

    with pytest.raises(SystemExit) as caught:
        contents.verify(tree.manifest, tree.root)

    assert f"{MAC} 19/1.0.0 search plans.txt" in str(caught.value)
