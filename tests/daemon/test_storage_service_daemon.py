# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the storage service supervisor (RDR-152 P5.1 bead nexus-gmiaf.30).

Covers supervisor-specific behaviour: publish-after-ready, heartbeat-while-
healthy, auto-restart-on-jar-death (higher generation), mark_shutting_down-
before-kill ordering, LOUD failure when the service can't start, windowed
restart budget, PG-independent recovery, token-in-lease, and end-to-end
discovery (supervisor writes vs health._resolve_service_endpoint reads).

The RDR-149 conformance battery for tier "storage_service" lives in
test_rdr149_lifecycle_conformance.py (StorageServiceRecordHarness). Bespoke
conformance was removed from here when the shared battery was wired (CRITICAL-2
fix). Only supervisor-specific assertions belong here.

Integration tests (pytest.mark.integration) require a real Postgres cluster
and Java JAR; they are excluded from the default unit suite.
"""

from __future__ import annotations

import contextlib
import inspect
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from tests.daemon._children import (
    CHILD_PYTHON,
    IGNORE_STOP_SIGNALS,
    OWN_GROUP,
)
from nexus.daemon.binary_lifecycle import well_known_binary_path
from nexus.daemon.service_registry import (
    LeaseRecord,
    ServiceRegistry,
    ServiceSupervisor,
    StaleOwnerError,
    process_state,
    service_identity,
)
from nexus.daemon.storage_service_daemon import (
    HealthProbe,
    StopOutcome,
    StorageServiceStartError,
    StorageServiceSupervisor,
    _MAX_UNHEALTHY_HEARTBEATS,
    stop_storage_service,
    start_storage_service,
)
from tests._child_process import NEVER_ALIVE_PID
from tests._module_seam import module_time, patch_in, patch_time
from tests._settle import settle


# ---------------------------------------------------------------------------
# Helpers / Fixtures
# ---------------------------------------------------------------------------

#: An engine logback line from the logger that emits the schema-migration markers (RDR-167, nexus-dngtz.1.11).
_SCHEMA_MIGRATOR_LINE = "2026-11-17 02:10:03,114 INFO  [main] dev.nexus.service.db.SchemaMigrator [cid=- tenant=- session=-] - "


class _FakeClock:
    """Fixed, advanceable wall-clock surrogate."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class _FakeProc:
    """A fake subprocess.Popen-like object controllable in tests."""

    def __init__(self, pid: int = 42001, returncode: int | None = None) -> None:
        self.pid = pid
        self._returncode = returncode

    @property
    def returncode(self) -> int | None:
        return self._returncode

    def poll(self) -> int | None:
        return self._returncode

    def kill_proc(self) -> None:
        """Simulate the process dying."""
        self._returncode = -9


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    cd = tmp_path / "cfg"
    cd.mkdir(parents=True, exist_ok=True, mode=0o700)
    return cd


@pytest.fixture
def clock() -> _FakeClock:
    return _FakeClock()


@pytest.fixture
def creds_path(config_dir: Path) -> Path:
    """Write a minimal pg_credentials file so supervisor can read creds."""
    creds = config_dir / "pg_credentials"
    creds.write_text(
        "PG_PORT=15432\n"
        "PG_DATA=/tmp/testpgdata\n"
        "NX_DB_URL=jdbc:postgresql://127.0.0.1:15432/nexus\n"
        "NX_DB_USER=nexus_svc\n"
        "NX_DB_PASS=testsvcpass\n"
        "NX_DB_ADMIN_URL=jdbc:postgresql://127.0.0.1:15432/nexus\n"
        "NX_DB_ADMIN_USER=nexus_admin\n"
        "NX_DB_ADMIN_PASS=testadminpass\n", encoding="utf-8"
    )
    creds.chmod(0o600)
    return creds


def _make_supervisor(
    config_dir: Path,
    clock: _FakeClock,
    *,
    pg_port: int = 15432,
    service_port: int = 18080,
    binary_path: Path | None = None,
    supervised: bool = False,
    creds: dict[str, str] | None = None,
    engine_liveness_scan: Any = None,
    platform: str | None = None,
) -> StorageServiceSupervisor:
    """Build a supervisor with injected clock and no real pg/service spawn.

    ``platform`` names the platform whose spawn/stop arm the supervisor takes
    (default: the host's). A test about one platform's arm passes it, so the
    arm runs on any host.

    ``engine_liveness_scan`` (nexus-8vp0i review round 2): when omitted,
    defaults to a fake that always reports no live engine (``[]``) — NOT
    the real process-table scan — so any test that reaches
    ``_release_stale_changelog_lock`` without explicitly caring about the
    liveness gate does not depend on ambient process-table state. Pass an
    explicit fake to exercise the gate itself.
    """
    if binary_path is None:
        binary_path = Path("/fake/nexus-service")
    if creds is None:
        creds = {
            "NX_DB_URL": "jdbc:...",
            "NX_DB_USER": "svc",
            "NX_DB_PASS": "pass",
            "NX_DB_ADMIN_URL": "jdbc:...",
            "NX_DB_ADMIN_USER": "admin",
            "NX_DB_ADMIN_PASS": "adminpass",
            "PG_PORT": str(pg_port),
            "PG_DATA": "/tmp/pgdata",
            # gmiaf.32.5: persistent root token, read from pg_credentials.
            "NX_SERVICE_TOKEN": "root-token-from-creds-deadbeef",
        }
    if engine_liveness_scan is None:
        engine_liveness_scan = lambda _config_dir, _binary_path: []  # noqa: E731
    return StorageServiceSupervisor(
        config_dir=config_dir,
        binary_path=binary_path,
        pg_port=pg_port,
        service_port=service_port,
        creds=creds,
        lease_clock=clock,
        supervised=supervised,
        engine_liveness_scan=engine_liveness_scan,
        platform=platform,
    )


# ---------------------------------------------------------------------------
# Unit tests: StorageServiceSupervisor internals
# ---------------------------------------------------------------------------


