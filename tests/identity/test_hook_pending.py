# SPDX-License-Identifier: AGPL-3.0-or-later
"""The hook's side of the pending bind (RDR-253): when its own registry file never appears it binds nothing and writes
``pending.<claude pid>.<OS start epoch>``. The MCP server's bind from that file is test_pending_bind.py. Tenant-free:
no engine call is made before the wait gives up."""
from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import structlog

from nexus import channel_launch
from nexus.daemon import service_registry
from nexus.db.pg_provision import CREDENTIALS_FILENAME
from nexus.hooks.identity_bind import bind_at_session_start, launch_name_from_args
from nexus.identity.holder import CommandLine, Processes, epoch_seconds
from nexus.identity.bind_client import IdentityApiError, IdentityClient, IdentityUnavailableError
from nexus.identity.pending import Pending, pending_files, read_pending, write_pending
from nexus.identity.token_file import TokenFile, token_path, update_token_file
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
        monkeypatch.setenv("NX_SERVICE_URL", "http://127.0.0.1:1")   # an engine is configured; it just does not resolve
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


def _lease(engine_or_factory, config: Path, procs: FakeProcesses, pid: int = 700) -> IdentityLease:
    factory = engine_or_factory if callable(engine_or_factory) else (lambda: engine_or_factory)
    return IdentityLease(client_factory=factory, config_dir=config, claude_pid=pid, procs=procs, clock=lambda: 1_000.0,
                         client_version="1", sleep=lambda s: None)


def _one_session(tmp_path: Path) -> tuple[FakeProcesses, Path]:
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(700, T0, session_id="sid-p")
    return procs, tmp_path / "config"


class _Failing(FakeEngine):
    """An engine whose next ``fail`` calls answer *status*."""

    def __init__(self, status: int) -> None:
        super().__init__()
        self.status, self.fail = status, 0

    def _refusal(self) -> None:
        if self.fail:
            self.fail -= 1
            raise IdentityApiError(self.status, None, "no")

    def bindings_by_host(self, *args, **kwargs):
        self._refusal()
        return super().bindings_by_host(*args, **kwargs)


@pytest.mark.parametrize("status", [500, 502, 503, 504, 408, 429])
def test_an_answer_that_says_later_at_session_start_leaves_a_pending_file(tmp_path: Path, status: int) -> None:
    """nexus-86omu: a 5xx from an edge in front of an engine that is still coming back is an outage, not a refusal."""
    engine = _Failing(status)
    seat = engine.stage(kind="seat", name="alpha", state="unheld")
    procs, config = _one_session(tmp_path)
    engine.fail = 1

    got = bind_at_session_start("sid-p", "startup", env={"NX_SEAT": "alpha"}, claude_pid=700, procs=procs,
                                client=engine, config_dir=config)

    assert got.bind_later == "server" and len(pending_files(config / "identity")) == 1
    lease = _lease(engine, config, procs)
    lease.tick()
    assert lease.identity == seat and pending_files(config / "identity") == []


def test_a_refusal_at_session_start_leaves_no_pending_file(tmp_path: Path) -> None:
    engine = _Failing(403)
    procs, config = _one_session(tmp_path)
    engine.fail = 1

    got = bind_at_session_start("sid-p", "startup", env={}, claude_pid=700, procs=procs, client=engine, config_dir=config)

    assert got.bind_later != "server" and pending_files(config / "identity") == []


class _LosesAnswers(FakeEngine):
    """A bind that commits and whose answer never arrives, ``lose`` times."""

    lose = 0

    def history(self, host: str, pid: int, proc_start: str) -> list[dict]:
        """As the engine answers it: the identities this process holds (the shared fake records none)."""
        return [self._view(r) for r in self.records.values()
                if (h := r["holder"]) and (h["host"], h["pid"], h["proc_start"]) == (host, pid, proc_start)]

    def bind(self, *args, **kwargs):
        view = super().bind(*args, **kwargs)
        if self.lose:
            self.lose -= 1
            raise IdentityUnavailableError("read timed out")
        return view


