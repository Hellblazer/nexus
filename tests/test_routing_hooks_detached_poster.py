# SPDX-License-Identifier: AGPL-3.0-or-later
"""The routing hook's detached poster: the routing_events POST runs in a child and the hook never waits on it.

Moved out of ``tests/test_routing_hooks.py`` (over its size cap) when the promptness case was made robust to a
loaded host (nexus-2jomg.7). The shared helpers and the autouse account fixture come from that module.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import threading
import time as _time

import pytest

from tests.hooks.audience_harness import plain_repo
from tests.test_routing_hooks import (  # noqa: F401 -- the autouse fixture applies by being imported
    LIB_PATH,
    PROJECT_ROOT,
    _an_account_with_telemetry_on,
    _configure_engine,
    _drop_records,
    _isolate_endpoint_discovery,
    _load_lib,
    _seam,
    _telemetry_home,
)


# ---------------------------------------------------------------------------
# nexus-njn1a finding 9 / nexus-njn1a.1: the routing_events POST is made by a
# DETACHED child, and the hook never waits on the network.
#
# History. A 0.25 s per-socket-operation timeout sat below one cold HTTPS round
# trip to the managed edge: a shakedown box's drop meter held 646 `timeout`
# entries in 650 rows, 641 of them routing_events. The first fix (a 1.5 s
# in-hook join) stopped the drops but made every logged guard event, a deny or
# a routing-allow escape, wait up to 1.5 s for the engine before the decision
# was emitted (measured: median 1.58 s against a stalled engine, 0.35 s at the
# old 0.25 s). The POST now runs in a child started with its own session and
# stdout/stderr on the null device; the hook emits its decision and exits.
# Sam directive 2026-08-20 (nexus-gjv9b) stands: a metered drop, never a JSONL
# spool or retry file.
# ---------------------------------------------------------------------------

_ROUTING_DIR = LIB_PATH.parent
#: How much longer the hook may take against a stalled engine than against a refused port (seconds).
_PROMPT_SLACK_S: float = 1.0
_DENY_CMD = "cat /proc/1234/environ"  # credential_print_guard denies this


def _engine(delay: float, release=None):
    """A loopback engine answering the routing_events POST after *delay*; returns (server, bodies).

    With *release* (a ``threading.Event``) the engine answers when the event is set, or after *delay* at the
    latest, so a test can hold the reply until it has measured the hook."""
    import http.server

    bodies: list[dict] = []

    class _H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if release is None:
                _time.sleep(delay)
            else:
                release.wait(delay)
            try:
                bodies.append(json.loads(raw))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
            except OSError:
                pass

        def log_message(self, *a):  # noqa: ARG002
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, bodies


def _refused_port() -> int:
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _hook_env(tmp_path, port: int, token: str = "t") -> dict:
    """The hook's environment, with the engine named where telemetry looks: the account's ``config.yml`` (the account home
    :func:`_run_deny_hook` and the stubs below use). The environment's own endpoint variables are decoys."""
    _configure_engine(pathlib.Path(_telemetry_home(tmp_path)) / ".config" / "nexus", f"http://127.0.0.1:{port}", token)
    env = dict(os.environ)
    env.update({
        "NEXUS_CONFIG_DIR": str(tmp_path / "isolated-nexus-config"),
        "NX_DROPPED_WRITES_LOG_PATH": str(tmp_path / "dropped_writes.jsonl"),
        "NX_SERVICE_HOST": "127.0.0.1",
        "NX_SERVICE_PORT": "9",
        "NX_SERVICE_TOKEN": "decoy-token",
    })
    env.pop("NX_SERVICE_URL", None)
    return env


def _run_deny_hook(env: dict) -> tuple[subprocess.CompletedProcess, float]:
    # the event is recorded only with the user's telemetry setting on: a child process cannot reach the in-process account
    # seam, so it runs through the audience harness with an account home whose conexus.json turns it on
    base = pathlib.Path(env["NEXUS_CONFIG_DIR"]).parent
    cwd = plain_repo(base / "checkout")
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": _DENY_CMD}, "session_id": "s-1", "cwd": cwd})
    t0 = _time.monotonic()
    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "tests" / "hooks" / "audience_harness.py"), _telemetry_home(base),
         str(_ROUTING_DIR / "credential_print_guard.py")],
        input=payload, capture_output=True, text=True, env=env, timeout=30,
    )
    return proc, _time.monotonic() - t0


