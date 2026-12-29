# SPDX-License-Identifier: AGPL-3.0-or-later
"""``engine_qualification.py evidence MANIFEST ROOT --addendum ADDENDUM_ROOT`` (RDR-272).

The addendum under test is built from excerpts of real addendum runs by ``_q4_addendum``.
"""
from __future__ import annotations

import csv
import json
import lzma
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

import engine_qualification_evidence as contents
import pg_candidate_manifest as pg
from tests.scripts._q4_addendum import JOB, MAPS, RESULTS, Addendum, chain_path, slug
from tests.scripts._q4_tree import ARCH, ENGINE, Tree

CHECKER = Path(__file__).resolve().parents[2] / "scripts" / "engine_qualification.py"
FIRST = "17.12/0.8.7"
PG19 = "19.0/1.0.0"


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    return Tree(tmp_path / "published")


@pytest.fixture
def addendum(tree: Tree, tmp_path: Path) -> Addendum:
    return Addendum(tree, tmp_path / "addendum")


def _run(add: Addendum) -> dict:
    return contents.verify(add.tree.manifest, add.tree.root, add.root)


def _held(add: Addendum, *needles: str) -> list[str]:
    held = _run(add)["held"]
    for needle in needles:
        assert any(needle in line for line in held), (needle, held)
    return held


def _libs(result: dict, stage: str) -> list[dict]:
    """The library lists of a stage's processes, in either harness format."""
    stages = result.get("library_inventory")
    processes = stages[stage]["processes"] if stages else result["stages"][stage]
    return [p["libraries"] for p in processes]


def _lib(libraries: list[dict], name: str) -> dict:
    return next(lib for lib in libraries if lib["path"].endswith("/" + name))


# A clean addendum supplements the published rows.


def test_clean_addendum_supplements_the_filtered_listings(addendum: Addendum) -> None:
    summary = _run(addendum)
    assert summary["held"] == [] and summary["examined_nothing"] == [], summary
    report = summary["addendum"]
    assert len(report["supplemented"]) == 6 and len(report["maps_runs"]) == 3
    assert report["maps_runs"][f"{ARCH} 17/0.8.7"].endswith("runs/chain2-17.12-0.8.7/out/chain.json")
    assert set(report["items"]) == {MAPS, RESULTS, JOB}
    assert report["controls"] == [f"{MAPS}/runs/mint-red/out/mint.json"]
    assert f"{MAPS}/runs/mint-19.0-1.0.0/out/mint.json" in report["no_pass_flag"]
    assert report["modules_never_mapped"][f"{ARCH} 19/1.0.0"] == ["amcheck", "pg_trgm", "vector"]
    assert len(report["sha256"]) == 64


def test_without_an_addendum_the_published_rows_stay_held(addendum: Addendum) -> None:
    summary = contents.verify(addendum.tree.manifest, addendum.tree.root)
    assert len(summary["examined_nothing"]) == 6 and "addendum" not in summary


def test_the_second_chain_format_is_read(addendum: Addendum) -> None:
    for version in pg.PAIRS:
        addendum.write(f"{MAPS}/runs/chain3-{slug(version)}/out/chain3.json", addendum.chain("chain3.json", version))
    _newer(addendum, "chain3")
    summary = _run(addendum)
    assert summary["held"] == [] and summary["examined_nothing"] == [], summary["held"]
    assert all("chain3" in run for run in summary["addendum"]["maps_runs"].values())


def _newer(addendum: Addendum, family: str) -> None:
    for version in pg.PAIRS:
        path = f"{MAPS}/runs/{family}-{slug(version)}/out/{family}.json"
        addendum.change(path, lambda d: d.update(started="2026-12-29T23:00:00Z"))


# The unknown-module rule on unfiltered maps.


@pytest.mark.parametrize("path", ["/opt/inject/hook.so", "/usr/lib/postgresql/17/lib/auto_explain.so",
                                  "/tmp/work/w/cluster/bundle/lib/libpq.so.5"])
@pytest.mark.parametrize("stage", ["backends-replaced", "file-replaced-retained"])
def test_an_unknown_library_holds_in_every_stage(addendum: Addendum, stage: str, path: str) -> None:
    addendum.change(chain_path(FIRST), lambda d: _libs(d, stage)[0].append(
        {"path": path, "deleted": False, "origin": "other", "sha256": "sha256:" + "9" * 64}))
    held = _held(addendum, path)
    assert len(_run(addendum)["examined_nothing"]) == 2, held  # only this row's lines stay


