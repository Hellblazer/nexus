# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-149: cross-tier lifecycle conformance suite.

The load-bearing artifact for the whole RDR-149 arc. ONE parameterized
lifecycle property battery run against all THREE tiers. Each tier's harness
drives that tier's REAL publish / discover / reap path. The battery was a
living spec across the migration: as each tier moved onto the leased
registry (T2 P2, T3 P3, T1 P4) its harness repointed at the migrated path
and its red cells flipped green. Post-migration (P5/P6) all three tiers ride
the one primitive (``daemon/service_registry.py``); this suite is the
standing conformance guard that keeps them there.

Identity is a server-unique owner token and liveness is lease freshness
(TTL on a wall-clock heartbeat) for every tier now: ungraceful death = the
owner stops heartbeating and the lease ages out (no pid is consulted, giving
pid-reuse immunity). The harness vocabulary historically abstracted a
pid-based model for the then-un-migrated tiers; that model is gone from
production, retained here only as the conformance contract every tier meets.

The harness vocabulary (``simulate_ungraceful_death`` / ``advance_to_reap``
/ ``self_heal_tick`` / ``stale_reassert``) abstracts the lifecycle events so
one test body asserts the same property for every tier.

Red-first contract (CA-1), now discharged. The matrix originally reproduced
the two filed defects as strict-xfail failures against the un-migrated code:

- GH #1114 (T1 lost-addr, no self-heal)  -> ``self_heal`` was a T1 GAP.
- GH #1112 (T3 stale after upgrade)      -> ``version_cycle`` was a T3 GAP.

Both are now fixed structurally (the cells are ``pass``); the non-vacuity
guard (``TestMatrixIsNotVacuous``) flipped from "reproduces the bug" to
"asserts the fix landed" (``test_1114_t1_self_heal_fixed_structurally`` /
``test_1112_t3_version_cycle_fixed_structurally``). The one remaining
documented non-pass is ``version_cycle[t1]`` (N/A: T1 is MCP-lifespan-owned,
cycled by an MCP restart, not an in-process cycle).

Encoding: broken cells were ``xfail(strict=True)`` so an unexpected pass
turned the suite RED and forced the migrating phase to flip the stale cell
(the red-first -> green ratchet). GAP cells name an issue + the phase that
closed them; SPEC cells are forward properties of the leased primitive. All
three tiers now ride the primitive, so every lease property passes for every
tier (the ratchet is complete).

Flakiness control (RDR-140 convention): the unit battery is in-process,
record-level, with injected liveness + a fixed clock; ``port=0`` and a
single event loop for the one live-daemon self-heal proof, which is
``integration``-marked.
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import http.server
import inspect
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Optional
from unittest.mock import patch

import pytest

from nexus import session as _sess
from nexus.daemon import service_registry as sr
from nexus.daemon import storage_service_daemon as ssd
from nexus.daemon.service_registry import (
    _WINDOWS_SHARING_RETRY_BUDGET_S,
    LeaseRecord,
    ServiceRegistry,
    ServiceSupervisor,
    hard_kill_pid,
    pid_alive,
    pid_running,
    process_state,
    request_graceful_stop,
    service_identity,
    stop_tier_holders,
    sweep_matching_processes,
    terminate_pids,
    ttl_for_tier,
    wait_for_exit,
)
from nexus.util.process_group import KILL_SIGNAL
from nexus.util.win_console import ConsoleBreakResult
from tests._child_encoding import PYTHON_CHILD_ENCODING
from tests._child_process import NEVER_ALIVE_PID, kill_if_identity
from tests._module_seam import patch_in, patch_time
from tests._settle import settle
from tests.daemon._children import CHILD_PYTHON, spawn_sleeper

# RDR-224 (nexus-f9bgu.19): this suite runs on native Windows too. The three
# places it used to assume POSIX are named once here so each platform branch is
# visible and counted (``TestWindowsRunIsNotVacuous``).
_WIN = sys.platform == "win32"

#: ``Popen.wait()`` result of a process taken down by ``KILL_SIGNAL``: the
#: negated signal on POSIX, the ``TerminateProcess`` exit code (the signal
#: number itself) on Windows.
_KILLED_RC = KILL_SIGNAL if _WIN else -KILL_SIGNAL

#: A child that takes neither the POSIX stop (SIGTERM) nor the Windows one
#: (CTRL_BREAK, SIGBREAK), so a ladder test reaches the hard kill on both.
_IGNORE_STOP_SIGNALS = (
    "import signal,time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "signal.signal(getattr(signal, 'SIGBREAK', signal.SIGTERM), signal.SIG_IGN)\n"
)

