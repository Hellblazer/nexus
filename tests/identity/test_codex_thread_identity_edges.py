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

from nexus.mcp import identity_lease, subscriptions, thread_identity
from tests.identity.codex_machine import T0, THREAD_A, THREAD_B, FakeScratch, Machine
from tests.identity.fakes import HOST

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



class _T1:
    """The part of a T1 store the subscription cache reads and writes."""

    def __init__(self) -> None:
        self.entries: list[dict] = []

    def list_entries(self) -> list[dict]:
        return list(self.entries)

    def put(self, content: str, *, tags: str = "") -> str:
        self.entries.append({"content": content, "tags": tags, "id": str(len(self.entries))})
        return str(len(self.entries) - 1)

    def delete(self, entry_id: str) -> bool:
        return True


@pytest.fixture
def thread_a_set(tmp_path):
    """THREAD_A's subscription set, keyed as the server keys it, and a builder of THREAD_A's leases as production builds
    them (one session id, resumable, one process, notify scope the thread's session id)."""
    machine = Machine(tmp_path)
    machine.procs.start(4101, T0, registry=False)
    built: list[identity_lease.IdentityLease] = []

    def lease() -> identity_lease.IdentityLease:
        facts = identity_lease.ProcessSession(session_id=SID_A, name="codex-x", host=HOST, pid=4101, started_at=4_101_000,
                                              proc_start=T0, resumable=True)
        built.append(identity_lease.IdentityLease(client_factory=lambda: machine.engine, config_dir=tmp_path / "config",
                                                  process_session=facts, procs=machine.procs,
                                                  clock=lambda: machine.now[0], client_version="1", notify_scope=SID_A))
        return built[-1]

    subscriptions.reset_cache()
    subs = subscriptions.get_or_load(_T1(), SID_A, store_factory=lambda: None)
    try:
        yield subs, lease
    finally:
        for each in built:
            each.shutdown(wait_for_claude=False)
        subscriptions.reset_cache()


def test_a_late_shutdown_of_a_replaced_lease_does_not_clear_its_threads_new_set(thread_a_set) -> None:
    """nexus-hxa24 (the 2026-12-15 known gap). A thread that comes back waits for its evicted lease's release only up to
    RELEASE_WAIT_S; past it the new lease binds while the old one still shuts down. The old lease's None must not reach
    the thread's set, which listens for the new lease."""
    subs, lease = thread_a_set
    old = lease()
    old.tick()
    assert old.bound and subs.identity == old.identity
    new = lease()  # built past the release wait: the old one is still closing
    new.tick()
    assert new.bound and subs.identity == new.identity
    old.shutdown(wait_for_claude=False)  # the late release finishes
    assert subs.identity == new.identity, "the replaced lease's shutdown cleared the thread's set"
    new.shutdown(wait_for_claude=False)
    assert subs.identity is None, "the current lease letting go still reaches the set"
    assert identity_lease._SCOPE_OWNERS.get(SID_A) is None, "a closing owner gives its scope up"  # noqa: SLF001


def test_a_new_lease_that_has_not_bound_does_not_silence_the_old_one(thread_a_set) -> None:
    """Ownership passes at the new lease's bind, not at its construction: a new lease that never binds (engine down,
    identity held elsewhere) leaves the old lease heard, so the set stops following an identity nobody here holds."""
    subs, lease = thread_a_set
    old = lease()
    old.tick()
    assert subs.identity == old.identity
    lease()  # built, never ticked: never bound
    old.shutdown(wait_for_claude=False)
    assert subs.identity is None, "the old lease's None was dropped for a new lease that never bound"


def test_the_new_leases_bind_restores_a_set_the_old_one_cleared_before_it(thread_a_set) -> None:
    """Before the new lease binds the old one is still heard: its None clears the set, and the new lease's bind puts the
    thread's identity back."""
    subs, lease = thread_a_set
    old = lease()
    old.tick()
    new = lease()
    old.shutdown(wait_for_claude=False)
    assert subs.identity is None
    new.tick()
    assert new.bound and subs.identity == new.identity, "the new lease's bind did not reach the set"


def test_a_replaced_lease_mid_delivery_cannot_land_after_the_new_owners_notice(thread_a_set) -> None:
    """The owner check and the delivery are one step: an old lease that passed the check and is still delivering its None
    holds the new lease's bind notice back, so the None cannot land after it."""
    subs, lease = thread_a_set
    old = lease()
    old.tick()
    new = lease()
    entered, go = threading.Event(), threading.Event()
    heard: list[str | None] = []

    def slow(identity: str | None) -> None:
        if identity is None and threading.current_thread().name == "old-release" and not go.is_set():
            entered.set()
            go.wait(5)
        heard.append(identity)

    identity_lease.add_identity_listener(slow, scope=SID_A)
    try:
        closing = threading.Thread(target=old.shutdown, kwargs={"wait_for_claude": False}, name="old-release")
        closing.start()
        assert entered.wait(5), "the old lease's None never reached the listener"
        binding = threading.Thread(target=new.tick, name="new-bind")
        binding.start()
        binding.join(0.3)  # with the check and the delivery apart, the bind notice lands here, ahead of the old None
        go.set()
        closing.join(5)
        binding.join(5)
        assert not closing.is_alive() and not binding.is_alive()
        assert new.bound and heard[-1] == new.identity, f"the old lease's None landed after the new bind: {heard}"
        assert subs.identity == new.identity
    finally:
        identity_lease.remove_identity_listener(slow)
