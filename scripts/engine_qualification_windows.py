# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.21, nexus-qouqu.1.24, RDR-272; scripts/engine_qualification_native.py
# class: U
"""The windows-x64 evidence layout: JSON reports under ``windows-x64/`` (RDR-272).

The names and shapes are those of the 1.0.5 windows harness: one ``<full>-<vector>.json`` per pair from
``probe.py``, the ``supplement/`` and ``pause/`` reports per pair, ``startup.json`` and ``backup1.json`` keyed
by pair, and each pair's directory of drill logs and records from ``drill_host.py``. This module reads them
into the facts ``engine_qualification_claims`` judges.
"""
from __future__ import annotations

import functools
import hashlib
import json
import re
import tarfile
from pathlib import Path

import engine_qualification_claims as claims
import engine_qualification_files as files
from engine_qualification import engine_asset, require
from engine_qualification_native import (
    CASES,
    EXACT_STAGES,
    MODES,
    Check,
    Layout,
    Pair,
    Run,
    align_log,
    audit_move,
    booted_run,
    cell,
    cohort,
    own_file,
    own_record,
)

# The search phases of probe.py, in the order of the linux stages initial, changed and rebuilt.
PHASES = dict(zip(EXACT_STAGES, ("original", "vacuumed", "reindexed")))
DATABASES = ("nexus", "postgres", "template1")
SEARCH_CASES = ("-1", "2", "99")
# The failure keys each report writes, empty when its task passed.
HS1_FAILURES = ("pool.py_failure", "access.py_failure", "runcohort.py_failure")
FAULT_FAILURES = ("cookie_failure", "missing_failure")
UNKNOWN_FAILURES = ("unknown_failure", "engine_late_failure")


def listed(line: str) -> tuple[str, None] | None:
    """A mapped file's full path, compared lower-cased; windows lists no process per line."""
    return (line.strip().lower(), None) if re.match(r"[A-Za-z]:\\", line.strip()) else None


def main(pair: Pair) -> str:
    return pair.top(f"{pair.key}.json")


def report(pair: Pair, section: str) -> tuple[str, object]:
    relative = main(pair)
    return relative, pair.json(relative)[section]


def supplement(pair: Pair, name: str) -> tuple[str, dict]:
    relative = pair.top(f"supplement/{name}-{pair.key}.json")
    record = pair.json(relative)
    require(record["pair"] == pair.name, f"{relative} is for another pair")
    claims.no_failures(relative, record, HS1_FAILURES if name == "hs1" else ())
    return relative, record


def probed(pair: Pair) -> None:
    """The probe's run: its recorded digests, and no failure recorded anywhere in its report."""
    loaded(pair)
    claims.no_failures(main(pair), pair.json(main(pair)))


def paused(pair: Pair) -> tuple[str, dict]:
    relative = pair.top(f"pause/pause1-{pair.key}.json")
    record = pair.json(relative)
    require(record["pair"] == pair.name, f"{relative} is for another pair")
    claims.no_failures(relative, record)
    return relative, record


def keyed(pair: Pair, name: str) -> tuple[str, dict]:
    relative = pair.top(name)
    record = pair.json(relative)[pair.key]
    claims.no_failures(relative, record)
    return relative, record


def versions(pair: Pair) -> list[str]:
    """The server's own report of its version and extensions; returns its lines."""
    relative, database = report(pair, "database")
    lines = database["server"].splitlines()
    require(lines[0].startswith(f"PostgreSQL {pair.row.version} "), f"{relative} is not version {pair.row.version}")
    for line in (f"vector|{pair.row.vector}", "pg_background|2.0", "pg_trgm|1.6"):
        require(line in lines, f"{relative} lacks {line}")
    return lines


def server(pair: Pair) -> list[str]:
    lines = versions(pair)
    # the probe's report has no collation; the database drill prints every database's row
    log = pair.own("database.log")
    collations = {line.split("|")[1] for line in pair.read(log).splitlines() if line.startswith("nexus|")}
    claims.cluster_settings(main(pair), "on" if "on" in lines else "off" if "off" in lines else "not reported",
                            ", ".join(sorted(collations)) or "not reported")
    return [main(pair), log]


def index_rows(where: str, rows: list[str], database: str) -> list[list[str]]:
    split = [row.split("|") for row in rows]
    require(all(len(row) == 10 for row in split), f"{where} is not an index inventory")
    claims.indexes_sound(where, [claims.Index(row[0], row[5], row[7] == "t", row[8] != "f" or "bpchar" in row[6],
                                              row[9] != "f") for row in split], database)
    return split