def test_an_expected_module_from_another_bundle_holds(addendum: Addendum) -> None:
    addendum.change(chain_path(FIRST), lambda d: _lib(_libs(d, "preload")[0], "pg_background.so").update(
        path="/tmp/work/w/other/bundle/lib/postgresql/pg_background.so"))
    _held(addendum, "outside the run's bundle")


def test_a_process_from_a_second_bundle_holds(addendum: Addendum) -> None:
    def move(data: dict) -> None:
        for lib in _libs(data, "preload")[0]:
            lib["path"] = lib["path"].replace("/w/cluster/", "/w/other/")

    addendum.change(chain_path(FIRST), move)
    _held(addendum, "more than one bundle")


@pytest.mark.parametrize("name", ["pg_background.so", "plpgsql.so"])
def test_a_deleted_library_holds_in_a_clean_stage(addendum: Addendum, name: str) -> None:
    addendum.change(chain_path(FIRST), lambda d: _lib(_libs(d, "backends-replaced")[3], name).update(deleted=True))
    _held(addendum, f"{name} is mapped deleted")


def test_only_the_swapped_module_may_be_deleted_in_a_fault_stage(addendum: Addendum) -> None:
    addendum.change(chain_path(FIRST), lambda d: _lib(_libs(d, "file-replaced-retained")[0], "postgres").update(
        deleted=True))
    _held(addendum, "postgres is mapped deleted")


@pytest.mark.parametrize("name", ["postgres", "pg_background.so", "plpgsql.so"])
def test_other_bytes_hold_in_a_clean_stage(addendum: Addendum, name: str) -> None:
    addendum.change(chain_path(FIRST), lambda d: _lib(_libs(d, "backends-replaced")[3], name).update(
        sha256="sha256:" + "9" * 64))
    _held(addendum, f"{name} differs from the recorded digest")


def test_an_unreviewed_module_holds_and_names_the_archive_member(addendum: Addendum) -> None:
    addendum.doc["reviewed_modules"] = {}
    addendum.save()
    summary = _run(addendum)
    for version in pg.PAIRS:
        assert any(f"({version})" in line and "plpgsql" in line and "no reviewed digest" in line
                   and "equals the release archive member" in line for line in summary["held"]), summary["held"]
    assert len(summary["examined_nothing"]) == 6


@pytest.mark.parametrize("version", [FIRST, PG19])
def test_a_reviewed_digest_must_be_the_archive_member(addendum: Addendum, version: str) -> None:
    addendum.doc["reviewed_modules"][version]["plpgsql"] = "sha256:" + "9" * 64
    addendum.save()
    _held(addendum, "reviewed digest of plpgsql is not the release archive member")


def test_a_reviewed_digest_needs_the_archive(addendum: Addendum) -> None:
    name = "nexus-pg-linux-arm64-pg17.12-vector0.8.7-pgbg2.0.5.txz"
    (addendum.tree.root / ARCH / "assets" / name).unlink()
    _held(addendum, "release archive")


def test_a_listing_without_the_c_library_holds(addendum: Addendum) -> None:
    def drop(data: dict) -> None:
        libraries = _libs(data, "preload")[0]
        libraries[:] = [lib for lib in libraries if "libc.so" not in lib["path"]]

    addendum.change(chain_path(FIRST), drop)
    _held(addendum, "examined nothing")


@pytest.mark.parametrize(("change", "message"), [
    (lambda d: d["library_inventory"].pop("backends-replaced"), "no engine backend"),
    (lambda d: d.pop("library_inventory"), "no unfiltered maps"),
    (lambda d: d["library_inventory"]["preload"]["processes"][0].update(libraries=[]), "maps no server binary"),
])
def test_a_run_that_examined_nothing_holds(addendum: Addendum, change, message: str) -> None:
    addendum.change(chain_path(FIRST), change)
    _held(addendum, message)


# Verdicts, engine binding and run selection.


