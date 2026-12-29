# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.12, RDR-272; scripts/engine_qualification.py
# class: U
"""Check what the files behind a qualification record say (RDR-272).

``engine_qualification.py evidence MANIFEST ROOT`` reads the manifest and the evidence under ROOT. It is run
by hand by whoever reviews a record: the promotion job has only the two committed JSON records, not the files.

It checks, and refuses on the first failure:

* the digest list the manifest pins, and every file on it;
* the tag and commit against the release record and the release workflow runs, and an ``approval.json``
  beside the manifest against the manifest's digest;
* every stage the harness ran (status, PASS line, no failure line), its baseline and inventory runs, and that
  each engine-booting run loaded the row's engine, release and modules;
* each per-area reference: the file its stage wrote, its digest and what it says;
* the loaded module digests against the signed inventory, or against the release archive where the pair has
  none; ``measured-only`` is accepted for 19/1.0.0 alone, with finding K1;
* the mapping listings: each expected module mapped from the run's own bundle, nothing deleted, no other
  module;
* the search matrix cells and their summaries against the predeclared budgets, and the vector libraries an
  activation run says it swapped against the rows.

It does not verify signatures, read addendum evidence, or recompute verdicts the harness did not print. What
it could not check is listed in the summary (``not_checked``); a check that had nothing to examine is listed
in ``examined_nothing``, and the command then exits non-zero.
"""
from __future__ import annotations

import csv
import hashlib
import json
import lzma
import re
import tarfile
from pathlib import Path

import pg_candidate_manifest as pg

import engine_qualification_files as files
from engine_qualification import PAIRS, _unique, engine_asset, require

