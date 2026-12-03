# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every atomic temp-then-replace write retries a transient Windows lock (Windows flake run 46740296752).

One behaviour test per module that publishes a file by ``os.replace``: on Windows
the first two replaces fail with ``PermissionError`` (WinError 5, a scanner holding
the fresh temp file) and the third works, so the file must end up published and no
temp file left behind. Windows is forced through ``replace_guard._is_windows``, and
``os.replace`` and ``time.sleep`` are faked only as ``replace_guard`` sees them
(``tests/_module_seam.py``), so the arm runs on any host. The sites share one
helper, so the retry itself is pinned in ``tests/db/test_pg_provision_replace_retry.py``
and ``tests/daemon/test_windows_upgrade_replace.py``.
"""
from __future__ import annotations

import hashlib
import http.server
import json
import lzma
import os
import threading
from pathlib import Path

import pytest

from nexus import config
from nexus._hook_runtime import failure_ring
from nexus.daemon import migration_status, replace_guard
from nexus.daemon.appliance_handoff import _atomic_write
from nexus.daemon.binary_install import _atomic_copy, _atomic_write_json
from nexus.daemon.legacy_chash_guard import _write_json
from nexus.db import t1
from nexus.db.service_bge_model import _decompress_verified, _stream_once
from nexus.hooks import usage_log
from nexus.identity.token_file import TokenFile, _publish
from tests._module_seam import setattr_in


class _Flaky:
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    def __call__(self, src, dst) -> None:
        self.calls += 1
        if self.calls <= self.failures:
            raise PermissionError(13, "Access is denied", None, 5)
        os.replace(src, dst)


@pytest.fixture
def flaky(monkeypatch: pytest.MonkeyPatch) -> _Flaky:
    """Windows, with the first two replaces refused; the sleeps are not slept."""
    monkeypatch.setattr(replace_guard, "_is_windows", lambda platform: True)
    fake = _Flaky(2)
    setattr_in(monkeypatch, replace_guard, "os.replace", fake)
    setattr_in(monkeypatch, replace_guard, "time.sleep", lambda s: None)
    return fake


def _no_temp_left(directory: Path, published: Path) -> None:
    left = sorted(p.name for p in directory.iterdir() if p != published and p.is_file())
    assert left == [], left


def test_service_bge_model_decompress(tmp_path: Path, flaky: _Flaky) -> None:

    raw = b"onnx-bytes" * 100
    src = tmp_path / "model.onnx.xz"
    src.write_bytes(lzma.compress(raw, format=lzma.FORMAT_XZ))
    dest = tmp_path / "model.onnx"
    _decompress_verified(src, dest, hashlib.sha256(raw).hexdigest(), "model")
    assert flaky.calls == 3 and dest.read_bytes() == raw
    assert not (tmp_path / "model.onnx.part").exists()


def test_appliance_handoff_atomic_write(tmp_path: Path, flaky: _Flaky) -> None:

    target = tmp_path / "handoff.json"
    _atomic_write(target, b"{}")
    assert flaky.calls == 3 and target.read_bytes() == b"{}"
    _no_temp_left(tmp_path, target)


def test_legacy_chash_guard_write_json(tmp_path: Path, flaky: _Flaky) -> None:

    path = tmp_path / "guard.json"
    _write_json(path, {"a": 1})
    assert flaky.calls == 3 and json.loads(path.read_text()) == {"a": 1}
    _no_temp_left(tmp_path, path)


def test_migration_status_write_survives_the_lock(tmp_path: Path, flaky: _Flaky) -> None:

    migration_status.write(tmp_path, {"id": "m"})
    path = migration_status.status_path(tmp_path)
    assert flaky.calls == 3 and json.loads(path.read_text()) == {"id": "m"}


def test_binary_install_atomic_writes(tmp_path: Path, flaky: _Flaky) -> None:

    meta = tmp_path / "meta.json"
    _atomic_write_json(meta, {"tag": "v1"})
    assert flaky.calls == 3 and json.loads(meta.read_text()) == {"tag": "v1"}
    src = tmp_path / "src.bin"
    src.write_bytes(b"exe")
    flaky.calls = 0
    out = tmp_path / "out" / "engine"
    _atomic_copy(src, out, executable=True)
    assert flaky.calls == 3 and out.read_bytes() == b"exe"


def test_token_file_publish(tmp_path: Path, flaky: _Flaky) -> None:

    record = TokenFile(
        identity="i1", generation=1, token="t", expires_at=None, session_id="s",
        pid=1, started_at=2, proc_start=None,
    )
    path = tmp_path / "identity" / "1.2.token"
    _publish(path, record)
    assert flaky.calls == 3 and json.loads(path.read_text())["identity"] == "i1"
    _no_temp_left(path.parent, path)


def test_failure_ring_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flaky: _Flaky,
) -> None:

    setattr_in(monkeypatch, failure_ring, "sys.platform", "win32")
    setattr_in(monkeypatch, failure_ring, "os.replace", flaky)
    written = failure_ring.record(
        "some-hook", {"k": "v"}, RuntimeError("boom"),
        module="nexus.hooks.some_hook", env={}, directory=tmp_path,
    )
    assert written is not None and written.exists()
    assert flaky.calls == 3
    assert [p.name for p in tmp_path.iterdir()] == [written.name]


def test_config_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flaky: _Flaky,
) -> None:
    """All four config.yml writers (set_config_value, set_credential, unset_credential,
    unset_config_value) publish through the retry; each survives two refused replaces."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "cfg"))
    cfg = tmp_path / "cfg" / "config.yml"

    def refused_twice(op) -> None:
        flaky.calls = 0
        op()
        assert flaky.calls == 3

    refused_twice(lambda: config.set_config_value("pdf.mode", "fast"))
    assert "fast" in cfg.read_text()
    refused_twice(lambda: config.set_credential("voyage_api_key", "k-1"))
    assert "k-1" in cfg.read_text()
    refused_twice(lambda: config.unset_credential("voyage_api_key"))
    assert "k-1" not in cfg.read_text()
    refused_twice(lambda: config.unset_config_value("pdf.mode"))
    assert "fast" not in cfg.read_text()