@pytest.mark.parametrize("answers_lost", [1, 2], ids=["the hook's", "the hook's and the server's first"])
def test_a_bind_whose_answer_was_lost_is_started_again_for_a_token(tmp_path: Path, answers_lost: int) -> None:
    """The engine committed the bind, so the next one reads the seat as already this process's: with no token file that
    must end with a fresh token, and the pending file stays until one is taken up (nexus-86omu)."""
    engine = _LosesAnswers()
    seat = engine.stage(kind="seat", name="alpha", state="unheld")
    procs, config = _one_session(tmp_path)
    engine.lose = answers_lost
    bind_at_session_start("sid-p", "startup", env={"NX_SEAT": "alpha"}, claude_pid=700, procs=procs, client=engine,
                          config_dir=config)
    lease = _lease(engine, config, procs)

    for _ in range(answers_lost - 1):
        lease.tick()
        assert lease.identity is None and len(pending_files(config / "identity")) == 1
    lease.tick()

    assert (lease.identity, lease.generation) == (seat, 1), "the same process: no new generation"
    assert lease.token and pending_files(config / "identity") == []


def test_a_resume_the_server_may_not_switch_to_starts_the_kept_identity_again_for_a_token(tmp_path: Path) -> None:
    """The process holds ``alpha`` with no token file and resumes another identity's session. The server may not switch;
    it must not retry the pending file for ever either (nexus-86omu)."""
    engine = FakeEngine()
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(700, T0, session_id="sid-r")
    config = tmp_path / "config"
    held = {"host": procs.host, "pid": 700, "started_at": 700_000, "proc_start": T0, "session_id": "sid-p", "pane": None}
    alpha = engine.stage(kind="seat", name="alpha", state="live", generation=1, holder=held)
    beta = engine.stage(kind="seat", name="beta", state="unheld", generation=1)
    engine.sessions["sid-r"] = (beta, 1)
    write_pending(config / "identity", Pending(session_id="sid-r", source="resume", seat=None, os_start=T0, claude_pid=700),
                  epoch_seconds(T0))
    lease = _lease(engine, config, procs)

    lease.tick()

    assert lease.identity == alpha and lease.token and pending_files(config / "identity") == []
    assert engine.sessions["sid-r"] == (beta, 1), "the resumed session stays indexed to its own identity"


def test_a_pending_file_stays_until_the_bound_record_is_taken_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bind goes through and the token file cannot be read back: the next heartbeat still has the pending file."""
    engine = FakeEngine()
    seat = engine.stage(kind="seat", name="alpha", state="unheld")
    procs, config = _one_session(tmp_path)
    bind_at_session_start("sid-p", "startup", env={"NX_SEAT": "alpha"}, claude_pid=700, procs=procs, client=_Down(),
                          config_dir=config)
    lease = _lease(engine, config, procs)
    with monkeypatch.context() as patch:
        patch.setattr("nexus.mcp.identity_lease.read_token_file", lambda *_a, **_k: None)
        lease.tick()
    assert lease.identity is None and len(pending_files(config / "identity")) == 1

    lease.tick()

    assert lease.identity == seat and pending_files(config / "identity") == []


def _no_endpoint(cls, **_):
    raise IdentityUnavailableError("no endpoint")


def _unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("NX_SERVICE_URL", "NX_SERVICE_TOKEN", "NX_MINT_TOKEN", "NX_SERVICE_HOST", "NX_SERVICE_PORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(IdentityClient, "from_config", classmethod(_no_endpoint))


def test_an_install_with_no_engine_configured_is_promised_no_later_bind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _unconfigured(monkeypatch)
    procs, config = _one_session(tmp_path)

    got = bind_at_session_start("sid-p", "startup", env={}, claude_pid=700, procs=procs, config_dir=config)

    assert pending_files(config / "identity") == [] and got.bind_later != "server"
    assert not any("later heartbeat" in n for n in got.notices)


def test_a_provisioned_local_install_with_its_engine_down_leaves_a_pending_file(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _unconfigured(monkeypatch)
    procs, config = _one_session(tmp_path)
    config.mkdir()
    (config / CREDENTIALS_FILENAME).write_text("PG_PORT=1\n")

    got = bind_at_session_start("sid-p", "startup", env={}, claude_pid=700, procs=procs, config_dir=config)

    assert got.bind_later == "server" and len(pending_files(config / "identity")) == 1


@pytest.mark.parametrize("how", ["the engine does not answer", "no engine endpoint resolves"])
def test_with_the_lease_off_no_pending_file_is_left(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    procs, config = _one_session(tmp_path)
    client = _Down()
    if how == "no engine endpoint resolves":
        _unconfigured(monkeypatch)
        monkeypatch.setenv("NX_SERVICE_URL", "http://127.0.0.1:1")
        client = None

    got = bind_at_session_start("sid-p", "startup", env={"NX_IDENTITY_LEASE": "0"}, claude_pid=700, procs=procs,
                                client=client, config_dir=config)

    assert pending_files(config / "identity") == [] and got.bind_later != "server"


def test_a_token_file_left_by_an_earlier_owner_of_the_pid_does_not_stop_the_pending_file(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A crashed Claude leaves its registry file and token file; the pid comes round again and the hook runs before the
    new registry file is there, with no engine to ask."""
    _unconfigured(monkeypatch)
    monkeypatch.setenv("NX_SERVICE_URL", "http://127.0.0.1:1")
    procs = FakeProcesses(tmp_path / "sessions")
    procs.start(700, T0, registry=False)
    procs.write_registry(700, 5, "2026-11-01T00:00:00Z", session_id="sid-old")
    config = tmp_path / "config"
    stale = TokenFile(identity="i9", generation=1, token="t", expires_at=2_000.0, session_id="sid-old", pid=700,
                      started_at=5, proc_start="2026-11-01T00:00:00Z", host=procs.host,
                      registry_dir=str(procs.sessions_dir), session_ids=("sid-old",))
    update_token_file(token_path(config / "identity", 700, 5), lambda _: stale)

    got = bind_at_session_start("sid-p", "startup", env={}, claude_pid=700, procs=procs, config_dir=config)

    assert got.held_identity == "" and len(pending_files(config / "identity")) == 1


