# SPDX-License-Identifier: AGPL-3.0-or-later
"""One refusing edit for every rule of the native evidence reader, per platform (nexus-qouqu.1.24, RDR-272).

Each case starts from a record that passes, makes one edit, and requires the gap to name both the claim (or
run) that refused it and what it said. A rule with no case here is a rule nothing holds: the code review of
2fd3bede3a found 103 of 144 neutralised rules with every test green.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable

import pytest

import engine_qualification_evidence as contents
from tests.scripts._q4_native_tree import (
    MAC,
    MAC_ENGINE_DRILLS,
    MAC_PLAIN_DRILLS,
    WINDOWS,
    NativeTree,
)

PAIR, KEY = "19/1.0.0", "19.0-1.0.0"
Edit = Callable[[NativeTree], None]


def at(tree: NativeTree, where: str) -> str:
    """``p:`` a file of the 19 pair's directory, ``a:`` of the platform, ``c:`` of the pair's cell."""
    kind, name = where.split(":", 1)
    if kind == "p":
        return tree.pair_path(PAIR, name)
    return f"{tree.arch}/{name}" if kind == "a" else f"hnsw-matrix/results/cell-19.0-1.0.0/{name}"


def sub(where: str, old: str, new: str, count: int = 1) -> Edit:
    def apply(tree: NativeTree) -> None:
        path = tree.root / at(tree, where)
        text = path.read_text()
        assert old in text, (where, old)
        path.write_text(text.replace(old, new, count if count else -1))
        tree.pin()
    return apply


def drop(where: str, pattern: str) -> Edit:
    return lambda tree: tree.drop_lines(at(tree, where), pattern)


def add(where: str, line: str) -> Edit:
    def apply(tree: NativeTree) -> None:
        path = tree.root / at(tree, where)
        path.write_text(path.read_text() + line + "\n")
        tree.pin()
    return apply


def write(where: str, text: str) -> Edit:
    def apply(tree: NativeTree) -> None:
        tree.write(at(tree, where), text)
        tree.pin()
    return apply


def gone(where: str) -> Edit:
    return lambda tree: tree.remove(at(tree, where))


def copied(source: str, to: str) -> Edit:
    def apply(tree: NativeTree) -> None:
        tree.write(at(tree, to), (tree.root / at(tree, source)).read_text())
        tree.pin()
    return apply


def js(where: str, change: Callable[[dict], object]) -> Edit:
    return lambda tree: tree.edit_json(at(tree, where), change)


def parts(path: str) -> list[str | int]:
    """A dotted path's keys; a number indexes a list. The pair key and a ``.py_failure`` name hold dots."""
    head = [KEY] if path.startswith(KEY) else []
    rest = path[len(KEY) + 1:] if head else path
    return head + [int(part) if part.isdigit() else part for part in re.split(r"\.(?!py_)", rest)]


def key(where: str, path: str, value: object) -> Edit:
    """Set the ``.``-separated ``path`` of a JSON file; a number indexes a list."""
    def change(doc: object) -> None:
        *parents, last = parts(path)
        for part in parents:
            doc = doc[part]
        doc[last] = value
    return lambda tree: tree.edit_json(at(tree, where), change)


def cut(where: str, path: str) -> Edit:
    def change(doc: object) -> None:
        *parents, last = parts(path)
        for part in parents:
            doc = doc[part]
        del doc[last]
    return lambda tree: tree.edit_json(at(tree, where), change)


def both(*edits: Edit) -> Edit:
    def apply(tree: NativeTree) -> None:
        for edit in edits:
            edit(tree)
    return apply


def cell_edit(change: Callable[[dict], object]) -> Edit:
    def apply(tree: NativeTree) -> None:
        path = tree.root / at(tree, "c:cell.json")
        cell = json.loads(path.read_text())
        change(cell)
        path.write_text(json.dumps(cell, indent=1) + "\n")
        tree.doc[tree.arch][PAIR]["matrix"] = contents.files.matrix_summary(cell)
        tree.pin()
    return apply


# (id, edit, the claim or run that has to refuse, what it says: one of these if several)
Case = tuple[str, Edit, str, "str | tuple[str, ...]"]


def run_cases(runs: tuple[str, ...], engines: tuple[str, ...]) -> list[Case]:
    """What every run's own files are held to."""
    cases: list[Case] = []
    for run in runs:
        record = f"p:{run}-loaded.json"
        cases += [
            (f"{run}-bare", write(record, '{"vector": "sha256:0"}\n'), f"{run} run",
             "restates digests without the backend"),
            (f"{run}-no-listing", key(record, "mapped", []), f"{run} run", "restates digests without the backend"),
            (f"{run}-digest", key(record, "loaded.vector", "sha256:" + "0" * 64), f"{run} run",
             "differs from the recorded module digests"),
        ]
    for run in engines:
        record = f"p:{run}-service.json"
        cases += [
            (f"{run}-engine", key(record, "engine", "sha256:" + "0" * 64), f"{run} run", "booted another engine"),
            (f"{run}-release", key(record, "release_version", "1.0.3"), f"{run} run", "is not release 1.0.4"),
            (f"{run}-no-release", cut(record, "release_version"), f"{run} run", "is not release 1.0.4"),
            (f"{run}-no-pid", cut(record, "pid"), f"{run} run", "records no booted engine process"),
        ]
    return cases


