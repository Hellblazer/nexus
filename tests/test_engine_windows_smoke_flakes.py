# SPDX-License-Identifier: AGPL-3.0-or-later
"""The two flakes of the win-release engine leg on develop 440afef717 (run 51884436118, nexus-p2o42).

The health wait can connect to itself: before the engine listens, the client's connect may take the engine's
port as its own source port and read back its own request (``BadStatusLine "GET /health HTTP/1.1"``). And
``test_ensure_model_replaces_a_corrupt_copy`` lost ``os.replace`` of a small file under %TEMP% to a
``PermissionError`` (WinError 5), most likely a real-time scanner still holding it.

Split from ``tests/test_engine_windows_smoke.py``, which is near its size cap.
"""

from __future__ import annotations

import errno
import os
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import BadStatusLine
from pathlib import Path

import pytest

import engine_windows_smoke as es
from tests._module_seam import setattr_in
from tests.test_engine_windows_smoke import BLOBS, FakeProc, _fetcher, _pins

_OWN_REQUEST = BadStatusLine("GET /health HTTP/1.1\r\n")


class _Health:
    """Answers ``/health`` with each of *answers* in turn (an exception is raised), then 200."""

    def __init__(self, *answers: Exception | tuple[int, str]) -> None:
        self.answers = list(answers)
        self.gets = 0

    def get(self, url: str, headers: dict[str, str]) -> tuple[int, str]:
        self.gets += 1
        answer = self.answers.pop(0) if self.answers else (200, "ok")
        if isinstance(answer, Exception):
            raise answer
        return answer


def _wait(
    tmp_path: Path, http, proc: FakeProc, *, timeout_s: int = 10, base: str = "http://127.0.0.1:1"
) -> tuple[list[float], list[str]]:
    """Run ``wait_healthy``; returns what it slept and what it emitted."""
    log = tmp_path / "engine.log"
    log.write_text("event=boot_marker\n", encoding="utf-8")
    slept: list[float] = []
    out: list[str] = []
    es.wait_healthy(http, base, proc, log, timeout_s=timeout_s, sleep=slept.append, emit=out.append)
    return slept, out


def test_our_own_request_read_back_is_retried_and_reported(tmp_path: Path) -> None:
    http = _Health(_OWN_REQUEST)
    slept, out = _wait(tmp_path, http, FakeProc())
    assert slept == [1]
    assert http.gets == 2
    assert len(out) == 1 and "GET /health HTTP/1.1" in out[0]


