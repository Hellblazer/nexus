# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.12, RDR-272; scripts/engine_qualification.py
# class: U
"""Check what the files behind a qualification record say (RDR-272).

``engine_qualification.py evidence MANIFEST ROOT [--addendum ADDENDUM_ROOT]`` reads the manifest, the evidence
under ROOT and, when given, the runs made after publication, as ``addendum.json`` beside the manifest pins
them (``engine_qualification_addendum``). It is run by
hand by whoever reviews a record: the promotion job has only the two committed JSON records, not the files.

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
  activation run says it swapped against the rows; in a record of several platforms each platform's cells
  are under ``hnsw-matrix/results/<arch>/``.

The stage, per-area and mapping checks above are the linux layout. mac-arm64 and windows-x64 are read in their
harness's own layout (``engine_qualification_native``, ``_mac``, ``_windows``), which bears the same claims;
for those two it does not stop at the first refusal but lists every gap.

It does not verify signatures or recompute verdicts the harness did not print. What it could not check is
listed in the summary (``not_checked``). A check that had nothing to examine is listed in ``examined_nothing``
and what the addendum does not bear out in ``held``; the command exits non-zero while either has a line.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pg_candidate_manifest as pg

import engine_qualification_addendum as addendum
import engine_qualification_claims as claims
import engine_qualification_files as files
import engine_qualification_mac as mac
import engine_qualification_native as native
import engine_qualification_windows as windows
from engine_qualification import PAIRS, _unique, candidate, engine_asset, require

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
    "search": (("main", "cases.log"), ("http", "http.log"), ("cohort", "cohort.log"),
               ("supplement", "supplement.log"), ("main", "initial.explain"), ("main", "changed.explain"),
               ("main", "rebuilt.explain"), ("cell", "cell.json"), ("cell", "plans.txt")),
}
# The platforms whose harness lays its evidence out its own way; every other platform has the linux layout.
NATIVE = {"mac-arm64": mac.LAYOUT, "windows-x64": windows.LAYOUT}
REF = re.compile(r"file (\S+) sha256:([0-9a-f]{64})")
MATRIX = "hnsw-matrix/results"
EXTRA_NOT_CHECKED = "which matrix_extra entries a record must carry"
NOT_CHECKED = (
    "the trust root is the committed manifest.json and approval.json: no signature on either is verified",
    "inventory signatures: the signed manifest file is compared, its sigstore bundle is not verified",
    "published listings: plpgsql.so and pgaudit.so pass from the run's bundle with no digest where the row "
    "records none; an addendum's chain runs hold plpgsql.so to a digest and refuse pgaudit.so",
    "anonymous executable mappings, and those from the system library directories, are not inventoried",
    "cohort.log latency: no predeclared line",
    "latency of the forced search arms: reported by the harness, not judged",
    "matrix_extra index, statement and churn counts: the harness's failures list only",
    "database.log, databases.txt, plans.txt and the .explain files print no verdict; their content is checked",
    EXTRA_NOT_CHECKED,
    "addendum evidence is not read without --addendum",
)
# RDR-272 asks for these and no reader checks them, on any platform. A linux record before the full set keeps the
# summary it was published with.
RDR272_NOT_CHECKED = (
    "the RDR-272 forced startup races are not checked",
    "the cross-pair comparison of the generated schema is not checked",
    "the RDR-272 requalification assertion cells (T2 70775, 70783) are not checked",
)


class Evidence:
    """The pinned digest list, with every file it names present and unchanged; reads go through it."""

    def __init__(self, manifest: dict, root: Path) -> None:
        self.root = root
        pinned = manifest.get("evidence_sha256")
        require(isinstance(pinned, dict), "the manifest pins no evidence list")
        listing = files.inside(root, pinned["path"], "the evidence root")
        require("sha256:" + files.sha(listing) == pinned["sha256"], "evidence list digest mismatch")
        self.listed = files.digest_list(listing)
        require(len(self.listed) == pinned["files"],
                f"evidence list has {len(self.listed)} files, the manifest says {pinned['files']}")
        for name, digest in self.listed.items():
            files.verify_listed(root, name, digest)

    def read(self, relative: str) -> str:
        require(relative in self.listed, f"{relative} is not in the evidence list")
        return files.inside(self.root, relative, "the evidence root").read_text(errors="replace")


def _matrix(arch: str, platforms: list[str]) -> str:
    """Where a platform's cells are. A cell names one platform's engine, so a record of several platforms
    keeps each under its name; a record of one keeps the flat path."""
    return f"{MATRIX}/{arch}" if len(platforms) > 1 else MATRIX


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
    _serving_runs(evidence, arch, runs)
    return runs, len(found)


def _invocations(log: str, run: str) -> list[str]:
    """What ``log`` says of each invocation that worked in ``run``: the lines from its ``OUT=`` to the next one."""
    parts = re.split(r"^OUT=(.*)$", log, flags=re.M)  # [before, value, lines, value, lines, ...]
    return [parts[i + 1] for i in range(1, len(parts), 2) if parts[i].endswith(f"/{run}")]


def _serving_runs(evidence: Evidence, arch: str, runs: dict[str, dict[str, tuple[str, str]]]) -> None:
    """The run each pair's ``http.log`` is read from, as its ``http`` run: ``main``, or, where the platform ran the
    serving step again under ``evidence/http-rerun/``, that rerun, which then supersedes ``main`` for every pair.
    A rerun is one run directory a pair, or one for several, and a log outside them that names it after ``OUT=``
    and then says the pair's serving passed."""
    under = f"{arch}/evidence/http-rerun/"
    listed = sorted(name for name in evidence.listed if name.startswith(under))
    require(bool(listed) or not (evidence.root / under).exists(),
            f"{arch}: evidence/http-rerun is on disk and not in the evidence list")
    if not listed:
        for stages in runs.values():
            stages["http"] = stages["main"]
        return
    served = re.compile(rf"{under}((?:[^/]+/)*?(run\.\w+))/(\d+-\d+\.\d+\.\d+)/http\.log")
    found = [match for match in map(served.fullmatch, listed) if match]
    logs = {name: evidence.read(name) for name in listed
            if name.endswith(".log") and not re.search(r"/run\.\w+/", name)}
    for version, stages in runs.items():
        full, vector = version.split("/")
        of_pair = [match for match in found if match[3] == f"{full.split('.')[0]}-{vector}"]
        require(len(of_pair) == 1, f"{arch} {version} has {len(of_pair)} rerun http.log files, not one")
        directory, run = of_pair[0][1], of_pair[0][2]
        said = [(name, lines) for name, log in logs.items() for lines in _invocations(log, run)]
        require(len(said) == 1, f"{arch} {version}: no log of the rerun names {run}, or several do")
        name, lines = said[0]
        files.clean(name, logs[name])
        for line in ("serving PASS", f"extra PASS {version}"):
            files.has_line(f"{name} ({run})", lines, rf"^{re.escape(line)}$", line)
        stages["http"] = (f"http-rerun/{directory}", "serve")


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
    expected = {"postgres", *pg.modules_for(version, manifest["tag"])}
    files.refuse_unknown(label, set(loaded), expected)
    require(set(loaded) == expected,
            f"{label} incomplete runtime probes: missing {', '.join(sorted(expected - set(loaded)))}")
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
    require(archive.is_file() and "sha256:" + files.sha(archive) == manifest["assets"][name],
            f"{label}: the release archive {name} is missing or not the release's")
    wanted = {f"bundle/lib/postgresql/{module}{pg.SUFFIX[arch]}": module
              for module in pg.modules_for(version, manifest["tag"])}
    wanted["bundle/bin/postgres" + (".exe" if arch == "windows-x64" else "")] = "postgres"
    require(loaded == files.archive_members(archive, wanted), f"{label}: loaded modules differ from the release archive")


