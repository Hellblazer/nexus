# SPDX-License-Identifier: AGPL-3.0-or-later
"""A one-platform qualification evidence tree laid out as the native mac-arm64 or windows-x64 harness writes it.

The file names follow the harness scripts and their 1.0.5 output (``mac-arm64/report.py``,
``windows-x64/probe.py`` and ``drill_host.py``). The per-run files, the query counts, the peak sources and the
completion lines are the forms ``docs/engine-qualifications/README.md`` states for both harnesses. Claims a
harness records only part of are written as the linux-arm64 excerpts under the Linux file names, in the pair's
directory.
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
MAC_LOADED_RUNS = ("controls", "main", "cohorts", "supp", "writes", "paused", "startup", "sibling", "drills")
MAC_ENGINE_RUNS = ("cohorts", "supp", "writes", "paused", "drills")
# run -> its log; each log ends with the line that says the pair's run completed.
MAC_LOGS = {"probe": "probe", "main": "matrix", "cohorts": "cohorts", "supp": "supp", "writes": "writes",
            "paused": "paused", "startup": "startup", "sibling": "sibling"}
MAC_DRILLS = ("database.log", "recovery.log", "worker.log", "exit.log", "busy.log", "archive.log", "finish.log",
              "pool.log", "indexes.log")
WINDOWS_DRILLS = ("database.log", "recovery.log", "exit.log", "busy.log", "archive.log", "finish.log",
                  "contracts.log", "pool.log", "grace.log", "indexes.log")
# drill_host.py: the drills that boot an engine, whose logs name it and its backends' peaks, and the plain ones.
WINDOWS_ENGINE_DRILLS = ("database", "exit", "busy", "archive", "finish", "contracts", "grace")
WINDOWS_PLAIN_DRILLS = ("indexes", "recovery", "baseline", "align")
WINDOWS_ENGINE_LOGS = tuple(f"{drill}.log" for drill in (*WINDOWS_ENGINE_DRILLS, "pool"))
WINDOWS_LOADED_RUNS = ("service", "startup", "backup", "hs1", "ws1", "ss1", "ss2", "pause", "extra19", "drills")
WINDOWS_ENGINE_RUNS = ("service", "hs1", "ws1", "ss1", "ss2", "pause", "extra19", "drills")
WINDOWS_LOGS = {"database": "database", "service": "service", "startup": "startup", "backup": "backup1",
                "hs1": "hs1", "ws1": "ws1", "ss1": "ss1", "ss2": "ss2"}
UPGRADE_MOVE = "server started\n*Clusters are compatible*\n42\n"
MAC_PROBE_PID, MAC_ENGINE_PID = 84972, 84183
# The mac drills that run on a cluster of their own; the pool drill's records are the plain ``drills-`` ones.
MAC_ENGINE_DRILLS = ("exit", "busy", "archive", "finish", "worker")
MAC_PLAIN_DRILLS = ("database", "indexes", "recovery", "align", "baseline")
MAC_DRILL_PID = 91_000
WINDOWS_DRILL_PID = 3000
# The linux harness's search scopes, and the twelve statements of its sparse case (``extra/scan.py``), written out
# here and not taken from the reader.
SCOPES = ("u_L1", "u_L2", "u_multi", "f10_L1", "f1_L1", "f01_L1", "f10_multi", "f1_multi", "absent_L1",
          "pc_u_multi", "pc_f1_multi")
SPARSE = tuple(
    f"WITH nearest AS MATERIALIZED (SELECT id,v <=> ARRAY[{q},3,7,11,13,{q}+1,19,23]::vector AS d FROM "
    f"public.arm_search WHERE id IN (4,76,1473) ORDER BY v <=> ARRAY[{q},3,7,11,13,{q}+1,19,23]::vector LIMIT 10) "
    "SELECT id FROM nearest WHERE true ORDER BY d+0,id" for q in range(1, 13))
PEAK_SOURCES = {MAC: "ri_lifetime_max_phys_footprint", WINDOWS: "PeakWorkingSet64"}
ENGINE_PEAK_SOURCES = {MAC: "sampled_rss", WINDOWS: "PeakWorkingSet64"}
# The matrix cells beside the three pairs' (linux v1.0.4's): directory, manifest name, embedding models.
BGE, VOYAGE = ["bge-base-en-v15-768"], ["bge-base-en-v15-768", "voyage-context-3"]
EXTRA_CELLS = (("cell-1024-17.12-0.8.7", "cell_1024_17.12-0.8.7", VOYAGE),
               ("cell-activate1024-17.12-0.8.7", "activation_1024_17.12-0.8.7-to-1.0.0", VOYAGE),
               ("cell-activate2-17.12-0.8.7", "activation_768_17.12-0.8.7-to-1.0.0", BGE))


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


def bundle_lib(arch: str) -> str:
    """A library the bundle ships beside its PostgreSQL modules, as each platform's listing names it."""
    return "lib/libpq.5.dylib" if arch == MAC else "bin/vcruntime140.dll"


