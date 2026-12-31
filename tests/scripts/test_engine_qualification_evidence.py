# SPDX-License-Identifier: AGPL-3.0-or-later
"""``engine_qualification.py evidence``: what the files behind a qualification record say (RDR-272).

The tree under test is built from excerpts of real harness output by ``_q4_tree``.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

import engine_qualification_evidence as contents
from tests.scripts._q4_tree import ARCH, ENGINE, Tree, matrix_summary

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "engine_qualification_evidence.py"


def _refused(tree: Tree, message: str) -> None:
    with pytest.raises(SystemExit, match=re.escape(message)):
        contents.verify(tree.manifest, tree.root)


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    return Tree(tmp_path)


# The harness's own verdicts: stage status, stage log, baseline and inventory logs.


@pytest.mark.parametrize(("pair", "stage"), [("17/0.8.7", "busy"), ("19/1.0.0", "unknown"), ("17/1.0.0", "exit")])
def test_a_stage_that_did_not_pass_is_refused(tree: Tree, pair: str, stage: str) -> None:
    tree.edit(tree.stage_log(pair, stage)[:-4] + ".status", "pass", "fail")
    _refused(tree, "did not pass")


def test_a_stage_log_without_its_pass_line_is_refused(tree: Tree) -> None:
    tree.drop_lines(tree.stage_log("17/0.8.7", "finish"), r"^extra PASS")
    _refused(tree, "lacks extra PASS 17.12/0.8.7")


def test_a_stage_log_with_a_traceback_is_refused(tree: Tree) -> None:
    tree.edit(tree.stage_log("19/1.0.0", "main"), "OUT=", "Traceback (most recent call last):\nOUT=")
    _refused(tree, "reports a failure")


@pytest.mark.parametrize("stage", ["finish", "cohort", "exit"])
def test_a_stage_deleted_from_the_record_is_refused(tree: Tree, stage: str) -> None:
    log = tree.stage_log("19/1.0.0", stage)
    (tree.root / log).unlink()
    (tree.root / (log[:-4] + ".status")).unlink()
    tree.pin()
    _refused(tree, f"no {'exit or repeat' if stage == 'exit' else stage} stage")


@pytest.mark.parametrize(("log", "line"), [("baseline.log", r"^PASS 17\.12/0\.8\.7"),
                                           ("inventory.log", r"^inventory PASS 19")])
def test_a_baseline_or_inventory_run_that_did_not_pass_is_refused(tree: Tree, log: str, line: str) -> None:
    tree.drop_lines(f"{ARCH}/{log}", line)
    _refused(tree, "lacks")


def test_a_reference_outside_its_stage_run_is_refused(tree: Tree) -> None:
    source = tree.rel("17/0.8.7", "busy", "busy.log")
    stray = f"{ARCH}/evidence/run.stray1/17-0.8.7/busy.log"
    tree.write(stray, (tree.root / source).read_text())
    tree.pin()
    row = tree.doc[ARCH]["17/0.8.7"]["evidence"]
    digest = hashlib.sha256((tree.root / stray).read_bytes()).hexdigest()
    row["recovery"] = re.sub(rf"{re.escape(source)} sha256:\w+", f"{stray} sha256:{digest}", row["recovery"])
    tree.save()
    _refused(tree, "is not recovery evidence")


# Every engine-booting run is bound to the row, not one run a pair.


@pytest.mark.parametrize("stage", ["baseline", "pause", "unknown", "cohort"])
@pytest.mark.parametrize(("name", "old", "new"), [
    ("engine.loaded", ENGINE, "a" * 64),
    ("version.json", '"1.0.4"', '"1.0.3"'),
    ("loaded.json", '"vector": "sha256:', '"vector": "sha256:0'),
])
def test_a_run_of_other_bytes_is_refused(tree: Tree, stage: str, name: str, old: str, new: str) -> None:
    tree.edit(tree.rel("17/0.8.7", stage, name), old, new)
    _refused(tree, name)


def test_the_inventory_run_must_load_the_row_modules(tree: Tree) -> None:
    tree.edit(tree.rel("19/1.0.0", "inventory", "loaded.json"), '"vector": "sha256:', '"vector": "sha256:0')
    _refused(tree, "loaded.json")


# Mapped modules: deleted files, expected names elsewhere, any executable mapping, and filtered listings.


@pytest.mark.parametrize("name", ["modules.log", "align.log"])
def test_a_deleted_mapping_is_refused(tree: Tree, name: str) -> None:
    tree.edit(tree.rel("17/0.8.7", "inventory", name), "pg_background.so", "pg_background.so (deleted)")
    _refused(tree, "maps a deleted file")


@pytest.mark.parametrize("where", ["/usr/lib/postgresql/17/lib/vector.so",
                                   "/tmp/work/run.other1/17-0.8.7/bundle/lib/postgresql/vector.so"])
def test_an_expected_module_mapped_elsewhere_is_refused(tree: Tree, where: str) -> None:
    log = tree.rel("17/0.8.7", "inventory", "modules.log")
    text = (tree.root / log).read_text()
    mapped = re.search(r"/tmp/work/\S+/vector\.so", text)[0]
    tree.edit(log, mapped, where)
    _refused(tree, "outside the run's bundle")


@pytest.mark.parametrize("line", [
    "00400000-00500000 rwxp 00000000 00:3b 9   /tmp/inject.so\n",
    "00400000-00500000 r-xp 00000000 00:3b 9   /usr/lib/postgresql/17/lib/auto_explain.so\n",
    "00400000-00500000 --xp 00000000 00:3b 9   /opt/elsewhere/hook.so\n",
])
def test_an_unknown_executable_mapping_is_refused(tree: Tree, line: str) -> None:
    log = tree.rel("19/1.0.0", "inventory", "modules.log")
    (tree.root / log).write_text(line + (tree.root / log).read_text())
    tree.pin()
    _refused(tree, "unknown loaded module")


def test_filtered_mapping_logs_examine_nothing(tree: Tree) -> None:
    examined = contents.verify(tree.manifest, tree.root)["examined_nothing"]
    assert len(examined) == 6 and all("unknown loaded module" in line for line in examined), examined


def test_unfiltered_mapping_logs_are_examined(tree: Tree) -> None:
    tree.unfilter()
    assert contents.verify(tree.manifest, tree.root)["examined_nothing"] == []


@pytest.mark.parametrize("unfiltered", [False, True])
def test_the_checker_mode_fails_when_something_went_unexamined(tree: Tree, unfiltered: bool) -> None:
    if unfiltered:
        tree.unfilter()
    result = subprocess.run(
        [sys.executable, str(SCRIPT.with_name("engine_qualification.py")), "evidence", str(tree.manifest), str(tree.root)],
        capture_output=True, text=True, timeout=30, check=False)
    assert (result.returncode == 0) == unfiltered, result.stderr
    summary = json.loads(result.stdout)
    assert summary["references"] == 111 and summary["stages"] == 27
    assert ("Release held: 6 problem(s)" in result.stderr and "examined nothing" in result.stderr) != unfiltered


# Loaded digests are bound to something outside the record itself.


def _other_vector(tree: Tree, pair: str) -> None:
    """Change the vector digest consistently everywhere the record's own files say it."""
    row = tree.doc[ARCH][pair]
    old, new = row["loaded"]["vector"], "sha256:" + "5" * 64
    row["loaded"]["vector"] = new
    for path in tree.root.rglob("*"):
        if path.is_file() and path.suffix in (".json", ".log") and tree.pair_dir(pair) in path.parts:
            path.write_text(path.read_text().replace(old, new))
    tree.pin()