class _Serve(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - http.server's name
        body = b"model-bytes" * 50
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


def test_service_bge_model_stream_once(tmp_path: Path, flaky: _Flaky) -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Serve)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        dest = tmp_path / "model.xz"
        _stream_once(f"http://127.0.0.1:{server.server_address[1]}/m", dest)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert flaky.calls == 3 and dest.read_bytes() == b"model-bytes" * 50
    assert not (tmp_path / "model.xz.part").exists()


def test_t1_session_lease(tmp_path: Path, flaky: _Flaky) -> None:

    t1.publish_t1_session_lease("sess-1", "tok-1", tmp_path)
    assert flaky.calls == 3
    assert t1.read_t1_session_lease("sess-1", tmp_path) == "tok-1"


def test_usage_log_rotation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flaky: _Flaky) -> None:
    """The append swallows every error, so a refused rotation was a silent no-rotation (Windows flake 46867197156)."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    log = tmp_path / "logs" / "brief.log"
    log.parent.mkdir()
    full = "x" * (usage_log.MAX_BYTES + 1)
    log.write_text(full, encoding="utf-8")
    usage_log.append("session_start", session_id="s", repo="r", source="startup")
    assert flaky.calls == 3
    assert log.with_name("brief.log.1").read_text(encoding="utf-8") == full
    assert json.loads(log.read_text(encoding="utf-8"))["event"] == "session_start"


def test_usage_log_rotation_that_never_succeeds_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flaky: _Flaky,
) -> None:
    """Retries exhausted: append still returns, and the file is left as it was for the next call to rotate."""
    flaky.failures = 10_000
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    log = tmp_path / "logs" / "brief.log"
    log.parent.mkdir()
    full = "x" * (usage_log.MAX_BYTES + 1)
    log.write_text(full, encoding="utf-8")
    usage_log.append("session_start", session_id="s", repo="r", source="startup")
    assert flaky.calls == len(replace_guard.RETRY_DELAYS_S) + 1
    assert not log.with_name("brief.log.1").exists()
    assert log.read_text(encoding="utf-8") == full