#: Spawn kwargs that give a child its own console process group on Windows, as
#: the production spawns do (supervisor and engine are both
#: ``CREATE_NEW_PROCESS_GROUP``). A child sharing the test run's group takes a
#: real ``CTRL_BREAK`` aimed at it AND the pytest process: measured on
#: qwentescence, a bare ``terminate_pids`` here ended the run with exit code
#: 0xC000013A before the next test (nexus-f9bgu.19).
_OWN_GROUP: dict[str, Any] = (
    {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if _WIN else {}  # type: ignore[attr-defined]
)

#: Tests that cannot run on native Windows, by name, each with its reason on the
#: marker. ``TestWindowsRunIsNotVacuous`` pins this set against the markers
#: actually applied, so a new Windows skip must be declared here AND counted.
_POSIX_ONLY: dict[str, str] = {}


def _posix_only(reason: str):
    """Skip on native Windows. Registers the test in ``_POSIX_ONLY``."""

    def deco(fn):
        _POSIX_ONLY[fn.__qualname__] = reason
        return pytest.mark.skipif(_WIN, reason=reason)(fn)

    return deco


#: Windows-only tests (real Win32 behaviour no injection can stand in for).
_WINDOWS_ONLY: dict[str, str] = {}


def _windows_only(reason: str):
    def deco(fn):
        _WINDOWS_ONLY[fn.__qualname__] = reason
        return pytest.mark.skipif(not _WIN, reason=reason)(fn)

    return deco


# "t2" removed (nexus-i711w Stage 2 sub-stage B): the T2 daemon is retired, so
# its row proved lease semantics for a tier nothing publishes. This is a
# DELIBERATE reduction of a cross-tier battery, not bookkeeping.
#
# "t3" removed the same way (nexus-pmag3, 2026-08-07). DETERMINATION: PHANTOM
# TIER, not deliberate generic-harness coverage — reading (a), not (b). The
# Chroma-serving T3 daemon that published ``ServiceRegistry(tier="t3", ...)``
# (verified in git history: ``daemon/t3_daemon.py`` before its RDR-155 P4b
# deletion) is gone; ``grep -rn 'tier="t3"' src/`` returns zero production
# hits, and ``TIER_TTLS`` (``service_registry.py``) carries no "t3" override —
# the tier falls back to ``DEFAULT_TTL`` for want of anyone real to tune it
# for. T3RecordHarness was proving lease semantics for a tier nothing
# publishes, identically to t2's case above, not exercising the primitive
# under a name a future tier might reuse — the primitive's generic behavior
# is already proven by storage_service and aspect_worker, both real.
#
# "t1" removed the same way (nexus-8zfwv, 2026-08-07). PHANTOM TIER, same
# determination as t2/t3: T1LeasePublisher (the ``ServiceRegistry(tier="t1",
# ...)`` publisher T1RecordHarness drove) was deleted at ff744321 — nothing
# in production publishes the ``t1_addr.*`` lease format this primitive
# instance served any more. T1's live cross-process "session has a live T1
# scope" signal moved to a different mechanism entirely: the lease file
# ``nexus.db.t1.publish_t1_session_lease`` writes at
# ``t1_session_lease.<session_id>`` (JSON ``{token, expires_at}``, no
# ServiceRegistry involved). That mechanism is conformance-tested in
# ``tests/db/test_t1_cli_dedicated_session.py``, not here — it never rode
# this primitive, so it has no cell to occupy. The generic
# publish/discover/reap/fence properties this suite proves remain covered by
# storage_service and aspect_worker, both real.
TIERS = ("storage_service", "aspect_worker")

# Synthetic owner pids, never real live processes; liveness is injected.
_OWNER_PID = 970001
_SIBLING_PID = 970002
_REUSED_PID = 970003


# ---------------------------------------------------------------------------
# Injected liveness (T1/T3 pid model) + fixed clock (T2 lease model)
# ---------------------------------------------------------------------------


class _AliveSet:
    """Controllable process-liveness oracle for the pid-based tiers.

    ``os.kill(pid, 0)`` (the T3 validator probe) and
    ``session._is_pid_alive`` (the T1 sweep probe) are redirected here so
    ungraceful death and pid reuse are deterministic without spawning
    processes. Pids not managed here delegate to the real probe.
    """

    def __init__(self) -> None:
        self._alive: set[int] = set()
        self._dead: set[int] = set()

    def mark_alive(self, pid: int) -> None:
        self._alive.add(pid)
        self._dead.discard(pid)

    def mark_dead(self, pid: int) -> None:
        self._dead.add(pid)
        self._alive.discard(pid)

    def is_alive(self, pid: int) -> bool:
        if pid in self._alive:
            return True
        if pid in self._dead:
            return False
        return _real_is_pid_alive(pid)

    def fake_os_kill(self, pid: int, sig: int) -> None:
        if sig != 0:
            raise AssertionError(f"unexpected real signal {sig} to managed pid {pid}")
        if pid in self._alive:
            return
        if pid in self._dead:
            raise ProcessLookupError(pid)
        _real_os_kill(pid, sig)


_real_os_kill = os.kill
_real_is_pid_alive = _sess._is_pid_alive


class _FakeClock:
    """Fixed, advanceable wall-clock surrogate (mirrors P1 / fairness)."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


# ---------------------------------------------------------------------------
# Tier harnesses: a uniform, liveness-model-agnostic vocabulary over each
# tier's REAL lifecycle path. ``owner`` is an integer owner id (a pid for
# the pid-based tiers; an owner-token seed for T2).
# ---------------------------------------------------------------------------


class RecordHarness:
    tier: str
    scope: str  # "uid" (one per user) | "session" (one per session-id) | "tenant" (one per tenant)
    has_self_heal: bool
    has_version_cycle: bool
    has_dead_owner_heal: bool

    def __init__(self, config_dir: Path, alive: _AliveSet, clock: _FakeClock) -> None:
        self._cd = config_dir
        self._alive = alive
        self._clock = clock

    def publish(self, owner: int = _OWNER_PID) -> None:
        raise NotImplementedError

    def discover(self, owner: int = _OWNER_PID) -> Optional[dict[str, Any]]:
        raise NotImplementedError

    def current_generation(self, owner: int = _OWNER_PID) -> Optional[int]:
        rec = self.discover(owner)
        if rec is None:
            return None
        gen = rec.get("generation")
        return gen if isinstance(gen, int) else None

    def simulate_ungraceful_death(self, owner: int = _OWNER_PID) -> None:
        """The owner dies with no cleanup (SIGKILL / OOM): no record removal,
        no graceful relinquish."""
        raise NotImplementedError

    def advance_to_reap(self) -> None:
        """Advance whatever the tier needs so a dead owner becomes reapable.
        A no-op for pid tiers (death is observable immediately); a TTL
        advance for the lease tier."""
        raise NotImplementedError

    def reap(self) -> None:
        raise NotImplementedError

    def external_delete(self, owner: int = _OWNER_PID) -> None:
        raise NotImplementedError

    def self_heal_tick(self, owner: int = _OWNER_PID) -> None:
        """Run ONE self-heal tick using the tier's real re-assert path; a
        genuine no-op for tiers that have none (T1, T3)."""
        raise NotImplementedError

    def stale_reassert(self, owner: int) -> None:
        """A stale owner attempts to re-assert its record. A fenced tier
        rejects it; an unfenced tier lets it through (the failure mode)."""
        raise NotImplementedError

    def owners_in_scope(self, session_id: str) -> int:
        raise NotImplementedError

    def dead_owner_lease_is_reclaimed(self, owner: int = _OWNER_PID) -> bool:
        """Publish ``owner``'s lease with a genuinely dead pid in its
        ``supervisor_pid`` payload, then call the shared
        ``reclaim_lease_if_dead_owner`` against the real registry and
        confirm the stale record no longer resolves (nexus-cd1k0.17,
        AGENTS.md's self-heal rule). Only meaningful for a tier whose
        ``has_dead_owner_heal`` is True; a GAP tier's test never reaches
        this call (``_maybe_xfail`` stops it first)."""
        raise NotImplementedError

    def assert_fenced_owner_stops_and_cleans_up(self) -> None:
        """Drive the tier's REAL run loop (not a shared predicate) through
        one full fenced-stand-down and assert on the outcome (nexus-cd1k0's
        review round 2, finding 1): the loop exits within one tick, the
        owner's own child/worker is torn down, and a co-existing foreign
        owner's state is untouched.

        Deliberately NOT implemented in ``_LeaseHarness`` — each concrete
        tier has genuinely different real-loop machinery (storage_service:
        ``_supervise_until_stopped`` returning an int; aspect_worker: a
        threaded ``_heartbeat_loop`` setting an Event), and AGENTS.md's
        "no per-tier lifecycle copy" gate is about the FENCING MECHANISM
        (unified: ``ServiceSupervisor.fenced`` / ``heartbeat_tick``), not
        about every tier's run-loop SHAPE being identical — the shape is
        tier-specific exactly like ``owns_process`` is (see
        ``service_registry.SupervisedResource``'s own docstring). A tier
        that stops honouring the must-stop-when-fenced contract, whether it
        goes through the shared ``fenced_exit_code()`` helper (storage) or
        its own inline check (aspect_worker), fails HERE."""
        raise NotImplementedError

    def assert_orphaned_dir_stands_down(self) -> None:
        """Delete the lease directory under a running owner and assert its REAL
        run loop requests its own stop within a few ticks, that its stop does
        not re-create the directory, and that nothing is written back
        (nexus-wl9pk). Tier-specific for the same reason as the fenced check:
        each tier's run loop has its own shape; the MECHANISM is the shared
        ``ServiceSupervisor(stand_down_when_dir_gone=True).orphaned``."""
        raise NotImplementedError


class _LeaseHarness(RecordHarness):
    """Shared harness for tiers migrated onto the leased registry (T2 in P2,
    T3 in P3). Drives the SAME ``ServiceRegistry`` + ``ServiceSupervisor``
    the migrated daemon uses, with the injected clock, so the lease
    semantics (generation, fencing, TTL liveness, pid-reuse immunity,
    supervisor self-heal) are exercised exactly as in production."""

    scope = "uid"
    has_self_heal = True
    has_version_cycle = True
    has_dead_owner_heal = True
    _REGISTRY_TIER: str = ""

    def __init__(self, config_dir: Path, alive: _AliveSet, clock: _FakeClock) -> None:
        super().__init__(config_dir, alive, clock)
        # nexus-lz3f2: each tier rides its REAL per-tier TTL (storage_service=15s,
        # t2/t3=3s default) so the conformance battery's reap/self-heal timing
        # reflects production for every tier, not a hardcoded 3s.
        self._tier_ttl = ttl_for_tier(self._REGISTRY_TIER)
        self._registry = ServiceRegistry(
            dir=config_dir, tier=self._REGISTRY_TIER, clock=clock,
            ttl=self._tier_ttl, heartbeat_interval=1.0,
        )
        self._scope = service_identity()
        # One ServiceSupervisor per owner, exactly as the migrated daemon
        # uses it (publish_once + heartbeat_tick) — so the unit battery
        # exercises the real daemon dispatch path, including the fenced-flag
        # guard, not just ServiceRegistry in isolation.
        self._supervisors: dict[int, ServiceSupervisor] = {}

    def publish(self, owner: int = _OWNER_PID) -> None:
        sup = ServiceSupervisor(
            self._registry,
            self._scope,
            version="1.0.0",
            endpoint_provider=lambda o=owner: {"pid": o, "host": "127.0.0.1", "port": 0},
            owner_token=f"tok-{owner}",
        )
        sup.publish_once()
        self._supervisors[owner] = sup

    def discover(self, owner: int = _OWNER_PID) -> Optional[dict[str, Any]]:
        rec = self._registry.discover(self._scope)
        if rec is None:
            return None
        return {
            "pid": rec.endpoint.get("pid"),
            "owner": rec.endpoint.get("pid"),
            "generation": rec.generation,
            "owner_token": rec.owner_token,
        }

    def simulate_ungraceful_death(self, owner: int = _OWNER_PID) -> None:
        # The owner stops heartbeating; nothing else changes. The lease ages
        # out on its own (advance_to_reap). No pid is consulted.
        self._supervisors.pop(owner, None)

    def advance_to_reap(self) -> None:
        self._clock.advance(self._tier_ttl + 0.1)  # past this tier's TTL

    def reap(self) -> None:
        self._registry.discover(self._scope)  # discovery reaps an expired lease

    def external_delete(self, owner: int = _OWNER_PID) -> None:
        self._registry._record_path(self._scope).unlink(missing_ok=True)

    def self_heal_tick(self, owner: int = _OWNER_PID) -> None:
        sup = self._supervisors.get(owner)
        if sup is not None:
            sup.heartbeat_tick()  # re-stamps; self-heals a lost record

    def stale_reassert(self, owner: int) -> None:
        sup = self._supervisors.get(owner)
        if sup is not None:
            sup.heartbeat_tick()  # fenced: sets sup.fenced, writes nothing

    def owners_in_scope(self, session_id: str) -> int:
        return 1 if self.discover() is not None else 0

    def dead_owner_lease_is_reclaimed(self, owner: int = _OWNER_PID) -> bool:
        from nexus.daemon.service_registry import reclaim_lease_if_dead_owner

        dead = subprocess.Popen([sys.executable, "-c", "pass"])  # noqa: S603 — fixed argv, a genuinely dead pid
        dead.wait()
        sup = ServiceSupervisor(
            self._registry, self._scope, version="1.0.0",
            endpoint_provider=lambda o=owner: {"pid": o, "host": "127.0.0.1", "port": 0},
            owner_token=f"tok-dead-{owner}",
            payload={"supervisor_pid": dead.pid},
        )
        record = sup.publish_once()
        reclaimed = reclaim_lease_if_dead_owner(self._registry, record)
        return reclaimed and self._registry.discover(self._scope) is None

    # NO fenced_owner_run_loop_would_stop / assert_fenced_owner_stops_and_cleans_up
    # here (nexus-cd1k0 review round 2): a shared shortcut through
    # fenced_exit_code() alone drove neither tier's REAL run loop, so it
    # could not fail if a tier stopped honouring the contract. Each
    # concrete subclass below now implements it against its own real
    # production machinery instead.


# NO T3RecordHarness: RDR-149 P3 migrated the T3-daemon lease onto this same
# primitive, but the T3 daemon itself retired at RDR-155 P4b (nexus-pmag3,
# 2026-08-07) — see TIERS' comment above for the phantom-tier determination.
#
# NO T1RecordHarness: RDR-149 P4 migrated T1 onto this same primitive via
# T1LeasePublisher; nexus-yfh5x then refactored the harness onto the shared
# _LeaseHarness after that publisher retired as dead production code. Both
# were an intermediate state -- T1 has since retired from this primitive
# ENTIRELY (nexus-8zfwv, 2026-08-07, see TIERS' comment above): its live
# lease mechanism (nexus.db.t1.publish_t1_session_lease /
# t1_session_lease.<session_id>) never touches ServiceRegistry, so there is
# no publish/discover/reap path left for a harness to drive here.

class StorageServiceRecordHarness(_LeaseHarness):
    """RDR-149 P5.1 (nexus-gmiaf.30): storage_service rides the leased registry,
    supervised by StorageServiceSupervisor. Identical lease semantics to the
    retired T3-daemon tier (uid-scoped, uid-scoped external-process supervisor,
    version-cycled by _cycle_storage_service_to_current). The scope key is
    service_identity(); the registry tier prefix is "storage_service"; addr file
    = storage_service_addr.<uid>.
    """

    tier = "storage_service"
    _REGISTRY_TIER = "storage_service"

    def assert_fenced_owner_stops_and_cleans_up(self) -> None:
        """Real ``_supervise_until_stopped`` loop, a real engine-child
        subprocess, a real successor lease at a strictly higher generation
        — the actual production run loop, not the shared predicate alone."""
        import threading

        from nexus.daemon import storage_service_daemon as ssd

        scope = self._scope
        sup = object.__new__(ssd.StorageServiceSupervisor)
        sup._config_dir = self._cd
        sup._svc_log_name = "x"
        sup._scope = scope
        sup._consecutive_unhealthy_heartbeats = 0
        sup._service_port = 1
        sup._pg_port = 1

        # The stand-in engine must be UP before the loop runs, and must be the
        # process that sleeps. On Windows the venv ``python.exe`` is a launcher that
        # swallows a CTRL_BREAK and spawns the real interpreter as its child, and
        # a break sent before that child is attached to the console reaches nobody:
        # the loop's first tick fenced and stopped the engine within milliseconds,
        # the break missed, and the stop waited the whole 5 s grace before its
        # Job Object kill ("took 5.02s", measured on qwentescence, reproducible
        # under ``pytest -q``, which starts the test sooner than ``-v``). The
        # production engine is only stopped after its readiness probe passed, so
        # the test waits for the same fact: the child has run its first line.
        ready = self._cd.parent / "engine-stand-in.ready"  # beside the config dir, not in it
        engine = subprocess.Popen(  # noqa: S603 — fixed argv, the launcher-free interpreter
            [
                CHILD_PYTHON, "-c",
                "import sys, time; open(sys.argv[1], 'w').close(); time.sleep(60)",
                str(ready),
            ],
            start_new_session=True,
            **_OWN_GROUP,  # the supervisor's stop sends a REAL CTRL_BREAK on Windows
        )
        settle(lambda: not ready.exists() and f"no {ready.name}", 30.0, what="the stand-in engine's start")
        sup._proc = engine
        owner_registry = ServiceRegistry(dir=self._cd, tier=self._REGISTRY_TIER, clock=self._clock)
        sup._registry = owner_registry
        sup._supervisor = ServiceSupervisor(
            owner_registry, scope, version="1",
            endpoint_provider=lambda: {"pid": engine.pid}, payload={"supervisor_pid": os.getpid()},
        )
        sup._supervisor.publish_once()

        # A genuine successor republishes at a strictly higher generation.
        successor_registry = ServiceRegistry(dir=self._cd, tier=self._REGISTRY_TIER, clock=self._clock)
        successor = ServiceSupervisor(
            successor_registry, scope, version="1",
            endpoint_provider=lambda: {"pid": 999999, "host": "127.0.0.1", "port": 0},
        )
        successor.publish_once()
        lease_path = self._cd / f"storage_service_addr.{scope}"
        successor_bytes_before = lease_path.read_bytes()

        stop_requested = threading.Event()
        with patch.object(sup, "start", lambda **_k: None), \
             patch.object(ssd.StorageServiceSupervisor, "_probe_service_health", return_value=ssd.HealthProbe.OK), \
             patch.object(ssd.StorageServiceSupervisor, "_pg_reachable", return_value=True):
            t0 = time.monotonic()
            exit_code = ssd._supervise_until_stopped(sup, stop_requested, lambda: None)
            elapsed = time.monotonic() - t0

        assert exit_code == 0, f"a fenced owner's run loop must exit 0, not {exit_code}"
        assert elapsed < 5.0, f"the loop must exit within roughly one tick, took {elapsed:.2f}s"

        try:
            rc = engine.wait(timeout=5)
        except subprocess.TimeoutExpired:
            engine.kill()
            raise AssertionError("the fenced owner's engine child was not reaped")
        assert rc is not None

        assert lease_path.read_bytes() == successor_bytes_before, (
            "a fenced owner's stand-down must not touch the successor's lease"
        )


class AspectWorkerRecordHarness(_LeaseHarness):
    """RDR-173 P1 (nexus-plzhp): the aspect-worker rides the SAME leased registry
    as storage_service (and, historically, the now-retired T2/T3 daemons) —
    one more leased tier, not a bespoke daemon. Real scope is per-tenant
    (per-host would need BYPASSRLS, forbidden by RDR-152); the lifecycle
    mechanics exercised here (reap / fence / self-heal) are key-agnostic, so
    the harness reuses the uid scope key — the per-tenant keying itself is
    pinned by tests/daemon/test_aspect_worker_daemon.py. Unlike
    storage_service there is no in-process version-cycle: an upgrade
    re-spawns the daemon from the (upgraded) enqueue hook and the new
    generation fences the old, so version_cycle is a documented N/A (like
    T1), not a wired cycle_to_current."""

    tier = "aspect_worker"
    scope = "tenant"
    _REGISTRY_TIER = "aspect_worker"
    has_version_cycle = False
    # nexus-cd1k0.17 review round 2, finding 2: aspect_worker's OWN spawn
    # path (ensure_aspect_worker_daemon) has no equivalent inline
    # dead-owner check to generalise into reclaim_lease_if_dead_owner --
    # a different spawn shape (per-tenant, spawn-if-absent from the
    # enqueue hook) with nothing analogous to storage_service's
    # foreground-unit-vs-CLI-client duplication this bead fixed. A GAP,
    # not a silent omission (AGENTS.md).
    has_dead_owner_heal = False

    def assert_fenced_owner_stops_and_cleans_up(self) -> None:
        """Two REAL AspectWorkerDaemon instances sharing a tenant, driven
        through their OWN threaded ``_heartbeat_loop`` (started via
        ``.start()``, not a bare ``ServiceSupervisor``) — the inline
        must-stop-when-fenced check (aspect_worker_daemon.py's own
        ``_heartbeat_loop``, not the shared ``fenced_exit_code()`` helper
        storage_service uses; AGENTS.md's shared-fencing-MECHANISM gate is
        satisfied either way, see the base method's docstring)."""
        import threading

        from nexus.daemon import aspect_worker_daemon as awd

        tenant = f"tenant-fence-{id(self)}"
        stopped: dict[str, bool] = {"A": False, "B": False}

        class _FakeWorker:
            def __init__(self, name: str) -> None:
                self._name = name

            def start(self) -> None:
                pass

            def stop(self, timeout: float = 0) -> None:
                stopped[self._name] = True

        a = awd.AspectWorkerDaemon(
            config_dir=self._cd, tenant=tenant, clock=self._clock,
            worker_factory=lambda: _FakeWorker("A"),
            heartbeat_interval=0.05,
        )
        b = awd.AspectWorkerDaemon(
            config_dir=self._cd, tenant=tenant, clock=self._clock,
            worker_factory=lambda: _FakeWorker("B"),
            heartbeat_interval=0.05,
        )
        a.start()
        b.start()
        try:
            settle(lambda: not a.is_fenced() and "A not fenced", 5.0, what="A's fencing by B (higher generation)")

            # The loop exits within one tick: _heartbeat_loop's own
            # must-stop-when-fenced check sets self._stop, independent of
            # anyone calling .stop() -- this is the ACTUAL production
            # decision, not a proxy.
            settle(
                lambda: not a._stop.is_set() and "A's stop not requested", 2.0,
                what="the fenced owner's own stop request",
            )
            assert not b.is_fenced(), "the successor must never be fenced by its own predecessor's fencing"

            # "The child is reaped": A's own worker is torn down by a real
            # .stop() call, exactly as run_aspect_worker_daemon's own
            # finally-block would do next.
            a.stop()
            assert stopped["A"] is True, "the fenced owner's worker must be stopped"

            # Foreign state untouched: B is still live, still unfenced,
            # and its own worker is untouched by A's teardown.
            assert not b.is_fenced()
            assert stopped["B"] is False
        finally:
            b.stop()

    def assert_orphaned_dir_stands_down(self) -> None:
        import shutil

        from nexus.daemon import aspect_worker_daemon as awd

        class _FakeWorker:
            def start(self) -> None:
                pass

            def stop(self, timeout: float = 0) -> None:
                pass

        daemon = awd.AspectWorkerDaemon(
            config_dir=self._cd, tenant=f"tenant-orphan-{id(self)}", clock=self._clock,
            worker_factory=_FakeWorker,
            heartbeat_interval=0.05,
        )
        daemon.start()
        try:
            assert not daemon._stop.is_set()
            shutil.rmtree(self._cd)
            settle(
                lambda: not daemon._stop.is_set() and "stop not requested", 5.0,
                what="the stop of an owner whose lease directory was removed",
            )
        finally:
            daemon.stop()
        assert not self._cd.exists(), (
            "the orphaned owner's heartbeat or stop re-created the directory it was serving"
        )


_HARNESS_CLASSES: dict[str, type[RecordHarness]] = {
    "storage_service": StorageServiceRecordHarness,
    "aspect_worker": AspectWorkerRecordHarness,
}


# ---------------------------------------------------------------------------
# The expectation matrix: the single source of truth for CA-1.
# ---------------------------------------------------------------------------

GAP = "gap"
SPEC = "spec"

EXPECTATIONS: dict[str, dict[str, Any]] = {
    "roundtrip": {"storage_service": "pass", "aspect_worker": "pass"},
    "reap_ungraceful": {"storage_service": "pass", "aspect_worker": "pass"},
    "self_heal": {
        "storage_service": "pass",  # RDR-149 P5.1: supervisor heartbeat self-heals
        "aspect_worker": "pass",  # RDR-173 P1: rides the same supervisor heartbeat
    },
    "concurrent_one_owner": {
        "storage_service": "pass",  # uid-scoped, same lease fencing as the retired T2/T3 daemons
        "aspect_worker": "pass",  # per-tenant scope converges to one owner (RDR-173 P1)
    },
    "version_cycle": {
        "storage_service": "pass",  # RDR-149 P5.1: _cycle_storage_service_to_current
        # aspect-worker is spawn-if-absent from the enqueue hook; an upgrade
        # re-spawns + generation-fences the predecessor rather than driving an
        # in-process cycle_to_current (RDR-173 P1/P2) — documented N/A, like the
        # retired T1 harness row used to be.
        "aspect_worker": (GAP, "aspect-worker upgrade = re-spawn + fence, not in-process cycle; RDR-173"),
    },
    # RDR-149 P5.1 + RDR-173 P1: both LIVE tiers ride the primitive, so their
    # lease properties pass. (T1/T2/T3 rode it too, historically; all three
    # are retired — nexus-8zfwv / nexus-i711w / nexus-pmag3 — and their
    # columns removed with them, not left as phantom rows.)
    "pid_reuse_immunity": {
        "storage_service": "pass",  # RDR-149 P5.1: lease/generation kills pid-reuse
        "aspect_worker": "pass",  # RDR-173 P1: lease/generation kills pid-reuse
    },
    "restart_higher_generation": {
        "storage_service": "pass",  # RDR-149 P5.1: generation fencing token
        "aspect_worker": "pass",  # RDR-173 P1: generation fencing token
    },
    "restart_race_fencing": {
        "storage_service": "pass",  # RDR-149 P5.1: CA-4 heartbeat-fencing arm
        "aspect_worker": "pass",  # RDR-173 P1: CA-4 heartbeat-fencing arm
    },
    "fenced_owner_stops": {
        # nexus-cd1k0.2: being fenced (StaleOwnerError) is not enough on its
        # own -- the RUN LOOP has to act on it. storage_service's loop did
        # not, and kept heartbeating a lease it no longer held while its own
        # engine ran on beside the successor's (two engines, one Postgres).
        # Fixed via the shared primitive's fenced_exit_code(); the aspect-worker
        # tier already honoured this contract (its threaded heartbeat loop
        # sets its stop Event on sup.fenced, AGENTS.md :376-380) before this
        # property existed to check it.
        "storage_service": "pass",  # nexus-cd1k0.2: _supervise_until_stopped checks fenced_exit_code
        "aspect_worker": "pass",  # RDR-173 P1: _heartbeat_loop already stands down on fenced
    },
    "orphaned_dir_stands_down": {
        # nexus-wl9pk: 24 aspect workers outlived the gate scratch dirs they were
        # spawned into, each re-creating its dir on every heartbeat. A tier's
        # run loop opts into ServiceSupervisor(stand_down_when_dir_gone=True)
        # and exits on `.orphaned`. The storage supervisor does not: its
        # engine and PostgreSQL live under the config dir and its exit-on-orphan
        # is a separate decision (it would also have to stop what it spawned).
        "storage_service": (
            GAP,
            "storage supervisor does not opt into stand_down_when_dir_gone; an orphaned "
            "supervisor would have to stop its engine and PostgreSQL too (nexus-wl9pk)",
        ),
        "aspect_worker": "pass",  # nexus-wl9pk: _heartbeat_loop stands down on supervisor.orphaned
    },
    "teardown_stops_holders": {
        # RDR-224 nexus-7xzc1: `nx uninstall` stops every recorded holder of a
        # tier and drops its records through the shared stop_tier_holders;
        # a recycled pid running something else is never signalled. The
        # aspect worker was the measured gap (it held a log file open on
        # Windows and the data dir could not be removed).
        "storage_service": "pass",
        "aspect_worker": "pass",
    },
    "detached_spawn_stable_cwd": {
        # nexus-x3m8e: a detached daemon must start in a stable cwd, never the
        # caller's -- a session worktree that is deleted under a daemon took
        # a MinerU server down (any getcwd()/abspath() in it or its libraries
        # raised FileNotFoundError; the measured call was torch._dynamo.config's
        # os.getcwd() at import) while its /health stayed 200. The helper lives in the shared
        # primitive (detached_spawn_kwargs / enter_stable_daemon_cwd); both
        # tiers' REAL spawn paths merge it in.
        "storage_service": "pass",  # commands.daemon.ensure_storage_supervisor -> _supervisor_popen_kwargs
        "aspect_worker": "pass",  # ensure_aspect_worker_daemon -> _supervisor_popen_kwargs
    },
    "fenced_start_refused": {
        # nexus-3rc7t.9: a start of what a tier's files back is refused while a
        # durable record forbids it, whether or not its writer still holds the
        # spawn lock; a start that takes the lock itself may first abandon a
        # dead writer's work. ServiceRegistry.fenced_start, used by every
        # PostgreSQL starter.
        "storage_service": "pass",
        "aspect_worker": (SPEC, "holds no PostgreSQL files and takes no spawn lock"),
    },
    "dead_owner_lease_reclaimed": {
        # nexus-cd1k0.17: a TTL-fresh lease held by a DEAD supervisor_pid
        # (hard crash) must be reclaimed, not honored as live, so a
        # respawn can happen instead of the stack staying down until the
        # TTL ages the dead lease out on its own. storage_service's TWO
        # call sites (commands/daemon.py.ensure_storage_supervisor and
        # storage_service_daemon._start_locked) both use the shared
        # reclaim_lease_if_dead_owner. aspect_worker's own spawn path
        # (ensure_aspect_worker_daemon) has no equivalent inline check to
        # generalise -- documented GAP (AGENTS.md forbids a silent
        # omission), not a silent pass.
        "storage_service": "pass",  # nexus-cd1k0.17: both call sites share reclaim_lease_if_dead_owner
        "aspect_worker": (
            GAP,
            "ensure_aspect_worker_daemon has no inline dead-owner check to generalise "
            "(different, per-tenant spawn-if-absent shape; nexus-cd1k0.17)",
        ),
    },
}


def _maybe_xfail(property_name: str, tier: str) -> None:
    cell = EXPECTATIONS[property_name][tier]
    if cell == "pass":
        return
    _kind, reason = cell
    pytest.xfail(reason)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def alive() -> _AliveSet:
    return _AliveSet()


@pytest.fixture
def clock() -> _FakeClock:
    return _FakeClock()


@pytest.fixture(autouse=True)
def _inject_liveness(monkeypatch: pytest.MonkeyPatch, alive: _AliveSet) -> None:
    # Only ONE seam now. There used to be a second
    # (`nexus.daemon.discovery.os.kill`) because discovery.py ran its own
    # os.kill liveness probes for the T2 tier; that module was deleted with the
    # daemon (nexus-i711w Stage 2 sub-stage B). ServiceRegistry does NOT call
    # os.kill directly — it goes through `nexus.session._is_pid_alive` — so
    # re-pointing the old patch at the primitive would have been decorative
    # (verified by deleting it: the suite stays green either way, which is the
    # signal that it was doing nothing).
    monkeypatch.setattr("nexus.session._is_pid_alive", alive.is_alive)


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cd = tmp_path / "cfg"
    cd.mkdir(parents=True, exist_ok=True, mode=0o700)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(cd))
    return cd


@pytest.fixture(params=TIERS)
def tier(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def harness(
    tier: str, config_dir: Path, alive: _AliveSet, clock: _FakeClock
) -> RecordHarness:
    return _HARNESS_CLASSES[tier](config_dir, alive, clock)


# ---------------------------------------------------------------------------
# The parameterized property battery
# ---------------------------------------------------------------------------


class TestLifecycleConformance:
    def test_roundtrip(self, harness: RecordHarness, tier: str) -> None:
        _maybe_xfail("roundtrip", tier)
        harness.publish()
        rec = harness.discover()
        assert rec is not None
        assert rec["owner"] == _OWNER_PID

    def test_reap_ungraceful(self, harness: RecordHarness, tier: str) -> None:
        # Owner dies with no cleanup: the record lingers but the tier's reap
        # path (pid validation, or lease TTL) must stop resolving a dead
        # owner.
        _maybe_xfail("reap_ungraceful", tier)
        harness.publish()
        assert harness.discover() is not None
        harness.simulate_ungraceful_death()
        harness.advance_to_reap()
        harness.reap()
        assert harness.discover() is None

    def test_self_heal(self, harness: RecordHarness, tier: str) -> None:
        # The record is lost while the owner is alive. A self-healing tier
        # re-asserts it within a tick; T1 (#1114) and T3 (RF-4) do not.
        _maybe_xfail("self_heal", tier)
        harness.publish()
        harness.external_delete()
        assert harness.discover() is None
        for _ in range(3):
            harness.self_heal_tick()
        assert harness.discover() is not None, "owner alive but record not self-healed"

    def test_concurrent_one_owner(self, harness: RecordHarness, tier: str) -> None:
        # Two siblings of ONE logical session race. T2/T3 (uid scope)
        # converge to one record; T1 keys on pid so the session ends up with
        # two owners.
        _maybe_xfail("concurrent_one_owner", tier)
        harness.publish(_OWNER_PID)
        harness.publish(_SIBLING_PID)
        assert harness.owners_in_scope("sess-A") == 1

    def test_version_cycle(self, harness: RecordHarness, tier: str) -> None:
        # An upgrade must be able to replace the running owner. Only T2 is
        # wired into a cycle today; T3 (#1112) and T1 are not.
        _maybe_xfail("version_cycle", tier)
        assert harness.has_version_cycle, (
            "tier is not covered by any upgrade-cycle entrypoint"
        )

    def test_pid_reuse_immunity(self, harness: RecordHarness, tier: str) -> None:
        # Owner dies; the kernel recycles its pid to an unrelated live
        # process. A pid-based liveness check FALSELY keeps the stale record;
        # a leased primitive ages it out regardless of the pid.
        _maybe_xfail("pid_reuse_immunity", tier)
        harness.publish(_REUSED_PID)
        assert harness.discover(_REUSED_PID) is not None
        harness.simulate_ungraceful_death(_REUSED_PID)
        # The recycled pid is now a live, unrelated process.
        harness._alive.mark_alive(_REUSED_PID)
        harness.advance_to_reap()
        harness.reap()
        assert harness.discover(_REUSED_PID) is None

    def test_restart_higher_generation(
        self, harness: RecordHarness, tier: str
    ) -> None:
        # A restarted owner republishes with a strictly higher monotonic
        # generation so stale predecessors are fenced. The crashed owner's
        # record persists (TTL) until the successor publishes, so the
        # generation is read and bumped, not reset.
        _maybe_xfail("restart_higher_generation", tier)
        harness.publish(_OWNER_PID)
        gen1 = harness.current_generation()
        assert gen1 == 1
        # Successor restarts while the predecessor record still exists.
        harness.publish(_SIBLING_PID)
        gen2 = harness.current_generation(_SIBLING_PID)
        assert gen2 is not None and gen2 > gen1, "restart did not fence with a higher generation"

    def test_restart_race_fencing(self, harness: RecordHarness, tier: str) -> None:
        # A slow predecessor's delayed re-assert must NOT clobber a newer,
        # higher-generation owner's record (CA-4). For the leased tier this
        # proves the heartbeat-fencing arm: a stale owner re-stamping its
        # lease is rejected (StaleOwnerError) and writes nothing. The
        # complementary guarantee — that publish can only ever INCREMENT the
        # generation, so a stale owner cannot re-publish a lower one — is a
        # structural property proven at the file level in
        # test_service_registry.py (P1). Together they are CA-4.
        _maybe_xfail("restart_race_fencing", tier)
        harness.publish(_OWNER_PID)  # predecessor
        harness.publish(_SIBLING_PID)  # successor takes over (higher generation)
        harness.stale_reassert(_OWNER_PID)  # predecessor wakes late
        rec = harness.discover()
        assert rec is not None
        assert rec["owner"] == _SIBLING_PID, "stale predecessor clobbered the record"

    def test_fenced_owner_stops(self, harness: RecordHarness, tier: str) -> None:
        # nexus-cd1k0.2, made behavioral in review round 2 (nexus-cd1k0
        # follow-up): a fenced owner's REAL run loop must stop within one
        # tick, tear down what it owns, and leave a co-existing owner's
        # state untouched -- not merely satisfy the shared fenced_exit_code()
        # predicate in isolation (that shortcut drove neither tier's actual
        # production loop, so it could not fail if a tier stopped
        # honouring the contract). Each harness drives its own tier's real
        # machinery; see assert_fenced_owner_stops_and_cleans_up's docstring.
        _maybe_xfail("fenced_owner_stops", tier)
        harness.assert_fenced_owner_stops_and_cleans_up()

    def test_orphaned_dir_stands_down(self, harness: RecordHarness, tier: str) -> None:
        # nexus-wl9pk: a lease directory deleted under a running owner stops the
        # owner (real run loop) and the stop does not bring the directory back.
        _maybe_xfail("orphaned_dir_stands_down", tier)
        harness.assert_orphaned_dir_stands_down()

    def test_dead_owner_lease_reclaimed(self, harness: RecordHarness, tier: str) -> None:
        # nexus-cd1k0.17 review round 2, finding 2: a TTL-fresh lease held
        # by a dead supervisor_pid must be reclaimed on discover, not
        # honored as live. Real dead pid (spawn + reap), the real shared
        # primitive (reclaim_lease_if_dead_owner) — a GAP tier's own
        # production spawn path never reaches this helper at all, so its
        # cell is a documented GAP, not a silent pass.
        _maybe_xfail("dead_owner_lease_reclaimed", tier)
        assert harness.has_dead_owner_heal, (
            "tier is not covered by any dead-owner-lease-heal entrypoint"
        )
        assert harness.dead_owner_lease_is_reclaimed(), (
            "a fresh lease held by a dead supervisor_pid must be reclaimed (nexus-cd1k0.17)"
        )


# NO "T1-only property (CA-3)" section: the locked RF-2 transient-key ->
# session-id re-key (TestT1SessionRekey, T1LeasePublisher, _t1_publisher)
# tested T1LeasePublisher directly. That was ``T1LeasePublisher``-only
# behavior -- no production caller ever exercised the re-key path (zero
# production construction sites) -- and was first retired down to a
# dangling cross-reference at nexus-yfh5x (T1RecordHarness refactored onto
# the shared _LeaseHarness, which never re-keys a scope in-place). T1 has
# since retired from this primitive ENTIRELY (nexus-8zfwv, 2026-08-07,
# T1LeasePublisher deleted at ff744321) -- T1 no longer rides
# ServiceRegistry at all, so there is no re-key protocol left to prove
# here, and no bare-Bash-sibling claude_pid-ancestor-matching test surface
# either (``discover_t1_by_claude_ancestor`` retired with it -- see
# daemon/t1_lease.py's deletion). T1's current lease mechanism
# (nexus.db.t1.publish_t1_session_lease, a flat {token, expires_at} JSON
# file with no transient-key re-key step and no claude-ancestor fallback)
# is conformance-tested in tests/db/test_t1_cli_dedicated_session.py.


# ---------------------------------------------------------------------------
# Non-vacuity guard (CA-1).
# ---------------------------------------------------------------------------


#: Where each tier's lease records the pid a teardown stops.
_TEARDOWN_PID_KEY = {"storage_service": "supervisor_pid", "aspect_worker": "pid"}
_TEARDOWN_MARKER = "nexus-teardown-conformance-holder"


def _spawn_holder() -> subprocess.Popen[bytes]:
    """A holder in its own process group, up and sleeping, as production holders are.

    On Windows the teardown is a ``CTRL_BREAK`` addressed to the holder's pid;
    a pid that is not a group id sends the break to every process on the
    console, pytest included (the run died at 23%, nexus-f9bgu).
    """
    return spawn_sleeper([_TEARDOWN_MARKER], seconds=120)


class TestTeardownStopsHolders:
    """The ``teardown_stops_holders`` property, with real processes: the lease
    names a live pid, the teardown stops it and drops the record, for every
    tier. A pid whose command is not ours is left running."""

    def _publish(self, config_dir: Path, tier: str, scope: str, pid: int) -> None:
        key = _TEARDOWN_PID_KEY[tier]
        endpoint: dict[str, Any] = {"host": "127.0.0.1", "port": 1}
        payload: dict[str, Any] = {}
        (payload if key == "supervisor_pid" else endpoint)[key] = pid
        ServiceRegistry(dir=config_dir, tier=tier).publish(
            scope, endpoint=endpoint, version="0", owner_token=f"tok-{scope}", payload=payload,
        )

    def test_every_recorded_holder_is_stopped_and_its_record_dropped(
        self, tier: str, config_dir: Path,
    ) -> None:
        _maybe_xfail("teardown_stops_holders", tier)
        holders = [_spawn_holder(), _spawn_holder()]
        try:
            for i, proc in enumerate(holders):
                self._publish(config_dir, tier, f"scope{i}", proc.pid)
            result = stop_tier_holders(
                dir=config_dir, tier=tier, pid_key=_TEARDOWN_PID_KEY[tier],
                is_ours=lambda cmd: _TEARDOWN_MARKER in cmd, grace_s=5.0,
            )
            for proc in holders:
                proc.wait(timeout=10)
            assert sorted(result.stopped) == sorted(p.pid for p in holders)
            assert result.survivors == ()
            assert ServiceRegistry(dir=config_dir, tier=tier).records() == []
        finally:
            for proc in holders:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    def test_a_recycled_pid_is_never_signalled(self, tier: str, config_dir: Path) -> None:
        _maybe_xfail("teardown_stops_holders", tier)
        stranger = _spawn_holder()
        try:
            self._publish(config_dir, tier, "default", stranger.pid)
            result = stop_tier_holders(
                dir=config_dir, tier=tier, pid_key=_TEARDOWN_PID_KEY[tier],
                is_ours=lambda cmd: "aspect-worker" in cmd, grace_s=1.0,
            )
            assert stranger.poll() is None, "a pid running something else must not be signalled"
            assert result.foreign == (stranger.pid,)
            assert result.stopped == ()
            assert ServiceRegistry(dir=config_dir, tier=tier).records() == [], (
                "the dead holder's record goes even though the pid now runs something else"
            )
        finally:
            stranger.kill()
            stranger.wait()

    def test_an_unreadable_command_line_is_never_signalled(self, tier: str, config_dir: Path) -> None:
        """nexus-f3yqd: Linux reads /proc/<pid>/cmdline empty while a just-spawned child is still in
        execve, so an empty command line is no evidence of identity. The re-check fails closed."""
        _maybe_xfail("teardown_stops_holders", tier)
        stranger = _spawn_holder()
        try:
            self._publish(config_dir, tier, "default", stranger.pid)
            result = stop_tier_holders(
                dir=config_dir, tier=tier, pid_key=_TEARDOWN_PID_KEY[tier],
                is_ours=lambda _cmd: True, grace_s=1.0, command=lambda _pid: "",
            )
            assert stranger.poll() is None, "a pid whose command line could not be read was signalled"
            assert result.unreadable == (stranger.pid,)
            assert result.stopped == ()
            assert len(ServiceRegistry(dir=config_dir, tier=tier).records()) == 1, (
                "an unidentified live holder keeps its record"
            )
        finally:
            stranger.kill()
            stranger.wait()


def _spawn_kwargs_storage_service(config_dir: Path) -> dict[str, Any]:
    """The kwargs the REAL ``ensure_storage_supervisor`` hands ``Popen``."""
    from nexus.commands import daemon as daemon_mod

    captured: dict[str, Any] = {}

    class _Stop(Exception):
        pass

    def fake_popen(argv: list[str], **kw: Any) -> None:
        captured.update(kw)
        raise _Stop

    with patch.object(daemon_mod, "_popen", fake_popen), pytest.raises(_Stop):
        daemon_mod.ensure_storage_supervisor(config_dir, platform="linux")
    return captured


def _spawn_kwargs_aspect_worker(config_dir: Path) -> dict[str, Any]:
    """The kwargs the REAL ``ensure_aspect_worker_daemon`` hands ``Popen``."""
    from nexus.daemon import aspect_worker_daemon as awd

    captured: dict[str, Any] = {}

    class _FakePopen:
        pid = 4242

        def __init__(self, argv: list[str], **kw: Any) -> None:
            captured["argv"] = argv
            captured.update(kw)

    awd._recent_spawn.clear()
    try:
        with patch.object(awd, "_claude_available", lambda: True):
            awd.ensure_aspect_worker_daemon(
                config_dir=config_dir, tenant="default", _popen=_FakePopen, _platform="linux",
            )
    finally:
        awd._recent_spawn.clear()
    return captured


_SPAWN_PROBES = {
    "storage_service": _spawn_kwargs_storage_service,
    "aspect_worker": _spawn_kwargs_aspect_worker,
}


class TestDetachedSpawnStableCwd:
    """The ``detached_spawn_stable_cwd`` property (nexus-x3m8e): each tier's
    REAL spawn path hands its child the shared primitive's stable cwd, and the
    caller's own cwd -- which may be deleted later -- is not it."""

    def test_the_spawned_child_starts_in_the_stable_cwd_not_the_callers(
        self, tier: str, config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _maybe_xfail("detached_spawn_stable_cwd", tier)
        launch = tmp_path / "session-worktree"
        launch.mkdir()
        monkeypatch.chdir(launch)
        kw = _SPAWN_PROBES[tier](config_dir)
        assert "cwd" in kw, f"{tier}: the detached spawn passes no cwd, so the child inherits the caller's"
        cwd = Path(kw["cwd"])
        assert cwd.is_absolute() and cwd.is_dir()
        assert str(cwd) == os.path.abspath(os.sep), "the stable cwd is the filesystem root"
        assert cwd.resolve() != launch.resolve()
        assert kw.get("start_new_session") is True

    def test_a_relative_config_dir_in_the_environment_is_pinned_for_the_child(
        self, tier: str, config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _maybe_xfail("detached_spawn_stable_cwd", tier)
        launch = tmp_path / "launch"
        (launch / "rel-cfg").mkdir(parents=True)
        monkeypatch.chdir(launch)
        monkeypatch.setenv("NEXUS_CONFIG_DIR", "rel-cfg")
        kw = _SPAWN_PROBES[tier](launch / "rel-cfg")
        assert Path(kw["env"]["NEXUS_CONFIG_DIR"]).resolve() == (launch / "rel-cfg").resolve(), (
            "a relative NEXUS_CONFIG_DIR would name another directory from the child's new cwd"
        )
        assert os.path.isabs(kw["env"]["NEXUS_CONFIG_DIR"])

    def test_every_tier_has_a_spawn_probe(self) -> None:
        assert set(_SPAWN_PROBES) == set(TIERS), "a tier with no probe silently skips this property"


class TestFencedStart:
    """The ``fenced_start_refused`` property (nexus-3rc7t.9), on the shared primitive. The PostgreSQL starters that
    use it are driven one by one in ``test_pg_major_fence.py``."""

    def test_a_refused_start_raises_with_the_lock_free_and_with_it_held(self, tier: str, config_dir: Path) -> None:
        _maybe_xfail("fenced_start_refused", tier)
        registry = sr.ServiceRegistry(dir=config_dir, tier=tier)
        ran: list[str] = []
        with pytest.raises(sr.StartFencedError, match="stay down"), registry.fenced_start(lambda: "stay down"):
            ran.append("lock free")
        holder = threading.Thread(target=lambda: ran.append(registry.try_hold_spawn_lock()))
        holder.start()
        holder.join()
        hold = ran.pop()
        try:
            with pytest.raises(sr.StartFencedError), registry.fenced_start(lambda: "stay down"):
                ran.append("lock held")
        finally:
            hold.release()
        assert ran == []

    def test_recovery_runs_only_under_a_lock_the_start_took_and_before_the_refusal(
        self, tier: str, config_dir: Path,
    ) -> None:
        _maybe_xfail("fenced_start_refused", tier)
        registry = sr.ServiceRegistry(dir=config_dir, tier=tier)
        fence = ["a dead job's"]
        with registry.fenced_start(lambda: fence[0] if fence else None, recover=fence.clear):
            assert sr.spawn_lock_held_here(registry.spawn_lock_path())
            # nested in the holder: asks the refusal, recovers nothing
            with registry.fenced_start(lambda: None, recover=lambda: pytest.fail("recovered inside a holder")):
                pass
        assert not sr.spawn_lock_held_here(registry.spawn_lock_path())
        registry.try_hold_spawn_lock().release()

    def test_a_fence_recorded_while_a_start_is_queued_refuses_it(self, tier: str, config_dir: Path) -> None:
        _maybe_xfail("fenced_start_refused", tier)
        registry = sr.ServiceRegistry(dir=config_dir, tier=tier)
        fence: list[str] = []
        said: list[BaseException | str] = []

        def queued() -> None:
            try:
                with registry.fenced_start(lambda: fence[0] if fence else None):
                    said.append("started")
            except sr.StartFencedError as exc:
                said.append(exc)

        hold = registry.try_hold_spawn_lock()
        try:
            waiter = threading.Thread(target=queued, daemon=True)
            waiter.start()
            waiter.join(timeout=0.5)
            assert waiter.is_alive() and said == []
            fence.append("the job recorded its fence")
            waiter.join(timeout=20)
        finally:
            hold.release()
        assert [type(x) for x in said] == [sr.StartFencedError]


class TestMatrixIsNotVacuous:
    # NO test_1114_t1_self_heal_fixed_structurally: #1114 (T1 chroma runs
    # with a lost addr file, no self-heal) was the red-first GAP cell
    # through P0-P3; RDR-149 P4 fixed it structurally by migrating T1 onto
    # the leased registry. T1 has since moved OFF this primitive entirely
    # (nexus-8zfwv, 2026-08-07 — T1LeasePublisher deleted at ff744321): its
    # live cross-process signal is now nexus.db.t1's t1_session_lease.*
    # file, conformance-tested in tests/db/test_t1_cli_dedicated_session.py
    # instead. There is no "t1" cell left in EXPECTATIONS to guard.

    # NO test_1112_t3_version_cycle_fixed_structurally: #1112 (T3 stale after
    # upgrade) was the red-first GAP cell through P0-P2; RDR-149 P3 fixed it
    # structurally by moving the version-skew cycle onto the shared
    # supervisor (cycle_to_current). The T3 daemon itself retired at
    # RDR-155 P4b (nexus-pmag3, 2026-08-07 — phantom-tier determination,
    # see TIERS' comment above), so there is no "t3" cell left to guard.
    # test_storage_service_version_cycle_is_behaviorally_proven exercises the
    # SAME cycle_to_current mechanic the #1112 fix generalised, on the tier
    # that is actually live.

    def test_reference_tier_passes_every_gap_another_tier_fails(self) -> None:
        # CA-1: a property that is a GAP everywhere would be mis-specified, so
        # at least the REFERENCE tier must pass it. T1/T2/T3 were that
        # reference in turn until all three retired (nexus-8zfwv / nexus-i711w
        # Stage 2 sub-stage B / nexus-pmag3); storage_service takes over,
        # being the one supervised tier that is actually live. Generalized
        # over every non-reference tier (not hardcoded to one retired tier
        # name) so this keeps working as the tier roster changes.
        reference = "storage_service"
        for prop, cells in EXPECTATIONS.items():
            for tier_name, cell in cells.items():
                if tier_name == reference:
                    continue
                is_gap = isinstance(cell, tuple) and cell[0] == GAP
                if is_gap:
                    assert cells[reference] == "pass", (
                        f"property {prop!r} is a GAP for {tier_name!r} but "
                        f"{reference} does not pass it; the property is "
                        f"mis-specified (CA-1)"
                    )

    # NO test_t2_migration_flipped_its_spec_cells / test_t3_migration_flipped_
    # its_cells: the RDR-149 P2/P3 ratchets each asserted every lease property
    # stayed "pass" for T2/T3 once they rode the primitive. Both tiers are
    # retired (nexus-i711w Stage 2 sub-stage B; nexus-pmag3), so there is no
    # cell left to ratchet for either. The storage_service and aspect_worker
    # ratchets below carry the same guarantee for the tiers that are actually
    # live.

    # NO test_t1_migration_flipped_its_cells: the RDR-149 P4 ratchet asserted
    # every T1 lease property stayed "pass" once it rode the primitive. T1
    # has since retired from this primitive altogether (nexus-8zfwv,
    # 2026-08-07 — see TIERS' comment above), so there is no cell left to
    # ratchet.

    def test_storage_service_migration_flipped_its_cells(self) -> None:
        # RDR-149 P5.1 ratchet: storage_service now rides the primitive
        # (StorageServiceSupervisor + _cycle_storage_service_to_current), so
        # all lease properties pass. A regression surfaces here.
        for prop in (
            "roundtrip",
            "reap_ungraceful",
            "self_heal",
            "concurrent_one_owner",
            "version_cycle",
            "pid_reuse_immunity",
            "restart_higher_generation",
            "restart_race_fencing",
            "fenced_owner_stops",  # nexus-cd1k0.2 ratchet
            "dead_owner_lease_reclaimed",  # nexus-cd1k0.17 ratchet
            "fenced_start_refused",  # nexus-3rc7t.9 ratchet
        ):
            assert EXPECTATIONS[prop]["storage_service"] == "pass", (
                f"storage_service lease property {prop!r} regressed to non-pass after P5.1"
            )

    def test_storage_service_version_cycle_is_behaviorally_proven(self) -> None:
        # version_cycle[storage_service] == "pass" above is a claim; this proves
        # it. The shared ``test_version_cycle`` only asserts a class attribute,
        # so the battery must exercise the real upgrade entrypoint
        # (_cycle_storage_service_to_current) to show a running service is
        # actually stopped-then-started (round-3 SIG: vacuity guard). Wrong verb
        # order or a no-op would fail here.
        from nexus.commands.upgrade import _cycle_storage_service_to_current

        calls: list[str] = []

        def _run(argv, **_kwargs):
            # argv == [*nx, "daemon", "service", <verb>]
            calls.append(argv[-1])
            return subprocess.CompletedProcess(argv, 0)  # the cycle reads the exit code

        # A live lease is present -> the cycle must fire stop then start.
        _cycle_storage_service_to_current(
            _discover_fn=lambda: object(),
            _run_fn=_run,
            _nx_bin_fn=lambda: ["nx"],
        )
        assert calls == ["stop", "start"], (
            "a running storage service must be stopped BEFORE start during an "
            f"upgrade cycle; got {calls}"
        )

        # No live lease -> no subprocess calls (no auto-spawn during upgrade).
        calls.clear()
        _cycle_storage_service_to_current(
            _discover_fn=lambda: None,
            _run_fn=_run,
            _nx_bin_fn=lambda: ["nx"],
        )
        assert calls == [], "upgrade cycle must not spawn a service that was not running"

        # nexus-f0pmd (RDR-183 candidate 0): a lease already AT the installed
        # version must be left alone — the ungated cycle ran on every
        # SessionStart hook firing and churned a current supervisor.
        class _CurrentLease:
            version = "9.9.9"

        calls.clear()
        _cycle_storage_service_to_current(
            _discover_fn=lambda: _CurrentLease(),
            _run_fn=_run,
            _nx_bin_fn=lambda: ["nx"],
            _installed_version_fn=lambda: "9.9.9",
        )
        assert calls == [], (
            "a supervisor already on the installed version must not be cycled "
            f"at upgrade/SessionStart; got {calls}"
        )

    def test_every_cell_covers_all_tiers(self) -> None:
        for prop, cells in EXPECTATIONS.items():
            assert set(cells) == set(TIERS), f"property {prop!r} missing a tier"


# NO TestLiveT2SelfHeal: the integration-marked live-process proof drove a REAL
# in-process T2Daemon and asserted it reasserted a deleted discovery file via
# its supervisor heartbeat. Both the daemon and the discovery module it wrote
# to are deleted (nexus-i711w Stage 2 sub-stage B). The self_heal PROPERTY is
# still covered for every surviving tier by the EXPECTATIONS matrix above; what
# is genuinely lost is the only live-process (rather than harness-injected)
# proof of it, and no surviving tier has an equivalent in-process daemon to
# stand in — storage_service is an external Java process.


class TestDiscoverReapToctou:
    """RDR-149 regression (nexus-2mpns): discover()'s reap of an expired lease
    must not delete a concurrently-published higher-generation live record.

    Conformance-suite home per the CLAUDE.md daemon mandate (lifecycle fixes
    land in the primitive AND this suite). The race: discover() reads a stale
    record (unlocked), judges it stale, then a successor publishes a fresh
    higher-generation record under the election flock; the OLD blind-unlink
    would delete the successor's live record by path.
    """

    def _registry(self, config_dir: Path, clock: _FakeClock) -> ServiceRegistry:
        # Tier string is incidental here — this exercises the PRIMITIVE's
        # reap/publish race, not a tier's behaviour. Moved off the retired "t2"
        # (nexus-i711w Stage 2 sub-stage B) to a live tier so the fixture names
        # something that still exists.
        return ServiceRegistry(
            dir=config_dir, tier="storage_service", clock=clock, ttl=3.0,
            heartbeat_interval=1.0,
        )

    def test_reap_cannot_delete_concurrently_published_successor(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        reg = self._registry(config_dir, clock)
        endpoint = {"host": "127.0.0.1", "port": 5000}
        stale = reg.publish("scope", endpoint=endpoint, version="1", owner_token="A")
        clock.advance(10.0)  # A is now stale (ttl=3.0)

        # Successor B publishes a fresh, higher-generation record (the race winner).
        fresh = reg.publish("scope", endpoint={"host": "127.0.0.1", "port": 6000},
                            version="1", owner_token="B")
        assert fresh.generation > stale.generation

        # The reap, fired with the captured stale record, must re-read under the
        # flock and leave the successor's live record intact.
        reg._reap_if_still_stale(stale)

        survived = reg.discover("scope")
        assert survived is not None, "successor's higher-generation record was reaped"
        assert survived.owner_token == "B"
        assert survived.generation == fresh.generation


# NO "Fix #3: T1 lifecycle GC" section (TestSweepDeadT1Holders,
# TestSweepDeadT1ElectLocks): sweep_dead_t1_holders and
# sweep_dead_t1_elect_locks (service_registry.py) were the startup-sweep
# half of the nexus-ycwec T1 lifecycle GC, scanning t1_addr.*/t1_elect.*.lock
# files nothing publishes any more (T1LeasePublisher retired, nexus-8zfwv,
# 2026-08-07, deleted at ff744321). Both functions had ZERO production
# callers even before this retirement -- doubly dead, not merely orphaned by
# the publisher's removal -- and are deleted alongside it. T1's current
# lease file (nexus.db.t1's t1_session_lease.*) has its own orphan-reap
# check (nexus.health._check_orphan_t1_lease), tested in
# tests/test_doctor_integrity.py, not here.


# ---------------------------------------------------------------------------
# GAP C: per-session elect-lock cleanup on graceful relinquish.
# ---------------------------------------------------------------------------


class TestRelinquishCleansElectLock:
    """GAP C fix: ServiceRegistry.relinquish must remove the elect lock
    for the scope being released, so graceful shutdown leaves no
    <tier>_elect.*.lock orphan.

    Tier string is incidental here (same reasoning as
    TestDiscoverReapToctou above): this exercises the PRIMITIVE's
    relinquish/elect-lock behaviour, not a specific tier's lifecycle. Moved
    off "t1" (nexus-8zfwv, 2026-08-07) since T1LeasePublisher — the only
    production caller that ever published ``ServiceRegistry(tier="t1",
    ...)`` records — is retired; "storage_service" names a tier that still
    exists.

    Safety: the lock is only unlinked for the scope WE own — the identity
    check (``current.owner_token != record.owner_token``) runs first.  If
    a successor has already taken the scope, we leave the lock alone (same
    as the addr-file non-deletion).
    """

    def _registry(self, config_dir: Path, clock: _FakeClock) -> "ServiceRegistry":
        return ServiceRegistry(
            dir=config_dir, tier="storage_service", clock=clock, ttl=300.0,
            heartbeat_interval=1.0,
        )

    def test_relinquish_removes_elect_lock(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """After a graceful relinquish the elect lock file must be gone."""
        reg = self._registry(config_dir, clock)
        record = reg.publish(
            "my-session",
            endpoint={"host": "127.0.0.1", "port": 9999},
            version="1.0",
            owner_token="tok-A",
        )
        lock = config_dir / "storage_service_elect.my-session.lock"
        assert lock.exists(), "publish must create the elect lock"

        reg.relinquish(record)

        assert not (config_dir / "storage_service_addr.my-session").exists(), "addr file must be unlinked"
        assert not lock.exists(), "elect lock must be removed by relinquish (GAP C)"

    def test_relinquish_does_not_remove_successor_elect_lock(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """If a successor has already taken over, relinquish must NOT remove
        the elect lock (successor owns it now)."""
        reg = self._registry(config_dir, clock)
        stale = reg.publish(
            "shared-scope",
            endpoint={"host": "127.0.0.1", "port": 9998},
            version="1.0",
            owner_token="tok-stale",
        )
        # Successor publishes (higher generation, new token).
        _fresh = reg.publish(
            "shared-scope",
            endpoint={"host": "127.0.0.1", "port": 9997},
            version="1.0",
            owner_token="tok-fresh",
        )
        lock = config_dir / "storage_service_elect.shared-scope.lock"
        assert lock.exists()

        # Stale owner tries to relinquish — must leave successor's lock intact.
        reg.relinquish(stale)

        assert lock.exists(), (
            "relinquish of a STALE record must not remove the successor's elect lock"
        )
        # Successor addr file should also still be present.
        assert (config_dir / "storage_service_addr.shared-scope").exists()


# ---------------------------------------------------------------------------
# The SHARED termination primitive's survivor verdict (nexus-o8dil.21).
# ---------------------------------------------------------------------------


def _spawn_unreaped_zombie() -> "subprocess.Popen[bytes]":
    """A REAL zombie: a child that is SIGKILLed and deliberately not
    ``wait()``ed on, so it stays in the process table owning its pid.

    The Popen handle is RETURNED, not dropped: ``Popen.__del__`` runs an
    internal poll that reaps the child, so letting the handle fall out of
    scope destroys the very state under test (observed — the first draft of
    this helper returned a bare pid and the zombie was gone by the next
    statement). The caller keeps it referenced and reaps explicitly.
    """
    proc = subprocess.Popen(  # noqa: S603 — fixed argv, this interpreter
        [sys.executable, "-c", "import time; time.sleep(120)"],
    )
    os.kill(proc.pid, KILL_SIGNAL)
    try:
        settle(
            lambda: process_state(proc.pid) != "Z" and f"state {process_state(proc.pid)!r}", 30.0,
            interval=0.02,
            what=f"pid {proc.pid} as a zombie (if this platform reaps differently, the fixture needs revisiting):",
        )
    except BaseException:
        with contextlib.suppress(ChildProcessError, OSError):
            proc.wait(timeout=5)
        raise
    return proc


class TestDeadOwnerReclaimOnTheStopPath:
    """``reclaim_lease_if_dead_owner(..., budget=)`` (RDR-224 guide walk,
    nexus-f9bgu): a stop that confirmed its supervisor's exit releases the
    dead owner's lease, so ``status`` stops saying ``live`` and the next start
    has no dead lease to reclaim. On the stop path the election wait is
    bounded the same way ``relinquish(budget=)`` is everywhere else there."""

    @staticmethod
    def _dead_owner_record(reg: "ServiceRegistry") -> "LeaseRecord":
        dead = subprocess.Popen([sys.executable, "-c", "pass"])  # noqa: S603 — fixed argv, a genuinely dead pid
        dead.wait()
        return reg.publish(
            "stop-scope",
            endpoint={"host": "127.0.0.1", "port": 9999},
            version="1.0",
            owner_token="tok-dead",
            payload={"supervisor_pid": dead.pid},
        )

    def test_a_free_election_releases_the_dead_owners_lease(self, config_dir: Path) -> None:
        reg = ServiceRegistry(dir=config_dir, tier="storage_service")
        record = self._dead_owner_record(reg)
        assert reg.discover("stop-scope") is not None  # non-vacuity: fresh, read as live
        assert sr.reclaim_lease_if_dead_owner(reg, record, budget=2.0) is True
        assert reg.discover("stop-scope") is None

    def test_a_busy_election_is_bounded_by_the_budget_and_never_raises(
        self, config_dir: Path,
    ) -> None:
        reg = ServiceRegistry(dir=config_dir, tier="storage_service")
        record = self._dead_owner_record(reg)
        with reg.election("stop-scope"):
            t0 = time.monotonic()
            reclaimed = sr.reclaim_lease_if_dead_owner(reg, record, budget=0.3)
            elapsed = time.monotonic() - t0
        assert reclaimed is True
        assert 0.3 <= elapsed < 5.0
        # Nothing was written under a busy flock: the lease is left to its TTL.
        assert reg.discover("stop-scope") is not None


class TestTerminationSurvivorVerdict:
    """``terminate_pids`` is the ONE termination primitive every tier's stop
    path funnels through (``stop_storage_service``'s tree sweep,
    ``sweep_matching_processes``, ``upgrade_finish._sweep_surviving_stack``),
    so its "did the kill work?" verdict is a lifecycle-conformance property,
    not a storage-service detail — it belongs here alongside the lease
    properties rather than in one tier's copy (the daemon-lifecycle rule).

    Tier string is incidental for the same reason ``TestDiscoverReapToctou``
    and ``TestRelinquishCleansElectLock`` are tier-incidental.

    RED-FIRST (nexus-o8dil.21): against the pre-fix primitive
    (``pid_alive`` + a flat ``time.sleep(0.5)``) the first test below FAILS
    — the zombie is returned as a stubborn survivor, which is exactly how
    the 2026-08-14 package-upgrade MVV turned a fully successful stop into
    ``nx daemon service stop: FAILED`` / ``NEEDS HUMAN``.
    """

    @_posix_only("a zombie (dead, unreaped, still in the process table) does not exist on Windows: a terminated process's handle keeps no PID alive for the poll to misread")
    def test_zombie_is_not_reported_as_a_sigkill_survivor(self) -> None:
        proc = _spawn_unreaped_zombie()
        pid = proc.pid
        try:
            # Precondition: the OLD probe genuinely cannot tell the
            # difference. Without this the test could pass vacuously on a
            # platform that reaps before we ever look.
            assert pid_alive(pid) is True, (
                "fixture precondition: os.kill(pid, 0) must still succeed on "
                "an unreaped zombie, or this test proves nothing"
            )
            assert pid_running(pid) is False, (
                f"a zombie is dead, not running: state={process_state(pid)!r}"
            )
            with patch_time(sr, "sleep") as mock_sleep:
                stubborn = terminate_pids([pid], grace_s=5.0)
        finally:
            with contextlib.suppress(ChildProcessError, OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=5)
        assert stubborn == [], (
            f"pid {pid} was SIGKILLed and is merely awaiting reap — reporting "
            "it as a SIGKILL survivor breaks `nx daemon service stop`'s exit "
            "code and the documented stop && start remedy chain"
        )
        # nexus-scc9t round 2 (critic finding): an already-dead pid is
        # USUALLY filtered out of `live` before the grace loop is ever
        # entered (service_registry.terminate_pids), so the loop's
        # ``if not live: return []`` fires on its first iteration and its
        # own time.sleep(0.2) is never called -- but pid_running()'s own
        # docstring says an UNKNOWN process_state() (`None`, e.g. a `ps`
        # subprocess snapshot racing the kernel's own zombie-state update,
        # or simply not settling in time under load) is treated as
        # RUNNING, permissive-on-ambiguity by design. So a zombie can
        # legitimately read as alive for exactly ONE loop iteration
        # before the next check (one grace-loop tick later) settles to
        # not-running -- a platform-dependent race, not a bug. At most
        # one poll sleep is allowed; a loop that waits out the whole
        # grace period (the real regression this guards) calls sleep
        # dozens of times, so this stays a precise catch.
        #
        # Filtered to calls above 0.05s (traced live under load, nexus-
        # scc9t round 2 follow-up): on a platform with no /proc,
        # process_state() shells out to `ps` via subprocess.run(...,
        # timeout=10), and CPython's own Popen._wait() reap-wait busy
        # loop calls time.sleep() with an exponential-backoff delay
        # CAPPED AT 0.05s (`delay = min(delay * 2, remaining, .05)`,
        # Lib/subprocess.py) while waiting for that `ps` child to exit --
        # entirely unrelated to terminate_pids' OWN deliberate 0.2s
        # (grace loop) / 0.1s (post-kill settle) polls, and more likely
        # to fire more than once under the very same load this fix
        # exists to tolerate. 0.05 is a hard ceiling on that noise, so
        # any captured call above it is unambiguously a genuine
        # terminate_pids poll, never ps-reap noise. That holds only while
        # every terminate_pids interval stays above the cap, so the source
        # is checked: an interval at or below it would make the filter hide
        # real polls and this test pass vacuously.
        ps_reap_sleep_cap_s = 0.05
        intervals = [
            float(v)
            for v in re.findall(r"time\.sleep\(([0-9.]+)\)", inspect.getsource(terminate_pids))
        ]
        assert intervals and min(intervals) > ps_reap_sleep_cap_s, (
            f"terminate_pids sleep intervals {intervals} must all exceed the "
            f"{ps_reap_sleep_cap_s}s ps-reap cap this filter relies on; "
            f"re-derive the filter if an interval changed or became a name"
        )
        real_polls = [
            c for c in mock_sleep.call_args_list if c.args[0] > ps_reap_sleep_cap_s
        ]
        assert len(real_polls) <= 1, (
            f"time.sleep called with a >{ps_reap_sleep_cap_s}s (genuine poll) argument "
            f"{len(real_polls)} times -- expected at most one (the "
            f"platform-dependent one-tick settle race), not a loop that "
            f"waited out the grace period: {real_polls} (all calls: "
            f"{mock_sleep.call_args_list})"
        )

    def test_live_process_is_still_terminated_and_reported_clean(self) -> None:
        """Non-vacuity, other direction: a genuinely running process must
        still be killed by the escalation and then reported clean."""
        proc = subprocess.Popen(  # noqa: S603 — fixed argv, this interpreter
            [sys.executable, "-c", _IGNORE_STOP_SIGNALS + "time.sleep(120)\n"],
            **_OWN_GROUP,
        )
        try:
            settle(lambda: not pid_running(proc.pid) and {"pid": proc.pid}, 30.0, what="the fixture's start")
            # SIGTERM is ignored by the child, so this exercises the SIGKILL
            # escalation, not the graceful leg.
            stubborn = terminate_pids([proc.pid], grace_s=0.5)
            assert stubborn == [], (
                f"SIGKILL is unblockable — pid {proc.pid} must not be reported "
                "as a survivor"
            )
            assert pid_running(proc.pid) is False
        finally:
            with contextlib.suppress(ChildProcessError, OSError):
                proc.kill()
            with contextlib.suppress(ChildProcessError, OSError, subprocess.TimeoutExpired):
                proc.wait(timeout=5)

    def test_genuine_survivor_is_still_reported_loudly(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The zombie fix must NOT be a blanket silencer. A pid that is
        alive and in a non-``Z`` state after the escalation (the
        uninterruptible-``D`` case a kill genuinely cannot clear) must
        still come back as stubborn.
        """
        monkeypatch.setattr(
            "nexus.daemon.service_registry.pid_alive", lambda _pid: True,
        )
        monkeypatch.setattr(
            "nexus.daemon.service_registry.process_state", lambda _pid: "D",
        )
        monkeypatch.setattr(
            "nexus.daemon.service_registry._POST_KILL_SETTLE_S", 0.05,
        )
        # os.kill is deliberately NOT patched: NEVER_ALIVE_PID exists on no box, so the
        # real signal raises ProcessLookupError, which terminate_pids
        # swallows. Patching `service_registry.os.kill` would rebind the
        # stdlib os module itself for the duration of the test. A literal
        # pid (this used 424242) is someone's live process after a pid wrap,
        # and terminate_pids sends it a real SIGTERM and then SIGKILL.
        assert terminate_pids([NEVER_ALIVE_PID], grace_s=0.05) == [NEVER_ALIVE_PID], (
            "a genuinely-unkillable pid must stay loud"
        )

    def test_unknown_state_is_treated_as_running_not_silently_clean(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Permissive-on-ambiguity, matching ``pid_alive``: a box that
        cannot answer the state question must never be downgraded into a
        clean-stop claim it did not verify."""
        monkeypatch.setattr(
            "nexus.daemon.service_registry.pid_alive", lambda _pid: True,
        )
        monkeypatch.setattr(
            "nexus.daemon.service_registry.process_state", lambda _pid: None,
        )
        assert pid_running(424243) is True


class _ScriptedConsoleApi:
    """Win32 console calls for the stop send, scripted per target pid.

    ``refuse`` pids fail ``AttachConsole`` with access denied (another
    Windows session); every other pid attaches and "sends" successfully,
    delivering nothing, which is the ``TRUE``-and-nothing-delivered case a
    real send can produce.
    """

    def __init__(self, *, refuse: frozenset[int] = frozenset()) -> None:
        self.refuse = refuse
        self.attached: list[int] = []
        self.sent: list[int] = []
        self._current: int | None = None

    def free_console(self) -> bool:
        return True

    def attach_console(self, pid: int) -> tuple[bool, int]:
        self.attached.append(pid)
        if pid in self.refuse:
            return False, 5
        self._current = pid
        return True, 0

    def generate_ctrl_break(self, pid: int) -> tuple[bool, int]:
        self.sent.append(pid)
        return True, 0

    def attach_parent_console(self) -> tuple[bool, int]:
        return True, 0

    def session_of(self, pid: int) -> int | None:
        return 1 if pid in self.refuse else 0


def _spawn_ignoring_sleeper() -> subprocess.Popen[bytes]:
    proc = subprocess.Popen(  # noqa: S603 — fixed argv, this interpreter
        [sys.executable, "-c", _IGNORE_STOP_SIGNALS + "print('up', flush=True)\ntime.sleep(120)\n"],
        stdout=subprocess.PIPE,
        **_OWN_GROUP,
    )
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == b"up", "fixture must have armed its handler"
    return proc


class TestGracefulStopChannel:
    """The platform's graceful-stop signal is chosen in ONE place, the
    primitive's :func:`request_graceful_stop`, and every stop path that
    signals a supervisor or an engine funnels through it (``terminate_pids``,
    ``stop_storage_service``). RDR-224, nexus-f9bgu.17.

    Tier-incidental for the same reason ``TestTerminationSurvivorVerdict``
    is. Both platform arms run on every host: the Windows arm through an
    injected console API, the POSIX arm against a real child.
    """

    @_posix_only("asserts a -SIGTERM exit status; on Windows SIGTERM is TerminateProcess and exits 15, covered by the injected Windows arm below")
    def test_posix_sends_sigterm_to_a_real_child(self) -> None:
        proc = subprocess.Popen(  # noqa: S603 — fixed argv, this interpreter
            [sys.executable, "-c", "import time; time.sleep(120)"],
        )
        try:
            send = request_graceful_stop(proc.pid, platform="linux")
            assert send.sent is True and send.refused is False
            assert proc.wait(timeout=30) == -signal.SIGTERM
        finally:
            with contextlib.suppress(OSError):
                proc.kill()
            proc.wait(timeout=5)

    def test_posix_gone_pid_is_not_sent_and_not_refused(self) -> None:
        with patch_in("nexus.daemon.service_registry", "os.kill", side_effect=ProcessLookupError):
            send = request_graceful_stop(424244, platform="linux")
        assert (send.sent, send.refused, send.gone) == (False, False, True)

    def test_posix_permission_error_is_not_a_refusal(self) -> None:
        # POSIX behaviour is unchanged: EPERM was swallowed and the caller's
        # escalation ladder carried on. Only the Windows cross-session case
        # stops the ladder.
        with patch_in("nexus.daemon.service_registry", "os.kill", side_effect=PermissionError):
            send = request_graceful_stop(424245, platform="linux")
        assert (send.sent, send.refused) == (False, False)

    def test_windows_never_reaches_os_kill_and_sends_ctrl_break(self) -> None:
        api = _ScriptedConsoleApi()
        with patch_in("nexus.daemon.service_registry", "os.kill", side_effect=AssertionError("os.kill is TerminateProcess on Windows")):
            send = request_graceful_stop(4242, platform="win32", console_api=api)
        assert send.sent is True
        assert api.attached == [4242] and api.sent == [4242]

    def test_windows_cross_session_is_a_refusal_with_both_sessions(self) -> None:
        api = _ScriptedConsoleApi(refuse=frozenset({4242}))
        send = request_graceful_stop(4242, platform="win32", console_api=api)
        assert (send.sent, send.refused) == (False, True)
        assert (send.target_session, send.own_session) == (1, 0)
        assert api.sent == []

    def test_a_refused_pid_is_never_hard_killed_and_is_reported(self) -> None:
        """Sam DECIDED (2026-10-05): a stop from another Windows session
        fails loud and never hard-kills. A sibling pid the send DID reach
        still gets the full ladder, so the refusal does not weaken the stop
        for processes this session can reach."""
        refused_proc = _spawn_ignoring_sleeper()
        reachable_proc = _spawn_ignoring_sleeper()
        api = _ScriptedConsoleApi(refuse=frozenset({refused_proc.pid}))
        refusals: list = []
        try:
            stubborn = terminate_pids(
                [refused_proc.pid, reachable_proc.pid],
                grace_s=0.5,
                platform="win32",
                console_api=api,
                refused_out=refusals,
            )
            # Non-vacuity: both pids were attempted, only one send went out.
            assert api.attached == [refused_proc.pid, reachable_proc.pid]
            assert api.sent == [reachable_proc.pid]
            # The reachable pid ignored the break, so it took the hard kill.
            assert reachable_proc.wait(timeout=30) == _KILLED_RC
            # The refused pid is untouched, still running, and reported.
            assert refused_proc.poll() is None
            assert stubborn == [refused_proc.pid]
            assert [r.pid for r in refusals] == [refused_proc.pid]
            assert refusals[0].refused is True
        finally:
            for proc in (refused_proc, reachable_proc):
                with contextlib.suppress(OSError):
                    proc.kill()
                proc.wait(timeout=5)

    def test_sweep_carries_the_refusal_to_its_caller(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        proc = _spawn_ignoring_sleeper()
        api = _ScriptedConsoleApi(refuse=frozenset({proc.pid}))
        real_terminate = terminate_pids
        monkeypatch.setattr(
            "nexus.daemon.service_registry.terminate_pids",
            lambda pids, **kw: real_terminate(
                pids, platform="win32", console_api=api, **kw,
            ),
        )
        command = f"{sys.executable} -c import signal,time"
        monkeypatch.setattr(
            "nexus.daemon.service_registry.all_process_rows",
            lambda *a, **k: [(proc.pid, 1, command)],
        )
        monkeypatch.setattr(
            "nexus.daemon.service_registry.process_command", lambda *a, **k: command,
        )
        try:
            result = sweep_matching_processes(
                lambda cmd: cmd == command, exclude_pid=os.getpid(), grace_s=0.3,
                # the matcher above is this test's own; the subject is the console path
                member_check=lambda _pid, _command: "member",
            )
            assert result.pids == (proc.pid,)
            assert result.stubborn == (proc.pid,)
            assert [r.pid for r in result.refused] == [proc.pid]
            assert proc.poll() is None, "a refused process must not be killed"
        finally:
            with contextlib.suppress(OSError):
                proc.kill()
            proc.wait(timeout=5)

    def test_console_result_type_is_what_the_primitive_reads(self) -> None:
        # Guard against the two modules drifting: every field the primitive
        # copies off the console result exists on it.
        fields = ConsoleBreakResult.__dataclass_fields__
        for name in ("sent", "refused", "error", "target_session", "own_session"):
            assert name in fields


# ---------------------------------------------------------------------------
# Cross-version lease discovery (nexus-o8dil.21 hypothesis A, FALSIFIED —
# pinned so it stays falsified).
# ---------------------------------------------------------------------------


class TestCrossVersionLeaseDiscovery:
    """An upgraded client must still discover a lease that the PREVIOUS
    release's client published into the same config dir.

    The 2026-08-14 package-upgrade MVV's failure line blamed exactly this
    ("its lease-based check saw no live lease"), and that claim was a
    hardcoded string, not an observation (fixed in
    ``upgrade_finish._sweep_surviving_stack``). The record below is the
    VERBATIM lease bytes a conexus 7.6.1 client wrote in that run, minus
    the heartbeat stamp which is re-based to now so freshness is the thing
    under test rather than the age of the capture. If a future change to
    the record schema, the addr-file path, or the scope key ever does make
    an old lease invisible, this goes red instead of shipping as a silent
    stop-that-no-ops on every just-upgraded box.
    """

    _V761_LEASE = {
        "endpoint": {
            "artifact": "/home/nexus/.config/nexus/service/nexus-service",
            "host": "127.0.0.1", "launch_kind": "native", "pid": 203,
            "port": 50541, "token": "e2d4213" + "0" * 57,
        },
        "format_version": 1,
        "generation": 1,
        "heartbeat_epoch": 1786679444.8741927,
        "owner_token": "70090bdc23094bec82e0621dbfbc5428",
        "payload": {"supervisor_pid": 186},
        "scope_key": "1000",
        "status": "live",
        "ttl": 15.0,
        "version": "7.6.1",
    }

    def test_previous_release_lease_is_discovered_by_the_current_client(
        self, config_dir: Path,
    ) -> None:
        # Real wall clock on purpose: discover()'s freshness gate compares
        # heartbeat_epoch against time.time(), and this test is about the
        # RECORD SHAPE surviving an upgrade, not about clock injection.
        payload = dict(self._V761_LEASE, heartbeat_epoch=time.time())
        (config_dir / "storage_service_addr.1000").write_text(json.dumps(payload), encoding="utf-8")

        registry = ServiceRegistry(dir=config_dir, tier="storage_service")
        record = registry.discover("1000")

        assert record is not None, (
            "a 7.6.1-published lease must remain discoverable by the current "
            "client — a miss here means `nx daemon service stop` silently "
            "no-ops on a just-upgraded box, leaving the OLD engine serving"
        )
        assert record.payload["supervisor_pid"] == 186
        assert record.endpoint["pid"] == 203
        assert record.version == "7.6.1"

    def test_the_capture_still_parses_as_a_lease_record(self) -> None:
        """Schema-level companion: the exact bytes round-trip through
        ``LeaseRecord.from_json`` (a discover-level assertion alone would
        pass for the wrong reason if a future reader silently tolerated a
        missing field)."""
        record = LeaseRecord.from_json(json.dumps(self._V761_LEASE))
        assert record.scope_key == "1000"
        assert record.format_version == 1
        assert record.ttl == 15.0


# ---------------------------------------------------------------------------
# Reader-side grace for a TTL-expired storage-service lease (nexus-wo6sc half
# one, Sam DECIDED 2026-09-24). Conformance-suite home per the daemon
# mandate: the fix lives in ServiceRegistry.discover(), so its tests live
# here, not in a tier-local file.
#
# REAL subprocesses for pid liveness, REAL bound sockets/HTTP servers for the
# health probe -- per the DECISION's own instruction, ``pid_alive`` and the
# ``/health`` client are not mocked. The only thing faked is the wall clock
# (``_FakeClock``, the SAME fixture every other class in this module uses to
# push a lease past its TTL deterministically).
# ---------------------------------------------------------------------------


class _QuietHealthHandler(http.server.BaseHTTPRequestHandler):
    """Serves one fixed ``GET /health`` response. Silent (no per-request
    stderr line) so the suite's own output stays legible."""

    status_code = 200
    body = b'{"status": "ok", "db": "up"}'

    def do_GET(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's own naming
        self.send_response(self.status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002 — stdlib signature
        pass  # quiet


@contextlib.contextmanager
def _health_server(*, status_code: int = 200, body: bytes = b'{"status": "ok", "db": "up"}'):
    """A REAL ``127.0.0.1``-bound HTTP server answering ``GET /health`` with
    *status_code*/*body* on a background thread. Yields the bound port.

    Used both for the "expected identity" case (the default body, matching
    ``HealthHandler.java`` exactly) and the "answered by a different
    identity" case (a caller-supplied wrong-shaped *body*).
    """
    handler_cls = type(
        "_Handler", (_QuietHealthHandler,), {"status_code": status_code, "body": body}
    )
    server = http.server.HTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _closed_port() -> int:
    """A port number nothing is listening on: bind, then close WITHOUT
    ever calling ``listen()``, so a probe against it gets connection-refused
    deterministically (never a half-open backlog)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


def _live_pid() -> "subprocess.Popen[bytes]":
    """A REAL, currently-running child. Caller must terminate + reap it."""
    return subprocess.Popen(  # noqa: S603 — fixed argv, this interpreter
        [sys.executable, "-c", "import time; time.sleep(120)"],
    )


def _dead_pid() -> int:
    """A REAL, already-reaped, genuinely dead pid (spawn + wait), mirroring
    the established pattern (``TestDiscoverReapToctou``'s sibling harness /
    ``test_storage_service_daemon.py``'s identical fixture)."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])  # noqa: S603 — fixed argv, a genuinely dead pid
    proc.wait()
    return proc.pid


class TestStaleLeaseReaderGrace:
    def _registry(self, config_dir: Path, clock: _FakeClock, *, ttl: float = 1.0) -> ServiceRegistry:
        return ServiceRegistry(dir=config_dir, tier="storage_service", clock=clock, ttl=ttl)

    def test_stale_lease_alive_pid_healthy_port_is_resolvable(
        self, config_dir: Path, clock: _FakeClock,
    ) -> None:
        reg = self._registry(config_dir, clock)
        owner = _live_pid()
        try:
            with _health_server() as port:
                reg.publish(
                    "scope", endpoint={"host": "127.0.0.1", "port": port},
                    version="1", owner_token="A", payload={"supervisor_pid": owner.pid},
                )
                clock.advance(5.0)  # past ttl=1.0, well inside the 10x grace bound
                record = reg.discover("scope")
            assert record is not None, (
                "a stale lease with an alive pid and a healthy, correctly-"
                "identified port must still resolve (DECISION: reader-side "
                "grace)"
            )
            assert record.owner_token == "A"
        finally:
            owner.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                owner.wait(timeout=5)

    def test_stale_lease_dead_pid_is_down(
        self, config_dir: Path, clock: _FakeClock,
    ) -> None:
        reg = self._registry(config_dir, clock)
        dead = _dead_pid()
        # Port answers healthy throughout -- proves the PID check alone is
        # what denies grace here, not an incidental port failure.
        with _health_server() as port:
            reg.publish(
                "scope", endpoint={"host": "127.0.0.1", "port": port},
                version="1", owner_token="A", payload={"supervisor_pid": dead},
            )
            clock.advance(5.0)
            record = reg.discover("scope")
        assert record is None, (
            "a dead recorded pid must deny grace even with a healthy, "
            "correctly-identified port on the recorded endpoint"
        )

    def test_stale_lease_alive_pid_closed_port_is_down(
        self, config_dir: Path, clock: _FakeClock,
    ) -> None:
        reg = self._registry(config_dir, clock)
        owner = _live_pid()
        try:
            port = _closed_port()
            reg.publish(
                "scope", endpoint={"host": "127.0.0.1", "port": port},
                version="1", owner_token="A", payload={"supervisor_pid": owner.pid},
            )
            clock.advance(5.0)
            record = reg.discover("scope")
            assert record is None, (
                "an alive pid does not save a lease whose recorded port is "
                "closed -- both must succeed, or it is down"
            )
        finally:
            owner.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                owner.wait(timeout=5)

    def test_stale_lease_alive_pid_different_identity_on_port_is_down(
        self, config_dir: Path, clock: _FakeClock,
    ) -> None:
        """Port reuse: SOMETHING answers 200 on the recorded port, but not
        the expected service's ``/health`` shape (nexus-wo6sc's own
        constraint: verify identity, not just liveness)."""
        reg = self._registry(config_dir, clock)
        owner = _live_pid()
        try:
            with _health_server(status_code=200, body=b'{"hello": "world"}') as port:
                reg.publish(
                    "scope", endpoint={"host": "127.0.0.1", "port": port},
                    version="1", owner_token="A", payload={"supervisor_pid": owner.pid},
                )
                clock.advance(5.0)
                record = reg.discover("scope")
            assert record is None, (
                "a 200 from the recorded port that does not carry the "
                "expected service's /health shape must not grant grace -- "
                "pid reuse and port reuse are both real"
            )
        finally:
            owner.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                owner.wait(timeout=5)

    def test_fresh_lease_never_probes(
        self, config_dir: Path, clock: _FakeClock, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Only the stale path pays for the probe (CONSTRAINT). A fresh
        lease must resolve WITHOUT ever calling the health probe at all."""
        calls: list[tuple[str, int]] = []

        def _spy(host: str, port: int, *, timeout: float) -> bool:
            calls.append((host, port))
            return True

        monkeypatch.setattr(
            "nexus.daemon.service_registry._probe_health_identity", _spy,
        )
        reg = self._registry(config_dir, clock)
        reg.publish(
            "scope", endpoint={"host": "127.0.0.1", "port": 12345},
            version="1", owner_token="A", payload={"supervisor_pid": os.getpid()},
        )
        # No clock.advance(): the lease is still fresh.
        record = reg.discover("scope")
        assert record is not None
        assert calls == [], (
            f"a fresh lease must never reach the grace probe, got calls={calls}"
        )

    def test_too_stale_for_grace_is_down_even_with_alive_pid_and_healthy_port(
        self, config_dir: Path, clock: _FakeClock,
    ) -> None:
        """The staleness bound (STALE_LEASE_GRACE_MAX_TTL_MULTIPLE=10x ttl):
        past it, grace no longer applies at all, however healthy the pid and
        port look -- a lease this old is stale essentially forever, not
        mid-stall."""
        reg = self._registry(config_dir, clock, ttl=1.0)
        owner = _live_pid()
        try:
            with _health_server() as port:
                reg.publish(
                    "scope", endpoint={"host": "127.0.0.1", "port": port},
                    version="1", owner_token="A", payload={"supervisor_pid": owner.pid},
                )
                clock.advance(11.0)  # > 10 * ttl(1.0)
                record = reg.discover("scope")
            assert record is None, (
                "a lease more than STALE_LEASE_GRACE_MAX_TTL_MULTIPLE past "
                "its own ttl must be down regardless of pid/port health"
            )
        finally:
            owner.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                owner.wait(timeout=5)

    def test_no_supervisor_pid_in_payload_denies_grace(
        self, config_dir: Path, clock: _FakeClock,
    ) -> None:
        """A legacy/non-supervised lease (no ``supervisor_pid``) has nothing
        to confirm liveness against, so it is treated as down exactly as
        before this change -- mirrors ``reclaim_lease_if_dead_owner``'s
        identical guard."""
        reg = self._registry(config_dir, clock)
        with _health_server() as port:
            reg.publish(
                "scope", endpoint={"host": "127.0.0.1", "port": port},
                version="1", owner_token="A", payload={},
            )
            clock.advance(5.0)
            record = reg.discover("scope")
        assert record is None

    def test_shutting_down_marker_denies_grace_even_with_alive_pid_and_healthy_port(
        self, config_dir: Path, clock: _FakeClock,
    ) -> None:
        """TEST GAP (nexus-wo6sc review round, 2026-09-24). A published
        shutdown marker (``mark_shutting_down`` -- ``status="shutting_down"``)
        must never be resurrected by grace: the owner explicitly said stop
        resolving me, and an alive pid + a healthy port on the SAME
        endpoint (nothing stopped listening yet -- only the marker
        published) must not override that. Guards the
        ``record.status != "live"`` check at the top of
        ``_stale_lease_still_live`` -- delete that guard and this is the
        test that goes red, because without it the pid+health checks below
        it would otherwise happily pass."""
        reg = self._registry(config_dir, clock)
        owner = _live_pid()
        try:
            with _health_server() as port:
                published = reg.publish(
                    "scope", endpoint={"host": "127.0.0.1", "port": port},
                    version="1", owner_token="A", payload={"supervisor_pid": owner.pid},
                )
                reg.mark_shutting_down(published)
                clock.advance(5.0)  # past ttl=1.0, well inside the 10x grace bound
                record = reg.discover("scope")
            assert record is None, (
                "a published shutdown marker must deny grace even when the "
                "owner pid is alive and the port answers /health healthy -- "
                "the owner explicitly said stop resolving me"
            )
        finally:
            owner.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                owner.wait(timeout=5)

    def test_non_storage_service_tier_never_grants_grace(
        self, config_dir: Path, clock: _FakeClock,
    ) -> None:
        """``TIER_READER_GRACE`` is scoped to storage_service (DECISION
        text) -- another tier's TTL-expired lease is unaffected by this
        change even with an alive pid and a healthy port on that host/port
        pair, because aspect_worker publishes no such endpoint in real
        production and the primitive must not silently widen a tier's
        contract it was never asked to."""
        reg = ServiceRegistry(dir=config_dir, tier="aspect_worker", clock=clock, ttl=1.0)
        owner = _live_pid()
        try:
            with _health_server() as port:
                reg.publish(
                    "scope", endpoint={"host": "127.0.0.1", "port": port},
                    version="1", owner_token="A", payload={"supervisor_pid": owner.pid},
                )
                clock.advance(5.0)
                record = reg.discover("scope")
            assert record is None
        finally:
            owner.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                owner.wait(timeout=5)


# ---------------------------------------------------------------------------
# Windows conformance properties (RDR-224, nexus-f9bgu.19).
#
# Three properties, each with a branch that is Windows-specific:
#
# 1. The hard kill of a pid that is already gone is not an error. On Windows
#    ``os.kill`` of an exited pid raises ``OSError: [WinError 87]``, which the
#    stop sites' ``except (ProcessLookupError, PermissionError)`` missed.
# 2. ``stop_storage_service`` returns only once the supervisor AND the engine
#    have exited, including after a hard kill (``SIGKILL`` and
#    ``TerminateProcess`` both return before the process has left the table).
# 3. The lease file is replaced under concurrent readers and every read gets a
#    whole lease. ``os.replace`` onto, and ``unlink`` of, a file another process
#    holds open fails with ``PermissionError`` on Windows (Python opens files
#    without ``FILE_SHARE_DELETE``), and the reader's own open can fail the same
#    way mid-replace, which ``_read_record`` reads as "no lease".
#
# Every Windows arm runs on every host with the platform injected; the one real
# Win32 behaviour no injection can stand in for (a Job Object taking the engine
# down with its supervisor) is a Windows-only test, counted by
# ``TestWindowsRunIsNotVacuous``.
# ---------------------------------------------------------------------------


#: (error, the platform whose arm treats it as a gone pid). The platform is part of the
#: case because ``hard_kill_pid`` swallows only the gone-pid errors OF ITS PLATFORM
#: (nexus-f9bgu.33, review m3): ``EINVAL`` is a gone pid on Windows and a bad signal on POSIX.
_GONE_PID_ERRORS = [
    pytest.param(ProcessLookupError(3, "no such process"), "linux", id="posix-esrch"),
    pytest.param(PermissionError(13, "not permitted"), "linux", id="eperm"),
    # What CPython raises on Windows for a pid that no longer exists. The
    # fourth argument is the winerror, which non-Windows builds accept and drop.
    pytest.param(OSError(22, "The parameter is incorrect", None, 87), "win32", id="windows-winerror-87"),
]


class TestHardKillOfAGonePid:
    """Property 1. ``hard_kill_pid`` is the one place the platform's hard kill
    is sent, and no site that sends it may raise for a pid that is gone."""

    @pytest.mark.parametrize(("exc", "platform"), _GONE_PID_ERRORS)
    def test_a_gone_or_foreign_pid_is_reported_not_raised(self, exc: OSError, platform: str) -> None:
        with patch_in("nexus.daemon.service_registry", "os.kill", side_effect=exc):
            assert hard_kill_pid(424246, platform=platform) is False

    def test_a_live_child_is_killed(self) -> None:
        proc = _live_pid()
        try:
            assert hard_kill_pid(proc.pid) is True
            assert proc.wait(timeout=30) == _KILLED_RC
        finally:
            with contextlib.suppress(OSError):
                proc.kill()
            proc.wait(timeout=5)

    @pytest.mark.parametrize(("exc", "_platform"), _GONE_PID_ERRORS)
    def test_terminate_pids_survives_a_pid_that_vanished_before_the_kill(
        self, exc: OSError, _platform: str, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("nexus.daemon.service_registry.pid_alive", lambda _pid: True)
        monkeypatch.setattr("nexus.daemon.service_registry.process_state", lambda _pid: "D")
        monkeypatch.setattr("nexus.daemon.service_registry._POST_KILL_SETTLE_S", 0.05)
        # The Windows graceful arm, scripted, so the only os.kill is the hard one.
        with patch_in("nexus.daemon.service_registry", "os.kill", side_effect=exc):
            stubborn = terminate_pids(
                [424242], grace_s=0.05, platform="win32", console_api=_ScriptedConsoleApi(),
            )
        assert stubborn == [424242]

    def test_no_stop_site_sends_a_raw_os_kill(self) -> None:
        """The helper is only a fix while nothing bypasses it. A raw
        ``os.kill`` in either function would put the narrow ``except`` back."""

        def raw_kills(module: Any, name: str) -> list[int]:
            tree = ast.parse(inspect.getsource(module))
            fn = next(
                n for n in ast.walk(tree)
                if isinstance(n, ast.FunctionDef) and n.name == name
            )
            return [
                c.lineno for c in ast.walk(fn)
                if isinstance(c, ast.Call)
                and isinstance(c.func, ast.Attribute)
                and c.func.attr == "kill"
                and isinstance(c.func.value, ast.Name)
                and c.func.value.id == "os"
            ]

        assert raw_kills(sr, "terminate_pids") == []
        assert raw_kills(ssd, "stop_storage_service") == []
        # Non-vacuity: the scan does find a raw kill where one is known to be.
        assert raw_kills(sr, "hard_kill_pid") != []


class TestWaitForExit:
    def test_returns_empty_once_every_pid_has_exited(self) -> None:
        proc = subprocess.Popen(  # noqa: S603 — fixed argv, this interpreter
            [sys.executable, "-c", "import time; time.sleep(0.5)"],
        )
        try:
            t0 = time.monotonic()
            assert wait_for_exit([proc.pid], timeout_s=30.0, poll_s=0.05) == []
            assert time.monotonic() - t0 >= 0.3, "it must actually have waited for the exit"
        finally:
            with contextlib.suppress(OSError):
                proc.kill()
            proc.wait(timeout=5)

    def test_returns_the_pids_still_running_at_the_deadline(self) -> None:
        proc = _live_pid()
        try:
            assert wait_for_exit([proc.pid], timeout_s=0.3, poll_s=0.05) == [proc.pid]
        finally:
            with contextlib.suppress(OSError):
                proc.kill()
            proc.wait(timeout=5)


# -- Property 2: stop returns only after BOTH processes exited ---------------

_SUPERVISOR_STANDIN = r'''
import json, os, subprocess, sys, time
from pathlib import Path

cd = Path(sys.argv[-1])  # argv ends "... daemon service start --foreground --config-dir <cd>"
me = os.getpid()
flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
# The BASE interpreter, not sys.executable: inside a Windows venv that is a
# launcher that spawns the real python as a child, so the pid recorded for the
# engine would not be the pid the engine's own getpid() reports.
engine = subprocess.Popen(
    [getattr(sys, "_base_executable", sys.executable), str(cd / "engine_standin.py")],
    creationflags=flags,
)
job = None
if os.environ.get("STANDIN_JOB") == "1":
    from nexus.util import win_job
    job = win_job.create_job()
    assert job is not None and win_job.assign_process(job, engine.pid)
# Atomic: the harness polls for ready.json's EXISTENCE and then parses it, so a plain
# write_text lets it read the file empty between create and write (measured on Windows,
# nexus-f9bgu.44: a JSONDecodeError in one run of three).
(cd / "ready.tmp").write_text(json.dumps({"supervisor": me, "engine": engine.pid}))
os.replace(cd / "ready.tmp", cd / "ready.json")
ignore = os.environ.get("STANDIN_IGNORE") == "1"
# The harness (the pytest process) may die before its cleanup runs; a stand-in that only
# waits for its stop file then polls forever as an orphan (one ran 13 hours, 2026-10-31).
# POSIX only: on Windows os.kill(pid, 0) would TerminateProcess the harness.
_harness = int(os.environ.get("STANDIN_HARNESS_PID") or 0)
def harness_gone():
    if os.name == "nt" or not _harness:
        return False
    try:
        os.kill(_harness, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False
ticks = 0
while True:
    ticks += 1
    if ticks % 50 == 0 and harness_gone():
        sys.exit(3)
    if not ignore and (cd / f"stop-{me}").exists():
        (cd / f"stop-{engine.pid}").write_text("x")
        engine.wait()
        (cd / "supervisor_exit.txt").write_text(repr(time.time()))
        sys.exit(0)
    time.sleep(0.02)
'''

_ENGINE_STANDIN = r'''
import os, sys, time
from pathlib import Path

cd = Path(__file__).parent
stop = cd / f"stop-{os.getpid()}"
# The harness (the pytest process) may die before its cleanup runs; a stand-in that only
# waits for its stop file then polls forever as an orphan (one ran 13 hours, 2026-10-31).
# POSIX only: on Windows os.kill(pid, 0) would TerminateProcess the harness.
_harness = int(os.environ.get("STANDIN_HARNESS_PID") or 0)
def harness_gone():
    if os.name == "nt" or not _harness:
        return False
    try:
        os.kill(_harness, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False
ticks = 0
while not stop.exists():
    ticks += 1
    if ticks % 50 == 0 and harness_gone():
        sys.exit(3)
    time.sleep(0.02)
if os.environ.get("STANDIN_ENGINE_IGNORE") == "1":
    time.sleep(120)
time.sleep(float(os.environ.get("STANDIN_ENGINE_DELAY", "1.0")))
(cd / "engine_exit.txt").write_text(repr(time.time()))
'''


@pytest.mark.skipif(_WIN, reason="the harness check is POSIX only: os.kill(pid, 0) on Windows terminates the pid")
@pytest.mark.parametrize("script", ["supervisor", "engine"])
def test_a_stand_in_whose_harness_died_exits_instead_of_polling_forever(tmp_path: Path, script: str) -> None:
    """A pytest run killed before ``_Stack.close`` left the engine stand-in polling for
    a stop file that never came (an orphan under launchd for 13 hours, 2026-10-31).
    Each stand-in now exits once the harness pid it was given is gone."""
    harness = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])  # noqa: S603
    (tmp_path / "engine_standin.py").write_text(_ENGINE_STANDIN, encoding="utf-8")
    (tmp_path / "supervisor_standin.py").write_text(_SUPERVISOR_STANDIN, encoding="utf-8")
    argv = [sys.executable, str(tmp_path / f"{script}_standin.py")]
    if script == "supervisor":
        argv += ["daemon", "service", "start", "--foreground", "--config-dir", str(tmp_path)]
    env = {**os.environ, "STANDIN_HARNESS_PID": str(harness.pid), "STANDIN_IGNORE": "1"}
    child = subprocess.Popen(argv, env=env)  # noqa: S603
    engine_pid = None
    try:
        if script == "supervisor":
            settle(lambda: not (tmp_path / "ready.json").exists() and "no ready.json", 30.0, what="the supervisor's start")
            engine_pid = json.loads((tmp_path / "ready.json").read_text(encoding="utf-8"))["engine"]
        # A dwell on a real process: the stand-in checks harness_gone() every 50 ticks of 20 ms, about
        # 1 s, and writes nothing a test could settle on, so 1.5 s spans at least one check.
        time.sleep(1.5)
        assert child.poll() is None, "non-vacuity: the stand-in waits while its harness lives"
        harness.kill()
        harness.wait(timeout=10)
        assert child.wait(timeout=10) == 3
        if engine_pid is not None:
            settle(lambda: pid_running(engine_pid) and {"engine_pid": engine_pid}, 10.0, what="the supervisor's engine child's exit")
    finally:
        for p in (child, harness):
            with contextlib.suppress(OSError):
                p.kill()
        if engine_pid is not None:  # a pid from ready.json: only while it is still this test's stand-in (nexus-xzorj)
            kill_if_identity(engine_pid, str(tmp_path / "engine_standin.py"))


class _StopFileConsoleApi(_ScriptedConsoleApi):
    """The scripted Windows console, where a "CTRL_BREAK" is a file the stand-in
    polls for. Delivers the stop through the same call sequence the real send
    makes, without a console, so the same test runs on every host."""

    def __init__(self, stand_in_dir: Path) -> None:
        super().__init__()
        self._dir = stand_in_dir

    def generate_ctrl_break(self, pid: int) -> tuple[bool, int]:
        (self._dir / f"stop-{pid}").write_text("x", encoding="utf-8")
        return super().generate_ctrl_break(pid)


class _Stack:
    """A supervisor stand-in and its engine child, spawned from scripts in
    *dir*. The supervisor's argv ends ``daemon service start --foreground
    --config-dir <dir>``, which is what ``storage_service_stack_matcher`` keys
    on, so the process-table sweep sees it as the real one."""

    def __init__(self, directory: Path, **env: str) -> None:
        self.dir = directory
        (directory / "engine_standin.py").write_text(_ENGINE_STANDIN, encoding="utf-8")
        script = directory / "supervisor_standin.py"
        script.write_text(_SUPERVISOR_STANDIN, encoding="utf-8")
        self.proc = subprocess.Popen(  # noqa: S603 — fixed argv, this interpreter
            [sys.executable, str(script), "daemon", "service", "start", "--foreground",
             "--config-dir", str(directory)],
            env={**os.environ, "STANDIN_HARNESS_PID": str(os.getpid()), **env},
            **_OWN_GROUP,
        )
        ready = directory / "ready.json"
        read: list[dict] = []

        def _not_up() -> str:
            if self.proc.poll() is not None:
                pytest.fail(f"the stand-in supervisor exited {self.proc.returncode} before it came up")
            # os.replace is atomic, but on Windows a read that lands while the rename is still
            # settling can be refused with a sharing violation (PermissionError, develop CI
            # win-release 2026-10-29): retry the read inside the same deadline.
            try:
                read.append(json.loads(ready.read_text(encoding="utf-8")))
            except FileNotFoundError:
                return "no ready.json"
            except (PermissionError, json.JSONDecodeError):
                return "ready.json not readable yet"
            return ""

        try:
            settle(_not_up, 60.0, interval=0.05, what="the stand-in stack")
        except BaseException:
            self.close()
            raise
        info = read[-1]
        self.supervisor: int = info["supervisor"]
        self.engine: int = info["engine"]

    def publish_lease(self, *, with_supervisor_pid: bool = True) -> None:
        ServiceRegistry(dir=self.dir, tier="storage_service").publish(
            service_identity(),
            endpoint={"pid": self.engine, "host": "127.0.0.1", "port": 1},
            version="1",
            owner_token="standin",
            payload={"supervisor_pid": self.supervisor} if with_supervisor_pid else {},
        )

    def close(self) -> None:
        for pid in (getattr(self, "engine", None), self.proc.pid):
            if pid is not None:
                        hard_kill_pid(pid)
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            self.proc.wait(timeout=10)


def _delayed_hard_kill(delay_s: float):
    """A ``hard_kill_pid`` that delivers late, like the real one: the kill is
    accepted now and the process leaves the table a moment afterwards."""
    real = hard_kill_pid

    def fake(pid: int, **kwargs: Any) -> bool:
        timer = threading.Timer(delay_s, real, args=(pid,), kwargs=kwargs)
        timer.daemon = True
        timer.start()
        return True

    return fake


class TestStopReturnsAfterBothProcessesExit:
    """Property 2. A stop is confirmed by the targets' EXIT, never by the send
    or by the kill's return (RDR-224, nexus-f9bgu.19). The stand-ins stand for
    the supervisor and the engine; the code under test is the real
    ``stop_storage_service`` and ``request_graceful_stop`` with the Windows
    console scripted, so it runs unchanged on every host."""

    @pytest.fixture
    def directory(self, config_dir: Path) -> Path:
        return config_dir

    def test_graceful_stop_returns_after_the_engine_and_then_the_supervisor_exited(
        self, directory: Path,
    ) -> None:

        stack = _Stack(directory, STANDIN_ENGINE_DELAY="1.0")
        try:
            stack.publish_lease()
            api = _StopFileConsoleApi(directory)
            t0 = time.time()
            outcome = ssd.stop_storage_service(
                config_dir=directory, platform="win32", console_api=api,
            )
            t_return = time.time()
            # The property: nothing of the stack is running when stop returns.
            assert pid_running(stack.supervisor) is False
            assert pid_running(stack.engine) is False
            engine_exit = float((directory / "engine_exit.txt").read_text(encoding="utf-8"))
            supervisor_exit = float((directory / "supervisor_exit.txt").read_text(encoding="utf-8"))
            slack = 0.1  # clock granularity across processes
            assert t0 + 0.8 <= engine_exit, "the engine's own 1 s shutdown must have been waited for"
            assert engine_exit <= supervisor_exit + slack <= t_return + 2 * slack
            # Non-vacuity: the stop went through the break channel, to the supervisor only.
            assert api.sent == [stack.supervisor]
            assert outcome.source == "lease"
            assert stack.supervisor in outcome.pids
            assert outcome.stubborn == ()
        finally:
            stack.close()

    def test_a_supervisor_that_ignores_the_break_is_hard_killed_and_stop_waits_for_the_exit(
        self, directory: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:

        monkeypatch.setattr(ssd, "_SUPERVISOR_STOP_GRACE", 0.5)
        # The kill is accepted now and lands 0.6 s later. A stop that reports
        # on the send, not the exit, returns with the supervisor still running.
        monkeypatch.setattr(ssd, "hard_kill_pid", _delayed_hard_kill(0.6))
        stack = _Stack(directory, STANDIN_IGNORE="1")
        try:
            stack.publish_lease()
            api = _StopFileConsoleApi(directory)
            outcome = ssd.stop_storage_service(
                config_dir=directory, platform="win32", console_api=api,
            )
            assert pid_running(stack.supervisor) is False, (
                "stop returned while the supervisor it hard-killed was still running"
            )
            assert api.sent == [stack.supervisor]
            assert stack.supervisor in outcome.pids
            assert outcome.stubborn == ()
        finally:
            stack.close()

    def test_an_engine_that_ignores_the_break_is_hard_killed_and_stop_waits_for_the_exit(
        self, directory: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The lease names no supervisor (a legacy lease), so the engine itself
        is the target: the Windows engine arm of ``stop_storage_service``."""

        monkeypatch.setattr(ssd, "_GRACEFUL_STOP_TIMEOUT", 0.5)
        monkeypatch.setattr(ssd, "hard_kill_pid", _delayed_hard_kill(0.6))
        stack = _Stack(directory, STANDIN_IGNORE="1", STANDIN_ENGINE_IGNORE="1")
        try:
            # The engine stand-in only reacts to its own stop file; the
            # supervisor ignores its break, so nothing but the hard kill stops it.
            stack.publish_lease(with_supervisor_pid=False)
            # Take the supervisor out of the picture so the engine is the lease's
            # only live target.
            hard_kill_pid(stack.supervisor)
            stack.proc.wait(timeout=30)
            api = _StopFileConsoleApi(directory)
            outcome = ssd.stop_storage_service(
                config_dir=directory, platform="win32", console_api=api,
            )
            assert pid_running(stack.engine) is False, (
                "stop returned while the engine it hard-killed was still running"
            )
            assert api.sent == [stack.engine]
            assert stack.engine in outcome.pids
            assert outcome.stubborn == ()
        finally:
            stack.close()

    @_windows_only("a Job Object is real Win32 behaviour; the injected tests above cover the stop ladder")
    def test_hard_killing_the_supervisor_takes_its_job_engine_with_it(
        self, directory: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The Windows reason the stop does not wait on the engine after a hard
        kill: the supervisor's ``KILL_ON_JOB_CLOSE`` job dies with it. Real
        ``CreateJobObject``, real ``TerminateProcess``, the product's own
        ``win_job`` helpers in the stand-in."""

        monkeypatch.setattr(ssd, "_SUPERVISOR_STOP_GRACE", 1.0)
        stack = _Stack(directory, STANDIN_IGNORE="1", STANDIN_JOB="1")
        try:
            stack.publish_lease()
            api = _StopFileConsoleApi(directory)
            outcome = ssd.stop_storage_service(
                config_dir=directory, platform="win32", console_api=api,
            )
            assert pid_running(stack.supervisor) is False
            settle(
                lambda: pid_running(stack.engine) and "engine alive", 10.0, interval=0.05,
                what="the job engine after its supervisor's hard kill (KILL_ON_JOB_CLOSE):",
            )
            assert outcome.stubborn == ()
        finally:
            stack.close()


# -- Property 3: the lease is replaced under concurrent readers ---------------


class _SleepClock:
    """Injected ``monotonic`` and ``sleep``: sleeping advances the clock, so a
    bounded retry loop runs to its budget at once and deterministically."""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.t

    def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.t += delay


def _sharing_violation() -> PermissionError:
    # What a Windows open/replace/unlink raises while another handle is open
    # without FILE_SHARE_DELETE (winerror 32 or 5), as seen from Python.
    return PermissionError(13, "The process cannot access the file because it is being used by another process")


class TestLeaseReplaceUnderConcurrentReaders:
    """Property 3. The lease file is replaced once a second while readers
    elsewhere hold it open, and every read returns a whole lease.

    The injected tests drive the Windows branch on every host; the real stress
    test below it is the measurement: on native Windows it is the one that
    fails without the retry (nexus-f9bgu.19)."""

    SCOPE = "s"

    def _registry(
        self, config_dir: Path, platform: str, sc: _SleepClock, **kw: Any,
    ) -> ServiceRegistry:
        return ServiceRegistry(
            dir=config_dir, tier="storage_service", platform=platform,
            monotonic=sc.monotonic, sleep=sc.sleep, **kw,
        )

    def _published(self, reg: ServiceRegistry) -> LeaseRecord:
        return reg.publish(
            self.SCOPE, endpoint={"host": "127.0.0.1", "port": 1}, version="1", owner_token="t",
        )

    # -- the writer -----------------------------------------------------------

    def test_windows_replace_retries_a_sharing_violation_until_it_lands(
        self, config_dir: Path,
    ) -> None:
        clock = _SleepClock()
        reg = self._registry(config_dir, "win32", clock)
        record = self._published(reg)
        real_replace, failures = os.replace, [3]

        def flaky(src: str, dst: str) -> None:
            if failures[0]:
                failures[0] -= 1
                raise _sharing_violation()
            real_replace(src, dst)

        with patch_in("nexus.daemon.service_registry", "os.replace", flaky):
            refreshed = reg.heartbeat(record)

        assert failures[0] == 0 and len(clock.sleeps) == 3
        on_disk = reg._read_record(self.SCOPE)
        assert on_disk is not None and on_disk.heartbeat_epoch == refreshed.heartbeat_epoch
        assert list(config_dir.glob("*.tmp")) == [], "a retried replace must not leave its temp file"

    def test_windows_replace_gives_up_after_its_budget_and_leaves_the_old_lease_whole(
        self, config_dir: Path,
    ) -> None:
        clock = _SleepClock()
        reg = self._registry(config_dir, "win32", clock)
        record = self._published(reg)
        with patch_in("nexus.daemon.service_registry", "os.replace", side_effect=_sharing_violation()):
            with pytest.raises(PermissionError):
                reg.heartbeat(record)
        assert _WINDOWS_SHARING_RETRY_BUDGET_S <= clock.t < _WINDOWS_SHARING_RETRY_BUDGET_S + 0.2, f"gave up after {clock.t:.3f}s, budget {_WINDOWS_SHARING_RETRY_BUDGET_S}"
        assert list(config_dir.glob("*.tmp")) == []
        on_disk = reg._read_record(self.SCOPE)
        assert on_disk is not None and on_disk.heartbeat_epoch == record.heartbeat_epoch

    def test_posix_replace_permission_error_is_raised_at_once(self, config_dir: Path) -> None:
        clock = _SleepClock()
        reg = self._registry(config_dir, "linux", clock)
        record = self._published(reg)
        with patch_in("nexus.daemon.service_registry", "os.replace", side_effect=_sharing_violation()) as replace:
            with pytest.raises(PermissionError):
                reg.heartbeat(record)
        assert replace.call_count == 1 and clock.sleeps == [], (
            "off Windows a PermissionError is a real permission problem, not a sharing violation to wait out"
        )

    # -- the reader -----------------------------------------------------------

    def _flaky_read(self, failures: list[int]):
        real = Path.read_text

        def read(self_: Path, *a: Any, **k: Any) -> str:
            if self_.name.startswith("storage_service_addr.") and failures[0]:
                failures[0] -= 1
                raise _sharing_violation()
            return real(self_, *a, **k)

        return read

    def test_windows_reader_retries_a_sharing_violation_and_returns_the_whole_lease(
        self, config_dir: Path,
    ) -> None:
        clock = _SleepClock()
        reg = self._registry(config_dir, "win32", clock)
        self._published(reg)
        failures = [2]
        with patch.object(Path, "read_text", self._flaky_read(failures)):
            found = reg.discover(self.SCOPE)
        assert failures[0] == 0 and len(clock.sleeps) == 2
        assert found is not None and found.owner_token == "t", (
            "a reader that lost the open race must retry, not report the service as not running"
        )

    def test_windows_reader_gives_up_to_a_miss_after_its_budget(self, config_dir: Path) -> None:
        clock = _SleepClock()
        reg = self._registry(config_dir, "win32", clock)
        self._published(reg)
        with patch.object(Path, "read_text", self._flaky_read([10**9])):
            assert reg.discover(self.SCOPE) is None
        assert _WINDOWS_SHARING_RETRY_BUDGET_S <= clock.t < _WINDOWS_SHARING_RETRY_BUDGET_S + 0.2

    def test_posix_reader_permission_error_is_a_miss_with_no_retry(self, config_dir: Path) -> None:
        clock = _SleepClock()
        reg = self._registry(config_dir, "linux", clock)
        self._published(reg)
        failures = [1]
        with patch.object(Path, "read_text", self._flaky_read(failures)):
            assert reg.discover(self.SCOPE) is None
        assert failures[0] == 0 and clock.sleeps == []

    # -- the unlinks (relinquish, reap) ----------------------------------------

    def _flaky_unlink(self, failures: list[int]):
        real = Path.unlink

        def unlink(self_: Path, *a: Any, **k: Any) -> None:
            if self_.name.startswith("storage_service_addr.") and failures[0]:
                failures[0] -= 1
                raise _sharing_violation()
            real(self_, *a, **k)

        return unlink

    def test_windows_relinquish_retries_the_unlink_so_the_lease_really_goes(
        self, config_dir: Path,
    ) -> None:
        clock = _SleepClock()
        reg = self._registry(config_dir, "win32", clock)
        record = self._published(reg)
        failures = [2]
        with patch.object(Path, "unlink", self._flaky_unlink(failures)):
            reg.relinquish(record)
        assert failures[0] == 0
        assert reg._read_record(self.SCOPE) is None, (
            "relinquish swallowed the sharing violation and left the lease on disk"
        )

    def test_windows_reap_retries_the_unlink_of_an_expired_lease(self, config_dir: Path) -> None:
        clock, wall = _SleepClock(), _FakeClock()
        reg = self._registry(config_dir, "win32", clock, clock=wall, ttl=1.0)
        self._published(reg)
        wall.advance(5.0)
        failures = [2]
        with patch.object(Path, "unlink", self._flaky_unlink(failures)):
            assert reg.discover(self.SCOPE) is None
        assert failures[0] == 0
        assert not (config_dir / f"storage_service_addr.{self.SCOPE}").exists()

    # -- the measurement --------------------------------------------------------

    _READER = r'''
import json, sys, time
from pathlib import Path
from nexus.daemon.service_registry import ServiceRegistry

directory, scope, stop = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
reg = ServiceRegistry(dir=directory, tier="storage_service")
reads = misses = 0
epochs, errors = set(), []
print("ready", flush=True)
while not stop.exists():
    try:
        rec = reg.discover(scope)
    except BaseException as exc:
        errors.append(repr(exc))
        break
    reads += 1
    if rec is None:
        misses += 1
    else:
        epochs.add(rec.heartbeat_epoch)
    time.sleep(0.001)  # 1000 reads a second each: far beyond any real poller
print(json.dumps({"reads": reads, "misses": misses, "epochs": len(epochs), "errors": errors[:3]}))
'''

    #: Each replace costs about 15 ms on Windows while four readers spin on the
    #: file (measured, nexus-f9bgu.19), so this stays in the hundreds.
    REPLACES = 1000
    PROCESS_READERS = 2
    THREAD_READERS = 2

    def test_every_read_returns_a_whole_lease_while_the_writer_replaces_it(
        self, config_dir: Path, tmp_path: Path,
    ) -> None:
        """REAL files, REAL processes, no injection, on every host. The writer
        re-stamps the lease (a temp file and an ``os.replace``) as fast as it
        can while two reader processes and two reader threads loop on
        ``discover``. A read that is not a whole lease is a service reported as
        not running; a writer that raises is a heartbeat that stops."""
        # A long TTL: the property is about a replace, so a writer starved of
        # the CPU by its own readers for longer than the 3 s default must not
        # turn into an "expired lease" miss (it did, once in 160k reads).
        reg = ServiceRegistry(dir=config_dir, tier="storage_service", ttl=300.0)
        record = reg.publish(
            self.SCOPE, endpoint={"host": "127.0.0.1", "port": 1}, version="1", owner_token="t",
        )
        stop = tmp_path / "stop"
        procs = [
            subprocess.Popen(  # noqa: S603 — fixed argv, this interpreter
                [sys.executable, "-c", self._READER, str(config_dir), self.SCOPE, str(stop)],
                stdout=subprocess.PIPE, text=True, encoding=PYTHON_CHILD_ENCODING,
            )
            for _ in range(self.PROCESS_READERS)
        ]
        stop_threads = threading.Event()
        thread_tallies: list[dict[str, Any]] = [
            {"reads": 0, "misses": 0, "epochs": set(), "errors": []} for _ in range(self.THREAD_READERS)
        ]

        def thread_reader(tally: dict[str, Any]) -> None:
            r = ServiceRegistry(dir=config_dir, tier="storage_service")
            while not stop_threads.is_set():
                try:
                    rec = r.discover(self.SCOPE)
                except BaseException as exc:  # noqa: BLE001 — the tally is the assertion
                    tally["errors"].append(repr(exc))
                    return
                tally["reads"] += 1
                if rec is None:
                    tally["misses"] += 1
                else:
                    tally["epochs"].add(rec.heartbeat_epoch)
                time.sleep(0.001)  # as the reader processes: far beyond any real poller

        threads = [threading.Thread(target=thread_reader, args=(t,), daemon=True) for t in thread_tallies]
        writer_errors: list[str] = []
        results: list[dict[str, Any]] = []
        try:
            for proc in procs:
                assert proc.stdout is not None
                assert proc.stdout.readline().strip() == "ready", "a reader process did not start"
            for t in threads:
                t.start()
            for _ in range(self.REPLACES):
                try:
                    record = reg.heartbeat(record)
                except BaseException:  # noqa: BLE001 — the tally is the assertion
                    writer_errors.append(traceback.format_exc())
                    break
        finally:
            stop.write_text("x", encoding="utf-8")
            stop_threads.set()
            for t in threads:
                t.join(timeout=30)
            for proc in procs:
                try:
                    out, _ = proc.communicate(timeout=60)
                    results.append(json.loads(out.strip().splitlines()[-1]))
                except Exception:  # noqa: BLE001 — a dead reader is reported below
                    proc.kill()
                    results.append({"reads": 0, "misses": 0, "epochs": 0, "errors": ["reader process died"]})
        results += [
            {"reads": t["reads"], "misses": t["misses"], "epochs": len(t["epochs"]), "errors": t["errors"]}
            for t in thread_tallies
        ]

        assert writer_errors == [], f"the writer's replace failed under readers: {writer_errors}"
        for r in results:
            assert r["errors"] == [], f"a reader raised: {r}"
            assert r["misses"] == 0, f"a reader saw no lease while one was being replaced: {r}"
            # Non-vacuity: the reader saw at least three different leases, so it
            # read while the writer replaced them. The read count only shows the
            # reader ran; a fixed floor near the run's own count failed on a
            # loaded CI host (49 reads, 47 epochs, 0 misses), so it stays small.
            assert r["epochs"] >= 3 and r["reads"] >= 5, f"a reader barely overlapped the writer: {r}"


# ---------------------------------------------------------------------------
# Non-vacuity floor for the Windows run (RDR-224, nexus-f9bgu.19).
#
# A suite that skips itself on a platform passes there having proved nothing,
# which is the failure this floor exists to catch: "the supervisor conformance
# suite runs on Windows" must not be satisfiable by a run that skipped most of
# it. The census is static (from the module, not the session) so a ``-k``
# selection cannot move it. Every platform skip in this file goes through
# ``_posix_only`` / ``_windows_only``, which register it; the sets below are
# what a Windows run skips and what any other run skips.
# ---------------------------------------------------------------------------


def _declared_tests() -> dict[str, Any]:
    found: dict[str, Any] = {}
    for cls_name, cls in list(globals().items()):
        if inspect.isclass(cls) and cls_name.startswith("Test"):
            for name, fn in inspect.getmembers(cls, inspect.isfunction):
                if name.startswith("test_"):
                    found[f"{cls_name}.{name}"] = fn
    return found


class TestWindowsRunIsNotVacuous:
    #: Most tests a native-Windows run of this file may skip. Raising it is a
    #: decision: say why in the skip's reason and here.
    MAX_WINDOWS_SKIPS = 4
    #: Fewest test functions a native-Windows run must actually execute.
    MIN_WINDOWS_RUN = 60

    def test_every_declared_platform_skip_names_a_test_that_exists(self) -> None:
        tests = _declared_tests()
        assert set(_POSIX_ONLY) <= set(tests), set(_POSIX_ONLY) - set(tests)
        assert set(_WINDOWS_ONLY) <= set(tests), set(_WINDOWS_ONLY) - set(tests)
        # Non-vacuity of the registry itself: it is not empty.
        assert _POSIX_ONLY and _WINDOWS_ONLY

    def test_no_test_skips_on_a_platform_without_being_declared(self) -> None:
        declared = set(_POSIX_ONLY) | set(_WINDOWS_ONLY)
        undeclared = [
            name for name, fn in _declared_tests().items()
            if any(m.name in ("skip", "skipif") for m in getattr(fn, "pytestmark", []))
            and name not in declared
        ]
        assert undeclared == [], (
            f"skip markers not registered through _posix_only/_windows_only: {undeclared}"
        )

    def test_a_windows_run_skips_few_and_runs_many(self) -> None:
        total = len(_declared_tests())
        windows_skips = len(_POSIX_ONLY)
        assert windows_skips <= self.MAX_WINDOWS_SKIPS, (
            f"a Windows run would skip {windows_skips} of {total}: {sorted(_POSIX_ONLY)}"
        )
        assert total - windows_skips >= self.MIN_WINDOWS_RUN, (
            f"a Windows run would execute only {total - windows_skips} of {total} test functions"
        )

    def test_every_other_platform_runs_all_but_the_windows_only_tests(self) -> None:
        total = len(_declared_tests())
        assert total - len(_WINDOWS_ONLY) >= self.MIN_WINDOWS_RUN

    def test_the_windows_arms_are_not_among_the_skips(self) -> None:
        """The injected Windows arms are what runs on Linux and macOS; if one
        of them were marked POSIX-only the Windows branch would be covered
        nowhere but on a Windows host."""
        arms = [
            "TestGracefulStopChannel.test_windows_never_reaches_os_kill_and_sends_ctrl_break",
            "TestGracefulStopChannel.test_windows_cross_session_is_a_refusal_with_both_sessions",
            "TestHardKillOfAGonePid.test_a_gone_or_foreign_pid_is_reported_not_raised",
            "TestStopReturnsAfterBothProcessesExit."
            "test_graceful_stop_returns_after_the_engine_and_then_the_supervisor_exited",
            "TestLeaseReplaceUnderConcurrentReaders."
            "test_windows_replace_retries_a_sharing_violation_until_it_lands",
            "TestLeaseReplaceUnderConcurrentReaders."
            "test_every_read_returns_a_whole_lease_while_the_writer_replaces_it",
        ]
        tests = _declared_tests()
        for arm in arms:
            assert arm in tests, arm
            assert arm not in _POSIX_ONLY and arm not in _WINDOWS_ONLY, arm


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="Windows arms faulthandler instead of an interval timer")
def test_the_per_test_watchdog_is_armed_for_this_file() -> None:
    """A hang here fails instead of stalling the run (tests/daemon/_watchdog.py)."""
    assert signal.getitimer(signal.ITIMER_REAL)[0] > 0, (
        "the autouse watchdog fixture did not arm for this module: check WATCHED_MODULES"
    )