def test_loaded_modules_must_equal_the_signed_inventory(tree: Tree) -> None:
    _other_vector(tree, "17/0.8.7")
    _refused(tree, "differ from the inventory")


def test_an_inventory_must_be_the_signed_file(tree: Tree) -> None:
    tree.doc[ARCH]["17/0.8.7"]["inventory"]["commit"] = "f" * 40
    tree.save()
    _refused(tree, "not the signed inventory")


def test_without_an_inventory_the_release_archive_decides(tree: Tree) -> None:
    _other_vector(tree, "19/1.0.0")
    _refused(tree, "differ from the release archive")


def test_without_an_inventory_the_archive_must_be_there(tree: Tree) -> None:
    (tree.root / ARCH / "assets" / "nexus-pg-linux-arm64.txz").unlink()
    _refused(tree, "release archive")


# The module set follows the tag: every release after v1.0.4 also records plpgsql and dict_snowball
# (nexus-qouqu.1.12, nexus-qouqu.1.20).

LATER = "engine-service-v1.0.5"


class _Record:
    """The one signed inventory and release archive ``_check_claims`` reads."""

    def __init__(self, root: Path, inventory: dict | None) -> None:
        self.root, self.inventory = root, inventory

    def read(self, relative: str) -> str:
        return json.dumps(self.inventory)


