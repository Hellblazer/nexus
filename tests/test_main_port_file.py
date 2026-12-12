# SPDX-License-Identifier: AGPL-3.0-or-later
"""``NX_SERVICE_PORT_FILE`` through the real jar: where ``Main`` clears it and what a failed clear does.

The Java unit test (``PortFileTest``) covers ``PortFile`` alone. Where ``Main`` calls it is behaviour a caller sees,
so it is tested here against the shipped jar, in the style of ``tests/test_main_bootstrap_failure.py``:

* a clear that fails (the path is a non-empty directory) exits 1 with ``event=port_file_clear_failed``, which also
  shows the clear runs at boot, ahead of the write;
* an engine the singleton lock refuses leaves the file of the engine that holds the lock alone, because the clear
  comes after the lock check.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from tests._child_process import kill_group, popen_in_group
from tests._engine_substrate import ensure_engine
from tests.db._service_fixture import jvm_error_file_arg
from tests.db._service_port import read_port_file
from tests.test_main_bootstrap_failure import _JAR, _wait_ready

_EXIT_TIMEOUT_S = 120


def _spawn(state: dict, dbname: str, port_file: Path, log_path: Path, **extra: str):
    java = shutil.which("java")
    assert java is not None, "no java on PATH"
    url = f"jdbc:postgresql://127.0.0.1:{state['pg_port']}/{dbname}"
    env = {
        **os.environ,
        "NX_SERVICE_PORT": "0",
        "NX_SERVICE_PORT_FILE": str(port_file),
        "NX_SERVICE_TOKEN": "port-file-token",
        "NX_DB_URL": url,
        "NX_DB_USER": "nexus_svc",
        "NX_DB_PASS": "nexus_svc_pass",
        "NX_POOL_SIZE": "4",
        "NX_DB_ADMIN_URL": url,
        "NX_DB_ADMIN_USER": state["pg_user"],
        "NX_DB_ADMIN_PASS": "",
        **extra,
    }
    env.pop("NX_STORAGE_BACKEND", None)
    if state.get("onnx_root"):
        env["NX_ONNX_MODEL_DIR"] = state["onnx_root"]
    fh = open(log_path, "wb")  # noqa: SIM115 — closed by the caller after reaping
    argv = [java, jvm_error_file_arg(), "-jar", str(_JAR)]
    return popen_in_group(argv, popen=subprocess.Popen, env=env, stdout=fh, stderr=fh), fh


def _reap(proc: subprocess.Popen, fh) -> None:
    kill_group(proc)
    proc.wait(timeout=30)
    fh.close()


@pytest.fixture
def fresh_db(request: pytest.FixtureRequest) -> tuple[dict, str]:
    state = ensure_engine()
    name = "nx_portfile_" + uuid.uuid4().hex[:12]
    pg = Path(state["pg_bin"])
    base = ["-h", "127.0.0.1", "-p", str(state["pg_port"]), "-U", state["pg_user"]]
    subprocess.run([str(pg / "createdb"), *base, name], check=True, capture_output=True, timeout=60)
    request.addfinalizer(
        lambda: subprocess.run([str(pg / "dropdb"), "--force", *base, name], capture_output=True, timeout=60)
    )
    return state, name


@pytest.mark.needs_stamped_jar
def test_a_clear_that_fails_exits_1_naming_the_event(fresh_db: tuple[dict, str], tmp_path: Path) -> None:
    """A non-empty directory at the path cannot be deleted: the boot stops with the clear's own event."""
    state, dbname = fresh_db
    assert _JAR.exists(), f"gate jar missing at {_JAR}; run scripts/build-gate-jar.sh"
    blocked = tmp_path / "port.d"
    blocked.mkdir()
    (blocked / "keep").write_text("x")
    log = tmp_path / "clear-fails.log"
    proc, fh = _spawn(state, dbname, blocked, log)
    try:
        rc = proc.wait(timeout=_EXIT_TIMEOUT_S)
    finally:
        _reap(proc, fh)
    out = log.read_text(errors="replace")
    assert rc == 1, f"expected exit 1, got {rc}. log tail:\n{out[-2000:]}"
    assert "event=port_file_clear_failed" in out, out[-2000:]
    assert "event=port_file_write_failed" not in out, "the boot went on past a failed clear: " + out[-2000:]
    assert (blocked / "keep").exists()


@pytest.mark.needs_stamped_jar
def test_an_engine_refused_the_lock_leaves_the_holders_port_file(fresh_db: tuple[dict, str], tmp_path: Path) -> None:
    """Engine B is refused the singleton lock and must not delete the file engine A wrote."""
    state, dbname = fresh_db
    assert _JAR.exists(), f"gate jar missing at {_JAR}; run scripts/build-gate-jar.sh"
    port_file = tmp_path / "engine.port"
    stale = "1\n"
    port_file.write_text(stale)  # a dead engine's file: A's boot replaces it

    log_a = tmp_path / "a.log"
    proc_a, fh_a = _spawn(state, dbname, port_file, log_a)
    try:
        assert _wait_ready(proc_a, log_a), f"engine A never reached service_ready:\n{log_a.read_text(errors='replace')[-1500:]}"
        port_a = read_port_file(port_file)
        assert port_a is not None and port_a != 1, f"A's boot left {port_file.read_text()!r}"
        with socket.create_connection(("127.0.0.1", port_a), timeout=5):
            pass  # the file names the port A listens on

        log_b = tmp_path / "b.log"
        proc_b, fh_b = _spawn(state, dbname, port_file, log_b, NX_ENGINE_SINGLETON_LOCK_WAIT_SECONDS="0")
        try:
            rc_b = proc_b.wait(timeout=_EXIT_TIMEOUT_S)
        finally:
            _reap(proc_b, fh_b)
        out_b = log_b.read_text(errors="replace")
        assert rc_b == 1, f"B should be refused the lock, rc={rc_b}:\n{out_b[-2000:]}"
        assert "engine_singleton_lock_refused" in out_b, out_b[-2000:]
        assert read_port_file(port_file) == port_a, "the refused engine deleted or rewrote the holder's port file"
    finally:
        _reap(proc_a, fh_a)