def align_cases(separator: str, suffix: str) -> list[Case]:
    """align.log: the pg_background half of the signed module claim, on the bundle's own library."""
    log, library = "p:align.log", f"pg_background{suffix}"
    moved = sub(log, f"bundle{separator}lib{separator}postgresql{separator}{library}",
                f"other{separator}lib{separator}postgresql{separator}{library}")
    second = sub(log, "7002|signed_audit_check2", "7001|signed_audit_check2")
    return [
        ("align-failure", add(log, "Traceback (most recent call last):"), "align.log", "reports a failure"),
        ("align-unmapped", drop(log, re.escape(library) + "$" if separator == "\\" else f"/{library}$"), "align.log",
         "maps no pg_background from a bundle"),
        ("align-outside", moved, "align.log", "pg_background is mapped outside the run's bundle"),
        ("align-one-backend", second, "align.log", "lacks the two trials of the worker"),
        ("align-one-trial", drop(log, "signed_audit_check1"), "align.log", "lacks the two trials of the worker"),
        ("align-digest", drop(log, "  bundle/lib/postgresql/pg_background"), "align.log",
         "lacks the recorded pg_background digest"),
    ]


# -- mac-arm64 ------------------------------------------------------------------------------------------------
LSOF = "postgres 7002 h  txt  REG  1,28 100 101 "
MAC_BUNDLE = f"/Volumes/eq/mac-arm64/{KEY}/bundle"
SEARCH = "p:sql-search.json"
CASE = "initial-strict_order.all"


def second_backend_lacks_the_library(tree: NativeTree) -> None:
    path = tree.root / tree.pair_path(PAIR, "align.log")
    first, mark, second = path.read_text().partition("7002|signed_audit_check2")
    path.write_text(first + mark + "".join(line for line in second.splitlines(keepends=True)
                                           if not line.endswith("/pg_background.dylib\n")))
    tree.pin()


