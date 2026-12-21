# SPDX-License-Identifier: AGPL-3.0-or-later
"""The token file names the seat (the tmux state hook posts it beside the identity id, so no reader makes an engine call).

The bind's answer carries ``kind`` and ``name``; the binder and ``nx identity claim`` write the name when the identity is a
seat. An ephemeral identity, and a file from before the field, read as None. Tenant-free: the stand-in engine of
``tests/identity/fake_engine.py``."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from nexus.identity import ops
from nexus.identity.binder import LaunchFacts, SessionBinder
from nexus.identity.ops import CallerFacts, IdentityEnv
from nexus.identity.token_file import TokenFile, read_token_file, seat_name, token_path, write_token_file
from tests.identity.fake_engine import FakeEngine
from tests.identity.fakes import HOST, FakeProcesses

T0 = "2026-11-17T08:00:00Z"
PID, STARTED = 100, 100_000


def _bind(tmp_path: Path, engine: FakeEngine, source: str = "startup", **kw) -> TokenFile:
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(PID, T0, started_at=STARTED, session_id="s1")
    binder = SessionBinder(client=engine, procs=procs, identity_dir=tmp_path / "identity", allow_privileged=True)
    facts = LaunchFacts(source=source, session_id="s1", host=procs.host, claude_pid=PID, proc_start=T0, started_at=STARTED,
                        entrypoint="cli", **kw)
    out = binder.bind(facts)
    assert out.action in ("bound", "ephemeral"), (out.action, out.row, out.notices)
    record = read_token_file(token_path(tmp_path / "identity", PID, STARTED))
    assert record is not None and record.identity == out.identity
    return record


def test_a_session_that_takes_a_seat_records_the_seats_name(tmp_path: Path) -> None:
    engine = FakeEngine()
    engine.stage(kind="seat", name="elsinore", state="unheld", generation=0)
    assert _bind(tmp_path, engine, seat="elsinore").seat == "elsinore"


def test_an_ephemeral_identity_records_no_seat(tmp_path: Path) -> None:
    assert _bind(tmp_path, FakeEngine(), name="a prompt that is not a seat").seat is None


def test_a_take_over_by_claim_records_the_seat(tmp_path: Path) -> None:
    engine = FakeEngine()
    engine.stage(kind="seat", name="elsinore", state="unheld", generation=0)
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(PID, T0, started_at=STARTED, session_id="s1")
    env = IdentityEnv(client=engine, procs=procs, identity_dir=tmp_path / "identity", environ={},
                      caller=lambda: CallerFacts(claude_pid=PID, ancestors=(PID,)), client_version="1.0.0",
                      command_name=lambda pid: "claude")
    assert any("claimed" in line for line in ops.claim(env, "elsinore"))
    assert read_token_file(token_path(tmp_path / "identity", PID, STARTED)).seat == "elsinore"


def test_the_seat_survives_a_rewrite_and_an_old_file_reads_as_none(tmp_path: Path) -> None:
    path = token_path(tmp_path / "identity", 4242, 4_242_000)
    base = dict(identity="i1", generation=1, token="t", expires_at=2e9, session_id="s", pid=4242, started_at=4_242_000,
                proc_start=T0, host="h")
    write_token_file(path, TokenFile(**base, seat="elsinore"))
    assert read_token_file(path).seat == "elsinore"
    write_token_file(path, TokenFile(**{**read_token_file(path).__dict__, "token": "t2"}))
    assert read_token_file(path).seat == "elsinore" and read_token_file(path).token == "t2"
    old = {k: v for k, v in json.loads(path.read_text()).items() if k != "seat"}
    path.write_text(json.dumps(old))
    assert read_token_file(path).seat is None


@pytest.mark.parametrize(
    ("view", "want"),
    [({"kind": "seat", "name": "elsinore"}, "elsinore"), ({"kind": "ephemeral", "name": "x"}, None), ({"kind": "seat", "name": ""}, None),
     ({"kind": "seat", "name": 7}, None), ({"kind": "seat"}, None), (None, None), ("seat", None)],
)
def test_seat_name_reads_only_a_seats_string_name(view, want) -> None:
    assert seat_name(view) == want
