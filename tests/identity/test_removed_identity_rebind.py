# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-fban1
"""What a client does when the engine answers 404 ``unknown_identity`` for an identity it holds: retention or a purge
removed it, and no later call brings it back. Tenant-free: a fake engine, a fake process table, no network. The same
journeys against the engine itself are rows of test_mcp_identity_lease.py."""
from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import structlog

from nexus import tuple_directory
from nexus.identity import token_header
from nexus.identity.bind_client import IdentityApiError, IdentityUnavailableError
from nexus.identity.binder import LaunchFacts, SessionBinder
from nexus.identity.token_file import (
    TokenFile, delete_files_naming, identity_dir, read_token_file, token_files, token_path, write_token_file,
)
from nexus.mcp import identity_lease, thread_identity
from nexus.mcp.identity_lease import IdentityLease, ProcessSession
from tests.identity.codex_machine import T0
from tests.identity.fake_engine import FakeEngine, _refuse
from tests.identity.fakes import HOST, FakeProcesses

T_LATER = "2026-11-17T09:00:00Z"
SID_1 = "16303603-01a6-4d9b-81ca-984bdd1d350a"
SID_2 = "26303603-01a6-4d9b-81ca-984bdd1d350a"
PID = 100
STARTED = 100_000
ASLEEP_S = 31 * 86_400.0


@pytest.fixture
def heard() -> Iterator[list[str | None]]:
    """What the identity listeners (the mailbox subscription set is one) were told, in order."""
    told: list[str | None] = []
    identity_lease.add_identity_listener(told.append)
    yield told
    identity_lease.remove_identity_listener(told.append)


@dataclass
class Box:
    """One engine, one process table, one config directory and one clock."""

    tmp: Path
    engine: FakeEngine
    procs: FakeProcesses
    now: list[float]

    @property
    def config(self) -> Path:
        return self.tmp / "config"

    def owned(self, *, resumable: bool) -> IdentityLease:
        """A lease this process owns: a standalone server's, or (resumable) a Codex thread's."""
        facts = ProcessSession(session_id=SID_1, name="example", host=HOST, pid=4001, started_at=4_001_000,
                               proc_start=T0, resumable=resumable)
        return IdentityLease(client_factory=lambda: self.engine, config_dir=self.config, process_session=facts,
                             procs=self.procs, clock=lambda: self.now[0], client_version="1")

    def claude(self, factory=None) -> IdentityLease:
        """The MCP server's lease of the Claude process :attr:`PID`."""
        return IdentityLease(client_factory=factory or (lambda: self.engine), config_dir=self.config, claude_pid=PID,
                             procs=self.procs, clock=lambda: self.now[0], client_version="1", sleep=lambda s: None)

    def hook(self, source: str, session_id: str) -> str:
        """A SessionStart bind of the Claude process, as its hook runs it."""
        self.procs.set_session(PID, session_id)
        binder = SessionBinder(client=self.engine, procs=self.procs, identity_dir=identity_dir(self.config),
                               clock=lambda: self.now[0])
        outcome = binder.bind(LaunchFacts(source=source, session_id=session_id, host=HOST, claude_pid=PID,
                                          proc_start=T0, started_at=STARTED, entrypoint="cli"))
        assert outcome.identity is not None, outcome
        return outcome.identity

    def claude_session(self) -> tuple[str, IdentityLease]:
        self.procs.start(PID, T0, started_at=STARTED, session_id=SID_1)
        first = self.hook("startup", SID_1)
        lease = self.claude()
        assert lease.tick().renewed and lease.identity == first
        return first, lease

    def token_file(self) -> TokenFile | None:
        return read_token_file(token_path(identity_dir(self.config), PID, STARTED))

    def created(self) -> int:
        return len(self.engine.ids_called("create_ephemeral"))

    def renewals(self, identity: str) -> int:
        return sum(1 for args in self.engine.ids_called("renew") if args[0] == identity)


@pytest.fixture
def box(tmp_path: Path) -> Box:
    # anchored on the real clock: the token-file readers outside the lease judge a token's expiry by it
    return Box(tmp_path, FakeEngine(), FakeProcesses(tmp_path / "sessions"), [time.time()])


