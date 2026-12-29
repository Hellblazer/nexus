# SPDX-License-Identifier: AGPL-3.0-or-later
"""``engine_qualification.py evidence MANIFEST ROOT --addendum ADDENDUM_ROOT`` (RDR-272).

The addendum under test is built from excerpts of real addendum runs by ``_q4_addendum``.
"""
from __future__ import annotations

import csv
import json
import lzma
import runpy
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

import engine_qualification_addendum as supplement
import engine_qualification_evidence as contents
import pg_candidate_manifest as pg
from tests.scripts._q4_addendum import JOB, MAPS, RESULTS, Addendum, accepted_rule, chain_path, slug
from tests.scripts._q4_tree import ARCH, ENGINE, TAG, Tree, fixture, plpgsql_bytes, sha

REPO = Path(__file__).resolve().parents[2]
CHECKER = REPO / "scripts" / "engine_qualification.py"
FIRST = "17.12/0.8.7"
PG19 = "19.0/1.0.0"


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    return Tree(tmp_path / "published")


@pytest.fixture(autouse=True)
def rule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(supplement, "ACCEPTED_ARCHIVE_MEMBERS", accepted_rule(), raising=False)


def _no_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(supplement, "ACCEPTED_ARCHIVE_MEMBERS", {}, raising=False)


def _cli(add: Addendum, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> tuple[object, dict]:
    """``engine_qualification.py evidence ... --addendum`` in this process, so the test's rule applies."""
    monkeypatch.setattr(sys, "argv", [str(CHECKER), "evidence", str(add.tree.manifest), str(add.tree.root),
                                      "--addendum", str(add.root)])
    code: object = 0
    try:
        runpy.run_path(str(CHECKER), run_name="__main__")
    except SystemExit as error:
        code = error.code
    return code, json.loads(capsys.readouterr().out)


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
    assert report["modules_never_mapped"][f"{ARCH} 19/1.0.0"] == ["amcheck", "pg_trgm"]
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
    (lambda i: i.update(runs={}), "unknown key runs"),
    (lambda i: i.update(note="x"), "unknown key note"),
])
def test_an_item_that_does_not_describe_itself_holds(addendum: Addendum, change, message: str) -> None:
    change(addendum.item(RESULTS))
    addendum.save()
    _held(addendum, message)


def test_an_addendum_for_another_record_is_refused(addendum: Addendum) -> None:
    addendum.save()
    data = json.loads(addendum.file.read_text())
    data["manifest_sha256"] = "0" * 64
    addendum.file.write_text(json.dumps(data))
    with pytest.raises(SystemExit, match="another record"):
        _run(addendum)


def test_a_missing_addendum_manifest_is_refused(addendum: Addendum) -> None:
    addendum.file.unlink()
    with pytest.raises(SystemExit, match="Release held: "):
        _run(addendum)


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
    verdicts = addendum.item(JOB)["verdicts"]
    del verdicts[_job_log(PG19).removeprefix(JOB + "/")]
    addendum.write(f"{JOB}/job.log", "K11 PASS PG19 1 refused\n")
    verdicts["job.log"] = ["K11 PASS PG19 1 refused"]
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
    for name in ("engine.loaded", "version.json"):  # a harness that recorded neither
        for path in (addendum.root / JOB).rglob(name):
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


# Controls, supersession and what may be left out.


def test_a_run_pointer_cannot_hide_a_newer_red_run(addendum: Addendum) -> None:
    chain = json.loads(addendum.chain("chain3.json", FIRST))
    chain.update(passed=False, started="2026-12-29T23:00:00Z")
    addendum.write(f"{MAPS}/runs/chain3-{slug(FIRST)}/out/chain3.json", json.dumps(chain))
    addendum.item(MAPS)["runs"] = {FIRST: chain_path(FIRST).removeprefix(MAPS + "/")}
    addendum.pin()
    _held(addendum, "unknown key runs", "did not pass")


def test_a_control_must_have_run_other_engine_bytes(addendum: Addendum) -> None:
    run = f"{RESULTS}/round2/runs/race2-{slug(FIRST)}/out/race2.json"
    addendum.item(RESULTS)["controls"] = [run.removeprefix(RESULTS + "/")]
    addendum.change(run, lambda d: d.update(passed=False, failures=["lost a row"]))
    _held(addendum, "declared control ran the record's engine", "lost a row")