def fixture_plans(where: str, record: dict) -> None:
    for name, scan in (("fixture_v", "Index Scan using fixture_v"), ("fixture_t", "Bitmap Index Scan on fixture_t")):
        found = record[name]
        claims.indexed_after_restore(f"{where}: {name}", found["plan"], scan, found["indexed"], found["exact"])


def recovery(pair: Pair) -> list[str]:
    relative = main(pair)
    record = pair.json(relative)
    recovered, before = record["recovery"]["recovered"], record["search"]
    identity = recovered["identity_corpus_version"].splitlines()
    require(record["recovery"]["cold_restart"] is True and len(identity) == 3 and identity[1].startswith("5000|")
            and identity[2] == pair.row.vector, f"{relative} did not restart cold on the corpus")
    claims.rows_recovered(relative, before["identity_corpus_version"], recovered["identity_corpus_version"])
    fixture_plans(f"{relative} recovered", recovered)
    index_rows(f"{relative} inventory", record["indexes"]["inventory"], "nexus")
    return [relative]


def backup(pair: Pair) -> list[str]:
    relative, record = keyed(pair, "backup1.json")
    claims.backup_verified(relative, record["verify"])
    claims.rows_recovered(relative, record["before"], record["restored"])
    return [relative]


def databases(pair: Pair) -> list[str]:
    relative, record = keyed(pair, "backup1.json")
    claims.databases_present(relative, [name for name in DATABASES if record["inventory"].get(name)])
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
        files.has_line(relative, pair.clean(relative), files.UPGRADED_WORKER[1], "the compatibility line")
    return used


def loaded(pair: Pair) -> list[str]:
    relative, modules = report(pair, "modules")
    claims.loaded_digests(f"{relative} modules.loaded", modules["loaded"], pair.row.loaded)
    return [relative]


def probe_backend(pair: Pair) -> int:
    return int(report(pair, "modules")[1]["backend_pid"])


def modules_log(pair: Pair) -> list[str]:
    """``paths`` names the recorded modules; ``mapped`` lists everything the probe's backend had mapped."""
    relative, modules = report(pair, "modules")
    require(bool(modules.get("mapped")), f"{relative} lists no mapped files of the probe's backend")
    paths, pids = pair.listing(relative, [*modules["paths"].values(), *modules["mapped"]])
    claims.own_backend(relative, claims.Measurement(probe_backend(pair), paths, pids), {})
    pair.mapped(relative, paths, "postgres", list(pair.row.loaded), modules.get("shipped", {}))
    require(str(modules["worker"]) == "42", f"{relative}: the background worker did not answer")
    if pair.nineteen:
        require(modules["amcheck"].startswith("gin_index_check passed"), f"{relative} lacks gin_index_check passed")
    versions(pair)
    return [relative]


def workers(pair: Pair) -> tuple[str, dict]:
    relative, recovered = report(pair, "recovery")
    return relative, recovered["workers"]


def late_row(row: list) -> claims.LateRow:
    """A migration report row: ``[run, completed_at or pending, chunks, three counts, rows or empty]``."""
    return claims.LateRow(row[1] == "pending", tuple(count or "0" for count in row[3:7]))


def passed(pair: Pair, *tasks: str) -> str:
    """The extra19 run's log says each task passed. A task that raised prints a traceback instead, and its
    failure key can be empty (``str`` of a bare assert)."""
    log = pair.top(f"{pair.key}-worker.log")
    text = pair.clean(log)
    for task in tasks:
        files.has_line(log, text, rf"^{task} passed$", f"{task} passed")
    return log


def worker(pair: Pair) -> list[str]:
    relative, found = workers(pair)
    claims.no_failures(f"{relative} recovery.workers", found, FAULT_FAILURES)
    for kind, state in (("cookie", "55000"), ("missing", "42704")):
        require(found[kind]["state"] == state, f"{relative}: the {kind} fault raised {found[kind]['state']}")
        claims.finished(f"{relative} {kind}", found[kind]["before"], found[kind]["resume"], found[kind]["replay"])
        retried = found[f"arm-{kind}"]
        require(f"sqlstate={state}" in retried["retry"], f"{relative}: no automatic retry after the {kind} fault")
        claims.finished(f"{relative} arm-{kind}", retried["initial"], retried["after"])
    return [relative, passed(pair, "cookie", "missing")]


def late(pair: Pair) -> list[str]:
    relative, record = supplement(pair, "ws1")
    found = record["workers"]["late"]
    require(found["state"] == "55000" and found["overlap"]["state"] == "57014" and bool(found["commit"]),
            f"{relative}: the overlapping call did not time out behind the late worker")
    claims.late_rows(f"{relative} late", [late_row(found[name]) for name in
                                          ("initial", "after_retry", "before", "resume", "replay")])
    claims.finished(f"{relative} late", found["initial"], found["resume"], found["replay"])
    return [relative]