MAC_CASES: list[Case] = [
    *run_cases(("main", "cohorts", "supp", "writes", "paused", "startup", "sibling", "drills"),
               ("cohorts", "supp", "writes", "paused", "drills")),
    *align_cases("/", ".dylib"),
    ("align-second-lacks", second_backend_lacks_the_library, "align.log", "lacks the pg_background mapping"),
    ("align-anothers-lines", sub("p:align.log", "postgres 7002 ", "postgres 7001 "), "align.log", "is another's"),
    ("align-unknown", add("p:align.log", LSOF + "/opt/homebrew/lib/evil.dylib"), "align.log",
     "unknown loaded module"),
    ("align-deleted", add("p:align.log", LSOF + "/usr/lib/x.dylib (deleted)"), "align.log", "maps a deleted file"),
    ("run-pid-copy", key("p:cohorts-loaded.json", "pid", 90_000), "cohorts run", ("restates digests", "another process")),
    ("run-listing-anothers", sub("p:supp-loaded.json", "postgres 90002 ", "postgres 1 "), "supp run",
     "the listing is another process's"),
    ("run-listing-line", sub("p:supp-loaded.json", "  txt  REG", "  mem  REG"), "supp run", "not a mapped file"),
    ("run-module-missing", js("p:writes-loaded.json", lambda doc: doc["mapped"].pop(1)), "writes run",
     "lacks a mapping for"),
    ("database-failure", add("p:database.txt", "Traceback (most recent call last):"), "database.log",
     "reports a failure"),
    ("database-fields", sub("p:database.txt", "|on|C", "|on"), "database.log", "is for another pair"),
    ("database-pair", sub("p:database.txt", "19.0|1.0.0|", "18.0|1.0.0|"), "database.log", "is for another pair"),
    ("checksums", sub("p:database.txt", "|on|C", "|off|C"), "database.log", "data checksums are off"),
    ("collation", sub("p:database.txt", "|on|C", "|on|en_US"), "database.log", "the collation is en_US"),
    ("database-drill", drop("p:database.log", "^on$"), "database.log", "lacks"),
    ("verify", key("p:recovery.json", "verified", "failed"), "backup.log", "did not verify"),
    ("verify-recovery", key("p:recovery.json", "verified", "failed"), "database recovery.log", "did not verify"),
    ("source", both(key("p:recovery.json", "source", "x"), key("p:recovery.json", "restored", "x")), "recovery.log",
     "records no source rows"),
    ("restored", key("p:recovery.json", "restored", "1380|" + "0" * 32 + "\n1"), "recovery.log",
     "differ from the source's"),
    ("recovery-drill", drop("p:recovery.log", "migrated_text"), "recovery.log", "lacks"),
    ("tsv-columns", sub("p:indexes.tsv", "|t|f|f", "|t|f"), "nexus.csv", "is not an index inventory"),
    ("tsv-empty", write("p:template1.tsv", "\n"), "template1.csv", "lists no index"),
    ("tsv-database", sub("p:postgres.tsv", "postgres|", "nexus|"), "postgres.csv", "lists another database"),
    ("tsv-invalid", sub("p:indexes.tsv", "|t|f|f", "|f|f|f"), "nexus.csv", "reports an invalid index"),
    ("tsv-bpchar", sub("p:indexes.tsv", "|t|f|f", "|t|t|f"), "nexus.csv", "has a bpchar index"),
    ("tsv-bpchar-opclass", sub("p:indexes.tsv", "int4_ops", "bpchar_ops"), "nexus.csv", "has a bpchar index"),
    ("tsv-collation", sub("p:indexes.tsv", "|t|f|f", "|t|f|t"), "nexus.csv", "a collation of another version"),
    ("databases-invalid", sub("p:postgres.tsv", "|t|f|f", "|f|f|f"), "databases.txt", "reports an invalid index"),
    ("upgrade", drop("p:upgrade.log", "compatible"), "database audit-move.log", "compatibility"),
    ("upgrade-failure", add("p:upgrade.log", "FAIL"), "database audit-move.log", "reports a failure"),
    ("move-42", drop("a:audit-move.log", "^42$"), "audit-move.log", "pass marker"),
    ("move-compatible", drop("a:audit-move.log", "compatible"), "audit-move.log", "pass marker"),
    ("move-failure", add("a:audit-move.log", "FAIL"), "audit-move.log", "reports a failure"),
    ("probe-digest", key("p:modules.json", "loaded.vector", "sha256:" + "0" * 64), "loaded.json",
     "differs from the recorded module digests"),
    ("probe-backend", sub("p:modules.json", "84972|1|1|0", "1|1|1|0"), "modules.log", "another process's"),
    ("probe-line", sub("p:modules.json", "  txt  REG", "  mem  REG"), "modules.log", "not a mapped file"),
    ("probe-empty", key("p:modules.json", "mapped", []), "modules.log", "restates digests without the backend"),
    ("probe-missing", js("p:modules.json", lambda doc: doc["mapped"].pop(1)), "modules.log", "lacks a mapping for"),
    ("probe-deleted", js("p:modules.json", lambda doc: doc["mapped"].append(
        "postgres 84972 h  txt  REG  1,28 100 101 /usr/lib/y (deleted)")), "modules.log", "maps a deleted file"),
    ("probe-unknown", js("p:modules.json", lambda doc: doc["mapped"].append(
        f"postgres 84972 h  txt  REG  1,28 100 101 {MAC_BUNDLE}/lib/postgresql/evil.dylib")), "modules.log",
     "unknown loaded module"),
    ("probe-two-bundles", js("p:modules.json", lambda doc: doc["mapped"].append(
        "postgres 84972 h  txt  REG  1,28 100 101 /elsewhere/bundle/bin/postgres")), "modules.log", "or several"),
    ("amcheck", sub("p:modules.json", "gin_index_check passed", "skipped"), "modules.log",
     "lacks gin_index_check passed"),
    ("version-line", sub("p:database.txt", "PostgreSQL 19.0 ", "PostgreSQL 19.9 "), "modules.log", "version 19.0"),
    ("vector-line", drop("p:database.txt", "^vector\\|"), "modules.log", "vector 1.0.0"),
    ("pg_background-line", drop("p:database.txt", "^pg_background\\|"), "modules.log", "pg_background 2.0"),
    ("pg_trgm-line", drop("p:database.txt", "^pg_trgm\\|"), "modules.log", "pg_trgm 1.6"),
    ("fault-failure", add("p:faultc3d4-out", "Traceback (most recent call last):"), "worker.log",
     "reports a failure"),
    ("fault-cookie", drop("p:faultc3d4-out", "fixed cookie replay"), "worker.log", "fixed cookie replay PASS"),
    ("fault-missing", drop("p:faultc3d4-out", "fixed missing replay"), "worker.log", "fixed missing replay PASS"),
    ("fault-drill", drop("p:worker.log", "service automatic retry"), "worker.log", "lacks"),
    ("exit-drill", drop("p:exit.log", "exactly-once"), "exit.log", "lacks"),
    ("busy-drill", drop("p:busy.log", "PgSleep"), "busy.log", "lacks"),
    ("archive-drill", drop("p:archive.log", "resumed"), "archive.log", "lacks"),
    ("finish-drill", drop("p:finish.log", "investigate"), "finish.log", "lacks"),
    ("late-marker", drop("p:latee5f6-out", "finalize PASS"), "late.log", "lacks"),
    ("late-rows", sub("p:latee5f6-out", "late-commit|t|3|3|3|3", "late-commit|t|3|3|3|2"), "late.log",
     "late-commit rows differ"),
    ("late-two-files", write("p:late0000-out", "x\n"), "late.log", "names 2 listed files"),
    ("pause-marker", drop("p:paused-out", "overlap returned"), "pause.log", "lacks"),
    ("success-marker", write("p:paused-success.log", "NOTICE:  resumed\n"), "success.log", "lacks"),
    ("sibling-marker", drop("p:sibling.txt", "fixed cookie"), "sibling.log", "lacks"),
    ("grace-marker", drop("p:triggersa1b2-out", "grace and quarantine"), "grace.log", "lacks"),
    ("pids", sub("p:startup.json", "7|1007|1007", "7|1007|1"), "unknown.log", "100 worker PID matches"),
    ("pids-count", js("p:startup.json", lambda doc: doc["pid_matches"].pop()), "unknown.log", "100 worker PID"),
    ("unknown-block", key("p:supp-masked.json", "blocked.0.id", "data-move:other"), "unknown.log", "did not block"),
    ("unknown-called", key("p:supp-masked.json", "calls", 1), "unknown.log", "did not block"),
    ("unknown-wrote", key("p:supp-masked.json", "writes", 1), "unknown.log", "did not block"),
    ("unknown-resumed", key("p:supp-after.json", "resumed", False), "unknown.log", "did not resume"),
    ("unknown-rows", key("p:supp-after.json", "count", 3), "unknown.log", "did not resume"),
    ("unknown-no-call", key("p:supp-after.json", "calls", []), "unknown.log", "not the unknown worker's"),
    ("unknown-other-call", key("p:supp-after.json", "calls", ["label=late "]), "unknown.log", "not the unknown"),
    ("tenant-isolated", key("p:tenant.json", "isolated", False), "contracts.log", "did not hold"),
    ("tenant-restrict", key("p:tenant.json", "restrict409.sqlstate", "0"), "contracts.log", "did not hold"),
    ("tenant-dangling", key("p:tenant.json", "dangling", "0"), "contracts.log", "dangling insert 23503"),
    ("tenant-denied", key("p:tenant.json", "denied", 200), "contracts.log", "tenant isolation did not hold"),
    ("tenant-empty", key("p:tenant.json", "empty", False), "contracts.log", "tenant isolation did not hold"),
    ("tenant-rls", key("p:tenant.json", "rls", "f|f"), "contracts.log", "tenant isolation did not hold"),
    ("triggers-failure", add("p:triggersa1b2-out", "FAIL"), "contracts.log", "reports a failure"),
    ("trigger-pass", drop("p:triggersa1b2-out", "trigger PASS"), "contracts.log", "trigger PASS"),
    ("scope-pass", drop("p:triggersa1b2-out", "scope PASS"), "contracts.log", "scope PASS"),
    ("reconnect-attempt", key("p:reconnect.json", "attempt", 2), "pool.log", "after pool loss failed"),
    ("reconnect-terminated", key("p:reconnect.json", "terminated", "f"), "pool.log", "after pool loss failed"),
    ("reconnect-errors", key("p:reconnect.json", "errors", ["x"]), "pool.log", "after pool loss failed"),
    ("reconnect-after", key("p:reconnect.json", "after", "none"), "pool.log", "after pool loss failed"),
    ("reconnect-supplement", key("p:reconnect.json", "attempt", 2), "supplement.log", "after pool loss failed"),
    ("writes-effects", js("p:writes.json", lambda doc: doc["effects"].pop()), "pool.log", "exactly once"),
    ("writes-killed", key("p:writes.json", "killed.ping", 0), "pool.log", "exactly once"),
    ("pool-drill", drop("p:pool.log", "one visible write"), "pool.log", "lacks"),
    ("supp-case", cut(SEARCH, "rebuilt-off.sparse"), "supplement.log", "no rebuilt-off sparse case"),
    ("supp-queries", key(SEARCH, "rebuilt-off.sparse.queries", 1), "supplement.log", "ran 1 queries, not 12"),
    ("supp-recall", key(SEARCH, "rebuilt-off.sparse.recall", 0.9), "supplement.log", "recall is 0.9"),
    ("dangling-state", key("p:supp-dangling.json", "failed409.sqlstate", "0"), "dangling.log", "did not roll back"),
    ("dangling-rollback", key("p:supp-dangling.json", "rollback", False), "dangling.log", "did not roll back"),
    ("dangling-control", key("p:supp-dangling.json", "succeeded200.ok", False), "dangling.log", "did not roll back"),
    ("engine-candidate", sub("p:engine-mapped.txt", "/candidate", "/other"), "engine.loaded",
     "lists no running candidate"),
    ("engine-digest", sub("p:engine-mapped.txt", "sha256:", "sha256:0"), "engine.loaded", "is not the row's engine"),
    ("engine-record", key("p:service.json", "engine", "sha256:" + "0" * 64), "engine.loaded", "booted another"),
    ("engine-release", key("p:service.json", "version", "1.0.3"), "engine.loaded", "is not release 1.0.4"),
    ("engine-pid", cut("p:service.json", "pid"), "engine.loaded", "records no booted engine process"),
    ("census-record", key("p:indexes.json", "btree", 2), "indexes.log", "is not the census of"),
    ("census-method", both(drop("p:indexes.tsv", "\\|hnsw\\|"), cut("p:indexes.json", "hnsw")), "indexes.log",
     "lacks the hnsw census"),
    ("gin-scan", drop("p:gin.txt", "diagnostic_gin"), "indexes.log", "the gin index scan"),
    ("gin-scan-failure", add("p:gin.txt", "FAIL"), "indexes.log", "reports a failure"),
    ("gin-check-failure", add("p:migrated-gin.txt", "FAIL"), "indexes.log", "reports a failure"),
    ("gin-unchecked", write("p:migrated-gin.txt", "\n"), "indexes.log", "0 of 1 GIN indexes checked"),
    ("gin-other-database", add("p:postgres.tsv", "postgres|public|t|g|f|gin|{array_ops}|t|f|f"), "indexes.log",
     "1 of 2 GIN indexes checked"),
    ("indexes-drill", drop("p:indexes.log", "migrated_text"), "indexes.log", "lacks"),
    ("case-recall", key(SEARCH, f"{CASE}.recall", 0.9), "cases.log", "all recall is 0.9"),
    ("case-queries", key(SEARCH, f"{CASE}.queries", 11), "cases.log", "ran 11 queries"),
    ("case-returned", key(SEARCH, f"{CASE}.returned", 119), "cases.log", "is incomplete"),
    ("case-samples", key(SEARCH, f"{CASE}.latencies", [1.0] * 11), "cases.log", "is incomplete"),
    ("case-latency", key(SEARCH, f"{CASE}.latencies", [60_000.0] * 12), "cases.log", "over the latency budget"),
    ("case-ps", key(SEARCH, f"{CASE}.peak_source", "ps"), "cases.log", "not the lifetime peak"),
    ("case-memory", key(SEARCH, f"{CASE}.peak_bytes", 600 * 1024**2), "cases.log", "over the memory budget"),
    ("case-no-memory", cut(SEARCH, f"{CASE}.peak_bytes"), "cases.log", "missing or over the memory budget"),
    ("reindexed-results", both(write("p:rebuilt.exact", "x\n"), write("p:baseline-rebuilt.exact", "x\n")),
     "cases.log", "differs from the results before the reindex"),
    ("baseline-results", write("p:baseline-initial.exact", "x\n"), "cases.log", "differs from the baseline run"),
    ("http-recall", sub("p:http-search.log", '"recall": 1.0', '"recall": 0.5'), "http.log", "lost recall"),
    ("cohort-short", drop("p:cohorts-cohort.jsonl", '"scope": "first"'), "cohort.log", "cohort run is incomplete"),
    ("plan-index", drop("p:initial-strict_order-all.plan", "arm_probe"), "initial.explain", "lacks"),
    ("changed-plan", drop("p:changed-strict_order-all.plan", "arm_probe"), "changed.explain", "lacks"),
    ("rebuilt-plan", drop("p:rebuilt-strict_order-all.plan", "Execution Time"), "rebuilt.explain", "lacks"),
    *((f"{stage}-filtered-index", drop(f"p:{stage}-strict_order-filtered.plan", "arm_probe"), f"{stage}.explain",
       "lacks") for stage in ("initial", "changed", "rebuilt")),
    ("filtered-plan", drop("p:initial-strict_order-filtered.plan", "cohort = 2"), "initial.explain",
     "lacks the cohort=2 filter"),
    ("auto-result", sub("p:worker.log", "automatic=done seen=1", "automatic=fail:boom seen=0"), "worker.log",
     "reports 'automatic=fail:boom seen=0'"),
    ("auto-unretried", sub("p:worker.log", "automatic=done seen=1", "automatic=done seen=0"), "worker.log",
     "beside its pass line"),
    ("auto-unprinted", drop("p:worker.log", "^automatic="), "worker.log", "lacks its 'automatic=' result line"),
    ("exit-status", sub("p:exit.log", "first status 1|0|0", "first status 0|1|0"), "exit.log",
     "reports 'first status 0|1|0'"),
    ("exit-before", sub("p:exit.log", "before|0|0|t", "before|1|1|t"), "exit.log", "reports 'before|1|1|t'"),
    ("exit-after", sub("p:exit.log", "after|4|4|t", "after|4|4|f"), "exit.log", "reports 'after|4|4|f'"),
    ("exit-twice", add("p:exit.log", "exactly-once|5"), "exit.log", "reports 'exactly-once|5'"),
    ("exit-calls", add("p:exit.log", "service CALLs before old worker exit=2"), "exit.log", "exit=2"),
    ("sibling-matched", sub("p:sibling.txt", "matched 46 5 boundaries 4 completed 4", "matched 46 5 boundaries 4 "
     "completed 3"), "sibling.log", "completed 3"),
    ("cell-memory-source", cell_edit(lambda cell: cell["off"].update(backend_peak_source="ps")), "cell.json",
     "not the lifetime peak"),
    ("cell-plans", write("c:plans.txt", "nothing\n"), "plans.txt", "lacks"),
]