def _check_row(row: files.Row, arch: str, recorded: dict, runs: dict[str, tuple[str, str]],
               evidence: Evidence, matrix: str) -> tuple[int, str]:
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
                expected[f"{matrix}/cell-{row.version}-{row.vector}/{name}"] = (name, "")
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
        gin = [(index["database"], index["schema"], index["index"]) for name, text in texts.items()
               if name.endswith(".csv") for index in files.csv_indexes(text) if index["method"] == "gin"]
        # linux prints name||checked: the check's name and its empty result, then the harness's word
        claims.gin_checked(row.label, [line.removesuffix("|checked") for line in texts["indexes.log"].splitlines()
                                       if line.endswith("|checked")], gin)
    return count, json.loads(texts["http.log"])["ordered"]


def _check_extra(manifest: dict, evidence: Evidence, predeclared: frozenset[str], platforms: list[str],
                 release: str) -> int:
    extra = manifest.get("matrix_extra", {})
    judged_labels = {label for label, entry in extra.items() if "superseded_by" not in entry}
    kinds: dict[str, set[str | None]] = {arch: set() for arch in platforms}  # platform -> its judged cells
    for label, entry in extra.items():
        cells = []
        for ref in entry["refs"]:
            text = evidence.read(ref["path"])
            require("sha256:" + evidence.listed[ref["path"]] == ref["sha256"], f"digest mismatch: {ref['path']}")
            files.clean(ref["path"], text)
            if ref["path"].endswith("/cell.json"):
                cells.append(json.loads(text))
        require(len(cells) == 1, f"matrix_extra {label} names no cell.json, or several")
        if len(platforms) > 1:
            under = _matrix(cells[0]["host"]["arch"], platforms) + "/"
            for ref in entry["refs"]:
                require(ref["path"].startswith(under), f"matrix_extra {label}: {ref['path']} is not under {under}")
        require(entry["completed"] is True and entry["failures"] == [], f"matrix_extra {label} did not complete cleanly")
        judged = label in judged_labels  # a superseded first run keeps its record, not its budgets
        arch = cells[0]["host"]["arch"]
        if judged:
            kinds.setdefault(arch, set()).add(claims.cell_kind(cells[0]))
        else:
            claims.superseded(f"matrix_extra {label}", entry["superseded_by"], judged_labels)
        engine = (NATIVE[arch].executable(evidence.root, arch, manifest["assets"]) if arch in NATIVE
                  else manifest["assets"][engine_asset(arch)])
        files.check_cell(f"matrix_extra {label}", cells[0], engine, predeclared, judged=judged, arch=arch,
                         release=release)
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
    for arch in platforms:
        if claims.full_set(release, arch):
            claims.extra_kinds(arch, kinds[arch])
    return len(extra)


