# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for nexus._session_end_launcher (nexus-2u7o, RDR-094 Phase C).

Contract pins:
  * Module top-level must NOT import anything from ``nexus`` -- only
    ``os`` and ``sys``. Keeps the fork-first guarantee intact on
    cold-cache Python startup (BANNED invariant per nexus-l828).
  * ``main()`` returns to the caller via the first-fork parent path
    (in the real world ~17ms; here we simulate the fork).
  * ``_run_session_end_synchronously`` calls
    ``nexus.hooks.session_end_flush`` (storage-only path; chroma
    teardown is owned by nx-mcp's lifespan + signal handler + atexit
    chain, unconditional as of 4.13.0) and swallows exceptions.
  * Platform-without-fork fallback runs synchronously.
"""
from __future__ import annotations

import importlib
import os
import sys
from unittest.mock import patch

import pytest
from tests._module_seam import patch_in
from tests._platform import posix_only, scrubbed_env


@pytest.fixture(autouse=True)
def _no_ambient_session_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """Left unisolated, a real (unmocked) call through
    ``_run_session_end_synchronously`` would resolve THIS pytest
    process's own ambient session id (``CLAUDE_CODE_SESSION_ID`` is
    genuinely set when the suite runs inside a live Claude Code Bash
    tool call) and attempt real work against the developer's actual
    ``~/.config/nexus/`` -- exactly the ambient-state contamination the
    project's dev-session hygiene rules exist to prevent. Force
    resolution to ``None`` for every test here (the conftest autouse
    fixture stubs the token-file tier), unless a test explicitly
    overrides.
    """
    monkeypatch.delenv("NX_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def test_module_does_not_import_nexus_submodules_at_top_level() -> None:
    """The whole point of this launcher is to delay nexus imports until
    after the double-fork. If ``nexus._session_end_launcher`` pulls in
    heavyweight submodules at import time, the cold-start race against
    Claude Code's shutdown SIGTERM reopens.
    """
    # Force a fresh import so module-level state is observable.
    for mod in list(sys.modules):
        if mod.startswith("nexus._session_end_launcher"):
            del sys.modules[mod]
    before = set(sys.modules)
    import nexus._session_end_launcher  # noqa: F401
    after = set(sys.modules)
    new = after - before
    heavy = {m for m in new if m.startswith("nexus.") and m != "nexus._session_end_launcher"}
    assert heavy == set(), (
        "nexus._session_end_launcher must not import any nexus submodule "
        f"at top level; got {heavy}"
    )


def test_run_session_end_synchronously_invokes_session_end_flush() -> None:
    """RDR-094 Phase C: grandchild path dispatches to session_end_flush.

    The pre-Phase-C contract was ``session_end`` which both flushed
    and stopped chroma. nx-mcp owns chroma teardown via its lifespan
    + signal handler + atexit chain (unconditional as of 4.13.0), so
    the launcher uses the storage-only entry to avoid racing the
    MCP-owned cleanup paths.
    """
    import nexus._session_end_launcher as launcher

    call_count = 0
    def fake_flush() -> str:
        nonlocal call_count
        call_count += 1
        return "stub"

    with patch("nexus.hooks.session_end_flush", side_effect=fake_flush):
        launcher._run_session_end_synchronously()
    assert call_count == 1


def test_run_session_end_synchronously_does_not_call_session_end() -> None:
    """Regression sentinel: launcher must call session_end_flush by name.

    ``session_end`` is now a thin pass-through (4.13.0 / Phase F), so
    routing through it would still produce the right result. But
    pinning the launcher to ``session_end_flush`` directly preserves
    the explicit "no chroma teardown here" contract -- if a future
    refactor adds anything to ``session_end``, the launcher's
    fork-first guarantee stays unaffected.
    """
    import nexus._session_end_launcher as launcher

    with (
        patch("nexus.hooks.session_end") as mock_full,
        patch("nexus.hooks.session_end_flush", return_value="stub"),
    ):
        launcher._run_session_end_synchronously()
    mock_full.assert_not_called()


def test_run_session_end_synchronously_swallows_exceptions() -> None:
    """The grandchild is detached -- exceptions must not propagate up or
    we'd drop the ``os._exit(0)`` and leave a zombie.
    """
    import nexus._session_end_launcher as launcher

    def boom() -> str:
        raise RuntimeError("intentional failure from test")

    with patch("nexus.hooks.session_end_flush", side_effect=boom):
        launcher._run_session_end_synchronously()  # must not raise


@posix_only("_daemonize_and_run is the POSIX double fork (os.fork); Windows takes _spawn_detached_cleanup")
def test_cleanup_not_called_in_daemonize_parent_path() -> None:
    """The first-fork parent must return without running the storage
    flush -- it lives only in the grandchild."""
    import nexus._session_end_launcher as launcher

    cleanup_calls: list[None] = []

    def fake_fork():
        return 12345  # simulate parent side of first fork

    with (
        patch_in("nexus._session_end_launcher", "os.fork", side_effect=fake_fork),
        patch.object(
            launcher, "_run_session_end_synchronously",
            side_effect=lambda: cleanup_calls.append(None),
        ),
    ):
        launcher._daemonize_and_run()

    assert cleanup_calls == []


@pytest.mark.parametrize(
    ("spawned", "expected"),
    [(True, ["spawn"]), (False, ["spawn", "sync"])],
    ids=["detached-child-started", "spawn-failed-runs-inline"],
)
def test_main_without_fork_spawns_detached_and_falls_back_inline(
    spawned: bool, expected: list[str],
) -> None:
    """On platforms without ``os.fork`` (Windows) the cleanup goes to a
    detached child so the hook returns inside its budget (nexus-34f7r).
    Inline only when that spawn failed, so cleanup is never skipped.

    Also pins the qwentescence-live-run fix: ``_print_service_tier_summary``
    -- a network read -- must NEVER be called from this branch, in either
    case. Reverted, the pre-fix code called it unconditionally after the
    if/else, so ``mock_summary.assert_not_called()`` fails against that
    code (T2 nexus/nexus-34f7r-live-windows-closing-bar-2026-09-27: that
    call took up to ~2.4s and got the whole hook, and the detached child
    with it, killed by Claude Code's ~1.6s cancel).
    """
    import nexus._session_end_launcher as launcher

    calls: list[str] = []

    def _spawn() -> bool:
        calls.append("spawn")
        return spawned

    with (
        patch("nexus._session_end_launcher.hasattr", return_value=False),
        patch.object(launcher, "_spawn_detached_cleanup", side_effect=_spawn),
        patch.object(launcher, "_run_session_end_synchronously",
                     side_effect=lambda: calls.append("sync")),
        patch.object(launcher, "_daemonize_and_run",
                     side_effect=lambda: calls.append("daemon")),
        patch.object(launcher, "_print_service_tier_summary") as mock_summary,
    ):
        launcher.main()
    assert calls == expected
    mock_summary.assert_not_called()


@pytest.mark.t2_tenant
def test_main_windows_inline_fallback_writes_nothing_to_stdout(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """nexus-34f7r qwentescence live run (T2 nexus/nexus-34f7r-live-windows-
    closing-bar-2026-09-27): Claude Code logged "Hook output does not
    start with {" from a structlog debug line the (unconfigured) launcher
    parent wrote straight to stdout -- the hook's protocol channel, not a
    log surface.

    Exercises the REAL Windows-shaped inline-fallback path end to end
    (spawn fails, so ``main()`` runs ``_run_session_end_synchronously()``
    for real, in this process) with nothing mocked below ``main()`` except
    the platform switch, the spawn outcome, and the config dir. With no
    ambient session id (the file's autouse fixture) ``session_end_flush``
    fails and logs through ``nexus.hooks``' own ambient
    ``structlog.get_logger()`` -- exactly the kind of call this bead's
    fix must keep off stdout. Reverted (drop the ``configure_hook_logging``
    call this bead adds to ``_run_session_end_synchronously``), that event
    has nowhere configured to go and structlog's default
    ``PrintLoggerFactory`` dumps it to stdout, failing this assertion.
    """
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "config"))

    import nexus._session_end_launcher as launcher

    with (
        patch("nexus._session_end_launcher.hasattr", return_value=False),
        patch.object(launcher, "_spawn_detached_cleanup", return_value=False),
    ):
        launcher.main()

    captured = capsys.readouterr()
    assert captured.out == "", f"structlog output leaked to stdout: {captured.out!r}"


@pytest.mark.t2_tenant
def test_run_session_end_synchronously_configures_hook_file_logging(
    tmp_path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """nexus-34f7r: neither the POSIX grandchild nor the Windows detached
    child ever called ``configure_logging``, so the "session_end log line
    lands" half of the bead's closing bar (T2 nexus/nexus-34f7r-live-
    windows-closing-bar-2026-09-27, Surprise 2) could not be met on any
    platform -- structlog's unconfigured default writes to stdout, and
    this function's caller always redirects stdout to the null device.
    ``_run_session_end_synchronously`` must configure hook-mode file
    logging before doing any cleanup work, so events land in
    ``<config>/logs/hook.log``. Reverted (drop the
    ``configure_hook_logging()`` call), no such file is ever created and
    this assertion fails.
    """
    config_dir = tmp_path / "config"
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config_dir))

    import nexus._session_end_launcher as launcher

    launcher._run_session_end_synchronously()

    log_path = config_dir / "logs" / "hook.log"
    assert log_path.exists(), (
        "the cleanup path must call configure_hook_logging so structlog "
        "output lands in hook.log rather than stdout's unconfigured default"
    )


def test_spawn_detached_cleanup_asks_for_breakaway_first_then_retries_without() -> None:
    """A job object that forbids breakaway refuses CreateProcess outright,
    so the second attempt drops that one flag and keeps the rest."""
    import subprocess

    import nexus._session_end_launcher as launcher

    seen: list[dict] = []

    def _popen(argv, **kwargs):
        seen.append({"argv": argv, **kwargs})
        if len(seen) == 1:
            raise PermissionError("breakaway not permitted by the job")
        return object()

    with patch.object(subprocess, "Popen", side_effect=_popen):
        assert launcher._spawn_detached_cleanup() is True

    base = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    assert [c["creationflags"] for c in seen] == [
        base | 0x01000000, base,  # first attempt adds CREATE_BREAKAWAY_FROM_JOB
    ]
    for call in seen:
        assert call["argv"] == [sys.executable, "-c", launcher._DETACHED_CHILD_CODE]
        assert call["stdin"] == call["stdout"] == call["stderr"] == subprocess.DEVNULL
        assert call["close_fds"] is True


def test_spawn_detached_cleanup_never_uses_detached_process() -> None:
    """``sys.executable`` on a uv tool install is the venv launcher
    (``Scripts\\python.exe``), which starts the real interpreter as its own
    child. Started with DETACHED_PROCESS, that child never ran a line on the
    clean Windows 11 guest (conexus 7.72.1, CPython 3.13.16): launcher and
    child were both still alive 20 s later and the cleanup never happened.
    CREATE_NO_WINDOW ran the same child in 0.11 s (T2
    nexus_rdr/224-windows-session-end-launcher). No attempt may carry
    DETACHED_PROCESS, and every attempt carries CREATE_NO_WINDOW."""
    import subprocess

    import nexus._session_end_launcher as launcher

    seen: list[int] = []

    def _popen(argv, **kwargs):
        seen.append(kwargs["creationflags"])
        raise OSError("refused")

    with patch.object(subprocess, "Popen", side_effect=_popen):
        assert launcher._spawn_detached_cleanup() is False
    assert len(seen) == 2
    for flags in seen:
        assert not flags & 0x00000008, f"DETACHED_PROCESS in 0x{flags:08x}"
        assert flags & 0x08000000, f"CREATE_NO_WINDOW missing from 0x{flags:08x}"


def test_spawn_detached_cleanup_reports_failure_when_both_attempts_fail() -> None:
    import subprocess

    import nexus._session_end_launcher as launcher

    with patch.object(subprocess, "Popen", side_effect=OSError("no")) as popen:
        assert launcher._spawn_detached_cleanup() is False
    assert popen.call_count == 2


def test_detached_child_code_runs_the_cleanup(tmp_path) -> None:
    """The ``-c`` string is the child's whole program, so run it for real.
    A scrubbed env with no endpoint keeps it off any real store; the flush
    fails soft, as it must, and the process exits 0."""
    import subprocess

    import nexus._session_end_launcher as launcher

    proc = subprocess.run(
        [sys.executable, "-c", launcher._DETACHED_CHILD_CODE],
        env=scrubbed_env(
            PATH=os.environ.get("PATH", ""),
            HOME=str(tmp_path / "home"),
            NEXUS_CONFIG_DIR=str(tmp_path / "config"),
        ),
        capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    # Non-vacuity: the cleanup really ran, which here means it reached the
    # storage flush and reported the missing endpoint.
    assert "session_end_storage_error" in proc.stdout + proc.stderr


@posix_only("_daemonize_and_run is the POSIX double fork (os.fork); Windows takes _spawn_detached_cleanup")
def test_daemonize_parent_path_returns_without_running_cleanup() -> None:
    """The first-fork parent returns immediately so Claude Code sees
    exit 0 in single-digit milliseconds. Cleanup does NOT run in the
    parent — only in the grandchild.
    """
    import nexus._session_end_launcher as launcher

    cleanup_calls: list[None] = []

    def fake_fork():
        # Simulate parent side of first fork (non-zero pid).
        return 12345

    with (
        patch_in("nexus._session_end_launcher", "os.fork", side_effect=fake_fork),
        patch.object(launcher, "_run_session_end_synchronously",
                     side_effect=lambda: cleanup_calls.append(None)),
    ):
        launcher._daemonize_and_run()
    assert cleanup_calls == [], (
        "first-fork parent must return without running cleanup; "
        f"got {len(cleanup_calls)} cleanup calls"
    )


@posix_only("_daemonize_and_run is the POSIX double fork (os.fork); Windows takes _spawn_detached_cleanup")
def test_daemonize_falls_through_to_sync_on_oserror() -> None:
    """If ``os.fork`` raises (e.g. fork rate-limit), fall through to
    synchronous cleanup rather than drop it.
    """
    import nexus._session_end_launcher as launcher

    calls: list[str] = []
    with (
        patch_in("nexus._session_end_launcher", "os.fork", side_effect=OSError("fork unavailable")),
        patch.object(launcher, "_run_session_end_synchronously",
                     side_effect=lambda: calls.append("sync")),
    ):
        launcher._daemonize_and_run()
    assert calls == ["sync"]


# ── the registered SessionEnd command (RDR-094 Phase C / nexus-l828) ─────────────


_LAUNCHER_STUB = "import os\nwith open(os.environ['STUB_LOG'], 'a') as log:\n    log.write('nx-session-end-launcher\\n')\n"
_NX_STUB = "import os, sys\nwith open(os.environ['STUB_LOG'], 'a') as log:\n    log.write('nx ' + ' '.join(sys.argv[1:]) + '\\n')\n"


def test_the_registered_session_end_command_starts_the_launcher_and_nothing_else(tmp_path) -> None:
    """Start every SessionEnd command ``hooks.json`` registers for a logout, as registered, with a stub launcher and a stub ``nx`` on PATH.
    The launcher program must run, once and promptly: it is the only entry that forks before it imports (the Click entry reopens the 2 s
    cold-start race against Claude Code's SIGTERM), so ``nx`` itself must never be started, and the removed detach fallback
    (``nx hook session-end-detach``) must not come back behind it."""
    import time  # noqa: PLC0415

    from tests.hooks._registered import Box, matching  # noqa: PLC0415 -- the helper starts uv

    log = tmp_path / "stub.log"
    box = Box(tmp_path, env_extra={"STUB_LOG": str(log)})
    box.fake("nx-session-end-launcher", _LAUNCHER_STUB)
    box.fake("nx", _NX_STUB)
    registered = matching("SessionEnd", "logout")
    assert registered, "nothing is registered for SessionEnd"
    for reg in registered:
        began = time.monotonic()
        proc = box.run(reg.hook, {"hook_event_name": "SessionEnd", "reason": "logout", "session_id": "end"})
        assert proc.returncode == 0, (reg.label, proc.stderr)
        assert time.monotonic() - began < reg.hook["timeout"], f"{reg.label} did not return inside its registered timeout"
    assert log.read_text(encoding="utf-8").splitlines() == ["nx-session-end-launcher"], log.read_text(encoding="utf-8")


def test_a_stalled_service_leaves_the_session_end_summary_inside_the_registered_timeout(tmp_path) -> None:
    """nexus-ov13k round-2 critique: the SessionEnd timeout must exceed the tier summary's worst case, or a service that stops answering
    surfaces a misleading "Hook cancelled" although the detached cleanup succeeded. The summary runs against a service that accepts the
    connection and never answers; the time it takes, plus the launcher's own start-up, must fit the SessionEnd registration's timeout."""
    import socket  # noqa: PLC0415
    import time  # noqa: PLC0415

    import nexus._session_end_launcher as launcher  # noqa: PLC0415
    from tests.hooks._registered import matching  # noqa: PLC0415

    class _InertManager:
        def bearer_for(self, base_url: str, tenant: str, *, deadline_s: float | None = None) -> str | None:
            return None

    startup_s = 3.0  # python start, fork dispatch and the endpoint resolve, before the summary's request
    timeouts = [r.hook["timeout"] for r in matching("SessionEnd", "logout")]
    assert timeouts, "no SessionEnd registration runs for a logout"
    with socket.socket() as stalled:
        stalled.bind(("127.0.0.1", 0))
        stalled.listen(8)
        url = f"http://127.0.0.1:{stalled.getsockname()[1]}"
        with (
            patch("nexus.session.resolve_session_id", return_value="sess-stalled"),
            patch("nexus.db.service_endpoint.resolve_service_endpoint", return_value=(url, "tok")),
            patch("nexus.db.data_token.get_data_token_manager", return_value=_InertManager()),
        ):
            began = time.monotonic()
            launcher._print_service_tier_summary()
            elapsed = time.monotonic() - began
    assert elapsed >= 1.0, f"the summary returned in {elapsed:.2f}s without waiting on the stalled service: the probe examined nothing"
    assert elapsed + startup_s <= min(timeouts), (elapsed, timeouts)



# ── _print_service_tier_summary: data-token override (nexus-ssqk9 fix pass) ──


class _FakeTierStore:
    """Records the kwargs it was constructed with; behaves as a no-op
    HttpTelemetryStore double for _print_service_tier_summary."""

    def __init__(self, *, base_url: str, _token: str) -> None:
        self.base_url = base_url
        self.token = _token

    def query_tier_writes_once(self, *, session_id: str, timeout: float = 2.0) -> list:
        return []

    def close(self) -> None:
        pass


def test_print_service_tier_summary_applies_data_token_override() -> None:
    """code-review Sig#1 (nexus-wrwb7 fix pass, nexus-ssqk9 relay):
    ``HttpTelemetryStore(base_url=..., _token=...)`` pins BOTH halves,
    which sets ``_token_pinned=True`` and used to permanently skip
    ``RefreshableHttpStoreMixin._apply_data_token_override`` -- this
    SessionEnd summary would never adopt a self-minted data token even
    with ``mint_token`` configured. The override must be applied
    explicitly, BEFORE construction, so the store is still built fully
    pinned (zero wait risk) but with the RIGHT token from the start."""
    import nexus._session_end_launcher as launcher

    captured: dict[str, str] = {}

    class _CapturingStore(_FakeTierStore):
        def __init__(self, *, base_url: str, _token: str) -> None:
            captured["base_url"] = base_url
            captured["token"] = _token
            super().__init__(base_url=base_url, _token=_token)

    deadlines: list[float | None] = []

    class _MintedManager:
        def bearer_for(self, base_url: str, tenant: str, *, deadline_s: float | None = None) -> str | None:
            deadlines.append(deadline_s)
            return "self-minted-data-token"

    with (
        patch("nexus.session.resolve_session_id", return_value="sess-123"),
        patch(
            "nexus.db.service_endpoint.resolve_service_endpoint",
            return_value=("http://127.0.0.1:9999", "static-service-token"),
        ),
        patch("nexus.db.data_token.get_data_token_manager", return_value=_MintedManager()),
        patch("nexus.db.t2.http_telemetry_store.HttpTelemetryStore", _CapturingStore),
    ):
        launcher._print_service_tier_summary()  # must not raise

    assert captured["token"] == "self-minted-data-token"
    assert captured["base_url"] == "http://127.0.0.1:9999"
    # the SessionEnd hook has 10 s in all: the mint's sleeps are bounded well inside it
    assert deadlines == [launcher._TIER_SUMMARY_MINT_DEADLINE_S] and launcher._TIER_SUMMARY_MINT_DEADLINE_S <= 5.0


def test_print_service_tier_summary_unconfigured_uses_static_token() -> None:
    """Zero behavior change when mint_token is not configured: the store
    must still be constructed with the static service token resolved by
    resolve_service_endpoint(), byte-identical to pre-nexus-wrwb7."""
    import nexus._session_end_launcher as launcher

    captured: dict[str, str] = {}

    class _CapturingStore(_FakeTierStore):
        def __init__(self, *, base_url: str, _token: str) -> None:
            captured["base_url"] = base_url
            captured["token"] = _token
            super().__init__(base_url=base_url, _token=_token)

    class _InertManager:
        def bearer_for(self, base_url: str, tenant: str, *, deadline_s: float | None = None) -> str | None:
            return None

    with (
        patch("nexus.session.resolve_session_id", return_value="sess-123"),
        patch(
            "nexus.db.service_endpoint.resolve_service_endpoint",
            return_value=("http://127.0.0.1:9999", "static-service-token"),
        ),
        patch("nexus.db.data_token.get_data_token_manager", return_value=_InertManager()),
        patch("nexus.db.t2.http_telemetry_store.HttpTelemetryStore", _CapturingStore),
    ):
        launcher._print_service_tier_summary()

    assert captured["token"] == "static-service-token"
    assert captured["base_url"] == "http://127.0.0.1:9999"


def test_print_service_tier_summary_exception_writes_no_stdout(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """POSIX-parent counterpart of the Windows stdout tests above:
    ``_print_service_tier_summary`` runs in the launcher's PARENT process,
    where nothing has ever called ``nexus.logging_setup.configure_logging``
    -- the module's pre-fork budget rule forbids it pre-fork, and nothing
    configures it post-fork either. Its except block used to call the
    ambient ``structlog.get_logger(__name__).debug(...)``, which in an
    unconfigured process falls through to structlog's default
    ``PrintLoggerFactory`` -- stdout, the hook's protocol channel. The
    qwentescence live run (nexus-34f7r, T2 nexus/nexus-34f7r-live-windows-
    closing-bar-2026-09-27, Surprise 3) caught Claude Code logging "Hook
    output does not start with {" from exactly this call.

    ``structlog.reset_defaults()`` forces the library's TRUE unconfigured
    state (``PrintLoggerFactory`` -> stdout) for this call, regardless of
    whatever an earlier test in this session may have left the stdlib
    logging bridge pointed at -- otherwise a leaked bridge to stderr from
    an unrelated ``configure_logging`` call elsewhere in the suite would
    make this assertion pass whether or not the fix is present, which
    defeats the point of a regression test. ``tests/conftest.py``'s
    autouse ``_restore_structlog_after_test`` snapshots the ambient config
    on fixture SETUP (before this reset) and restores exactly that on
    teardown, so this reset is local to this test's body.
    """
    import structlog

    import nexus._session_end_launcher as launcher

    structlog.reset_defaults()

    with (
        patch("nexus.session.resolve_session_id", return_value="sess-abc"),
        patch(
            "nexus.db.service_endpoint.resolve_service_endpoint",
            side_effect=RuntimeError("no endpoint"),
        ),
    ):
        launcher._print_service_tier_summary()  # must not raise

    captured = capsys.readouterr()
    assert captured.out == "", f"structlog output leaked to stdout: {captured.out!r}"
    assert "session_end_tier_summary" in captured.err, (
        f"the debug fallback must land on stderr, not vanish: {captured.err!r}"
    )

