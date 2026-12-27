# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Claude session's identity token that ran out while the engine was away (the 2026-12-26 power cut): the lease binds
the identity again by itself, and ``nx identity renew`` does it by hand. Against a real engine, with the data
credential the MCP server uses in cloud mode (a refresh without a live token is refused only for that one).

A token is expired on both sides: its row is backdated in PG (so a fenced write with it really fails) and the clock of
the lease is moved past the token file's expiry (so the client does not send it). The engine being away is a real
client pointed at a closed port.

The rows are independent journeys inside the ONE tenant of tests/identity/test_identity_engine_journeys.py (see
tests/identity/conftest.py). This module holds no test and mints no tenant."""
from __future__ import annotations

import os
import time
from typing import Any

import pytest
import structlog
from click.testing import CliRunner, Result

from nexus.commands.identity_cmd import identity_group
from nexus.db.t2.http_memory_store import HttpMemoryStore
from nexus.identity import token_header
from nexus.identity.bind_client import SCOPE_DATA, IdentityClient, IdentityUnavailableError, evidence_body
from nexus.identity.ops import CallerFacts, IdentityEnv
from nexus.identity.token_file import TokenFile, read_token_file, token_path, write_token_file
from nexus.mcp.identity_lease import HEARTBEAT_S, IdentityLease
from tests import _tenant_pool
from tests.identity.conftest import VERSION, World

T1 = "2026-11-17T09:00:00Z"


class _Engine:
    """The data client the lease holds: ``away`` answers every call as a closed port does, and a name in ``failing``
    fails that one call once, so a re-bind can be stopped between the lapse and the bind."""

    def __init__(self, inner: IdentityClient) -> None:
        self.inner, self.away, self.failing = inner, False, set()
        self.dead = IdentityClient("http://127.0.0.1:1", "no-engine", timeout=2.0, scope=SCOPE_DATA)

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self.inner, name)
        if not callable(attr):
            return attr

        def call(*args: Any, **kwargs: Any) -> Any:
            if self.away:
                return getattr(self.dead, name)(*args, **kwargs)
            if name in self.failing:
                self.failing.discard(name)
                raise IdentityUnavailableError("staged: the engine dropped this one call")
            return attr(*args, **kwargs)

        return call


def _lease(world: World, engine: _Engine, pid: int) -> IdentityLease:
    return IdentityLease(client_factory=lambda: engine, config_dir=world.config_dir, claude_pid=pid, procs=world.procs,
                         clock=lambda: world.now, client_version=VERSION, sleep=lambda s: None)


def _file(world: World, pid: int) -> TokenFile:
    record = read_token_file(token_path(world.identity_dir, pid, pid * 1000))
    assert record is not None and record.token
    return record


def _expire_on_engine(world: World, identity: str) -> None:
    proc = _tenant_pool.psql(
        world.state, "UPDATE nexus.identity_tokens SET expires_at = now() - interval '1 minute' "
                     "WHERE tenant_id = :'tenant' AND identity_id = :'id' RETURNING identity_id;",
        tenant=world.tenant, id=identity)
    assert proc.returncode == 0 and identity in proc.stdout, f"no token expired for {identity}: {proc.stderr}"


def _expire(world: World, identity: str, pid: int) -> str:
    """The token of *pid* runs out, on the engine and on the clock the client reads. Returns the dead token."""
    record = _file(world, pid)
    _expire_on_engine(world, identity)
    world.now = record.expires_at + 5.0
    return record.token


def _store(world: World, monkeypatch: pytest.MonkeyPatch, pid: int) -> HttpMemoryStore:
    """A T2 store as a Bash child of Claude process *pid* would build one: its token file is the identity's."""
    monkeypatch.setattr(token_header, "_discover", lambda: token_path(world.identity_dir, pid, pid * 1000))
    token_header.reset_for_tests()
    return HttpMemoryStore(base_url=world.base_url, tenant="default", _token=os.environ["NX_SERVICE_TOKEN"])


def _entry(identity: str) -> str:
    return f"identity: {identity}\n\n## work\nref: none\n"


def _bound_seat(world: World, pid: int = 100, name: str = "alpha") -> str:
    world.now = time.time()          # the tokens go to a real engine, which lives by the real clock
    seat = world.seat(name)
    world.process(pid, name=name, session_id=f"sid-{pid}")
    assert world.hook(pid, "startup", f"sid-{pid}").identity == seat
    return seat


