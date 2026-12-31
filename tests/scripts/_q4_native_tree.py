# SPDX-License-Identifier: AGPL-3.0-or-later
"""A one-platform qualification evidence tree laid out as the native mac-arm64 or windows-x64 harness writes it.

The file names follow the harness scripts and their 1.0.5 output (``mac-arm64/report.py`` and
``windows-x64/probe.py``). The per-run files, the query counts, the peak sources and the completion lines are
the forms ``docs/engine-qualifications/README.md`` states for both harnesses. Claims a harness records only
part of are written as the linux-arm64 excerpts under the Linux file names, in the pair's directory.
"""
from __future__ import annotations

import io
import json
import shutil
import tarfile
from pathlib import Path

import pg_candidate_manifest as pg
from tests.scripts._q4_tree import (
    COMMIT,
    ENGINES,
    RELEASE_ID,
    TAG,
    Tree,
    fixture,
    matrix_summary,
    sha,
    short,
)

MAC, WINDOWS = "mac-arm64", "windows-x64"
RELEASE = "1.0.4"
STAGE_PHASES = (("initial", "original"), ("changed", "vacuumed"), ("rebuilt", "reindexed"))
MODES = ("inherited", "off", "strict_order", "relaxed_order")
CASES = ("all", "filtered", "empty", "sparse", "threshold")
COMPATIBLE = "Performing Consistency Checks\n*Clusters are compatible*\n"
TRIGGERS_OUT = ("1\nshared stamp present but reap refused\ntrigger PASS\nscope PASS\ngrace and quarantine PASS\n"
                "binary copy and locale PASS\n")
# The runs that measure a backend of their own, and those of them that boot an engine of their own.
MAC_LOADED_RUNS = ("main", "cohorts", "supp", "writes", "paused", "startup", "sibling", "drills")
MAC_ENGINE_RUNS = ("cohorts", "supp", "writes", "paused", "drills")
# run -> its log; each log ends with the line that says the pair's run completed.
MAC_LOGS = {"probe": "probe", "main": "matrix", "cohorts": "cohorts", "supp": "supp", "writes": "writes",
            "paused": "paused", "startup": "startup", "sibling": "sibling"}
MAC_DRILLS = ("database.log", "recovery.log", "worker.log", "exit.log", "busy.log", "archive.log", "finish.log",
              "pool.log", "indexes.log")
WINDOWS_DRILLS = ("database.log", "exit.log", "busy.log", "archive.log", "finish.log", "contracts.log", "pool.log",
                  "grace.log")
WINDOWS_LOADED_RUNS = ("service", "startup", "backup", "hs1", "ws1", "ss1", "ss2", "pause", "extra19", "drills")
WINDOWS_ENGINE_RUNS = ("hs1", "ws1", "ss1", "ss2", "pause", "extra19", "drills")
WINDOWS_LOGS = {"database": "database", "service": "service", "startup": "startup", "backup": "backup1",
                "hs1": "hs1", "ws1": "ws1", "ss1": "ss1", "ss2": "ss2"}
UPGRADE_MOVE = "server started\n*Clusters are compatible*\n42\n"
MAC_PROBE_PID, MAC_ENGINE_PID = 84972, 84183
# The mac drills that run on a cluster of their own; the pool drill's records are the plain ``drills-`` ones.
MAC_ENGINE_DRILLS = ("exit", "busy", "archive", "finish", "worker")
MAC_PLAIN_DRILLS = ("database", "indexes", "recovery", "align", "baseline")
MAC_DRILL_PID = 91_000


def engine_archive() -> tuple[bytes, bytes]:
    """The windows engine asset and the executable inside it; the same bytes on every call."""
    exe = b"nexus-service.exe bytes"
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:xz") as archive:
        member = tarfile.TarInfo("nexus-service.exe")
        member.size = len(exe)
        archive.addfile(member, io.BytesIO(exe))
    return out.getvalue(), exe