RELEASE_WORKFLOW = ".github/workflows/engine-service-release.yml"
# The jobs a held flow must run and pass: the generated sources, the draft release, a build and sign job per
# platform and database pair, and the smoke jobs (RDR-272). An absent or skipped one is a missing build or smoke.
REQUIRED_HELD_JOBS = frozenset(
    [f"Build + smoke + publish native nexus-service ({arch})" for arch in ("linux-amd64", "linux-arm64", "mac-arm64")]
    + ["Build + smoke + sign + publish engine (windows-x64)", "Smoke the mac-arm64 binary (hellmini)"]
    + ["jOOQ codegen (linux, Docker)", "Create GitHub Release (engine-service-v* tag only)"]
    + [f"Smoke the native data-move boot ({arch})" for arch in ("linux-amd64", "linux-arm64")]
    + [f"Build + sign + publish PG bundle {pair} ({arch})" for arch in pg.SUFFIX for pair in pg.PAIRS]
)
# The only jobs a held tag's push run skips. Any other skipped job is refused, so a new or renamed one fails closed.
HELD_SKIPPED_JOBS = frozenset(
    ["rehearse-held", "rehearse-held-windows", "held-result", "Engine bundle canary (after the release is promoted)"]
)


def _held_problems(run: dict, commit: str, tag: str) -> list[str]:
    """A held tag's release run as its promote job's stop at the absent manifest left it, before the rerun."""
    problems = []
    if run.get("head_sha") != commit:
        problems.append(f"a run of {run.get('head_sha')}, not the manifest commit")
    if run.get("head_branch") != tag:
        problems.append(f"a run on {run.get('head_branch')}, not {tag}")
    if run.get("status") != "completed":
        problems.append(f"the held run is {run.get('status')}, not completed")
    if run.get("conclusion") != "failure":
        problems.append(f"the held run concluded {run.get('conclusion')}, not failure")
    jobs = run.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        return problems + ["the held run records no jobs"]
    ran: dict[str, list[str]] = {}
    promote = []
    for job in jobs:
        name, conclusion = job["name"], job["conclusion"]
        ran.setdefault(name, []).append(conclusion)
        if name.startswith("Promote GitHub Release"):
            promote.append(conclusion)
        elif conclusion == "skipped":
            if name not in HELD_SKIPPED_JOBS:
                problems.append(f"job {name!r} was skipped")
        elif conclusion != "success":
            problems.append(f"job {name!r} is {conclusion}")
    if promote != ["failure"]:
        problems.append(f"the held run needs exactly one promote job, failed; it has {promote}")
    for name in sorted(REQUIRED_HELD_JOBS):
        if name not in ran:
            problems.append(f"required job {name!r} did not run")
        elif any(conclusion != "success" for conclusion in ran[name]):
            problems.append(f"required job {name!r} is {ran[name]}")
    return problems


