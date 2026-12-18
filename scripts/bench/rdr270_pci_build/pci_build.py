#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""RDR-270 Step 3b (nexus-w47y6.15): how long the engine takes to build a per-collection index (PCI), and how many bytes it takes.

The build is the engine's own. A local PG 17 + pgvector cluster is migrated by the gate jar, collections of N rows are loaded by SQL
(768-d bge-base-en-v15-768 and 1024-d voyage-context-3 leaves, 64 seeded centroids plus noise, 40 md5 tokens of text, as the RDR-270
search bench's loader does), and the engine is booted with NX_SEARCH_PCI=1 and a low NX_SEARCH_PCI_BUILD_MIN_ROWS so its reconciler builds
one PCI per collection with PciBuilderSession's statement (CREATE INDEX CONCURRENTLY ... USING hnsw (embedding_<d> nexus.vector_cosine_ops)
WITH (m = 16, ef_construction = 64) WHERE collection_id = <id>, maintenance_work_mem as PciBuildMemory sets it). The build wall seconds are
the engine log's own pci_build_start to pci_index_built timestamps (no product code is touched); the bytes are pg_relation_size of the index.
A sampler thread records how many parallel workers PG ran during the builds.

The same DDL is then timed directly (``direct`` phase), as CREATE INDEX CONCURRENTLY with parallel workers and with none, and as a plain
CREATE INDEX, on the first collection of each size, so the engine figure can be read against the bare statement.

Phases (all run on a lab host under lab-remote; state and results live under --root):
  provision  initdb, migrate with the gate jar (NX_SEARCH_PCI=0), mint the tenant
  load       --spec SIZE:COUNT,... (per dim)
  build      engine builds (--label runN); drops the PCIs of the target collections first
  direct     the bare statements
  all        provision, load 1k/10k/50k, build x2, direct, then 100k when a 50k build took under 120 s
Results: <root>/results.jsonl (one json per build or direct run) and <root>/env.json.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import socket
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO))

JAR = REPO / "service" / "target" / "nexus-service-1.0-SNAPSHOT.jar"
ROOT_TOKEN = "rdr270-pci-root-token"
TENANT = "nexus"
DIMS = {768: "bge-base-en-v15-768", 1024: "voyage-context-3"}
BATCH = 10_000
STREAMS = 6
BUILD_MIN_ROWS = 1000

# The 2026-11-20 fork's settings (rdr229_p32/local_store.py FORK_CONF); maintenance_work_mem here is overridden per session by the engine.
PG_CONF = """
listen_addresses = '127.0.0.1'
unix_socket_directories = ''
max_connections = 60
shared_buffers = 5GB
maintenance_work_mem = 512MB
max_parallel_maintenance_workers = 2
max_parallel_workers = 8
max_worker_processes = 8
work_mem = 128MB
max_wal_size = 5GB
min_wal_size = 80MB
checkpoint_timeout = 600s
full_page_writes = on
fsync = on
synchronous_commit = on
wal_level = replica
random_page_cost = 1.1
autovacuum = on
track_io_timing = on
default_toast_compression = pglz
"""
SVC_ROLE_SQL = """
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nexus_svc') THEN
    CREATE ROLE nexus_svc LOGIN PASSWORD 'nexus_svc_pass' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;
END $$;
"""
TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3})")


def log(msg: str) -> None:
    sys.stderr.write(f"pci_build: {time.strftime('%H:%M:%S')} {msg}\n")
    sys.stderr.flush()