def _claims(tmp_path: Path, version: str, names: tuple[str, ...], tag: str = LATER) -> None:
    """One row of ``tag`` recording ``names``; 19.0 without an inventory is decided by the archive."""
    blobs = {name: f"{name} bytes".encode() for name in (*names, "postgres", "plpgsql", "dict_snowball")}
    loaded = {name: "sha256:" + hashlib.sha256(blobs[name]).hexdigest() for name in ("postgres", *names)}
    archive = tmp_path / ARCH / "assets" / f"nexus-pg-{ARCH}.txz"
    archive.parent.mkdir(parents=True)
    with tarfile.open(archive, "w:xz") as tar:
        for name, blob in blobs.items():
            member = tarfile.TarInfo(
                "bundle/bin/postgres" if name == "postgres" else f"bundle/lib/postgresql/{name}.so")
            member.size = len(blob)
            tar.addfile(member, io.BytesIO(blob))
    engine = "sha256:" + ENGINE
    measured = version == "19.0/1.0.0"
    inventory = None if measured else {"pair": version, "postgres": loaded["postgres"],
                                       "modules": {name: loaded[name] for name in names}}
    manifest = {"tag": tag, "known_findings": [{"id": "K1", "finding": "19/1.0.0 pair is measured only"}],
                "assets": {"nexus-service-linux-arm64": engine,
                           archive.name: "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()}}
    recorded = {"result": "measured-only" if measured else "pass", "engine": engine, "inventory": inventory,
                "loaded": loaded}
    contents._check_claims("row", ARCH, version, recorded, manifest, _Record(tmp_path, inventory))


@pytest.mark.parametrize("version", ["17.12/0.8.7", "19.0/1.0.0"])
def test_a_later_tags_row_records_the_server_modules(tmp_path: Path, version: str) -> None:
    extra = ("amcheck",) if version.startswith("19") else ()
    _claims(tmp_path, version, ("vector", "pg_background", "pg_trgm", *extra, "plpgsql", "dict_snowball"))


@pytest.mark.parametrize("version", ["17.12/0.8.7", "19.0/1.0.0"])
@pytest.mark.parametrize(("recorded", "missing"), [
    ((), "dict_snowball, plpgsql"), (("plpgsql",), "dict_snowball"), (("dict_snowball",), "plpgsql"),
])
def test_a_later_tags_row_without_a_server_module_is_refused_by_name(
    tmp_path: Path, version: str, recorded: tuple[str, ...], missing: str
) -> None:
    extra = ("amcheck",) if version.startswith("19") else ()
    with pytest.raises(SystemExit, match=f"incomplete runtime probes: missing {missing}$"):
        _claims(tmp_path, version, ("vector", "pg_background", "pg_trgm", *extra, *recorded))


# The record's own shape: references, digests, pairs.


def _area(tree: Tree, pair: str, area: str, change) -> None:
    row = tree.doc[ARCH][pair]["evidence"]
    row[area] = " ; ".join(change(row[area].split(" ; ")))
    tree.save()


def test_the_record_passes(tree: Tree) -> None:
    summary = contents.verify(tree.manifest, tree.root)
    assert (summary["pairs"], summary["references"], summary["stages"], summary["runs"], summary["cells"]) == (
        3, 111, 27, 29, 5), summary
    assert summary["results"][f"{ARCH} 19/1.0.0"] == "measured-only" and summary["files"] > 250


def test_a_dropped_reference_is_refused(tree: Tree) -> None:
    _area(tree, "17/0.8.7", "recovery", lambda refs: [r for r in refs if "late.log" not in r])
    _refused(tree, "recovery evidence is missing late.log")


def test_a_dropped_area_is_refused(tree: Tree) -> None:
    del tree.doc[ARCH]["19/1.0.0"]["evidence"]["search"]
    tree.save()
    _refused(tree, "missing search evidence")


def test_a_reference_given_twice_is_refused(tree: Tree) -> None:
    _area(tree, "17/0.8.7", "modules", lambda refs: [*refs, refs[0]])
    _refused(tree, "referenced twice")


def test_a_reference_that_is_no_file_reference_is_refused(tree: Tree) -> None:
    _area(tree, "17/0.8.7", "modules", lambda refs: ["T2 nexus/some-record [65409]"])
    _refused(tree, "not a file reference")


@pytest.mark.parametrize("name", ["notes.log", "busy.log"])
def test_a_file_the_area_does_not_take_is_refused(tree: Tree, name: str) -> None:
    extra = tree.rel("17/0.8.7", "busy", name)
    tree.write(extra, (tree.root / extra).read_text() if (tree.root / extra).exists() else "PASS\n")
    tree.pin()
    digest = hashlib.sha256((tree.root / extra).read_bytes()).hexdigest()
    _area(tree, "17/0.8.7", "service", lambda refs: [*refs, f"file {extra} sha256:{digest}"])
    _refused(tree, "is not service evidence")


def test_another_pairs_file_is_refused(tree: Tree) -> None:
    other = tree.rel("19/1.0.0", "main", "late.log")
    digest = hashlib.sha256((tree.root / other).read_bytes()).hexdigest()
    _area(tree, "17/0.8.7", "recovery",
          lambda refs: [f"file {other} sha256:{digest}" if "late.log" in r else r for r in refs])
    _refused(tree, "is not recovery evidence")


def test_a_deleted_file_is_refused(tree: Tree) -> None:
    (tree.root / tree.rel("17/1.0.0", "supplement", "pool.log")).unlink()
    _refused(tree, "listed file is missing")


def test_an_unlisted_reference_is_refused(tree: Tree) -> None:
    tree.pin(skip=(tree.rel("19/1.0.0", "cohort", "grace.log"),))
    _refused(tree, "not in the evidence list")


def test_a_record_with_no_platform_is_refused(tree: Tree) -> None:
    del tree.doc[ARCH]
    tree.save()
    _refused(tree, "records no platform")


def test_a_missing_pair_is_refused(tree: Tree) -> None:
    del tree.doc[ARCH]["17/1.0.0"]
    tree.save()
    _refused(tree, "missing or unexpected database pair")


def test_a_file_changed_after_signing_is_refused(tree: Tree) -> None:
    tree.edit(tree.rel("17/0.8.7", "baseline", "worker.log"), "PASS", "PASS ", pin=False)
    _refused(tree, "digest mismatch")


def test_a_wrong_reference_digest_is_refused(tree: Tree) -> None:
    _area(tree, "17/0.8.7", "service", lambda refs: [refs[0][:-4] + "0f0f", *refs[1:]])
    _refused(tree, "digest mismatch")


@pytest.mark.parametrize(("key", "value", "message"), [
    ("sha256", "sha256:" + "0" * 64, "evidence list digest mismatch"),
    ("files", 1, "evidence list has"),
    ("path", "../outside", "leaves the evidence root"),
])
def test_a_wrong_evidence_list_pin_is_refused(tree: Tree, key: str, value: object, message: str) -> None:
    tree.doc["evidence_sha256"][key] = value
    tree.save()
    _refused(tree, message)


def test_a_record_without_an_evidence_list_is_refused(tree: Tree) -> None:
    del tree.doc["evidence_sha256"]
    tree.save()
    _refused(tree, "pins no evidence list")


@pytest.mark.parametrize("line", ["not a digest line\n", None])
def test_a_bad_or_repeated_evidence_list_line_is_refused(tree: Tree, line: str | None) -> None:
    listing = tree.root / "evidence.sha256"
    text = listing.read_text()
    listing.write_text(text + (line or text.splitlines(keepends=True)[0]))
    tree.doc["evidence_sha256"]["sha256"] = "sha256:" + hashlib.sha256(listing.read_bytes()).hexdigest()
    tree.save()
    _refused(tree, "bad or repeated evidence list line")


# What the files say.


@pytest.mark.parametrize(("pair", "stage", "name", "old", "new", "message"), [
    ("17/1.0.0", "main", "contracts.log", "scope PASS", "scope PASS\ntenant FAIL", "reports a failure"),
    ("19/1.0.0", "unknown", "unknown.log", "unknown resumed four rows", "resume FAILED", "reports a failure"),
    ("19/1.0.0", "pause", "pause.log", "late-commit|f|4|4|4|4", "late-commit|f|4|4|4|3", "late-commit rows differ"),
    ("17/0.8.7", "main", "http.log", '"recall": 1.0', '"recall": 0.5', "http run"),
    ("17/0.8.7", "main", "http.log", '"requests": 60', '"requests": 59', "http run"),
    ("17/0.8.7", "main", "http.log", '"timeout": 0', '"timeout": 1', "http run"),
    ("17/0.8.7", "main", "http.log", '"ms": [', '"ms": [1200.0, ', "over the predeclared budget"),
    ("17/0.8.7", "main", "http.log", '"engine_rss_MiB": ', '"engine_rss_MiB": 9', "over the predeclared budget"),
    ("17/0.8.7", "cohort", "cohort.log", '"times": [', '"times": [1.0, ', "cohort run is incomplete"),
    ("17/0.8.7", "main", "cases.log", "1.0 20", "0.9 20", "recall below 1"),
    ("17/0.8.7", "main", "initial.timings", " 1.0 ", " 0.9 ", "timing sample"),
    ("17/0.8.7", "main", "changed.timings", " 1.0 ", " 1.0 9999", "timing sample"),
    ("17/0.8.7", "main", "rebuilt.exact", "|", "|x", "differs from the baseline run"),
    ("17/0.8.7", "inventory", "nexus.csv", ",t,t,", ",f,t,", "invalid index"),
    ("17/0.8.7", "inventory", "nexus.csv", "nexus,", "postgres,", "another database"),
    ("17/0.8.7", "inventory", "nexus.csv", "_ops}", "_bpchar_ops}", "bpchar"),
    ("17/0.8.7", "inventory", "indexes.log", "hnsw|55|t", "hnsw|55|f", "invalid index"),
    ("17/0.8.7", "baseline", "recovery.log", "gin|23|t", "gin|23|f", "invalid index"),
    ("17/0.8.7", "inventory", "align.log", "'signed_audit_check2', r.x", "'other', r.x", "lacks"),
    ("17/0.8.7", "inventory", "modules.log", "vector|0.8.7", "vector|1.0.0", "lacks vector"),
    ("17/0.8.7", "inventory", "modules.log", "PostgreSQL 17.12", "PostgreSQL 17.5", "lacks version"),
    ("17/0.8.7", "inventory", "modules.log", '{"pg_background": "sha256:', '{"pg_background": "sha256:0', "differs from"),
    ("17/0.8.7", "inventory", "align.log", "  bundle/lib/postgresql/pg_background.so", "  other", "pg_background digest"),
    ("17/0.8.7", "main", "engine.loaded", "/exe", "/exe\nx", "engine.loaded"),
])
def test_a_file_saying_otherwise_is_refused(
    tree: Tree, pair: str, stage: str, name: str, old: str, new: str, message: str
) -> None:
    tree.edit(tree.rel(pair, stage, name), old, new)
    _refused(tree, message)


@pytest.mark.parametrize(("pair", "stage", "name", "line", "message"), [
    ("17/0.8.7", "main", "cases.log", r"^initial -1 ", "cases"),
    ("17/0.8.7", "main", "initial.timings", r"^12 99 ", "timing sample"),
    ("19/1.0.0", "inventory", "indexes.log", r"^migrated_text\|\|checked", "GIN"),
    ("19/1.0.0", "inventory", "indexes.log", r"Index Scan using migrated_vec", "lacks"),
    ("17/0.8.7", "inventory", "nexus.csv", r"^nexus,", "lists no index"),
    ("17/0.8.7", "inventory", "modules.log", r"/pg_trgm\.so$", "lacks a mapping for pg_trgm"),
    ("17/0.8.7", "inventory", "align.log", r"/pgaudit\.so$", "lacks the pgaudit"),
    ("19/1.0.0", "inventory", "modules.log", r"^gin_index_check passed", "gin_index_check"),
])
def test_a_file_missing_a_line_is_refused(
    tree: Tree, pair: str, stage: str, name: str, line: str, message: str
) -> None:
    tree.drop_lines(tree.rel(pair, stage, name), line)
    _refused(tree, message)


def test_an_upgrade_audit_line_must_be_the_signed_check(tree: Tree) -> None:
    tree.edit(f"{ARCH}/audit-move.log", "signedcheck", "other")
    _refused(tree, "lacks")


def test_every_pair_must_return_the_same_ordered_results(tree: Tree) -> None:
    log = tree.rel("19/1.0.0", "main", "http.log")
    ordered = json.loads((tree.root / log).read_text())["ordered"]
    tree.edit(log, ordered, "f" * 64)
    _refused(tree, "ordered results differ")


def test_a_short_ordered_digest_is_refused(tree: Tree) -> None:
    log = tree.rel("19/1.0.0", "main", "http.log")
    ordered = json.loads((tree.root / log).read_text())["ordered"]
    tree.edit(log, ordered, "f" * 10)
    _refused(tree, "http run")


def test_an_unknown_recorded_module_is_refused(tree: Tree) -> None:
    tree.doc[ARCH]["19/1.0.0"]["loaded"]["auto_explain"] = "sha256:" + "7" * 64
    tree.save()
    _refused(tree, "unknown loaded module auto_explain")


def test_a_missing_recorded_module_is_refused(tree: Tree) -> None:
    del tree.doc[ARCH]["19/1.0.0"]["loaded"]["amcheck"]
    tree.save()
    _refused(tree, "incomplete runtime probes")


# Results, engine, matrix, cells and budgets.


@pytest.mark.parametrize(("pair", "change", "message"), [
    ("19/1.0.0", {"result": "fail"}, "result is 'fail'"),
    ("19/1.0.0", {"result": "pass"}, "needs a signed inventory"),
    ("17/0.8.7", {"result": "measured-only"}, "measured-only is accepted for"),
    ("17/0.8.7", {"result": "measured-only", "inventory": None}, "measured-only is accepted for"),
    ("17/0.8.7", {"engine": "sha256:" + "3" * 64}, "different engine bytes"),
    ("17/0.8.7", {"matrix": {}}, "matrix summary differs"),
])
def test_a_row_claim_the_evidence_does_not_bear_out_is_refused(
    tree: Tree, pair: str, change: dict, message: str
) -> None:
    tree.doc[ARCH][pair].update(change)
    tree.save()
    _refused(tree, message)


def test_measured_only_needs_the_known_finding(tree: Tree) -> None:
    tree.doc["known_findings"] = [{"id": "K2", "finding": "something else"}]
    tree.save()
    _refused(tree, "K1")


def test_measured_only_with_an_inventory_is_refused(tree: Tree) -> None:
    tree.doc[ARCH]["19/1.0.0"]["inventory"] = tree.doc[ARCH]["17/0.8.7"]["inventory"]
    tree.save()
    _refused(tree, "measured-only is accepted for")


def _scope(cell: dict, arm: str = "default", name: str = "u_L1") -> dict:
    return cell[arm]["scopes"][name]


@pytest.mark.parametrize(("change", "message"), [
    (lambda c: c.update(completed=False), "did not complete"),
    (lambda c: c.update(failures=["recall"]), "did not complete"),
    (lambda c: c.update(pair="17.12/1.0.0"), "another pair"),
    (lambda c: c["boots"]["load"].update(live_sha256="sha256:" + "a" * 64), "different engine"),
    (lambda c: c.update(boots={"load": c["boots"]["load"], "after": {"engine_sha256": "sha256:" + "a" * 64}}),
     "Release held"),
    (lambda c: _scope(c).update(recall_mean=0.94), "budget"),
    (lambda c: _scope(c, "off").update(count_mismatches=1), "budget"),
    (lambda c: _scope(c, "churned").update(timeouts=1), "budget"),
    (lambda c: _scope(c)["ms"].update(p50=100), "budget"),
    (lambda c: _scope(c)["ms"].update(p99=1000), "budget"),
    (lambda c: _scope(c).update(hnsw_scan_total=0), "budget"),
    (lambda c: c["off"].update(engine_rss_MiB=2048), "budget"),
    (lambda c: c["off"].update(backend_peak_rss_MiB=512), "budget"),
    (lambda c: c.update(predeclared_sha256="sha256:" + "0" * 64), "predeclared"),
])
def test_a_cell_outside_its_predeclared_line_is_refused(tree: Tree, change, message: str) -> None:
    tree.edit_cell("17/0.8.7", change)
    _refused(tree, message)


@pytest.mark.parametrize(("change", "message"), [
    (lambda e: e.update(failures=["x"]), "did not complete"),
    (lambda e: e.update(completed=False), "did not complete"),
    (lambda e: e["summary"]["default"].update(max_p99_ms=1.0), "summary differs"),
    (lambda e: e["refs"][0].update(sha256="sha256:" + "0" * 64), "digest mismatch"),
    (lambda e: e["refs"].pop(0), "names no cell.json"),
])
def test_an_extra_matrix_entry_is_checked(tree: Tree, change, message: str) -> None:
    change(tree.doc["matrix_extra"]["cell_1024_17.12-0.8.7"])
    tree.save()
    _refused(tree, message)


def test_an_extra_cell_on_another_engine_is_refused(tree: Tree) -> None:
    path = "hnsw-matrix/results/cell-1024-17.12-0.8.7/cell.json"
    tree.edit(path, '"live_sha256": "sha256:6', '"live_sha256": "sha256:a')
    _refused(tree, "different engine")


# Tag, commit, release and approval.


@pytest.mark.parametrize(("relative", "old", "new", "message"), [
    ("release-1.0.4.json", '"tag": "engine-service-v1.0.4"', '"tag": "engine-service-v1.0.3"', "release record"),
    ("release-1.0.4.json", '"id": 497821581', '"id": 7', "release record"),
    ("release-1.0.4.json", '"nexus-service-linux-arm64": "sha256:6', '"nexus-service-linux-arm64": "sha256:a',
     "release record"),
    (f"{ARCH}/ci-checks.json", '"head_sha": "a5', '"head_sha": "b5', "release workflow"),
    (f"{ARCH}/ci-checks.json", '"head_branch": "engine-service-v1.0.4', '"head_branch": "develop', "release workflow"),
    (f"{ARCH}/ci-checks.json", '"conclusion": "success"', '"conclusion": "failure"', "release workflow"),
])
def test_a_record_for_another_tag_or_commit_is_refused(
    tree: Tree, relative: str, old: str, new: str, message: str
) -> None:
    tree.edit(relative, old, new)
    _refused(tree, message)


@pytest.mark.parametrize(("key", "value"), [("tag", "v1.0.4"), ("commit", "a578"), ("release_id", 7)])
def test_a_manifest_naming_another_release_is_refused(tree: Tree, key: str, value: object) -> None:
    tree.doc[key] = value
    tree.save()
    _refused(tree, key if key != "release_id" else "release record")


@pytest.mark.parametrize(("key", "value"), [("manifest_sha256", "0" * 64), ("tag", "engine-service-v1.0.3"),
                                            ("decision", "hold")])
def test_an_approval_of_something_else_is_refused(tree: Tree, key: str, value: str) -> None:
    approval = json.loads(tree.approval.read_text())
    approval[key] = value
    tree.approval.write_text(json.dumps(approval))
    _refused(tree, "approval does not cover")


def test_a_record_without_an_approval_says_so(tree: Tree) -> None:
    tree.approval.unlink()
    assert any("approval" in line for line in contents.verify(tree.manifest, tree.root)["not_checked"])


# Malformed input refuses; it does not crash.


@pytest.mark.parametrize("break_it", [
    lambda t: t.manifest.write_text("{not json"),
    lambda t: (t.doc.pop("assets"), t.save()),
    lambda t: (t.doc.update({ARCH: []}), t.save()),
    lambda t: (t.doc[ARCH]["17/0.8.7"].update(evidence="all good"), t.save()),
    lambda t: (t.doc.update(matrix_extra={"x": {}}), t.save()),
    lambda t: t.approval.write_text("[]"),
    lambda t: t.edit(t.rel("17/0.8.7", "main", "http.log"), "{", "["),
    lambda t: (t.root / ARCH / "assets" / "nexus-pg-linux-arm64.txz").write_bytes(b"not an archive"),
    lambda t: t.manifest.unlink(),
])
def test_malformed_input_is_refused_cleanly(tree: Tree, break_it) -> None:
    break_it(tree)
    _refused(tree, "Release held: ")


# The claims a matrix_extra entry makes about its run, and the forced arm.


@pytest.mark.parametrize(("key", "value", "message"), [
    ("predeclared_sha256", "sha256:" + "0" * 64, "predeclared_sha256 differs"),
    ("signed_modules", {"0.8.7": "sha256:" + "1" * 64, "1.0.0": "sha256:" + "2" * 64}, "not the row's vector"),
    ("mapped_vector_before", ["sha256:" + "1" * 64], "mapped another vector library"),
    ("mapped_vector_after", [], "mapped another vector library"),
])
def test_an_activation_claim_the_cell_and_rows_do_not_bear_out_is_refused(
    tree: Tree, key: str, value: object, message: str
) -> None:
    tree.doc["matrix_extra"]["activation_17.12-0.8.7-to-1.0.0"][key] = value
    tree.save()
    _refused(tree, message)


@pytest.mark.parametrize("change", [{"recall_mean": 0.9}, {"count_mismatches": 2}, {"hnsw_scan_total": 0}])
def test_a_forced_arm_outside_its_predeclared_line_is_refused(tree: Tree, change: dict) -> None:
    path = "hnsw-matrix/results/cell-1024-17.12-0.8.7/cell.json"
    cell = json.loads((tree.root / path).read_text())
    cell["forced"]["scopes"]["f1_L1"].update(change)
    tree.write(path, json.dumps(cell))
    tree.doc["matrix_extra"]["cell_1024_17.12-0.8.7"]["summary"] = matrix_summary(cell)
    tree.pin()
    _refused(tree, "outside its predeclared budget")


def test_a_superseded_run_is_not_judged_on_budgets(tree: Tree) -> None:
    entry = tree.doc["matrix_extra"]["cell_1024_17.12-0.8.7"]
    path = entry["refs"][0]["path"]
    cell = json.loads((tree.root / path).read_text())
    cell["default"]["scopes"]["u_L1"]["recall_mean"] = 0.5
    tree.write(path, json.dumps(cell))
    entry.pop("summary")
    entry["superseded_by"] = "activation_17.12-0.8.7-to-1.0.0"
    tree.pin()
    assert contents.verify(tree.manifest, tree.root)["cells"] == 5


@pytest.mark.parametrize("line", [
    "00400000-00500000 r-xp 00000000 00:3b 9   /tmp/work/{run}/19-1.0.0/bundle/lib/libpq.so.5\n",
    "00400000-00500000 r-xp 00000000 00:3b 9   /usr/lib/postgresql/17/bin/postgres\n",
])
def test_an_unrecorded_bundle_library_or_host_server_is_refused(tree: Tree, line: str) -> None:
    log = tree.rel("19/1.0.0", "inventory", "modules.log")
    text = (tree.root / log).read_text()
    tree.write(log, line.format(run=tree.run_name("", "inventory")) + text)
    tree.pin()
    _refused(tree, "19/1.0.0")


def test_the_signed_inventory_must_name_its_pair(tree: Tree) -> None:
    path = f"{ARCH}/assets/nexus-pg-linux-arm64-pg17.12-vector0.8.7-pgbg2.0.5.txz.manifest.json"
    tree.edit(path, '"pair": "17.12/0.8.7"', '"pair": "17.12/1.0.0"', pin=False)
    tree.doc[ARCH]["17/0.8.7"]["inventory"]["pair"] = "17.12/1.0.0"
    tree.pin()
    _refused(tree, "another pair")


def test_the_known_finding_must_name_the_measured_pair(tree: Tree) -> None:
    tree.doc["known_findings"][0]["finding"] = "The 17/0.8.7 pair is measured only."
    tree.save()
    _refused(tree, "K1")


# Every pass line of the harness is needed: each row removes real lines from one file.

PASS_LINES = [
    ("baseline", "database.log", r"^nexus\|"), ("baseline", "database.log", r"^on$"),
    ("baseline", "recovery.log", r"^\d+\|[0-9a-f]{32}$"), ("baseline", "recovery.log", r"Bitmap Index Scan"),
    ("baseline", "recovery.log", r"Index Scan using migrated_vec"), ("baseline", "recovery.log", r"\|0\.8\.7$"),
    ("inventory", "indexes.log", r"^\d+\|[0-9a-f]{32}$"), ("inventory", "indexes.log", r"Bitmap Index Scan"),
    ("inventory", "indexes.log", r"^btree\|"), ("inventory", "backup.log", r"successfully verified"),
    ("inventory", "databases.txt", r"^nexus\|"), ("inventory", "databases.txt", r"^postgres\|"),
    ("inventory", "databases.txt", r"^template1\|"), ("inventory", "modules.log", r"^pg_background\|"),
    ("inventory", "modules.log", r"^pg_trgm\|"), ("inventory", "align.log", r"^\d+\|signed_audit_check1"),
    ("inventory", "align.log", r"^\d+\|signed_audit_check2"), ("inventory", "align.log", r"AUDIT:.*check1"),
    ("baseline", "worker.log", r"^fixed cookie replay PASS"), ("baseline", "worker.log", r"^fixed missing replay PASS"),
    ("baseline", "worker.log", r"^service automatic retry PASS"), ("exit", "exit.log", r"^exactly-once"),
    ("exit", "exit.log", r"^service CALLs before old worker"), ("main", "late.log", r"57014"),
    ("main", "late.log", r"^finalize PASS"), ("main", "late.log", r"^replay PASS"),
    ("pause", "pause.log", r"overlap returned success"), ("pause", "pause.log", r"57014"),
    ("pause", "pause.log", r"^replay PASS"), ("pause", "success.log", r"is paused"),
    ("supplement", "sibling.log", r"^fixed cookie replay PASS"),
    ("supplement", "sibling.log", r"^fixed missing replay PASS"), ("busy", "busy.log", r"PgSleep"),
    ("busy", "busy.log", r"^archive deferred PASS"), ("busy", "busy.log", r"^archive resumed PASS"),
    ("archive", "archive.log", r"^archive deferred PASS"), ("archive", "archive.log", r"^archive resumed PASS"),
    ("finish", "finish.log", r"^incomplete recovery stopped PASS"), ("finish", "finish.log", r"investigate before"),
    ("finish", "finish.log", r"^2\|t$"), ("unknown", "unknown.log", r"^100 worker PID matches"),
    ("unknown", "unknown.log", r"^unknown blocked before call"),
    ("unknown", "unknown.log", r"^unknown resumed four rows"), ("main", "contracts.log", r"^tenant PASS"),
    ("main", "contracts.log", r"^registry PASS"), ("main", "contracts.log", r"^trigger PASS"),
    ("main", "contracts.log", r"^scope PASS"), ("main", "contracts.log", r"dangling insert 23503"),
    ("supplement", "pool.log", r"^first read PASS"), ("supplement", "pool.log", r"^first write PASS"),
    ("supplement", "pool.log", r"^first health PASS"), ("supplement", "pool.log", r"^first version PASS"),
    ("supplement", "pool.log", r"^one visible write PASS"), ("supplement", "supplement.log", r"^reconnect-PASS"),
    ("supplement", "supplement.log", r"^inherited sparse "), ("supplement", "supplement.log", r"^off empty "),
    ("cohort", "dangling.log", r"rollback and successful control PASS"),
    ("cohort", "grace.log", r"^grace and quarantine PASS"), ("cohort", "grace.log", r"^binary copy and locale PASS"),
    ("main", "cases.log", r"^exact PASS"),
    *(("main", f"{stage}.explain", line) for stage in ("initial", "changed", "rebuilt")
      for line in (r"Index Scan using arm_probe", r"^Execution Time")),
    ("cell", "plans.txt", r"^Execution Time"),
]


@pytest.mark.parametrize(("stage", "name", "line"), PASS_LINES)
def test_each_pass_line_is_needed(tree: Tree, stage: str, name: str, line: str) -> None:
    tree.drop_lines(tree.rel("17/0.8.7", stage, name), line)
    _refused(tree, "17/0.8.7")


# A drill's pass line beside a result line that says otherwise (nexus-qouqu.1.24).
@pytest.mark.parametrize(("stage", "name", "old", "new"), [
    ("baseline", "worker.log", "automatic=done seen=1", "automatic=fail:boom seen=0"),
    ("exit", "exit.log", "first status 1|0|0", "first status 0|1|0"),
    ("exit", "exit.log", "after|4|4|t", "after|3|3|f"),
    ("supplement", "sibling.log", "boundaries 4 completed 4 rows", "boundaries 4 completed 3 rows"),
])
def test_a_pass_line_beside_another_result_is_refused(tree: Tree, stage: str, name: str, old: str, new: str) -> None:
    tree.edit(tree.rel("17/0.8.7", stage, name), old, new)

    _refused(tree, "beside its pass line")


def test_the_audit_move_log_needs_its_answer_and_compatibility_lines(tree: Tree) -> None:
    for line in (r"^42$", r"Clusters are compatible"):
        fresh = Tree(tree.root / "copy" / str(len(line)))
        fresh.drop_lines(f"{ARCH}/audit-move.log", line)
        _refused(fresh, "lacks its pass marker")


# The harness's runs.


def test_a_stage_log_without_one_run_directory_is_refused(tree: Tree) -> None:
    tree.edit(tree.stage_log("17/0.8.7", "busy"), "OUT=", "OUT=/tmp/work/run.second\nOUT=")
    _refused(tree, "no single run directory")


def test_a_failure_in_the_baseline_log_is_refused(tree: Tree) -> None:
    tree.edit(f"{ARCH}/baseline.log", "OUT=", "catalog check FAILED\nOUT=")
    _refused(tree, "baseline.log reports a failure")


def test_two_stages_in_one_run_directory_are_refused(tree: Tree) -> None:
    tree.edit(tree.stage_log("17/0.8.7", "busy"), tree.run_name("17/0.8.7", "busy"),
              tree.run_name("17/0.8.7", "pause"))
    _refused(tree, "share a run directory")


@pytest.mark.parametrize("name", ["bogus-17.12-0.8.7", "main-18.0-1.0.0"])
def test_a_stage_log_the_checker_does_not_know_is_refused(tree: Tree, name: str) -> None:
    tree.write(f"{ARCH}/evidence/{name}.status", "pass\n")
    tree.pin()
    _refused(tree, "no stage this checker knows")


def test_a_pair_cannot_have_both_exit_stages(tree: Tree) -> None:
    source = tree.stage_log("17/0.8.7", "exit")
    for suffix in (".log", ".status"):
        tree.write(source.replace("exit-", "repeat-")[:-4] + suffix, (tree.root / (source[:-4] + suffix)).read_text())
    tree.pin()
    _refused(tree, "ran twice")


# Loaded modules, the archive and the commit.


def test_a_row_without_probes_is_refused(tree: Tree) -> None:
    tree.doc[ARCH]["19/1.0.0"]["loaded"] = None
    tree.save()
    _refused(tree, "incomplete runtime probes")


def test_an_archive_that_is_not_the_release_asset_is_refused(tree: Tree) -> None:
    archive = tree.root / ARCH / "assets" / "nexus-pg-linux-arm64.txz"
    with tarfile.open(archive) as old:
        members = [(m, old.extractfile(m).read()) for m in old]
    with tarfile.open(archive, "w:xz") as new:
        for member, data in [*members, (tarfile.TarInfo("bundle/extra"), b"")]:
            member.size = len(data)
            new.addfile(member, io.BytesIO(data))
    _refused(tree, "missing or not the release's")


def test_a_short_commit_is_refused(tree: Tree) -> None:
    tree.doc["commit"] = "a57892b"
    tree.save()
    _refused(tree, "no full commit")


def test_an_unrecorded_module_in_a_runs_probe_is_refused(tree: Tree) -> None:
    tree.edit(tree.rel("19/1.0.0", "main", "loaded.json"), "{", '{"auto_explain": "sha256:' + "7" * 64 + '", ')
    _refused(tree, "unknown loaded module auto_explain")


def test_a_blank_area_is_missing(tree: Tree) -> None:
    tree.doc[ARCH]["17/0.8.7"]["evidence"]["database"] = "  "
    tree.save()
    _refused(tree, "missing database evidence")


def test_a_measured_pair_with_no_gin_index_is_refused(tree: Tree) -> None:
    for database in ("nexus", "postgres", "template1"):
        path = tree.root / tree.rel("19/1.0.0", "inventory", f"{database}.csv")
        kept = [row for row in path.read_text().splitlines(keepends=True) if ",gin," not in row]
        path.write_text("".join(kept))
    tree.drop_lines(tree.rel("19/1.0.0", "inventory", "indexes.log"), r"\|\|checked")
    _refused(tree, "GIN indexes checked")


@pytest.mark.parametrize("database", ["nexus", "postgres", "template1"])
def test_an_index_that_is_not_ready_is_refused(tree: Tree, database: str) -> None:
    tree.edit(tree.rel("17/0.8.7", "inventory", f"{database}.csv"), ",t,t,", ",t,f,")
    _refused(tree, "invalid index")


def test_an_index_definition_may_say_failed(tree: Tree) -> None:
    path = tree.rel("17/0.8.7", "inventory", "nexus.csv")
    tree.edit(path, "CREATE UNIQUE INDEX", "CREATE UNIQUE INDEX /* FAILED rows */")
    contents.verify(tree.manifest, tree.root)


# The measured results.


@pytest.mark.parametrize("change", [
    lambda r: r.update(ms=r["ms"][:2]),
    lambda r: r.update(ms=[150.0, r["ms"][1] + 200, r["ms"][2] + 200]),
])
def test_an_http_run_needs_three_latencies_inside_the_line(tree: Tree, change) -> None:
    log = tree.rel("17/0.8.7", "main", "http.log")
    result = json.loads((tree.root / log).read_text())
    change(result)
    tree.write(log, json.dumps(result) + "\n")
    tree.pin()
    _refused(tree, "over the predeclared budget")


@pytest.mark.parametrize("change", [lambda rows: [*rows, rows[0]], lambda rows: [*rows[:-1], rows[0]]])
def test_a_cohort_needs_ten_distinct_runs(tree: Tree, change) -> None:
    log = tree.rel("17/0.8.7", "cohort", "cohort.log")
    tree.write(log, "".join(change((tree.root / log).read_text().splitlines(keepends=True))))
    tree.pin()
    _refused(tree, "cohort run is incomplete")


def test_a_late_commit_row_that_differs_is_refused(tree: Tree) -> None:
    tree.edit(tree.rel("17/0.8.7", "main", "late.log"), "late-commit|t|3|3|3|3", "late-commit|t|3|3|3|2")
    _refused(tree, "late-commit rows differ")


def test_a_rebuilt_timing_sample_below_recall_is_refused(tree: Tree) -> None:
    tree.edit(tree.rel("17/0.8.7", "main", "rebuilt.timings"), " 1.0 ", " 0.5 ")
    _refused(tree, "timing sample")


ACTIVATION = "hnsw-matrix/results/cell-activate-17.12-0.8.7/cell.json"


def _activation_cell(tree: Tree, change) -> None:
    cell = json.loads((tree.root / ACTIVATION).read_text())
    change(cell)
    tree.write(ACTIVATION, json.dumps(cell))
    tree.doc["matrix_extra"]["activation_17.12-0.8.7-to-1.0.0"]["summary"] = matrix_summary(cell)
    tree.pin()


@pytest.mark.parametrize("arm", ["upgraded_default", "upgraded_off", "written_default", "written_off", "reindexed",
                                 "upgraded_forced", "written_forced"])
def test_every_activation_arm_is_judged(tree: Tree, arm: str) -> None:
    _activation_cell(tree, lambda cell: cell[arm]["scopes"]["u_L1"].update(recall_mean=0.5))
    _refused(tree, f"{arm}/u_L1 is outside its predeclared budget")


def test_a_filtered_scope_may_run_an_exact_plan(tree: Tree) -> None:
    tree.edit_cell("17/0.8.7", lambda cell: cell["default"]["scopes"]["f1_L1"].update(hnsw_scan_total=0))
    contents.verify(tree.manifest, tree.root)


@pytest.mark.parametrize(("change", "kept"), [
    (lambda c: c["boots"]["load"].update(engine_sha256="sha256:" + "a" * 64), "live"),
    (lambda c: c.update(boots={}), "none"),
])
def test_an_extra_cell_needs_boots_on_this_engine(tree: Tree, change, kept: str) -> None:
    entry = tree.doc["matrix_extra"]["cell_1024_17.12-0.8.7"]
    path = entry["refs"][0]["path"]
    cell = json.loads((tree.root / path).read_text())
    change(cell)
    tree.write(path, json.dumps(cell))
    entry.pop("summary")
    entry["superseded_by"] = "activation_17.12-0.8.7-to-1.0.0"
    tree.pin()
    _refused(tree, "different engine")


def test_a_failure_in_an_extra_cells_plans_is_refused(tree: Tree) -> None:
    tree.edit("hnsw-matrix/results/cell-1024-17.12-0.8.7/plans.txt", "Execution Time", "query FAILED\nExecution Time")
    _refused(tree, "reports a failure")


def test_system_libraries_and_the_vdso_are_not_unknown_modules(tree: Tree) -> None:
    tree.unfilter()
    log = tree.rel("19/1.0.0", "inventory", "modules.log")
    lines = "".join(f"00400000-00500000 r-xp 00000000 00:3b 9   {path}\n" for path in (
        "/lib/ld-linux-aarch64.so.1", "/lib64/libm.so.6", "/usr/lib64/libz.so.1", "[vdso]"))
    tree.write(log, lines + (tree.root / log).read_text())
    tree.pin()
    assert contents.verify(tree.manifest, tree.root)["examined_nothing"] == []


def test_a_truncated_release_archive_is_refused_cleanly(tree: Tree) -> None:
    archive = tree.root / ARCH / "assets" / "nexus-pg-linux-arm64.txz"
    data = archive.read_bytes()
    archive.write_bytes(data[: len(data) // 2])
    digest = "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()
    tree.doc["assets"][archive.name] = digest
    record = json.loads((tree.root / "release-1.0.4.json").read_text())
    record["assets"][archive.name] = digest
    tree.write("release-1.0.4.json", json.dumps(record))
    tree.pin()
    _refused(tree, "Release held: malformed or unreadable input")


def test_the_measured_only_finding_is_k1(tree: Tree) -> None:
    tree.doc["known_findings"][0]["id"] = "K9"
    tree.save()
    _refused(tree, "needs known finding K1")