def test_a_control_without_an_engine_is_no_control(addendum: Addendum) -> None:
    addendum.change(f"{MAPS}/runs/mint-red/out/mint.json", lambda d: d.pop("live_sha256"))
    _held(addendum, "declared control ran the record's engine")


def test_every_run_declared_a_control_exits_non_zero(
    addendum: Addendum, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli(addendum, monkeypatch, capsys)[0] == 0
    addendum.item(RESULTS)["controls"] = [f"round2/runs/race2-{slug(v)}/out/race2.json" for v in pg.PAIRS]
    addendum.save()
    code, summary = _cli(addendum, monkeypatch, capsys)
    assert code != 0 and any("declared control" in line for line in summary["held"])


@pytest.mark.parametrize("directory", [MAPS, RESULTS, JOB])
def test_an_omitted_item_exits_non_zero(
    addendum: Addendum, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], directory: str
) -> None:
    addendum.doc["items"] = [item for item in addendum.doc["items"] if item["dir"] != directory]
    addendum.save()
    code, summary = _cli(addendum, monkeypatch, capsys)
    assert code != 0 and any("neither an item nor excluded" in line and directory.split("/")[0] in line
                             for line in summary["held"]), summary["held"]


@pytest.mark.parametrize("directory", ["red-1.0.1", "nexus-qouqu.1.15/prospero-recovery-01",
                                       "nexus-qouqu.1.15/unfinished"])
def test_a_directory_that_is_no_item_holds_until_excluded_with_a_reason(addendum: Addendum, directory: str) -> None:
    addendum.write(f"{directory}/note.txt", "x")
    addendum.save()
    _held(addendum, f"{directory} is neither an item nor excluded")
    addendum.doc["excluded"] = {directory: "an old binary"}
    addendum.save()
    summary = _run(addendum)
    assert summary["held"] == [] and summary["addendum"]["excluded"] == {directory: "an old binary"}


@pytest.mark.parametrize(("excluded", "message"), [
    ({"red-1.0.1": " "}, "gives no reason"),
    ({"nexus-qouqu.1.15": "all of it"}, "holds or lies within an item"),
    ({JOB: "slow"}, "holds or lies within an item"),
    ({f"{MAPS}/runs": "old"}, "holds or lies within an item"),
    ({".": "everything"}, "holds or lies within an item"),
])
def test_an_exclusion_must_give_a_reason_and_name_no_item(
    addendum: Addendum, excluded: dict[str, str], message: str
) -> None:
    addendum.write("red-1.0.1/nexus-service-linux-arm64", "old")
    addendum.write("nexus-qouqu.1.15/unfinished/job.log", "x")
    addendum.doc["excluded"] = excluded
    addendum.save()
    _held(addendum, message)


def test_superseded_red_runs_are_listed(addendum: Addendum) -> None:
    older = f"{MAPS}/runs/chain0-{slug(FIRST)}/out/chain.json"
    chain = json.loads(addendum.chain("chain.json", FIRST))
    chain.update(passed=False, failures=["crashed"], started="2026-01-01T00:00:00Z")
    addendum.write(older, json.dumps(chain))
    addendum.pin()
    summary = _run(addendum)
    assert summary["held"] == [], summary["held"]
    assert summary["addendum"]["superseded_red"] == [f"{older} ({FIRST}): did not pass: crashed"]


def test_a_result_for_a_pair_the_item_does_not_name_holds(addendum: Addendum) -> None:
    addendum.item(RESULTS)["pairs"] = [PG19]
    addendum.save()
    _held(addendum, "a result for a pair the item does not name")


