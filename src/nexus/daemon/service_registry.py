# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-149: the leased / fenced / atomic service-registry substrate.

ONE pure, deterministic, tier-agnostic primitive for ephemeral local
service lifecycle. T1, T2 and T3 each migrate onto it (RDR-149 P2-P5),
parameterized only by a scope key (uid for T2/T3, session-id for T1) and
a tier file prefix. No tier-specific code lives here.

The primitive replaces three divergent bespoke implementations (pid
sweeps, PPID walks, per-tier election) with one mechanism whose parts
subsume the per-tier features that drifted apart:

- **Lease, not PID.** Identity is a server-unique ``owner_token``
  (uuid4 per owner instance); liveness is TTL freshness on a wall-clock
  heartbeat stamp. A dead owner's lease simply ages out past ``ttl`` no
  matter what the kernel does with its pid -> pid-reuse immunity for
  free, and "process alive" is no longer conflated with "endpoint live".
- **Heartbeat == self-heal == reap.** The owner re-stamps the lease every
  ``heartbeat_interval``; that same re-stamp re-creates a transiently
  lost record (RF-1, the RDR-140 re-assert), and a reader treats an
  expired lease as absent and unlinks it (orphan reap).
- **Monotonic generation fencing.** Each publish bumps a per-scope
  ``generation`` counter under the election flock (read-increment-write,
  RF-3). A stale lower-generation owner can neither overwrite nor unlink
  a newer higher-generation owner's record (CA-4). The counter lives
  inside the record, so it survives restarts with no clock dependency.
- **Atomic publish.** Every write is temp-file + ``os.replace`` so a
  concurrent reader sees either the old or the new record, never a torn
  one.
- **Scope-keyed election.** A per-scope advisory file lock
  (:func:`nexus._locking.lock_fd`) serializes the generation
  read-increment-write, so concurrent siblings converge to exactly one
  owner per scope with strictly increasing generations.

The TTL/heartbeat defaults reuse the RDR-140 T2 constants
(``heartbeat_interval`` = ``_REASSERT_INTERVAL`` = 1.0,
``ttl`` = ``_LOSER_POLL_TIMEOUT`` = 3.0); the constructor enforces the
RF-1 invariant ``ttl >= heartbeat_interval`` so a discoverer's poll
window can never straddle a mid-heartbeat gap.

