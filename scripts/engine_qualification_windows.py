# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.21, RDR-272; scripts/engine_qualification_native.py
# class: U
"""The windows-x64 evidence layout: JSON reports under ``windows-x64/`` (RDR-272).

The names and shapes are those of the 1.0.5 windows harness: one ``<full>-<vector>.json`` per pair from
``probe.py``, the ``supplement/`` and ``pause/`` reports per pair, and ``startup.json`` and ``backup1.json``
keyed by pair.
"""
from __future__ import annotations

import hashlib
import json
import tarfile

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
    cell,
    cohort,
    loaded_file,
    own_file,
    recalls,
    service_file,
)

# The search phases of probe.py, in the order of the linux stages initial, changed and rebuilt.
PHASES = dict(zip(EXACT_STAGES, ("original", "vacuumed", "reindexed")))
LOADER = "\\windows\\system32\\ntdll.dll"
DATABASES = ("nexus", "postgres", "template1")
DONE = ["4"] * 5


def main(pair: Pair) -> str:
    return pair.top(f"{pair.key}.json")


def report(pair: Pair, section: str) -> tuple[str, object]:
    relative = main(pair)
    return relative, pair.json(relative)[section]


def supplement(pair: Pair, name: str) -> tuple[str, dict]:
    relative = pair.top(f"supplement/{name}-{pair.key}.json")
    record = pair.json(relative)
    require(record["pair"] == pair.row.version + "/" + pair.row.vector, f"{relative} is for another pair")
    failed = sorted(key for key in record if key.endswith("_failure"))
    require(not failed, f"{relative} records {', '.join(failed)}")
    return relative, record


def paused(pair: Pair) -> tuple[str, dict]:
    relative = pair.top(f"pause/pause1-{pair.key}.json")
    record = pair.json(relative)
    require(record["pair"] == pair.row.version + "/" + pair.row.vector, f"{relative} is for another pair")
    return relative, record


def keyed(pair: Pair, name: str) -> tuple[str, dict]:
    relative = pair.top(name)
    return relative, pair.json(relative)[pair.key]


def versions(pair: Pair) -> list[str]:
    """The server's own report of its version and extensions; returns its lines."""
    relative, database = report(pair, "database")
    lines = database["server"].splitlines()
    require(lines[0].startswith(f"PostgreSQL {pair.row.version} "), f"{relative} is not version {pair.row.version}")
    for line in (f"vector|{pair.row.vector}", "pg_background|2.0", "pg_trgm|1.6"):
        require(line in lines, f"{relative} lacks {line}")
    return lines


def server(pair: Pair) -> list[str]:
    require("on" in versions(pair), f"{main(pair)}: data checksums are not on")
    return [main(pair)]


def index_rows(where: str, rows: list[str], database: str) -> list[list[str]]:
    split = [row.split("|") for row in rows]
    require(bool(split), f"{where} lists no index")
    require(all(len(row) == 10 and row[0] == database for row in split), f"{where} lists another database")
    require(all(row[7] == "t" for row in split), f"{where} reports an invalid index")
    require(all(row[8] == "f" and "bpchar" not in row[6] for row in split), f"{where} has a bpchar index")
    require(all(row[9] == "f" for row in split), f"{where} has a collation of another version")
    return split


def fixture_plans(where: str, record: dict) -> None:
    for name, plan in (("fixture_v", "Index Scan using fixture_v"), ("fixture_t", "Bitmap Index Scan on fixture_t")):
        found = record[name]
        require(plan in found["plan"] and found["indexed"] == found["exact"],
                f"{where}: {name} was not answered through its index")


def recovery(pair: Pair) -> list[str]:
    relative = main(pair)
    record = pair.json(relative)
    recovered, before = record["recovery"]["recovered"], record["search"]
    identity = recovered["identity_corpus_version"].splitlines()
    require(record["recovery"]["cold_restart"] is True
            and recovered["identity_corpus_version"] == before["identity_corpus_version"]
            and len(identity) == 3 and identity[1].startswith("5000|") and identity[2] == pair.row.vector,
            f"{relative}: the recovered rows differ from the source's")
    fixture_plans(f"{relative} recovered", recovered)
    index_rows(f"{relative} inventory", record["indexes"]["inventory"], "nexus")
    return [relative]


