# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-hxa24
"""The edges of ``thread_identity`` that the journey tests do not reach: the production lease builder, the mint with no
token, a drain that raises, the renewal loop, a failed install and the teardown before the subscription module exists.
Tenant-free: no engine, no network."""
from __future__ import annotations

import sys
import threading
from types import SimpleNamespace

import pytest
from mcp.server.mcpserver import MCPServer

from nexus.mcp import identity_lease, thread_identity
from tests.identity.codex_machine import THREAD_A, THREAD_B, FakeScratch

SID_A = thread_identity.thread_session_id(THREAD_A)


def test_the_production_lease_builder_makes_a_resumable_lease_scoped_to_its_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}
    session = identity_lease.ProcessSession(session_id=SID_A, name="codex-x", host="h", pid=1, started_at=2, proc_start="t",
                                            resumable=True)

    def process_session(host: str, session_id: str, *, name: str, resumable: bool = False):
        seen.update(host=host, session_id=session_id, name=name, resumable=resumable)
        return session

    class _Lease:
        def __init__(self, **kwargs) -> None:
            seen["lease"] = kwargs

    monkeypatch.setattr(identity_lease, "process_session", process_session)
    monkeypatch.setattr(identity_lease, "IdentityLease", _Lease)
    lease = thread_identity._build_lease("codex")(THREAD_A)  # noqa: SLF001
    assert isinstance(lease, _Lease)
    assert seen["session_id"] == SID_A and seen["name"] == f"codex-{THREAD_A[:8]}"
    assert seen["resumable"] is True, "a thread's identity outlives the process that served it"
    kwargs = seen["lease"]
    assert kwargs["process_session"] is session and kwargs["notify_scope"] == SID_A and kwargs["close_client"] is True


def test_the_production_lease_builder_makes_none_when_the_os_will_not_say_when_the_process_started(monkeypatch) -> None:
    monkeypatch.setattr(identity_lease, "process_session", lambda *a, **k: None)
    assert thread_identity._build_lease("codex")(THREAD_A) is None  # noqa: SLF001


def test_a_scratch_mint_that_returns_no_token_is_an_error_that_names_the_session(monkeypatch) -> None:
    from nexus.db import t1  # noqa: PLC0415

    monkeypatch.setattr(t1, "mint_t1_session_token", lambda session_id, context: {"session_token": ""})
    with pytest.raises(RuntimeError, match=rf"returned no session token for session '{SID_A}'"):
        thread_identity._mint_scratch_token(SID_A)  # noqa: SLF001
    monkeypatch.setattr(t1, "mint_t1_session_token", lambda session_id, context: {"session_token": "tok"})
    assert thread_identity._mint_scratch_token(SID_A) == "tok"  # noqa: SLF001


def test_a_drain_that_raises_still_closes_the_store_and_a_close_that_raises_does_not_escape() -> None:
    def explode(session_id: str, store) -> None:
        raise RuntimeError("T2 is down")

    identities = thread_identity.ThreadIdentities(None, host="codex", build_scratch=FakeScratch, drain=explode)
    store = FakeScratch(SID_A)
    identities._drain_one(SID_A, store)  # noqa: SLF001
    assert store.closed

    class _NoClose:
        pass

    identities._drain_one(SID_A, _NoClose())  # noqa: SLF001 — a store with no close is let go all the same


def test_the_renewal_loop_ticks_the_leases_that_are_due_and_only_those(monkeypatch) -> None:
    ticked: list[str] = []

    class _Lease:
        def __init__(self, name: str, due: bool) -> None:
            self.name, self._due = name, due

        def due(self) -> bool:
            return self._due

        def tick(self) -> None:
            ticked.append(self.name)

    identities = thread_identity.ThreadIdentities(None, host="codex")
    identities._leases.update({THREAD_A: _Lease("a", True), THREAD_B: _Lease("b", False)})  # noqa: SLF001
    monkeypatch.setattr(thread_identity, "POLL_S", 0.0)
    done = threading.Event()
    original = _Lease.tick

    def tick_then_stop(self) -> None:
        original(self)
        identities._stop.set()  # noqa: SLF001
        done.set()

    monkeypatch.setattr(_Lease, "tick", tick_then_stop)
    worker = threading.Thread(target=identities._run, daemon=True)  # noqa: SLF001
    worker.start()
    assert done.wait(10), "the loop never reached the due lease"
    worker.join(10)
    assert not worker.is_alive() and ticked == ["a"]


def test_an_install_that_fails_leaves_the_server_running_without_the_thread_scope(monkeypatch) -> None:
    monkeypatch.setenv("NX_MCP_HOST", "codex")

    def refuse(server, **kwargs):
        raise RuntimeError("no engine config")

    monkeypatch.setattr(thread_identity, "install", refuse)
    assert thread_identity.install_if_codex(MCPServer("probe")) is None


def test_letting_a_thread_go_before_the_subscription_module_exists_detaches_nothing(monkeypatch) -> None:
    monkeypatch.delitem(sys.modules, "nexus.mcp.subscriptions", raising=False)
    assert thread_identity.ThreadIdentities._detach_subscription_sets([THREAD_A, THREAD_B]) == []  # noqa: SLF001
    monkeypatch.setitem(sys.modules, "nexus.mcp.subscriptions",
                        SimpleNamespace(detach_cached=lambda session_id, keep=None: object() if session_id == SID_A else None))
    out = thread_identity.ThreadIdentities._detach_subscription_sets([THREAD_A, THREAD_A, THREAD_B])  # noqa: SLF001
    assert [session_id for session_id, _ in out] == [SID_A], "once per thread, and only the thread that had a set"


def test_a_late_shutdown_of_a_replaced_lease_does_not_clear_its_threads_new_set(tmp_path) -> None:
    """nexus-hxa24 (the 2026-12-15 known gap). A thread that comes back waits for its evicted lease's release to settle,
    but only up to RELEASE_WAIT_S; past that the new lease is built while the old one still shuts down. The old lease's
    None must not reach the set that now listens for the new one: notices are scoped to the thread's CURRENT lease."""
    from tests.identity.codex_machine import T0, Machine
    from tests.identity.fakes import HOST

    machine = Machine(tmp_path)

    def lease_for(pid: int, session_id: str) -> identity_lease.IdentityLease:
        machine.procs.start(pid, T0, registry=False)
        facts = identity_lease.ProcessSession(session_id=session_id, name="codex-x", host=HOST, pid=pid,
                                              started_at=pid * 1000, proc_start=T0)
        return identity_lease.IdentityLease(client_factory=lambda: machine.engine, config_dir=tmp_path / f"config{pid}",
                                            process_session=facts, procs=machine.procs, clock=lambda: machine.now[0],
                                            client_version="1", notify_scope="thread-a")

    heard: list[str | None] = []
    identity_lease.add_identity_listener(heard.append, scope="thread-a")
    old = lease_for(4101, "26303603-01a6-4d9b-81ca-984bdd1d350a")
    try:
        old.tick()
        assert old.bound and heard[-1] == old.identity, heard
        new = lease_for(4102, "36303603-01a6-4d9b-81ca-984bdd1d350a")  # built past the release wait: the old one lingers
        new.tick()
        assert new.bound and heard[-1] == new.identity, heard
        old.shutdown(wait_for_claude=False)  # the late release finishes
        assert heard[-1] == new.identity, f"the replaced lease's shutdown cleared the thread's set: {heard}"
        new.shutdown(wait_for_claude=False)
        assert heard[-1] is None, "the current lease letting go still reaches the set"
    finally:
        identity_lease.remove_identity_listener(heard.append)