def _holder_evidence(world: World, pid: int, started_at: int, os_start: str, session: str) -> dict[str, Any]:
    return evidence_body(session_id=world.q(session), host=world.host, pid=pid, started_at=started_at,
                         proc_start=os_start, client_version=VERSION, lease="leased")


def _said(logs: list[dict[str, Any]], event: str) -> int:
    return sum(1 for entry in logs if entry["event"] == event)


def row_a_claude_lease_whose_token_ran_out_while_the_engine_was_away_recovers_and_a_fenced_write_succeeds(
        world: World) -> None:
    alpha = _bound_seat(world)
    engine = _Engine(world.data_client)
    lease = _lease(world, engine, 100)
    assert lease.tick().renewed
    with pytest.MonkeyPatch.context() as monkeypatch:
        store = _store(world, monkeypatch, 100)
        store.put("threads", world.q("alpha"), _entry(alpha))

        engine.away = True
        dead = _expire(world, alpha, 100)
        world.lapse(alpha, seconds_ago=4000)
        away = lease.tick()
        assert away.error and "engine unavailable" in away.error and not away.recovered
        token_header.reset_for_tests()
        with pytest.raises(RuntimeError) as refused:
            store.put("threads", world.q("alpha"), _entry(alpha))          # the outage's symptom: every fenced write fails
        assert "401" in str(refused.value.__context__)

        engine.away = False
        world.now += HEARTBEAT_S
        back = lease.tick()
        assert back.recovered and back.error is None, back
        fresh = _file(world, 100)
        assert fresh.token != dead and fresh.expires_at > world.now + 3000 and fresh.generation == 1
        assert (lease.identity, lease.generation, lease.token) == (alpha, 1, fresh.token)
        view = world.identity(alpha)
        assert view["state"] == "live" and view["generation"] == 1 and view["holder"]["pid"] == 100
        assert view["holder"]["session_id"] == world.q("sid-100") and view["lease"] == "leased"
        token_header.reset_for_tests()
        store.put("threads", world.q("alpha"), _entry(alpha))              # and the write goes through again
    world.now += HEARTBEAT_S
    after = lease.tick()
    assert after.renewed and not after.recovered and not after.refreshed


def row_a_claude_owned_ephemeral_recovers_on_a_later_heartbeat_when_the_rebind_itself_cannot_reach_the_engine(
        world: World) -> None:
    world.now = time.time()
    world.process(100, session_id="sid-1")
    eph = world.hook(100, "startup", "sid-1").identity
    engine = _Engine(world.data_client)
    lease = _lease(world, engine, 100)
    assert lease.tick().renewed
    dead = _expire(world, eph, 100)
    engine.failing = {"show"}
    first = lease.tick()
    assert first.error and "engine unavailable" in first.error and not first.recovered and _file(world, 100).token == dead
    world.now += HEARTBEAT_S
    second = lease.tick()
    assert second.recovered, second
    assert _file(world, 100).token != dead
    assert world.identity(eph)["generation"] == 1 and world.identity(eph)["holder"]["session_id"] == world.q("sid-1")


def row_a_released_seat_stays_lapsed_and_nothing_is_bound_in_its_place(world: World) -> None:
    alpha = _bound_seat(world)
    engine = _Engine(world.data_client)
    lease = _lease(world, engine, 100)
    lease.tick()
    dead = _expire(world, alpha, 100)
    engine.failing = {"show"}                                  # the lapse is seen, the re-bind does not get through
    lease.tick()
    world.client.bind(alpha, "release", 1, evidence_body(host=world.host, pid=100, started_at=100_000))
    with structlog.testing.capture_logs() as logs:
        for _ in range(3):
            world.now += HEARTBEAT_S
            assert not lease.tick().recovered
    assert _said(logs, "identity_lapse_not_recovered") == 1, "said once, not every heartbeat"
    view = world.identity(alpha)
    assert view["state"] == "unheld" and view["generation"] == 1 and view["holder"] is None, "the release stands"
    assert _file(world, 100).token == dead and lease.identity == alpha
    assert world.client.bindings_by_host(world.host, pid=100) == [], "no replacement identity for this process"


