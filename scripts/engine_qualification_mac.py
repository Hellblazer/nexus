# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.21, nexus-qouqu.1.24, RDR-272; scripts/engine_qualification_native.py
# class: U
"""The mac-arm64 evidence layout: per-pair directories under ``mac-arm64/evidence/`` (RDR-272).

The names and shapes are those of the 1.0.5 mac harness (``common.py``, ``matrix.py``, ``controls.py``,
``supp.py`` and ``report.py``); mapped files are ``lsof`` text lines. This module reads them into the facts
``engine_qualification_claims`` judges.
"""
from __future__ import annotations

import collections
import json
import re
from pathlib import Path

import pg_candidate_manifest as pg

import engine_qualification_claims as claims
import engine_qualification_files as files
from engine_qualification import engine_asset, require
from engine_qualification_native import (
    CASES,
    EXACT_STAGES,
    MODES,
    Layout,
    Pair,
    Run,
    align_log,
    audit_move,
    booted_run,
    cell,
    completed,
    own_file,
    own_record,
    peak_record,
)

DATABASES = {"indexes.tsv": "nexus", "postgres.tsv": "postgres", "template1.tsv": "template1"}
POOL_EFFECTS = ["install_pings:INSERT", "service_tokens:UPDATE", "session_tokens:DELETE", "session_tokens:INSERT"]
CONTROL = re.compile(r"\d+\|[0-9a-f]{32}\n\d+(\n\d+)*")


def listed(line: str) -> tuple[str, int] | None:
    """An ``lsof -p PID`` line of a mapped file: ``command pid user txt REG ... path``."""
    fields = line.split(None, 8)  # the ninth column is the path, which may hold spaces
    if len(fields) < 9 or fields[3] != "txt" or not fields[1].isdigit():
        return None
    return fields[8], int(fields[1])


def database_txt(pair: Pair) -> list[str]:
    relative = pair.own("database.txt")
    text = pair.clean(relative)
    info = text.splitlines()[0].split("|")
    require(len(info) == 8 and info[:2] == [pair.row.version, pair.row.vector], f"{relative} is for another pair")
    claims.cluster_settings(relative, info[6], info[7])
    return [relative]


def recovery(pair: Pair) -> list[str]:
    relative = pair.own("recovery.json")
    record = pair.json(relative)
    claims.backup_verified(relative, record["verified"])
    require(CONTROL.fullmatch(record["source"]) is not None, f"{relative} records no source rows")
    claims.rows_recovered(relative, record["source"], record["restored"])
    return [relative]


def backup(pair: Pair) -> list[str]:
    relative = pair.own("recovery.json")
    claims.backup_verified(relative, pair.json(relative)["verified"])
    return [relative]


def index_rows(pair: Pair, name: str) -> list[list[str]]:
    """An inventory file's rows: database|schema|table|index|partition|method|{opclasses}|valid|bpchar|collation."""
    relative = pair.own(name)
    rows = [line.split("|") for line in pair.read(relative).splitlines() if line]
    require(all(len(row) == 10 for row in rows), f"{relative} is not an index inventory")
    claims.indexes_sound(relative, [claims.Index(row[0], row[5], row[7] == "t", row[8] != "f" or "bpchar" in row[6],
                                                 row[9] != "f") for row in rows], DATABASES[name])
    return rows


def databases(pair: Pair) -> list[str]:
    for name in DATABASES:  # each database's inventory was read by connecting to it
        index_rows(pair, name)
    return [pair.own(name) for name in DATABASES]


def csv(name: str):
    def check(pair: Pair) -> list[str]:
        index_rows(pair, name)
        return [pair.own(name)]
    return check


def upgrade(pair: Pair) -> list[str]:
    if not pair.nineteen:
        return []
    relative = pair.own("upgrade.log")
    files.has_line(relative, pair.clean(relative), files.UPGRADED_WORKER[1], "the upgrade's compatibility")
    return [relative]


def loaded(pair: Pair) -> list[str]:
    relative = pair.own("modules.json")
    claims.loaded_digests(f"{relative} loaded", pair.json(relative)["loaded"], pair.row.loaded)
    return [relative]


def probe_backend(pair: Pair) -> int:
    """The probe's last result line starts with its backend's pid."""
    return int(pair.json(pair.own("modules.json"))["result"][-1].split("|")[0])


