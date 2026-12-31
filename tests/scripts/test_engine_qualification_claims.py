# SPDX-License-Identifier: AGPL-3.0-or-later
"""The six predicates the three evidence layouts share, on facts (nexus-qouqu.1.24, RDR-272)."""
from __future__ import annotations

import pytest

import engine_qualification_claims as claims

LIB = "/b/bundle/lib/postgresql/"
MAC_PATHS = ["/b/bundle/bin/postgres", LIB + "vector.dylib", "/b/bundle/lib/libpq.dylib", "/usr/lib/dyld"]


def refused(action, *said: str) -> None:
    with pytest.raises(SystemExit) as caught:
        action()
    for text in said:
        assert text in str(caught.value)


# -- the mapping predicate ----------------------------------------------------------------------------------
def mapped(paths, examined=None, rules=claims.mac_rules(), known=("postgres", "vector")):
    return claims.mapped_modules("x", paths, "/b/bundle/", rules, set(known), [] if examined is None else examined)


def test_a_listing_of_the_bundle_and_the_system_names_the_recorded_modules():
    examined: list[str] = []

    assert mapped(MAC_PATHS, examined) == {"postgres", "vector"}
    assert examined == []


@pytest.mark.parametrize(("path", "said"), [
    ("/usr/lib/x.dylib (deleted)", "maps a deleted file"),
    ("/elsewhere/lib/postgresql/vector.dylib", "vector is mapped outside the run's bundle"),
    ("/b/bundle/lib/vector.dylib", "vector is mapped outside the run's bundle"),
    ("/b/bundle/lib/postgresql/evil.dylib", "unknown loaded module"),
    ("/opt/homebrew/lib/evil.dylib", "unknown loaded module"),
])
def test_anything_else_mapped_is_refused(path, said):
    refused(lambda: mapped([*MAC_PATHS, path]), said)


def test_a_filtered_listing_is_noted_and_not_refused():
    examined: list[str] = []
    mapped(MAC_PATHS[:-1], examined)

    assert len(examined) == 1 and "examined nothing" in examined[0]


def test_every_recorded_module_has_to_be_mapped():
    refused(lambda: claims.all_mapped("x", {"vector"}, ["vector", "pg_trgm"]), "lacks a mapping for pg_trgm")


@pytest.mark.parametrize("paths", [["/usr/lib/dyld"], ["/a/bundle/bin/postgres", "/b/bundle/bin/postgres"]])
def test_the_bundle_is_the_one_directory_the_anchor_is_mapped_from(paths):
    refused(lambda: claims.bundle_of("x", paths, claims.mac_rules(), "postgres"), "or several")


@pytest.mark.parametrize(("rules", "path", "bundle"), [
    (claims.linux_rules(), "/w/bundle/bin/postgres", "/w/bundle/"),
    (claims.mac_rules(), "/w/bundle/lib/postgresql/vector.dylib", "/w/bundle/"),
    (claims.windows_rules(), "c:\\w\\bundle\\bin\\postgres.exe", "c:\\w\\bundle\\"),
])
def test_each_platform_names_a_module_and_finds_its_bundle(rules, path, bundle):
    name = rules.name(path)

    assert claims.bundle_of("x", [path], rules, name) == bundle


def test_two_pairs_do_not_share_a_bundle():
    claims.bundles_of_one_pair("x", {"a": {"/1/", "/2/"}, "b": {"/3/"}})
    refused(lambda: claims.bundles_of_one_pair("x", {"a": {"/1/"}, "b": {"/1/"}}), "a and b map the same bundle /1/")


def trials(second_pid=2, numbers=(1, 2), paths=("/l",), listed=()):
    return [claims.Session(1, numbers[0], paths, frozenset()),
            claims.Session(second_pid, numbers[1], paths, frozenset(listed))]


def test_the_worker_is_mapped_in_two_backends():
    claims.worker_in_each_backend("x", trials(), "/l")


@pytest.mark.parametrize(("found", "said"), [
    (trials(second_pid=1), "lacks the two trials"),
    (trials(numbers=(1, 1)), "lacks the two trials"),
    (trials()[:1], "lacks the two trials"),
    (trials(listed={9}), "is another's"),
    (trials(paths=()), "lacks the pg_background mapping"),
])
def test_one_backend_or_another_listing_does_not_prove_the_replacement(found, said):
    refused(lambda: claims.worker_in_each_backend("x", found, "/l"), said)


def test_a_listing_is_cut_at_each_trial_line():
    text = "ignored /z\n1|signed_audit_check1|42|1\n/a\nnoise\n2|signed_audit_check2|42|1\n/b\n"

    found = claims.sessions(text, lambda line: (line, 7) if line.startswith("/") else None)

    assert [(s.pid, s.number, s.paths, s.listed_pids) for s in found] == [
        (1, 1, ("/a",), {7}), (2, 2, ("/b",), {7})]


# -- the engine and the per-run identity --------------------------------------------------------------------
def test_a_boot_names_the_engine_the_release_and_the_process():
    claims.booted("x", claims.Boot("e", "1.0.5", 3), "e", "1.0.5")