def row_a_taken_over_seat_stays_lapsed_and_nothing_is_bound_in_its_place(world: World) -> None:
    alpha = _bound_seat(world)
    engine = _Engine(world.data_client)
    lease = _lease(world, engine, 100)
    lease.tick()
    dead = _expire(world, alpha, 100)
    engine.failing = {"show"}
    lease.tick()
    world.process(101, os_start=T1, session_id="sid-101")
    world.client.bind(alpha, "takeover", 1, _holder_evidence(world, 101, 101_000, T1, "sid-101"))
    world.now += 10.0                                          # no renewal is due: only the re-bind looks at the seat
    with structlog.testing.capture_logs() as logs:
        assert not lease.tick().recovered
    assert _said(logs, "identity_lapse_not_recovered") == 1
    view = world.identity(alpha)
    assert view["generation"] == 2 and view["holder"]["pid"] == 101, "the new holder keeps it"
    assert _file(world, 100).token == dead
    assert world.client.bindings_by_host(world.host, pid=100) == []


def _renew(world: World, pid: int, *, environ: dict[str, str] | None = None) -> Result:
    return _cli(world, pid, ["renew"], environ=environ)


def _cli(world: World, pid: int, args: list[str], *, environ: dict[str, str] | None = None) -> Result:
    env = IdentityEnv(client=world.data_client, procs=world.procs, identity_dir=world.identity_dir,
                      environ=environ or {}, caller=lambda: CallerFacts(claude_pid=pid, ancestors=(pid,)),
                      clock=lambda: world.now, client_version=VERSION,
                      command_name=lambda p: "claude" if p != 300 else "zsh")
    return CliRunner().invoke(identity_group, args, obj={"identity_env": env})


def row_nx_identity_renew_from_a_child_of_the_holder_renews_an_expired_token(world: World) -> None:
    alpha = _bound_seat(world)
    dead = _expire(world, alpha, 100)
    world.lapse(alpha, seconds_ago=4000)
    result = _renew(world, 100)
    assert result.exit_code == 0, result.output
    fresh = _file(world, 100)
    assert fresh.token != dead and fresh.generation == 1 and fresh.expires_at > world.now + 3000
    assert f"renewed {alpha}" in result.output and "generation 1" in result.output and "expires 2" in result.output
    assert fresh.token not in result.output and dead not in result.output, "the token is never printed"
    assert world.identity(alpha)["state"] == "live"
    with pytest.MonkeyPatch.context() as monkeypatch:
        _store(world, monkeypatch, 100).put("threads", world.q("alpha"), _entry(alpha))


def row_nx_identity_renew_refuses_a_plain_shell_a_delegated_child_and_a_seat_the_process_does_not_hold(
        world: World) -> None:
    alpha = _bound_seat(world)
    dead = _expire(world, alpha, 100)

    world.procs.procs[300] = T1                                # a shell: no registry file, not a claude
    shell = _renew(world, 300)
    assert shell.exit_code == 1 and "no Claude session ancestor" in shell.output, shell.output
    child = _renew(world, 100, environ={"NX_IDENTITY_TOKEN": str(world.tmp / "delegated.token")})
    assert child.exit_code == 1 and "delegated" in child.output and "dispatching session" in child.output, child.output
    assert world.events(alpha) == ["start"] and _file(world, 100).token == dead

    # another process holds it at the very generation this file names
    world.process(101, os_start=T1, session_id="sid-101")
    world.client.bind(alpha, "takeover", 1, _holder_evidence(world, 101, 101_000, T1, "sid-101"))
    path = token_path(world.identity_dir, 100, 100_000)
    stale = _renew(world, 100)
    assert stale.exit_code == 1 and "took it over" in stale.output, stale.output
    record = _file(world, 100)
    write_token_file(path, TokenFile(**{**record.__dict__, "generation": 2}))
    other = _renew(world, 100)
    assert other.exit_code == 1 and "held by another process" in other.output, other.output
    assert "nothing was bound" in other.output and "/clear" in other.output
    assert "nx identity claim" not in other.output, "a held seat is taken over only by a tenant credential"
    assert world.identity(alpha)["holder"]["pid"] == 101 and world.identity(alpha)["generation"] == 2

    # released: nobody holds it, and renew does not take it back
    world.client.bind(alpha, "release", 2, evidence_body(host=world.host, pid=101, started_at=101_000))
    freed = _renew(world, 100)
    assert freed.exit_code == 1 and "no process holds it" in freed.output, freed.output
    assert world.identity(alpha)["state"] == "unheld" and _file(world, 100).token == dead

    # the advice it gave for a seat nobody holds works with the data credential
    assert f"nx identity claim {world.q('alpha')} --take-over" in freed.output, freed.output
    claimed = _cli(world, 100, ["claim", world.q("alpha"), "--take-over"])
    assert claimed.exit_code == 0, claimed.output
    assert world.identity(alpha)["holder"]["pid"] == 100 and _file(world, 100).token != dead