def modules_log(pair: Pair) -> list[str]:
    relative = pair.own("modules.json")
    record = pair.json(relative)
    paths, pids = pair.listing(relative, record["mapped"])
    claims.own_backend(relative, claims.Measurement(probe_backend(pair), paths, pids), {})
    pair.mapped(relative, paths, "postgres", list(pair.row.loaded), record.get("shipped", {}))
    if pair.nineteen:
        require("gin_index_check passed" in record["result"], f"{relative} lacks gin_index_check passed")
    versions = pair.own("database.txt")
    text = pair.read(versions)
    for pattern, what in ((rf"^PostgreSQL {re.escape(pair.row.version)} ", f"version {pair.row.version}"),
                          (rf"^vector\|{re.escape(pair.row.vector)}\|", f"vector {pair.row.vector}"),
                          (r"^pg_background\|2\.0\|", "pg_background 2.0"), (r"^pg_trgm\|1\.6\|", "pg_trgm 1.6")):
        files.has_line(versions, text, pattern, what)
    return [relative, versions]


def fault(pair: Pair) -> list[str]:
    relative = pair.one("fault*-out")
    text = pair.clean(relative)
    for kind in ("cookie", "missing"):
        files.has_line(relative, text, rf"^fixed {kind} replay PASS$", f"fixed {kind} replay PASS")
    return [relative]


def marked(name: str, pattern: str):
    """A claim carried by a harness output with the linux markers, under the mac harness's name."""
    def check(pair: Pair) -> list[str]:
        relative = pair.one(pattern)
        pair.check(name, relative)
        return [relative]
    return check


def pid_matches(pair: Pair) -> list[str]:
    relative = pair.own("startup.json")
    claims.pid_matches(relative, pair.json(relative)["pid_matches"])
    return [relative]


def unknown_worker(pair: Pair) -> list[str]:
    masked, after = pair.own("supp-masked.json"), pair.own("supp-after.json")
    record = pair.json(masked)
    claims.unknown_blocked(masked, record["blocked"][0]["id"], record["calls"], record["writes"])
    record = pair.json(after)
    claims.resumed_four_rows(after, record["resumed"], record["count"])
    require(bool(record["calls"]) and all("label=arm-unknown " in line for line in record["calls"]),
            f"{after}: the move's calls are not the unknown worker's")
    return [masked, after]


def tenant(pair: Pair) -> list[str]:
    """``matrix.py`` saves ``tenant.json`` after its registry control (the refused delete, the other tenant's own
    delete and the row left) and its isolation asserts, so the file is that control's pass record."""
    relative, triggers = pair.own("tenant.json"), pair.one("triggers*-out")
    record = pair.json(relative)
    claims.tenant_isolation(relative, record["isolated"], record["restrict409"]["sqlstate"] in ("23001", "23503"),
                            record["dangling"])
    require(record["denied"] == 401 and record["empty"] is True and record["rls"] == "t|t",
            f"{relative}: tenant isolation did not hold")
    text = pair.clean(triggers)
    for marker in ("trigger PASS", "scope PASS"):
        files.has_line(triggers, text, rf"^{marker}$", marker)
    return [relative, triggers]


def reconnected(pair: Pair) -> list[str]:
    relative = pair.own("reconnect.json")
    record = pair.json(relative)
    claims.first_call_reconnects(relative, [record["attempt"]], "t" in record["terminated"].split(),
                                 record["errors"] == [] and record["after"].isdigit())
    return [relative]


def writes(pair: Pair) -> list[str]:
    relative = pair.own("writes.json")
    record = pair.json(relative)
    require(record["effects"] == POOL_EFFECTS and all(record["killed"].get(k, 0) > 0
                                                      for k in ("start", "close", "revoke", "ping")),
            f"{relative}: a write after pool loss did not take effect exactly once")
    return [relative]


def searches(pair: Pair) -> tuple[str, dict]:
    relative = pair.own("sql-search.json")
    return relative, pair.json(relative)


def recall_case(found: dict | None) -> claims.Recall | None:
    return None if found is None else claims.Recall(found.get("queries"), found.get("recall"))


def supplement(pair: Pair) -> list[str]:
    relative, record = searches(pair)
    cases_of = {f"rebuilt-{mode} {case}": recall_case(record.get(f"rebuilt-{mode}", {}).get(case))
                for mode in MODES for case in CASES}
    claims.recall_over_queries(relative, cases_of, list(cases_of))
    claims.case_backends(relative, {f"rebuilt-{mode}": [record[f"rebuilt-{mode}"][case].get("pid") for case in CASES]
                                    for mode in MODES}, pair.searched)
    for mode in MODES:
        found = record[f"rebuilt-{mode}"]["sparse"]
        claims.sparse_statements(f"{relative} rebuilt-{mode} sparse", found.get("statements"))
    return [relative]


def dangling(pair: Pair) -> list[str]:
    relative = pair.own("supp-dangling.json")
    record = pair.json(relative)
    claims.dangling_rolled_back(relative, record["failed409"]["sqlstate"], record["rollback"],
                                record["succeeded200"]["ok"])
    return [relative]