# The harness's stages, one run directory each. 17/1.0.0 ran ``repeat`` where the other pairs ran ``exit``.
STAGES = ("main", "cohort", "finish", "busy", "archive", "exit", "unknown", "supplement", "pause")
REPEAT = "repeat"
# Every evidence area: (the run that wrote the file, its name). Taken from the harness's report.py.
AREAS: dict[str, tuple[tuple[str, str], ...]] = {
    "database": (("baseline", "database.log"), ("baseline", "recovery.log"), ("inventory", "backup.log"),
                 ("inventory", "databases.txt"), ("shared", "audit-move.log")),
    "modules": (("baseline", "loaded.json"), ("inventory", "modules.log"), ("inventory", "align.log")),
    "recovery": (("baseline", "worker.log"), ("exit", "exit.log"), ("main", "late.log"), ("pause", "pause.log"),
                 ("pause", "success.log"), ("supplement", "sibling.log"), ("busy", "busy.log"),
                 ("archive", "archive.log"), ("finish", "finish.log"), ("unknown", "unknown.log")),
    "service": (("main", "contracts.log"), ("supplement", "pool.log"), ("supplement", "supplement.log"),
                ("cohort", "dangling.log"), ("cohort", "grace.log"), ("main", "engine.loaded")),
    "indexes": (("inventory", "indexes.log"), ("inventory", "nexus.csv"), ("inventory", "postgres.csv"),
                ("inventory", "template1.csv")),
    "search": (("main", "cases.log"), ("main", "http.log"), ("cohort", "cohort.log"),
               ("supplement", "supplement.log"), ("main", "initial.explain"), ("main", "changed.explain"),
               ("main", "rebuilt.explain"), ("cell", "cell.json"), ("cell", "plans.txt")),
}
REF = re.compile(r"file (\S+) sha256:([0-9a-f]{64})")
NOT_CHECKED = (
    "inventory signatures: the signed manifest file is compared, its sigstore bundle is not verified",
    "plpgsql.so and pgaudit.so are allowed from the run's bundle with no recorded digest",
    "anonymous executable mappings, and those from the system library directories, are not inventoried",
    "cohort.log latency: no predeclared line",
    "latency of the forced search arms: reported by the harness, not judged",
    "matrix_extra index, statement and churn counts: the harness's failures list only",
    "database.log, databases.txt, plans.txt and the .explain files print no verdict; their content is checked",
    "which matrix_extra entries a record must carry",
    "addendum evidence outside the manifest is not read",
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inside(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    require(path.is_relative_to(root.resolve()), f"{relative} leaves the evidence root")
    return path


class Evidence:
    """The pinned digest list, with every file it names present and unchanged; reads go through it."""

    def __init__(self, manifest: dict, root: Path) -> None:
        self.root = root
        pinned = manifest.get("evidence_sha256")
        require(isinstance(pinned, dict), "the manifest pins no evidence list")
        listing = _inside(root, pinned["path"])
        require("sha256:" + _sha(listing) == pinned["sha256"], "evidence list digest mismatch")
        self.listed: dict[str, str] = {}
        for line in listing.read_text().splitlines():
            match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
            require(match is not None and match[2] not in self.listed,
                    f"bad or repeated evidence list line: {line[:120]}")
            self.listed[match[2]] = match[1]
        require(len(self.listed) == pinned["files"],
                f"evidence list has {len(self.listed)} files, the manifest says {pinned['files']}")
        for name, digest in self.listed.items():
            path = _inside(root, name)
            require(path.is_file(), f"listed file is missing: {name}")
            require(_sha(path) == digest, f"digest mismatch: {name}")

    def read(self, relative: str) -> str:
        require(relative in self.listed, f"{relative} is not in the evidence list")
        return _inside(self.root, relative).read_text(errors="replace")


def _out(where: str, log: str) -> str:
    found = re.findall(r"^OUT=/tmp/work/(run\.\w+)$", log, re.M)
    require(len(found) == 1, f"{where} names no single run directory")
    return found[0]


def _runs(evidence: Evidence, arch: str) -> tuple[dict[str, dict[str, tuple[str, str]]], int]:
    """Every run of a platform as pair -> run -> (directory, stage name), each with its passing verdict."""
    versions = {version.replace("/", "-"): version for version in pg.PAIRS}
    pattern = re.compile(rf"{arch}/evidence/([a-z]+)-(\d+\.\d+-\d+\.\d+\.\d+)\.(?:log|status)")
    found = sorted({(m[1], m[2]) for m in map(pattern.fullmatch, evidence.listed) if m})
    runs: dict[str, dict[str, tuple[str, str]]] = {version: {} for version in pg.PAIRS}
    for stage, pair in found:
        base = f"{arch}/evidence/{stage}-{pair}"
        require(stage in (*STAGES, REPEAT) and pair in versions, f"{base} is no stage this checker knows")
        require(evidence.read(base + ".status").strip() == "pass", f"{base} did not pass")
        log = evidence.read(base + ".log")
        files.clean(base + ".log", log)
        version = versions[pair]
        files.has_line(base + ".log", log, rf"^extra PASS {re.escape(version)}$", f"extra PASS {version}")
        key = "exit" if stage == REPEAT else stage
        require(key not in runs[version], f"{base}: the {key} stage ran twice")
        runs[version][key] = (_out(base + ".log", log), stage)
    for version, stages in runs.items():
        for stage in STAGES:
            require(stage in stages, f"{arch} {version} has no {'exit or repeat' if stage == 'exit' else stage} stage")
    for name, prefix in (("baseline", ""), ("inventory", "inventory ")):
        where = f"{arch}/{name}.log"
        log = evidence.read(where)
        files.clean(where, log)
        for version in pg.PAIRS:
            files.has_line(where, log, rf"^{prefix}PASS {re.escape(version)}$", f"{prefix}PASS {version}")
            runs[version][name] = (_out(where, log), name)
    directories = [run for stages in runs.values() for name, (run, _) in stages.items()
                   if name not in ("baseline", "inventory")]
    directories += [runs[pg.PAIRS[0]][name][0] for name in ("baseline", "inventory")]
    require(len(set(directories)) == len(directories), f"{arch}: two runs share a run directory")
    return runs, len(found)


def _archive_modules(path: Path, version: str) -> dict[str, str]:
    """Digests of the module files inside a released PostgreSQL archive."""
    wanted = {f"bundle/lib/postgresql/{name}.so": name for name in pg.modules_for(version)}
    wanted["bundle/bin/postgres"] = "postgres"
    found = {}
    with tarfile.open(path, "r:xz") as archive:
        for member in archive:
            if name := wanted.get(member.name.removeprefix("./")):
                found[name] = "sha256:" + hashlib.sha256(archive.extractfile(member).read()).hexdigest()
    return found


def _check_claims(label: str, arch: str, version: str, recorded: dict, manifest: dict, evidence: Evidence) -> None:
    """The row's own claims: result, engine, module names, and digests bound to an inventory or the archive."""
    result, inventory, loaded = recorded.get("result"), recorded.get("inventory"), recorded.get("loaded")
    if result == "pass":
        require(isinstance(inventory, dict), f"{label}: a pass needs a signed inventory")
    elif result == "measured-only":
        require(version == pg.DEFAULT_PAIR and inventory is None,
                f"{label}: measured-only is accepted for {pg.DEFAULT_PAIR} without an inventory only")
        require(any(k["id"] == "K1" and f"{version.split('.')[0]}/1.0.0 pair is measured only" in k["finding"]
                    for k in manifest["known_findings"]),
                f"{label}: measured-only needs known finding K1")
    else:
        require(False, f"{label} result is {result!r}")
    require(recorded.get("engine") == manifest["assets"][engine_asset(arch)], f"{label} used different engine bytes")
    require(isinstance(loaded, dict), f"{label} incomplete runtime probes")
    expected = {"postgres", *pg.modules_for(version)}
    files.refuse_unknown(label, set(loaded), expected)
    require(set(loaded) == expected, f"{label} incomplete runtime probes")
    full, vector = version.split("/")
    if inventory is not None:
        signed = f"{arch}/assets/nexus-pg-{arch}-pg{full}-vector{vector}-pgbg2.0.5.txz.manifest.json"
        require(json.loads(evidence.read(signed)) == inventory, f"{label}: not the signed inventory in {signed}")
        require(inventory["pair"] == version, f"{label}: the signed inventory is for another pair")
        require(loaded == {"postgres": inventory["postgres"], **inventory["modules"]},
                f"{label}: loaded modules differ from the inventory")
        return
    name = f"nexus-pg-{arch}.txz"
    archive = evidence.root / arch / "assets" / name
    require(archive.is_file() and "sha256:" + _sha(archive) == manifest["assets"][name],
            f"{label}: the release archive {name} is missing or not the release's")
    require(loaded == _archive_modules(archive, version), f"{label}: loaded modules differ from the release archive")


def _check_row(row: files.Row, arch: str, recorded: dict, runs: dict[str, tuple[str, str]],
               evidence: Evidence) -> tuple[int, str]:
    """Bind every run to the row and check every reference; returns (references, ordered http digest)."""
    def of_run(run: str, name: str) -> str:
        return f"{arch}/evidence/{runs[run][0]}/{row.directory}/{name}"

    def check(name: str, relative: str, run: str) -> str:
        text = evidence.read(relative)
        files.check_file(name, f"{row.label} {relative}", text, row, run)
        return text

    for run, (directory, _) in runs.items():
        check("loaded.json", of_run(run, "loaded.json"), directory)
        if run != "inventory":  # the inventory run starts no engine
            check("engine.loaded", of_run(run, "engine.loaded"), directory)
            check("version.json", of_run(run, "version.json"), directory)
    for stage in ("initial", "changed", "rebuilt"):
        check(f"{stage}.timings", of_run("main", f"{stage}.timings"), runs["main"][0])
        exact, baseline = of_run("main", f"{stage}.exact"), of_run("baseline", f"{stage}.exact")
        require(evidence.read(exact) == evidence.read(baseline), f"{row.label} {exact} differs from the baseline run")

    texts: dict[str, str] = {}
    count = 0
    for area, members in AREAS.items():
        ref = recorded["evidence"].get(area)
        require(isinstance(ref, str) and bool(ref.strip()), f"{row.label} missing {area} evidence")
        expected: dict[str, tuple[str, str]] = {}  # path -> (file name, run directory)
        for source, name in members:
            if source == "shared":
                expected[f"{arch}/{name}"] = (name, "")
            elif source == "cell":
                expected[f"hnsw-matrix/results/cell-{row.version}-{row.vector}/{name}"] = (name, "")
            else:
                stage = runs[source][1]
                leaf = f"{stage}.log" if name == "exit.log" else name
                expected[of_run(source, leaf)] = (name, runs[source][0])
        given: set[str] = set()
        for part in ref.split(" ; "):
            match = REF.fullmatch(part.strip())
            require(match is not None, f"{row.label} {area}: not a file reference with a digest: {part[:120]}")
            relative, digest = match[1], match[2]
            require(relative not in given, f"{row.label} {relative} is referenced twice")
            given.add(relative)
            require(relative in expected, f"{row.label} {relative} is not {area} evidence for this pair")
            name, run = expected[relative]
            texts[name] = check(name, relative, run)
            require(evidence.listed[relative] == digest, f"digest mismatch: {row.label} {relative}")
            count += 1
        missing = [name for path, (name, _) in expected.items() if path not in given]
        require(not missing, f"{row.label} {area} evidence is missing {', '.join(missing)}")
    cell = json.loads(texts["cell.json"])
    require(recorded["matrix"] == files.matrix_summary(cell), f"{row.label} matrix summary differs from its cell")
    if row.version.startswith("19."):
        gin = sum(index["method"] == "gin" for name, text in texts.items() if name.endswith(".csv")
                  for index in files.csv_indexes(text))
        checked = texts["indexes.log"].count("||checked")
        require(gin > 0 and checked == gin, f"{row.label}: {checked} of {gin} GIN indexes checked")
    return count, json.loads(texts["http.log"])["ordered"]


def _check_extra(manifest: dict, evidence: Evidence, predeclared: frozenset[str]) -> int:
    for label, entry in manifest.get("matrix_extra", {}).items():
        cells = []
        for ref in entry["refs"]:
            text = evidence.read(ref["path"])
            require("sha256:" + evidence.listed[ref["path"]] == ref["sha256"], f"digest mismatch: {ref['path']}")
            files.clean(ref["path"], text)
            if ref["path"].endswith("/cell.json"):
                cells.append(json.loads(text))
        require(len(cells) == 1, f"matrix_extra {label} names no cell.json, or several")
        require(entry["completed"] is True and entry["failures"] == [], f"matrix_extra {label} did not complete cleanly")
        judged = "superseded_by" not in entry  # a superseded first run keeps its record, not its budgets
        engine = manifest["assets"]["nexus-service-" + cells[0]["host"]["arch"]]
        files.check_cell(f"matrix_extra {label}", cells[0], engine, predeclared, judged=judged)
        require(not judged or entry["summary"] == files.matrix_summary(cells[0]),
                f"matrix_extra {label} summary differs from its cell")
        for key in ("predeclared_sha256", "harness_sha256"):
            require(key not in entry or entry[key] == cells[0][key], f"matrix_extra {label} {key} differs from its cell")
        if "signed_modules" in entry:  # an activation run: the vector libraries it swapped are the rows' own
            signed = entry["signed_modules"]
            rows = manifest[cells[0]["host"]["arch"]]
            require(all(rows[f"17/{v}"]["loaded"]["vector"] == digest for v, digest in signed.items()),
                    f"matrix_extra {label}: a signed module is not the row's vector")
            require(entry["mapped_vector_before"] == [signed[entry["pre_upgrade_vector"]]]
                    and entry["mapped_vector_after"] == [signed[entry["post_upgrade_vector"]]],
                    f"matrix_extra {label} mapped another vector library")
    return len(manifest.get("matrix_extra", {}))


def _verify(manifest_path: Path, root: Path) -> dict[str, object]:
    raw = manifest_path.read_bytes()
    manifest = json.loads(raw, object_pairs_hook=_unique)
    evidence = Evidence(manifest, root)
    tag, commit = manifest["tag"], manifest["commit"]
    match = re.fullmatch(r"engine-service-v(\d+\.\d+\.\d+)", tag)
    require(match is not None, f"tag {tag!r} is no engine release tag")
    release = match[1]
    require(re.fullmatch("[0-9a-f]{40}", commit) is not None, f"commit {commit!r} is no full commit")
    published = json.loads(evidence.read(f"release-{release}.json"))
    require(published["tag"] == tag and published["id"] == manifest["release_id"] == manifest["draft"]
            and published["assets"] == manifest["assets"], "the release record is for another tag, release or assets")
    predeclared = frozenset(digest for name, digest in evidence.listed.items()
                            if re.fullmatch(r"hnsw-matrix/harness[^/]*/predeclared[^/]*\.json", name))

    platforms = [arch for arch in pg.SUFFIX if arch in manifest]
    require(bool(platforms), "the manifest records no platform")
    references, stages, run_count, results, examined = 0, 0, 0, {}, []
    for arch in platforms:
        rows = manifest[arch]
        require(set(rows) == PAIRS, f"{arch} missing or unexpected database pair")
        workflow = json.loads(evidence.read(f"{arch}/ci-checks.json"))["runs"]
        require(all(r["head_sha"] == commit and r["conclusion"] == "success" for r in workflow)
                and any(r["head_branch"] == tag for r in workflow),
                f"{arch}: no passing release workflow run of the tag at this commit, or a run of another commit")
        runs, found = _runs(evidence, arch)
        stages += found
        run_count += found + 2
        ordered = set()
        for version in pg.PAIRS:
            full, vector = version.split("/")
            pair = f"{full.split('.')[0]}/{vector}"
            label, recorded = f"{arch} {pair}", rows[pair]
            _check_claims(label, arch, version, recorded, manifest, evidence)
            row = files.Row(label, full, vector, recorded["engine"], release, recorded["loaded"], predeclared)
            count, digest = _check_row(row, arch, recorded, runs[version], evidence)
            references += count
            ordered.add(digest)
            examined += row.examined_nothing
            results[label] = recorded["result"]
        require(len(ordered) == 1, f"{arch}: the pairs' ordered results differ")
    cells = len(results) + _check_extra(manifest, evidence, predeclared)

    not_checked = list(NOT_CHECKED)
    approval_path = manifest_path.with_name("approval.json")
    if approval_path.is_file():
        approval = json.loads(approval_path.read_bytes(), object_pairs_hook=_unique)
        require(approval["tag"] == tag and approval["decision"] == "release"
                and approval["manifest_sha256"] == hashlib.sha256(raw).hexdigest(),
                "the approval does not cover this manifest")
    else:
        not_checked.append("approval: no approval.json beside the manifest")
    return {"platforms": platforms, "pairs": len(results), "references": references, "files": len(evidence.listed),
            "stages": stages, "runs": run_count, "cells": cells, "results": results,
            "examined_nothing": examined, "not_checked": not_checked}


def verify(manifest_path: Path, root: Path) -> dict[str, object]:
    """Refuse (``SystemExit``) unless the files behind the manifest say what it records."""
    try:
        return _verify(manifest_path, root)
    except (AttributeError, EOFError, IndexError, KeyError, TypeError, ValueError, OSError, csv.Error,
            tarfile.TarError, lzma.LZMAError) as error:
        raise SystemExit(f"Release held: malformed or unreadable input: {type(error).__name__}: {error}") from None
