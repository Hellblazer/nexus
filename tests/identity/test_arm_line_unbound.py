# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the mailbox line of SessionStart says to a session that ends with no identity (RDR-253): the reason, and no
bind by the MCP server unless a pending file is there for its lease to bind from. Each case runs the real
``session_start`` against a fake engine and process table; where the line promises the server's bind, a real lease
then makes it."""
from __future__ import annotations

import contextlib
import time
from pathlib import Path

import pytest

from nexus import channel_launch, hooks, mailbox_arm
from nexus.hooks import identity_sweep_child
from nexus.identity import binder, token_file
from nexus.identity.bind_client import IdentityClient, IdentityUnavailableError
from nexus.identity.pending import pending_files
from nexus.identity.token_file import creating_locked, identity_dir, token_path
from nexus.mcp.identity_lease import IdentityLease
from tests.identity.fake_engine import FakeEngine, _refuse
from tests.identity.fakes import FakeProcesses

PID, STARTED = 700, 7_000_000
T0 = "2026-11-17T08:00:00Z"
SID = "11111111-2222-3333-4444-555555555555"

_SERVER = "The MCP server binds it on a later heartbeat."
_OTHER = "That process may bind it; else the next SessionStart"
_START = "The next SessionStart (restart, /clear, resume) tries again."
_NEVER = "This process binds no identity."


class _Box:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.engine = FakeEngine()
        self.procs = FakeProcesses(tmp_path / "sessions")
        self.config = tmp_path / "config"
        self.patch = monkeypatch
        for name in ("NX_SESSION_ID", "NX_IDENTITY_TOKEN", "NX_IDENTITY_BIND", "NX_IDENTITY_LEASE", "NX_SEAT"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(self.config))
        monkeypatch.setenv("NX_WORK_REAP_DISABLED", "1")
        monkeypatch.setattr("nexus.session.find_immediate_claude_pid", lambda *a, **k: PID)
        monkeypatch.setattr("nexus.session._command_name_of", lambda pid: "claude")
        monkeypatch.setattr("nexus.hooks.identity_bind.Processes", lambda *a, **k: self.procs)
        monkeypatch.setattr(IdentityClient, "from_config", classmethod(lambda cls, **_: self.engine))
        monkeypatch.setattr(binder, "REGISTRY_WAIT_S", 0.0)          # the waits have tests of their own
        monkeypatch.setattr(token_file, "CREATE_LOCK_WAIT_S", 0.1)
        monkeypatch.setattr(hooks, "_write_t1_handoff_markers", lambda sid, fields=None: None)
        monkeypatch.setattr(hooks, "_write_tuple_watch_session_marker", lambda sid: None)
        monkeypatch.setattr(hooks, "_stale_mcp_host_warning", lambda: "")
        monkeypatch.setattr(identity_sweep_child, "spawn", lambda request: True)
        monkeypatch.setattr(mailbox_arm, "tuple_surface_available", lambda config_dir: True)
        monkeypatch.setattr(channel_launch, "channel_launch_state", lambda: True)

    def process(self, *, registry: bool = True) -> None:
        self.procs.start(PID, T0, started_at=STARTED, session_id=SID, registry=registry)

    def arm_line(self) -> str:
        text = hooks.session_start(claude_session_id=SID, source="startup")
        [line] = [ln for ln in text.splitlines() if ln.startswith(mailbox_arm.ARM_MARKER)]
        return line

    def pending(self) -> list[Path]:
        return pending_files(identity_dir(self.config))

    def server_binds(self) -> str | None:
        """The identity the MCP server's lease takes on its next heartbeat, the registry file being there by then."""
        self.procs.write_registry(PID, STARTED, T0, session_id=SID)
        lease = IdentityLease(client_factory=lambda: self.engine, config_dir=self.config, claude_pid=PID, procs=self.procs,
                              clock=time.time, client_version="1", sleep=lambda s: None)
        lease.tick()
        return lease.identity

    def lock_held(self):
        return creating_locked(token_path(identity_dir(self.config), PID, STARTED))


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Box:
    return _Box(tmp_path, monkeypatch)


def _no_registry(box: _Box) -> None:
    box.process(registry=False)


def _no_registry_and_no_start_time(box: _Box) -> None:
    box.process(registry=False)
    box.procs.os_start_unreadable.add(PID)


def _no_registry_and_no_lease(box: _Box) -> None:
    box.process(registry=False)
    box.patch.setenv("NX_IDENTITY_LEASE", "0")


