# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: tests/_cloud_leg_egress_guard; tests/scripts/test_cloud_leg.py
# class: A
"""The egress guard the cloud-leg shell tests run under refuses every non-loopback host, logs it, and answers only the
one pinned-edge ``GET /version`` locally. Offline: the only socket is one on 127.0.0.1."""
from __future__ import annotations

import http.server
import os
import subprocess
import sys
import threading
from pathlib import Path

GUARD_DIR = Path(__file__).resolve().parents[1] / "_cloud_leg_egress_guard"
EDGE_VERSION = "https://api.conexus-nexus.com/version"


def _run(tmp_path: Path, code: str, **env: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    log = tmp_path / "egress.log"
    cp = subprocess.run([sys.executable, "-c", code],
                        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(GUARD_DIR), "NX_TEST_EGRESS_LOG": str(log), **env},
                        capture_output=True, text=True, timeout=60)
    return cp, (log.read_text().splitlines() if log.exists() else [])


def test_a_lookup_or_connect_to_another_host_is_refused_and_logged(tmp_path: Path) -> None:
    code = ("import socket, urllib.request\n"
            "for call in (lambda: urllib.request.urlopen('https://api.conexus-nexus.com/version', timeout=5),\n"
            "             lambda: socket.create_connection(('93.184.216.34', 80), timeout=5),\n"
            "             lambda: socket.socket().connect(('93.184.216.34', 80))):\n"
            "    try:\n        call()\n    except OSError as e:\n        print('refused', type(e).__name__)\n"
            "    else:\n        print('REACHED')\n")
    cp, log = _run(tmp_path, code)
    assert cp.stdout.split() == ["refused", "URLError", "refused", "gaierror", "refused", "OSError"], (cp.stdout, cp.stderr)
    assert log == ["dns\tapi.conexus-nexus.com", "dns\t93.184.216.34", "connect\t93.184.216.34"]


def test_loopback_is_untouched(tmp_path: Path) -> None:
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a: object) -> None:
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        code = f"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:{srv.server_port}/', timeout=5).read().decode())"
        cp, log = _run(tmp_path, code)
    finally:
        srv.shutdown()
    assert cp.returncode == 0 and cp.stdout.strip() == "ok", (cp.stdout, cp.stderr)
    assert log == []


def test_only_the_named_edge_url_is_answered_locally(tmp_path: Path) -> None:
    code = ("import urllib.request\n"
            "with urllib.request.urlopen(urllib.request.Request('https://api.conexus-nexus.com/version'), timeout=5) as r:\n"
            "    print(r.read().decode())\n"
            "try:\n    urllib.request.urlopen('https://api.conexus-nexus.com/health', timeout=5)\n"
            "except OSError:\n    print('refused')\n")
    cp, log = _run(tmp_path, code, NX_TEST_EDGE_VERSION_URL=EDGE_VERSION, NX_TEST_EDGE_VERSION_BODY='{"release_version": "1.0.0"}')
    assert cp.stdout.splitlines() == ['{"release_version": "1.0.0"}', "refused"], (cp.stdout, cp.stderr)
    assert log == [f"answered\t{EDGE_VERSION}", "dns\tapi.conexus-nexus.com"]


def test_without_the_log_variable_the_guard_is_inert(tmp_path: Path) -> None:
    cp = subprocess.run([sys.executable, "-c", "import socket; print(socket.getaddrinfo is socket.__dict__['getaddrinfo'] and 'plain')"],
                        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(GUARD_DIR)}, capture_output=True, text=True, timeout=60)
    assert cp.returncode == 0 and cp.stdout.strip() == "plain", cp.stderr
    assert not (tmp_path / "egress.log").exists()