@pytest.mark.parametrize(("key", "value", "message"), [
    ("passed", False, "did not pass"),
    ("completed", False, "did not pass"),
    ("failures", ["x lost"], "x lost"),
    ("engine_sha256", "sha256:" + "a" * 64, "another engine"),
    ("live_sha256", "sha256:" + "a" * 64, "another engine"),
    ("release_version", "1.0.3", "another release"),
])
@pytest.mark.parametrize("run", [chain_path(FIRST), f"{RESULTS}/round2/runs/race2-17.12-0.8.7/out/race2.json"])
def test_a_result_that_did_not_pass_on_this_engine_holds(
    addendum: Addendum, run: str, key: str, value: object, message: str
) -> None:
    addendum.change(run, lambda d: d.update({key: value}))
    _held(addendum, message)


def test_the_newest_run_of_a_pair_is_the_one_judged(addendum: Addendum) -> None:
    for version in pg.PAIRS:
        chain = json.loads(addendum.chain("chain3.json", version))
        chain.update(passed=False, failures=["crashed"], started="2026-12-29T23:00:00Z")
        addendum.write(f"{MAPS}/runs/chain3-{slug(version)}/out/chain3.json", json.dumps(chain))
    addendum.pin()
    _held(addendum, "crashed", "chain3")


def test_a_pointer_picks_the_run_and_names_the_newer_one(addendum: Addendum) -> None:
    newer = f"{MAPS}/runs/chain3-{slug(FIRST)}/out/chain3.json"
    chain = json.loads(addendum.chain("chain3.json", FIRST))
    chain.update(passed=False, started="2026-12-29T23:00:00Z")
    addendum.write(newer, json.dumps(chain))
    addendum.item(MAPS)["runs"] = {FIRST: chain_path(FIRST).removeprefix(MAPS + "/")}
    addendum.pin()
    summary = _run(addendum)
    assert summary["held"] == [], summary["held"]
    assert summary["addendum"]["superseding"] == [newer]


def test_a_pointer_to_no_listed_run_holds(addendum: Addendum) -> None:
    addendum.item(MAPS)["runs"] = {FIRST: "runs/absent/out/chain.json"}
    addendum.save()
    _held(addendum, "points at no listed result")


def test_a_result_outside_the_digest_list_holds(addendum: Addendum) -> None:
    addendum.write(f"{MAPS}/round2/runs/chain3-x/out/chain3.json", addendum.chain("chain3.json", FIRST))
    _held(addendum, "unpinned result")


def test_a_red_run_that_is_not_declared_a_control_holds(addendum: Addendum) -> None:
    del addendum.item(MAPS)["controls"]
    addendum.save()
    _held(addendum, "another engine", "mint-red")


def test_a_pair_with_no_maps_run_holds(addendum: Addendum) -> None:
    (addendum.root / chain_path(PG19)).unlink()
    addendum.pin()
    _held(addendum, "19.0/1.0.0: no maps run")


# Digest lists and the addendum manifest.


def test_a_changed_digest_list_holds(addendum: Addendum) -> None:
    addendum.item(RESULTS)["sums"]["SHA256SUMS"] = "sha256:" + "0" * 64
    addendum.save()
    _held(addendum, "digest list SHA256SUMS changed")


@pytest.mark.parametrize(("change", "message"), [
    (lambda p: p.write_text("{}"), "digest mismatch"),
    (lambda p: p.unlink(), "listed file is missing"),
])
def test_a_listed_file_must_be_unchanged(addendum: Addendum, change, message: str) -> None:
    change(addendum.root / f"{RESULTS}/harness/race.py")
    _held(addendum, message)


@pytest.mark.parametrize(("change", "message"), [
    (lambda i: i.update(engine="sha256:" + "a" * 64), "another engine"),
    (lambda i: i.update(pairs=["16.4/0.7.0"]), "database pair"),
    (lambda i: i.update(pairs=[]), "database pair"),
    (lambda i: i.update(supplements=""), "supplements"),
    (lambda i: i.update(supplements=["recovery"]), "supplements"),
    (lambda i: i.update(controls=["runs/absent/out/race.json"]), "control run that is no listed result"),
    (lambda i: i.update(kind="notes"), "unknown kind"),
    (lambda i: i.update(sums={}), "no digest list"),
    (lambda i: i.update(dir="../published"), "leaves the addendum root"),
])
def test_an_item_that_does_not_describe_itself_holds(addendum: Addendum, change, message: str) -> None:
    change(addendum.item(RESULTS))
    addendum.save()
    _held(addendum, message)


