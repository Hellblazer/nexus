# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-152 P5.1 (nexus-gmiaf.30) — Storage-service + Postgres supervisor.

Mirrors ``daemon/t3_daemon.py`` (T3Supervisor / run_t3_supervisor) on the
RDR-149 shared primitive (``ServiceRegistry`` + ``ServiceSupervisor``).

Per ``src/nexus/daemon/AGENTS.md`` (the standing gate), ALL lifecycle
logic lives in the shared primitive, not here. This module:

1. Ensures the nx-managed Postgres cluster is running (reusing
   ``pg_provision._start_cluster``).
2. Starts the native nexus-service binary (RDR-157 native-image; acquired via
   ``nx daemon service install-binary``) with the environment variables read
   from ``pg_credentials``, a free ``NX_SERVICE_PORT``, and process-group
   isolation (``start_new_session=True`` / ``os.killpg`` on stop; on Windows
   ``CREATE_NEW_PROCESS_GROUP`` plus a Job Object, stopped with ``CTRL_BREAK``,
   RDR-224 nexus-f9bgu.17). The
   cosign-verified native binary is the production launch artifact (RDR-161).
   ``NEXUS_SERVICE_JAR`` is an EXPLICIT dev/test opt-in that launches a JVM
   (``java -jar``) instead — never auto-discovered, never a silent fallback,
   and logged loudly as UNVERIFIED (amends RDR-161).
3. Waits for ``GET /health`` to return HTTP 200 (richer than bare-TCP: the
   HealthHandler returns ``{"status":"ok","db":"up"}`` or ``{"status":"error",
   "db":"down"}`` with a 503 status).
4. Publishes a lease via ``ServiceRegistry(tier="storage_service")`` under
   scope=service_identity() ONLY after a 200 response. The endpoint carries
   ``{"host": ..., "port": ..., "token": ...}``. The token is also published
   so clients can re-read it after an auto-restart (see HIGH-3 fix note).
   This matches what ``health._resolve_service_endpoint`` reads: tier=
   "storage_service", scope=service_identity() → addr file
   ``storage_service_addr.<identity>``.
5. Heartbeats the lease while: (a) service pid is alive, (b) ``/health`` returns
   200, (c) Postgres TCP-reachable. Delegates to ``supervisor.heartbeat_tick()``.
   When PG dies independently (service still alive), the run loop calls
   ``_ensure_pg_running()`` directly — a PG restart without a full service respawn.
   When the service is alive but BOTH ``/health`` and the dependency-free
   ``/livez`` go silent for ``_MAX_UNHEALTHY_HEARTBEATS`` consecutive beats
   (a genuine wedge: internal deadlock, GC spiral), ``heartbeat_once()`` returns
   ``(False, pg_ok)`` so the run loop exits non-zero — treating a stuck process
   identically to a process death and letting the OS watchdog restart the whole
   supervisor. TWO ENDPOINTS, TWO JOBS (nexus-hubc0): ``/health`` takes a pool
   connection and drives LEASE STAMPING (readiness); ``/livez`` touches nothing
   and holds the RESTART authority, so connection-pool exhaustion — which is
   precisely what ``/health`` cannot distinguish from death — no longer reads
   as a wedge.
6. ``mark_shutting_down()`` BEFORE ``os.killpg`` (RDR-151 P1.3 ordering).
7. RDR-175: OS init (launchd/systemd, RDR-174) is the single process watchdog.
   On service death OR the stuck-process threshold, the supervisor EXITS non-zero
   (3=service-unrecoverable, 4=PG-unrecoverable) and the OS restarts the whole
   process — there is no in-process respawn mechanism. PG-only death (service
   still alive) is the lone in-place recovery: the run loop restarts PG without
   bouncing the JVM.
8. LOUD failure when the service stays unreachable: ``StorageServiceStartError``
   (structured log + exception, no silent fall-through).

Postgres lifecycle ownership: the supervisor starts PG on demand but intentionally
does NOT stop PG on ``stop()`` — Postgres is an independently managed process that
may serve other clients. Only the nexus-service process group is managed by the
supervisor.

No direct-mode fallback — a service/PG outage is always fatal for callers.
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
import signal
import socket
import subprocess
import sys

# TEST SEAM (nexus-9p6sv): patch THIS attribute, never
# ``daemon_mod.subprocess.Popen`` -- ``daemon_mod.subprocess`` IS the stdlib
# module, so patching its Popen is PROCESS-GLOBAL and breaks every concurrent
# ``subprocess.run`` in the same xdist worker (service_registry.process_state's
# ``ps`` probe unpacks empty output -> ValueError). The spawn call site below
# routes through this indirection precisely so tests can mock the JVM spawn
# without touching the stdlib.
_popen = subprocess.Popen
import threading
import time
import dataclasses
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

import structlog

from nexus import _locking
from nexus import pdeathsig as _pdeathsig
from nexus.daemon import readiness
from nexus.daemon import session_end as _session_end
from nexus.db.onnx_model_root import (
    ENV_MODEL_DIR,
    apply_djl_cache_env,
    apply_ort_native_env,
    service_onnx_models_root,
)
from nexus.db.service_bge_model import service_bge_engine_dir_mismatch
from nexus.db.service_crossencoder_model import service_crossencoder_engine_dir_mismatch
from nexus.util import win_job as _win_job
from nexus.util.nx_argv import which_off_cwd
from nexus.daemon.appliance_handoff import HANDOFF_FILE_ENV
from nexus.daemon.service_registry import (
    DEFAULT_HEARTBEAT_INTERVAL,
    DEFAULT_STOP_ELECTION_BUDGET,
    ElectionBusyError,
    ServiceRegistry,
    ServiceSupervisor,
    SpawnLockBusyError,
    StartFencedError,
    clear_stop_marker,
    exit_if_process_unowned,
    fenced_exit_code,
    hard_kill_pid,
    pid_alive,
    pid_running,
    reclaim_lease_if_dead_owner,
    request_graceful_stop,
    service_identity,
    ttl_for_tier,
    wait_for_exit,
    write_stop_marker,
)
from nexus.daemon.service_registry import _WINDOWS_SHARING_RETRY_BUDGET_S
from nexus.daemon.service_registry import spawn_lock_filename
from nexus.daemon.stop_outcome import StopOutcome  # noqa: F401 — re-exported; the class lives there so this file stays under its size ceiling

_log = structlog.get_logger(__name__)

# ── Constants ──────────────────────────────────────────────────────────────────

#: Scope key published to the registry; MUST match health._STORAGE_SERVICE_SCOPE_KEY.
STORAGE_SERVICE_SCOPE_KEY: str = "storage_service"

#: Registry tier prefix. addr files = ``storage_service_addr.<uid>``.
#: DISTINCT from "t2" — see health._resolve_service_endpoint for the
#: tier+scope contract.
_REGISTRY_TIER: str = "storage_service"

#: The host the Java service binds to (loopback-only, no cross-host federation).
_SERVICE_HOST: str = "127.0.0.1"

#: PR_SET_PDEATHSIG arming lives in the shared ``nexus.pdeathsig`` primitive so
#: the JVM child (nexus-03bcg: an OOM-killed supervisor leaves NO orphaned-but-
#: serving JVM, no pid-keyed addr file or orphan sweep — both banned by the
#: RDR-149 lifecycle gate) and the aspect-worker's ``claude -p`` child
#: (nexus-4r9ja, RDR-173 RF-8) use ONE implementation. Re-exported under the
#: historical names so the Popen call site below and its tests are unchanged.
_LIBC = _pdeathsig.LIBC
_set_pdeathsig_preexec = _pdeathsig.set_pdeathsig_preexec

#: The engine setting that decides whether an ownerless chunk write is refused or only logged
#: (RDR-223 Phase 3 Step 2). An unset value means log-only on the engine; the local launch sets enforce.
OWNERLESS_WRITE_MODE_ENV = "NX_OWNERLESS_WRITE_MODE"
#: RDR-236 Phase 4 Step 2c (nexus-6pfgb.66): the engine's chunk-metadata allow-list mode, the same
#: shape as the ownerless-write mode: unset or blank is log-only on the engine, ``enforce`` refuses
#: a chunk write that names a key outside the CHUNK set with the typed 422 ``chunk_metadata_key_refused``.
CHUNK_KEY_CHECK_MODE_ENV = "NX_CHUNK_KEY_CHECK_MODE"
#: The engine setting that overrides every registered data move's ``sleep_ms``, the pause between a move's
#: chunks (``DataMoveWorker.SLEEP_ENV``; 0 to 60000, read at engine boot, unset or blank means each move keeps
#: its own). The local launch sets 0 (nexus-880-upgrade-floor-wait, Sam 2026-12-14 "Fast moves on local").
DATA_MOVE_SLEEP_ENV = "NX_DATA_MOVE_SLEEP_MS"
#: The engine setting for how many dml_utils workers run one data move's chunks at once
#: (``DataMoveWorker.THREADS_ENV``; the engine clamps it to 1-4 and reads it only when ``NX_ENGINE_LOCAL`` is ``1``,
#: so a managed engine keeps one worker). The local launch sets 3 (nexus-zzbtl): the rdr229-stamp-chunks move is
#: 96% HNSW inserts, and four parallel sessions measured 2.8x faster than one.
DATA_MOVE_THREADS_ENV = "NX_DATA_MOVE_THREADS"
DATA_MOVE_THREADS_DEFAULT = "3"


class HealthProbe(Enum):
    """Outcome of a ``GET /health`` probe (nexus-7f7gb).

    Three states, because two were not enough to make a restart decision:

    - ``OK``      — 200. Serving.
    - ``UNREADY`` — answered with a non-200 status. The process is ALIVE and
      talking; its dependency is unhappy. Restarting cannot fix that and does
      sever in-flight clients, so this never counts toward a restart.
    - ``UNKNOWN`` — no answer at all (timeout, refused, unset port). The only
      evidence consistent with a wedged process, and therefore the only state
      that advances the restart counter.
    """

    OK = "ok"
    UNREADY = "unready"
    UNKNOWN = "unknown"


#: Name of the spawn lock file inside config_dir. Defined by the primitive, so a holder
#: (``ServiceRegistry.try_hold_spawn_lock``, used by ``nx daemon service pg-upgrade``) and this
#: supervisor's ``start()`` take the same file.
_SPAWN_LOCK_FILE: str = spawn_lock_filename(_REGISTRY_TIER)

#: How long to wait for the service /health to return 200 before failing,
#: OUTSIDE a migration (PRE_MIGRATION / POST_MIGRATION phases — see
#: nexus.daemon.readiness). Unchanged from the historical constant.
_READY_TIMEOUT: float = 60.0

#: nexus-8vp0i (GH #1486): the engine runs Liquibase BEFORE binding HTTP, so
#: /health is unreachable for the whole migration — a real first-boot
#: migration on a large store runs 20-25 minutes (rdr180-001 on 107k
#: chunks). The old fixed 60s _READY_TIMEOUT killed the engine mid-changeset
#: on every such boot. These bound the MIGRATING phase instead: 600s of no
#: progress (no new log line AND no executing admin backend) is a stall;
#: 3600s when the PG probe itself is unavailable (managed PG, no local
#: psql) and log lines are the only evidence. See readiness.py.
_MIGRATION_STALL_TIMEOUT: float = readiness.DEFAULT_MIGRATION_STALL_TIMEOUT
_MIGRATION_UNOBSERVABLE_TIMEOUT: float = (
    readiness.DEFAULT_MIGRATION_UNOBSERVABLE_TIMEOUT
)

#: Interval between /health polls during startup.
_READY_POLL_INTERVAL: float = 0.5

#: Minimum interval between "migration in progress" structlog lines while
#: MIGRATING (nexus-8vp0i) — every poll tick would be log spam over a
#: 20+ minute migration.
_MIGRATION_PROGRESS_LOG_INTERVAL: float = 30.0

#: After SIGTERM, wait this long before escalating to SIGKILL. Applies to
#: a supervisor stopping ITS OWN child (``_stop_service``,
#: ``_kill_after_readiness_failure``) — see ``_SUPERVISOR_STOP_GRACE``
#: below for the OUTER wait on the supervisor PROCESS itself, which must
#: strictly exceed this tier's own inner total.
_GRACEFUL_STOP_TIMEOUT: float = 5.0

#: Bound on reaping a child after a SIGKILL escalation. SIGKILL is
#: unblockable, so this is near-instant in the overwhelming case; kept
#: bounded (rather than an unbounded ``wait()``) so a pathological
#: uninterruptible-sleep (D-state) child cannot hang the stopper forever.
_POST_KILL_REAP_TIMEOUT: float = 2.0

#: Budget for each of the two election-flock waits on the STOP path
#: (``mark_shutting_down`` then ``relinquish``, in ``StorageServiceSupervisor.
#: stop``) — nexus-cd1k0 review round 3 finding 6. Before this, both calls
#: passed no budget at all (an unconditionally BLOCKING ``LOCK_EX``), which
#: made ``_SUPERVISOR_STOP_GRACE``'s docstring claim -- that it strictly
#: exceeds the inner worst case -- false: an unbounded wait has no worst
#: case for any outer grace to exceed. Reuses the shared primitive's
#: ``DEFAULT_STOP_ELECTION_BUDGET`` rather than a tier-local number; see
#: that constant's docstring for why a few seconds is ample and why
#: exhaustion (``ElectionBusyError``) is caught as best-effort at both call
#: sites below, never allowed to skip the child-teardown that follows.
_STOP_ELECTION_BUDGET: float = DEFAULT_STOP_ELECTION_BUDGET

#: nexus-cd1k0.1: the OUTER stopper (``stop_storage_service``) waits for
#: the SUPERVISOR PROCESS itself to exit after SIGTERM. A CLEAN stop
#: needs the supervisor to first (a) publish the shutdown marker, (b)
#: relinquish the lease -- EACH of those bounded by ``_STOP_ELECTION_BUDGET``
#: per nexus-cd1k0 review round 3 finding 6, above -- and then (c) stop its
#: own engine child, up to ``_GRACEFUL_STOP_TIMEOUT`` (SIGTERM grace) plus
#: ``_POST_KILL_REAP_TIMEOUT`` (post-SIGKILL reap) — before the supervisor
#: process itself can exit. Reusing ``_GRACEFUL_STOP_TIMEOUT`` for BOTH the
#: inner (engine) and outer (supervisor) wait made the two windows race: a
#: supervisor that legitimately needed its own full inner grace to shut
#: down cleanly could still get SIGKILLed by the OUTER caller for "taking
#: too long", even though nothing was wrong — the outer window simply lost
#: the race it was never given enough margin to win. This is strictly
#: longer than that inner worst case -- 2 * ``_STOP_ELECTION_BUDGET`` (the
#: two election waits, worst case each spending its full budget before
#: raising ``ElectionBusyError``) plus ``_GRACEFUL_STOP_TIMEOUT`` plus
#: ``_POST_KILL_REAP_TIMEOUT`` -- plus a small margin for the supervisor's
#: own log-flush + exit-path overhead, so a genuinely clean stop always has
#: room to finish.
#:
#: WINDOWS (RDR-224, nexus-f9bgu.33, review m2): each of the four lease-file
#: operations inside those two election blocks (the read and the replace in
#: ``mark_shutting_down``, the read and the unlink in ``relinquish``) is wrapped
#: in the sharing-violation retry, up to ``_WINDOWS_SHARING_RETRY_BUDGET_S``
#: each, which the POSIX figure never carried. A violation lasting the budget on
#: every operation made a CLEAN shutdown outrun the grace and get hard-killed
#: mid-way, the race this constant exists to prevent. The figure is therefore
#: per platform (:func:`_supervisor_stop_grace`); POSIX keeps 12 s.
_STOP_LEASE_RETRIED_OPS: int = 4


def _supervisor_stop_inner_worst_case(*, windows: bool) -> float:
    """The longest a CLEAN supervisor shutdown can take: two election waits,
    on Windows four sharing-violation retries, the engine's SIGTERM grace and
    its post-kill reap."""
    sharing = _STOP_LEASE_RETRIED_OPS * _WINDOWS_SHARING_RETRY_BUDGET_S if windows else 0.0
    return 2 * _STOP_ELECTION_BUDGET + sharing + _GRACEFUL_STOP_TIMEOUT + _POST_KILL_REAP_TIMEOUT


def _supervisor_stop_grace(*, windows: bool) -> float:
    """The outer wait: strictly longer than the inner worst case, plus 1 s for the
    supervisor's own log-flush and exit path."""
    return _supervisor_stop_inner_worst_case(windows=windows) + 1.0


_SUPERVISOR_STOP_GRACE: float = _supervisor_stop_grace(windows=sys.platform == "win32")

#: Bound on the readiness monitor's pg_probe call (nexus-cd1k0.19 review
#: round 2, finding 5). ``_migration_pg_probe`` shells out to ``psql``
#: with NO timeout before this — the exact phase the readiness module
#: exists to survive (MIGRATING, 20+ minutes) is the phase where a single
#: tick could block unboundedly on an unresponsive local psql, making
#: ``stop_check`` invisible for that duration: nothing else in that
#: tick's path could notice a pending stop request until this call
#: returned. Comfortably below ``_SUPERVISOR_STOP_GRACE`` so even a
#: fully-blocked probe (this tier's own throttle already caps how often
#: it fires, to once per ``_MIGRATION_PG_PROBE_MIN_INTERVAL``) leaves
#: ample room for the rest of the stop path to finish inside the outer
#: stopper's grace window. (This tier's own throttle is
#: ``readiness.DEFAULT_PG_PROBE_MIN_INTERVAL`` = 5.0s — how often the
#: probe fires at all, orthogonal to how long any one call may take.)
_PG_PROBE_TIMEOUT: float = 3.0

#: HTTP timeout for /health probes.
#:
#: nexus-7f7gb (GH #1419 Issue 3b): was 2.0s, BELOW the contention window it
#: had to survive. ``GET /health`` is implemented engine-side as
#: ``dataSource.getConnection()`` + ``SELECT 1`` (HealthHandler.java), so it
#: takes a HikariCP pool connection — and the pool's own connectionTimeout is
#: 30s. Under CPU-bound indexing the pool is contended, /health blocks well
#: past 2s, and a probe budget that small made "the pool is busy"
#: indistinguishable from "the process is wedged". The probe that decides
#: whether to KILL the service must not be tighter than the resource it
#: contends for.
#:
#: nexus-hubc0: LOWERED 4.0 -> 2.0, which is a tightening made SAFE by moving
#: the restart decision off this endpoint. /health's 4.0s existed solely so a
#: contended pool could not masquerade as a wedge; now that ``/livez`` owns the
#: restart decision, a /health timeout means only "not ready this beat" — it
#: costs a lease stamp, never a kill. Readiness does not need to outlast the
#: pool's 30s connectionTimeout, so the budget goes back down and buys the TTL
#: margin the invariant had lost (see _LIVEZ_TIMEOUT).
_HEALTH_TIMEOUT: float = 2.0

#: Timeout for the ``GET /livez`` liveness probe (nexus-hubc0).
#:
#: ``/livez`` is engine-side implemented with NO pool access, no SELECT, no I/O
#: beyond the socket (LivezHandler.java, shipped in engine-service-v0.1.55), so
#: it cannot be slowed by a saturated HikariCP pool or an unhappy Postgres. A
#: process that cannot answer a socket-only route within a second is not busy,
#: it is wedged — which is exactly the discrimination the restart decision
#: needs and which /health, by construction, can never provide.
_LIVEZ_TIMEOUT: float = 1.0

#: The storage-service lease TTL is a SUBSTRATE parameter — it lives in the shared
#: primitive (``service_registry.TIER_TTLS["storage_service"]``, resolved via
#: ``ttl_for_tier``), NOT here, per RDR-149 (no tier-specific lifecycle code
#: outside the substrate). nexus-lz3f2: the storage-service heartbeat tick can
#: take up to ``_HEALTH_TIMEOUT`` (2s) + ``DEFAULT_HEARTBEAT_INTERVAL`` (1s) ≈ 3s,
#: grazing the 3s default; the 15s tier override gives ~15 missed-beats of margin.
#: TRADE-OFF (nexus-om64x): this also widens the post-restart stale-endpoint
#: window — the old lease lingers until TTL — from 3s to 15s; the client re-spawn
#: backstop nexus-03bcg is what closes that window for a dead supervisor.

#: Consecutive heartbeats where the process is alive but /health returns
#: non-200 before the supervisor exits non-zero for an OS restart. Handles
#: stuck-but-alive states (connection-pool exhaustion, GC pause, internal
#: deadlock) that are the most common partial-failure mode — and which the OS
#: watchdog (RDR-175) cannot catch on its own, since it only sees process
#: death.
#:
#: nexus-7f7gb: was 3, which with the old 2s probe gave a ~3s grace window —
#: an ordinary indexing burst crossed it and cycled the service mid-batch,
#: severing in-flight clients (which then retried, adding load: the loop was
#: self-amplifying). Only beats with no answer from EITHER endpoint advance
#: this counter: a 503 means /health ANSWERED, and (nexus-hubc0) a silent
#: /health whose /livez still answers is a contended pool, not a wedge. 4 beats
#: x ~5s tick = ~20s of total silence before the supervisor exits for
#: an OS restart — long enough that saturation cannot masquerade as death,
#: short enough that a real deadlock is still caught. RDR-175 retired the in-process respawn mechanism; this
#: DETECTION is retained but its action is now exit-for-OS-restart, not respawn.
_MAX_UNHEALTHY_HEARTBEATS: int = 4

#: nexus-59bah: a heartbeat tick that takes longer than this is logged as
#: slow, naming its phases; one that takes at least the lease TTL is logged
#: as an ERROR, because the lease has by then expired under a live service
#: and every discoverer reads it as absent. Observed 2026-09-06 in the
#: package-upgrade rehearsal: the supervisor stayed alive, the heartbeat
#: stamp stopped for 17+ s during an in-place venv reinstall, and nothing
#: was logged. The tick's own probes are bounded (health 2 s, livez 1 s,
#: PG 0.5 s); the write goes through a blocking election flock and an
#: os.replace on whatever filesystem holds the config dir, which is where an
#: I/O stall lands. A stall must be VISIBLE, whatever its phase.
_HEARTBEAT_SLOW_S: float = 3.0


# ── Errors ─────────────────────────────────────────────────────────────────────


class StorageServiceStartError(RuntimeError):
    """Raised when the storage service or Postgres fails to become ready.

    Per the LOUD-failure contract: a service/PG outage blocks all storage
    and must surface clearly. Never silently degrade.

    ``still_starting`` is True only when the raiser saw a live supervisor that
    reported no error before its wait ran out (an engine that may still be
    migrating), so a caller can report a warning instead of a failure; a crash,
    an exit, or a supervisor that reported an error leaves it False
    (nexus-86aaz r2: decided by the raiser, never from the message text).
    """

    def __init__(self, *args: object, still_starting: bool = False) -> None:
        super().__init__(*args)
        self.still_starting = still_starting


class LegacyChashStartRefused(StorageServiceStartError):
    """The legacy-chash guard refused the engine start (nexus-f3yqd): exit 75, the message says what to run."""

    exit_code = 75


# ── Credential helpers ─────────────────────────────────────────────────────────

def _read_pg_credentials(creds_path: Path) -> dict[str, str]:
    """Parse ``pg_credentials`` shell-env file into a {key: value} dict.

    Lines starting with ``#`` and blank lines are skipped.
    Raises ``FileNotFoundError`` if the file is absent.
    """
    result: dict[str, str] = {}
    for line in creds_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, _, v = line.partition("=")
            result[k.strip()] = v.strip()
    return result


# ── Native binary discovery ──────────────────────────────────────────────────


def _find_service_binary(config_dir: Path) -> Path | None:
    """Locate the nexus-service NATIVE binary, or None when none is installed.

    RDR-157 ships per-OS/arch native-image binaries (no JVM); RDR-161 made the
    native binary the SOLE launch artifact. When one is present the supervisor
    execs it directly. Absence is NOT an error here — the caller raises loudly
    (there is no legacy JVM fallback to defer to).

    Search order:
    1. ``NEXUS_SERVICE_BIN`` env override. Set-but-missing FAILS LOUD — an
       operator who named a binary that does not exist made a mistake worth
       surfacing.
    2. The well-known installed location ``<config_dir>/service/nexus-service``.
    """
    # NOTE (RDR-157 P4.2, bead nexus-vwvv5.18): positioning the binary at the
    # well-known path / setting NEXUS_SERVICE_BIN is the distribution launcher's
    # job, delivered by the fresh-machine E2E. P4.1 only makes the supervisor
    # ABLE to launch a binary that is already present.
    env_override = os.environ.get("NEXUS_SERVICE_BIN", "").strip()
    if env_override:
        p = Path(env_override)
        if p.is_file():
            # nexus-4e96a fix round: canonicalize BEFORE returning. The
            # nexus-4e96a artifact-mismatch check compares this value
            # cross-process; an unresolved relative/symlinked spelling from
            # process A's CWD would either false-positive-block process B's
            # differently-spelled-but-identical path, or (worse) silently
            # MATCH two different files whose relative spelling coincides —
            # exactly the silent-misattachment class this bead exists to
            # kill. strict=False defensively: the file was just confirmed to
            # exist above, but resolve() must never raise here.
            return _require_executable(p.resolve(strict=False), "NEXUS_SERVICE_BIN")
        raise StorageServiceStartError(
            f"NEXUS_SERVICE_BIN is set to {env_override!r} but the file does not "
            "exist. Point it at a built native nexus-service binary, or unset it "
            "to use the installed binary."
        )

    from nexus.daemon.binary_lifecycle import well_known_binary_path  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

    well_known = well_known_binary_path(config_dir)
    if well_known.is_file():
        return _require_executable(well_known, "nexus-service")
    return None


def _require_executable(p: Path, label: str) -> Path:
    """Return *p* if it carries the execute bit; fail loud with a chmod remedy.

    A present-but-non-executable binary would otherwise surface as a bare
    ``PermissionError`` from ``subprocess.Popen`` — an errno, not a remedy.
    """
    if not os.access(p, os.X_OK):
        raise StorageServiceStartError(
            f"{label} at {p} is not executable. Make it runnable: chmod +x {p}"
        )
    return p