@pytest.mark.parametrize(("boot", "said"), [
    (claims.Boot("other", "1.0.5", 3), "booted another engine"),
    (claims.Boot("e", None, 3), "is not release 1.0.5"),
    (claims.Boot("e", "1.0.4", 3), "is not release 1.0.5"),
    (claims.Boot("e", "1.0.5", None), "records no booted engine process"),
    (claims.Boot("e", "1.0.5", 0), "records no booted engine process"),
    (claims.Boot("e", "1.0.5", True), "records no booted engine process"),
])
def test_a_boot_that_does_not_is_refused(boot, said):
    refused(lambda: claims.booted("x", boot, "e", "1.0.5"), said)


def measurement(pid=5, paths=("/a",), listed=()):
    return claims.Measurement(pid, paths, frozenset(listed))


def test_a_run_that_measured_its_own_backend_passes():
    claims.own_backend("x", measurement(listed={5}), {"probe": 4})


@pytest.mark.parametrize(("measured", "said"), [
    (measurement(pid=None), "restates digests"),
    (measurement(pid=0), "restates digests"),
    (measurement(pid="5"), "restates digests"),
    (measurement(paths=()), "restates digests"),
    (measurement(listed={5, 6}), "another process's"),
    (measurement(pid=4), "the same backend as the probe run"),
])
def test_a_restated_or_copied_measurement_is_refused(measured, said):
    refused(lambda: claims.own_backend("x", measured, {"probe": 4}), said)


def test_digests_are_the_recorded_ones():
    refused(lambda: claims.loaded_digests("x", {"a": "1", "b": "2"}, {"a": "1"}), "unknown loaded module b")
    refused(lambda: claims.loaded_digests("x", {}, {"a": "1"}), "differs from the recorded module digests")


# -- completion and failure ---------------------------------------------------------------------------------
def test_a_completion_line_names_the_run_and_the_pair_and_the_drills_print_linuxs():
    assert claims.completion("supp", "19.0/1.0.0") == "supp complete 19.0/1.0.0"
    assert claims.completion("drills", "19.0/1.0.0") == "extra PASS 19.0/1.0.0"
    assert claims.completion("drills-audit-move", "19.0/1.0.0") == "drill audit-move PASS 19.0/1.0.0"
    refused(lambda: claims.completed_run("x", "supp complete 19.0/1.0.00\n", "supp complete 19.0/1.0.0", "it"),
            "lacks it")


def test_failure_keys_are_read_at_every_depth():
    claims.no_failures("x", {"a_failure": "", "b": [{"c_failure": None}]}, ["a_failure"])
    refused(lambda: claims.no_failures("x", {}, ["a_failure"]), "lacks a_failure")
    refused(lambda: claims.no_failures("x", {"b": [{"c_failure": "boom"}]}), "records c_failure")


# -- recall, latency and memory -----------------------------------------------------------------------------
def test_recall_is_over_the_twelve_queries():
    claims.recall_over_queries("x", {"a": claims.Recall(12, 1.0)}, ["a"])
    refused(lambda: claims.recall_over_queries("x", {"b": claims.Recall(1, 1.0), "c": claims.Recall(12, 0.9)},
                                               ["a", "b", "c"]),
            "no a case", "b ran 1 queries, not 12", "c recall is 0.9")


def test_percentiles_are_the_harnesss():
    assert claims.percentiles(range(1, 13)) == (6, 12, 12)


@pytest.mark.parametrize("ms", [[100, 1, 1], [1, 500, 1], [1, 1, 1000], [-1, 1, 1], [1, 1]])
def test_each_percentile_is_under_its_own_bound(ms):
    claims.latency_budget("x", [99, 499, 999])
    refused(lambda: claims.latency_budget("x", ms), "is over the latency budget")


@pytest.mark.parametrize("ms", [[], ["1"] * 12, [-1.0] * 12, [float("inf")] * 12])
def test_latency_samples_are_times(ms):
    refused(lambda: claims.search_latency("x", ms), "latency samples are missing or not times")


def test_a_slow_search_is_over_the_budget():
    claims.search_latency("x", [1.0] * 12)
    refused(lambda: claims.search_latency("x", [1.0] * 11 + [60_000.0]), "over the latency budget")


@pytest.mark.parametrize("met", [False, None, "true", 1])
def test_a_harness_budget_verdict_has_to_be_met(met):
    refused(lambda: claims.harness_budget("x", met), "budget verdict")


@pytest.mark.parametrize(("arch", "source"), [("linux-arm64", "VmHWM"), ("linux-amd64", "VmHWM"),
                                              ("mac-arm64", "ri_lifetime_max_phys_footprint"),
                                              ("windows-x64", "PeakWorkingSet64")])
def test_backend_memory_is_the_platforms_lifetime_peak_under_the_line(arch, source):
    claims.backend_peak("x", 512 * 1024**2 - 1, source, arch)
    refused(lambda: claims.backend_peak("x", 1, "ps", arch), "not the lifetime peak " + source)
    for bytes_ in (512 * 1024**2, 0, None, 1.5):
        refused(lambda: claims.backend_peak("x", bytes_, source, arch), "over the memory budget")


