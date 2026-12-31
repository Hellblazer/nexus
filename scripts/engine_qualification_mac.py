# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.21, RDR-272; scripts/engine_qualification_native.py
# class: U
"""The mac-arm64 evidence layout: per-pair directories under ``mac-arm64/evidence/`` (RDR-272).

The names and shapes are those of the 1.0.5 mac harness (``common.py``, ``matrix.py``, ``controls.py``,
``supp.py`` and ``report.py``); mapped libraries are ``lsof`` text lines.
"""
from __future__ import annotations

import collections
import json
import re

import engine_qualification_files as files
from engine_qualification import require
from engine_qualification_native import (
    CASES,
    EXACT_STAGES,
    MODES,
    Layout,
    Pair,
    Run,
    align_log,
    audit_move,
    cell,
    loaded_file,
    own_file,
    recalls,
    service_file,
)

SYSTEM = ("/usr/lib/", "/System/Library/")
LOADER = "/usr/lib/dyld"
DATABASES = {"indexes.tsv": "nexus", "postgres.tsv": "postgres", "template1.tsv": "template1"}
POOL_EFFECTS = ["install_pings:INSERT", "service_tokens:UPDATE", "session_tokens:DELETE", "session_tokens:INSERT"]
CONTROL = re.compile(r"\d+\|[0-9a-f]{32}\n\d+(\n\d+)*")


def database_txt(pair: Pair) -> list[str]:
    relative = pair.own("database.txt")
    text = pair.clean(relative)
    info = text.splitlines()[0].split("|")
    require(len(info) == 8 and info[:2] == [pair.row.version, pair.row.vector], f"{relative} is for another pair")
    require(info[6] == "on", f"{relative}: data checksums are {info[6]}")
    require(info[7] == "C", f"{relative}: the collation is {info[7]}, not C")
    return [relative]


def recovery(pair: Pair) -> list[str]:
    relative = pair.own("recovery.json")
    record = pair.json(relative)
    require(record["verified"].strip() == "backup successfully verified", f"{relative}: the backup did not verify")
    require(CONTROL.fullmatch(record["source"]) is not None and record["restored"] == record["source"],
            f"{relative}: the recovered rows differ from the source's")
    return [relative]


def backup(pair: Pair) -> list[str]:
    relative = pair.own("recovery.json")
    require(pair.json(relative)["verified"].strip() == "backup successfully verified",
            f"{relative}: the backup did not verify")
    return [relative]


def index_rows(pair: Pair, name: str) -> list[list[str]]:
    """An inventory file's rows: database|schema|table|index|partition|method|{opclasses}|valid|bpchar|collation."""
    relative = pair.own(name)
    rows = [line.split("|") for line in pair.read(relative).splitlines() if line]
    database = DATABASES[name]
    require(bool(rows), f"{relative} lists no index")
    require(all(len(row) == 10 and row[0] == database for row in rows), f"{relative} lists another database")
    require(all(row[7] == "t" for row in rows), f"{relative} reports an invalid index")
    require(all(row[8] == "f" and "bpchar" not in row[6] for row in rows), f"{relative} has a bpchar index")
    require(all(row[9] == "f" for row in rows), f"{relative} has a collation of another version")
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
    files.has_line(relative, pair.clean(relative), r"^\*Clusters are compatible\*$", "the upgrade's compatibility")
    return [relative]


def loaded(pair: Pair) -> list[str]:
    relative = pair.own("modules.json")
    pair.modules(f"{relative} loaded", pair.json(relative)["loaded"])
    return [relative]


def modules_log(pair: Pair) -> list[str]:
    relative = pair.own("modules.json")
    record = pair.json(relative)
    mapped: list[str] = []
    for line in record["mapped"]:
        fields = line.split()
        require("txt" in fields, f"{relative}: not a mapped text file: {line[:120]}")
        mapped.append(fields[-1])
    postgres = [path for path in mapped if path.endswith("/bundle/bin/postgres")]
    require(len(set(postgres)) == 1, f"{relative} maps no postgres from a bundle, or several")
    bundle = postgres[0].removesuffix("bin/postgres")
    seen = set()
    for path in mapped:
        stem = path.rsplit("/", 1)[-1].removesuffix(".dylib")
        if stem in pair.row.loaded:
            wanted = bundle + ("bin/postgres" if stem == "postgres" else f"lib/postgresql/{stem}.dylib")
            require(path == wanted, f"{relative}: {stem} is mapped outside the run's bundle: {path}")
            seen.add(stem)
        else:
            require(path.startswith(SYSTEM), f"{relative}: unknown loaded module {path}")
    missing = sorted(set(pair.row.loaded) - seen)
    require(not missing, f"{relative} lacks a mapping for {', '.join(missing)}")
    if pair.nineteen:
        require("gin_index_check passed" in record["result"], f"{relative} lacks gin_index_check passed")
    if LOADER not in mapped:
        pair.row.examined_nothing.append(
            f"{pair.row.label} {relative}: the unknown loaded module check examined nothing, the harness printed "
            "only the expected names")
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
    rows = [row.split("|") for row in pair.json(relative)["pid_matches"]]
    require([row[0] for row in rows] == [str(n) for n in range(1, 101)] and all(row[1] == row[2] for row in rows),
            f"{relative} lacks 100 worker PID matches")
    return [relative]