@contextmanager
def _echo_then_ok() -> Iterator[str]:
    """A loopback listener whose first answer is the request itself, as a self-connect reads it, and whose
    second is a 200."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    server.settimeout(10)

    def serve() -> None:
        for echo in (True, False):
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(10)
                request = b""
                while b"\r\n\r\n" not in request:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    request += chunk
                conn.sendall(request if echo else b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.getsockname()[1]}"
    finally:
        server.close()
        thread.join(15)


def test_the_real_client_reading_its_own_request_is_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    with _echo_then_ok() as base:
        slept, out = _wait(tmp_path, es.UrllibHttp(), FakeProc(), base=base)
    assert slept == [1]
    assert len(out) == 1 and "GET /health HTTP/1.1" in out[0]


@pytest.mark.parametrize(
    "error",
    [
        BadStatusLine("<html>garbage</html>\r\n"),
        BadStatusLine("GET /healthz HTTP/1.1\r\n"),
        ConnectionResetError(10054, "reset"),
        OSError(errno.EIO, "io"),
        RuntimeError("boom"),
    ],
    ids=["garbage-status-line", "another-request", "connection-reset", "os-error", "runtime-error"],
)
def test_any_other_failure_of_the_health_get_is_raised_at_once(tmp_path: Path, error: Exception) -> None:
    http = _Health(error)
    with pytest.raises(type(error)) as raised:
        _wait(tmp_path, http, FakeProc())
    assert raised.value is error
    assert http.gets == 1


def test_an_engine_that_died_behind_a_broken_health_answer_fails_at_once_with_the_log_tail(tmp_path: Path) -> None:
    http = _Health(*[_OWN_REQUEST] * 100)
    with pytest.raises(es.SmokeError, match=r"(?s)exited with code 1 during startup.*event=boot_marker"):
        _wait(tmp_path, http, FakeProc(dies_at_poll=2))
    assert http.gets == 1


def test_a_health_answer_that_stays_broken_times_out_naming_it(tmp_path: Path) -> None:
    http = _Health(*[_OWN_REQUEST] * 100)
    with pytest.raises(es.SmokeError, match=r"(?s)never became healthy in 3s.*BadStatusLine.*event=boot_marker"):
        _wait(tmp_path, http, FakeProc(), timeout_s=3)
    assert http.gets == 3


def test_a_timeout_does_not_name_an_answer_older_than_the_last_one(tmp_path: Path) -> None:
    http = _Health(_OWN_REQUEST, (0, ""), (0, ""))
    with pytest.raises(es.SmokeError, match="never became healthy in 3s") as raised:
        _wait(tmp_path, http, FakeProc(), timeout_s=3)
    assert "BadStatusLine" not in str(raised.value)


def _failing_replace(monkeypatch: pytest.MonkeyPatch, error: Exception, *, times: int) -> list[Path]:
    """``os.replace`` as the script sees it, raising *error* on the first *times* calls; returns the
    destinations asked."""
    asked: list[Path] = []
    real = os.replace

    def replace(src: Path, dest: Path) -> None:
        asked.append(Path(dest))
        if len(asked) <= times:
            raise error
        real(src, dest)

    setattr_in(monkeypatch, es, "os.replace", replace)
    return asked


def _ensure_one(tmp_path: Path, slept: list[float], out: list[str]) -> Path:
    blobs = {"model.onnx": BLOBS["model.onnx"]}
    return es.ensure_model(
        tmp_path, fetch=_fetcher(blobs, []), repo="o/r", pins=_pins(blobs), emit=out.append, sleep=slept.append
    )


def _held() -> PermissionError:
    return PermissionError(errno.EACCES, "Access is denied")


def test_a_file_something_still_holds_is_moved_into_place_on_a_later_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = _held()
    error.winerror = 5  # what Windows sets; absent elsewhere
    asked = _failing_replace(monkeypatch, error, times=2)
    slept: list[float] = []
    out: list[str] = []
    model = _ensure_one(tmp_path, slept, out)
    assert model.read_bytes() == BLOBS["model.onnx"]
    assert len(asked) == 3
    assert slept == [0.2, 0.4]
    retries = [line for line in out if "rename" in line]
    assert len(retries) == 2
    for attempt, line in enumerate(retries, start=1):
        assert "model.onnx" in line and f"attempt {attempt}/7" in line and "winerror 5" in line


def test_a_file_that_stays_held_raises_after_about_ten_seconds_of_growing_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _failing_replace(monkeypatch, _held(), times=100)
    slept: list[float] = []
    with pytest.raises(PermissionError, match="Access is denied"):
        _ensure_one(tmp_path, slept, [])
    assert slept == [0.2, 0.4, 0.8, 1.6, 3.2, 4.0]
    assert len(asked) == 7
    assert not (tmp_path / es.MODEL_SUBDIR / "model.onnx").exists()


@pytest.mark.parametrize("error", [OSError(errno.ENOSPC, "No space left"), RuntimeError("boom")], ids=["os-error", "runtime-error"])
def test_any_other_rename_failure_is_raised_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    asked = _failing_replace(monkeypatch, error, times=100)
    slept: list[float] = []
    with pytest.raises(type(error)) as raised:
        _ensure_one(tmp_path, slept, [])
    assert raised.value is error
    assert len(asked) == 1
    assert slept == []