def _find_service_jar() -> Path | None:
    """Resolve an EXPLICIT, opt-in service JAR, or None.

    Dev/test escape hatch amending RDR-161 (which made the cosign-signed native
    binary the sole launch artifact). The JAR is **never auto-discovered and
    never a silent fallback** — it launches ONLY when ``NEXUS_SERVICE_JAR`` is
    set, preserving RDR-161's "never silently mask a missing native binary"
    supply-chain intent. The JAR is NOT signature-verified; the caller logs
    that loudly. Set-but-missing fails loud (an operator who named a JAR that
    does not exist made a mistake worth surfacing).
    """
    override = os.environ.get("NEXUS_SERVICE_JAR", "").strip()
    if not override:
        return None
    p = Path(override)
    if p.is_file():
        # nexus-4e96a fix round: canonicalize — see the matching comment in
        # _find_service_binary; same cross-process comparison hazard applies
        # to the JAR opt-in.
        return p.resolve(strict=False)
    raise StorageServiceStartError(
        f"NEXUS_SERVICE_JAR is set to {override!r} but the file does not exist. "
        "Point it at a built nexus-service-*.jar, or unset it to use the "
        "installed native binary."
    )


def jar_launch_stack_marker() -> str | None:
    """The process-table argv substring that identifies an engine launched
    via the explicit ``NEXUS_SERVICE_JAR`` opt-in, or ``None`` when unset.

    nexus-cd1k0.6 finding (9) follow-up (T2 review-wave2-daemon): this
    used to live inline in ``service_registry.storage_service_stack_
    matcher`` -- but RDR-161's amendment confines every literal
    JVM-launch-argv identifier to THIS module (the sanctioned file the
    ``tests/daemon/test_rdr161_native_only_gate.py`` inverse-grep gate
    allows), and that inline construction put the literal token in
    ``service_registry.py`` too. Hosting it here and having the matcher
    call this function keeps the gate's contract intact -- the JVM
    launch identifier appears in exactly one file -- without changing
    what the matcher actually matches.

    Deliberately NOT :func:`_find_service_jar`: that function is the
    LAUNCH-time resolver and fails loud (raises
    ``StorageServiceStartError``) when the override names a missing
    file, which is correct for "am I about to launch this" but wrong for
    "does this argv belong to an ALREADY-RUNNING engine" -- a caller
    matching against the live process table (the stop path, the
    changelog-lock liveness gate, ``restart-stale``'s sweep) must never
    raise merely because the override file was since removed or renamed;
    it should simply not match. Canonicalized the same way
    (``Path(...).resolve(strict=False)``) so the comparison matches what
    actually landed in the spawned argv.
    """
    jar_override = os.environ.get("NEXUS_SERVICE_JAR", "").strip()
    if not jar_override:
        return None
    return f"-jar {Path(jar_override).resolve(strict=False)}"


#: The program names the JVM-fallback launch runs (``_resolve_java_executable``), case-folded.
_JAVA_PROGRAM_NAMES = frozenset({"java", "java.exe"})
_ABSOLUTE_PROGRAM = re.compile(r"^(?:/|[A-Za-z]:/)")  # POSIX, drive letter or UNC (//host), slashes normalised


def jar_launch_command_matches(command: str, marker: str) -> bool:
    """True when *command* is a JVM running the jar *marker* names, not one that only names it (``--jar <jar>``).

    nexus-f3yqd.2.22: ``marker in command`` swept lab-run's root wrapper around the MVV driver (EPERM, stop exit 1
    before PG). Process tables render argv unquoted, so the program is everything before the first `` -`` option
    and its last path component must be java/java.exe; a spaced JDK path (``C:\\Program Files``) still matches.
    """
    if f" {marker} " not in f" {command} ":
        return False
    program = command.split(" -", 1)[0].strip().replace("\\", "/")
    absolute_or_bare = "/" not in program or _ABSOLUTE_PROGRAM.match(program)  # not `sudo /usr/bin/java`
    return bool(absolute_or_bare) and program.rsplit("/", 1)[-1].lower() in _JAVA_PROGRAM_NAMES


#: Minimum JDK for the JVM-fallback launch. MUST equal
#: ``maven.compiler.release`` in ``service/pom.xml`` (the property, not the
#: maven-compiler-plugin's retyped copy). The wheel does not ship the pom, so
#: the runtime cannot read it; ``tests/daemon/test_java_floor_matches_pom.py``
#: is what keeps the two equal, and it reads the pom rather than this value.
_JAVA_FLOOR: int = 25


#: Opt OUT of the image's baked IPv4-only stack. Unset means the baked
#: default stands, which is what the WSL2 appliance needs and what every
#: deployment this repo knows of wants: the cloud egress proxy is IPv4 too
#: (``EgressProxy.java:34``). The opt-out exists for a deployment that turns
#: out to need a dual-stack listener, not for one already known to.
#:
#: This supervisor is its ONLY reader, so the opt-out exists only where
#: nexus launches the engine. The managed cloud engine does not: its image
#: entrypoint execs the binary directly, so there the baked IPv4-only stack
#: always applies. That is correct by design, not an unreachable knob
#: (nexus-wovg1, measured on engine-service-v0.1.130's deploy): the engine
#: binds 127.0.0.1, and its database host and Voyage endpoint both resolve
#: A-only, reached over IPv4 paths in a subnet with no IPv6 route.
IPV4_ONLY_ENV = "NX_SERVICE_IPV4_ONLY"


def _ipv4_only_disabled(env_value: str | None) -> bool:
    """True when the caller explicitly DISABLED the IPv4-only stack.

    Unset or blank is False: the baked default stands. An unrecognised value
    RAISES rather than being read either way -- both reviewers of
    nexus-ijue9.7 made the same point independently, that a typo must not
    silently select a networking posture, because the symptom on the appliance
    is a service that boots healthy and is unreachable from Windows with no
    signal anywhere.

    It raises :class:`StorageServiceStartError`, the type every other
    env-validation failure in this module raises, because that is the type
    ``nx daemon service start`` and ``nx init`` catch to print ``Error: ...``
    and exit 2. A bare ``ValueError`` here reached the user as a raw
    traceback: a typo in an env var answered with a stack dump, which is the
    opposite of the legible refusal this check exists to give.
    """
    if env_value is None or not env_value.strip():
        return False
    v = env_value.strip().lower()
    if v in {"0", "false", "no"}:
        return True
    if v in {"1", "true", "yes"}:
        return False
    raise StorageServiceStartError(
        f"{IPV4_ONLY_ENV} is set to {env_value!r}, which is neither a recognised "
        "yes (1/true/yes) nor a recognised no (0/false/no). Refusing to guess: "
        "this selects the socket family the engine binds, and reading it wrongly "
        "produces a service that looks healthy and is unreachable from Windows."
    )


#: How many ``hs_err_<pid>.log`` JVM crash reports the logs directory keeps
#: (nexus-o5xyx.2). Each is ~100 KB and a crash-looping service writes one per
#: start, so the newest few are kept and the rest are reaped at each launch.
_HS_ERR_KEEP = 5


