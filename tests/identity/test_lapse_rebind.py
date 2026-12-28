# SPDX-License-Identifier: AGPL-3.0-or-later
"""The holder's re-bind and ``nx identity renew``: what stops them writing or binding (nexus-m1e8q).

Tenant-free: a fake client answers ``show`` and the two thread binds. The journeys against a real engine are in
tests/identity/test_lapse_recovery_engine.py; these rows hold the guards a real engine reaches only inside the gap
between two calls, or not at all."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

from nexus.commands.identity_cmd import identity_group
from nexus.identity.bind_client import IdentityApiError
from nexus.identity.lapse_rebind import HolderFacts, NotHolder, rebind_holder
from nexus.identity.ops import CallerFacts, IdentityEnv
from nexus.identity.token_file import TokenFile, read_token_file, token_path, write_token_file
from tests.identity.fakes import HOST, FakeProcesses

T0, T1 = "2026-11-17T08:00:00Z", "2026-11-17T09:00:00Z"


class _Client:
    """One identity held by pid 100. ``while_binding`` runs inside the bind call, ``answer_generation`` is what the
    bind answers, ``refuse`` is raised by it instead."""

    def __init__(self, *, kind: str = "seat", proc_start: str = T0) -> None:
        self.kind, self.proc_start = kind, proc_start
        self.binds: list[str] = []
        self.while_binding: Callable[[], None] = lambda: None
        self.answer_generation = 1
        self.refuse: IdentityApiError | None = None

    def show(self, identity: str) -> dict[str, Any]:
        return {"id": identity, "kind": self.kind, "name": "alpha" if self.kind == "seat" else None, "state": "lapsed",
                "generation": 1, "lease": "leased",
                "holder": {"host": HOST, "pid": 100, "started_at": 100_000, "proc_start": self.proc_start,
                           "session_id": "sid-1"}}

    def _bind(self, identity: str, route: str) -> dict[str, Any]:
        self.binds.append(route)
        self.while_binding()
        if self.refuse is not None:
            raise self.refuse
        return {**self.show(identity), "generation": self.answer_generation, "identity_token": "tok-renewed",
                "identity_token_expires_in_seconds": 3600}

    def resume_thread(self, identity: str, generation: int, holder: Any, evidence: Any) -> dict[str, Any]:
        return self._bind(identity, "resume-thread")

    def bind_ephemeral_thread(self, identity: str, event: str, generation: int, evidence: Any) -> dict[str, Any]:
        return self._bind(identity, "bind-ephemeral-thread")


FACTS = HolderFacts(host=HOST, pid=100, started_at=100_000, proc_start=T0)


def test_a_holder_row_with_another_start_time_is_another_process_and_nothing_is_bound() -> None:
    """Host, pid and ``startedAt`` can all match across a pid's two lives; the OS start time tells them apart."""
    client = _Client(proc_start=T1)
    with pytest.raises(NotHolder, match=r"seat alpha \(i1\) is held by another process"):
        rebind_holder(client, "i1", 1, FACTS, client_version="1")
    assert client.binds == []


def _file(tmp_path: Path) -> Path:
    path = token_path(tmp_path / "identity", 100, 100_000)
    write_token_file(path, TokenFile(identity="i1", generation=1, token="tok-old", expires_at=1.0, session_id="sid-1",
                                     pid=100, started_at=100_000, proc_start=T0, host=HOST))
    return path


def _renew(tmp_path: Path, client: _Client, environ: dict[str, str] | None = None) -> Result:
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(100, T0, started_at=100_000, session_id="sid-1")
    env = IdentityEnv(client=client, procs=procs, identity_dir=tmp_path / "identity", environ=environ or {},
                      caller=lambda: CallerFacts(claude_pid=100, ancestors=(100,)), clock=lambda: 1_000.0,
                      client_version="1", command_name=lambda pid: "claude")
    return CliRunner().invoke(identity_group, ["renew"], obj={"identity_env": env})


def test_renew_writes_the_new_token_when_nothing_moved(tmp_path: Path) -> None:
    path = _file(tmp_path)
    result = _renew(tmp_path, _Client())
    assert result.exit_code == 0, result.output
    assert read_token_file(path).token == "tok-renewed"


@pytest.mark.parametrize("identity", ["i1", "i9"], ids=["same_identity", "another_identity"])
def test_renew_leaves_a_token_another_writer_put_in_the_file_while_its_bind_was_out(tmp_path: Path, identity: str) -> None:
    path = _file(tmp_path)
    client = _Client()
    client.while_binding = lambda: write_token_file(path, TokenFile(
        identity=identity, generation=1, token="tok-other-writer", expires_at=9_000.0, session_id="sid-2", pid=100,
        started_at=100_000, proc_start=T0, host=HOST))
    result = _renew(tmp_path, client)
    assert result.exit_code == 1 and "nothing was written" in result.output, result.output
    kept = read_token_file(path)
    assert (kept.identity, kept.token, kept.session_id) == (identity, "tok-other-writer", "sid-2")


def test_renew_writes_nothing_when_the_bind_answers_another_generation(tmp_path: Path) -> None:
    """An ephemeral released between the read and the bind is taken one generation on: its token is not this file's."""
    path = _file(tmp_path)
    client = _Client(kind="ephemeral")
    client.answer_generation = 2
    result = _renew(tmp_path, client)
    assert result.exit_code == 1 and "at generation 2" in result.output and "nothing was written" in result.output, result.output
    record = read_token_file(path)
    assert (record.generation, record.token) == (1, "tok-old")


@pytest.mark.parametrize(("kind", "what"), [("seat", "seat alpha (i1)"), ("ephemeral", "ephemeral identity i1")])
def test_renew_says_another_process_resumed_the_session_when_the_engine_refuses_the_binding(
        tmp_path: Path, kind: str, what: str) -> None:
    _file(tmp_path)
    client = _Client(kind=kind)
    client.refuse = IdentityApiError(409, "binding_changed", "the thread no longer holds this binding", {})
    result = _renew(tmp_path, client)
    assert result.exit_code == 1, result.output
    assert f"another Claude process resumed this session id, so the engine will not bind {what}" in result.output
    assert "'/clear'" in result.output and "nx identity claim" not in result.output, result.output


def test_renew_in_a_delegated_child_says_its_identity_ends_with_its_dispatch(tmp_path: Path) -> None:
    _file(tmp_path)
    client = _Client()
    result = _renew(tmp_path, client, environ={"NX_IDENTITY_TOKEN": str(tmp_path / "delegated.token")})
    assert result.exit_code == 1 and client.binds == [], result.output
    assert "lasts only its dispatch" in result.output and "dispatching session" in result.output, result.output
    assert "keeps its token live" not in result.output
