# SPDX-License-Identifier: AGPL-3.0-or-later
"""GH #1686, second point: ``nx identity purge <id> --operator`` says what it leaves behind.

The engine's purge removes an identity's board entry, mailbox, scratch, work rows and memberships. It does not touch the T2
notes in ``identity/<id>`` (a seat's ``startup`` note), and a seat's identity notes are permanent (RDR-253). The purge now
says they stay and names the read-only command that lists them. It offers no removal: delete by row id gets past the client
guard only through a gap RDR-253 records as uncovered, not as a path, and this change adds no deletion route.

The read is bounded (a timeout, one try) and skipped for an identity that cannot hold notes (a non-seat). Tenant-free: the
same ``FakeEngine`` machine as ``test_promote_board.py``, with a memory store that lists rows.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any

from click.testing import CliRunner

from nexus.commands.identity_cmd import identity_group
from nexus.identity.ops import CallerFacts, IdentityEnv
from tests.identity.fake_engine import FakeEngine
from tests.identity.fakes import HOST, FakeProcesses


class _Memory:
    """The slice of ``HttpMemoryStore`` the purge reads: ``list_entries(project=...)``; it records how it was called."""

    def __init__(self, rows: list[dict[str, Any]], fail: Exception | None = None) -> None:
        self.rows = rows
        self.fail = fail
        self.reads: list[dict[str, Any]] = []

    def list_entries(self, project: str | None = None, **kw: Any) -> list[dict[str, Any]]:
        self.reads.append({"project": project, **kw})
        if self.fail is not None:
            raise self.fail
        return [r for r in self.rows if r["project"] == project]

    def delete(self, *_a: Any, **_kw: Any) -> bool:      # a purge must never delete a note itself
        raise AssertionError("purge deleted a note")


class _Machine:
    def __init__(self, tmp_path: Path, memory: _Memory | None) -> None:
        self.engine = FakeEngine()
        self.memory = memory
        self.procs = FakeProcesses(tmp_path / "claude-sessions", host=HOST)
        self.tmp_path = tmp_path

    def run(self, *args: str):
        @contextmanager
        def board():
            yield self.memory

        env = IdentityEnv(client=self.engine, procs=self.procs, identity_dir=self.tmp_path / "identity", environ={},
                          caller=lambda: CallerFacts(claude_pid=0, ancestors=()), clock=lambda: 1_000.0,
                          client_version="9.9.9-test", board_memory=board if self.memory is not None else None)
        return CliRunner().invoke(identity_group, list(args), obj={"identity_env": env})


def _ended_seat(machine: _Machine) -> str:
    return machine.engine.stage(kind="seat", name="wren", state="ended", generation=2)


def test_purge_says_the_seat_notes_stay_and_how_to_list_them_and_offers_no_removal(tmp_path: Path) -> None:
    memory = _Memory([
        {"id": 41, "project": "identity/i1", "title": "startup"},
        {"id": 42, "project": "identity/i2", "title": "startup"},       # another identity's: not named
        {"id": 43, "project": "threads", "title": "wren"},               # not an identity note: not named
    ])
    machine = _Machine(tmp_path, memory)
    seat = _ended_seat(machine)
    assert seat == "i1"
    result = machine.run("purge", seat, "--operator")
    assert result.exit_code == 0, result.output
    assert f"purged {seat}" in result.output
    assert "notes in identity/i1 stay" in result.output and "startup" in result.output, result.output
    assert "nx memory list -p identity/i1" in result.output, result.output
    for advice in ("--id", "delete", "remove it"):
        assert advice not in result.output, f"the output must not advertise a removal ({advice!r}): {result.output}"
    assert "identity/i2" not in result.output and "wren" not in result.output
    assert machine.engine.purged == [seat]


def test_the_note_read_is_bounded_and_makes_one_try(tmp_path: Path) -> None:
    memory = _Memory([])
    machine = _Machine(tmp_path, memory)
    machine.run("purge", _ended_seat(machine), "--operator")
    assert len(memory.reads) == 1
    read = memory.reads[0]
    assert read["project"] == "identity/i1" and read["retry_read_timeout"] is False and 0 < read["timeout"] <= 10, read


def test_purge_with_no_leftover_note_prints_only_the_purge_line(tmp_path: Path) -> None:
    machine = _Machine(tmp_path, _Memory([]))
    result = machine.run("purge", _ended_seat(machine), "--operator")
    assert result.exit_code == 0, result.output
    assert result.output.count("\n") == 1 and "stay" not in result.output, result.output


def test_purge_that_cannot_read_notes_says_they_stay_and_how_to_look(tmp_path: Path) -> None:
    machine = _Machine(tmp_path, _Memory([], fail=RuntimeError("no endpoint")))
    result = machine.run("purge", _ended_seat(machine), "--operator")
    assert result.exit_code == 0, "the purge itself succeeded; a failed note read never undoes it"
    assert "nx memory list -p identity/i1" in result.output and "stay" in result.output, result.output
    assert "no endpoint" in result.output, result.output
    assert "--id" not in result.output and "delete" not in result.output, result.output


def test_purge_with_no_memory_handle_still_names_the_project_whose_notes_stay(tmp_path: Path) -> None:
    machine = _Machine(tmp_path, None)
    result = machine.run("purge", _ended_seat(machine), "--operator")
    assert result.exit_code == 0 and "identity/i1" in result.output and "stay" in result.output, result.output


def test_a_refused_purge_prints_no_leftover_line(tmp_path: Path) -> None:
    memory = _Memory([{"id": 41, "project": "identity/i1", "title": "startup"}])
    machine = _Machine(tmp_path, memory)
    live = machine.engine.stage(kind="seat", name="wren", state="live", generation=1)
    result = machine.run("purge", live, "--operator")
    assert result.exit_code != 0 and "stay" not in result.output and "startup" not in result.output, result.output
    assert memory.reads == []


def test_a_non_seat_purge_reads_no_notes_because_such_an_identity_keeps_none(tmp_path: Path) -> None:
    """The client refuses ``identity/<id>`` writes from an ephemeral or delegated identity, so there is nothing to read."""
    memory = _Memory([{"id": 7, "project": "identity/i1", "title": "startup"}])
    machine = _Machine(tmp_path, memory)
    ident = machine.engine.stage(kind="ephemeral", state="ended", generation=1)
    result = machine.run("purge", ident, "--operator")
    assert result.exit_code == 0 and result.output.count("\n") == 1, result.output
    assert memory.reads == []