class TestStorageServiceSupervisorUnit:
    """Unit tests for the supervisor, mocking out real pg/jar spawning."""

    @pytest.fixture(autouse=True)
    def _isolate_service_token_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """nexus-zr9rv: these tests assert the supervisor resolves
        ``NX_SERVICE_TOKEN`` from the ``creds`` dict, but
        ``_resolve_service_token`` takes the ENV var over creds. Several
        ``tests/db/`` tests set ``os.environ["NX_SERVICE_TOKEN"]`` directly;
        when one runs earlier in the same process the leaked env value wins
        over the test's creds and the assertion fails. Clear the env so the
        creds path is exercised deterministically regardless of ordering."""
        monkeypatch.delenv("NX_SERVICE_TOKEN", raising=False)

    def test_publish_only_after_ready(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """The lease must not be published until the service is healthy."""
        sup = _make_supervisor(config_dir, clock)
        scope = service_identity()
        registry = ServiceRegistry(dir=config_dir, tier="storage_service", clock=clock)

        # Before _publish() is called, nothing is discoverable.
        assert registry.discover(scope) is None

        # Manually inject a fake proc and call _publish()
        fake_proc = _FakeProc(pid=42100)
        sup._proc = fake_proc
        sup._service_port = 18082
        sup._publish(18082)

        assert registry.discover(scope) is not None

    def test_heartbeat_tick_while_healthy(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """heartbeat_once() returns (True, True) and re-stamps lease while jar is alive."""
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=42200)
        sup._proc = fake_proc
        sup._service_port = 18083
        sup._publish(18083)

        import nexus.daemon.storage_service_daemon as ssd_mod

        with (
            patch.object(sup, "_probe_service_health", return_value=_ssd_probe().OK),
            patch.object(sup, "_pg_reachable", return_value=True),
            patch.object(ssd_mod, "_pid_is_alive", return_value=True),
        ):
            result = sup.heartbeat_once()

        assert result == (True, True)
        # Lease must still be fresh
        registry = ServiceRegistry(dir=config_dir, tier="storage_service", clock=clock)
        assert registry.discover(service_identity()) is not None

    def test_heartbeat_returns_false_jar_when_proc_exits(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """heartbeat_once() returns (False, _) when the jar process has exited via poll()."""
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=42300)
        sup._proc = fake_proc
        sup._service_port = 18084
        sup._publish(18084)

        # Simulate process exit
        fake_proc.kill_proc()

        jar_running, _pg_ok = sup.heartbeat_once()
        assert jar_running is False

    def test_heartbeat_returns_false_jar_when_pid_dead(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """heartbeat_once() returns (False, _) when the jar pid is not alive."""
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=42301)
        sup._proc = fake_proc
        sup._service_port = 18084
        sup._publish(18084)

        import nexus.daemon.storage_service_daemon as ssd_mod

        with patch.object(ssd_mod, "_pid_is_alive", return_value=False):
            jar_running, _pg_ok = sup.heartbeat_once()

        assert jar_running is False

    def test_heartbeat_returns_true_false_when_pg_down(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """heartbeat_once() returns (True, False) when jar is alive but PG is down."""
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=42302)
        sup._proc = fake_proc
        sup._service_port = 18084
        sup._publish(18084)

        import nexus.daemon.storage_service_daemon as ssd_mod

        with (
            patch.object(sup, "_probe_service_health", return_value=_ssd_probe().OK),
            patch.object(sup, "_pg_reachable", return_value=False),
            patch.object(ssd_mod, "_pid_is_alive", return_value=True),
        ):
            jar_running, pg_ok = sup.heartbeat_once()

        assert jar_running is True
        assert pg_ok is False

    def test_mark_shutting_down_before_kill(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """stop() calls mark_shutting_down() BEFORE killing the process group.

        Ordering: mark_shutting_down -> relinquish -> stop_service.
        """
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=42400)
        sup._proc = fake_proc
        sup._service_port = 18085
        sup._publish(18085)

        call_order: list[str] = []

        original_msd = sup._registry.mark_shutting_down

        def track_msd(rec: Any, **kwargs: Any) -> None:
            call_order.append("mark_shutting_down")
            original_msd(rec, **kwargs)

        original_relinquish = sup._registry.relinquish

        def track_relinquish(rec: Any, **kwargs: Any) -> None:
            call_order.append("relinquish")
            original_relinquish(rec, **kwargs)

        def track_killpg() -> None:
            call_order.append("stop_service")

        sup._registry.mark_shutting_down = track_msd  # type: ignore[method-assign]
        sup._registry.relinquish = track_relinquish  # type: ignore[method-assign]
        sup._stop_service = track_killpg  # type: ignore[method-assign]

        sup.stop()

        assert call_order.index("mark_shutting_down") < call_order.index(
            "stop_service"
        ), "mark_shutting_down must come before stop_service (RDR-151 P1.3)"

    def test_loud_failure_when_service_unreachable(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """If the service health probe fails, StorageServiceStartError is raised."""
        sup = _make_supervisor(config_dir, clock, service_port=19999)

        fake_proc = _FakeProc(pid=NEVER_ALIVE_PID)  # the readiness failure SIGTERMs its group for real

        with (
            patch.object(sup, "_probe_service_health", return_value=_ssd_probe().UNKNOWN),
            patch.object(sup, "_probe_service_liveness", return_value=False),
        ):
            with pytest.raises(
                StorageServiceStartError, match="(?i)health|ready|timeout"
            ):
                sup._wait_for_service_ready(fake_proc, 19999, timeout=0.5)

    def test_stop_sets_shutdown_marker(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """After stop(), the registry record is relinquished (None on discover)."""
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=42600)
        sup._proc = fake_proc
        sup._service_port = 18086
        sup._publish(18086)

        scope = service_identity()
        registry = ServiceRegistry(dir=config_dir, tier="storage_service", clock=clock)

        # Before stop: discoverable
        assert registry.discover(scope) is not None

        # Patch _stop_service to not actually signal
        with patch.object(sup, "_stop_service"):
            sup.stop()

        # After stop: lease is relinquished (None)
        assert registry.discover(scope) is None

    def test_stop_returns_promptly_when_the_election_flock_is_held(
        self,
        config_dir: Path,
        clock: _FakeClock,
    ) -> None:
        """nexus-cd1k0 review round 3 finding 6: before this fix,
        mark_shutting_down()/relinquish() on the stop path took NO
        budget -- an unconditionally blocking LOCK_EX -- so a contested
        election flock could hang stop() (and therefore the supervisor
        process's own exit) indefinitely, making _SUPERVISOR_STOP_GRACE's
        docstring claim ("strictly exceeds the inner worst case") false.

        Hold the REAL election flock from a second fd in this same
        process -- flock() locks are per open-file-description, so a
        second open() of the same path takes a genuinely separate lock
        that contends with the first, even within one process (mirrors
        tests/daemon/test_service_registry_election_bound.py's
        ``held_flock`` fixture). stop() must still return, bounded by
        the two election budgets, not hang on the contested flock.
        """
        from nexus import _locking
        from nexus.daemon.storage_service_daemon import (
            _STOP_ELECTION_BUDGET,
            _SUPERVISOR_STOP_GRACE,
        )

        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=42610)
        sup._proc = fake_proc
        sup._service_port = 18088
        sup._publish(18088)

        scope = service_identity()
        registry = ServiceRegistry(dir=config_dir, tier="storage_service", clock=clock)
        assert registry.discover(scope) is not None, "sanity: lease published"

        election_path = sup._registry._election_path(scope)
        election_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(election_path), os.O_WRONLY | os.O_CREAT, 0o600)
        _locking.lock_fd(fd, blocking=True)
        try:
            with patch.object(sup, "_stop_service"):
                t0 = time.monotonic()
                sup.stop()  # must return, not hang on the held flock
                elapsed = time.monotonic() - t0
        finally:
            _locking.unlock_fd(fd)
            os.close(fd)

        assert elapsed < _SUPERVISOR_STOP_GRACE, (
            f"stop() took {elapsed:.2f}s with the election flock held, "
            f"past its own documented outer grace ({_SUPERVISOR_STOP_GRACE}s)"
        )
        # Bounded specifically by the two election budgets (mark_shutting_down
        # then relinquish), not merely "eventually" inside the outer grace.
        assert elapsed < 2 * _STOP_ELECTION_BUDGET + 1.0, (
            f"stop() took {elapsed:.2f}s, not bounded by 2x "
            f"_STOP_ELECTION_BUDGET ({_STOP_ELECTION_BUDGET}s each)"
        )
        # Neither election call could take the flock we hold, so neither ran
        # its critical section: the lease is untouched (still fresh, never
        # relinquished) until the foreign holder above releases it.
        assert registry.discover(scope) is not None, (
            "relinquish must not have run its critical section while the "
            "flock was held -- the lease should still be there"
        )

    def test_endpoint_carries_host_port_and_token(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """Published endpoint must carry host, port, and token for discover() consumers.

        HIGH-3 fix: NX_SERVICE_TOKEN is included in the lease endpoint so HTTP
        clients can re-read it after a restart.
        """
        sup = _make_supervisor(config_dir, clock, service_port=18087)
        fake_proc = _FakeProc(pid=42700)
        sup._proc = fake_proc
        sup._service_port = 18087
        sup._publish(18087)

        registry = ServiceRegistry(dir=config_dir, tier="storage_service", clock=clock)
        scope = service_identity()
        rec = registry.discover(scope)
        assert rec is not None
        assert rec.endpoint["host"] == "127.0.0.1"
        assert rec.endpoint["port"] == 18087
        # HIGH-3: token must be present in the endpoint so clients can
        # rediscover it after a restart.
        assert "token" in rec.endpoint
        assert rec.endpoint["token"] == sup._service_token
        # nexus-4e96a: artifact identity, feeding the explicit-mismatch check
        # in _start_locked / ensure_storage_supervisor. Opaque endpoint field
        # only (no LeaseRecord/format_version change).
        # The lease records the artifact as its resolved absolute path (_publish).
        assert rec.endpoint["artifact"] == str(Path(sup._binary_path).resolve(strict=False))
        assert rec.endpoint["launch_kind"] == sup._launch_kind

    def test_token_stable_across_restarts_from_creds(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """Token is the persisted NX_SERVICE_TOKEN, stable across restarts.

        gmiaf.32.5: stability now comes from persistence in pg_credentials, not
        from derivation. Two supervisor instances built from the same creds
        publish the same token (so HTTP clients don't get 401 after respawn).
        """
        creds = {
            "NX_DB_URL": "jdbc:...",
            "NX_DB_USER": "svc",
            "NX_DB_PASS": "stablepass",
            "NX_DB_ADMIN_URL": "jdbc:...",
            "NX_DB_ADMIN_USER": "admin",
            "NX_DB_ADMIN_PASS": "stableadmin",
            "PG_PORT": "15432",
            "PG_DATA": "/tmp/pgdata",
            "NX_SERVICE_TOKEN": "persisted-root-token-cafef00d",
        }
        sup1 = _make_supervisor(config_dir, clock, creds=creds)
        sup2 = _make_supervisor(config_dir, clock, creds=creds)
        assert (
            sup1._service_token
            == sup2._service_token
            == "persisted-root-token-cafef00d"
        )

    def test_token_decoupled_from_db_credentials(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """Anti-coupling (gmiaf.32.5): rotating DB passwords does NOT change the
        bearer token. The token is the persisted NX_SERVICE_TOKEN, independent
        of NX_DB_PASS / NX_DB_ADMIN_PASS (retires _derive_stable_token)."""
        base = {
            "NX_DB_URL": "jdbc:...",
            "NX_DB_USER": "svc",
            "NX_DB_ADMIN_URL": "jdbc:...",
            "NX_DB_ADMIN_USER": "admin",
            "PG_PORT": "15432",
            "PG_DATA": "/tmp/pgdata",
            "NX_SERVICE_TOKEN": "fixed-root-token-1234",
        }
        sup1 = _make_supervisor(
            config_dir,
            clock,
            creds={**base, "NX_DB_PASS": "passA", "NX_DB_ADMIN_PASS": "adminA"},
        )
        sup2 = _make_supervisor(
            config_dir,
            clock,
            creds={**base, "NX_DB_PASS": "passB", "NX_DB_ADMIN_PASS": "adminB"},
        )
        assert sup1._service_token == sup2._service_token == "fixed-root-token-1234"

    def test_missing_token_fails_loud(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """No NX_SERVICE_TOKEN in env or creds => StorageServiceStartError
        (no silent fallback for the auth-correctness input, gmiaf.32.5)."""
        creds = {
            "NX_DB_URL": "jdbc:...",
            "NX_DB_USER": "svc",
            "NX_DB_PASS": "p",
            "NX_DB_ADMIN_URL": "jdbc:...",
            "NX_DB_ADMIN_USER": "admin",
            "NX_DB_ADMIN_PASS": "a",
            "PG_PORT": "15432",
            "PG_DATA": "/tmp/pgdata",
        }
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NX_SERVICE_TOKEN", None)
            with pytest.raises(StorageServiceStartError):
                _make_supervisor(config_dir, clock, creds=creds)

    def test_token_in_lease_after_publish(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """After _publish(), the token in the lease matches sup._service_token."""
        sup = _make_supervisor(config_dir, clock, service_port=18088)
        fake_proc = _FakeProc(pid=42701)
        sup._proc = fake_proc
        sup._publish(18088)

        registry = ServiceRegistry(dir=config_dir, tier="storage_service", clock=clock)
        rec = registry.discover(service_identity())
        assert rec is not None
        assert rec.endpoint.get("token") == sup._service_token


# ---------------------------------------------------------------------------
# PG-independent recovery (SIGNIFICANT-1 fix)
# ---------------------------------------------------------------------------


def _ssd_probe():
    """nexus-7f7gb: the health seam is the tri-state ``_probe_service_health``,
    for the heartbeat and the startup readiness gate alike, with
    ``_probe_service_liveness`` behind it on the heartbeat. Tests stub those
    two; a bare-bool ``_service_healthy`` no longer exists (nexus-ht051), and
    an unstubbed probe reaches the real network on the test's port."""
    from nexus.daemon.storage_service_daemon import HealthProbe

    return HealthProbe


class TestPGIndependentRecovery:
    """When PG dies while the jar is still alive, the run loop must restart
    PG directly without triggering a jar respawn (SIGNIFICANT-1 fix)."""

    def test_heartbeat_does_not_respawn_when_pg_down(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """heartbeat_once() returns (True, False) when PG is down but jar is alive.

        The caller (run loop) handles PG recovery, not heartbeat_once() itself.
        """
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=43100)
        sup._proc = fake_proc
        sup._service_port = 19001
        sup._publish(19001)

        import nexus.daemon.storage_service_daemon as ssd_mod

        with (
            patch.object(sup, "_probe_service_health", return_value=_ssd_probe().OK),
            patch.object(sup, "_pg_reachable", return_value=False),
            patch.object(ssd_mod, "_pid_is_alive", return_value=True),
        ):
            jar_running, pg_ok = sup.heartbeat_once()

        # Jar should still be considered running
        assert jar_running is True
        # PG is reported down
        assert pg_ok is False
        # PG-down with a HEALTHY jar must not advance the stuck-process counter
        # (RDR-175: that counter is the only path to a falsey-running exit).
        assert sup._consecutive_unhealthy_heartbeats == 0, (
            "PG-down with a healthy jar must NOT advance the stuck-process "
            "exit counter; (True, False) is in-place PG recovery, not an exit"
        )

    def test_ensure_pg_running_called_when_pg_down_but_jar_alive(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """The run loop calls _ensure_pg_running() when (True, False) is returned.

        This test validates the run_storage_supervisor PG recovery path by
        directly verifying that heartbeat_once + _ensure_pg_running achieve
        independent PG recovery.
        """
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=43101)
        sup._proc = fake_proc
        sup._service_port = 19002
        sup._publish(19002)

        ensure_pg_called = []

        def _fake_ensure_pg() -> None:
            ensure_pg_called.append(True)

        sup._ensure_pg_running = _fake_ensure_pg  # type: ignore[method-assign]

        import nexus.daemon.storage_service_daemon as ssd_mod

        with (
            patch.object(sup, "_probe_service_health", return_value=_ssd_probe().OK),
            patch.object(sup, "_pg_reachable", return_value=False),
            patch.object(ssd_mod, "_pid_is_alive", return_value=True),
        ):
            jar_running, pg_ok = sup.heartbeat_once()

        assert jar_running is True and pg_ok is False
        # Simulate the run loop handling PG recovery
        if not pg_ok:
            sup._ensure_pg_running()

        assert ensure_pg_called, "_ensure_pg_running must be called on PG-down"


# ---------------------------------------------------------------------------
# End-to-end discovery test (CRITICAL-1 fix)
# ---------------------------------------------------------------------------


class TestEndToEndDiscovery:
    """Publish via StorageServiceSupervisor's ServiceRegistry(tier='storage_service')
    and discover via health._resolve_service_endpoint.

    CRITICAL-1 fix: the supervisor writes tier="storage_service" + scope=str(uid);
    _resolve_service_endpoint must read the same tier + scope, not tier="t2".
    This test would have failed with the old code (tier="t2" + scope_key="storage_service").

    NOTE: Uses real time.time() (not fake clock) for the publish, so the lease
    is fresh from the resolver's real-clock perspective.
    """

    def test_supervisor_publish_then_health_resolve(self, config_dir: Path) -> None:
        """Publish via supervisor path (real clock) → discover via health module → same (host, port).

        Uses a real clock (time.time) so the published lease is fresh when
        health._resolve_service_endpoint reads it (which also uses time.time).
        The fake clock would publish at t=1000.0 and the resolver would see
        the TTL as expired vs real time (~1.7e9).
        """
        import time
        import nexus.health as health_mod

        # Use real-time clock for the publish so the lease is fresh
        sup = _make_supervisor(
            config_dir,
            _FakeClock(),
            service_port=19100,
        )
        # Override the registry's clock to real time
        sup._lease_clock = time.time
        fake_proc = _FakeProc(pid=44001)
        sup._proc = fake_proc
        # Publish using a real-clock registry
        sup._registry = ServiceRegistry(
            dir=config_dir,
            tier="storage_service",
            clock=time.time,
        )
        from nexus.daemon.storage_service_daemon import _daemon_version, _SERVICE_HOST

        endpoint = {
            "host": _SERVICE_HOST,
            "port": 19100,
            "pid": fake_proc.pid,
            "token": sup._service_token,
        }
        sup._service_port = 19100
        from nexus.daemon.service_registry import ServiceSupervisor

        sup._supervisor = ServiceSupervisor(
            sup._registry,
            service_identity(),
            version=_daemon_version(),
            endpoint_provider=lambda: endpoint,
        )
        sup._supervisor.publish_once()

        # health._resolve_service_endpoint reads from tier="storage_service"
        # with scope=service_identity(). Isolate it to our tmp config_dir.
        result = health_mod._resolve_service_endpoint(config_dir)

        assert result is not None, (
            "_resolve_service_endpoint returned None — the tier/scope mismatch "
            "is not fixed (expected tier='storage_service', scope=str(uid))"
        )
        host, port = result
        assert host == "127.0.0.1"
        assert port == 19100

    def test_old_tier_t2_does_not_match(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """Verify the fix: reading tier='t2' would NOT find the storage_service record.

        This is a regression guard: if someone reverts health.py to use tier='t2',
        this test proves the supervisor's lease is NOT discoverable under t2.
        """
        sup = _make_supervisor(config_dir, clock, service_port=19101)
        fake_proc = _FakeProc(pid=44002)
        sup._proc = fake_proc
        sup._publish(19101)

        # Directly read using the OLD broken path (tier="t2", scope="storage_service")
        broken_registry = ServiceRegistry(dir=config_dir, tier="t2", clock=clock)
        broken_record = broken_registry.discover("storage_service")

        assert broken_record is None, (
            "The storage_service lease must NOT be discoverable via tier='t2' + "
            "scope='storage_service'. This verifies the CRITICAL-1 fix."
        )

    def test_health_resolve_returns_none_when_no_lease(self, config_dir: Path) -> None:
        """_resolve_service_endpoint returns None when no supervisor has published."""
        import nexus.health as health_mod

        result = health_mod._resolve_service_endpoint(config_dir)
        assert result is None

    def test_token_readable_from_resolved_endpoint(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """After publish, the token is readable from the lease endpoint so HTTP
        clients can re-read it after a supervisor restart (HIGH-3 fix)."""
        sup = _make_supervisor(config_dir, clock, service_port=19102)
        fake_proc = _FakeProc(pid=44003)
        sup._proc = fake_proc
        sup._publish(19102)

        # Read back the raw lease record
        registry = ServiceRegistry(dir=config_dir, tier="storage_service", clock=clock)
        scope = service_identity()
        rec = registry.discover(scope)
        assert rec is not None

        # Token must be present in the endpoint payload
        token = rec.endpoint.get("token")
        assert token is not None and len(token) > 0, (
            "Token must be present in lease endpoint so clients can rediscover "
            "it after a restart (HIGH-3 fix)"
        )
        assert token == sup._service_token


# ---------------------------------------------------------------------------
# Module-level start / stop helper tests
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Stuck-JVM detection tests (SIG2 detection RETAINED; RDR-175 action = exit)
# ---------------------------------------------------------------------------


class TestStuckJvmDetection:
    """Jar alive but /health returning non-200 must signal a falsey `running`
    after _MAX_UNHEALTHY_HEARTBEATS consecutive failures so the supervise loop
    EXITS non-zero (RDR-175) — the OS watchdog then restarts the whole process.

    A stuck-but-alive JVM (connection-pool exhaustion, GC pause, internal
    deadlock) is the most common Java partial-failure mode, and the OS watchdog
    cannot see it (the process never dies) without this detection signal.
    RDR-175 retired the in-process respawn mechanism; the DETECTION is retained
    but its action is now exit-for-OS-restart, not _respawn. Treating it as
    'jar alive, lease not re-stamped, no recovery' was the silent-degrade gap.
    """

    def test_single_unhealthy_beat_does_not_signal_exit(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """A single unhealthy heartbeat is below threshold — no exit signal."""
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=45001)
        sup._proc = fake_proc
        sup._service_port = 20001
        sup._publish(20001)

        import nexus.daemon.storage_service_daemon as ssd_mod

        with (
            patch.object(sup, "_probe_service_health", return_value=_ssd_probe().UNKNOWN),
            patch.object(sup, "_probe_service_liveness", return_value=False),
            patch.object(sup, "_pg_reachable", return_value=True),
            patch.object(ssd_mod, "_pid_is_alive", return_value=True),
        ):
            jar_running, pg_ok = sup.heartbeat_once()

        # Below threshold: jar still considered running (no respawn yet)
        assert jar_running is True
        assert sup._consecutive_unhealthy_heartbeats == 1

    def test_threshold_minus_one_beats_no_exit(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """_MAX_UNHEALTHY_HEARTBEATS - 1 consecutive failures do not signal exit."""
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=45002)
        sup._proc = fake_proc
        sup._service_port = 20002
        sup._publish(20002)

        import nexus.daemon.storage_service_daemon as ssd_mod

        with (
            patch.object(sup, "_probe_service_health", return_value=_ssd_probe().UNKNOWN),
            patch.object(sup, "_probe_service_liveness", return_value=False),
            patch.object(sup, "_pg_reachable", return_value=True),
            patch.object(ssd_mod, "_pid_is_alive", return_value=True),
        ):
            for i in range(_MAX_UNHEALTHY_HEARTBEATS - 1):
                jar_running, _pg_ok = sup.heartbeat_once()
                assert jar_running is True, f"should not signal exit on beat {i + 1}"

        assert sup._consecutive_unhealthy_heartbeats == _MAX_UNHEALTHY_HEARTBEATS - 1

    def test_at_threshold_returns_false_to_force_exit(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """After _MAX_UNHEALTHY_HEARTBEATS consecutive failures, return (False, pg_ok)
        so the run loop exits non-zero — treating stuck JVM like a jar death.
        """
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=45003)
        sup._proc = fake_proc
        sup._service_port = 20003
        sup._publish(20003)

        import nexus.daemon.storage_service_daemon as ssd_mod

        with (
            patch.object(sup, "_probe_service_health", return_value=_ssd_probe().UNKNOWN),
            patch.object(sup, "_probe_service_liveness", return_value=False),
            patch.object(sup, "_pg_reachable", return_value=True),
            patch.object(ssd_mod, "_pid_is_alive", return_value=True),
        ):
            # First N-1 beats: no respawn signal
            for _ in range(_MAX_UNHEALTHY_HEARTBEATS - 1):
                jar_running, _ = sup.heartbeat_once()
                assert jar_running is True
            # Nth beat: threshold crossed → exit signal
            jar_running, pg_ok = sup.heartbeat_once()

        assert jar_running is False, (
            f"After {_MAX_UNHEALTHY_HEARTBEATS} consecutive unhealthy beats, "
            "heartbeat_once() must return (False, _) to signal a supervisor exit"
        )
        assert pg_ok is True  # PG was healthy
        # Counter reset after signalling
        assert sup._consecutive_unhealthy_heartbeats == 0

    def test_single_healthy_beat_resets_counter(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """One healthy heartbeat resets the unhealthy counter to 0 so transient
        GC pauses do not accumulate toward the exit threshold.
        """
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=45004)
        sup._proc = fake_proc
        sup._service_port = 20004
        sup._publish(20004)

        import nexus.daemon.storage_service_daemon as ssd_mod

        # Accumulate some unhealthy beats (below threshold)
        with (
            patch.object(
                sup, "_probe_service_health", return_value=_ssd_probe().UNKNOWN
            ),
            # Unpatched, /livez went to the real port 20004, and anything
            # answering there on a shared runner reset the counter.
            patch.object(sup, "_probe_service_liveness", return_value=False),
            patch.object(sup, "_pg_reachable", return_value=True),
            patch.object(ssd_mod, "_pid_is_alive", return_value=True),
        ):
            for _ in range(_MAX_UNHEALTHY_HEARTBEATS - 1):
                sup.heartbeat_once()

        assert sup._consecutive_unhealthy_heartbeats == _MAX_UNHEALTHY_HEARTBEATS - 1

        # One healthy beat — counter resets
        with (
            patch.object(sup, "_probe_service_health", return_value=_ssd_probe().OK),
            patch.object(sup, "_pg_reachable", return_value=True),
            patch.object(ssd_mod, "_pid_is_alive", return_value=True),
        ):
            jar_running, pg_ok = sup.heartbeat_once()

        assert jar_running is True and pg_ok is True
        assert sup._consecutive_unhealthy_heartbeats == 0, (
            "One healthy beat must reset _consecutive_unhealthy_heartbeats to 0"
        )

    def test_saturated_pool_silent_health_but_live_livez_never_restarts(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """nexus-hubc0: /health silent + /livez answering = SATURATED, not wedged.

        ``GET /health`` takes a HikariCP connection, so under an indexing burst
        it can block past its own timeout and go silent — indistinguishable,
        before this change, from a wedged JVM. ``/livez`` touches no pool, so
        an answer there is positive proof the process is alive and its HTTP
        loop is responsive. The restart counter must therefore NEVER advance
        on this combination, no matter how long it persists: restarting a busy
        service severs in-flight clients, which retry, which adds load — the
        self-amplifying loop nexus-7f7gb was filed for.

        The lease is still NOT re-stamped (the service cannot serve reads right
        now), so discoverers age it out via TTL. Degraded, not dead.
        """
        sup = _make_supervisor(config_dir, clock)
        sup._proc = _FakeProc(pid=45010)
        sup._service_port = 20010
        sup._publish(20010)

        import nexus.daemon.storage_service_daemon as ssd_mod

        with (
            patch.object(
                sup, "_probe_service_health", return_value=_ssd_probe().UNKNOWN
            ),
            patch.object(sup, "_probe_service_liveness", return_value=True),
            patch.object(sup, "_pg_reachable", return_value=True),
            patch.object(ssd_mod, "_pid_is_alive", return_value=True),
        ):
            for beat in range(_MAX_UNHEALTHY_HEARTBEATS * 3):
                jar_running, _pg_ok = sup.heartbeat_once()
                assert jar_running is True, (
                    f"beat {beat + 1}: a saturated pool must never signal exit"
                )

        assert sup._consecutive_unhealthy_heartbeats == 0, (
            "a live /livez means the process is NOT wedged — the restart "
            "counter must stay at zero however long saturation lasts"
        )

    def test_wedged_process_both_probes_silent_still_exits(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """...and the detection this replaces still fires: silence on BOTH
        endpoints is a genuine wedge, and still exits for an OS restart within
        the same bounded number of beats."""
        sup = _make_supervisor(config_dir, clock)
        sup._proc = _FakeProc(pid=45011)
        sup._service_port = 20011
        sup._publish(20011)

        import nexus.daemon.storage_service_daemon as ssd_mod

        with (
            patch.object(
                sup, "_probe_service_health", return_value=_ssd_probe().UNKNOWN
            ),
            patch.object(sup, "_probe_service_liveness", return_value=False),
            patch.object(sup, "_pg_reachable", return_value=True),
            patch.object(ssd_mod, "_pid_is_alive", return_value=True),
        ):
            results = [
                sup.heartbeat_once()[0] for _ in range(_MAX_UNHEALTHY_HEARTBEATS)
            ]

        assert results[:-1] == [True] * (_MAX_UNHEALTHY_HEARTBEATS - 1), (
            "below threshold a wedge must not exit yet"
        )
        assert results[-1] is False, (
            "at threshold a wedged process must still signal supervisor exit"
        )

    def test_compound_failure_below_threshold_returns_jar_alive(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """When the jar is unhealthy AND PG is also down, below the stuck-JVM
        threshold heartbeat_once() reports the jar as still-alive (True) and PG
        down (False), so the run loop takes the PG-recovery branch rather than
        exiting the supervisor prematurely (round-3 LOW-1).
        """
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=45007)
        sup._proc = fake_proc
        sup._service_port = 20007
        sup._publish(20007)

        import nexus.daemon.storage_service_daemon as ssd_mod

        with (
            patch.object(sup, "_probe_service_health", return_value=_ssd_probe().UNKNOWN),
            patch.object(sup, "_probe_service_liveness", return_value=False),
            patch.object(sup, "_pg_reachable", return_value=False),
            patch.object(ssd_mod, "_pid_is_alive", return_value=True),
        ):
            jar_running, pg_ok = sup.heartbeat_once()

        assert jar_running is True, (
            "Below the unhealthy threshold the jar is still considered alive"
        )
        assert pg_ok is False, "PG is down and must be reported as such"
        assert sup._consecutive_unhealthy_heartbeats == 1


# ---------------------------------------------------------------------------
# SIG1: _cycle_storage_service_to_current unit test
# ---------------------------------------------------------------------------


class TestCycleStorageServiceToCurrent:
    """_cycle_storage_service_to_current() must: discover the live lease using
    tier='storage_service' + uid scope, then invoke 'nx daemon service stop'
    BEFORE 'nx daemon service start'. Non-vacuous: wrong subcommand or order
    causes the assertions to fail.

    Uses the injectable seams (_discover_fn, _run_fn, _nx_bin_fn) added to
    the function for unit-testability — avoids deep try-block local import patching.
    """

    def test_noop_when_no_service_running(self) -> None:
        """If no storage_service lease is live, _cycle_storage_service_to_current
        must not call subprocess.run at all (no auto-spawn during upgrade).
        """
        from nexus.commands.upgrade import _cycle_storage_service_to_current

        subprocess_calls: list = []

        _cycle_storage_service_to_current(
            _discover_fn=lambda: None,  # no live lease
            _run_fn=lambda cmd, **kw: (subprocess_calls.append(cmd), subprocess.CompletedProcess(cmd, 0))[1],
            _nx_bin_fn=lambda: ["nx"],
        )

        assert subprocess_calls == [], (
            "No subprocess calls expected when no service is running"
        )

    def test_stop_before_start_when_service_running(self) -> None:
        """When a live storage_service lease exists, the cycle must call
        'nx daemon service stop' FIRST, then 'nx daemon service start' SECOND.
        Verifies correct subcommand and ordering — wrong verb or wrong order
        causes this assertion to fail.
        """
        from unittest.mock import MagicMock
        from nexus.commands.upgrade import _cycle_storage_service_to_current
        from nexus.daemon.service_registry import LeaseRecord

        fake_record = MagicMock(spec=LeaseRecord)
        subprocess_calls: list[list[str]] = []

        _cycle_storage_service_to_current(
            _discover_fn=lambda: fake_record,  # live lease
            _run_fn=lambda cmd, **kw: (subprocess_calls.append(list(cmd)), subprocess.CompletedProcess(cmd, 0))[1],
            _nx_bin_fn=lambda: ["nx"],
        )

        assert len(subprocess_calls) == 2, (
            f"Expected exactly 2 subprocess calls (stop + start), got: {subprocess_calls}"
        )
        # First call: stop
        assert "stop" in subprocess_calls[0], (
            f"First command must be 'stop', got: {subprocess_calls[0]}"
        )
        # Second call: start
        assert "start" in subprocess_calls[1], (
            f"Second command must be 'start', got: {subprocess_calls[1]}"
        )
        # Both must target 'service' subcommand, not 't2' or 't3'
        assert "service" in subprocess_calls[0], (
            f"Stop command must target 'service', got: {subprocess_calls[0]}"
        )
        assert "service" in subprocess_calls[1], (
            f"Start command must target 'service', got: {subprocess_calls[1]}"
        )

    def test_same_version_lease_skips_cycle(self) -> None:
        """nexus-f0pmd (RDR-183 candidate 0, GH #1405): a live supervisor whose
        lease version MATCHES the installed package version must NOT be
        cycled — the SessionStart hook's `nx upgrade --auto` was stop+starting
        a current supervisor on every session event (20 stop_requested
        exits/day, 5-10s lease gap each)."""
        from unittest.mock import MagicMock

        from nexus.commands.upgrade import _cycle_storage_service_to_current
        from nexus.daemon.service_registry import LeaseRecord

        fake_record = MagicMock(spec=LeaseRecord)
        fake_record.version = "9.9.9"
        subprocess_calls: list[list[str]] = []

        _cycle_storage_service_to_current(
            _discover_fn=lambda: fake_record,
            _run_fn=lambda cmd, **kw: (subprocess_calls.append(list(cmd)), subprocess.CompletedProcess(cmd, 0))[1],
            _nx_bin_fn=lambda: ["nx"],
            _installed_version_fn=lambda: "9.9.9",
        )

        assert subprocess_calls == [], (
            "a supervisor already on the installed version must not be cycled"
        )

    def test_version_skew_still_cycles(self) -> None:
        from unittest.mock import MagicMock

        from nexus.commands.upgrade import _cycle_storage_service_to_current
        from nexus.daemon.service_registry import LeaseRecord

        fake_record = MagicMock(spec=LeaseRecord)
        fake_record.version = "9.9.8"
        subprocess_calls: list[list[str]] = []

        _cycle_storage_service_to_current(
            _discover_fn=lambda: fake_record,
            _run_fn=lambda cmd, **kw: (subprocess_calls.append(list(cmd)), subprocess.CompletedProcess(cmd, 0))[1],
            _nx_bin_fn=lambda: ["nx"],
            _installed_version_fn=lambda: "9.9.9",
        )

        assert len(subprocess_calls) == 2, "stale supervisor must still be cycled"

    def test_empty_or_missing_lease_version_still_cycles(self) -> None:
        # Fail TOWARD cycling: a legacy lease without a version (or an empty
        # one) cannot prove currency — upgrade correctness wins.
        from nexus.commands.upgrade import _cycle_storage_service_to_current

        class _VersionlessLease:
            version = ""

        for lease in (_VersionlessLease(), object()):
            calls: list[list[str]] = []
            _cycle_storage_service_to_current(
                _discover_fn=lambda lease=lease: lease,
                _run_fn=lambda cmd, **kw: (calls.append(list(cmd)), subprocess.CompletedProcess(cmd, 0))[1],
                _nx_bin_fn=lambda: ["nx"],
                _installed_version_fn=lambda: "9.9.9",
            )
            assert len(calls) == 2, (
                f"unprovable lease version must still cycle, got {calls}"
            )

    def test_default_installed_version_fn_real_path(self, monkeypatch) -> None:
        # Review Medium-3: the four injected-fn tests all bypass the production
        # default. Exercise it: monkeypatch importlib.metadata.version so the
        # default seam resolves a matching version → skip.
        from unittest.mock import MagicMock

        import importlib.metadata as md

        from nexus.commands.upgrade import _cycle_storage_service_to_current
        from nexus.daemon.service_registry import LeaseRecord

        monkeypatch.setattr(md, "version", lambda name: "7.7.7")
        fake_record = MagicMock(spec=LeaseRecord)
        fake_record.version = "7.7.7"
        calls: list[list[str]] = []

        _cycle_storage_service_to_current(
            _discover_fn=lambda: fake_record,
            _run_fn=lambda cmd, **kw: (calls.append(list(cmd)), subprocess.CompletedProcess(cmd, 0))[1],
            _nx_bin_fn=lambda: ["nx"],
        )
        assert calls == [], "default _installed_version_fn must drive the skip"

    def test_default_installed_version_fn_probe_error_cycles(self, monkeypatch) -> None:
        # Review Medium-2 regression: ANY probe exception (not just
        # PackageNotFoundError) must yield "" → fail toward cycling, never
        # escape to the outer handler (which would fail toward doing nothing).
        from unittest.mock import MagicMock

        import importlib.metadata as md

        from nexus.commands.upgrade import _cycle_storage_service_to_current
        from nexus.daemon.service_registry import LeaseRecord

        def _boom(name):
            raise OSError("corrupted dist-info")

        monkeypatch.setattr(md, "version", _boom)
        fake_record = MagicMock(spec=LeaseRecord)
        fake_record.version = "7.7.7"
        calls: list[list[str]] = []

        _cycle_storage_service_to_current(
            _discover_fn=lambda: fake_record,
            _run_fn=lambda cmd, **kw: (calls.append(list(cmd)), subprocess.CompletedProcess(cmd, 0))[1],
            _nx_bin_fn=lambda: ["nx"],
        )
        assert len(calls) == 2, (
            "probe failure must fail toward cycling, not silently do nothing"
        )

    def test_installed_version_unknown_still_cycles(self) -> None:
        # If the installed version cannot be determined, do not skip.
        from unittest.mock import MagicMock

        from nexus.commands.upgrade import _cycle_storage_service_to_current
        from nexus.daemon.service_registry import LeaseRecord

        fake_record = MagicMock(spec=LeaseRecord)
        fake_record.version = "9.9.9"
        calls: list[list[str]] = []

        _cycle_storage_service_to_current(
            _discover_fn=lambda: fake_record,
            _run_fn=lambda cmd, **kw: (calls.append(list(cmd)), subprocess.CompletedProcess(cmd, 0))[1],
            _nx_bin_fn=lambda: ["nx"],
            _installed_version_fn=lambda: "",
        )
        assert len(calls) == 2

    def test_correct_tier_used_for_discover(self, config_dir: Path) -> None:
        """The production (non-injected) path must use tier='storage_service' for
        the discovery call. Verifies the CRITICAL-1 fix is not regressed in the
        upgrade path. Publishes a real lease under tier='storage_service' then
        calls the function with real discovery; if the tier is wrong, discover()
        returns None and no subprocess calls are made.
        """
        from nexus.commands.upgrade import _cycle_storage_service_to_current
        from nexus.daemon.service_registry import ServiceRegistry, ServiceSupervisor

        # Publish a real lease under tier='storage_service' in our tmp dir
        import time

        registry = ServiceRegistry(
            dir=config_dir, tier="storage_service", clock=time.time
        )
        sup = ServiceSupervisor(
            registry,
            service_identity(),
            version="1.0.0",
            endpoint_provider=lambda: {"host": "127.0.0.1", "port": 19900},
        )
        sup.publish_once()

        subprocess_calls: list[list[str]] = []

        # Use the injectable discover seam to point at our tmp config_dir
        # (avoids patching nexus.config which is a local import inside the try block)
        def _real_discover():
            r = ServiceRegistry(dir=config_dir, tier="storage_service", clock=time.time)
            return r.discover(service_identity())

        _cycle_storage_service_to_current(
            _discover_fn=_real_discover,
            _run_fn=lambda cmd, **kw: (subprocess_calls.append(list(cmd)), subprocess.CompletedProcess(cmd, 0))[1],
            _nx_bin_fn=lambda: ["nx"],
        )

        # The real discover path found our lease → stop + start were called
        assert len(subprocess_calls) == 2, (
            "Expected stop + start calls; if 0, tier='storage_service' is broken "
            f"in the upgrade discover path. Calls: {subprocess_calls}"
        )


def _write_stale_or_fresh_lease(
    config_dir: Path,
    *,
    supervisor_pid: int | None,
    engine_pid: int | None,
    age_s: float,
    ttl: float = 15.0,
) -> None:
    """Write a ``storage_service_addr.<uid>`` lease record directly, with
    ``heartbeat_epoch`` stamped *age_s* seconds in the past — no fake clock
    or sleep needed to simulate a TTL-expired-but-alive-supervisor lease
    (nexus-oyo2g repro a/b/c: ``age_s > ttl`` is the lz3f2/f9y78 stall
    signature; ``age_s < ttl`` is an ordinary live lease).
    """
    scope = service_identity()
    record = LeaseRecord(
        scope_key=scope,
        generation=1,
        owner_token="test-owner-token",
        heartbeat_epoch=time.time() - age_s,
        ttl=ttl,
        endpoint={"pid": engine_pid} if engine_pid is not None else {},
        version="0.0.0-test",
        payload={"supervisor_pid": supervisor_pid}
        if supervisor_pid is not None
        else {},
    )
    (config_dir / f"storage_service_addr.{scope}").write_text(record.to_json(), encoding="utf-8")


class TestRunStorageSupervisorFunction:
    """Tests for the module-level start/stop helper functions."""

    def test_stop_noop_when_no_lease(self, config_dir: Path) -> None:
        """No lease AND no matching OS process => genuinely already
        stopped (StopOutcome.already_stopped, source='none'). This is the
        ONLY case allowed to report 'already stopped' (nexus-oyo2g)."""
        with patch(
            "nexus.daemon.service_registry.all_process_rows",
            return_value=[],
        ):
            outcome = stop_storage_service(config_dir=config_dir)
        assert isinstance(outcome, StopOutcome)
        assert outcome.already_stopped
        assert outcome.source == "none"
        assert outcome.pids == ()

    def test_lease_miss_with_live_stack_is_not_reported_stopped(
        self,
        config_dir: Path,
    ) -> None:
        """REPRO (a) FALSE ALL-CLEAR (nexus-oyo2g): a TTL-expired lease
        (age_s=20 > ttl=15) on a supervisor+engine pair that are STILL
        ALIVE per the process table must never read as 'already stopped'.

        Falsifies the pre-fix code: ``stop_storage_service`` used to
        return ``None`` (source: registry.discover() -> None ->
        immediate 'no_live_lease' noop) the instant the lease record was
        unreadable/expired, WITHOUT ever consulting the process table.
        This assertion (``not outcome.already_stopped``) fails against
        that code and passes only once the lease-miss fallback exists.
        """
        supervisor_pid, engine_pid = 970101, 970102
        _write_stale_or_fresh_lease(
            config_dir,
            supervisor_pid=supervisor_pid,
            engine_pid=engine_pid,
            age_s=20.0,
            ttl=15.0,
        )
        rows = [
            (
                supervisor_pid,
                60,
                f"nx daemon service start --foreground --config-dir {config_dir}",
            ),
            (engine_pid, 60, f"{well_known_binary_path(config_dir)} -Xmx1g"),
        ]
        terminated: list[list[int]] = []
        with (
            patch(
                "nexus.daemon.service_registry.all_process_rows",
                return_value=rows,
            ),
            patch(
                "nexus.daemon.service_registry.process_command",
                side_effect=lambda pid: dict((p, c) for p, _a, c in rows)[pid],
            ),
            patch(
                "nexus.daemon.service_registry.terminate_pids",
                side_effect=lambda pids, **_: terminated.append(list(pids)) or [],
            ),
        ):
            outcome = stop_storage_service(config_dir=config_dir)
        assert not outcome.already_stopped, (
            "a TTL-expired lease on a live supervisor+engine must never "
            f"read as 'already stopped'; got {outcome}"
        )
        assert outcome.source == "process_table"
        assert sorted(outcome.pids) == sorted([supervisor_pid, engine_pid])
        assert terminated and sorted(terminated[0]) == sorted(
            [supervisor_pid, engine_pid],
        ), (
            "both the supervisor AND the engine must actually be signalled "
            f"(the stop&&start no-op repro b depends on real termination, "
            f"not just an honest label); got {terminated}"
        )

    def test_lease_miss_with_no_live_processes_is_genuinely_stopped(
        self,
        config_dir: Path,
    ) -> None:
        """A stale/absent lease with NOTHING alive in the process table IS
        'already stopped' — the fallback must not manufacture false
        positives on an ordinary clean stop."""
        _write_stale_or_fresh_lease(
            config_dir,
            supervisor_pid=970103,
            engine_pid=970104,
            age_s=99.0,
        )
        with patch(
            "nexus.daemon.service_registry.all_process_rows",
            return_value=[],
        ):
            outcome = stop_storage_service(config_dir=config_dir)
        assert outcome.already_stopped
        assert outcome.source == "none"

    def test_fresh_lease_tree_sweep_catches_surviving_engine(
        self,
        config_dir: Path,
    ) -> None:
        """Tree-signalling requirement (nexus-oyo2g): even with a FRESH
        lease naming a supervisor that dies cleanly from SIGTERM, the
        ENGINE CHILD surviving that SIGTERM (PDEATHSIG not effective —
        e.g. macOS) must still be found and terminated. Falsifies the
        pre-fix code, which signalled ONLY ``supervisor_pid`` and returned
        immediately — the engine pid never appears in any kill call."""
        supervisor_pid, engine_pid = NEVER_ALIVE_PID, NEVER_ALIVE_PID + 4  # the stop SIGTERMs the supervisor pid for real
        _write_stale_or_fresh_lease(
            config_dir,
            supervisor_pid=supervisor_pid,
            engine_pid=engine_pid,
            age_s=1.0,
            ttl=15.0,
        )
        # The supervisor dies cleanly off the direct os.kill in the
        # lease-found branch; the engine survives independently and is
        # only found by the tree-sweep's process-table scan.
        rows = [
            (engine_pid, 60, f"{well_known_binary_path(config_dir)} -Xmx1g"),
        ]
        terminated: list[list[int]] = []
        with (
            patch(
                "nexus.daemon.storage_service_daemon._pid_is_alive",
                # 1st call: initial "is it alive" check -> True, enter the
                # signal branch. 2nd call: the post-SIGTERM wait loop -> False,
                # the supervisor died cleanly, break immediately (no real
                # sleep). 3rd call: the post-loop SIGKILL-escalation check ->
                # False, no escalation needed.
                side_effect=[True, False, False],
            ),
            patch_in("nexus.daemon.storage_service_daemon", "os.kill",
            ),
            patch(
                "nexus.daemon.service_registry.all_process_rows",
                return_value=rows,
            ),
            patch(
                "nexus.daemon.service_registry.process_command",
                return_value=rows[0][2],
            ),
            patch(
                "nexus.daemon.service_registry.terminate_pids",
                side_effect=lambda pids, **_: terminated.append(list(pids)) or [],
            ),
        ):
            outcome = stop_storage_service(config_dir=config_dir)
        assert engine_pid in outcome.pids, (
            f"the surviving engine child must be signalled too: {outcome}"
        )
        assert terminated == [[engine_pid]], (
            f"the tree-sweep must terminate the surviving engine: {terminated}"
        )

    def test_stubborn_survivor_is_reported_not_silently_dropped(
        self,
        config_dir: Path,
    ) -> None:
        """REPRO (c) DOUBLE-SPAWN precondition: a frozen (SIGSTOPped)
        supervisor does not act on SIGTERM, so even the SIGKILL escalation
        inside terminate_pids can race a slow reaper. The outcome must
        surface any pid still alive after the escalation as 'stubborn' —
        never silently claim a clean stop while a survivor might still be
        running (which is what invites the double-spawn race)."""
        supervisor_pid, engine_pid = 970107, 970108
        _write_stale_or_fresh_lease(
            config_dir,
            supervisor_pid=supervisor_pid,
            engine_pid=engine_pid,
            age_s=30.0,
            ttl=15.0,
        )
        rows = [
            (
                supervisor_pid,
                60,
                f"nx daemon service start --foreground --config-dir {config_dir}",
            ),
            (engine_pid, 60, f"{well_known_binary_path(config_dir)} -Xmx1g"),
        ]
        with (
            patch(
                "nexus.daemon.service_registry.all_process_rows",
                return_value=rows,
            ),
            patch(
                "nexus.daemon.service_registry.process_command",
                side_effect=lambda pid: dict((p, c) for p, _a, c in rows)[pid],
            ),
            patch(
                "nexus.daemon.service_registry.terminate_pids",
                return_value=[supervisor_pid],  # SIGKILL didn't reap it in time
            ),
        ):
            outcome = stop_storage_service(config_dir=config_dir)
        assert not outcome.already_stopped
        assert supervisor_pid in outcome.stubborn, (
            f"a survivor of the SIGKILL escalation must be reported, "
            f"never silently dropped: {outcome}"
        )

    def test_process_table_unavailable_degrades_honestly(
        self,
        config_dir: Path,
    ) -> None:
        """When neither 'ps' nor '/proc' is available, the fallback must
        say so rather than silently reusing the old 'already stopped'
        wording for a check it never actually performed."""
        with patch(
            "nexus.daemon.service_registry.all_process_rows",
            side_effect=RuntimeError("no ps, no /proc"),
        ):
            outcome = stop_storage_service(config_dir=config_dir)
        assert outcome.source == "process_table_unavailable"
        assert outcome.already_stopped

    # -- code review round 2 (T2 [21508]) finding 2: present-but-unusable
    #    lease must not be reported as "no lease found" ------------------

    def test_present_but_unusable_lease_falls_back_to_process_table(
        self,
        config_dir: Path,
    ) -> None:
        """A lease record IS present (fresh, well within TTL) but carries
        NO usable pid info at all (malformed/legacy shape — no
        supervisor_pid, no endpoint pid). This must be distinguished from
        a genuine lease MISS: ``lease_seen`` is True even though the
        signal source ends up being the process table, because a lease
        WAS discovered — it was just unusable, not absent."""
        _write_stale_or_fresh_lease(
            config_dir,
            supervisor_pid=None,
            engine_pid=None,
            age_s=1.0,
            ttl=15.0,
        )
        engine_pid = 970201
        rows = [(engine_pid, 60, f"{well_known_binary_path(config_dir)} -Xmx1g")]
        with (
            patch(
                "nexus.daemon.service_registry.all_process_rows",
                return_value=rows,
            ),
            patch(
                "nexus.daemon.service_registry.process_command",
                return_value=rows[0][2],
            ),
            patch(
                "nexus.daemon.service_registry.terminate_pids",
                return_value=[],
            ),
        ):
            outcome = stop_storage_service(config_dir=config_dir)
        assert outcome.lease_seen is True, (
            f"a lease record WAS discovered (even though unusable): {outcome}"
        )
        assert outcome.source == "process_table"
        assert engine_pid in outcome.pids

    def test_present_but_unusable_lease_with_no_processes_still_marks_lease_seen(
        self,
        config_dir: Path,
    ) -> None:
        """Same malformed-lease precondition, but nothing is found in the
        process table either — genuinely nothing to signal, but a
        (malformed) lease WAS present, so ``lease_seen`` must stay True,
        never silently collapsing to 'no lease at all'."""
        _write_stale_or_fresh_lease(
            config_dir,
            supervisor_pid=None,
            engine_pid=None,
            age_s=1.0,
            ttl=15.0,
        )
        with patch(
            "nexus.daemon.service_registry.all_process_rows",
            return_value=[],
        ):
            outcome = stop_storage_service(config_dir=config_dir)
        assert outcome.already_stopped
        assert outcome.source == "none"
        assert outcome.lease_seen is True, f"a (malformed) lease WAS present: {outcome}"

    def test_true_lease_miss_has_lease_seen_false(
        self,
        config_dir: Path,
    ) -> None:
        """Baseline contrast: a genuine lease MISS (no record on disk at
        all) must report ``lease_seen=False`` — never conflated with the
        present-but-unusable case above."""
        with patch(
            "nexus.daemon.service_registry.all_process_rows",
            return_value=[],
        ):
            outcome = stop_storage_service(config_dir=config_dir)
        assert outcome.lease_seen is False

    # -- code review round 2 finding 3: pid_alive consolidation ----------

    def test_pid_is_alive_is_the_shared_primitive_not_a_local_copy(self) -> None:
        """storage_service_daemon._pid_is_alive must be THE SAME function
        object as service_registry.pid_alive (a re-export, not a
        semantically-diverged duplicate) — the exact bug class
        AGENTS.md's 'no per-tier lifecycle copy' rule exists to prevent."""
        import nexus.daemon.storage_service_daemon as ssd_mod
        from nexus.daemon.service_registry import pid_alive

        assert ssd_mod._pid_is_alive is pid_alive, (
            "storage_service_daemon._pid_is_alive has drifted from the "
            "shared service_registry.pid_alive primitive"
        )

    def test_pg_credentials_read_on_start(
        self, config_dir: Path, creds_path: Path
    ) -> None:
        """start path reads pg_credentials file and extracts expected keys."""
        from nexus.daemon.storage_service_daemon import _read_pg_credentials

        creds = _read_pg_credentials(creds_path)
        assert creds["PG_PORT"] == "15432"
        assert "NX_DB_URL" in creds
        assert "NX_DB_ADMIN_USER" in creds

    def test_credentials_missing_raises_loudly(self, config_dir: Path) -> None:
        """If pg_credentials is absent, start raises a clear error."""
        with pytest.raises((StorageServiceStartError, FileNotFoundError, RuntimeError)):
            start_storage_service(config_dir=config_dir)

    def test_binary_not_found_raises_loudly(
        self, config_dir: Path, creds_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """RDR-161: with no native binary present, start raises loudly —
        there is no JVM fallback to defer to."""
        monkeypatch.delenv("NEXUS_SERVICE_BIN", raising=False)
        with pytest.raises(StorageServiceStartError, match="(?i)binary|install-binary"):
            start_storage_service(config_dir=config_dir)


# ---------------------------------------------------------------------------
# scope_key constant test: "storage_service" must match what health.py expects
# ---------------------------------------------------------------------------


def test_scope_key_matches_health_module() -> None:
    """The storage_service scope key must match _STORAGE_SERVICE_SCOPE_KEY
    in health.py (the discover() endpoint the doctor reads)."""
    from nexus.daemon.storage_service_daemon import STORAGE_SERVICE_SCOPE_KEY
    from nexus.health import _STORAGE_SERVICE_SCOPE_KEY as health_key

    assert STORAGE_SERVICE_SCOPE_KEY == health_key == "storage_service"


# ---------------------------------------------------------------------------
# Lifecycle gate: no per-tier lifecycle functions introduced by this module
# (the gate test_lifecycle_gate.py is exhaustive; this is a double-check)
# ---------------------------------------------------------------------------


def test_module_does_not_reimplement_elect() -> None:
    """storage_service_daemon.py must not define _elect() (election lives in
    the primitive only, per test_lifecycle_gate.py)."""
    import nexus.daemon.storage_service_daemon as mod
    import inspect

    src = inspect.getsource(mod)
    assert "def _elect(" not in src, (
        "storage_service_daemon must not re-define _elect; "
        "use ServiceRegistry._elect via publish/heartbeat"
    )


def test_module_does_not_define_lease_record() -> None:
    """storage_service_daemon.py must not redefine LeaseRecord."""
    import nexus.daemon.storage_service_daemon as mod
    import inspect

    src = inspect.getsource(mod)
    assert "class LeaseRecord" not in src, (
        "LeaseRecord must be defined only in service_registry.py"
    )


# ---------------------------------------------------------------------------
# nexus-pebfx.2: supervisor plumbs NX_VOYAGE_API_KEY into the JAR env
# ---------------------------------------------------------------------------


class TestSpawnServiceVoyageKeyPlumbing:
    """The 2026-06-10 migration ran against silent ONNX-384 fallback because
    the JAR only reads ``NX_VOYAGE_API_KEY`` and nothing put it there. The
    supervisor must resolve the key through the nexus credential chain
    (``VOYAGE_API_KEY`` env > ``config.yml`` credentials) and pass it down."""

    def _spawn_env(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> dict[str, str]:
        """Run _spawn_service with Popen mocked; return the env it received."""
        sup = _make_supervisor(config_dir, clock)
        captured: dict[str, str] = {}

        def _fake_popen(cmd, env=None, **kwargs):
            captured.update(env or {})
            return MagicMock(pid=43210)

        monkeypatch.setattr(
            "nexus.daemon.storage_service_daemon._popen",
            _fake_popen,
        )
        sup._spawn_service()
        return captured

    def test_explicit_nx_voyage_api_key_passes_through(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("NX_VOYAGE_API_KEY", "explicit-key")
        monkeypatch.setenv("VOYAGE_API_KEY", "chain-key-should-lose")
        with patch("nexus.config.get_credential") as get_cred:
            env = self._spawn_env(config_dir, clock, monkeypatch)
        get_cred.assert_not_called()
        assert env["NX_VOYAGE_API_KEY"] == "explicit-key"

    def test_key_resolved_from_credential_chain(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("NX_VOYAGE_API_KEY", raising=False)
        with patch(
            "nexus.config.get_credential",
            return_value="chain-key",
        ) as get_cred:
            env = self._spawn_env(config_dir, clock, monkeypatch)
        get_cred.assert_called_once_with("voyage_api_key")
        assert env["NX_VOYAGE_API_KEY"] == "chain-key"

    def test_no_key_anywhere_leaves_env_unset(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("NX_VOYAGE_API_KEY", raising=False)
        monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
        with patch("nexus.config.get_credential", return_value=""):
            env = self._spawn_env(config_dir, clock, monkeypatch)
        assert "NX_VOYAGE_API_KEY" not in env

    # -- nexus-r5f3c: the configured local embed model is the intent record --

    def test_bge_configured_model_blocks_chain_plumbing(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """nx init saved local.embed_model=bge — an ambient VOYAGE_API_KEY
        must NOT flip the engine voyage-only (it 422'd the first store on
        every fresh local install whose shell exported a Voyage key)."""
        monkeypatch.delenv("NX_VOYAGE_API_KEY", raising=False)
        monkeypatch.setenv("VOYAGE_API_KEY", "ambient-key-must-not-plumb")
        with (
            patch(
                "nexus.config.local_embed_model_choice",
                return_value="BAAI/bge-base-en-v1.5",
            ),
            patch("nexus.config.get_credential") as get_cred,
        ):
            env = self._spawn_env(config_dir, clock, monkeypatch)
        get_cred.assert_not_called()
        assert "NX_VOYAGE_API_KEY" not in env

    def test_bge_configured_model_explicit_override_still_wins(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An EXPLICIT NX_VOYAGE_API_KEY is caller intent — it overrides the
        configured model and passes through unchanged."""
        monkeypatch.setenv("NX_VOYAGE_API_KEY", "explicit-key")
        with patch(
            "nexus.config.local_embed_model_choice",
            return_value="BAAI/bge-base-en-v1.5",
        ):
            env = self._spawn_env(config_dir, clock, monkeypatch)
        assert env["NX_VOYAGE_API_KEY"] == "explicit-key"

    def test_voyage_configured_model_still_plumbs(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A voyage-configured local install keeps the chain plumbing (the
        mirror failure — ONNX-only engine refusing voyage-* collections —
        must not be introduced by the r5f3c fix)."""
        monkeypatch.delenv("NX_VOYAGE_API_KEY", raising=False)
        with (
            patch(
                "nexus.config.local_embed_model_choice",
                return_value="voyage-context-3",
            ),
            patch(
                "nexus.config.get_credential",
                return_value="chain-key",
            ) as get_cred,
        ):
            env = self._spawn_env(config_dir, clock, monkeypatch)
        get_cred.assert_called_once_with("voyage_api_key")
        assert env["NX_VOYAGE_API_KEY"] == "chain-key"

    # -- nexus-35ok4 round 2 (code-review-expert IMPORTANT 1): prove the
    # engine-plumbing decision (this module) and the client-naming
    # decision (nexus.corpus.effective_embedding_model_for_writes) are
    # driven by the SAME shared predicate, not two independently-written
    # checks that happen to agree today. Patches
    # ``nexus.config.local_embed_model_is_voyage`` DIRECTLY (not the
    # underlying ``local_embed_model_choice``) so a future edit that
    # makes either call site stop calling the shared predicate (e.g.
    # reverting to its own inline ``.startswith("voyage")``) breaks this
    # test instead of passing silently.

    # nexus-35ok4 round 3 (code-review-expert): the ORIGINAL version of
    # this pair patched ``local_embed_model_choice`` AND
    # ``local_embed_model_is_voyage`` to CONSISTENT values (a
    # voyage-shaped string alongside predicate=True, a bge-shaped string
    # alongside predicate=False) — so a call site that had been reverted
    # to its own inline ``.startswith("voyage")`` re-derivation would
    # agree with the patched predicate anyway and pass regardless
    # (reviewer falsified this live). Below, the string and the
    # predicate are set to DISAGREE in both directions: only a call site
    # that genuinely dispatches off ``local_embed_model_is_voyage()``
    # (not off the string shape) can pass both.

    def test_shared_predicate_true_drives_both_sites_to_voyage(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # RDR-204 Phase 3 item 3 (nexus-ft04v.26): _write_intent_embedding_model,
        # not effective_embedding_model_for_writes -- this test's own subject
        # is the daemon-spawn/client SHARED PREDICATE, not profile validation.
        # The latter now makes a real network call (a catalog client
        # construction reaching for data-token minting), which this test's
        # own blanket `patch("nexus.config.get_credential", ...)` would feed
        # garbage into for an entirely unrelated credential lookup.
        from nexus.corpus import _write_intent_embedding_model

        monkeypatch.delenv("NX_VOYAGE_API_KEY", raising=False)
        monkeypatch.setattr("nexus.config.is_local_mode", lambda: True)
        # Predicate says voyage...
        monkeypatch.setattr("nexus.config.local_embed_model_is_voyage", lambda: True)
        # ...but the underlying string is NOT voyage-shaped — a naive
        # inline ``.startswith("voyage")`` re-derivation would say False
        # here and skip; only genuinely calling the predicate passes.
        monkeypatch.setattr(
            "nexus.config.local_embed_model_choice", lambda: "BAAI/bge-base-en-v1.5"
        )
        with patch("nexus.config.get_credential", return_value="shared-key"):
            env = self._spawn_env(config_dir, clock, monkeypatch)
            client_model = _write_intent_embedding_model("code")
        # Engine side: key plumbed (voyage-capable engine).
        assert env["NX_VOYAGE_API_KEY"] == "shared-key"
        # Client side: mints the matching voyage token, not bge.
        assert client_model == "voyage-code-3"

    def test_shared_predicate_false_drives_both_sites_to_local(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # RDR-204 Phase 3 item 3 (nexus-ft04v.26): _write_intent_embedding_model,
        # not effective_embedding_model_for_writes -- see the sibling test
        # above for why. This test's own get_cred.assert_not_called() also
        # requires it: effective_embedding_model_for_writes's real profile
        # read would reach unrelated credential lookups this bare
        # patch("nexus.config.get_credential") (no return_value) intercepts.
        from nexus.corpus import LOCAL_EMBEDDING_MODELS, _write_intent_embedding_model

        monkeypatch.delenv("NX_VOYAGE_API_KEY", raising=False)
        monkeypatch.setenv("VOYAGE_API_KEY", "ambient-key-must-not-be-used")
        monkeypatch.setattr("nexus.config.is_local_mode", lambda: True)
        # Predicate says NOT voyage...
        monkeypatch.setattr("nexus.config.local_embed_model_is_voyage", lambda: False)
        # ...but the underlying string IS voyage-shaped — a naive inline
        # ``.startswith("voyage")`` re-derivation would say True here and
        # plumb/mint; only genuinely calling the predicate stays local.
        monkeypatch.setattr(
            "nexus.config.local_embed_model_choice", lambda: "voyage-code-3"
        )
        with patch("nexus.config.get_credential") as get_cred:
            env = self._spawn_env(config_dir, clock, monkeypatch)
            client_model = _write_intent_embedding_model("code")
        # Engine side: no key plumbed (bge-only engine).
        get_cred.assert_not_called()
        assert "NX_VOYAGE_API_KEY" not in env
        # Client side: still the local bge/minilm token, never voyage.
        assert client_model in LOCAL_EMBEDDING_MODELS


# ---------------------------------------------------------------------------
# RDR-210 Phase 3 Step 1 (nexus-wypwq): key and profile plumbing keyed on the
# spawned binary's install receipt
# ---------------------------------------------------------------------------


def _tag_of(version: tuple[int, int, int]) -> str:
    return "engine-service-v" + ".".join(str(p) for p in version)


def _write_engine_receipt(
    config_dir: Path, tag: str | None, *, raw: str | None = None, binary: str = "genuine",
) -> None:
    """Write the provenance sidecar ``install_binary`` writes beside the well-known binary.

    The binary at the well-known path is real bytes whose sha256 the sidecar records, so
    ``verify_installed_binary`` (nexus-8eaeg) passes. ``binary`` selects the other states:
    ``"tampered"`` (the sidecar records the digest of other bytes), ``"missing"`` (no file).
    """
    import hashlib
    import json

    from nexus.daemon.binary_install import binary_sidecar_path

    path = binary_sidecar_path(config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
        return
    exe = well_known_binary_path(config_dir)
    payload = b"engine-bytes"
    if binary != "missing":
        exe.write_bytes(b"other-bytes" if binary == "tampered" else payload)
    version = tag[len("engine-service-v"):] if tag else ""
    path.write_text(
        json.dumps({"version": version, "tag": tag, "sha256": hashlib.sha256(payload).hexdigest()}),
        encoding="utf-8",
    )


#: The five choice/key cases of RDR-210 Phase 3 Step 1, as
#: (id, local.embed_model choice, key persisted in config.yml, key only in VOYAGE_API_KEY,
#:  key reaches the engine, profile the supervisor passes).
_FIVE_CASES = [
    ("bge-choice-with-key", "BAAI/bge-base-en-v1.5", True, False, True, "bge"),
    ("voyage-choice-no-key", "voyage-context-3", False, False, False, "voyage"),
    ("no-choice-persisted-key", None, True, False, True, "voyage"),
    ("no-choice-env-only-key", None, False, True, True, "bge"),
    ("no-choice-no-key", None, False, False, False, "bge"),
]


class TestSpawnServiceDualKeyAndProfile:
    """The key reaches a dual-capable engine whatever the embedder choice, and the engine is told the
    profile; below the first dual tag, or with no receipt, the nexus-r5f3c rule stands."""

    def _spawn(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
        *,
        choice: str | None = None,
        persisted_key: bool = False,
        env_key: bool = False,
        tag: str | None = None,
        receipt_raw: str | None = None,
        binary_path: Path | None = None,
        key_value: str = "the-key",
        explicit_profile: str | None = None,
        explicit_key: str | None = None,
        binary: str = "genuine",
        config_raw: str | None = None,
    ) -> dict[str, str]:
        """A real config.yml and a real sidecar in *config_dir*; Popen mocked. Returns the spawn env."""
        import yaml

        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config_dir))
        monkeypatch.setenv("NX_LOCAL", "1")
        for name in ("NX_VOYAGE_API_KEY", "VOYAGE_API_KEY", "NX_EMBED_PROFILE"):
            monkeypatch.delenv(name, raising=False)
        if env_key:
            monkeypatch.setenv("VOYAGE_API_KEY", key_value)
        if explicit_profile is not None:
            monkeypatch.setenv("NX_EMBED_PROFILE", explicit_profile)
        if explicit_key is not None:
            monkeypatch.setenv("NX_VOYAGE_API_KEY", explicit_key)
        cfg: dict[str, Any] = {}
        if choice:
            cfg["local"] = {"embed_model": choice}
        if persisted_key:
            cfg["credentials"] = {"voyage_api_key": key_value}
        (config_dir / "config.yml").write_text(
            yaml.safe_dump(cfg) if config_raw is None else config_raw, encoding="utf-8"
        )
        if tag is not None or receipt_raw is not None:
            _write_engine_receipt(config_dir, tag, raw=receipt_raw, binary=binary)
        sup = _make_supervisor(
            config_dir, clock,
            binary_path=binary_path or well_known_binary_path(config_dir),
        )
        captured: dict[str, str] = {}

        def _fake_popen(cmd, env=None, **kwargs):
            captured.update(env or {})
            return MagicMock(pid=43210)

        monkeypatch.setattr("nexus.daemon.storage_service_daemon._popen", _fake_popen)
        sup._spawn_service()
        return captured

    @pytest.mark.parametrize(
        ("choice", "persisted", "env_only", "key_passed", "profile"),
        [c[1:] for c in _FIVE_CASES],
        ids=[c[0] for c in _FIVE_CASES],
    )
    def test_five_cases_at_the_first_dual_tag(
        self, config_dir, clock, monkeypatch, choice, persisted, env_only, key_passed, profile
    ) -> None:
        from nexus.engine_version import DUAL_EMBEDDER_FIRST_ENGINE_VERSION

        env = self._spawn(
            config_dir, clock, monkeypatch,
            choice=choice, persisted_key=persisted, env_key=env_only,
            tag=_tag_of(DUAL_EMBEDDER_FIRST_ENGINE_VERSION),
        )
        if key_passed:
            assert env["NX_VOYAGE_API_KEY"] == "the-key"
        else:
            assert "NX_VOYAGE_API_KEY" not in env
        assert env["NX_EMBED_PROFILE"] == profile

    def test_a_later_tag_than_the_first_dual_tag_also_passes_the_key(
        self, config_dir, clock, monkeypatch
    ) -> None:
        env = self._spawn(
            config_dir, clock, monkeypatch,
            choice="BAAI/bge-base-en-v1.5", persisted_key=True, tag="engine-service-v0.1.200",
        )
        assert env["NX_VOYAGE_API_KEY"] == "the-key"

    @pytest.mark.parametrize(
        ("tag", "raw"),
        [
            pytest.param("engine-service-v0.1.160", None, id="tag-below-the-first-dual-tag"),
            pytest.param("engine-service-v0.0.999", None, id="older-minor"),
            pytest.param(None, None, id="no-receipt"),
            pytest.param("not-a-tag", None, id="unparseable-tag"),
            pytest.param("engine-service-v0.1.161-rc1", None, id="qualified-tag"),
            pytest.param("engine-service-vdev", None, id="dev-tag"),
            pytest.param(None, "{not json", id="corrupt-receipt"),
            pytest.param(None, "[]", id="receipt-not-an-object"),
            pytest.param(None, '{"version": "0.1.161"}', id="receipt-without-a-tag"),
            pytest.param(None, '{"tag": 161}', id="tag-not-a-string"),
        ],
    )
    def test_bge_choice_with_key_withholds_the_key_below_the_tag_or_without_a_receipt(
        self, config_dir, clock, monkeypatch, tag, raw
    ) -> None:
        """The r5f3c rule, unchanged: against an older (or unknown) engine a key flips it Voyage-only."""
        env = self._spawn(
            config_dir, clock, monkeypatch,
            choice="BAAI/bge-base-en-v1.5", persisted_key=True, env_key=True,
            tag=tag, receipt_raw=raw,
        )
        assert "NX_VOYAGE_API_KEY" not in env
        # The profile goes to every engine; one that predates the variable ignores it.
        assert env["NX_EMBED_PROFILE"] == "bge"

    def test_below_the_tag_a_no_choice_install_keeps_the_old_plumbing(
        self, config_dir, clock, monkeypatch
    ) -> None:
        """r5f3c plumbs the chain key for no choice or a Voyage choice, receipt or not."""
        env = self._spawn(
            config_dir, clock, monkeypatch,
            persisted_key=True, tag="engine-service-v0.1.160",
        )
        assert env["NX_VOYAGE_API_KEY"] == "the-key"
        assert env["NX_EMBED_PROFILE"] == "voyage"

    def test_the_receipt_of_another_binary_is_not_the_spawned_binarys_receipt(
        self, config_dir, clock, monkeypatch, tmp_path
    ) -> None:
        """NEXUS_SERVICE_BIN names a binary the sidecar does not describe: no receipt, the old rule."""
        from nexus.engine_version import DUAL_EMBEDDER_FIRST_ENGINE_VERSION

        env = self._spawn(
            config_dir, clock, monkeypatch,
            choice="BAAI/bge-base-en-v1.5", persisted_key=True,
            tag=_tag_of(DUAL_EMBEDDER_FIRST_ENGINE_VERSION),
            binary_path=tmp_path / "elsewhere" / "nexus-service",
        )
        assert "NX_VOYAGE_API_KEY" not in env

    def test_a_jar_launch_has_no_receipt(self, config_dir, clock) -> None:
        """A ``NEXUS_SERVICE_JAR`` launch is not the installed native binary, whatever the sidecar says."""
        from nexus.engine_version import DUAL_EMBEDDER_FIRST_ENGINE_VERSION

        _write_engine_receipt(config_dir, _tag_of(DUAL_EMBEDDER_FIRST_ENGINE_VERSION))
        sup = _make_supervisor(config_dir, clock, binary_path=well_known_binary_path(config_dir))
        assert sup._spawned_engine_version() == DUAL_EMBEDDER_FIRST_ENGINE_VERSION
        sup._launch_kind = "jar"
        assert sup._spawned_engine_version() is None

    @pytest.mark.parametrize("ambient", ["voyage", "bge", "bogus"])
    def test_an_ambient_nx_embed_profile_is_ignored(self, config_dir, clock, monkeypatch, ambient) -> None:
        """RDR-210: the supervisor ALWAYS sets the profile from ``local_embed_profile()``, so the names
        the client mints and the profile the engine seeds cannot disagree through a stray caller env."""
        env = self._spawn(config_dir, clock, monkeypatch, explicit_profile=ambient)
        assert env["NX_EMBED_PROFILE"] == "bge"  # local_embed_profile() on this config

    def test_an_ambient_profile_does_not_override_a_voyage_choice(self, config_dir, clock, monkeypatch) -> None:
        env = self._spawn(
            config_dir, clock, monkeypatch, choice="voyage-model-b", explicit_profile="bge",
        )
        assert env["NX_EMBED_PROFILE"] == "voyage"

    def test_a_blank_nx_embed_profile_is_replaced_by_the_computed_one(
        self, config_dir, clock, monkeypatch
    ) -> None:
        env = self._spawn(
            config_dir, clock, monkeypatch, persisted_key=True, explicit_profile="   ",
        )
        assert env["NX_EMBED_PROFILE"] == "voyage"  # computed from the persisted key, not the blank

    @pytest.mark.parametrize("binary", ["tampered", "missing"])
    def test_a_receipt_over_bytes_that_fail_verification_is_not_trusted(
        self, config_dir, clock, monkeypatch, binary
    ) -> None:
        """nexus-8eaeg: the sidecar describes bytes; a binary that does not match it (swapped, corrupt,
        gone) says nothing about the engine that would spawn, so the r5f3c rule stands."""
        from nexus.engine_version import DUAL_EMBEDDER_FIRST_ENGINE_VERSION

        env = self._spawn(
            config_dir, clock, monkeypatch,
            choice="BAAI/bge-base-en-v1.5", persisted_key=True, env_key=True,
            tag=_tag_of(DUAL_EMBEDDER_FIRST_ENGINE_VERSION), binary=binary,
        )
        assert "NX_VOYAGE_API_KEY" not in env
        assert env["NX_EMBED_PROFILE"] == "bge"

    def test_a_malformed_config_does_not_fail_the_spawn_when_an_explicit_key_is_set(
        self, config_dir, clock, monkeypatch
    ) -> None:
        """The explicit-key path reads no config; the profile read must not make a malformed
        config.yml fatal where it was not before. Falls back to bge and warns."""
        from structlog.testing import capture_logs

        with capture_logs() as logs:
            env = self._spawn(
                config_dir, clock, monkeypatch,
                explicit_key="explicit-key", config_raw="local: [unclosed\n  - : :\n",
            )
        assert env["NX_VOYAGE_API_KEY"] == "explicit-key"
        assert env["NX_EMBED_PROFILE"] == "bge"
        warned = [e for e in logs if e.get("event") == "storage_service_embed_profile_unreadable"]
        assert warned and warned[0]["log_level"] == "warning"

    def test_an_explicit_nx_voyage_api_key_still_wins_at_the_first_dual_tag(
        self, config_dir, clock, monkeypatch
    ) -> None:
        from nexus.engine_version import DUAL_EMBEDDER_FIRST_ENGINE_VERSION

        env = self._spawn(
            config_dir, clock, monkeypatch,
            persisted_key=True, explicit_key="explicit-key",
            tag=_tag_of(DUAL_EMBEDDER_FIRST_ENGINE_VERSION),
        )
        assert env["NX_VOYAGE_API_KEY"] == "explicit-key"

    @pytest.mark.parametrize(
        ("choice", "persisted", "env_only", "_key_passed", "_profile"),
        [c[1:] for c in _FIVE_CASES],
        ids=[c[0] for c in _FIVE_CASES],
    )
    def test_supervisor_profile_equals_the_client_write_model_family(
        self, config_dir, clock, monkeypatch, choice, persisted, env_only, _key_passed, _profile
    ) -> None:
        """The profile the supervisor passes and the model the client mints for new collections come
        from one function. The Voyage choice with no key is the client's refusal
        (``LocalVoyageCredentialMissingError``): a Voyage intent that cannot be served."""
        from nexus.corpus import LocalVoyageCredentialMissingError, effective_embedding_model_for_writes
        from nexus.engine_version import DUAL_EMBEDDER_FIRST_ENGINE_VERSION

        env = self._spawn(
            config_dir, clock, monkeypatch,
            choice=choice, persisted_key=persisted, env_key=env_only,
            tag=_tag_of(DUAL_EMBEDDER_FIRST_ENGINE_VERSION),
        )
        for content_type in ("code", "docs", "knowledge", "rdr"):
            try:
                model = effective_embedding_model_for_writes(content_type)
            except LocalVoyageCredentialMissingError:
                family = "voyage"
            else:
                family = "voyage" if model.startswith("voyage") else "bge" if "bge" in model else model
            assert family == env["NX_EMBED_PROFILE"], (content_type, family, env["NX_EMBED_PROFILE"])

    def test_required_engine_version_is_not_below_the_first_dual_tag(self) -> None:
        """The supervisor relaxes the r5f3c guard for a receipt at the first dual tag. That relaxation is
        safe only in the client release whose pin names a dual engine, and the pin is also the managed
        floor (RDR-210 Technical Design 4). Fails while ``REQUIRED_ENGINE_VERSION`` is below the constant,
        so the guard cannot merge ahead of the pin (the shape of health.py's route-floor guard)."""
        from nexus.engine_version import DUAL_EMBEDDER_FIRST_ENGINE_VERSION, REQUIRED_ENGINE_VERSION

        assert not REQUIRED_ENGINE_VERSION < DUAL_EMBEDDER_FIRST_ENGINE_VERSION, (
            f"REQUIRED_ENGINE_VERSION {REQUIRED_ENGINE_VERSION} is below the first dual engine "
            f"{DUAL_EMBEDDER_FIRST_ENGINE_VERSION}: raise the pin in the same release, after the tag is "
            "deployed to the cloud engine"
        )


# ---------------------------------------------------------------------------
# nexus-ogccs: supervisor passes the resolved onnx_models root to the engine
# ---------------------------------------------------------------------------


class TestSpawnServiceOnnxModelRoot:
    """The engine's own fallback is ``user.home`` (the passwd entry), which
    diverges from the ``$HOME``-derived path the provisioner writes under
    whenever HOME is overridden (containers, sandbox harnesses, CI): green
    'model ready', then an engine crash at boot. The spawn env must pin
    ``NX_ONNX_MODEL_DIR`` to the provisioner's resolved root so supervisor
    and engine agree by construction."""

    def _spawn_env(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> dict[str, str]:
        """Run _spawn_service with Popen mocked; return the env it received."""
        sup = _make_supervisor(config_dir, clock)
        captured: dict[str, str] = {}

        def _fake_popen(cmd, env=None, **kwargs):
            captured.update(env or {})
            return MagicMock(pid=43210)

        monkeypatch.setattr(
            "nexus.daemon.storage_service_daemon._popen",
            _fake_popen,
        )
        # Keep the voyage plumbing inert — this class tests the model root.
        monkeypatch.delenv("NX_VOYAGE_API_KEY", raising=False)
        monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
        with patch("nexus.config.get_credential", return_value=""):
            sup._spawn_service()
        return captured

    def test_default_root_is_passed(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("NX_ONNX_MODEL_DIR", raising=False)
        env = self._spawn_env(config_dir, clock, monkeypatch)
        # The documented HOME rung (db/onnx_model_root.py): HOME when set, which
        # the suite's isolated HOME always is. ``Path.home()`` alone is USERPROFILE
        # on Windows and would not see it.
        home = Path(os.environ.get("HOME") or Path.home())
        assert env["NX_ONNX_MODEL_DIR"] == str(home / ".cache" / "nexus" / "onnx_models")

    def test_explicit_caller_root_passes_through_unchanged(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An explicit NX_ONNX_MODEL_DIR is caller intent; the supervisor's
        re-set is idempotent (the resolver returns the same value)."""
        monkeypatch.setenv("NX_ONNX_MODEL_DIR", "/custom/onnx-root")
        env = self._spawn_env(config_dir, clock, monkeypatch)
        assert env["NX_ONNX_MODEL_DIR"] == str(Path("/custom/onnx-root"))

    def test_diverging_per_model_override_warns_at_spawn(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A Python-only per-model override off the root re-creates the
        green-provision-then-crash shape (the engine reads only
        <root>/<model>/onnx) — the supervisor must name the divergence at
        spawn so the engine's model-not-found abort has a visible cause."""
        monkeypatch.delenv("NX_ONNX_MODEL_DIR", raising=False)
        monkeypatch.setenv("NX_SERVICE_BGE_DIR", "/nonstandard/bge-dir")
        import structlog.testing

        with structlog.testing.capture_logs() as logs:
            self._spawn_env(config_dir, clock, monkeypatch)
        diverges = [e for e in logs if e["event"] == "onnx_per_model_override_diverges"]
        assert len(diverges) == 1
        assert diverges[0]["env_var"] == "NX_SERVICE_BGE_DIR"
        assert diverges[0]["provisioner_dir"] == str(Path("/nonstandard/bge-dir"))

    def test_no_override_no_divergence_warning(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("NX_ONNX_MODEL_DIR", raising=False)
        monkeypatch.delenv("NX_SERVICE_BGE_DIR", raising=False)
        monkeypatch.delenv("NX_SERVICE_CROSSENCODER_DIR", raising=False)
        import structlog.testing

        with structlog.testing.capture_logs() as logs:
            self._spawn_env(config_dir, clock, monkeypatch)
        assert not [e for e in logs if e["event"] == "onnx_per_model_override_diverges"]

    def test_djl_cache_is_pointed_under_the_nexus_cache(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """nexus-25wlq: DJL's default (~/.djl.ai) is shared and outlived an
        uninstall; the engine is spawned with DJL_CACHE_DIR inside the
        directory --remove-data already removes."""
        monkeypatch.delenv("DJL_CACHE_DIR", raising=False)
        monkeypatch.delenv("ENGINE_CACHE_DIR", raising=False)
        monkeypatch.delenv("NX_ONNX_MODEL_DIR", raising=False)
        env = self._spawn_env(config_dir, clock, monkeypatch)
        home = Path(os.environ.get("HOME") or Path.home())
        assert env["DJL_CACHE_DIR"] == str(home / ".cache" / "nexus" / "djl")

    def test_ort_native_root_is_passed_under_the_nexus_cache(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """nexus-8ool4: the engine extracts ONNX Runtime's native libraries once into
        HOME/.cache/nexus/ort_native; the supervisor passes that root explicitly,
        as it does the model root and the DJL cache, so a HOME override cannot split them."""
        monkeypatch.delenv("NX_ORT_NATIVE_DIR", raising=False)
        monkeypatch.delenv("NX_ONNX_MODEL_DIR", raising=False)
        env = self._spawn_env(config_dir, clock, monkeypatch)
        home = Path(os.environ.get("HOME") or Path.home())
        assert env["NX_ORT_NATIVE_DIR"] == str(home / ".cache" / "nexus" / "ort_native")

    def test_an_explicit_ort_native_root_passes_through(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("NX_ORT_NATIVE_DIR", "/their/ort")
        env = self._spawn_env(config_dir, clock, monkeypatch)
        # Verbatim, not str(Path(...)): apply_ort_native_env returns early on a
        # non-blank value, so the operator's spelling reaches the engine as
        # written; str(Path("/their/ort")) is "\\their\\ort" on Windows.
        assert env["NX_ORT_NATIVE_DIR"] == "/their/ort"

    @pytest.mark.parametrize("blank", ["", "   "])
    def test_a_blank_ort_native_root_is_unset_not_a_choice(
        self,
        blank: str,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("NX_ORT_NATIVE_DIR", blank)
        env = self._spawn_env(config_dir, clock, monkeypatch)
        home = Path(os.environ.get("HOME") or Path.home())
        assert env["NX_ORT_NATIVE_DIR"] == str(home / ".cache" / "nexus" / "ort_native")

    @pytest.mark.parametrize("name", ["DJL_CACHE_DIR", "ENGINE_CACHE_DIR"])
    def test_an_operators_own_djl_directory_is_left_alone(
        self,
        name: str,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("DJL_CACHE_DIR", raising=False)
        monkeypatch.delenv("ENGINE_CACHE_DIR", raising=False)
        monkeypatch.setenv(name, "/their/djl")
        env = self._spawn_env(config_dir, clock, monkeypatch)
        assert env[name] == "/their/djl"
        if name == "ENGINE_CACHE_DIR":
            assert "DJL_CACHE_DIR" not in env, "ENGINE_CACHE_DIR already decides; none is added"


class TestCredsReloadAfterBackfill:
    """nexus-hzhgl round 3 review Significant-1: ``_backfill_provision_grants()``
    (called from ``_ensure_pg_running``) can rewrite ``pg_credentials`` on
    disk via ``provision()``'s fast path, but ``self._creds`` was frozen at
    ``__init__`` time. ``_spawn_service()`` — the very next step in
    ``_start_locked`` — builds the JVM's entire env from ``self._creds``.
    Without a reload in between, a future backfill that rotates an
    env-relevant credential would land on disk but never reach the freshly
    spawned process.
    """

    def test_ensure_pg_running_reloads_creds_after_backfill(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Direct proof on ``_ensure_pg_running`` alone: a backfill that
        mutates the on-disk file is reflected in ``self._creds`` immediately
        afterward, with no real PG or subprocess involved."""
        creds_file = config_dir / "pg_credentials"
        creds_file.write_text(
            "PG_PORT=15432\n"
            "PG_DATA=/tmp/testpgdata\n"
            "NX_DB_URL=jdbc:postgresql://127.0.0.1:15432/nexus\n"
            "NX_DB_USER=nexus_svc\n"
            "NX_DB_PASS=original-pass\n"
            "NX_DB_ADMIN_URL=jdbc:postgresql://127.0.0.1:15432/nexus\n"
            "NX_DB_ADMIN_USER=nexus_admin\n"
            "NX_DB_ADMIN_PASS=testadminpass\n", encoding="utf-8"
        )
        creds_file.chmod(0o600)

        sup = _make_supervisor(
            config_dir,
            clock,
            creds={
                "NX_DB_URL": "jdbc:...",
                "NX_DB_USER": "nexus_svc",
                "NX_DB_PASS": "original-pass",
                "NX_DB_ADMIN_URL": "jdbc:...",
                "NX_DB_ADMIN_USER": "nexus_admin",
                "NX_DB_ADMIN_PASS": "testadminpass",
                "PG_PORT": "15432",
                "PG_DATA": "/tmp/testpgdata",
                "NX_SERVICE_TOKEN": "root-token-from-creds-deadbeef",
            },
        )

        def _fake_backfill_mutates_disk() -> None:
            # Simulate a future provision() fast-path backfill rotating a
            # DB credential on disk -- the exact class Significant-1 warns
            # about (today's backfills don't touch these keys; a future one
            # might).
            text = creds_file.read_text(encoding="utf-8").replace(
                "NX_DB_PASS=original-pass",
                "NX_DB_PASS=fresh-post-backfill-pass",
            )
            creds_file.write_text(text, encoding="utf-8")

        monkeypatch.setattr(
            "nexus.daemon.storage_service_daemon._port_accepting",
            lambda *a, **k: True,  # PG already running -> short-circuit branch
        )
        monkeypatch.setattr(
            sup, "_backfill_provision_grants", _fake_backfill_mutates_disk
        )

        assert sup._creds["NX_DB_PASS"] == "original-pass"  # precondition

        sup._ensure_pg_running()

        assert sup._creds["NX_DB_PASS"] == "fresh-post-backfill-pass", (
            "self._creds was not reloaded after _backfill_provision_grants() "
            "ran -- _spawn_service() would build the JVM env from stale creds"
        )

    def test_spawned_env_carries_post_backfill_value(
        self,
        config_dir: Path,
        clock: _FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """End-to-end proof through the real call sequence the reviewer
        asked for: a backfill mutates a cred value, then the SPAWNED env
        (captured via a mocked Popen -- no real JVM needed) carries the
        fresh value, not the construction-time snapshot."""
        creds_file = config_dir / "pg_credentials"
        creds_file.write_text(
            "PG_PORT=15432\n"
            "PG_DATA=/tmp/testpgdata\n"
            "NX_DB_URL=jdbc:postgresql://127.0.0.1:15432/nexus\n"
            "NX_DB_USER=nexus_svc\n"
            "NX_DB_PASS=original-pass\n"
            "NX_DB_ADMIN_URL=jdbc:postgresql://127.0.0.1:15432/nexus\n"
            "NX_DB_ADMIN_USER=nexus_admin\n"
            "NX_DB_ADMIN_PASS=testadminpass\n", encoding="utf-8"
        )
        creds_file.chmod(0o600)

        sup = _make_supervisor(
            config_dir,
            clock,
            creds={
                "NX_DB_URL": "jdbc:...",
                "NX_DB_USER": "nexus_svc",
                "NX_DB_PASS": "original-pass",
                "NX_DB_ADMIN_URL": "jdbc:...",
                "NX_DB_ADMIN_USER": "nexus_admin",
                "NX_DB_ADMIN_PASS": "testadminpass",
                "PG_PORT": "15432",
                "PG_DATA": "/tmp/testpgdata",
                "NX_SERVICE_TOKEN": "root-token-from-creds-deadbeef",
            },
        )

        def _fake_backfill_mutates_disk() -> None:
            text = creds_file.read_text(encoding="utf-8").replace(
                "NX_DB_PASS=original-pass",
                "NX_DB_PASS=fresh-post-backfill-pass",
            )
            creds_file.write_text(text, encoding="utf-8")

        monkeypatch.setattr(
            "nexus.daemon.storage_service_daemon._port_accepting",
            lambda *a, **k: True,
        )
        monkeypatch.setattr(
            sup, "_backfill_provision_grants", _fake_backfill_mutates_disk
        )

        sup._ensure_pg_running()  # Step 1 -- runs the (fake) backfill + reload

        captured: dict[str, str] = {}

        def _fake_popen(cmd, env=None, **kwargs):
            captured.update(env or {})
            return MagicMock(pid=44100)

        monkeypatch.setattr(
            "nexus.daemon.storage_service_daemon._popen",
            _fake_popen,
        )
        sup._spawn_service()  # Step 2 -- builds the JVM env from self._creds

        assert captured["NX_DB_PASS"] == "fresh-post-backfill-pass", (
            "_spawn_service() built the JVM env from a stale credentials "
            "snapshot -- a real post-upgrade credential rotation would "
            "silently spawn the new engine with the OLD value"
        )


class TestEnsurePgRunningCalledOnFreshStart:
    """nexus-hzhgl round 3 review Significant-2, positive case: with NO live
    lease, ``start()`` must reach ``_ensure_pg_running()`` (and so the
    backfill). The negative case (live lease -> NOT called) is already
    pinned by ``TestRdr175MvvSingleSupervisor::
    test_second_start_short_circuits_to_single_lease``; this test closes the
    other side so the lease short-circuit is proven to be the ONLY skip
    path, not merely one that happens to skip it in the cases already
    covered.
    """

    def test_no_live_lease_reaches_ensure_pg_running(
        self,
        config_dir: Path,
        clock: _FakeClock,
    ) -> None:
        from nexus.daemon.service_registry import ServiceRegistry

        scope = service_identity()
        assert (
            ServiceRegistry(
                dir=config_dir, tier="storage_service", clock=clock
            ).discover(scope)
            is None
        )

        sup = _make_supervisor(config_dir, clock)
        proc = _FakeProc(pid=51300)
        with (
            patch.object(sup, "_ensure_pg_running") as ensure_pg,
            patch.object(sup, "_spawn_service", return_value=(proc, 19800)),
            patch.object(sup, "_wait_for_service_ready"),
        ):
            sup.start()

        ensure_pg.assert_called_once()


class TestDeadOwnerLeaseHealedOnForegroundStart:
    """nexus-cd1k0.17: ``_start_locked`` (the FOREGROUND unit path — what a
    launchd/systemd-launched supervisor actually runs) lacked the
    dead-owner heal ``commands/daemon.ensure_storage_supervisor`` (the CLI
    client-spawn path) already had. A TTL-fresh lease whose
    ``supervisor_pid`` points at a genuinely dead process (a hard crash —
    OOM-kill, SIGKILL with no relinquish) must be reclaimed and fallen
    through to a fresh spawn, not honored as live: honoring it makes
    ``start()`` return without ever assigning ``self._proc``, so
    ``owns_process`` is False, ``exit_if_process_unowned`` exits the run
    loop with 0, and neither shipped unit's restart policy retries a
    successful exit — the stack stays down until the 15s TTL ages the
    dead lease out on its own.

    Real dead pid throughout (spawn + reap), not a patched probe: the
    zombie-vs-dead distinction is exactly what the shared primitive's
    ``pid_running`` (not ``pid_alive``) gets right, per nexus-o8dil.21.
    """

    def test_dead_owner_lease_is_reclaimed_and_start_falls_through(
        self,
        config_dir: Path,
        clock: _FakeClock,
    ) -> None:
        from nexus.daemon.service_registry import ServiceRegistry, ServiceSupervisor

        scope = service_identity()

        # A genuinely dead pid: spawn + reap.
        dead = subprocess.Popen([CHILD_PYTHON, "-c", "pass"])  # noqa: S603 — fixed argv, this interpreter
        dead.wait()
        dead_pid = dead.pid

        # Publish a fresh, supervised lease whose payload names the dead pid
        # as supervisor_pid (mirrors a hard-crashed supervisor's last-known
        # lease — nothing ever relinquished it).
        stale_registry = ServiceRegistry(
            dir=config_dir, tier="storage_service", clock=clock
        )
        stale_sup = ServiceSupervisor(
            stale_registry,
            scope,
            version="1.0.0",
            endpoint_provider=lambda: {
                "host": "127.0.0.1",
                "port": 1,
                "pid": dead_pid,
                "token": "t",
            },
            payload={"supervisor_pid": dead_pid},
        )
        stale_sup.publish_once()
        stale_bytes = (config_dir / f"storage_service_addr.{scope}").read_bytes()

        sup = _make_supervisor(config_dir, clock)
        proc = _FakeProc(pid=51400)
        with (
            patch.object(sup, "_ensure_pg_running") as ensure_pg,
            patch.object(sup, "_spawn_service", return_value=(proc, 19801)),
            patch.object(sup, "_wait_for_service_ready"),
        ):
            sup.start()

        (
            ensure_pg.assert_called_once(),
            (
                "a dead-owner lease must fall through to a fresh spawn, not "
                "short-circuit past _ensure_pg_running"
            ),
        )
        # A genuinely NEW lease was published (this supervisor's own), not
        # the stale dead-owner record left untouched.
        fresh_bytes = (config_dir / f"storage_service_addr.{scope}").read_bytes()
        assert fresh_bytes != stale_bytes, (
            "the stale dead-owner lease must have been relinquished and "
            "replaced by a fresh publish, not left in place"
        )
        fresh_record = ServiceRegistry(
            dir=config_dir, tier="storage_service", clock=clock
        ).discover(scope)
        assert fresh_record is not None
        assert fresh_record.owner_token == sup._supervisor.owner_token


class TestNativeStartHasNoSchemaSkewGate:
    """RDR-161: the JVM-only schema-skew gate (nexus-pebfx.4) is expunged with
    the legacy launch path. A native start goes PG -> spawn with no skew probe;
    the gate helper must not be invoked."""

    def test_native_start_skips_skew_gate(
        self,
        config_dir: Path,
        clock: _FakeClock,
    ) -> None:
        # The gate helper is expunged entirely; a native start reaches spawn.
        import nexus.daemon.binary_lifecycle as bl

        assert not hasattr(bl, "check_schema_skew")

        sup = _make_supervisor(config_dir, clock)
        proc = _FakeProc(pid=51000)
        with (
            patch.object(sup, "_ensure_pg_running"),
            patch.object(sup, "_spawn_service", return_value=(proc, 19500)) as spawn,
            patch.object(sup, "_wait_for_service_ready"),
        ):
            payload = sup.start()
        spawn.assert_called_once()
        assert payload["port"] == 19500


# ---------------------------------------------------------------------------
# RDR-175: minimal supervise loop — start + heartbeat + die-non-zero.
# OS init (RDR-174 units) is the single process watchdog; no in-process respawn.
# ---------------------------------------------------------------------------


class _ScriptedSupervisor:
    """run-loop double for ``_supervise_until_stopped``: heartbeat_once pops
    scripted (service_running, pg_ok) tuples; every lifecycle call is recorded
    in ``calls`` so ordering assertions are exact. Note: there is no ``_respawn``
    on the double — RDR-175 retired it; if the loop ever called it this double
    would raise AttributeError, which is the desired regression tripwire."""

    def __init__(
        self,
        beats: list[tuple[bool, bool]],
        stop_requested,
        *,
        ensure_pg_raises: Exception | None = None,
        owns_process: bool = True,
        fence_after_beats: int | None = None,
    ) -> None:
        self._beats = list(beats)
        self._stop = stop_requested
        self._ensure_pg_raises = ensure_pg_raises
        self.owns_process = owns_process
        self.calls: list[str] = []
        self.heartbeat_calls = 0
        # nexus-cd1k0.2: matches the real StorageServiceSupervisor.fenced
        # property the run loop now checks every tick via fenced_exit_code.
        # Defaults False so every pre-existing scripted test (none of which
        # touch fencing) is unaffected.
        self.fenced = False
        self._fence_after_beats = fence_after_beats
        self._scope = "test-scope"  # read by the loop's fenced-exit log line

    def start(self, *, stop_requested=None) -> None:
        self.calls.append("start")

    def heartbeat_once(self) -> tuple[bool, bool]:
        self.heartbeat_calls += 1
        if not self._beats:
            # Script exhausted: end the loop instead of inventing beats.
            self._stop.set()
            return True, True
        beat = self._beats.pop(0)
        if (
            self._fence_after_beats is not None
            and self.heartbeat_calls >= self._fence_after_beats
        ):
            # Mirrors heartbeat_tick() discovering StaleOwnerError on THIS
            # tick and setting .fenced synchronously, before the run loop's
            # next check.
            self.fenced = True
        elif not self._beats:
            self._stop.set()  # last scripted beat — loop exits after handling
        return beat

    def _ensure_pg_running(self) -> None:
        self.calls.append("ensure_pg")
        if self._ensure_pg_raises is not None:
            raise self._ensure_pg_raises

    def stop(self) -> None:
        self.calls.append("stop")


class TestMinimalSuperviseLoop:
    """RDR-175: the supervise loop is start + heartbeat + die-non-zero. On any
    falsey ``service_running`` beat (process death OR stuck-process threshold)
    the supervisor EXITS non-zero so the OS watchdog restarts the whole
    process — there is NO in-process respawn. The lone in-place recovery is the
    ``(True, False)`` PG-only arm, which restarts PG without bouncing the JVM."""

    def _run(self, sup_factory):
        import threading

        from nexus.daemon import storage_service_daemon as ssd

        stop = threading.Event()
        sup = sup_factory(stop)
        with patch.object(ssd, "DEFAULT_HEARTBEAT_INTERVAL", 0.0):
            code = ssd._supervise_until_stopped(sup, stop, lambda: None)
        return sup, code

    def test_service_and_pg_down_exits_3_for_os_restart(self) -> None:
        """(False, False): service dead — exit 3. The supervisor does NOT
        attempt an in-process PG restart or respawn; the OS restart re-runs
        start() (which brings PG back up via _ensure_pg_running)."""
        sup, code = self._run(lambda stop: _ScriptedSupervisor([(False, False)], stop))
        assert code == 3, "service-unrecoverable is the exit-3 OS-restart contract"
        assert "ensure_pg" not in sup.calls, (
            "service death must NOT trigger an in-process PG restart; the OS "
            "restart re-runs start() which brings PG up"
        )
        assert sup.calls == ["start", "stop"], (
            f"loop must be start -> exit -> stop, no respawn; got {sup.calls}"
        )

    def test_service_down_pg_up_exits_3(self) -> None:
        """(False, True): stuck-process threshold (live PG probe) — exit 3, no
        in-process respawn."""
        sup, code = self._run(lambda stop: _ScriptedSupervisor([(False, True)], stop))
        assert code == 3, "service-unrecoverable is the exit-3 contract"
        assert "ensure_pg" not in sup.calls

    def test_pg_only_death_restarts_pg_without_exit(self) -> None:
        """(True, False): JVM alive, PG down — restart PG in place, NO exit.
        After the scripted beat the loop exits cleanly (code 0)."""
        sup, code = self._run(lambda stop: _ScriptedSupervisor([(True, False)], stop))
        assert code == 0, "PG-only death must NOT exit the supervisor"
        assert sup.calls.count("ensure_pg") == 1, (
            "the (True, False) arm restarts PG directly without bouncing Java"
        )

    def test_pg_only_restart_failure_exits_4(self) -> None:
        """(True, False) with an unrecoverable PG — exit 4."""
        sup, code = self._run(
            lambda stop: _ScriptedSupervisor(
                [(True, False)],
                stop,
                ensure_pg_raises=StorageServiceStartError("pg_ctl failed"),
            )
        )
        assert code == 4, "PG-unrecoverable is the exit-4 contract"
        assert "ensure_pg" in sup.calls, "exit 4 must come FROM the PG attempt"

    def test_healthy_beats_sleep_then_exit_on_stop(self) -> None:
        """(True, True) beats keep the loop alive (no exit, no PG churn) until
        stop is requested, then exit 0."""
        sup, code = self._run(
            lambda stop: _ScriptedSupervisor([(True, True), (True, True)], stop)
        )
        assert code == 0
        assert "ensure_pg" not in sup.calls
        assert sup.calls == ["start", "stop"]

    def test_not_owning_process_exits_0_without_entering_heartbeat_loop(
        self,
    ) -> None:
        """GH #1369: when start() short-circuits on an existing, healthy lease
        (another supervisor owns the service), owns_process is False and this
        supervisor has nothing to heartbeat — it must exit 0 immediately
        without ever calling heartbeat_once(). Before this fix, the loop
        called heartbeat_once() regardless; the real (non-scripted)
        heartbeat_once() reads self._proc is None (never assigned by the
        short-circuit branch) as "process died" and forced exit(3), causing a
        launchd respawn loop + port churn against a perfectly healthy service.
        No beats are scripted here on purpose: any call to heartbeat_once()
        would raise on the empty-list pop path being exercised incorrectly,
        making an accidental heartbeat call visible immediately."""
        sup, code = self._run(
            lambda stop: _ScriptedSupervisor([], stop, owns_process=False)
        )
        assert code == 0, "not owning the process must exit 0, not 3"
        assert sup.heartbeat_calls == 0, (
            "a supervisor with nothing to own must never call heartbeat_once()"
        )
        assert sup.calls == ["start", "stop"]

    def test_fenced_owner_exits_0_within_one_tick_even_when_healthy(
        self,
    ) -> None:
        """nexus-cd1k0.2: a fenced-but-otherwise-healthy (True, True) beat
        must not fall through to time.sleep() forever. Before this fix the
        loop only ever checked service_running/pg_ok — fencing was logged
        (heartbeat_once's own internal warning) and then completely
        ignored by the loop, so a fenced owner heartbeated a lease it no
        longer held while its own engine kept running beside the
        successor's."""
        sup, code = self._run(
            lambda stop: _ScriptedSupervisor(
                # Three healthy beats scripted; fencing on tick 1 must stop
                # the loop before ticks 2/3 are ever reached.
                [(True, True), (True, True), (True, True)],
                stop,
                fence_after_beats=1,
            )
        )
        assert code == 0, (
            "a fenced stand-down must be a CLEAN exit (0), not a failure — "
            "a non-zero exit would trip the OS unit into a doomed rematch "
            "against the owner that already won the race"
        )
        assert sup.heartbeat_calls == 1, (
            "the loop must stop on the SAME tick fencing was discovered, "
            f"not keep heartbeating; got {sup.heartbeat_calls} calls"
        )
        assert sup.calls == ["start", "stop"], (
            "stop() must still run through the shared loop tail so the "
            f"fenced owner's own engine is torn down; got {sup.calls}"
        )


# ---------------------------------------------------------------------------
# nexus-qk6p6: the exit-reason readers
# ---------------------------------------------------------------------------
class TestExitReasonReaders:
    """``last_engine_error_line`` and ``last_supervisor_error_line`` read what a
    child log gained since a pre-spawn size mark."""

    _ERR = (
        "2026-10-11 02:10:03,114 ERROR [main] d.n.service.Main - "
        'event=pg_session_env_invalid error="X must be in 60..3600, got: 10"'
    )

    def test_a_rotated_log_is_read_from_its_start(self, tmp_path: Path) -> None:
        """The log is size-rotated at open, so the pre-spawn mark can be past
        the end of the fresh file. That is this boot's whole output, not none."""
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        log.write_text(self._ERR + "\n", encoding="utf-8")
        reason = ssd.last_engine_error_line(log, 50_000_000)
        assert reason is not None and "must be in 60..3600" in reason

    def test_crlf_line_ends_and_stack_frames(self, tmp_path: Path) -> None:
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        log.write_bytes(
            (self._ERR + "\r\n\tat dev.nexus.service.Main.main(Main.java:166)\r\n"
             "\t... 3 more\r\n").encode()
        )
        assert ssd.last_engine_error_line(log, 0) == self._ERR

    def test_no_error_line_falls_back_to_the_last_output_that_is_not_a_frame(
        self, tmp_path: Path
    ) -> None:
        """A crash outside logback (bad argv, an uncaught exception) has no
        ERROR line; the root ``Caused by:`` is the reason, its frames are not."""
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_jar.log"
        log.write_text(
            'Exception in thread "main" java.lang.ExceptionInInitializerError\n'
            "\tat dev.nexus.service.Main.main(Main.java:1)\n"
            "Caused by: java.lang.IllegalStateException: no PG_PORT\n"
            "\tat dev.nexus.service.db.PgSession.<clinit>(PgSession.java:9)\n"
            "\t... 1 more\n", encoding="utf-8"
        )
        assert (
            ssd.last_engine_error_line(log, 0)
            == "Caused by: java.lang.IllegalStateException: no PG_PORT"
        )

    def test_crash_output_after_an_error_line_is_reported_with_it(
        self, tmp_path: Path
    ) -> None:
        """An ERROR logged earlier in the boot must not hide the fatal output
        that followed it; a later logback line at another level is not that."""
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        log.write_text(
            self._ERR + "\n"
            "2026-10-11 02:10:04,000 INFO  [main] d.n.service.Main - retrying\n", encoding="utf-8"
        )
        assert ssd.last_engine_error_line(log, 0) == self._ERR
        # The ERROR line's own trace, ending in a cause that repeats its
        # message, is not a second reason.
        with log.open("a", encoding="utf-8") as fh:
            fh.write(
                "java.lang.ExceptionInInitializerError\n"
                "\tat dev.nexus.service.Main.main(Main.java:1)\n"
                "Caused by: java.lang.IllegalArgumentException: "
                "X must be in 60..3600, got: 10\n"
                "\t... 2 more\n"
            )
        assert ssd.last_engine_error_line(log, 0) == self._ERR
        with log.open("a", encoding="utf-8") as fh:
            fh.write("Fatal error: java.lang.OutOfMemoryError: Java heap space\n")
        reason = ssd.last_engine_error_line(log, 0)
        assert reason is not None
        assert reason.startswith(self._ERR)
        assert reason.endswith("last output: Fatal error: java.lang.OutOfMemoryError: Java heap space")

    def test_nothing_new_and_missing_files_read_as_no_reason(self, tmp_path: Path) -> None:
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        assert ssd.last_engine_error_line(log, 0) is None
        log.write_text(self._ERR + "\n", encoding="utf-8")
        assert ssd.last_engine_error_line(log, log.stat().st_size) is None
        assert ssd.last_supervisor_error_line(tmp_path / "absent.log", 0) is None

    def test_a_signal_death_with_only_info_lines_has_no_reason(self, tmp_path: Path) -> None:
        """nexus-pmq9y: an engine killed by a signal during start logs no ERROR,
        and its last line is a logback INFO line (pci_builders_terminated in the
        7.77.1 shakeout). That line is not why it died: no reason, so the caller
        says neither process left one. Output outside logback still counts."""
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        log.write_text(
            "2026-10-11 02:10:03,000 WARN  [main] d.n.service.Main - slow start\n"
            "2026-10-11 02:10:04,000 INFO  [pci] d.n.service.Pci - event=pci_builders_terminated\n",
            encoding="utf-8",
        )
        assert ssd.last_engine_error_line(log, 0) is None
        with log.open("a", encoding="utf-8") as fh:
            fh.write("Unrecognized option: --bogus\n")
        assert ssd.last_engine_error_line(log, 0) == "Unrecognized option: --bogus"

    # ── nexus-bivz3.25: the root cause under a schema-migration ERROR line ──

    def test_root_cause_of_the_real_rdr231_halt_is_the_raise_not_a_frame(
        self, tmp_path: Path
    ) -> None:
        """On the rehearsal's real log, ``last_engine_error_line`` picks the
        logback ERROR (``Liquibase migration failed``) plus the PostgreSQL
        ``Where:`` continuation, neither of which is what the operator must do.
        ``last_engine_root_cause`` is the last ``Caused by:`` of that ERROR's
        trace, with the exception class and the driver's ``ERROR: `` stripped."""
        from nexus.daemon import storage_service_daemon as ssd
        from tests._rdr231_halt import NATIVE_LOG_EXCERPT, RAISE_START, RAISE_URL

        log = tmp_path / "storage_service_native.log"
        log.write_text(NATIVE_LOG_EXCERPT, encoding="utf-8")

        cause = ssd.last_engine_root_cause(log, 0)

        assert cause is not None
        assert cause.startswith(RAISE_START)
        assert cause.endswith(RAISE_URL)
        assert "Caused by" not in cause and "PSQLException" not in cause

    def test_root_cause_is_none_without_an_error_line_or_a_caused_by(self, tmp_path: Path) -> None:
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        assert ssd.last_engine_root_cause(log, 0) is None
        log.write_text(self._ERR + "\n\tat dev.nexus.service.Main.main(Main.java:1)\n", encoding="utf-8")
        assert ssd.last_engine_root_cause(log, 0) is None, "an ERROR with no Caused by has no root cause"
        with log.open("a", encoding="utf-8") as fh:
            fh.write("2026-10-11 02:10:04,000 INFO  [main] d.n.service.Main - retry\n")
            fh.write("Caused by: java.lang.IllegalStateException: belongs to no ERROR trace\n")
        assert ssd.last_engine_root_cause(log, 0) is None, "a Caused by after a later INFO line is not the ERROR's trace"

    _MIG = (
        "2026-10-11 02:10:03,114 ERROR [main] dev.nexus.service.Main - "
        'event=schema_migration_failed error="Liquibase migration failed"'
    )

    def test_root_cause_respects_the_mark_and_redacts(self, tmp_path: Path) -> None:
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        log.write_text(
            self._MIG + "\nCaused by: java.lang.IllegalStateException: an earlier boot\n", encoding="utf-8"
        )
        mark = log.stat().st_size
        assert ssd.last_engine_root_cause(log, mark) is None
        with log.open("a", encoding="utf-8") as fh:
            fh.write(self._MIG + "\n")
            fh.write("Caused by: org.postgresql.util.PSQLException: ERROR: connection refused password=hunter2 host=x\n")
        cause = ssd.last_engine_root_cause(log, mark)
        assert cause is not None and cause.startswith("connection refused")
        assert "hunter2" not in cause

    def test_root_cause_ignores_a_forged_failed_marker(self, tmp_path: Path) -> None:
        """RDR-167, nexus-dngtz.1.11: the marker inside a client value of another logger's ERROR line, or after
        other message text in Main's, is not the migration failure and lends its trace no root cause."""
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        log.write_text(
            "2026-10-11 02:10:03,114 ERROR [HTTP-Dispatcher] dev.nexus.service.http.AuthFilter "
            '[cid=nxe-0 tenant=t session=s] - event=request_failed path="/v1/event=schema_migration_failed"\n'
            "Caused by: java.lang.IllegalStateException: forged cause one\n"
            "2026-10-11 02:10:04,114 ERROR [main] dev.nexus.service.Main - event=other event=schema_migration_failed\n"
            "Caused by: java.lang.IllegalStateException: forged cause two\n",
            encoding="utf-8",
        )
        assert ssd.last_engine_root_cause(log, 0) is None
        with log.open("a", encoding="utf-8") as fh:
            fh.write(self._MIG + "\nCaused by: org.postgresql.util.PSQLException: ERROR: the real cause\n")
        assert ssd.last_engine_root_cause(log, 0) == "the real cause"

    def test_root_cause_ignores_a_later_unrelated_error(self, tmp_path: Path) -> None:
        """nexus-bivz3.25 confirmation round: a later ERROR that is not the
        migration failure must not lend its cause to the migration's line."""
        from nexus.daemon import storage_service_daemon as ssd
        from tests._rdr231_halt import NATIVE_LOG_EXCERPT, RAISE_START

        log = tmp_path / "storage_service_native.log"
        log.write_text(
            NATIVE_LOG_EXCERPT.rstrip("\n") + "\n" + self._ERR + "\n"
            "Caused by: java.io.IOException: disk full\n",
            encoding="utf-8",
        )
        cause = ssd.last_engine_root_cause(log, 0)
        assert cause is not None and cause.startswith(RAISE_START)
        assert "disk full" not in cause

    def test_root_cause_needs_a_migration_failure_line(self, tmp_path: Path) -> None:
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        log.write_text(self._ERR + "\nCaused by: java.io.IOException: disk full\n", encoding="utf-8")
        assert ssd.last_engine_root_cause(log, 0) is None

    _INFO ="2026-10-11 02:10:04,000 INFO  [main] d.n.service.Main - shutdown complete"

    def test_boot_failure_reason_reports_only_a_final_error(self, tmp_path: Path) -> None:
        """nexus-pbway: ``nx doctor`` finds the engine down some time later. The log's end must be the error
        (with its trace), not an old ERROR followed by a clean stop."""
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        log.write_text(self._ERR + "\n\tat dev.nexus.service.Main.main(Main.java:166)\n", encoding="utf-8")
        assert ssd.engine_boot_failure_reason(log) == self._ERR
        log.write_text(self._ERR + "\n" + self._INFO + "\n", encoding="utf-8")
        assert ssd.engine_boot_failure_reason(log) is None, "an old ERROR before a clean stop"
        log.write_text(self._ERR + "\n" + self._INFO + "\nShutting down...\n", encoding="utf-8")
        assert ssd.engine_boot_failure_reason(log) is None, "a plain-text tail is no reason"
        log.write_text(self._INFO + "\n" + self._ERR + "\nCaused by: java.io.IOException: disk\n", encoding="utf-8")
        reason = ssd.engine_boot_failure_reason(log)
        assert reason is not None and reason.startswith(self._ERR) and "java.io.IOException: disk" in reason

    def test_boot_failure_reason_reads_a_fatal_line_outside_the_logback_format(self, tmp_path: Path) -> None:
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        log.write_text(
            self._INFO + '\nException in thread "main" java.lang.IllegalStateException: no pg\n'
            "\tat dev.nexus.service.Main.main(Main.java:9)\n",
            encoding="utf-8",
        )
        assert ssd.engine_boot_failure_reason(log) == 'Exception in thread "main" java.lang.IllegalStateException: no pg'
        log.write_text('Exception in thread "main" java.lang.Error: x\nShutting down...\n', encoding="utf-8")
        assert ssd.engine_boot_failure_reason(log) == 'Exception in thread "main" java.lang.Error: x'
        log.write_text("Shutting down...\n", encoding="utf-8")
        assert ssd.engine_boot_failure_reason(log) is None
        assert ssd.engine_boot_failure_reason(tmp_path / "absent.log") is None

    def test_engine_exit_reason_picks_the_log_that_grew(self, tmp_path: Path) -> None:
        """A jar launch writes storage_service_jar.log; a native log left by an
        earlier install did not change and is not the source."""
        from nexus.daemon import storage_service_daemon as ssd

        logs = tmp_path / "logs"
        logs.mkdir()
        (logs / "storage_service_native.log").write_text(self._ERR + " OLD\n", encoding="utf-8")
        marks = ssd.engine_log_marks(tmp_path)
        assert ssd.engine_exit_reason(marks) is None
        (logs / "storage_service_jar.log").write_text(self._ERR + "\n", encoding="utf-8")
        found = ssd.engine_exit_reason(marks)
        assert found == (logs / "storage_service_jar.log", self._ERR)


def test_replace_quiesce_start_service_imports_the_launcher(tmp_path: Path) -> None:
    """``default_ops(...).start_service`` imported ``ensure_storage_supervisor``
    from ``storage_service_daemon``, where it has never been defined, so the
    real restart after a quiesced replace raised ImportError (found reviewing
    nexus-qk6p6; every test injected its own ``QuiesceOps``)."""
    import nexus.commands.daemon as daemon_mod
    from nexus.daemon import replace_quiesce

    with patch.object(daemon_mod, "ensure_storage_supervisor") as ensure:
        replace_quiesce.default_ops(tmp_path).start_service()
    ensure.assert_called_once_with(tmp_path)


# ---------------------------------------------------------------------------
# nexus-dngtz.1.5: the engine log line now carries [cid= tenant= session=]
# ---------------------------------------------------------------------------
class TestRequestScopedEngineLogFormat:
    """RDR-167 Step 3: ``logback.xml`` prints ``[cid=.. tenant=.. session=..]`` between the logger name
    and `` - ``. The readers anchor on the line's front (``_ENGINE_LOGBACK_LINE``, ``_ENGINE_ERROR_LINE``)
    and on message text, so the block must change nothing they read. The Java side pins the pattern against
    the shipped logback.xml (``AuthFilterCorrelationTest``); these pin the readers against the new shape."""

    _BARE_ERR = (
        "2026-11-17 02:10:03,114 ERROR [main] dev.nexus.service.Main [cid=- tenant=- session=-] - "
        'event=pg_session_env_invalid error="X must be in 60..3600, got: 10"'
    )
    _REQUEST_ERR = (
        "2026-11-17 02:10:05,200 ERROR [HTTP-Dispatcher] dev.nexus.service.http.VectorHandler "
        "[cid=nxe-0123456789abcdef0123456789abcdef tenant=tenant-a session=session-a1] - "
        "event=vector_write_failed collection=docs__x"
    )
    _BARE_INFO = (
        "2026-11-17 02:10:06,000 INFO  [main] dev.nexus.service.Main [cid=- tenant=- session=-] - shutdown complete"
    )
    _MIG = (
        "2026-11-17 02:10:03,114 ERROR [main] dev.nexus.service.Main [cid=- tenant=- session=-] - "
        'event=schema_migration_failed error="Liquibase migration failed"'
    )

    def test_the_front_anchored_regexes_match_the_new_lines_as_they_matched_the_old(self) -> None:
        from nexus.daemon import storage_service_daemon as ssd

        for line in (self._BARE_ERR, self._REQUEST_ERR, self._BARE_INFO):
            assert ssd._ENGINE_LOGBACK_LINE.match(line), line
        assert ssd._ENGINE_ERROR_LINE.match(self._BARE_ERR)
        assert ssd._ENGINE_ERROR_LINE.match(self._REQUEST_ERR)
        assert not ssd._ENGINE_ERROR_LINE.match(self._BARE_INFO), "an INFO line is not an ERROR line"
        # the old shape, unchanged
        assert ssd._ENGINE_ERROR_LINE.match("2026-10-11 02:10:03,114 ERROR [main] d.n.service.Main - x")

    def test_last_engine_error_line_returns_the_whole_new_format_line(self, tmp_path: Path) -> None:
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        log.write_text(
            self._INFO_BEFORE + "\n" + self._BARE_ERR + "\n\tat dev.nexus.service.Main.main(Main.java:166)\n",
            encoding="utf-8",
        )
        assert ssd.last_engine_error_line(log, 0) == self._BARE_ERR
        log.write_text(self._BARE_ERR + "\n" + self._REQUEST_ERR + "\n", encoding="utf-8")
        assert ssd.last_engine_error_line(log, 0) == self._REQUEST_ERR

    _INFO_BEFORE = "2026-11-17 02:10:02,000 INFO  [main] dev.nexus.service.Main [cid=- tenant=- session=-] - boot"

    def test_boot_failure_reason_follows_the_final_new_format_line(self, tmp_path: Path) -> None:
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        log.write_text(self._BARE_ERR + "\n\tat dev.nexus.service.Main.main(Main.java:166)\n", encoding="utf-8")
        assert ssd.engine_boot_failure_reason(log) == self._BARE_ERR
        log.write_text(self._BARE_ERR + "\n" + self._BARE_INFO + "\n", encoding="utf-8")
        assert ssd.engine_boot_failure_reason(log) is None, "an old ERROR before a clean stop"

    def test_root_cause_reads_under_a_new_format_migration_failure_line(self, tmp_path: Path) -> None:
        from nexus.daemon import storage_service_daemon as ssd

        log = tmp_path / "storage_service_native.log"
        log.write_text(
            self._MIG + "\nCaused by: org.postgresql.util.PSQLException: ERROR: run the repair first\n"
            + self._BARE_INFO + "\nCaused by: java.io.IOException: after the trace ended\n",
            encoding="utf-8",
        )
        assert ssd.last_engine_root_cause(log, 0) == "run the repair first"


# ---------------------------------------------------------------------------
# nexus-qke1e: ensure_storage_supervisor — the single persistent-start path
# ---------------------------------------------------------------------------
class TestEnsureStorageSupervisor:
    """nexus-qke1e: nx init --service AND nx daemon service start both route
    through ensure_storage_supervisor, which guarantees a PERSISTENT supervisor
    owns the lease (never a transient unsupervised lease that ages out by TTL)."""

    def _publish_fresh_lease(self, config_dir: Path, port: int = 18091) -> None:
        import time as _time

        sup = _make_supervisor(config_dir, lambda: _time.time(), supervised=True)
        sup._proc = _FakeProc(pid=42777)
        sup._service_port = port
        sup._publish(port)

    def test_live_lease_short_circuits_without_spawn(self, config_dir: Path) -> None:
        from nexus.commands import daemon as daemon_mod

        self._publish_fresh_lease(config_dir)
        # process_state stubbed alive-shaped: on a /proc-less box it shells out
        # to `ps` via the same stdlib subprocess symbol this test mocks
        # (nexus-o8dil.21). The lease's supervisor_pid IS this live test
        # process, so "S" is the faithful answer.
        with (
            patch("nexus.daemon.service_registry.process_state", return_value="S"),
            patch.object(daemon_mod, "_popen") as popen,
        ):
            rec = daemon_mod.ensure_storage_supervisor(config_dir)
        assert rec is not None
        popen.assert_not_called()  # idempotent: a live lease is never re-spawned

    def test_live_lease_raises_on_explicit_artifact_mismatch(
        self,
        config_dir: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """nexus-4e96a mismatch arm, THE load-bearing layer: this is the
        branch that returns the live lease without ever spawning a
        subprocess (so storage_service_daemon.py's own _start_locked copy of
        the check is never even reached). An explicit NEXUS_SERVICE_BIN
        request differing from the lease's published artifact must raise,
        with no spawn attempt — sibling of
        test_live_lease_short_circuits_without_spawn."""
        from nexus.commands import daemon as daemon_mod
        from nexus.daemon.storage_service_daemon import StorageServiceStartError

        self._publish_fresh_lease(config_dir)  # artifact="/fake/nexus-service"

        other_binary = tmp_path / "different-nexus-service"
        other_binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        other_binary.chmod(0o755)
        monkeypatch.setenv("NEXUS_SERVICE_BIN", str(other_binary))
        monkeypatch.delenv("NEXUS_SERVICE_JAR", raising=False)

        with (
            patch("nexus.daemon.service_registry.process_state", return_value="S"),
            patch.object(daemon_mod, "_popen") as popen,
        ):
            with pytest.raises(StorageServiceStartError, match="DIFFERENT artifact"):
                daemon_mod.ensure_storage_supervisor(config_dir)
        popen.assert_not_called()

    def test_live_lease_unknown_artifact_allows_with_warning(
        self,
        config_dir: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A lease published before this fix carries no 'artifact' key at
        all. Per the design's degrade contract, an explicit request against
        such a lease must ALLOW (+ warn), never raise — a one-release
        window, distinct from the genuine-mismatch arm above."""
        import time as _time

        from nexus.commands import daemon as daemon_mod
        from nexus.daemon.service_registry import ServiceRegistry, ServiceSupervisor

        registry = ServiceRegistry(
            dir=config_dir, tier="storage_service", clock=_time.time
        )
        scope = service_identity()
        pre_fix_supervisor = ServiceSupervisor(
            registry,
            scope,
            version="0.0.0",
            endpoint_provider=lambda: {
                "host": "127.0.0.1",
                "port": 18099,
                "pid": 424242,
                "token": "tok",
                # deliberately NO "artifact" / "launch_kind" keys.
            },
            payload={"supervisor_pid": os.getpid()},  # alive: this test process
        )
        pre_fix_supervisor.publish_once()

        other_binary = tmp_path / "different-nexus-service"
        other_binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        other_binary.chmod(0o755)
        monkeypatch.setenv("NEXUS_SERVICE_BIN", str(other_binary))
        monkeypatch.delenv("NEXUS_SERVICE_JAR", raising=False)

        with (
            patch("nexus.daemon.service_registry.process_state", return_value="S"),
            patch.object(daemon_mod, "_popen") as popen,
        ):
            rec = daemon_mod.ensure_storage_supervisor(config_dir)
        popen.assert_not_called()
        assert rec is not None and rec.endpoint.get("port") == 18099

    def test_spawns_supervisor_when_no_lease(self, config_dir: Path) -> None:
        from nexus.commands import daemon as daemon_mod
        from nexus.daemon.service_registry import ServiceRegistry

        scope = service_identity()
        assert (
            ServiceRegistry(dir=config_dir, tier="storage_service").discover(scope)
            is None
        )

        def _popen_publishes(*_a, **_k):
            # The detached --foreground supervisor would publish the lease; model
            # that so the wait loop resolves.
            self._publish_fresh_lease(config_dir, port=18092)
            return MagicMock()

        with (
            patch.object(daemon_mod, "_resolve_nx_bin", return_value=["nx"]),
            patch.object(daemon_mod, "_popen", side_effect=_popen_publishes) as popen,
        ):
            rec = daemon_mod.ensure_storage_supervisor(config_dir)
        popen.assert_called_once()
        assert rec is not None and rec.endpoint.get("port") == 18092

    def test_timeout_raises_loud(self, config_dir: Path, monkeypatch) -> None:
        import nexus.commands.daemon as daemon_mod
        from nexus.daemon.storage_service_daemon import StorageServiceStartError

        # A Popen that never publishes; advance the monotonic clock past the 60s
        # deadline on the second read (first read sets the deadline, second is
        # already past it) so the wait loop exits without a real 60s spin.
        ticks = iter([0.0, 10_000.0, 10_000.0])
        module_time(monkeypatch, daemon_mod).monotonic = lambda: next(ticks)
        module_time(monkeypatch, daemon_mod).sleep = lambda _s: None
        # The supervisor stays alive (poll() is None) the whole time, so this is
        # the timeout arm, not the supervisor-exited arm (nexus-qk6p6).
        with (
            patch.object(daemon_mod, "_resolve_nx_bin", return_value=["nx"]),
            patch.object(daemon_mod, "_popen", return_value=_FakeProc(pid=42790)),
        ):
            with pytest.raises(StorageServiceStartError) as exc_info:
                daemon_mod.ensure_storage_supervisor(config_dir)
        msg = str(exc_info.value)
        assert "did not become ready within 60s" in msg
        # The engine's own output is in a different file from the supervisor's.
        assert str(config_dir / "logs" / "storage_service_native.log") in msg
        assert str(config_dir / "logs" / "storage_service.log") in msg

    _ENGINE_ERROR = (
        "2026-10-11 02:10:03,114 ERROR [main] d.n.service.Main - "
        'event=pg_session_env_invalid error="NX_SEARCH_PCI_SWEEP_SECONDS=10 '
        'must be in 60..3600"'
    )

    def _no_wait(self, monkeypatch, daemon_mod) -> list[float]:
        """Fail the test if the wait loop keeps sleeping: a supervisor that is
        already dead must be noticed without waiting."""
        sleeps: list[float] = []

        def _sleep(seconds: float) -> None:
            sleeps.append(seconds)
            raise AssertionError(
                "ensure_storage_supervisor waited on a supervisor that had exited"
            )

        module_time(monkeypatch, daemon_mod).sleep = _sleep
        return sleeps

    def test_supervisor_exit_fails_at_once_with_the_engine_reason(
        self, config_dir: Path, monkeypatch
    ) -> None:
        """nexus-qk6p6: an engine that refuses to start (an out-of-range env
        value) exits in a second and takes the supervisor with it. The start
        command must report that when it happens, with the engine's own ERROR
        line and the log that holds it, not wait out the 60 s lease poll and
        point at the supervisor log."""
        import nexus.commands.daemon as daemon_mod
        from nexus.daemon.storage_service_daemon import StorageServiceStartError

        logs = config_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        native_log = logs / "storage_service_native.log"
        # An earlier boot's failure is already in the file: it is not this
        # start's reason and must not be reported as it.
        native_log.write_text(
            "2026-10-09 08:00:00,000 ERROR [main] d.n.service.Main - "
            'event=stale_reason_from_an_earlier_boot error="old"\n', encoding="utf-8"
        )

        def _popen_engine_refuses(*_a, **_k):
            with native_log.open("a", encoding="utf-8") as fh:
                fh.write("2026-10-11 02:10:02,900 INFO  [main] d.n.service.Main - boot\n")
                fh.write(self._ENGINE_ERROR + "\n")
                fh.write("java.lang.IllegalArgumentException: must be in 60..3600\n")
                fh.write("\tat dev.nexus.service.db.PgSession.<clinit>(PgSession.java:1)\n")
            return _FakeProc(pid=42791, returncode=1)

        sleeps = self._no_wait(monkeypatch, daemon_mod)
        with (
            patch.object(daemon_mod, "_resolve_nx_bin", return_value=["nx"]),
            patch.object(daemon_mod, "_popen", side_effect=_popen_engine_refuses),
        ):
            with pytest.raises(StorageServiceStartError) as exc_info:
                daemon_mod.ensure_storage_supervisor(config_dir)

        msg = str(exc_info.value)
        assert "exited with code 1" in msg
        assert "NX_SEARCH_PCI_SWEEP_SECONDS=10 must be in 60..3600" in msg
        assert str(native_log) in msg
        assert "stale_reason_from_an_earlier_boot" not in msg
        assert "PgSession.java" not in msg, "the stack trace is not the reason line"
        assert "within 60s" not in msg
        assert sleeps == []

    def test_supervisor_exit_with_no_engine_output_names_the_logs(
        self, config_dir: Path, monkeypatch
    ) -> None:
        """A supervisor that dies before the engine wrote anything (bad argv,
        import error) still fails at once and names where to look."""
        import nexus.commands.daemon as daemon_mod
        from nexus.daemon.storage_service_daemon import StorageServiceStartError

        sleeps = self._no_wait(monkeypatch, daemon_mod)
        with (
            patch.object(daemon_mod, "_resolve_nx_bin", return_value=["nx"]),
            patch.object(
                daemon_mod, "_popen", return_value=_FakeProc(pid=42792, returncode=1)
            ),
        ):
            with pytest.raises(StorageServiceStartError) as exc_info:
                daemon_mod.ensure_storage_supervisor(config_dir)

        msg = str(exc_info.value)
        assert "exited with code 1" in msg
        assert str(config_dir / "logs" / "storage_service.log") in msg
        assert str(config_dir / "logs" / "storage_service.crash.log") in msg
        assert sleeps == []

    # ── nexus-bivz3.25: a schema-migration halt carries the engine's own cause ──

    def test_schema_migration_halt_carries_the_raise_from_the_engine_log(
        self, config_dir: Path
    ) -> None:
        """The RDR-231 halt as the 2026-10-29 rehearsal left it. The supervisor's
        crash-log line names only ``Liquibase migration failed``; the RAISE that
        says what to do (and the runbook URL) is in the engine's native log, at the
        end of a Caused by chain. The start error must carry it, so every caller of
        ``nx daemon service start`` shows it."""
        from tests._rdr231_halt import RAISE_START, RAISE_URL, SUPERVISOR_LINE, failed_start_message

        msg = failed_start_message(config_dir)

        assert "exited with code 2" in msg
        assert "Schema migration failed on port 47055" in msg, "the supervisor's own line stays"
        assert RAISE_START in msg
        assert RAISE_URL in msg
        assert "PgStatement" not in msg and "Where: PL/pgSQL" not in msg, "frames and continuations are not the cause"
        assert "an_earlier_boot_error" not in msg, "an earlier boot's ERROR is not this start's"
        assert SUPERVISOR_LINE.removeprefix("Error: ") in msg

    def test_a_supervisor_error_that_is_not_a_migration_halt_gains_no_engine_cause(
        self, config_dir: Path, monkeypatch
    ) -> None:
        """The engine-log cause is attached for a schema-migration failure only: a
        supervisor that reports another failure (Postgres did not start) already
        said why, and an unrelated Caused by in the engine log must not be
        presented as the reason."""
        import nexus.commands.daemon as daemon_mod
        from nexus.daemon.storage_service_daemon import StorageServiceStartError
        from tests._rdr231_halt import NATIVE_LOG_EXCERPT, RAISE_START

        logs = config_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        native_log, crash_log = logs / "storage_service_native.log", logs / "storage_service.crash.log"

        def _popen(*_a, **_k):
            native_log.write_text(NATIVE_LOG_EXCERPT, encoding="utf-8")
            crash_log.write_text("Error: PostgreSQL did not start: port 41283 is in use\n", encoding="utf-8")
            return _FakeProc(pid=42793, returncode=2)

        self._no_wait(monkeypatch, daemon_mod)
        with (
            patch.object(daemon_mod, "_resolve_nx_bin", return_value=["nx"]),
            patch.object(daemon_mod, "_popen", side_effect=_popen),
        ):
            with pytest.raises(StorageServiceStartError) as exc_info:
                daemon_mod.ensure_storage_supervisor(config_dir)
        msg = str(exc_info.value)
        assert "PostgreSQL did not start: port 41283 is in use" in msg
        assert RAISE_START not in msg

    def test_supervisor_exit_reports_the_supervisors_own_error(
        self, config_dir: Path, monkeypatch
    ) -> None:
        """The supervisor's ``Error: ...`` line goes to its stderr, which the
        launcher points at the crash-channel log. That line is the reason for
        every start failure the supervisor reports, one with no engine output
        included (PostgreSQL did not start). An earlier start's line is not
        this one's, and a credential value in it is redacted."""
        import nexus.commands.daemon as daemon_mod
        from nexus.daemon.storage_service_daemon import StorageServiceStartError

        logs = config_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        crash_log = logs / "storage_service.crash.log"
        crash_log.write_text("Error: an earlier start's failure\n", encoding="utf-8")

        def _popen_supervisor_reports(*_a, **_k):
            with crash_log.open("a", encoding="utf-8") as fh:
                fh.write(
                    "Error: PostgreSQL did not start on port 15432 "
                    "(password=hunter2-not-a-real-one)\n"
                )
            return _FakeProc(pid=42794, returncode=2)

        self._no_wait(monkeypatch, daemon_mod)
        with (
            patch.object(daemon_mod, "_resolve_nx_bin", return_value=["nx"]),
            patch.object(daemon_mod, "_popen", side_effect=_popen_supervisor_reports),
        ):
            with pytest.raises(StorageServiceStartError) as exc_info:
                daemon_mod.ensure_storage_supervisor(config_dir)

        msg = str(exc_info.value)
        assert "exited with code 2" in msg
        assert "PostgreSQL did not start on port 15432" in msg
        assert "an earlier start's failure" not in msg
        assert "hunter2" not in msg and "[redacted]" in msg
        assert str(crash_log) in msg

    def test_a_live_supervisor_is_waited_on_until_it_publishes(
        self, config_dir: Path, monkeypatch
    ) -> None:
        """The exit check must not end the wait for a supervisor that is still
        starting: with the supervisor alive, the loop keeps polling and returns
        the lease when it appears (here on the third in-loop lookup)."""
        import nexus.commands.daemon as daemon_mod
        from nexus.db import service_endpoint

        sleeps: list[float] = []
        module_time(monkeypatch, daemon_mod).sleep = sleeps.append
        real_discover = service_endpoint.discover_storage_service_lease
        lookups: list[int] = []

        def _discover(registry, scope):
            lookups.append(1)
            if len(lookups) < 4:  # the pre-spawn lookup and two in-loop misses
                return None
            if len(lookups) == 4:
                self._publish_fresh_lease(config_dir, port=18094)
            return real_discover(registry, scope)

        with (
            patch("nexus.daemon.service_registry.process_state", return_value="S"),
            patch.object(daemon_mod, "_resolve_nx_bin", return_value=["nx"]),
            patch.object(daemon_mod, "_popen", return_value=_FakeProc(pid=42795)),
            patch.object(
                service_endpoint, "discover_storage_service_lease", side_effect=_discover
            ),
        ):
            rec = daemon_mod.ensure_storage_supervisor(config_dir)

        assert rec is not None and rec.endpoint.get("port") == 18094
        assert len(sleeps) == 2

    def test_supervisor_exit_after_publishing_returns_the_lease(
        self, config_dir: Path, monkeypatch
    ) -> None:
        """A supervisor that exits 0 because a healthy one already owns the
        lease (GH #1369) is not a failed start: the lease is there to return.
        The in-loop lookup misses and the one made after the exit is seen hits."""
        import nexus.commands.daemon as daemon_mod
        from nexus.db import service_endpoint

        self._no_wait(monkeypatch, daemon_mod)
        real_discover = service_endpoint.discover_storage_service_lease
        lookups: list[int] = []

        def _discover(registry, scope):
            lookups.append(1)
            if len(lookups) == 2:  # the in-loop lookup that precedes poll()
                return None
            if len(lookups) == 3:
                self._publish_fresh_lease(config_dir, port=18093)
            return real_discover(registry, scope)

        with (
            patch("nexus.daemon.service_registry.process_state", return_value="S"),
            patch.object(daemon_mod, "_resolve_nx_bin", return_value=["nx"]),
            patch.object(
                daemon_mod, "_popen", return_value=_FakeProc(pid=42793, returncode=0)
            ),
            patch.object(
                service_endpoint, "discover_storage_service_lease", side_effect=_discover
            ),
        ):
            rec = daemon_mod.ensure_storage_supervisor(config_dir)

        assert rec is not None and rec.endpoint.get("port") == 18093
        assert len(lookups) == 3

    def test_dead_supervisor_pid_relinquishes_and_respawns(
        self, config_dir: Path
    ) -> None:
        """RDR-175 heal-on-next-use: a hard-crashed supervisor (OOM-kill, no
        relinquish) can leave a still-fresh (TTL-live) lease whose
        ``supervisor_pid`` points at a dead process. The discover path must
        detect the dead pid, relinquish the stale lease, and re-spawn — rather
        than returning a dead endpoint for up to the lease TTL window."""
        from nexus.commands import daemon as daemon_mod
        from nexus.daemon.service_registry import ServiceRegistry

        # A fresh, supervised lease (payload carries supervisor_pid). Patch
        # the guard's probe False so it treats that supervisor as dead.
        # The probe is ``pid_running``, not ``pid_alive``, since
        # nexus-o8dil.21 — see the zombie sibling test below for why.
        self._publish_fresh_lease(config_dir, port=18093)
        scope = service_identity()
        assert (
            ServiceRegistry(dir=config_dir, tier="storage_service").discover(scope)
            is not None
        )

        def _popen_publishes(*_a, **_k):
            self._publish_fresh_lease(config_dir, port=18094)
            return MagicMock()

        # nexus-cd1k0.17: the dead-owner check moved into the shared primitive
        # (service_registry.reclaim_lease_if_dead_owner), which calls
        # service_registry.pid_running directly -- patching the storage-tier
        # re-export (ssd_mod._pid_is_running) no longer intercepts it.
        from nexus.daemon import service_registry as sr_mod

        with (
            patch.object(sr_mod, "pid_running", return_value=False),
            patch.object(daemon_mod, "_resolve_nx_bin", return_value=["nx"]),
            patch.object(daemon_mod, "_popen", side_effect=_popen_publishes) as popen,
        ):
            rec = daemon_mod.ensure_storage_supervisor(config_dir)

        popen.assert_called_once()  # dead lease must trigger a re-spawn
        assert rec is not None and rec.endpoint.get("port") == 18094

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="a real unreaped zombie (state Z) exists only on POSIX; on Windows a process that has "
        "exited is simply gone from the table, so there is no corpse for the liveness probe to mistake for a survivor",
    )
    def test_zombie_supervisor_pid_relinquishes_and_respawns(
        self, config_dir: Path
    ) -> None:
        """nexus-o8dil.21. Same heal, but with a REAL zombie and NO patched
        probe — which is the only way to prove the fix, since the whole
        defect is that the old probe could not tell a corpse from a
        supervisor.

        ``_pid_is_alive`` is ``os.kill(pid, 0)`` and succeeds indefinitely
        on a killed-but-unreaped process. When PID 1 is not a real init (a
        container whose PID 1 is a shell script; a CI runner), a
        hard-crashed supervisor stays exactly that — so this heal, which
        exists for the hard-crash case, never fired there: the fresh lease
        stayed, ``start`` short-circuited onto it, and the box served a
        dead supervisor's endpoint until the TTL ran out.

        RED-FIRST: against the pre-fix call site (``_pid_is_alive``) the
        guard sees "alive", no re-spawn happens, and ``popen`` is never
        called.
        """
        from nexus.commands import daemon as daemon_mod
        from nexus.daemon.service_registry import (
            ServiceRegistry,
            ServiceSupervisor,
        )

        proc = subprocess.Popen(  # noqa: S603 — fixed argv, this interpreter
            [sys.executable, "-c", "import time; time.sleep(120)"],
        )
        try:
            os.kill(proc.pid, signal.SIGKILL)
            settle(
                lambda: process_state(proc.pid) != "Z" and f"state {process_state(proc.pid)!r}", 30.0,
                interval=0.02, what="the fixture's zombie",
            )

            registry = ServiceRegistry(
                dir=config_dir,
                tier="storage_service",
                clock=time.time,
            )
            ServiceSupervisor(
                registry,
                service_identity(),
                version="0.0.0",
                endpoint_provider=lambda: {
                    "host": "127.0.0.1",
                    "port": 18096,
                    "pid": proc.pid,
                    "token": "tok",
                },
                payload={"supervisor_pid": proc.pid},
            ).publish_once()

            def _popen_publishes(*_a, **_k):
                self._publish_fresh_lease(config_dir, port=18097)
                return MagicMock()

            # Shadow daemon_mod's OWN `subprocess` reference rather than
            # patching the stdlib module's Popen attribute: process_state
            # legitimately shells out to `ps` on a /proc-less box, and a
            # global Popen mock would break that real probe — which is the
            # thing under test here (nexus-o8dil.21).
            popen = MagicMock(side_effect=_popen_publishes)
            with (
                patch.object(daemon_mod, "_resolve_nx_bin", return_value=["nx"]),
                patch.object(daemon_mod, "_popen", popen),
            ):
                rec = daemon_mod.ensure_storage_supervisor(config_dir)
        finally:
            with contextlib.suppress(
                ChildProcessError, OSError, subprocess.TimeoutExpired
            ):
                proc.wait(timeout=5)

        # A zombie supervisor is a CRASHED supervisor: its fresh lease must be
        # reclaimed and the stack re-spawned.
        popen.assert_called_once()
        assert rec is not None and rec.endpoint.get("port") == 18097

    def test_absent_supervisor_pid_trusts_ttl_freshness(self, config_dir: Path) -> None:
        """A lease WITHOUT a supervisor_pid (legacy/non-supervised) must fall
        through to the existing TTL-freshness short-circuit — no spurious
        re-spawn — even when the liveness probe would report dead."""
        import time as _time

        import nexus.daemon.storage_service_daemon as ssd_mod
        from nexus.commands import daemon as daemon_mod

        # Publish a NON-supervised lease: payload {} → supervisor_pid absent.
        sup = _make_supervisor(config_dir, lambda: _time.time(), supervised=False)
        sup._proc = _FakeProc(pid=42778)
        sup._service_port = 18095
        sup._publish(18095)

        with (
            patch.object(ssd_mod, "_pid_is_running", return_value=False),
            patch.object(daemon_mod, "_popen") as popen,
        ):
            rec = daemon_mod.ensure_storage_supervisor(config_dir)

        popen.assert_not_called()  # absent supervisor_pid → trust TTL, no re-spawn
        assert rec is not None and rec.endpoint.get("port") == 18095

    def test_short_circuit_marks_lease_evidence_out_of_band(
        self, config_dir: Path
    ) -> None:
        """nexus-jw44t: the live-lease short-circuit discovers the lease
        through this function's OWN ``ServiceRegistry`` instance, never
        through ``service_endpoint.discover_lease`` — so without the fix
        the process-wide evidence flag stays False despite a live lease in
        hand, and a resolution moments later (the ladder-converge /
        plan-seed steps `nx init --service` runs immediately after) gets
        no bounded-wait retry on a transient miss. RED-FIRST: fails before
        the fix (nothing marks the flag on this branch)."""
        from nexus.commands import daemon as daemon_mod
        from nexus.db import service_endpoint as se

        self._publish_fresh_lease(config_dir)
        assert se.has_ever_resolved_lease() is False  # sanity: autouse reset ran

        with (
            patch("nexus.daemon.service_registry.process_state", return_value="S"),
            patch.object(daemon_mod, "_popen") as popen,
        ):
            rec = daemon_mod.ensure_storage_supervisor(config_dir)

        popen.assert_not_called()  # the short-circuit branch under test
        assert rec is not None
        assert se.has_ever_resolved_lease() is True

    def test_spawn_and_discover_marks_lease_evidence_out_of_band(
        self, config_dir: Path
    ) -> None:
        """nexus-jw44t: the spawn-then-poll branch's own discover() call
        must also mark the evidence flag — the OTHER return site that
        bypasses ``service_endpoint.discover_lease``. RED-FIRST: fails
        before the fix."""
        from nexus.commands import daemon as daemon_mod
        from nexus.db import service_endpoint as se

        assert se.has_ever_resolved_lease() is False  # sanity: autouse reset ran

        def _popen_publishes(*_a, **_k):
            self._publish_fresh_lease(config_dir, port=18098)
            return MagicMock()

        with (
            patch.object(daemon_mod, "_resolve_nx_bin", return_value=["nx"]),
            patch.object(daemon_mod, "_popen", side_effect=_popen_publishes),
        ):
            rec = daemon_mod.ensure_storage_supervisor(config_dir)

        assert rec is not None and rec.endpoint.get("port") == 18098
        assert se.has_ever_resolved_lease() is True

    def test_spawn_argv_carries_config_dir_even_when_it_came_from_env(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """nexus-cd1k0.19 review round 2, finding 4: whatever combination of
        NEXUS_CONFIG_DIR / default resolved this call's config_dir, the
        spawned supervisor's argv must carry an EXPLICIT, RESOLVED-ABSOLUTE
        --config-dir -- never rely on the spawned process re-deriving its
        own config dir from an inherited environment. storage_service_stack_
        matcher's bare-start branch (decided by the environment check) exists
        only for units installed BEFORE this fix; a freshly spawned supervisor must never
        be flagless."""
        from nexus.commands import daemon as daemon_mod
        from nexus import config as _config

        env_scoped_dir = tmp_path / "env-scoped-nexus-config"
        env_scoped_dir.mkdir()
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(env_scoped_dir))
        resolved_config_dir = _config.nexus_config_dir()  # reads the env var just set
        assert resolved_config_dir == env_scoped_dir

        captured: dict[str, list[str]] = {}

        def _fake_popen(argv, **_kw):
            captured["argv"] = argv
            return MagicMock()

        with (
            patch.object(daemon_mod, "_resolve_nx_bin", return_value=["nx"]),
            patch.object(daemon_mod, "_popen", side_effect=_fake_popen),
            patch_time(daemon_mod, "monotonic", side_effect=[0.0, 100.0]),
        ):
            with pytest.raises(StorageServiceStartError):
                # No lease is ever published (the fake Popen does nothing
                # real) -- this call is only here to observe the spawn argv,
                # not to succeed.
                daemon_mod.ensure_storage_supervisor(resolved_config_dir)

        assert "--config-dir" in captured["argv"], captured["argv"]
        idx = captured["argv"].index("--config-dir")
        assert captured["argv"][idx + 1] == str(env_scoped_dir.resolve()), captured[
            "argv"
        ]


# ---------------------------------------------------------------------------
# nexus-lz3f2: lease-TTL margin + optional service heap bound
# ---------------------------------------------------------------------------
class TestLeaseTtlAndHeapBound:
    """nexus-lz3f2: the storage-service supervisor was OOM-killed at the boot
    memory peak (its lease then vanished silently). Two robustness fixes:
    (B) a 15s lease TTL so a transient heartbeat stall never false-expires a
    LIVE service's lease; (C) an optional -Xmx bound so memory-constrained hosts
    don't trip the OOM killer."""

    def test_lease_published_with_extended_ttl(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        import nexus.daemon.storage_service_daemon as ssd_mod
        from nexus.daemon.service_registry import ServiceRegistry

        sup = _make_supervisor(config_dir, clock, supervised=True)
        sup._proc = _FakeProc(pid=49001)
        sup._service_port = 18077
        sup._publish(18077)

        # discover() judges freshness from the RECORD's ttl, not this registry's
        # ttl arg — so a default-ttl registry still reads the 15s stamped at publish.
        registry = ServiceRegistry(dir=config_dir, tier="storage_service", clock=clock)
        rec = registry.discover(service_identity())
        assert rec is not None
        # The published lease carries the storage-service tier TTL (shared
        # primitive), not the 3s substrate default.
        from nexus.daemon.service_registry import ttl_for_tier

        assert rec.ttl == ttl_for_tier("storage_service") == 15.0

    def test_ttl_exceeds_worst_case_heartbeat_tick(self) -> None:
        """The margin invariant (debugger RF-1 finding): a heartbeat tick can
        take up to its probe budget + DEFAULT_HEARTBEAT_INTERVAL, and the TTL
        must exceed that with room or a single slow tick grazes the TTL.

        nexus-hubc0: the worst tick now includes BOTH probes, because a beat
        whose /health goes silent then consults /livez. Understating the budget
        here would make the invariant a lie — the formula tracks the code, not
        just the constants.
        """
        import nexus.daemon.storage_service_daemon as ssd_mod
        from nexus.daemon.service_registry import (
            DEFAULT_HEARTBEAT_INTERVAL,
            ttl_for_tier,
        )

        worst_tick = (
            ssd_mod._HEALTH_TIMEOUT
            + ssd_mod._LIVEZ_TIMEOUT
            + DEFAULT_HEARTBEAT_INTERVAL
        )
        assert ttl_for_tier("storage_service") >= 3 * worst_tick

    def test_ttl_has_real_margin_not_boundary(self) -> None:
        """nexus-hubc0 acceptance: the invariant must hold with MARGIN, not at
        the boundary. Pre-fix it was exactly equal (4.0 + 1.0 = 5.0, TTL 15 ==
        3 x 5), so any future probe-budget increase silently broke it. Moving
        the restart decision onto the dependency-free /livez is what bought the
        headroom: /health no longer has to outlast a saturated pool, because a
        /health timeout is no longer evidence of a wedge.
        """
        import nexus.daemon.storage_service_daemon as ssd_mod
        from nexus.daemon.service_registry import (
            DEFAULT_HEARTBEAT_INTERVAL,
            ttl_for_tier,
        )

        worst_tick = (
            ssd_mod._HEALTH_TIMEOUT
            + ssd_mod._LIVEZ_TIMEOUT
            + DEFAULT_HEARTBEAT_INTERVAL
        )
        ttl = ttl_for_tier("storage_service")
        assert ttl > 3 * worst_tick, (
            f"TTL {ttl}s sits AT the 3x boundary for a {worst_tick}s worst tick "
            "— restore headroom before raising either probe timeout"
        )

    def test_spawn_service_applies_max_heap_when_set(
        self, config_dir: Path, clock: _FakeClock, monkeypatch
    ) -> None:
        import nexus.daemon.storage_service_daemon as ssd_mod

        monkeypatch.setenv("NX_SERVICE_MAX_HEAP", "1g")
        sup = _make_supervisor(config_dir, clock)
        captured: dict = {}

        def _fake_popen(argv, **kw):
            captured["argv"] = argv
            return _FakeProc(pid=49100)

        monkeypatch.setattr(ssd_mod, "_popen", _fake_popen)
        monkeypatch.setattr(ssd_mod, "_allocate_free_port", lambda: 18078)
        sup._spawn_service()
        # -Duser.timezone=UTC (nexus-9gaj7) then -Xmx must immediately follow
        # the binary path (native-image consumes runtime options before app
        # args).
        assert captured["argv"][0] == str(sup._binary_path)
        assert captured["argv"][1] == "-Duser.timezone=UTC"
        # nexus-ijue9.7: the IPv4 stack flag sits between the timezone pin
        # and -Xmx. Both are runtime options the native image consumes
        # before app args, so their relative order is fixed, not incidental.
        assert captured["argv"][2] == "-Djava.net.preferIPv4Stack=true"
        assert captured["argv"][3] == "-Xmx1g"

    def test_spawn_service_rejects_malformed_max_heap(
        self, config_dir: Path, clock: _FakeClock, monkeypatch
    ) -> None:
        import nexus.daemon.storage_service_daemon as ssd_mod
        from nexus.daemon.storage_service_daemon import StorageServiceStartError

        monkeypatch.setenv("NX_SERVICE_MAX_HEAP", "abc")
        sup = _make_supervisor(config_dir, clock)
        monkeypatch.setattr(ssd_mod, "_allocate_free_port", lambda: 18088)
        # A malformed heap value fails loud BEFORE spawning (no /health-timeout
        # misdiagnosis); Popen is never reached.
        monkeypatch.setattr(
            ssd_mod,
            "_popen",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("Popen reached")),
        )
        with pytest.raises(StorageServiceStartError, match="NX_SERVICE_MAX_HEAP"):
            sup._spawn_service()

    def test_spawn_service_no_heap_flag_by_default(
        self, config_dir: Path, clock: _FakeClock, monkeypatch
    ) -> None:
        import nexus.daemon.storage_service_daemon as ssd_mod

        monkeypatch.delenv("NX_SERVICE_MAX_HEAP", raising=False)
        sup = _make_supervisor(config_dir, clock)
        captured: dict = {}

        def _fake_popen(argv, **kw):
            captured["argv"] = argv
            return _FakeProc(pid=49101)

        monkeypatch.setattr(ssd_mod, "_popen", _fake_popen)
        monkeypatch.setattr(ssd_mod, "_allocate_free_port", lambda: 18079)
        sup._spawn_service()
        # Production default: no -Xmx — the binary keeps native-image's default heap.
        assert not any(a.startswith("-Xmx") for a in captured["argv"][1:])


class TestPdeathsigOrphanPrevention:
    """nexus-03bcg / f9y78 root cause: an OOM-killed supervisor left an
    orphaned-but-serving JVM whose lease aged out — and a naive heal-on-next-use
    would then double-spawn a JVM. RDR-149-aligned fix (no pid-file, no orphan
    sweep): the JVM dies WITH its supervisor via PR_SET_PDEATHSIG, so a dead
    supervisor leaves NO orphan to double-spawn against."""

    def test_spawn_service_wires_pdeathsig_on_linux(
        self, config_dir: Path, clock: _FakeClock, monkeypatch
    ) -> None:
        import nexus.daemon.storage_service_daemon as ssd_mod

        monkeypatch.setattr(ssd_mod, "_LIBC", object())  # simulate Linux libc loaded
        sup = _make_supervisor(config_dir, clock, platform="linux")
        captured: dict = {}

        def _fake_popen(argv, **kw):
            captured.update(kw)
            return _FakeProc(pid=49201)

        monkeypatch.setattr(ssd_mod, "_popen", _fake_popen)
        monkeypatch.setattr(ssd_mod, "_allocate_free_port", lambda: 18079)
        sup._spawn_service()
        assert captured.get("preexec_fn") is ssd_mod._set_pdeathsig_preexec, (
            "on Linux the JVM must be spawned with the PR_SET_PDEATHSIG preexec_fn"
        )

    def test_spawn_service_no_pdeathsig_off_linux(
        self, config_dir: Path, clock: _FakeClock, monkeypatch
    ) -> None:
        import nexus.daemon.storage_service_daemon as ssd_mod

        monkeypatch.setattr(ssd_mod, "_LIBC", None)  # non-Linux: no prctl
        sup = _make_supervisor(config_dir, clock, platform="darwin")
        captured: dict = {}

        def _fake_popen(argv, **kw):
            captured.update(kw)
            return _FakeProc(pid=49202)

        monkeypatch.setattr(ssd_mod, "_popen", _fake_popen)
        monkeypatch.setattr(ssd_mod, "_allocate_free_port", lambda: 18079)
        sup._spawn_service()
        assert captured.get("preexec_fn") is None, (
            "PR_SET_PDEATHSIG is Linux-only; preexec_fn must be None elsewhere"
        )

    def test_spawn_service_arms_parent_death_watchdog_env(
        self, config_dir: Path, clock: _FakeClock, monkeypatch
    ) -> None:
        """nexus-03bcg: the supervisor sets NX_SERVICE_PARENT_DEATH_EXIT=1 so the
        Java-side parent-death watchdog activates — the portable (macOS-covering)
        complement to the Linux-only PR_SET_PDEATHSIG."""
        import nexus.daemon.storage_service_daemon as ssd_mod

        sup = _make_supervisor(config_dir, clock)
        captured: dict = {}

        def _fake_popen(argv, **kw):
            captured.update(kw)
            return _FakeProc(pid=49203)

        monkeypatch.setattr(ssd_mod, "_popen", _fake_popen)
        monkeypatch.setattr(ssd_mod, "_allocate_free_port", lambda: 18079)
        sup._spawn_service()
        assert captured["env"].get("NX_SERVICE_PARENT_DEATH_EXIT") == "1"

    def test_spawn_service_marks_the_engine_local_for_the_reembed_runner(
        self, config_dir: Path, clock: _FakeClock, monkeypatch
    ) -> None:
        """RDR-210 Phase 6 Step 2 (nexus-f98bg): the supervisor-spawned engine is the local one, so it gets
        NX_ENGINE_LOCAL=1, the variable the engine reads (the value 1, whitespace ignored) to start the re-embed job runner.
        An inherited value, set or empty, does not change what the local engine is told."""
        import nexus.daemon.storage_service_daemon as ssd_mod

        monkeypatch.setattr(ssd_mod, "_popen", lambda argv, **kw: captured.update(kw) or _FakeProc(pid=49204))
        monkeypatch.setattr(ssd_mod, "_allocate_free_port", lambda: 18079)
        for inherited in (None, "", "0", "true"):
            captured: dict = {}
            if inherited is None:
                monkeypatch.delenv("NX_ENGINE_LOCAL", raising=False)
            else:
                monkeypatch.setenv("NX_ENGINE_LOCAL", inherited)
            sup = _make_supervisor(config_dir, clock)
            sup._spawn_service()
            assert captured["env"].get("NX_ENGINE_LOCAL") == "1", f"inherited={inherited!r}"

    def test_spawn_service_hands_the_engine_the_pg_data_dir_for_the_disk_preflight(
        self, config_dir: Path, clock: _FakeClock, monkeypatch
    ) -> None:
        """RDR-225 P1.4 (nexus-3wh8d.9): the engine reads free disk only from a data directory it is told
        about, because its Postgres may be remote. The supervisor owns the bundled cluster, so it names
        PG_DATA as NX_PG_DATA_DIR; a credentials file with no PG_DATA (managed or BYO) names nothing."""
        import nexus.daemon.storage_service_daemon as ssd_mod

        def _spawn_env(creds: dict[str, str] | None) -> dict:
            sup = _make_supervisor(config_dir, clock, creds=creds)
            captured: dict = {}

            def _fake_popen(argv, **kw):
                captured.update(kw)
                return _FakeProc(pid=49204)

            monkeypatch.setattr(ssd_mod, "_popen", _fake_popen)
            monkeypatch.setattr(ssd_mod, "_allocate_free_port", lambda: 18079)
            sup._spawn_service()
            return captured["env"]

        monkeypatch.delenv("NX_PG_DATA_DIR", raising=False)
        assert _spawn_env(None)["NX_PG_DATA_DIR"] == "/tmp/pgdata"
        managed = {"NX_DB_URL": "jdbc:...", "NX_DB_USER": "svc", "NX_DB_PASS": "pass",
                   "NX_SERVICE_TOKEN": "root-token-from-creds-deadbeef"}
        assert "NX_PG_DATA_DIR" not in _spawn_env(managed)

    def test_spawn_service_sets_the_ownerless_write_mode_to_enforce_locally(
        self, config_dir: Path, clock: _FakeClock, monkeypatch
    ) -> None:
        """RDR-223 Phase 3 Step 2 (nexus-z0o2p.24): the engine treats an UNSET
        NX_OWNERLESS_WRITE_MODE as log-only, so the local launch path sets enforce explicitly;
        a local install has no soak. An operator's own value is kept (a log-only census run)."""
        import nexus.daemon.storage_service_daemon as ssd_mod

        captured: dict = {}

        def _fake_popen(argv, **kw):
            captured.update(kw)
            return _FakeProc(pid=49204)

        monkeypatch.setattr(ssd_mod, "_popen", _fake_popen)
        monkeypatch.setattr(ssd_mod, "_allocate_free_port", lambda: 18079)

        monkeypatch.delenv(ssd_mod.OWNERLESS_WRITE_MODE_ENV, raising=False)
        _make_supervisor(config_dir, clock)._spawn_service()
        assert captured["env"][ssd_mod.OWNERLESS_WRITE_MODE_ENV] == "enforce"

        monkeypatch.setenv(ssd_mod.OWNERLESS_WRITE_MODE_ENV, "log-only")
        _make_supervisor(config_dir, clock)._spawn_service()
        assert captured["env"][ssd_mod.OWNERLESS_WRITE_MODE_ENV] == "log-only"

        # An empty or blank value is "unset": the engine parses it as log-only, so keeping it
        # would give a local install a silently log-only engine.
        for blank in ("", "   "):
            captured.clear()
            monkeypatch.setenv(ssd_mod.OWNERLESS_WRITE_MODE_ENV, blank)
            _make_supervisor(config_dir, clock)._spawn_service()
            assert captured["env"][ssd_mod.OWNERLESS_WRITE_MODE_ENV] == "enforce", repr(blank)

    def test_spawn_service_sets_the_chunk_key_check_mode_to_log_only_locally(
        self, config_dir: Path, clock: _FakeClock, monkeypatch
    ) -> None:
        """RDR-236 Phase 4 Step 2c (nexus-6pfgb.66): an UNSET (or blank) NX_CHUNK_KEY_CHECK_MODE is log-only
        on a local launch (0.1.205 / 8.5.10 run log-only everywhere), set explicitly so the posture does not
        hang on the engine's own default; enforce is opt-in by env, and an operator's explicit value passes
        through unchanged."""
        import nexus.daemon.storage_service_daemon as ssd_mod

        captured: dict = {}

        def _fake_popen(argv, **kw):
            captured.update(kw)
            return _FakeProc(pid=49205)

        monkeypatch.setattr(ssd_mod, "_popen", _fake_popen)
        monkeypatch.setattr(ssd_mod, "_allocate_free_port", lambda: 18080)

        assert ssd_mod.CHUNK_KEY_CHECK_MODE_ENV == "NX_CHUNK_KEY_CHECK_MODE"
        monkeypatch.delenv(ssd_mod.CHUNK_KEY_CHECK_MODE_ENV, raising=False)
        _make_supervisor(config_dir, clock)._spawn_service()
        assert captured["env"][ssd_mod.CHUNK_KEY_CHECK_MODE_ENV] == "log-only"

        # enforce is opt-in: an explicit value in the environment passes through
        monkeypatch.setenv(ssd_mod.CHUNK_KEY_CHECK_MODE_ENV, "enforce")
        _make_supervisor(config_dir, clock)._spawn_service()
        assert captured["env"][ssd_mod.CHUNK_KEY_CHECK_MODE_ENV] == "enforce"

        monkeypatch.setenv(ssd_mod.CHUNK_KEY_CHECK_MODE_ENV, "log-only")
        _make_supervisor(config_dir, clock)._spawn_service()
        assert captured["env"][ssd_mod.CHUNK_KEY_CHECK_MODE_ENV] == "log-only"

        # a blank value is "unset", not an operator's choice
        for blank in ("", "   "):
            captured.clear()
            monkeypatch.setenv(ssd_mod.CHUNK_KEY_CHECK_MODE_ENV, blank)
            _make_supervisor(config_dir, clock)._spawn_service()
            assert captured["env"][ssd_mod.CHUNK_KEY_CHECK_MODE_ENV] == "log-only", repr(blank)

    @pytest.mark.skipif(
        not __import__("sys").platform.startswith("linux"),
        reason="PR_SET_PDEATHSIG is Linux-only",
    )
    def test_pdeathsig_orphan_dies_with_parent(self) -> None:
        """Integration proof (Linux): a child spawned with the pdeathsig
        preexec_fn is killed when its parent dies, leaving no orphan."""
        import subprocess as _sp
        import sys as _sys
        import textwrap
        import time as _t

        from nexus.daemon.storage_service_daemon import _pid_is_alive

        parent_src = textwrap.dedent(
            """
            import subprocess, sys
            from nexus.daemon.storage_service_daemon import _set_pdeathsig_preexec
            p = subprocess.Popen(["sleep", "30"], preexec_fn=_set_pdeathsig_preexec)
            sys.stdout.write(str(p.pid) + "\\n")
            sys.stdout.flush()
            # parent exits here → the child must receive SIGKILL via PR_SET_PDEATHSIG
            """
        )
        parent = _sp.Popen(
            [_sys.executable, "-c", parent_src], stdout=_sp.PIPE, text=True
        )
        child_pid = int(parent.stdout.readline().strip())
        parent.wait(timeout=10)
        # give the kernel a moment to deliver the parent-death signal
        deadline = _t.monotonic() + 5.0
        while _t.monotonic() < deadline and _pid_is_alive(child_pid):
            _t.sleep(0.1)
        assert not _pid_is_alive(child_pid), (
            "the child must die with its parent (PR_SET_PDEATHSIG); orphan survived"
        )


# ---------------------------------------------------------------------------
# RDR-174 P2.2 (nexus-exfns): boot-robustness — the supervisor self-manages PG.
#
# §4 finding: there is NO external postgresql.service to order the autostart
# unit against. The supervisor STARTS its own nx-owned PG cluster as step 1 of
# startup, with boot-safe binary discovery from the config dir — no
# provisioning-time env (NEXUS_PG_BIN) required. These regression tests pin
# that guarantee so the "After=postgresql.service / macOS readiness wrapper"
# delta stays a verified no-op: the unit needs only After=network.target.
# ---------------------------------------------------------------------------


class TestSupervisorSelfManagesPgAtBoot:
    """The autostart unit needs no external PG ordering because the supervisor
    self-starts PG. Encodes the RDR-174 §4 verified-no-op finding."""

    def test_start_locked_starts_pg_before_spawning_service(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """_start_locked must call _ensure_pg_running() BEFORE _spawn_service().

        PG-before-engine ordering is owned by the supervisor itself, not by a
        systemd After= dependency on an external postgresql.service.
        """
        sup = _make_supervisor(config_dir, clock)
        order: list[str] = []

        def _fake_ensure_pg() -> None:
            order.append("ensure_pg")

        def _fake_spawn() -> tuple[Any, int]:
            order.append("spawn_service")
            return _FakeProc(pid=44900), 18077

        sup._ensure_pg_running = _fake_ensure_pg  # type: ignore[method-assign]
        sup._spawn_service = _fake_spawn  # type: ignore[method-assign]
        stub_supervisor = MagicMock()
        stub_supervisor.record.generation = 1
        sup._supervisor = stub_supervisor
        with (
            patch.object(sup, "_wait_for_service_ready"),
            patch.object(sup, "_publish"),
        ):
            sup._start_locked()

        assert order == ["ensure_pg", "spawn_service"], (
            "the supervisor must start its own PG (step 1) before the engine, "
            f"with no other ordering; got order={order}"
        )

    def test_ensure_pg_running_self_starts_cluster_without_provisioning_env(
        self, config_dir: Path, clock: _FakeClock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With PG down and NEXUS_PG_BIN unset, _ensure_pg_running discovers
        binaries and starts an nx-owned cluster itself.

        This is the boot-safety guarantee: cold boot has no provisioning env,
        and there is no external postgresql.service. The supervisor resolves
        binaries (config-dir boot-safe) and runs _start_cluster against its own
        PG_DATA/port — so the autostart unit requires no PG ordering seam.
        """
        import nexus.daemon.storage_service_daemon as ssd_mod
        import nexus.db.pg_provision as pgp

        monkeypatch.delenv("NEXUS_PG_BIN", raising=False)
        sup = _make_supervisor(config_dir, clock, pg_port=15439)
        sup._creds["PG_DATA"] = str(config_dir / "postgres")

        calls: dict[str, Any] = {}

        def _fake_discover() -> Any:
            calls["discover"] = True
            return "FAKE_BINS"

        def _fake_start_cluster(bins: Any, pgdata: Path, port: int) -> None:
            calls["start_cluster"] = (bins, Path(pgdata), port)

        monkeypatch.setattr(pgp, "discover_pg_binaries", _fake_discover)
        monkeypatch.setattr(pgp, "_start_cluster", _fake_start_cluster)
        # PG is down on entry, then accepting after the supervisor starts it.
        accepting = iter([False, True])
        monkeypatch.setattr(
            ssd_mod, "_port_accepting", lambda host, port, **kw: next(accepting)
        )

        sup._ensure_pg_running()

        assert calls.get("discover") is True, (
            "supervisor must discover PG binaries itself (no external unit)"
        )
        assert "start_cluster" in calls, (
            "supervisor must start its own PG cluster, not wait on postgresql.service"
        )
        bins, pgdata, port = calls["start_cluster"]
        assert bins == "FAKE_BINS"
        assert pgdata == config_dir / "postgres", "starts nx's own PG_DATA"
        assert port == 15439, "starts nx's own provisioned port"

    @pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="POSIX mode bits; root ignores them")
    def test_an_unwritable_conf_does_not_stop_the_cold_start(
        self, config_dir: Path, clock: _FakeClock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """nexus-o26hs: the managed block is rewritten before a cold start, best
        effort. A postgresql.conf that cannot be written is logged and the
        cluster is still started, as it was before the rewrite existed."""
        import nexus.daemon.storage_service_daemon as ssd_mod
        import nexus.db.pg_provision as pgp

        pgdata = config_dir / "postgres"
        pgdata.mkdir(parents=True)
        conf = pgdata / "postgresql.conf"
        conf.write_text("shared_buffers = 128MB\n", encoding="utf-8")
        conf.chmod(0o400)
        sup = _make_supervisor(config_dir, clock, pg_port=15439)
        sup._creds["PG_DATA"] = str(pgdata)
        started: list[Path] = []
        monkeypatch.setattr(pgp, "discover_pg_binaries", lambda: "FAKE_BINS")
        monkeypatch.setattr(pgp, "_start_cluster", lambda bins, d, port: started.append(Path(d)))
        accepting = iter([False, True])
        monkeypatch.setattr(ssd_mod, "_port_accepting", lambda host, port, **kw: next(accepting))
        monkeypatch.setattr(sup, "_backfill_provision_grants", lambda: None)
        try:
            sup._ensure_pg_running()
        finally:
            conf.chmod(0o600)
        assert started == [pgdata], "the cluster was started despite the unwritable conf"
        assert conf.read_text(encoding="utf-8") == "shared_buffers = 128MB\n"


# ---------------------------------------------------------------------------
# RDR-175 Minimum Viable Validation: single supervisor, no double-spawn
# ---------------------------------------------------------------------------
class TestRdr175MvvSingleSupervisor:
    """RDR-175 MVV (subsumes nexus-1brzs). The minimal design's regression
    proof: after the in-process respawn mechanism is retired, exactly ONE
    supervisor owns the lease — a second start attempt (e.g. an autostart unit
    activating while a session supervisor already runs) discovers the live
    lease and short-circuits without spawning a second service. The
    no-double-spawn property rests on RDR-149 lease arbitration (idempotent
    start under a live lease), NOT on in-process respawn. The decide-first
    autostart ordering that prevents the coexistence in the first place is a
    forward requirement on RDR-174 P2.4 (nexus-3pfj0), not in this RDR.

    The (True, False) PG-only arm restarts PG in place WITHOUT bouncing the
    JVM: the Java process identity is unchanged across a PG restart."""

    def test_second_start_short_circuits_to_single_lease(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """A live lease (first supervisor / unit start) makes a second
        supervisor.start() short-circuit: no second spawn, exactly one lease."""
        from nexus.daemon.service_registry import ServiceRegistry

        scope = service_identity()

        # First supervisor publishes a live lease (models the unit / session
        # supervisor already holding the lease).
        first = _make_supervisor(config_dir, clock, supervised=True)
        first._proc = _FakeProc(pid=46001)
        first._service_port = 18101
        first._publish(18101)

        registry = ServiceRegistry(dir=config_dir, tier="storage_service", clock=clock)
        assert registry.discover(scope) is not None

        # Second supervisor attempts start(). _spawn_service is a tripwire: if
        # the short-circuit fails and it tries to spawn, the test fails loudly.
        second = _make_supervisor(config_dir, clock, supervised=True)

        def _must_not_spawn() -> tuple[Any, int]:
            raise AssertionError(
                "second start() must short-circuit on the live lease, never spawn "
                "a second service (no double-spawn)"
            )

        with (
            patch.object(second, "_spawn_service", side_effect=_must_not_spawn),
            patch.object(second, "_ensure_pg_running") as ensure_pg,
        ):
            payload = second.start()

        ensure_pg.assert_not_called()  # short-circuit precedes PG bring-up
        # Exactly one lease, and it is the FIRST supervisor's endpoint.
        rec = registry.discover(scope)
        assert rec is not None
        assert rec.endpoint.get("port") == 18101
        assert payload["port"] == 18101, "second start must return the live endpoint"

    def test_second_start_raises_on_explicit_artifact_mismatch(
        self,
        config_dir: Path,
        clock: _FakeClock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """nexus-4e96a mismatch arm: an explicit NEXUS_SERVICE_BIN request
        that differs from the artifact the live lease is already serving
        must raise loud, never silently attach. Sibling of
        test_second_start_short_circuits_to_single_lease — same lease setup,
        but this time the second supervisor's process env EXPLICITLY names a
        different artifact than the one the first supervisor published."""
        from nexus.daemon.service_registry import ServiceRegistry

        scope = service_identity()
        first = _make_supervisor(config_dir, clock, supervised=True)
        first._proc = _FakeProc(pid=46002)
        first._service_port = 18104
        first._publish(18104)  # publishes artifact=str(first._binary_path)

        registry = ServiceRegistry(dir=config_dir, tier="storage_service", clock=clock)
        assert registry.discover(scope) is not None

        other_binary = tmp_path / "different-nexus-service"
        other_binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        other_binary.chmod(0o755)
        monkeypatch.setenv("NEXUS_SERVICE_BIN", str(other_binary))
        monkeypatch.delenv("NEXUS_SERVICE_JAR", raising=False)

        second = _make_supervisor(config_dir, clock, supervised=True)

        def _must_not_spawn() -> tuple[Any, int]:
            raise AssertionError(
                "an explicit artifact mismatch must raise BEFORE any spawn attempt"
            )

        with (
            patch.object(second, "_spawn_service", side_effect=_must_not_spawn),
            patch.object(second, "_ensure_pg_running") as ensure_pg,
        ):
            with pytest.raises(StorageServiceStartError, match="DIFFERENT artifact"):
                second.start()

        ensure_pg.assert_not_called()
        # The mismatch must not have disturbed the first supervisor's lease.
        rec = registry.discover(scope)
        assert rec is not None
        assert rec.endpoint.get("port") == 18104

    def test_second_supervisor_under_live_lease_exits_zero(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """Coexistence through the FULL run loop (substantive-critic SIG-1,
        corrected by GH #1369): a second supervisor started while another
        holds a live lease must NOT double-spawn — start() short-circuits on
        the live lease, _proc stays unset, and the loop now exits 0 rather
        than entering the heartbeat loop. Before the GH #1369 fix this
        asserted exit 3, matching a real bug: heartbeat_once() reads
        ``self._proc is None`` (never assigned by the short-circuit branch) as
        "process died" and forced a non-zero exit — under an OS unit with
        KeepAlive=true this produced an UNBOUNDED launchd respawn loop (not
        the bounded "until the foreign lease expires" this test used to
        claim), churning the service's port out from under cached MCP
        endpoints on any respawn that raced a real restart. owns_process is
        now the signal: a supervisor with nothing to own exits cleanly and
        leaves the OS-level KeepAlive alone until the OWNING supervisor's
        service actually dies."""
        import threading

        from nexus.daemon import storage_service_daemon as ssd

        # First supervisor holds a live lease.
        first = _make_supervisor(config_dir, clock, supervised=True)
        first._proc = _FakeProc(pid=46021)
        first._service_port = 18103
        first._publish(18103)

        # Second supervisor runs the real loop. _spawn_service is a tripwire:
        # the short-circuit must keep it from ever spawning a second service.
        second = _make_supervisor(config_dir, clock, supervised=True)

        def _must_not_spawn() -> tuple[Any, int]:
            raise AssertionError(
                "coexisting supervisor must NOT spawn a second service"
            )

        stop = threading.Event()
        with (
            patch.object(second, "_spawn_service", side_effect=_must_not_spawn),
            patch.object(second, "_ensure_pg_running"),
            patch.object(ssd, "DEFAULT_HEARTBEAT_INTERVAL", 0.0),
        ):
            code = ssd._supervise_until_stopped(second, stop, lambda: None)

        assert code == 0, (
            "a supervisor that finds the lease already held owns no process "
            "(owns_process is False) and must exit 0 without entering the "
            "heartbeat loop — GH #1369: exiting non-zero here caused an "
            "unbounded launchd respawn loop against a perfectly healthy "
            "service, occasionally winning a race against a real restart and "
            "churning the service's port out from under cached MCP endpoints"
        )
        assert not second.owns_process, (
            "the short-circuit branch must never assign self._proc"
        )

    def test_pg_only_restart_keeps_same_java_pid(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """(True, False) PG-only death: the supervise loop restarts PG in place
        and the Java process identity (sup._proc) is unchanged before and
        after — the JVM is never bounced for a PG-only failure."""
        import threading

        from nexus.daemon import storage_service_daemon as ssd

        sup = _make_supervisor(config_dir, clock, supervised=True)
        fake_proc = _FakeProc(pid=46010)
        sup._proc = fake_proc
        sup._service_port = 18102
        sup._publish(18102)

        stop = threading.Event()
        beats = iter([(True, False), (True, True)])

        def _scripted_heartbeat() -> tuple[bool, bool]:
            try:
                return next(beats)
            except StopIteration:
                stop.set()
                return True, True

        ensure_pg_calls: list[int] = []

        def _record_ensure_pg() -> None:
            ensure_pg_calls.append(1)  # restart PG in place; do NOT touch _proc

        pid_before = sup._proc.pid
        with (
            patch.object(sup, "start"),
            patch.object(sup, "heartbeat_once", side_effect=_scripted_heartbeat),
            patch.object(sup, "_ensure_pg_running", side_effect=_record_ensure_pg),
            patch.object(sup, "stop"),
            patch.object(ssd, "DEFAULT_HEARTBEAT_INTERVAL", 0.0),
        ):
            code = ssd._supervise_until_stopped(sup, stop, lambda: None)

        assert code == 0, "PG-only death must NOT exit the supervisor"
        assert ensure_pg_calls == [1], "PG restarted in place exactly once"
        assert sup._proc is fake_proc, (
            "Java process must NOT be bounced for a PG-only restart"
        )
        assert sup._proc.pid == pid_before


class TestStopDoesNotWaitOnAnAlreadyDeadSupervisor:
    """nexus-o8dil.21, the double-killer leg.

    ``stop_storage_service``'s lease branch SIGTERMs the supervisor and
    then waits up to ``_GRACEFUL_STOP_TIMEOUT`` for it to go away. The
    wait probe used to be ``os.kill(pid, 0)``, which succeeds forever on a
    ZOMBIE — a supervisor already killed by a previous stop, an upgrade
    sweep, or any concurrent killer, whose parent has not reaped it. So a
    second stop burned the whole grace window and then sent a pointless
    SIGKILL to a corpse.

    Uses a REAL zombie rather than a patched probe: the whole defect is
    that the probe cannot tell the difference, so a faked probe would
    assert nothing.
    """

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="a real unreaped zombie (state Z) exists only on POSIX; on Windows a process that has "
        "exited is simply gone from the table, so there is no corpse for the liveness probe to mistake for a survivor",
    )
    def test_zombie_supervisor_is_not_waited_on(self, config_dir: Path) -> None:
        proc = subprocess.Popen(  # noqa: S603 — fixed argv, this interpreter
            [sys.executable, "-c", "import time; time.sleep(120)"],
        )
        try:
            os.kill(proc.pid, signal.SIGKILL)
            settle(
                lambda: process_state(proc.pid) != "Z" and f"state {process_state(proc.pid)!r}", 30.0,
                interval=0.02, what="the fixture's real unreaped zombie",
            )
            _write_stale_or_fresh_lease(
                config_dir,
                supervisor_pid=proc.pid,
                engine_pid=None,
                age_s=1.0,
                ttl=15.0,
            )
            with patch_time(
                "nexus.daemon.storage_service_daemon", "sleep",
                also=("nexus.daemon.service_registry",),
            ) as mock_sleep:
                outcome = stop_storage_service(config_dir=config_dir)
        finally:
            with contextlib.suppress(
                ChildProcessError, OSError, subprocess.TimeoutExpired
            ):
                proc.wait(timeout=5)

        # nexus-scc9t: an already-dead (zombie) supervisor must not hold
        # the graceful stop window open. stop_storage_service's
        # lease-branch wait loop checks ``_pid_is_running`` (zombie-aware,
        # same primitive terminate_pids uses) BEFORE sleeping, so it
        # breaks out on the first iteration for a zombie pid without ever
        # calling time.sleep(0.1) -- and the Phase-2/3 process-table
        # sweep finds no match for this fixture's bare subprocess (no
        # storage-service argv shape), so its own grace-wait loop is
        # equally never entered. Asserted directly rather than via a
        # wall-clock elapsed bound, which a loaded box can blow with no
        # regression present.
        #
        # Filtered to calls above 0.05 s: process_state() shells out to ps,
        # and CPython's Popen._wait reap loop sleeps with a backoff capped at
        # 0.05 s while it waits for that child, which has nothing to do with
        # the stop loop's own 0.1 s poll. The filter holds only while every
        # stop_storage_service interval stays above the cap, so the source is
        # checked too; an interval at or below it would hide a real poll.
        ps_reap_sleep_cap_s = 0.05
        intervals = [
            float(v)
            for v in re.findall(
                r"time\.sleep\(([0-9.]+)\)",
                # The wait loops live in the signalling half, which the public function
                # calls after writing the stop marker (nexus-f9bgu.35).
                inspect.getsource(stop_storage_service) + inspect.getsource(sys.modules[stop_storage_service.__module__]._stop_marked_service),
            )
        ]
        assert intervals and min(intervals) > ps_reap_sleep_cap_s, (
            f"stop_storage_service sleep intervals {intervals} must all exceed the "
            f"{ps_reap_sleep_cap_s}s ps-reap cap this filter relies on"
        )
        real_polls = [
            c
            for c in mock_sleep.call_args_list
            if c.args and c.args[0] > ps_reap_sleep_cap_s
        ]
        # At most one real poll, as in the rdr149 zombie test: pid_running()
        # treats an UNKNOWN process_state() as running, and a ps snapshot can
        # race the kernel's zombie-state settle under load, so a zombie can
        # read as alive for exactly one tick. A loop that waited out the whole
        # grace period would poll many times.
        assert len(real_polls) <= 1, (
            f"the stop loop kept polling a zombie supervisor: {real_polls} "
            f"(all calls: {mock_sleep.call_args_list})"
        )
        assert outcome.stubborn == (), f"a corpse is not a stubborn survivor: {outcome}"


class TestStopServiceReapsOwnChild:
    """nexus-cd1k0.1: ``_stop_service`` waits on ``_pid_is_alive`` for the
    supervisor's OWN un-reaped child. A zombie answers ``os.kill(pid, 0)``
    forever, so the previous implementation burned the whole grace window
    before a pointless SIGKILL (reproduced against the probe of record:
    ~5.1s, exit -9). ``Popen.wait(timeout=...)`` is a real ``waitpid`` —
    it reaps and detects death in the SAME syscall, so a child that dies
    promptly on SIGTERM is noticed almost immediately.

    Real child process throughout (no mocks of liveness): the whole
    defect is that a poll-based probe cannot tell a zombie from a genuine
    survivor, so a faked probe would assert nothing.
    """

    def test_child_that_exits_promptly_is_stopped_well_under_grace(
        self,
        config_dir: Path,
        clock: _FakeClock,
    ) -> None:
        sup = _make_supervisor(config_dir, clock)
        proc = subprocess.Popen(  # noqa: S603 — fixed argv, this interpreter
            [CHILD_PYTHON, "-c", "import time; time.sleep(60)"],
            **OWN_GROUP,
        )
        sup._proc = proc

        t0 = time.monotonic()
        sup._stop_service()
        elapsed = time.monotonic() - t0

        assert elapsed < 2.0, (
            "a child that dies promptly on SIGTERM must not burn the "
            f"whole grace window; took {elapsed:.2f}s"
        )
        assert sup._proc is None
        assert process_state(proc.pid) is None, (
            "the child must be fully REAPED after _stop_service, not left "
            "as an unreaped zombie"
        )

    def test_child_that_ignores_sigterm_is_killed_and_reaped_within_bound(
        self,
        config_dir: Path,
        clock: _FakeClock,
    ) -> None:
        """The SIGKILL escalation path still works, and still reaps —
        this is not a regression test for the escalation itself, only
        confirmation the reap-based rewrite didn't drop it."""
        from nexus.daemon.storage_service_daemon import (
            _GRACEFUL_STOP_TIMEOUT,
            _POST_KILL_REAP_TIMEOUT,
        )

        sup = _make_supervisor(config_dir, clock)
        proc = subprocess.Popen(  # noqa: S603
            [
                CHILD_PYTHON,
                "-c",
                IGNORE_STOP_SIGNALS + "time.sleep(60)\n",
            ],
            **OWN_GROUP,
        )
        sup._proc = proc

        t0 = time.monotonic()
        sup._stop_service()
        elapsed = time.monotonic() - t0

        assert elapsed < _GRACEFUL_STOP_TIMEOUT + _POST_KILL_REAP_TIMEOUT + 2.0, (
            f"escalation + reap took {elapsed:.2f}s, past the bounded total"
        )
        assert sup._proc is None
        assert process_state(proc.pid) is None


class TestKillAfterReadinessFailureReapsOwnChild:
    """nexus-cd1k0.1 sibling: ``_kill_after_readiness_failure`` held the
    SAME zombie-blind ``_pid_is_alive`` poll on a Popen it (indirectly,
    via the caller) owns and holds directly."""

    def test_child_that_exits_promptly_is_killed_well_under_grace(
        self,
        config_dir: Path,
        clock: _FakeClock,
    ) -> None:
        sup = _make_supervisor(config_dir, clock)
        proc = subprocess.Popen(  # noqa: S603
            [CHILD_PYTHON, "-c", "import time; time.sleep(60)"],
            **OWN_GROUP,
        )

        t0 = time.monotonic()
        sup._kill_after_readiness_failure(proc)
        elapsed = time.monotonic() - t0

        assert elapsed < 2.0, (
            "a child that dies promptly on SIGTERM must not burn the "
            f"whole grace window; took {elapsed:.2f}s"
        )
        assert process_state(proc.pid) is None, (
            "the child must be fully REAPED, not left as an unreaped zombie"
        )
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=1)


class TestFencedSupervisorStopsAndStandsDown:
    """nexus-cd1k0.2: on ``StaleOwnerError`` the supervisor's RUN LOOP must
    stop — not merely log and keep returning (True, True) forever while
    its own engine runs on beside the successor's (two engines, one
    Postgres). Real engine child; a REAL successor lease published at a
    strictly higher generation, exactly as ``ensure_storage_supervisor``
    would produce on a lease-miss respawn."""

    def test_fenced_supervisor_reaps_engine_exits_0_and_leaves_successor_untouched(
        self,
        config_dir: Path,
        clock: _FakeClock,
    ) -> None:
        import threading

        from nexus.daemon import storage_service_daemon as ssd

        sup = _make_supervisor(config_dir, clock, supervised=True)
        engine = subprocess.Popen(  # noqa: S603
            [CHILD_PYTHON, "-c", "import time; time.sleep(60)"],
            **OWN_GROUP,
        )
        sup._proc = engine
        sup._service_port = 18200
        sup._publish(18200)  # generation 1, owner A

        # A genuine successor republishes at a strictly higher generation
        # (e.g. spawned by ensure_storage_supervisor after A's lease aged
        # out past its TTL while A was still alive).
        scope = service_identity()
        successor_registry = ServiceRegistry(
            dir=config_dir,
            tier="storage_service",
            clock=clock,
        )
        successor = ServiceSupervisor(
            successor_registry,
            scope,
            version="1.0.0",
            endpoint_provider=lambda: {"pid": 999999, "host": "127.0.0.1", "port": 0},
        )
        successor.publish_once()
        lease_path = config_dir / f"storage_service_addr.{scope}"
        successor_bytes_before = lease_path.read_bytes()

        stop_requested = threading.Event()
        with (
            patch.object(sup, "start"),
            patch.object(sup, "_probe_service_health", return_value=HealthProbe.OK),
            patch.object(sup, "_pg_reachable", return_value=True),
        ):
            exit_code = ssd._supervise_until_stopped(sup, stop_requested, lambda: None)

        assert exit_code == 0, (
            "a fenced stand-down must be a CLEAN exit, not a failure — a "
            "non-zero exit would trip the OS unit's restart policy into "
            "respawning a supervisor whose only move is to lose the same "
            "race again"
        )
        assert sup._supervisor is None, "stop() must have run through the loop's tail"

        try:
            engine_rc = engine.wait(timeout=5)
        except subprocess.TimeoutExpired:
            engine.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                engine.wait(timeout=5)
            pytest.fail("fenced supervisor did not stop its own engine child")
        assert engine_rc is not None

        assert lease_path.read_bytes() == successor_bytes_before, (
            "a fenced predecessor's stand-down must not touch the "
            "successor's lease record (CA-4: mark_shutting_down/relinquish "
            "no-op on an owner_token mismatch)"
        )


# ---------------------------------------------------------------------------
# nexus-8vp0i / GH #1486: migration-aware readiness wiring
# ---------------------------------------------------------------------------


class TestLogTailer:
    """_LogTailer: respawn must never read the previous process's lines."""

    def test_reads_new_lines_appended_after_offset(self, tmp_path: Path) -> None:
        import nexus.daemon.storage_service_daemon as ssd_mod

        log_path = tmp_path / "svc.log"
        log_path.write_text("old line one\nold line two\n", encoding="utf-8")
        start_offset = log_path.stat().st_size

        tailer = ssd_mod._LogTailer(log_path, start_offset)
        assert tailer() == []  # nothing new yet

        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write("new line one\nnew line two\n")
        assert tailer() == ["new line one", "new line two"]
        assert tailer() == []  # consumed; no duplicates

    def test_respawn_offset_ignores_previous_process_tail(self, tmp_path: Path) -> None:
        """The historical incident shape: a killed process's crash output
        sits in the O_APPEND log; a respawned process's tailer, seeded at
        the NEW spawn's offset, must not see any of it."""
        import nexus.daemon.storage_service_daemon as ssd_mod

        log_path = tmp_path / "svc.log"
        log_path.write_text("", encoding="utf-8")
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write("process A: booting\n")
            fh.write("process A: FATAL crash\n")
        offset_at_respawn = log_path.stat().st_size

        # A fresh tailer built at the OLD offset (0) would see process A's
        # lines — the bug this offset-capture prevents.
        stale_tailer = ssd_mod._LogTailer(log_path, 0)
        assert stale_tailer() == ["process A: booting", "process A: FATAL crash"]

        # The correct tailer, seeded at spawn time for process B.
        tailer = ssd_mod._LogTailer(log_path, offset_at_respawn)
        assert tailer() == []
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write("process B: booting\n")
        assert tailer() == ["process B: booting"]

    def test_partial_trailing_line_buffered_across_calls(self, tmp_path: Path) -> None:
        import nexus.daemon.storage_service_daemon as ssd_mod

        log_path = tmp_path / "svc.log"
        log_path.write_text("", encoding="utf-8")
        tailer = ssd_mod._LogTailer(log_path, 0)

        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write("event=schema_migration_start\nRunning Chang")
        assert tailer() == ["event=schema_migration_start"]

        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write("eset: x::y::z\n")
        assert tailer() == ["Running Changeset: x::y::z"]

    def test_crlf_lines_come_back_without_the_carriage_return(self, tmp_path: Path) -> None:
        """RDR-224, nexus-f9bgu.44: the engine on Windows writes CRLF line ends.
        The readiness state machine matches whole lines, so a trailing ``\\r``
        left on each one is a line that never matches. Written as BYTES so the
        test means the same on every host (a text-mode write is CRLF only on
        Windows)."""
        import nexus.daemon.storage_service_daemon as ssd_mod

        log_path = tmp_path / "svc.log"
        log_path.write_bytes(b"")
        tailer = ssd_mod._LogTailer(log_path, 0)

        with open(log_path, "ab") as fh:
            fh.write(b"event=schema_migration_start\r\nRunning Chang")
        assert tailer() == ["event=schema_migration_start"]

        with open(log_path, "ab") as fh:
            fh.write(b"eset: x::y::z\r\n")
        assert tailer() == ["Running Changeset: x::y::z"]

        # A bare LF engine (POSIX) is unchanged, and a CR inside a line stays.
        with open(log_path, "ab") as fh:
            fh.write(b"progress 50%\rprogress 100%\nplain\n")
        assert tailer() == ["progress 50%\rprogress 100%", "plain"]

    def test_missing_file_reads_as_no_new_lines(self, tmp_path: Path) -> None:
        import nexus.daemon.storage_service_daemon as ssd_mod

        tailer = ssd_mod._LogTailer(tmp_path / "does-not-exist.log", 0)
        assert tailer() == []


class TestStaleChangelogLockCleanup:
    """_release_stale_changelog_lock / _migration_pg_probe: guarded to the
    bundled cluster, best-effort, never block a service start."""

    def test_cleanup_skipped_without_pg_data(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        creds = {
            "NX_DB_URL": "jdbc:...",
            "NX_DB_USER": "svc",
            "NX_DB_PASS": "pass",
            "NX_DB_ADMIN_URL": "jdbc:...",
            "NX_DB_ADMIN_USER": "admin",
            "NX_DB_ADMIN_PASS": "adminpass",
            "PG_PORT": "15432",
            "NX_SERVICE_TOKEN": "root-token-from-creds-deadbeef",
            # no PG_DATA: managed/BYO Postgres
        }
        sup = _make_supervisor(config_dir, clock, creds=creds)

        # Must not raise, and must not attempt any real psql invocation.
        with patch("nexus.db.pg_provision.discover_pg_binaries") as discover:
            sup._release_stale_changelog_lock(reason="test")
            discover.assert_not_called()

    def test_pg_probe_unavailable_without_pg_data(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        import nexus.daemon.readiness as readiness

        creds = {
            "NX_DB_URL": "jdbc:...",
            "NX_DB_USER": "svc",
            "NX_DB_PASS": "pass",
            "NX_DB_ADMIN_URL": "jdbc:...",
            "NX_DB_ADMIN_USER": "admin",
            "NX_DB_ADMIN_PASS": "adminpass",
            "PG_PORT": "15432",
            "NX_SERVICE_TOKEN": "root-token-from-creds-deadbeef",
        }
        sup = _make_supervisor(config_dir, clock, creds=creds)
        assert sup._migration_pg_probe() is readiness.PgActivity.UNAVAILABLE

    def test_pg_probe_unwinds_promptly_when_psql_hangs(
        self,
        config_dir: Path,
        clock: _FakeClock,
    ) -> None:
        """nexus-cd1k0.19 review round 2, finding 5: _run_psql had NO
        timeout, so an unresponsive local psql during MIGRATING could
        block the readiness monitor's per-tick pg_probe unboundedly,
        making stop_check invisible for that whole duration. Real
        subprocess that sleeps well past _PG_PROBE_TIMEOUT (3s) -- the
        probe must still return (UNAVAILABLE, via TimeoutExpired ->
        the existing broad except) well under the OLD unbounded
        behavior, and comfortably under _SUPERVISOR_STOP_GRACE."""
        import stat

        import nexus.daemon.readiness as readiness
        from nexus.daemon.storage_service_daemon import (
            _PG_PROBE_TIMEOUT,
            _SUPERVISOR_STOP_GRACE,
        )

        fake_psql = config_dir / "fake-psql-that-hangs.sh"
        fake_psql.write_text("#!/bin/sh\nsleep 60\necho 't'\n", encoding="utf-8")
        fake_psql.chmod(fake_psql.stat().st_mode | stat.S_IEXEC)

        creds = {
            "NX_DB_URL": "jdbc:...",
            "NX_DB_USER": "svc",
            "NX_DB_PASS": "pass",
            "NX_DB_ADMIN_URL": "jdbc:...",
            "NX_DB_ADMIN_USER": "admin",
            "NX_DB_ADMIN_PASS": "adminpass",
            "PG_PORT": "15432",
            "PG_DATA": str(config_dir / "pgdata"),
            "NX_SERVICE_TOKEN": "root-token-from-creds-deadbeef",
        }
        sup = _make_supervisor(config_dir, clock, creds=creds)

        fake_bins = SimpleNamespace(psql=fake_psql)
        t0 = time.monotonic()
        with patch(
            "nexus.db.pg_provision.discover_pg_binaries", return_value=fake_bins
        ):
            result = sup._migration_pg_probe()
        elapsed = time.monotonic() - t0

        assert result is readiness.PgActivity.UNAVAILABLE
        assert elapsed < _SUPERVISOR_STOP_GRACE, (
            f"an unresponsive psql must not block the pg_probe past the "
            f"outer stop grace; took {elapsed:.2f}s"
        )
        # Bounded specifically by _PG_PROBE_TIMEOUT, not merely "eventually".
        assert elapsed < _PG_PROBE_TIMEOUT + 2.0, (
            f"pg_probe took {elapsed:.2f}s, not bounded by _PG_PROBE_TIMEOUT "
            f"({_PG_PROBE_TIMEOUT}s)"
        )

    def test_skips_when_a_live_engine_is_found(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """nexus-8vp0i review round 2 (substantive-critic Critical 1): the
        liveness gate must skip BEFORE any psql call when the injected scan
        reports a live engine — no terminate, no release, WARNING logged."""
        scan_calls: list[tuple[Path, Path]] = []

        def fake_scan(cd: Path, bp: Path) -> list[tuple[int, str]]:
            scan_calls.append((cd, bp))
            return [(99999, "/fake/nexus-service --port 18080")]

        sup = _make_supervisor(config_dir, clock, engine_liveness_scan=fake_scan)

        with patch("nexus.db.pg_provision.discover_pg_binaries") as discover:
            sup._release_stale_changelog_lock(reason="test")
            discover.assert_not_called()
        assert scan_calls == [(config_dir, Path("/fake/nexus-service"))]

    def test_skips_when_pg_probe_reports_executing(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """The process-table scan can miss a live holder outside this
        config_dir's own stack (e.g. a standalone engine run against the
        same cluster) — the PG probe is the second, independent check."""
        import nexus.daemon.readiness as readiness

        sup = _make_supervisor(config_dir, clock)  # default scan: no live engine

        with (
            patch.object(
                sup, "_migration_pg_probe", return_value=readiness.PgActivity.EXECUTING
            ),
            patch("nexus.db.pg_provision.discover_pg_binaries") as discover,
        ):
            sup._release_stale_changelog_lock(reason="test")
            discover.assert_not_called()

    def test_scan_failure_does_not_proceed(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """A liveness-scan failure is NOT evidence of 'no live engine' — it
        must degrade to skipping cleanup, not to proceeding as if the scan
        had come back clean."""

        def failing_scan(cd: Path, bp: Path) -> list[tuple[int, str]]:
            raise RuntimeError("process table unreadable")

        sup = _make_supervisor(config_dir, clock, engine_liveness_scan=failing_scan)

        with patch("nexus.db.pg_provision.discover_pg_binaries") as discover:
            sup._release_stale_changelog_lock(reason="test")  # must not raise
            discover.assert_not_called()

    def test_proceeds_and_logs_terminated_pids_when_gate_clears(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """nexus-8vp0i review round 2 (code-review-expert Significant 2):
        once the liveness gate clears (no live engine, probe not
        EXECUTING), the terminate/release SQL runs and the WARNING names
        exactly which pids were terminated — not discarded."""
        import nexus.daemon.readiness as readiness
        import nexus.daemon.storage_service_daemon as ssd_mod

        def fake_run_psql(
            psql_bin, host, port, dbname, user, password, sql, *, psql_runner=None
        ):
            import subprocess as _sp

            if "SELECT lockedby, lockgranted" in sql:
                return _sp.CompletedProcess(
                    args=[],
                    returncode=0,
                    stdout="svc@host|2026-08-29 12:00:00\n",
                    stderr="",
                )
            if "pg_terminate_backend" in sql:
                return _sp.CompletedProcess(
                    args=[],
                    returncode=0,
                    stdout="4242|t\n4343|t\n",
                    stderr="",
                )
            if "UPDATE public.databasechangeloglock" in sql:
                return _sp.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
            raise AssertionError(f"unexpected SQL: {sql}")

        sup = _make_supervisor(config_dir, clock)  # default: no live engine

        with (
            patch.object(
                sup, "_migration_pg_probe", return_value=readiness.PgActivity.IDLE
            ),
            patch("nexus.db.pg_provision.discover_pg_binaries") as discover,
            patch("nexus.health._run_psql", side_effect=fake_run_psql),
            patch.object(ssd_mod, "_log") as log_mock,
        ):
            discover.return_value.psql = Path("/fake/psql")
            sup._release_stale_changelog_lock(reason="test_reason")

        released_calls = [
            call
            for call in log_mock.warning.call_args_list
            if call.args
            and call.args[0] == "storage_service_stale_changelog_lock_released"
        ]
        assert len(released_calls) == 1
        assert released_calls[0].kwargs["terminated_pids"] == [4242, 4343]
        assert released_calls[0].kwargs["lockedby"] == "svc@host"
        assert released_calls[0].kwargs["reason"] == "test_reason"


class TestWaitForServiceReadyMigrationAware:
    """_wait_for_service_ready: end-to-end wiring of the readiness monitor
    into the supervisor (nexus-8vp0i / GH #1486). Real wall-clock, kept to
    sub-second budgets exactly like the pre-existing
    test_loud_failure_when_service_unreachable (timeout=0.5) — only the
    module-level MIGRATING bounds are monkeypatched down so a migration
    stall test does not take 600 real seconds.
    """

    def test_healthy_fast_boot_returns_without_raising(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=51000)
        with patch.object(sup, "_probe_service_health", return_value=HealthProbe.OK):
            sup._wait_for_service_ready(fake_proc, 19999, timeout=0.5)  # must not raise

    def test_process_exit_keeps_the_historical_message(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=51001, returncode=7)
        with (
            patch.object(
                sup, "_probe_service_health", return_value=HealthProbe.UNKNOWN
            ),
            patch.object(sup, "_release_stale_changelog_lock"),
        ):
            with pytest.raises(StorageServiceStartError, match="exited with code 7"):
                sup._wait_for_service_ready(fake_proc, 19999, timeout=0.5)

    def test_process_exit_reports_the_engines_own_error_line(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """nexus-qk6p6: the engine names why it refused to start in its own
        log. The supervisor's error carries that line and the log's path, so
        ``--foreground`` and the supervisor log both show the reason. Lines
        from before this spawn's offset belong to an earlier boot."""
        sup = _make_supervisor(config_dir, clock)
        sup._log_path.parent.mkdir(parents=True, exist_ok=True)
        earlier = (
            "2026-10-09 08:00:00,000 ERROR [main] d.n.service.Main - "
            'event=earlier_boot error="old"\n'
        )
        sup._log_path.write_text(earlier, encoding="utf-8")
        sup._log_offset_at_spawn = len(earlier.encode())
        with sup._log_path.open("a", encoding="utf-8") as fh:
            fh.write(
                "2026-10-11 02:10:03,114 ERROR [main] d.n.service.Main - "
                'event=pg_session_env_invalid error="NX_SEARCH_PCI_SWEEP_SECONDS=10 '
                'must be in 60..3600"\n'
                "\tat dev.nexus.service.Main.main(Main.java:166)\n"
            )
        fake_proc = _FakeProc(pid=51002, returncode=1)
        with (
            patch.object(
                sup, "_probe_service_health", return_value=HealthProbe.UNKNOWN
            ),
            patch.object(sup, "_release_stale_changelog_lock"),
        ):
            with pytest.raises(StorageServiceStartError) as exc_info:
                sup._wait_for_service_ready(fake_proc, 19999, timeout=0.5)

        msg = str(exc_info.value)
        assert "exited with code 1" in msg
        assert "NX_SEARCH_PCI_SWEEP_SECONDS=10 must be in 60..3600" in msg
        assert str(sup._log_path) in msg
        assert "earlier_boot" not in msg
        assert "Main.java:166" not in msg

    def test_process_exit_triggers_stale_lock_cleanup(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """nexus-8vp0i review round 2 (code-review-expert Significant 1): a
        JVM crash mid-changeset is exactly the exit shape that leaves
        databasechangeloglock stuck — process-exit must trigger cleanup
        too, not only a readiness-timeout kill."""
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=51001, returncode=137)

        cleanup_calls: list[str] = []
        with (
            patch.object(
                sup, "_probe_service_health", return_value=HealthProbe.UNKNOWN
            ),
            patch.object(
                sup,
                "_release_stale_changelog_lock",
                side_effect=lambda reason: cleanup_calls.append(reason),
            ),
        ):
            with pytest.raises(StorageServiceStartError, match="exited with code 137"):
                sup._wait_for_service_ready(fake_proc, 19999, timeout=0.5)

        assert cleanup_calls == ["process_exited"]

    def test_plain_timeout_keeps_the_historical_message(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """No migration marker ever seen -> PRE_MIGRATION stall -> the exact
        pre-nexus-8vp0i wording (operators and any external tooling key on
        it)."""
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=NEVER_ALIVE_PID)  # the readiness failure SIGTERMs its group for real
        with (
            patch.object(
                sup, "_probe_service_health", return_value=HealthProbe.UNKNOWN
            ),
            patch.object(sup, "_release_stale_changelog_lock"),
        ):
            with pytest.raises(
                StorageServiceStartError,
                match=r"did not become healthy .* within 1s",
            ):
                sup._wait_for_service_ready(fake_proc, 19999, timeout=1.0)

    def test_migration_stall_raises_migration_specific_message_and_cleans_up(
        self, config_dir: Path, clock: _FakeClock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import nexus.daemon.storage_service_daemon as ssd_mod
        import nexus.daemon.readiness as readiness

        monkeypatch.setattr(ssd_mod, "_MIGRATION_STALL_TIMEOUT", 0.2)
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=NEVER_ALIVE_PID)  # the readiness failure SIGTERMs its group for real

        log_lines = iter([[_SCHEMA_MIGRATOR_LINE + "event=schema_migration_start"]])

        def fake_log_reader() -> list[str]:
            return next(log_lines, [])

        cleanup_calls: list[str] = []
        # IDLE (not UNAVAILABLE): the probe IS available but finds nothing
        # executing, so the 600s-equivalent (monkeypatched to 0.2s) stall
        # bound applies. UNAVAILABLE would widen to the 3600s log-only bound
        # instead — not the branch this test targets.
        with (
            patch.object(
                sup, "_probe_service_health", return_value=HealthProbe.UNKNOWN
            ),
            patch.object(sup, "_build_log_tailer", return_value=fake_log_reader),
            patch.object(
                sup, "_migration_pg_probe", return_value=readiness.PgActivity.IDLE
            ),
            patch.object(
                sup,
                "_release_stale_changelog_lock",
                side_effect=lambda reason: cleanup_calls.append(reason),
            ),
        ):
            with pytest.raises(StorageServiceStartError, match="migration stalled"):
                sup._wait_for_service_ready(fake_proc, 19999, timeout=60.0)

        assert "readiness_timeout" in cleanup_calls

    def test_a_running_migration_is_recorded_for_other_commands_and_cleared_when_ready(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """nexus-mjmjl: while the engine migrates, the supervisor writes the
        record that ``nx doctor`` and ``nx upgrade`` read to say a migration
        is running; once the engine answers, the record is gone."""
        import nexus.daemon.readiness as readiness
        from nexus.daemon import migration_status
        from nexus.progress import boot_work

        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=51010)
        log_lines = iter([[_SCHEMA_MIGRATOR_LINE + "event=schema_migration_start"]])
        seen_during: list[str | None] = []

        def health(_port: int) -> HealthProbe:
            if len(seen_during) < 3:
                lines = boot_work.notice(config_dir)
                seen_during.append(lines[0] if lines else None)
                return HealthProbe.UNKNOWN
            return HealthProbe.OK

        with (
            patch.object(sup, "_probe_service_health", side_effect=health),
            patch.object(sup, "_build_log_tailer", return_value=lambda: next(log_lines, [])),
            patch.object(sup, "_migration_pg_probe", return_value=readiness.PgActivity.EXECUTING),
        ):
            sup._wait_for_service_ready(fake_proc, 19999, timeout=60.0)

        assert any(line and line.startswith("The engine is migrating its database") for line in seen_during)
        assert boot_work.notice(config_dir) == []
        assert not migration_status.status_path(config_dir).exists()

    def test_a_migration_that_ends_in_a_crash_leaves_no_record(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """nexus-mjmjl: the record is cleared on every way the wait ends, not
        only on success: here the engine exits mid-migration."""
        import nexus.daemon.readiness as readiness
        from nexus.daemon import migration_status

        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=51011)
        log_lines = iter([[_SCHEMA_MIGRATOR_LINE + "event=schema_migration_start"]])
        polls = {"n": 0}

        def poll() -> int | None:
            polls["n"] += 1
            if polls["n"] == 3:
                assert migration_status.status_path(config_dir).exists(), "recorded while migrating"
            return 137 if polls["n"] >= 3 else None

        fake_proc.poll = poll  # type: ignore[method-assign]
        with (
            patch.object(sup, "_probe_service_health", return_value=HealthProbe.UNKNOWN),
            patch.object(sup, "_build_log_tailer", return_value=lambda: next(log_lines, [])),
            patch.object(sup, "_migration_pg_probe", return_value=readiness.PgActivity.EXECUTING),
            patch.object(sup, "_release_stale_changelog_lock"),
        ):
            with pytest.raises(StorageServiceStartError, match="exited with code 137"):
                sup._wait_for_service_ready(fake_proc, 19999, timeout=60.0)
        assert polls["n"] >= 3
        assert not migration_status.status_path(config_dir).exists()

    def test_waiting_for_lock_never_triggers_cleanup_on_its_own(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """nexus-8vp0i review round 2 (substantive-critic Critical 1): a
        live holder must NEVER be terminated. 'Waiting for changelog lock'
        alone must NOT trigger cleanup — the lock may be legitimately held
        by a still-running engine (macOS has no PR_SET_PDEATHSIG, so an
        orphaned-but-alive engine from a dead supervisor is reachable
        there). Liquibase gives up on its own after its 10-minute
        changeLogLockWaitTime with a LockException, which exits THIS
        process non-zero — that is the ReadinessProcessExitedError path,
        which DOES clean up (see test_process_exit_triggers_stale_lock_
        cleanup). TickResult.waiting_for_lock is still reported (observed
        via the progress log), just never wired to a cleanup call."""
        import nexus.daemon.readiness as readiness

        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=51004)

        # Every tick reports 'Waiting for changelog lock' — a sustained,
        # not just one-off, observation — right up until health turns OK.
        log_batches = iter(
            [
                ["Waiting for changelog lock"],
                ["Waiting for changelog lock"],
                ["Waiting for changelog lock"],
            ]
        )

        def fake_log_reader() -> list[str]:
            return next(log_batches, [])

        health_answers = iter(
            [HealthProbe.UNKNOWN, HealthProbe.UNKNOWN, HealthProbe.OK]
        )

        def fake_health(port: int | None = None) -> HealthProbe:
            return next(health_answers, HealthProbe.OK)

        with (
            patch.object(sup, "_probe_service_health", side_effect=fake_health),
            patch.object(sup, "_build_log_tailer", return_value=fake_log_reader),
            patch.object(
                sup, "_migration_pg_probe", return_value=readiness.PgActivity.IDLE
            ),
            patch.object(sup, "_release_stale_changelog_lock") as cleanup,
            patch_time("nexus.daemon.storage_service_daemon", "sleep"),
        ):
            sup._wait_for_service_ready(fake_proc, 19999, timeout=60.0)

        cleanup.assert_not_called()


class TestWaitForServiceReadyRespondsToStopRequested:
    """nexus-cd1k0.19: a SIGTERM/SIGINT arriving while the supervisor is
    still waiting for readiness (a real migration can leave /health
    unreachable for 20+ minutes) was previously invisible until the wait
    finished or timed out on its own — nothing inside start()/
    _wait_for_service_ready()/readiness.wait_ready() ever read
    stop_requested; only the run loop's OWN while-condition did, AFTER
    start() had already returned. Real child process throughout (never
    becomes ready): the whole point is proving the wait unwinds PROMPTLY,
    not merely that a mocked probe eventually notices."""

    def test_stop_requested_mid_wait_kills_the_proc_and_raises_stop_requested(
        self,
        config_dir: Path,
        clock: _FakeClock,
    ) -> None:
        import threading

        from nexus.daemon import readiness

        sup = _make_supervisor(config_dir, clock)
        proc = subprocess.Popen(  # noqa: S603 — fixed argv, this interpreter
            [CHILD_PYTHON, "-c", "import time; time.sleep(120)"],
            **OWN_GROUP,
        )
        stop_requested = threading.Event()

        def stop_soon() -> None:
            time.sleep(0.2)
            stop_requested.set()

        threading.Thread(target=stop_soon, daemon=True).start()

        t0 = time.monotonic()
        with (
            patch.object(
                sup, "_probe_service_health", return_value=HealthProbe.UNREADY
            ),
            patch.object(
                sup, "_migration_pg_probe", return_value=readiness.PgActivity.IDLE
            ),
        ):
            with pytest.raises(readiness.ReadinessStopRequestedError):
                sup._wait_for_service_ready(
                    proc, 19999, timeout=600.0, stop_requested=stop_requested
                )
        elapsed = time.monotonic() - t0

        assert elapsed < 5.0, (
            f"a stop request must unwind the readiness wait promptly, not "
            f"wait out the 600s timeout; took {elapsed:.2f}s"
        )
        try:
            rc = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            pytest.fail("the not-yet-ready process must be killed on a stop request")
        assert rc is not None

    def test_no_stop_requested_is_unaffected(
        self,
        config_dir: Path,
        clock: _FakeClock,
    ) -> None:
        """stop_requested=None (the default) must behave exactly as
        before — the happy-path healthy-boot case is unaffected."""
        sup = _make_supervisor(config_dir, clock)
        fake_proc = _FakeProc(pid=51050)
        with patch.object(sup, "_probe_service_health", return_value=HealthProbe.OK):
            sup._wait_for_service_ready(fake_proc, 19999, timeout=0.5)  # must not raise

    def test_full_supervise_loop_stops_cleanly_mid_slow_start(
        self,
        config_dir: Path,
        clock: _FakeClock,
    ) -> None:
        """End-to-end through _supervise_until_stopped: exit code 0, not a
        crash, and the run loop's own try/finally tail (nexus-cd1k0.18)
        still runs sup.stop() exactly once."""
        import threading

        from nexus.daemon import storage_service_daemon as ssd
        from nexus.daemon import readiness

        sup = _make_supervisor(config_dir, clock, supervised=True)
        proc = subprocess.Popen(  # noqa: S603
            [CHILD_PYTHON, "-c", "import time; time.sleep(120)"],
            **OWN_GROUP,
        )
        stop_requested = threading.Event()

        def fake_start_locked(self, *, stop_requested=None):  # noqa: ANN001
            self._proc = proc
            self._wait_for_service_ready(
                proc, 19999, timeout=600.0, stop_requested=stop_requested
            )
            raise AssertionError("readiness never succeeds in this test")

        def stop_soon() -> None:
            time.sleep(0.2)
            stop_requested.set()

        threading.Thread(target=stop_soon, daemon=True).start()

        t0 = time.monotonic()
        with (
            patch.object(type(sup), "_start_locked", fake_start_locked),
            patch.object(
                sup, "_probe_service_health", return_value=HealthProbe.UNREADY
            ),
            patch.object(
                sup, "_migration_pg_probe", return_value=readiness.PgActivity.IDLE
            ),
        ):
            exit_code = ssd._supervise_until_stopped(sup, stop_requested, lambda: None)
        elapsed = time.monotonic() - t0

        assert exit_code == 0, (
            "a stop mid-start is a CLEAN stand-down, not a crash — a "
            "non-zero exit would trip the OS unit's restart policy"
        )
        assert elapsed < 5.0
        try:
            rc = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            pytest.fail("the not-yet-ready engine must be killed and reaped")
        assert rc is not None


class TestStartLockedReleasesStaleLockBeforeSpawn:
    def test_release_stale_lock_called_before_spawn(
        self, config_dir: Path, clock: _FakeClock
    ) -> None:
        """Step 1.5 (nexus-8vp0i): the stale-changelog-lock cleanup must run
        AFTER _ensure_pg_running and BEFORE _spawn_service."""
        sup = _make_supervisor(config_dir, clock)
        order: list[str] = []

        sup._ensure_pg_running = lambda: order.append("ensure_pg")  # type: ignore[method-assign]
        sup._release_stale_changelog_lock = lambda reason: order.append(  # type: ignore[method-assign]
            f"release_lock:{reason}"
        )

        def _fake_spawn() -> tuple[Any, int]:
            order.append("spawn_service")
            return _FakeProc(pid=51005), 18078

        sup._spawn_service = _fake_spawn  # type: ignore[method-assign]
        stub_supervisor = MagicMock()
        stub_supervisor.record.generation = 1
        sup._supervisor = stub_supervisor

        with (
            patch.object(sup, "_wait_for_service_ready"),
            patch.object(sup, "_publish"),
        ):
            sup._start_locked()

        assert order == ["ensure_pg", "release_lock:pre_spawn", "spawn_service"]
