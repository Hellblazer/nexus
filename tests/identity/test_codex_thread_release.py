# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-c6t9v.2.16; src/nexus/mcp/thread_identity.py; src/nexus/mcp/identity_lease.py; src/nexus/identity/bind_client.py
"""A thread let go for the cap releases its ephemeral identity (RDR-268 Step 8, Sam 2026-12-18, board ask rdr268-held-thread:
"add the engine release route"). Tenant-free: a fake engine that models the release route and an older engine's refusals, a
fake process table, no network. The real-engine rows are in ``test_codex_address_recheck_engine.py``.

What it pins: eviction sends ``release`` with the lease's own token and the process as holder; another process then takes the
same identity up at once; any refusal or a failure to reach the engine keeps today's hold and never fails the eviction; a
process exit and a registry shutdown never release; a thread that returns while its release is still on the wire waits for it.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from mcp.server.mcpserver import MCPServer

from nexus.identity.bind_client import IdentityApiError, IdentityUnavailableError
from nexus.mcp import thread_identity
from nexus.mcp.identity_lease import IdentityLease, ProcessSession
from tests._mcp_inproc import call_tool
from tests.identity.codex_machine import THREAD_A, THREAD_B, FakeScratch, Machine, T0, release
from tests.identity.fakes import HOST


@pytest.fixture
def machine(tmp_path: Path):
    machine = Machine(tmp_path)
    yield machine
    release(machine)


def _who(server: MCPServer, thread: str) -> dict:
    result = call_tool(server, "whoami", meta={"threadId": thread, "sessionId": thread})
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


def _evicted(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> tuple[MCPServer, dict]:
    """Process A serves THREAD_A, then THREAD_B at a cap of one: THREAD_A is let go. Returns the server and A's whoami."""
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
    server = machine.process()
    first = _who(server, THREAD_A)
    assert _who(server, THREAD_B)["identity"] not in (None, first["identity"]), "the cap let THREAD_A go for THREAD_B"
    assert thread_identity._IDENTITIES.lease(THREAD_A) is None  # noqa: SLF001
    return server, first


def _another_process(machine: Machine, tmp_path: Path, thread: str, pid: int = 4901) -> IdentityLease:
    """A second server process's lease for *thread*: a different pid, so not the process that let the thread go."""
    machine.procs.start(pid, T0, registry=False)
    facts = ProcessSession(session_id=thread_identity.thread_session_id(thread), name="other", host=HOST, pid=pid,
                           started_at=pid * 1000, proc_start=T0, resumable=True)
    return IdentityLease(client_factory=lambda: machine.engine, config_dir=tmp_path / "config", process_session=facts,
                         procs=machine.procs, clock=lambda: machine.now[0], client_version="1", sleep=lambda s: None)


def _releases(machine: Machine) -> list[tuple]:
    return [c for c in machine.engine.ids_called("bind") if c[1] == "release"]


def test_a_thread_let_go_at_the_cap_releases_its_identity_with_its_own_token_and_process(machine: Machine, monkeypatch) -> None:
    _server, first = _evicted(machine, monkeypatch)
    sent = _releases(machine)
    assert len(sent) == 1 and sent[0][0] == first["identity"] and sent[0][2] == first["generation"], sent
    evidence = sent[0][3]
    assert (evidence["host"], evidence["pid"]) == (HOST, 4001) and evidence["started_at"], "this process, as the holder"
    assert ("release", first["token"]) in machine.engine.bind_tokens, "the lease's own token proves the holder"
    record = machine.engine.records[first["identity"]]
    assert record["state"] == "unheld" and record["holder"] is None, "the identity is free"
    assert record["generation"] == first["generation"], "a release keeps the generation"


def test_another_process_takes_a_released_thread_identity_up_at_once_with_no_verdict_and_no_second_identity(
        machine: Machine, tmp_path: Path, monkeypatch) -> None:
    _server, first = _evicted(machine, monkeypatch)
    made = len(machine.engine.ids_called("create_ephemeral"))
    record = machine.engine.records[first["identity"]]
    rows = len(machine.engine.logs[first["identity"]])
    other = _another_process(machine, tmp_path, THREAD_A)
    other.tick()
    assert other.identity == first["identity"], "the same identity, so the same address"
    assert other.generation == first["generation"] + 1 and other.held_by_text == ""
    resumes = [c for c in machine.engine.ids_called("bind") if c[1] == "resume"]
    assert len(resumes) == 1 and not resumes[0][3].get("holder_gone"), "free, so no verdict is needed"
    assert len(machine.engine.ids_called("create_ephemeral")) == made, "no second identity"
    assert record["state"] == "live" and record["holder"]["pid"] == 4901
    assert len(machine.engine.logs[first["identity"]]) == rows + 1, "one row: the resume"