def _assert_the_index_theft_is_fail_safe(world: World, lease: IdentityLease, alpha: str, thief: int, session: str) -> None:
    """A second Claude process resumes *session*, which holder pid 100 is running, then pid 100's token runs out."""
    world.process(thief, os_start=T1, session_id=session)
    second = world.hook(thief, "resume", session, client=world.data_client)
    assert second.identity != alpha and world.indexed(session)["identity"] == second.identity, second
    generation = world.identity(alpha)["generation"]
    dead = _expire(world, alpha, 100)
    with structlog.testing.capture_logs() as logs:
        for _ in range(3):
            world.now += HEARTBEAT_S
            assert not lease.tick().recovered
    assert _said(logs, "identity_lapse_not_recovered") == 1
    view = world.identity(alpha)
    assert view["state"] in ("live", "lapsed") and view["generation"] == generation, "the seat stays held"
    assert view["holder"]["pid"] == 100 and _file(world, 100).token == dead, "the holder stays lapsed"
    assert [b["id"] for b in world.client.bindings_by_host(world.host, pid=100)] == [alpha], "no replacement is bound"
    refused = _renew(world, 100)
    assert refused.exit_code == 1, refused.output
    assert "another Claude process resumed this session id" in refused.output, refused.output
    assert f"seat {world.q('alpha')} ({alpha})" in refused.output and "/clear" in refused.output, refused.output
    assert "nx identity claim" not in refused.output, refused.output
    assert _file(world, 100).token == dead


def row_a_second_claude_resuming_the_holders_session_leaves_the_holder_lapsed_until_it_clears_or_resumes_another(
        world: World) -> None:
    """A known limit (RDR-253): the second process moves the session index to its own ephemeral identity, so the engine
    refuses the holder's re-bind ``409 binding_changed``. The row holds the fail-safe behaviour and the two ways back
    that ``nx identity renew`` names."""
    alpha = _bound_seat(world)                                                 # pid 100, session sid-100
    assert world.hook(100, "clear", "sid-100b", client=world.data_client).identity == alpha
    engine = _Engine(world.data_client)
    lease = _lease(world, engine, 100)
    assert lease.tick().renewed

    _assert_the_index_theft_is_fail_safe(world, lease, alpha, 101, "sid-100b")
    dead = _file(world, 100).token
    back = world.hook(100, "resume", "sid-100", client=world.data_client)      # an earlier session of this process
    assert (back.identity, back.generation) == (alpha, 1) and _file(world, 100).token != dead, back
    world.now += HEARTBEAT_S
    assert lease.tick().renewed and lease.token == _file(world, 100).token

    _assert_the_index_theft_is_fail_safe(world, lease, alpha, 102, "sid-100")
    dead = _file(world, 100).token
    cleared = world.hook(100, "clear", "sid-100c", client=world.data_client)
    assert (cleared.identity, cleared.generation) == (alpha, 1) and _file(world, 100).token != dead, cleared
    world.now += HEARTBEAT_S
    assert lease.tick().renewed and lease.token == _file(world, 100).token


ROWS = (
    row_a_claude_lease_whose_token_ran_out_while_the_engine_was_away_recovers_and_a_fenced_write_succeeds,
    row_a_claude_owned_ephemeral_recovers_on_a_later_heartbeat_when_the_rebind_itself_cannot_reach_the_engine,
    row_a_released_seat_stays_lapsed_and_nothing_is_bound_in_its_place,
    row_a_taken_over_seat_stays_lapsed_and_nothing_is_bound_in_its_place,
    row_nx_identity_renew_from_a_child_of_the_holder_renews_an_expired_token,
    row_nx_identity_renew_refuses_a_plain_shell_a_delegated_child_and_a_seat_the_process_does_not_hold,
    row_a_second_claude_resuming_the_holders_session_leaves_the_holder_lapsed_until_it_clears_or_resumes_another,
)
