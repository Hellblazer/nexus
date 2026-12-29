# SPDX-License-Identifier: AGPL-3.0-or-later
"""``engine_qualification.py evidence MANIFEST ROOT --addendum ADDENDUM_ROOT`` (RDR-272).

The addendum under test is built from excerpts of real addendum runs by ``_q4_addendum``.
"""
from __future__ import annotations

import json
import subprocess
import sys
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
    for label in ("17/0.8.7", "17/1.0.0", "19/1.0.0"):
        assert any(label in line and "plpgsql" in line and "no reviewed digest" in line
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
    assert json.loads(result.stdout)["addendum"]["maps_runs"]
    assert ("Release held: " in result.stderr and "plpgsql" in result.stderr) != reviewed


def test_the_checker_mode_refuses_other_arguments(addendum: Addendum) -> None:
    result = subprocess.run(
        [sys.executable, str(CHECKER), "evidence", str(addendum.tree.manifest), str(addendum.tree.root), "--other",
         str(addendum.root)], capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode != 0 and "Release held: usage" in result.stderr
    assert ENGINE not in result.stdout