def backup(pair: Pair) -> list[str]:
    relative, record = keyed(pair, "backup1.json")
    require(record["verify"].strip() == "backup successfully verified" and record["restored"] == record["before"],
            f"{relative}: the backup did not verify and restore")
    return [relative]


def databases(pair: Pair) -> list[str]:
    relative, record = keyed(pair, "backup1.json")
    require(all(record["inventory"].get(name) for name in DATABASES),
            f"{relative} lacks {', '.join(n for n in DATABASES if not record['inventory'].get(n))}")
    return [relative]


def csv(database: str):
    def check(pair: Pair) -> list[str]:
        relative, record = keyed(pair, "backup1.json")
        index_rows(f"{relative} {database}", record["inventory"][database], database)
        return [relative]
    return check


def upgrade(pair: Pair) -> list[str]:
    if not pair.nineteen:
        return []
    used = [pair.top(name) for name in ("product-upgrade.log", "migration-upgrade.log")]
    for relative in used:
        files.has_line(relative, pair.clean(relative), r"^\*Clusters are compatible\*\r?$", "the compatibility line")
    return used


def loaded(pair: Pair) -> list[str]:
    relative, modules = report(pair, "modules")
    pair.modules(f"{relative} modules.loaded", modules["loaded"])
    return [relative]


def modules_log(pair: Pair) -> list[str]:
    relative, modules = report(pair, "modules")
    paths = {name: path.lower() for name, path in modules["paths"].items()}
    postgres = paths.get("postgres", "")
    suffix = "relocated\\bundle\\bin\\postgres.exe"
    require(postgres.endswith(suffix), f"{relative} maps no postgres from a bundle")
    bundle = postgres.removesuffix("bin\\postgres.exe")
    for name, path in paths.items():
        if name in pair.row.loaded:
            wanted = bundle + ("bin\\postgres.exe" if name == "postgres" else f"lib\\postgresql\\{name}.dll")
            require(path == wanted, f"{relative}: {name} is mapped outside the run's bundle: {path}")
        else:
            require(path.startswith("c:\\windows\\"), f"{relative}: unknown loaded module {path}")
    missing = sorted(set(pair.row.loaded) - set(paths))
    require(not missing, f"{relative} lacks a mapping for {', '.join(missing)}")
    require(str(modules["worker"]) == "42", f"{relative}: the background worker did not answer")
    if pair.nineteen:
        require(modules["amcheck"].startswith("gin_index_check passed"), f"{relative} lacks gin_index_check passed")
    if not any(path.endswith(LOADER) for path in paths.values()):
        pair.row.examined_nothing.append(
            f"{pair.row.label} {relative}: the unknown loaded module check examined nothing, the harness printed "
            "only the expected names")
    versions(pair)
    return [relative]


def workers(pair: Pair) -> tuple[str, dict]:
    relative, recovered = report(pair, "recovery")
    return relative, recovered["workers"]


def completed(where: str, initial: list, *finals: list) -> None:
    """A run that was pending, then complete with four chunks and rows, and unchanged when replayed."""
    require(initial[1] == "pending" and all(f == finals[0] for f in finals) and finals[0][0] == initial[0]
            and finals[0][1] != "pending" and finals[0][2:] == DONE, f"{where} did not resume and replay to four rows")


def worker(pair: Pair) -> list[str]:
    relative, found = workers(pair)
    for kind, state in (("cookie", "55000"), ("missing", "42704")):
        require(found[kind]["state"] == state, f"{relative}: the {kind} fault raised {found[kind]['state']}")
        completed(f"{relative} {kind}", found[kind]["before"], found[kind]["resume"], found[kind]["replay"])
        retried = found[f"arm-{kind}"]
        require(f"sqlstate={state}" in retried["retry"], f"{relative}: no automatic retry after the {kind} fault")
        completed(f"{relative} arm-{kind}", retried["initial"], retried["after"])
    return [relative]