# -- the shared claims of a drill's result ------------------------------------------------------------------
ROW = ["7", "pending", "4", "1", "1", "1", "1"]
DONE = ["7", "2026-12-31", "4", "4", "4", "4", "4"]


def test_a_resumed_run_finishes_and_replays():
    claims.finished("x", ROW, DONE, DONE)


@pytest.mark.parametrize(("initial", "finals"), [
    (DONE, [DONE]),
    (ROW, [DONE, ROW]),
    (ROW, [["8", *DONE[1:]]]),
    (ROW, [ROW]),
    (ROW, [["7", "pending", *DONE[2:]]]),
    (ROW, [[*DONE[:6], "3"]]),
])
def test_a_run_that_did_not_is_refused(initial, finals):
    refused(lambda: claims.finished("x", initial, *finals), "did not resume and replay")


def test_late_rows_are_the_linux_sequence():
    claims.late_rows("x", claims.LATE)
    refused(lambda: claims.late_rows("x", claims.LATE[:-1]), "differ from the passing sequence")
    refused(lambda: claims.late_rows("x", [*claims.LATE[:1], claims.LateRow(True, ("3", "3", "3", "2")),
                                           *claims.LATE[2:]]), "differ")


def test_an_index_inventory_is_of_one_database_valid_and_without_bpchar():
    good = claims.Index("nexus", "btree", True, False)
    claims.indexes_sound("x", [good], "nexus")
    for rows, said in (([], "lists no index"), ([claims.Index("other", "btree", True, False)], "another database"),
                       ([claims.Index("nexus", "btree", False, False)], "an invalid index"),
                       ([claims.Index("nexus", "btree", True, True)], "a bpchar index"),
                       ([claims.Index("nexus", "btree", True, False, True)], "collation of another version")):
        refused(lambda: claims.indexes_sound("x", rows, "nexus"), said)


def test_the_census_and_the_gin_count():
    claims.census("x", ["btree", "gin", "hnsw"])
    refused(lambda: claims.census("x", ["btree", "hnsw"]), "lacks the gin census")
    claims.gin_checked("x", 2, 2)
    refused(lambda: claims.gin_checked("x", 1, 2), "1 of 2 GIN indexes checked")
    refused(lambda: claims.gin_checked("x", 0, 0), "0 of 0")


def test_the_unknown_worker_blocks_and_then_writes_four_rows():
    claims.unknown_blocked("x", "data-move:arm-unknown")
    claims.resumed_four_rows("x", True, 4)
    for action in (lambda: claims.unknown_blocked("x", "other"),
                   lambda: claims.unknown_blocked("x", "data-move:arm-unknown", 1, 0),
                   lambda: claims.unknown_blocked("x", "data-move:arm-unknown", 0, 1)):
        refused(action, "did not block the call")
    for resumed, rows in ((False, 4), (True, 3)):
        refused(lambda: claims.resumed_four_rows("x", resumed, rows), "did not resume and write four rows")


def test_the_database_claims():
    claims.cluster_settings("x", "on", "C")
    refused(lambda: claims.cluster_settings("x", "off"), "data checksums are off")
    refused(lambda: claims.cluster_settings("x", "on", "en_US"), "the collation is en_US")
    refused(lambda: claims.backup_verified("x", "nope"), "did not verify")
    refused(lambda: claims.rows_recovered("x", "a", "b"), "differ from the source's")
    refused(lambda: claims.indexed_after_restore("x", "Seq Scan", "Index Scan", 1, 1), "through its index")
    refused(lambda: claims.indexed_after_restore("x", "Index Scan", "Index Scan", 1, 2), "through its index")
    refused(lambda: claims.databases_present("x", ["nexus"]), "lacks postgres, template1")


def test_the_service_claims():
    claims.tenant_isolation("x", True, True, "23503")
    claims.first_call_reconnects("x", [1], True, True)
    claims.dangling_rolled_back("x", "23503", True, True)
    for isolated, restricted in ((False, True), (True, False)):
        refused(lambda: claims.tenant_isolation("x", isolated, restricted, "23503"), "did not hold")
    refused(lambda: claims.tenant_isolation("x", True, True, "0"), "dangling insert 23503")
    for attempts, ended, replaced in (([], True, True), ([2], True, True), ([1], False, True), ([1], True, False)):
        refused(lambda: claims.first_call_reconnects("x", attempts, ended, replaced), "after pool loss failed")
    for state, rolled, control in (("0", True, True), ("23503", False, True), ("23503", True, False)):
        refused(lambda: claims.dangling_rolled_back("x", state, rolled, control), "did not roll back")


def test_worker_pids_are_a_hundred_matches():
    rows = [f"{i}|{i}|{i}" for i in range(1, 101)]
    claims.pid_matches("x", rows)
    for bad in (rows[:-1], [*rows[:-1], "100|1|2"]):
        refused(lambda: claims.pid_matches("x", bad), "100 worker PID matches")