def engine_loaded(pair: Pair) -> list[str]:
    relative, service = pair.own("engine-mapped.txt"), pair.own("service.json")
    lines = pair.read(relative).splitlines()
    require(any(" txt " in line and line.endswith("/candidate") for line in lines[:-1]),
            f"{relative} lists no running candidate")
    claims.booted_engine(relative, lines[-1], pair.row.engine, "is not the row's engine")
    record = pair.json(service)
    claims.booted(service, claims.Boot(record.get("engine"), record.get("version"), record.get("pid")),
                  pair.row.engine, pair.row.release)
    claims.partition_off(service, record.get("partition"))
    return [relative, service]


def indexes(pair: Pair) -> list[str]:
    census, rows_file, gin = pair.own("indexes.json"), pair.own("indexes.tsv"), pair.own("gin.txt")
    counted = collections.Counter(row[5] for row in index_rows(pair, "indexes.tsv"))
    require(pair.json(census) == dict(counted), f"{census} is not the census of {rows_file}")
    claims.census(census, list(counted))
    files.has_line(gin, pair.clean(gin), r"Bitmap Index Scan on diagnostic_gin", "the gin index scan")
    used = [census, rows_file, gin]
    if pair.nineteen:  # every GIN index of the three databases' inventories
        checked = pair.own("migrated-gin.txt")
        inventoried = [(row[0], row[1], row[3]) for name in DATABASES for row in index_rows(pair, name)
                       if row[5] == "gin"]
        claims.gin_checked(checked, pair.clean(checked).splitlines(), inventoried)
        used += [checked, pair.own("postgres.tsv"), pair.own("template1.tsv")]
    return used


def cases(pair: Pair) -> list[str]:
    relative, record = searches(pair)
    for stage in EXACT_STAGES:
        results = record.get(f"{stage}-strict_order", {})
        names = ("all", "filtered", "empty")
        claims.recall_over_queries(f"{relative} {stage}", {case: recall_case(results.get(case)) for case in names},
                                   names)
        for case in names:
            found, where = results[case], f"{relative} {stage} {case}"
            require(found.get("returned") == (0 if case == "empty" else 120)
                    and len(found.get("latencies", ())) == claims.QUERIES, f"{where} is incomplete")
            claims.search_latency(where, found["latencies"])
            claims.backend_peak(where, found.get("peak_bytes"), found.get("peak_source"), pair.arch)
    claims.case_backends(relative, {
        f"{stage}-strict_order": [record[f"{stage}-strict_order"][case].get("pid")
                                  for case in ("all", "filtered", "empty")] for stage in EXACT_STAGES},
        pair.searched)
    exact = [pair.own(f"{stage}.exact") for stage in EXACT_STAGES]
    require(pair.read(exact[1]) == pair.read(exact[2]), f"{exact[2]} differs from the results before the reindex")
    return [relative, *exact]


def baseline_exact(pair: Pair) -> list[str]:
    used = []
    for stage in EXACT_STAGES:
        first, second = pair.own(f"baseline-{stage}.exact"), pair.own(f"{stage}.exact")
        require(pair.read(first) == pair.read(second), f"{second} differs from the baseline run")
        used += [first, second]
    return used


def http(pair: Pair) -> list[str]:
    relative = pair.own("http-search.log")
    pair.ordered = json.loads(pair.check("http.log", relative))["ordered"]
    return [relative]


def cohorts(pair: Pair) -> list[str]:
    relative = pair.own("cohorts-cohort.jsonl")
    pair.check("cohort.log", relative)
    return [relative]


def explain(stage: str):
    def check(pair: Pair) -> list[str]:
        used = [pair.own(f"{stage}-strict_order-{case}.plan") for case in ("all", "filtered")]
        for relative in used:
            pair.check(f"{stage}.explain", relative)
        files.has_line(used[1], pair.read(used[1]), r"Filter: \(cohort = 2\)", "the cohort=2 filter")
        return used
    return check


def executable(root: Path, arch: str, assets: dict[str, str]) -> str:
    """The mac engine asset is the executable itself."""
    return assets[engine_asset(arch)]


def cold_restart(pair: Pair) -> list[str]:
    """``cold.py`` served a stopped copy of the cluster; it records the engine it booted, and no modules."""
    booted_run("cold")(pair)
    relative = pair.own("cold-immediate.json")
    record = pair.json(relative)
    results = record["results"]
    claims.cold_restart(relative, record["terminated"], [result["status"] for result in results],
                        results[-1]["body"])
    completed(pair, "cold", pair.top("cold.log"))
    return [relative, pair.own("cold-service.json")]


def run_log(name: str):
    return lambda pair: pair.top(f"{name}.log")


def _run(name: str, *, boots: bool = True, peaks: str | None = None) -> Run:
    return Run(modules=own_record(name), log=run_log(name), engine=booted_run(name) if boots else None,
               memory=peak_record(peaks) if peaks else None)


