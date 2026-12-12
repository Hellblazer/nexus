# SPDX-License-Identifier: AGPL-3.0-or-later
"""Start an engine on a port the ENGINE picks, and learn the number from it.

A fixture that probes for a free port (bind port 0, read the number, close the socket) and then hands the
number to the engine through ``NX_SERVICE_PORT`` leaves a window between the close and the engine's bind.
Another process on the box can take the port in that window; under pytest-xdist the other process is
often a sibling worker's test server that also bound port 0 (the ec37o decoy suite did, and a tripwire
client dialled the decoy instead of the engine). The engine binds the port itself instead: ``NX_SERVICE_PORT=0``
makes the OS choose, and ``NX_SERVICE_PORT_FILE`` is where the engine writes the number once it is
listening (``Main.java``, ``PortFile.java``). This module never binds a socket of its own.

Use :func:`spawn_service_on_own_port` where a fixture used ``_free_port()`` plus
:func:`tests.db._service_fixture.spawn_service`; the wait for readiness stays
:func:`tests.db._service_fixture.wait_for_service`, now on the returned port.
"""
from __future__ import annotations

import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from tests._child_process import kill_group
from tests.db._service_fixture import spawn_service

PORT_ENV = "NX_SERVICE_PORT"
PORT_FILE_ENV = "NX_SERVICE_PORT_FILE"
PORT_FILE_NAME = "engine.port"


def read_port_file(path: Path) -> int | None:
    """The port in *path*, or None while the file does not exist yet.

    The engine writes it by temp file and atomic rename, so a file that exists is whole; one that does not
    hold a port is a bug in the writer and raises rather than waiting for it to improve.
    """
    try:
        text = path.read_text(encoding="ascii")
    except FileNotFoundError:
        return None
    value = text.strip()
    if not value.isdigit() or not 0 < int(value) < 65536:
        raise RuntimeError(f"{PORT_FILE_ENV} {path} holds {text!r}, not a port number")
    return int(value)


def wait_for_port_file(
    path: Path,
    *,
    proc: subprocess.Popen,
    log_path: Path,
    timeout: float,
    poll_s: float = 0.1,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Block until the engine has written its port to *path*; return it.

    Raises RuntimeError at once when the process exits first, and TimeoutError (after stopping the process
    group) when *timeout* seconds pass; both carry the tail of the engine log, as ``wait_for_service`` does.
    The engine writes the file after it has migrated and bound, so *timeout* is the whole boot budget.
    """
    deadline = clock() + timeout
    while True:
        port = read_port_file(path)
        if port is not None:
            return port
        rc = proc.poll()
        if rc is not None:
            raise RuntimeError(f"the engine exited with rc={rc} before it wrote {path}{_log_tail(log_path)}")
        if clock() >= deadline:
            kill_group(proc)
            raise TimeoutError(f"the engine wrote no port to {path} in {timeout}s{_log_tail(log_path)}")
        sleep(poll_s)


def spawn_service_on_own_port(
    cmd: list[str],
    env: dict[str, str],
    *,
    log_dir: str | Path | None = None,
    timeout: float = 60.0,
) -> tuple[subprocess.Popen, Path, int]:
    """Spawn the engine with ``NX_SERVICE_PORT=0`` and return ``(proc, log_path, port)`` once it has bound.

    *env* is copied; its ``NX_SERVICE_PORT`` and ``NX_SERVICE_PORT_FILE`` are replaced. The port file lives
    beside the engine log (in *log_dir*, or a fresh temp directory), and any file already there is removed
    first so a reused directory cannot hand back an earlier engine's port. *timeout* bounds the wait for the
    port, which is the engine's migration plus its bind; follow with ``wait_for_service`` on the returned
    port for the boot floor.
    """
    d = Path(log_dir) if log_dir is not None else Path(tempfile.mkdtemp(prefix="nexus-svc-log-"))
    d.mkdir(parents=True, exist_ok=True)
    port_file = d / PORT_FILE_NAME
    port_file.unlink(missing_ok=True)
    spawn_env = {**env, PORT_ENV: "0", PORT_FILE_ENV: str(port_file)}
    proc, log_path = spawn_service(cmd, spawn_env, log_dir=d)
    port = wait_for_port_file(port_file, proc=proc, log_path=log_path, timeout=timeout)
    return proc, log_path, port


def _log_tail(log_path: Path) -> str:
    try:
        with open(log_path, encoding="utf-8", errors="replace") as fh:
            return f"\nTail of engine log ({log_path}):\n{fh.read()[-2000:]}"
    except OSError as exc:
        return f"\n(engine log unreadable: {exc})"


__all__ = [
    "PORT_ENV",
    "PORT_FILE_ENV",
    "PORT_FILE_NAME",
    "read_port_file",
    "spawn_service_on_own_port",
    "wait_for_port_file",
]