def unknown_worker(pair: Pair) -> list[str]:
    masked, after = pair.own("supp-masked.json"), pair.own("supp-after.json")
    record = pair.json(masked)
    require(record["blocked"][0]["id"] == "data-move:arm-unknown" and record["calls"] == 0 and record["writes"] == 0,
            f"{masked}: the unknown worker did not block the call")
    record = pair.json(after)
    require(record["resumed"] is True and record["count"] == 4
            and bool(record["calls"]) and all("label=arm-unknown " in line for line in record["calls"]),
            f"{after}: the move did not resume and write four rows")
    return [masked, after]


def tenant(pair: Pair) -> list[str]:
    relative, triggers = pair.own("tenant.json"), pair.one("triggers*-out")
    record = pair.json(relative)
    require(record["denied"] == 401 and record["empty"] is True and record["isolated"] is True
            and record["restrict409"]["sqlstate"] in ("23001", "23503") and record["rls"] == "t|t",
            f"{relative}: tenant isolation or the restricted delete did not hold")
    require(record["dangling"] == "23503", f"{relative} lacks dangling insert 23503")
    text = pair.clean(triggers)
    for marker in ("trigger PASS", "scope PASS"):
        files.has_line(triggers, text, rf"^{marker}$", marker)
    return [relative, triggers]


def reconnected(pair: Pair) -> list[str]:
    relative = pair.own("reconnect.json")
    record = pair.json(relative)
    require(record["attempt"] == 1 and record["errors"] == [] and "t" in record["terminated"].split()
            and record["after"].isdigit(), f"{relative}: the pool did not reconnect on the first read")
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


def supplement(pair: Pair) -> list[str]:
    relative, record = searches(pair)
    recalls(record, [(f"rebuilt-{mode}", case) for mode in MODES for case in CASES])
    return [relative]


def dangling(pair: Pair) -> list[str]:
    relative = pair.own("supp-dangling.json")
    record = pair.json(relative)
    require(record["failed409"]["sqlstate"] == "23503" and record["rollback"] is True
            and record["succeeded200"]["ok"] is True, f"{relative}: the dangling FK did not roll back")
    return [relative]


def engine_loaded(pair: Pair) -> list[str]:
    relative, service = pair.own("engine-mapped.txt"), pair.own("service.json")
    lines = pair.read(relative).splitlines()
    require(len(lines) >= 2 and lines[-1] == pair.row.engine
            and any(" txt " in line and line.endswith("/candidate") for line in lines[:-1]),
            f"{relative} is not the row's engine")
    pair.engine(service, pair.json(service))
    return [relative, service]


def indexes(pair: Pair) -> list[str]:
    census, rows_file, gin = pair.own("indexes.json"), pair.own("indexes.tsv"), pair.own("gin.txt")
    counted = collections.Counter(row[5] for row in index_rows(pair, "indexes.tsv"))
    record = pair.json(census)
    require(record == dict(counted) and all(counted[m] > 0 for m in ("btree", "gin", "hnsw")),
            f"{census} is not the census of {rows_file}")
    files.has_line(gin, pair.clean(gin), r"Bitmap Index Scan on diagnostic_gin", "the gin index scan")
    used = [census, rows_file, gin]
    if pair.nineteen:
        checked = pair.own("migrated-gin.txt")
        lines = [line for line in pair.clean(checked).splitlines() if line.strip()]
        require(len(lines) == counted["gin"], f"{checked}: {len(lines)} of {counted['gin']} GIN indexes checked")
        used.append(checked)
    return used