def pause(pair: Pair) -> list[str]:
    relative, record = paused(pair)
    found = record["pause"]
    require(found["state"] == "55000" and found["overlap"]["state"] == "57014" and "is paused" in found["success"]
            and str(found["held"]) == "1" and str(found["move_pending"]) == "1" and found["no_call"] is True
            and bool(found["commit"]) and found["writes"] == "4|4" and found["boundaries"] == "5|4|4"
            and found["after_success"] == found["before_release"],
            f"{relative}: the paused run did not stay blocked behind the late worker")
    claims.late_rows(f"{relative} pause", [late_row(found[name]) for name in
                                           ("initial", "after_success", "after_exit", "final", "replay")])
    claims.finished(f"{relative} pause", found["initial"], found["final"], found["replay"])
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
        claims.finished(f"{relative} {kind}", found["before"], found["resume"], found["replay"])
    return [relative]


def unknown(pair: Pair) -> list[str]:
    started, record = keyed(pair, "startup.json")
    claims.pid_matches(started, record["pid_matches"])
    relative, found = workers(pair)
    claims.no_failures(f"{relative} recovery.workers", found, UNKNOWN_FAILURES)
    claims.unknown_blocked(relative, found["unknown"][0]["id"], found.get("unknown_calls"),
                           found.get("unknown_writes"))
    after = found.get("unknown_after") or [None, "pending", None, None, None, None, None]
    claims.resumed_four_rows(f"{relative} unknown_after", after[1] != "pending", int(after[6] or 0))
    return [started, relative, passed(pair, "unknown", "engine_late")]


def tenant(pair: Pair) -> list[str]:
    relative, service = report(pair, "service")
    found = service["tenant"]
    claims.tenant_isolation(relative, found["memory_isolated"], found["restricted_delete"] == 409,
                            found["dangling_insert"])
    for line in ("shared stamp present but reap refused", "last reference gone, reap allowed with zero grace"):
        require(line in found["shared_chunk"].splitlines(), f"{relative} lacks {line!r}")
    other, record = supplement(pair, "hs1")
    require("42501" in record["rls_and_grace"], f"{other}: a cross-tenant insert was not refused")
    return [relative, other]


def pool_requests(pair: Pair) -> str:
    relative, record = supplement(pair, "hs1")
    rows = record["pool"]
    require([row["method"] for row in rows] == ["GET", "POST"], f"{relative}: the pool made no read and write")
    ended = [row["terminated"] for row in rows]
    claims.first_call_reconnects(
        relative, [row["attempt"] for row in rows],
        all(found and all(t.endswith("|t") for t in found) for found in ended),
        all(row["status"] == 200 and row["new"]
            and not set(row["new"]) & {t.split("|")[0] for t in row["terminated"]} for row in rows))
    require(all(row["self"] == row["tenant"] + ("-modified" if row["method"] == "POST" else "")
                and row["other"] != row["tenant"] for row in rows),
            f"{relative}: a write after pool loss was not the one visible write")
    return relative


def pool(pair: Pair) -> list[str]:
    return [pool_requests(pair)]


def search_modes(pair: Pair) -> list[str]:
    reconnect = pool_requests(pair)
    relative, record = supplement(pair, "ss1")
    found = {f"{mode} {case}": record.get(mode, {}).get(case) for mode in MODES for case in CASES}
    claims.recall_over_queries(relative, {label: None if case is None else
                                          claims.Recall(case.get("queries"), case.get("recall"))
                                          for label, case in found.items()}, list(found))
    for mode in MODES:
        claims.sparse_statements(f"{relative} {mode} sparse", record[mode]["sparse"].get("statements"))
    return [reconnect, relative]


def selective(pair: Pair) -> list[str]:
    """``ss2``: the threshold case again at a selective distance, a run of its own."""
    relative, record = supplement(pair, "ss2")
    found = {f"{mode} selective threshold": record.get(mode, {}).get("threshold") for mode in MODES}
    claims.recall_over_queries(relative, {label: None if case is None else
                                          claims.Recall(case.get("queries"), case.get("recall"))
                                          for label, case in found.items()}, list(found))
    return [relative]


def dangling(pair: Pair) -> list[str]:
    relative, record = supplement(pair, "hs1")
    status, body, control = record["dangling"]
    claims.dangling_rolled_back(relative, "23503" if "23503" in body else body, status == 409, control == 200)
    return [relative]