class _Dead(BaseHTTPRequestHandler):
    """An endpoint that hangs up on every request without answering."""

    def handle(self) -> None:
        return


@contextmanager
def _serving(handler: type[BaseHTTPRequestHandler]):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


class _Cloud(BaseHTTPRequestHandler):
    """The mint route and the identity routes a named start needs, over one :class:`FakeEngine`."""

    engine: FakeEngine

    def log_message(self, *_args) -> None:
        return

    def _answer(self, body: object, status: int = 200) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        parts = url.path.removeprefix("/v1/identity/").split("/")
        try:
            if parts == ["bindings"] and query.get("history"):
                self._answer({"bindings": self.engine.history(query["host"], int(query["pid"]), query["proc_start"])})
            elif parts == ["bindings"]:
                pid = int(query["pid"]) if "pid" in query else None
                self._answer({"bindings": self.engine.bindings_by_host(query["host"], pid)})
            elif parts[0] == "alias":
                self._answer(self.engine.alias(parts[1]))
            else:
                self._answer(self.engine.show(parts[0]))
        except IdentityApiError as exc:
            self._answer(dict(exc.body) or {"error": exc.code}, exc.status)

    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/v1/data-tokens/mint":
            self._answer({"data_token": "data-token", "expires_in_seconds": 3600})
            return
        identity, verb = self.path.removeprefix("/v1/identity/").split("/")
        assert verb == "bind" and self.headers["Authorization"] == "Bearer data-token", self.path
        event, generation = body.pop("event"), body.pop("expected_generation")
        try:
            self._answer(self.engine.bind(identity, event, generation, body))
        except IdentityApiError as exc:
            self._answer(dict(exc.body) or {"error": exc.code}, exc.status)


def test_a_cloud_start_whose_mint_fails_is_bound_by_the_server_once_the_cloud_answers(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """nexus-86omu: a mint-only install with an unreachable cloud. The real client, from the configured credential: the
    mint failure is an engine that cannot be used, not a bug in the identity step."""
    from nexus.db import data_token

    for name in ("NX_SERVICE_URL", "NX_SERVICE_TOKEN", "NX_SERVICE_HOST", "NX_SERVICE_PORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NX_MINT_TOKEN", "mint-token")
    monkeypatch.setattr(data_token, "_MINT_BACKOFF_SCHEDULE", (0.0, 0.0))
    data_token.reset_data_token_manager()
    procs, config = _one_session(tmp_path)
    cloud = FakeEngine()
    seat = cloud.stage(kind="seat", name="alpha", state="unheld")
    up = type("Handler", (_Cloud,), {"engine": cloud})
    try:
        with _serving(_Dead) as dead, _serving(up) as alive:
            monkeypatch.setenv("NX_SERVICE_URL", dead)
            got = bind_at_session_start("sid-p", "startup", env={"NX_SEAT": "alpha"}, claude_pid=700, procs=procs,
                                        config_dir=config)
            assert got.bind_later == "server", got.notices
            assert len(pending_files(config / "identity")) == 1

            monkeypatch.setenv("NX_SERVICE_URL", alive)
            lease = _lease(lambda: IdentityClient.from_config(timeout=5.0), config, procs)
            lease.tick()

            assert lease.identity == seat and pending_files(config / "identity") == []
    finally:
        data_token.reset_data_token_manager()