def q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Pg:
    def __init__(self, bin_dir: Path, pgdata: Path, port: int) -> None:
        self.bin, self.pgdata, self.port = bin_dir, str(pgdata), str(port)

    def base(self, db: str = "nexus") -> list[str]:
        return [str(self.bin / "psql"), "-X", "-h", "127.0.0.1", "-p", self.port, "-U", "postgres", "-d", db]

    def sql(self, text: str, *, check: bool = True, timeout: float = 7200, db: str = "nexus") -> str:
        p = subprocess.run(self.base(db) + ["-q", "-t", "-A", "-v", "ON_ERROR_STOP=1", "-f", "-"], input=text, capture_output=True,
                           text=True, timeout=timeout)
        if check and p.returncode != 0:
            raise RuntimeError(f"psql failed rc={p.returncode}: {p.stderr[-3000:]}")
        return p.stdout if p.returncode == 0 else p.stdout + p.stderr

    def ctl(self, *args: str) -> None:
        p = subprocess.run([str(self.bin / "pg_ctl"), "-D", self.pgdata, *args], capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError(f"pg_ctl {args} failed: {p.stdout[-1000:]} {p.stderr[-1500:]}")

    def start(self) -> None:
        self.ctl("-l", str(Path(self.pgdata) / "pg.log"), "-w", "-t", "600", "-o", f"-p {self.port}", "start")

    def stop(self) -> None:
        self.ctl("-m", "fast", "-w", "-t", "600", "stop")


class Engine:
    """The gate jar as a child in its own process group; only that group is signalled."""

    def __init__(self, pg: Pg, port: int, log_path: Path, env_extra: dict, heap: str = "4g") -> None:
        self.pg, self.port, self.log_path = pg, port, log_path
        env = {**os.environ, "NX_SERVICE_TOKEN": ROOT_TOKEN, "NX_SERVICE_PORT": str(port),
               "NX_DB_URL": f"jdbc:postgresql://127.0.0.1:{pg.port}/nexus", "NX_DB_USER": "nexus_svc", "NX_DB_PASS": "nexus_svc_pass",
               "NX_DB_ADMIN_URL": f"jdbc:postgresql://127.0.0.1:{pg.port}/nexus", "NX_DB_ADMIN_USER": "postgres", "NX_DB_ADMIN_PASS": "",
               "NX_REAPER_ENABLED": "false"}
        env.pop("NX_STORAGE_BACKEND", None)
        env.update(env_extra)
        self.cmd = ["java", "-Duser.timezone=UTC", f"-Xmx{heap}", "-jar", str(JAR)]
        self.env = env
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        self.proc = subprocess.Popen(self.cmd, env=self.env, stdout=open(self.log_path, "wb"), stderr=subprocess.STDOUT,  # noqa: SIM115
                                     start_new_session=True)

    def status(self) -> dict | None:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/v1/status", timeout=2) as r:
                body = json.loads(r.read())
            return body if isinstance(body, dict) else None
        except (OSError, urllib.error.URLError, ValueError):
            return None

    def wait_ready(self, timeout: float = 900) -> float:
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.proc.poll() is not None:
                raise RuntimeError(f"engine exited rc={self.proc.returncode}: {self.tail()}")
            body = self.status()
            if body is not None:
                floor = body.get("boot_floor")
                if not isinstance(floor, dict) or floor.get("held") is True:
                    return time.time() - t0
            time.sleep(1)
        raise TimeoutError(f"engine not ready after {timeout}s: {self.tail()}")

    def tail(self, n: int = 3000) -> str:
        try:
            return self.log_path.read_text(errors="replace")[-n:]
        except OSError:
            return ""

    def stop(self) -> None:
        if self.proc is None or self.proc.poll() is not None:
            return
        os.killpg(self.proc.pid, signal.SIGTERM)  # the group this run started, nothing else
        try:
            self.proc.wait(60)
        except subprocess.TimeoutExpired:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait(30)


def http_json(port: int, path: str, body: dict) -> tuple[int, dict | str]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {ROOT_TOKEN}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            txt = r.read().decode()
            return r.status, (json.loads(txt) if txt else {})
    except urllib.error.HTTPError as e:
        txt = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(txt)
        except ValueError:
            return e.code, txt


def load_state(root: Path) -> dict:
    f = root / "state.json"
    return json.loads(f.read_text()) if f.exists() else {}


def save_state(root: Path, state: dict) -> None:
    (root / "state.json").write_text(json.dumps(state, indent=2))


def append_result(root: Path, rec: dict) -> None:
    with open(root / "results.jsonl", "a") as fh:
        fh.write(json.dumps(rec) + "\n")


def read_results(root: Path) -> list[dict]:
    f = root / "results.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines() if x.strip()] if f.exists() else []


def pg_for(root: Path) -> Pg:
    st = load_state(root)
    return Pg(Path(st["bin"]), root / "pgdata", st["port"])


def cname(dim: int, size: int, k: int) -> str:
    return f"knowledge__1-{size // 1000}{k:02d}__{DIMS[dim]}__v1"


# --- provision ---------------------------------------------------------------------------------------------------------------------

def phase_provision(root: Path, heap: str) -> None:
    state = load_state(root)
    if state.get("provisioned"):
        log("already provisioned")
        return
    if not JAR.exists():
        raise SystemExit(f"no gate jar at {JAR}: run scripts/build-gate-jar.sh first")
    from tests.db._service_fixture import pg_bin_dir  # noqa: PLC0415

    bin_dir = Path(pg_bin_dir())
    pgdata = root / "pgdata"
    subprocess.run([str(bin_dir / "initdb"), "-D", str(pgdata), "-U", "postgres", "-A", "trust", "-E", "UTF8", "--locale=C"], check=True,
                   capture_output=True, text=True)
    with open(pgdata / "postgresql.conf", "a") as fh:
        fh.write(PG_CONF)
    port = free_port()
    state.update(bin=str(bin_dir), port=port)
    pg = Pg(bin_dir, pgdata, port)
    pg.start()
    try:
        pg.sql("CREATE DATABASE nexus;", db="postgres")
        pg.sql(SVC_ROLE_SQL)
        eng = Engine(pg, free_port(), root / "engine-provision.log", {"NX_SEARCH_PCI": "0"}, heap)
        eng.start()
        try:
            log(f"engine ready after {eng.wait_ready():.0f}s")
            code, body = http_json(eng.port, "/v1/tenants/create", {"name": TENANT})
            if code != 200 or not isinstance(body, dict) or not body.get("token"):
                raise RuntimeError(f"tenant create failed: {code} {body}")
        finally:
            eng.stop()
        pg.sql("CHECKPOINT")
        env = {"pg_version": pg.sql("SELECT version()").strip(),
               "pgvector": pg.sql("SELECT extversion FROM pg_extension WHERE extname = 'vector'").strip(),
               "pg_settings": {k: pg.sql(f"SHOW {k}").strip() for k in ("shared_buffers", "maintenance_work_mem", "max_parallel_maintenance_workers",
                                                                       "max_parallel_workers", "max_worker_processes", "wal_compression")},
               "leaves": pg.sql("SELECT inhrelid::regclass FROM pg_inherits WHERE inhparent = 'nexus.chunks'::regclass").split()}
        (root / "env.json").write_text(json.dumps(env, indent=2))
    finally:
        pg.stop()
    state["provisioned"] = True
    save_state(root, state)
    log("provisioned; cluster stopped")


# --- load --------------------------------------------------------------------------------------------------------------------------

def phase_load(root: Path, dim: int, spec: dict[int, int]) -> None:
    state = load_state(root)
    done = state.setdefault("loaded", {})
    pg = pg_for(root)
    pg.start()
    try:
        model = DIMS[dim]
        pg.sql(f"CREATE SCHEMA IF NOT EXISTS pci_load; SELECT setseed(0.270);\n"
               f"CREATE TABLE IF NOT EXISTS pci_load.centroids_{dim} AS SELECT k, array_agg((random() - 0.5)::real ORDER BY j) AS v "
               f"FROM generate_series(0, 63) k, generate_series(1, {dim}) j GROUP BY k;")
        rows: dict[str, int] = {}
        for size, count in spec.items():
            for k in range(count):
                if f"{dim}:{size}:{k}" not in done:
                    rows[cname(dim, size, k)] = size
        if not rows:
            log(f"dim {dim}: nothing to load")
            return
        vals = ",\n".join(f"({q(TENANT)}, {q(c)}, 'knowledge', {q(c.split('__')[1])}, {q(model)}, 'v1', 'live', '', {dim})" for c in sorted(rows))
        pg.sql("INSERT INTO nexus.catalog_collections (tenant_id, name, content_type, owner_id, embedding_model, model_version, "
               f"lifecycle_state, superseded_by, dimension) VALUES\n{vals};")
        work = []
        for rank, (coll, n) in enumerate(sorted(rows.items()), 1):
            for lo in range(0, n, BATCH):
                hi = min(n, lo + BATCH) - 1
                work.append(f"""SELECT setseed({(rank * 7919 + lo + dim) % 100000 / 100000.0});
INSERT INTO nexus.chunks (tenant_id, collection, collection_id, chash, chunk_text, embedding_{dim}, embedding_model, metadata, retention)
SELECT {q(TENANT)}, {q(coll)}, r.collection_id, sha256(convert_to({q(coll)} || '/' || g, 'UTF8')),
       (SELECT string_agg(md5({q(coll)} || '/' || g || '/' || j), ' ') FROM generate_series(1, 40) j),
       (SELECT array_agg(c.v[j] + ((random() - 0.5) * 0.35)::real ORDER BY j) FROM pci_load.centroids_{dim} c,
               generate_series(1, {dim}) j WHERE c.k = (hashtext({q(coll)}) + g / 50) & 63)::nexus.vector,
       {q(model)}, jsonb_build_object('source_path', '/rdr270/' || {q(coll)} || '/' || (g % 100)), 'full'
  FROM generate_series({lo}, {hi}) g,
       (SELECT collection_id FROM nexus.catalog_collections WHERE tenant_id = {q(TENANT)} AND name = {q(coll)}) r;""")
        files = []
        for i in range(STREAMS):
            f = root / f"load-{dim}-{i}.sql"
            f.write_text("SET synchronous_commit = off;\n" + "\n".join(work[i::STREAMS]) + "\n")
            files.append(f)
        t0 = time.time()
        procs = [subprocess.Popen(pg.base() + ["-q", "-v", "ON_ERROR_STOP=1", "-f", str(f)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True) for f in files]
        for p in procs:
            out, _ = p.communicate()
            if p.returncode != 0:
                raise RuntimeError(f"load stream failed: {out[-2000:]}")
        log(f"dim {dim}: loaded {sum(rows.values())} rows in {len(rows)} collections in {time.time() - t0:.0f}s")
        for size, count in spec.items():
            for k in range(count):
                done[f"{dim}:{size}:{k}"] = cname(dim, size, k)
        got = {c: int(pg.sql(f"SELECT count(*) FROM nexus.chunks WHERE tenant_id = {q(TENANT)} AND collection = {q(c)}").strip()) for c in rows}
        bad = {c: (got[c], rows[c]) for c in rows if got[c] != rows[c]}
        if bad:
            raise RuntimeError(f"row counts differ: {bad}")
        pg.sql("VACUUM (ANALYZE) nexus.catalog_collections; VACUUM (ANALYZE) nexus.chunks; CHECKPOINT;")
        save_state(root, state)
    finally:
        pg.stop()


# --- engine build ------------------------------------------------------------------------------------------------------------------

def parse_log(path: Path) -> dict:
    """Per index: start/end timestamps from pci_build_start / pci_index_built, the build memory line."""
    starts: dict[str, tuple[float, dict]] = {}
    built: dict[str, float] = {}
    mem = None
    failed = []
    for ln in path.read_text(errors="replace").splitlines():
        m = TS.match(ln)
        if not m or "event=" not in ln:
            continue
        t = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S,%f").timestamp()
        kv = dict(re.findall(r"(\w+)=(\"[^\"]*\"|\S+)", ln.split(" - ", 1)[-1]))
        ev = kv.get("event")
        if ev == "pci_build_start":
            starts[kv["index"]] = (t, kv)
        elif ev == "pci_index_built":
            built[kv["index"]] = t
        elif ev == "pci_build_memory":
            mem = kv
        elif ev in ("pci_build_failed", "pci_build_failing", "pci_build_shared_memory_short"):
            failed.append(ln[:300])
    return {"starts": starts, "built": built, "mem": mem, "failed": failed}


class Sampler(threading.Thread):
    """Samples pg_stat_activity: the most parallel workers seen at once, and the samples that saw a CREATE INDEX running."""

    def __init__(self, pg: Pg) -> None:
        super().__init__(daemon=True)
        self.pg, self.stop_flag = pg, threading.Event()
        self.max_workers = 0
        self.build_samples = 0

    def run(self) -> None:
        sql = ("SELECT count(*) FILTER (WHERE backend_type = 'parallel worker'), count(*) FILTER (WHERE backend_type = 'client backend' "
               "AND query ILIKE 'CREATE INDEX%') FROM pg_stat_activity WHERE datname = 'nexus'")
        while not self.stop_flag.wait(0.5):
            try:
                a, b = self.pg.sql(sql).strip().split("|")
            except Exception:  # noqa: BLE001  (a sample lost at shutdown is not a result)
                continue
            if int(b) > 0:
                self.build_samples += 1
                self.max_workers = max(self.max_workers, int(a))


def collections_of(root: Path, sizes: set[int] | None) -> dict[str, tuple[int, int]]:
    """name -> (dim, rows) of the loaded collections, optionally restricted to sizes."""
    out = {}
    for key, name in load_state(root).get("loaded", {}).items():
        dim, size, _ = (int(x) for x in key.split(":"))
        if sizes is None or size in sizes:
            out[name] = (dim, size)
    return out


def drop_pcis(pg: Pg, names: list[str]) -> int:
    ids = pg.sql("SELECT collection_id FROM nexus.catalog_collections WHERE tenant_id = " + q(TENANT) + " AND name = ANY(ARRAY["
                 + ",".join(q(n) for n in names) + "])").split()
    n = 0
    for r in pg.sql("SELECT n.nspname || '.' || c.relname || '|' || pg_get_indexdef(c.oid) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relkind = 'i' AND c.relname LIKE 'pci\\_%'").splitlines():
        name, _, d = r.partition("|")
        m = re.search(r"collection_id = '?(\d+)'?", d)
        if m and m.group(1) in ids:
            pg.sql(f"DROP INDEX {name}")
            n += 1
    return n


def phase_build(root: Path, label: str, sizes: set[int] | None, heap: str, timeout: float) -> None:
    targets = collections_of(root, sizes)
    pg = pg_for(root)
    pg.start()
    try:
        dropped = drop_pcis(pg, list(targets))
        pg.sql("CHECKPOINT")
        log(f"{label}: dropped {dropped} PCIs of the {len(targets)} target collections")
        env_extra = {"NX_SEARCH_PCI": "1", "NX_SEARCH_PCI_BUILD_MIN_ROWS": str(BUILD_MIN_ROWS), "NX_SEARCH_PCI_MAX_PER_LEAF": "1000",
                     "NX_SEARCH_PCI_SWEEP_SECONDS": "60"}
        elog = root / f"engine-{label}.log"
        eng = Engine(pg, free_port(), elog, env_extra, heap)
        sampler = Sampler(pg)
        sampler.start()
        eng.start()
        try:
            log(f"{label}: engine ready after {eng.wait_ready():.0f}s; waiting for {len(targets)} builds")
            t0 = time.time()
            while time.time() - t0 < timeout:
                if eng.proc.poll() is not None:
                    raise RuntimeError(f"engine died: {eng.tail()}")
                pl = parse_log(elog)
                if sum(1 for n in targets if any(v[1].get("collection") == n and i in pl["built"] for i, v in pl["starts"].items())) >= len(targets):
                    break
                time.sleep(5)
            else:
                log(f"{label}: TIMEOUT after {timeout}s")
        finally:
            sampler.stop_flag.set()
            eng.stop()
        pl = parse_log(elog)
        pg.sql("CHECKPOINT")
        recorded = 0
        for idx, (t_start, kv) in sorted(pl["starts"].items(), key=lambda kv_: kv_[1][0]):
            coll = kv.get("collection")
            if coll not in targets or idx not in pl["built"]:
                continue
            dim, size = targets[coll]
            nbytes = int(pg.sql(f"SELECT pg_relation_size(c.oid) FROM pg_class c WHERE c.relname = {q(idx)} AND c.relkind = 'i'").strip())
            rows = int(pg.sql(f"SELECT count(*) FROM nexus.chunks WHERE tenant_id = {q(TENANT)} AND collection = {q(coll)}").strip())
            secs = pl["built"][idx] - t_start
            append_result(root, {"kind": "engine", "label": label, "dim": dim, "collection": coll, "index": idx, "rows": rows,
                                 "build_s": round(secs, 3), "index_bytes": nbytes, "bytes_per_row": round(nbytes / rows, 1),
                                 "ms_per_row": round(secs * 1000 / rows, 3), "by_id": kv.get("by_id"),
                                 "maintenance_work_mem_mb": (pl["mem"] or {}).get("maintenance_work_mem_mb"),
                                 "mem_source": (pl["mem"] or {}).get("source"), "max_parallel_workers_seen": sampler.max_workers,
                                 "build_samples": sampler.build_samples})
            recorded += 1
        if pl["failed"]:
            log(f"{label}: failure lines in the engine log: {pl['failed'][:3]}")
        log(f"{label}: recorded {recorded} of {len(targets)} builds")
    finally:
        pg.stop()


# --- direct DDL --------------------------------------------------------------------------------------------------------------------

def phase_direct(root: Path, sizes: set[int] | None, mwm_list: list[str] | None = None) -> None:
    results = [r for r in read_results(root) if r["kind"] == "engine"]
    pg = pg_for(root)
    pg.start()
    try:
        for coll, (dim, size) in sorted(collections_of(root, sizes).items(), key=lambda kv: (kv[1][0], kv[1][1], kv[0])):
            if not coll.endswith("__v1") or f"1-{size // 1000}00__" not in coll:   # k = 0 of each size
                continue
            mem_mb = next((r["maintenance_work_mem_mb"] for r in results if r.get("maintenance_work_mem_mb")), "512")
            variants = (("cic_parallel", "CREATE INDEX CONCURRENTLY", 2), ("cic_serial", "CREATE INDEX CONCURRENTLY", 0),
                        ("plain_parallel", "CREATE INDEX", 2), ("plain_serial", "CREATE INDEX", 0))
            if mwm_list:   # the memory sweep: only the engine's statement (CIC, 2 workers), at each maintenance_work_mem asked for
                variants = tuple((f"cic_parallel_mwm{m}", "CREATE INDEX CONCURRENTLY", 2) for m in mwm_list)
            cid = pg.sql(f"SELECT collection_id FROM nexus.catalog_collections WHERE tenant_id = {q(TENANT)} AND name = {q(coll)}").strip()
            leaf = pg.sql(f"SELECT tableoid::regclass FROM nexus.chunks WHERE collection_id = {cid} LIMIT 1").strip()
            rows = int(pg.sql(f"SELECT count(*) FROM {leaf} WHERE collection_id = {cid}").strip())
            for variant, ddl, workers in variants:
                if variant.startswith("cic_parallel_mwm"):
                    mem_mb = variant.removeprefix("cic_parallel_mwm")
                name = f"bench_{dim}_{size}_{variant}"
                out = pg.sql(f"""SET maintenance_work_mem = '{mem_mb}MB';
SET max_parallel_maintenance_workers = {workers};
SELECT 'T0|' || extract(epoch FROM clock_timestamp());
{ddl} {name} ON {leaf} USING hnsw (embedding_{dim} nexus.vector_cosine_ops) WITH (m = 16, ef_construction = 64) WHERE collection_id = '{cid}';
SELECT 'T1|' || extract(epoch FROM clock_timestamp());
SELECT 'SZ|' || pg_relation_size('nexus.{name}'::regclass);
DROP INDEX nexus.{name};""")
                kv = dict(x.split("|") for x in out.split() if "|" in x)
                secs = float(kv["T1"]) - float(kv["T0"])
                nbytes = int(kv["SZ"])
                append_result(root, {"kind": "direct", "variant": variant, "dim": dim, "collection": coll, "rows": rows, "build_s": round(secs, 3),
                                     "index_bytes": nbytes, "bytes_per_row": round(nbytes / rows, 1), "ms_per_row": round(secs * 1000 / rows, 3),
                                     "maintenance_work_mem_mb": str(mem_mb), "max_parallel_maintenance_workers": workers})
                log(f"direct {variant} dim={dim} rows={rows}: {secs:.2f}s {nbytes} B")
    finally:
        pg.stop()


# --- report ------------------------------------------------------------------------------------------------------------------------

def phase_report(root: Path) -> None:
    res = read_results(root)
    print("kind,dim,variant_or_label,rows,collection,build_s,index_bytes,bytes_per_row,ms_per_row")
    for r in sorted(res, key=lambda r: (r["kind"], r["dim"], r["rows"], r.get("label", r.get("variant", "")), r["collection"])):
        print(",".join(str(x) for x in (r["kind"], r["dim"], r.get("label", r.get("variant")), r["rows"], r["collection"], r["build_s"],
                                         r["index_bytes"], r["bytes_per_row"], r["ms_per_row"])))
    print()
    for kind in ("engine", "direct"):
        by: dict[tuple, list[dict]] = {}
        for r in res:
            if r["kind"] == kind:
                by.setdefault((r["dim"], r["rows"], r.get("variant", "")), []).append(r)
        for (dim, rows, var), rs in sorted(by.items()):
            s = [r["build_s"] for r in rs]
            print(f"{kind} dim={dim} rows={rows} {var} n={len(rs)} build_s median={statistics.median(s):.2f} min={min(s):.2f} max={max(s):.2f} "
                  f"bytes/row median={statistics.median(r['bytes_per_row'] for r in rs):.0f} ms/row median={statistics.median(r['ms_per_row'] for r in rs):.3f}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--phase", default="all", choices=("provision", "load", "build", "direct", "report", "all"))
    ap.add_argument("--dim", type=int, action="append", help="load: a dim (768 or 1024); repeatable")
    ap.add_argument("--spec", default="1000:3,10000:3,50000:2", help="load: SIZE:COUNT,...")
    ap.add_argument("--sizes", default="", help="build/direct: sizes to include (comma separated); default all loaded")
    ap.add_argument("--label", default="run1")
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--heap", default="4g")
    ap.add_argument("--timeout", type=float, default=5400)
    ap.add_argument("--mwm", default="", help="direct: comma separated maintenance_work_mem MB values; runs the engine's statement at each")
    a = ap.parse_args()
    root = a.root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    spec = {int(s): int(c) for s, c in (x.split(":") for x in a.spec.split(","))}
    sizes = {int(s) for s in a.sizes.split(",") if s} or None
    dims = a.dim or [768, 1024]
    if a.phase == "provision":
        phase_provision(root, a.heap)
    elif a.phase == "load":
        for d in dims:
            phase_load(root, d, spec)
    elif a.phase == "build":
        phase_build(root, a.label, sizes, a.heap, a.timeout)
    elif a.phase == "direct":
        phase_direct(root, sizes, [m for m in a.mwm.split(",") if m] or None)
    elif a.phase == "report":
        phase_report(root)
    else:
        phase_provision(root, a.heap)
        for d in dims:
            phase_load(root, d, spec)
        base = set(spec)
        for n in range(1, a.runs + 1):
            phase_build(root, f"run{n}", base, a.heap, a.timeout)
        phase_direct(root, base)
        big = [r["build_s"] for r in read_results(root) if r["kind"] == "engine" and r["rows"] == 50000]
        if big and max(big) < 120:
            log(f"50k builds took at most {max(big):.0f}s: adding 100k")
            for d in dims:
                phase_load(root, d, {100000: 1})
            for n in range(1, a.runs + 1):
                phase_build(root, f"big{n}", {100000}, a.heap, a.timeout)
            phase_direct(root, {100000})
        else:
            log(f"50k builds took {max(big) if big else 'n/a'}s: no 100k")
        phase_report(root)
    return 0


if __name__ == "__main__":
    sys.exit(main())
