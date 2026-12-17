# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx ci record-push --join-group NAME``: a seat that pushes joins the group that serves the push's base, so the red of its
push is its own and not the leader's (``owner_not_member``; the red on e8d27bcc93, 2026-12-17).

The join runs after the record is written and never holds or fails the push: exit 0, the record on the board, one
``PUSH_GROUP_JOINED`` line when it joined and one ``PUSH_GROUP_JOIN_FAILED`` line when it could not. These tests use a fake
engine client (the engine's own rules are in ``tests/identity/test_owner_path_journeys.py``, on a real engine).
"""
from __future__ import annotations

from typing import Any

import pytest
from click.testing import CliRunner

from nexus import ci_push_join
from nexus.commands import ci_cmd
from nexus.groups import GroupRecord, GroupsError, GroupsUnavailableError
from tests.test_ci_record_push import _identity, _run, _Store  # noqa: F401 -- _identity is an autouse fixture

GROUP = "push-train"


def _record(serves: tuple[str, ...] = ("nexus-develop",), *, live: bool | None = True) -> GroupRecord:
    return GroupRecord(name=GROUP, leader="i12", purpose=None, requested_by=None, formed_at=None, ends=None, ended_at=None,
                       ack_deadline=20, ack_deadline_by_topic={}, serves=serves, live=live)


class _Client:
    """The slice of ``GroupsClient`` the join uses; counts what it was asked."""

    def __init__(self, *, kind: str = "seat", member_of: tuple[str, ...] = (), record: GroupRecord | None = None,
                 join_error: Exception | None = None) -> None:
        self.kind, self.member_of, self.group_record, self.join_error = kind, member_of, record or _record(), join_error
        self.joined: list[tuple[str, str, list[str]]] = []
        self.closed = False
        self.order: list[str] = []

    def memberships(self, identity: str) -> list[dict[str, Any]]:
        self.order.append("memberships")
        return [{"identity": identity, "group": g, "role": "member"} for g in self.member_of]

    def identity(self, identity: str) -> dict[str, Any]:
        self.order.append("identity")
        return {"kind": self.kind}

    def record(self, name: str) -> GroupRecord | None:
        self.order.append("record")
        return self.group_record

    def join(self, identity: str, group: str, role: str = "member") -> dict[str, Any]:
        if self.join_error is not None:
            raise self.join_error
        self.joined.append((identity, group, list(self.order)))
        return {"identity": identity, "group": group, "role": role}

    def close(self) -> None:
        self.closed = True


def _run_join(monkeypatch: pytest.MonkeyPatch, store: _Store, client: Any, *extra: str) -> Any:
    monkeypatch.setattr(ci_cmd, "_groups_client", (lambda: client) if not isinstance(client, Exception) else _raiser(client))
    return _run(monkeypatch, store, "--join-group", GROUP, *extra)


def _raiser(exc: Exception) -> Any:
    def make() -> Any:
        raise exc
    return make


def test_a_seat_that_is_not_a_member_joins_and_the_line_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    store, client = _Store(), _Client()
    result = _run_join(monkeypatch, store, client)
    assert result.exit_code == 0, result.output
    assert client.joined == [("i5", GROUP, ["memberships", "identity", "record"])], "the calls, in order, before the join"
    lines = result.stdout.strip().splitlines()
    assert lines[-1].startswith(f"PUSH_GROUP_JOINED {GROUP} i5 "), lines
    assert lines[-1] == (f"PUSH_GROUP_JOINED {GROUP} i5 (on the roster of the group that answers this branch's reds; "
                         "reconnect /mcp to load its aura)"), lines
    assert "comes to you" not in lines[-1] and "is yours" not in lines[-1], "the line promises no ownership: an unleased or lapsed seat is passed over"
    assert lines[-2].startswith("PUSH_RECORD_OK "), lines     # the record's own line comes first and is unchanged
    assert len(store.calls) == 1 and client.closed


def test_the_record_is_written_before_the_join_is_tried(monkeypatch: pytest.MonkeyPatch) -> None:
    store, client = _Store(), _Client()
    seen: list[int] = []
    original = client.join

    def join(identity: str, group: str, role: str = "member") -> dict[str, Any]:
        seen.append(len(store.calls))
        return original(identity, group, role)

    client.join = join  # type: ignore[method-assign]
    assert _run_join(monkeypatch, store, client).exit_code == 0
    assert seen == [1], "the record had been written when the join started"


def test_a_join_that_raises_is_one_warning_exit_0_and_the_record_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    client = _Client(join_error=GroupsError(403, "seat_required", "only a seat joins a group"))
    result = _run_join(monkeypatch, store, client)
    assert result.exit_code == 0, result.output
    lines = result.stdout.strip().splitlines()
    assert lines[-2].startswith("PUSH_RECORD_OK ") and len(store.calls) == 1, lines
    assert lines[-1].startswith(f"PUSH_GROUP_JOIN_FAILED {GROUP}: ") and "seat_required" in lines[-1], lines
    assert lines[-1].endswith("(the push stands)")
    assert not any(line.startswith("PUSH_GROUP_JOINED") for line in lines)
    assert client.closed


@pytest.mark.parametrize("failure", [GroupsUnavailableError("connection refused"), RuntimeError("boom"), OSError("no route")])
def test_a_client_that_cannot_be_built_is_one_warning_and_the_record_stands(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    store = _Store()
    result = _run_join(monkeypatch, store, failure)
    assert result.exit_code == 0, result.output
    lines = result.stdout.strip().splitlines()
    assert lines[-2].startswith("PUSH_RECORD_OK ") and len(store.calls) == 1, lines
    assert lines[-1].startswith(f"PUSH_GROUP_JOIN_FAILED {GROUP}: ") and type(failure).__name__ in lines[-1], lines


def test_the_warning_is_one_line_however_the_error_is_worded(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _Client(join_error=RuntimeError("a\nb\x1b[0m" + "x" * 2000))
    result = _run_join(monkeypatch, _Store(), client)
    warning = [line for line in result.stdout.splitlines() if line.startswith("PUSH_GROUP_JOIN_FAILED")]
    assert len(warning) == 1 and "\x1b" not in warning[0] and len(warning[0]) < 500, warning


def test_a_member_already_in_the_group_prints_nothing_and_joins_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _Client(member_of=(GROUP,))
    result = _run_join(monkeypatch, _Store(), client)
    assert result.exit_code == 0 and client.joined == []
    assert "PUSH_GROUP_" not in result.stdout, result.stdout


@pytest.mark.parametrize("kind", ["ephemeral", "delegated", "unknown"])
def test_an_identity_that_is_not_a_seat_is_never_joined_and_the_record_is_written(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    store, client = _Store(), _Client(kind=kind)
    result = _run_join(monkeypatch, store, client)
    assert result.exit_code == 0 and client.joined == [], result.output
    assert "PUSH_GROUP_" not in result.stdout and len(store.calls) == 1
    assert result.stdout.strip().splitlines()[-1].startswith("PUSH_RECORD_OK ")


def test_a_caller_with_no_identity_is_not_joined_and_the_engine_is_not_asked(monkeypatch: pytest.MonkeyPatch, _identity: list[str]) -> None:
    _identity.clear()
    store = _Store()
    built: list[int] = []
    monkeypatch.setattr(ci_cmd, "_groups_client", lambda: built.append(1))
    result = _run(monkeypatch, store, "--join-group", GROUP)
    assert result.exit_code == 0 and built == [], result.output
    assert "PUSH_GROUP_" not in result.stdout and len(store.calls) == 1


@pytest.mark.parametrize("record, why", [(_record(("other-develop",)), "serves other-develop, not nexus-develop"),
                                          (_record(live=False), "disbanded"), (_record(()), "serves nothing, not nexus-develop"),
                                          (None, "no such group")])
def test_a_group_that_is_gone_or_does_not_serve_the_base_is_not_joined_and_says_so_on_stderr(
        monkeypatch: pytest.MonkeyPatch, record: GroupRecord | None, why: str) -> None:
    client = _Client(record=record)
    client.group_record = record
    store = _Store()
    result = _run_join(monkeypatch, store, client)
    assert result.exit_code == 0 and client.joined == [] and len(store.calls) == 1, result.output
    assert "PUSH_GROUP_" not in result.stdout, "a note is not a status line: it is on standard error"
    notes = [line for line in result.stderr.splitlines() if line.startswith("PUSH_GROUP_NOT_JOINED")]
    assert len(notes) == 1 and notes[0].startswith(f"PUSH_GROUP_NOT_JOINED {GROUP}: ") and why in notes[0], result.stderr
    assert notes[0].endswith("(no group joins this push)")


def test_the_join_runs_as_the_caller_itself_and_only_for_the_group_named(monkeypatch: pytest.MonkeyPatch, _identity: list[str]) -> None:
    _identity[:] = ["i69"]
    client = _Client()
    assert _run_join(monkeypatch, _Store(), client).exit_code == 0
    assert [(who, group) for who, group, _ in client.joined] == [("i69", GROUP)]


def test_without_the_option_the_engine_is_never_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[int] = []
    monkeypatch.setattr(ci_cmd, "_groups_client", lambda: built.append(1))
    store = _Store()
    result = _run(monkeypatch, store)
    assert result.exit_code == 0 and built == [] and "PUSH_GROUP_" not in result.stdout and len(store.calls) == 1


def test_a_failed_record_still_gets_its_join_and_the_failure_line_first(monkeypatch: pytest.MonkeyPatch) -> None:
    store, client = _Store(fail_stamped=1, fail_unstamped=1), _Client()
    result = _run_join(monkeypatch, store, client)
    assert result.exit_code == 0, result.output
    lines = result.stdout.strip().splitlines()
    assert any(line.startswith("PUSH_RECORD_FAILED") for line in lines), lines
    assert lines[-1].startswith("PUSH_GROUP_JOINED"), lines


@pytest.mark.parametrize("name", ["not a group", "-x", "", "a" * 70, "x/y"])
def test_a_bad_group_name_never_costs_the_record_it_is_one_warning_after_it(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    store = _Store()
    built: list[int] = []
    monkeypatch.setattr(ci_cmd, "_groups_client", lambda: built.append(1))
    monkeypatch.setattr(ci_cmd, "_store", lambda: store)
    result = CliRunner().invoke(ci_cmd.ci_group, ["record-push", "--base", "nexus-develop", "--from-sha", "a" * 40, "--to-sha", "b" * 40,
                                                  "--join-group", name])
    assert result.exit_code == 0, result.output
    assert len(store.calls) == 1 and built == [], "the record was written and the engine was never asked"
    lines = result.stdout.strip().splitlines()
    assert lines[-2].startswith("PUSH_RECORD_OK "), lines
    assert lines[-1].startswith("PUSH_GROUP_JOIN_FAILED ") and "not a group name" in lines[-1] and lines[-1].endswith("(the push stands)")
    assert len(lines[-1]) < 400


class _Clock:
    """A clock that moves *step* seconds each time it is read."""

    def __init__(self, step: float) -> None:
        self.now, self.step = 0.0, step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def test_a_command_that_has_already_run_long_skips_the_join_with_a_line_and_the_record_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    ticks = iter([100.0, 100.0 + ci_push_join.START_LATEST_S + 3.0])   # the command's start, then the moment the join would begin
    monkeypatch.setattr(ci_cmd, "_now", lambda: next(ticks))
    store, client = _Store(), _Client()
    result = _run_join(monkeypatch, store, client)
    assert result.exit_code == 0 and client.joined == [] and len(store.calls) == 1, result.output
    lines = result.stdout.strip().splitlines()
    assert lines[-2].startswith("PUSH_RECORD_OK ") and lines[-1].startswith(f"PUSH_GROUP_JOIN_SKIPPED {GROUP}: "), lines
    assert lines[-1].endswith("(the push stands)")


def test_a_command_that_started_the_join_in_time_still_joins(monkeypatch: pytest.MonkeyPatch) -> None:
    ticks = iter([100.0, 100.0 + ci_push_join.START_LATEST_S - 1.0])
    monkeypatch.setattr(ci_cmd, "_now", lambda: next(ticks))
    client = _Client()
    assert _run_join(monkeypatch, _Store(), client).exit_code == 0 and len(client.joined) == 1


def _late_clock(first: float, after: float) -> Any:
    """A clock that reads *first* once (the join taking its start) and *after* on every read after that."""
    reads = iter([first])
    return lambda: next(reads, after)


def test_the_join_budget_is_six_seconds_from_its_start_and_no_more() -> None:
    """The 6 s cap (``JOIN_BUDGET_S``) at the latest allowed start: a clock 5.9 s past the start lets the join through, 6.1 s stops
    it at its first check with the budget in the line. A cap raised or removed lets the second case through."""
    inside = _Client()
    result = ci_push_join.join_push_group(lambda: inside, GROUP, "nexus-develop", "i5", elapsed=ci_push_join.START_LATEST_S,
                                          clock=_late_clock(0.0, ci_push_join.JOIN_BUDGET_S - 0.1))
    assert len(inside.joined) == 1 and result.line.startswith("PUSH_GROUP_JOINED"), result
    outside = _Client()
    result = ci_push_join.join_push_group(lambda: outside, GROUP, "nexus-develop", "i5", elapsed=ci_push_join.START_LATEST_S,
                                          clock=_late_clock(0.0, ci_push_join.JOIN_BUDGET_S + 0.1))
    assert outside.joined == [] and outside.order == [], "it stopped before its first call"
    assert result.line.startswith(f"PUSH_GROUP_JOIN_FAILED {GROUP}: TimeoutError") and "6s budget" in result.line, result


def test_the_budget_is_checked_before_each_call_not_only_at_the_start() -> None:
    """A clock that moves 2 s a read: the first checks pass (4, 6 and 8 s against a deadline of 8 s), the one before the join
    reads 10 s, so the roster, the kind and the group were read and the join was not made. A check only at the start, or none,
    lets the join through."""
    client = _Client()
    result = ci_push_join.join_push_group(lambda: client, GROUP, "nexus-develop", "i5", elapsed=0.0, clock=_Clock(2.0))
    assert client.order == ["memberships", "identity", "record"] and client.joined == [], client.order
    assert result.line.startswith(f"PUSH_GROUP_JOIN_FAILED {GROUP}: TimeoutError"), result


def test_the_worst_case_is_inside_the_scripts_limit() -> None:
    """The start limit, the budget and one call overrunning by a client timeout, with a 401 resend (a second call), stay under the
    script's 20 s default (``NX_PUSH_RECORD_TIMEOUT_S``)."""
    start, budget, call = ci_push_join.START_LATEST_S, ci_push_join.JOIN_BUDGET_S, ci_push_join.CLIENT_TIMEOUT_S
    assert (start + budget + call, start + budget + 2 * call) == (14.0, 17.0)
    assert start + budget + 2 * call < 20.0


def test_the_client_is_built_with_the_short_per_call_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    sentinel = object()

    def from_config(*args: Any, **kwargs: Any) -> object:
        seen.update(kwargs)
        return sentinel

    monkeypatch.setattr("nexus.groups.GroupsClient.from_config", from_config)
    assert ci_cmd._groups_client() is sentinel
    assert seen == {"timeout": ci_push_join.CLIENT_TIMEOUT_S} and ci_push_join.CLIENT_TIMEOUT_S <= 5.0