def test_an_addendum_for_another_record_is_refused(addendum: Addendum) -> None:
    addendum.save()
    data = json.loads((addendum.root / "addendum.json").read_text())
    data["manifest_sha256"] = "0" * 64
    (addendum.root / "addendum.json").write_text(json.dumps(data))
    with pytest.raises(SystemExit, match="another record"):
        _run(addendum)


def test_a_missing_addendum_manifest_is_refused(addendum: Addendum) -> None:
    (addendum.root / "addendum.json").unlink()
    with pytest.raises(SystemExit, match="Release held: "):
        _run(addendum)


def test_directories_no_item_lists_are_named(addendum: Addendum) -> None:
    addendum.write("red-1.0.1/nexus-service-linux-arm64", "old")
    addendum.write("nexus-qouqu.1.15/prospero-recovery-01/SHA256SUMS.evidence", "")
    assert _run(addendum)["addendum"]["unlisted"] == ["nexus-qouqu.1.15/prospero-recovery-01", "red-1.0.1"]


# Prospero-style jobs.


def _job_log(version: str = FIRST) -> str:
    return f"{JOB}/retry_sibling-recovery-{slug(version)}.log"


@pytest.mark.parametrize(("relative", "text", "message"), [
    (f"{JOB}/job.rc", "1\n", "job.rc is not 0"),
    (_job_log(), "server stopped\n", "lacks its verdict line"),
    (_job_log(), "extra PASS 17.12/0.8.7\nrecovery FAILED\n", "reports a failure"),
])
def test_a_job_that_did_not_pass_holds(addendum: Addendum, relative: str, text: str, message: str) -> None:
    addendum.write(relative, text)
    addendum.pin()
    _held(addendum, message)


def test_a_job_without_its_return_code_holds(addendum: Addendum) -> None:
    (addendum.root / JOB / "job.rc").unlink()
    addendum.pin()
    _held(addendum, "job.rc")


@pytest.mark.parametrize(("lines", "message"), [
    (["server stopped"], "is no verdict line"),
    ([], "names no verdict line for 17.12/0.8.7"),
])
def test_a_job_item_must_name_passing_lines_for_each_pair(addendum: Addendum, lines: list[str], message: str) -> None:
    addendum.item(JOB)["verdicts"][_job_log().removeprefix(JOB + "/")] = lines
    addendum.save()
    _held(addendum, message)


def _evidence(addendum: Addendum, name: str) -> str:
    path = next((addendum.root / JOB / "evidence").glob(f"*/17-0.8.7/{name}"))
    return str(path.relative_to(addendum.root))


@pytest.mark.parametrize(("name", "text", "message"), [
    ("engine.loaded", "a" * 64 + "  /proc/1/exe\n", "not the row's engine"),
    ("version.json", '{"release_version": "1.0.3"}', "not release 1.0.4"),
    ("loaded.json", '{"postgres": "sha256:00"}', "differs from the recorded module digests"),
])
def test_a_job_run_of_other_bytes_holds(addendum: Addendum, name: str, text: str, message: str) -> None:
    addendum.write(_evidence(addendum, name), text)
    addendum.pin()
    _held(addendum, message)


def test_a_job_that_binds_no_engine_holds(addendum: Addendum) -> None:
    for path in (addendum.root / JOB).rglob("engine.loaded"):
        path.unlink()
    addendum.pin()
    _held(addendum, "binds no engine")


# The command.


@pytest.mark.parametrize("reviewed", [True, False])
def test_the_checker_mode_takes_the_addendum(addendum: Addendum, reviewed: bool) -> None:
    if not reviewed:
        addendum.doc["reviewed_modules"] = {}
        addendum.save()
    result = subprocess.run(
        [sys.executable, str(CHECKER), "evidence", str(addendum.tree.manifest), str(addendum.tree.root),
         "--addendum", str(addendum.root)], capture_output=True, text=True, timeout=60, check=False)
    assert (result.returncode == 0) == reviewed, result.stderr
    assert bool(json.loads(result.stdout)["addendum"]["maps_runs"]) == reviewed
    assert ("Release held: " in result.stderr and "plpgsql" in result.stderr) != reviewed