def quarantine(pair: Pair) -> list[str]:
    relative, record = supplement(pair, "hs1")
    require(record["quarantine"] == "quarantine\n0", f"{relative}: a quarantined chunk was reapable")
    return [relative]


@functools.lru_cache(maxsize=8)
def _member(archive: Path, digest: str) -> str:
    """The executable's digest, decompressed once per archive; ``digest`` keys the cache."""
    with tarfile.open(archive, "r:xz") as members:
        return "sha256:" + hashlib.sha256(members.extractfile("nexus-service.exe").read()).hexdigest()


def executable(root: Path, arch: str, assets: dict[str, str]) -> str:
    """The digest of ``nexus-service.exe`` in the release's engine asset, which is what a boot has to run."""
    name = engine_asset(arch)
    archive = root / arch / "assets" / name
    digest = "sha256:" + files.sha(archive) if archive.is_file() else None
    require(digest == assets[name], f"the engine asset {name} is missing or not the release's")
    return _member(archive, digest)


def engine_loaded(pair: Pair) -> list[str]:
    relative, service = report(pair, "service")
    claims.booted_engine(relative, service["archive"], pair.row.engine)
    running = pair.executable()
    claims.booted_engine(relative, service["executable"], running,
                         f": the executable is not the one in {engine_asset(pair.arch)}")
    for boot in ("boot1", "boot2", "boot3"):
        found = service[boot]
        claims.booted(f"{relative} {boot}", claims.Boot(service["executable"], found["version"]["release_version"],
                                                        found.get("pid")), running, pair.row.release)
    return [relative]


def indexes(pair: Pair) -> list[str]:
    relative, record = report(pair, "indexes")
    rows = index_rows(f"{relative} inventory", record["inventory"], "nexus")
    methods = [row[5] for row in rows]
    claims.census(relative, methods)
    used = [relative]
    if pair.nineteen:  # gin_index_check exists from 19; probe.py records the flag false before it
        require(record["fixture_gin_check"] is True, f"{relative}: the fixture GIN check failed")
        others, backed = keyed(pair, "backup1.json")
        for database in ("postgres", "template1"):
            rows += index_rows(f"{others} {database}", backed["inventory"][database], database)
        inventoried = [(row[0], row[1], row[3]) for row in rows if row[5] == "gin"]
        claims.gin_checked(relative, record["gin_checked"], inventoried)
        used.append(others)
    fixture_plans(f"{relative} recovered", pair.json(relative)["recovery"]["recovered"])
    return used


def phases(pair: Pair) -> tuple[str, dict]:
    relative, search = report(pair, "search")
    return relative, search["sql"]


def cases(pair: Pair) -> list[str]:
    relative, sql = phases(pair)
    for stage, phase in PHASES.items():
        found = sql.get(phase, {})
        results = found.get("cohorts", {})
        claims.recall_over_queries(
            f"{relative} {stage}", {case: claims.Recall(len(results[case].get("ms", ())),
                                                        results[case].get("recall_mean"))
                                    if case in results else None for case in SEARCH_CASES}, SEARCH_CASES)
        for case in SEARCH_CASES:
            where = f"{relative} {stage} {case}"
            require("Index Scan using arm_probe" in results[case].get("plan", ""), f"{where} did not use the index")
            claims.harness_budget(where, results[case].get("budget_met"))
            claims.search_latency(where, results[case]["ms"])
        claims.backend_peak(f"{relative} {stage}", found.get("peak_rss"), found.get("peak_source"), pair.arch)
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
    claims.partition_off(relative, service.get("partition"))
    pair.ordered = json.loads(text)["ordered"]
    return [relative]


def cohorts(pair: Pair) -> list[str]:
    relative, record = supplement(pair, "hs1")
    cohort(pair, relative, record["cohorts"])
    return [relative]


def explain(stage: str):
    def check(pair: Pair) -> list[str]:
        relative, sql = phases(pair)
        for found in sql[PHASES[stage]]["cohorts"].values():
            pair.check(f"{stage}.explain", relative, found["plan"])
        return [relative]
    return check


def run_log(name: str):
    return lambda pair: pair.top(name.replace("{key}", pair.key))


def _run(name: str, log: str | None = None, *, boots: bool = True) -> Run:
    return Run(modules=own_record(name), log=run_log(log or f"{name}.log"),
               engine=booted_run(name) if boots else None)