def _release_push(run: dict) -> bool:
    return run.get("path") == RELEASE_WORKFLOW and run.get("event") == "push"


def ci_problems(runs: list[dict], commit: str, tag: str, *, held: bool) -> list[str]:
    """What is wrong with a qualification's recorded workflow runs; empty when they pass.

    An ordinary tag: every run concluded success at the commit, and one ran on the tag. A held tag: exactly one
    run is the release workflow's push run, and it passes ``_held_problems``; every other run concluded success
    at the commit.
    """
    if not runs:
        return ["no release workflow run is recorded"]
    problems: list[str] = []
    green = runs
    if held:
        release = [run for run in runs if _release_push(run)]
        green = [run for run in runs if not _release_push(run)]
        if len(release) == 1:
            problems += _held_problems(release[0], commit, tag)
        else:
            problems.append(f"{len(release)} push runs of {RELEASE_WORKFLOW} are recorded, not one")
    problems += [f"run {r.get('name')!r} of {r.get('head_sha')} concluded {r.get('conclusion')}, not success at the "
                 "commit" for r in green if r.get("head_sha") != commit or r.get("conclusion") != "success"]
    if not held and not any(run.get("head_branch") == tag for run in runs):
        problems.append(f"no release workflow run ran on {tag}")
    return problems


def _verify_native(gathered: native.Platform, arch: str, manifest: dict, release: str, predeclared: frozenset[str],
                   evidence: Evidence, matrix: str) -> tuple[int, list[str], dict[str, str], set[str]]:
    """A platform in its own layout: ``(references, examined_nothing, results, the pairs' ordered results)``; gaps
    land in ``gathered``."""
    rows, references, ordered, results, examined = manifest[arch], 0, set(), {}, []
    for version in pg.PAIRS:
        full, vector = version.split("/")
        pair = f"{full.split('.')[0]}/{vector}"
        label, recorded = f"{arch} {pair}", rows[pair]
        gathered.attempt(label, lambda: _check_claims(label, arch, version, recorded, manifest, evidence))
        row = files.Row(label, full, vector, recorded["engine"], release, recorded["loaded"], predeclared, arch)
        state = native.Pair(evidence, arch, row, gathered.layout.directory(arch, full, vector),
                            f"{matrix}/cell-{full}-{vector}", gathered.layout, assets=manifest["assets"],
                            signed=recorded.get("inventory"))
        done, count = gathered.attempt(label, lambda: gathered.pair(state, recorded, AREAS))
        references += count if done else 0
        ordered.add(state.ordered)
        examined += row.examined_nothing
        results[label] = recorded["result"]
    ordered -= {""}  # a pair whose serving claim failed has its own gap
    if len(ordered) > 1:
        gathered.gaps[f"{arch}: the pairs' ordered results differ"] = None
    return references, examined, results, ordered