# -- windows-x64 ----------------------------------------------------------------------------------------------
W_BUNDLE = rf"C:\build\hand\db2\{KEY}\relocated\bundle"
MAIN, BACKUP, STARTUP = f"a:{KEY}.json", "a:backup1.json", "a:startup.json"
HS1, WS1, SS1, SS2 = (f"a:supplement/{name}-{KEY}.json" for name in ("hs1", "ws1", "ss1", "ss2"))
PAUSE = f"a:pause/pause1-{KEY}.json"
ZERO = "sha256:" + "0" * 64
LATE_ROW = ["7", "pending", "4", "3", "3", "2", "3"]
W_SQL = "search.sql.original.cohorts.-1"


def unlisted(path: str, name: str) -> Edit:
    return js(MAIN, lambda doc: doc["modules"].update(
        {path: [line for line in doc["modules"][path] if not line.endswith(name)]}))


WINDOWS_CASES: list[Case] = [
    ("exit-status", sub("p:exit.log", "first status 1|0|0", "first status 0|1|0"), "exit.log",
     "reports 'first status 0|1|0'"),
    *run_cases(("service", "startup", "backup", "hs1", "ws1", "ss1", "ss2", "pause", "extra19", "drills"),
               ("hs1", "ws1", "ss1", "ss2", "pause", "extra19", "drills")),
    *align_cases("\\", ".dll"),
    ("align-unknown", add("p:align.log", r"C:\elsewhere\evil.dll"), "align.log", "unknown loaded module"),
    ("run-pid-copy", key("p:hs1-loaded.json", "pid", 1000), "hs1 run", "a copy"),
    ("run-listing-line", key("p:ss1-loaded.json", "mapped.0", "postgres.exe"), "ss1 run", "not a mapped file"),
    ("run-module-missing", js("p:ws1-loaded.json", lambda doc: doc["mapped"].pop(1)), "ws1 run",
     "lacks a mapping for"),
    ("probe-digest", key(MAIN, "modules.loaded.vector", ZERO), "loaded.json", "differs from the recorded"),
    ("probe-run-digest", key(MAIN, "modules.loaded.vector", ZERO), "database run", "differs from the recorded"),
    ("report-failure", key(MAIN, "service.task_failure", "Traceback"), "database run", "records task_failure"),
    ("probe-backend", key(MAIN, "modules.backend_pid", "0"), "modules.log", "restates digests without the backend"),
    ("probe-line", key(MAIN, "modules.mapped.0", "postgres.exe"), "modules.log", "not a mapped file"),
    ("probe-missing", both(cut(MAIN, "modules.paths.vector"), unlisted("mapped", "vector.dll")), "modules.log",
     "lacks a mapping for vector"),
    ("probe-worker", key(MAIN, "modules.worker", 0), "modules.log", "the background worker did not answer"),
    ("probe-amcheck", key(MAIN, "modules.amcheck", "not applicable"), "modules.log", "lacks gin_index_check"),
    ("probe-shipped", js(MAIN, lambda doc: doc["modules"]["mapped"].append(rf"{W_BUNDLE}\lib\postgresql\e.dll")),
     "modules.log", "unknown loaded module"),
    ("version-line", sub(MAIN, "PostgreSQL 19.0 ", "PostgreSQL 19.9 "), "modules.log", "is not version 19.0"),
    ("vector-line", sub(MAIN, r"vector|1.0.0\n", r"vector|9\n"), "database.log", "lacks vector|1.0.0"),
    ("pg_background-line", sub(MAIN, r"pg_background|2.0\n", ""), "database.log", "lacks pg_background|2.0"),
    ("pg_trgm-line", sub(MAIN, r"pg_trgm|1.6\n", ""), "database.log", "lacks pg_trgm|1.6"),
    ("checksums", sub(MAIN, r"\non\n", r"\noff\n"), "database.log", "data checksums are off"),
    ("database-drill", drop("p:database.log", "^on$"), "database.log", "lacks"),
    ("cold", key(MAIN, "recovery.cold_restart", False), "recovery.log", "did not restart cold"),
    ("identity-lines", key(MAIN, "recovery.recovered.identity_corpus_version", "a\n5000|b"), "recovery.log",
     "did not restart cold"),
    ("identity-count", key(MAIN, "recovery.recovered.identity_corpus_version", "a\n4|b\n1.0.0"), "recovery.log",
     "did not restart cold"),
    ("identity-vector", key(MAIN, "recovery.recovered.identity_corpus_version", "a\n5000|b\n9"), "recovery.log",
     "did not restart cold"),
    ("rows", key(MAIN, "search.identity_corpus_version", "x"), "recovery.log", "differ from the source's"),
    ("fixture-v", key(MAIN, "recovery.recovered.fixture_v.indexed", ["1"]), "recovery.log", "through its index"),
    ("fixture-t", key(MAIN, "recovery.recovered.fixture_t.plan", "Seq Scan"), "indexes.log", "through its index"),
    ("recovery-inventory", key(MAIN, "indexes.inventory", []), "recovery.log", "lists no index"),
    ("verify", key(BACKUP, f"{KEY}.verify", "failed"), "backup.log", "did not verify"),
    ("restored", key(BACKUP, f"{KEY}.restored", {}), "backup.log", "differ from the source's"),
    ("backup-failure", key(BACKUP, f"{KEY}.x_failure", "boom"), "backup.log", "records x_failure"),
    ("databases", key(BACKUP, f"{KEY}.inventory.template1", []), "databases.txt", "lacks template1"),
    ("csv-nexus", key(BACKUP, f"{KEY}.inventory.nexus", ["x"]), "nexus.csv", "is not an index inventory"),
    ("csv-postgres", key(BACKUP, f"{KEY}.inventory.postgres", []), "postgres.csv", "lists no index"),
    ("csv-template1", key(BACKUP, f"{KEY}.inventory.template1", []), "template1.csv", "lists no index"),
    ("upgrade-product", drop("a:product-upgrade.log", "compatible"), "audit-move.log", "the compatibility line"),
    ("upgrade-migration", drop("a:migration-upgrade.log", "compatible"), "audit-move.log", "the compatibility"),
    ("upgrade-failure", add("a:migration-upgrade.log", "FAIL"), "audit-move.log", "reports a failure"),
    ("move-42", drop("a:audit-move.log", "^42$"), "audit-move.log", "pass marker"),
    ("cookie-state", key(MAIN, "recovery.workers.cookie.state", "0"), "worker.log", "the cookie fault raised 0"),
    ("missing-state", key(MAIN, "recovery.workers.missing.state", "0"), "worker.log", "the missing fault raised"),
    ("cookie-resume", key(MAIN, "recovery.workers.cookie.resume.6", "3"), "worker.log", "did not resume and replay"),
    ("arm-retry", key(MAIN, "recovery.workers.arm-cookie.retry", "none"), "worker.log", "no automatic retry"),
    ("arm-after", key(MAIN, "recovery.workers.arm-missing.after.6", "3"), "worker.log", "did not resume and replay"),
    ("cookie-failure", key(MAIN, "recovery.workers.cookie_failure", "x"), "worker.log", "records cookie_failure"),
    ("missing-key", cut(MAIN, "recovery.workers.missing_failure"), "worker.log", "lacks missing_failure"),
    ("late-state", key(WS1, "workers.late.state", "0"), "late.log", "did not time out behind the late worker"),
    ("late-overlap", key(WS1, "workers.late.overlap.state", "0"), "late.log", "did not time out"),
    ("late-commit", key(WS1, "workers.late.commit", ""), "late.log", "did not time out"),
    ("late-column", key(WS1, "workers.late.after_retry", LATE_ROW), "late.log", "late-commit rows differ"),
    ("late-before", key(WS1, "workers.late.before", ["7", "x", "4", "4", "4", "4", "4"]), "late.log",
     "late-commit rows differ"),
    ("late-replayed", key(WS1, "workers.late.replay.2", "3"), "late.log", "did not resume and replay"),
    ("report-pair", key(WS1, "pair", "18/1"), "late.log", "is for another pair"),
    ("supplement-failure", key(WS1, "y_failure", "x"), "late.log", "records y_failure"),
    ("hs1-failure", key(HS1, "pool.py_failure", "x"), "pool.log", "records pool.py_failure"),
    ("hs1-key", js(HS1, lambda doc: doc.pop("runcohort.py_failure")), "pool.log", "lacks runcohort.py_failure"),
    ("pause-pair", key(PAUSE, "pair", "18/1"), "pause.log", "is for another pair"),
    ("pause-failure", key(PAUSE, "z_failure", "x"), "pause.log", "records z_failure"),
    *[(f"pause-{field}", key(PAUSE, f"pause.{path}", value), "pause.log", "did not stay blocked")
      for field, path, value in (
          ("state", "state", "0"), ("overlap", "overlap.state", "0"), ("notice", "success", "resume"),
          ("held", "held", "0"), ("move", "move_pending", "0"), ("no-call", "no_call", False),
          ("commit", "commit", ""), ("writes", "writes", "3|3"), ("boundaries", "boundaries", "1|1|1"),
          ("released", "after_success", LATE_ROW))],
    ("pause-before", both(key(PAUSE, "pause.after_success", LATE_ROW), key(PAUSE, "pause.before_release", LATE_ROW)),
     "pause.log", "late-commit rows differ"),
    ("pause-after-exit", key(PAUSE, "pause.after_exit.4", "3"), "pause.log", "late-commit rows differ"),
    ("pause-replayed", key(PAUSE, "pause.replay.2", "3"), "pause.log", "did not resume and replay"),
    ("success", key(PAUSE, "pause.success", "resume"), "success.log", "lacks the paused notice"),
    ("sibling-state", key(WS1, "workers.cookie.state", "0"), "sibling.log", "did not exit while the lock"),
    ("sibling-held", key(WS1, "workers.missing.sibling_exited_blocker_held", "f|f"), "sibling.log", "did not exit"),
    ("sibling-rows", key(WS1, "workers.cookie.replay.6", "3"), "sibling.log", "did not resume and replay"),
    ("pids", sub(STARTUP, "7|1007|1007", "7|1007|1", 0), "unknown.log", "100 worker PID matches"),
    ("unknown-failure", key(MAIN, "recovery.workers.unknown_failure", "x"), "unknown.log", "records unknown_failure"),
    ("unknown-key", cut(MAIN, "recovery.workers.engine_late_failure"), "unknown.log", "lacks engine_late_failure"),
    ("unknown-block", key(MAIN, "recovery.workers.unknown.0.id", "x"), "unknown.log", "did not block the call"),
    ("unknown-no-rows", cut(MAIN, "recovery.workers.unknown_after"), "unknown.log", "did not resume and write"),
    ("unknown-rows", key(MAIN, "recovery.workers.unknown_after.6", "3"), "unknown.log", "did not resume and write"),
    ("unknown-pending", key(MAIN, "recovery.workers.unknown_after.1", "pending"), "unknown.log", "did not resume"),
    ("unknown-log", drop(f"a:{KEY}-worker.log", "unknown passed"), "unknown.log", "lacks unknown passed"),
    ("unknown-log-failure", add(f"a:{KEY}-worker.log", "FAIL"), "unknown.log", "reports a failure"),
    ("late-task-log", drop(f"a:{KEY}-worker.log", "engine_late passed"), "unknown.log", "lacks engine_late passed"),
    ("cookie-task-log", drop(f"a:{KEY}-worker.log", "cookie passed"), "worker.log", "lacks cookie passed"),
    ("missing-task-log", drop(f"a:{KEY}-worker.log", "missing passed"), "worker.log", "lacks missing passed"),
    ("tenant-memory", key(MAIN, "service.tenant.memory_isolated", False), "contracts.log", "did not hold"),
    ("tenant-restrict", key(MAIN, "service.tenant.restricted_delete", 200), "contracts.log", "did not hold"),
    ("tenant-dangling", key(MAIN, "service.tenant.dangling_insert", "0"), "contracts.log", "dangling insert"),
    ("tenant-stamp", key(MAIN, "service.tenant.shared_chunk", "last reference gone, reap allowed with zero grace"),
     "contracts.log", "shared stamp present"),
    ("tenant-reap", key(MAIN, "service.tenant.shared_chunk", "shared stamp present but reap refused"),
     "contracts.log", "last reference gone"),
    ("tenant-rls", key(HS1, "rls_and_grace", []), "contracts.log", "cross-tenant insert was not refused"),
    ("contracts-drill", drop("p:contracts.log", "registry PASS"), "contracts.log", "lacks"),
    ("pool-methods", key(HS1, "pool.0.method", "PUT"), "pool.log", "made no read and write"),
    ("pool-attempt", key(HS1, "pool.0.attempt", 2), "pool.log", "after pool loss failed"),
    ("pool-terminated", key(HS1, "pool.0.terminated", []), "pool.log", "after pool loss failed"),
    ("pool-not-ended", key(HS1, "pool.0.terminated", ["100|f"]), "pool.log", "after pool loss failed"),
    ("pool-status", key(HS1, "pool.0.status", 500), "pool.log", "after pool loss failed"),
    ("pool-same-backend", key(HS1, "pool.0.new", ["100"]), "pool.log", "after pool loss failed"),
    ("pool-self", key(HS1, "pool.0.self", "x"), "pool.log", "the one visible write"),
    ("pool-other", key(HS1, "pool.0.other", "pool-a"), "pool.log", "the one visible write"),
    ("pool-drill", drop("p:pool.log", "one visible write"), "pool.log", "lacks"),
    ("modes-case", cut(SS1, "off.sparse"), "supplement.log", "no off sparse case"),
    ("modes-queries", key(SS1, "off.sparse.queries", 1), "supplement.log", "ran 1 queries"),
    ("selective-queries", key(SS2, "off.threshold.queries", 1), "supplement.log", "selective threshold ran 1"),
    ("selective-recall", key(SS2, "inherited.threshold.recall", 0.5), "supplement.log",
     "selective threshold recall is 0.5"),
    ("selective-case", cut(SS2, "strict_order.threshold"), "supplement.log", "selective threshold"),
    ("selective-pair", key(SS2, "pair", "17.12/1.0.0"), "supplement.log", "is for another pair"),
    ("modes-recall", key(SS1, "off.sparse.recall", 0.9), "supplement.log", "recall is 0.9"),
    ("modes-pool", key(HS1, "pool.0.attempt", 2), "supplement.log", "after pool loss failed"),
    ("dangling-status", key(HS1, "dangling.0", 200), "dangling.log", "did not roll back"),
    ("dangling-body", key(HS1, "dangling.1", "ok"), "dangling.log", "did not roll back"),
    ("dangling-control", key(HS1, "dangling.2", 500), "dangling.log", "did not roll back"),
    ("quarantine", key(HS1, "quarantine", "reap"), "grace.log", "was reapable"),
    ("grace-drill", drop("p:grace.log", "grace and quarantine"), "grace.log", "lacks"),
    ("archive-digest", key(MAIN, "service.archive", ZERO), "engine.loaded", "booted another engine"),
    ("executable", key(MAIN, "service.executable", ZERO), "engine.loaded", "the executable is not the one in"),
    *[(f"{boot}-release", sub(MAIN, f'"{boot}": {{\n   "version": {{\n    "release_version": "1.0.4"',
                              f'"{boot}": {{\n   "version": {{\n    "release_version": "1.0.3"'), "engine.loaded",
       f"{boot} is not release 1.0.4") for boot in ("boot1", "boot2", "boot3")],
    ("census", key(MAIN, "indexes.inventory", [f"nexus|public|t|i|f|btree|{{a}}|t|f|f"]), "indexes.log",
     "lacks the gin census"),
    ("fixture-gin", key(MAIN, "indexes.fixture_gin_check", False), "indexes.log", "the fixture GIN check failed"),
    ("gin-unchecked", key(MAIN, "indexes.gin_checked", []), "indexes.log", "0 of 1 GIN indexes checked"),
    ("gin-other-database", js(BACKUP, lambda doc: doc[KEY]["inventory"]["postgres"].append(
        "postgres|public|t|g|f|gin|{array_ops}|t|f|f")), "indexes.log", "1 of 2 GIN indexes checked"),
    ("case-recall", key(MAIN, f"{W_SQL}.recall_mean", 0.9), "cases.log", "recall is 0.9"),
    ("case-queries", key(MAIN, f"{W_SQL}.ms", [1.0] * 11), "cases.log", "ran 11 queries"),
    ("case-index", key(MAIN, f"{W_SQL}.plan", "Seq Scan"), "cases.log", "did not use the index"),
    ("case-verdict", key(MAIN, f"{W_SQL}.budget_met", False), "cases.log", "budget verdict is False"),
    ("case-no-verdict", cut(MAIN, f"{W_SQL}.budget_met"), "cases.log", "budget verdict is None"),
    ("case-latency", key(MAIN, f"{W_SQL}.ms", [60_000.0] * 12), "cases.log", "over the latency budget"),
    ("case-memory", key(MAIN, "search.sql.original.peak_rss", 600 * 1024**2), "cases.log", "over the memory budget"),
    ("case-oracle", key(MAIN, "search.sql.reindexed.oracle", "x"), "cases.log", "the reindex changed the results"),
    ("baseline-results", write("p:baseline-initial.exact", "x\n"), "cases.log", "differs from"),
    ("http-recall", key(MAIN, "service.serving.recall", 0.5), "http.log", "lost recall"),
    ("cohort-short", cut(HS1, "cohorts.0"), "cohort.log", "cohort run is incomplete"),
    ("initial-plan", key(MAIN, "search.sql.original.cohorts.-1.plan", "Index Scan using arm_probe"),
     "initial.explain", "lacks"),
    ("changed-plan", key(MAIN, "search.sql.vacuumed.cohorts.-1.plan", "Index Scan using arm_probe"),
     "changed.explain", "lacks"),
    ("rebuilt-plan", key(MAIN, "search.sql.reindexed.cohorts.-1.plan", "Index Scan using arm_probe"),
     "rebuilt.explain", "lacks"),
    ("cell-plans", write("c:plans.txt", "nothing\n"), "plans.txt", "lacks"),
]

