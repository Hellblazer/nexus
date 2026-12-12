# SPDX-License-Identifier: AGPL-3.0-or-later
"""``tests/db/_service_port.py``: the engine binds its own port, the fixture never probes one.

The race this closes (develop flake, ec37o decoy suite): a fixture bound port 0, closed the socket and gave the
number to the engine, and in that gap another xdist worker's test server bound the same port. These tests run a
stand-in engine (a script that does what ``Main.java`` does with ``NX_SERVICE_PORT=0`` and
``NX_SERVICE_PORT_FILE``) through the real ``spawn_service``, and pin that the fixture hands the engine port 0
and returns the port the child is actually listening on. The real engine honouring the variable is exercised by every
converted engine fixture under ``tests/db/`` (the ``-m integration`` files).
"""
from __future__ import annotations

import os
import socket
import sys
import textwrap
from pathlib import Path

import pytest

from tests._child_process import kill_group, pid_alive
from tests.db import _service_port as sp

# Stand-in engine: what Main.java does after its listener is bound. Records the env it was given, binds the port
# it was asked for (0 = the OS chooses), writes the port by temp file and rename, then serves until killed.
_FAKE_ENGINE = textwrap.dedent(
    """
    import os, socket, sys, time
    record = sys.argv[1]
    asked = os.environ["NX_SERVICE_PORT"]
    open(record, "w").write(asked)
    if len(sys.argv) > 2 and sys.argv[2] == "die":
        print("boom: cannot start", flush=True)
        sys.exit(3)
    if len(sys.argv) > 2 and sys.argv[2] == "silent":
        time.sleep(600)
    if len(sys.argv) > 2 and sys.argv[2] == "garbage":
        open(os.environ["NX_SERVICE_PORT_FILE"], "w").write("not a port\\n")
        time.sleep(600)
    s = socket.socket()
    s.bind(("127.0.0.1", int(asked)))
    s.listen(5)
    target = os.environ["NX_SERVICE_PORT_FILE"]
    tmp = target + ".tmp"
    open(tmp, "w").write(str(s.getsockname()[1]) + "\\n")
    os.replace(tmp, target)
    time.sleep(600)
    """
)


def _fake_cmd(tmp_path: Path, mode: str = "serve") -> list[str]:
    return [sys.executable, "-c", _FAKE_ENGINE, str(tmp_path / "asked"), mode]


def _connects(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
    except OSError:
        return False
    return True


def test_the_returned_port_is_the_one_the_engine_is_listening_on(tmp_path: Path) -> None:
    proc, _log, port = sp.spawn_service_on_own_port(_fake_cmd(tmp_path), {}, log_dir=tmp_path / "log", timeout=30.0)
    try:
        assert _connects(port)
        assert (tmp_path / "asked").read_text() == "0", "the engine is asked for port 0, never a number the fixture chose"
    finally:
        kill_group(proc)


def test_a_port_held_by_a_decoy_is_never_handed_to_the_engine(tmp_path: Path) -> None:
    """Many engines and many decoys, all binding port 0: no engine reports a port a decoy holds."""
    decoys = []
    engines = []
    try:
        for i in range(8):
            d = socket.socket()
            d.bind(("127.0.0.1", 0))
            d.listen(1)
            decoys.append(d)
            engines.append(sp.spawn_service_on_own_port(
                _fake_cmd(tmp_path / f"e{i}"), {}, log_dir=tmp_path / f"e{i}" / "log", timeout=30.0))
        held = {d.getsockname()[1] for d in decoys}
        ports = [e[2] for e in engines]
        assert len(set(ports)) == len(ports)
        assert not held & set(ports)
    finally:
        for d in decoys:
            d.close()
        for proc, _log, _port in engines:
            kill_group(proc)


def test_an_engine_that_exits_before_binding_fails_at_once_with_its_log(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match=r"(?s)rc=3.*boom: cannot start"):
        sp.spawn_service_on_own_port(_fake_cmd(tmp_path, "die"), {}, log_dir=tmp_path / "log", timeout=30.0)


def _assert_stopped(exc: BaseException) -> None:
    proc = exc.proc  # type: ignore[attr-defined]  # the wait attaches the process it stopped
    assert proc.wait(timeout=15) is not None, "the engine process is still running"
    assert not pid_alive(proc.pid)


def test_an_engine_that_never_binds_times_out_and_is_stopped(tmp_path: Path) -> None:
    with pytest.raises(TimeoutError, match="wrote no port") as caught:
        sp.spawn_service_on_own_port(_fake_cmd(tmp_path, "silent"), {}, log_dir=tmp_path / "log", timeout=1.0)
    _assert_stopped(caught.value)


def test_a_port_file_that_holds_no_port_stops_the_engine_too(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="not a port number") as caught:
        sp.spawn_service_on_own_port(_fake_cmd(tmp_path, "garbage"), {}, log_dir=tmp_path / "log", timeout=30.0)
    _assert_stopped(caught.value)


def test_a_port_file_left_in_a_reused_directory_is_not_taken_for_this_engines(tmp_path: Path) -> None:
    log_dir = tmp_path / "log"
    log_dir.mkdir()
    (log_dir / sp.PORT_FILE_NAME).write_text("1\n")  # an earlier engine's
    with pytest.raises(TimeoutError):
        sp.spawn_service_on_own_port(_fake_cmd(tmp_path, "silent"), {}, log_dir=log_dir, timeout=1.0)


def test_read_port_file(tmp_path: Path) -> None:
    f = tmp_path / "p"
    assert sp.read_port_file(f) is None
    f.write_text("41234\n")
    assert sp.read_port_file(f) == 41234
    for bad in ("", "abc\n", "0\n", "70000\n", "-5\n"):
        f.write_text(bad)
        with pytest.raises(RuntimeError, match="not a port number"):
            sp.read_port_file(f)


def test_a_port_for_postgres_is_below_the_ephemeral_ranges() -> None:
    """Postgres cannot bind port 0 and report it, so its fixture draws from the substrate's low range, which a test
    server binding port 0 never reaches (Linux ephemeral 32768+, macOS 49152+)."""
    ports = {sp.free_port_below_ephemeral() for _ in range(20)}
    assert all(20000 <= p < 29000 for p in ports), ports


def _fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, port_script: str) -> Path:
    """A ``docker`` on PATH that runs *port_script* for ``docker port`` and appends every other call to a log."""
    log = tmp_path / "docker-calls.log"
    fake = tmp_path / "docker"
    fake.write_text(f'#!/bin/sh\nif [ "$1" = port ]; then\n{port_script}\nfi\necho "$@" >> {log}\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    return log


def test_the_docker_published_port_is_read_back_from_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``docker run -p 127.0.0.1::5432`` lets docker pick the host port; ``docker port`` names it (an IPv6 line may follow)."""
    log = _fake_docker(tmp_path, monkeypatch, 'printf "127.0.0.1:49153\\n[::]:49153\\n"; exit 0')
    assert sp.docker_published_port("ctr") == 49153
    assert not log.exists(), "a container whose port was read is left running"


def test_a_container_whose_port_cannot_be_read_is_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fixtures call this before they yield, so their teardown will not run: the helper removes the container."""
    log = _fake_docker(tmp_path, monkeypatch, "exit 0")  # docker port prints nothing
    with pytest.raises(RuntimeError, match="printed nothing"):
        sp.docker_published_port("leaky", timeout=0.5)
    assert log.read_text().splitlines() == ["rm -f leaky"]