# drills.py runs each drill on a cluster of its own. An engine drill boots the candidate and records its backends'
# peaks; the pool drill's records are the plain ``drills`` run's.
ENGINE_DRILLS = ("exit", "busy", "archive", "finish", "worker")
PLAIN_DRILLS = ("database", "indexes", "recovery", "align", "baseline", "audit-move")


def drills_log(pair: Pair) -> str:
    return pair.own("drills.log")


def _drill(drill: str) -> Run:
    name, boots = f"drills-{drill}", drill in ENGINE_DRILLS
    return Run(modules=own_record(name), log=drills_log, engine=booted_run(name) if boots else None,
               memory=peak_record(f"{name}-backend-rss.json") if boots else None,
               nineteen_only=drill == "audit-move")


RUNS = {
    "probe": Run(modules=loaded, log=run_log("probe")),
    # controls.py: the clusters that ran the search cases, the supplement and the three plans. Its completion line
    # and its log are the probe step's.
    "controls": Run(modules=own_record("controls"), log=run_log("probe"), completes="probe"),
    # matrix.py names its engine in the engine-mapped.txt and service.json the claim engine.loaded reads.
    "main": Run(modules=own_record("main"), log=run_log("matrix"), engine=engine_loaded,
                memory=peak_record("backend-rss.json")),
    "cohorts": _run("cohorts", peaks="cohorts-cohort-rss.json"),
    "supp": _run("supp"),
    "writes": _run("writes"),
    "paused": _run("paused"),
    # startup.py and sibling.py boot no engine.
    "startup": _run("startup", boots=False),
    "sibling": _run("sibling", boots=False),
    "drills": Run(modules=own_record("drills"), log=drills_log, engine=booted_run("drills"),
                  memory=peak_record("drills-pool-backend-rss.json")),
    **{f"drills-{drill}": _drill(drill) for drill in ENGINE_DRILLS + PLAIN_DRILLS},
}

LAYOUT = Layout(
    directory=lambda arch, full, vector: f"{arch}/evidence/{full}-{vector}",
    rules=claims.mac_rules(),
    listed=listed,
    executable=executable,
    bundle_tail=lambda pair: f"/b{pg.PAIRS.index(pair.name)}/bundle/",  # common.py's b0, b1, b2
    path_key=lambda path: path,
    probe=probe_backend,
    runs=RUNS,
    claims={
        "database.log": (("main", database_txt), own_file("database.log", "drills-database")),
        "recovery.log": (("main", recovery), (None, cold_restart), own_file("recovery.log", "drills-recovery")),
        "backup.log": (("main", backup),),
        "databases.txt": (("main", databases),),
        "audit-move.log": (("drills-audit-move", audit_move), ("main", upgrade)),
        "loaded.json": (("probe", loaded),),
        "modules.log": (("probe", modules_log),),
        "align.log": (("drills-align", align_log),),
        "worker.log": (("main", fault), own_file("worker.log", "drills-worker")),
        "exit.log": (own_file("exit.log", "drills-exit"),),
        "late.log": (("main", marked("late.log", "late*-out")),),
        # pausedauto.py drops the linux drill's finalize phase, so its output does not pass the linux rule.
        "pause.log": (("paused", marked("pause.log", "paused-out")),),
        "success.log": (("paused", marked("success.log", "paused-success.log")),),
        "sibling.log": (("sibling", marked("sibling.log", "sibling.txt")),),
        "busy.log": (own_file("busy.log", "drills-busy"),),
        "archive.log": (own_file("archive.log", "drills-archive"),),
        "finish.log": (own_file("finish.log", "drills-finish"),),
        "unknown.log": (("startup", pid_matches), ("supp", unknown_worker)),
        "contracts.log": (("main", tenant),),
        "pool.log": (("main", reconnected), ("writes", writes), own_file("pool.log")),
        "supplement.log": (("main", reconnected), ("controls", supplement)),
        "dangling.log": (("supp", dangling),),
        "grace.log": (("main", marked("grace.log", "triggers*-out")),),
        "engine.loaded": (("main", engine_loaded),),
        "indexes.log": (("main", indexes), own_file("indexes.log", "drills-indexes")),
        "nexus.csv": (("main", csv("indexes.tsv")),),
        "postgres.csv": (("main", csv("postgres.tsv")),),
        "template1.csv": (("main", csv("template1.tsv")),),
        "cases.log": (("controls", cases), ("drills-baseline", baseline_exact)),
        "http.log": (("main", http),),
        "cohort.log": (("cohorts", cohorts),),
        "initial.explain": (("controls", explain("initial")),),
        "changed.explain": (("controls", explain("changed")),),
        "rebuilt.explain": (("controls", explain("rebuilt")),),
        "cell.json": (cell("cell.json"),),
        "plans.txt": (cell("plans.txt"),),
    },
)