def test_the_checker_mode_refuses_other_arguments(addendum: Addendum) -> None:
    result = subprocess.run(
        [sys.executable, str(CHECKER), "evidence", str(addendum.tree.manifest), str(addendum.tree.root), "--other",
         str(addendum.root)], capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode != 0 and "Release held: usage" in result.stderr
    assert ENGINE not in result.stdout


def test_a_failed_maps_run_supplements_nothing(addendum: Addendum) -> None:
    addendum.change(chain_path(FIRST), lambda d: d.update(passed=False))
    summary = _run(addendum)
    assert len(summary["examined_nothing"]) == 2 and f"{ARCH} 17/0.8.7" not in summary["addendum"]["maps_runs"]


def test_a_rerun_supersedes_whatever_its_directory_is_called(addendum: Addendum) -> None:
    addendum.change(chain_path(FIRST), lambda d: d.update(passed=False))
    rerun = f"{MAPS}/round2/runs/chain3run2-{slug(FIRST)}/out/chain3.json"
    chain = json.loads(addendum.chain("chain3.json", FIRST))
    chain.update(started="2026-12-29T23:00:00Z")
    addendum.write(rerun, json.dumps(chain))
    addendum.pin()
    summary = _run(addendum)
    assert summary["held"] == [], summary["held"]
    assert summary["addendum"]["maps_runs"][f"{ARCH} 17/0.8.7"] == rerun


def test_the_report_names_every_judged_run_even_when_it_holds(addendum: Addendum) -> None:
    addendum.doc["reviewed_modules"] = {}
    addendum.save()
    used = _run(addendum)["addendum"]["runs_used"]
    assert chain_path(FIRST) in used and f"{RESULTS}/round2/runs/race2-19.0-1.0.0/out/race2.json" in used
    assert f"{MAPS}/runs/mint-red/out/mint.json" not in used and len(used) == 9


# Stages that swap the module on purpose.


@pytest.mark.parametrize("stage", ["file-replaced-retained", "file-replaced-new-backends", "wrong-bytes",
                                   "replaced-while-running", "replaced-new-session", "replaced-next-move",
                                   "restored-no-restart"])
def test_the_swapped_module_may_be_deleted_in_each_fault_stage(addendum: Addendum, stage: str) -> None:
    def rename(data: dict) -> None:
        inventory = data["library_inventory"]
        inventory[stage] = inventory.pop("file-replaced-retained")

    addendum.change(chain_path(FIRST), rename)
    assert _run(addendum)["held"] == []


def test_a_module_from_a_system_directory_is_not_a_system_library(addendum: Addendum) -> None:
    addendum.change(chain_path(FIRST), lambda d: _libs(d, "preload")[0].append(
        {"path": "/usr/lib/aarch64-linux-gnu/vector.so", "deleted": False, "origin": "system", "sha256": "x"}))
    _held(addendum, "vector.so is mapped outside the run's bundle")


def test_an_unrecorded_module_with_other_bytes_says_so(addendum: Addendum) -> None:
    addendum.doc["reviewed_modules"] = {}
    addendum.save()
    addendum.change(chain_path(FIRST), lambda d: _lib(_libs(d, "backends-replaced")[3], "plpgsql.so").update(
        sha256="sha256:" + "9" * 64))
    _held(addendum, "which differs from the release archive member")


def test_a_process_without_a_library_list_holds(addendum: Addendum) -> None:
    addendum.change(chain_path(FIRST), lambda d: d["library_inventory"]["preload"]["processes"][0].pop("libraries"))
    _held(addendum, "no unfiltered maps")


def test_a_release_archive_of_other_bytes_holds(addendum: Addendum) -> None:
    name = "nexus-pg-linux-arm64-pg17.12-vector0.8.7-pgbg2.0.5.txz"
    with (addendum.tree.root / ARCH / "assets" / name).open("ab") as archive:
        archive.write(b"\0" * 4)
    _held(addendum, f"{name} is missing or not the release's")


def test_a_chain_run_is_held_to_the_maps_rule_in_any_item(addendum: Addendum) -> None:
    chain = json.loads(addendum.chain("chain.json", FIRST))
    _libs(chain, "preload")[0].append({"path": "/opt/inject/hook.so", "deleted": False, "origin": "other"})
    addendum.write(f"{RESULTS}/round2/runs/chain-{slug(FIRST)}/out/chain.json", json.dumps(chain))
    addendum.pin()
    _held(addendum, "/opt/inject/hook.so")


# Which run is judged.


def test_the_newest_run_wins_even_when_it_sorts_first(addendum: Addendum) -> None:
    addendum.change(chain_path(FIRST), lambda d: d.update(passed=False))
    chain = json.loads(addendum.chain("chain3.json", FIRST))
    chain.update(started="2026-12-29T23:00:00Z")
    addendum.write(f"{MAPS}/runs/aaa-{slug(FIRST)}/out/chain3.json", json.dumps(chain))
    addendum.pin()
    assert _run(addendum)["held"] == []


def test_a_pointer_to_the_newest_run_supersedes_nothing(addendum: Addendum) -> None:
    addendum.item(MAPS)["runs"] = {FIRST: chain_path(FIRST).removeprefix(MAPS + "/")}
    addendum.save()
    summary = _run(addendum)
    assert summary["held"] == [] and summary["addendum"]["superseding"] == []


def test_a_pointer_to_another_pairs_run_holds(addendum: Addendum) -> None:
    addendum.item(MAPS)["runs"] = {FIRST: chain_path(PG19).removeprefix(MAPS + "/")}
    addendum.save()
    _held(addendum, "points at no listed result of the pair")


def test_a_results_item_needs_a_result_for_each_pair(addendum: Addendum) -> None:
    (addendum.root / f"{RESULTS}/round2/runs/race2-{slug(PG19)}/out/race2.json").unlink()
    addendum.pin()
    _held(addendum, "19.0/1.0.0: no result for the pair")


def test_only_runs_without_a_pass_flag_are_named_so(addendum: Addendum) -> None:
    assert _run(addendum)["addendum"]["no_pass_flag"] == [
        f"{MAPS}/runs/mint-{slug(version)}/out/mint.json" for version in pg.PAIRS]


# Job details.


def test_a_verdict_log_must_be_in_the_digest_list(addendum: Addendum) -> None:
    addendum.write(f"{JOB}/late.log", f"extra PASS {FIRST}\n")
    addendum.item(JOB)["verdicts"]["late.log"] = [f"extra PASS {FIRST}"]
    addendum.save()
    _held(addendum, "late.log is not in its digest list")


def test_a_verdict_line_may_name_the_postgresql_major(addendum: Addendum) -> None:
    item = addendum.item(JOB)
    addendum.write(f"{JOB}/job.log", "K11 PASS PG19 1 refused\n")
    item.update(pairs=[PG19], verdicts={"job.log": ["K11 PASS PG19 1 refused"]})
    addendum.pin()
    assert _run(addendum)["held"] == []


def test_a_pair_directory_must_hold_that_pairs_modules(addendum: Addendum) -> None:
    addendum.write(_evidence(addendum, "loaded.json"), json.dumps(addendum.loaded(PG19)))
    addendum.pin()
    _held(addendum, "differs from the recorded module digests")


def test_a_module_list_outside_a_pair_directory_matches_any_of_the_items_pairs(addendum: Addendum) -> None:
    addendum.write(f"{JOB}/evidence/host/loaded.json", json.dumps(addendum.loaded(PG19)))
    addendum.pin()
    assert _run(addendum)["held"] == []


@pytest.mark.parametrize("error", [AttributeError, EOFError, IndexError, KeyError, TypeError, ValueError, OSError,
                                   csv.Error, tarfile.TarError, lzma.LZMAError])
def test_unreadable_input_refuses_instead_of_raising(
    addendum: Addendum, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def broken(*args: object) -> None:
        raise error("boom")

    monkeypatch.setattr(contents, "_verify", broken)
    with pytest.raises(SystemExit, match="malformed or unreadable input: " + error.__name__):
        _run(addendum)


def test_an_item_declared_without_engine_binding_is_named_not_held(addendum: Addendum) -> None:
    for path in (addendum.root / JOB).rglob("engine.loaded"):
        path.unlink()
    addendum.item(JOB)["engine_bound"] = False
    addendum.pin()
    summary = _run(addendum)
    assert summary["held"] == [] and summary["addendum"]["no_engine_binding"] == [JOB]


def test_an_engine_the_files_do_record_is_checked_even_when_declared_unbound(addendum: Addendum) -> None:
    addendum.item(JOB)["engine_bound"] = False
    addendum.write(_evidence(addendum, "engine.loaded"), "a" * 64 + "  /proc/1/exe\n")
    addendum.pin()
    _held(addendum, "not the row's engine")