def unchecked(release: str, platforms: list[str], extra: dict) -> list[str]:
    """What the checker did not check in a record of ``release`` with ``platforms`` and ``extra`` matrix cells."""
    listed = list(NOT_CHECKED)
    if any(claims.full_set(release, arch) for arch in platforms):
        listed[listed.index(EXTRA_NOT_CHECKED)] = "matrix_extra entries beyond the required cells"
        listed.append("the engine memory of the cohort runs is reported and not judged")
        listed += RDR272_NOT_CHECKED
    natives = [arch for arch in platforms if arch in NATIVE]
    listed += native.NOT_CHECKED if natives else ()
    if natives == platforms:
        listed.append("ordered results: there is no linux platform to compare the native platforms' with")
    if "windows-x64" in platforms:
        listed.append("windows-x64 drill memory: a backend the drill ended is judged by its reading at engine boot")
    listed += [f"{arch} engine memory is the largest of the sampled resident sizes, not a kept peak"
               for arch in platforms if claims.ENGINE_PEAK_SOURCE[arch] == "sampled_rss"]
    listed += [f"matrix_extra {label}: superseded_by {entry['superseded_by']}, so its recall, latency and "
               "memory budgets are not judged" for label, entry in extra.items() if "superseded_by" in entry]
    return listed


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
    gaps: list[str] = []
    linux_ordered: dict[str, str] = {}
    native_ordered: dict[str, str] = {}
    for arch in platforms:
        rows = manifest[arch]
        require(set(rows) == PAIRS, f"{arch} missing or unexpected database pair")
        workflow = json.loads(evidence.read(f"{arch}/ci-checks.json"))["runs"]
        problems = ci_problems(workflow, commit, tag, held=candidate(tag))
        require(not problems, f"{arch}: release workflow: {problems[0] if problems else ''}")
        if arch in NATIVE:
            gathered = native.Platform(NATIVE[arch])
            count, unexamined, verdicts, ordered = _verify_native(gathered, arch, manifest, release, predeclared,
                                                                  evidence, _matrix(arch, platforms))
            if len(ordered) == 1:
                native_ordered[arch] = ordered.pop()
            references += count
            examined += unexamined
            results.update(verdicts)
            gaps += gathered.gaps
            continue
        runs, found = _runs(evidence, arch)
        stages += found
        run_count += found + 2
        ordered = set()
        for version in pg.PAIRS:
            full, vector = version.split("/")
            pair = f"{full.split('.')[0]}/{vector}"
            label, recorded = f"{arch} {pair}", rows[pair]
            _check_claims(label, arch, version, recorded, manifest, evidence)
            row = files.Row(label, full, vector, recorded["engine"], release, recorded["loaded"], predeclared, arch)
            count, digest = _check_row(row, arch, recorded, runs[version], evidence, _matrix(arch, platforms))
            references += count
            ordered.add(digest)
            examined += row.examined_nothing
            results[label] = recorded["result"]
        require(len(ordered) == 1, f"{arch}: the pairs' ordered results differ")
        linux_ordered[arch] = ordered.pop()
    for arch, found in native_ordered.items():
        for against, expected in linux_ordered.items():
            try:
                claims.ordered_results(arch, found, against, expected)
            except SystemExit as error:
                gaps.append(str(error).removeprefix("Release held: "))
    require(not gaps, f"{len(gaps)} gaps in the native layouts:\n  " + "\n  ".join(gaps))
    cells = len(results) + _check_extra(manifest, evidence, predeclared, platforms, release)

    not_checked = unchecked(release, platforms, manifest.get("matrix_extra", {}))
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


def verify(manifest_path: Path, root: Path, addendum_root: Path | None = None) -> dict[str, object]:
    """Refuse (``SystemExit``) unless the files behind the manifest say what it records.

    With an addendum, a row whose unfiltered maps runs passed leaves ``examined_nothing``, and what the
    addendum does not bear out is listed in ``held``.
    """
    try:
        summary = _verify(manifest_path, root)
        summary["held"] = []
        if addendum_root is None:
            return summary
        raw = manifest_path.read_bytes()
        report = addendum.check(manifest_path, addendum_root, json.loads(raw), raw, root)
    except files.MALFORMED as error:
        raise SystemExit(f"Release held: malformed or unreadable input: {type(error).__name__}: {error}") from None
    examined = summary["examined_nothing"]
    cleared = [line for line in examined if any(line.startswith(label + " ") for label in report["maps_runs"])]
    summary["held"] = report.pop("held")
    summary["examined_nothing"] = [line for line in examined if line not in cleared]
    summary["not_checked"] = [line for line in summary["not_checked"] if not line.startswith("addendum evidence")]
    summary["not_checked"] += addendum.NOT_CHECKED
    summary["addendum"] = {**report, "supplemented": cleared}
    return summary