# drill_host.py runs each drill on a cluster of its own. An engine drill records the engine it booted; the pool
# drill's records are the plain ``drills`` run's. Windows has no worker drill.
ENGINE_DRILLS = ("database", "exit", "busy", "archive", "finish", "contracts", "grace", "audit-move")
PLAIN_DRILLS = ("indexes", "recovery", "baseline", "align")
# Each engine drill's own log, which names every boot's engine and backend peaks. audit-move.log is the upgrade's
# transcript; that drill's cluster logs to audit-move-run.log.
ENGINE_LOGS = {drill: f"{drill}-run.log" if drill == "audit-move" else f"{drill}.log" for drill in ENGINE_DRILLS}


def engine_log(name: str):
    def check(pair: Pair) -> None:
        relative = pair.own(name)
        claims.engine_log(relative, pair.clean(relative), pair.executable(), pair.arch)
    return check


def drills_log(pair: Pair) -> str:
    return pair.own("drills.log")


def _drill(drill: str) -> Run:
    name = f"drills-{drill}"
    return Run(modules=own_record(name), log=drills_log, engine=booted_run(name) if drill in ENGINE_DRILLS else None,
               memory=engine_log(ENGINE_LOGS[drill]) if drill in ENGINE_LOGS else None,
               nineteen_only=drill == "audit-move")


RUNS = {
    "database": Run(modules=probed, log=run_log("database.log")),
    # service.py also names the executable on disk in its report, which the claim engine.loaded reads.
    "service": _run("service"),
    "startup": _run("startup", boots=False),
    "backup": _run("backup", "backup1.log", boots=False),
    "hs1": _run("hs1"),
    "ws1": _run("ws1"),
    "ss1": _run("ss1"),
    "ss2": _run("ss2"),
    "pause": _run("pause", "pause/{key}-pause.log"),
    "extra19": _run("extra19", "{key}-worker.log"),
    "drills": Run(modules=own_record("drills"), log=drills_log, engine=booted_run("drills"),
                  memory=engine_log("pool.log")),
    **{f"drills-{drill}": _drill(drill) for drill in ENGINE_DRILLS + PLAIN_DRILLS},
}


def drill_file(name: str, drill: str) -> tuple[str, Check]:
    return own_file(name, f"drills-{drill}")


LAYOUT = Layout(
    directory=lambda arch, full, vector: f"{arch}/{full}-{vector}",
    rules=claims.windows_rules(),
    listed=listed,
    executable=executable,
    bundle_tail=lambda pair: f"\\{pair.key}\\relocated\\bundle\\",
    path_key=str.lower,
    probe=probe_backend,
    runs=RUNS,
    claims={
        "database.log": (("database", server), drill_file("database.log", "database")),
        "recovery.log": (("database", recovery), drill_file("recovery.log", "recovery")),
        "backup.log": (("backup", backup),),
        "databases.txt": (("backup", databases),),
        "audit-move.log": (("drills-audit-move", audit_move), ("database", upgrade)),
        "loaded.json": (("database", loaded),),
        "modules.log": (("database", modules_log),),
        "align.log": (("drills-align", align_log),),
        "worker.log": (("extra19", worker),),
        "exit.log": (drill_file("exit.log", "exit"),),
        "late.log": (("ws1", late),),
        "pause.log": (("pause", pause),),
        "success.log": (("pause", success),),
        "sibling.log": (("ws1", sibling),),
        "busy.log": (drill_file("busy.log", "busy"),),
        "archive.log": (drill_file("archive.log", "archive"),),
        "finish.log": (drill_file("finish.log", "finish"),),
        "unknown.log": (("startup", unknown),),
        "contracts.log": (("service", tenant), drill_file("contracts.log", "contracts")),
        "pool.log": (("hs1", pool), own_file("pool.log")),
        "supplement.log": (("ss1", search_modes), ("ss2", selective)),
        "dangling.log": (("hs1", dangling),),
        "grace.log": (("hs1", quarantine), drill_file("grace.log", "grace")),
        "engine.loaded": (("service", engine_loaded),),
        "indexes.log": (("database", indexes), drill_file("indexes.log", "indexes")),
        "nexus.csv": (("backup", csv("nexus")),),
        "postgres.csv": (("backup", csv("postgres")),),
        "template1.csv": (("backup", csv("template1")),),
        "cases.log": (("database", cases), ("drills-baseline", baseline_exact)),
        "http.log": (("service", http),),
        "cohort.log": (("hs1", cohorts),),
        "initial.explain": (("database", explain("initial")),),
        "changed.explain": (("database", explain("changed")),),
        "rebuilt.explain": (("database", explain("rebuilt")),),
        "cell.json": (cell("cell.json"),),
        "plans.txt": (cell("plans.txt"),),
    },
)
