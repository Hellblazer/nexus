# SPDX-License-Identifier: AGPL-3.0-or-later
"""A one-platform qualification evidence tree laid out as the native mac-arm64 or windows-x64 harness writes it.

The file names and shapes follow the harness scripts and their 1.0.5 output (``mac-arm64/report.py`` and
``windows-x64/probe.py``), not the checker. Claims a native harness records nothing for are written as the
linux-arm64 excerpts under the Linux file names, in the pair's directory: the form the checker asks for.
"""
from __future__ import annotations

import io
import json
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
# The files a mac drill of its own run writes its engine and module record beside.
MAC_ENGINE_RUNS = ("cohorts", "supp", "writes", "paused", "drills")
MAC_LOGS = ("probe", "matrix", "cohorts", "supp", "writes", "paused")
MAC_DRILLS = ("database.log", "recovery.log", "worker.log", "exit.log", "busy.log", "archive.log", "finish.log",
              "contracts.log", "pool.log", "align.log", "indexes.log")
WINDOWS_DRILLS = ("database.log", "exit.log", "busy.log", "archive.log", "finish.log", "align.log",
                  "contracts.log", "pool.log", "grace.log")
WINDOWS_LOADED_RUNS = ("service", "startup", "backup", "hs1", "ws1", "ss1", "pause", "extra19", "drills")
WINDOWS_LOGS = ("database", "service", "startup", "backup1", "hs1", "ws1", "ss1")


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


STAMP = "Thu Dec 31 08:00:00 2026"


def run_line(name: str, index: int, version: str) -> str:
    """The line the harness's run log prints when a pair's run is complete."""
    key, out = version.replace("/", "-"), f"/Volumes/q/live/p{index}"
    return {
        "probe": f"{version} PASS", "matrix": f"passed {out}/latem1n2", "cohorts": f"cohort passed {index} 46000",
        "supp": "unknown + dangling PASS", "writes": f"{version} ping 1", "paused": f"AUTO PASS {out}/autoq7r8",
        "database": f"{STAMP} {key} database complete", "service": f"{STAMP} {key} svc2 complete",
        "startup": f"{key} passed", "backup1": f"{key} restored", "hs1": f"{STAMP} {key} hs1 complete",
        "ws1": f"{STAMP} {key} ws1 complete", "ss1": f"{STAMP} {key} ss1 complete",
    }[name] + "\n"


def dumps(value: object) -> str:
    return json.dumps(value, indent=1) + "\n"