def late(pair: Pair) -> list[str]:
    relative, record = supplement(pair, "ws1")
    found = record["workers"]["late"]
    require(found["state"] == "55000" and found["overlap"]["state"] == "57014" and bool(found["commit"]),
            f"{relative}: the overlapping call did not time out behind the late worker")
    require([row[3] for row in (found["initial"], found["after_retry"], found["before"])] == ["0", "3", "4"]
            and found["after_retry"][1] == "pending", f"{relative} late rows differ from the passing sequence")
    completed(f"{relative} late", found["initial"], found["resume"], found["replay"])
    return [relative]


def pause(pair: Pair) -> list[str]:
    relative, record = paused(pair)
    found = record["pause"]
    require(found["state"] == "55000" and found["overlap"]["state"] == "57014" and "is paused" in found["success"]
            and str(found["held"]) == "1" and str(found["move_pending"]) == "1" and found["no_call"] is True
            and bool(found["commit"]), f"{relative}: the paused run did not stay blocked behind the late worker")
    require([row[3] for row in (found["initial"], found["after_success"], found["before_release"],
                                found["after_exit"])] == ["0", "3", "3", "4"]
            and found["after_success"] == found["before_release"] and found["writes"] == "4|4"
            and found["boundaries"] == "5|4|4", f"{relative} late rows differ from the passing sequence")
    require(found["final"][1] != "pending" and found["final"] == found["replay"]
            and found["final"][3] == "4", f"{relative}: the replay changed the finished run")
    return [relative]


def success(pair: Pair) -> list[str]:
    relative, record = paused(pair)
    require("is paused" in record["pause"]["success"], f"{relative} lacks the paused notice")
    return [relative]


def sibling(pair: Pair) -> list[str]:
    relative, record = supplement(pair, "ws1")
    for kind, state in (("cookie", "55000"), ("missing", "42704")):
        found = record["workers"][kind]
        require(found["state"] == state and found["sibling_exited_blocker_held"] == "t|t",
                f"{relative}: the {kind} sibling did not exit while the lock was held")
        completed(f"{relative} {kind}", found["before"], found["resume"], found["replay"])
    return [relative]


def unknown(pair: Pair) -> list[str]:
    started, record = keyed(pair, "startup.json")
    rows = [row.split("|") for row in record["pid_matches"]]
    require([row[0] for row in rows] == [str(n) for n in range(1, 101)] and all(row[1] == row[2] for row in rows),
            f"{started} lacks 100 worker PID matches")
    relative, found = workers(pair)
    require(found["unknown"][0]["id"] == "data-move:arm-unknown",
            f"{relative}: the unknown worker did not block the call")
    log = pair.top(f"{pair.key}-worker.log")
    files.has_line(log, pair.clean(log), r"^unknown passed\r?$", "unknown passed")
    return [started, relative, log]


def tenant(pair: Pair) -> list[str]:
    relative, service = report(pair, "service")
    found = service["tenant"]
    require(found["restricted_delete"] == 409 and found["memory_isolated"] is True,
            f"{relative}: tenant isolation or the restricted delete did not hold")
    require(found["dangling_insert"] == "23503", f"{relative} lacks dangling insert 23503")
    for line in ("shared stamp present but reap refused", "last reference gone, reap allowed with zero grace"):
        require(line in found["shared_chunk"].splitlines(), f"{relative} lacks {line!r}")
    other, record = supplement(pair, "hs1")
    require("42501" in record["rls_and_grace"], f"{other}: a cross-tenant insert was not refused")
    return [relative, other]


def pool_requests(pair: Pair) -> tuple[str, list[dict]]:
    relative, record = supplement(pair, "hs1")
    rows = record["pool"]
    require([row["method"] for row in rows] == ["GET", "POST"]
            and all(row["status"] == 200 and row["attempt"] == 1 and row["terminated"]
                    and all(t.endswith("|t") for t in row["terminated"]) and row["new"]
                    and not set(row["new"]) & {t.split("|")[0] for t in row["terminated"]} for row in rows),
            f"{relative}: the first read or write after pool loss failed")
    require(all(row["self"] == row["tenant"] + ("-modified" if row["method"] == "POST" else "")
                and row["other"] != row["tenant"] for row in rows),
            f"{relative}: a write after pool loss was not the one visible write")
    return relative, rows


def pool(pair: Pair) -> list[str]:
    return [pool_requests(pair)[0]]