ENGINES[MAC] = sha(b"the mac-arm64 engine")
ENGINES[WINDOWS] = sha(engine_archive()[0])


def done_line(run: str, version: str) -> str:
    return f"{run} complete {version}\n"


def dumps(value: object) -> str:
    return json.dumps(value, indent=1) + "\n"


def index_rows(database: str) -> list[str]:
    """As on linux, only the service database has GIN and HNSW indexes."""
    methods = (("btree", "int4_ops"), ("gin", "tsvector_ops"), ("hnsw", "vector_cosine_ops"))
    return [f"{database}|public|t|t_{method}|f|{method}|{{{ops}}}|t|f|f"
            for method, ops in (methods if database == "nexus" else methods[:1])]


def report(done: str, completed: bool = False) -> list[str]:
    """A migration run's report row as the harness reads it."""
    rows = "" if done == "0" else done
    return ["7", "2026-12-31 08:00:00-08" if completed else "pending", "4", done, done, done, rows]


class NativeTree(Tree):
    """``arch`` is ``mac-arm64`` or ``windows-x64``."""

    def __init__(self, root: Path, arch: str) -> None:
        self.root = root
        self.arch = arch
        self.platforms = (arch,)
        self.manifest = root / "record" / "manifest.json"
        self.approval = root / "record" / "approval.json"
        self.manifest.parent.mkdir(parents=True)
        self.areas: dict[str, dict[str, list[str]]] = {}
        engine_asset = f"nexus-service-{arch}" + (".txz" if arch == WINDOWS else "")
        assets = {engine_asset: "sha256:" + ENGINES[arch]}
        if arch == WINDOWS:
            path = root / arch / "assets" / engine_asset
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(engine_archive()[0])
        rows = {}
        for version in pg.PAIRS:
            rows[short(version)] = self._native_pair(version)
        self.write("hnsw-matrix/harness/predeclared.json", fixture("predeclared.json"))
        self.write(f"{arch}/audit-move.log", UPGRADE_MOVE)
        self.write(f"{arch}/ci-checks.json", fixture("ci-checks.json"))
        for run, log in (MAC_LOGS if arch == MAC else WINDOWS_LOGS).items():
            self.write(f"{arch}/{log}.log", "".join(done_line(run, version) for version in pg.PAIRS))
        self.write(f"release-{RELEASE}.json", json.dumps({"tag": TAG, "id": RELEASE_ID, "assets": assets}))
        self.doc: dict = {
            "tag": TAG, "commit": COMMIT, "draft": RELEASE_ID, "release_id": RELEASE_ID, "assets": assets,
            arch: rows, "matrix_extra": {}, "known_findings": [],
        }
        self.pin()

    # -- one pair -------------------------------------------------------------------------------------------
    def pair_path(self, pair: str, name: str) -> str:
        """A file of a pair's directory; ``pair`` is the short form."""
        full = "19.0" if pair.startswith("19") else "17.12"
        under = f"{self.arch}/evidence" if self.arch == MAC else self.arch
        return f"{under}/{full}-{pair.split('/')[1]}/{name}"

    @staticmethod
    def key(pair: str) -> str:
        full = "19.0" if pair.startswith("19") else "17.12"
        return f"{full}-{pair.split('/')[1]}"

    def _native_pair(self, version: str) -> dict:
        full, vector = version.split("/")
        pair = short(version)
        blobs = self._module_bytes(version)
        loaded = {name: "sha256:" + sha(blob) for name, blob in blobs.items()}
        asset = f"nexus-pg-{self.arch}-pg{full}-vector{vector}-pgbg2.0.5.txz"
        inventory = {"pair": version, "asset": asset, "postgres": loaded["postgres"],
                     "modules": {k: v for k, v in loaded.items() if k != "postgres"}}
        self.write(f"{self.arch}/assets/{asset}.manifest.json", json.dumps(inventory))
        engine = "sha256:" + ENGINES[self.arch]
        if self.arch == MAC:
            self._mac(version, loaded, engine)
        else:
            self._windows(version, loaded, engine)
        refs = self._cell(f"cell-{version.replace('/', '-')}", version, self.arch)
        cell = json.loads((self.root / refs[0]["path"]).read_text())
        self.areas[pair]["search"] += [ref["path"] for ref in refs]
        return {"engine": engine, "loaded": loaded, "inventory": inventory, "result": "pass",
                "matrix": matrix_summary(cell)}

    def _drills(self, version: str, loaded: dict[str, str], names: tuple[str, ...]) -> None:
        pair = short(version)
        for name in names:
            self.write(self.pair_path(pair, name), self._adapt(fixture(name), version, "run.abcdef", loaded))
        self.write(self.pair_path(pair, "drills.log"), f"extra PASS {version}\n")

    def listing(self, loaded: dict[str, str], pid: int, key: str) -> list[str]:
        """Every mapped file of one backend: mac ``lsof`` txt lines, windows full paths. Each pair has its own
        bundle directory, as both harnesses name one."""
        modules = [name for name in loaded if name != "postgres"]
        if self.arch == MAC:
            line, bundle = f"postgres {pid} h  txt  REG  1,28 100 101 ", f"/Volumes/eq/mac-arm64/{key}/bundle"
            return [line + f"{bundle}/bin/postgres",
                    *(line + f"{bundle}/lib/postgresql/{name}.dylib" for name in modules),
                    line + "/usr/lib/dyld"]
        bundle = rf"C:\build\hand\db2\{key}\relocated\bundle"
        return [rf"{bundle}\bin\postgres.exe", *(rf"{bundle}\lib\postgresql\{name}.dll" for name in modules),
                r"C:\Windows\System32\ntdll.dll"]

    def _run_files(self, version: str, loaded: dict[str, str], runs: tuple[str, ...], engine_runs: tuple[str, ...],
                   engine: str, first_pid: int) -> None:
        pair = short(version)
        for offset, run in enumerate(runs):
            pid = first_pid + offset
            self.write(self.pair_path(pair, f"{run}-loaded.json"), dumps(
                {"pid": pid, "mapped": self.listing(loaded, pid, self.key(pair)), "loaded": loaded}))
        for offset, run in enumerate(engine_runs):
            self.write(self.pair_path(pair, f"{run}-service.json"), dumps(
                {"engine": engine, "release_version": RELEASE, "pid": first_pid + 50 + offset}))

    def _align(self, version: str, loaded: dict[str, str]) -> None:
        """The trial's two backends, each with its number, its mapped files and, last, the module's digest."""
        pair = short(version)
        text = ""
        for number, pid in ((1, 7001), (2, 7002)):
            text += f"{pid}|signed_audit_check{number}|42|1\n"
            text += "".join(f"{line}\n" for line in self.listing(loaded, pid, self.key(pair)))
        digest = loaded["pg_background"].removeprefix("sha256:")
        text += f"{digest}  bundle/lib/postgresql/pg_background{pg.SUFFIX[self.arch]}\n"
        self.write(self.pair_path(pair, "align.log"), text)

    def _cell(self, name: str, version: str, arch: str = MAC) -> list[dict[str, str]]:
        refs = super()._cell(name, version, arch)
        source = {MAC: "ri_lifetime_max_phys_footprint", WINDOWS: "PeakWorkingSet64"}.get(arch)
        if source is None:
            return refs
        path = self.root / refs[0]["path"]
        cell = json.loads(path.read_text())
        for arm in cell.values():
            if isinstance(arm, dict) and "backend_peak_rss_MiB" in arm:
                arm["backend_peak_source"] = source
        path.write_text(json.dumps(cell, indent=1) + "\n")
        refs[0]["sha256"] = "sha256:" + sha(path.read_bytes())
        return refs

    # -- mac-arm64 --------------------------------------------------------------------------------------------
    def _mac(self, version: str, loaded: dict[str, str], engine: str) -> None:
        full, vector = version.split("/")
        pair = short(version)
        nineteen = full.startswith("19")

        def put(name: str, text: str) -> None:
            self.write(self.pair_path(pair, name), text)

        self._drills(version, loaded, MAC_DRILLS)
        self._align(version, loaded)
        self._run_files(version, loaded, MAC_LOADED_RUNS, MAC_ENGINE_RUNS, engine, 90_000)
        drills = MAC_ENGINE_DRILLS + MAC_PLAIN_DRILLS + (("audit-move",) if nineteen else ())
        self._run_files(version, loaded, tuple(f"drills-{d}" for d in drills),
                        tuple(f"drills-{d}" for d in MAC_ENGINE_DRILLS), engine, MAC_DRILL_PID)
        put("drills.log", "".join(f"drill {d} PASS {version}\n" for d in ("pool", *drills)) + f"extra PASS {version}\n")
        peak = dumps({"peak_source": "ri_lifetime_max_phys_footprint", "peak_bytes": 20_000_000,
                      "peakKiB": 19_531, "backends": {"1": 20_000_000}})
        for name in ("backend-rss", "cohorts-cohort-rss", "drills-pool-backend-rss",
                     *(f"drills-{d}-backend-rss" for d in MAC_ENGINE_DRILLS)):
            put(f"{name}.json", peak)
        put("database.txt",
            f"{full}|{vector}|2.0|1.6|7725480859629205303|/x/live/db|on|C\n"
            f"PostgreSQL {full} on aarch64-apple-darwin27.0.0, 64-bit\n"
            f"pg_background|2.0|public\npg_trgm|1.6|nexus\nplpgsql|1.0|pg_catalog\nvector|{vector}|nexus\n")
        mapped = self.listing(loaded, MAC_PROBE_PID, self.key(pair))
        result = (["gin_index_check passed"] if nineteen else []) + ["42", "'run':1", f"{MAC_PROBE_PID}|1|1|0"]
        put("modules.json", dumps({"result": result, "mapped": mapped, "loaded": loaded}))
        control = "1380|6d975e8198b652b07d71b9a3451629d1\n2598\n2597\n2596"
        put("recovery.json", dumps({"manifest": "sha256:" + "8" * 64, "verified": "backup successfully verified\n",
                                    "info": "x", "source": control, "restored": control}))
        if nineteen:
            put("upgrade.log", COMPATIBLE)
            put("migrated-gin.txt", "public.t_gin|\n")
        put("indexes.tsv", "\n".join(index_rows("nexus")) + "\n")
        put("postgres.tsv", "\n".join(index_rows("postgres")) + "\n")
        put("template1.tsv", "\n".join(index_rows("template1")) + "\n")
        put("indexes.json", dumps({"btree": 1, "gin": 1, "hnsw": 1}))
        put("gin.txt", "  ->  Bitmap Index Scan on diagnostic_gin (actual rows=1380)\nbefore|0|1\ncontrol|1380|1\n")
        put("tenant.json", dumps({"denied": 401, "empty": True, "isolated": True,
                                  "restrict409": {"error": "integrity constraint violation", "sqlstate": "23001"},
                                  "dangling": "23503", "rls": "t|t"}))
        put("triggersa1b2-out", TRIGGERS_OUT)
        put("faultc3d4-out", "ERROR:  55000: cookie mismatch\nfixed cookie replay PASS\nfixed missing replay PASS\n")
        late = ("late-commit|t|0|0|0|0\nERROR:  57014: canceling statement due to statement timeout\n"
                "late-commit|t|3|3|3|3\nlate-commit|t|4|4|4|4\nlate-commit|f|4|4|4|4\nfinalize PASS\n"
                "late-commit|f|4|4|4|4\nreplay PASS\n")
        put("latee5f6-out", late)
        put("paused-out", late.replace("finalize PASS", "overlap returned success while paused and worker still "
                                                        "blocked"))
        put("paused-success.log", "NOTICE:  run for label late-commit is paused; resume it\n")
        put("sibling.txt", "matched 46 5 boundaries 4 completed 4 rows\nfixed cookie replay PASS\n"
                           "matched 47 5 boundaries 4 completed 4 rows\nfixed missing replay PASS\n")
        put("startup.json", dumps({"pid_matches": [f"{i}|{1000 + i}|{1000 + i}" for i in range(1, 101)]}))
        put("supp-masked.json", dumps({"blocked": [{"id": "data-move:arm-unknown",
                                                    "what": "blocked: arm-unknown: waiting"}],
                                       "calls": 0, "writes": 0}))
        put("supp-after.json", dumps({"resumed": True, "count": 4,
                                      "calls": ["event=data_move_call label=arm-unknown run=arm-unknown"]}))
        put("supp-dangling.json", dumps({"failed409": {"sqlstate": "23503"}, "rollback": True,
                                         "succeeded200": {"ok": True}}))
        put("reconnect.json", dumps({"before": "1,2", "terminated": "t\nt", "after": "3", "attempt": 1,
                                     "errors": []}))
        put("writes.json", dumps({"effects": ["install_pings:INSERT", "service_tokens:UPDATE",
                                              "session_tokens:DELETE", "session_tokens:INSERT"],
                                  "killed": {"start": 2, "close": 1, "revoke": 1, "ping": 1}}))
        search, exact = {}, {}
        for stage, _ in STAGE_PHASES:
            exact[stage] = dumps({"all": [[1, 2]] * 12, "filtered": [[2]] * 12, "empty": [[]] * 12})
            put(f"{stage}.exact", exact[stage])
            put(f"baseline-{stage}.exact", exact[stage])
            put(f"{stage}-strict_order-all.plan",
                "1\nLimit\n  ->  Index Scan using arm_probe on arm_search\nExecution Time: 0.2 ms\n")
            put(f"{stage}-strict_order-filtered.plan",
                "1\nLimit\n  ->  Index Scan using arm_probe on arm_search\n        Filter: (cohort = 2)\n"
                "Execution Time: 0.3 ms\n")
            for mode in MODES:
                search[f"{stage}-{mode}"] = {
                    case: {"queries": 12, "recall": 1.0, "returned": 0 if case == "empty" else 120,
                           "latencies": [1.0] * 12, "rssKiB": [14000, 15000], "peak_bytes": 20_000_000,
                           "peak_source": "ri_lifetime_max_phys_footprint"}
                    for case in CASES}
        put("sql-search.json", dumps(search))
        put("http-search.log", fixture("http.log"))
        put("cohorts-cohort.jsonl", fixture("cohort.log"))
        put("service.json", dumps({"health": {"status": "ok", "db": "up"}, "engine": engine, "version": RELEASE,
                                   "pid": MAC_ENGINE_PID}))
        put("engine-mapped.txt", f"candidate {MAC_ENGINE_PID} h  txt  REG  1,28 190073968 127297503 "
                                 f"/Volumes/eq/mac-arm64/candidate\n{engine}\n")

        def at(*names: str) -> list[str]:
            return [self.pair_path(pair, name) for name in names]

        upgrade = ("upgrade.log",) if nineteen else ()
        migrated = ("migrated-gin.txt",) if nineteen else ()
        self.areas[pair] = {
            "database": at("database.txt", "database.log", "recovery.json", "recovery.log", "indexes.tsv",
                           "postgres.tsv", "template1.tsv", *upgrade) + [f"{self.arch}/audit-move.log"],
            "modules": at("modules.json", "database.txt", "align.log"),
            "recovery": at("faultc3d4-out", "worker.log", "exit.log", "latee5f6-out", "paused-out",
                           "paused-success.log", "sibling.txt", "busy.log", "archive.log", "finish.log",
                           "startup.json", "supp-masked.json", "supp-after.json"),
            "service": at("tenant.json", "triggersa1b2-out", "reconnect.json", "writes.json", "pool.log",
                          "sql-search.json", "supp-dangling.json", "engine-mapped.txt", "service.json"),
            "indexes": at("indexes.json", "indexes.tsv", "gin.txt", "indexes.log", "postgres.tsv",
                          "template1.tsv", *migrated),
            "search": at("sql-search.json", "reconnect.json", "http-search.log", "cohorts-cohort.jsonl",
                         *(f"{s}.exact" for s, _ in STAGE_PHASES),
                         *(f"baseline-{s}.exact" for s, _ in STAGE_PHASES),
                         *(f"{s}-strict_order-{c}.plan" for s, _ in STAGE_PHASES for c in ("all", "filtered"))),
        }

    # -- windows-x64 --------------------------------------------------------------------------------------------
    def _windows(self, version: str, loaded: dict[str, str], engine: str) -> None:
        full, vector = version.split("/")
        pair = short(version)
        key = self.key(pair)
        nineteen = full.startswith("19")
        mapped = self.listing(loaded, 1000, key)
        server_first = sorted(loaded, key=lambda name: name != "postgres")  # the order the listing is in
        paths = dict(zip(server_first, mapped))
        server = (f"PostgreSQL {full} on x86_64-windows, 64-bit\npg_background|2.0\npg_trgm|1.6\nplpgsql|1.0\n"
                  f"vector|{vector}\non\n512")
        identity = f"7725500457761839128\n5000|049a0f21323113b47a1a7de37a5057e5\n{vector}"
        fixtures = {
            "fixture_v": {"plan": "Limit\n  ->  Index Scan using fixture_v on fixture", "indexed": ["42"],
                          "exact": ["42"]},
            "fixture_t": {"plan": "Bitmap Heap Scan\n  ->  Bitmap Index Scan on fixture_t", "indexed": ["42"],
                          "exact": ["42"]},
        }
        oracle = "".join(f"{q}|{c}|{{1,2}}\n" for q in range(1, 13) for c in (-1, 2, 99)).rstrip("\n")
        plan = "Limit\n  ->  Index Scan using arm_probe on arm_search\nExecution Time: 1.2 ms"
        phase = {"oracle": oracle, "peak_rss": 20_000_000,
                 "cohorts": {c: {"ms": [1.0] * 12, "recall_mean": 1.0, "plan": plan, "budget_met": True}
                             for c in ("-1", "2", "99")}}
        done = report("4", completed=True)

        def fault(state: str) -> dict:
            return {"state": state, "before": report("1"), "resume": done, "replay": done}

        def retry(state: str) -> dict:
            return {"retry": f"retry:run x raised sqlstate={state}: ERROR", "initial": report("1"), "after": done}

        workers = {"cookie": fault("55000"), "missing": fault("42704"), "arm-cookie": retry("55000"),
                   "arm-missing": retry("42704"),
                   "unknown": [{"id": "data-move:arm-unknown", "what": "blocked: arm-unknown: waiting"}],
                   "unknown_after": done, "unknown_failure": "", "engine_late_failure": "", "cookie_failure": "",
                   "missing_failure": ""}
        boot = {"version": {"release_version": RELEASE}, "health": {"status": "ok", "db": "up"}}
        record = {
            "pair": version,
            "database": {"server": server, "archive": "sha256:" + "9" * 64},
            "modules": {"backend_pid": "1000", "paths": paths, "mapped": mapped, "loaded": loaded, "worker": "42",
                        **({"amcheck": "gin_index_check passed, rolled back"} if nineteen else {})},
            "search": {"identity_corpus_version": identity, **fixtures,
                       "sql": {name: phase for _, name in STAGE_PHASES}},
            "indexes": {"fixture_gin_check": nineteen, "inventory": index_rows("nexus"),
                        **({"gin_checked": ["public.t_gin|"]} if nineteen else {})},
            "recovery": {"cold_restart": True, "recovered": {"identity_corpus_version": identity, **fixtures},
                         "workers": workers},
            "service": {"archive": engine, "executable": "sha256:" + sha(engine_archive()[1]),
                        "boot1": boot, "boot2": boot, "boot3": boot,
                        "serving": json.loads(fixture("http.log")),
                        "tenant": {"shared_chunk": "1\nshared stamp present but reap refused\n1\n"
                                                   "last reference gone, reap allowed with zero grace",
                                   "restricted_delete": 409, "dangling_insert": "23503", "memory_isolated": True}},
        }
        self.write(f"{self.arch}/{key}.json", dumps(record))

        head = {"engine": engine, "loaded": loaded, "pair": version}
        gone = ["100|t"]
        pool = [{"method": method, "tenant": name, "status": 200, "attempt": 1, "terminated": gone, "new": ["200"],
                 "self": name + suffix, "other": other}
                for method, name, suffix, other in (("GET", "pool-a", "", "pool-b"),
                                                    ("POST", "pool-b", "-modified", "pool-a"))]
        cohorts = [json.loads(line) for line in fixture("cohort.log").splitlines()]
        self.write(f"{self.arch}/supplement/hs1-{key}.json", dumps({
            **head, "pool": pool,
            "dangling": [409, '{"error":"integrity constraint violation","sqlstate":"23503"}', 200],
            "rls_and_grace": ["1|nexus_svc|matrix-a|0", "42501", "1|nexus_svc|matrix-b|0", "1"],
            "quarantine": "quarantine\n0", "cohorts": cohorts, "pool.py_failure": "", "access.py_failure": "",
            "runcohort.py_failure": ""}))
        sibling = {"sibling_exited_blocker_held": "t|t"}
        self.write(f"{self.arch}/supplement/ws1-{key}.json", dumps({
            **head, "workers": {
                "cookie": {**fault("55000"), **sibling}, "missing": {**fault("42704"), **sibling},
                "late": {"state": "55000", "overlap": {"state": "57014"}, "initial": report("0"),
                         "after_retry": report("3"), "before": report("4"), "commit": "2026-12-31 08:09:42-08",
                         "resume": done, "replay": done}}}))
        self.write(f"{self.arch}/supplement/ss1-{key}.json", dumps({
            **head, **{mode: {case: {"queries": 12, "recall": 1.0}
                              for case in ("sparse", "filtered", "threshold", "empty")}
                       for mode in MODES}}))
        self.write(f"{self.arch}/supplement/ss2-{key}.json", dumps({
            **head, **{mode: {"threshold": {"queries": 12, "recall": 1.0}} for mode in MODES}}))
        self.write(f"{self.arch}/pause/pause1-{key}.json", dumps({
            **head, "pause": {
                "state": "55000", "initial": report("0"), "overlap": {"state": "57014"},
                "success": "NOTICE:  run for label win-paused is paused; resume it", "after_success": report("3"),
                "before_release": report("3"), "held": "1", "move_pending": "1", "no_call": True,
                "commit": "2026-12-31 08:17:29-08", "after_exit": report("4"), "final": done, "replay": done,
                "boundaries": "5|4|4", "writes": "4|4"}}))
        self.write(f"{self.arch}/pause/{key}-pause.log", done_line("pause", version))
        self.write(f"{self.arch}/{key}-worker.log", "boot passed\nunknown passed\nengine_late passed\ncookie passed\nmissing passed\n"
                   + done_line("extra19", version))
        for name, content in (
            ("startup.json", {"pid_matches": [f"{i}|{1000 + i}|{1000 + i}" for i in range(1, 101)]}),
            ("backup1.json", {"verify": "backup successfully verified", "before": {"manifest": "m"},
                              "restored": {"manifest": "m"},
                              "inventory": {db: index_rows(db) for db in ("nexus", "postgres", "template1")}}),
        ):
            path = self.root / self.arch / name
            current = json.loads(path.read_text()) if path.is_file() else {}
            current[key] = content
            self.write(f"{self.arch}/{name}", dumps(current))
        for name in ("product-upgrade.log", "migration-upgrade.log"):
            self.write(f"{self.arch}/{name}", COMPATIBLE)

        self._drills(version, loaded, WINDOWS_DRILLS)
        self._align(version, loaded)
        for stage, _ in STAGE_PHASES:
            self.write(self.pair_path(pair, f"baseline-{stage}.exact"), oracle + "\n")
        self._run_files(version, loaded, WINDOWS_LOADED_RUNS, WINDOWS_ENGINE_RUNS,
                        "sha256:" + sha(engine_archive()[1]), 2000)

        def at(*names: str) -> list[str]:
            return [self.pair_path(pair, name) for name in names]

        def top(*names: str) -> list[str]:
            return [f"{self.arch}/{name}" for name in names]

        main = f"{key}.json"
        hs1, ws1, ss1, ss2 = (f"supplement/{n}-{key}.json" for n in ("hs1", "ws1", "ss1", "ss2"))
        held = f"pause/pause1-{key}.json"
        upgrade = ("product-upgrade.log", "migration-upgrade.log") if nineteen else ()
        self.areas[pair] = {
            "database": top(main, "backup1.json", "audit-move.log", *upgrade) + at("database.log"),
            "modules": top(main) + at("align.log"),
            "recovery": top(main, ws1, held, "startup.json", f"{key}-worker.log")
            + at("exit.log", "busy.log", "archive.log", "finish.log"),
            "service": top(main, hs1, ss1, ss2) + at("contracts.log", "pool.log", "grace.log"),
            "indexes": top(main, "backup1.json"),
            "search": top(main, hs1, ss1, ss2) + at(*(f"baseline-{s}.exact" for s, _ in STAGE_PHASES)),
        }

    # -- signing and mutation -------------------------------------------------------------------------------
    def pin(self, *, skip: tuple[str, ...] = (), refs: bool = True) -> None:
        super().pin(skip=skip, refs=False)
        if refs:
            listed = dict(reversed(line.split("  ", 1))
                          for line in (self.root / "evidence.sha256").read_text().splitlines())
            for pair, row in self.doc[self.arch].items():
                row["evidence"] = {
                    area: " ; ".join(f"file {p} sha256:{listed.get(p, '0' * 64)}" for p in dict.fromkeys(paths))
                    for area, paths in self.areas[pair].items()}
            self.save()

    def remove(self, relative: str) -> None:
        (self.root / relative).unlink()
        self.pin()

    def edit_json(self, relative: str, change) -> None:
        path = self.root / relative
        value = json.loads(path.read_text())
        change(value)
        path.write_text(dumps(value))
        self.pin()


