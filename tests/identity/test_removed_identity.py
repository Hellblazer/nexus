# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-fban1
"""A client that still holds an identity retention removed (nexus-fban1: a leased ephemeral 30 days past its lapse, the
holder's host asleep longer than that). Its token is long expired and the engine answers 404 to the identity. Tenant-free:
a fake engine, a fake process table, no network."""
from __future__ import annotations

from pathlib import Path

import pytest

from nexus.identity.binder import LaunchFacts, SessionBinder
from nexus.identity.token_file import identity_dir
from nexus.mcp.identity_lease import IdentityLease, ProcessSession, resume_only
from tests.identity.codex_machine import T0
from tests.identity.fake_engine import FakeEngine
from tests.identity.fakes import HOST, FakeProcesses

ASLEEP_S = 31 * 86_400.0


def _process_lease(tmp_path: Path, engine: FakeEngine, now: list[float], *, resumable: bool,
                   pid: int = 4001) -> IdentityLease:
    """An MCP server's own lease (no SessionStart hook): a standalone server, or a Codex thread when *resumable*."""
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(pid, T0, registry=False)
    facts = ProcessSession(session_id="16303603-01a6-4d9b-81ca-984bdd1d350a", name="example", host=HOST, pid=pid,
                           started_at=pid * 1000, proc_start=T0, resumable=resumable)
    return IdentityLease(client_factory=lambda: engine, config_dir=tmp_path / "config", process_session=facts,
                         procs=procs, clock=lambda: now[0], client_version="1")


@pytest.mark.parametrize("resumable", [False, True], ids=["standalone server", "codex thread"])
def test_a_server_that_wakes_to_a_removed_identity_binds_a_new_one(tmp_path: Path, resumable: bool) -> None:
    engine, now = FakeEngine(), [1_000_000.0]
    lease = _process_lease(tmp_path, engine, now, resumable=resumable)
    lease.tick()
    first = lease.identity
    assert first is not None

    engine.remove(first)
    now[0] += ASLEEP_S
    woke = lease.tick()
    assert woke.error is None and lease.identity not in (None, first) and not lease.superseded
    now[0] += 61
    assert lease.tick().renewed


def test_a_codex_thread_first_looked_at_after_the_wake_gets_its_new_identity_at_the_next_call(tmp_path: Path) -> None:
    """The prompt-time mailbox look (RDR-268) makes no identity, so it leaves the woken thread without one until a call."""
    engine, now = FakeEngine(), [1_000_000.0]
    lease = _process_lease(tmp_path, engine, now, resumable=True)
    lease.tick()
    first = lease.identity
    assert first is not None

    engine.remove(first)
    now[0] += ASLEEP_S
    with resume_only():
        lease.ensure_live()
    assert lease.identity is None and not engine.records and not lease.due()

    lease.ensure_live()
    assert lease.identity not in (None, first)


def test_a_codex_thread_resumed_after_its_identity_was_removed_gets_a_new_one(tmp_path: Path) -> None:
    engine, now = FakeEngine(), [1_000_000.0]
    closed = _process_lease(tmp_path, engine, now, resumable=True)
    closed.tick()
    first = closed.identity
    assert first is not None

    engine.remove(first)
    now[0] += ASLEEP_S
    resumed = _process_lease(tmp_path, engine, now, resumable=True, pid=4002)
    resumed.tick()
    assert resumed.identity not in (None, first)


def test_a_claude_session_that_wakes_to_a_removed_identity_keeps_running_and_its_next_clear_binds_a_new_one(
        tmp_path: Path) -> None:
    """A Claude-owned lease binds through the SessionStart hook only: until then the heartbeat is refused and says so."""
    engine, now = FakeEngine(), [1_000_000.0]
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(100, T0, started_at=100_000, session_id="sid-1")
    binder = SessionBinder(client=engine, procs=procs, identity_dir=identity_dir(tmp_path / "config"))

    def hook(source: str, session_id: str) -> str | None:
        return binder.bind(LaunchFacts(source=source, session_id=session_id, host=HOST, claude_pid=100, proc_start=T0,
                                       started_at=100_000, entrypoint="cli")).identity

    first = hook("startup", "sid-1")
    lease = IdentityLease(client_factory=lambda: engine, config_dir=tmp_path / "config", claude_pid=100, procs=procs,
                          clock=lambda: now[0], client_version="1", sleep=lambda s: None)
    assert lease.tick().renewed and lease.identity == first

    engine.remove(first)
    now[0] += ASLEEP_S
    records = set(engine.records)
    woke = lease.tick()
    assert "unknown_identity" in (woke.error or "") and not woke.renewed and not lease.superseded
    assert lease.identity == first and set(engine.records) == records, "a heartbeat of a Claude session mints nothing"

    procs.set_session(100, "sid-2")
    second = hook("clear", "sid-2")
    assert second not in (None, first)
    now[0] += 61
    rebound = lease.tick()
    assert rebound.error is None and rebound.renewed and lease.identity == second