def cases(pair: Pair) -> list[str]:
    relative, record = searches(pair)
    bad = []
    for stage in EXACT_STAGES:
        results = record.get(f"{stage}-strict_order", {})
        for case in ("all", "filtered", "empty"):
            found = results.get(case, {})
            if not (found.get("recall") == 1 and found.get("returned") == (0 if case == "empty" else 120)
                    and len(found.get("latencies", ())) == 12
                    and max(found.get("rssKiB") or [files.BACKEND_RSS_MIB * 1024]) < files.BACKEND_RSS_MIB * 1024):
                bad.append(f"{stage} {case}")
    require(not bad, f"{relative}: incomplete, below recall 1 or over the backend memory line: {', '.join(bad)}")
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
        relative = pair.own(f"{stage}-strict_order-all.plan")
        pair.check(f"{stage}.explain", relative)
        return [relative]
    return check


def run_log(name: str, done: str):
    return lambda pair: [(pair.top(f"{name}.log"), done)]


def drills_log(pair: Pair) -> list[tuple[str, str]]:
    return [(pair.own("drills.log"), r"^extra PASS$")]


RUNS = {
    "probe": Run(modules=loaded, logs=run_log("probe", r"^{pair} PASS$")),
    # The late drill is the last one matrix.py runs for a pair.
    "main": Run(modules=loaded_file("service"), engine=engine_loaded,
                logs=run_log("matrix", r"^passed \S*/p{index}/late[^/]*$")),
    "cohorts": Run(modules=loaded_file("cohorts"), engine=service_file("cohorts"),
                   logs=run_log("cohorts", r"^cohort passed {index} ")),
    # supp.py prints no pair.
    "supp": Run(modules=loaded_file("supp"), engine=service_file("supp"),
                logs=run_log("supp", r"^unknown \+ dangling PASS$")),
    "writes": Run(modules=loaded_file("writes"), engine=service_file("writes"),
                  logs=run_log("writes", r"^{pair} ping \d+$")),
    "paused": Run(modules=loaded_file("paused"), engine=service_file("paused"),
                  logs=run_log("paused", r"^AUTO PASS \S*/p{index}/auto[^/]*$")),
    # startup.py and sibling.py boot no engine and leave no log of their own.
    "startup": Run(modules=loaded_file("startup")),
    "sibling": Run(modules=loaded_file("sibling")),
    "drills": Run(modules=loaded_file("drills"), engine=service_file("drills"), logs=drills_log),
}

LAYOUT = Layout(
    directory=lambda arch, full, vector: f"{arch}/evidence/{full}-{vector}",
    runs=RUNS,
    claims={
        "database.log": (("main", database_txt), own_file("database.log")),
        "recovery.log": (("main", recovery), own_file("recovery.log")),
        "backup.log": (("main", backup),),
        "databases.txt": (("main", databases),),
        "audit-move.log": (("drills", audit_move), ("main", upgrade)),
        "loaded.json": (("probe", loaded),),
        "modules.log": (("probe", modules_log),),
        "align.log": (("drills", align_log),),
        "worker.log": (("main", fault), own_file("worker.log")),
        "exit.log": (own_file("exit.log"),),
        "late.log": (("main", marked("late.log", "late*-out")),),
        # pausedauto.py drops the linux drill's finalize phase, so its output does not pass the linux rule.
        "pause.log": (("paused", marked("pause.log", "paused-out")),),
        "success.log": (("paused", marked("success.log", "paused-success.log")),),
        "sibling.log": (("sibling", marked("sibling.log", "sibling.txt")),),
        "busy.log": (own_file("busy.log"),),
        "archive.log": (own_file("archive.log"),),
        "finish.log": (own_file("finish.log"),),
        "unknown.log": (("startup", pid_matches), ("supp", unknown_worker)),
        # matrix.py asserts the registry control and records no field for it.
        "contracts.log": (("main", tenant), own_file("contracts.log")),
        "pool.log": (("main", reconnected), ("writes", writes), own_file("pool.log")),
        "supplement.log": (("main", reconnected), ("probe", supplement)),
        "dangling.log": (("supp", dangling),),
        "grace.log": (("main", marked("grace.log", "triggers*-out")),),
        "engine.loaded": (("main", engine_loaded),),
        "indexes.log": (("main", indexes), own_file("indexes.log")),
        "nexus.csv": (("main", csv("indexes.tsv")),),
        "postgres.csv": (("main", csv("postgres.tsv")),),
        "template1.csv": (("main", csv("template1.tsv")),),
        "cases.log": (("probe", cases), ("drills", baseline_exact)),
        "http.log": (("main", http),),
        "cohort.log": (("cohorts", cohorts),),
        "initial.explain": (("probe", explain("initial")),),
        "changed.explain": (("probe", explain("changed")),),
        "rebuilt.explain": (("probe", explain("rebuilt")),),
        "cell.json": (cell("cell.json"),),
        "plans.txt": (cell("plans.txt"),),
    },
)