def _reap_old_hs_err(logs_dir: Path, keep: int = _HS_ERR_KEEP) -> list[Path]:
    """Delete all but the newest *keep* ``hs_err_*.log`` files in *logs_dir*.

    Best-effort by design: a reap failure must never stop a service from starting,
    and a missing directory simply has nothing to reap. Returns the deleted paths.
    """
    try:
        found = sorted(
            logs_dir.glob("hs_err_*.log"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return []
    reaped: list[Path] = []
    for old in found[max(keep, 0):]:
        try:
            old.unlink()
            reaped.append(old)
        except OSError:
            continue
    return reaped


def _resolve_java_executable() -> str:
    """Return the ``java`` launcher for the JAR path, or fail loud with a remedy.

    Honours ``JAVA_HOME`` (``$JAVA_HOME/bin/java``) then falls back to ``java``
    on ``PATH``. A JAR launch with no JVM available must fail with an actionable
    message, not a bare ``FileNotFoundError`` from ``Popen``.
    """
    java_home = os.environ.get("JAVA_HOME", "").strip()
    if java_home:
        cand = Path(java_home) / "bin" / "java"
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    # Off the working directory: this result is the Popen head, and on Windows
    # ``shutil.which`` answers with a ``java.exe`` in the cwd first (nexus-f9bgu.37).
    found = which_off_cwd("java")
    if found:
        return found
    raise StorageServiceStartError(
        "NEXUS_SERVICE_JAR launch requires a Java runtime, but no 'java' was "
        f"found on PATH or via JAVA_HOME. Install a JDK (>= {_JAVA_FLOOR}), or "
        "unset NEXUS_SERVICE_JAR to use the native binary."
    )


def _resolve_launch_artifact(config_dir: Path) -> tuple[Path, str]:
    """Resolve the service launch artifact and its kind.

    Returns ``(path, kind)`` where kind is ``"jar"`` (explicit ``NEXUS_SERVICE_JAR``
    opt-in, dev/test, UNVERIFIED) or ``"native"`` (the RDR-161 cosign-verified
    binary, the production default). The JAR is checked first ONLY because it is
    an explicit override; with it unset the native binary is the sole path.
    """
    jar = _find_service_jar()
    if jar is not None:
        _log.warning(
            "storage_service_jar_launch",
            jar=str(jar),
            verified=False,
            note="launching the UNVERIFIED dev/test JAR via NEXUS_SERVICE_JAR, "
            "not the cosign-signed native binary (RDR-161). For production "
            "use the installed native binary.",
        )
        return jar, "jar"
    binary = _find_service_binary(config_dir)
    if binary is None:
        raise StorageServiceStartError(
            "No nexus-service launch artifact found. Acquire the signed native "
            "binary:\n"
            "  nx daemon service install-binary <engine-service tag>\n"
            "or point NEXUS_SERVICE_BIN at a built native binary. For local "
            "dev/test you may instead set NEXUS_SERVICE_JAR to a built "
            "nexus-service-*.jar (unverified; requires a JVM)."
        )
    return binary, "native"


def requested_launch_artifact_if_explicit(config_dir: Path) -> tuple[Path, str] | None:
    """Return the launch artifact THIS process explicitly requested, or None.

    "Explicit" means ``NEXUS_SERVICE_JAR`` or ``NEXUS_SERVICE_BIN`` is set in
    this process's environment. Neither set -> ``None``: the well-known
    installed binary that :func:`_resolve_launch_artifact` would otherwise
    fall back to is an AMBIENT default, not a request worth enforcing against
    a live lease (nexus-4e96a: the mismatch check below must never fire on
    ordinary well-known-path drift or production flows, which set neither
    var — only on an operator/gate that named a specific artifact).

    When either var IS set, resolution (including the set-but-missing LOUD
    failure) is delegated to :func:`_resolve_launch_artifact` — one source of
    truth for what "the requested artifact" resolves to, shared with the
    actual spawn path.

    Exists so callers outside this module (``commands/daemon.py``'s
    ``ensure_storage_supervisor``, the load-bearing short-circuit) can ask
    "did the CALLER ask for a specific artifact" without importing
    ``_find_service_jar`` directly — RDR-161's inverse-grep gate
    (``test_rdr161_native_only_gate.py``) confines JAR-launch identifiers to
    this module.
    """
    jar_env = os.environ.get("NEXUS_SERVICE_JAR", "").strip()
    bin_env = os.environ.get("NEXUS_SERVICE_BIN", "").strip()
    if not jar_env and not bin_env:
        return None
    return _resolve_launch_artifact(config_dir)


def _raise_or_warn_on_artifact_mismatch(
    config_dir: Path, endpoint: dict[str, Any]
) -> None:
    """Shared mismatch check (nexus-4e96a) for BOTH short-circuit layers:
    :meth:`StorageServiceSupervisor._start_locked` (the ``--foreground`` /
    OS-unit path) and ``commands.daemon.ensure_storage_supervisor`` (the
    load-bearing CLI-level short-circuit, ``commands/daemon.py:597-633``).
    ONE implementation so the two layers cannot drift on what "mismatch"
    means.

    No-op when this process made no explicit request — see
    :func:`requested_launch_artifact_if_explicit`. Never fires on ordinary
    well-known-path drift or ambient production flows (neither env var set
    there — sweep-proven, see the nexus-4e96a design record). When it DOES
    fire:

    COMPARISON CONTRACT (fix round, nexus-4e96a round-1 critique): equality
    is CANONICAL-ABSOLUTE path equality, never raw string equality. Both
    sides are resolved before this function ever sees them —
    ``requested_launch_artifact_if_explicit`` canonicalizes at the source
    (``_find_service_jar`` / ``_find_service_binary``), and ``_publish``
    canonicalizes defensively on the way into the lease — so a relative or
    symlinked spelling of the SAME file from a different CWD compares equal,
    and two files that happen to share a relative spelling from different
    CWDs are correctly told apart. Comparing unnormalized strings was the
    original round-1 gap: it could either false-positive-block an identical
    file or, worse, silently match two different ones — the exact silent-
    misattachment class this bead exists to kill.

    - Lease endpoint carries ``"artifact"`` and it differs from the
      requested path -> LOUD :class:`StorageServiceStartError` naming both
      artifacts + the remedy.
    - Lease endpoint lacks ``"artifact"`` (a pre-fix supervisor's lease) ->
      ALLOW, logged as ``storage_service_artifact_unverifiable`` (a
      one-release degrade window — the field only started being published
      once this fix landed).
    - Same artifact (or no explicit request) -> silent; the ordinary
      idempotent short-circuit proceeds unchanged.
    """
    requested = requested_launch_artifact_if_explicit(config_dir)
    if requested is None:
        return
    requested_path, requested_kind = requested
    lease_artifact = endpoint.get("artifact")
    if lease_artifact is None:
        _log.warning(
            "storage_service_artifact_unverifiable",
            requested_artifact=str(requested_path),
            requested_kind=requested_kind,
            msg="the live lease predates artifact-identity tracking "
            "(nexus-4e96a); cannot verify it matches the explicitly "
            "requested artifact — allowing the short-circuit.",
        )
        return
    if lease_artifact != str(requested_path):
        raise StorageServiceStartError(
            "An explicit storage-service launch artifact was requested "
            f"({requested_path}, kind={requested_kind}) but a live lease is "
            f"already serving a DIFFERENT artifact ({lease_artifact}). "
            "Refusing to silently attach to a mismatched process. Remedy: "
            "nx daemon service stop, then nx daemon service start."
        )


# ── Port helpers ───────────────────────────────────────────────────────────────


def _allocate_free_port(host: str = _SERVICE_HOST) -> int:
    """Bind a free loopback port, then close it.

    No SO_REUSEADDR on the probe socket: with REUSEADDR another listener
    could steal the same port between close and the JVM's bind. The probe
    is closed immediately so the kernel TIME_WAIT window guards against
    double-allocation; the TOCTOU window between close and JVM bind is
    negligible on loopback (mirrors t3_daemon._allocate_free_port).
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((host, 0))
    port: int = sock.getsockname()[1]
    sock.close()
    return port


#: RDR-218 appliance-only fixed port (nexus-ijue9.29). The WSL2 appliance's unit
#: sets it through /etc/nexus/appliance.env so Windows reaches the engine at one
#: known port through the WSL relay. Unset (local Linux and macOS), the supervisor
#: allocates an ephemeral port exactly as before. Record: T2
#: nexus/rdr-218-appliance-endpoint-handoff-decision section 2.
FIXED_PORT_ENV: str = "NX_SERVICE_FIXED_PORT"

#: The appliance's port (record section 1: IANA-unassigned, below Linux's
#: ephemeral range and the Kubernetes NodePort range, clear of Windows' excluded
#: ranges). The supervisor never applies it by itself; ijue9.5's env-file test
#: asserts equality with it instead of retyping the literal.
APPLIANCE_DEFAULT_PORT: int = 29517

#: nexus-ijue9.29 review round: the appliance's token-admin calls run on the
#: heartbeat thread, so each is bounded well under the 15 s lease TTL, and a
#: failed projection is retried from heartbeats at most once per backoff.
_APPLIANCE_ADMIN_TIMEOUT_S: float = 5.0
_APPLIANCE_RETRY_BACKOFF_S: float = 60.0

_FIXED_PORT_REMEDY: str = (
    f"if the holder is a leftover nexus-service of this appliance, stop it "
    f"(`nx daemon service stop`); otherwise change {FIXED_PORT_ENV} in "
    f"/etc/nexus/appliance.env and restart the unit"
)


def _parse_fixed_port(raw: str | None) -> int | None:
    """Return the fixed port from *raw*, ``None`` when unset or empty.

    Raises StorageServiceStartError for anything but an integer in 1024..65535.
    """
    if raw is None or not raw.strip():
        return None
    value = raw.strip()
    # ASCII digits only, no sign, no leading zero, no underscores: int() alone
    # accepts "+29517", "29_517" and non-ASCII digits.
    canonical = value.isascii() and value.isdigit() and not value.startswith("0")
    port = int(value) if canonical else None
    if port is None or not 1024 <= port <= 65535:
        raise StorageServiceStartError(
            f"{FIXED_PORT_ENV}={raw!r} is not a port: it must be an integer in "
            f"1024..65535. Remedy: {_FIXED_PORT_REMEDY}."
        )
    return port


def _port_holder(port: int) -> str | None:
    """Best effort: the process listening on *port* per ``ss -ltnp``, else None.

    ``ss`` is resolved to an absolute path first (a bare name makes CPython fork
    instead of posix_spawn); absent (macOS), there is simply no holder to name.
    """
    ss = which_off_cwd("ss")
    if ss is None:
        return None
    from nexus.bounded_subprocess import run_bounded  # noqa: PLC0415 — collision path only

    try:
        out = run_bounded([ss, "-ltnp", f"sport = :{port}"], timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    users = re.search(r'users:\(\((.*?)\)\)', out)
    return users.group(1) if users else None


def _claim_fixed_port(port: int, host: str = _SERVICE_HOST) -> int:
    """Probe-bind *port* on *host* and release it, or fail loudly.

    An early DIAGNOSTIC, not a reservation: the engine binds only after its
    Liquibase walk (minutes on a first boot), and a port lost in between makes
    the engine's own bind fail, which readiness reports loudly. The probe exists
    so the common collision is named, with its holder and remedy, before spawn.

    SO_REUSEADDR, unlike :func:`_allocate_free_port`: the engine's JDK HttpServer
    binds with it, so TIME_WAIT sockets left on this fixed port by the previous
    engine's closed connections must not read as a collision (they would, for
    ~60 s after every engine death, with no holder to name). A live LISTEN socket
    on the same address still conflicts on Linux and BSD. There is NO fallback to
    an ephemeral port: a moved port is unreachable from Windows (RDR-218 Gap 1).
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise StorageServiceStartError(
                f"cannot bind {FIXED_PORT_ENV} port {port} on {host}: {exc}. "
                f"Remedy: {_FIXED_PORT_REMEDY}."
            ) from exc
        holder = _port_holder(port)
        held_by = f" (held by {holder})" if holder else ""
        raise StorageServiceStartError(
            f"{FIXED_PORT_ENV} port {port} on {host} is already in use{held_by}; "
            f"refusing to start on another port. Remedy: {_FIXED_PORT_REMEDY}."
        ) from exc
    finally:
        sock.close()
    return port


def _port_accepting(host: str, port: int, timeout: float = 0.5) -> bool:
    """Return True when *host:port* accepts a TCP connection."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# ── Pid helpers ────────────────────────────────────────────────────────────────
#
# ``_pid_is_alive`` used to be defined here, diverged from the
# process-table primitive's own liveness probe (nexus-oyo2g review finding
# 3 — AGENTS.md's "no per-tier lifecycle copy" rule). Now a re-export of
# ``service_registry.pid_alive`` under this module's historical name, so
# every existing call site and every test that patches
# ``nexus.daemon.storage_service_daemon._pid_is_alive`` keeps working
# unchanged.
_pid_is_alive = pid_alive

#: "Alive AND actually executing" — the same re-export discipline, for the
#: places that must not count a ZOMBIE (killed, awaiting reap) as something
#: still worth waiting on (nexus-o8dil.21). Kept SEPARATE from
#: ``_pid_is_alive`` rather than replacing it: that name is the "may I
#: signal this pid?" probe and is what tests patch to choose a branch.
_pid_is_running = pid_running


# ── Log tailer (nexus-8vp0i / GH #1486) ─────────────────────────────────────


class _LogTailer:
    """Returns newly-appended, complete log lines since a starting offset.

    The engine log is opened O_APPEND (nexus-ovbr7) and never truncated, so
    a respawned process's fresh output lands in the SAME file right after
    the previous incarnation's tail. The starting offset must therefore be
    captured at spawn time (``_spawn_service``'s ``self._log_offset_at_spawn``)
    — reading from offset 0, or from "current size at first read", would
    replay the previous process's final lines as if they were this boot's
    progress.

    A missing file (not yet created) reads as no new lines, not an error.
    """

    def __init__(self, path: Path, start_offset: int) -> None:
        self._path = path
        self._offset = start_offset
        self._partial = b""

    def __call__(self) -> list[str]:
        try:
            with open(self._path, "rb") as fh:
                fh.seek(self._offset)
                chunk = fh.read()
        except OSError:
            return []
        if not chunk:
            return []
        self._offset += len(chunk)
        data = self._partial + chunk
        lines = data.split(b"\n")
        # The last element is either an empty bytestring (chunk ended
        # exactly on a newline) or a not-yet-terminated partial line —
        # buffer it for the next call either way.
        self._partial = lines.pop()
        # The engine writes CRLF line ends on Windows; the readiness state
        # machine matches whole lines, so the terminator's CR is not content
        # (RDR-224, nexus-f9bgu.44). A CR inside a line is left alone.
        return [
            line.removesuffix(b"\r").decode("utf-8", errors="replace") for line in lines
        ]


# ── Engine exit reason (nexus-qk6p6) ────────────────────────────────────────

#: Engine child-log stems by launch kind, production artifact first. The
#: supervisor writes one of them (``StorageServiceSupervisor._svc_log_name``).
ENGINE_LOG_STEMS: tuple[str, ...] = ("storage_service_native", "storage_service_jar")


def engine_log_stem(launch_kind: str | None) -> str:
    """The engine child-log stem for *launch_kind* (``"jar"`` or ``"native"``).

    Anything else, including ``None`` (a lease published before the
    ``launch_kind`` key existed), is the production artifact's stem.
    """
    return ENGINE_LOG_STEMS[1] if launch_kind == "jar" else ENGINE_LOG_STEMS[0]

#: A logback line (``%d{ISO8601, UTC} %-5level [%thread] ...``), and one at ERROR.
_ENGINE_LOGBACK_LINE = re.compile(r"^\d{4}-\d\d-\d\d[ T]\S+\s+[A-Z]+\s")
_ENGINE_ERROR_LINE = re.compile(r"^\d{4}-\d\d-\d\d[ T]\S+\s+ERROR\s")
#: Stack frames: never the reason. ``Caused by:`` is kept, it names the root cause.
_ENGINE_FRAME_LINE = re.compile(r"^(at |\.\.\. \d+ (more|common frames omitted))")
_REASON_TAIL_BYTES: int = 256 * 1024
_REASON_MAX_CHARS: int = 600


def _log_lines_since(log_path: Path, start_offset: int) -> list[str]:
    """Non-blank, stripped lines *log_path* gained at or after *start_offset*
    (at most its last ``_REASON_TAIL_BYTES``); ``[]`` when it cannot be read.

    The child logs are O_APPEND and never truncated, so the size before a spawn
    separates this boot's output from an earlier one's. They are size-rotated
    at open, so a file now smaller than the offset is a fresh one and is read
    from its start.
    """
    try:
        size = log_path.stat().st_size
        if size < start_offset:
            start_offset = 0
        with open(log_path, "rb") as fh:
            fh.seek(max(start_offset, size - _REASON_TAIL_BYTES))
            data = fh.read()
    except OSError:
        return []
    lines = [ln.strip() for ln in data.decode("utf-8", errors="replace").splitlines()]
    return [ln for ln in lines if ln]


def _reason_text(line: str) -> str:
    """The first physical line of a reason: an engine with the RDR-167 sink writes a multi-line message (PostgreSQL's
    ``Where:``, Liquibase's ``Reason:``) as one line with a literal ``\\x0a``; the reason is its first non-blank part."""
    from nexus.redact import redact_credentials  # noqa: PLC0415 — deferred import — failure path only

    first = next((s for s in re.split(r"\\x0[ad]", line, flags=re.I) if s.strip()), "")
    return redact_credentials(first.strip())[:_REASON_MAX_CHARS]


def last_engine_error_line(log_path: Path, start_offset: int) -> str | None:
    """The engine's own reason for exiting, from what it wrote at or after
    *start_offset*: its last ERROR-level line, joined with its last line of
    output when that is a later line outside the logback format (a root
    ``Caused by:``, a JVM or native fatal banner), which an earlier ERROR
    would otherwise hide. With no ERROR line, the last line outside the
    logback format that is not a stack frame (a crash before logback is up);
    a logback line at another level is not a reason (an engine killed by a
    signal ends on INFO, nexus-pmq9y). ``None`` when the engine wrote nothing
    readable. Credential values are redacted (the line is printed to
    terminals and CI logs).
    """
    lines = _log_lines_since(log_path, start_offset)
    last_error: int | None = next(
        (i for i in range(len(lines) - 1, -1, -1) if _ENGINE_ERROR_LINE.match(lines[i])),
        None,
    )
    last_output: int | None = next(
        (i for i in range(len(lines) - 1, -1, -1) if not _ENGINE_FRAME_LINE.match(lines[i])),
        None,
    )
    if last_error is None:
        last_plain: int | None = next(
            (
                i for i in range(len(lines) - 1, -1, -1)
                if not _ENGINE_FRAME_LINE.match(lines[i]) and not _ENGINE_LOGBACK_LINE.match(lines[i])
            ),
            None,
        )
        return None if last_plain is None else _reason_text(lines[last_plain])
    reason = _reason_text(lines[last_error])
    if (
        last_output is not None
        and last_output > last_error
        and not _ENGINE_LOGBACK_LINE.match(lines[last_output])
    ):
        tail = lines[last_output]
        # The ERROR line's own trace usually ends in a ``Caused by:`` that
        # repeats its message: that adds nothing, a different message does.
        tail_message = tail.removeprefix("Caused by: ").split(": ", 1)[-1]
        if tail_message not in lines[last_error]:
            reason = f"{reason} | last output: {_reason_text(tail)}"
    return reason


#: A line outside the logback format that is the engine dying: a bare JVM exception (the engine
#: failed before logback was up), a ``Caused by:`` root cause, or a JVM or native fatal banner.
#: Plain progress text such as ``Shutting down...`` is not.
_ENGINE_FATAL_LINE = re.compile(
    r"^(Exception in thread |Caused by: |# A fatal error|Fatal error|FATAL\b|[\w.$]+(Error|Exception)\b)"
)


def engine_boot_failure_reason(log_path: Path, start_offset: int = 0) -> str | None:
    """Why the engine is down, when its log says so as its FINAL output; else ``None``.

    :func:`last_engine_error_line` answers "what is the last error in this log", which is
    right for a caller that just watched the engine exit. A caller that finds the engine
    down some time later (``nx doctor``) needs the other question: is the log's end an
    exit reason, or an old ERROR followed by a clean stop? The trailing lines outside the
    logback format (a stack trace, a bare JVM exception) belong to the logback line before
    them. That line at ERROR makes the log end in an error, and the reason is the engine's
    last error line. At INFO or WARN, or with no logback line at all, the reason is the
    last fatal-looking line of the trailing block, if any (:data:`_ENGINE_FATAL_LINE`); a
    block of plain text (``Shutting down...``) is no reason. Credentials are redacted.
    """
    lines = _log_lines_since(log_path, start_offset)
    anchor: int | None = next(
        (i for i in range(len(lines) - 1, -1, -1) if _ENGINE_LOGBACK_LINE.match(lines[i])), None
    )
    if anchor is not None and _ENGINE_ERROR_LINE.match(lines[anchor]):
        return last_engine_error_line(log_path, start_offset)
    block = lines[0 if anchor is None else anchor + 1 :]
    fatal = next((ln for ln in reversed(block) if _ENGINE_FATAL_LINE.match(ln)), None)
    return None if fatal is None else _reason_text(fatal)


#: ``Caused by: <exception class>: <message>``; the class is not part of the cause.
_ENGINE_CAUSED_BY = re.compile(r"^Caused by: [\w.$]+: (?P<message>.*)$")


def last_engine_root_cause(log_path: Path, start_offset: int) -> str | None:
    """The root cause under the engine's last schema-migration ERROR line: the
    message of the last ``Caused by:`` in that line's trace, read from what the
    log gained at or after *start_offset*. ``None`` when there is no such line or
    its trace has no cause. Anchored on ``event=schema_migration_failed`` so a
    later, unrelated ERROR's cause is never reported as the migration's.

    A schema migration that fails logs ``event=schema_migration_failed
    error="Liquibase migration failed"`` and then the exception chain, whose last
    link carries the database's own message (a changeset's ``RAISE``, with the
    action to take). :func:`last_engine_error_line` stops at the ERROR line and
    the continuation line after the cause. The exception class and PostgreSQL's
    ``ERROR: `` prefix are dropped; only the trace that follows the ERROR line
    counts (it ends at the next logback line). Credential values are redacted.
    """
    lines = _log_lines_since(log_path, start_offset)
    last_error = next(
        (i for i in range(len(lines) - 1, -1, -1) if readiness.is_migration_failed_line(lines[i])),
        None,
    )
    if last_error is None:
        return None
    cause: str | None = None
    for line in lines[last_error + 1 :]:
        if _ENGINE_LOGBACK_LINE.match(line):
            break
        if (m := _ENGINE_CAUSED_BY.match(line)) is not None:
            cause = m.group("message")
    return None if cause is None else _reason_text(cause).removeprefix("ERROR: ")


def last_supervisor_error_line(crash_log: Path, start_offset: int) -> str | None:
    """The supervisor's own start failure: the last ``Error: ...`` line the
    ``--foreground`` command wrote to its crash-channel log at or after
    *start_offset* (the launcher points the supervisor's stderr there), without
    the prefix. It covers every start failure the supervisor reports, an engine
    that was never launched included. ``None`` when there is none.
    """
    for line in reversed(_log_lines_since(crash_log, start_offset)):
        if line.startswith("Error: "):
            return _reason_text(line.removeprefix("Error: "))
    return None


def engine_log_marks(config_dir: Path) -> dict[Path, int]:
    """Each engine log's size now (0 when absent): the offsets a caller that
    spawns the supervisor from outside passes to :func:`engine_exit_reason`."""
    marks: dict[Path, int] = {}
    for stem in ENGINE_LOG_STEMS:
        path = config_dir / "logs" / f"{stem}.log"
        try:
            marks[path] = path.stat().st_size
        except OSError:
            marks[path] = 0
    return marks


def engine_exit_reason(marks: dict[Path, int]) -> tuple[Path, str] | None:
    """``(log path, reason line)`` from the first engine log that changed since
    *marks* was taken and holds a reason, else ``None``."""
    for path, mark in marks.items():
        try:
            if path.stat().st_size == mark:
                continue
        except OSError:
            continue
        reason = last_engine_error_line(path, mark)
        if reason is not None:
            return path, reason
    return None


def engine_root_cause(marks: dict[Path, int]) -> tuple[Path, str] | None:
    """``(log path, root cause)`` from the first engine log that changed since
    *marks* was taken and has one (:func:`last_engine_root_cause`), else ``None``."""
    for path, mark in marks.items():
        try:
            if path.stat().st_size == mark:
                continue
        except OSError:
            continue
        cause = last_engine_root_cause(path, mark)
        if cause is not None:
            return path, cause
    return None


def _default_engine_liveness_scan(
    config_dir: Path, binary_path: Path
) -> list[tuple[int, str]]:
    """Real engine-liveness scan (nexus-8vp0i review round 2, substantive-
    critic Critical 1): ``[(pid, command)]`` for engine processes belonging
    to *config_dir* that are ACTUALLY ALIVE right now — the precondition
    ``_release_stale_changelog_lock`` requires before it ever terminates a
    backend or clears the lock row.

    Delegates to ``nexus.upgrade_finish.service_stack_pids(config_dir)``
    (deferred import — both this function and ``upgrade_finish.py``'s own
    deferred import of ``storage_service_daemon`` for the migration-aware
    restart check are function-scoped, so there is no import-TIME cycle;
    neither module imports the other at module level), which already
    matches the ENGINE by ``argv[0] == the binary path under config_dir``
    and the SUPERVISOR by an exact ``--config-dir`` token — filtered here
    to rows whose command actually contains ``str(binary_path)``, which
    keeps only the engine rows (the supervisor's own argv, ``nx daemon
    service start --foreground --config-dir <dir>``, never contains the
    engine binary path, so it is excluded by construction, not by a
    separate check).
    """
    from nexus.upgrade_finish import service_stack_pids  # noqa: PLC0415 — deferred import, avoids a module-level cross-import cycle

    binary_str = str(binary_path)
    unreadable: list[int] = []
    rows = service_stack_pids(config_dir, unreadable_out=unreadable)
    if unreadable:
        # nexus-qwn3p: a bare `daemon service start` whose environment cannot
        # be read is a supervisor, not an engine, so it cannot be a live engine
        # here and does not change the answer. It is still a candidate the scan
        # could not place, and the lock cleanup that consults this should say so.
        _log.warning(
            "engine_liveness_scan_unverified",
            pids=list(unreadable),
            config_dir=str(config_dir),
        )
    return [(pid, command) for pid, command in rows if binary_str in command]


def _admin_dbname(creds: dict[str, str]) -> str:
    """Extract the database name from ``NX_DB_ADMIN_URL`` (a JDBC URL:
    ``jdbc:postgresql://host:port/dbname``), defaulting to ``nexus``. Mirrors
    ``health._check_migration_state``'s identical parse — kept duplicated
    rather than imported (a 3-line parse, and importing ``health`` here for
    just this would be a heavier coupling than the duplication it avoids)."""
    db_url = creds.get("NX_DB_ADMIN_URL", "")
    if "/" in db_url:
        return db_url.rstrip("/").rsplit("/", 1)[-1] or "nexus"
    return "nexus"


def _readiness_health_answer(probe: "HealthProbe") -> readiness.HealthAnswer:
    """Map the supervisor's tri-state HealthProbe onto readiness.HealthAnswer
    (kept as two separate enums deliberately — readiness.py must not import
    this module, the pure primitive does not depend on its OS-facing caller)."""
    if probe is HealthProbe.OK:
        return readiness.HealthAnswer.OK
    if probe is HealthProbe.UNREADY:
        return readiness.HealthAnswer.UNREADY
    return readiness.HealthAnswer.UNKNOWN


# ── Version helper ─────────────────────────────────────────────────────────────


def _daemon_version() -> str:
    """Return the conexus package version for the lease."""
    try:
        from importlib.metadata import version  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

        return version("conexus")
    except Exception:  # noqa: BLE001 — best-effort version probe; falls back to 0.0.0
        return "0.0.0"


# ── StorageServiceSupervisor ───────────────────────────────────────────────────


def _install_stop_handlers(
    stop_requested: threading.Event, *, signal_module: Any = signal,
) -> None:
    """Make SIGTERM, SIGINT and (on Windows) SIGBREAK set *stop_requested*.

    ``CTRL_BREAK`` is the Windows stop signal (RDR-224, nexus-f9bgu.17): the
    ``nx`` CLI sends it to the supervisor's console process group and CPython
    raises it as ``SIGBREAK``. The same handler serves all three, so the stop
    that follows (``StorageServiceSupervisor.stop``: mark shutting down,
    relinquish, stop the engine) cannot diverge by platform.

    A CPython ``SIGBREAK`` handler only runs when the main thread executes
    bytecode, never inside one long wait (T2 ``nexus_rdr/224-research-22``),
    so the main thread must wait in ticks no longer than
    ``DEFAULT_HEARTBEAT_INTERVAL``. See :func:`_acquire_spawn_lock`,
    ``pg_provision._PG_CTL_WAIT_TICK_S`` and the supervise loop's sleep.
    """

    def _on_signal(_signum: int, _frame: Any) -> None:
        stop_requested.set()

    signal_module.signal(signal_module.SIGTERM, _on_signal)
    signal_module.signal(signal_module.SIGINT, _on_signal)
    sigbreak = getattr(signal_module, "SIGBREAK", None)
    if sigbreak is not None:
        signal_module.signal(sigbreak, _on_signal)


#: Pause between non-blocking spawn-lock attempts on Windows. Well inside the
#: 1.0 s tick, so a ``SIGBREAK`` handler runs within one pause.
_SPAWN_LOCK_POLL_S: float = 0.2


def _acquire_spawn_lock(
    lock_fd: int,
    stop_requested: threading.Event | None,
    *,
    windows: bool,
    lock: Callable[..., None] = _locking.lock_fd,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Take the spawn lock, observing a stop request while waiting.

    POSIX is the single blocking call it always was. On Windows the blocking
    form is a loop of ``msvcrt.locking(LK_LOCK)``, each of which blocks about
    ten seconds inside the C runtime, and no ``SIGBREAK`` handler runs while
    it does (nexus-f9bgu.17). So Windows polls with the non-blocking form and a
    short pause, and a stop request ends the wait with
    :class:`readiness.ReadinessStopRequestedError`, which the supervise loop
    already treats as a clean stop.
    """
    if not windows:
        lock(lock_fd, blocking=True)  # lifecycle-gate-allow: spawn serialisation, not a lifecycle election
        return
    while True:
        try:
            lock(lock_fd, blocking=False)  # lifecycle-gate-allow: spawn serialisation, not a lifecycle election
            return
        except BlockingIOError:
            if stop_requested is not None and stop_requested.is_set():
                raise readiness.ReadinessStopRequestedError(
                    "stop requested while waiting for the spawn lock"
                ) from None
            sleep(_SPAWN_LOCK_POLL_S)


def _parse_migration_probe(out: str) -> tuple[str | None, int | None, int | None]:
    """``<db size>|<source size>|<statement head>`` from the migration probe."""
    line = out.strip().splitlines()[0] if out.strip() else ""
    db, _, rest = line.partition("|")
    source, _, statement = rest.partition("|")

    def _int(text: str) -> int | None:
        return int(text) if text.strip().isdecimal() else None

    return (statement.strip() or None), _int(db), _int(source)


class StorageServiceSupervisor:
    """RDR-149 P5.1: the long-lived storage-service supervisor.

    Mirrors :class:`nexus.daemon.t3_daemon.T3Supervisor` for the Java
    storage service + local Postgres backend.

    Lifecycle invariants (RDR-151 + AGENTS.md):
    - Lease published ONLY after ``/health`` returns 200 (DB confirmed up).
    - Heartbeat = (service pid alive) AND (/health 200) AND (PG TCP reachable),
      then ``supervisor.heartbeat_tick()``.
    - PG-only death (service still alive): ``_ensure_pg_running()`` called
      directly from the run loop without a full service respawn.
    - ``mark_shutting_down()`` BEFORE ``os.killpg`` (RDR-151 P1.3).
    - Service death or stuck-process threshold: the supervisor EXITS non-zero
      (RDR-175) and the OS watchdog (RDR-174 launchd/systemd units) restarts the
      whole process. No in-process respawn mechanism.
    - NX_SERVICE_TOKEN included in the lease endpoint so clients can
      re-read the token after an OS restart.
    - LOUD failure: cannot bring up the service -> ``StorageServiceStartError``.

    Postgres ownership: the supervisor starts PG on demand and restarts it
    independently when it dies, but does NOT stop PG on stop() — PG is an
    independently managed process that may serve other clients.

    All lifecycle state (generation, fencing, TTL) lives in the shared
    ``ServiceRegistry`` / ``ServiceSupervisor`` primitive; this class only
    orchestrates process management.
    """

    # Class-level defaults for the Windows stop channel (nexus-f9bgu.17), so a
    # supervisor built without ``__init__`` (the lifecycle conformance harness
    # does this) still has them. ``__init__`` sets the instance values.
    _platform: str = sys.platform
    _win_job: Any = _win_job
    _engine_job: int | None = None
    _stop_requested: threading.Event | None = None
    #: Same reason (nexus-f9bgu.51); ``__init__`` gives each instance its own lock.
    _engine_stop_lock: threading.Lock = threading.Lock()

    def __init__(
        self,
        *,
        config_dir: Path,
        pg_port: int,
        service_port: int,
        creds: dict[str, str],
        binary_path: Path,
        launch_kind: str = "native",
        lease_clock: Callable[[], float] = time.time,
        supervised: bool = False,
        engine_liveness_scan: Callable[[Path, Path], list[tuple[int, str]]]
        | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        platform: str | None = None,
        win_job_api: Any = None,
    ) -> None:
        # RDR-161: the cosign-verified native binary is the production launch
        # artifact. ``launch_kind="jar"`` is the explicit dev/test opt-in
        # (NEXUS_SERVICE_JAR), launched via the JVM — never an auto-fallback.
        if binary_path is None:
            raise StorageServiceStartError(
                "StorageServiceSupervisor needs a launch artifact; none was "
                "provided. Acquire the native binary via "
                "'nx daemon service install-binary <tag>', or set "
                "NEXUS_SERVICE_JAR for a local dev/test JVM launch."
            )
        if launch_kind not in ("native", "jar"):
            raise StorageServiceStartError(
                f"launch_kind must be 'native' or 'jar', got {launch_kind!r}."
            )
        self._config_dir = config_dir
        self._binary_path = binary_path
        self._launch_kind = launch_kind
        self._svc_log_name = engine_log_stem(launch_kind)
        self._pg_port = pg_port
        self._service_port = service_port
        self._creds = creds
        self._lease_clock = lease_clock
        self._monotonic = monotonic  # nexus-59bah: tick timing, injectable for tests
        self._supervised = supervised
        # nexus-8vp0i review round 2 (substantive-critic Critical 1): the
        # liveness gate _release_stale_changelog_lock consults before ever
        # terminating/releasing anything — injectable so tests cover both
        # the "live engine found, skip" and "none found, proceed" branches
        # deterministically. Defaults to the real process-table scan.
        self._engine_liveness_scan = (
            engine_liveness_scan or _default_engine_liveness_scan
        )
        self._scope = service_identity()
        # RDR-224 (nexus-f9bgu.17): the Windows stop channel. *platform* and
        # *win_job_api* are injection seams so the Windows branches run under
        # test on every host; production leaves both None.
        self._platform = platform if platform is not None else sys.platform
        self._win_job = win_job_api if win_job_api is not None else _win_job
        #: The Job Object holding the engine (Windows only). It holds the
        #: engine and nothing else: PostgreSQL is never assigned to it.
        self._engine_job: int | None = None
        #: Serialises the two engine stops: ``_stop_service`` on the main thread and
        #: ``stop_engine_for_session_end`` on the console-control thread (nexus-f9bgu.51).
        #: Whichever runs second finds the engine already gone and signals nothing.
        self._engine_stop_lock = threading.Lock()
        #: Set by ``start`` so the Windows PostgreSQL start can see a stop.
        self._stop_requested: threading.Event | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        # nexus-8vp0i: the byte offset into the engine log at the moment THIS
        # process was spawned, and the log path itself — captured in
        # _spawn_service, consumed by _wait_for_service_ready's log tailer so
        # a respawn never reads the previous incarnation's lines as progress.
        self._log_path: Path = config_dir / "logs" / f"{self._svc_log_name}.log"
        self._log_offset_at_spawn: int = 0
        self._registry: ServiceRegistry | None = None
        self._supervisor: ServiceSupervisor | None = None
        # Consecutive unhealthy heartbeats counter: process alive but /health
        # non-200. When this reaches _MAX_UNHEALTHY_HEARTBEATS the run loop
        # treats the stuck process like a process death and exits non-zero so
        # the OS watchdog (RDR-175) restarts the whole supervisor.
        self._consecutive_unhealthy_heartbeats: int = 0
        # Persistent root bearer token (gmiaf.32.5). Read from pg_credentials
        # (or the env override); NOT derived from DB passwords. Stable across
        # restarts because it is persisted, not because it is a function of the
        # credentials. Clients re-read it from the lease endpoint after restart.
        self._service_token: str = self._resolve_service_token()
        # nexus-ijue9.29: validated here so a bad appliance setting fails before
        # anything starts; None on every non-appliance install.
        self._fixed_port: int | None = _parse_fixed_port(os.environ.get(FIXED_PORT_ENV))

    def _resolve_service_token(self) -> str:
        """Return the persistent NX_SERVICE_TOKEN (the bound root token).

        Resolution order:
        1. ``NX_SERVICE_TOKEN`` env var (operator / test override).
        2. ``NX_SERVICE_TOKEN`` persisted in ``pg_credentials`` by
           ``nx init --service`` (a random secret minted at provisioning time).

        Retires the gmiaf.30 ``_derive_stable_token`` coupling: the token is a
        random secret, NOT ``sha256(admin_pass:svc_pass)``, so rotating the DB
        passwords does not change the bearer token and reading pg_credentials no
        longer reveals a derivable token. Fail loud if absent — a missing token
        means the cluster was not provisioned through ``nx init --service``
        (no silent fallback for an auth-correctness input).
        """
        env_tok = os.environ.get("NX_SERVICE_TOKEN", "").strip()
        if env_tok:
            _log.info("storage_service_token_path", path="env")
            return env_tok
        creds_tok = self._creds.get("NX_SERVICE_TOKEN", "").strip()
        if creds_tok:
            _log.info("storage_service_token_path", path="pg_credentials")
            return creds_tok
        raise StorageServiceStartError(
            "NX_SERVICE_TOKEN is absent from both the environment and "
            "pg_credentials. Run 'nx init' to provision the cluster "
            "and persist the root token."
        )

    # -- Public properties --------------------------------------------------

    @property
    def service_pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def fenced(self) -> bool:
        return self._supervisor is not None and self._supervisor.fenced

    @property
    def owns_process(self) -> bool:
        """False when start() short-circuited on an existing lease (another
        supervisor owns the service) rather than spawning + owning ``self._proc``
        itself. nexus-nj4ch follow-up (GH #1369): a supervisor that doesn't own
        a process has nothing for heartbeat_once() to check, so the run loop
        must not enter the die-non-zero heartbeat loop in that case — doing so
        made heartbeat_once() immediately return (False, False) (its "process
        is None" branch, meant for an owned-but-dead process) and exit(3) a
        perfectly healthy service, causing a launchd respawn loop + port churn.
        """
        return self._proc is not None

    # -- Internal helpers ---------------------------------------------------

    def _spawned_engine_version(self) -> tuple[int, int, int] | None:
        """The tag of the engine binary this supervisor is about to spawn, from its install receipt.

        RDR-210 Technical Design 4: ``install_binary`` writes the tag beside the well-known binary
        (``read_installed_provenance``). That sidecar describes THAT binary only, so it answers for
        a native launch of the well-known path and for nothing else: a ``NEXUS_SERVICE_BIN``
        override, a ``NEXUS_SERVICE_JAR`` launch, no sidecar, a corrupt one, or a tag that is not
        ``engine-service-v<X.Y.Z>`` all read ``None`` ("unknown"), which callers treat as an
        engine that may predate the dual router.

        The receipt is trusted only while the bytes it describes are still the bytes on disk
        (``verify_installed_binary``, nexus-8eaeg): a sidecar over a swapped, corrupt or missing
        binary names an engine that will not be the one that starts, so it reads ``None`` too.
        """
        if self._launch_kind != "native":
            return None
        from nexus.daemon.binary_install import (  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it
            TAG_NAMESPACE_PREFIX,
            verify_installed_binary,
        )
        from nexus.daemon.binary_lifecycle import (  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it
            read_installed_provenance,
            well_known_binary_path,
        )
        from nexus.engine_version import parse_engine_version  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

        try:
            if Path(self._binary_path).resolve() != well_known_binary_path(self._config_dir).resolve():
                return None
        except OSError:
            return None
        provenance = read_installed_provenance(self._config_dir)
        if not verify_installed_binary(self._config_dir, provenance=provenance).ok:
            return None
        tag = provenance.get("tag") if provenance else None
        if not isinstance(tag, str) or not tag.startswith(TAG_NAMESPACE_PREFIX):
            return None
        return parse_engine_version(tag[len(TAG_NAMESPACE_PREFIX):])

    def _spawn_service(self) -> tuple[subprocess.Popen[bytes], int]:
        """Spawn the native service process with env vars, returning (proc, port).

        RDR-161: the RDR-157 native binary (``self._binary_path``) is the sole
        launch artifact. Configuration reaches the service ENTIRELY via the
        environment below.
        """
        port = (
            _claim_fixed_port(self._fixed_port)
            if self._fixed_port is not None
            else _allocate_free_port()
        )
        env = dict(os.environ)
        # Credentials from pg_credentials
        # INVARIANT (nexus-hzhgl round 3 review Significant-1): self._creds
        # must reflect the LATEST pg_credentials on disk, not a
        # construction-time snapshot. _ensure_pg_running() — called
        # immediately before this method in _start_locked's Step 1 -> Step 2
        # — can rewrite the credentials file via _backfill_provision_grants()'s
        # provision() call, and reloads self._creds right after for exactly
        # this reason (see the reload block at the end of _ensure_pg_running).
        # A future change that adds a caller of _spawn_service() NOT preceded
        # by a fresh _ensure_pg_running() call, or that caches/copies
        # self._creds anywhere between the two, would silently spawn the JVM
        # on stale credentials — don't do that.
        for k in (
            "NX_DB_URL",
            "NX_DB_USER",
            "NX_DB_PASS",
            "NX_DB_ADMIN_URL",
            "NX_DB_ADMIN_USER",
            "NX_DB_ADMIN_PASS",
        ):
            if k in self._creds:
                env[k] = self._creds[k]
        # RDR-225 P1.4 (nexus-3wh8d.9): tell the engine where the bundled cluster's data directory is, so its
        # pre-walk disk preflight can read free space there. The engine cannot assume it shares a filesystem
        # with Postgres (managed and BYO databases are remote), so it checks only a directory it is told about;
        # a credentials file with no PG_DATA (no bundled cluster) names nothing and the check skips.
        pg_data = self._creds.get("PG_DATA", "").strip()
        if pg_data:
            env["NX_PG_DATA_DIR"] = pg_data
        env["NX_SERVICE_PORT"] = str(port)
        # NX_CHROMA_PATH injection removed (RDR-155 P4a.2, nexus-1k8s1): the
        # Java service no longer reads any NX_CHROMA_* variable — it serves
        # vectors from pgvector. Leaving the injection in place was harmless
        # but misleading to operators inspecting the process env (P4a.2
        # dual-review finding M-2).
        # Use the stable token so clients don't get 401 after a restart.
        env["NX_SERVICE_TOKEN"] = self._service_token
        # nexus-03bcg: arm the Java-side parent-death watchdog so the JVM exits if
        # THIS supervisor dies — the portable (Linux + macOS) orphan-prevention
        # complement to the Linux-only PR_SET_PDEATHSIG preexec below. Only the
        # supervisor-spawned JVM gets this (standalone binary runs do not), so a
        # dead supervisor never leaves an orphaned-but-serving service. NX_SERVICE_BIND
        # (container bind override, default loopback) passes through via env inheritance.
        env["NX_SERVICE_PARENT_DEATH_EXIT"] = "1"
        # RDR-210 Phase 6 Step 2 (nexus-f98bg): this supervisor spawns the LOCAL engine, the only one that
        # runs the cross-model re-embed job runner and answers its control routes. The managed (cloud) engine
        # is not started here and never sees the variable, so it has no runner. Forced, not setdefault: an
        # operator's inherited value must not turn a local engine's runner off by accident or a managed
        # one's on. The engine reads the value 1, ignoring surrounding whitespace.
        env["NX_ENGINE_LOCAL"] = "1"
        # RDR-223 Phase 3 Step 2 (nexus-z0o2p.24): the engine treats an UNSET
        # NX_OWNERLESS_WRITE_MODE as log-only (the first production deploy must not refuse
        # anything until the would-refuse log has been read). A LOCAL install has no such
        # soak: it runs the engine this client was built and gated with, so it enforces. Set
        # explicitly, but never over an operator's own value (a log-only census run sets it).
        # An EMPTY or blank value is "unset", not an operator's choice: the engine parses blank
        # as log-only (OwnerlessWriteMode.parse), so setdefault, which keeps an empty string,
        # would hand a local install a silently log-only engine.
        if not env.get(OWNERLESS_WRITE_MODE_ENV, "").strip():
            env[OWNERLESS_WRITE_MODE_ENV] = "enforce"
        # RDR-236 Phase 4 Step 2c (nexus-6pfgb.66): the chunk-metadata allow-list runs log-only on a local
        # launch (the 0.1.205 / 8.5.10 release posture, as on the managed service), set explicitly so the
        # posture does not hang on the engine's own default. Enforce is opt-in: an operator's own non-blank
        # value passes through. A blank value is "unset", not a choice. The enforce default flips later.
        if not env.get(CHUNK_KEY_CHECK_MODE_ENV, "").strip():
            env[CHUNK_KEY_CHECK_MODE_ENV] = "log-only"
        # nexus-880-upgrade-floor-wait (Sam 2026-12-14, "Fast moves on local"): the RDR-229 stamp moves are
        # registered at production pacing (the chunks move pauses 20 s per 100 rows, about 4.8 h on 86k rows),
        # which is right for the shared cloud engine and far too slow for a one-user local store, where it holds
        # the boot floor and every search behind it for hours. A local launch runs the moves without the pause;
        # the cost is a burst of WAL while they run (about 2 GB on a store that size). Only THIS supervisor
        # starts a local engine, so the managed engine keeps each move's own pacing. An operator's own value wins
        # (a throttled run sets one); a blank value is "unset", as for the two settings above.
        if not env.get(DATA_MOVE_SLEEP_ENV, "").strip():
            env[DATA_MOVE_SLEEP_ENV] = "0"
        # nexus-zzbtl: the chunk moves run on three dml_utils workers on a local store, not one (the stamp of
        # nexus.chunks is about 615 s of a 728 s upgrade on 86k rows, 96% of it HNSW inserts that parallelise: 2.8x with
        # four sessions). Three leaves max_worker_processes (8) room for the index builds' parallel workers. The engine
        # clamps the value to 1-4 and reads it only beside the NX_ENGINE_LOCAL=1 set above, so a managed engine, which
        # this supervisor never starts, keeps one worker. An operator's own value wins; a blank value is "unset".
        if not env.get(DATA_MOVE_THREADS_ENV, "").strip():
            env[DATA_MOVE_THREADS_ENV] = DATA_MOVE_THREADS_DEFAULT

        # nexus-ogccs: pass the provisioner's resolved onnx_models root
        # explicitly so supervisor and engine agree by construction. The
        # engine's own fallback is user.home (the passwd entry), which
        # diverges from the $HOME-derived path the provisioner writes under
        # whenever HOME is overridden (containers, sandbox harnesses, CI) —
        # green "model ready" then an engine crash at boot. Idempotent when
        # the caller already set it: service_onnx_models_root() returns that
        # same value.
        env[ENV_MODEL_DIR] = str(service_onnx_models_root())
        # RDR-224 guest walk: DJL extracts its tokenizer library under
        # ~/.djl.ai by default, a directory nothing of ours removes. Point it
        # under ~/.cache/nexus so `nx uninstall --remove-data` covers it.
        apply_djl_cache_env(env)
        # nexus-8ool4: ONNX Runtime's native libraries extract once into one
        # per-version directory instead of ~16 MB into /tmp per start. The
        # same root the engine would resolve, passed explicitly like the two
        # above so a HOME override cannot split supervisor and engine.
        apply_ort_native_env(env)
        # A Python-only per-model override (NX_SERVICE_BGE_DIR /
        # NX_SERVICE_CROSSENCODER_DIR) pointed off the root re-creates the
        # same green-provision-then-crash shape on a second axis — the
        # engine reads only <root>/<model>/onnx. Warn loudly at spawn so the
        # engine's model-not-found abort has a named cause in the supervisor
        # log (substantive-critic Significant-1 on nexus-ogccs).
        for _env_name, _mismatch in (
            ("NX_SERVICE_BGE_DIR", service_bge_engine_dir_mismatch()),
            ("NX_SERVICE_CROSSENCODER_DIR", service_crossencoder_engine_dir_mismatch()),
        ):
            if _mismatch is not None:
                _provisioner_dir, _engine_reads = _mismatch
                _log.warning(
                    "onnx_per_model_override_diverges",
                    env_var=_env_name,
                    provisioner_dir=str(_provisioner_dir),
                    engine_reads=str(_engine_reads),
                    remedy=(
                        "the engine honours only NX_ONNX_MODEL_DIR (the root); "
                        "unset the per-model override, or move the root so the "
                        "override sits at <root>/<model>/onnx"
                    ),
                )

        # nexus-pebfx.2: the service only reads NX_VOYAGE_API_KEY; without it the
        # service embeds local ONNX (RDR-160: bge-768) and refuses every
        # voyage-* collection. Resolve
        # through the nexus credential chain (VOYAGE_API_KEY env > config.yml
        # credentials) so `nx daemon service start` works without manual env
        # plumbing. An explicit NX_VOYAGE_API_KEY in the caller's env wins.
        #
        # SCOPE DECISION (RDR-188 P3.3, bead nexus-9o6y2.15 — End State 1):
        # this plumb is ENGINE-BOOTSTRAP material, not client consumption.
        # The voyage key may persist in config.yml on local-service installs
        # SOLELY as the delivery wire for the engine's own embed+rerank key
        # at spawn time; zero client code paths consume it (enforced by the
        # tests/test_rdr188_tripwires.py suite). Engine-owned credential
        # files were considered and rejected: the key lives on the same disk
        # either way, and this spawn is already the trust boundary.
        #
        # nexus-r5f3c: the configured local embed model is the INTENT record.
        # `nx init` (local mode) provisions bge-768 and saves
        # ``local.embed_model``; plumbing an ambient VOYAGE_API_KEY anyway
        # flipped the engine voyage-only and 422'd the first store against
        # the bge collections the client builds — a broken first-run for any
        # user with a Voyage key exported. Plumb from the chain only when
        # the configured model IS a voyage model, or when no choice was
        # recorded (pre-init / legacy voyage-local installs keep today's
        # behavior). Explicit NX_VOYAGE_API_KEY still always passes through.
        #
        # RDR-210 Phase 3 Step 1 (nexus-wypwq): the r5f3c rule exists because a key flipped an
        # OLD engine Voyage-only. An engine at or above DUAL_EMBEDDER_FIRST_ENGINE_VERSION boots
        # dual (bge and Voyage) when keyed and has bge files, and reads the profile from
        # NX_EMBED_PROFILE (set below), so the key no longer moves new collections: it passes
        # whenever the credential chain has one, whatever local.embed_model says. The tag is read
        # from the spawned binary's install receipt; below it, or with no readable receipt, the
        # r5f3c rule stands unchanged.
        if not env.get("NX_VOYAGE_API_KEY"):
            from nexus.config import (  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it
                get_credential,
                local_embed_model_choice,
                local_embed_model_is_voyage,
            )
            from nexus.engine_version import (  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it
                DUAL_EMBEDDER_FIRST_ENGINE_VERSION,
            )

            embed_choice = local_embed_model_choice() or ""
            bge_choice = bool(embed_choice) and not local_embed_model_is_voyage()
            spawned_version = self._spawned_engine_version()
            dual_engine = (
                spawned_version is not None
                and spawned_version >= DUAL_EMBEDDER_FIRST_ENGINE_VERSION
            )
            # nexus-35ok4: this condition and corpus.effective_embedding_model_for_writes'
            # local-mode branch both dispatch off local_embed_model_is_voyage() — the
            # single shared predicate — so "plumb the key into the engine" and "mint
            # voyage-* collection names" can never disagree again.
            if bge_choice and not dual_engine:
                _log.info(
                    "storage_service_voyage_key_not_plumbed",
                    configured_embed_model=embed_choice,
                    engine_tag=(
                        "unknown (no verified install receipt for the spawned binary)"
                        if spawned_version is None
                        else ".".join(str(p) for p in spawned_version) + " (below the first dual tag)"
                    ),
                    reason="local.embed_model configures a non-voyage embedder and the engine may "
                    "predate the dual router; set NX_VOYAGE_API_KEY explicitly to override",
                )
            else:
                voyage_key = get_credential("voyage_api_key")
                if voyage_key:
                    env["NX_VOYAGE_API_KEY"] = voyage_key
                    _log.info(
                        "storage_service_voyage_key_resolved", source="credential_chain"
                    )
                elif not bge_choice:
                    # A bge-choice install with no key never asked for Voyage: no warning (it
                    # only reaches here at a dual tag, where the key is optional for it).
                    _log.warning(
                        "storage_service_no_voyage_key",
                        embedding_mode="onnx-local",
                        consequence="voyage-* collections will be refused (HTTP 422)",
                        hint="set VOYAGE_API_KEY or `nx config set voyage_api_key <key>`",
                    )

        # RDR-210 Phase 3 Step 1 (nexus-wypwq, Technical Design 2): always tell the engine the
        # profile, from the one function the client's write model reads, so the names the client
        # mints and the profile the engine seeds agree. The engine reads NX_EMBED_PROFILE
        # (EmbeddingProfile.ENV, Main.java) and an engine that predates it ignores the variable.
        # The caller's environment does not override it: a stray NX_EMBED_PROFILE would let the
        # engine seed a profile the client does not mint for. A config the client cannot read must not
        # fail the spawn (an explicit NX_VOYAGE_API_KEY never touched config.yml before this block):
        # fall back to bge, the profile of an install with no recorded Voyage intent, and say so.
        from nexus.config import local_embed_profile  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

        try:
            env["NX_EMBED_PROFILE"] = local_embed_profile()
        except Exception as exc:  # noqa: BLE001 — a malformed config.yml must not make the supervisor spawn fail
            _log.warning(
                "storage_service_embed_profile_unreadable",
                error=type(exc).__name__,
                fallback="bge",
            )
            env["NX_EMBED_PROFILE"] = "bge"

        # Launch artifact: native binary (argv[0] = binary) or, when explicitly
        # opted in via NEXUS_SERVICE_JAR, the JVM (argv = java -jar <jar>). The
        # -Xmx option below is accepted by both GraalVM native-image and the JVM.
        if self._launch_kind == "jar":
            java_exe = _resolve_java_executable()
            argv = [java_exe]
        else:
            argv = [str(self._binary_path)]
        # nexus-9gaj7: defense-in-depth alongside Main.main's in-process
        # TimeZone.setDefault(UTC) pin (SchemaMigrator.pinJvmTimeZoneToUtc,
        # asserted at boot — a non-UTC zone here now fails the engine's own
        # startup loudly rather than silently, but a launch-line pin still
        # closes the window before that first line of Java runs). -D options
        # are accepted at runtime by both GraalVM native-image and the JVM,
        # the same as -Xmx below.
        argv.append("-Duser.timezone=UTC")
        # RDR-218 Gap 2 (nexus-ijue9.7): the native image bakes
        # java.net.preferIPv4Stack=true (Ipv4StackFeature), because binding
        # 127.0.0.1 on Linux otherwise yields a dual-stack AF_INET6 listener on
        # ::ffff:127.0.0.1 that WSL2's localhost relay will not forward. That
        # baked value is a DEFAULT, not a lock: this flag overrides it for a
        # deployment that turns out to need a dual-stack listener. Not "for
        # Voyage/EgressProxy", which is what this said until the citation was
        # checked: EgressProxy.java:34 records the cloud egress proxy as IPv4.
        # Measured both directions on GraalVM 25.
        # The value is stated EXPLICITLY for both launch kinds rather than
        # relying on the baked default, because the baked default exists only
        # in the native image: a NEXUS_SERVICE_JAR launch is a plain JVM with
        # no Feature, so leaving it implicit gave the two launch kinds
        # DIFFERENT socket families. Stating it means the argv says what the
        # process will do, and the two mechanisms cannot disagree -- both
        # derive from this one env var, and an explicit -D always wins over
        # the baked value (measured both directions).
        _ipv4 = (
            "false" if _ipv4_only_disabled(os.environ.get(IPV4_ONLY_ENV)) else "true"
        )
        argv.append(f"-Djava.net.preferIPv4Stack={_ipv4}")
        # nexus-lz3f2: optional max-heap bound for memory-constrained hosts
        # (e.g. the migration-rehearsal container, where an unbounded native-image
        # heap peak during bge-768 ONNX load + PG + the Python supervisor tripped
        # the cgroup OOM killer — which SIGKILLed the *supervisor*, not the JVM,
        # silently vanishing the lease). GraalVM native-image consumes -Xmx as a
        # runtime option before the app sees argv. Unset by default → no change to
        # production serving; set NX_SERVICE_MAX_HEAP (e.g. "1g") to bound it.
        max_heap = os.environ.get("NX_SERVICE_MAX_HEAP", "").strip()
        if max_heap:
            # Validate before injection: a malformed -Xmx makes the native binary
            # exit immediately, and the supervisor would then blame a /health
            # timeout (pointing at the log, not the env var). Fail loud + actionable.
            if not re.fullmatch(r"\d+[kKmMgG]", max_heap):
                raise StorageServiceStartError(
                    f"NX_SERVICE_MAX_HEAP={max_heap!r} is not a valid JVM heap size "
                    "(expected e.g. '512m', '1g', '2048k')."
                )
            argv.append(f"-Xmx{max_heap}")
        # JVM launch: the runnable artifact follows as `-jar <jar>` (after any
        # -Xmx, which the JVM requires before -jar). Native: argv[0] is already
        # the binary.
        # nexus-o5xyx.2: a crashing JVM writes hs_err_pid<N>.log into ITS cwd
        # unless told otherwise, and the supervisor's cwd is wherever the user
        # ran `nx` from. Point it at the same logs directory the child's
        # stdout/stderr already go to (open_child_log_or_devnull below), so a
        # crash report sits beside the log that names it. JVM-only: a native
        # image has no hs_err and takes no -XX:ErrorFile, so the native launch
        # is left alone. %p is expanded by the JVM to its own pid.
        if self._launch_kind == "jar":
            argv += [
                f"-XX:ErrorFile={self._config_dir / 'logs' / 'hs_err_%p.log'}",
                "-jar",
                str(self._binary_path),
            ]
        artifact = str(self._binary_path)
        # nexus-ovbr7: route both streams to one file so interleaved output keeps
        # its order; O_APPEND means a respawn never truncates the previous
        # process's final (crash) output. The native binary writes to
        # storage_service_native.log.
        from nexus.logging_setup import open_child_log_or_devnull  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

        svc_log = open_child_log_or_devnull(self._svc_log_name, self._config_dir)
        if self._launch_kind == "jar":
            # nexus-o5xyx.2: keep the newest few JVM crash reports, drop the rest,
            # alongside the log rotation above. The JVM writes the new one there.
            _reap_old_hs_err(self._config_dir / "logs")
        # nexus-8vp0i: capture the readiness log-tailer's starting offset NOW
        # — after any open-time rotation (open_child_log_or_devnull), before
        # this process writes a single byte. Without this a respawn's tailer
        # would read the previous incarnation's tail and misread it as this
        # boot's progress (the file is O_APPEND, never truncated — nexus-ovbr7).
        self._log_path = self._config_dir / "logs" / f"{self._svc_log_name}.log"
        try:
            self._log_offset_at_spawn = self._log_path.stat().st_size
        except OSError:
            self._log_offset_at_spawn = 0
        try:
            proc = _popen(
                argv,
                env=env,
                stdout=svc_log,
                stderr=svc_log,
                **self._engine_popen_kwargs(),
            )
        finally:
            # The child holds its own duplicated fd; the parent's handle is
            # no longer needed (and must not leak across respawns).
            if not isinstance(svc_log, int):
                svc_log.close()
        self._attach_engine_job(proc)
        _log.info(
            "storage_service_spawned",
            pid=proc.pid,
            port=port,
            artifact=artifact,
            launch_kind=self._launch_kind,
            verified=self._launch_kind == "native",
            service_log=getattr(svc_log, "name", "DEVNULL"),
        )
        return proc, port

    def _is_windows(self) -> bool:
        return self._platform == "win32"

    def _engine_popen_kwargs(self) -> dict[str, Any]:
        """``Popen`` kwargs that give the engine its own process group.

        POSIX: ``start_new_session`` so one ``killpg`` reaches it, and
        ``PR_SET_PDEATHSIG`` where Linux has it (nexus-03bcg). Windows:
        ``CREATE_NEW_PROCESS_GROUP``, so the supervisor's ``CTRL_BREAK`` reaches
        the engine and not the supervisor's own group. Not ``CREATE_NO_WINDOW``
        and not ``DETACHED_PROCESS``: the engine must share the supervisor's
        console, because ``GenerateConsoleCtrlEvent`` only reaches a group on the
        caller's console (T2 ``nexus_rdr/224-research-20``, ``-21``).
        """
        if self._is_windows():
            return {"creationflags": _win_job.CREATE_NEW_PROCESS_GROUP}
        return {
            "start_new_session": True,
            # nexus-03bcg: die with the supervisor (Linux PR_SET_PDEATHSIG) so
            # an OOM-killed supervisor leaves no orphaned JVM. None off Linux.
            "preexec_fn": _set_pdeathsig_preexec if _LIBC is not None else None,
        }

    def _attach_engine_job(self, proc: subprocess.Popen[bytes]) -> None:
        """Windows: put the just-spawned engine in a Job Object, the backstop
        for an engine that ignores ``CTRL_BREAK`` (RDR-224, nexus-f9bgu.17).

        The job is created with ``KILL_ON_JOB_CLOSE``, so it kills the engine
        in two cases: the supervisor terminates it after the break grace
        (:meth:`_kill_engine`), and the OS closes the supervisor's handle when
        the supervisor itself dies, however it dies. The engine therefore never
        outlives its supervisor on Windows, the counterpart of the Linux
        ``PR_SET_PDEATHSIG`` and of the engine's own parent-death exit
        (``NX_SERVICE_PARENT_DEATH_EXIT``).

        THE JOB HOLDS THE ENGINE AND NOTHING ELSE. PostgreSQL is started by
        ``pg_provision`` through its own ``Popen`` and is never assigned to this
        job, so a supervisor stop or death leaves the postmaster running, as the
        module docstring promises. The supervisor process itself is not put in a
        job either, so no breakaway flag is needed for ``pg_ctl``. ``nx daemon
        service stop --with-pg`` is what stops PostgreSQL, explicitly.

        Degrades with a warning when the job cannot be made or the engine
        cannot be assigned (a nested job refused by an older Windows, a
        permission mismatch): the break and the hard kill still work, only the
        tree-kill backstop is missing.
        """
        if not self._is_windows():
            return
        job = self._win_job.create_job()
        if job is not None and self._win_job.assign_process(job, proc.pid):
            self._engine_job = job
            return
        if job is not None:
            self._win_job.close_job(job)
        self._engine_job = None
        _log.warning(
            "storage_service_job_object_unavailable",
            pid=proc.pid,
            created=job is not None,
            consequence="an engine that ignores CTRL_BREAK is stopped by TerminateProcess "
            "(its own children are not reached) and the engine can outlive a killed supervisor",
        )

    def _release_engine_job(self) -> None:
        """Close the engine's job handle if it is still held. Idempotent.

        Closing it terminates anything still in the job, which after a clean
        stop is nothing, and after a failed start is the engine we are done
        with. It must run on every exit path or the handle leaks for the life
        of the supervisor.
        """
        job, self._engine_job = self._engine_job, None
        if job is not None:
            self._win_job.close_job(job)

    def _signal_engine(self, pid: int) -> None:
        """The graceful stop of the engine: ``SIGTERM`` to its group on POSIX,
        ``CTRL_BREAK`` on Windows. The send's result never decides that the
        engine stopped; the caller waits for its exit."""
        if self._is_windows():
            sent = self._win_job.send_ctrl_break(pid)
            if not sent:
                _log.warning("storage_service_engine_break_not_sent", pid=pid)
            return
        from nexus.util.process_group import safe_killpg  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

        safe_killpg(pid, signal.SIGTERM)

    def _kill_engine(self, proc: subprocess.Popen[bytes]) -> None:
        """The backstop, after the grace ran out. Windows with a job:
        terminate the job, which takes the engine and anything it spawned.
        Otherwise the platform's hard kill. Logged either way, so an unclean
        stop is visible rather than silent (RDR-224 Failure Modes)."""
        from nexus.util.process_group import safe_killpg  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

        via = "hard_kill"
        if self._is_windows() and self._engine_job is not None:
            via = "job_object"
        if self._is_windows():
            _log.warning(
                "storage_service_engine_unclean_stop",
                pid=proc.pid,
                grace_s=_GRACEFUL_STOP_TIMEOUT,
                via=via,
            )
        if via == "job_object":
            self._release_engine_job()
        else:
            # The handle, not proc.pid: safe_killpg refuses one whose returncode says it was reaped, whose
            # pid the kernel may have given to another process (nexus-xzorj).
            safe_killpg(proc)

    def _probe_service_health(self, port: int | None = None) -> "HealthProbe":
        """Classify ``GET /health`` into :class:`HealthProbe`.

        nexus-7f7gb: the predecessor returned a bare bool, collapsing
        "answered 503" and "did not answer at all" into one False. Those are
        OPPOSITE pieces of evidence about liveness — a 503 proves the process
        is alive and answering, while silence is the only thing suggesting a
        wedge — and treating them alike is what let an indexing burst kill a
        healthy service.
        """
        _port = port if port is not None else self._service_port
        if _port <= 0:
            return HealthProbe.UNKNOWN
        url = f"http://{_SERVICE_HOST}:{_port}/health"
        try:
            import urllib.error  # noqa: PLC0415 — deferred import — branch-local
            import urllib.request  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

            from nexus.db.t2.bearer_transport import probe_opener  # noqa: PLC0415 — deferred import — branch-local

            req = urllib.request.Request(url, method="GET")
            # nexus-ec37o: the restart decision must not pass through a proxy the environment names
            with probe_opener(url).open(req, timeout=_HEALTH_TIMEOUT) as resp:
                return HealthProbe.OK if resp.status == 200 else HealthProbe.UNREADY
        except urllib.error.HTTPError:
            # An HTTP status IS an answer: the process is up and serving, its
            # dependency is not. Never a restart reason — restarting cannot
            # fix a down database and does sever in-flight clients.
            return HealthProbe.UNREADY
        except Exception:  # noqa: BLE001 — no answer: timeout, refused, anything
            return HealthProbe.UNKNOWN

    def _probe_service_liveness(self, port: int | None = None) -> bool:
        """Return True iff ``GET /livez`` answered at all (nexus-hubc0).

        THE RESTART AUTHORITY. ``/livez`` is dependency-free engine-side, so an
        answer — of ANY status — proves the process is alive and its HTTP loop
        is responsive, and silence is the only evidence of a wedge that a
        saturated pool cannot fake. That is the whole distinction ``/health``
        could not draw: /health takes a pool connection whose own
        connectionTimeout is 30s, so under an indexing burst "the pool is busy"
        and "the process is dead" look identical from the outside.

        Any status answers TRUE deliberately — this probe asks "is anyone home",
        not "are you ready". Readiness is :meth:`_probe_service_health`'s job,
        and conflating them is the bug this separates.
        """
        _port = port if port is not None else self._service_port
        if _port <= 0:
            return False
        url = f"http://{_SERVICE_HOST}:{_port}/livez"
        try:
            import urllib.error  # noqa: PLC0415 — deferred import — branch-local
            import urllib.request  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

            from nexus.db.t2.bearer_transport import probe_opener  # noqa: PLC0415 — deferred import — branch-local

            req = urllib.request.Request(url, method="GET")
            # nexus-ec37o: the restart authority must not pass through a proxy the environment names
            with probe_opener(url).open(req, timeout=_LIVEZ_TIMEOUT):
                return True
        except urllib.error.HTTPError:
            # An HTTP status IS an answer: the socket was accepted, the request
            # routed, a response written. Alive.
            return True
        except Exception:  # noqa: BLE001 — no answer: timeout, refused, anything
            return False

    def _pg_reachable(self) -> bool:
        """Return True iff the Postgres port accepts TCP."""
        return _port_accepting(_SERVICE_HOST, self._pg_port, timeout=0.5)

    def _build_log_tailer(self) -> _LogTailer:
        """A fresh log reader seeded at THIS process's spawn-time offset —
        see ``_spawn_service``'s capture of ``self._log_offset_at_spawn``."""
        return _LogTailer(self._log_path, self._log_offset_at_spawn)

    def _migration_pg_probe(self) -> readiness.PgActivity:
        """PG probe for the readiness monitor (nexus-8vp0i): EXECUTING iff an
        admin-user backend on the nexus database is ``state='active'`` and
        NOT waiting on a lock (CPU, IO, Timeout/pg_sleep all count — a
        changeset that emits nothing to the log, like rdr180-001, is still
        visible here). Reuses ``health._run_psql`` rather than duplicating
        the psql-invocation boilerplate. Guarded to the bundled cluster the
        same way as ``_backfill_provision_grants`` / ``_release_stale_
        changelog_lock`` — a managed/BYO Postgres (no PG_DATA) reports
        UNAVAILABLE, which widens the caller's stall bound to 3600s.
        """
        if not self._creds.get("PG_DATA", "").strip():
            return readiness.PgActivity.UNAVAILABLE
        try:
            from nexus.db.pg_provision import (  # noqa: PLC0415 — deferred import
                PgBinaryNotFoundError,
                discover_pg_binaries,
            )
            from nexus.health import _run_psql  # noqa: PLC0415 — deferred import, reuse rather than duplicate

            try:
                psql_bin = discover_pg_binaries().psql
            except PgBinaryNotFoundError:
                return readiness.PgActivity.UNAVAILABLE

            host, port = _SERVICE_HOST, self._pg_port
            dbname = _admin_dbname(self._creds)
            user = self._creds.get("NX_DB_ADMIN_USER", "nexus_admin")
            password = self._creds.get("NX_DB_ADMIN_PASS", "")
            sql = (
                "SELECT COUNT(*) FROM pg_stat_activity WHERE "
                "datname = current_database() AND usename = current_user "
                "AND state = 'active' AND wait_event_type IS DISTINCT FROM 'Lock' "
                "AND pid != pg_backend_pid();"
            )
            # nexus-cd1k0.19 review round 2, finding 5: bounded, unlike
            # every other _run_psql caller — this is the readiness
            # monitor's pg_probe, invoked from inside the per-tick
            # readiness wait, so an unresponsive local psql must not make
            # stop_check invisible for longer than _PG_PROBE_TIMEOUT.
            proc = _run_psql(
                psql_bin,
                host,
                port,
                dbname,
                user,
                password,
                sql,
                timeout=_PG_PROBE_TIMEOUT,
            )
            if proc.returncode != 0:
                return readiness.PgActivity.UNAVAILABLE
            try:
                n = int(proc.stdout.strip())
            except ValueError:
                return readiness.PgActivity.UNAVAILABLE
            return (
                readiness.PgActivity.EXECUTING if n > 0 else readiness.PgActivity.IDLE
            )
        except Exception:  # noqa: BLE001 — best-effort probe; unavailable is a valid, expected outcome
            return readiness.PgActivity.UNAVAILABLE

    def _migration_active_statement(self) -> tuple[str | None, int | None, int | None]:
        """For the migration record (nexus-mjmjl): the head of the statement
        the migrating admin backend is executing, the database's size and the
        source chunk table's size (heap, TOAST and indexes, from pg_class, so no
        relation lock is taken); ``(None, None, None)`` when they cannot be
        read. Same guard, binary and bound as :meth:`_migration_pg_probe`."""
        nothing: tuple[str | None, int | None, int | None] = (None, None, None)
        if not self._creds.get("PG_DATA", "").strip():
            return nothing
        try:
            from nexus.db.pg_provision import discover_pg_binaries  # noqa: PLC0415 — deferred import
            from nexus.health import _run_psql  # noqa: PLC0415 — deferred import, reuse rather than duplicate

            sql = (
                "SELECT pg_database_size(current_database()) || '|' || "
                # The source's size from pg_class, never pg_total_relation_size: that opens
                # the relation, and the walk holds ACCESS EXCLUSIVE on nexus.chunks for the
                # whole copy, so the probe would wait out its bound every time. relpages is
                # as of the last VACUUM/ANALYZE: an estimate, which is all this is.
                "(SELECT coalesce(sum(c.relpages), 0)::bigint * current_setting('block_size')::bigint "
                "FROM pg_class c WHERE c.oid = to_regclass('nexus.chunks') "
                "OR c.oid = (SELECT reltoastrelid FROM pg_class WHERE oid = to_regclass('nexus.chunks')) "
                "OR c.oid IN (SELECT indexrelid FROM pg_index WHERE indrelid = to_regclass('nexus.chunks'))) || '|' || "
                "coalesce((SELECT left(regexp_replace(query, '\\s+', ' ', 'g'), 200) FROM pg_stat_activity "
                "WHERE datname = current_database() AND usename = current_user AND state = 'active' "
                "AND pid != pg_backend_pid() ORDER BY query_start LIMIT 1), '');"
            )
            proc = _run_psql(
                discover_pg_binaries().psql, _SERVICE_HOST, self._pg_port, _admin_dbname(self._creds),
                self._creds.get("NX_DB_ADMIN_USER", "nexus_admin"), self._creds.get("NX_DB_ADMIN_PASS", ""),
                sql, timeout=_PG_PROBE_TIMEOUT,
            )
        except Exception:  # noqa: BLE001 — advisory: the record simply has no inner step
            return nothing
        if proc.returncode != 0:
            return nothing
        return _parse_migration_probe(proc.stdout or "")

    def _legacy_chash_guard(self) -> None:
        """Refuse the spawn while legacy rows would be deleted and no verified backup cleared it (nexus-f3yqd).
        Bundled cluster only: ``PG_DATA`` in ``pg_credentials``, or the superuser password only a bundled provision
        writes. Managed and bring-your-own Postgres are exempt by Sam's decision (their operator owns backups); the
        skip is logged. A guard that could not ask raises a start error whose cause is :class:`GuardCannotAsk`; the run loop
        waits and asks again (:func:`_wait_for_guard_cannot_ask`), it never starts the engine unasked."""
        pg_data = self._creds.get("PG_DATA", "").strip()
        from nexus.daemon import legacy_chash_guard as _guard  # noqa: PLC0415 — deferred import
        from nexus.db.pg_provision import SUPERUSER_PASS_KEY  # noqa: PLC0415 — deferred import

        if not pg_data and not self._creds.get(SUPERUSER_PASS_KEY):
            _log.info("legacy_chash_guard_skipped", reason="neither PG_DATA nor the superuser password in pg_credentials: "
                      "managed/BYO Postgres, or a bundled cluster whose credentials lost both")
            return
        self._guard_saw_no_changelog = None
        try:
            verdict = _guard.gate(
                self._config_dir, _guard.bundled_run_sql(self._config_dir, self._creds), pg_data=pg_data,
            )
        except _guard.LegacyChashRefused as exc:
            raise StorageServiceStartError(str(exc)) from exc
        except _guard.GuardCannotAsk as exc:
            raise StorageServiceStartError(
                f"Not starting the engine yet: the legacy-chash guard could not ask Postgres ({exc}). Retrying."
            ) from exc
        if verdict.kind == "no_changelog":
            self._guard_saw_no_changelog = pg_data

    def _legacy_chash_note_healthy(self) -> None:
        """A store the guard found with no changelog is now past its first engine boot: remember it (marker)."""
        pg_data = getattr(self, "_guard_saw_no_changelog", None)
        if pg_data is None:
            return
        from nexus.daemon import legacy_chash_guard as _guard  # noqa: PLC0415 — deferred import

        _guard.write_marker(self._config_dir, pg_data, "no_changelog")
        self._guard_saw_no_changelog = None

    def _release_stale_changelog_lock(self, *, reason: str) -> None:
        """Best-effort: terminate orphaned admin backends and release a
        stuck ``databasechangeloglock`` row (nexus-8vp0i / GH #1486).

        Liquibase's lock row has no session binding, so a killed JVM leaves
        it ``locked=true`` forever — the exact shape that turned a single
        readiness-timeout kill into a permanent crash-loop under launchd
        KeepAlive (spawn -> wait -> kill at 60s -> respawn, forever blocked
        on a lock nothing will ever release). The supervisor is the sole
        spawner of the bundled-cluster engine and the party that kills it on
        a stall, so it owns this cleanup.

        Called from two places: before every spawn (``_start_locked`` Step
        1.5) and after a readiness-timeout OR process-exit failure
        (``_wait_for_service_ready``). NOT called on ``waiting_for_lock``
        observation alone (nexus-8vp0i review round 2) — see
        ``_wait_for_service_ready``'s docstring for why.

        Guarded to the bundled cluster exactly like
        ``_backfill_provision_grants`` — never runs against a managed/BYO
        Postgres (no ``PG_DATA`` in ``pg_credentials``). Best-effort: a
        failure here degrades to Liquibase's own lock-wait behaviour, never
        blocks a service start.

        LIVENESS GATE (nexus-8vp0i review round 2, substantive-critic
        Critical 1 — macOS has no ``PR_SET_PDEATHSIG``, so an orphaned
        engine from a dead supervisor is a real, reachable state there, not
        a theoretical one): before any terminate/release, this method
        confirms nothing could legitimately still be running the
        migration it is about to interrupt.

        1. Skip if any ENGINE process for this ``config_dir`` is alive
           (``self._engine_liveness_scan`` — the injected process-table
           scan; a live process is conclusive regardless of what the PG
           probe below sees, since it might be between queries).
        2. Skip if ``self._migration_pg_probe()`` reports ``EXECUTING`` (an
           admin backend is actively running DDL right now — even if the
           process scan somehow missed it, e.g. a standalone engine run
           against the same cluster from OUTSIDE this config_dir's stack).

        Either skip is a WARNING, not a silent no-op — it means a lock this
        supervisor expected to be stale is not, and an operator should know
        why cleanup did not run.
        """
        if not self._creds.get("PG_DATA", "").strip():
            _log.debug(
                "storage_service_lock_cleanup_skipped",
                reason=reason,
                cleanup_reason="no PG_DATA in pg_credentials — managed/BYO Postgres",
            )
            return

        try:
            alive_engine_pids = self._engine_liveness_scan(
                self._config_dir, self._binary_path
            )
        except Exception as exc:  # noqa: BLE001 — a scan failure must not be read as "confirmed dead"
            _log.warning(
                "storage_service_lock_cleanup_liveness_scan_failed",
                reason=reason,
                error=str(exc),
            )
            alive_engine_pids = None
        if alive_engine_pids:
            _log.warning(
                "storage_service_lock_cleanup_skipped_live_engine",
                reason=reason,
                pids=[pid for pid, _cmd in alive_engine_pids],
            )
            return
        if alive_engine_pids is None:
            # Scan itself failed: cannot confirm dead, so do not proceed —
            # a failed scan is not evidence of absence.
            return

        if self._migration_pg_probe() is readiness.PgActivity.EXECUTING:
            _log.warning(
                "storage_service_lock_cleanup_skipped_active_backend",
                reason=reason,
            )
            return

        try:
            from nexus.db.pg_provision import (  # noqa: PLC0415 — deferred import
                PgBinaryNotFoundError,
                discover_pg_binaries,
            )
            from nexus.health import _run_psql  # noqa: PLC0415 — deferred import, reuse rather than duplicate

            try:
                psql_bin = discover_pg_binaries().psql
            except PgBinaryNotFoundError:
                return

            host, port = _SERVICE_HOST, self._pg_port
            dbname = _admin_dbname(self._creds)
            user = self._creds.get("NX_DB_ADMIN_USER", "nexus_admin")
            password = self._creds.get("NX_DB_ADMIN_PASS", "")

            # Snapshot who holds the lock BEFORE releasing it, so the
            # WARNING below is a visible correction (who/since), not silent.
            select_sql = (
                "SELECT lockedby, lockgranted FROM public.databasechangeloglock "
                "WHERE id=1 AND locked=true;"
            )
            snap = _run_psql(psql_bin, host, port, dbname, user, password, select_sql)
            if snap.returncode != 0:
                _log.debug(
                    "storage_service_lock_probe_failed",
                    reason=reason,
                    stderr=(snap.stderr or "").strip()[:200],
                )
                return
            raw = snap.stdout.strip()
            if not raw:
                return  # not locked — nothing to clean up
            parts = raw.split("|")
            lockedby = parts[0] if parts else ""
            lockgranted = parts[1] if len(parts) > 1 else ""

            # Their DDL is doomed work now (the liveness gate above already
            # confirmed no live engine and no actively-executing backend) —
            # freeing it is what lets the release below succeed immediately
            # instead of waiting out an idle-in-transaction session.
            # nexus-8vp0i review round 2 (code-review-expert Significant 2):
            # SELECT the pid alongside pg_terminate_backend's own boolean
            # result so a postmortem can see exactly what was hit, rather
            # than discarding that evidence.
            terminate_sql = (
                "SELECT pid, pg_terminate_backend(pid) FROM pg_stat_activity WHERE "
                "datname = current_database() AND usename = current_user AND "
                "state != 'idle' AND pid != pg_backend_pid();"
            )
            terminated = _run_psql(
                psql_bin, host, port, dbname, user, password, terminate_sql
            )
            terminated_pids: list[int] = []
            if terminated.returncode == 0:
                for line in terminated.stdout.strip().splitlines():
                    pid_field = line.split("|", 1)[0].strip()
                    if pid_field.isdigit():
                        terminated_pids.append(int(pid_field))

            release_sql = (
                "UPDATE public.databasechangeloglock SET locked=false, lockgranted=NULL, "
                "lockedby=NULL WHERE id=1 AND locked=true;"
            )
            released = _run_psql(
                psql_bin, host, port, dbname, user, password, release_sql
            )
            if released.returncode == 0:
                _log.warning(
                    "storage_service_stale_changelog_lock_released",
                    reason=reason,
                    lockedby=lockedby,
                    lockgranted=lockgranted,
                    terminated_pids=terminated_pids,
                )
        except Exception as exc:  # noqa: BLE001 — best-effort cleanup; never blocks a service start
            _log.warning(
                "storage_service_lock_cleanup_failed", reason=reason, error=str(exc)
            )

    def _kill_after_readiness_failure(self, proc: subprocess.Popen[bytes]) -> None:
        """Graceful stop + grace window + hard stop, matching ``_stop_service``
        (not a bare SIGKILL) so the service can flush before it dies. The
        graceful stop is ``SIGTERM`` on POSIX and ``CTRL_BREAK`` on Windows
        (:meth:`_signal_engine`); the hard stop is ``SIGKILL`` there and a
        Job Object termination here (:meth:`_kill_engine`; RDR-224,
        nexus-f9bgu.17). Best-effort
        — a signal failure (process already gone) must never mask the
        ``StorageServiceStartError`` this precedes.

        nexus-cd1k0.1: *proc* is OUR OWN child (spawned by ``start()``,
        never reaped yet), so waiting on it is a REAP (``Popen.wait``),
        not a poll — the previous ``_pid_is_alive`` poll answers
        ``os.kill(pid, 0)``, which stays True for a ZOMBIE (dead,
        awaiting our own ``wait()``) for as long as we never call it,
        burning the whole grace window on every readiness failure before
        a pointless SIGKILL. ``wait(timeout=...)`` returns the moment the
        child actually exits, zombie ambiguity included.
        """
        with contextlib.suppress(Exception):
            self._signal_engine(proc.pid)
            try:
                proc.wait(timeout=_GRACEFUL_STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                self._kill_engine(proc)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=_POST_KILL_REAP_TIMEOUT)
        with contextlib.suppress(Exception):
            self._release_engine_job()

    def _wait_for_service_ready(
        self,
        proc: subprocess.Popen[bytes],
        port: int,
        timeout: float = _READY_TIMEOUT,
        *,
        stop_requested: threading.Event | None = None,
    ) -> None:
        """Migration-aware wait for ``/health`` 200 (nexus-8vp0i / GH #1486).

        Delegates phase/deadline tracking to :class:`readiness.
        ReadinessMonitor`: ``timeout`` bounds the PRE_MIGRATION and
        POST_MIGRATION phases (default ``_READY_TIMEOUT``, unchanged), while
        the MIGRATING phase gets its own 600s stall / 3600s log-only bound
        (``_MIGRATION_STALL_TIMEOUT`` / ``_MIGRATION_UNOBSERVABLE_TIMEOUT``).
        A healthy fast boot with no migration never leaves PRE_MIGRATION.

        On any terminal failure — a stalled phase, process exit, or a
        migration-failed log marker — the process is killed the same way as
        before (SIGTERM + grace + SIGKILL; process-exit skips the kill, it
        is already dead — but still triggers the stale-lock cleanup, since a
        JVM crash mid-changeset is exactly the exit shape that leaves the
        lock stuck) and a stale changelog lock is released, then
        :class:`StorageServiceStartError` is raised (the LOUD failure
        contract). A plain (non-migration) readiness timeout keeps its
        historical message text.

        nexus-8vp0i review round 2 (substantive-critic Critical 1): the
        ``waiting_for_lock`` observation does NOT trigger cleanup here —
        that would risk terminating a lock legitimately held by a LIVE
        engine (this process is not necessarily the only writer; a
        standalone engine run against the same cluster, or a parent-death
        watchdog that failed to arm off Linux, is a real live holder).
        Liquibase itself gives up waiting after ``changeLogLockWaitTime``
        (``StandardLockService``, 10 minutes) with a ``LockException``, so a
        genuinely stuck lock makes THIS engine exit non-zero on its own —
        which reaches the ``ReadinessProcessExitedError`` branch below, and
        THAT is what triggers cleanup, exactly like every other exit path.
        ``TickResult.waiting_for_lock`` is kept for observability only (the
        progress log below still reports it via the phase, not a dedicated
        line).
        """
        log_reader = self._build_log_tailer()
        last_progress_log_at = 0.0

        from nexus.daemon import migration_status  # noqa: PLC0415 — stdlib-only, deferred like the module's other helpers

        # nexus-mjmjl: every other command reads this record and says a
        # migration is running instead of sitting silent.
        recorder = migration_status.Recorder(self._config_dir, statement_probe=self._migration_active_statement)

        def on_tick(result: readiness.TickResult) -> None:
            nonlocal last_progress_log_at
            recorder.tick(migrating=result.migration_active, changeset=result.changeset, pending=result.pending)
            if result.migration_active:
                now = time.monotonic()
                if now - last_progress_log_at >= _MIGRATION_PROGRESS_LOG_INTERVAL:
                    last_progress_log_at = now
                    _log.info(
                        "storage_service_migration_in_progress",
                        changeset=result.changeset,
                        pending=result.pending,
                        elapsed=round(result.elapsed_in_phase, 1),
                        waiting_for_lock=result.waiting_for_lock,
                    )

        monitor = readiness.ReadinessMonitor(
            log_reader=log_reader,
            pg_probe=self._migration_pg_probe,
            health_probe=lambda: _readiness_health_answer(
                self._probe_service_health(port)
            ),
            process_poll=proc.poll,
            pre_migration_timeout=timeout,
            post_migration_timeout=timeout,
            migration_stall_timeout=_MIGRATION_STALL_TIMEOUT,
            migration_unobservable_timeout=_MIGRATION_UNOBSERVABLE_TIMEOUT,
        )

        try:
            try:
                monitor.wait_ready(
                    poll_interval=_READY_POLL_INTERVAL,
                    on_tick=on_tick,
                    stop_check=(
                        stop_requested.is_set if stop_requested is not None else None
                    ),
                )
            finally:
                recorder.close()
        except readiness.ReadinessStopRequestedError:
            # nexus-cd1k0.19: a SIGTERM/SIGINT arrived while still waiting
            # for readiness (a real migration can leave /health unreachable
            # for 20+ minutes). Kill the not-yet-ready process — it never
            # published a lease (Step 4 runs only after this call returns),
            # so there is nothing else to clean up here; the caller
            # (_start_locked -> start() -> _supervise_until_stopped) treats
            # this as a clean stop, not a failure, and must NOT wrap it in
            # StorageServiceStartError.
            _log.info(
                "storage_service_start_interrupted_by_stop",
                port=port,
                pid=proc.pid,
                msg="stop requested mid-readiness-wait; killing the not-yet-ready process",
            )
            self._kill_after_readiness_failure(proc)
            raise
        except readiness.ReadinessProcessExitedError as exc:
            # nexus-8vp0i review round 2 (code-review-expert Significant 1):
            # a JVM crash mid-changeset (OOM, SIGKILL, or the LockException
            # Liquibase itself raises after its own 10-minute lock-wait
            # timeout — see this method's docstring) is exactly the exit
            # shape that leaves databasechangeloglock stuck. No kill needed
            # (already dead) but the cleanup still runs, so the NEXT spawn's
            # Step 1.5 pre-spawn cleanup is not the only chance to clear it.
            self._release_stale_changelog_lock(reason="process_exited")
            # nexus-qk6p6: the engine says why in its own log (an env value it
            # refuses to start on, for one); carry that line and name the file.
            reason = last_engine_error_line(self._log_path, self._log_offset_at_spawn)
            raise StorageServiceStartError(
                f"Storage service process (pid={proc.pid}) exited with code "
                f"{exc.returncode} before /health became ready on port {port}. "
                + (f"The engine reported: {reason} " if reason else "")
                + f"Engine log: {self._log_path}"
            ) from exc
        except readiness.ReadinessMigrationFailedError as exc:
            _log.warning(
                "storage_service_migration_failed",
                port=port,
                pid=proc.pid,
                line=exc.raw_line,
            )
            self._kill_after_readiness_failure(proc)
            self._release_stale_changelog_lock(reason="migration_failed")
            raise StorageServiceStartError(
                f"Schema migration failed on port {port}: {_reason_text(exc.raw_line)}. "
                f"Engine log: {self._log_path}"
            ) from exc
        except readiness.ReadinessStalledError as exc:
            _log.warning(
                "storage_service_readiness_timeout",
                port=port,
                phase=exc.phase.value,
                timeout=exc.timeout,
                elapsed=exc.elapsed,
                changeset=exc.changeset,
                pending=exc.pending,
                pid=proc.pid,
            )
            self._kill_after_readiness_failure(proc)
            self._release_stale_changelog_lock(reason="readiness_timeout")
            if exc.phase is readiness.ReadinessPhase.MIGRATING:
                raise StorageServiceStartError(
                    f"Storage service migration stalled on port {port}: no progress "
                    f"for {exc.elapsed:.0f}s (timeout={exc.timeout:.0f}s); "
                    f"changeset={exc.changeset!r}, pending={exc.pending!r}. "
                    f"Engine log: {self._log_path}"
                ) from exc
            # Plain (non-migration) timeout: keep the historical message —
            # tests and operators alike key on this exact wording.
            raise StorageServiceStartError(
                f"Storage service did not become healthy at http://{_SERVICE_HOST}:{port}/health "
                f"within {timeout:.0f}s. The service or Postgres may not have started correctly."
            ) from exc
        else:
            _log.info("storage_service_ready", port=port, pid=proc.pid)

    def _publish(self, port: int) -> None:
        """Publish the lease to the registry AFTER service is healthy.

        The endpoint includes the NX_SERVICE_TOKEN so HTTP clients can
        re-read it after a restart (HIGH-3 fix: token in lease endpoint).
        """
        assert self._proc is not None
        endpoint: dict[str, Any] = {
            "host": _SERVICE_HOST,
            "port": port,
            "pid": self._proc.pid,
            "token": self._service_token,
            # nexus-4e96a: identity of the artifact THIS process is actually
            # serving. Opaque endpoint payload (service_registry.py:113-115 —
            # no LeaseRecord/format_version change): consumed only by the
            # explicit-mismatch check in _start_locked / ensure_storage_supervisor.
            # A pre-fix lease lacks these keys entirely; readers must treat
            # absence as "unverifiable", never as "no artifact".
            #
            # Fix round: resolve() DEFENSIVELY here too, not only at the
            # request side (_find_service_jar / _find_service_binary) — those
            # already canonicalize self._binary_path when it flowed through
            # _resolve_launch_artifact, but a Supervisor can also be
            # constructed directly with an arbitrary (possibly relative or
            # symlinked) binary_path, e.g. in tests or a future caller. The
            # comparison contract (_raise_or_warn_on_artifact_mismatch) is
            # canonical-absolute equality on BOTH sides; publishing anything
            # less defeats it regardless of how the value got here.
            "artifact": str(Path(self._binary_path).resolve(strict=False)),
            "launch_kind": self._launch_kind,
        }
        self._service_port = port
        self._registry = ServiceRegistry(
            dir=self._config_dir,
            tier=_REGISTRY_TIER,
            clock=self._lease_clock,
            ttl=ttl_for_tier(_REGISTRY_TIER),
        )
        self._supervisor = ServiceSupervisor(
            self._registry,
            self._scope,
            version=_daemon_version(),
            endpoint_provider=lambda: endpoint,
            payload={"supervisor_pid": os.getpid()} if self._supervised else {},
        )
        record = self._supervisor.publish_once()
        _log.info(
            "storage_service_lease_published",
            scope=self._scope,
            generation=record.generation,
            port=port,
        )
        self._project_appliance_handoff(port, force=True)

    def _project_appliance_handoff(self, port: int, *, force: bool = False) -> None:
        """RDR-218 (nexus-ijue9.29): project the endpoint for the Windows client.

        Only when ``NX_APPLIANCE_HANDOFF_FILE`` is set (the appliance unit sets
        it); otherwise nothing is issued or written. Called from ``_publish``
        (``force``, after /health) and after every healthy heartbeat, so a
        transient failure converges and a deleted file comes back; each call is
        a no-op when nothing changed. After a failure, heartbeat calls wait
        :data:`_APPLIANCE_RETRY_BACKOFF_S` so a persistent fault costs one
        attempt a minute, not one a second. The file carries a ``mint-locked``
        credential, never the root bearer (Sam's O1); the credential's policy
        lives in :class:`nexus.daemon.appliance_handoff.ApplianceProjector`.
        Any failure is logged and swallowed: the service itself is healthy.
        """
        target = os.environ.get(HANDOFF_FILE_ENV, "").strip()
        if not target:
            return
        mono = getattr(self, "_monotonic", time.monotonic)
        retry_at = getattr(self, "_appliance_retry_at", None)
        if not force and retry_at is not None and mono() < retry_at:
            return
        try:
            projector = getattr(self, "_appliance_projector", None)
            if projector is None:
                projector = self._build_appliance_projector(Path(target), port)
                self._appliance_projector = projector
            written = projector.project(port)
        except Exception as exc:  # noqa: BLE001 — the service is healthy; report, never die
            self._appliance_retry_at = mono() + _APPLIANCE_RETRY_BACKOFF_S
            _log.warning(
                "appliance_handoff_not_written",
                path=target,
                errno=getattr(exc, "errno", None),
                error=str(exc),
                retry_in_s=_APPLIANCE_RETRY_BACKOFF_S,
            )
            return
        self._appliance_retry_at = None
        if written:
            _log.info("appliance_handoff_projected", path=target, port=port)

    def _build_appliance_projector(self, target: Path, port: int) -> Any:
        """The projector for this supervisor lifetime, wired to the engine on *port*.

        The admin calls use a plain client with a short timeout
        (:data:`_APPLIANCE_ADMIN_TIMEOUT_S`), not HttpTokenStore (30 s plus a
        lease rebind): they run on the heartbeat thread, and a stalled call must
        not outlast the 15 s lease TTL.
        """
        import httpx  # noqa: PLC0415 — appliance-only path

        from nexus.daemon.appliance_handoff import (  # noqa: PLC0415 — appliance-only path
            MINT_CREDENTIAL_LABEL,
            ROOT_TENANT,
            ApplianceProjector,
        )

        if getattr(self, "_fixed_port", None) is None:
            _log.warning(
                "appliance_handoff_without_fixed_port",
                msg=f"{HANDOFF_FILE_ENV} is set but {FIXED_PORT_ENV} is not: the "
                "handoff will carry an ephemeral port the WSL relay does not forward",
            )
        base_url = f"http://{_SERVICE_HOST}:{port}"
        headers = {"Authorization": f"Bearer {self._service_token}", "X-Nexus-Tenant": ROOT_TENANT}

        def _post(path: str, body: dict[str, Any]) -> dict[str, Any]:
            # The root bearer goes to the loopback engine only, never through an HTTP(S)_PROXY or an
            # SSL_CERT_FILE in the unit's environment (trust_env=False, the bearer context; nexus-ec37o).
            from nexus.db.t2.bearer_transport import bearer_httpx_kwargs  # noqa: PLC0415 — deferred: the db package import is heavy for this module

            with httpx.Client(
                base_url=base_url, headers=headers, timeout=_APPLIANCE_ADMIN_TIMEOUT_S, **bearer_httpx_kwargs(base_url),
            ) as client:
                resp = client.post(path, json=body)
            if resp.status_code >= 400:
                # The engine's own reason, never the request (which carries the bearer).
                raise RuntimeError(f"POST {path} -> {resp.status_code}: {resp.text[:300]}")
            return resp.json()

        def _issue() -> dict[str, Any]:
            return _post("/v1/service-tokens/issue", {
                "tenant": ROOT_TENANT, "label": MINT_CREDENTIAL_LABEL, "scope": "mint-locked",
            })

        def _revoke(token_hash: str) -> object:
            return _post("/v1/service-tokens/revoke", {"selector": token_hash})

        def _list_rows() -> list[dict[str, Any]]:
            return _post("/v1/service-tokens/list", {"tenant": ROOT_TENANT}).get("tokens", [])

        return ApplianceProjector(
            config_dir=self._config_dir,
            target=target,
            issue=_issue,
            revoke=_revoke,
            list_rows=_list_rows,
            log=_log,
            clock=getattr(self, "_monotonic", time.monotonic),
        )

    def _stop_service(self) -> None:
        """Stop the engine (SIGTERM escalating to SIGKILL on POSIX;
        ``CTRL_BREAK`` escalating to a Job Object termination on Windows),
        then REAP our own child.

        Postgres is intentionally NOT stopped here — PG is independently
        managed and may serve other clients (see module docstring). On Windows
        that is true by construction as well as by policy: the Job Object holds
        the engine only, so terminating it never reaches PostgreSQL.

        nexus-cd1k0.1: ``self._proc`` is OUR OWN un-reaped child (this
        supervisor's ``start()`` spawned it and nothing has ``wait()``ed
        on it since). The previous wait loop polled ``_pid_is_alive``
        (``os.kill(pid, 0)``), which stays True for a ZOMBIE — dead,
        awaiting OUR OWN reap, which only WE can perform — for as long
        as we never call ``wait()``. That burned the FULL grace window
        on every clean stop and then sent a pointless SIGKILL to a
        corpse (reproduced: stop took ~5.1s, supervisor exit -9).
        ``Popen.wait(timeout=...)`` is a real ``waitpid``: it returns the
        moment the child actually exits, with no zombie ambiguity,
        because reaping and detecting death are the SAME syscall here.
        """
        with self._engine_stop_lock:
            if self._proc is None:
                return
            proc = self._proc
            pid = proc.pid
            if _pid_is_alive(pid):
                self._signal_engine(pid)
                try:
                    proc.wait(timeout=_GRACEFUL_STOP_TIMEOUT)
                except subprocess.TimeoutExpired:
                    self._kill_engine(proc)
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=_POST_KILL_REAP_TIMEOUT)
            self._release_engine_job()
            self._proc = None

    def stop_engine_for_session_end(self, budget_s: float) -> bool:
        """The engine half of the Windows session-end stop (nexus-f9bgu.51), run on the
        console-control thread. ``CTRL_BREAK`` through the same channel as
        :meth:`_stop_service`, a wait bounded by *budget_s*, then the job-object kill.

        Shares ``_engine_stop_lock`` with :meth:`_stop_service`: the stop flag the handler
        sets lets the main thread begin its own stop concurrently, and the engine must be
        signalled once. When that stop holds the lock the whole budget, this returns
        ``False`` and the caller goes on to PostgreSQL; the lock is not waited on past the
        budget, because the process is terminated shortly after the handler returns.
        Leaves ``self._proc`` and the job to ``_stop_service``, which runs afterwards (or
        already ran) and is idempotent over a dead engine. Returns whether the engine is gone.
        """
        deadline = self._monotonic() + budget_s
        if not self._engine_stop_lock.acquire(timeout=max(0.0, budget_s)):
            _log.warning("storage_service_session_end_engine_lock_busy", budget_s=budget_s)
            return False
        try:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                return True
            self._signal_engine(proc.pid)
            try:
                proc.wait(timeout=max(0.0, deadline - self._monotonic()))
            except subprocess.TimeoutExpired:
                self._kill_engine(proc)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=0.5)
            return proc.poll() is not None
        finally:
            self._engine_stop_lock.release()

    # RDR-175: the in-process respawn mechanism (``_respawn`` + the windowed
    # restart budget ``_maybe_reset_restart_budget``) was retired. OS init
    # (RDR-174 launchd/systemd units) is now the single process watchdog: on
    # service death or the stuck-process threshold the supervise loop exits
    # non-zero and the OS restarts the whole process. The ``(True, False)``
    # PG-only arm restarts PG in place (see ``_supervise_until_stopped``).

    # -- Public lifecycle API -----------------------------------------------

    def start(
        self,
        *,
        stop_requested: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Acquire spawn lock, ensure PG is up, spawn service, publish lease.

        Returns the flat discovery payload {host, port, pid, generation, token}.
        Idempotent: a live lease short-circuits without a duplicate spawn.
        Raises :class:`StorageServiceStartError` on failure (LOUD).

        ``stop_requested`` (nexus-cd1k0.19), when given, is polled during
        the readiness wait so a SIGTERM/SIGINT arriving mid-start is not
        invisible for the rest of a potentially 20+ minute migration wait
        — see ``readiness.ReadinessStopRequestedError``.
        """
        from nexus.db.pg_upgrade.start_fence import pg_start  # noqa: PLC0415 - deferred, as the other db imports here

        self._config_dir.mkdir(parents=True, exist_ok=True)
        self._stop_requested = stop_requested
        try:
            # The spawn lock, and the unfinished-upgrade refusal under it (nexus-3rc7t.9).
            with pg_start(
                self._config_dir,
                lock=lambda fd: _acquire_spawn_lock(fd, stop_requested, windows=self._is_windows()),
            ):
                return self._start_locked(stop_requested=stop_requested)
        except StartFencedError as exc:
            raise StorageServiceStartError(str(exc)) from exc

    def _start_locked(
        self,
        *,
        stop_requested: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Inner start, called under the spawn lock."""
        # Short-circuit: a live lease already exists (parallel caller won the race).
        registry = ServiceRegistry(
            dir=self._config_dir,
            tier=_REGISTRY_TIER,
            clock=self._lease_clock,
        )
        existing = registry.discover(self._scope)
        if existing is not None and reclaim_lease_if_dead_owner(
            registry,
            existing,
            log=_log,
            event="storage_service_dead_lease_reclaim",
        ):
            # nexus-cd1k0.17: a TTL-fresh lease held by a DEAD supervisor
            # (hard crash — OOM-kill / SIGKILL with no relinquish) must
            # never be honored as live. The foreground unit path lacked
            # this check entirely (the CLI client-spawn path,
            # commands/daemon.py.ensure_storage_supervisor, already had
            # it) — without it, a unit-launched supervisor discovering
            # exactly this shape short-circuited via owns_process=False
            # and exited 0, and a successful exit never restarts under
            # either shipped unit's policy: the stack stayed down until
            # the 15s TTL aged the dead lease out on its own. Relinquished
            # above; fall through to spawn fresh below, same as no lease
            # at all.
            existing = None
        if existing is not None:
            # nexus-hzhgl round 3 review Significant-2: this is the ONLY path
            # through _start_locked that skips _ensure_pg_running (and, with
            # it, _backfill_provision_grants). That is correct, not an
            # oversight: a live, TTL-fresh lease means an ALREADY-RUNNING
            # engine answered /health at its own last boot, which means it
            # already passed Liquibase (including grants-004) at that boot —
            # there is nothing for a pre-spawn grants backfill to protect,
            # since nothing is about to spawn. Pinned by
            # tests/daemon/test_storage_service_daemon.py::
            # TestRdr175MvvSingleSupervisor::test_second_start_short_circuits_to_single_lease
            # (live lease -> _ensure_pg_running NOT called) and
            # TestEnsurePgRunningCalledOnFreshStart::
            # test_no_live_lease_reaches_ensure_pg_running (no lease -> IS
            # called) — the original bug was exactly this shape, a call path
            # silently skipping a needed call, so both sides of the branch
            # are pinned, not just the happy path.
            ep = existing.endpoint
            fixed = getattr(self, "_fixed_port", None)
            if fixed is not None and ep.get("port") != fixed:
                # nexus-ijue9.29: a supervisor started without the appliance env
                # (an `nx` spawn inside the distro) owns the engine on another
                # port. Adopting it would leave Windows pointed at nothing and
                # this unit exiting 0, never restarted.
                raise StorageServiceStartError(
                    f"a storage service is already running on port {ep.get('port')}, "
                    f"but {FIXED_PORT_ENV}={fixed}: it was started without the "
                    f"appliance environment. Stop it (`nx daemon service stop`) and "
                    f"restart the unit."
                )
            _raise_or_warn_on_artifact_mismatch(self._config_dir, ep)
            _log.info(
                "storage_service_already_running",
                host=ep.get("host"),
                port=ep.get("port"),
                generation=existing.generation,
            )
            return {
                "host": ep.get("host", _SERVICE_HOST),
                "port": ep.get("port", 0),
                "pid": ep.get("pid"),
                "generation": existing.generation,
                "token": ep.get("token", ""),
            }

        # Step 1: ensure Postgres is accepting connections on the provisioned port.
        self._ensure_pg_running()

        # Step 1.5 (nexus-8vp0i / GH #1486): release any stale changelog lock
        # left by a previously killed engine BEFORE spawning a new one — a
        # killed JVM leaves databasechangeloglock.locked=true forever
        # (Liquibase's lock has no session binding to clear it), which would
        # otherwise block the fresh engine's Liquibase run indefinitely.
        # Best-effort and guarded to the bundled cluster (skips on managed PG).
        self._release_stale_changelog_lock(reason="pre_spawn")

        # Step 1.75 (nexus-f3yqd): an engine whose hygiene-001-5 deletes 16-byte chash rows does not start on a store
        # that still holds them until the user takes a verified backup (legacy_chash_guard; wren's spec).
        self._legacy_chash_guard()

        # RDR-161: the legacy schema-skew gate (nexus-pebfx.4) is expunged with
        # the legacy launch path. A native binary ships its Liquibase changelog baked
        # at build time alongside the schema, so the old-artifact-vs-new-schema
        # risk that gate guarded against does not apply to native launches.

        # Step 2: spawn the native service.
        proc, port = self._spawn_service()
        self._proc = proc

        # Step 3: wait for /health 200 — LOUD failure if it doesn't come up.
        # nexus-cd1k0.19: readiness.ReadinessStopRequestedError (a deliberate
        # stop mid-wait, NOT a failure) is deliberately NOT caught here —
        # _wait_for_service_ready already killed the not-yet-ready proc for
        # that case, and letting it propagate past _start_locked/start()
        # lets the run loop's own call site treat it as a clean stop rather
        # than routing it through the StorageServiceStartError LOUD-failure
        # contract below, which is for genuine start failures only.
        try:
            self._wait_for_service_ready(proc, port, stop_requested=stop_requested)
        except StorageServiceStartError:
            self._stop_service()
            raise

        # nexus-f3yqd: a store seen with no changelog now has a healthy engine past its first boot.
        self._legacy_chash_note_healthy()

        # Step 4: publish lease ONLY after service is healthy.
        self._publish(port)

        assert self._supervisor is not None
        record = self._supervisor.record
        assert record is not None
        payload = {
            "host": _SERVICE_HOST,
            "port": port,
            "pid": proc.pid,
            "generation": record.generation,
            "token": self._service_token,
        }
        return payload

    def _ensure_pg_running(self) -> None:
        """:meth:`_confirm_or_start_pg` inside the start fence (nexus-3rc7t.9).

        ``start()`` calls it under the spawn lock it holds. The heartbeat calls it with no lock: a holder that
        refuses nothing raises :class:`SpawnLockBusyError` rather than stall the lease, and the next tick retries.
        """
        from nexus.db.pg_upgrade.start_fence import pg_start  # noqa: PLC0415 - deferred, as above

        try:
            with pg_start(self._config_dir, wait=False):
                self._confirm_or_start_pg()
        except StartFencedError as exc:
            raise StorageServiceStartError(str(exc)) from exc

    def _confirm_or_start_pg(self) -> None:
        """Confirm Postgres is accepting connections; start it if not.

        Uses ``pg_provision._start_cluster``. A conflicting override or
        failed start raises ``StorageServiceStartError``.

        TCP acceptance during WAL replay can precede query readiness and
        consume the service's subsequent /health wait (nexus-14k0m).

        Both exits (PG was already up, or was just started here) fall
        through to :meth:`_backfill_provision_grants` before returning —
        see its docstring for why this is the load-bearing preflight for
        the nexus-hzhgl round-3 upgrade fix. After the backfill, ``self._creds``
        is reloaded from disk (nexus-hzhgl round 3 review Significant-1): see
        the reload block below for why.
        """
        if _port_accepting(_SERVICE_HOST, self._pg_port):
            from nexus.db.pg_bundle import PgBundleSwapRefused, check_pg17_override  # noqa: PLC0415 - deferred import

            try:
                check_pg17_override(self._config_dir)
            except PgBundleSwapRefused as exc:
                raise StorageServiceStartError(str(exc)) from exc
            _log.debug("storage_service_pg_already_running", port=self._pg_port)
        else:
            _log.info("storage_service_starting_pg", port=self._pg_port)
            from nexus.db.pg_provision import PgClusterBelowFloorError, StartInterruptedError  # noqa: PLC0415 — deferred import — bound before the try so the except clauses below can always name them
            try:
                from nexus.db.pg_bundle import binaries_for_start  # noqa: PLC0415 - deferred import
                from nexus.db.pg_provision import apply_managed_conf_before_start, _start_cluster  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

                pg_data_str = self._creds.get("PG_DATA", "")
                if not pg_data_str:
                    raise StorageServiceStartError(
                        "PG_DATA not found in pg_credentials. "
                        "Re-run 'nx init' to reprovision."
                    )
                pgdata = Path(pg_data_str)
                bins = binaries_for_start(self._config_dir, pgdata)
                # The managed postgresql.conf block is rewritten before every cold
                # start, as provision does, so a setting added to it reaches an
                # existing install at its next PostgreSQL start (nexus-o26hs:
                # max_locks_per_transaction for the RDR-225 walk). Best effort: a
                # conf it cannot write is logged and the start goes on.
                apply_managed_conf_before_start(pgdata, self._pg_port)
                # Windows only: let a stop request end the start's wait
                # (nexus-f9bgu.17). POSIX keeps its single blocking call.
                stop = self._stop_requested
                if self._is_windows() and stop is not None:
                    _start_cluster(
                        bins, pgdata, self._pg_port, stop_check=stop.is_set,
                    )
                else:
                    _start_cluster(bins, pgdata, self._pg_port)
            except StorageServiceStartError:
                raise
            except StartInterruptedError as exc:
                raise readiness.ReadinessStopRequestedError(str(exc)) from exc
            except PgClusterBelowFloorError as exc:
                raise StorageServiceStartError(str(exc)) from exc  # self-contained: names the version and the fix
            except Exception as exc:
                raise StorageServiceStartError(
                    f"Failed to start Postgres on port {self._pg_port}: {exc}. "
                    "Check the Postgres data directory and pg_credentials."
                ) from exc

            if not _port_accepting(_SERVICE_HOST, self._pg_port):
                raise StorageServiceStartError(
                    f"Postgres on port {self._pg_port} did not accept connections "
                    "after pg_ctl start. Check pg_data/pg.log."
                )
            _log.info("storage_service_pg_ready", port=self._pg_port)

        self._backfill_provision_grants()

        # nexus-hzhgl round 3 review Significant-1 (the REAL fix, not a
        # docstring narrowing): _backfill_provision_grants() just above can
        # rewrite pg_credentials on disk via provision()'s fast path, but
        # self._creds was frozen once at __init__ time. _spawn_service() —
        # the very next step in _start_locked, Step 2 — builds the JVM's
        # ENTIRE env from self._creds (see the INVARIANT comment there). No
        # backfill in provision()'s fast path touches an env-relevant key
        # today (NX_DB_URL/USER/PASS/ADMIN_*) — see _backfill_provision_grants's
        # docstring's enumeration — so this reload is a no-op in practice as
        # of this fix. It exists so a FUTURE backfill that does touch one of
        # those keys reaches the freshly-spawned process instead of silently
        # landing on disk only, one write ahead of the process that needed it.
        # Best-effort: a reload failure leaves self._creds at its prior
        # (possibly stale) value, which is never worse than the pre-reload
        # behavior this replaces.
        try:
            from nexus.db.pg_provision import CREDENTIALS_FILENAME  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

            creds_path = self._config_dir / CREDENTIALS_FILENAME
            if creds_path.exists():
                self._creds = _read_pg_credentials(creds_path)
        except Exception as exc:  # noqa: BLE001 — best-effort refresh; see comment above
            _log.warning("storage_service_creds_reload_failed", error=str(exc))

    def _backfill_provision_grants(self) -> None:
        """Re-run ``pg_provision.provision()``'s idempotent fast path against
        the bundled PG, best-effort, BEFORE the service binary is spawned
        (Step 2 of :meth:`_start_locked`) — i.e. before Liquibase would ever
        consume the grants it depends on.

        THE GAP THIS CLOSES (nexus-hzhgl round 3, package-upgrade MVV P1,
        2026-08-14): round 2 wired ``_backfill_pg_monitor_admin_option``
        into ``provision()``'s own fast idempotency path (the steady state
        for every already-provisioned install), but NOTHING on the
        engine-convergence / service-restart path ever calls ``provision()``
        again — ``_ensure_pg_running`` only ever called
        ``pg_provision._start_cluster`` directly. A box provisioned before
        the round-2 fix shipped (``nexus_admin`` created without ADMIN
        OPTION on ``pg_monitor``) has its on-disk engine BINARY converged by
        ``nx daemon service install-binary`` (a plain file copy) — note
        ``nx daemon restart-stale`` deliberately does NOT auto-cycle a
        running storage service itself; it emits "NEEDS HUMAN: service ...
        cycle it via its own lifecycle" (bouncing it can sever an in-flight
        client, GH #1419 Issue 3b) and leaves the actual stop+start cycle to
        the human (or the migration-rehearsal script) who runs it. THAT
        cycle — ``nx daemon service stop`` (leaves PG running, by design)
        then ``nx daemon service start`` — is what reaches this code path,
        confirmed against the production log's own "[cycle] stop rc=0 ... |
        start rc=2 ..." line. The NEW engine then crash-loops PERMANENTLY at
        Liquibase's ``grants-004-monitor-wal-visibility`` changeset on every
        subsequent boot, because nothing between the binary swap and the new
        engine's first boot ever re-provisioned the grant — the
        PG-already-running branch above used to return with no backfill at
        all.

        PLACEMENT DECISION: every service start (not convergence-only).
        This is the simplest option and, unlike a convergence-only hook,
        also self-heals a box whose provision drifted for ANY future grant
        the fast path grows — the same posture ``nx init --service``
        already has on every re-run. The cost is a handful of idempotent
        psql round-trips per service start / PG-recovery cycle, which is
        the same order of cost ``provision()``'s fast path already pays at
        every ``nx init --service`` invocation.

        GUARDED to the LOCALLY-BUNDLED cluster only: ``pg_provision``
        assumes OS-level superuser access to the cluster it provisioned
        (``bootstrap_superuser()``), which is true ONLY for the bundled
        cluster this supervisor started via ``PG_DATA``/``pg_ctl``. A
        "cloud habitat with a managed Postgres" install (``nx daemon
        service install-binary --no-pg-bundle``) has no ``PG_DATA`` in its
        ``pg_credentials`` and no local superuser to grant with —
        ``PG_DATA`` presence is the same signal the branch above already
        uses to distinguish "ours to start" from "someone else's". Those
        deployments self-heal via the manual DBA step named in
        docs/configuration.md prerequisite 2 (the section the Liquibase
        changeset's own error links on GitHub) — pg_provision must never run
        against a remote/customer-managed Postgres.

        Best-effort by design, matching every other backfill in
        ``pg_provision.py``: a failure here degrades to the pre-existing,
        self-explanatory Liquibase error at engine boot — never worse than
        before the fix, and never blocks a service start over a
        diagnostic-role or extension backfill unrelated to the actual
        failure.
        """
        if not self._creds.get("PG_DATA", "").strip():
            _log.debug(
                "storage_service_provision_backfill_skipped",
                reason="no PG_DATA in pg_credentials — managed/BYO Postgres, "
                "not the bundled cluster this supervisor owns",
            )
            return
        try:
            from nexus.db.pg_provision import provision  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

            provision(config_dir=self._config_dir)
        except Exception as exc:  # noqa: BLE001 — best-effort preflight; see docstring
            _log.warning("storage_service_provision_backfill_failed", error=str(exc))

    def heartbeat_once(self) -> tuple[bool, bool]:
        """Timed wrapper around :meth:`_heartbeat_once_untimed` (nexus-59bah).

        Every tick records how long each phase took (poll, health, pg,
        livez, stamp) and logs ``storage_service_heartbeat_slow`` past
        ``_HEARTBEAT_SLOW_S`` or ``storage_service_heartbeat_missed_ttl``
        (ERROR) once the tick took at least the lease TTL — the point at
        which discoverers already read the lease as absent. The timing
        never changes the verdict; it only makes a stall legible.
        """
        phases: dict[str, float] = {}
        # getattr: tests build bare supervisors via object.__new__ (no __init__)
        mono = getattr(self, "_monotonic", time.monotonic)
        started = mono()
        try:
            result = self._heartbeat_once_untimed(phases)
        finally:
            elapsed = mono() - started
            ttl = ttl_for_tier(_REGISTRY_TIER)
            if elapsed >= ttl:
                _log.error(
                    "storage_service_heartbeat_missed_ttl",
                    elapsed_s=round(elapsed, 3),
                    ttl_s=ttl,
                    phases_s={k: round(v, 3) for k, v in phases.items()},
                    msg="one heartbeat tick took at least the lease TTL: the lease "
                    "expired under a live service and every client resolved "
                    "'endpoint not resolvable' until the next stamp",
                )
            elif elapsed >= _HEARTBEAT_SLOW_S:
                _log.warning(
                    "storage_service_heartbeat_slow",
                    elapsed_s=round(elapsed, 3),
                    ttl_s=ttl,
                    phases_s={k: round(v, 3) for k, v in phases.items()},
                )
        # nexus-ijue9.29: after a fully healthy tick, and outside its timing,
        # bring the appliance handoff back in line (a no-op everywhere else, and
        # on an appliance whenever nothing changed).
        if result == (True, True) and getattr(self, "_proc", None) is not None:
            self._project_appliance_handoff(self._service_port)
        return result

    def _timed(self, phases: dict[str, float], name: str, fn: Callable[[], Any]) -> Any:
        mono = getattr(self, "_monotonic", time.monotonic)
        t0 = mono()
        try:
            return fn()
        finally:
            phases[name] = mono() - t0

    def _merge_stamp_subphases(self, phases: dict[str, float]) -> None:
        """Fold the registry's stamp sub-phases into this tick's phase map
        under a ``stamp.`` prefix (nexus-wo6sc).

        The stall this exists for is only ever seen in a log line from a real
        incident, so the breakdown has to travel with
        ``storage_service_heartbeat_missed_ttl`` rather than live on the
        registry object where nobody reading a battery log can reach it. The
        two readings that decide the cause are ``stamp.write_replace`` (and
        its sibling syscalls) versus ``stamp.unaccounted``: time inside a call
        is a stalled filesystem, time inside no call at all is a thread that
        lost the CPU.

        Best-effort by construction. Tests build bare supervisors via
        ``object.__new__`` and patch ``heartbeat_tick`` outright, so a missing
        registry means no breakdown, never a failed tick -- timing must not
        change the verdict.
        """
        sup = getattr(self, "_supervisor", None)
        sub = getattr(sup, "last_heartbeat_phases", None)
        if not sub:
            return
        for name, seconds in sub.items():
            phases[f"stamp.{name}"] = seconds
        phases["stamp.unaccounted"] = getattr(sup, "last_heartbeat_unaccounted", 0.0)

    def _heartbeat_once_untimed(self, phases: dict[str, float]) -> tuple[bool, bool]:
        """Re-stamp the lease iff service is alive AND healthy AND PG reachable.

        Returns (service_running, pg_ok) so the run loop can handle PG-only
        failure without exiting the supervisor:

        - (False, _)    — process exited OR stuck-process threshold crossed;
                          the run loop EXITS non-zero so the OS watchdog
                          (RDR-175) restarts the whole supervisor. When the
                          process is physically alive but /health has returned
                          non-200 for _MAX_UNHEALTHY_HEARTBEATS consecutive
                          beats, this method returns (False, pg_ok) to force
                          that exit — a stuck-but-alive process (connection-pool
                          exhaustion, internal deadlock) is treated like a
                          process death (the OS watchdog cannot see it
                          otherwise, since the process never dies).
        - (True, False) — process alive and healthy, PG down; the run loop calls
                          _ensure_pg_running() directly (PG restart in place,
                          no supervisor exit, JVM untouched).
        - (True, True)  — everything healthy; lease re-stamped. NOTE: the
                          (True, True) path is the ONLY path that re-stamps
                          the lease. The (True, False) path does NOT re-stamp
                          so the lease ages out via TTL, making the service
                          appear 'down' to discoverers while the process is alive.

        _consecutive_unhealthy_heartbeats is reset to 0 on any healthy beat
        so transient 503s (GC pause, brief connection spike) do not accumulate
        toward the threshold.
        """
        if self._proc is None or self._supervisor is None:
            return False, False
        if (rc := self._timed(phases, "poll", self._proc.poll)) is not None:
            # nexus-ovbr7: the returncode is the single cheapest diagnostic a
            # dead service process leaves behind (137=SIGKILL/oom, 143=SIGTERM,
            # 1=error) — record it, plus where the process's own output went.
            # nexus-o5xyx.2: a JVM launch that crashed left its report at
            # logs/hs_err_<pid>.log (-XX:ErrorFile, see _spawn_service); name it
            # so the operator does not have to know where to look. Only present
            # when the file exists: a native launch or a clean exit leaves none.
            _hs_err = self._config_dir / "logs" / f"hs_err_{self._proc.pid}.log"
            _hs_err_field = {"hs_err": str(_hs_err)} if _hs_err.exists() else {}
            _log.warning(
                "storage_service_exit_detected",
                pid=self._proc.pid,
                returncode=rc,
                service_log=str(
                    self._config_dir / "logs" / f"{self._svc_log_name}.log"
                ),
                **_hs_err_field,
            )
            return False, False  # process exited; signal the run loop to exit

        service_alive = _pid_is_alive(self._proc.pid)
        probe = self._timed(phases, "health", self._probe_service_health)
        # nexus-7f7gb: UNREADY (answered non-200) is NOT a wedge — only total
        # silence counts toward the restart threshold.
        service_ok = probe is HealthProbe.OK
        pg_ok = self._timed(phases, "pg", self._pg_reachable)

        if not service_alive:
            self._consecutive_unhealthy_heartbeats = 0
            return False, pg_ok

        if probe is HealthProbe.UNREADY:
            # Answered, therefore alive. Reset the wedge counter, and do NOT
            # stamp the lease — consumers should not be routed to a service
            # telling us it cannot serve. It simply is not a restart reason.
            self._consecutive_unhealthy_heartbeats = 0
            _log.warning(
                "storage_service_unready",
                pg_ok=pg_ok,
                port=self._service_port,
                msg="/health answered non-200 — alive, dependency unhappy; "
                "not counting toward restart",
            )
            return True, pg_ok

        if not service_ok:
            # nexus-hubc0: /health went SILENT. That alone is not evidence of a
            # wedge — it is also exactly what a saturated pool looks like, since
            # /health takes a HikariCP connection (30s connectionTimeout). Ask
            # the dependency-free endpoint before touching the restart counter.
            if self._timed(phases, "livez", self._probe_service_liveness):
                self._consecutive_unhealthy_heartbeats = 0
                _log.warning(
                    "storage_service_saturated",
                    pg_ok=pg_ok,
                    port=self._service_port,
                    msg="/health silent but /livez answered — the process is "
                    "alive and its pool is contended; NOT a restart reason. "
                    "Lease not re-stamped, so discoverers age it out.",
                )
                return True, pg_ok

            self._consecutive_unhealthy_heartbeats += 1
            _log.warning(
                "storage_service_unhealthy",
                service_ok=service_ok,
                livez_answered=False,
                pg_ok=pg_ok,
                port=self._service_port,
                pg_port=self._pg_port,
                consecutive_unhealthy=self._consecutive_unhealthy_heartbeats,
                threshold=_MAX_UNHEALTHY_HEARTBEATS,
            )
            if self._consecutive_unhealthy_heartbeats >= _MAX_UNHEALTHY_HEARTBEATS:
                # Stuck process: treat like a death so the run loop exits
                # non-zero and the OS watchdog restarts the whole supervisor.
                _log.warning(
                    "storage_service_stuck_exit",
                    consecutive_unhealthy=self._consecutive_unhealthy_heartbeats,
                    msg="Stuck process threshold reached; signalling supervisor exit",
                )
                self._consecutive_unhealthy_heartbeats = 0
                return False, pg_ok
            # Below threshold: lease NOT re-stamped (TTL ages out); do not respawn yet.
            return True, pg_ok

        if not pg_ok:
            # Service is healthy, PG is down. Clear unhealthy counter since
            # the JVM itself is responding correctly.
            self._consecutive_unhealthy_heartbeats = 0
            _log.warning(
                "storage_service_pg_unreachable",
                pg_port=self._pg_port,
            )
            # Lease NOT re-stamped: TTL ages out.
            return True, False

        # Fully healthy path: reset unhealthy counter + re-stamp lease.
        self._consecutive_unhealthy_heartbeats = 0
        self._timed(phases, "stamp", self._supervisor.heartbeat_tick)
        self._merge_stamp_subphases(phases)
        if self._supervisor.fenced:
            _log.warning(
                "storage_service_lease_fenced",
                scope=self._scope,
            )
        return True, True

    def stop(self) -> None:
        """Graceful shutdown: mark_shutting_down -> relinquish -> killpg.

        Postgres is intentionally NOT stopped — PG is independently managed.

        nexus-cd1k0 review round 3 finding 6: both election calls are now
        BOUNDED (``budget=_STOP_ELECTION_BUDGET``) and best-effort. Before
        this, ``relinquish`` in particular took no budget at all — an
        unconditionally blocking flock wait that could hang this whole
        method (and therefore the child-teardown below, and therefore the
        supervisor process's own exit) for as long as some OTHER process
        held the scope's election lock. A busy flock now degrades to "the
        lease ages out via TTL instead of being explicitly relinquished",
        never to a stop that itself never returns.
        """
        if self._registry is not None and self._supervisor is not None:
            rec = self._supervisor.record
            if rec is not None:
                # RDR-151 P1.3: publish shutdown marker BEFORE tearing down the
                # process so discoverers stop resolving us immediately.
                with contextlib.suppress(Exception):
                    self._registry.mark_shutting_down(rec, budget=_STOP_ELECTION_BUDGET)
                try:
                    self._registry.relinquish(rec, budget=_STOP_ELECTION_BUDGET)
                except ElectionBusyError:
                    _log.warning(
                        "storage_service_relinquish_election_busy",
                        scope=rec.scope_key,
                        budget_s=_STOP_ELECTION_BUDGET,
                        msg="election flock still held; lease left to age out via TTL",
                    )

        self._stop_service()
        self._supervisor = None
        self._registry = None
        self._proc = None


# ── Module-level start / stop / run functions ──────────────────────────────────


def _load_credentials(config_dir: Path) -> dict[str, str]:
    """Read pg_credentials; raise StorageServiceStartError if absent."""
    from nexus.db.pg_provision import CREDENTIALS_FILENAME  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

    creds_path = config_dir / CREDENTIALS_FILENAME
    if not creds_path.exists():
        raise StorageServiceStartError(
            f"pg_credentials not found at {creds_path}. "
            "Run 'nx init' to provision Postgres and write credentials."
        )
    creds = _read_pg_credentials(creds_path)
    # Self-heal upgraded clusters (gmiaf.32.5): a cluster provisioned before the
    # persistent root token existed has no NX_SERVICE_TOKEN in its credentials. Backfill
    # one here so the supervisor starts cleanly on upgrade rather than hard-failing in
    # _resolve_service_token. Idempotent (no-op if already present).
    if not creds.get("NX_SERVICE_TOKEN"):
        import secrets  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it
        from nexus.db.pg_provision import _persist_service_token  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

        _persist_service_token(creds_path, secrets.token_hex(32))
        creds = _read_pg_credentials(creds_path)
    return creds


def start_storage_service(
    *,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """Ensure the storage service is running; return the discovery payload.

    1. Reads ``pg_credentials`` to get PG_PORT + DB env vars.
    2. Resolves the native service binary (RDR-161: the sole launch artifact).
    3. Starts the supervisor (idempotent on a live lease).

    Raises :class:`StorageServiceStartError` loudly on any failure.
    """
    if config_dir is None:
        from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

        config_dir = nexus_config_dir()

    creds = _load_credentials(config_dir)
    pg_port_str = creds.get("PG_PORT", "")
    if not pg_port_str.isdigit():
        raise StorageServiceStartError(
            f"PG_PORT in pg_credentials is not a valid integer: {pg_port_str!r}. "
            "Re-run 'nx init'."
        )
    pg_port = int(pg_port_str)

    binary_path, launch_kind = _resolve_launch_artifact(config_dir)

    sup = StorageServiceSupervisor(
        config_dir=config_dir,
        binary_path=binary_path,
        launch_kind=launch_kind,
        pg_port=pg_port,
        service_port=0,  # allocated inside start()
        creds=creds,
    )
    return sup.start()


def _session_end_write_marker(
    config_dir: Path, *, platform: str | None = None, scope_key: str | None = None,
) -> Path | None:
    """Write the stop marker the Windows launcher honours (``run_launcher``), so it does
    not respawn the supervisor while the session is ending (nexus-f9bgu.51)."""
    return write_stop_marker(
        config_dir, _REGISTRY_TIER, scope_key or service_identity(), platform=platform,
    )


def _session_end_pg_stopper(creds: dict[str, str]) -> Callable[[float], bool]:
    """The PostgreSQL stop for the session-end handler: a fast shutdown signalled
    in-process through the postmaster's signal pipe, NOT ``pg_ctl``.

    Windows does not let a new process initialise in a session that is logging off
    (``pg_ctl`` died in 29 ms with ``0xC000026B`` at ``WM_ENDSESSION``, measured), so no
    child process is spawned. See :func:`nexus.daemon.session_end.make_inprocess_pg_stopper`.
    The binding is built NOW, at install time; the pid is read when the handler runs.
    """
    pg_data = creds.get("PG_DATA", "")
    if not pg_data:
        raise StorageServiceStartError("PG_DATA missing from pg_credentials")
    return _session_end.make_inprocess_pg_stopper(pgdata=pg_data)


def _install_session_end_handler(
    sup: "StorageServiceSupervisor",
    stop_requested: threading.Event,
    config_dir: Path,
    creds: dict[str, str],
    *,
    registrar: Any = None,
    window_backend: Any = None,
    platform: str | None = None,
) -> Callable[[], None]:
    """Windows only: stop the engine and PostgreSQL cleanly when the session ends
    (RDR-224, nexus-f9bgu.51; :mod:`nexus.daemon.session_end` has the design).

    Returns the uninstall callable. POSIX returns a no-op without building anything, so
    POSIX behaviour is unchanged. A PostgreSQL stopper that cannot be built (no
    ``PG_DATA``, no bundle) is logged and the handler is not installed: stopping the
    engine alone would still leave PostgreSQL to crash, the one thing this prevents.
    """
    plat = platform if platform is not None else sys.platform
    if plat != "win32":
        return lambda: None
    from nexus.logging_setup import flush_logging as flush_log  # noqa: PLC0415 — deferred import — Windows-only path

    try:
        stop_pg = _session_end_pg_stopper(creds)
    except Exception as exc:  # noqa: BLE001 — degrade to the old behaviour, never fail the supervisor
        _log.warning("storage_service_session_end_pg_stopper_unavailable", error=str(exc))
        return lambda: None
    handler = _session_end.SessionEndHandler(
        stop_requested=stop_requested,
        stop_engine=sup.stop_engine_for_session_end,
        stop_pg=stop_pg,
        mark_stop=lambda: _session_end_write_marker(config_dir),
        flush=flush_log,
    )
    # Two mechanisms, ONE handler. The hidden top-level window is the one that fires for
    # logoff and shutdown (this process has user32 loaded, so Windows sends
    # WM_ENDSESSION, not the console events); the console handler stays for CTRL_CLOSE.
    # The shutdown priority is raised inside install_session_end_window, before the
    # supervisor starts anything.
    uninstall_window = _session_end.install_session_end_window(
        handler, backend=window_backend, platform=plat,
    )
    uninstall_console = _session_end.install_session_end_handler(
        handler, registrar=registrar, platform=plat,
    )

    def uninstall() -> None:
        uninstall_console()
        uninstall_window()

    return uninstall


def run_storage_supervisor(
    *,
    config_dir: Path | None = None,
) -> int:
    """Blocking long-lived storage-service supervisor (the ``--foreground`` path).

    Starts the service, publishes the lease, then heartbeats it every
    ``DEFAULT_HEARTBEAT_INTERVAL`` while the process is alive. On SIGTERM/SIGINT
    it gracefully shuts down.

    PG-only failure: when heartbeat_once() returns (True, False), the run loop
    calls _ensure_pg_running() directly — a PG restart in place without bouncing
    the JVM (the lone in-process recovery retained under the OS-watchdog model).

    Service failure or stuck process (RDR-175): when heartbeat_once() returns
    (False, _), the supervisor EXITS non-zero so the OS process watchdog
    (launchd / systemd, RDR-174) restarts the whole supervisor — there is no
    in-process respawn. The (False, _) signal is raised both when the service
    process exits AND when it is alive but /health has returned non-200 for
    _MAX_UNHEALTHY_HEARTBEATS consecutive beats (stuck process). Exit codes:
    3 = service-unrecoverable, 4 = PG-unrecoverable. NOTE (RDR-175): exit 4 is
    emitted ONLY from the (True, False) PG-only arm (PG dies while the service
    is alive). A simultaneous service+PG death exits 3, and if PG is then
    permanently unrecoverable the OS-restart's start() raises
    StorageServiceStartError → the crash backstop re-raises → process exits 1.
    Under StartLimitIntervalSec=0 / KeepAlive all of 1/3/4 trigger an OS
    restart, so this narrowing affects log-based triage only, not recovery.
    Returns the exit code.
    """
    if config_dir is None:
        from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

        config_dir = nexus_config_dir()

    # nexus-ovbr7: route structlog to <config_dir>/logs/storage_service.log
    # (mirrors run_t2_daemon / nexus-n8sbw). The detached spawn DEVNULLs
    # stderr, so without this file sink every lifecycle event below —
    # including the restart-exhausted and crash paths — was invisible and
    # four supervisor deaths went undiagnosed.
    from nexus.logging_setup import configure_logging, flush_logging  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

    configure_logging("storage_service", config_dir=config_dir)

    # Register signal handlers BEFORE start() so a SIGTERM (a CTRL_BREAK, as
    # SIGBREAK, on Windows) during startup leads to a clean stop() rather than
    # orphaning the service.
    stop_requested = threading.Event()
    _install_stop_handlers(stop_requested)

    creds = _load_credentials(config_dir)
    pg_port_str = creds.get("PG_PORT", "")
    if not pg_port_str.isdigit():
        raise StorageServiceStartError(
            f"PG_PORT in pg_credentials is not a valid integer: {pg_port_str!r}."
        )
    pg_port = int(pg_port_str)

    binary_path, launch_kind = _resolve_launch_artifact(config_dir)

    _log.info(
        "storage_service_supervisor_started",
        pid=os.getpid(),
        artifact=str(binary_path),
        launch_kind=launch_kind,
        pg_port=pg_port,
        config_dir=str(config_dir),
    )

    sup = StorageServiceSupervisor(
        config_dir=config_dir,
        binary_path=binary_path,
        launch_kind=launch_kind,
        pg_port=pg_port,
        service_port=0,
        creds=creds,
        supervised=True,
    )
    uninstall_session_end = _install_session_end_handler(
        sup, stop_requested, config_dir, creds,
    )
    try:
        return _supervise_until_stopped(sup, stop_requested, flush_logging)
    except Exception:
        # Last-resort backstop (t2_daemon precedent): an exception escaping
        # the supervisor loop must hit the log file, not a DEVNULL'd stderr —
        # an unlogged supervisor death is the exact defect this fixes.
        _log.exception("storage_service_supervisor_crashed")
        flush_logging()
        raise
    finally:
        uninstall_session_end()


def _announce_reembed_hint() -> None:
    """Print the re-embed hint to stderr when a live collection is off the engine's profile (RDR-210).

    A courtesy: ``off_profile_hint`` swallows every failure and bounds its own read, and so does this.
    """
    try:
        from nexus.reembed_job import off_profile_hint  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

        hint = off_profile_hint()
        if hint:
            sys.stderr.write(hint + "\n")
            sys.stderr.flush()
    except Exception as exc:  # noqa: BLE001 — a hint must never reach the supervisor loop
        _log.debug("reembed_hint_failed", error=str(exc))


_BELOW_FLOOR_RECHECK_S: float = 5.0
"""How often a supervisor holding a below-floor refusal re-reads PG_VERSION (nexus-3qhls).

One small file read. Short enough that a start through the autostart unit after an upgrade
(``_UNIT_START_WAIT_S``, 60 s) sees the engine come up instead of timing out."""


class _ClusterFloorWait:
    """What a below-floor wait ended with (nexus-3qhls)."""

    STOPPED = "stopped"  # a stop request arrived: exit 0
    RETRY = "retry"  # the marker passes and the credentials are unchanged: start again in place
    RESTART = "restart"  # the marker passes but the credentials changed (a re-init): exit for a fresh process


def _creds_file_bytes(config_dir: Path) -> bytes | None:
    from nexus.db.pg_provision import CREDENTIALS_FILENAME  # noqa: PLC0415 — deferred import — pg_provision is loaded only on this path

    try:
        return (config_dir / CREDENTIALS_FILENAME).read_bytes()
    except OSError:
        return None


def _wait_for_cluster_at_floor(
    sup: StorageServiceSupervisor,
    exc: StorageServiceStartError,
    stop_requested: threading.Event,
    flush_logging: Callable[[], None],
) -> str | None:
    """Hold a below-floor refusal until the cluster reaches the floor or a stop arrives (nexus-3qhls).

    Returns None when ``exc`` is not that refusal, so the caller re-raises it unchanged. Otherwise
    logs the refusal once and re-reads the cluster's PG_VERSION every ``_BELOW_FLOOR_RECHECK_S``,
    returning a :class:`_ClusterFloorWait` value. The wait is a loop of waits no longer than
    ``DEFAULT_HEARTBEAT_INTERVAL``: on Windows a SIGBREAK handler runs only between them (RDR-224,
    src/nexus/daemon/AGENTS.md). A credentials file that changed since the refusal (the cluster was
    moved aside and ``nx init`` re-run, possibly with a new PG_DATA) asks for a fresh process at the
    next check, since this one holds the old port, password, data path and artifact.
    """
    from nexus.db.pg_provision import PgClusterBelowFloorError, refuse_cluster_below_floor  # noqa: PLC0415 — deferred import — pg_provision is loaded only on this path

    if not isinstance(exc.__cause__, PgClusterBelowFloorError):
        return None
    pgdata = Path(sup._creds.get("PG_DATA", ""))
    creds_at_refusal = _creds_file_bytes(sup._config_dir)
    _log.error(
        "storage_service_cluster_below_floor",
        error=str(exc),
        recheck_s=_BELOW_FLOOR_RECHECK_S,
        msg="waiting for the cluster to be upgraded; the supervisor stays up and does not exit",
    )
    flush_logging()
    while True:
        deadline = time.monotonic() + _BELOW_FLOOR_RECHECK_S
        while (left := deadline - time.monotonic()) > 0:
            if stop_requested.wait(min(left, DEFAULT_HEARTBEAT_INTERVAL)):
                return _ClusterFloorWait.STOPPED
        if stop_requested.is_set():
            return _ClusterFloorWait.STOPPED
        if _creds_file_bytes(sup._config_dir) != creds_at_refusal:
            # A re-init, wherever its PG_DATA now points: a fresh process reads the new credentials.
            _log.info("storage_service_credentials_changed_while_refused", pgdata=str(pgdata))
            flush_logging()
            return _ClusterFloorWait.RESTART
        try:
            refuse_cluster_below_floor(pgdata)
        except PgClusterBelowFloorError:
            continue
        _log.info("storage_service_cluster_at_floor", pgdata=str(pgdata))
        flush_logging()
        return _ClusterFloorWait.RETRY


def _wait_for_legacy_backup(
    sup: StorageServiceSupervisor, exc: BaseException, stop_requested: threading.Event, flush_logging,
) -> str | None:
    """The legacy-chash guard refused the spawn (nexus-f3yqd): Postgres stays up so ``nx backup`` can dump it, and the
    supervisor waits for the user's next start to clear the refusal with a verified backup (never for a file merely
    appearing). None when ``exc`` is not that refusal."""
    from nexus.daemon import legacy_chash_guard as _guard  # noqa: PLC0415 — deferred import

    if not isinstance(exc.__cause__, _guard.LegacyChashRefused):
        return None
    _log.error("storage_service_legacy_chash_refused", error=str(exc),
               msg="waiting for a verified backup; Postgres stays up for nx backup")
    flush_logging()
    # `--foreground` has no CLI wrapper to print the refusal: say it on stderr, where a terminal or the unit's log reads it.
    sys.stderr.write(f"Error: {exc}\n")
    sys.stderr.flush()
    round_state: dict = {}
    while True:
        deadline = time.monotonic() + _BELOW_FLOOR_RECHECK_S
        while (left := deadline - time.monotonic()) > 0:
            if stop_requested.wait(min(left, DEFAULT_HEARTBEAT_INTERVAL)):
                return _ClusterFloorWait.STOPPED
        if stop_requested.is_set():
            return _ClusterFloorWait.STOPPED
        # Keep the refusal satisfiable and true: the marker schema in place, a record about another cluster or a store
        # no longer at risk retired (then the start asks the guard afresh).
        if _guard.wait_round(sup._config_dir, sup._creds, round_state) == "retired":
            flush_logging()
            return _ClusterFloorWait.RETRY
        if _guard.is_cleared(sup._config_dir):
            _log.info("storage_service_legacy_chash_cleared")
            flush_logging()
            return _ClusterFloorWait.RETRY


_GUARD_RETRY_S: float = 5.0
"""How long a supervisor that could not ask the legacy-chash guard's questions waits before asking again."""


def _wait_for_guard_cannot_ask(
    sup: StorageServiceSupervisor, exc: BaseException, stop_requested: threading.Event, flush_logging,
) -> str | None:
    """The legacy-chash guard could not ask Postgres (nexus-f3yqd): crash recovery, a timeout, a missing superuser
    password. The engine must not start unasked and the supervisor must not exit (the OS would restart it in a loop),
    so it waits and the run loop starts over. No refusal is recorded and no backup is asked for. None when ``exc`` is
    not that case."""
    from nexus.daemon import legacy_chash_guard as _guard  # noqa: PLC0415 — deferred import

    if not isinstance(exc.__cause__, _guard.GuardCannotAsk):
        return None
    text = _guard.write_wait_status(sup._config_dir, str(exc.__cause__), sup._config_dir / "logs" / "storage_service.log")
    if not getattr(sup, "_guard_cannot_ask_logged", False):
        sup._guard_cannot_ask_logged = True
        _log.warning("storage_service_legacy_chash_guard_cannot_ask", error=str(exc),
                     msg="waiting and asking again; the engine is not started unasked")
        flush_logging()
        sys.stderr.write(text + "\n")  # `--foreground` and the unit's log: the refusal's twin for a wait
        sys.stderr.flush()
    if stop_requested.wait(_GUARD_RETRY_S):
        return _ClusterFloorWait.STOPPED
    return _ClusterFloorWait.RETRY


def _supervise_until_stopped(
    sup: StorageServiceSupervisor,
    stop_requested: threading.Event,
    flush_logging: Callable[[], None],
) -> int:
    """The supervise loop body of ``run_storage_supervisor`` (split out so
    the crash backstop wraps start() and the loop uniformly).

    RDR-175: OS init is the single process watchdog. The loop is start →
    heartbeat → die-non-zero. On service death OR the stuck-process threshold
    (``service_running`` falsey) the supervisor exits 3 and the OS restarts the
    whole process (which re-runs ``start()`` — including a fresh PG bring-up),
    instead of an in-process respawn. The lone in-place recovery is the
    ``(True, False)`` PG-only arm: PG is restarted directly while the alive JVM
    keeps running (the OS supervises the supervisor process, not PG).

    A cluster below the PostgreSQL floor is a permanent refusal, so exiting
    on it would only buy an OS respawn every 30 s forever (nexus-3qhls). The
    supervisor stays up instead, re-reads the cluster's version marker every
    ``_BELOW_FLOOR_RECHECK_S`` and starts once it reaches the floor (or exits 3
    for a fresh process when the credentials changed meanwhile); a stop while
    it waits exits 0. Nothing gives up, and nothing respawns."""
    while True:
        try:
            sup.start(stop_requested=stop_requested)
        except readiness.ReadinessStopRequestedError:
            # nexus-cd1k0.19: a SIGTERM/SIGINT arrived while start() was still
            # waiting for readiness. This is a CLEAN stop, not a crash: the
            # not-yet-ready process was already killed inside
            # _wait_for_service_ready, and no lease was ever published for
            # this attempt (publish happens only after health succeeds), so
            # sup.stop() below has nothing further to reclaim — it is still
            # safe to call unconditionally (mark_shutting_down/relinquish
            # no-op when self._registry/self._supervisor were never assigned).
            # Exit 0: this is the SAME "deliberate stand-down, not a failure"
            # reasoning as the fenced-exit path (fenced_exit_code) — a
            # non-zero exit here would trip the OS unit's restart policy into
            # respawning a supervisor that would just start over from scratch
            # anyway, having lost nothing worth resuming.
            _log.info(
                "storage_service_start_stopped_cleanly",
                msg="SIGTERM/SIGINT arrived mid-start; standing down without a lease",
            )
            flush_logging()
            sup.stop()
            return 0
        except StorageServiceStartError as exc:
            waited = _wait_for_cluster_at_floor(sup, exc, stop_requested, flush_logging)
            if waited is None:
                waited = _wait_for_legacy_backup(sup, exc, stop_requested, flush_logging)
            if waited is None:
                waited = _wait_for_guard_cannot_ask(sup, exc, stop_requested, flush_logging)
            if waited is None:
                raise
            if waited == _ClusterFloorWait.RETRY:
                continue
            flush_logging()
            sup.stop()
            # A stop is a stand-down (0). New credentials need a fresh process: exit 3 so the OS
            # unit restarts the supervisor, which reads them (RDR-175's ordinary restart).
            return 0 if waited == _ClusterFloorWait.STOPPED else 3
        break

    # GH #1369, shared across tiers (RDR-149 §shared primitive) via
    # exit_if_process_unowned: start() may have found an existing, healthy
    # lease and short-circuited without spawning + owning a process of its
    # own, in which case there is nothing for heartbeat_once() to check (it
    # would misread self._proc is None as "process died" and force exit(3))
    # — exit 0 now instead of entering the heartbeat loop.
    if exit_if_process_unowned(
        sup,
        flush_logging,
        log=_log,
        event="storage_service_already_running_healthy",
    ):
        return 0

    # RDR-210 Phase 6 Step 3: the engine is up and this process owns it. `--foreground` prints no running
    # line, so the re-embed hint comes from here, on stderr. On its own thread: the catalog read behind it is
    # bounded but must not delay the first heartbeat of the lease this process now holds.
    threading.Thread(
        target=_announce_reembed_hint, name="reembed-hint-announce", daemon=True,
    ).start()

    # nexus-cd1k0.18: the loop body is wrapped in try/finally so the
    # breadcrumb -> flush -> sup.stop() tail ALWAYS runs, exception
    # included — an exception escaping heartbeat_once() (or anything else
    # the loop body calls) used to propagate straight out of this function
    # with no try/finally at all, so sup.stop() never ran and the engine
    # child (self._proc) was left running with no supervisor whatsoever.
    # `exit_code` is mutated in place by the loop (`break` after setting
    # it) rather than returned from inside the try, so the finally block
    # always logs and reports the value the loop last decided, exception
    # or not; an exception itself is never swallowed here — the bare
    # propagation through `finally` (no `except`) means it still reaches
    # run_storage_supervisor's own crash backstop afterward, unchanged,
    # only now AFTER this tier's own child has been torn down.
    exit_code = 0
    try:
        while not stop_requested.is_set():
            service_running, pg_ok = sup.heartbeat_once()

            # nexus-cd1k0.2: heartbeat_once() -> heartbeat_tick() may have
            # just discovered a newer-generation owner (StaleOwnerError)
            # and set sup.fenced. Checked EVERY tick, independent of
            # service_running/pg_ok — a fenced-but-otherwise-healthy beat
            # returns (True, True) and would otherwise fall straight
            # through to time.sleep() forever, heartbeating a lease this
            # owner no longer holds while its own engine keeps running
            # beside the successor's (two engines, one Postgres).
            # fenced_exit_code (shared primitive) is the single place
            # naming the exit code every tier uses for this fact: always 0
            # (a clean stand-down, not a failure — see its docstring for
            # why a non-zero exit here would only trip the OS unit into a
            # doomed rematch). The shared tail below (breadcrumb -> flush
            # -> sup.stop()) then tears down THIS owner's own engine child
            # and is safe to call unconditionally even though the lease is
            # no longer ours (mark_shutting_down/relinquish no-op on an
            # owner_token mismatch, CA-4).
            fenced_exit = fenced_exit_code(sup.fenced)
            if fenced_exit is not None:
                _log.warning(
                    "storage_service_lease_fenced",
                    scope=sup._scope,
                    msg="a newer-generation owner holds the lease; standing down",
                )
                exit_code = fenced_exit
                break

            if not service_running:
                # Service process exited OR the stuck-process detection
                # threshold was breached (wedged-but-alive JVM). Under the
                # OS-watchdog model (RDR-175) the supervisor no longer
                # respawns in-process: it exits non-zero so the OS init
                # unit (launchd/systemd) restarts the whole supervisor,
                # which re-runs start() — including a fresh
                # _ensure_pg_running(). A both-down (False, False) beat is
                # covered by the same exit: the OS restart brings PG back
                # up via start(). 3 = service-unrecoverable.
                _log.warning(
                    "storage_service_exited",
                    msg="service child gone or wedged; exiting non-zero for OS restart",
                    pg_ok=pg_ok,
                )
                exit_code = 3
                break

            if not pg_ok:
                # PG died independently while the service is still alive —
                # restart PG directly without bouncing the JVM (PRESERVED
                # under the OS watchdog: the OS supervises the supervisor
                # process, not PG). 4 = PG-unrecoverable.
                _log.warning(
                    "storage_service_pg_died_independently",
                    msg="PG unreachable while service alive; attempting PG restart",
                )
                try:
                    sup._ensure_pg_running()
                    _log.info("storage_service_pg_restarted_independently")
                except readiness.ReadinessStopRequestedError:
                    # nexus-f9bgu.17: a stop arrived while PostgreSQL was
                    # restarting (Windows polls the stop event there). A clean
                    # stop, not a failure: the finally below stops the engine.
                    _log.info("storage_service_stop_during_pg_restart")
                    break
                except SpawnLockBusyError as exc:
                    _log.info("storage_service_pg_restart_deferred", reason=str(exc))
                except StorageServiceStartError as exc:
                    _log.error(
                        "storage_service_pg_restart_failed",
                        error=str(exc),
                        msg="Could not restart PG; supervisor exiting",
                    )
                    exit_code = 4
                    break

            time.sleep(DEFAULT_HEARTBEAT_INTERVAL)
    finally:
        # Exit breadcrumb BEFORE stop(): a death without this line means
        # the supervisor was killed, not that it chose to exit. Flush
        # immediately — stop() can stall, and the breadcrumb is the
        # diagnostic (nexus-61539).
        _log.info(
            "storage_service_supervisor_exit",
            exit_code=exit_code,
            stop_requested=stop_requested.is_set(),
        )
        flush_logging()
        sup.stop()
    return exit_code


def storage_service_running(config_dir: Path) -> list[str]:
    """Read-only: what :func:`stop_storage_service` would find and stop for *config_dir*, as printable evidence.

    Finds the service the way the stop does (a live lease from ``ServiceRegistry.discover()``, then the process
    table through the same matcher and member check), but signals and kills nothing. An empty list means neither
    found anything; like the stop, it cannot see past an unreadable process table, and it leaves a flagless start
    whose directory cannot be read alone. A ``NEXUS_SERVICE_JAR`` engine it cannot place IS listed (nexus-f3yqd.2.22):
    the idle gate that reads this must refuse on one, because it may be this directory's engine.
    """
    from nexus.daemon.service_registry import (  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it
        all_process_rows,
        ancestor_pids,
        storage_service_member_check,
        storage_service_stack_matcher,
    )

    found: list[str] = []
    record = ServiceRegistry(dir=config_dir, tier=_REGISTRY_TIER).discover(service_identity())
    if record is not None:
        pid = record.payload.get("supervisor_pid")
        found.append(f"a live service lease (supervisor pid {pid})" if isinstance(pid, int) else "a live service lease")
    try:
        rows = all_process_rows()
    except Exception:  # noqa: BLE001 — no process table: the lease is all there is to go on, as in the stop
        return found
    me = os.getpid()
    skip = ancestor_pids(me)
    matcher = storage_service_stack_matcher(config_dir)
    member = storage_service_member_check(config_dir)
    jar_marker = jar_launch_stack_marker()
    for pid, _age, command in rows:
        if pid == me or pid in skip or not matcher(command):
            continue
        verdict = member(pid, command)
        if verdict == "unreadable" and jar_marker is not None and jar_launch_command_matches(command, jar_marker):
            found.append(f"process {pid} (a jar engine whose directory could not be read)")
        elif verdict == "member":
            found.append(f"process {pid}")
    return found


def stop_storage_service(
    *,
    config_dir: Path | None = None,
    platform: str | None = None,
    console_api: Any = None,
) -> StopOutcome:
    """Stop the running storage-service SUPERVISOR + ENGINE tree.

    Three phases, all converging on the same tree-sweep (nexus-oyo2g):

    1. Lease found + fresh: signal what the lease names (``supervisor_pid``
       via a direct SIGTERM/SIGKILL escalation, or the raw endpoint pid via
       ``safe_killpg``).
    2. Lease MISS: ``ServiceRegistry.discover()`` returning ``None`` is a
       discovery gap, not a liveness oracle — a TTL-expired lease (15s) on
       a stalled-but-alive supervisor looks identical to "stopped" here.
       Fall back to the OS process table (``service_registry.
       sweep_matching_processes``) instead of concluding "already stopped"
       from absence alone.
    3. ALWAYS: sweep the process table once more for any storage-service
       process (supervisor or engine) still alive for *config_dir*, and
       terminate it too. The engine child can survive the supervisor's own
       SIGTERM (PDEATHSIG is not universally effective — inactive on
       macOS, and requires the child to have armed it) — verifying no tree
       member is left is not optional even on the lease-found path.

    Never reports "already stopped" while a matching process exists; see
    :class:`StopOutcome`.

    The graceful stop is ``SIGTERM`` on POSIX. On Windows it is ``CTRL_BREAK``
    sent after attaching to the target's console (``request_graceful_stop``;
    RDR-224, nexus-f9bgu.17), the result is confirmed by the target's EXIT and
    never by the send, and the hard kill stays as the fallback, logged as an
    unclean stop. A target in another Windows session cannot be reached
    (``AttachConsole`` is denied): it is reported in ``StopOutcome.refused``
    and is neither signalled nor killed. *platform* and *console_api* are
    injection seams for the Windows branches.

    Freshness gate (mirrors stop_t3_daemon CRITICAL P3 guard), REVISED
    nexus-wo6sc (2026-09-24): a non-None ``registry.discover()`` return is
    no longer a pure freshness proxy for ``storage_service`` — reader-side
    grace (``ServiceRegistry._stale_lease_still_live``, per
    ``docs/rdr/rdr-149-unified-service-registry-substrate.md``'s Revision
    History and ``src/nexus/daemon/AGENTS.md``'s "Third documented
    exception") can also return a TTL-EXPIRED record when the recorded
    ``supervisor_pid`` is alive AND the recorded port answers ``/health``
    as the expected service. This is still safe: it never trusts the
    lease's pid ON THE STRENGTH OF ``discover()`` alone. The very next
    line below independently re-checks ``_pid_is_alive(supervisor_pid)``
    AT SIGNAL TIME, immediately before ``os.kill(..., SIGTERM)`` — so a
    supervisor that has since genuinely died (its pid dead, or since
    reaped) between ``discover()`` and this check is never signalled,
    grace-accepted record or not. What a pid-alive check can never rule
    out — the kernel recycling that exact pid to an unrelated process in
    the narrow window between the two checks — is the same accepted
    trade-off every other pid-based mechanism in this primitive documents
    (``reclaim_lease_if_dead_owner``'s docstring names it explicitly); it
    is not new here, and the discovery-time grace path independently
    requires that SAME pid's process to also be serving the recorded
    port's ``/health`` with the exact expected body, which a coincidental
    pid-reuse victim answering by accident is not a realistic risk.
    """
    if config_dir is None:
        from nexus.config import nexus_config_dir  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

        config_dir = nexus_config_dir()

    registry = ServiceRegistry(dir=config_dir, tier=_REGISTRY_TIER)
    scope = service_identity()
    # RDR-224 (nexus-f9bgu.33): on Windows a stop is authoritative against the
    # Task Scheduler launcher, which respawns after any non-zero exit. The marker
    # goes down BEFORE anything is signalled and even when nothing is found, so a
    # hard kill (exit 1), a break that lands before the handler exists (0xC000013A)
    # and a stop during the launcher's throttle sleep all leave the service stopped.
    try:
        write_stop_marker(config_dir, _REGISTRY_TIER, scope, platform=platform)
    except (OSError, ValueError) as exc:
        # The marker is the launcher's hint, never a precondition of stopping: a
        # config dir that cannot take the file must not stop the stop itself.
        _log.warning("storage_service_stop_marker_failed", error=str(exc))
    invisible: list[int] = []
    outcome = _stop_marked_service(
        config_dir=config_dir,
        registry=registry,
        scope=scope,
        platform=platform,
        console_api=console_api,
        invisible_out=invisible,
    )
    if invisible:
        outcome = dataclasses.replace(outcome, invisible=tuple(invisible))
    if outcome.refused or outcome.stubborn or outcome.invisible or outcome.unsignalled:
        # The marker said "this service is meant to stay down". It must be
        # written BEFORE the signal (the signal itself can produce the exit the
        # launcher would otherwise answer with a respawn), so it cannot wait for
        # the verdict; but a stop that was refused, or that left a survivor,
        # did NOT bring the service down, and a marker left behind would
        # suppress the launcher's respawn when that survivor later exits on its
        # own (RDR-224 test review S2, nexus-f9bgu.35).
        clear_stop_marker(config_dir, _REGISTRY_TIER, scope)
    return outcome


def _stop_marked_service(
    *,
    config_dir: Path,
    registry: ServiceRegistry,
    scope: str,
    platform: str | None,
    console_api: Any,
    invisible_out: list[int] | None = None,
) -> StopOutcome:
    """The signalling half of :func:`stop_storage_service`, run with the stop
    marker already on disk (Windows). A fresh lease whose supervisor pid this
    process cannot see is appended to *invisible_out* and left alone."""
    from nexus.daemon.service_registry import (  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it
        lease_from_other_pid_namespace,
        lease_holder_invisible,
        storage_service_member_check,
        storage_service_stack_matcher,
        sweep_matching_processes,
    )

    # Freshness gate: discover() reaps stale leases; non-None means live.
    record = registry.discover(scope)
    # Independent of what gets signalled below: did discover() find a
    # record AT ALL? (nexus-oyo2g review finding 2 — a record present but
    # carrying no usable pid is a DIFFERENT fact from no record existing,
    # and the CLI must not conflate the two.)
    lease_seen = record is not None

    signalled: list[int] = []
    #: Lease-named pids still running after the hard kill had its settle window.
    lease_stubborn: list[int] = []
    #: A legacy lease's endpoint pid that is running but whose command line could not be read
    #: (nexus-f3yqd): not signalled, reported in ``StopOutcome.unreadable``.
    lease_unreadable: list[int] = []
    source = "none"

    if record is not None:
        supervisor_pid = record.payload.get("supervisor_pid")
        pid_to_signal = record.endpoint.get("pid")

        # Only trust supervisor_pid from a FRESH lease (guaranteed above by
        # discover()'s TTL reap), and only when the process is still alive.
        # A pid recorded in another PID namespace names nothing here: a live pid with the
        # same number is someone else's, so it is never signalled (nexus-dyfsw).
        supervisor_seen = (
            isinstance(supervisor_pid, int) and supervisor_pid > 0
            and not lease_from_other_pid_namespace(record)
            and _pid_is_alive(supervisor_pid)
        )
        if (
            not supervisor_seen
            and isinstance(supervisor_pid, int)
            and supervisor_pid > 0
            and lease_holder_invisible(record, supervisor_pid, alive=_pid_is_alive)
        ):
            # nexus-dyfsw: the lease still heartbeats, so its supervisor is alive
            # somewhere this process cannot see (another PID namespace sharing
            # this directory). Signalling the endpoint pid or relinquishing the
            # lease would let a second service start beside it.
            _log.warning("storage_service_stop_supervisor_not_visible", supervisor_pid=supervisor_pid)
            if invisible_out is not None:
                invisible_out.append(supervisor_pid)
        elif supervisor_seen:
            source = "lease"
            _log.info(
                "storage_service_stopping_supervisor", supervisor_pid=supervisor_pid
            )
            send = request_graceful_stop(
                supervisor_pid, platform=platform, console_api=console_api,
            )
            if send.refused:
                # Another Windows session: nothing was sent, so there is
                # nothing to wait for and nothing to escalate. Leave the lease
                # and every process alone; the CLI says where to stop it from.
                _log.warning(
                    "storage_service_stop_refused_other_session",
                    supervisor_pid=supervisor_pid,
                    target_session=send.target_session,
                    own_session=send.own_session,
                )
                return StopOutcome(
                    pids=(),
                    stubborn=(supervisor_pid,),
                    source="refused",
                    lease_seen=True,
                    sweep_verified=False,
                    refused=(send,),
                )
            # The WAIT is zombie-aware (nexus-o8dil.21): a supervisor that
            # is already dead-and-unreaped — because a previous stop, an
            # upgrade sweep, or any concurrent killer got there first —
            # answers ``os.kill(pid, 0)`` forever, so an alive-only wait
            # burns the whole grace window and then sends a pointless
            # SIGKILL on every double-stop. Whether we ENTER this branch
            # still keys off ``_pid_is_alive`` above, unchanged.
            #
            # nexus-cd1k0.1: this OUTER wait is for the SUPERVISOR PROCESS
            # itself, which — on a clean stop — first has to stop ITS OWN
            # engine child (up to _GRACEFUL_STOP_TIMEOUT +
            # _POST_KILL_REAP_TIMEOUT inside _stop_service) before it can
            # exit. Waiting only _GRACEFUL_STOP_TIMEOUT here raced that
            # inner window and could SIGKILL a supervisor that was midway
            # through a perfectly clean shutdown. _SUPERVISOR_STOP_GRACE
            # is strictly longer than that inner worst case.
            deadline = time.monotonic() + _SUPERVISOR_STOP_GRACE
            while time.monotonic() < deadline:
                if not _pid_is_running(supervisor_pid):
                    break
                time.sleep(0.1)
            if _pid_is_running(supervisor_pid):
                _log.warning(
                    "storage_service_supervisor_unclean_stop",
                    pid=supervisor_pid,
                    grace_s=_SUPERVISOR_STOP_GRACE,
                    msg="the supervisor did not exit within the grace; hard-killing it",
                )
                hard_kill_pid(supervisor_pid, platform=platform)
                # SIGKILL and TerminateProcess both return before the process
                # has left the table: a stop is done when it HAS exited.
                lease_stubborn.extend(wait_for_exit([supervisor_pid]))
            if supervisor_pid not in lease_stubborn:
                # The exit is confirmed. A supervisor that exited cleanly has
                # already relinquished (this is then a no-op); one that was
                # hard-killed never got to, and its lease is still TTL-fresh,
                # so status said "live" and the next start logged a dead-lease
                # reclaim (RDR-224 guide walk, nexus-f9bgu). Release it here.
                reclaim_lease_if_dead_owner(
                    registry, record, budget=_STOP_ELECTION_BUDGET,
                )
            signalled.append(supervisor_pid)
        elif isinstance(pid_to_signal, int) and pid_to_signal > 0 and not lease_from_other_pid_namespace(record):
            source = "lease"
            if (platform if platform is not None else sys.platform) == "win32":
                # No process group to signal there. CTRL_BREAK through the
                # target's console, confirmed by exit, hard kill as the
                # fallback, a cross-session target refused (nexus-f9bgu.17).
                send = request_graceful_stop(
                    pid_to_signal, platform=platform, console_api=console_api,
                )
                if send.refused:
                    _log.warning(
                        "storage_service_stop_refused_other_session",
                        pid=pid_to_signal,
                        target_session=send.target_session,
                        own_session=send.own_session,
                    )
                    return StopOutcome(
                        pids=(),
                        stubborn=(pid_to_signal,),
                        source="refused",
                        lease_seen=True,
                        sweep_verified=False,
                        refused=(send,),
                    )
                engine_deadline = time.monotonic() + _GRACEFUL_STOP_TIMEOUT
                while time.monotonic() < engine_deadline:
                    if not _pid_is_running(pid_to_signal):
                        break
                    time.sleep(0.1)
                if _pid_is_running(pid_to_signal):
                    _log.warning(
                        "storage_service_engine_unclean_stop",
                        pid=pid_to_signal,
                        grace_s=_GRACEFUL_STOP_TIMEOUT,
                        via="hard_kill",
                    )
                    hard_kill_pid(pid_to_signal, platform=platform)
                    lease_stubborn.extend(wait_for_exit([pid_to_signal]))
            else:
                from nexus.daemon.service_registry import holder_identity  # noqa: PLC0415 — deferred import — stop path only
                from nexus.util.process_group import safe_killpg  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

                # nexus-dyfsw, nexus-f3yqd: a legacy lease's endpoint pid may have been
                # reused. Its group is signalled only when its live command line reads as
                # this directory's stack. Not signalled otherwise; the stale lease is still
                # released below, and the sweep after it still stops the real stack.
                # Releasing differs from stop_tier_holders, which keeps an unreadable
                # holder's record, on purpose: on Linux a running process of this user
                # reads its own cmdline except mid-execve, so one that stays unreadable is
                # not ours. Elsewhere the read can fail for a real one too (macOS reads it
                # through a bounded process listing), and the pid is named either way.
                identity = holder_identity(
                    pid_to_signal, is_ours=storage_service_stack_matcher(config_dir, platform=platform),
                    platform=platform,
                )
                if identity == "ours":
                    safe_killpg(pid_to_signal, signal.SIGTERM)
                else:
                    if identity == "foreign":
                        _log.warning("storage_service_stop_endpoint_pid_not_ours", pid=pid_to_signal)
                    elif _pid_is_running(pid_to_signal):
                        _log.warning("storage_service_stop_endpoint_pid_unreadable", pid=pid_to_signal)
                        lease_unreadable.append(pid_to_signal)
                    pid_to_signal = None
            # Clean up the lease record. Bounded (nexus-cd1k0 review round 3
            # finding 6): this is the OUTER ``stop_storage_service`` caller
            # (e.g. the CLI's ``nx daemon service stop``) doing its own
            # cleanup on a legacy lease with no ``supervisor_pid`` payload —
            # an unbounded flock wait here would hang THAT caller, not just
            # a supervisor process, so it gets the same budget.
            with contextlib.suppress(Exception):
                registry.relinquish(record, budget=_STOP_ELECTION_BUDGET)
            if pid_to_signal is not None:
                _log.info("storage_service_stopped", pid=pid_to_signal)
                signalled.append(pid_to_signal)

    # Phase 2/3: consult the process table. Runs even after a lease-based
    # signal above (tree-signalling requirement — the engine child can
    # survive the supervisor's own SIGTERM), and is the ONLY signal source
    # on a lease MISS (a miss proves nothing about liveness, nexus-oyo2g).
    matcher = storage_service_stack_matcher(config_dir)
    sweep = sweep_matching_processes(
        matcher,
        exclude_pid=os.getpid(),
        grace_s=_GRACEFUL_STOP_TIMEOUT,
        # nexus-oacd3: a flagless start names no directory; it is stopped
        # only when its own environment says it serves *config_dir*.
        member_check=storage_service_member_check(config_dir, platform=platform),
    )

    if not sweep.available:
        _log.warning(
            "storage_service_stop_process_table_unavailable", error=sweep.error
        )
        if not signalled:
            _log.info(
                "storage_service_stop_noop",
                reason="process_table_unavailable",
                lease_seen=lease_seen,
            )
            return StopOutcome(
                pids=(),
                stubborn=(),
                source="process_table_unavailable",
                lease_seen=lease_seen,
                sweep_verified=False,
                unreadable=tuple(lease_unreadable),
            )
        return StopOutcome(
            pids=tuple(signalled),
            stubborn=tuple(lease_stubborn),
            source=source,
            lease_seen=lease_seen,
            sweep_verified=False,
            unreadable=tuple(lease_unreadable),
        )

    if sweep.unreadable:
        # nexus-oacd3: left alone because its directory could not be
        # established; the stop must not read as "already stopped, verified".
        _log.warning(
            "storage_service_stop_flagless_unreadable",
            pids=list(sweep.unreadable),
            config_dir=str(config_dir),
        )
    sweep_verified = not sweep.unreadable
    # A lease pid the sweep went on to stop, or one that has exited since, is no longer unidentified.
    lease_unreadable = [p for p in lease_unreadable if p not in sweep.pids and _pid_is_running(p)]
    unreadable = tuple(dict.fromkeys([*lease_unreadable, *sweep.unreadable]))

    # Captured BEFORE the sweep extends `signalled`, so the log reason below
    # can distinguish "the lease produced nothing to signal, the sweep is
    # doing all the work" from "the lease already signalled something and
    # this sweep is only tree-completion" — a lease-miss-shaped case can
    # still have lease_seen=True (a malformed/legacy record was found but
    # had no usable pid; nexus-oyo2g review finding 2).
    had_lease_signal = bool(signalled)

    if sweep.refused:
        # Windows, another session: left alone, reported (nexus-f9bgu.17).
        _log.warning(
            "storage_service_stop_refused_other_session",
            pids=[r.pid for r in sweep.refused],
        )

    if sweep.pids:
        if not had_lease_signal:
            source = "process_table"
        if had_lease_signal:
            sweep_reason = "tree_completion"
        elif lease_seen:
            sweep_reason = "lease_present_but_unusable"
        else:
            sweep_reason = "lease_confirmed_absent"
        _log.info(
            "storage_service_stop_process_table_sweep",
            pids=list(sweep.pids),
            stubborn=list(sweep.stubborn),
            reason=sweep_reason,
        )
        if sweep.stubborn:
            _log.warning(
                "storage_service_stop_stubborn_survivors",
                pids=list(sweep.stubborn),
            )
        refused_pids = {r.pid for r in sweep.refused}
        signalled.extend(
            p for p in sweep.pids if p not in signalled and p not in refused_pids
        )

    if sweep.refused and not signalled:
        return StopOutcome(
            pids=(),
            stubborn=sweep.stubborn,
            source="refused",
            lease_seen=lease_seen,
            sweep_verified=sweep_verified,
            refused=sweep.refused,
            unreadable=unreadable,
            unsignalled=sweep.unsignalled,
        )

    if not signalled:
        _log.info(
            "storage_service_stop_noop",
            reason="lease_present_but_unusable_no_processes"
            if lease_seen
            else "no_live_lease_no_processes",
            lease_seen=lease_seen,
        )
        return StopOutcome(
            pids=(),
            stubborn=(),
            source="none",
            lease_seen=lease_seen,
            sweep_verified=sweep_verified,
            unreadable=unreadable,
            unsignalled=sweep.unsignalled,
        )

    return StopOutcome(
        pids=tuple(signalled),
        stubborn=tuple(dict.fromkeys([*lease_stubborn, *sweep.stubborn])),
        source=source,
        lease_seen=lease_seen,
        sweep_verified=sweep_verified,
        refused=sweep.refused,
        unreadable=unreadable,
        unsignalled=sweep.unsignalled,
    )