def test_the_report_names_every_judged_run_even_when_it_holds(
    addendum: Addendum, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_rule(monkeypatch)
    used = _run(addendum)["addendum"]["runs_used"]
    assert chain_path(FIRST) in used and f"{RESULTS}/round2/runs/race2-19.0-1.0.0/out/race2.json" in used
    assert f"{MAPS}/runs/mint-red/out/mint.json" not in used and len(used) == 9


# plpgsql: accepted by a rule in the checker, never by the addendum.


def test_without_the_rule_plpgsql_holds_and_names_the_archive_member(
    addendum: Addendum, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_rule(monkeypatch)
    summary = _run(addendum)
    for version in pg.PAIRS:
        assert any(f"({version})" in line and "unknown loaded module plpgsql" in line
                   and "equals the release archive member" in line for line in summary["held"]), summary["held"]
    assert len(summary["examined_nothing"]) == 6


def test_the_addendum_cannot_accept_a_module(addendum: Addendum, monkeypatch: pytest.MonkeyPatch) -> None:
    _no_rule(monkeypatch)
    addendum.doc["reviewed_modules"] = {v: {"plpgsql": "sha256:" + sha(plpgsql_bytes(v))} for v in pg.PAIRS}
    addendum.save()
    _held(addendum, "unknown key reviewed_modules", "unknown loaded module plpgsql")


def test_the_rule_is_for_its_own_tag(addendum: Addendum, monkeypatch: pytest.MonkeyPatch) -> None:
    other = {("engine-service-v1.0.3", major, name): digest for (_, major, name), digest in accepted_rule().items()}
    monkeypatch.setattr(supplement, "ACCEPTED_ARCHIVE_MEMBERS", other, raising=False)
    _held(addendum, "unknown loaded module plpgsql")


def test_the_named_digests_are_the_ones_the_runs_mapped() -> None:
    """The rule's own values, against a real excerpt: the 17 digest the second chain harness mapped."""
    chain = json.loads(fixture("addendum/chain3.json"))
    mapped = {lib["sha256"] for processes in chain["stages"].values() for process in processes
              for lib in process["libraries"] if lib["path"].endswith("/plpgsql.so")}
    real = runpy.run_path(str(REPO / "scripts" / "engine_qualification_addendum.py"))["ACCEPTED_ARCHIVE_MEMBERS"]
    assert mapped == {real[TAG, "17.12", "plpgsql"]}
    assert {key: value[:15] for key, value in real.items()} == {
        (TAG, "17.12", "plpgsql"): "sha256:21ebc6a1", (TAG, "19.0", "plpgsql"): "sha256:393e599d"}


def test_the_named_digest_must_be_the_archive_member(
    addendum: Addendum, monkeypatch: pytest.MonkeyPatch
) -> None:
    named = dict.fromkeys(accepted_rule(), "sha256:" + "9" * 64)
    monkeypatch.setattr(supplement, "ACCEPTED_ARCHIVE_MEMBERS", named, raising=False)
    _held(addendum, "the digest accepted by name for plpgsql is not the release archive member")


def test_the_rule_needs_the_archive(addendum: Addendum) -> None:
    (addendum.tree.root / ARCH / "assets" / "nexus-pg-linux-arm64-pg17.12-vector0.8.7-pgbg2.0.5.txz").unlink()
    _held(addendum, "release archive")


def test_an_accepted_module_is_reported(addendum: Addendum) -> None:
    accepted = _run(addendum)["addendum"]["accepted_by_rule"]
    assert len(accepted) == 3 and all(" plpgsql sha256:" in line for line in accepted)


# Maps runs and jobs must have looked.


@pytest.mark.parametrize("name", ["vector.so", "pg_background.so"])
def test_a_maps_run_must_map_the_modules_that_matter(addendum: Addendum, name: str) -> None:
    def unmap(data: dict) -> None:
        for stage in data["library_inventory"].values():
            for process in stage["processes"]:
                process["libraries"] = [lib for lib in process["libraries"] if not lib["path"].endswith("/" + name)]

    addendum.change(chain_path(FIRST), unmap)
    _held(addendum, f"the maps run never mapped {name.removesuffix('.so')}")


def test_baseline_lines_cover_no_pair(addendum: Addendum) -> None:
    lines = [f"PASS {version}" for version in pg.PAIRS]
    addendum.write(f"{JOB}/baseline.log", "\n".join(lines) + "\n")
    addendum.write(f"{JOB}/job.log", "\n".join(lines) + "\n")
    addendum.item(JOB)["verdicts"] = {"baseline.log": lines, "job.log": lines}
    addendum.pin()
    _held(addendum, f"names no verdict line for {FIRST}")


@pytest.mark.parametrize(("relative", "text", "message"), [
    ("evidence/host/server.log", "ok\nrecovery FAILED\n", "reports a failure"),
    ("evidence/host/probe.log", "Traceback (most recent call last):\n", "reports a failure"),
    ("evidence/host/exit-17.status", "fail\n", "does not read pass"),
])
def test_every_listed_log_and_status_is_read(addendum: Addendum, relative: str, text: str, message: str) -> None:
    addendum.write(f"{JOB}/{relative}", text)
    addendum.pin()
    _held(addendum, message)


# The record's own files.


def test_a_superseded_matrix_extra_entry_is_named_as_unjudged(addendum: Addendum) -> None:
    entry = addendum.tree.doc["matrix_extra"]["cell_1024_17.12-0.8.7"]
    entry.pop("summary", None)
    entry["superseded_by"] = "activation_17.12-0.8.7-to-1.0.0"
    addendum.tree.save()
    addendum.save()
    named = [line for line in _run(addendum)["not_checked"] if "superseded_by" in line]
    assert len(named) == 1 and "cell_1024_17.12-0.8.7" in named[0] and "budgets" in named[0]


def test_the_addendum_beside_the_manifest_is_the_one_read(addendum: Addendum) -> None:
    (addendum.root / "addendum.json").write_text("{}")
    assert _run(addendum)["held"] == []
    addendum.file.unlink()
    with pytest.raises(SystemExit, match="Release held: "):
        _run(addendum)


def test_the_committed_addendum_supplements_the_committed_manifest() -> None:
    record = REPO / "docs" / "engine-qualifications" / TAG
    committed = json.loads((record / "addendum.json").read_text())
    assert committed["manifest_sha256"] == sha((record / "manifest.json").read_bytes())
    assert set(committed) <= supplement.TOP_KEYS
    assert all(set(item) <= supplement.ITEM_KEYS for item in committed["items"])
    assert all(reason.strip() for reason in committed["excluded"].values())


def test_the_checker_mode_exits_zero_only_when_nothing_holds(
    addendum: Addendum, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, summary = _cli(addendum, monkeypatch, capsys)
    assert code == 0 and summary["addendum"]["maps_runs"]
    # A new process takes the checker's own rule, which does not name this tree's bytes.
    result = subprocess.run(
        [sys.executable, str(CHECKER), "evidence", str(addendum.tree.manifest), str(addendum.tree.root),
         "--addendum", str(addendum.root)], capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode != 0 and "Release held: " in result.stderr and "plpgsql" in result.stderr
    assert not json.loads(result.stdout)["addendum"]["maps_runs"]


# Job items: every run they hold, not only the ones their lines name.

RUN = f"{JOB}/evidence/run.extra/17-0.8.7"


@pytest.mark.parametrize("pairs", [[PG19], [FIRST]])
def test_narrowing_a_jobs_pairs_cannot_drop_its_runs(addendum: Addendum, pairs: list[str]) -> None:
    addendum.item(JOB)["pairs"] = pairs
    addendum.save()
    _held(addendum, "its runs name a pair the item does not: 17.12/1.0.0")


def test_a_pair_that_only_ran_the_baseline_is_declared_and_checked(addendum: Addendum) -> None:
    _baseline_only(addendum)
    summary = _run(addendum)
    assert summary["held"] == [] and summary["addendum"]["baseline_only"] == {JOB: [PG19]}
    addendum.write(f"{JOB}/baseline.log", "PASS\n")
    addendum.pin()
    _held(addendum, f"no baseline.log passed {PG19}")


def test_a_wholly_unbound_job_lists_the_runs_that_booted_an_engine(addendum: Addendum) -> None:
    for name in ("engine.loaded", "version.json"):
        for path in (addendum.root / JOB).rglob(name):
            path.unlink()
    addendum.write(f"{RUN}/engine-base.log", "started\n")
    addendum.item(JOB)["engine_bound"] = False
    addendum.pin()
    summary = _run(addendum)
    assert summary["held"] == []
    assert summary["addendum"]["unbound_runs"] == {JOB: ["evidence/run.extra/17-0.8.7"]}


@pytest.mark.parametrize("marker", ["engine.log", "engine-1.log", "engine-base.log", "version.json"])
def test_every_run_that_booted_an_engine_records_it(addendum: Addendum, marker: str) -> None:
    addendum.write(f"{RUN}/{marker}", '{"release_version": "1.0.4"}')
    addendum.pin()
    _held(addendum, "evidence/run.extra/17-0.8.7 booted an engine and records no engine.loaded")


def test_a_declared_unbound_item_still_names_a_run_without_its_engine(addendum: Addendum) -> None:
    addendum.item(JOB)["engine_bound"] = False
    addendum.write(f"{RUN}/engine.log", "started\n")
    addendum.pin()
    _held(addendum, "booted an engine and records no engine.loaded")


def _job_chain(addendum: Addendum, change) -> None:
    chain = json.loads(addendum.chain("chain.json", FIRST))
    change(chain)
    addendum.write(f"{JOB}/evidence/extra/out/chain.json", json.dumps(chain))
    addendum.pin()


@pytest.mark.parametrize(("change", "message"), [
    (lambda d: d.update(passed=False, failures=["lost"]), "did not pass: lost"),
    (lambda d: _libs(d, "preload")[0].append({"path": "/opt/x/hook.so", "deleted": False, "origin": "other"}),
     "/opt/x/hook.so"),
    (lambda d: d.update(engine_sha256="sha256:" + "a" * 64), "ran another engine"),
])
def test_a_chain_file_in_a_job_item_is_judged(addendum: Addendum, change, message: str) -> None:
    _job_chain(addendum, change)
    _held(addendum, message)


@pytest.mark.parametrize("field", ["completed", "passed", "failures"])
def test_a_job_result_with_a_verdict_field_is_judged(addendum: Addendum, field: str) -> None:
    red = {"completed": False, "passed": False, "failures": ["x"]}[field]
    addendum.write(f"{JOB}/evidence/extra/out/probe.json",
                   json.dumps({"pair": FIRST, "started": "2026-12-29T00:00:00Z", field: red}))
    addendum.pin()
    _held(addendum, "did not pass")


def test_a_job_measurement_without_a_verdict_field_is_named_not_judged(addendum: Addendum) -> None:
    path = f"{JOB}/evidence/extra/out/cell.json"
    addendum.write(path, json.dumps({"pair": FIRST, "started": "2026-12-29T00:00:00Z", "recall": 1.0}))
    addendum.pin()
    summary = _run(addendum)
    assert summary["held"] == [] and summary["addendum"]["no_verdict_field"] == [path]


@pytest.mark.parametrize("text", ["", "{}", "[]", '{"pair": "17.12/0.8.7"}', '{"started": "2026-12-29T00:00:00Z"}'])
@pytest.mark.parametrize("path", [f"{JOB}/evidence/extra/out/probe.json",
                                  f"{RESULTS}/round2/runs/x-17.12-0.8.7/out/race2.json",
                                  f"{RESULTS}/round2/runs/chain.json"])
def test_a_listed_result_file_must_say_which_run_it_is(addendum: Addendum, path: str, text: str) -> None:
    addendum.write(path, text)
    addendum.pin()
    _held(addendum, "is empty or lacks pair and started")


def test_error_lines_are_counted_and_do_not_hold(addendum: Addendum) -> None:
    addendum.write(f"{JOB}/evidence/extra/pg.log", "ERROR:  cookie mismatch\nLOG: ok\n2026 ERROR [main] x\n")
    addendum.pin()
    summary = _run(addendum)
    assert summary["held"] == [] and summary["addendum"]["error_lines"] == {JOB: 2}


# System directories are not a way in.


@pytest.mark.parametrize(("name", "deleted", "message"), [
    ("libz.so.1", True, "libz.so.1 is mapped deleted"),
    ("plpgsql.so", False, "plpgsql.so is mapped outside the run's bundle"),
    ("pgaudit.so", False, "pgaudit.so is mapped outside the run's bundle"),
    ("vector.so", True, "vector.so is mapped deleted"),
])
def test_a_system_directory_does_not_excuse_a_mapping(
    addendum: Addendum, name: str, deleted: bool, message: str
) -> None:
    addendum.change(chain_path(FIRST), lambda d: _libs(d, "preload")[0].append(
        {"path": "/usr/lib/aarch64-linux-gnu/" + name, "deleted": deleted, "origin": "system", "sha256": "x"}))
    _held(addendum, message)


def _baseline_only(addendum: Addendum) -> None:
    item = addendum.item(JOB)
    item.update(pairs=list(pg.PAIRS[:2]), baseline_only=[PG19])
    del item["verdicts"][_job_log(PG19).removeprefix(JOB + "/")]
    addendum.write(f"{JOB}/{_job_log(PG19).removeprefix(JOB + '/')}", f"started {PG19}\n")
    addendum.write(f"{JOB}/baseline.log", f"PASS {PG19}\n")
    addendum.pin()


def test_a_pair_another_log_passed_is_not_baseline_only(addendum: Addendum) -> None:
    _baseline_only(addendum)
    addendum.write(f"{JOB}/evidence/extra/worker.log", f"extra PASS {PG19}\n")
    addendum.pin()
    _held(addendum, f"{PG19} is not baseline_only: a log other than baseline.log passed it")


def test_a_failed_result_for_a_baseline_only_pair_is_judged(addendum: Addendum) -> None:
    _baseline_only(addendum)
    addendum.write(f"{JOB}/evidence/extra/out/probe.json",
                   json.dumps({"pair": PG19, "started": "2026-12-29T00:00:00Z", "passed": False, "failures": ["x"]}))
    addendum.pin()
    _held(addendum, f"({PG19}): did not pass: x")


def test_only_a_job_may_declare_a_pair_baseline_only(addendum: Addendum) -> None:
    addendum.item(RESULTS).update(pairs=list(pg.PAIRS[:2]), baseline_only=[PG19])
    addendum.save()
    _held(addendum, "baseline_only is for job items")


def test_a_results_item_judges_a_result_that_carries_no_verdict(addendum: Addendum) -> None:
    path = f"{RESULTS}/round2/runs/x-17.12-0.8.7/out/probe.json"
    addendum.write(path, json.dumps({"pair": FIRST, "started": "2026-12-29T00:00:00Z", "recall": 1.0}))
    addendum.pin()
    _held(addendum, f"{path} ({FIRST}): did not pass")


def test_a_failure_line_in_a_log_no_verdict_names_holds(addendum: Addendum) -> None:
    addendum.write(f"{JOB}/evidence/extra/worker.log", "step 4 FAIL lost a row\n")
    addendum.pin()
    _held(addendum, "evidence/extra/worker.log reports a failure")


@pytest.mark.parametrize("alone", [["18.0/1.0.0"], [FIRST]])
def test_baseline_only_names_an_unjudged_pair_of_the_record(addendum: Addendum, alone: list[str]) -> None:
    addendum.item(JOB)["baseline_only"] = alone
    addendum.write(f"{JOB}/baseline.log", f"PASS {alone[0]}\n")
    addendum.pin()
    _held(addendum, "baseline_only names a judged pair or none of the record's")


def test_only_a_job_that_declares_one_reports_a_baseline_only_pair(addendum: Addendum) -> None:
    assert _run(addendum)["addendum"]["baseline_only"] == {}


def test_a_result_that_is_not_json_holds(addendum: Addendum) -> None:
    addendum.write(f"{RESULTS}/round2/runs/x-17.12-0.8.7/out/probe.json", "{")
    addendum.pin()
    _held(addendum, f"{RESULTS}: malformed or unreadable")


def test_only_a_maps_item_supplements_a_row(addendum: Addendum) -> None:
    for item, directory in ((RESULTS, f"{RESULTS}/round2/runs/z"), (JOB, f"{JOB}/evidence/z")):
        addendum.write(f"{directory}/out/chain.json", addendum.chain("chain3.json", FIRST))
    addendum.pin()
    summary = _run(addendum)
    assert summary["held"] == []
    assert all(path.startswith(f"{MAPS}/") for path in summary["addendum"]["maps_runs"].values())


def test_the_hold_says_when_a_mapping_differs_from_the_archive_member(
    addendum: Addendum, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_rule(monkeypatch)

    def change(data: dict) -> None:
        for stage in data.get("library_inventory") or data["stages"]:
            for process in _libs(data, stage):
                for library in process:
                    if library["path"].endswith("/plpgsql.so"):
                        library["sha256"] = "sha256:" + "a" * 64

    addendum.change(chain_path(FIRST), change)
    _held(addendum, "which differs from the release archive member")


def test_a_failure_line_in_a_verdict_file_of_another_name_holds(addendum: Addendum) -> None:
    addendum.write(f"{JOB}/verdict.out", f"PASS {FIRST}\nstep 4 FAIL lost a row\n")
    addendum.item(JOB)["verdicts"]["verdict.out"] = [f"PASS {FIRST}"]
    addendum.pin()
    _held(addendum, "verdict.out reports a failure")


def test_only_a_maps_item_must_have_mapped_vector(addendum: Addendum) -> None:
    def change(data: dict) -> None:
        for stage in data.get("library_inventory") or data["stages"]:
            for libraries in _libs(data, stage):
                libraries[:] = [lib for lib in libraries if not lib["path"].endswith("/vector.so")]

    _job_chain(addendum, change)
    assert _run(addendum)["held"] == []


# A superseded chain run is not held, and what its mappings show is still listed.

OLD_CHAIN = f"{MAPS}/runs/chain1-17.12-0.8.7/out/chain.json"


def _old_chain(addendum: Addendum, change) -> dict:
    chain = json.loads(addendum.chain("chain.json", FIRST))
    chain["started"] = "2000-01-01T00:00:00Z"
    change(chain)
    addendum.write(OLD_CHAIN, json.dumps(chain))
    addendum.pin()
    return _run(addendum)


@pytest.mark.parametrize(("change", "problem"), [
    (lambda d: _libs(d, "preload")[0].append({"path": "/opt/x/hook.so", "deleted": False, "origin": "other"}),
     "unknown loaded module outside the run's bundle: /opt/x/hook.so"),
    (lambda d: _libs(d, "preload")[0].append(
        {"path": "/usr/lib/x/libz.so.1", "deleted": True, "origin": "system"}), "libz.so.1 is mapped deleted"),
    (lambda d: d.pop("library_inventory"), "no unfiltered maps"),
    (lambda d: d.update(library_inventory={"preload": 5}), "mappings malformed or unreadable"),
])
def test_a_superseded_chain_runs_mappings_are_listed(addendum: Addendum, change, problem: str) -> None:
    summary = _old_chain(addendum, change)
    assert summary["held"] == []
    listed = [line for line in summary["addendum"]["superseded_red"] if line.startswith(OLD_CHAIN)]
    assert listed and problem in " ".join(listed), summary["addendum"]["superseded_red"]


def test_a_clean_superseded_chain_run_is_not_listed_and_examines_nothing(addendum: Addendum) -> None:
    before = _run(addendum)["addendum"]["modules_never_mapped"]

    def change(data: dict) -> None:
        libraries = _libs(data, "preload")[0]
        server = next(lib["path"] for lib in libraries if lib["path"].endswith("/bin/postgres"))
        libraries.append({"path": server.removesuffix("bin/postgres") + "lib/postgresql/pg_trgm.so",
                          "deleted": False, "origin": "bundle", "sha256": addendum.loaded(FIRST)["pg_trgm"]})

    summary = _old_chain(addendum, change)
    assert summary["addendum"]["superseded_red"] == []
    assert summary["addendum"]["modules_never_mapped"] == before


def test_pg_background_seen_only_in_fault_stages_was_not_mapped(addendum: Addendum) -> None:
    def change(data: dict) -> None:
        for stage in data["library_inventory"]:
            if stage not in supplement.FAULT_STAGES:
                for libraries in _libs(data, stage):
                    libraries[:] = [lib for lib in libraries if not lib["path"].endswith("/pg_background.so")]

    addendum.change(chain_path(FIRST), change)
    _held(addendum, "the maps run never mapped pg_background")


@pytest.mark.parametrize("name", ["evidence/extra/late.log", "evidence/extra/late.status"])
def test_an_unlisted_log_or_status_in_a_job_item_holds(addendum: Addendum, name: str) -> None:
    addendum.write(f"{JOB}/{name}", "fail\n")
    _held(addendum, f"{name} is in the item and no digest list names it")


def test_a_result_with_no_verdict_field_still_names_one_of_the_jobs_pairs(addendum: Addendum) -> None:
    addendum.write(f"{JOB}/evidence/extra/out/cell.json",
                   json.dumps({"pair": "18.0/1.0.0", "started": "2026-12-29T00:00:00Z"}))
    addendum.pin()
    _held(addendum, "a result for a pair the item does not name: 18.0/1.0.0")


# A job may bind its engine in the result file of the run that booted it.

CELL_RUN = f"{JOB}/cells/matrix-17.12-0.8.7/out"


def _boot(**over: object) -> dict:
    return {"engine_sha256": "sha256:" + ENGINE, "live_sha256": "sha256:" + ENGINE,
            "version": {"release_version": "1.0.4"}, **over}


def _cells(addendum: Addendum, boots: dict, logs: tuple[str, ...] = ("engine-base.log",)) -> None:
    """A job whose only record of its engine is the boots its cell files name."""
    for name in ("engine.loaded", "version.json"):
        for path in (addendum.root / JOB).rglob(name):
            path.unlink()
    for log in logs:
        addendum.write(f"{CELL_RUN}/{log}", "started\n")
    addendum.write(f"{CELL_RUN}/cell.json",
                   json.dumps({"pair": FIRST, "started": "2026-12-29T00:00:00Z", "boots": boots}))
    addendum.pin()


def test_a_cells_boots_bind_the_jobs_engine(addendum: Addendum) -> None:
    _cells(addendum, {"base": _boot(), "activated": _boot()}, ("engine-base.log", "engine-activated.log"))
    summary = _run(addendum)
    assert summary["held"] == [], summary["held"]
    assert summary["addendum"]["no_engine_binding"] == [] and summary["addendum"]["unbound_runs"] == {}


@pytest.mark.parametrize("over", [
    {"engine_sha256": "sha256:" + "a" * 64}, {"live_sha256": "sha256:" + "a" * 64},
    {"version": {"release_version": "1.0.3"}}, {"version": {}},
])
def test_a_boot_of_another_engine_holds(addendum: Addendum, over: dict) -> None:
    _cells(addendum, {"base": _boot(), "activated": _boot(**over)})
    _held(addendum, "boot activated is not the row's engine and release")


def test_an_engine_log_no_boot_names_is_an_unbound_run(addendum: Addendum) -> None:
    _cells(addendum, {"base": _boot()}, ("engine-base.log", "engine-activated.log"))
    _held(addendum, "cells/matrix-17.12-0.8.7/out booted an engine and records no engine.loaded")


def test_the_run_that_decides_is_never_listed_as_superseded(addendum: Addendum) -> None:
    deciding = chain_path(FIRST)
    addendum.change(deciding, lambda d: d.update(passed=False, failures=["lost"]))
    summary = _run(addendum)
    assert any(deciding in line for line in summary["held"])
    assert not any(line.startswith(deciding) for line in summary["addendum"]["superseded_red"])


@pytest.mark.parametrize("pair", [FIRST, "18.0/1.0.0"])
def test_only_a_chain_run_of_the_records_pairs_has_its_mappings_read_again(addendum: Addendum, pair: str) -> None:
    family = "race" if pair == FIRST else "chain"
    for number, started in ((1, "2000-01-01T00:00:00Z"), (9, "2001-01-01T00:00:00Z")):
        data = json.loads(addendum.chain("chain.json", FIRST))
        data.update(pair=pair, started=started)
        if family == "race":
            del data["library_inventory"]
            data["started"] = "1999-01-01T00:00:00Z"
        addendum.write(f"{RESULTS}/round2/runs/{family}{number}-old/out/{family}{number}.json", json.dumps(data))
    addendum.pin()
    assert _run(addendum)["addendum"]["superseded_red"] == []


@pytest.mark.parametrize("text", ["", "[1, 2]", '"text"'])
def test_a_jobs_json_that_is_no_result_does_not_hold(addendum: Addendum, text: str) -> None:
    addendum.write(f"{JOB}/evidence/extra/note.json", text)
    addendum.pin()
    assert _run(addendum)["held"] == []