def test_a_thread_that_returns_to_the_process_that_let_it_go_takes_its_own_identity_up_again(machine: Machine, monkeypatch) -> None:
    server, first = _evicted(machine, monkeypatch)
    again = _who(server, THREAD_A)
    assert again["identity"] == first["identity"] and again["generation"] == first["generation"] + 1
    assert len(machine.engine.ids_called("create_ephemeral")) == 2, "one per thread, none for the return"


@pytest.mark.parametrize("refusal", [
    pytest.param(lambda m: setattr(m.engine, "ephemeral_release", "forbidden"), id="an-engine-before-the-route-403"),
    pytest.param(lambda m: setattr(m.engine, "ephemeral_release", "not_a_seat"), id="the-repository-400-not-a-seat"),
    pytest.param(lambda m: m.engine.refuse.__setitem__("release", IdentityApiError(
        403, "identity_token_required", "token gone", {"error": "identity_token_required"})), id="an-expired-token-403"),
    pytest.param(lambda m: m.engine.refuse.__setitem__("release", IdentityApiError(
        409, "held", "held", {"error": "held"})), id="a-409-held"),
    pytest.param(lambda m: m.engine.refuse.__setitem__("release", IdentityUnavailableError("engine down")), id="no-engine"),
])
def test_a_release_the_engine_refuses_or_cannot_be_asked_keeps_the_hold_and_never_fails_the_eviction(
        machine: Machine, tmp_path: Path, monkeypatch, refusal) -> None:
    refusal(machine)
    server, first = _evicted(machine, monkeypatch)                    # the eviction itself raised nothing
    record = machine.engine.records[first["identity"]]
    assert record["state"] == "live" and record["holder"]["pid"] == 4001, "today's behaviour: open and held by this pid"
    assert _who(server, THREAD_B)["identity"], "the thread that is still served is unharmed"
    other = _another_process(machine, tmp_path, THREAD_A)
    other.tick()
    assert other.identity is None and other.held_by_text == "pid 4001", "another process waits, told who holds it"
    assert len(machine.engine.ids_called("create_ephemeral")) == 2, "and makes no second identity"


class _Scoped:
    """The engine as a client of one credential scope: a tenant-scope client drops the identity token of a bind, as
    ``IdentityClient.bind`` does."""

    def __init__(self, engine, scope: str) -> None:
        self._engine, self.scope = engine, scope

    def bind(self, identity, event, generation, evidence=None, *, token=None):
        return self._engine.bind(identity, event, generation, evidence, token=None if self.scope == "tenant" else token)

    def __getattr__(self, name):
        return getattr(self._engine, name)


def test_a_lease_whose_client_holds_the_tenant_credential_releases_with_the_process_and_no_token(
        machine: Machine, tmp_path: Path) -> None:
    """A local install's client is the tenant credential: it sends no identity token, so the lease must not give up for want of
    one (a data credential's lease does, below)."""
    machine.engine.tenant_scope = True
    machine.procs.start(4950, T0, registry=False)
    facts = ProcessSession(session_id=thread_identity.thread_session_id(THREAD_A), name="local", host=HOST, pid=4950,
                           started_at=4_950_000, proc_start=T0, resumable=True)
    lease = IdentityLease(client_factory=lambda: _Scoped(machine.engine, "tenant"), config_dir=tmp_path / "config",
                          process_session=facts, procs=machine.procs, clock=lambda: machine.now[0], client_version="1",
                          sleep=lambda s: None)
    lease.tick()
    identity = lease.identity
    lease.token = None                                                  # nothing to prove the holder with, and nothing needed
    lease.shutdown(wait_for_claude=False, release=True)
    sent = _releases(machine)
    assert len(sent) == 1 and sent[0][0] == identity and sent[0][3]["pid"] == 4950, sent
    assert machine.engine.records[identity]["state"] == "unheld"
    assert machine.engine.bind_tokens == [], "no identity token went with it"


def test_a_lease_whose_client_holds_the_data_credential_keeps_the_hold_when_it_has_no_live_token(
        machine: Machine, tmp_path: Path) -> None:
    machine.procs.start(4951, T0, registry=False)
    facts = ProcessSession(session_id=thread_identity.thread_session_id(THREAD_A), name="cloud", host=HOST, pid=4951,
                           started_at=4_951_000, proc_start=T0, resumable=True)
    lease = IdentityLease(client_factory=lambda: _Scoped(machine.engine, "data"), config_dir=tmp_path / "config",
                          process_session=facts, procs=machine.procs, clock=lambda: machine.now[0], client_version="1",
                          sleep=lambda s: None)
    lease.tick()
    identity = lease.identity
    lease.token = None
    lease.shutdown(wait_for_claude=False, release=True)
    assert _releases(machine) == [], "no token, so nothing to prove the holder with: no request is made"
    assert machine.engine.records[identity]["state"] == "live"