def _lock_held(box: _Box) -> None:
    box.process()


def _lock_held_and_no_start_time(box: _Box) -> None:
    box.process()
    box.procs.os_start_unreadable.add(PID)


def _lock_held_and_no_lease(box: _Box) -> None:
    box.process()
    box.patch.setenv("NX_IDENTITY_LEASE", "0")


def _engine_down(box: _Box) -> None:
    box.process()
    box.engine.refuse["create_ephemeral"] = IdentityUnavailableError("connection refused")


def _engine_refuses(box: _Box) -> None:
    box.process()
    box.engine.refuse["create_ephemeral"] = _refuse(403, "forbidden", "no")


def _no_engine(box: _Box) -> None:
    box.process()

    def no_endpoint(cls, **_):
        raise IdentityUnavailableError("no endpoint")

    box.patch.setattr(IdentityClient, "from_config", classmethod(no_endpoint))


def _step_fails(box: _Box) -> None:
    box.process()
    box.engine.refuse["create_ephemeral"] = RuntimeError("boom")


def _no_claude_process(box: _Box) -> None:
    box.patch.setattr("nexus.session._command_name_of", lambda pid: "zsh")


def _bind_switched_off(box: _Box) -> None:
    box.patch.setenv("NX_IDENTITY_BIND", "0")


def _delegated_child(box: _Box) -> None:
    box.patch.setenv("NX_IDENTITY_TOKEN", "a-token")


def _nested_subprocess(box: _Box) -> None:
    box.patch.setenv("NX_SESSION_ID", SID)


def _leg_did_not_run(box: _Box) -> None:
    box.patch.setattr(hooks, "_bind_identity", lambda session_id, source: None)


@pytest.mark.parametrize(("setup", "why", "after", "locked"), [
    (_no_registry, "the Claude registry file did not appear.", _SERVER, False),
    (_no_registry_and_no_start_time, "did not appear, and the process start time cannot be read.", _START, False),
    (_no_registry_and_no_lease, "did not appear, and NX_IDENTITY_LEASE=0 is set.", _START, False),
    (_lock_held, "another process of this session is still making its identity.", _SERVER, True),
    (_lock_held_and_no_start_time, "making its identity, and the process start time cannot be read.", _OTHER, True),
    (_lock_held_and_no_lease, "making its identity, and NX_IDENTITY_LEASE=0 is set.", _OTHER, True),
    (_engine_down, "the engine is not answering.", _START, False),
    (_engine_refuses, "the engine refused the bind.", _START, False),
    (_no_engine, "there is no engine to bind against.", _START, False),
    (_step_fails, "the identity step failed (see the nx log).", _START, False),
    (_no_claude_process, "no Claude process was found above the hook.", _START, False),
    (_bind_switched_off, "NX_IDENTITY_BIND=0 is set.", _NEVER, False),
    (_delegated_child, "a delegated child", _NEVER, False),
    (_nested_subprocess, "it inherited NX_SESSION_ID (a nested subprocess).", _NEVER, False),
    (_leg_did_not_run, "the SessionStart bind did not complete.", _START, False),
], ids=lambda value: getattr(value, "__name__", "").strip("_") or None)
def test_the_arm_line_of_an_unbound_session_says_why_and_what_can_bind_it(box: _Box, setup, why: str, after: str,
                                                                          locked: bool) -> None:
    setup(box)
    with box.lock_held() if locked else contextlib.nullcontext():
        line = box.arm_line()
    assert "not bound to an identity" in line and why in line, line
    assert after in line, line
    assert ("MCP server" in line) is (after == _SERVER), line
    assert bool(box.pending()) is (after == _SERVER), "a server bind is named where, and only where, a pending file waits"
    if after == _SERVER:
        box.engine.refuse.clear()
        assert box.server_binds() is not None, "the lease reads the file the line rests on"


def test_a_pending_file_that_could_not_be_written_promises_nothing(box: _Box) -> None:
    def disk_full(*_args, **_kwargs):
        raise OSError("disk full")

    box.process(registry=False)
    box.patch.setattr("nexus.identity.pending.write_pending", disk_full)
    line = box.arm_line()
    assert "did not appear" in line and _START in line and "MCP server" not in line, line


def test_a_bound_session_gets_the_delivery_line(box: _Box) -> None:
    box.process()
    line = box.arm_line()
    assert "not bound to an identity" not in line and "identity's mailbox" in line, line