def search_modes(pair: Pair) -> list[str]:
    reconnect = pool_requests(pair)[0]
    relative, record = supplement(pair, "ss1")
    recalls(record, [(mode, case) for mode in MODES for case in CASES])
    return [reconnect, relative]


def dangling(pair: Pair) -> list[str]:
    relative, record = supplement(pair, "hs1")
    status, body, control = record["dangling"]
    require(status == 409 and "23503" in body and control == 200, f"{relative}: the dangling FK did not roll back")
    return [relative]


def quarantine(pair: Pair) -> list[str]:
    relative, record = supplement(pair, "hs1")
    require(record["quarantine"] == "quarantine\n0", f"{relative}: a quarantined chunk was reapable")
    return [relative]


def engine_loaded(pair: Pair) -> list[str]:
    relative, service = report(pair, "service")
    require(service["archive"] == pair.row.engine, f"{relative} booted another engine")
    name = engine_asset(pair.arch)
    archive = pair.evidence.root / pair.arch / "assets" / name
    require(archive.is_file() and "sha256:" + files.sha(archive) == pair.assets[name],
            f"{relative}: the engine asset {name} is missing or not the release's")
    with tarfile.open(archive, "r:xz") as members:
        executable = members.extractfile("nexus-service.exe")
        digest = "sha256:" + hashlib.sha256(executable.read()).hexdigest()
    require(service["executable"] == digest, f"{relative}: the executable is not the one in {name}")
    for boot in ("boot1", "boot2", "boot3"):
        require(service[boot]["version"]["release_version"] == pair.row.release,
                f"{relative} {boot} is not release {pair.row.release}")
    return [relative]


def indexes(pair: Pair) -> list[str]:
    relative, record = report(pair, "indexes")
    rows = index_rows(f"{relative} inventory", record["inventory"], "nexus")
    methods = [row[5] for row in rows]
    require(all(m in methods for m in ("btree", "gin", "hnsw")), f"{relative} lacks an index method")
    if pair.nineteen:  # gin_index_check exists from 19; probe.py records the flag false before it
        require(record["fixture_gin_check"] is True, f"{relative}: the fixture GIN check failed")
        require(len(record["gin_checked"]) == methods.count("gin"),
                f"{relative}: {len(record['gin_checked'])} of {methods.count('gin')} GIN indexes checked")
    fixture_plans(f"{relative} recovered", pair.json(relative)["recovery"]["recovered"])
    return [relative]


def phases(pair: Pair) -> tuple[str, dict]:
    relative, search = report(pair, "search")
    return relative, search["sql"]


def cases(pair: Pair) -> list[str]:
    relative, sql = phases(pair)
    bad = []
    for stage, phase in PHASES.items():
        found = sql.get(phase, {})
        for case in ("-1", "2", "99"):
            results = found.get("cohorts", {}).get(case, {})
            if not (results.get("recall_mean") == 1 and len(results.get("ms", ())) == 12
                    and "Index Scan using arm_probe" in results.get("plan", "")):
                bad.append(f"{stage} {case}")
        if not found.get("peak_rss", files.BACKEND_RSS_MIB * 1024**2) < files.BACKEND_RSS_MIB * 1024**2:
            bad.append(f"{stage} backend memory")
    require(not bad, f"{relative}: incomplete, below recall 1, without the index or over the backend memory line: "
                     f"{', '.join(bad)}")
    require(sql["vacuumed"]["oracle"] == sql["reindexed"]["oracle"], f"{relative}: the reindex changed the results")
    return [relative]


def baseline_exact(pair: Pair) -> list[str]:
    relative, sql = phases(pair)
    used = [relative]
    for stage, phase in PHASES.items():
        first = pair.own(f"baseline-{stage}.exact")
        require(pair.read(first).rstrip("\n") == sql[phase]["oracle"], f"{relative} differs from {first}")
        used.append(first)
    return used


def http(pair: Pair) -> list[str]:
    relative, service = report(pair, "service")
    text = pair.check("http.log", relative, json.dumps(service["serving"]))
    pair.ordered = json.loads(text)["ordered"]
    return [relative]


def cohorts(pair: Pair) -> list[str]:
    relative, record = supplement(pair, "hs1")
    cohort(pair, relative, record["cohorts"])
    return [relative]