def index_rows(database: str) -> list[str]:
    return [f"{database}|public|t|t_{method}|f|{method}|{{{ops}}}|t|f|f"
            for method, ops in (("btree", "int4_ops"), ("gin", "tsvector_ops"), ("hnsw", "vector_cosine_ops"))]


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
        self.write(f"{arch}/audit-move.log", fixture("audit-move.log"))
        self.write(f"{arch}/ci-checks.json", fixture("ci-checks.json"))
        for name in MAC_LOGS if arch == MAC else WINDOWS_LOGS:
            self.write(f"{arch}/{name}.log", "".join(run_line(name, i, v) for i, v in enumerate(pg.PAIRS)))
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
            text = self._adapt(fixture(name), version, "run.abcdef", loaded)
            if name == "align.log":  # a native bundle's libraries carry the platform's suffix
                text = text.replace(".so", pg.SUFFIX[self.arch])
            self.write(self.pair_path(pair, name), text)

    # -- mac-arm64 --------------------------------------------------------------------------------------------
    def _mac(self, version: str, loaded: dict[str, str], engine: str) -> None:
        full, vector = version.split("/")
        pair = short(version)
        nineteen = full.startswith("19")

        def put(name: str, text: str) -> None:
            self.write(self.pair_path(pair, name), text)

        self._drills(version, loaded, MAC_DRILLS)
        put("drills.log", "extra PASS\n")
        put("database.txt",
            f"{full}|{vector}|2.0|1.6|7725480859629205303|/x/live/db|on|C\n"
            f"PostgreSQL {full} on aarch64-apple-darwin27.0.0, 64-bit\n"
            f"pg_background|2.0|public\npg_trgm|1.6|nexus\nplpgsql|1.0|pg_catalog\nvector|{vector}|nexus\n")
        bundle = "/Volumes/eq/mac-arm64/b/bundle"
        mapped = [f"postgres 84972 h  txt  REG  1,28 100 101 {bundle}/bin/postgres"]
        mapped += [f"postgres 84972 h  txt  REG  1,28 100 102 {bundle}/lib/postgresql/{name}.dylib"
                   for name in loaded if name != "postgres"]
        mapped.append("postgres 84972 h  txt  REG  1,28 100 103 /usr/lib/dyld")
        result = (["gin_index_check passed"] if nineteen else []) + ["42", "'run':1", "84972|1|1|0"]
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
        put("sibling.txt", "fixed cookie replay PASS\nfixed missing replay PASS\n")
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
            for mode in MODES:
                search[f"{stage}-{mode}"] = {
                    case: {"recall": 1.0, "returned": 0 if case == "empty" else 120, "latencies": [1.0] * 12,
                           "rssKiB": [14000, 15000]}
                    for case in CASES}
        put("sql-search.json", dumps(search))
        put("http-search.log", fixture("http.log"))
        put("cohorts-cohort.jsonl", fixture("cohort.log"))
        service = dumps({"health": {"status": "ok", "db": "up"}, "engine": engine, "version": RELEASE})
        put("service.json", service)
        put("engine-mapped.txt",
            f"candidate 84183 h  txt  REG  1,28 190073968 127297503 /Volumes/eq/mac-arm64/candidate\n{engine}\n")
        for run in MAC_ENGINE_RUNS:
            put(f"{run}-service.json", service)
        for run in ("service", *MAC_ENGINE_RUNS, "startup", "sibling"):
            put(f"{run}-loaded.json", dumps(loaded))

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
                          "sql-search.json", "supp-dangling.json", "engine-mapped.txt", "service.json",
                          "contracts.log"),
            "indexes": at("indexes.json", "indexes.tsv", "gin.txt", "indexes.log", "postgres.tsv",
                          "template1.tsv", *migrated),
            "search": at("sql-search.json", "reconnect.json", "http-search.log", "cohorts-cohort.jsonl",
                         *(f"{s}.exact" for s, _ in STAGE_PHASES),
                         *(f"baseline-{s}.exact" for s, _ in STAGE_PHASES),
                         *(f"{s}-strict_order-all.plan" for s, _ in STAGE_PHASES)),
        }

    # -- windows-x64 --------------------------------------------------------------------------------------------
    def _windows(self, version: str, loaded: dict[str, str], engine: str) -> None:
        full, vector = version.split("/")
        pair = short(version)
        key = self.key(pair)
        nineteen = full.startswith("19")
        bundle = rf"C:\build\hand\db2\{key}\relocated\bundle"
        paths = {name: rf"{bundle}\bin\postgres.exe" if name == "postgres"
                 else rf"{bundle}\lib\postgresql\{name}.dll" for name in loaded}
        # A listing of every mapped image, which names the loader too.
        paths["ntdll"] = r"C:\Windows\System32\ntdll.dll"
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
                 "cohorts": {c: {"ms": [1.0] * 12, "recall_mean": 1.0, "plan": plan} for c in ("-1", "2", "99")}}
        done = report("4", completed=True)

        def fault(state: str) -> dict:
            return {"state": state, "before": report("1"), "resume": done, "replay": done}

        def retry(state: str) -> dict:
            return {"retry": f"retry:run x raised sqlstate={state}: ERROR", "initial": report("1"), "after": done}

        workers = {"cookie": fault("55000"), "missing": fault("42704"), "arm-cookie": retry("55000"),
                   "arm-missing": retry("42704"),
                   "unknown": [{"id": "data-move:arm-unknown", "what": "blocked: arm-unknown: waiting"}]}
        boot = {"version": {"release_version": RELEASE}, "health": {"status": "ok", "db": "up"}}
        record = {
            "pair": version,
            "database": {"server": server, "archive": "sha256:" + "9" * 64},
            "modules": {"paths": paths, "loaded": loaded, "worker": "42",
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
            "quarantine": "quarantine\n0", "cohorts": cohorts}))
        sibling = {"sibling_exited_blocker_held": "t|t"}
        self.write(f"{self.arch}/supplement/ws1-{key}.json", dumps({
            **head, "workers": {
                "cookie": {**fault("55000"), **sibling}, "missing": {**fault("42704"), **sibling},
                "late": {"state": "55000", "overlap": {"state": "57014"}, "initial": report("0"),
                         "after_retry": report("3"), "before": report("4"), "commit": "2026-12-31 08:09:42-08",
                         "resume": done, "replay": done}}}))
        self.write(f"{self.arch}/supplement/ss1-{key}.json", dumps({
            **head, **{mode: {case: {"recall": 1.0} for case in ("sparse", "filtered", "threshold", "empty")}
                       for mode in MODES}}))
        self.write(f"{self.arch}/pause/pause1-{key}.json", dumps({
            **head, "pause": {
                "state": "55000", "initial": report("0"), "overlap": {"state": "57014"},
                "success": "NOTICE:  run for label win-paused is paused; resume it", "after_success": report("3"),
                "before_release": report("3"), "held": "1", "move_pending": "1", "no_call": True,
                "commit": "2026-12-31 08:17:29-08", "after_exit": report("4"), "final": done, "replay": done,
                "boundaries": "5|4|4", "writes": "4|4"}}))
        self.write(f"{self.arch}/pause/{key}-pause.log", f"PAUSED PASS {key}\n")
        self.write(f"{self.arch}/{key}-worker.log", f"boot passed\nunknown passed\n{STAMP} {key} extra19 complete\n")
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
        self.write(self.pair_path(pair, "drills.log"), "extra PASS\n")
        for stage, _ in STAGE_PHASES:
            self.write(self.pair_path(pair, f"baseline-{stage}.exact"), oracle + "\n")
        service = dumps({"engine": engine, "version": RELEASE})
        for run in ("extra19", "drills"):
            self.write(self.pair_path(pair, f"{run}-service.json"), service)
        for run in WINDOWS_LOADED_RUNS:
            self.write(self.pair_path(pair, f"{run}-loaded.json"), dumps(loaded))

        def at(*names: str) -> list[str]:
            return [self.pair_path(pair, name) for name in names]

        def top(*names: str) -> list[str]:
            return [f"{self.arch}/{name}" for name in names]

        main = f"{key}.json"
        hs1, ws1, ss1 = (f"supplement/{n}-{key}.json" for n in ("hs1", "ws1", "ss1"))
        held = f"pause/pause1-{key}.json"
        upgrade = ("product-upgrade.log", "migration-upgrade.log") if nineteen else ()
        self.areas[pair] = {
            "database": top(main, "backup1.json", "audit-move.log", *upgrade) + at("database.log"),
            "modules": top(main) + at("align.log"),
            "recovery": top(main, ws1, held, "startup.json", f"{key}-worker.log")
            + at("exit.log", "busy.log", "archive.log", "finish.log"),
            "service": top(main, hs1, ss1) + at("contracts.log", "pool.log", "grace.log"),
            "indexes": top(main, "backup1.json"),
            "search": top(main, hs1, ss1) + at(*(f"baseline-{s}.exact" for s, _ in STAGE_PHASES)),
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
