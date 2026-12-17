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
        return [{"identity": identity, "group": g, "role": "member"} for g in self.member_of]

    def identity(self, identity: str) -> dict[str, Any]:
        return {"kind": self.kind}

    def record(self, name: str) -> GroupRecord | None:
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
    assert client.joined == [("i5", GROUP, [])]
    lines = result.stdout.strip().splitlines()
    assert lines[-1].startswith(f"PUSH_GROUP_JOINED {GROUP} i5 "), lines
    assert "next red on a suspect of yours is yours" in lines[-1] and "/mcp" in lines[-1]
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


@pytest.mark.parametrize("record", [_record(("other-develop",)), _record(live=False), _record(())])
def test_a_group_that_is_not_live_or_does_not_serve_the_base_is_not_joined_and_says_nothing(
        monkeypatch: pytest.MonkeyPatch, record: GroupRecord) -> None:
    client = _Client(record=record)
    result = _run_join(monkeypatch, _Store(), client)
    assert result.exit_code == 0 and client.joined == [], result.output
    assert "PUSH_GROUP_" not in result.stdout


def test_a_group_with_no_record_says_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _Client()
    client.record = lambda name: None  # type: ignore[method-assign]
    result = _run_join(monkeypatch, _Store(), client)
    assert result.exit_code == 0 and client.joined == [] and "PUSH_GROUP_" not in result.stdout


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


def test_a_join_past_its_budget_stops_with_the_warning_and_the_record_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_push_join, "JOIN_BUDGET_S", -1.0)
    store, client = _Store(), _Client()
    result = _run_join(monkeypatch, store, client)
    assert result.exit_code == 0 and client.joined == [], result.output
    assert any(line.startswith(f"PUSH_GROUP_JOIN_FAILED {GROUP}: ") and "budget" in line for line in result.stdout.splitlines()), result.stdout
    assert len(store.calls) == 1


def test_a_failed_record_still_gets_its_join_and_the_failure_line_first(monkeypatch: pytest.MonkeyPatch) -> None:
    store, client = _Store(fail_stamped=1, fail_unstamped=1), _Client()
    result = _run_join(monkeypatch, store, client)
    assert result.exit_code == 0, result.output
    lines = result.stdout.strip().splitlines()
    assert any(line.startswith("PUSH_RECORD_FAILED") for line in lines), lines
    assert lines[-1].startswith("PUSH_GROUP_JOINED"), lines


def test_a_bad_group_name_is_a_usage_error_before_anything_is_written(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    monkeypatch.setattr(ci_cmd, "_store", lambda: store)
    result = CliRunner().invoke(ci_cmd.ci_group, ["record-push", "--base", "nexus-develop", "--from-sha", "a" * 40, "--to-sha", "b" * 40,
                                                  "--join-group", "not a group"])
    assert result.exit_code == 2 and store.calls == []