def explain(stage: str):
    def check(pair: Pair) -> list[str]:
        relative, sql = phases(pair)
        plans = "\n".join(found["plan"] for found in sql[PHASES[stage]]["cohorts"].values())
        pair.check(f"{stage}.explain", relative, plans)
        return [relative]
    return check


def booted(name: str):
    """A supplement or pause run records the engine digest it was started with."""
    def check(pair: Pair) -> None:
        relative, record = paused(pair) if name == "pause" else supplement(pair, name)
        pair.engine(relative, record)
    return check


def run_log(name: str, done: str):
    return lambda pair: [(pair.top(name.replace("{key}", pair.key)), done)]


def drills_log(pair: Pair) -> list[tuple[str, str]]:
    return [(pair.own("drills.log"), r"^extra PASS$")]


RUNS = {
    "database": Run(modules=loaded, logs=run_log("database.log", r" {key} database complete$")),
    "service": Run(modules=loaded_file("service"), engine=engine_loaded,
                   logs=run_log("service.log", r" {key} svc2 complete$")),
    "startup": Run(modules=loaded_file("startup"), logs=run_log("startup.log", r"^{key} passed$")),
    "backup": Run(modules=loaded_file("backup"), logs=run_log("backup1.log", r"^{key} restored$")),
    "hs1": Run(modules=loaded_file("hs1"), engine=booted("hs1"), logs=run_log("hs1.log", r" {key} hs1 complete$")),
    "ws1": Run(modules=loaded_file("ws1"), engine=booted("ws1"), logs=run_log("ws1.log", r" {key} ws1 complete$")),
    "ss1": Run(modules=loaded_file("ss1"), engine=booted("ss1"), logs=run_log("ss1.log", r" {key} ss1 complete$")),
    "pause": Run(modules=loaded_file("pause"), engine=booted("pause"),
                 logs=run_log("pause/{key}-pause.log", r"^PAUSED PASS {key}$")),
    "extra19": Run(modules=loaded_file("extra19"), engine=service_file("extra19"),
                   logs=run_log("{key}-worker.log", r" {key} extra19 complete$")),
    "drills": Run(modules=loaded_file("drills"), engine=service_file("drills"), logs=drills_log),
}

LAYOUT = Layout(
    directory=lambda arch, full, vector: f"{arch}/{full}-{vector}",
    runs=RUNS,
    claims={
        "database.log": (("database", server), own_file("database.log")),
        "recovery.log": (("database", recovery),),
        "backup.log": (("backup", backup),),
        "databases.txt": (("backup", databases),),
        "audit-move.log": (("drills", audit_move), ("database", upgrade)),
        "loaded.json": (("database", loaded),),
        "modules.log": (("database", modules_log),),
        "align.log": (("drills", align_log),),
        "worker.log": (("extra19", worker),),
        "exit.log": (own_file("exit.log"),),
        "late.log": (("ws1", late),),
        "pause.log": (("pause", pause),),
        "success.log": (("pause", success),),
        "sibling.log": (("ws1", sibling),),
        "busy.log": (own_file("busy.log"),),
        "archive.log": (own_file("archive.log"),),
        "finish.log": (own_file("finish.log"),),
        "unknown.log": (("startup", unknown),),
        "contracts.log": (("service", tenant), own_file("contracts.log")),
        "pool.log": (("hs1", pool), own_file("pool.log")),
        "supplement.log": (("ss1", search_modes),),
        "dangling.log": (("hs1", dangling),),
        "grace.log": (("hs1", quarantine), own_file("grace.log")),
        "engine.loaded": (("service", engine_loaded),),
        "indexes.log": (("database", indexes),),
        "nexus.csv": (("backup", csv("nexus")),),
        "postgres.csv": (("backup", csv("postgres")),),
        "template1.csv": (("backup", csv("template1")),),
        "cases.log": (("database", cases), ("drills", baseline_exact)),
        "http.log": (("service", http),),
        "cohort.log": (("hs1", cohorts),),
        "initial.explain": (("database", explain("initial")),),
        "changed.explain": (("database", explain("changed")),),
        "rebuilt.explain": (("database", explain("rebuilt")),),
        "cell.json": (cell("cell.json"),),
        "plans.txt": (cell("plans.txt"),),
    },
)
