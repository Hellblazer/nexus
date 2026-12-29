# SPDX-License-Identifier: AGPL-3.0-or-later
"""How the upgrade runs a program, and the socket ``pg_upgrade --check`` of a running cluster needs
(nexus-3rc7t.15)."""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from nexus.daemon.service_registry import pid_running
from nexus.db.pg_upgrade import runner
from nexus.db.pg_upgrade.runner import ProgramFailed, pg_env, run_program, unix_socket_to_tcp

def python(code: str) -> list[str]:
    return [sys.executable, "-I", "-c", code]


def test_output_is_streamed_logged_and_scrubbed_of_the_password(tmp_path):
    seen: list[str] = []
    out = run_program(
        python("import os; print('pw=' + os.environ['PGPASSWORD']); print('done')"), cwd=tmp_path,
        password="s3cret-pw", timeout=60, log_path=tmp_path / "log/run.log", on_line=seen.append,
    )

    assert out == "pw=***\ndone" and seen == ["pw=***", "done"]
    assert (tmp_path / "log/run.log").read_text(encoding="utf-8") == "pw=***\ndone\n"


def test_a_failure_carries_the_tail(tmp_path):
    with pytest.raises(ProgramFailed, match="exited 3(.|\n)*it broke"):
        run_program(
            python("import sys; print('it broke'); sys.exit(3)"), cwd=tmp_path, password=None, timeout=60,
            log_path=tmp_path / "run.log",
        )


def test_a_program_past_its_timeout_is_killed(tmp_path):
    pids: list[int] = []
    with pytest.raises(ProgramFailed, match="did not finish"):
        run_program(
            python("import time; time.sleep(120)"), cwd=tmp_path, password=None, timeout=1,
            log_path=tmp_path / "run.log", on_spawn=pids.append,
        )
    if sys.platform == "win32":
        assert not pid_running(pids[0])
        return
    with pytest.raises(ChildProcessError):  # already reaped
        os.waitpid(pids[0], os.WNOHANG)


def test_no_inherited_pg_variable_reaches_the_program(monkeypatch):
    monkeypatch.setenv("PGHOSTADDR", "10.0.0.1")
    monkeypatch.setenv("PGSERVICE", "other")

    env = pg_env("pw")

    assert [k for k in env if k.startswith("PG")] == ["PGPASSWORD"]


@pytest.fixture
def short_dir() -> Iterator[Path]:
    if sys.platform == "win32":
        pytest.skip("The migration uses Unix sockets only on POSIX")
    with tempfile.TemporaryDirectory(prefix="nxs.", dir="/tmp") as path:
        yield Path(path)


@pytest.fixture
def echo() -> Iterator[int]:
    """A TCP server that answers each connection with what it sends, upper-cased."""
    server = socket.create_server(("127.0.0.1", 0))
    server.settimeout(0.1)
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue
            with conn:
                conn.settimeout(10)
                while data := conn.recv(1024):
                    conn.sendall(data.upper())

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield server.getsockname()[1]
    finally:
        stop.set()
        thread.join(15)
        server.close()


def ask(path: Path, data: bytes) -> bytes:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(10)
        client.connect(str(path))
        client.sendall(data)
        return client.recv(1024)


def test_the_socket_reaches_the_tcp_server_and_is_removed_afterwards(short_dir, echo):
    path = short_dir / ".s.PGSQL.1"

    with unix_socket_to_tcp(path, "127.0.0.1", echo):
        assert path.stat().st_mode & 0o077 == 0
        assert ask(path, b"hello") == b"HELLO"

    assert not path.exists()


def test_a_socket_left_by_a_killed_run_is_replaced_and_a_live_one_refused(short_dir, echo):
    path = short_dir / ".s.PGSQL.2"
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(path))
    stale.close()  # the file stays, nothing listens

    with unix_socket_to_tcp(path, "127.0.0.1", echo):
        assert ask(path, b"a") == b"A"
        with pytest.raises(ProgramFailed, match="another server is listening"):
            with unix_socket_to_tcp(path, "127.0.0.1", echo):
                pass
        assert ask(path, b"b") == b"B"  # the refusal left the first one alone


def test_a_socket_that_cannot_be_bound_is_refused(short_dir, echo):
    with pytest.raises(ProgramFailed, match="cannot listen on"):
        with unix_socket_to_tcp(short_dir / "absent" / ".s.PGSQL.3", "127.0.0.1", echo):
            pass


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root connects whatever the mode says")
def test_a_socket_that_cannot_be_checked_is_refused_and_kept(short_dir, echo):
    path = short_dir / ".s.PGSQL.4"
    closed = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    closed.bind(str(path))
    closed.close()
    path.chmod(0)

    with pytest.raises(ProgramFailed, match="exists and cannot be checked"):
        with unix_socket_to_tcp(path, "127.0.0.1", echo):
            pass

    assert path.exists()


def test_another_users_stale_socket_is_refused_and_kept(short_dir, echo, monkeypatch):
    path = short_dir / ".s.PGSQL.5"
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(path))
    stale.close()
    monkeypatch.setattr(runner, "service_identity", lambda: "another-user")

    with pytest.raises(ProgramFailed, match="belongs to another user"):
        with unix_socket_to_tcp(path, "127.0.0.1", echo):
            pass

    assert path.exists()