@pytest.fixture
def sender(box: Box, monkeypatch: pytest.MonkeyPatch):
    """``mailbox_send``'s default ``from`` in the Claude session, with no live token readable from the ancestor's file."""
    monkeypatch.delenv("NX_MCP_HOST", raising=False)
    monkeypatch.delenv("NX_SESSION_ID", raising=False)
    monkeypatch.setenv("NX_T1_SESSION_ID", SID_1)
    monkeypatch.setattr(token_header, "current", lambda **_: None)
    return lambda: tuple_directory.resolve_default_sender(state_dir=box.config, claude_pid=PID)


def _events(logs: list[dict], event: str) -> list[dict]:
    return [e for e in logs if e["event"] == event]


@pytest.mark.parametrize("resumable", [False, True], ids=["standalone server", "codex thread"])
def test_a_renewal_refused_unknown_identity_binds_a_new_identity_in_a_server_of_its_own(
        box: Box, heard: list, resumable: bool) -> None:
    """The token is still live (a purge), so no lapse starts the identity again: only the renewal's answer says it is gone."""
    lease = box.owned(resumable=resumable)
    lease.tick()
    first = lease.identity
    assert first is not None
    box.engine.remove(first)
    box.now[0] += 61
    with structlog.testing.capture_logs() as logs:
        report = lease.tick()
        second = lease.identity
        assert report.removed and report.rebound and report.error is None and second not in (None, first)
        assert lease.process_record().identity == second
        box.now[0] += 61
        assert lease.tick().renewed
    assert heard[-2:] == [None, second], heard
    assert box.renewals(first) == 2, "the first heartbeat's and the refused one: the removed identity is renewed no more"
    assert len(_events(logs, "identity_removed")) == 1 and not _events(logs, "identity_lease_refused"), logs


def test_a_claude_server_that_wakes_to_a_removed_identity_binds_a_new_one(box: Box, heard: list) -> None:
    first, lease = box.claude_session()
    box.engine.remove(first)
    box.now[0] += ASLEEP_S
    with structlog.testing.capture_logs() as logs:
        woke = lease.tick()
        second = lease.identity
        assert woke.removed and woke.rebound and woke.error is None and second not in (None, first)
        record = box.token_file()
        assert record is not None and (record.identity, record.session_id) == (second, SID_1)
        assert record.session_ids == (SID_1,), "nothing of the removed identity's history moves to the new one"
        for _ in range(3):
            box.now[0] += 61
            assert lease.tick().renewed
    assert heard[-2:] == [None, second], heard
    assert box.renewals(first) == 2 and box.created() == 2, "one refused renewal, one new identity"
    assert len(_events(logs, "identity_removed")) == 1 and not _events(logs, "identity_lease_refused"), logs


def test_a_claude_server_that_cannot_bind_again_yet_stops_offering_the_removed_identity_and_says_so_once(
        box: Box, heard: list, sender) -> None:
    first, lease = box.claude_session()
    box.engine.remove(first)
    box.engine.refuse["create_ephemeral"] = _refuse(403, "forbidden", "not this credential")
    box.now[0] += 61          # the token is still live: only the removal keeps the identity from being offered
    with structlog.testing.capture_logs() as logs:
        for _ in range(3):
            report = lease.tick()
            assert lease.identity is None and not lease.bound and not report.renewed and report.error is None
            box.now[0] += 61
    assert box.renewals(first) == 2 and heard[-1] is None, "no renewal after the refusal, and no mailbox delivered"
    assert box.token_file() is None
    assert sender() == SID_1, "the removed identity is no sender"
    with pytest.raises(tuple_directory.DirectoryResolutionError):
        tuple_directory.check_from_address_is_own(first, state_dir=box.config, claude_pid=PID)
    assert len(_events(logs, "identity_removed")) == 1 and len(_events(logs, "identity_rebind_failed")) == 1, logs

    del box.engine.refuse["create_ephemeral"]
    assert lease.tick().rebound and lease.identity not in (None, first)


