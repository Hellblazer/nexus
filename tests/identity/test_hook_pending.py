# SPDX-License-Identifier: AGPL-3.0-or-later
"""The hook's side of the pending bind (RDR-253): when its own registry file never appears it binds nothing and writes
``pending.<claude pid>.<OS start epoch>``. The MCP server's bind from that file is test_pending_bind.py. Tenant-free:
no engine call is made before the wait gives up."""
from __future__ import annotations

from pathlib import Path

import pytest
import structlog

from nexus import channel_launch
from nexus.daemon import service_registry
from nexus.hooks.identity_bind import bind_at_session_start, launch_name_from_args
from nexus.identity.holder import CommandLine, Processes
from nexus.identity.bind_client import IdentityClient, IdentityUnavailableError
from nexus.identity.pending import pending_files, read_pending
from nexus.mcp.identity_lease import IdentityLease
from tests.identity.fake_engine import FakeEngine
from tests.identity.fakes import FakeProcesses

T0 = "2026-11-17T08:00:00Z"


class _Time:
    """A clock that only moves when the code sleeps, so a 5-second wait costs no time."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _NoEngine:  # noqa: D101
    def __getattr__(self, name: str):
        raise AssertionError(f"the engine must not be called before the registry file exists: {name}")


def test_a_registry_file_that_never_appears_leaves_a_pending_file_and_the_hook_says_so(tmp_path: Path) -> None:
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(700, T0, registry=False)                            # a running process, no registry file yet
    clock = _Time()
    got = bind_at_session_start("sid-p", "startup", env={"NX_SEAT": "alpha"}, claude_pid=700, procs=procs,
                                client=_NoEngine(), config_dir=tmp_path / "config", clock=clock, sleep=clock.sleep)
    assert got.outcome is None and any("not bound yet" in n for n in got.notices)
    assert clock.now - 1_000.0 >= 4.9, "it waited the full 5 seconds, polling"
    [path] = pending_files(tmp_path / "config" / "identity")
    record = read_pending(path)
    assert (record.session_id, record.source, record.seat, record.os_start, record.claude_pid) == ("sid-p", "startup", "alpha", T0, 700)
    assert path.name.startswith("pending.700.")


def _exact(*argv: str) -> CommandLine:
    return CommandLine(argv, exact=True)


def _split(line: str) -> CommandLine:
    return CommandLine(tuple(line.split()), exact=False)


@pytest.mark.parametrize(("line", "name"), [
    (_exact("/x/claude", "-n", "marginalia", "--resume", "abc"), "marginalia"),
    (_exact("claude", "--name=halcyon"), "halcyon"),
    (_exact("claude", "-n", "two words"), "two words"),
    (_exact("claude", "--resume", "abc"), None),
    (_exact("claude", "-n"), None),
    (_exact(), None),
    (_exact("claude", "-p", "kubectl -n board-keeper get pods"), None),
    (_exact("claude", "-p", "please run head -n board-keeper now"), None),
    (_exact("claude", "fix the bug", "-n", "seat"), "seat"),        # Claude Code takes an option after a prompt
    (_exact("claude", "--", "-n", "seat"), None),
    (_split("claude -n seat"), "seat"),
    (_split("claude --verbose --name seat"), "seat"),
    (_split("claude -p please run head -n board-keeper now"), None),
    (_split("claude -p 'kubectl -n board-keeper get pods'"), None),
    (_split("claude -- -n seat"), None),
])
def test_the_launch_name_is_an_option_of_the_launch_never_a_word_of_a_prompt(line: CommandLine, name: str | None) -> None:
    assert launch_name_from_args(line) == name


def test_where_no_exact_arguments_can_be_read_the_joined_line_is_marked_as_split(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service_registry, "process_argv", lambda pid, **_: [])
    monkeypatch.setattr(channel_launch, "read_command_line", lambda pid, **_: "claude -n seat\n")
    assert Processes(platform="linux").command_line(7) == CommandLine(("claude", "-n", "seat"), exact=False)
    monkeypatch.setattr(channel_launch, "read_command_line", lambda pid, **_: "")
    assert Processes(platform="linux").command_line(7) is None


def test_on_windows_an_unreadable_command_line_is_unreadable_not_the_image_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service_registry, "process_argv", lambda pid, **_: [])
    monkeypatch.setattr(channel_launch, "read_command_line", lambda pid, **_: r"C:\Program Files\claude.exe")
    assert Processes(platform="win32").command_line(7) is None


@pytest.mark.parametrize("env", [{}, {"NX_SEAT": "alpha"}], ids=["no NX_SEAT", "NX_SEAT"])
def test_a_hook_that_cannot_read_the_launch_says_so_unless_nx_seat_names_the_seat(tmp_path: Path, env: dict) -> None:
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(700, T0, registry=False)
    procs.launched.pop(700)                                          # the process runs; its arguments cannot be read
    clock = _Time()
    with structlog.testing.capture_logs() as logs:
        got = bind_at_session_start("sid-p", "startup", env=env, claude_pid=700, procs=procs, client=_NoEngine(),
                                    config_dir=tmp_path / "config", clock=clock, sleep=clock.sleep)
    assert any("command line could not be read" in n for n in got.notices) is (not env), got.notices
    assert [e for e in logs if e["event"] == "identity_launch_command_line_unreadable"], logs


@pytest.mark.parametrize(("env", "start_read", "why"), [
    ({"NX_IDENTITY_LEASE": "0"}, True, "NX_IDENTITY_LEASE=0"),
    ({}, False, "start time cannot be read"),
])
def test_a_missing_registry_file_promises_no_server_bind_that_cannot_happen(
        tmp_path: Path, env: dict, start_read: bool, why: str) -> None:
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(700, T0, registry=False)
    if not start_read:
        procs.os_start_unreadable.add(700)
    clock = _Time()
    got = bind_at_session_start("sid-p", "startup", env=env, claude_pid=700, procs=procs, client=_NoEngine(),
                                config_dir=tmp_path / "config", clock=clock, sleep=clock.sleep)
    assert why in got.text() and "will bind" not in got.text(), got.text()
    assert not pending_files(tmp_path / "config" / "identity")


def test_a_registry_file_that_is_not_this_processs_is_waited_past_like_an_absent_one(tmp_path: Path) -> None:
    """Claude deletes its registry file only on a clean exit. A crashed earlier owner of the pid leaves one behind: its
    sessionId is not the payload's and its procStart is not this process's OS start time, so its startedAt would be
    wrong. The hook waits past it (5 s, then the pending file) and takes the right one when it appears."""
    from nexus.identity.binder import LaunchFacts, SessionBinder

    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(700, T0, registry=False)
    procs.write_registry(700, 111, "2026-11-10T00:00:00Z", session_id="old-owner-sid")     # stale: other session and start
    clock = _Time()
    binder = SessionBinder(client=_NoEngine(), procs=procs, identity_dir=tmp_path / "identity", clock=clock, sleep=clock.sleep)
    facts = LaunchFacts(source="startup", session_id="sid-new", host=procs.host, claude_pid=700, proc_start=T0)
    assert binder.await_registry(facts) is False and clock.now - 1_000.0 >= 4.9 and facts.started_at is None

    procs.write_registry(700, 222, "2026-11-10T00:00:00Z", session_id="sid-new")           # right session, wrong start
    assert binder.await_registry(facts) is False
    procs.write_registry(700, 333, T0, session_id="sid-new")                               # this process's own file
    assert binder.await_registry(facts) is True and facts.started_at == 333


class _Down:
    """An engine nothing can reach: every call raises."""

    def close(self) -> None:
        return

    def __getattr__(self, name: str):
        def unreachable(*_args, **_kwargs):
            raise IdentityUnavailableError("connection refused")

        return unreachable


@pytest.mark.parametrize("how", ["the engine does not answer", "no engine endpoint resolves"])
@pytest.mark.parametrize("server_built_a_client_first", [False, True], ids=["engine back", "the server's first client is dead"])
def test_a_start_with_no_engine_leaves_a_pending_file_the_server_binds_from_when_it_answers(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, server_built_a_client_first: bool) -> None:
    """nexus-86omu: the engine was down at SessionStart (a power outage), nothing was left for the MCP server, and the
    session stayed unbound until /clear or restart. A server whose first client points at a dead endpoint (a local
    engine comes back on another port) resolves it again."""
    engine = FakeEngine()
    seat = engine.stage(kind="seat", name="alpha", state="unheld")
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(700, T0, session_id="sid-p")
    config = tmp_path / "config"
    if how == "no engine endpoint resolves":
        def no_endpoint(cls, **_):
            raise IdentityUnavailableError("no endpoint")

        monkeypatch.setattr(IdentityClient, "from_config", classmethod(no_endpoint))
        client = None
    else:
        client = _Down()
    got = bind_at_session_start("sid-p", "startup", env={"NX_SEAT": "alpha"}, claude_pid=700, procs=procs,
                                client=client, config_dir=config)
    [path] = pending_files(config / "identity")
    assert (read_pending(path).seat, got.bind_later) == ("alpha", "server")

    clients = [_Down(), engine] if server_built_a_client_first else [engine]
    lease = IdentityLease(client_factory=lambda: clients.pop(0), config_dir=config, claude_pid=700, procs=procs,
                          clock=lambda: 1_000.0, client_version="1", sleep=lambda s: None)
    if server_built_a_client_first:
        lease.tick()
        assert lease.identity is None and pending_files(config / "identity") == [path], "kept for the next heartbeat"
    lease.tick()

    assert lease.identity == seat
    assert pending_files(config / "identity") == []


def test_a_compaction_with_no_engine_leaves_no_pending_file(tmp_path: Path) -> None:
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(700, T0, session_id="sid-p")
    for client in (_Down(), None):
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(IdentityClient, "from_config",
                          classmethod(lambda cls, **_: (_ for _ in ()).throw(IdentityUnavailableError("no endpoint"))))
            bind_at_session_start("sid-p", "compact", env={"NX_SEAT": "alpha"}, claude_pid=700, procs=procs,
                                  client=client, config_dir=tmp_path / "config")
    assert pending_files(tmp_path / "config" / "identity") == []