class _PerArchTree(Tree):
    """A linux tree of a record that has several platforms, so its cells are kept per platform."""

    def matrix_dir(self, arch: str = "linux-arm64") -> str:
        return f"hnsw-matrix/results/{arch}"


class _PerArchNative(NativeTree):
    def matrix_dir(self, arch: str = MAC) -> str:
        return f"hnsw-matrix/results/{arch}"


def mixed_record(root: Path, scratch: Path) -> Tree:
    """One record of linux-arm64 in its layout and mac-arm64 in the native one."""
    tree, native = _PerArchTree(root, ("linux-arm64",)), _PerArchNative(scratch, MAC)
    shutil.copytree(scratch, root, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("record", "evidence.sha256", f"release-{RELEASE}.json"))
    assets = {**tree.doc["assets"], **native.doc["assets"]}
    tree.write(f"release-{RELEASE}.json", json.dumps({"tag": TAG, "id": RELEASE_ID, "assets": assets}))
    tree.doc.update(assets=assets, **{MAC: native.doc[MAC]})
    tree.pin()
    listed = dict(reversed(line.split("  ", 1)) for line in (root / "evidence.sha256").read_text().splitlines())
    for pair, row in tree.doc[MAC].items():
        row["evidence"] = {area: " ; ".join(f"file {p} sha256:{listed[p]}" for p in dict.fromkeys(paths))
                           for area, paths in native.areas[pair].items()}
    tree.save()
    return tree