def test_a_process_exit_leaves_every_identity_open_and_releases_none(machine: Machine) -> None:
    server = machine.process()
    first = _who(server, THREAD_A)
    machine.exit()
    assert _releases(machine) == [], "an exit is not an eviction"
    assert machine.engine.records[first["identity"]]["state"] == "live"


class _Lease:
    """The part of a lease the registry touches, recording how it was let go."""

    bound = True

    def __init__(self, thread_id: str, pause: tuple[threading.Event, threading.Event] | None = None) -> None:
        self.thread_id, self.identity, self.pause = thread_id, f"i-{thread_id}", pause
        self.shutdowns: list[bool] = []

    def ensure_live(self) -> None:
        pass

    def due(self) -> bool:
        return False

    def tick(self) -> None:
        pass

    def shutdown(self, wait_for_claude: bool = True, release: bool = False) -> None:
        if self.pause is not None:
            paused, go = self.pause
            paused.set()
            assert go.wait(10)
        self.shutdowns.append(release)


def _registry(build) -> thread_identity.ThreadIdentities:
    return thread_identity.ThreadIdentities(build, host="codex", build_scratch=FakeScratch, drain=lambda s, st: None)


def _t(n: int) -> str:
    return f"019e0000-{n:04x}-7000-8000-{n:012x}"


def test_the_registry_lets_a_lease_go_with_release_at_eviction_and_without_it_at_shutdown(monkeypatch) -> None:
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
    leases: dict[str, _Lease] = {}

    def build(thread_id: str) -> _Lease:
        return leases.setdefault(thread_id, _Lease(thread_id))

    identities = _registry(build)
    identities.ensure(_t(1))
    identities.ensure(_t(2))                                           # _t(1) is the least recently used: evicted
    assert leases[_t(1)].shutdowns == [True], "an eviction asks for the release"
    identities.shutdown()
    assert leases[_t(2)].shutdowns == [False], "the registry's shutdown (the process is exiting) leaves the identity open"


def test_a_thread_that_returns_while_its_release_is_on_the_wire_waits_for_it_before_it_takes_the_identity_up(monkeypatch) -> None:
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)
    paused, go = threading.Event(), threading.Event()
    built: list[str] = []

    def build(thread_id: str) -> _Lease:
        built.append(thread_id)
        return _Lease(thread_id, (paused, go) if thread_id == _t(1) and built.count(_t(1)) == 1 else None)

    identities = _registry(build)
    identities.ensure(_t(1))
    evictor = threading.Thread(target=identities.ensure, args=(_t(2),))   # _t(1) goes: its release pauses
    evictor.start()
    assert paused.wait(5), "the release of the first lease is under way"
    returner = threading.Thread(target=identities.ensure, args=(_t(1),))
    returner.start()
    returner.join(0.3)
    assert returner.is_alive() and built.count(_t(1)) == 1, "the return waits: its resume must not beat the release"
    go.set()
    evictor.join(5)
    returner.join(5)
    assert not evictor.is_alive() and not returner.is_alive()
    assert built.count(_t(1)) == 2, "once the release is done the thread takes its identity up"
    assert not identities._releasing, "nothing is left waiting"  # noqa: SLF001
    identities.shutdown()


def test_a_release_that_fails_outright_does_not_leave_a_thread_waiting(monkeypatch) -> None:
    monkeypatch.setattr(thread_identity, "MAX_THREADS", 1)

    class Broken(_Lease):
        def shutdown(self, wait_for_claude: bool = True, release: bool = False) -> None:
            raise RuntimeError("shutdown blew up")

    built: list[str] = []

    def build(thread_id: str) -> _Lease:
        built.append(thread_id)
        return Broken(thread_id) if thread_id == _t(1) and built.count(_t(1)) == 1 else _Lease(thread_id)

    identities = _registry(build)
    identities.ensure(_t(1))
    with pytest.raises(RuntimeError, match="blew up"):
        identities.ensure(_t(2))
    assert not identities._releasing, "the count is settled even when the shutdown raised"  # noqa: SLF001
    assert identities.ensure(_t(1)) is not None and built.count(_t(1)) == 2, "the thread is not made to wait for nothing"
    identities.shutdown()
