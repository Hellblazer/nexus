# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-fban1
"""What a client does when the engine answers 404 ``unknown_identity`` for an identity it holds: retention or a purge
removed it, and no later call brings it back. Tenant-free: a fake engine, a fake process table, no network. The same
journeys against the engine itself are rows of test_mcp_identity_lease.py."""
from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import structlog

from nexus import tuple_directory
from nexus.hooks import identity_bind
from nexus.identity import token_file as token_file_module
from nexus.identity import token_header
from nexus.identity.bind_client import IdentityApiError, IdentityUnavailableError
from nexus.identity.binder import BindOutcome, LaunchFacts, SessionBinder
from nexus.identity.board import SENDER_GRACE_S
from nexus.identity.holder import CommandLine, epoch_seconds
from nexus.identity.pending import Pending, pending_files, read_pending, write_pending
from nexus.identity.sweep import clean_local_files
from nexus.identity.token_file import (
    CreateLockBusy, TokenFile, creating_locked, delete_files_naming, delete_token_file, identity_dir, locked,
    read_token_file, token_files, token_path, write_token_file,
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


@pytest.fixture(autouse=True)
def own_launch(monkeypatch: pytest.MonkeyPatch) -> list:
    """The rebind reads ``NX_SEAT``, ``TMUX_PANE`` and the Claude process's command line: none of them the runner's.
    Set the list's one item to the argv the process was launched with, or None for one that cannot be read."""
    monkeypatch.delenv("NX_SEAT", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    launched: list = [("claude",)]
    monkeypatch.setattr(FakeProcesses, "command_line",
                        lambda self, pid: None if launched[0] is None else CommandLine(launched[0], exact=True))
    return launched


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


def test_the_token_file_fallback_hands_out_no_identity_of_a_file_past_the_grace(box: Box, sender) -> None:
    """The file that names this session now is so old that retention may have removed its identity. An older file of
    another identity that once held the session id is no stand-in for it."""
    _file(box, 1, "i7", expires_at=box.now[0] + 3600, session_id=SID_2, held=(SID_1, SID_2))
    _file(box, 2, "i8", expires_at=box.now[0] - SENDER_GRACE_S - 1, session_id=SID_1, held=(SID_1,))
    assert sender() == SID_1
    _file(box, 2, "i8", expires_at=box.now[0] + 3600, session_id=SID_1, held=(SID_1,))
    assert sender() == "i8"


def test_a_server_whose_lease_renews_the_identity_still_sends_as_it_after_its_token_ran_out(
        box: Box, sender, monkeypatch: pytest.MonkeyPatch) -> None:
    """A month's sleep in a cloud install: the token ran out and waits for the next SessionStart, the identity is renewed."""
    box.now[0] -= ASLEEP_S      # the hook bound, and the token was minted, 31 days ago
    first, lease = box.claude_session()
    assert box.token_file().expires_at + SENDER_GRACE_S < time.time()
    assert sender() == SID_1, "with no lease in this process the old file names no sender"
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
    with creating_locked(token_path(identity_dir(box.config), PID, 1)):
        pass
    delete_files_naming(identity_dir(box.config), PID, "i7")
    kept = {p.name for p in token_files(identity_dir(box.config))}
    assert kept == {f"{PID}.2.token", f"{PID + 1}.3.token"}
    left = {p.name for p in identity_dir(box.config).iterdir()}
    assert {f"{PID}.1.token.lock", f"{PID}.1.token.bind.lock"} <= left, (
        "the process runs: a writer may hold or be waiting on either lock, and a new file under the name would be a second lock")
    delete_token_file(token_path(identity_dir(box.config), PID, 1))
    assert not [p.name for p in identity_dir(box.config).iterdir() if p.name.startswith(f"{PID}.1.")]


# ── the rebind claims a seat only as the pending bind does ──────────────────


def _rename(box: Box, name: str) -> None:
    """``/rename``: Claude rewrites the registry's ``name``; the launch command line stays."""
    box.procs.write_registry(PID, STARTED, T0, session_id=SID_1, name=name)


def _rebound(box: Box, first: str, lease: IdentityLease) -> dict:
    box.engine.remove(first)
    box.now[0] += 61
    assert lease.tick().rebound
    return box.engine.show(lease.identity)


def test_a_renamed_session_never_claims_the_seat_its_display_name_names(box: Box) -> None:
    first, lease = box.claude_session()
    seat = box.engine.create_seat("board-keeper")["id"]
    _rename(box, "board-keeper")
    now = _rebound(box, first, lease)
    assert now["kind"] == "ephemeral" and now["id"] != seat and now["display_name"] == "board-keeper"


@pytest.mark.parametrize("how", ["launch name", "NX_SEAT"])
def test_a_rebind_claims_the_seat_the_launch_names(box: Box, monkeypatch: pytest.MonkeyPatch, own_launch: list, how: str) -> None:
    first, lease = box.claude_session()
    seat = box.engine.create_seat("board-keeper")["id"]
    if how == "NX_SEAT":
        monkeypatch.setenv("NX_SEAT", "board-keeper")
    else:
        own_launch[0] = ("claude", "-n", "board-keeper")
    _rename(box, "something else")
    assert _rebound(box, first, lease)["id"] == seat


@pytest.mark.parametrize(("title", "shown"), [("board-keeper", None), ("my work", "my work")])
def test_the_identity_beside_a_held_seat_is_titled_by_the_display_name_unless_that_is_the_seats(
        box: Box, monkeypatch: pytest.MonkeyPatch, title: str, shown: str | None) -> None:
    first, lease = box.claude_session()
    seat = box.engine.stage(kind="seat", name="board-keeper", state="live", generation=1,
                            holder={"host": HOST, "pid": 999, "started_at": 5, "proc_start": T0, "session_id": SID_2})
    box.procs.start(999, T0, started_at=5, session_id=SID_2)
    monkeypatch.setenv("NX_SEAT", "board-keeper")
    _rename(box, title)
    now = _rebound(box, first, lease)
    assert now["id"] != seat and now["display_name"] == shown


# ── one identity when the hook and the server bind at once ──────────────────


def test_a_clear_hook_that_runs_between_the_rebinds_decision_and_its_create_keeps_its_identity(box: Box) -> None:
    first, lease = box.claude_session()
    box.engine.remove(first)
    lookup, hooked = box.engine.session, []

    def lookup_while_the_hook_binds(session_id: str):
        if session_id == SID_1 and not hooked:
            hooked.append(box.hook("clear", SID_2))
        return lookup(session_id)

    box.engine.session = lookup_while_the_hook_binds
    box.now[0] += 61
    assert lease.tick().rebound
    record = box.token_file()
    assert lease.identity == hooked[0] and box.created() == 2, "the startup's and the hook's, none of the server's"
    assert (record.identity, record.session_id) == (hooked[0], SID_2), "the stale bind wrote nothing over the hook's"


def test_a_hook_that_binds_during_the_rebinds_create_waits_and_makes_no_second_identity(box: Box) -> None:
    first, lease = box.claude_session()
    box.engine.remove(first)
    create, hooked, waited = box.engine.create_ephemeral, [], []
    hook = threading.Thread(target=lambda: hooked.append(box.hook("resume", SID_1)), daemon=True)

    def create_while_the_hook_arrives(**kwargs):
        if hook.ident is None:
            hook.start()
            hook.join(1.0)
            waited.append(hook.is_alive())
        return create(**kwargs)

    box.engine.create_ephemeral = create_while_the_hook_arrives
    box.now[0] += 61
    assert lease.tick().rebound
    hook.join(10.0)
    assert waited == [True], "the hook did not wait for the create in flight"
    assert hooked == [lease.identity] and box.created() == 2


# ── refusals that are not a removal, and removals met elsewhere ─────────────


def test_a_refusal_for_an_identity_the_lease_has_left_drops_nothing(box: Box, heard: list) -> None:
    first, lease = box.claude_session()
    box.engine.remove(first)
    renew, hooked = box.engine.renew, []

    def the_server_adopts_the_hooks_identity_first(identity: str, generation: int, client_version: str | None = None):
        if identity == first and not hooked:
            hooked.append(box.hook("clear", SID_2))
            assert lease.adopt_marker(identity=hooked[0], generation=1, token_file=str(lease.token_path()))
        return renew(identity, generation, client_version)

    box.engine.renew = the_server_adopts_the_hooks_identity_first
    box.now[0] += 61
    with structlog.testing.capture_logs() as logs:
        report = lease.tick()
    assert not report.removed and lease.identity == hooked[0] and box.token_file().identity == hooked[0]
    assert heard[-1] == hooked[0] and not _events(logs, "identity_removed"), logs


@pytest.mark.parametrize(("status", "removed"), [(404, True), (400, False)])
def test_only_a_404_on_the_fork_row_is_a_removal(box: Box, status: int, removed: bool) -> None:
    first, lease = box.claude_session()
    bind = box.engine.bind

    def fork_refused(identity: str, event: str, *args, **kwargs):
        if event == "fork" and identity == first:
            if removed:
                box.engine.remove(first)
            raise _refuse(status, "unknown_identity", "no")
        return bind(identity, event, *args, **kwargs)

    box.engine.bind = fork_refused
    box.procs.set_session(PID, SID_2)          # an id the server has not seen: it gets one heartbeat of grace
    with structlog.testing.capture_logs() as logs:
        for _ in range(2):
            box.now[0] += 61
            report = lease.tick()
            assert report.error is None
    assert bool(_events(logs, "identity_removed")) is removed, logs
    assert (lease.identity != first) is removed
    assert box.renewals(first) == (2 if removed else 3), "a fork refused otherwise never costs the renewal"


def test_a_bind_that_leaves_no_token_file_is_a_failure_said_once(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    first, lease = box.claude_session()
    box.engine.remove(first)
    monkeypatch.setattr(SessionBinder, "bind", lambda self, facts, **_: BindOutcome("delegated", "delegated_child"))
    with structlog.testing.capture_logs() as logs:
        for _ in range(3):
            box.now[0] += 61
            assert not lease.tick().rebound
    assert len(_events(logs, "identity_rebind_failed")) == 1 and not _events(logs, "identity_rebound"), logs


def test_a_rebind_that_cannot_read_its_own_registry_file_says_so_once(box: Box) -> None:
    first, lease = box.claude_session()
    box.engine.remove(first)
    (box.procs.sessions_dir / f"{PID}.json").unlink()
    with structlog.testing.capture_logs() as logs:
        for _ in range(3):
            box.now[0] += 61
            assert not lease.tick().rebound
    assert len(_events(logs, "identity_rebind_failed")) == 1 and box.created() == 1, logs


def test_a_not_held_renewal_stops_the_server_naming_the_identity(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    first, lease = box.claude_session()
    monkeypatch.setattr(identity_lease, "_LEASE", lease)
    assert identity_lease.renewed_identity() == first
    box.engine.refuse["renew"] = _refuse(409, "not_held", "released")
    box.now[0] += 61
    lease.tick()
    assert identity_lease.renewed_identity() == ""

    holder = {"host": HOST, "pid": PID, "started_at": STARTED, "proc_start": T0, "session_id": SID_1}
    second = box.engine.stage(kind="ephemeral", state="live", generation=1, holder=holder)
    write_token_file(lease.token_path(), TokenFile(identity=second, generation=1, token="t", expires_at=box.now[0] + 3600,
                                                   session_id=SID_1, pid=PID, started_at=STARTED, proc_start=T0, host=HOST))
    # the next binding is named at once, before a renewal of it
    assert lease.adopt_marker(identity=second, generation=1, token_file=str(lease.token_path()))
    assert identity_lease.renewed_identity() == second

    box.now[0] += 61
    lease.tick()                               # refused again
    assert identity_lease.renewed_identity() == ""
    del box.engine.refuse["renew"]
    box.now[0] += 61
    assert lease.tick().renewed and identity_lease.renewed_identity() == second


@pytest.mark.parametrize(("record", "outcome", "shows"), [
    ("gone", identity_lease.RELEASED, "identity_removed"),
    ("there", identity_lease.REFUSED, "identity_release_refused"),
    ("unreachable", identity_lease.RETRY, None),
    ("503", identity_lease.RETRY, None),
    ("429", identity_lease.RETRY, None),
])
def test_a_release_answered_401_reads_the_record_to_tell_a_removal_from_a_refusal(
        box: Box, record: str, outcome: str, shows: str | None) -> None:
    lease = box.owned(resumable=True)
    lease.tick()
    held = lease.identity
    show = box.engine.show

    def unreachable(identity: str):
        raise IdentityUnavailableError("the port is gone")

    def failing(identity: str):
        raise _refuse(int(record), "unavailable", "try again")

    def answered_401(*args, **kwargs):
        if record == "gone":
            box.engine.remove(held)
        box.engine.show = unreachable if record == "unreachable" else failing if record.isdigit() else show
        raise _refuse(401, "unauthorized", "unauthorized")

    box.engine.bind_ephemeral_thread = answered_401
    with structlog.testing.capture_logs() as logs:
        assert lease.release_identity() == outcome
    assert (lease.identity is None) is (record == "gone")
    assert shows is None or _events(logs, shows), logs
    if record == "there":
        assert "does not say which" in _events(logs, shows)[0]["consequence"]


def test_an_evicted_threads_lease_makes_no_identity_on_a_heartbeat_that_still_holds_it(box: Box) -> None:
    """The registry heartbeat lists the leases, then ticks them: an eviction can fall between."""
    lease = box.owned(resumable=True)
    lease.tick()
    box.engine.remove(lease.identity)
    thread_identity._Release("019e0000-aaaa-7000-8000-000000000001", lease, lambda _: None)
    box.now[0] += 61
    lease.tick()
    assert lease.identity is None and box.created() == 1


# ── a sender from a token file that has run out ─────────────────────────────


@pytest.mark.parametrize(("days_ago", "kept"), [(0.1, True), (28.0, True), (30.0, False)])
def test_a_session_nothing_refreshes_sends_as_itself_until_retention_could_have_removed_it(
        box: Box, sender, days_ago: float, kept: bool) -> None:
    """``NX_IDENTITY_LEASE=0``: the hook bound, no lease runs in the server, and the token ran out *days_ago*."""
    box.now[0] -= 3600 + days_ago * 86_400
    box.procs.start(PID, T0, started_at=STARTED, session_id=SID_1)
    first = box.hook("startup", SID_1)
    assert sender() == (first if kept else SID_1)
    if kept:
        assert tuple_directory.check_from_address_is_own(first, state_dir=box.config, claude_pid=PID) == first
    else:
        with pytest.raises(tuple_directory.DirectoryResolutionError):
            tuple_directory.check_from_address_is_own(first, state_dir=box.config, claude_pid=PID)


def test_only_the_engines_unknown_identity_removes_an_identity(box: Box) -> None:
    """A bare 404 (a route an edge does not forward) is not the engine saying it has no record."""
    first, lease = box.claude_session()
    box.engine.refuse["renew"] = IdentityApiError(404, "", "no route", {})
    box.now[0] += 61
    report = lease.tick()
    assert not report.removed and lease.identity == first and box.token_file().identity == first


# ── the creation lock is never waited on without limit ──────────────────────


@pytest.fixture
def short_lock_wait(monkeypatch: pytest.MonkeyPatch) -> float:
    monkeypatch.setattr(token_file_module, "CREATE_LOCK_WAIT_S", 0.3)
    return 0.3


def _returns[T](call: Callable[[], T]) -> T:
    """*call*'s result, from a thread of its own: a wait with no end fails here instead of hanging the run."""
    out: list[T] = []
    thread = threading.Thread(target=lambda: out.append(call()), daemon=True)
    thread.start()
    thread.join(10.0)
    assert out, "still blocked after 10 s" if thread.is_alive() else "it raised"
    return out[0]


def _own_path(box: Box) -> Path:
    return token_path(identity_dir(box.config), PID, STARTED)


def _hook_leg(box: Box, source: str, session_id: str, *, env: dict[str, str] | None = None) -> identity_bind.IdentityResult:
    """The SessionStart hook's whole identity leg, on a clock that moves only when it sleeps."""
    box.procs.set_session(PID, session_id)
    return identity_bind.bind_at_session_start(
        session_id, source, env=env or {}, claude_pid=PID, procs=box.procs, client=box.engine, config_dir=box.config,
        clock=lambda: box.now[0], sleep=lambda s: box.now.__setitem__(0, box.now[0] + s))


def test_a_hook_that_finds_the_creation_lock_held_gives_up_and_leaves_the_bind_to_the_server(
        box: Box, short_lock_wait: float) -> None:
    box.procs.start(PID, T0, started_at=STARTED, session_id=SID_1)
    lease = box.claude()
    with creating_locked(_own_path(box)):
        started = time.monotonic()
        result = _returns(lambda: _hook_leg(box, "startup", SID_1))
        took = time.monotonic() - started
        assert result.outcome is not None and (result.outcome.action, result.outcome.row) == ("unbound", "create_locked")
        assert short_lock_wait <= took < 5.0, took
        assert "not bound yet" in result.text() and box.created() == 0
        assert not _returns(lease.tick).pending_bound and lease.identity is None, "the server waits no longer than the hook"
    assert lease.tick().pending_bound and lease.identity is not None and box.created() == 1
    assert box.token_file().session_id == SID_1


def test_a_server_that_finds_the_creation_lock_held_binds_on_a_later_heartbeat(box: Box, short_lock_wait: float) -> None:
    first, lease = box.claude_session()
    box.engine.remove(first)
    box.now[0] += 61
    with creating_locked(_own_path(box)):
        report = _returns(lease.tick)
        assert report.removed and not report.rebound and report.error is None and lease.identity is None
    box.now[0] += 61
    assert lease.tick().rebound and lease.identity not in (None, first) and box.created() == 2


def test_the_data_token_is_resolved_before_the_creation_lock_is_taken(box: Box) -> None:
    """A mint can take a minute: it must not be another binder's wait."""
    free: list[bool] = []

    def lock_is_free() -> bool:
        try:
            with creating_locked(_own_path(box), wait_s=0):
                return True
        except CreateLockBusy:
            return False

    box.engine.credential = lambda: free.append(lock_is_free()) or "data-token"
    box.procs.start(PID, T0, started_at=STARTED, session_id=SID_1)
    box.hook("startup", SID_1)
    assert free == [True] and box.created() == 1


def test_the_sweep_removes_the_lock_files_a_gone_process_left(box: Box) -> None:
    """A bind that failed before it wrote a token file leaves its creation lock, and a removed identity's file leaves its
    write lock: nothing else names them."""
    directory = identity_dir(box.config)
    box.procs.start(PID, T0, started_at=STARTED, session_id=SID_1)
    gone, running, gone_with_file = token_path(directory, 555, 1), token_path(directory, PID, 1), token_path(directory, 556, 1)
    write_token_file(gone_with_file, TokenFile(identity="i7", generation=1, token="t", expires_at=None, session_id=SID_2,
                                               pid=556, started_at=1, proc_start=T0, host=HOST))
    for path in (gone, running, gone_with_file):
        with creating_locked(path), locked(path):
            pass
    clean_local_files(directory, box.procs, host=HOST)
    left = {p.name for p in directory.iterdir()}
    assert not [name for name in left if name.startswith("555.")], left
    for kept in (running, gone_with_file):
        assert {kept.name + ".lock", kept.name + ".bind.lock"} <= left, (kept.name, left)


@pytest.mark.parametrize("indexed", [False, True], ids=["a first identity", "a replacement"])
def test_an_eviction_during_the_lookup_stops_the_create(box: Box, indexed: bool) -> None:
    lease = box.owned(resumable=True)
    if indexed:
        lease.tick()
        box.engine.records[lease.identity].update(state="ended", holder=None)
        lease = box.owned(resumable=True)          # the same thread, in a server that holds nothing yet
    session, asked = box.engine.session, []

    def evicted_while_looking(session_id: str):
        asked.append(session_id)
        lease.retire()
        return session(session_id)

    box.engine.session = evicted_while_looking
    before = box.created()
    lease.tick()
    assert asked == [SID_1] and lease.identity is None and box.created() == before


# ── the hook claims a seat only by NX_SEAT or the launch name ───────────────


def _seat(box: Box, name: str = "board-keeper") -> str:
    return box.engine.create_seat(name)["id"]


@pytest.mark.parametrize("source", ["startup", "clear", "resume"])
def test_the_hook_never_claims_a_seat_by_the_display_name(box: Box, source: str) -> None:
    box.procs.start(PID, T0, started_at=STARTED, session_id=SID_1, name="board-keeper")
    seat = _seat(box)
    now = box.engine.show(_hook_leg(box, source, SID_1).outcome.identity)
    assert now["id"] != seat and now["kind"] == "ephemeral" and now["display_name"] == "board-keeper"


def test_a_resume_in_a_bound_process_keeps_its_identity_whatever_the_session_is_renamed_to(box: Box) -> None:
    box.procs.start(PID, T0, started_at=STARTED, session_id=SID_1)
    first = _hook_leg(box, "startup", SID_1).outcome.identity
    _seat(box)
    _rename(box, "board-keeper")
    outcome = _hook_leg(box, "resume", SID_2).outcome
    assert (outcome.identity, outcome.row) == (first, "resume_unindexed_reuse")


@pytest.mark.parametrize("source", ["startup", "resume"])
def test_the_hook_claims_the_seat_the_launch_names(box: Box, own_launch: list, source: str) -> None:
    own_launch[0] = ("claude", "-n", "board-keeper")
    box.procs.start(PID, T0, started_at=STARTED, session_id=SID_1, name="something else")
    seat = _seat(box)
    result = _hook_leg(box, source, SID_1)
    assert result.outcome.identity == seat
    assert "display name is 'something else' but the seat is 'board-keeper'" in result.text()


def test_the_pending_bind_never_claims_a_seat_by_the_display_name(box: Box) -> None:
    box.procs.start(PID, T0, registry=False)
    seat = _seat(box)
    assert "not bound yet" in _hook_leg(box, "startup", SID_1).text()
    box.procs.write_registry(PID, STARTED, T0, session_id=SID_1, name="board-keeper")
    lease = box.claude()
    assert lease.tick().pending_bound and lease.identity not in (None, seat)
    assert box.engine.show(lease.identity)["display_name"] == "board-keeper"


@pytest.mark.parametrize(("renamed", "shown"), [("reviewing", "reviewing"), ("", "build")])
def test_a_launch_name_that_is_no_seat_titles_only_until_the_session_is_renamed(
        box: Box, own_launch: list, renamed: str, shown: str) -> None:
    own_launch[0] = ("claude", "-n", "build")
    box.procs.start(PID, T0, started_at=STARTED, session_id=SID_1, name=renamed)
    outcome = _hook_leg(box, "startup", SID_1).outcome
    assert box.engine.show(outcome.identity)["display_name"] == shown


# ── the launch name, as the hook and the rebind read it ─────────────────────


@pytest.mark.parametrize("prompt", ["kubectl -n board-keeper get pods", "please run head -n board-keeper now"])
def test_words_of_a_prompt_claim_no_seat(box: Box, own_launch: list, prompt: str) -> None:
    own_launch[0] = ("claude", "-p", prompt)
    box.procs.start(PID, T0, started_at=STARTED, session_id=SID_1)
    seat = _seat(box)
    assert _hook_leg(box, "startup", SID_1).outcome.identity != seat


def test_a_rebind_that_cannot_read_the_launch_binds_and_logs_it(box: Box, own_launch: list) -> None:
    first, lease = box.claude_session()
    own_launch[0] = None
    with structlog.testing.capture_logs() as logs:
        assert _rebound(box, first, lease)["kind"] == "ephemeral"
    assert _events(logs, "identity_launch_command_line_unreadable"), logs


# ── the pending file a hook left ────────────────────────────────────────────


def _leave_pending(box: Box, session_id: str, *, written_at: float = 0.0) -> Path:
    record = Pending(session_id=session_id, source="clear", seat=None, os_start=T0, claude_pid=PID, written_at=written_at)
    return write_pending(identity_dir(box.config), record, epoch_seconds(T0))


def test_a_hook_that_gave_up_while_the_server_was_creating_leaves_no_pending_file_behind(
        box: Box, short_lock_wait: float) -> None:
    first, lease = box.claude_session()
    box.engine.remove(first)
    create, gave_up = box.engine.create_ephemeral, []

    def create_while_the_hook_gives_up(**kwargs):
        if not gave_up:
            gave_up.append(_returns(lambda: _hook_leg(box, "clear", SID_1)))
        return create(**kwargs)

    box.engine.create_ephemeral = create_while_the_hook_gives_up
    box.now[0] += 61
    assert lease.tick().rebound
    assert gave_up[0].outcome.row == "create_locked" and "later heartbeat" in gave_up[0].text()
    assert pending_files(identity_dir(box.config)), "the hook left its payload"
    box.now[0] += 61
    assert lease.tick().renewed
    assert not pending_files(identity_dir(box.config))


def test_a_pending_file_of_a_session_the_process_has_left_is_dropped_unbound(box: Box) -> None:
    box.procs.start(PID, T0, started_at=STARTED, session_id=SID_2)
    _leave_pending(box, SID_1)
    assert not box.claude().tick().pending_bound
    assert box.created() == 0 and not pending_files(identity_dir(box.config))


def test_a_removal_and_a_failed_rebind_never_bind_under_the_session_id_a_pending_file_kept(box: Box) -> None:
    first, lease = box.claude_session()
    box.engine.remove(first)
    renew = box.engine.renew

    def a_hook_leaves_its_payload_during_the_renewal(identity: str, generation: int, client_version: str | None = None):
        _leave_pending(box, SID_1)
        box.engine.renew = renew
        return renew(identity, generation, client_version)

    box.engine.renew = a_hook_leaves_its_payload_during_the_renewal
    box.engine.refuse["create_ephemeral"] = _refuse(500, "boom", "no")
    box.now[0] += 61
    assert lease.tick().removed and lease.identity is None
    del box.engine.refuse["create_ephemeral"]
    box.procs.set_session(PID, SID_2)                                # a /clear the server's next heartbeat sees
    box.now[0] += 61
    assert lease.tick().rebound
    assert box.token_file().session_ids == (SID_2,), "nothing was bound under the earlier session id"


@pytest.mark.parametrize("answer", ["bound", "stale"])
def test_a_pending_file_published_after_the_one_read_is_not_deleted_with_it(
        box: Box, monkeypatch: pytest.MonkeyPatch, answer: str) -> None:
    box.procs.start(PID, T0, started_at=STARTED, session_id=SID_2)
    path = _leave_pending(box, SID_2 if answer == "bound" else SID_1, written_at=1.0)
    take = identity_lease.take_pending

    def a_hook_publishes_after_the_read(*args):
        found = take(*args)
        _leave_pending(box, SID_2, written_at=2.0)
        return found

    monkeypatch.setattr(identity_lease, "take_pending", a_hook_publishes_after_the_read)
    assert box.claude().tick().pending_bound is (answer == "bound")
    assert read_pending(path).written_at == 2.0
    assert [p.name for p in identity_dir(box.config).iterdir() if "claimed" in p.name] == []


@pytest.mark.parametrize(("env", "start_read", "why"), [
    ({"NX_IDENTITY_LEASE": "0"}, True, "NX_IDENTITY_LEASE=0"),
    ({}, False, "start time cannot be read"),
])
def test_a_hook_that_gives_up_the_lock_promises_no_server_bind_that_cannot_happen(
        box: Box, short_lock_wait: float, env: dict, start_read: bool, why: str) -> None:
    box.procs.start(PID, T0, started_at=STARTED, session_id=SID_1)
    if not start_read:
        box.procs.os_start_unreadable.add(PID)
    box.procs.set_session(PID, SID_1)
    with creating_locked(_own_path(box)):
        result = _returns(lambda: identity_bind.bind_at_session_start(
            SID_1, "startup", env=env, claude_pid=PID, procs=box.procs, client=box.engine, config_dir=box.config,
            clock=lambda: box.now[0], sleep=lambda s: None))
    assert result.outcome.row == "create_locked"
    assert why in result.text() and "stays unbound" in result.text() and "later heartbeat" not in result.text()
    assert not pending_files(identity_dir(box.config))


def test_the_default_lock_wait_leaves_the_hook_well_inside_its_session_start_budget(box: Box) -> None:
    """The unpatched default. hooks.json gives the SessionStart hook 40 s for this leg, the registry wait, the process
    probes and every engine call together."""
    box.procs.start(PID, T0, started_at=STARTED, session_id=SID_1)
    out: list = []
    thread = threading.Thread(target=lambda: out.append(_hook_leg(box, "startup", SID_1)), daemon=True)
    with creating_locked(_own_path(box)):
        started = time.monotonic()
        thread.start()
        thread.join(15.0)
        took = time.monotonic() - started
        assert out, f"the hook still waits on the lock after {took:.0f} s"
    assert out[0].outcome.row == "create_locked"
    assert took >= 1.0, "another binder's create is a few round trips: the hook waits for it"


@pytest.mark.parametrize("suffix", [".lock", ".tmp"])
def test_one_leftover_that_cannot_be_removed_leaves_the_others_removed(
        box: Box, monkeypatch: pytest.MonkeyPatch, suffix: str) -> None:
    directory = identity_dir(box.config)
    for pid in (555, 556, 557):
        with creating_locked(token_path(directory, pid, 1)), locked(token_path(directory, pid, 1)):
            pass
        tmp = directory / f"{pid}.1.token.{pid}.tmp"
        tmp.write_text("{", encoding="utf-8")
        os.utime(tmp, (time.time() - 3600,) * 2)
    stuck: list[Path] = []
    unlink = Path.unlink

    def the_first_is_held_open(path: Path, *args, **kwargs):
        if path.name.endswith(suffix) and not stuck:
            stuck.append(path)
        if path in stuck:
            raise PermissionError(f"held open: {path.name}")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", the_first_is_held_open)
    clean_local_files(directory, box.procs, host=HOST)
    assert [p.name for p in directory.iterdir() if p.name.endswith((".lock", ".tmp"))] == [stuck[0].name]