def unmapped_lib(arch: str) -> str:
    """A library the bundle ships that no backend of these records maps."""
    return "lib/libssl.3.dylib" if arch == MAC else "bin/libssl-3-x64.dll"


def shipped_digest(name: str) -> str:
    """The digest of a file of ``pg_archive``, whose bytes are its name."""
    return "sha256:" + sha(name.encode())


def pg_archive(arch: str, loaded: dict[str, str]) -> bytes:
    """A released PostgreSQL archive: the modules and the bundle's own libraries, under ``bundle/``."""
    names = ["bin/postgres" + (".exe" if arch == WINDOWS else ""), bundle_lib(arch), unmapped_lib(arch),
             *(f"lib/postgresql/{name}{pg.SUFFIX[arch]}" for name in loaded if name != "postgres")]
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:xz") as archive:
        for name in names:
            member = tarfile.TarInfo(f"bundle/{name}")
            member.size = len(name)
            archive.addfile(member, io.BytesIO(name.encode()))
    return out.getvalue()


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

    def __init__(self, root: Path, arch: str, release: str = RELEASE) -> None:
        self.release, self.tag = release, f"engine-service-v{release}"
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
        self.pg_assets: dict[str, str] = {}
        rows = {}
        for version in pg.PAIRS:
            rows[short(version)] = self._native_pair(version)
        assets.update(self.pg_assets)
        extra = self._native_extra(rows)
        self.write("hnsw-matrix/harness/predeclared.json", fixture("predeclared.json"))
        self.write(f"{arch}/audit-move.log", UPGRADE_MOVE)
        self.write(f"{arch}/ci-checks.json", fixture("ci-checks.json"))
        for run, log in (MAC_LOGS if arch == MAC else WINDOWS_LOGS).items():
            self.write(f"{arch}/{log}.log", "".join(done_line(run, version) for version in pg.PAIRS))
        if arch == MAC:
            self.write(f"{arch}/cold.log", "".join(done_line("cold", version) for version in pg.PAIRS))
        self.write(f"release-{release}.json", json.dumps({"tag": self.tag, "id": RELEASE_ID, "assets": assets}))
        self.doc: dict = {
            "tag": self.tag, "commit": COMMIT, "draft": RELEASE_ID, "release_id": RELEASE_ID, "assets": assets,
            arch: rows, "matrix_extra": extra, "known_findings": [],
        }
        self.pin()

    def _native_extra(self, rows: dict) -> dict:
        """The three cells a platform carries beside its pairs', the activations with the vectors they swapped."""
        signed = {v: rows[f"17/{v}"]["loaded"]["vector"] for v in ("0.8.7", "1.0.0")}
        entries = {}
        for directory, name, _models in EXTRA_CELLS:
            refs = self._cell(directory, "17.12/0.8.7", self.arch)
            cell = json.loads((self.root / refs[0]["path"]).read_text())
            entry = {"completed": True, "failures": [], "refs": refs, "summary": matrix_summary(cell),
                     "predeclared_sha256": cell["predeclared_sha256"]}
            if "upgraded_default" in cell:
                entry.update(signed_modules=signed, pre_upgrade_vector="0.8.7", post_upgrade_vector="1.0.0",
                             mapped_vector_before=[signed["0.8.7"]], mapped_vector_after=[signed["1.0.0"]])
            entries[name] = entry
        return entries

    def _module_bytes(self, version: str) -> dict[str, bytes]:
        return {name: f"{version} {name} module bytes".encode()
                for name in ("postgres", *pg.modules_for(version, self.tag))}

    def save(self) -> None:
        self.manifest.write_text(json.dumps(self.doc))
        self.approval.write_text(json.dumps({"tag": self.tag, "decision": "release",
                                             "manifest_sha256": sha(self.manifest.read_bytes())}))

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
        archive = pg_archive(self.arch, loaded)
        inventory["digest"] = "sha256:" + sha(archive)
        self.write(f"{self.arch}/assets/{asset}.manifest.json", json.dumps(inventory))
        (self.root / self.arch / "assets" / asset).write_bytes(archive)
        self.pg_assets[asset] = "sha256:" + sha(archive)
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
            index = [self.key(short(version)) for version in pg.PAIRS].index(key)
            line, bundle = f"postgres {pid} h  txt  REG  1,28 100 101 ", f"/Volumes/eq/mac-arm64/b{index}/bundle"
            return [line + f"{bundle}/bin/postgres",
                    *(line + f"{bundle}/lib/postgresql/{name}.dylib" for name in modules),
                    line + f"{bundle}/{bundle_lib(MAC)}", line + "/usr/lib/dyld"]
        bundle = rf"C:\build\hand\db2\{key}\relocated\bundle"
        shipped = bundle_lib(WINDOWS).replace("/", "\\")
        return [rf"{bundle}\bin\postgres.exe", *(rf"{bundle}\lib\postgresql\{name}.dll" for name in modules),
                rf"{bundle}\{shipped}", r"C:\Windows\System32\ntdll.dll"]

    def shipped(self, key: str) -> dict[str, str]:
        """``"shipped"``: the digest of each library a backend mapped from the bundle beside its modules, keyed by
        the path as the listing names it."""
        library = bundle_lib(self.arch)
        path = next(line for line in self.listing({"postgres": ""}, 1, key) if line.endswith(library.rsplit("/")[-1]))
        return {path.split(None, 8)[8] if self.arch == MAC else path: shipped_digest(library)}

    def _run_files(self, version: str, loaded: dict[str, str], runs: tuple[str, ...], engine_runs: tuple[str, ...],
                   engine: str, first_pid: int) -> None:
        pair = short(version)
        for offset, run in enumerate(runs):
            pid = first_pid + offset
            self.write(self.pair_path(pair, f"{run}-loaded.json"), dumps(
                {"pid": pid, "mapped": self.listing(loaded, pid, self.key(pair)), "loaded": loaded,
                 "shipped": self.shipped(self.key(pair))}))
        for offset, run in enumerate(engine_runs):
            self.write(self.pair_path(pair, f"{run}-service.json"), dumps(
                {"engine": engine, "release_version": self.release, "pid": first_pid + 50 + offset}))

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
        if arch not in PEAK_SOURCES:
            return refs
        path = self.root / refs[0]["path"]
        cell = json.loads(path.read_text())
        # the executable that ran, not the asset that carries it; and the embedding models the engine reported
        ran = "sha256:" + (sha(engine_archive()[1]) if arch == WINDOWS else ENGINES[arch])
        models = next((found for directory, _, found in EXTRA_CELLS if directory == name), BGE)
        for boot in cell["boots"].values():
            boot.update(engine_sha256=ran, live_sha256=ran, version={"embedding_models": models})
        for arm in cell.values():
            if isinstance(arm, dict) and "backend_peak_rss_MiB" in arm:
                arm.update(backend_peak_source=PEAK_SOURCES[arch], engine_rss_source=ENGINE_PEAK_SOURCES[arch])
                arm["scopes"] = {scope: json.loads(json.dumps(arm["scopes"]["u_L1"])) for scope in sorted(SCOPES)}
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
        put("modules.json", dumps({"result": result, "mapped": mapped, "loaded": loaded,
                                   "shipped": self.shipped(self.key(pair))}))
        put("cold-service.json", dumps({"engine": engine, "release_version": self.release, "pid": MAC_ENGINE_PID + 1}))
        control = "1380|6d975e8198b652b07d71b9a3451629d1\n2598\n2597\n2596"
        put("cold-immediate.json", dumps({"terminated": 13, "request": "/v1/memory/list?project=trial",
                                          "results": [{"delay": delay, "status": 200, "body": "[]"}
                                                      for delay in (0, 1)]}))
        put("recovery.json", dumps({"manifest": "sha256:" + "8" * 64, "verified": "backup successfully verified\n",
                                    "info": "x", "source": control, "restored": control}))
        if nineteen:
            put("upgrade.log", COMPATIBLE)
            put("migrated-gin.txt", "t_gin|\n")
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
        sessions = iter(range(71_000, 72_000))  # one psql, and so one backend, per stage and mode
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
                backend = next(sessions)
                search[f"{stage}-{mode}"] = {
                    case: {"pid": backend, "queries": 12, "recall": 1.0, "returned": 0 if case == "empty" else 120,
                           "latencies": [1.0] * 12, "rssKiB": [14000, 15000], "peak_bytes": 20_000_000,
                           "peak_source": "ri_lifetime_max_phys_footprint"}
                    for case in CASES}
                search[f"{stage}-{mode}"]["sparse"]["statements"] = list(SPARSE)
        put("sql-search.json", dumps(search))
        put("http-search.log", dumps(self.serving()))
        put("cohorts-cohort.jsonl", fixture("cohort.log"))
        put("service.json", dumps({"health": {"status": "ok", "db": "up"}, "engine": engine, "version": self.release,
                                   "pid": MAC_ENGINE_PID, "partition": "off"}))
        put("engine-mapped.txt", f"candidate {MAC_ENGINE_PID} h  txt  REG  1,28 190073968 127297503 "
                                 f"/Volumes/eq/mac-arm64/candidate\n{engine}\n")

        def at(*names: str) -> list[str]:
            return [self.pair_path(pair, name) for name in names]

        upgrade = ("upgrade.log",) if nineteen else ()
        migrated = ("migrated-gin.txt",) if nineteen else ()
        self.areas[pair] = {
            "database": at("database.txt", "database.log", "recovery.json", "recovery.log", "cold-immediate.json",
                           "cold-service.json",
                           "indexes.tsv", "postgres.tsv", "template1.tsv", *upgrade) + [f"{self.arch}/audit-move.log"],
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

    def serving(self) -> dict:
        """``serving.py``'s one line: linux's fields and the source of the engine's peak."""
        return {**json.loads(fixture("http.log")), "engine_rss_source": ENGINE_PEAK_SOURCES[self.arch]}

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
        phase = {"oracle": oracle, "peak_rss": 20_000_000, "peak_source": PEAK_SOURCES[WINDOWS],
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
                   "unknown_calls": 0, "unknown_writes": 0,
                   "unknown_after": done, "unknown_failure": "", "engine_late_failure": "", "cookie_failure": "",
                   "missing_failure": ""}
        boot = {"pid": 22748, "version": {"release_version": self.release}, "health": {"status": "ok", "db": "up"}}
        record = {
            "pair": version,
            "database": {"server": server, "archive": "sha256:" + "9" * 64},
            "modules": {"backend_pid": "1000", "paths": paths, "mapped": mapped, "loaded": loaded, "worker": "42",
                        "shipped": self.shipped(key),
                        **({"amcheck": "gin_index_check passed, rolled back"} if nineteen else {})},
            "search": {"identity_corpus_version": identity, **fixtures,
                       "sql": {name: phase for _, name in STAGE_PHASES}},
            "indexes": {"fixture_gin_check": nineteen, "inventory": index_rows("nexus"),
                        **({"gin_checked": ["nexus|t_gin|"]} if nineteen else {})},
            "recovery": {"cold_restart": True, "recovered": {"identity_corpus_version": identity, **fixtures},
                         "workers": workers},
            "service": {"archive": engine, "executable": "sha256:" + sha(engine_archive()[1]),
                        "boot1": boot, "boot2": boot, "boot3": boot, "partition": "off",
                        "serving": self.serving(),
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
            **head, **{mode: {case: {"queries": 12, "recall": 1.0,
                                     **({"statements": list(SPARSE)}
                                        if case == "sparse" else {})}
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
        ran = "sha256:" + sha(engine_archive()[1])
        booted = f"modules PASS pid 36588\nboot_floor {{\"held\": true, \"missing\": []}}\nengine.loaded {ran}\n"
        peaks = "".join(f"memory read {when}\n" + "".join(
            f"backend {pid} peak {size} source PeakWorkingSet64 read {when}\n"
            for pid, size in ((3696, 17551360), (14584, 17514496)))
            for when in ("at engine boot", "after the drill"))
        for name in WINDOWS_ENGINE_LOGS:
            path = self.root / self.pair_path(pair, name)
            path.write_text(booted + path.read_text() + peaks)
        if nineteen:
            self.write(self.pair_path(pair, "audit-move-run.log"),
                       "Performing Consistency Checks\n*Clusters are compatible*\n" + booted + peaks)
        engine_drills = WINDOWS_ENGINE_DRILLS + (("audit-move",) if nineteen else ())
        drills = engine_drills + WINDOWS_PLAIN_DRILLS
        self._run_files(version, loaded, tuple(f"drills-{d}" for d in drills),
                        tuple(f"drills-{d}" for d in engine_drills), ran, WINDOWS_DRILL_PID)
        self.write(self.pair_path(pair, "drills.log"),
                   "".join(f"drill {d} PASS {version}\n" for d in ("pool", *drills)) + f"extra PASS {version}\n")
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
            "database": top(main, "backup1.json", "audit-move.log", *upgrade) + at("database.log", "recovery.log"),
            "modules": top(main) + at("align.log"),
            "recovery": top(main, ws1, held, "startup.json", f"{key}-worker.log")
            + at("exit.log", "busy.log", "archive.log", "finish.log"),
            "service": top(main, hs1, ss1, ss2) + at("contracts.log", "pool.log", "grace.log"),
            "indexes": top(main, "backup1.json") + at("indexes.log"),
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
            for entry in self.doc["matrix_extra"].values():
                for ref in entry["refs"]:
                    ref["sha256"] = "sha256:" + listed.get(ref["path"], "0" * 64)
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
    tree.doc["matrix_extra"].update({f"{name}@{MAC}": entry for name, entry in native.doc["matrix_extra"].items()})
    tree.pin()
    listed = dict(reversed(line.split("  ", 1)) for line in (root / "evidence.sha256").read_text().splitlines())
    for pair, row in tree.doc[MAC].items():
        row["evidence"] = {area: " ; ".join(f"file {p} sha256:{listed[p]}" for p in dict.fromkeys(paths))
                           for area, paths in native.areas[pair].items()}
    tree.save()
    return tree