def test_a_bind_owed_after_an_unreachable_engine_is_made_on_a_new_client(box: Box) -> None:
    """With the identity gone nothing renews, so the bind itself has to let go of a client whose endpoint moved."""
    first, _ = box.claude_session()
    built: list[FakeEngine] = []

    def factory() -> FakeEngine:
        built.append(box.engine)
        return box.engine

    lease = box.claude(factory)
    lease.tick()
    listing = box.engine.bindings_by_host

    def unreachable(*args, **kwargs):
        raise IdentityUnavailableError("the port is gone")

    box.engine.bindings_by_host = unreachable
    box.engine.remove(first)
    box.now[0] += 61
    lease.tick()
    assert lease.identity is None and len(built) == 1
    box.engine.bindings_by_host = listing
    box.now[0] += 61
    assert lease.tick().rebound and len(built) == 2


def test_a_token_file_the_delete_missed_is_not_adopted_again(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    first, lease = box.claude_session()
    monkeypatch.setattr(identity_lease, "delete_files_naming", lambda *_: None)
    box.engine.remove(first)
    box.engine.refuse["create_ephemeral"] = _refuse(500, "boom", "no")
    for _ in range(3):
        box.now[0] += 61
        lease.tick()
        assert lease.identity is None
    assert box.token_file().identity == first and box.renewals(first) == 2


def test_a_hook_that_bound_while_the_refusal_was_in_flight_keeps_its_identity_and_no_second_one_is_made(box: Box) -> None:
    """A ``/clear`` right after the wake: its hook binds between the heartbeat's read of the token file and the answer."""
    first, lease = box.claude_session()
    box.engine.remove(first)
    renew, hooked = box.engine.renew, []

    def renew_while_the_hook_binds(identity: str, generation: int, client_version: str | None = None):
        if identity == first and not hooked:
            hooked.append(box.hook("clear", SID_2))
        return renew(identity, generation, client_version)

    box.engine.renew = renew_while_the_hook_binds
    box.now[0] += 61
    assert lease.tick().removed
    second = hooked[0]
    assert lease.identity == second and box.token_file().identity == second, "the hook's write is kept"
    assert box.created() == 2, "the startup's and the hook's: the server made none beside them"
    box.now[0] += 61
    assert lease.tick().renewed


def test_a_registry_file_of_an_earlier_owner_of_the_pid_binds_nothing(box: Box) -> None:
    first, lease = box.claude_session()
    box.engine.remove(first)
    box.procs.procs[PID] = T_LATER          # the pid now belongs to a process that started later than the file says
    box.now[0] += 61
    lease.tick()
    box.now[0] += 61
    lease.tick()
    assert lease.identity is None and box.created() == 1


def test_a_refresh_refused_unknown_identity_binds_a_new_identity(box: Box) -> None:
    first, lease = box.claude_session()
    bind = box.engine.bind

    def removed_before_the_refresh(identity, event, *args, **kwargs):
        if event == "refresh" and identity == first:
            box.engine.remove(first)
        return bind(identity, event, *args, **kwargs)

    box.engine.bind = removed_before_the_refresh
    box.now[0] += 900          # the token is under 50 minutes of life: the heartbeat renews, then refreshes
    report = lease.tick()
    assert report.removed and report.rebound and lease.identity not in (None, first)


def test_a_codex_look_that_meets_the_removal_makes_no_identity_and_the_next_call_does(box: Box) -> None:
    lease = box.owned(resumable=True)
    lease.tick()
    first = lease.identity
    box.engine.remove(first)
    box.now[0] += 61
    with identity_lease.resume_only():
        lease.tick()
        lease.ensure_live()
    assert lease.identity is None and box.created() == 1
    assert lease.nothing_to_take_up and not lease.due()
    lease.ensure_live()
    assert lease.identity not in (None, first) and box.created() == 2


def test_a_codex_lease_a_look_took_up_makes_no_identity_on_its_heartbeat_either(box: Box) -> None:
    box.owned(resumable=True).tick()
    with identity_lease.resume_only():
        looked = box.owned(resumable=True)
        looked.ensure_live()
    first = looked.identity
    assert first is not None and box.created() == 1
    box.engine.remove(first)
    box.now[0] += 61
    looked.tick()
    assert looked.identity is None and box.created() == 1 and not looked.due()


def test_releasing_a_removed_identity_has_nothing_left_to_free(box: Box) -> None:
    lease = box.owned(resumable=True)
    lease.tick()
    box.engine.remove(lease.identity)
    assert lease.release_identity() == identity_lease.RELEASED
    assert lease.identity is None and box.created() == 1


def test_an_evicted_threads_release_worker_makes_no_identity_for_it(box: Box) -> None:
    lease = box.owned(resumable=True)
    lease.tick()
    box.engine.remove(lease.identity)
    box.now[0] += 61
    release = thread_identity._Release("019e0000-aaaa-7000-8000-000000000001", lease, lambda _: None)
    release._renew()          # what the worker does between two attempts
    assert lease.identity is None and box.created() == 1


def _file(box: Box, started_at: int, identity: str, *, expires_at: float, session_id: str, held: tuple[str, ...]) -> None:
    write_token_file(token_path(identity_dir(box.config), PID, started_at), TokenFile(
        identity=identity, generation=1, token="t", expires_at=expires_at, session_id=session_id, pid=PID,
        started_at=started_at, proc_start=T0, host=HOST, session_ids=held))


def test_the_token_file_fallback_hands_out_no_identity_of_an_expired_file(box: Box, sender) -> None:
    """The file that names this session now has run out. An older file of another identity that once held the session id
    is no stand-in for it."""
    _file(box, 1, "i7", expires_at=box.now[0] + 3600, session_id=SID_2, held=(SID_1, SID_2))
    _file(box, 2, "i8", expires_at=box.now[0] - 1, session_id=SID_1, held=(SID_1,))
    assert sender() == SID_1
    _file(box, 2, "i8", expires_at=box.now[0] + 3600, session_id=SID_1, held=(SID_1,))
    assert sender() == "i8"


def test_a_server_whose_lease_renews_the_identity_still_sends_as_it_after_its_token_ran_out(
        box: Box, sender, monkeypatch: pytest.MonkeyPatch) -> None:
    """A night's sleep in a cloud install: the token ran out and waits for the next SessionStart, the identity is renewed."""
    box.now[0] -= 7200          # the hook bound, and the token was minted, two hours ago
    first, lease = box.claude_session()
    assert box.token_file().expires_at < time.time()
    assert sender() == SID_1, "with no lease in this process the expired file names no sender"
    monkeypatch.setattr(identity_lease, "_LEASE", lease)
    assert sender() == first
    assert tuple_directory.check_from_address_is_own(first, state_dir=box.config, claude_pid=PID) == first


def test_only_this_processs_files_that_name_the_removed_identity_are_deleted(box: Box) -> None:
    """A hook may have rewritten the process's file for its new identity already, and other processes' files are theirs."""
    _file(box, 1, "i7", expires_at=box.now[0] + 3600, session_id=SID_1, held=(SID_1,))
    _file(box, 2, "i8", expires_at=box.now[0] + 3600, session_id=SID_1, held=(SID_1,))
    other = token_path(identity_dir(box.config), PID + 1, 3)
    write_token_file(other, TokenFile(identity="i7", generation=1, token="t", expires_at=None, session_id=SID_2,
                                      pid=PID + 1, started_at=3, proc_start=T0, host=HOST))
    delete_files_naming(identity_dir(box.config), PID, "i7")
    kept = {p.name for p in token_files(identity_dir(box.config))}
    assert kept == {f"{PID}.2.token", f"{PID + 1}.3.token"}


def test_only_the_engines_unknown_identity_removes_an_identity(box: Box) -> None:
    """A bare 404 (a route an edge does not forward) is not the engine saying it has no record."""
    first, lease = box.claude_session()
    box.engine.refuse["renew"] = IdentityApiError(404, "", "no route", {})
    box.now[0] += 61
    report = lease.tick()
    assert not report.removed and lease.identity == first and box.token_file().identity == first