def _wait_for(predicate, timeout: float = 15.0, step: float = 0.05) -> bool:
    deadline = _time.monotonic() + timeout
    while _time.monotonic() < deadline:
        if predicate():
            return True
        _time.sleep(step)
    return predicate()


def test_the_hook_returns_promptly_while_the_childs_post_is_slow(tmp_path):
    """The deny is emitted without waiting for the engine. The engine here holds its answer until the hook
    has returned, or for 4.5 s at the latest. The hook, run with captured pipes (so a child that inherited
    stdout would hold the call open), returns with exactly the protocol JSON on stdout, and it takes no more
    than _PROMPT_SLACK_S longer than the same hook run just before against a port that refuses at once. The
    control absorbs host load (a loaded runner slows both runs alike), and the slack is below the 1.5 s
    in-hook join this section's history records, so a bounded wait on the poster fails as well as an
    unbounded one. The event still arrives, from the child, inside its 5 s post budget, because the engine
    answers as soon as the hook is measured."""
    control_proc, control = _run_deny_hook(_hook_env(tmp_path / "control", _refused_port()))
    assert control_proc.returncode == 0, control_proc.stderr
    release = threading.Event()
    srv, bodies = _engine(4.5, release)
    try:
        try:
            proc, elapsed = _run_deny_hook(_hook_env(tmp_path, srv.server_address[1]))
        finally:
            release.set()
        assert proc.returncode == 0, proc.stderr
        out = json.loads(proc.stdout)  # the whole of stdout is one JSON object
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert elapsed - control < _PROMPT_SLACK_S, (
            f"the hook took {elapsed:.2f}s against an engine that holds its answer, {control:.2f}s against one "
            f"that refuses at once"
        )
        assert _wait_for(lambda: len(bodies) == 1), "the detached child never delivered the event"
        assert bodies[0]["outcome"] == "deny" and bodies[0]["session_id"] == "s-1"
    finally:
        srv.shutdown()
    _time.sleep(0.5)  # a drop the child writes after the engine took the body lands before the read
    assert _drop_records(tmp_path / "dropped_writes.jsonl") == []


def test_a_failed_post_still_lands_exactly_one_drop_record(tmp_path):
    """Nothing is spooled and nothing is retried, but nothing is lost silently either: an engine that refuses
    the connection leaves one metered drop, written by the child, carrying the rule and outcome."""
    drops = tmp_path / "dropped_writes.jsonl"
    proc, _ = _run_deny_hook(_hook_env(tmp_path, _refused_port()))
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert _wait_for(lambda: len(_drop_records(drops)) >= 1), "the child recorded no drop"
    _time.sleep(0.5)  # a second record from a retry or a double write would land by now
    records = _drop_records(drops)
    assert len(records) == 1, records
    assert records[0]["hook"] == "routing_events" and records[0]["cause"] == "connect"
    assert records[0]["outcome"] == "deny" and records[0]["rule"]
    assert not any(p.suffix == ".jsonl" and p != drops for p in tmp_path.rglob("*.jsonl")), "a spool file"


def test_the_poster_child_prints_nothing(tmp_path):
    """The child's stdout and stderr are empty on success and on failure: stdout is the hook's protocol channel."""
    srv, bodies = _engine(0.0)
    env = _hook_env(tmp_path, 1)
    try:
        for port in (srv.server_address[1], _refused_port()):
            job = json.dumps({
                "record": {"rule": "r", "outcome": "deny"}, "base_url": f"http://127.0.0.1:{port}", "token": "t",
            }).encode()
            p = subprocess.run(
                [sys.executable, str(LIB_PATH), "--post-routing-event"], input=job,
                capture_output=True, env=env, timeout=30,
            )
            assert p.returncode == 0
            assert p.stdout == b"" and p.stderr == b"", (p.stdout, p.stderr)
    finally:
        srv.shutdown()
    assert len(bodies) == 1
    assert len(_drop_records(tmp_path / "dropped_writes.jsonl")) == 1