Determinism: the wall-clock used for the lease stamp is injectable
(``clock``), mirroring ``T2Daemon._monotonic``; the supervisor exposes a
synchronous ``heartbeat_tick`` so tests drive cadence with a fixed clock
and never sleep.
"""
from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import signal
import struct
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterator, Literal, Mapping, Optional, Protocol, TypeVar

import structlog

from nexus import _locking
from nexus._install import winproc_core
from nexus._winsec import (  # the SID lookup and the user-directory grant live with the other Windows security calls
    _windows_user_sid,
    make_user_dir,
    open_private,
)
from nexus.bounded_subprocess import run_bounded
from nexus.daemon.footprint import FootprintGauge
from nexus.util import win_console
from nexus.util.process_group import KILL_SIGNAL
from nexus.util.procargs import (  # parse_procargs2_environment is re-exported: the macOS block parse moved out (nexus-fban1)
    darwin_procargs_environment as _darwin_procargs_environment,
    parse_procargs2_environment,  # noqa: F401
)
from nexus.util.stable_cwd import (  # noqa: F401 — re-exported: the detached-daemon cwd rule (nexus-x3m8e); stdlib-only so the hooks can share it, re-exported here as its home
    REPO_ROOT_ENV,
    current_project_root,
    detached_spawn_kwargs,
    enter_stable_daemon_cwd,
    stable_daemon_cwd,
)

_log = structlog.get_logger(__name__)

_T = TypeVar("_T")

# RF-1: substrate defaults reuse the RDR-140 T2 lifecycle constants.
DEFAULT_HEARTBEAT_INTERVAL: float = 1.0
DEFAULT_TTL: float = 3.0

#: Per-tier lease-TTL overrides (nexus-lz3f2). The per-tier TTL is a SUBSTRATE
#: parameter, so it lives here in the shared primitive — not in any tier's daemon
#: module (RDR-149: "no tier-specific lifecycle code outside the substrate"). The
#: 3s default fits the light T1/T2 daemons; the storage-service supervisor's
#: heartbeat tick can take up to its /health probe timeout + the heartbeat
#: interval (~3s), grazing a 3s TTL, so it gets a wider 15s window (~15 missed
#: beats) — a transient stall never false-expires a LIVE service's lease, while a
#: genuinely dead supervisor is still reaped within 15s. Discoverers honour the
#: TTL stamped in the record, so this needs setting only where each tier
#: publishes. Consumers MUST resolve via ``ttl_for_tier`` so the conformance
#: suite and every publisher track one source of truth.
TIER_TTLS: dict[str, float] = {"storage_service": 15.0}


def ttl_for_tier(tier: str) -> float:
    """Lease TTL for *tier* — the per-tier override, else the substrate default."""
    return TIER_TTLS.get(tier, DEFAULT_TTL)


#: Tiers whose TTL-expired lease is still read as live when the reader can
#: independently confirm it (nexus-wo6sc half one; Sam DECIDED 2026-09-24):
#: the recorded owner pid is alive AND the recorded port answers ``/health``
#: as the expected service. This never narrows ``discover()``'s existing
#: contract -- a fresh lease is unaffected, and every tier NOT in this set
#: keeps the plain "liveness is lease freshness, not pid" rule unchanged.
#: Scoped explicitly to ``storage_service``: it is the only tier whose
#: published lease names a real HTTP endpoint at all (``aspect_worker`` is
#: not an HTTP server, so its lease's ``endpoint`` carries no health-probable
#: port -- the probe below simply cannot succeed for it, and grace never
#: fires there even if this set is widened by mistake). The 2026-09-12
#: incident this closes (two heartbeat ticks at 19.098s / 31.622s against a
#: 15s TTL, the supervisor alive and healthy throughout) was measured
#: against storage_service specifically. A future tier that earns the same
#: grace adds itself here once, rather than growing a tier-local copy
#: (AGENTS.md's standing "no per-tier lifecycle copy" gate).
TIER_READER_GRACE: frozenset[str] = frozenset({"storage_service"})

#: How far PAST its own TTL a lease may still be graced, as a MULTIPLE of
#: that lease's own ``ttl`` (never an absolute constant), so the bound scales
#: with whichever tier's TTL window applies. The worst tick actually
#: measured (nexus-wo6sc, 2026-09-12) was 31.622s against a 15s TTL — about
#: 2x. Ten TTL windows is an order of magnitude more headroom than the worst
#: stall on record while still refusing to resurrect a lease that has been
#: stale essentially forever (a suspended box, an abandoned record, a
#: process alive but never heartbeating again): past this bound, an
#: "alive and healthy"-looking owner that has gone ten TTL windows with no
#: successful heartbeat is far more likely wedged or orphaned than mid-stall,
#: and the grace must not paper over that indefinitely.
STALE_LEASE_GRACE_MAX_TTL_MULTIPLE: float = 10.0

#: Bounded timeout for the grace path's OWN ``/health`` probe. Deliberately
#: SHORTER than ``storage_service_daemon._HEALTH_TIMEOUT`` (4.0s, which
#: bounds the SUPERVISOR's own heartbeat tick against ITS OWN
#: pool-contention tolerance) — this bounds an incidental READER-side probe
#: that must not itself add multi-second latency to every ``discover()``
#: call during a genuine outage. Only the stale path pays this cost at all:
#: a fresh lease never reaches this probe.
STALE_LEASE_GRACE_HEALTH_TIMEOUT_S: float = 1.5

#: The only hosts a grace probe may ever contact — loopback, never a network
#: address. Every current lease-serving tier's endpoint IS loopback
#: (``storage_service_daemon._SERVICE_HOST == "127.0.0.1"`` unconditionally),
#: but this is a belt-and-suspenders refusal at the primitive itself: a
#: shared registry must never turn a stale-lease read into an outbound
#: network call, no matter what a future or malformed record's endpoint
#: names. Deliberately NOT ``"::1"`` (code review, nexus-wo6sc review
#: round, 2026-09-24): ``_probe_health_identity`` builds its URL as
#: ``f"http://{host}:{port}/health"``, which is malformed for a bare IPv6
#: literal (needs bracketing: ``http://[::1]:{port}/health``) — admitting
#: it here without also bracketing the URL would have been dead code that
#: MISBEHAVED the one time it was ever reached, rather than dead code that
#: is merely unreachable. Chose removal over bracketing: ``_SERVICE_HOST``
#: is a hardcoded literal (``"127.0.0.1"``), never ``"::1"``, in every
#: current caller, so there is no real endpoint this would ever admit —
#: bracketing would be correctness work for a case that cannot occur,
#: adding branch complexity to a function this primitive's own standing
#: gate wants easy to audit. ``"localhost"`` stays: URL construction with
#: it is syntactically correct (no bracketing hazard), so it costs nothing
#: to keep as headroom for a future caller that names loopback by hostname
#: rather than literal IP.
_GRACE_PROBE_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost"})


def popen_outliving_host_job(
    popen: Callable[..., Any], argv: list[str], **kwargs: Any,
) -> Any:
    """``popen(argv, **kwargs)``, asking Windows to take the child out of the
    spawning process's Job Object first (RDR-224 review finding E; nexus-9pc2f).

    A detached daemon is documented as outliving the process that spawned it.
    When that process sits in a kill-on-close job (the desktop extension's
    bootstrap, or a ``run_bounded`` call that did not pass ``contained=False``),
    every descendant joins the job unless it breaks away, and closing the job
    kills it. This ORs ``CREATE_BREAKAWAY_FROM_JOB`` into ``creationflags``. A
    job that does not allow breakaway refuses the spawn with access denied, and
    the spawn is retried once without the flag, as ``nexus._session_end_launcher``
    does: that case is only as safe as the caller keeping the child out of such a
    job in the first place. A no-op off Windows (no ``creationflags``); a failure
    that is not about breakaway fails the same way on the retry and propagates.

    This is the shared home for the rule (daemon/AGENTS.md: lifecycle fixes land
    in the primitive): the storage supervisor and the aspect worker both spawn
    through it.
    """
    flags = kwargs.pop("creationflags", None)
    if flags is None:
        return popen(argv, **kwargs)
    from nexus.util import win_job  # noqa: PLC0415 — deferred import — Windows spawn path only

    try:
        return popen(argv, creationflags=flags | win_job.CREATE_BREAKAWAY_FROM_JOB, **kwargs)
    except OSError as exc:
        _log.info(
            "popen_outliving_host_job.breakaway_refused",
            error=str(exc), hint="retrying the spawn inside the host job",
        )
        return popen(argv, creationflags=flags, **kwargs)


def _probe_health_identity(host: str, port: int, *, timeout: float) -> bool:
    """True iff ``GET http://{host}:{port}/health`` answers the
    storage-service's documented shape (``HealthHandler.java``: 200
    ``{"status": "ok", "db": "up"}``) — not just "something answered on this
    port". Checking the BODY, not merely the status code, is the identity
    check the DECISION requires: port reuse means an unrelated local process
    could be listening where the recorded service used to be, and an
    unrelated process happening to answer this exact shape on a bare GET
    ``/health`` is not a realistic accident.

    Bounded and best-effort: any failure at all — timeout, connection
    refused, a non-200 status, an unparseable or wrong-shaped body — reads
    as False ("not this service"). Never raises.
    """
    import json as _json  # noqa: PLC0415 — deferred import — only the grace path needs it
    import urllib.request  # noqa: PLC0415 — deferred import — platform/heavy dep loaded only on the path that needs it

    from nexus.db.t2.bearer_transport import probe_opener  # noqa: PLC0415 — deferred import — only the grace path needs it

    url = f"http://{host}:{port}/health"
    try:
        req = urllib.request.Request(url, method="GET")
        # nexus-ec37o: the identity decision must not pass through a proxy the environment names
        with probe_opener(url).open(req, timeout=timeout) as resp:  # noqa: S310 — fixed loopback URL built from the recorded endpoint, never user input
            if resp.status != 200:
                return False
            body = _json.loads(resp.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 — best-effort probe: any failure reads as "not this service"
        return False
    return isinstance(body, dict) and body.get("status") == "ok"


_FORMAT_VERSION: int = 1

Clock = Callable[[], float]


class ServiceRegistryError(RuntimeError):
    """Base error for the service-registry substrate."""


class StaleOwnerError(ServiceRegistryError):
    """Raised when an owner tries to heartbeat a lease that a newer
    (higher-generation) or different owner now holds. The caller has been
    fenced and must stop; it must not re-create or overwrite the record.
    """


class ElectionBusyError(ServiceRegistryError):
    """Raised when a BOUNDED election (``heartbeat``) could not take the
    per-scope flock inside its budget (nexus-59bah). Not a fence: the caller
    still owns its lease and simply skipped one stamp. The next tick retries.
    """


class SpawnLockBusyError(ServiceRegistryError):
    """Raised by :meth:`ServiceRegistry.try_hold_spawn_lock` when another process holds the tier's spawn lock
    (a supervisor mid-start, or another holder such as ``nx daemon service pg-upgrade``)."""


#: The tiers whose supervisor takes ``<tier>_spawn.lock`` in its ``start()``. Holding another tier's lock would
#: exclude nothing, so :meth:`ServiceRegistry.try_hold_spawn_lock` refuses it. A tier that gains a spawn lock is
#: added here in the same change.
SPAWN_LOCK_TIERS: frozenset[str] = frozenset({"storage_service"})


def spawn_lock_filename(tier: str) -> str:
    """The spawn-lock file's name inside the registry directory: ``<tier>_spawn.lock``.

    One definition for the lock a supervisor takes in its ``start()`` and the lock :meth:`ServiceRegistry.try_hold_spawn_lock`
    hands to anyone who must keep every start out for a while.
    """
    return f"{tier}_spawn.lock"


class StartFencedError(ServiceRegistryError):
    """A start refused because an unfinished job still holds what the tier's files back (nexus-3rc7t.9). The
    message says what to run."""


#: The spawn locks this process holds, ``{real path: owning thread}``. A second ``flock`` of the same file from the
#: same process waits on itself, so a start nested in a holder (``provision()`` inside a supervisor's ``start()``,
#: a step of the job that holds the lock) is told apart from one that must wait.
_SPAWN_LOCK_OWNERS: dict[str, int] = {}

#: Pause between attempts while a start waits for the spawn lock.
_SPAWN_LOCK_WAIT_POLL_S: float = 0.2


def spawn_lock_held_here(path: Path) -> bool:
    """True when the calling thread holds the spawn lock at *path*."""
    return _SPAWN_LOCK_OWNERS.get(os.path.realpath(path)) == threading.get_ident()


def _raise_if_refused(refusal: Callable[[], str | None]) -> None:
    if why := refusal():
        raise StartFencedError(why)


def _wait_for_spawn_lock(fd: int, refusal: Callable[[], str | None]) -> None:
    """Take the lock on *fd*, giving up as soon as *refusal* has a reason: a job that records its fence while a
    start is queued behind it refuses that start."""
    while True:
        try:
            _locking.lock_fd(fd, blocking=False)
            return
        except BlockingIOError:
            _raise_if_refused(refusal)
            time.sleep(_SPAWN_LOCK_WAIT_POLL_S)


class SpawnLockHold:
    """A held spawn lock. :meth:`release` is idempotent; the kernel frees it too when the holder dies."""

    def __init__(self, fd: int, path: Path) -> None:
        self._fd: int | None = fd
        self.path = path
        self._key = os.path.realpath(path)
        _SPAWN_LOCK_OWNERS[self._key] = threading.get_ident()

    @property
    def held(self) -> bool:
        return self._fd is not None

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        _SPAWN_LOCK_OWNERS.pop(self._key, None)
        try:
            _locking.unlock_fd(fd)
        except OSError:
            pass
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)

    def __enter__(self) -> "SpawnLockHold":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


class ServiceIdentityError(ServiceRegistryError):
    """The service identity could not be derived (RDR-224 Gap 3, nexus-f9bgu.16).

    Raised, never papered over with a fallback: two processes of one user that
    disagreed about their identity would each publish their own lease and the
    election would no longer converge on one owner per scope.
    """


#: A Windows user SID in string form: ``S-1-<authority>(-<subauthority>)+``.
#: Digits, ``S`` and ``-`` only, so it is safe as a file name, lock name and
#: endpoint-name suffix without escaping.
_SID_PATTERN = re.compile(r"S-1-\d+(-\d+)+")


def service_identity(
    *,
    platform: str | None = None,
    getuid: Callable[[], int] | None = None,
    sid_lookup: Callable[[], str] | None = None,
) -> str:
    """THE scope key for every local-service lease, lock and endpoint name.

    POSIX: ``str(os.getuid())``, exactly as every caller computed it before, so
    existing ``storage_service_addr.<uid>`` files stay where they are. Windows:
    the user's SID, because it is stable across sessions and renames of the
    account, is not settable through an environment variable the way
    ``USERNAME`` is, and its characters (``S``, digits, ``-``) are safe in file,
    lock and endpoint names where a login name (spaces, case-folding on NTFS) is
    not. Anything that is not a SID there raises :class:`ServiceIdentityError`.

    ``platform`` (default: ``win32`` when ``os.name == "nt"``), ``getuid`` and ``sid_lookup`` are
    seams so both branches run on every host; production callers pass nothing.
    Every ``os.getuid()`` outside this function is a defect the lint
    ``tests/test_service_identity_lint.py`` fails on.
    """
    on_windows = (platform == "win32") if platform is not None else (os.name == "nt")
    if not on_windows:
        return str(getuid() if getuid is not None else os.getuid())
    try:
        sid = (sid_lookup if sid_lookup is not None else _windows_user_sid)()
    except (OSError, AttributeError, ValueError) as exc:
        raise ServiceIdentityError(f"cannot read the Windows user SID: {exc}") from exc
    if not _SID_PATTERN.fullmatch(sid):
        raise ServiceIdentityError(f"the Windows user identity is not a SID: {sid!r}")
    return sid


#: Fraction of the lease TTL a heartbeat may spend waiting for the election
#: flock (nexus-59bah). One third: a tick that spends its whole budget still
#: returns with two thirds of the TTL left, so a transient holder costs a
#: skipped stamp and the next tick retries before discoverers read the lease
#: as absent; a wedged holder can never keep the heartbeat loop itself blocked
#: past the TTL (the 2026-09-06 skew-window shape). Two consecutive busy ticks
#: do age the lease out; that is the visible failure, not a silent wedge.
HEARTBEAT_ELECTION_BUDGET_FRACTION: float = 1.0 / 3.0

#: Default budget for the STOP-path election calls (``mark_shutting_down``,
#: ``relinquish``), nexus-cd1k0 review round 3 finding 6. Both previously took
#: ``budget=None`` -- an unconditionally BLOCKING ``LOCK_EX`` -- which made a
#: tier's documented outer stop grace (e.g.
#: ``storage_service_daemon._SUPERVISOR_STOP_GRACE``) false advertising: that
#: constant's docstring claims to strictly exceed the inner worst case, but an
#: unbounded flock wait inside ``stop()`` has no worst case to exceed. A
#: contested election during a graceful stop is rare and momentary (the
#: contending side is itself either heartbeating, under its OWN
#: ``heartbeat_election_budget``-bounded wait, or another stop/relinquish
#: racing the same scope) -- a few seconds is ample headroom without
#: reproducing the heartbeat path's TTL-fraction reasoning, which does not
#: apply here (there is no lease-aging clock counting down during a stop).
#: On exhaustion this raises ``ElectionBusyError`` exactly like the heartbeat
#: path; every stop-path caller treats that as best-effort (already true for
#: ``mark_shutting_down`` at both call sites, and now also true for
#: ``relinquish`` -- see storage_service_daemon.StorageServiceSupervisor.stop
#: and aspect_worker_daemon.AspectWorkerDaemon.stop) so a busy flock degrades
#: to "the record ages out via TTL instead of being explicitly relinquished",
#: never to a stop that itself hangs.
DEFAULT_STOP_ELECTION_BUDGET: float = 2.0

#: LOCK_NB poll cadence for the bounded election.
_ELECTION_POLL_INTERVAL: float = 0.05

#: Windows only (RDR-224, nexus-f9bgu.19): how long a lease read, replace or
#: unlink keeps retrying a sharing violation before it gives up. Python opens
#: files without ``FILE_SHARE_DELETE``, so ``os.replace`` onto (or ``unlink`` of)
#: a lease another process has open for reading fails with ``PermissionError``
#: until that reader closes it, and a reader's own open can fail the same way
#: mid-replace. Readers hold the file for microseconds, so the retry is short;
#: the bound is what keeps a genuine ACL problem from hanging a heartbeat.
_WINDOWS_SHARING_RETRY_BUDGET_S: float = 2.0

#: First and longest pause between those retries (doubling in between).
_WINDOWS_SHARING_RETRY_FIRST_S: float = 0.002
_WINDOWS_SHARING_RETRY_MAX_S: float = 0.01


def mint_owner_token() -> str:
    """A server-unique owner identity. Never a pid (pid-reuse immunity)."""
    return uuid.uuid4().hex


@dataclass(frozen=True)
class LeaseRecord:
    """One owner's lease over a scope. Serialized to the discovery file.

    ``generation`` is the fencing token; ``owner_token`` is the identity;
    ``heartbeat_epoch`` is the wall-clock liveness stamp checked against
    ``ttl``. ``endpoint`` / ``version`` / ``payload`` carry the
    tier-specific connection details (the registry never interprets
    them).
    """

    scope_key: str
    generation: int
    owner_token: str
    heartbeat_epoch: float
    ttl: float
    endpoint: dict[str, Any]
    version: str
    payload: dict[str, Any] = field(default_factory=dict)
    status: str = "live"
    format_version: int = _FORMAT_VERSION

    def is_fresh(self, now: float) -> bool:
        """Live iff status is ``live`` and the lease has not aged past TTL."""
        if self.status != "live":
            return False
        return (now - self.heartbeat_epoch) < self.ttl

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> "LeaseRecord":
        data = json.loads(text)
        return cls(
            scope_key=data["scope_key"],
            generation=int(data["generation"]),
            owner_token=data["owner_token"],
            heartbeat_epoch=float(data["heartbeat_epoch"]),
            ttl=float(data["ttl"]),
            endpoint=dict(data["endpoint"]),
            version=str(data["version"]),
            payload=dict(data.get("payload", {})),
            status=str(data.get("status", "live")),
            format_version=int(data.get("format_version", _FORMAT_VERSION)),
        )


class ServiceRegistry:
    """File-backed leased registry, parameterized by tier prefix + scope.

    One instance serves any number of scopes within a tier; per-call
    ``scope_key`` selects the record + election lock. All mutating
    operations take the per-scope flock for the duration of their
    read-modify-write so generation bumps are serialized across
    processes.
    """

    def __init__(
        self,
        *,
        dir: Path,
        tier: str,
        clock: Clock = time.time,
        ttl: float = DEFAULT_TTL,
        heartbeat_interval: float = DEFAULT_HEARTBEAT_INTERVAL,
        monotonic: Clock = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        platform: str | None = None,
    ) -> None:
        if ttl < heartbeat_interval:
            raise ValueError(
                f"ttl ({ttl}) must be >= heartbeat_interval "
                f"({heartbeat_interval}) (RF-1: a discoverer's poll window "
                f"must not straddle a mid-heartbeat gap)"
            )
        self._dir = dir
        self._tier = tier
        self._clock = clock
        self._ttl = ttl
        self._heartbeat_interval = heartbeat_interval
        self._monotonic = monotonic
        self._sleep = sleep
        self._windows = _is_windows(platform)
        # nexus-wo6sc: per-tick stamp sub-phase timings, replaced (never
        # accumulated) on every heartbeat. See ``last_heartbeat_phases``.
        self._last_heartbeat_phases: dict[str, float] = {}
        self._last_heartbeat_total: float = 0.0

    # -- paths --------------------------------------------------------------

    @property
    def clock(self) -> Clock:
        return self._clock

    @property
    def heartbeat_interval(self) -> float:
        return self._heartbeat_interval

    @property
    def heartbeat_election_budget(self) -> float:
        """Seconds a heartbeat may wait for the election flock (nexus-59bah)."""
        return self._ttl * HEARTBEAT_ELECTION_BUDGET_FRACTION

    @property
    def last_heartbeat_phases(self) -> Mapping[str, float]:
        """Sub-phase seconds for the most recent :meth:`heartbeat` (nexus-wo6sc).

        Keys are syscall groups inside the stamp: ``elect_open`` (mkdir +
        opening the lock file), ``elect_flock`` (waiting for the election
        lock), ``read`` (reading the current record), and ``write_open`` /
        ``write_body`` / ``write_replace`` (the atomic write's three parts).
        Replaced wholesale each tick, so a reading is this tick's, never a
        running total.
        """
        return dict(self._last_heartbeat_phases)

    @property
    def last_heartbeat_unaccounted(self) -> float:
        """Seconds the last heartbeat spent inside NO timed syscall group.

        This is the discriminator the 2026-09-12 incident needed and did not
        have. Wall clock around the stamp as a whole cannot tell a blocked
        syscall from a thread that lost the CPU -- both show the same elapsed
        time and both show near-zero process CPU. Split out, they separate:
        a filesystem stall lands in one syscall sub-phase, while descheduling
        lands here, because a thread that is not running is not inside any
        call. Never negative (a clock that went backwards reads as 0.0).
        """
        return max(0.0, self._last_heartbeat_total - sum(self._last_heartbeat_phases.values()))

    def _timed(self, phases: Optional[dict[str, float]], name: str, fn: Callable[[], _T]) -> _T:
        """Run *fn*, charging its wall-clock seconds to ``phases[name]``.

        ``phases=None`` is the uninstrumented path (publish, relinquish, reap):
        those are not on the heartbeat hot loop and pay nothing for this.
        """
        if phases is None:
            return fn()
        t0 = self._monotonic()
        try:
            return fn()
        finally:
            phases[name] = phases.get(name, 0.0) + (self._monotonic() - t0)

    def _record_path(self, scope_key: str) -> Path:
        return self._dir / f"{self._tier}_addr.{scope_key}"

    def _election_path(self, scope_key: str) -> Path:
        return self._dir / f"{self._tier}_elect.{scope_key}.lock"

    def dir_exists(self) -> bool:
        """Whether the lease directory is still there (nexus-wl9pk).

        ``_ensure_dir`` re-creates the directory on every publish, heartbeat and
        election, which is right for a healthy owner and wrong for an orphan: a
        daemon whose config directory was deleted under it (a gate's scratch
        dir) would otherwise bring the directory back on its next tick and
        carry on. Only a definite "not there" answers False; any other stat
        error (permissions, I/O) reads as present, so a transient failure never
        stands a live owner down.
        """
        try:
            os.stat(self._dir)
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            return True
        return True

    def _ensure_dir(self) -> None:
        try:
            make_user_dir(self._dir, platform="win32" if self._windows else None)
        except OSError as exc:
            # The directory exists (mkdir came first); only the user's own ACE is missing,
            # which is what every install did before nexus-f9bgu.33. Never stop a lease over it.
            _log.warning("service_registry_dir_acl_grant_failed", dir=str(self._dir), error=str(exc))

    # -- election -----------------------------------------------------------

    @contextlib.contextmanager
    def _elect(
        self,
        scope_key: str,
        *,
        budget: Optional[float] = None,
        phases: Optional[dict[str, float]] = None,
    ) -> Iterator[None]:
        """Hold the per-scope election flock for a read-modify-write.

        ``budget=None`` (publish, reap; ``mark_shutting_down``/``relinquish``
        callers that pass nothing, e.g. any caller outside a bounded stop
        path): blocking ``LOCK_EX``. The critical section (read current
        record, increment generation, atomic write) is short, and a
        publisher must wait its turn rather than fail, so concurrent
        siblings serialize into strictly increasing generations.

        ``budget=<seconds>`` (heartbeat, nexus-59bah; the STOP path's
        ``mark_shutting_down``/``relinquish``, nexus-cd1k0 review round 3
        finding 6): ``LOCK_NB`` polled against the injected monotonic clock;
        raises ``ElectionBusyError`` once the budget is spent. A heartbeat
        already holds a lease, so a skipped stamp is cheap and a blocked
        tick is not: the 2026-09-06 skew window had a live supervisor
        wedged in one tick past the TTL. The stop path reasons identically:
        a stop that cannot finish relinquishing is still a stop, and must
        not itself become the thing that hangs (see
        ``DEFAULT_STOP_ELECTION_BUDGET``'s docstring).
        """
        def _open() -> int:
            self._ensure_dir()
            path = self._election_path(scope_key)
            return os.open(str(path), os.O_WRONLY | os.O_CREAT, 0o600)

        # nexus-wo6sc: the mkdir + open are filesystem calls too, and they sit
        # INSIDE the stamp but OUTSIDE the election budget -- an fs stall lands
        # here just as readily as in the write, so they get their own phase.
        fd = self._timed(phases, "elect_open", _open)
        try:
            if budget is None:
                self._timed(phases, "elect_flock", lambda: _locking.lock_fd(fd, blocking=True))
            else:
                self._timed(
                    phases, "elect_flock", lambda: self._flock_within(fd, scope_key, budget)
                )
            yield
        finally:
            try:
                _locking.unlock_fd(fd)
            finally:
                os.close(fd)

    def _flock_within(self, fd: int, scope_key: str, budget: float) -> None:
        deadline = self._monotonic() + budget
        while True:
            try:
                _locking.lock_fd(fd, blocking=False)
                return
            except BlockingIOError:
                now = self._monotonic()
                if now >= deadline:
                    raise ElectionBusyError(
                        f"scope {scope_key!r}: election flock still held after "
                        f"{budget:.2f}s budget; heartbeat stamp skipped"
                    ) from None
                self._sleep(min(_ELECTION_POLL_INTERVAL, deadline - now))

    # -- atomic IO ----------------------------------------------------------

    def _retry_sharing_violation(self, op: Callable[[], _T]) -> _T:
        """Run one lease-file operation, retrying a Windows sharing violation.

        Off Windows this is ``op()``: a ``PermissionError`` there is a real
        permission problem and fails at once, as it always did. On Windows a
        read, ``os.replace`` or ``unlink`` of a lease another process has open
        (Python opens without ``FILE_SHARE_DELETE``) raises ``PermissionError``
        until that handle closes, so it is retried with a doubling pause up to
        ``_WINDOWS_SHARING_RETRY_BUDGET_S`` and then raised. The pause goes
        through the injected ``sleep`` and ``monotonic`` so the bound runs
        deterministically under test. RDR-224, nexus-f9bgu.19.
        """
        if not self._windows:
            return op()
        deadline = self._monotonic() + _WINDOWS_SHARING_RETRY_BUDGET_S
        pause = _WINDOWS_SHARING_RETRY_FIRST_S
        while True:
            try:
                return op()
            except PermissionError:
                now = self._monotonic()
                if now >= deadline:
                    raise
                self._sleep(min(pause, deadline - now))
                pause = min(pause * 2, _WINDOWS_SHARING_RETRY_MAX_S)

    def _read_record(self, scope_key: str) -> Optional[LeaseRecord]:
        path = self._record_path(scope_key)
        try:
            text = self._retry_sharing_violation(lambda: path.read_text(encoding="utf-8"))
        except OSError:
            return None
        except UnicodeDecodeError as exc:
            # nexus-cd1k0.6 finding (8): a UnicodeDecodeError is a ValueError
            # subclass, not an OSError, so the OSError clause above never
            # caught it -- a non-UTF-8 record raised straight out of
            # discover/publish/heartbeat and crash-looped the supervisor.
            # Treated the same as a corrupt-JSON record: log and report "no
            # lease here" rather than let the reader see raw garbage.
            _log.warning(
                "service_registry_corrupt_record", path=str(path), error=str(exc)
            )
            return None
        try:
            return LeaseRecord.from_json(text)
        except (json.JSONDecodeError, KeyError, ValueError, TypeError) as exc:
            # TypeError (nexus-cd1k0.6 finding (8)): valid JSON of the wrong
            # SHAPE -- `null`, a bare list, or a dict whose "endpoint" is not
            # itself a mapping -- raises TypeError out of from_json's field
            # access/dict() coercion, not one of the exceptions formerly
            # caught here. Same corrupt-record handling as a JSON syntax
            # error: this is valid JSON, just not a valid LeaseRecord.
            _log.warning(
                "service_registry_corrupt_record", path=str(path), error=str(exc)
            )
            return None

    def _write_record_atomic(
        self, record: LeaseRecord, phases: Optional[dict[str, float]] = None
    ) -> None:
        self._ensure_dir()
        path = self._record_path(record.scope_key)
        tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{uuid.uuid4().hex}.tmp")
        fd = self._timed(
            phases,
            "write_open",
            lambda: open_private(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC),
        )
        try:
            def _body() -> None:
                try:
                    os.write(fd, record.to_json().encode("utf-8"))
                finally:
                    os.close(fd)

            self._timed(phases, "write_body", _body)
            self._timed(
                phases,
                "write_replace",
                lambda: self._retry_sharing_violation(lambda: os.replace(str(tmp), str(path))),
            )
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise

    # -- publish / heartbeat / discover / relinquish ------------------------

    def spawn_lock_path(self) -> Path:
        """The tier's spawn-lock file (``<dir>/<tier>_spawn.lock``), the one its supervisor's ``start()`` takes."""
        return self._dir / spawn_lock_filename(self._tier)

    def try_hold_spawn_lock(self) -> SpawnLockHold:
        """Take the tier's spawn lock WITHOUT waiting and keep it until :meth:`SpawnLockHold.release`.

        While it is held no supervisor of this tier gets past the lock in its ``start()``: a start waits (the
        supervisor blocks; ``nx daemon service start`` times out waiting for its lease). It does not stop a service
        that is already running, and it is not the election flock: heartbeats, publishes and ``stop`` never take it,
        so a holder may call ``nx daemon service stop`` as a child, but must release before a child ``start``
        (a supervisor started while the holder still holds it would wait on the holder).

        Raises :class:`SpawnLockBusyError` when someone else holds it, and :class:`ServiceRegistryError` for a tier
        outside :data:`SPAWN_LOCK_TIERS` (its supervisor takes no spawn lock, so a hold would exclude nothing).
        """
        path = self.spawn_lock_path()
        fd = self._open_spawn_lock()
        try:
            _locking.lock_fd(fd, blocking=False)
        except BlockingIOError:
            os.close(fd)
            raise SpawnLockBusyError(
                f"the {self._tier} spawn lock {path} is held by another process (a service start in progress, "
                "or another upgrade)"
            ) from None
        except BaseException:
            os.close(fd)
            raise
        return SpawnLockHold(fd, path)

    def _open_spawn_lock(self) -> int:
        if self._tier not in SPAWN_LOCK_TIERS:
            raise ServiceRegistryError(
                f"the {self._tier} tier has no spawn lock to hold (only {', '.join(sorted(SPAWN_LOCK_TIERS))} do)"
            )
        self._ensure_dir()
        return os.open(str(self.spawn_lock_path()), os.O_WRONLY | os.O_CREAT, 0o600)

    @contextlib.contextmanager
    def fenced_start(
        self,
        refusal: Callable[[], str | None],
        *,
        recover: Callable[[], None] | None = None,
        wait: bool = True,
        lock: Callable[[int], None] | None = None,
    ) -> Iterator[None]:
        """Run one start of what the tier's files back, under the tier's spawn lock (nexus-3rc7t.9).

        *refusal* says why nothing may start now; it is read from disk, so it outlives the process that wrote it.
        A start that takes the lock itself knows no live job holds anything back: *recover* may then abandon a
        dead one's unfinished work before *refusal* is asked. While another process holds the lock a refused start
        raises :class:`StartFencedError` at once, and an unrefused one waits (with *lock*, the caller's own
        blocking acquire of the descriptor) or, under ``wait=False``, raises :class:`SpawnLockBusyError`. A start
        nested in a holder of the lock only asks *refusal*.
        """
        if spawn_lock_held_here(self.spawn_lock_path()):
            _raise_if_refused(refusal)
            yield
            return
        with self._hold_for_start(refusal, wait, lock):
            if recover is not None:
                recover()
            _raise_if_refused(refusal)
            yield

    def _hold_for_start(
        self, refusal: Callable[[], str | None], wait: bool, lock: Callable[[int], None] | None,
    ) -> SpawnLockHold:
        try:
            return self.try_hold_spawn_lock()
        except SpawnLockBusyError:
            _raise_if_refused(refusal)
            if not wait:
                raise
        _log.info("spawn_lock_waiting", tier=self._tier, path=str(self.spawn_lock_path()))
        fd = self._open_spawn_lock()
        try:
            if lock is not None:
                lock(fd)
            else:
                _wait_for_spawn_lock(fd, refusal)
        except BaseException:
            os.close(fd)
            raise
        return SpawnLockHold(fd, self.spawn_lock_path())

    def election(self, scope_key: str) -> contextlib.AbstractContextManager[None]:
        """PUBLIC spawn-guard election for *scope_key* (nexus-1qdb9).

        Exposes the substrate's per-scope election flock as a context
        manager so on-demand spawners (the MinerU lifecycle being the
        first) get a race-free check-then-spawn critical section WITHOUT
        growing a bespoke flock outside this primitive — the lifecycle
        gate (tests/daemon/test_lifecycle_gate.py) forbids exactly that.
        Hold it only for the check + process launch; wait for health
        OUTSIDE so a slow model load cannot starve other electors, who
        will re-enter, see the fresh pid, and skip their own spawn.
        """
        return self._elect(scope_key)

    def publish(
        self,
        scope_key: str,
        *,
        endpoint: dict[str, Any],
        version: str,
        owner_token: str,
        payload: Optional[dict[str, Any]] = None,
    ) -> LeaseRecord:
        """Claim (or re-claim) ``scope_key``, bumping the generation.

        Under the election flock: read the current record, set the new
        generation to ``current.generation + 1`` (or 1 if none), and
        atomically write the new lease stamped at the current clock. The
        winner of a concurrent race is the last to enter the critical
        section and therefore carries the highest generation.
        """
        with self._elect(scope_key):
            current = self._read_record(scope_key)
            generation = (current.generation + 1) if current is not None else 1
            record = LeaseRecord(
                scope_key=scope_key,
                generation=generation,
                owner_token=owner_token,
                heartbeat_epoch=self._clock(),
                ttl=self._ttl,
                endpoint=dict(endpoint),
                version=version,
                payload={**pid_ns_field(), **(payload or {})},
            )
            self._write_record_atomic(record)
            return record

    def heartbeat(self, record: LeaseRecord) -> LeaseRecord:
        """Re-stamp ``record``'s lease, preserving generation + identity.

        Self-heal (RF-1): if the record was transiently lost, re-create
        it at the SAME generation. Fencing (CA-4): if a newer owner has
        taken the scope (higher generation, or the same generation under
        a different ``owner_token``), raise ``StaleOwnerError`` and write
        nothing. Bounded election (nexus-59bah): raises ``ElectionBusyError``
        if the flock is not free within ``heartbeat_election_budget``. The
        flock is the target by elimination: every probe in the supervisor's
        tick (health, livez, pg) is timeout-bounded below the TTL, so the
        flock plus the record write were the only unbounded calls. The write
        itself (``_read_record`` / ``_write_record_atomic``) stays unbounded
        by decision: a filesystem stall long enough to age the lease out is
        reported by the tier's missed-TTL log, not masked here.

        nexus-wo6sc (2026-09-12) narrowed that "by elimination" reasoning with
        a measurement, and it did not land where nexus-59bah expected. Two
        ticks blew a 15 s TTL at 19.098 s and 31.622 s with ZERO
        ``service_supervisor_heartbeat_election_busy`` events in the run, so
        the flock was free and at most one budget's worth of that time was
        election. What remains is unbounded, but which unbounded thing is not
        yet known: the write here is ~464 bytes with no fsync, microseconds of
        real work, so a filesystem stall is no more plausible on its face than
        the supervisor simply losing the CPU under a 4-wide battery. Wall
        clock cannot separate the two -- a blocked syscall and an unscheduled
        thread show the same elapsed time and the same near-zero process CPU.
        Hence the sub-phase timings (``last_heartbeat_phases``) and the
        ``last_heartbeat_unaccounted`` term: a stalled syscall is charged to
        its own phase, while time inside no call at all can only be
        descheduling. Do not re-narrow this to one cause until a tick with
        sub-phases in it has been captured in the wild.
        """
        phases: dict[str, float] = {}
        self._last_heartbeat_phases = phases
        self._last_heartbeat_total = 0.0
        started = self._monotonic()
        try:
            return self._heartbeat_locked(record, phases)
        finally:
            self._last_heartbeat_total = self._monotonic() - started

    def _heartbeat_locked(
        self, record: LeaseRecord, phases: dict[str, float]
    ) -> LeaseRecord:
        with self._elect(
            record.scope_key, budget=self.heartbeat_election_budget, phases=phases
        ):
            current = self._timed(phases, "read", lambda: self._read_record(record.scope_key))
            if current is not None:
                if current.generation > record.generation:
                    raise StaleOwnerError(
                        f"scope {record.scope_key!r} fenced: a generation "
                        f"{current.generation} owner superseded generation "
                        f"{record.generation}"
                    )
                if current.owner_token != record.owner_token:
                    raise StaleOwnerError(
                        f"scope {record.scope_key!r} owned by a different "
                        f"token at generation {current.generation}"
                    )
            # RDR-151 P1.3/P1.4 (nexus-yd6fy): preserve a non-"live" status (e.g.
            # ``shutting_down``) already published for this scope. A heartbeat
            # defaults a fresh record to ``status="live"``; without this, a late
            # heartbeat — notably the now-threaded ``to_thread(heartbeat_tick)``
            # that may still be blocked on the election flock when ``stop()``
            # cancels its driver and publishes the shutdown marker — would
            # resurrect a shutting-down record back to live and re-expose a
            # daemon that is already tearing down. We only re-stamp the
            # heartbeat freshness; we never upgrade status back to live here.
            status = current.status if (
                current is not None and current.status != "live"
            ) else "live"
            refreshed = LeaseRecord(
                scope_key=record.scope_key,
                generation=record.generation,
                owner_token=record.owner_token,
                heartbeat_epoch=self._clock(),
                ttl=self._ttl,
                endpoint=dict(record.endpoint),
                version=record.version,
                payload=dict(record.payload),
                status=status,
            )
            self._write_record_atomic(refreshed, phases)
            return refreshed

    def discover(self, scope_key: str) -> Optional[LeaseRecord]:
        """Resolve the live owner of ``scope_key``, or ``None``.

        Returns ``None`` for a missing, expired (TTL) and ungraced,
        shutdown-marked, or expired-and-still-dead-on-grace-check record. An
        expired record that is not resurrected by grace is best-effort
        reaped so the next lookup is fast. Liveness here is purely lease
        freshness for every tier NOT in ``TIER_READER_GRACE`` — no pid is
        consulted, unchanged from before nexus-wo6sc. For a tier IN that set
        (currently ``storage_service`` only), a TTL-expired-but-``live``
        record gets ONE more chance before being read as absent: see
        :meth:`_stale_lease_still_live` (nexus-wo6sc half one, Sam DECIDED
        2026-09-24) — the recorded owner pid alive AND the recorded port
        answering ``/health`` as the expected service. This only ever WIDENS
        a freshness miss into a hit; a fresh record is returned exactly as
        before and pays no extra cost. The T2 client-side resolver
        (discovery.py ``_resolve_lease_record``) separately adds its own
        process-liveness checks on top of the heartbeat-age check for the T2
        tier (nexus-md90p): a stale-but-answering UDS rescue and a dead-pid
        fast-path — unrelated to the grace here, which lives in THIS layer
        instead precisely so every caller of this primitive benefits (AGENTS.md's
        "no per-tier lifecycle copy" gate).
        """
        record = self._read_record(scope_key)
        if record is None:
            return None
        if record.is_fresh(self._clock()):
            return record
        if self._tier in TIER_READER_GRACE and self._stale_lease_still_live(record):
            return record
        self._reap_if_still_stale(record)
        return None

    def _stale_lease_still_live(self, record: LeaseRecord) -> bool:
        """Reader-side grace (nexus-wo6sc half one, Sam DECIDED 2026-09-24).

        True iff a TTL-expired *record* should still be read as live because
        THIS reader can independently confirm it: the recorded owner pid is
        alive AND the recorded port answers ``/health`` as the expected
        service. Liveness must not depend on the heartbeat stamp write
        landing within TTL for the two stall causes the DECISION was
        written against — an I/O stall or the writer losing the CPU
        (nexus-wo6sc's own still-open question about which one the
        2026-09-12 incident was); only when BOTH checks fail does this
        return False, matching the DECISION verbatim ("only both failing
        means down"). NOT a claim that grace always resolves a stall: under
        SYSTEM-WIDE CPU contention (not just the writer starved, the whole
        box is), this reader-side ``/health`` probe can itself starve the
        same way the stamp did, and the bounded timeout below simply times
        it out. That FAILS SAFE — the caller sees "down", the same answer
        it got before this change existed — but it is not a guarantee that
        grace helps under that specific condition, only that it never makes
        the outcome worse.

        Guards, each independently sufficient to deny grace:

        - ``record.status`` must be ``"live"`` — a published shutdown marker
          (``mark_shutting_down``) must never be resurrected by this path.
        - Not too stale: :data:`STALE_LEASE_GRACE_MAX_TTL_MULTIPLE` bounds
          how far past TTL a lease may still be graced.
        - A recorded ``payload["supervisor_pid"]`` must be present — a
          legacy/non-supervised record has nothing to confirm against and is
          treated as down exactly as before this change (mirrors
          :func:`reclaim_lease_if_dead_owner`'s identical guard).
        - :func:`pid_alive` on that pid (THE shared liveness primitive —
          never a second implementation).
        - The recorded endpoint host must be loopback
          (``_GRACE_PROBE_LOOPBACK_HOSTS``) and the port must be positive.
        - :func:`_probe_health_identity` at that host/port, bounded by
          :data:`STALE_LEASE_GRACE_HEALTH_TIMEOUT_S`, must answer the
          expected service's ``/health`` shape — a dead pid gives down; an
          alive pid whose port does not answer, or answers as something
          else (pid/port reuse), also gives down.

        Only the stale path pays for any of this — a fresh lease never
        calls here.
        """
        if record.status != "live":
            return False
        now = self._clock()
        age = now - record.heartbeat_epoch
        if age > record.ttl * STALE_LEASE_GRACE_MAX_TTL_MULTIPLE:
            return False
        supervisor_pid = record.payload.get("supervisor_pid")
        if not (isinstance(supervisor_pid, int) and supervisor_pid > 0):
            return False
        if not pid_alive(supervisor_pid):
            return False
        host = str(record.endpoint.get("host", ""))
        if host not in _GRACE_PROBE_LOOPBACK_HOSTS:
            return False
        try:
            port = int(record.endpoint.get("port", 0))
        except (TypeError, ValueError):
            return False
        if port <= 0:
            return False
        healthy = _probe_health_identity(
            host, port, timeout=STALE_LEASE_GRACE_HEALTH_TIMEOUT_S
        )
        if healthy:
            _log.info(
                "service_registry_stale_lease_grace_accepted",
                scope_key=record.scope_key,
                tier=self._tier,
                heartbeat_age_s=round(age, 3),
                ttl=record.ttl,
                supervisor_pid=supervisor_pid,
            )
        return healthy

    def _reap_if_still_stale(self, stale: LeaseRecord) -> None:
        """Reap an expired record, but only under the election flock and only
        if the SAME record is still present and still stale (nexus-2mpns).

        The naive ``unlink`` after an unguarded ``is_fresh`` check is a TOCTOU:
        a concurrent ``publish``/``heartbeat`` can take the election flock and
        ``os.replace`` a fresh, higher-generation live record into the window
        between the freshness check and the unlink — the blind unlink would then
        delete the *successor's* just-published live record by path. Mirror
        ``relinquish``: re-read under the lock and only unlink when the record we
        still see is the same stale lease (owner_token match) AND is still not
        fresh. If a successor has published, leave it alone — it stays a
        resolvable endpoint with no transient gap.
        """
        with self._elect(stale.scope_key):
            current = self._read_record(stale.scope_key)
            if current is None:
                return
            if current.owner_token != stale.owner_token:
                return  # a successor owns it now; not ours to reap
            if current.is_fresh(self._clock()):
                return  # re-stamped fresh under the lock; leave the live record
            with contextlib.suppress(OSError):
                self._retry_sharing_violation(self._record_path(stale.scope_key).unlink)

    def mark_shutting_down(
        self, record: LeaseRecord, *, budget: Optional[float] = None
    ) -> None:
        """Publish a shutdown marker so discoverers stop resolving us
        immediately, before the record is unlinked.

        ``budget=None`` (default): blocking ``LOCK_EX``, unchanged from
        before nexus-cd1k0 review round 3 finding 6. ``budget=<seconds>``
        (the stop path, both tiers): ``LOCK_NB`` polled against the
        injected monotonic clock, raising ``ElectionBusyError`` once the
        budget is spent -- see ``DEFAULT_STOP_ELECTION_BUDGET``'s docstring
        for why every stop-path caller treats that as best-effort rather
        than fatal.
        """
        with self._elect(record.scope_key, budget=budget):
            current = self._read_record(record.scope_key)
            if current is None or current.owner_token != record.owner_token:
                return
            marker = LeaseRecord(
                scope_key=current.scope_key,
                generation=current.generation,
                owner_token=current.owner_token,
                heartbeat_epoch=current.heartbeat_epoch,
                ttl=current.ttl,
                endpoint=dict(current.endpoint),
                version=current.version,
                payload=dict(current.payload),
                status="shutting_down",
            )
            self._write_record_atomic(marker)

    def records(self) -> list[LeaseRecord]:
        """Every readable record in this tier, fresh or not, ordered by scope.

        For teardown (:func:`stop_tier_holders`), which must reach a holder
        whose lease went stale while it kept running, so freshness is not a
        filter here. Unreadable or corrupt records are skipped, as
        :meth:`discover` skips them.
        """
        prefix = f"{self._tier}_addr."
        try:
            names = sorted(os.listdir(self._dir))
        except OSError:
            return []
        out: list[LeaseRecord] = []
        for name in names:
            if not name.startswith(prefix) or len(name) == len(prefix):
                continue
            record = self._read_record(name[len(prefix):])
            if record is not None:
                out.append(record)
        return out

    def relinquish(
        self, record: LeaseRecord, *, budget: Optional[float] = None
    ) -> None:
        """Release ``scope_key`` on graceful shutdown, but only if we still
        own it. A delayed shutdown from a fenced predecessor must not
        unlink a successor's record (CA-4).

        ``budget=None`` (default): blocking ``LOCK_EX``, unchanged from
        before nexus-cd1k0 review round 3 finding 6. ``budget=<seconds>``
        (the stop path, both tiers): ``LOCK_NB`` polled, raising
        ``ElectionBusyError`` once spent -- see
        ``DEFAULT_STOP_ELECTION_BUDGET``'s docstring. On that error nothing
        is written and nothing is unlinked (the ``with self._elect(...)``
        block is never entered), so a busy flock leaves the lease exactly
        as it was: still ours on disk, but about to be torn down anyway by
        the caller's own kill path -- it ages out via TTL instead of being
        explicitly relinquished.

        nexus-ycwec GAP C: also removes the per-scope elect lock file after
        releasing the flock so clean shutdowns leave no ``<tier>_elect.*.lock``
        orphan. The unlink only fires when the addr record belongs to us
        (owner_token match); a fenced predecessor leaves the successor's
        lock intact. The lock is unlinked OUTSIDE the election context
        (after the flock is released).  A process that opens the path
        AFTER the unlink gets a fresh inode and starts a new election.
        A process that already holds the old-inode fd still acquires
        LOCK_EX (the kernel inode survives until all fds close), but any
        write it attempts is caught by generation fencing: the os.replace
        + generation counter in ``_write_record_atomic`` will raise
        StaleOwnerError on the mismatched generation.  Inode freshness is
        therefore NOT the safety mechanism -- generation fencing is.
        """
        _we_owned = False
        with self._elect(record.scope_key, budget=budget):
            current = self._read_record(record.scope_key)
            if current is None:
                return
            if current.owner_token != record.owner_token:
                return  # a successor owns it now; leave it alone
            with contextlib.suppress(OSError):
                self._retry_sharing_violation(self._record_path(record.scope_key).unlink)
            _we_owned = True
        # Unlink the elect lock only when WE owned the scope.  Done AFTER the
        # flock is released.  Openers after the unlink get a fresh inode;
        # openers holding the old inode's fd are harmless -- generation fencing
        # (not inode freshness) is the correctness mechanism.
        if _we_owned:
            with contextlib.suppress(OSError):
                self._election_path(record.scope_key).unlink()


# NO sweep_dead_t1_holders / sweep_dead_t1_elect_locks (nexus-8zfwv,
# 2026-08-07): both were the nexus-ycwec Fix #3 startup-sweep GC for the
# t1_addr.*/t1_elect.*.lock lease format T1LeasePublisher published. That
# publisher is retired (deleted at ff744321) and had ZERO production
# callers of either sweep even before its removal -- doubly dead, not
# merely orphaned by the publisher going away. T1's current lease file
# (nexus.db.t1's t1_session_lease.*) has its own orphan-reap check
# (nexus.health._check_orphan_t1_lease); this primitive-level sweep pair
# has no successor because nothing publishes an elect-lock-guarded lease
# for T1 any more.


#: Consecutive heartbeat ticks that must find the lease directory gone before a
#: supervisor built with ``stand_down_when_dir_gone`` sets ``orphaned``
#: (nexus-wl9pk). A tick is one heartbeat interval, so a real removal is seen
#: within two intervals and a single transient ENOENT is not an exit.
DIR_GONE_TICKS: int = 2


class ServiceSupervisor:
    """Owns one scope's heartbeat cadence and version-cycle.

    Generic over tier: the supervisor mints the owner token, publishes
    the lease, re-stamps it each tick (stopping itself when fenced), and
    orchestrates a version-skew cycle via tier-supplied ``stop_owner`` /
    ``start_owner`` hooks. The version-cycle is what #1112 lacked for T3;
    here it is uniform across tiers, driven by version-skew on the lease.
    """

    def __init__(
        self,
        registry: ServiceRegistry,
        scope_key: str,
        *,
        version: str,
        endpoint_provider: Callable[[], dict[str, Any]],
        payload: Optional[dict[str, Any]] = None,
        owner_token: Optional[str] = None,
        stand_down_when_dir_gone: bool = False,
        footprint: Optional[FootprintGauge] = None,
    ) -> None:
        self._registry = registry
        #: nexus-3ceda.3: this process's own memory, CPU and threads, carried in
        #: the lease payload under ``footprint`` on each heartbeat (the gauge
        #: samples at most every 30 s) and read back by ``nx doctor``.
        self._footprint = footprint if footprint is not None else FootprintGauge(scope_key)
        self._scope_key = scope_key
        self._version = version
        self._endpoint_provider = endpoint_provider
        self._payload = dict(payload or {})
        self._owner_token = owner_token or mint_owner_token()
        self._record: Optional[LeaseRecord] = None
        self.fenced: bool = False
        #: nexus-wl9pk: opt-in. When True, ``DIR_GONE_TICKS`` consecutive ticks
        #: that find the lease directory gone set ``orphaned`` and write nothing
        #: (a heartbeat would re-create the directory and the lease). One miss
        #: is not enough: a remote or automounted filesystem can answer ENOENT
        #: once, and a rename-swap of the directory shows it missing for a
        #: moment. The tier's run loop owns the exit, exactly as it does for
        #: ``fenced``.
        self._stand_down_when_dir_gone = stand_down_when_dir_gone
        self._dir_gone_ticks = 0
        self.orphaned: bool = False

    @property
    def owner_token(self) -> str:
        return self._owner_token

    @property
    def record(self) -> Optional[LeaseRecord]:
        return self._record

    def publish_once(self) -> LeaseRecord:
        """Claim the scope and remember our lease."""
        self._record = self._registry.publish(
            self._scope_key,
            endpoint=self._endpoint_provider(),
            version=self._version,
            owner_token=self._owner_token,
            payload=self._payload,
        )
        return self._record

    def heartbeat_tick(self) -> None:
        """Re-stamp the lease once. If we have been fenced by a newer
        owner, set ``fenced`` and stop trying (the loser-quiet-exit). A
        supervisor built with ``stand_down_when_dir_gone`` whose lease
        directory has been removed sets ``orphaned`` instead and stamps
        nothing (nexus-wl9pk)."""
        if self._record is None or self.fenced or self.orphaned:
            return
        if self._stand_down_when_dir_gone:
            if self._registry.dir_exists():
                self._dir_gone_ticks = 0
            else:
                # Stamp nothing on a miss either: a heartbeat would bring the
                # directory back, and the next tick would then find it present.
                self._dir_gone_ticks += 1
                if self._dir_gone_ticks >= DIR_GONE_TICKS:
                    self.orphaned = True
                    _log.warning(
                        "service_supervisor_orphaned",
                        scope=self._scope_key,
                        owner_token=self._owner_token,
                        hint="the lease directory is gone; standing down instead of re-creating it",
                    )
                return
        # The footprint rides on the record we stamp, never on the one we hold: a
        # busy election or a fence leaves the held lease exactly as it was.
        stamped = self._record
        try:
            stamped = replace(self._record, payload={**self._record.payload, "footprint": self._footprint.read()})
        except Exception as exc:  # noqa: BLE001 -- a gauge must never cost a heartbeat
            _log.debug("service_supervisor_footprint_failed", scope=self._scope_key, error=str(exc))
        try:
            self._record = self._registry.heartbeat(stamped)
        except StaleOwnerError:
            self.fenced = True
            _log.info(
                "service_supervisor_fenced",
                scope=self._scope_key,
                owner_token=self._owner_token,
            )
        except ElectionBusyError as exc:
            # nexus-59bah: not a fence. We still own the lease; one stamp is
            # skipped and the next tick retries. Logged so a repeated holder
            # is visible before the lease ages out.
            _log.warning(
                "service_supervisor_heartbeat_election_busy",
                scope=self._scope_key,
                budget_s=self._registry.heartbeat_election_budget,
                error=str(exc),
            )

    @property
    def last_heartbeat_phases(self) -> Mapping[str, float]:
        """The registry's stamp sub-phase seconds for the last tick
        (nexus-wo6sc). Exposed here so a tier's timing wrapper can fold them
        into its own log line without reaching into the registry."""
        return self._registry.last_heartbeat_phases

    @property
    def last_heartbeat_unaccounted(self) -> float:
        """Seconds the last stamp spent inside no timed syscall (nexus-wo6sc)."""
        return self._registry.last_heartbeat_unaccounted

    def cycle_to_current(
        self,
        current_version: str,
        *,
        stop_owner: Callable[[], None],
        start_owner: Callable[[], None],
    ) -> bool:
        """Replace a running owner whose version differs from
        ``current_version``. Returns True if a cycle was performed.

        The running owner's version is read from the live lease; on skew,
        ``stop_owner`` tears the old process down and ``start_owner``
        spawns the new-version owner (which re-publishes with the next
        generation). On a version match this is a no-op.
        """
        running = self._registry.discover(self._scope_key)
        if running is None or running.version == current_version:
            return False
        _log.info(
            "service_supervisor_version_cycle",
            scope=self._scope_key,
            running_version=running.version,
            current_version=current_version,
        )
        stop_owner()
        start_owner()
        return True


class SupervisedResource(Protocol):
    """Structural contract a tier's run loop needs from its Supervisor
    wrapper to use ``exit_if_process_unowned`` (GH #1369). ``owns_process``
    is tier-specific (each tier's ``_proc`` handle is a different kind of
    child process — a Java jar, a chroma subprocess, ...), so it stays on
    each tier's own Supervisor class; only the shared "don't heartbeat what
    you don't own" run-loop skeleton lives here."""

    @property
    def owns_process(self) -> bool: ...

    def stop(self) -> None: ...


def exit_if_process_unowned(
    sup: SupervisedResource,
    flush_logging: Callable[[], None],
    *,
    log: Any,
    event: str,
) -> bool:
    """Shared run-loop prelude (RDR-149 §shared primitive, GH #1369): every
    tier's supervise loop calls this immediately after ``sup.start()``, before
    entering its heartbeat loop. Returns True when the caller's run loop must
    exit 0 right away, False when it should proceed to heartbeat as usual.

    Root cause this closes: a tier's ``start()`` can short-circuit on an
    existing, healthy lease (another supervisor already owns the resource)
    without ever assigning the tier's own ``_proc``. Every tier's
    ``heartbeat_once()`` reads "no owned process" as "process died" (it has
    no other way to detect an owned process's exit) and forces a non-zero
    exit — under an OS unit with ``KeepAlive``/``Restart=on-failure`` that
    turns a perfectly healthy coexistence into an unbounded respawn loop,
    since nothing ever kills the ACTUAL owner to free the lease. Checking
    ``owns_process`` before the loop even starts avoids ever making that
    call. ``sup.stop()`` is called before returning True; on the short-circuit
    path this is a proven no-op in every tier that currently uses this helper
    (each guards its lease-touching cleanup on ``self._registry``/
    ``self._supervisor`` being non-``None``, which the short-circuit branch
    never assigns) — kept for defensive symmetry with the loop's other exit
    paths, not because it does anything observable here.
    """
    if sup.owns_process:
        return False
    log.info(event, msg="another supervisor owns the process; exiting cleanly")
    flush_logging()
    sup.stop()
    return True


def fenced_exit_code(fenced: bool) -> int | None:
    """The run-loop exit code a tier's supervisor MUST use once its
    ``ServiceSupervisor.fenced`` flag is True, or ``None`` when not
    fenced (keep heartbeating as usual).

    Shared primitive (RDR-149 §shared primitive, nexus-cd1k0.2): fencing
    itself already lives here (``ServiceSupervisor.heartbeat_tick`` sets
    ``.fenced`` on ``StaleOwnerError``); what was missing was a SINGLE
    place naming what a fenced owner's run loop does next, so two tiers
    could not independently pick two different answers (one exiting 0,
    one exiting non-zero, for the identical fact). The answer is always
    0: a fenced owner already lost the race for this scope to a
    strictly-higher-generation successor — there is no rematch to win by
    respawning, so exiting non-zero here would only trip the OS unit's
    restart policy (``Restart=on-failure`` / ``KeepAlive
    SuccessfulExit=false``) into a doomed repeat.

    This helper is a pure predicate; it does not call ``sup.stop()``.
    The caller's own run-loop tail already calls ``stop()`` uniformly for
    every exit reason, and doing so on a fenced owner is safe BY
    CONSTRUCTION: ``ServiceRegistry.mark_shutting_down``/``relinquish``
    both compare ``owner_token`` against the CURRENT record under the
    election flock and no-op on a mismatch (CA-4) — a fenced
    predecessor's own last-known record never matches the successor's,
    so its shutdown path can never touch the successor's lease. Nothing
    else in a tier's ``stop()`` reaches into a resource this owner does
    not exclusively hold (Postgres, notably, is never stopped by any
    tier's ``stop()``); only THIS owner's own child process is torn down.
    """
    return 0 if fenced else None


def reclaim_lease_if_dead_owner(
    registry: "ServiceRegistry",
    record: "LeaseRecord",
    *,
    log: Any = None,
    event: str = "service_registry_dead_owner_reclaimed",
    budget: Optional[float] = None,
) -> bool:
    """True when *record* was held by a DEAD supervisor and has just been
    relinquished — the caller must proceed to (re)spawn rather than
    short-circuit onto it. False when the record's owner is genuinely
    alive, or the record carries no ``supervisor_pid`` at all (legacy /
    non-supervised — left untouched, never reclaimed spuriously), and
    should be honored as the live owner.

    Shared primitive (RDR-149 §shared primitive, nexus-cd1k0.17): a
    hard-crashed supervisor (OOM-kill, SIGKILL with no relinquish) leaves
    a lease that is still TTL-FRESH — ``ServiceRegistry.discover()``'s
    pure lease-freshness contract (this module's "liveness is lease
    freshness, not pid" invariant) correctly returns it as live, and that
    invariant is UNCHANGED here. This answers a narrower, DIFFERENT
    question on top of a lease HIT (never a miss): is the fresh lease's
    OWNER actually still running, so a self-healing spawner can decide
    whether to honor it or reclaim and respawn. Previously implemented
    ONCE, in the CLI client-spawn path
    (``commands/daemon.py.ensure_storage_supervisor``) only — the
    foreground unit path (``storage_service_daemon._start_locked``) had
    no equivalent, so a unit-launched supervisor discovering a
    dead-owner's fresh lease exited 0 (via ``exit_if_process_unowned``)
    and the OS unit's restart-on-success-exit=never policy left the
    stack down until the lease aged out on its own.

    ``_pid_is_running`` (not ``_pid_is_alive``, nexus-o8dil.21): a ZOMBIE
    supervisor — hard-killed, parent not yet reaped it (routine under a
    non-init PID 1, e.g. a container or CI runner) — answers
    ``os.kill(pid, 0)`` indefinitely; the alive-only probe would never
    fire for exactly the crashed-supervisor case this exists to catch.

    Relinquish is best-effort: a failure is logged (when *log* is given)
    but never raised — the caller's own spawn attempt will publish a
    higher generation regardless (CA-4 fencing prevents double-ownership
    even if the stale record briefly lingers), so a relinquish failure
    must not block the respawn it exists to enable.

    RECYCLED-PID TRADE-OFF (nexus-cd1k0 review round 2, finding 3 —
    stated explicitly, not left implicit): ``pid_running`` is a pure
    ``kill(pid, 0)`` + zombie check, with no identity or cmdline
    verification against the pid it is asked about. If the kernel
    recycles ``supervisor_pid`` to an UNRELATED live process within the
    lease's TTL window (15s for storage_service), that unrelated
    process's mere existence reads as "the owner is alive" — the heal
    does NOT fire, and the stack stays down until the lease naturally
    ages out past its TTL, at which point ``discover()``'s own
    lease-freshness reap takes over regardless. This FAILS SAFE: the
    consequence is a bounded DELAY (at most one TTL window), never
    double-ownership or data corruption — CA-4 generation fencing still
    protects ownership even if this heal is late or never fires at all.
    Recorded here per AGENTS.md's pid-liveness exception list (this
    function is now named there alongside ``sweep_matching_processes``,
    the primitive's other documented pid-based mechanism).

    *budget* bounds the election wait inside the relinquish, as
    ``relinquish(budget=)`` does on every stop-path caller. The stop path calls
    this once it has CONFIRMED its supervisor's exit (a hard-killed supervisor
    never relinquishes its own lease, which left ``status`` reading ``live``
    and the next start reclaiming a dead lease; RDR-224 guide walk,
    nexus-f9bgu). ``None`` keeps the blocking wait the spawners use.
    """
    supervisor_pid = record.payload.get("supervisor_pid")
    if not (isinstance(supervisor_pid, int) and supervisor_pid > 0):
        return False
    if pid_running(supervisor_pid):
        return False
    if log is not None:
        log.warning(
            event,
            supervisor_pid=supervisor_pid,
            scope=record.scope_key,
            msg="fresh lease held by a dead supervisor; relinquishing + re-spawning",
        )
    try:
        registry.relinquish(record, budget=budget)
    except Exception as exc:  # noqa: BLE001 — best-effort reclaim; generation fencing still protects ownership
        if log is not None:
            log.warning(
                f"{event}_relinquish_failed",
                supervisor_pid=supervisor_pid,
                scope=record.scope_key,
                error=str(exc),
            )
    return True


# ── Process-table fallback (nexus-oyo2g) ────────────────────────────────────
#
# ``ServiceRegistry.discover()``'s liveness contract is "lease freshness, not
# pid" (see the module docstring and daemon/AGENTS.md's "Liveness is lease
# freshness, not pid" hot rule) — that invariant is UNCHANGED here. What
# follows is a second, narrower concern: a *lease MISS* is a discovery gap,
# not proof that nothing is running. A TTL-expired lease on a
# stalled-but-alive supervisor (heartbeat stuck, process serving) is
# indistinguishable from a genuinely stopped service at the registry layer.
# ``stop`` cannot honestly report "already stopped" without checking ground
# truth, so — ONLY on a lease miss, and ONLY for the idempotent ``stop``
# verb, never for ``discover()``/election/self-heal — it consults the OS
# process table. This generalizes the mechanism ``upgrade_finish.py``'s
# convergence path already built for exactly this gap
# (``service_stack_pids`` / ``_sweep_surviving_stack``, nexus-cfgo9) into the
# shared primitive so any tier's ``stop`` can reuse it instead of growing a
# second copy.
#
# The raw process-table readers below (``ps``, falling back to a Linux
# ``/proc`` walk with no userland dependency) are the same code that used to
# live in ``upgrade_finish.py``; that module now imports them from here.


#: Where Linux exposes the process table without any userland tool.
PROCFS_ROOT = Path("/proc")


def _procfs_available() -> bool:
    """True when this box exposes a Linux-shaped ``/proc``."""
    return (PROCFS_ROOT / "uptime").exists()


def _parse_etime(etime: str) -> int:
    """``[[dd-]hh:]mm:ss`` -> seconds (POSIX ps etime)."""
    days = 0
    if "-" in etime:
        d, etime = etime.split("-", 1)
        days = int(d)
    parts = [int(p) for p in etime.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, s = parts
    return ((days * 24 + h) * 60 + m) * 60 + s


def _procfs_enumerate() -> list[tuple[int, int, str]]:
    """``[(pid, age_s, command)]`` for EVERY process, read from ``/proc``.

    A minimal container (debian-slim without procps) has no ``ps`` binary
    at all; Linux always mounts ``/proc``, so this fallback removes the
    userland dependency rather than merely tolerating its absence.

    Age is derived the same way ``ps etime`` derives it: system uptime minus
    the process's ``starttime`` (field 22 of ``/proc/<pid>/stat``, in clock
    ticks since boot). A process whose files vanish mid-scan (exited between
    ``iterdir`` and ``read``) is skipped, never guessed at.
    """
    uptime_s = float((PROCFS_ROOT / "uptime").read_text(encoding="utf-8").split()[0])
    hz = os.sysconf("SC_CLK_TCK") or 100
    out: list[tuple[int, int, str]] = []
    for entry in PROCFS_ROOT.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            raw_cmdline = (entry / "cmdline").read_bytes()
            stat = (entry / "stat").read_bytes()  # comm is raw bytes, not always UTF-8
        except (OSError, ValueError):
            continue  # exited mid-scan, or not ours to read
        # Kernel threads have an empty cmdline — never a conexus process.
        command = raw_cmdline.replace(b"\x00", b" ").decode(
            "utf-8", "replace",
        ).strip()
        if not command:
            continue
        # Field 2 (comm) is parenthesised and may itself contain spaces or
        # ')', so index from the LAST ')': the remainder starts at field 3,
        # making starttime (field 22) index 19.
        try:
            after = stat[stat.rindex(b")") + 1:].split()
            start_ticks = float(after[19])
        except (ValueError, IndexError):
            continue
        age = int(max(0.0, uptime_s - start_ticks / hz))
        out.append((pid, age, command))
    return out


def _ps_enumerate() -> list[tuple[int, int, str]] | None:
    """``[(pid, age_s, command)]`` from POSIX ``ps``, or ``None`` when this
    box has no ``ps`` binary at all (the caller then tries ``/proc``).

    ``ps -eo pid,etime,command`` is POSIX-portable (etime, unlike lstart,
    parses identically on macOS and Linux).
    """
    try:
        proc = run_bounded(
            ["ps", "-wweo", "pid,etime,command"],
            timeout=15,
        )
    except FileNotFoundError:
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        # A silent empty ps = zero processes detected = the fail-open class
        # again. Fail loud instead.
        raise RuntimeError(
            f"ps failed (rc={proc.returncode}): {proc.stderr.strip()[:200]}"
        )
    return _parse_ps_table(proc.stdout)


def _parse_ps_table(ps_output: str) -> list[tuple[int, int, str]]:
    """Parse a ``pid etime command`` table into ``[(pid, age_s, command)]``."""
    out: list[tuple[int, int, str]] = []
    for line in ps_output.splitlines()[1:]:
        m = re.match(r"\s*(\d+)\s+(\S+)\s+(.*)", line)
        if not m:
            continue
        try:
            age = _parse_etime(m.group(2))
        except ValueError:
            continue
        out.append((int(m.group(1)), age, m.group(3)))
    return out


def _is_windows(platform: str | None) -> bool:
    return (platform if platform is not None else sys.platform) == "win32"


def _win_info(win_info_api: "winproc_core.WinProcessInfoApi | None") -> "winproc_core.WinProcessInfoApi":
    return win_info_api if win_info_api is not None else winproc_core.ctypes_win_info_api()


def _windows_process_rows(
    api: "winproc_core.WinProcessInfoApi",
) -> list[tuple[int, int, str]]:
    """``[(pid, age_s, command)]`` from the Windows process table
    (RDR-224, nexus-f9bgu.21): a Toolhelp snapshot, then creation time and
    the space-joined argv per process (see :mod:`nexus._install.winproc_core`).
    Raises ``RuntimeError`` when the snapshot cannot be taken, the same
    fail-loud contract as the ``ps`` and ``/proc`` readers."""
    return [
        (pid, int(age), command)
        for pid, _ppid, age, command in winproc_core.enumerate_processes(api)
    ]


def all_process_rows(
    ps_output: str | None = None,
    *,
    platform: str | None = None,
    win_info_api: "winproc_core.WinProcessInfoApi | None" = None,
) -> list[tuple[int, int, str]]:
    """``[(pid, age_s, command)]`` for EVERY process on the box, unfiltered.

    Reads ``ps`` when a ``ps`` binary exists, else ``/proc`` (see
    :func:`_procfs_enumerate`); on Windows, which has neither, the Win32
    process table (:func:`_windows_process_rows`). A box with NEITHER
    raises; so does a box
    whose PRESENT ``ps`` fails or returns an empty table (that is a signal
    worth surfacing — e.g. a hidepid-restricted or corrupted procps — not a
    case to silently route around). It raises rather than reporting an
    empty table: a silent "zero processes" is the fail-open this function
    exists to eliminate. ``ps_output`` is injectable for tests, as are
    *platform* and *win_info_api* (the Windows branch runs on any host).
    """
    if ps_output is not None:
        return _parse_ps_table(ps_output)
    if _is_windows(platform):
        return _windows_process_rows(_win_info(win_info_api))
    rows = _ps_enumerate()
    if rows is None:
        if not _procfs_available():
            raise RuntimeError(
                "this system has neither a 'ps' command nor a readable "
                "/proc filesystem — process-skew detection cannot run "
                "(install procps, or run on a host that provides one)"
            )
        rows = _procfs_enumerate()
    return rows


def process_command(
    pid: int,
    *,
    platform: str | None = None,
    win_info_api: "winproc_core.WinProcessInfoApi | None" = None,
) -> str:
    """The full command line of *pid*, or ``""`` when it is gone.

    Used by pid-recycle re-checks — a bare ``ps -p`` direct call would add
    a userland dependency this module otherwise sheds via ``/proc``. On
    Windows the answer is the space-joined argv from the kernel's copy of
    the command line, the image path when that is unreadable (the same text
    :func:`all_process_rows` reports, so the recycle re-check compares like
    with like), ``""`` when the process is gone.
    """
    if _is_windows(platform):
        return winproc_core.process_command_line(pid, _win_info(win_info_api))
    if _procfs_available():
        try:
            raw = (PROCFS_ROOT / str(pid) / "cmdline").read_bytes()
        except OSError:
            return ""
        return raw.replace(b"\x00", b" ").decode("utf-8", "replace").strip()
    try:
        probe = run_bounded(
            ["ps", "-ww", "-p", str(pid), "-o", "command="],
            timeout=10,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return ""
    return probe.stdout.strip()


def process_argv(
    pid: int,
    *,
    platform: str | None = None,
    win_info_api: "winproc_core.WinProcessInfoApi | None" = None,
) -> list[str]:
    """The argv of *pid* as a list, or ``[]`` when it is gone or this platform
    cannot give one. :func:`process_command` joins the arguments with spaces, so
    an argument that holds a space (a config directory) cannot be told from
    two; a caller that must compare one argument exactly reads this instead.
    ``/proc/<pid>/cmdline`` is NUL-separated; Windows splits the kernel's
    command line by the C runtime rules. ``ps`` (macOS) offers only the joined
    text, so there the answer is ``[]`` and the caller falls back to
    :func:`process_command`."""
    if _is_windows(platform):
        return winproc_core.process_argv(pid, _win_info(win_info_api))
    if _procfs_available():
        try:
            raw = (PROCFS_ROOT / str(pid) / "cmdline").read_bytes()
        except OSError:
            return []
        parts = raw.split(b"\x00")
        if parts and parts[-1] == b"":
            parts.pop()
        return [part.decode("utf-8", "replace") for part in parts]
    return []


#: Win32 values :func:`pid_alive`'s Windows branch reads (winnt.h, winerror.h,
#: winbase.h). Module-level so tests script the same numbers.
PROCESS_QUERY_LIMITED_INFORMATION: int = 0x1000
SYNCHRONIZE: int = 0x00100000
ERROR_ACCESS_DENIED: int = 5
ERROR_INVALID_PARAMETER: int = 87
WAIT_OBJECT_0: int = 0x0
WAIT_TIMEOUT: int = 0x102
WAIT_FAILED: int = 0xFFFFFFFF
_MAX_WINDOWS_PID: int = 0xFFFFFFFF


class WinProcessApi(Protocol):
    """The three kernel32 calls :func:`pid_alive` makes on Windows.

    Injected so the Windows branch runs under test on any host; the real
    binding is :func:`_ctypes_win_process_api`.
    """

    def open_process(self, pid: int) -> tuple[int | None, int]:
        """``OpenProcess(QUERY_LIMITED_INFORMATION | SYNCHRONIZE)``:
        ``(handle, 0)`` on success, ``(None, GetLastError())`` on failure."""
        ...

    def wait_zero(self, handle: int) -> int:
        """``WaitForSingleObject(handle, 0)``."""
        ...

    def close(self, handle: int) -> None:
        """``CloseHandle(handle)``."""
        ...


class _CtypesWinProcessApi:
    def __init__(self) -> None:
        import ctypes  # noqa: PLC0415 — Windows-only binding, built on first Windows probe
        from ctypes import wintypes  # noqa: PLC0415

        self._ctypes = ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        k32.CloseHandle.restype = wintypes.BOOL
        self._k32 = k32

    def open_process(self, pid: int) -> tuple[int | None, int]:
        handle = self._k32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid,
        )
        if not handle:
            return None, self._ctypes.get_last_error()  # type: ignore[attr-defined]
        return handle, 0

    def wait_zero(self, handle: int) -> int:
        return self._k32.WaitForSingleObject(handle, 0)

    def close(self, handle: int) -> None:
        self._k32.CloseHandle(handle)


_win_api_cache: list[WinProcessApi] = []


def _ctypes_win_process_api() -> WinProcessApi:
    """The real kernel32 binding, built once per process. Windows only."""
    if not _win_api_cache:
        _win_api_cache.append(_CtypesWinProcessApi())
    return _win_api_cache[0]


def _windows_pid_alive(pid: int, api: WinProcessApi) -> bool:
    """Windows liveness: open the process and ask whether it has exited.

    A Windows process object outlives its exit for as long as any handle
    to it is open, so a successful ``OpenProcess`` alone proves nothing;
    the zero-timeout wait is the answer (signalled = exited). There is no
    zombie state, so :func:`pid_running` needs no Windows counterpart.
    The wait, not ``GetExitCodeProcess``, because a process that exits
    with code 259 reads as ``STILL_ACTIVE`` there.

    Ambiguity reads as alive, matching the POSIX arm: access denied (the
    process exists under another user, or is protected), any other open
    error, and a failed wait.
    """
    if pid > _MAX_WINDOWS_PID:
        return False
    handle, last_error = api.open_process(pid)
    if handle is None:
        return last_error != ERROR_INVALID_PARAMETER
    try:
        return api.wait_zero(handle) != WAIT_OBJECT_0
    finally:
        api.close(handle)


def pid_alive(
    pid: int,
    *,
    platform: str | None = None,
    win_api: WinProcessApi | None = None,
    own_user_only: bool = False,
) -> bool:
    """True when *pid* names a process that has not exited.

    *own_user_only* (POSIX) answers False for a process this user may not
    signal: it is another user's, so nothing this user started is that
    process (a recorded pid recycled after a reboot, nexus-3rc7t.9).

    THE single implementation (nexus-oyo2g review finding 3): this used to
    be duplicated in ``storage_service_daemon._pid_is_alive`` with a
    diverged ``OSError`` edge case — that module now imports this function
    under its old name instead of defining its own. Kept THIS module's
    more permissive-on-ambiguity semantics: an ``OSError`` other than
    ``ProcessLookupError`` (ESRCH) is treated as "alive" rather than
    "dead". A liveness probe that decides whether to skip a kill/declare
    "nothing to signal" must not treat an ambiguous errno as proof of
    death — a false "dead" here is exactly the class of bug this bead
    fixes (declaring something stopped when it might still be running).

    POSIX signals 0. Windows must not: CPython maps ``os.kill(pid, 0)`` to
    ``CTRL_C_EVENT`` there, so it asks kernel32 through ``ctypes`` instead:
    ``OpenProcess``, a zero-timeout ``WaitForSingleObject``, ``CloseHandle``
    (:func:`_windows_pid_alive`; RDR-224, nexus-f9bgu.25). psutil is not a
    dependency of this package. *platform* (default
    ``sys.platform``) and *win_api* are injection seams so both arms run
    under test on every host. ``tests/test_pid_alive_single_probe_lint.py``
    keeps this the only ``os.kill(pid, 0)`` in ``src/nexus``.
    """
    if pid <= 0:
        return False
    if (platform if platform is not None else sys.platform) == "win32":
        return _windows_pid_alive(
            pid, win_api if win_api is not None else _ctypes_win_process_api(),
        )
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return not own_user_only
    except OSError as exc:
        return exc.errno != errno.ESRCH
    return True


def process_state(pid: int, *, platform: str | None = None) -> str | None:
    """The kernel's scheduler-state letter for *pid* (``R``, ``S``, ``D``,
    ``Z``, ``T``, ...), or ``None`` when it cannot be determined.

    ``None`` means UNKNOWN, never "dead": the process may be gone, the
    state may be unreadable (permissions, hidepid), or this box may offer
    no way to ask at all. Callers must fall back to their permissive
    default on ``None`` rather than reading it as a state — see
    :func:`pid_running`.

    Linux answers from ``/proc/<pid>/stat``: the state is the field
    immediately after ``comm``, and ``comm`` is parenthesised and may
    itself contain spaces or ``)``, so the parse indexes from the LAST
    ``)`` (the same discipline as :func:`_procfs_enumerate`). Elsewhere
    (macOS, BSD) ``ps -o state=`` is the portable equivalent; its output
    can carry trailing flag characters (``S+``, ``R<``), so only the first
    character is significant.

    Windows has no scheduler-state letter and no zombie: a process that has
    exited is simply dead, which :func:`pid_alive` already answers. So it
    is always ``None`` there, which :func:`pid_running` reads as running,
    and no ``ps`` is spawned (RDR-224, nexus-f9bgu.21).
    """
    if pid <= 0:
        return None
    if _is_windows(platform):
        return None
    if _procfs_available():
        try:
            stat = (PROCFS_ROOT / str(pid) / "stat").read_bytes()  # comm is raw bytes, not always UTF-8
        except OSError:
            return None
        try:
            return stat[stat.rindex(b")") + 1:].split()[0].decode("ascii", "replace")
        except (ValueError, IndexError):
            return None
    try:
        probe = run_bounded(
            ["ps", "-o", "state=", "-p", str(pid)],
            timeout=10,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return None
    state = probe.stdout.strip()
    return state[0] if state else None


def pid_running(pid: int) -> bool:
    """True when *pid* is alive AND actually EXECUTING — i.e. NOT a zombie
    awaiting reap by its parent.

    :func:`pid_alive` is ``os.kill(pid, 0)``, which SUCCEEDS for a zombie:
    a terminated process whose exit status no parent has collected still
    owns its pid and still accepts signal 0. That is correct for "may I
    signal this pid?" and WRONG for "did my kill work?" — SIGKILL is
    unblockable, so a pid that still answers ``os.kill(pid, 0)`` after one
    is either a zombie or genuinely wedged in uninterruptible sleep, and
    only the second is worth alarming about.

    The distinction is load-bearing, not theoretical (nexus-o8dil.21): a
    storage-service supervisor + engine orphaned to a PID 1 that is not a
    real init (a container whose PID 1 is a shell script, a CI runner)
    stay zombies indefinitely, so ``nx daemon service stop`` reported
    "pid(s) N survived SIGKILL", exited 1, and told the operator not to
    run ``start`` — on a stop that had in fact succeeded completely.

    UNKNOWN state (``process_state`` -> ``None``) is treated as RUNNING,
    matching :func:`pid_alive`'s permissive-on-ambiguity discipline: a
    genuine survivor (uninterruptible ``D``) must stay loud, and an
    unaskable box must never be silently downgraded to "clean stop".
    """
    if not pid_alive(pid):
        return False
    return process_state(pid) != "Z"


#: How long a SIGKILLed pid gets to actually leave the process table (or at
#: least reach ``Z``) before :func:`terminate_pids` reports it as a
#: survivor. The predecessor was a single flat ``sleep(0.5)``, which is a
#: race even on a box with a prompt reaper: a JVM being SIGKILLed plus the
#: parent's ``wait()`` round-trip under load routinely exceeds 500 ms.
#: Polling to a bound is both faster in the common case (returns as soon as
#: the pid is gone) and correct in the slow one.
_POST_KILL_SETTLE_S: float = 5.0


def _is_gone_pid_error(exc: OSError, platform: str | None) -> bool:
    """True for the errors a hard kill of a pid that is gone, or not ours, raises.

    POSIX: ``ProcessLookupError`` (ESRCH) and ``PermissionError`` (EPERM), exactly
    what every stop site caught before this was shared. Windows adds
    ``OSError: [WinError 87]`` (``ERROR_INVALID_PARAMETER``, errno ``EINVAL``), what
    ``os.kill`` raises there for a pid that has exited. Nothing else is a gone-pid
    error: ``EINVAL`` on POSIX is a bad signal number, a programmer error that must
    not read as "the process is already dead".
    """
    if isinstance(exc, (ProcessLookupError, PermissionError)):
        return True
    if _is_windows(platform):
        return getattr(exc, "winerror", None) == ERROR_INVALID_PARAMETER or exc.errno == errno.EINVAL
    return False


def hard_kill_pid(pid: int, *, platform: str | None = None) -> bool:
    """The platform's hard kill of one pid. Never raises for a pid that is gone.

    ``True`` when the kill was delivered, ``False`` when the pid no longer
    exists or is not ours to kill. Only the gone-pid errors are swallowed
    (:func:`_is_gone_pid_error`); any other ``OSError`` propagates, so a
    failure that is NOT "the process is already dead" is not reported as one
    (RDR-224, nexus-f9bgu.33, review m3). On Windows ``os.kill`` of a pid that
    has already exited raises ``OSError: [WinError 87]`` rather than
    ``ProcessLookupError``, so a process that died between the grace wait and the
    kill turned a stop into a traceback (measured on native Windows, RDR-224,
    nexus-f9bgu.19). *platform* (default ``sys.platform``) is the seam that runs
    that arm on every host.

    Delivery is not death: ``SIGKILL`` and ``TerminateProcess`` both return
    before the process has left the table. A caller that reports "stopped"
    confirms with :func:`wait_for_exit`.
    """
    try:
        os.kill(pid, KILL_SIGNAL)
    except OSError as exc:
        if _is_gone_pid_error(exc, platform):
            return False
        raise
    return True


def wait_for_exit(
    pids: list[int], *, timeout_s: float = _POST_KILL_SETTLE_S, poll_s: float = 0.1,
) -> list[int]:
    """Wait up to *timeout_s* for every pid to stop RUNNING (zombies count as
    stopped, see :func:`pid_running`); returns the pids still running.

    The confirmation half of a stop: a stop is done when the targets have
    exited, never when the signal was sent. ``stop_storage_service`` calls it
    after its hard kill on EVERY platform (RDR-224, nexus-f9bgu.33, review m3):
    POSIX used to send ``SIGKILL`` and move on, and now reports a supervisor that
    outlives the kill by *timeout_s* (an unreaped or foreign-uid process) as
    stubborn, so the CLI exits non-zero where it used to say "stopped". A
    SIGKILLed child that is reaped promptly, or left a zombie, reads as exited.
    """
    live = [p for p in pids if pid_running(p)]
    deadline = time.monotonic() + timeout_s
    while live and time.monotonic() < deadline:
        time.sleep(poll_s)
        live = [p for p in live if pid_running(p)]
    return live


@dataclass(frozen=True)
class GracefulStopSend:
    """What :func:`request_graceful_stop` did for one pid.

    ``sent`` means a stop signal was handed to the OS. It is NOT proof the
    process will exit: on Windows the send can return ``TRUE`` and deliver
    nothing, so a stop is confirmed by the target's exit (:func:`pid_alive`),
    never by this. ``refused`` is the Windows cross-session case
    (``AttachConsole`` access denied): the process was never signalled and
    must NOT be hard-killed either. ``target_session`` and ``own_session``
    are filled for a refusal so the caller can say where the stop has to come
    from.
    """

    pid: int
    sent: bool
    refused: bool = False
    gone: bool = False
    error: int | None = None
    target_session: int | None = None
    own_session: int | None = None
    #: Where a failed send stopped (``win_console.ConsoleBreakResult.stage``);
    #: ``"helper"`` marks a refusal that is "could not ask", not "access denied".
    stage: str | None = None


def request_graceful_stop(
    pid: int,
    *,
    platform: str | None = None,
    console_api: "win_console.WinConsoleApi | None" = None,
) -> GracefulStopSend:
    """Ask *pid* to stop, the way its platform does it. Never raises.

    POSIX: ``SIGTERM``, exactly as every stop site did before this existed
    (a ``PermissionError`` is not a refusal there; the caller's escalation
    ladder carries on as it always did). Windows: ``SIGTERM`` is
    ``TerminateProcess``, which is the hard kill, so the stop is
    ``CTRL_BREAK`` to the target's console process group, sent after
    attaching to the target's console (:mod:`nexus.util.win_console`;
    RDR-224, nexus-f9bgu.17). That reaches a target spawned with
    ``CREATE_NEW_PROCESS_GROUP`` on a console, which is how the supervisor
    and the engine are spawned.

    *platform* (default ``sys.platform``) and *console_api* are injection
    seams so both arms run under test on every host.
    """
    if not _is_windows(platform):
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return GracefulStopSend(pid=pid, sent=False, gone=True)
        except PermissionError:
            return GracefulStopSend(pid=pid, sent=False)
        return GracefulStopSend(pid=pid, sent=True)
    if console_api is not None:
        result = win_console.send_ctrl_break_via_console(pid, console_api)
    else:
        # Production: the attach/send sequence runs in a helper process, so the
        # CLI's own console is never detached (nexus-f9bgu.33, review S2).
        result = win_console.send_ctrl_break_via_helper(pid)
    return GracefulStopSend(
        pid=pid,
        sent=result.sent,
        refused=result.refused,
        error=result.error,
        target_session=result.target_session,
        own_session=result.own_session,
        stage=result.stage,
    )


def terminate_pids(
    pids: list[int],
    *,
    grace_s: float = 10.0,
    platform: str | None = None,
    console_api: "win_console.WinConsoleApi | None" = None,
    refused_out: list[GracefulStopSend] | None = None,
    unsignalled_out: list[int] | None = None,
) -> list[int]:
    """Graceful stop (:func:`request_graceful_stop`), wait up to *grace_s*,
    then the hard kill. Returns pids still RUNNING afterwards (never
    zombies, see :func:`pid_running`).

    A pid that both signals fail on with EPERM (another user owns it, nexus-f3yqd.2.22) was never
    stopped and did not survive a kill either. When *unsignalled_out* is given it is listed there,
    still running, and left out of the return; without it it is returned with the survivors, as it
    always was. The hard kill is tried at once for such a pid: there is no graceful stop to wait for.

    A SIGSTOPped process never acts on SIGTERM while stopped, which is
    exactly why the escalation to the uncatchable, unblockable SIGKILL is
    unconditional rather than a best-effort nicety (nexus-oyo2g repro c:
    double-spawn from a frozen supervisor). A ``T``-state process is still
    reported as running here and still gets the escalation — only ``Z``
    (already dead, merely unreaped) is excluded.

    A pid whose stop was REFUSED (Windows, another session: nothing could be
    sent) is never escalated: the hard kill would do to it what the refusal
    exists to avoid. It is left alone, counted among the returned survivors
    when still running, and described in *refused_out* when that list is
    given. The wait and the escalation cover only the pids that were sent.

    The survivor verdict is zombie-aware and bounded-retry rather than a
    single post-SIGKILL sleep (nexus-o8dil.21), which makes this tolerant
    of a CONCURRENT killer as a side effect: a pid another sweep already
    killed and reaped reads as ESRCH, and one it killed but has not reaped
    yet reads as ``Z`` — neither is a survivor. Both legs previously
    produced a false "survived SIGKILL".
    """
    candidates = [p for p in pids if pid_running(p)]
    refused: list[int] = []
    live: list[int] = []
    denied: list[int] = []
    for pid in candidates:
        send = request_graceful_stop(pid, platform=platform, console_api=console_api)
        if send.refused:
            refused.append(pid)
            if refused_out is not None:
                refused_out.append(send)
        elif not send.sent and not send.gone and not _is_windows(platform):
            denied.append(pid)  # POSIX EPERM: request_graceful_stop answers sent=False, gone=False
        else:
            live.append(pid)
    live.extend(pid for pid in denied if hard_kill_pid(pid, platform=platform))
    unsignalled = [p for p in denied if p not in live and pid_running(p)]
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        live = [p for p in live if pid_running(p)]
        if not live:
            break
        time.sleep(0.2)
    else:
        for pid in live:
            hard_kill_pid(pid, platform=platform)
        settle_deadline = time.monotonic() + _POST_KILL_SETTLE_S
        while True:
            live = [p for p in live if pid_running(p)]
            if not live or time.monotonic() >= settle_deadline:
                break
            time.sleep(0.1)
    if unsignalled_out is not None:
        unsignalled_out.extend(unsignalled)
        unsignalled = []
    return live + [p for p in refused if pid_running(p)] + unsignalled


@dataclass(frozen=True)
class HolderStopResult:
    """What :func:`stop_tier_holders` did.

    ``stopped``: recorded pids that ran our command and are gone now.
    ``survivors``: ours, still running after the hard kill, or refused.
    ``refused``: the Windows cross-session refusals among the survivors.
    ``unreadable``: alive, but the command line could not be read, so not
    signalled (an empty read is inconclusive, never proof it is not ours).
    ``foreign``: alive and running something else (a recycled pid); untouched.
    ``invisible``: no such pid here, but its record's heartbeat is fresh, so a
    holder this process cannot see (another PID namespace) is still beating;
    nothing was signalled and the record stays (nexus-dyfsw).
    """

    stopped: tuple[int, ...] = ()
    survivors: tuple[int, ...] = ()
    refused: tuple[GracefulStopSend, ...] = ()
    unreadable: tuple[int, ...] = ()
    foreign: tuple[int, ...] = ()
    invisible: tuple[int, ...] = ()


def own_pid_namespace() -> str | None:
    """This process's PID-namespace id (``readlink /proc/self/ns/pid``, e.g. ``pid:[4026531836]``), or None.

    None where there are no PID namespaces (macOS, Windows) or the link cannot be read.
    """
    try:
        return os.readlink("/proc/self/ns/pid")
    except OSError:
        return None


def pid_ns_field() -> dict[str, str]:
    """``{"pid_ns": <id>}`` for a record's payload where the id can be read, else nothing (nexus-dyfsw).

    A lease payload and the MinerU pid file both stamp their publisher with it, and
    :func:`payload_from_other_pid_namespace` reads it back.
    """
    ns = own_pid_namespace()
    return {"pid_ns": ns} if ns else {}



def lease_holder_invisible(
    record: LeaseRecord,
    pid: int,
    *,
    alive: Callable[[int], bool] | None = None,
    now: float | None = None,
) -> bool:
    """True when *pid* is not alive here, *record* still heartbeats, and it was published from another PID namespace (nexus-dyfsw).

    The one rule every stop path applies to a holder it cannot see. The lease records its
    publisher's PID-namespace id (``pid_ns``, Linux). When that differs from ours, an
    absent pid with a fresh heartbeat is a holder alive where this process cannot see it,
    so its record must not be relinquished and nothing may be started beside it. In our
    own namespace an absent pid is a dead holder (a SIGKILLed supervisor whose lease has
    not aged out yet), as before, and so is a lease that records no namespace (an older
    client, macOS, Windows). *alive* is the caller's own liveness probe (default
    :func:`pid_running`).
    """
    if not lease_from_other_pid_namespace(record):
        return False
    # Its pid names nothing here, so a local process with the same number proves nothing
    # either way: the heartbeat alone decides.
    del pid, alive
    return record.is_fresh(time.time() if now is None else now)


def lease_from_other_pid_namespace(record: LeaseRecord) -> bool:
    """True when *record* was published from a PID namespace other than ours (nexus-dyfsw).

    A lease with no ``pid_ns`` (an older client, macOS, Windows) is never "other". A lease that
    has one, read where PID namespaces do not exist (macOS or Windows reading a Linux container's
    lease through a shared directory), is other: its pids mean nothing here. A Linux reader that
    cannot read its own namespace keeps the old rule.
    """
    return payload_from_other_pid_namespace(record.payload)


def payload_from_other_pid_namespace(payload: Mapping[str, Any]) -> bool:
    """:func:`lease_from_other_pid_namespace` for any record that carries a ``pid_ns`` field.

    The MinerU pid file is such a record (nexus-dyfsw site 3); it reads the same rule rather than
    keeping a copy of it.
    """
    theirs = payload.get("pid_ns")
    if not theirs:
        return False
    ours = own_pid_namespace()
    if ours is None:
        return not _platform_has_pid_namespaces()
    return theirs != ours


def _platform_has_pid_namespaces() -> bool:
    """Linux has PID namespaces; macOS and Windows do not (a test seam, so no test patches sys.platform)."""
    return sys.platform.startswith("linux")


#: What the pid-recycle re-check found: the pid runs our command, runs something
#: else, or has a command line that could not be read.
HolderIdentity = Literal["ours", "foreign", "unreadable"]


def holder_identity(
    pid: int,
    *,
    is_ours: Callable[[str], bool],
    platform: str | None = None,
    command: Callable[[int], str] | None = None,
    is_ours_argv: Callable[[list[str]], bool] | None = None,
    argv_of: Callable[[int], list[str]] | None = None,
) -> HolderIdentity:
    """The pid-recycle re-check every stop site makes before it signals a recorded pid. Fails closed.

    Only ``"ours"`` may be signalled. An empty command line is ``"unreadable"``, never ours: the
    pid may have exited, or belong to another user, and on Linux ``/proc/<pid>/cmdline`` reads
    empty while a just-spawned child is still in ``execve``, so under load a reused pid can read
    empty and be someone else's process (nexus-f3yqd). *command* defaults to
    :func:`process_command`; with *is_ours_argv*, a readable argv (*argv_of*, default
    :func:`process_argv`) decides, and *is_ours* decides on the joined command line otherwise.
    """
    cmd = command(pid) if command is not None else process_command(pid, platform=platform)
    if not cmd:
        return "unreadable"
    if is_ours_argv is not None:
        argv = argv_of(pid) if argv_of is not None else process_argv(pid, platform=platform)
        if argv:
            return "ours" if is_ours_argv(argv) else "foreign"
    return "ours" if is_ours(cmd) else "foreign"


def stop_tier_holders(
    *,
    dir: Path,
    tier: str,
    is_ours: Callable[[str], bool],
    pid_key: str = "pid",
    grace_s: float = 12.0,
    platform: str | None = None,
    console_api: "win_console.WinConsoleApi | None" = None,
    command: Callable[[int], str] | None = None,
    keep_foreign_leases: bool = False,
    is_ours_argv: Callable[[list[str]], bool] | None = None,
    argv_of: Callable[[int], list[str]] | None = None,
) -> HolderStopResult:
    """Stop every process a tier's lease records name, and drop the records.

    The TEARDOWN stop (``nx uninstall``, RDR-224 nexus-7xzc1): no respawn,
    unlike ``nx daemon restart-stale``. Every record of *tier* under *dir* is
    read, fresh or stale, since a holder whose heartbeat lapsed may still run
    and still hold files open. A recorded pid is signalled only when its live
    command line satisfies *is_ours* (the pid-recycle re-check every stop site
    makes). The stop is :func:`terminate_pids`: the graceful send, *grace_s*
    for the holder's bounded drain, then the hard kill; a Windows cross-session
    refusal is never escalated. The pid is ``endpoint[pid_key]``, else
    ``payload[pid_key]`` (the storage service records ``supervisor_pid`` in its
    payload, the aspect worker ``pid`` in its endpoint). A record is relinquished unless its pid is
    still running our command afterwards, so a dead holder's lease goes too; a pid that cannot be
    seen here keeps its record while the record's heartbeat is fresh (``invisible``, nexus-dyfsw).
    A pid that is alive but runs something else (``foreign``) is a recycled
    pid, so by default its record goes as well; a caller whose stop must not
    read as done while a live process stays unexplained passes
    ``keep_foreign_leases=True`` and the record stays (nexus-wl9pk). A caller
    whose identity test must compare one argument exactly (a directory that
    holds a space is one argv element, two tokens of the joined text) passes
    *is_ours_argv*: it decides when the pid's argv can be read (*argv_of*,
    default :func:`process_argv`), and *is_ours* decides when it cannot.
    Never raises for a missing or unreadable registry directory.
    """
    read_command = command or (lambda pid: process_command(pid, platform=platform))
    read_argv = argv_of or (lambda pid: process_argv(pid, platform=platform))
    registry = ServiceRegistry(dir=dir, tier=tier)
    records = registry.records()
    targets: list[int] = []
    unreadable: list[int] = []
    foreign: list[int] = []
    invisible: list[int] = []
    now = time.time()

    def _pid_of(record: LeaseRecord) -> object:
        return record.endpoint.get(pid_key, record.payload.get(pid_key))

    for record in records:
        pid = _pid_of(record)
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or pid == os.getpid():
            continue
        if pid in targets or pid in unreadable or pid in foreign or pid in invisible:
            continue
        identity = holder_identity(
            pid, is_ours=is_ours, command=read_command, is_ours_argv=is_ours_argv, argv_of=read_argv,
        )
        if identity == "unreadable":
            if pid_running(pid):
                unreadable.append(pid)
            elif lease_holder_invisible(record, pid, now=now):
                # nexus-dyfsw: a pid this process cannot see whose holder still heartbeats is
                # alive elsewhere (another PID namespace); dropping its record would let a
                # second holder start beside it.
                invisible.append(pid)
            continue
        if identity == "ours":
            targets.append(pid)
        elif pid_running(pid):
            foreign.append(pid)
    refused: list[GracefulStopSend] = []
    survivors = (
        terminate_pids(
            targets, grace_s=grace_s, platform=platform, console_api=console_api,
            refused_out=refused,
        )
        if targets
        else []
    )
    held = set(survivors) | set(unreadable) | set(invisible)
    if keep_foreign_leases:
        held |= set(foreign)
    for record in records:
        if _pid_of(record) in held:
            continue
        try:
            registry.relinquish(record, budget=DEFAULT_STOP_ELECTION_BUDGET)
        except Exception:  # noqa: BLE001 — a record left behind ages out; the stop already happened
            _log.debug("stop_tier_holders_relinquish_failed", tier=tier, scope=record.scope_key)
    return HolderStopResult(
        stopped=tuple(p for p in targets if p not in survivors),
        survivors=tuple(survivors),
        refused=tuple(refused),
        unreadable=tuple(unreadable),
        foreign=tuple(foreign),
        invisible=tuple(invisible),
    )


# -- stop marker (RDR-224, nexus-f9bgu.33) ----------------------------------
#
# A deliberate stop must beat the Windows Task Scheduler launcher
# (``windows_autostart.run_launcher``), which respawns the supervisor after any
# non-zero exit. The stop path writes this marker BEFORE it signals anything;
# the launcher does not spawn (or respawn) while the marker is not older than
# its last spawn; a start clears it. Windows only: launchd and systemd already
# stand down on exit 0 and have no launcher of ours in front of them.


def stop_marker_path(config_dir: Path, tier: str, scope_key: str) -> Path:
    """``<config_dir>/<tier>_stop.<scope_key>``: one marker per service identity."""
    return Path(config_dir) / f"{tier}_stop.{scope_key}"


def write_stop_marker(
    config_dir: Path,
    tier: str,
    scope_key: str,
    *,
    platform: str | None = None,
    clock: Callable[[], float] = time.time,
) -> Path | None:
    """Record "a stop was requested now". Returns the path, or ``None`` off Windows.

    Created owner-only through :func:`nexus._winsec.open_private` like every
    other file in the config directory that steers a process. Written in place
    (no temp file and rename): a reader that catches it mid-write falls back to
    the file's own timestamp, and a rename would add a sharing-violation window.
    """
    if not _is_windows(platform):
        return None
    path = stop_marker_path(config_dir, tier, scope_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = open_private(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, platform=platform)
    try:
        os.write(fd, json.dumps({"requested_at": clock(), "pid": os.getpid()}).encode("utf-8"))
    finally:
        os.close(fd)
    return path


def stop_requested_since(config_dir: Path, tier: str, scope_key: str, since: float) -> bool:
    """True when a stop marker exists that is not older than *since* (epoch seconds).

    An unparseable or half-written marker is dated by its file time, so a
    marker the launcher reads while the stop is still writing it still counts.
    A missing marker, or one that cannot be read, is no request.
    """
    path = stop_marker_path(config_dir, tier, scope_key)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        try:
            return path.stat().st_mtime >= since
        except OSError:
            return False
    except UnicodeDecodeError:
        text = ""
    try:
        requested_at = float(json.loads(text)["requested_at"])
    except (ValueError, KeyError, TypeError):
        try:
            requested_at = path.stat().st_mtime
        except OSError:
            return False
    return requested_at >= since


def clear_stop_marker(config_dir: Path, tier: str, scope_key: str) -> None:
    """Remove the stop marker; a start's way of saying "run again". Idempotent."""
    with contextlib.suppress(OSError):
        stop_marker_path(config_dir, tier, scope_key).unlink()


def storage_service_stack_matcher(
    config_dir: Path, *, platform_tag: str | None = None, platform: str | None = None,
) -> Callable[[str], bool]:
    """Argv predicate matching the storage-service SUPERVISOR (``nx daemon
    service start --foreground --config-dir <config_dir>``) or ENGINE
    (argv[0] under ``<config_dir>/service/nexus-service``) belonging to
    *config_dir*.

    Token-exact on ``--config-dir`` — never a substring test: ``--config-dir``
    is the documented multi-profile mechanism, and a bare
    ``str(config_dir) in command`` would match ``.config/nexus`` against
    ``.config/nexus-staging``'s command line, folding a healthy sibling
    profile's supervisor into a kill set. The engine match is a literal
    prefix match on the whole *engine_path* string for the same reason
    (never a substring match on a `tail .../nexus-service.log` or similar
    diagnostic command) — see the space-safety note below for why this is
    a prefix check rather than a ``.split()``-then-compare.

    Flagless supervisors (nexus-cd1k0.3, nexus-oacd3, nexus-uy35j): a command
    with no ``--config-dir`` token names no directory. The shipped
    launchd/systemd units used to exec ``nx daemon service start
    --foreground`` bare, and a user (or the release battery's local-service
    gate) can still type one; ``nx daemon service install``,
    ``ensure_storage_supervisor`` and ``upgrade_finish.py`` now always pass the
    flag, so what reaches this branch is a legacy unit or a hand-typed start.
    The text alone cannot say which directory it serves, so this function
    offers a bare supervisor command (the head test is
    :func:`_is_bare_supervisor_head`) for ANY *config_dir*, and an explicit
    ``--config-dir`` naming another directory never matches by omission.

    The directory is decided by :func:`storage_service_member_check`, the
    second stage every sweep applies to a flagless candidate. It reads the
    process's own ``NEXUS_CONFIG_DIR`` / ``HOME`` and accepts the process only
    when they resolve to *config_dir*, so a bare start with
    ``NEXUS_CONFIG_DIR=D`` is found by ``stop(D)`` and left alone by a stop for
    any other directory; an unreadable environment fails closed and is reported
    (``ProcessSweepResult.unreadable``). Before nexus-uy35j the flagless branch
    was gated on the target being the default dir, which made ``stop(D)`` for a
    non-default ``D`` miss such a start. This function matches on text alone,
    so a caller that signals what it returns must apply the check too. On
    Windows there is no environment reader, so every bare start is
    ``unreadable`` for every target and is stopped through its lease only.

    Space-safety (nexus-cd1k0.3): the process table's ``command`` string
    is already a SPACE-JOINED rendering of the real argv (``/proc/<pid>/
    cmdline`` NUL bytes replaced with spaces, or ``ps``'s single-string
    output) — true argv boundaries are lost before this function ever
    sees the string, so a config_dir containing a space cannot be
    recovered by re-splitting on whitespace: ``command.split()`` would
    slice it apart and never match. Every comparison below is therefore
    a literal SUBSTRING/PREFIX/SUFFIX check against the whole
    *engine_path* / *target* string, never a re-tokenization — correct
    for a config_dir with an EMBEDDED space, as far as this platform's
    process-table abstraction allows; it cannot help a config_dir that
    also embeds a value indistinguishable from a following flag or the
    NUL-turned-space bytes.

    Windows spellings (RDR-224 test review m5, nexus-f9bgu.35): a Windows row
    reaches this function through ``winproc_core.render_command_line``, so a
    quoted, backslashed config_dir with a space in it is matched like any other
    (``tests/daemon/test_windows_case_insensitive_paths.py``). A ``--config-dir``
    spelt with a trailing separator or a ``\\\\?\\`` prefix is NOT normalised, on
    purpose: every command line nexus writes (the CLI spawn, the Task Scheduler
    launcher, the unit templates) is ``str(Path)``, which carries neither, so the
    matcher reads what nexus writes; a hand-typed ``start --foreground`` in one
    of those spellings is outside that contract and is still stopped through its
    lease.
    """
    # The installed engine is nexus-service.exe on Windows (nexus-f9bgu.15),
    # so the exact path comes from the one function that knows that.
    from nexus.daemon.binary_lifecycle import (  # noqa: PLC0415 — deferred: binary_lifecycle is a sibling the registry's import graph does not otherwise need
        well_known_binary_path,
    )

    engine_path = str(well_known_binary_path(config_dir, platform_tag=platform_tag))
    target = str(config_dir)
    # nexus-cd1k0.6 finding (9): an engine launched via an EXPLICIT
    # NEXUS_SERVICE_BIN / NEXUS_SERVICE_JAR override (the dev/test opt-in
    # storage_service_daemon.py's _resolve_launch_artifact honours) runs
    # from a path OUTSIDE <config_dir>/service/nexus-service, so the
    # well-known-path check above never matched its process-table row —
    # every caller of this matcher (the changelog-lock liveness gate that
    # gates `_release_stale_changelog_lock`, `stop`, `restart-stale`'s
    # sweep) saw no engine at all and could treat a genuinely alive,
    # possibly-migrating engine as dead. These overrides are read from
    # THIS process's own environment, same as the launch that resolved
    # them (`_resolve_launch_artifact` reads the identical env vars), and
    # canonicalized the same way (`Path(...).resolve(strict=False)`) so
    # the comparison matches what actually landed in the spawned argv.
    # Native (argv[0] = binary path): same position-anchored check as the
    # well-known path. The alternate JVM launch kind's argv marker is
    # resolved via a helper HOSTED IN storage_service_daemon.py, not
    # constructed here — RDR-161's amendment confines every literal
    # identifier for that launch kind to that one sanctioned module (see
    # tests/daemon/test_rdr161_native_only_gate.py), so this module never
    # spells the launch flag itself, only calls the helper that does.
    bin_override = os.environ.get("NEXUS_SERVICE_BIN", "").strip()
    engine_override_path = (
        str(Path(bin_override).resolve(strict=False)) if bin_override else None
    )
    from nexus.daemon.storage_service_daemon import (  # noqa: PLC0415 — deferred, avoids an import cycle (storage_service_daemon imports FROM this module at load time)
        jar_launch_command_matches,
        jar_launch_stack_marker,
    )

    jar_override_marker = jar_launch_stack_marker()
    # Windows paths compare case-insensitively (RDR-224, nexus-f9bgu.33, review
    # m7): the process table spells a path however its launcher did, so every
    # comparison below is made on case-folded text. ``fold`` is the identity
    # elsewhere, so POSIX matching is byte-for-byte what it was.
    fold: Callable[[str], str] = str.lower if _is_windows(platform) else (lambda text: text)
    engine_path = fold(engine_path)
    if engine_override_path is not None:
        engine_override_path = fold(engine_override_path)
    if jar_override_marker is not None:
        jar_override_marker = fold(jar_override_marker)
    windows = _is_windows(platform)
    config_dir_eq = fold(f" --config-dir={target}")
    config_dir_sp = fold(f" --config-dir {target}")

    def _match(command: str) -> bool:
        command = fold(command)
        if command == engine_path or command.startswith(engine_path + " "):
            return True
        if engine_override_path is not None and (
            command == engine_override_path
            or command.startswith(engine_override_path + " ")
        ):
            return True
        # nexus-f3yqd.2.22: a JVM running the jar, never a command that only names it
        # as an option value (a driver's own jar flag; see jar_launch_command_matches).
        if jar_override_marker is not None and jar_launch_command_matches(command, jar_override_marker):
            return True
        # nexus-f3yqd.2.22: an nx entry point must stand at the head of the argv, with or without
        # the flag; ``sudo -n lab-hand-exec ... nx daemon service start --config-dir X``, ``ssh h
        # ...`` and ``bash -c "..."`` only carry the text, and a root-owned one meets EPERM.
        if not _is_bare_supervisor_head(command, windows=windows):
            return False
        if command.endswith(config_dir_eq) or (config_dir_eq + " ") in command:
            return True
        if command.endswith(config_dir_sp) or (config_dir_sp + " ") in command:
            return True
        # An explicit OTHER config-dir never matches by omission. A bare supervisor names no
        # directory (nexus-uy35j): offer it for any target and let storage_service_member_check
        # decide which one it serves.
        return "--config-dir" not in command

    return _match


#: File names of the nx entry point as a process table shows them. A set, read
#: for membership only: this is not an argv and nothing here executes nx.
_NX_ENTRY_POINT_NAMES: frozenset[str] = frozenset({"nx.exe", "nx"})

#: Interpreters a legacy flagless unit's nx entry point can run under.
_SUPERVISOR_HEAD_SHELLS: frozenset[str] = frozenset({"sh", "bash", "dash", "zsh"})


def _is_bare_supervisor_head(command: str, *, windows: bool = False) -> bool:
    """True when everything before ``daemon service start`` in *command* is
    an nx entry point and nothing else (nexus-mqfu0).

    The supervisor arms of :func:`storage_service_stack_matcher` have to
    anchor on the argv: the verb's text alone is carried by a shell running
    ``nx daemon service stop && nx daemon service start``, an ssh client,
    ``watch``, a pager, an editor and, with ``--config-dir <dir>`` in their
    tail too, by ``sudo -n lab-hand-exec ... nx daemon service start
    --config-dir <dir>``, ``lab-run -- ...`` and ``bash -c "..."``
    (nexus-f3yqd.2.22: a root-owned one meets EPERM on both signals). The
    accepted heads are ``<nx>``, ``<python or shell> <nx>`` and
    ``<python> -m nexus.cli``; ``<nx>`` is a path whose last component is
    ``nx`` or ``nx.exe``.

    This splits on whitespace, which the matcher's space-safety note
    forbids for a config_dir. Here it fails closed: an nx path that contains
    a space is not matched from the process table and is stopped through its
    lease alone. Windows is the exception (*windows*): a process table renders
    ``C:\\Users\\you there\\...\\python.exe`` unquoted, so a head with exactly one
    ``.exe`` in it, ending in ``<nx>.exe`` or ``<python>.exe -m nexus.cli``,
    is one program and is accepted (``ssh.exe host nx`` and ``lab-run.exe --
    nx.exe`` name a second program and are not).
    """
    head, verb, _tail = command.partition("daemon service start")
    if not verb or (head and not head[-1].isspace()):
        return False
    tokens = head.split()
    if (windows and _is_single_exe_head(head)) or _is_spaced_posix_head(head):
        return True
    if len(tokens) == 3:
        return _path_base(tokens[0]).startswith("python") and tokens[1:] == ["-m", "nexus.cli"]
    if not tokens or _path_base(tokens[-1]) not in _NX_ENTRY_POINT_NAMES:
        return False
    if len(tokens) == 1:
        return True
    interpreter = _path_base(tokens[0])
    return len(tokens) == 2 and (
        interpreter.startswith("python") or interpreter in _SUPERVISOR_HEAD_SHELLS
    )


def _path_base(token: str) -> str:
    """The last component of a POSIX or Windows path, lowercased."""
    return token.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _is_spaced_posix_head(head: str) -> bool:
    """POSIX: *head* is one or two ABSOLUTE programs, spaces inside a path allowed (``/Users/you there/.local/bin/nx``).

    The process table is one space-joined string, so such a path arrives as words and the token test cannot
    place it. A new path starts at ``" /"``: the head is cut there, after dropping a trailing ``-m nexus.cli``,
    and must be ``<nx>``, ``<python or shell> <nx>`` or ``<python> -m nexus.cli``. A wrapper puts a non-program
    first (``sudo -n /usr/bin/nx``, ``ssh h /usr/bin/nx``, ``lab-run -- /x/nx``) or a third program in the chain,
    and is refused.
    """
    text = head.strip()
    if not text.startswith("/"):
        return False
    module_form = text.endswith(" -m nexus.cli")
    parts = text.removesuffix(" -m nexus.cli").split(" /")
    if module_form:
        return len(parts) == 1 and _path_base(parts[0]).startswith("python")
    if len(parts) == 1:
        return _path_base(parts[0]) in _NX_ENTRY_POINT_NAMES
    interpreter = _path_base(parts[0])
    return (
        len(parts) == 2
        and (interpreter.startswith("python") or interpreter in _SUPERVISOR_HEAD_SHELLS)
        and _path_base(parts[1]) in _NX_ENTRY_POINT_NAMES
    )


def _is_single_exe_head(head: str) -> bool:
    """Windows: *head* is ONE absolute program, a spaced path included, that is nx or python running nexus.cli."""
    text = head.strip().lower()
    if text.count(".exe") != 1 or not re.match(r"[a-z]:[\\/]", text):
        return False
    if text.endswith(".exe"):
        return _path_base(text) in _NX_ENTRY_POINT_NAMES
    program, _, rest = text.partition(".exe")
    return rest.split() == ["-m", "nexus.cli"] and _path_base(program).startswith("python")


def process_environment_values(
    pid: int, names: tuple[str, ...], *, platform: str | None = None,
) -> dict[str, str] | None:
    """The values of *names* in *pid*'s environment as it was at exec, or
    ``None`` when the environment cannot be read (nexus-oacd3).

    Only the requested names are returned and nothing else is kept or
    logged, so a caller never holds another process's secrets. Linux reads
    ``/proc/<pid>/environ``; macOS reads the process's ``KERN_PROCARGS2``
    block through ``sysctl``, which hands back the one block and needs no
    ``ps`` option that dumps a whole environment. Both work only for a
    process of the same user, which is every stack member a stop may
    signal. Windows has no equivalent here, and a vanished or foreign
    process is unreadable: ``None``, never a guess. A name that is absent
    from a readable environment is simply missing from the returned dict.

    Fails closed on every shape that is not a clean read: a zero-byte
    ``environ`` (a kernel thread, a zombie, a process whose pages are not
    ours to read) is ``None``, not an empty environment, and so is a
    ``KERN_PROCARGS2`` block that does not parse (see
    :func:`parse_procargs2_environment`) or a libc without ``sysctl``.
    """
    if _is_windows(platform):
        return None
    try:
        if _procfs_available():
            blob = (PROCFS_ROOT / str(pid) / "environ").read_bytes()
            if not blob:
                return None
            entries: list[bytes] | None = blob.split(b"\x00")
        elif (platform if platform is not None else sys.platform) == "darwin":
            entries = _darwin_procargs_environment(pid)
        else:
            return None
    except (OSError, ValueError, AttributeError, struct.error):
        # AttributeError: a libc without ``sysctl`` (ctypes resolves the
        # symbol lazily); struct.error: a block that is not a block.
        return None
    if entries is None:
        return None
    wanted = {name.encode(): name for name in names}
    out: dict[str, str] = {}
    for entry in entries:
        key, sep, value = entry.partition(b"=")
        if sep and key in wanted:
            out[wanted[key]] = value.decode("utf-8", "replace")
    return out


def process_config_dir(
    pid: int,
    *,
    platform: str | None = None,
    environment_of: Callable[[int, tuple[str, ...]], dict[str, str] | None] | None = None,
) -> Path | None:
    """The config directory *pid* itself resolves to, or ``None`` when that
    cannot be established from its own environment (nexus-oacd3).

    The same rule ``nexus.config.nexus_config_dir`` applies inside the
    process: its ``NEXUS_CONFIG_DIR`` when set and non-empty, else
    ``$HOME/.config/nexus`` under its own ``HOME``. A flagless command line
    carries no directory, so this is the only honest way to say which
    directory such a process belongs to.

    ``None`` (fail closed) when the environment is unreadable, when it names
    neither ``NEXUS_CONFIG_DIR`` nor ``HOME`` (falling back to the STOPPER's
    home would answer for the wrong user), and when ``NEXUS_CONFIG_DIR`` or
    ``HOME`` is relative (it would resolve against the stopper's cwd, not the
    process's).
    """
    read = environment_of if environment_of is not None else (
        lambda target, names: process_environment_values(target, names, platform=platform)
    )
    env = read(pid, ("NEXUS_CONFIG_DIR", "HOME"))
    if env is None:
        return None
    override = env.get("NEXUS_CONFIG_DIR", "").strip()
    if override:
        if not Path(override).is_absolute():
            return None
        return Path(override).resolve(strict=False)
    home = env.get("HOME", "").strip()
    if not home or not Path(home).is_absolute():
        return None
    return Path(home).joinpath(".config", "nexus").resolve(strict=False)


def _is_flagless_start_command(command: str, *, windows: bool = False) -> bool:
    """True for a ``daemon service start`` command line with no ``--config-dir``
    token: the directory it serves is decided by its environment, not its text.
    *windows* folds the command's case, as the matcher does: the literals
    tested here are lowercase already, so folding the command is folding both
    sides."""
    if windows:
        command = command.lower()
    return "daemon service start" in command and "--config-dir" not in command


#: What :func:`storage_service_member_check` says about one candidate.
#: ``member``: signal it. ``other``: it serves another directory, leave it.
#: ``unreadable``: its directory could not be established, leave it AND say so.
MemberVerdict = Literal["member", "other", "unreadable"]


def storage_service_member_check(
    config_dir: Path,
    *,
    platform: str | None = None,
    environment_of: Callable[[int, tuple[str, ...]], dict[str, str] | None] | None = None,
) -> Callable[[int, str], MemberVerdict]:
    """``(pid, command) -> MemberVerdict`` second stage for
    :func:`storage_service_stack_matcher` (nexus-oacd3).

    The matcher decides from command-line text, and a flagless ``nx daemon
    service start`` has no directory in its text: it matched ANY default-dir
    stop, so a stop for one directory signalled a start that belongs to
    another (the release battery's local-service gate, exit 143). For that
    shape this asks the process which directory it resolves to and answers
    ``member`` only when that equals *config_dir*. An environment that cannot
    be read fails closed as ``unreadable``: the process is left alone, a real
    supervisor is still stopped through its lease, and the sweep reports the
    pid (``ProcessSweepResult.unreadable``) so the caller can say the stop was
    not verified. The same holds for a JVM running the ``NEXUS_SERVICE_JAR``
    jar (nexus-f3yqd.2.22): the jar path names no directory, so an engine
    another install launched from the same jar is ``other``; Windows, which
    has no environment reader, takes a jar match as a ``member``. Every other
    command (an explicit ``--config-dir`` supervisor, the well-known engine)
    is ``member`` unchanged.
    """
    target = Path(config_dir).resolve(strict=False)
    windows = _is_windows(platform)
    from nexus.daemon.storage_service_daemon import (  # noqa: PLC0415 — deferred, as in the matcher: storage_service_daemon imports FROM this module at load time
        jar_launch_command_matches,
        jar_launch_stack_marker,
    )

    jar_marker = jar_launch_stack_marker()
    if jar_marker is not None and windows:
        jar_marker = jar_marker.lower()

    def _is_jar_engine(command: str) -> bool:
        return jar_marker is not None and jar_launch_command_matches(
            command.lower() if windows else command, jar_marker,
        )

    def _check(pid: int, command: str) -> MemberVerdict:
        # nexus-f3yqd.2.22: a JVM running the opt-in jar names no directory either, and two installs can
        # share one jar path, so it is placed by its own environment too. Windows has no environment
        # reader (every read is None), so a jar match is a member there, as it was before the check.
        jar_engine = _is_jar_engine(command)
        if jar_engine and windows:
            return "member"
        if not jar_engine and not _is_flagless_start_command(command, windows=windows):
            return "member"
        owner = process_config_dir(pid, platform=platform, environment_of=environment_of)
        if owner is None:
            _log.warning("stack_member_owner_unreadable", pid=pid, command=command[:120])
            return "unreadable"
        if owner != target:
            _log.info("stack_member_other_dir", pid=pid, command=command[:120])
            return "other"
        return "member"

    return _check


def ancestor_pids(pid: int, *, limit: int = 64) -> frozenset[int]:
    """The pids of *pid*'s parent chain, up to *limit* hops (nexus-mqfu0).

    A process-table sweep excludes these so it never signals the chain it
    runs under: a shell or ssh session whose command line carries the
    stack's own ``daemon service start ... --config-dir <dir>`` text
    satisfies :func:`storage_service_stack_matcher`. Used by
    :func:`sweep_matching_processes` and ``upgrade_finish.service_stack_pids``.
    An unreadable parent ends the walk with what was found so far.
    """
    from nexus.session import _ppid_of  # noqa: PLC0415 — deferred: session is not otherwise in the registry's import graph

    chain: list[int] = []
    current = pid
    while len(chain) < limit:
        try:
            parent = _ppid_of(current)
        except Exception as exc:  # noqa: BLE001 — an unreadable parent ends the walk; the sweep still excludes what was found
            _log.debug("ancestor_pids_walk_failed", pid=current, error=str(exc))
            break
        if parent is None or parent in chain or parent == pid:
            break
        chain.append(parent)
        current = parent
    return frozenset(chain)


@dataclass(frozen=True)
class ProcessSweepResult:
    """Outcome of :func:`sweep_matching_processes`.

    ``available`` is False only when the process table itself could not be
    read (no ``ps`` and no ``/proc``) — a caller degrades gracefully on
    that leg rather than claiming a clean sweep it never performed.
    """

    available: bool
    error: str | None
    found: tuple[tuple[int, str], ...]
    stubborn: tuple[int, ...]
    #: Windows only: matched processes that could not be reached at all
    #: (another session; nexus-f9bgu.17). They were not signalled and not
    #: killed, and they are also among ``stubborn`` while still running.
    refused: tuple[GracefulStopSend, ...] = ()
    #: Candidates the ``member_check`` could not place in any directory (an
    #: unreadable or malformed environment, nexus-oacd3). They were NOT
    #: signalled and may still be running, so a caller must not report the
    #: sweep as verified while this is non-empty.
    unreadable: tuple[int, ...] = ()
    #: Members, identified as this directory's stack, that both signals failed
    #: on with EPERM because another user owns them (nexus-f3yqd.2.22). They
    #: are still running and were never stopped; in neither ``found`` nor
    #: ``stubborn``, so they are not mistaken for survivors of a SIGKILL.
    unsignalled: tuple[int, ...] = ()

    @property
    def pids(self) -> tuple[int, ...]:
        return tuple(p for p, _cmd in self.found)


def sweep_matching_processes(
    matcher: Callable[[str], bool],
    *,
    exclude_pid: int | None = None,
    grace_s: float = 10.0,
    member_check: Callable[[int, str], MemberVerdict],
) -> ProcessSweepResult:
    """Find OS processes whose command line satisfies *matcher*, terminate
    them (SIGTERM -> SIGKILL via :func:`terminate_pids`), and report what
    was found / left stubborn. The caller (*exclude_pid*, default this
    process) and its ancestors are never signalled.

    THE shared mechanism nexus-oyo2g's ``stop_storage_service`` fix needed:
    a lease MISS from ``ServiceRegistry.discover()`` is a discovery gap, not
    proof nothing is running (a TTL-expired lease on a stalled-but-alive
    supervisor looks identical to "stopped" from the registry's point of
    view). Consulting the process table as ground truth removes that
    ambiguity. Generalizes ``upgrade_finish._sweep_surviving_stack``
    (nexus-cfgo9) — that function still exists for its own before/after
    subprocess-composition use, but the core matcher + terminate mechanism
    now has exactly one implementation, here.

    Re-verifies each candidate's argv immediately before returning it as
    "found" (guards the snapshot-to-report window against pid reuse — the
    same discipline as ``upgrade_finish``'s recycle guard, folded into one
    pass since there is no separate before/after subprocess gap here).

    All matched pids are handed to :func:`terminate_pids` together (SIGTERM
    to every pid, then escalate) rather than supervisor-then-engine in
    sequence the way ``_sweep_surviving_stack`` orders it: that ordering
    existed to ride the supervisor's PDEATHSIG cascade onto its still-live
    engine child, a mechanism RDR-175 retired (the supervisor's in-process
    respawn-on-child-death is gone, so there is no cascade left to
    sequence around) — simultaneous SIGTERM is not a regression here.

    *member_check* is a required keyword (nexus-oacd3, nexus-uy35j): the
    matcher sees command-line text only, and a flagless ``daemon service
    start`` names no directory. Since :func:`storage_service_stack_matcher`
    offers a bare start for every target, a sweep without the second stage
    could signal another directory's supervisor, so ``None`` raises
    ``ValueError`` and the caller passes
    :func:`storage_service_member_check` (no production caller ever passed
    ``None``). A candidate the check calls ``unreadable`` is not signalled and
    is listed in ``ProcessSweepResult.unreadable`` while it is still running.
    """
    if member_check is None:
        raise ValueError(
            "sweep_matching_processes needs a member_check (pass "
            "storage_service_member_check(config_dir)): the matcher alone cannot "
            "tell which directory a bare 'daemon service start' serves"
        )
    me = exclude_pid if exclude_pid is not None else os.getpid()
    try:
        rows = all_process_rows()
    except Exception as exc:  # noqa: BLE001 — no process table: surfaced to the caller, never silently "nothing found"
        return ProcessSweepResult(available=False, error=str(exc), found=(), stubborn=())

    # nexus-mqfu0: a wrapper that carries the stack's own command line (a
    # shell running `stop ... && start --config-dir X`, an ssh session) can
    # satisfy the matcher. When it is this process's ancestor, signalling it
    # kills the stop itself and whatever was to run after it.
    ancestors = ancestor_pids(me)
    found: list[tuple[int, str]] = []
    unreadable: list[int] = []
    for pid, _age, command in rows:
        if pid == me or not matcher(command):
            continue
        if pid in ancestors:
            _log.info("sweep_matching_processes_ancestor_skipped", pid=pid, command=command[:120])
            continue
        # nexus-oacd3: a flagless command line names no directory, so a
        # caller-supplied check (storage_service_member_check) asks the
        # process which directory it serves before it is signalled.
        verdict = member_check(pid, command)
        if verdict != "member":
            # An unreadable candidate that has since exited is not a survivor.
            if verdict == "unreadable" and process_command(pid):
                unreadable.append(pid)
            continue
        current = process_command(pid)
        # An unreadable argv (permissions, zombie mid-reap) is not evidence
        # of a recycle; only a DIFFERENT readable argv is.
        if current and current.split() != command.split():
            _log.info(
                "sweep_matching_processes_pid_recycled",
                pid=pid, recorded=command[:120], current=current[:120],
            )
            continue
        found.append((pid, command))

    if not found:
        return ProcessSweepResult(
            available=True, error=None, found=(), stubborn=(), unreadable=tuple(unreadable),
        )

    refused: list[GracefulStopSend] = []
    unsignalled: list[int] = []
    stubborn = tuple(
        terminate_pids(
            [pid for pid, _cmd in found], grace_s=grace_s, refused_out=refused,
            unsignalled_out=unsignalled,
        )
    )
    if unsignalled:
        _log.warning("sweep_matching_processes_unsignalled_eperm", pids=unsignalled)
    return ProcessSweepResult(
        available=True, error=None,
        found=tuple((p, c) for p, c in found if p not in unsignalled), stubborn=stubborn,
        refused=tuple(refused), unreadable=tuple(unreadable), unsignalled=tuple(unsignalled),
    )