# Each mac drill cluster proves its own backend, engine, memory and pass line.
_DRILLS = MAC_ENGINE_DRILLS + MAC_PLAIN_DRILLS + ("audit-move",)
MAC_CASES += [
    *((f"{d}-unmeasured", gone(f"p:drills-{d}-loaded.json"), f"drills-{d} run", f"drills-{d}-loaded.json")
      for d in _DRILLS),
    *((f"{d}-unpassed", drop("p:drills.log", f"drill {d} PASS"), f"drills-{d} run", "completion line")
      for d in _DRILLS),
    *((f"{d}-engine-unread", gone(f"p:drills-{d}-service.json"), f"drills-{d} run", f"drills-{d}-service.json")
      for d in MAC_ENGINE_DRILLS),
    *((f"{d}-memory-unread", gone(f"p:drills-{d}-backend-rss.json"), f"drills-{d} run",
       f"drills-{d}-backend-rss.json") for d in MAC_ENGINE_DRILLS),
    ("pool-memory-unread", gone("p:drills-pool-backend-rss.json"), "drills run", "drills-pool-backend-rss.json"),
    ("http-memory-unread", gone("p:backend-rss.json"), "main run", "backend-rss.json"),
    ("cohort-memory-unread", gone("p:cohorts-cohort-rss.json"), "cohorts run", "cohorts-cohort-rss.json"),
    ("drill-memory-over", key("p:drills-exit-backend-rss.json", "peak_bytes", 600 * 1024**2), "drills-exit run",
     "over the memory budget"),
    ("drill-memory-source", key("p:drills-busy-backend-rss.json", "peak_source", "ps"), "drills-busy run",
     "not the lifetime peak"),
    ("drill-engine", key("p:drills-finish-service.json", "engine", "sha256:" + "0" * 64), "drills-finish run",
     "engine"),
    ("drill-copied-backend", copied("p:drills-exit-loaded.json", "p:drills-worker-loaded.json"), "drills-", "a copy"),
]

CASES = [(MAC, *case) for case in MAC_CASES] + [(WINDOWS, *case) for case in WINDOWS_CASES]


@pytest.mark.parametrize(("arch", "name", "edit", "claim", "said"), CASES,
                         ids=[f"{case[0].split('-')[0]}-{case[1]}" for case in CASES])
def test_each_rule_refuses_its_own_bad_record(tmp_path, arch, name, edit, claim, said):
    tree = NativeTree(tmp_path, arch)
    edit(tree)

    with pytest.raises(SystemExit) as caught:
        contents.verify(tree.manifest, tree.root)

    gaps = str(caught.value).splitlines()
    alternatives = said if isinstance(said, tuple) else (said,)
    assert any(f"{arch} {PAIR} " in line and claim in line and any(text in line for text in alternatives)
               for line in gaps), f"no gap for {claim} saying {said!r}:\n{caught.value}"


def test_the_ids_are_distinct():
    ids = [(case[0], case[1]) for case in CASES]
    assert len(ids) == len(set(ids))
