#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Upgrade-boot write gate: bytes an engine upgrade writes on its first boot (nexus-f3yqd.1).

Two upgrades in a row rewrote user data for about 20 minutes on the first boot, and nothing measured
it. This builds the state a user of the previous release holds, then boots the new engine on it and
counts what PG writes from the moment the cluster starts until the engine is ready and idle.

Old state, the way users got it: ``uvx --from conexus==<prev>`` runs ``nx init`` (the real acquire
route: that release's pinned engine binary and PG bundle) under an isolated ``NEXUS_CONFIG_DIR``,
seeds it through that client (``scripts/upgrade_boot_seed.py``; large collections that pass the PCI
build threshold at its default, one small control, and a small repo through ``nx index repo``), and
waits until the old engine has built its indexes and gone idle. Then ``nx daemon service stop
--with-pg``.

Bundle refresh (nexus-c3y18.12). A real ``nx upgrade`` replaces an old install's PostgreSQL bundle before the new
engine starts (``nexus.daemon.pg_bundle_refresh``: bundles from engine 0.1.190 on carry pg_background). Without it
every RDR-229 data move parks "pg_background is not installed", the chunk stamp never runs, and since cb0c62da7d the
PCI count (it reads ``chunks.collection_id``) finds nothing to build. So, between the old stop and the first new boot,
the harness decides as ``nx upgrade`` does: ``prepare_refresh`` / ``apply_refresh`` (run in a child process under the
harness's config dir) swap in the bundle of ``--bundle-tag`` (default: the engine tag this checkout's client pins)
whenever its archive digest differs from the one in place, pg_background or not. Leg A therefore swaps too when the
8.6.0 bundle is not the pinned one, and records ``ran`` false ("already current") only when nx upgrade swaps nothing
either. The install must end with pg_background, an archive sidecar naming the asked tag, and no WAL from the refresh
(PG is stopped), or the harness exits 2. ``--no-bundle-refresh`` keeps the old no-refresh boot on purpose. The WAL
baseline (``checkpoint_lsn``) is read from the stopped cluster AFTER the swap, so nothing the refresh does counts
against ``--ceiling-boot``. The report's ``bundle_refresh`` records whether it ran, the bundle in place before and
after (extraction marker, archive tag and digest, pg_background), and both baselines.

New boot, the way users get it: this checkout's client runs ``nx daemon service start`` on the same
config dir with ``NEXUS_SERVICE_JAR`` naming the new engine, through the same supervisor.

What is counted. WAL bytes are an LSN difference: the old cluster's shutdown checkpoint
(``pg_controldata``) to ``pg_current_wal_lsn()``, so every byte the new boot logs counts, migrations
included, with no reset hook between the PG start and Liquibase. ``pg_stat_io`` writes and extends
are reported beside it, measured from the first sample after PG accepts connections. Phases:
``migrate`` is PG up to the engine's HTTP bind, ``ready`` is up to ``/health`` 200, ``settle`` is up to
idle. Idle means all of: ``/v1/status`` ``boot_work`` empty (absent on engines that predate it is
taken as empty) or holding only parked data moves (``blocked:`` for a missing prerequisite, or ``paused:``;
reported as ``parked_moves``, never gated; a ``failed:`` move fails the leg; Sam 2026-11-21), the standing
condition ``id-unique-index-held`` or the restart notice ``rdr229-restart`` (visible and safe to stop, not work;
neither is a data move, so neither counts as a working move for the pacing, sizing or stuck-vs-slow rules), no rows in ``pg_stat_progress_create_index`` or ``pg_stat_progress_vacuum``, and WAL
growth under ``--idle-wal-bytes`` over the last ``--idle-window`` seconds; and, unless
``--no-reconcile-wait``, a completed PCI reconcile pass in this boot's engine log plus the PCI end state (a
valid ``pci_`` index for each large seeded collection, none INVALID). The byte bounds gate migrate + ready of
the upgrade boot and of the plain reboot, nothing after ready (see Bounds below); the phases name where a
regression is. The bounds gate WAL only: data-file writes that are not
WAL-logged (an index build's own heap and index pages beyond WAL, temp files) show in the reported
``pg_stat_io`` figures, which are not gated.

Every boot is followed by a second one on the same data dir: a same-version ``reboot`` after a good
upgrade, a ``retry`` after a failed one (does the failure repeat), a ``resume`` after a mid-queue restart.
Each boot also runs ``nx doctor`` from ``/health`` 200 and records how long it took (``--doctor-capture``
adds a py-spy profile, a DEBUG log and ``pg_stat_activity`` samples).

Old-state variants. ``--prev-client`` picks the release (8.0.0 holds PCI indexes; 7.76.0, engine 0.1.156,
predates PCI, so the upgrade builds every one; 7.72.1, engine 0.1.149, predates the vectors-030 walk).
``--rot SHAPE[,..]|all`` plants named store-rot shapes (``ROT_SHAPES``) before the old stop, each with a
non-vacuity presence count. ``--interrupt-build`` kills the old engine mid ``pci_`` build and requires an
INVALID index afterwards. ``--prepare-only --work DIR`` builds and stops the old state for another gate.

Restart leg. ``--restart-mid-queue K`` stops the upgrade boot once its Kth ``pci_`` build has started
(``--restart-mode graceful``: ``nx daemon service stop``, PG up, a user's path; ``kill``: SIGKILL of the
supervisor and engine; ``with-pg``: PG down too). A build is (index, backend pid): the same pair after the
restart is a kept build, a new pid is a rebuild. With PG up the pass rule wants nothing killed, rebuilt or
built twice and every kept build adopted (``pci_anchor_adopted``); with PG down, each in-flight index
rebuilt exactly once. A second boot whose measurement did not finish leaves the resume unmeasured (``resume_ok``
null): exit 2 when it raised a harness error (the wait for idle ran out, for one), 1 (``boot-failed``) when it never
reached ready, the wait for ``/health`` running out included, and 1 (``data-move-never-finished``) on a stuck data
move. ``--max-wait`` defaults to 7200 s on this leg, 2400 s otherwise.

Bounds: ``--ceiling-boot`` gates the upgrade boot's migrate + ready WAL (``boot_wal_bytes``; the release gate
is 64 MiB, accepted by Sam 2026-11-10) and ``--ceiling-reboot`` a plain same-version reboot's migrate + ready
(``reboot_wal_bytes``; 64 MiB on the release gate's same-version leg). Both limits are Sam's, 2026-11-10, recorded
on nexus-f3yqd.1. Nothing after ready is gated (Sam, T2 nexus/sam-ruling-upgrade-gate-move-pacing-2026-11-23):
``--ceiling``, the old total through settle, is retired and refused. Every boot's ``boot_wal_bytes`` is reported in
``boots[]``. A ``resume`` boot is never gated: a PCI build kept across the restart writes its WAL while it migrates.

Data moves. The registered data moves (the RDR-229 stamps) run at the pause the harness sets, not at their
registered ``sleep_ms``: every boot of the new engine gets ``NX_DATA_MOVE_SLEEP_MS`` from ``--data-move-sleep-ms``
(default 0), recorded as ``data_move_sleep_ms``. A green leg proves the moves complete and the engine settles at that
pause and says nothing about production pacing, which rests on the DataMoveWorker*IntegrationTest suites. Reported,
never gated: ``pre_move_wal_bytes`` (ready to the first sample whose status shows a move working),
``move_wal_bytes`` (the WAL from that sample until idle: the moves, plus whatever else wrote in that window,
autovacuum included when it started before idle) and ``move_pacing`` (the sizing estimate, below). Once ready, the
upgrade boot adds up each open move's ceil(rows / chunk_size) x pause and exits 2 when that exceeds the time left
before ``--max-wait``: a lower bound on the pauses alone (no compute time, rows counted for the whole table, not
per tenant leaf), so it can catch a leg that cannot finish and never prove one will. A move still working when
``--max-wait`` runs out is red (exit 1, ``data-move-never-finished``) only when it is stuck: no active move's ``done``
advanced over the last ``PROGRESS_WINDOW_S`` seconds of status reads. One that is still advancing is a leg that ran out
of time (exit 2: raise ``--max-wait`` or lower ``--data-move-sleep-ms``).
TODO(idle rule, Sam's call): the idle window (60 s) is no longer than ``autovacuum_naptime`` (60 s), so idle can come
before the vacuum of the moves' dead tuples starts, and that vacuum can land in the reboot's migrate + ready. Whether
idle wants a second quiet window of at least ``autovacuum_naptime``, or an ``n_dead_tup`` check on the moves'
driving tables, is open; read ``boots[1].phases`` of the first real leg A before deciding. ``post_idle_tail`` is not
reported for the same reason.

Exit: 0 within every bound given (or none given) with the restart rule met; 1 above a bound
(``boot-over-ceiling`` or ``reboot-over-ceiling``, with ``ceilings_tripped``), a boot that never reached ready
(``boot-failed``), a data move stuck when ``--max-wait`` ran out (``data-move-never-finished``) or a broken
restart rule (``restart-red``); 2 when the run itself failed (a fixture that did not take, a boot that never reached
idle within ``--max-wait`` with no move working or only slow ones, a sizing check or registry read that could not run, a step that
errored). Prints the figures as one JSON object on stdout, and to ``--json`` when given.

Heavy: run it on a lab host (``lab-remote -c lab-m -- uv run python scripts/upgrade_boot_writes.py
...``), never on the laptop. It touches no cloud.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import re
import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import signal
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
#: The PCI build threshold's default (NX_SEARCH_PCI_BUILD_MIN_ROWS, PgSession.java): a collection
#: builds its own index at or above this, so the fixture's large collections sit above it.
PCI_BUILD_MIN_ROWS = 20_000
#: Per-collection index names (PciCatalog.PREFIX); every other hnsw index is a partition leaf's.
PCI_PREFIX = "pci_"
#: ``--max-wait`` when not given. A ``--restart-mid-queue`` leg gets the longer one: its resume boot took 2,862 s
#: to reach idle on the leg B fixture, most of it autovacuum (nexus-c3y18.12, nexus-svzp2).
DEFAULT_MAX_WAIT_S: float = 2400.0
RESTART_LEG_MAX_WAIT_S: float = 7200.0
#: The tenant a local install writes as (HttpCatalogClient logs tenant=default).
LOCAL_TENANT = "default"
# The interpreter the old client runs under. uvx with no --python takes the host's default, and on a host whose default is
# 3.14 conexus 7.76.0 cannot resolve (it pins torch 2.8, which has no cp314 wheels), so legs B and C ended exit 2 before
# any measurement (engine-service-v1.0.6 leg B, 2027-01-01). Every conexus release supports 3.12.
OLD_CLIENT_PYTHON: str = "3.12"


class HarnessError(RuntimeError):
    """The run could not produce a measurement (exit 2)."""


class DataMoveNeverFinished(HarnessError):
    """The deadline passed while a data move was still working: the engine had the work and did not finish it, which is
    a red (exit 1), not a run that failed to measure."""


def log(msg: str) -> None:
    sys.stderr.write(f"upgrade_boot_writes: {msg}\n")
    sys.stderr.flush()


# ── the install under test ───────────────────────────────────────────────────


@dataclass
class Install:
    config_dir: Path

    @property
    def creds(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for line in (self.config_dir / "pg_credentials").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                out[k.strip()] = v.strip()
        return out

    @property
    def bundle(self) -> Path:
        return self.config_dir / "pg-bundle" / "bundle"

    @property
    def pgdata(self) -> Path:
        return Path(self.creds["PG_DATA"])

    @property
    def dbname(self) -> str:
        return self.creds["NX_DB_URL"].rsplit("/", 1)[-1].split("?", 1)[0]

    def _bin_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["LD_LIBRARY_PATH"] = f"{self.bundle / 'lib'}:{env.get('LD_LIBRARY_PATH', '')}".rstrip(":")
        return env

    def sql(self, query: str, *, timeout: float = 30.0) -> list[list[str]] | None:
        """Rows of ``query`` as the cluster superuser, or None when PG does not accept connections."""
        c = self.creds
        env = self._bin_env()
        # The cluster superuser where the install recorded its password; older installs (before
        # PG_SUPERUSER_PASS) record only the schema owner, nexus_admin, which owns every nexus table.
        user, env["PGPASSWORD"] = ((getpass.getuser(), c["PG_SUPERUSER_PASS"]) if "PG_SUPERUSER_PASS" in c
                                   else (c["NX_DB_ADMIN_USER"], c["NX_DB_ADMIN_PASS"]))
        env["PGCONNECT_TIMEOUT"] = "3"
        r = subprocess.run(
            [str(self.bundle / "bin" / "psql"), "-XAtq", "-F", "\t", "-h", "127.0.0.1", "-p", c["PG_PORT"],
             "-U", user, "-d", self.dbname, "-v", "ON_ERROR_STOP=1", "-c", query],
            env=env, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            if "could not connect" in r.stderr or "Connection refused" in r.stderr or "starting up" in r.stderr \
                    or "shutting down" in r.stderr:
                return None
            raise HarnessError(f"psql failed: {r.stderr.strip()[:400]}")
        return [line.split("\t") for line in r.stdout.splitlines() if line]

    def checkpoint_lsn(self) -> str:
        """The stopped cluster's last checkpoint LSN, from pg_controldata (refuses a running cluster)."""
        r = subprocess.run([str(self.bundle / "bin" / "pg_controldata"), str(self.pgdata)],
                           env=self._bin_env(), capture_output=True, text=True, check=True)
        fields = dict(line.split(":", 1) for line in r.stdout.splitlines() if ":" in line)
        state = fields.get("Database cluster state", "").strip()
        if state != "shut down":
            raise HarnessError(f"cluster state is {state!r} after the stop, not 'shut down'")
        return fields["Latest checkpoint location"].strip()

    def pg_ctl(self, *args: str) -> None:
        subprocess.run([str(self.bundle / "bin" / "pg_ctl"), "-D", str(self.pgdata), *args],
                       env=self._bin_env(), check=True, capture_output=True, text=True, timeout=300)

    def addr_pids(self) -> tuple[int | None, int | None]:
        """(engine pid, supervisor pid) from the install's service address file."""
        for p in sorted(self.config_dir.glob("storage_service_addr.*")):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            ep, pl = d.get("endpoint") or {}, d.get("payload") or {}
            return ep.get("pid"), pl.get("supervisor_pid")
        return None, None

    def service_port(self) -> int | None:
        for p in sorted(self.config_dir.glob("storage_service_addr.*")):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            ep = d.get("endpoint") if isinstance(d, dict) else None
            port = ep.get("port") if isinstance(ep, dict) else None
            if port:
                return int(port)
        return None


def lsn_bytes(lsn: str) -> int:
    hi, lo = lsn.split("/")
    return (int(hi, 16) << 32) + int(lo, 16)


# ── real-store rot (nexus-f3yqd.7) ───────────────────────────────────────


@dataclass(frozen=True)
class RotShape:
    """One shape a long-lived local store collects, planted into the old state before its stop.

    ``plant`` and ``present`` are SQL run as the install's most privileged recorded role, on the OLD
    schema. ``present`` returns one count; a rotted run fails (exit 2) when it is 0, so a shape that did
    not land never passes as tested. A shape found in the field is one more entry in ROT_SHAPES, with a
    docstring saying where it came from and which upgrade step it exercises."""

    name: str
    doc: str
    plant: str
    present: str


def _unit_1024() -> str:
    return "[" + ",".join(["0.03125"] * 1024) + "]"  # 1024 x (1/32)^2 = 1: a unit vector


ROT_SHAPES: dict[str, RotShape] = {s.name: s for s in (
    RotShape(
        name="dimension_mismatch",
        doc=("A chunk in a collection registered for bge-base-en-v1.5 (768) whose vector sits in embedding_1024. "
             "The pre-vectors-030 chunks table allows it (CHECK num_nonnulls(embedding_*) = 1); the RDR-225 walk "
             "(vectors-030-1 step 3) moves rows into per-model partitions with a dimension CHECK. Planted on the "
             "pre-030 schema (--prev-client 7.72.1, engine 0.1.149), into the first large seeded collection. "
             "Source: wren's reading of the vectors-030-1 rollback, 2026-11-10 (nexus-f3yqd.7)."),
        plant=("INSERT INTO nexus.chunks (tenant_id, collection, chash, chunk_text, embedding_1024, metadata) "
               "SELECT r.tenant_id, r.name, sha256(convert_to('rot dimension_mismatch in ' || r.name, 'UTF8')), "
               "'rot dimension_mismatch in ' || r.name, '" + _unit_1024() + "', '{\"rot\": \"dimension_mismatch\"}' "
               "FROM nexus.catalog_collections r WHERE r.name LIKE 'knowledge\\_\\_bootw-a\\_\\_%' ESCAPE '\\' "
               "AND r.embedding_model LIKE 'bge%'"),
        present=("SELECT count(*) FROM nexus.chunks c JOIN nexus.catalog_collections r "
                 "ON r.tenant_id = c.tenant_id AND r.name = c.collection "
                 "WHERE r.name LIKE 'knowledge\\_\\_bootw-a\\_\\_%' ESCAPE '\\' AND c.embedding_1024 IS NOT NULL"),
    ),
    RotShape(
        name="pending_aspect_queue",
        doc=("Rows still waiting in nexus.aspect_extraction_queue when the upgrade starts, as on a store whose "
             "aspect worker never drained its queue. aspects-005-2 (retire the queue table) is guarded by a "
             "precondition that the table is empty, with onFail=CONTINUE and failOnError=false, so on the first "
             "upgrade boot it is skipped and NOT recorded; the new engine drains the queue, and on the next boot "
             "it runs as a real pending changeset, which makes SchemaMigrator terminate a PCI build kept across a "
             "restart (event=pci_builders_terminated reason=schema_changesets_pending). Three pending rows for "
             "real seeded documents (doc_id references catalog_documents). Pair with --restart-mid-queue K "
             "--restart-mode graceful. Source: the e90c46349 kill-leg diagnosis, 2026-11-10 (wren, "
             "nexus-f3yqd.1)."),
        plant=("INSERT INTO nexus.aspect_extraction_queue (tenant_id, collection, source_path, doc_id, content, "
               "enqueued_at) SELECT d.tenant_id, d.physical_collection, 'nx-seed://rot/aspect-queue/' || d.tumbler, "
               "d.tumbler, 'aspect extraction left pending for the upgrade gate', now() "
               "FROM nexus.catalog_documents d WHERE d.physical_collection LIKE 'knowledge\\_\\_bootw-a\\_\\_%' "
               "ESCAPE '\\' ORDER BY d.tumbler LIMIT 3"),
        present=("SELECT count(*) FROM nexus.aspect_extraction_queue "
                 "WHERE source_path LIKE 'nx-seed://rot/aspect-queue/%'"),
    ),
    RotShape(
        name="disputed_fallback_model",
        doc=("hygiene-002's attribute walk registered a collection it could not attribute under a fallback "
             "embedding_model (bge-base-en-v1.5, 768) with lifecycle_state 'disputed', while every vector the "
             "collection stores is 1024 wide. On a pre-030 store vectors-030-1 then fails on the model "
             "partition's <partition>_dimension_chk, rolls back, and repeats on every boot (the same refusal "
             "P225MigrationWalkIntegrationTest's aVectorWhoseDimensionDisagrees... pins). Planted as its own "
             "collection, its registry row copied from the first large seeded collection's (so every column "
             "holds a value the old engine wrote), with three 1024-wide chunks. Source: wren, 2026-11-10 "
             "(nexus-f3yqd.7)."),
        plant=("INSERT INTO nexus.catalog_collections SELECT (jsonb_populate_record(r, jsonb_build_object("
               "'name', 'knowledge__bootw-disputed__' || split_part(r.name, '__', 3) || '__v1', "
               "'lifecycle_state', 'disputed', 'created_at', now()))).* "
               "FROM nexus.catalog_collections r WHERE r.name LIKE 'knowledge\\_\\_bootw-a\\_\\_%' ESCAPE '\\'; "
               "INSERT INTO nexus.chunks (tenant_id, collection, chash, chunk_text, embedding_1024, metadata) "
               "SELECT r.tenant_id, r.name, sha256(convert_to('rot disputed chunk ' || g || ' in ' || r.name, 'UTF8')), "
               "'rot disputed chunk ' || g || ' in ' || r.name, '" + _unit_1024() + "', "
               "'{\"rot\": \"disputed_fallback_model\"}' "
               "FROM nexus.catalog_collections r, generate_series(1, 3) g "
               "WHERE r.name LIKE 'knowledge\\_\\_bootw-disputed\\_\\_%' ESCAPE '\\'"),
        present=("SELECT count(*) FROM nexus.chunks c JOIN nexus.catalog_collections r "
                 "ON r.tenant_id = c.tenant_id AND r.name = c.collection "
                 "WHERE r.lifecycle_state = 'disputed' AND r.embedding_model LIKE 'bge%' "
                 "AND c.embedding_1024 IS NOT NULL"),
    ),
)}


def plant_rot(inst: "Install", names: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for name in names:
        shape = ROT_SHAPES[name]
        # Under nexus_admin (installs that record no superuser password) the registry is behind RLS keyed on
        # nexus.tenant; a local install's tenant is 'default'. A superuser bypasses RLS and ignores it.
        inst.sql(f"SET nexus.tenant = '{LOCAL_TENANT}'; {shape.plant}")
        rows = inst.sql(f"SET nexus.tenant = '{LOCAL_TENANT}'; {shape.present}") or [["0"]]
        present = int(rows[0][0])
        if present == 0:
            raise HarnessError(f"rot shape {name} did not land: its presence check counts 0")
        out[name] = {"present_before_stop": present}
    return out


# ── sampling ────────────────────────────────────────────────────────────────


_IO_SQL_BYTES = ("select coalesce(sum(write_bytes),0)::bigint, coalesce(sum(extend_bytes),0)::bigint "
                 "from pg_stat_io")
_IO_SQL_OPS = ("select coalesce(sum(writes*op_bytes),0)::bigint, coalesce(sum(extends*op_bytes),0)::bigint "
               "from pg_stat_io")
_HNSW_SQL = ("select c.relname, c.relfilenode, i.indisvalid from pg_index i join pg_class c on c.oid = i.indexrelid "
             "join pg_am a on a.oid = c.relam where a.amname = 'hnsw' order by 1")


@dataclass
class Sample:
    t: float
    lsn: int
    io_write_bytes: int | None
    io_extend_bytes: int | None
    building: int
    vacuuming: int
    pci_building: tuple[tuple[str, int], ...] = ()  # (index name, building backend pid)
    moves_active: bool = False   # a data move was still working when /v1/status was read with this sample
    status_read: bool = False    # that read succeeded (200); False leaves moves_active meaning "unknown", not "none"
    moves_progress: tuple[tuple[str, int, int | None], ...] = ()   # (move id, done, total) of each working move


def sample(inst: Install, t0: float) -> Sample | None:
    rows = inst.sql("select pg_current_wal_lsn()::text, "
                    "(select count(*) from pg_stat_progress_create_index), "
                    "(select count(*) from pg_stat_progress_vacuum)")
    if rows is None:
        return None
    lsn, building, vacuuming = rows[0]
    pci = inst.sql("select c.relname, p.pid from pg_stat_progress_create_index p join pg_class c on c.oid = p.index_relid "
                   "where c.relname like 'pci\\_%' escape '\\'") or []
    io_w = io_e = None
    for q in (_IO_SQL_BYTES, _IO_SQL_OPS):  # PG18 has write_bytes; PG16-17 have op_bytes
        try:
            io = inst.sql(q)
        except HarnessError:
            continue
        if io:
            io_w, io_e = int(io[0][0]), int(io[0][1])
            break
    return Sample(time.monotonic() - t0, lsn_bytes(lsn), io_w, io_e, int(building), int(vacuuming),
                  tuple(sorted((r[0], int(r[1])) for r in pci)))


def build_timeline(samples: list[Sample]) -> list[dict]:
    """Each pci_ build seen in the samples: when it first and last showed in pg_stat_progress_create_index,
    and the WAL logged across that span (all writers, so concurrent work is included). ``left_progress``
    means the build left the progress view before the samples ended: it finished OR was terminated (the
    boot's terminatePciBuilders ends a surviving build the same way), so it is not a validity claim."""
    spans: dict[tuple[str, int], list[Sample]] = {}
    for x in samples:
        for key in x.pci_building:
            spans.setdefault(key, []).append(x)
    out = []
    for (name, pid), xs in sorted(spans.items(), key=lambda kv: kv[1][0].t):
        nxt = next((x for x in samples if x.t > xs[-1].t), xs[-1])
        out.append({"index": name, "pid": pid, "start_s": round(xs[0].t, 1), "end_s": round(nxt.t, 1),
                    "wal_bytes": nxt.lsn - xs[0].lsn,
                    "left_progress": nxt is not xs[-1] and (name, pid) not in nxt.pci_building})
    return out


def resume_analysis(first: list[dict], second: list[dict], adopted_lines: list[str], mode: str,
                    after_stop_pids: set[int] | None = None, second_measured: bool = True) -> dict:
    """What a mid-queue restart did to the PCI queue. A build is identified by (index, backend pid): the
    same pid on both sides of the restart means the CREATE INDEX CONCURRENTLY kept running through it (it
    cannot be resumed, only kept); a new pid for an index the first boot finished or lost is a rebuild.
    ``after_stop_pids`` are the CREATE INDEX backends pg_stat_activity still showed after the stop: a build
    whose pid is among them was kept even when it finished before the second boot's first sample, as long
    as no other pid built that index afterwards.

    ``second_measured`` is False when the second boot's measurement did not finish: it raised a harness error
    (exit 2) or a stuck data move (exit 1), or it ended without reaching ready (``boot-failed``, exit 1). It gave
    no builds and no adoption lines, so only the upgrade boot's figures are returned and ``resume_ok`` is None."""
    after_stop_pids = after_stop_pids or set()
    done = {b["index"] for b in first if b["left_progress"]}
    lost = {(b["index"], b["pid"]) for b in first if not b["left_progress"]}
    in_flight = sorted({n for n, _ in lost})
    if not second_measured:
        # Every rule below would read the second boot's missing records as findings.
        return {"finished_before_restart": sorted(done), "in_flight_at_restart": in_flight,
                "resume_ok": None, "resume_why": ["second boot did not finish being measured; adoption not measured"]}
    first_pids = {(b["index"], b["pid"]) for b in first}
    new_builds = [b for b in second if (b["index"], b["pid"]) not in first_pids]
    survived = sorted({n for n, pid in lost
                       if any(b["index"] == n and b["pid"] == pid for b in second)
                       or (pid in after_stop_pids and not any(b["index"] == n for b in new_builds))})
    rebuilt = sorted({b["index"] for b in new_builds if b["index"] in done or b["index"] in {n for n, _ in lost}})
    pids: dict[str, set[int]] = {}
    for b in first + second:
        pids.setdefault(b["index"], set()).add(b["pid"])
    killed = sorted(set(in_flight) - set(survived))
    built_twice = sorted(n for n, ps in pids.items() if len(ps) > 1)
    adopted = {n for n in survived if any(f"index={n}" in ln or n in ln for ln in adopted_lines)}
    rebuild_counts = {n: sum(1 for b in new_builds if b["index"] == n) for n in in_flight}
    return {"finished_before_restart": sorted(done),
            "in_flight_at_restart": in_flight,
            "survived_restart": survived,
            "killed_at_restart": killed,
            "rebuilt_after_restart": rebuilt,
            "finished_rebuilt": sorted(set(rebuilt) & done),
            "built_twice": built_twice,
            "adopted": sorted(adopted),
            "builds_after_restart": [b["index"] for b in second]} | _resume_verdict(
                mode, survived, killed, rebuilt, sorted(set(rebuilt) & done), built_twice, in_flight, adopted,
                rebuild_counts)


def _resume_verdict(mode: str, survived: list[str], killed: list[str], rebuilt: list[str], finished_rebuilt: list[str],
                    built_twice: list[str], in_flight: list[str], adopted: set[str],
                    rebuild_counts: dict[str, int] | None = None) -> dict:
    """The restart leg's pass rule (wren, nexus-f3yqd.1). PG kept up (graceful, kill): the in-flight build is
    KEPT, so nothing is killed, rebuilt or built twice, and every survivor is adopted (adoption writes the
    anchor; an unadopted survivor reads as unanchored on the next restart). PG restarted (with-pg): no build
    survives, each in-flight index is rebuilt exactly once, and nothing that had finished is rebuilt."""
    why: list[str] = []
    if not in_flight:
        # Vacuous otherwise: with nothing in flight every rule below holds, and the leg tested nothing.
        why.append("no pci_ build was in flight at the restart, so the leg tested nothing")
    if finished_rebuilt:
        why.append(f"finished indexes rebuilt: {finished_rebuilt}")
    if mode == "with-pg":
        if survived:
            why.append(f"builds survived a PG restart: {survived}")
        if sorted(rebuilt) != sorted(in_flight):
            why.append(f"rebuilt {rebuilt}, expected exactly the in-flight {in_flight}")
        more = sorted(n for n, c in (rebuild_counts or {}).items() if c > 1)
        if more:
            why.append(f"in-flight index rebuilt more than once: {more}")
        if set(built_twice) - set(in_flight):
            why.append(f"built twice outside the in-flight set: {sorted(set(built_twice) - set(in_flight))}")
    else:
        if killed:
            why.append(f"in-flight builds killed: {killed}")
        if rebuilt:
            why.append(f"rebuilt after the restart: {rebuilt}")
        if built_twice:
            why.append(f"built twice: {built_twice}")
        if set(survived) - adopted:
            why.append(f"survived but never adopted: {sorted(set(survived) - adopted)}")
    return {"resume_ok": not why, "resume_why": why}


class MidQueueRestart(Exception):
    """Raised inside the idle wait once the Kth pci_ build of the boot has started (--restart-mid-queue)."""


def applied(inst: "Install", changeset: str) -> bool | None:
    """Whether ``changeset`` is in databasechangelog; None when PG cannot be read (never a false "not applied")."""
    rows = inst.sql(f"select count(*) from databasechangelog where id = '{changeset}'")
    return None if rows is None else int(rows[0][0]) > 0


def hnsw_indexes(inst: Install) -> list[tuple[str, str, bool]]:
    rows = inst.sql(_HNSW_SQL) or []
    return [(r[0], r[1], r[2] == "t") for r in rows]


def http_status(port: int, path: str) -> tuple[int, dict | None]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
            body = resp.read()
            try:
                return resp.status, json.loads(body)
            except ValueError:
                return resp.status, None
    except urllib.error.HTTPError as e:
        return e.code, None
    except (urllib.error.URLError, OSError):
        return 0, None


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1.0)
        return s.connect_ex(("127.0.0.1", port)) == 0


def boot_work_empty(status: dict | None) -> bool:
    """``/v1/status`` boot_work is empty; an engine that predates the field counts as empty."""
    if not status or "boot_work" not in status:
        return True
    return not status["boot_work"]


#: The engine's boot_work id prefix for one registered data move (``MoveBootWork.ID_PREFIX``); the worker's own
#: entries (``data-move-worker``, ``data-move-boot-work``) carry no ``:`` and are not moves.
MOVE_ID_PREFIX = "data-move:"
#: ``reason_class`` of a move blocked because a prerequisite is not installed (``MoveReasons.MISSING_PREREQUISITE``).
MISSING_PREREQUISITE = "missing_prerequisite"


def _move_state(entry: dict) -> str | None:
    """The state word of a data-move entry (``blocked``, ``paused``, ``failed``, ``working`` ...), or None."""
    if not isinstance(entry, dict) or not str(entry.get("id") or "").startswith(MOVE_ID_PREFIX):
        return None
    return str(entry.get("what") or "").partition(":")[0].strip().lower()


def _is_parked(entry: dict) -> bool:
    """A move waiting on something no boot will supply (Sam 2026-11-21, T2 nexus/sam-ruling-3h-idle-rule-2026-11-21):
    ``blocked:`` for a missing prerequisite, or ``paused:`` by an operator. The harness boots the new jar on the old
    install's bundle with no ``nx upgrade``, so a start from before pg_background leaves every registered move blocked
    on it for good; a real upgrade refreshes the bundle and the moves run."""
    state = _move_state(entry)
    return state == "paused" or (state == "blocked" and entry.get("reason_class") == MISSING_PREREQUISITE)


def parked_moves(status: dict | None) -> list[dict]:
    """The parked data-move entries of ``/v1/status`` boot_work, reported in the boot's record, never gated."""
    return [e for e in ((status or {}).get("boot_work") or []) if _is_parked(e)]


def failed_moves(status: dict | None) -> list[dict]:
    """The ``failed:`` data-move entries: a failed move fails the leg."""
    return [e for e in ((status or {}).get("boot_work") or []) if _move_state(e) == "failed"]


#: The id of a standing P3.4 condition (``IdUniqueIndexPass.HELD_BOOT_WORK_ID``: a corrupt table, or an index of a pass's name with
#: another definition): visible and safe to stop, but nothing is running and a restart clears neither, so the idle rule does not wait on it
#: (linda 2026-11-23, nexus-p2m1x.22).
STANDING_CONDITION_ID = "id-unique-index-held"


def _is_standing_condition(entry: dict) -> bool:
    return isinstance(entry, dict) and str(entry.get("id") or "") == STANDING_CONDITION_ID


#: The engine's boot_work id of the RDR-229 restart notice (``CompletionBootWork.RESTART_ENTRY_ID``): the stamps are complete and a
#: P3.5b changeset waits for one restart. It is safe to stop and stays visible, but it is not work, and the harness boots the new
#: jar once: counting it would hold the idle rule open for a restart the harness never takes (linda 2026-11-22, nexus-p2m1x.27).
RESTART_NOTICE_ID = "rdr229-restart"


def _is_restart_notice(entry: dict) -> bool:
    return isinstance(entry, dict) and str(entry.get("id") or "") == RESTART_NOTICE_ID


#: The engine's boot_work ids of the data-move library notes (nexus-azcro, ``LibraryUpgradeBootWork``): a deferred upgrade (a restart
#: installs it) and retired schemas left for an operator to drop. Visible and safe to stop; not work, and the harness boots once.
LIBRARY_NOTE_IDS = ("data-move-library-upgrade", "data-move-library-retired")


def _is_library_note(entry: dict) -> bool:
    return isinstance(entry, dict) and str(entry.get("id") or "") in LIBRARY_NOTE_IDS


def moves_working(status: dict | None) -> bool:
    """A data move that is neither parked nor failed shows in boot_work: the engine is still running a move."""
    return any(_move_state(e) not in (None, "failed") and not _is_parked(e)
               for e in ((status or {}).get("boot_work") or []))


#: A move that has not advanced its ``done`` over this many seconds of status reads, at the deadline, is stuck.
PROGRESS_WINDOW_S = 150.0


def moves_progress(status: dict | None) -> tuple[tuple[str, int, int | None], ...]:
    """(id, done, total) of each data move that is neither parked nor failed in ``/v1/status`` boot_work."""
    return tuple((str(e.get("id")), int(e.get("done") or 0), None if e.get("total") is None else int(e["total"]))
                 for e in ((status or {}).get("boot_work") or [])
                 if _move_state(e) not in (None, "failed") and not _is_parked(e))


def deadline_error(samples: list["Sample"], what: str, window_s: float = PROGRESS_WINDOW_S) -> HarnessError:
    """The error for a boot that did not reach idle by the deadline. The state is that of the most recent sample whose
    status read SUCCEEDED (a failed read says nothing about the moves, and the message says so). With a move working:
    ``DataMoveNeverFinished`` (red) when none of the working moves advanced ``done`` over the last ``window_s``
    seconds, a plain ``HarnessError`` (exit 2) when one did (the leg only ran out of time)."""
    read = [x for x in samples if x.status_read]
    last = read[-1] if read else None
    failed_read = (" (the last /v1/status read failed; the state is that of the read at "
                   f"{last.t:.0f} s)" if last is not None and samples[-1] is not last else "")
    if last is None or not last.moves_active:
        return HarnessError(f"{what} never reached idle within the max wait{failed_read}")
    window = [x for x in read if x.moves_active and x.t >= last.t - window_s]
    first_done = {i: d for i, d, _t in window[0].moves_progress}
    now = {i: (d, t) for i, d, t in last.moves_progress}
    named = ", ".join(f"{i.removeprefix(MOVE_ID_PREFIX)} {d}/{'?' if t is None else t}" for i, (d, t) in now.items())
    advanced = [i for i, (d, _t) in now.items() if d > first_done.get(i, d)]
    if advanced:
        return HarnessError(f"{what}: data moves still progressing at --max-wait; raise --max-wait or lower "
                            f"--data-move-sleep-ms ({named}){failed_read}")
    return DataMoveNeverFinished(f"{what}: a data move was stuck when the max wait ran out: none of {named} advanced "
                                 f"in the last {min(window_s, last.t - window[0].t):.0f} s{failed_read}")


def _first_active(samples: list["Sample"]) -> "Sample | None":
    return next((x for x in samples if x.moves_active), None)


def move_wal_bytes(samples: list["Sample"], idle: "Sample") -> int:
    """WAL from the first sample whose status showed a data move working until ``idle``: the moves, plus whatever
    else wrote in that window (a PCI build, a reconcile pass, an autovacuum that began before idle). Reported, never
    gated. 0 when no sample saw a move working. The first seconds of a move can pass before any sample sees it; that
    WAL is in ``pre_move_wal_bytes``."""
    first = _first_active(samples)
    return 0 if first is None else max(0, idle.lsn - first.lsn)


def pre_move_wal_bytes(samples: list["Sample"], ready: "Sample", idle: "Sample") -> int:
    """WAL from ``ready`` to the first sample that saw a data move working (to ``idle`` when none did). Reported,
    never gated."""
    first = _first_active(samples)
    return max(0, (idle if first is None else first).lsn - ready.lsn)


def boot_work_settled(status: dict | None) -> bool:
    """Every boot_work entry is a parked move, a standing condition, the restart notice or a data-move library note (or there is none): nothing in it is still working."""
    if boot_work_empty(status):
        return True
    return all(_is_parked(e) or _is_standing_condition(e) or _is_restart_notice(e) or _is_library_note(e)
               for e in status["boot_work"])


def status_says_idle(code: int, status: dict | None) -> bool:
    """The ``/v1/status`` half of the idle rule: a 200 whose boot_work is empty (or absent, on an engine that
    predates the field), or a 404 from an engine that predates the route. Any other answer (none, a 401, a
    500) is not idle: a status that cannot be read says nothing about boot work."""
    if code == 404:
        return True
    return code == 200 and boot_work_settled(status)


@dataclass
class IdleRule:
    window_s: float
    wal_bytes: int


class LogWatch:
    """New lines in the install's logs/*.log since construction (offsets taken at boot start, so a
    previous incarnation's lines never count)."""

    def __init__(self, config_dir: Path) -> None:
        self._dir = config_dir / "logs"
        self._off: dict[Path, tuple[int, int]] = {}
        if self._dir.is_dir():
            for p in self._dir.glob("*.log"):
                st = p.stat()
                self._off[p] = (st.st_ino, st.st_size)

    def _start(self, path: Path) -> int:
        """Where this boot's lines begin. The supervisor rotates the log when it opens it at spawn, so a file
        with a new inode, or shorter than its recorded offset, is a fresh one and is read from its start."""
        ino, off = self._off.get(path, (None, 0))
        try:
            st = path.stat()
        except OSError:
            return 0
        # A different inode is a rotated (fresh) file; a shorter one is too, if rotation reused the inode.
        return 0 if st.st_ino != ino or st.st_size < off else off

    def lines(self, *needles: str) -> list[str]:
        out: list[str] = []
        for path in self._dir.glob("*.log"):
            try:
                with path.open("rb") as f:
                    f.seek(self._start(path))
                    out += [ln for raw in f if all(n in (ln := raw.decode("utf-8", "replace")) for n in needles)]
            except OSError:
                continue
        return out

    def seen(self, *needles: str) -> bool:
        for path in self._dir.glob("*.log"):
            try:
                with path.open("rb") as f:
                    f.seek(self._start(path))
                    for raw in f:
                        line = raw.decode("utf-8", "replace")
                        if all(n in line for n in needles):
                            return True
            except OSError:
                continue
        return False


#: A completed PCI reconcile pass (PciReconciler). The reconciler sleeps a boot jitter of up to 60 s before
#: its first pass, so a store with per-collection indexes is not idle until one pass has run to its end.
RECONCILE_PASS = ("event=pci_reconcile_pass", "ran_to_end=true")


def reconcile_pass_did_work(lines: list[str]) -> bool:
    """A completed pass that processed at least one leaf: ``ran_to_end=true`` is also logged when every leaf
    was skipped, which says nothing about the indexes."""
    for ln in lines:
        m = re.search(r"\bprocessed_leaves=(\d+)", ln)
        if m and int(m.group(1)) > 0:
            return True
    return False


def wait_idle(inst: Install, port_fn, t0: float, samples: list[Sample], rule: IdleRule, deadline: float,
              what: str, extra=None, on_sample=None, parked: list[dict] | None = None) -> Sample:
    """Sample every second until idle (module docstring) and ``extra()``, when given, is true; raise
    HarnessError at the deadline, or at once when a data move reports ``failed:``. At idle, ``parked`` (when
    given) is filled with the parked moves the last status showed (:func:`parked_moves`)."""
    last_note = 0.0
    while True:
        now = time.monotonic()
        if now > deadline:
            raise deadline_error(samples, what)
        s = sample(inst, t0)
        if s is not None:
            samples.append(s)
            if on_sample is not None:
                on_sample(samples)
            port = port_fn()
            code, status = http_status(port, "/v1/status") if port else (0, None)
            s.status_read = code == 200
            s.moves_active = code == 200 and moves_working(status)
            s.moves_progress = moves_progress(status) if s.moves_active else ()
            if code == 200 and (failed := failed_moves(status)):
                raise HarnessError(f"{what}: data move failed: {failed}")
            older = [x for x in samples if x.t <= s.t - rule.window_s]
            if older and s.building == 0 and s.vacuuming == 0 and status_says_idle(code, status) \
                    and (extra is None or extra()):
                if s.lsn - older[-1].lsn < rule.wal_bytes:
                    if parked is not None:
                        parked[:] = parked_moves(status)
                    return s
            if now - last_note > 60:
                last_note = now
                log(f"{what}: {s.t:.0f}s, wal +{s.lsn - samples[0].lsn} bytes, building={s.building} "
                    f"vacuuming={s.vacuuming} status={code} boot_work_empty={boot_work_empty(status)} "
                    f"parked_moves={len(parked_moves(status))}")
        time.sleep(1.0)


# ── the two lives of the install ────────────────────────────────────────────


def run(cmd: list[str], env: dict[str, str], *, cwd: Path | None = None, input_text: str | None = None,
        what: str) -> str:
    log(f"{what}: {' '.join(cmd[:6])}{' ...' if len(cmd) > 6 else ''}")
    r = subprocess.run(cmd, env=env, cwd=cwd, input=input_text, capture_output=True, text=True)
    if r.returncode != 0:
        raise HarnessError(f"{what} failed (rc={r.returncode}): {(r.stderr or r.stdout).strip()[-1500:]}")
    return r.stdout


def make_synthetic_repo(root: Path) -> Path:
    repo = root / "synthetic-repo"
    (repo / "src").mkdir(parents=True)
    (repo / "docs").mkdir()
    for i in range(12):
        (repo / "src" / f"module_{i}.py").write_text(
            f'"""Module {i} of the synthetic repo."""\n\n\ndef handler_{i}(x: int) -> int:\n'
            f'    """Return x scaled by {i + 1}."""\n    return x * {i + 1}\n', encoding="utf-8")
        (repo / "docs" / f"guide_{i}.md").write_text(
            f"# Guide {i}\n\nThis guide explains handler {i} and when it scales its input.\n\n"
            f"## Usage\n\nCall handler_{i} with an integer.\n", encoding="utf-8")
    env = {**os.environ, "GIT_AUTHOR_NAME": "seed", "GIT_AUTHOR_EMAIL": "seed@example.invalid",
           "GIT_COMMITTER_NAME": "seed", "GIT_COMMITTER_EMAIL": "seed@example.invalid"}
    for c in (["git", "init", "-q"], ["git", "add", "."], ["git", "commit", "-qm", "seed"]):
        subprocess.run(c, cwd=repo, env=env, check=True)
    return repo


@dataclass
class Report:
    prev_client: str
    new_jar: str
    rows_per_collection: int
    prev_python: str = OLD_CLIENT_PYTHON
    collections: dict[str, int] = field(default_factory=dict)
    hnsw_before: int = 0
    hnsw_after: int | None = None    # None: the last boot was not measured
    pci_before: int = 0
    pci_after: int | None = None
    hnsw_rebuilt: list[str] = field(default_factory=list)
    hnsw_new: list[str] = field(default_factory=list)
    rot: dict[str, dict] = field(default_factory=dict)
    interrupted_build: dict = field(default_factory=dict)
    resume: dict = field(default_factory=dict)
    boots: list[dict] = field(default_factory=list)
    vectors_030_1_applied_before: bool | None = None
    vectors_030_1_applied_after: bool | None = None
    checkpoint_lsn: str = ""
    bundle_refresh: dict = field(default_factory=dict)
    phases: dict[str, dict] = field(default_factory=dict)
    total_wal_bytes: int = 0
    # WAL from the first sample whose status showed a data move working until idle (the moves, plus whatever else wrote
    # in that window); pre_move_wal_bytes is ready to that sample. Both reported, never gated.
    move_wal_bytes: int = 0
    pre_move_wal_bytes: int = 0
    pacing_note: str = ""
    total_io_write_bytes: int | None = None
    total_io_extend_bytes: int | None = None
    elapsed_s: float = 0.0
    ceiling_boot: int | None = None
    ceiling_reboot: int | None = None
    data_move_sleep_ms: int = 0
    new_jar_sha256: str | None = None
    new_jar_commit: str | None = None
    new_engine_version: dict = field(default_factory=dict)
    new_jar_identity: dict = field(default_factory=dict)
    boot_wal_bytes: int = 0
    reboot_wal_bytes: int = 0
    ceilings_tripped: list[str] = field(default_factory=list)
    prepare_s: float = 0.0
    data_dir_bytes: int = 0
    verdict: str = ""
    error: str = ""


def _cmdline(pid: int) -> str:
    return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")


def _ppid(pid: int) -> int:
    stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    return int(stat.rsplit(")", 1)[1].split()[1])


def kill_engine_and_supervisor(inst: Install) -> tuple[int, int]:
    """SIGKILL the install's supervisor, then its engine: two processes this run started. The engine is
    checked by its command line naming this install's config dir, the supervisor by being the engine's
    parent; neither is ever picked by a pattern."""
    engine, supervisor = inst.addr_pids()
    if not engine or not supervisor:
        raise HarnessError("no engine or supervisor pid in the install's address file")
    try:
        if str(inst.config_dir) not in _cmdline(engine):
            raise HarnessError(f"engine pid {engine} does not name {inst.config_dir}; not killing it")
        if _ppid(engine) != supervisor:
            raise HarnessError(f"supervisor pid {supervisor} is not engine {engine}'s parent; not killing it")
    except OSError as exc:
        raise HarnessError(f"cannot check pids {engine}/{supervisor}: {exc}") from exc
    os.kill(supervisor, signal.SIGKILL)
    os.kill(engine, signal.SIGKILL)
    return engine, supervisor


_PCI_BUILDING_SQL = ("select count(*) from pg_stat_progress_create_index p join pg_class c on c.oid = p.index_relid "
                     "where c.relname like 'pci\\_%' escape '\\'")
_PCI_INVALID_SQL = ("select count(*) from pg_index i join pg_class c on c.oid = i.indexrelid "
                    "where c.relname like 'pci\\_%' escape '\\' and not i.indisvalid")


def interrupt_pci_build(inst: Install, a: argparse.Namespace, rep: Report) -> None:
    """Old-state variant (wren, nexus-f3yqd.1): the engine dies while a per-collection index is being built,
    the way a laptop shut down mid-build leaves it. Wait for a pci_ build in pg_stat_progress_create_index,
    SIGKILL the supervisor and the engine, and stop PG fast so the in-flight build is aborted. Requires an
    INVALID pci_ index afterwards, so a run where the build finished first never passes as tested."""
    deadline = time.monotonic() + a.max_wait
    while True:
        rows = inst.sql(_PCI_BUILDING_SQL)
        if rows and int(rows[0][0]) > 0:
            break
        if time.monotonic() > deadline:
            raise HarnessError("no pci_ build appeared on the old engine within the max wait")
        time.sleep(0.5)
    engine, supervisor = kill_engine_and_supervisor(inst)
    log(f"interrupted a pci_ build: SIGKILL supervisor {supervisor} and engine {engine}, then a fast PG stop")
    inst.pg_ctl("stop", "-m", "fast", "-w")
    inst.pg_ctl("start", "-w", "-l", str(inst.pgdata / "pg.log"))
    invalid = int((inst.sql(_PCI_INVALID_SQL) or [["0"]])[0][0])
    idx = hnsw_indexes(inst)
    rep.hnsw_before = len(idx)
    rep.pci_before = sum(1 for n, _, ok in idx if n.startswith(PCI_PREFIX) and ok)
    a._before = {n: node for n, node, _ in idx}  # noqa: SLF001
    rep.interrupted_build = {"invalid_pci_before": invalid}
    rep.vectors_030_1_applied_before = applied(inst, "vectors-030-1")
    inst.pg_ctl("stop", "-m", "fast", "-w")
    if invalid == 0:
        raise HarnessError("the interrupted build left no INVALID pci_ index (it finished first?)")
    rep.checkpoint_lsn = inst.checkpoint_lsn()


def build_old_state(inst: Install, a: argparse.Namespace, env: dict[str, str], rep: Report, work: Path) -> None:
    old = ["uvx", "--quiet", "--python", a.prev_python, "--from", f"conexus=={a.prev_client}"]
    run([*old, "nx", "init", "--no-autostart", "--no-beads-prime", "-y"], env, what="old nx init")
    subjects = [f"--subject=bootw-{chr(97 + i)}={a.rows}" for i in range(a.collections)]
    subjects.append(f"--subject=bootw-control={a.control_rows}")
    out = run([*old, "python", str(REPO / "scripts" / "upgrade_boot_seed.py"), *subjects, f"--seed={a.seed}"],
              env, what="old seed")
    rep.collections = json.loads(out.strip().splitlines()[-1])["collections"]
    run([*old, "nx", "index", "repo", str(make_synthetic_repo(work))], env, what="old nx index repo")
    if a.interrupt_build:
        interrupt_pci_build(inst, a, rep)
        return
    t0 = time.monotonic()
    log("waiting for the old engine to build its indexes and go idle")
    samples: list[Sample] = []
    deadline = t0 + a.max_wait
    while not a.pci_wait:
        wait_idle(inst, inst.service_port, t0, samples, IdleRule(a.idle_window, a.idle_wal_bytes),
                  deadline, "old engine")
        idx = hnsw_indexes(inst)
        pci = [i for i in idx if i[0].startswith(PCI_PREFIX)]
        break
    while a.pci_wait:
        wait_idle(inst, inst.service_port, t0, samples, IdleRule(a.idle_window, a.idle_wal_bytes),
                  deadline, "old engine")
        idx = hnsw_indexes(inst)
        pci = [i for i in idx if i[0].startswith(PCI_PREFIX)]
        valid = [i for i in pci if i[2]]
        if len(valid) >= a.collections and len(valid) == len(pci):
            break
        if time.monotonic() > deadline:
            raise HarnessError(f"the old engine built {len(valid)} valid per-collection index(es), fewer than "
                               f"the {a.collections} large collections; the fixture does not exercise the PCI path")
        time.sleep(5)
    rep.hnsw_before = len(idx)
    rep.pci_before = len(pci)
    if a.rot:
        rep.rot = plant_rot(inst, a.rot)
    rep.vectors_030_1_applied_before = applied(inst, "vectors-030-1")
    before = {name: node for name, node, _ in idx}
    run([*old, "nx", "daemon", "service", "stop", "--with-pg"], env, what="old stop")
    rep.checkpoint_lsn = inst.checkpoint_lsn()
    a._before = before  # noqa: SLF001 - carried to the new boot's comparison


#: The child that gives the stopped old install the bundle a real upgrade gives it. ``prepare_refresh`` and
#: ``apply_refresh`` are what ``refresh_bundle_alongside_engine`` (``nx upgrade``'s engine convergence) calls; only its
#: idle gate is left out, because the harness has stopped the stack itself. ``restart_after=False``: nothing starts
#: after the swap, the harness's own boot is the next start. Prints one JSON line last (structlog goes to stderr).
BUNDLE_REFRESH_CHILD = """\
import json, sys
from pathlib import Path
from nexus.daemon.pg_bundle_refresh import apply_refresh, prepare_refresh
from nexus.daemon.replace_quiesce import SharedQuiesce
from nexus.db import pg_bundle

tag, config = sys.argv[1], Path(sys.argv[2])
prep = prepare_refresh(tag, config)
try:
    shared = SharedQuiesce(config, restart_after=False)
    with shared:
        result = apply_refresh(prep, config, shared.guard("pg_bundle"))
finally:
    pg_bundle.discard_staging(pg_bundle.bundle_extract_root(config))
print(json.dumps({"refreshed": result.refreshed, "problem": result.problem, "next_step": result.next_step}))
"""


def default_bundle_tag() -> str:
    """The engine tag this checkout's client pins: the bundle ``nx upgrade`` with this client would install."""
    from nexus.engine_version import REQUIRED_ENGINE_VERSION  # noqa: PLC0415 - the harness imports nexus only here

    return "engine-service-v" + ".".join(str(p) for p in REQUIRED_ENGINE_VERSION)


def bundle_snapshot(config_dir: Path) -> dict:
    """Which PG bundle an install holds: the extraction marker (names the archive digest it was made from), the archive
    sidecar's tag and digest (absent on installs from before the sidecar), and whether pg_background is in the tree."""
    from nexus.daemon import binary_install  # noqa: PLC0415 - the harness imports nexus only in the bundle helpers
    from nexus.db import pg_bundle  # noqa: PLC0415

    def _read(p: Path) -> str | None:
        try:
            return p.read_text(encoding="utf-8").strip() or None
        except OSError:
            return None

    root = pg_bundle.bundle_extract_root(config_dir)
    meta: dict = {}
    if (raw := _read(config_dir / "service" / binary_install._PG_SIDECAR_NAME)):  # noqa: SLF001
        try:
            meta = json.loads(raw)
        except ValueError:
            meta = {}
    meta = meta if isinstance(meta, dict) else {}
    return {"pg_background": pg_bundle.bundle_has_pg_background(root),
            "extract_marker": _read(root / pg_bundle._EXTRACT_MARKER),  # noqa: SLF001
            "archive_tag": meta.get("tag"), "archive_sha256": meta.get("sha256")}


def refresh_old_bundle(inst: Install, a: argparse.Namespace, env: dict[str, str], rep: Report) -> None:
    """Between the old stop and the first new boot: give the old install the bundle a real upgrade gives it, deciding
    as ``nx upgrade`` does. ``prepare_refresh`` / ``apply_refresh`` swap whenever the pinned archive's digest differs
    from the one the install's extraction marker names, whether or not the old bundle has pg_background; the harness
    runs them and records ``ran`` as whether they swapped. Runs with the cluster stopped; the WAL baseline
    (``rep.checkpoint_lsn``) is read again after the child, so nothing the refresh did is counted by any boot. Fills
    ``rep.bundle_refresh``. Exit 2 (``HarnessError``) when the refresh reports a problem, leaves no pg_background,
    leaves an archive of another tag than the one asked for, or wrote WAL (PG is stopped: any WAL means the boot's
    baseline is wrong)."""
    before = bundle_snapshot(inst.config_dir)
    rec: dict = {"ran": False, "before": before, "after": before}
    rep.bundle_refresh = rec
    if not a.bundle_refresh:
        rec["reason"] = "--no-bundle-refresh: the new engine boots on the old bundle" + (
            "" if before["pg_background"] else ", so every data move parks")
        log(f"bundle refresh skipped (--no-bundle-refresh); the old bundle: {before}")
        return
    tag = a.bundle_tag or default_bundle_tag()
    base_before = rep.checkpoint_lsn
    t0 = time.monotonic()
    log(f"deciding the bundle refresh as nx upgrade does, against the bundle of {tag} (old bundle: {before})")
    rec["tag"] = tag
    out = run(["uv", "run", "--project", str(REPO), "python", "-c", BUNDLE_REFRESH_CHILD, tag, str(inst.config_dir)],
              env, cwd=REPO, what="bundle refresh")
    rec["elapsed_s"] = round(time.monotonic() - t0, 1)
    after = bundle_snapshot(inst.config_dir)
    rec["after"] = after
    try:
        result = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise HarnessError(f"bundle refresh printed no result line: {out.strip()[-500:]!r}") from exc
    rec["result"] = result
    rec["ran"] = bool(result.get("refreshed"))
    rec["reason"] = ("the pinned bundle's digest differs from the one in place: swapped, as nx upgrade does" if rec["ran"]
                     else "already current: the pinned bundle's digest is the one in place, so nx upgrade swaps nothing either")
    # The stopped cluster's checkpoint again, after the swap: the baseline of every boot that follows.
    rep.checkpoint_lsn = inst.checkpoint_lsn()
    wal = lsn_bytes(rep.checkpoint_lsn) - lsn_bytes(base_before)
    rec.update({"checkpoint_lsn_before": base_before, "checkpoint_lsn_after": rep.checkpoint_lsn, "refresh_wal_bytes": wal})
    if result.get("problem") or not after["pg_background"]:
        raise HarnessError(f"the bundle refresh to {tag} did not give the old install pg_background "
                           f"({result.get('problem') or 'no problem reported'}); before {before}, after {after}")
    from nexus.daemon.pg_bundle_source import bundle_source  # noqa: PLC0415 - the harness imports nexus only here

    source_tag = bundle_source(inst.config_dir, tag).tag  # a PostgreSQL 17 install takes the held tag's bundle (nexus-lyfv5)
    if after["archive_tag"] != source_tag:
        raise HarnessError(f"the bundle refresh asked for {tag} but the install's archive sidecar names "
                           f"{after['archive_tag']!r}; before {before}, after {after}")
    if wal != 0:
        raise HarnessError(f"the bundle refresh wrote {wal} bytes of WAL with PostgreSQL stopped ({base_before} -> "
                           f"{rep.checkpoint_lsn}): the measured boot's baseline is not the old install's")


def stop_new(env: dict[str, str]) -> None:
    subprocess.run(["uv", "run", "--project", str(REPO), "nx", "daemon", "service", "stop", "--with-pg"],
                   env=env, cwd=REPO, capture_output=True, text=True)


def _phase(start_lsn: int, start: Sample | None, end: Sample) -> dict:
    d: dict = {"wal_bytes": end.lsn - start_lsn, "end_s": round(end.t, 1)}
    if start is not None and None not in (start.io_write_bytes, end.io_write_bytes,
                                          start.io_extend_bytes, end.io_extend_bytes):
        d["io_write_bytes"] = int(end.io_write_bytes or 0) - int(start.io_write_bytes or 0)
        d["io_extend_bytes"] = int(end.io_extend_bytes or 0) - int(start.io_extend_bytes or 0)
    return d


def engine_alive(inst: Install) -> bool:
    """The install's engine is still running: the pid its address file names is alive, or (before the supervisor
    publishes that file, as during a long migration) PG holds a session the engine opened, whose
    application_name starts with nexus-service (the engine's own pool naming, as BackendReaper logs it), or an
    advisory lock is held (SchemaMigrator's migration lock)."""
    engine, _ = inst.addr_pids()
    if engine:
        try:
            os.kill(engine, 0)
            return True
        except PermissionError:
            return True
        except ProcessLookupError:
            pass
    rows = inst.sql("select (select count(*) from pg_stat_activity where application_name like 'nexus-service%') + "
                    "(select count(*) from pg_locks where locktype = 'advisory' and granted)")
    # The advisory lock is SchemaMigrator's migration lock, held by Liquibase's own connection through a migration.
    return bool(rows) and int(rows[0][0]) > 0


def first_mark(marks: dict[str, Sample]) -> Sample:
    return marks["pg_up"]


_ACTIVITY_SQL = ("select now()::text, pid, backend_type, coalesce(state,''), coalesce(wait_event_type,''), "
                 "coalesce(wait_event,''), coalesce(round(extract(epoch from now() - query_start)::numeric, 1)::text,''), "
                 "left(regexp_replace(coalesce(query,''), '\\s+', ' ', 'g'), 160) from pg_stat_activity "
                 "where pid <> pg_backend_pid() and coalesce(query,'') not ilike '%create index%' "
                 "and backend_type = 'client backend'")


def _activity_sampler(inst: Install, path: Path, stop: threading.Event, d0: float) -> None:
    """Every 5 s while nx doctor runs: the client backends other than index builders, with their wait events."""
    with path.open("w", encoding="utf-8") as f:
        f.write("doctor_s\tnow\tpid\tbackend_type\tstate\twait_event_type\twait_event\tquery_age_s\tquery\n")
        while not stop.is_set():
            try:
                for row in inst.sql(_ACTIVITY_SQL) or []:
                    f.write(f"{time.monotonic() - d0:.1f}\t" + "\t".join(row) + "\n")
                f.flush()
            except HarnessError:
                pass
            stop.wait(5.0)


def run_doctor(inst: Install, a: argparse.Namespace, env: dict[str, str], label: str, t0: float) -> dict:
    """``nx doctor`` once, timed. With ``--doctor-capture`` it runs under py-spy (idle frames included, so a
    blocking call shows as its stack) with a DEBUG log and ``pg_stat_activity`` sampled every 5 s; when py-spy
    cannot run or attach, doctor is run again plain and that is recorded."""
    cmd = ["uv", "run", "--project", str(REPO), "nx", "doctor"]
    d0 = time.monotonic()
    if a.doctor_capture is None:
        r = subprocess.run(cmd, env=env, cwd=REPO, capture_output=True, text=True, timeout=a.max_wait)
        return {"started_s": round(d0 - t0, 1), "doctor_s": round(time.monotonic() - d0, 1), "rc": r.returncode}
    a.doctor_capture.mkdir(parents=True, exist_ok=True)
    stem = a.doctor_capture / f"doctor-{label}"
    env_d = {**env, "NEXUS_LOG_LEVEL": "DEBUG"}
    out_rec: dict = {"capture": str(stem)}
    stop = threading.Event()
    sampler = threading.Thread(target=_activity_sampler, args=(inst, stem.with_suffix(".activity.tsv"), stop, d0),
                               daemon=True)
    sampler.start()
    try:
        prof = ["uvx", "py-spy", "record", "--idle", "--subprocesses", "--rate", "10", "--format", "raw",
                "-o", str(stem.with_suffix(".pyspy.txt")), "--"]
        with stem.with_suffix(".log").open("w", encoding="utf-8") as out:
            r = subprocess.run([*prof, *cmd, "--verbose"], env=env_d, cwd=REPO, stdout=out,
                               stderr=subprocess.STDOUT, timeout=a.max_wait)
        if not stem.with_suffix(".pyspy.txt").exists():
            out_rec["pyspy_failed_rc"] = r.returncode
            d0 = time.monotonic()
            with stem.with_suffix(".log").open("a", encoding="utf-8") as out:
                r = subprocess.run([*cmd, "--verbose"], env=env_d, cwd=REPO, stdout=out,
                                   stderr=subprocess.STDOUT, timeout=a.max_wait)
    finally:
        stop.set()
        sampler.join(timeout=10)
    return out_rec | {"started_s": round(d0 - t0, 1), "doctor_s": round(time.monotonic() - d0, 1),
                      "rc": r.returncode}


#: The open data moves in the registry, oldest first: not completed, not failed, not paused, not superseded.
_OPEN_MOVES_SQL = (
    "select d.label, d.driving_schema, d.driving_table, d.chunk_size, d.sleep_ms, d.registered_at::text "
    "from nexus.data_moves d where d.completed_at is null and d.failed_at is null and d.paused_at is null "
    "and not exists (select 1 from nexus.data_moves s where s.supersedes = d.label) order by d.registered_at, d.label")


def open_moves(inst: Install, parked_labels: frozenset[str] = frozenset()) -> list[dict]:
    """Each open data move that can run, with the row count of the table it walks (``dml_utils`` cuts the whole
    driving table into chunks by primary key, so the move takes ceil(rows / chunk_size) chunks whatever the predicate
    selects). A move parked in boot_work (``parked_labels``) never runs and is left out. Raises HarnessError when the
    registry or a count cannot be read: a check that read nothing must not pass. The count is the larger of
    ``count(*)`` and the planner's estimate, so a role that row-level security shows no rows cannot read as an empty
    table; either way it is a lower bound."""
    registry = inst.sql(_OPEN_MOVES_SQL)
    if registry is None:
        raise HarnessError("the data-move registry could not be read: PG did not answer, so the sizing check has nothing to size")
    out: list[dict] = []
    for label, schema, table, chunk, sleep, registered in registry:
        if label in parked_labels:
            continue
        rel = f'"{schema}"."{table}"'
        counted = inst.sql(f"select greatest((select count(*) from {rel}), "
                           f"coalesce((select reltuples::bigint from pg_class where oid = '{rel}'::regclass), 0))")
        if not counted or not counted[0] or not counted[0][0].lstrip("-").isdigit():
            raise HarnessError(f"the row count of {schema}.{table} (data move {label}) could not be read: {counted!r}")
        out.append({"label": label, "table": f"{schema}.{table}", "rows": int(counted[0][0]),
                    "chunk_size": int(chunk), "registered_sleep_ms": int(sleep), "registered_at": registered})
    return out


def check_move_pacing(moves: list[dict], sleep_override_ms: int | None, time_left_s: float) -> dict:
    """What the open moves cost in pauses alone: per move ceil(rows / chunk_size) chunks x the pause after each
    (``sleep_override_ms`` when set, else the move's registered ``sleep_ms``); the worker runs them one after
    another, so the figures add. A LOWER bound: no compute time, and rows are counted for the whole table, not per
    tenant leaf. Raises HarnessError, naming the moves, when the sum exceeds ``time_left_s`` (the time left before
    ``--max-wait``, not the whole of it: migrate + ready is spent): that run could never reach idle. Returns the
    estimate for the report."""
    rows = []
    for m in moves:
        chunks = -(-int(m["rows"]) // max(1, int(m["chunk_size"])))
        sleep = m["registered_sleep_ms"] if sleep_override_ms is None else sleep_override_ms
        rows.append({**m, "chunks": chunks, "effective_sleep_ms": sleep, "pause_s": round(chunks * sleep / 1000.0, 1)})
    total = round(sum(r["pause_s"] for r in rows), 1)
    est = {"sleep_override_ms": sleep_override_ms, "pause_s_total": total, "time_left_s": round(time_left_s, 1),
           "lower_bound": True, "moves": rows}
    if total > time_left_s:
        worst = sorted(rows, key=lambda r: r["pause_s"], reverse=True)[:3]
        raise HarnessError(
            f"the open data moves pause {total:.0f} s between chunks (pace: "
            f"{'the registered sleep_ms' if sleep_override_ms is None else f'NX_DATA_MOVE_SLEEP_MS={sleep_override_ms}'}), "
            f"more than the {time_left_s:.0f} s left before --max-wait, so this run could never reach idle. Largest: "
            + "; ".join(f"{r['label']} {r['rows']} rows / {r['chunk_size']} per chunk x {r['effective_sleep_ms']} ms = "
                         f"{r['pause_s']:.0f} s" for r in worst)
            + ". Lower --data-move-sleep-ms or raise --max-wait.")
    return est


def size_open_moves(inst: Install, label: str, sleep_ms: int, deadline: float) -> dict | None:
    """The upgrade boot's sizing check, run once ready and before the wait for idle; other boots run none (their moves
    were sized, or finished, in the upgrade boot). Moves parked in boot_work are left out."""
    if label != "upgrade":
        return None
    port = inst.service_port()
    code, status = http_status(port, "/v1/status") if port else (0, None)
    if code != 200:
        raise HarnessError(f"/v1/status answered {code} when the sizing check read the parked moves: nothing to size against")
    parked = frozenset(str(e.get("id") or "").removeprefix(MOVE_ID_PREFIX) for e in parked_moves(status))
    return check_move_pacing(open_moves(inst, parked), sleep_ms, deadline - time.monotonic())


#: The engine setting that overrides every registered data move's ``sleep_ms`` (DataMoveWorker.SLEEP_ENV).
DATA_MOVE_SLEEP_ENV = "NX_DATA_MOVE_SLEEP_MS"


def pacing_note(sleep_ms: int) -> str:
    """The line every report and run log carries: what a green leg does and does not show about the data moves."""
    return (f"data moves ran with a {sleep_ms} ms pause between chunks (data_move_sleep_ms): a green leg shows they "
            "complete and the engine settles at that pause, and nothing about production pacing, which rests on the "
            "DataMoveWorker*IntegrationTest suites")


def new_engine_env(env: dict[str, str], jar: Path, sleep_ms: int) -> dict[str, str]:
    """The environment of every boot of the new engine. ``env`` has had every NX_*/NEXUS_* variable stripped, so
    this is where the harness's own deliberate settings are added: the jar under test and the data-move pause.
    The pause is explicit, never the machine's: production's registered pacing (the RDR-229 chunks stamp sleeps 20 s
    per 100 rows) is about 4.8 h on the fixture, which no ``--max-wait`` covers. ``nx daemon service start`` and
    the engine it spawns inherit this environment (``_spawn_service`` builds its env from ``os.environ``)."""
    return {**env, "NEXUS_SERVICE_JAR": str(jar), DATA_MOVE_SLEEP_ENV: str(sleep_ms)}


def measure_boot(inst: Install, a: argparse.Namespace, env: dict[str, str], label: str, base_lsn: str) -> dict:
    """One boot of the new engine on the stopped install, measured from the cluster's last checkpoint
    (``base_lsn``) until idle, or until the boot fails: ``nx daemon service start`` exits non-zero, or
    ``/health`` never answers 200 within ``--max-wait``. A failed boot is a result, not a harness error:
    its bytes are counted to the moment the failure was seen. Leaves the install stopped."""
    new_env = new_engine_env(env, a.new_jar, a.data_move_sleep_ms)
    base = lsn_bytes(base_lsn)
    logs = LogWatch(inst.config_dir)
    t0 = time.monotonic()
    # Output to a file, never a pipe: the supervisor can inherit the descriptor, and a read of a pipe it holds
    # would block the failure path with no deadline.
    start_log = inst.config_dir / f"harness-start-{label}.log"
    start_out = start_log.open("w", encoding="utf-8")
    proc = subprocess.Popen(["uv", "run", "--project", str(REPO), "nx", "daemon", "service", "start"],
                            env=new_env, cwd=REPO, stdout=start_out, stderr=subprocess.STDOUT, text=True)
    deadline = t0 + a.max_wait
    samples: list[Sample] = []
    marks: dict[str, Sample] = {}
    rec: dict = {"label": label, "base_lsn": base_lsn, "reached_ready": False}
    failure = ""
    while "ready" not in marks:
        if time.monotonic() > deadline:
            failure = "/health never answered 200 within the max wait"
            break
        s = sample(inst, t0)
        if s is not None:
            samples.append(s)
            marks.setdefault("pg_up", s)
            port = inst.service_port()
            if port and "bind" not in marks and port_open(port):
                marks["bind"] = s
            if port and "bind" in marks and http_status(port, "/health")[0] == 200:
                # Sampled again after the 200, so WAL written during the probe counts toward the boot, not settle.
                marks["ready"] = sample(inst, t0) or s
                samples.append(marks["ready"])
                ver = http_status(port, "/version")[1] or {}
                rec["engine_version"] = {k: ver.get(k) for k in ("release_version", "app_version", "build_ref")}
        rc = proc.poll()
        if rc not in (None, 0) and "start_returned" not in rec:
            start_out.flush()
            out = start_log.read_text(encoding="utf-8", errors="replace")
            rec["start_output_tail"] = out[-2000:]
            # `nx daemon service start` gives up waiting after about 60 s while a long migration keeps running in
            # the background (its own message says so). That is not a failed boot: keep waiting for /health while
            # the engine process lives; stopping it here would restart the changeset in flight.
            if engine_alive(inst):
                rec["start_returned"] = {"rc": rc, "at_s": round(time.monotonic() - t0, 1)}
                log(f"{label}: nx daemon service start returned {rc} while the engine is still up; waiting on /health")
            else:
                failure = f"nx daemon service start exited {rc}"
                break
        elif "start_returned" in rec and not engine_alive(inst):
            failure = f"the engine exited while booting (nx daemon service start had returned {rc})"
            break
        time.sleep(0.5)
    if "ready" in marks and not failure:
        # The moves are registered by now (Liquibase ran before the bind). A pacing that cannot finish inside
        # --max-wait fails here, not 40 minutes later as an idle that never came.
        if (pacing := size_open_moves(inst, label, a.data_move_sleep_ms, deadline)) is not None:
            rec["move_pacing"] = pacing
    doctor: dict = {}
    doc_thread: threading.Thread | None = None
    # A boot that will be restarted mid-queue runs no doctor: it would outlive the stop and run against an
    # install between two boots. The resume boot carries the doctor leg.
    if "ready" in marks and not (a.restart_mid_queue and label == "upgrade"):
        def _doctor() -> None:
            try:
                doctor.update(run_doctor(inst, a, new_env, label, t0))
            except Exception as exc:  # noqa: BLE001 - recorded in the report, never a silent "still running"
                doctor["error"] = f"{type(exc).__name__}: {exc}"

        doc_thread = threading.Thread(target=_doctor, daemon=True)
        doc_thread.start()
    if failure:
        last = sample(inst, t0) or (samples[-1] if samples else None)
        rec["failure"] = failure
        rec["failed_s"] = round(time.monotonic() - t0, 1)
        if last is not None:
            rec["total_wal_bytes"] = last.lsn - base
            if "pg_up" in marks:
                rec["phases"] = {"until_failure": _phase(base, marks["pg_up"], last)}
        rec["vectors_030_1_applied_after"] = applied(inst, "vectors-030-1") if last is not None else None
        stop_new(new_env)
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=60)
        start_out.close()
        return rec
    # Idle only after a reconcile pass ran to its end in THIS boot (its first pass waits a boot jitter), and
    # only once the PCI end state is reached: a valid pci_ index for every large seeded collection and no
    # INVALID one left. A build killed by a restart is dropped on one pass and rebuilt on a later one (the
    # sweep period defaults to 600 s), so a quiet window after the first pass is not the end of the work.
    def extra() -> bool:
        if not a.reconcile_wait:
            return True
        if not reconcile_pass_did_work(logs.lines(*RECONCILE_PASS)):
            return False
        idx = [i for i in hnsw_indexes(inst) if i[0].startswith(PCI_PREFIX)]
        return sum(1 for i in idx if i[2]) >= a.collections and all(i[2] for i in idx)

    def on_sample(xs: list[Sample]) -> None:
        if restart_at and len({n for x in xs for n, _ in x.pci_building}) >= restart_at:
            raise MidQueueRestart

    restart_at = a.restart_mid_queue if label == "upgrade" else 0
    parked: list[dict] = []   # filled at idle: the moves parked for a missing prerequisite or paused, reported
    try:
        idle = wait_idle(inst, inst.service_port, t0, samples, IdleRule(a.idle_window, a.idle_wal_bytes),
                         deadline, f"new engine ({label})", extra, on_sample, parked=parked)
    except MidQueueRestart:
        last = samples[-1]
        if a.restart_mode == "kill":
            engine, supervisor = kill_engine_and_supervisor(inst)
            how = f"SIGKILL supervisor {supervisor} and engine {engine}"
        elif a.restart_mode == "with-pg":  # case D: PG restarts too, so no build can survive
            r = subprocess.run(["uv", "run", "--project", str(REPO), "nx", "daemon", "service", "stop", "--with-pg"],
                               env=new_env, cwd=REPO, capture_output=True, text=True, timeout=300)
            how = f"nx daemon service stop --with-pg (rc {r.returncode})"
        else:  # graceful, the path a user's restarts take: the supervisor's own stop, PG left running
            r = subprocess.run(["uv", "run", "--project", str(REPO), "nx", "daemon", "service", "stop"],
                               env=new_env, cwd=REPO, capture_output=True, text=True, timeout=300)
            how = f"nx daemon service stop (rc {r.returncode})"
        def _index_backends() -> list[list[str]]:
            return [] if a.restart_mode == "with-pg" else (inst.sql(
            "select pid, state, left(regexp_replace(query, '\\s+', ' ', 'g'), 200), coalesce(wait_event_type, ''), "
            "coalesce(wait_event, ''), backend_start::text, backend_type "
            "from pg_stat_activity where pid <> pg_backend_pid() and query ilike '%create index%'") or [])

        # Read right after the stop and again 2 s later: a kept build that finishes inside the wait would
        # otherwise leave no trace and read as killed.
        seen = {x[0]: x for x in _index_backends()}
        time.sleep(2.0)
        seen.update({x[0]: x for x in _index_backends()})
        survivors = list(seen.values())
        restart_lsn = ("" if a.restart_mode == "with-pg"
                       else (inst.sql("select pg_current_wal_lsn()::text") or [[""]])[0][0])
        log(f"restarted mid-queue at {last.t:.0f}s ({a.restart_mode}): {how}; "
            f"{len(survivors)} CREATE INDEX backend(s) still running")
        rec.update({"restart_mode": a.restart_mode, "restart_how": how, "restart_lsn": restart_lsn,
                    "index_backends_after_stop": [{"pid": int(x[0]), "state": x[1], "query": x[2], "wait_event_type": x[3],
                                                   "wait_event": x[4], "backend_start": x[5], "backend_type": x[6]}
                                                  for x in survivors]})
        rec.update({"reached_ready": True, "restarted_mid_queue_s": round(last.t, 1), "total_wal_bytes": last.lsn - base,
                    "pci_builds": build_timeline(samples), "move_wal_bytes": move_wal_bytes(samples, last),
                    "pre_move_wal_bytes": pre_move_wal_bytes(samples, marks["ready"], last),
                    "phases": {"migrate": _phase(base, first_mark(marks), marks["bind"]),
                               "ready": _phase(marks["bind"].lsn, marks["bind"], marks["ready"]),
                               "until_restart": _phase(marks["ready"].lsn, marks["ready"], last)}})
        rec["doctor"] = {"doctor_s": None, "note": "not run on a boot restarted mid-queue"}
        proc.wait(timeout=60)
        start_out.close()
        return rec
    rec["pci_builds"] = build_timeline(samples)
    rec["reconcile_pass_seen"] = reconcile_pass_did_work(logs.lines(*RECONCILE_PASS))
    # The fix adopts through the existing anchor path (event=pci_anchor_adopted ... index=<name>); the
    # pci_index_adopted name is accepted too. pci_builders_kept is the boot's "left the builder running" line.
    adopted = logs.lines("event=pci_anchor_adopted") + logs.lines("event=pci_index_adopted")
    rec["adopted_logged"] = bool(adopted)
    rec["builders_kept_logged"] = logs.lines("event=pci_builders_kept")[:3]
    rec["_adopted_lines"] = adopted
    if doc_thread is not None:
        doc_thread.join(timeout=a.max_wait)
    rec["doctor"] = doctor or {"doctor_s": None, "note": "still running when the boot went idle"}
    first = marks["pg_up"]
    rec["reached_ready"] = True
    rec["phases"] = {"migrate": _phase(base, first, marks["bind"]),
                     "ready": _phase(marks["bind"].lsn, marks["bind"], marks["ready"]),
                     "settle": _phase(marks["ready"].lsn, marks["ready"], idle)}
    rec["total_wal_bytes"] = idle.lsn - base
    rec["move_wal_bytes"] = move_wal_bytes(samples, idle)
    rec["pre_move_wal_bytes"] = pre_move_wal_bytes(samples, marks["ready"], idle)
    if None not in (first.io_write_bytes, idle.io_write_bytes, first.io_extend_bytes, idle.io_extend_bytes):
        rec["total_io_write_bytes"] = int(idle.io_write_bytes or 0) - int(first.io_write_bytes or 0)
        rec["total_io_extend_bytes"] = int(idle.io_extend_bytes or 0) - int(first.io_extend_bytes or 0)
    rec["elapsed_s"] = round(idle.t, 1)
    rec["parked_moves"] = [{"id": e.get("id"), "what": e.get("what"), "reason_class": e.get("reason_class")}
                           for e in parked]
    after = hnsw_indexes(inst)
    rec["hnsw"] = len(after)
    rec["pci"] = sum(1 for n, _, ok in after if n.startswith(PCI_PREFIX) and ok)
    rec["vectors_030_1_applied_after"] = applied(inst, "vectors-030-1")
    rec["_indexes"] = {n: node for n, node, _ in after}
    stop_new(new_env)
    proc.wait(timeout=60)
    start_out.close()
    return rec


def boot_new(inst: Install, a: argparse.Namespace, env: dict[str, str], rep: Report) -> None:
    """The gated boot, then a second boot on the same data dir: a same-version reboot when the upgrade
    reached ready (it should write next to nothing), a retry when it failed (does the failure repeat)."""
    first = measure_boot(inst, a, env, "upgrade", rep.checkpoint_lsn)
    first.pop("_adopted_lines", None)
    before = a._before  # noqa: SLF001
    idx = first.pop("_indexes", {})
    rep.hnsw_rebuilt = sorted(n for n, node in idx.items() if n in before and before[n] != node)
    rep.hnsw_new = sorted(n for n in idx if n not in before)
    rep.boots = [first]
    last = first
    rep.phases = first.get("phases", {})
    rep.total_wal_bytes = first.get("total_wal_bytes", 0)
    rep.move_wal_bytes = first.get("move_wal_bytes", 0)
    rep.pre_move_wal_bytes = first.get("pre_move_wal_bytes", 0)
    rep.boot_wal_bytes = boot_wal_bytes(first)
    first["boot_wal_bytes"] = rep.boot_wal_bytes
    rep.total_io_write_bytes = first.get("total_io_write_bytes")
    rep.total_io_extend_bytes = first.get("total_io_extend_bytes")
    rep.elapsed_s = first.get("elapsed_s", first.get("failed_s", 0.0))
    rep.vectors_030_1_applied_after = first.get("vectors_030_1_applied_after")
    if a.second_boot:
        label = ("resume" if "restarted_mid_queue_s" in first else
                 "reboot" if first["reached_ready"] else "retry")
        # After a graceful or kill restart PG is still up, so the second boot counts from the live LSN read at
        # the restart; after a with-pg restart, a failed boot or a clean stop, from the stopped cluster's checkpoint.
        try:
            base = first.get("restart_lsn") or inst.checkpoint_lsn()
            second = measure_boot(inst, a, env, label, base)
        except DataMoveNeverFinished:
            if label == "resume":   # the red is the stuck move; the report must still say the resume was not measured
                rep.resume = resume_analysis(first.get("pci_builds", []), [], [], a.restart_mode,
                                             second_measured=False)
            raise
        except HarnessError as exc:
            # A failure of the second boot is its own result; it never overwrites the first boot's.
            second = {"label": label, "reached_ready": False, "harness_error": f"second boot could not be measured: {exc}"}
        second.pop("_indexes", None)
        if second.get("reached_ready") or "phases" in second:
            second["boot_wal_bytes"] = boot_wal_bytes(second)  # reported; gated only as a plain reboot
        if label == "reboot" and second.get("reached_ready"):
            rep.reboot_wal_bytes = second["boot_wal_bytes"]   # the figure --ceiling-reboot gates
        rep.boots.append(second)
        last = second
        if label == "resume":
            rep.resume = resume_analysis(first.get("pci_builds", []), second.get("pci_builds", []),
                                         second.get("_adopted_lines", []), a.restart_mode,
                                         {x["pid"] for x in first.get("index_backends_after_stop") or []},
                                         second_measured=bool(second.get("reached_ready")))
        second.pop("_adopted_lines", None)
    rep.hnsw_after = last.get("hnsw")
    rep.pci_after = last.get("pci")


def jar_identity(jar: Path | None) -> str | None:
    """sha256 of the engine jar under test, so a verdict names exactly the bytes it ran."""
    if jar is None or not jar.is_file():
        return None
    h = hashlib.sha256()
    with jar.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def build_commit(build_ref: str | None) -> str | None:
    """The commit a gate jar was built from: scripts/build-gate-jar.sh stamps build_ref as <git short sha>+<nonce>."""
    if not build_ref:
        return None
    return build_ref.split("+", 1)[0] or None


def commit_matches(expected: str, built: str | None) -> bool:
    """A full or abbreviated expected commit against the short sha the jar carries."""
    if not built:
        return False
    n = min(len(expected), len(built))
    return n >= 7 and expected[:n].lower() == built[:n].lower()


def service_tree(commit: str) -> str | None:
    """The git tree id of service/ at ``commit`` (the engine's whole source), or None when git cannot say."""
    r = subprocess.run(["git", "-C", str(REPO), "rev-parse", f"{commit}:service"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def jar_identity_verdict(expected: str, built: str | None, tree_of) -> dict:
    """Whether the jar under test is the engine of ``expected``: built from it, or from a commit whose service/ tree
    is the same (scripts/build-gate-jar.sh reuses a cached jar while service/ is unchanged, so its stamp can name an
    earlier commit with identical engine sources)."""
    if commit_matches(expected, built):
        return {"ok": True, "how": "same commit", "expected": expected, "built": built}
    if built:
        want, have = tree_of(expected), tree_of(built)
        if want and want == have:
            return {"ok": True, "how": "same service/ tree", "expected": expected, "built": built, "service_tree": want}
    return {"ok": False, "how": "different engine", "expected": expected, "built": built}


def boot_wal_bytes(boot: dict) -> int:
    """WAL a boot wrote before it was ready: migrate + ready (PG up to /health 200). A failed boot's figure is
    its span up to the failure, or 0 when PG never answered (no sample); a failed boot is boot-failed whatever
    this says."""
    ph = boot.get("phases") or {}
    if "until_failure" in ph:
        return int(ph["until_failure"].get("wal_bytes", 0))
    if boot.get("reached_ready") and not all("wal_bytes" in (ph.get(k) or {}) for k in ("migrate", "ready")):
        # A ready boot with no measured span must not read as 0 bytes, a silent green.
        raise HarnessError(f"boot {boot.get('label')} reached ready but has no migrate/ready WAL figures: {ph}")
    return sum(int((ph.get(k) or {}).get("wal_bytes", 0)) for k in ("migrate", "ready"))


def ceiling_verdict(boot_wal: int, ceiling_boot: int | None, reboot_wal: int = 0,
                    ceiling_reboot: int | None = None) -> tuple[str, list[str]]:
    """The byte bounds, decided by Sam on 2026-11-10 (recorded on nexus-f3yqd.1). ``ceiling_boot`` gates the
    UPGRADE boot's migrate + ready (64 MiB on the release gate); ``ceiling_reboot`` gates a plain same-version
    ``reboot``'s migrate + ready (64 MiB on the release gate's same-version leg). Nothing after ready is gated: the
    total through settle was retired with the move pacing ruling (T2 nexus/sam-ruling-upgrade-gate-move-pacing-2026-11-23).
    A ``resume`` boot is never gated, because a PCI build kept across the restart writes its WAL while it migrates;
    ``--ceiling-reboot`` is refused with ``--restart-mid-queue`` for that reason. Returns the verdict and the bounds
    that tripped."""
    tripped = [name for name, value, bound in (("boot", boot_wal, ceiling_boot), ("reboot", reboot_wal, ceiling_reboot))
               if bound is not None and value > bound]
    if "boot" in tripped:
        return "boot-over-ceiling", tripped
    if tripped:
        return "reboot-over-ceiling", tripped
    gated = any(b is not None for b in (ceiling_boot, ceiling_reboot))
    return ("under-ceiling" if gated else "measured"), tripped


def default_jar() -> Path | None:
    jars = sorted(glob.glob(str(REPO / "service" / "target" / "nexus-service-*.jar")))
    jars = [j for j in jars if not j.endswith(("-sources.jar", "-javadoc.jar", "-tests.jar"))]
    return Path(jars[-1]) if jars else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Upgrade-boot write gate (nexus-f3yqd.1).")
    ap.add_argument("--prev-client", default="8.0.0", help="conexus release whose pinned engine builds the old state")
    ap.add_argument("--prev-python", default=OLD_CLIENT_PYTHON,
                    help=f"interpreter the old client runs under (default {OLD_CLIENT_PYTHON}, which every release supports)")
    ap.add_argument("--new-jar", type=Path, default=None, help="engine jar to upgrade to (default service/target)")
    ap.add_argument("--new-jar-commit", default=None,
                    help="commit the jar must have been built from: checked against the build_ref the booted engine "
                         "serves on /version (stamped by scripts/build-gate-jar.sh), or a commit with the same service/ tree (a cached gate "
                         "jar); a different engine or no stamp is exit 2")
    ap.add_argument("--collections", type=int, default=3, help="large collections, each above the PCI threshold")
    ap.add_argument("--rows", type=int, default=27_000, help="rows in each large collection")
    ap.add_argument("--control-rows", type=int, default=5_000, help="rows in the control (must stay under the threshold)")
    ap.add_argument("--seed", type=int, default=20261110)
    ap.add_argument("--ceiling", type=int, default=None,
                    help="retired: refused. The total through settle is not gated; use --ceiling-boot and "
                         "--ceiling-reboot (migrate + ready). Post-ready WAL is reported as move_wal_bytes")
    ap.add_argument("--ceiling-boot", type=int, default=None,
                    help="fail (exit 1, boot-over-ceiling) when the upgrade boot's migrate + ready WAL exceeds this")
    ap.add_argument("--ceiling-reboot", type=int, default=None,
                    help="fail (exit 1, reboot-over-ceiling) when the same-version reboot's migrate + ready WAL exceeds "
                         "this; refused with --restart-mid-queue (a resume boot is never gated) and --no-second-boot")
    ap.add_argument("--max-wait", type=float, default=None,
                    help=f"seconds each boot may take to reach idle (default {DEFAULT_MAX_WAIT_S:.0f}; "
                         f"{RESTART_LEG_MAX_WAIT_S:.0f} with --restart-mid-queue)")
    ap.add_argument("--data-move-sleep-ms", type=int, default=0, metavar="MS",
                    help="NX_DATA_MOVE_SLEEP_MS for the new engine's boots: the pause after every data-move chunk, "
                         "overriding each move's registered sleep_ms (0 to 60000; default 0, so the moves finish "
                         "inside --max-wait; recorded in the report)")
    ap.add_argument("--idle-window", type=float, default=60.0)
    ap.add_argument("--idle-wal-bytes", type=int, default=1 << 20)
    ap.add_argument("--work", type=Path, default=None, help="work dir (default a new temp dir, removed after)")
    ap.add_argument("--keep", action="store_true", help="keep the work dir")
    ap.add_argument("--json", type=Path, default=None, help="also write the report here")
    ap.add_argument("--rot", default="",
                    help="comma-separated rot shapes to plant before the old stop, or 'all': "
                         + ", ".join(ROT_SHAPES))
    ap.add_argument("--no-pci-wait", dest="pci_wait", action="store_false",
                    help="do not require per-collection indexes on the old engine (engines that predate PCI)")
    ap.add_argument("--no-second-boot", dest="second_boot", action="store_false",
                    help="skip the second boot (a same-version reboot after a good upgrade, a retry after a failed one)")
    ap.add_argument("--interrupt-build", action="store_true",
                    help="old state: kill the old engine while a pci_ index is being built (needs an INVALID pci_ after)")
    ap.add_argument("--restart-mid-queue", type=int, default=0, metavar="K",
                    help="kill the upgrade boot once its Kth pci_ build has started; the second boot then resumes")
    ap.add_argument("--restart-mode", choices=("graceful", "kill", "with-pg"), default="graceful",
                    help="how --restart-mid-queue restarts: nx daemon service stop with PG left up (a user's "
                         "path), SIGKILL of the supervisor and engine, or a stop --with-pg (no build survives)")
    ap.add_argument("--no-reconcile-wait", dest="reconcile_wait", action="store_false",
                    help="do not require a completed PCI reconcile pass before idle (engines without PCI)")
    ap.add_argument("--doctor-capture", type=Path, default=None, metavar="DIR",
                    help="profile each boot's nx doctor (py-spy, DEBUG log, pg_stat_activity every 5 s) into DIR")
    ap.add_argument("--no-bundle-refresh", dest="bundle_refresh", action="store_false",
                    help="boot the new engine on the old install's PG bundle as it is, even when it lacks pg_background "
                         "(every data move then parks). Default: replace a bundle that lacks pg_background, as nx upgrade does")
    ap.add_argument("--bundle-tag", default=None, metavar="TAG",
                    help="engine-service-v* tag whose PG bundle replaces one without pg_background (default: the tag "
                         "this checkout's client pins, engine_version.REQUIRED_ENGINE_VERSION)")
    ap.add_argument("--prepare-only", action="store_true",
                    help="build and stop the old state in --work/config and report it; boot nothing new")
    a = ap.parse_args(argv)
    a.rot = list(ROT_SHAPES) if a.rot == "all" else [r for r in a.rot.split(",") if r]
    unknown = [r for r in a.rot if r not in ROT_SHAPES]
    if unknown:
        ap.error(f"unknown rot shape(s) {unknown}; known: {', '.join(ROT_SHAPES)}")
    if a.rot and a.interrupt_build:
        ap.error("--rot and --interrupt-build cannot be combined: the interrupted state is taken before rot is planted")
    if a.ceiling_reboot is not None and (a.restart_mid_queue or not a.second_boot):
        ap.error("--ceiling-reboot gates the same-version reboot: it cannot be combined with --restart-mid-queue "
                 "(that second boot is a resume, which is never gated) or --no-second-boot (there is no reboot)")
    if a.restart_mid_queue and not a.second_boot:
        ap.error("--restart-mid-queue needs the second boot (drop --no-second-boot): the verdict is what it resumed")
    if a.ceiling is not None:
        ap.error("--ceiling is retired: the total WAL through settle is not gated (Sam, T2 "
                 "nexus/sam-ruling-upgrade-gate-move-pacing-2026-11-23). Bound migrate + ready with --ceiling-boot and "
                 "--ceiling-reboot; the WAL after ready is reported as move_wal_bytes")
    if not 0 <= a.data_move_sleep_ms <= 60_000:
        ap.error("--data-move-sleep-ms must be between 0 and 60000 (the registry's sleep_ms bounds)")
    if a.prepare_only and a.work is None:
        ap.error("--prepare-only needs --work, the directory the old state is left in")
    if a.rows < PCI_BUILD_MIN_ROWS or a.control_rows >= PCI_BUILD_MIN_ROWS:
        ap.error(f"--rows must be >= {PCI_BUILD_MIN_ROWS} and --control-rows below it (the engine default)")
    if a.max_wait is None:
        a.max_wait = RESTART_LEG_MAX_WAIT_S if a.restart_mid_queue else DEFAULT_MAX_WAIT_S
    elif a.restart_mid_queue and a.max_wait < RESTART_LEG_MAX_WAIT_S:
        log(f"warning: --max-wait {a.max_wait:.0f} is below the {RESTART_LEG_MAX_WAIT_S:.0f} s recommended for a "
            f"--restart-mid-queue leg; a resume boot that outlasts it fails the leg")
    a.new_jar = a.new_jar or default_jar()
    if not a.prepare_only and (a.new_jar is None or not a.new_jar.is_file()):
        ap.error("no engine jar: build one (scripts/mvnw-leased.sh -q -DskipTests package) or pass --new-jar")
    work = a.work or Path(tempfile.mkdtemp(prefix="nx-upgrade-boot-"))
    config = work / "config"
    config.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NX_", "NEXUS_"))}
    env.update({"NEXUS_CONFIG_DIR": str(config), "NX_LOCAL": "1"})
    inst = Install(config)
    rep = Report(prev_client=a.prev_client, prev_python=a.prev_python, new_jar=str(a.new_jar), rows_per_collection=a.rows,
                 ceiling_boot=a.ceiling_boot, ceiling_reboot=a.ceiling_reboot,
                 data_move_sleep_ms=a.data_move_sleep_ms,
                 new_jar_sha256=None if a.prepare_only else jar_identity(a.new_jar))
    rep.pacing_note = pacing_note(a.data_move_sleep_ms)
    log(rep.pacing_note)
    rc = 2
    try:
        t_prep = time.monotonic()
        build_old_state(inst, a, env, rep, work)
        rep.prepare_s = round(time.monotonic() - t_prep, 1)
        rep.data_dir_bytes = sum(f.stat().st_size for f in inst.pgdata.rglob("*") if f.is_file())
        if a.prepare_only:
            rep.verdict = "prepared"
            rc = 0
            return rc
        refresh_old_bundle(inst, a, env, rep)
        boot_new(inst, a, env, rep)
        rep.new_engine_version = rep.boots[0].get("engine_version") or {}
        rep.new_jar_commit = build_commit(rep.new_engine_version.get("build_ref"))
        if a.new_jar_commit and rep.boots[0].get("reached_ready"):
            rep.new_jar_identity = jar_identity_verdict(a.new_jar_commit, rep.new_jar_commit, service_tree)
            if not rep.new_jar_identity["ok"]:
                raise HarnessError(f"the engine under test reports build_ref "
                                   f"{rep.new_engine_version.get('build_ref')!r}, not commit {a.new_jar_commit} or "
                                   f"one with the same service/ tree: build the jar on that tree with "
                                   f"scripts/build-gate-jar.sh")
        if a.restart_mid_queue and rep.boots[0].get("reached_ready") and "restarted_mid_queue_s" not in rep.boots[0]:
            raise HarnessError(f"--restart-mid-queue {a.restart_mid_queue} never fired: the upgrade boot showed "
                               f"fewer than {a.restart_mid_queue} pci_ builds, so the restart leg tested nothing")
        ceiling_name, rep.ceilings_tripped = ceiling_verdict(rep.boot_wal_bytes, a.ceiling_boot, rep.reboot_wal_bytes,
                                                             a.ceiling_reboot)
        failed = [b["label"] for b in rep.boots if not b.get("reached_ready") and "harness_error" not in b]
        unmeasured = [b["harness_error"] for b in rep.boots if "harness_error" in b]
        if unmeasured and rep.boots[0].get("reached_ready"):
            # A good upgrade whose second boot could not be measured is a harness failure, not a red.
            raise HarnessError("; ".join(unmeasured))
        if failed:
            rep.verdict = "boot-failed"
            rep.error = f"boots that never reached ready: {failed}"
            rc = 1
        # resume_ok null (unmeasured) is kept out of this only by the raise and the boot-failed branch above.
        elif rep.resume and not rep.resume["resume_ok"]:
            rep.verdict = "restart-red"
            rc = 1
        else:
            rep.verdict = ceiling_name
            rc = 1 if rep.ceilings_tripped else 0
    except DataMoveNeverFinished as exc:   # the engine had the work and did not finish it: red, not a failed run
        rc = 1
        rep.verdict = "data-move-never-finished"
        rep.error = str(exc)
    except Exception as exc:  # noqa: BLE001 - every failure to measure is exit 2, never a red or a green
        rc = 2
        rep.verdict = "error"
        rep.error = f"{type(exc).__name__}: {exc}"
    finally:
        if not (a.prepare_only and rep.verdict == "prepared"):
            subprocess.run(["uv", "run", "--project", str(REPO), "nx", "daemon", "service", "stop", "--with-pg"],
                           env=env, cwd=REPO, capture_output=True, text=True)
        if not (a.prepare_only and rep.verdict == "prepared") and (inst.config_dir / "pg_credentials").exists():
            # If the stop above failed, a postmaster may still hold this pgdata: stop it there before any removal.
            try:
                if (inst.pgdata / "postmaster.pid").exists():
                    inst.pg_ctl("stop", "-m", "immediate", "-w")
            except (subprocess.SubprocessError, OSError, KeyError):
                pass
        if not (a.keep or a.work):
            shutil.rmtree(work, ignore_errors=True)
        text = json.dumps(asdict(rep), indent=1)
        sys.stdout.write(text + "\n")
        if a.json:
            a.json.write_text(text + "\n", encoding="utf-8")
    return rc


if __name__ == "__main__":
    sys.exit(main())