def test_the_childs_late_answer_is_a_single_outcome_never_a_success_and_a_drop(tmp_path, monkeypatch):
    """The child records a drop only on a real failure. An answer inside its deadline records nothing; one
    past it records exactly one timeout drop (the former in-hook join could count a late success as a drop and
    the row as delivered)."""
    _isolate_endpoint_discovery(tmp_path, monkeypatch)
    drops = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drops))
    lib = _load_lib()
    srv, bodies = _engine(0.5)
    try:
        job = json.dumps({
            "record": {"rule": "r", "outcome": "deny"},
            "base_url": f"http://127.0.0.1:{srv.server_address[1]}", "token": "t",
        }).encode()
        lib._ROUTING_POST_BUDGET_S = 3.0
        lib._poster_main(job)
        assert len(bodies) == 1 and _drop_records(drops) == []
        lib._ROUTING_POST_BUDGET_S = 0.2
        lib._poster_main(job)
    finally:
        srv.shutdown()
    (rec,) = _drop_records(drops)
    assert rec["cause"] == "timeout" and rec["rule"] == "r"


def test_a_child_that_cannot_start_is_metered_and_the_deny_is_still_emitted(tmp_path):
    """Fail-closed is unchanged: whatever happens to the child, the hook emits its deny. Here the interpreter
    path the child would be started with does not exist."""
    drops = tmp_path / "dropped_writes.jsonl"
    stub = (
        f"import sys; sys.path.insert(0, {str(_ROUTING_DIR)!r}); import _lib\n"
        + _seam(_telemetry_home(tmp_path))
        + "sys.executable = '/nonexistent/python'\n"
        "def body(p):\n"
        "    _lib.log_routing_event(rule='r', outcome='deny')\n"
        "    _lib.deny('refused')\n"
        "_lib.run_hook(body, fail_closed=True, rule_name='r')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", stub], input=json.dumps({"session_id": "s", "cwd": plain_repo(tmp_path / "checkout")}),
        capture_output=True, text=True, env=_hook_env(tmp_path, 1), timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    (rec,) = _drop_records(drops)
    assert rec["cause"] == "other" and "could not be started" in rec["error"]


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in child is a POSIX shell script")
def test_the_bearer_token_goes_to_the_child_over_stdin_never_argv(tmp_path):
    """``ps`` shows argv to every user on the box, so the token must travel over stdin (nexus-njn1a.1
    confirmation review). The stand-in interpreter records what the hook started it with."""
    seen_argv, seen_stdin = tmp_path / "argv.txt", tmp_path / "stdin.txt"
    fake = tmp_path / "fake-python"
    fake.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$0\" \"$@\" > {seen_argv}\ncat > {seen_stdin}\n")
    fake.chmod(0o755)
    stub = (
        f"import sys; sys.path.insert(0, {str(_ROUTING_DIR)!r}); import _lib\n"
        f"_lib._payload = {{'cwd': {plain_repo(tmp_path / 'checkout')!r}}}\n"
        + _seam(_telemetry_home(tmp_path))
        + f"sys.executable = {str(fake)!r}\n"
        "_lib.log_routing_event(rule='r', outcome='deny')\n"
    )
    env = _hook_env(tmp_path, 1, "tok-SENTINEL-njn1a")
    proc = subprocess.run([sys.executable, "-c", stub], capture_output=True, text=True, env=env, timeout=30)
    assert proc.returncode == 0, proc.stderr
    deadline = _time.monotonic() + 10
    while not (seen_stdin.exists() and seen_stdin.read_text()) and _time.monotonic() < deadline:
        _time.sleep(0.05)
    argv = seen_argv.read_text()
    assert "--post-routing-event" in argv, argv
    assert "tok-SENTINEL-njn1a" not in argv
    assert "tok-SENTINEL-njn1a" in seen_stdin.read_text()


def test_an_unresolvable_endpoint_is_metered_by_the_hook_without_a_child(tmp_path, monkeypatch):
    """No endpoint is a local fact: it is metered synchronously, and no child is started for it."""
    _isolate_endpoint_discovery(tmp_path, monkeypatch)
    drops = tmp_path / "dropped_writes.jsonl"
    monkeypatch.setenv("NX_DROPPED_WRITES_LOG_PATH", str(drops))
    for name in ("NX_SERVICE_HOST", "NX_SERVICE_PORT", "NX_SERVICE_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    lib = _load_lib(detached=True)
    started: list[tuple] = []
    lib._spawn_poster = lambda *a: started.append(a) or True
    lib.log_routing_event(rule="r", outcome="allow")
    assert started == []
    (rec,) = _drop_records(drops)
    assert rec["cause"] == "unresolvable"
