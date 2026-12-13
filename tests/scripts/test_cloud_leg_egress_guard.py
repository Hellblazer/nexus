# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: tests/_cloud_leg_egress_guard; tests/_cloud_leg_egress.py; tests/scripts/test_cloud_leg.py
# class: A
"""The egress guard the cloud-leg shell tests run under: it refuses and logs every non-loopback lookup, connect and send,
answers only the one named ``GET /version`` locally, writes a ready line when installed, and is provably inert without
its log variable. Every target here is RFC-reserved (``.invalid``, 192.0.2.0/24, 2001:db8::/32), so a broken guard sends
nothing real. Offline: the only socket that connects is one on 127.0.0.1."""
from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from tests._cloud_leg_egress import GUARD_DIR, check_egress

NAMED = "edge.invalid"
V4 = "192.0.2.1"
V6 = "2001:db8::1"
VERSION = f"https://{NAMED}/version"


def _run(tmp_path: Path, code: str, *, guard: bool = True, **env: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    log = tmp_path / "egress.log"
    base = {"PATH": os.environ["PATH"], "PYTHONPATH": str(GUARD_DIR)}
    if guard:
        base["NX_TEST_EGRESS_LOG"] = str(log)
    cp = subprocess.run([sys.executable, "-c", code], env={**base, **env}, capture_output=True, text=True, timeout=60, cwd=tmp_path)
    lines = log.read_text().splitlines() if log.exists() else []
    return cp, [ln for ln in lines if not ln.startswith("ready\t")]


#: (call, the host the guard must log, the kind it logs it under)
_REFUSED = [
    ("socket.getaddrinfo('%s', 80)" % NAMED, NAMED, "dns"),
    ("socket.gethostbyname('%s')" % NAMED, NAMED, "dns"),
    ("socket.gethostbyname_ex('%s')" % NAMED, NAMED, "dns"),
    ("socket.gethostbyaddr('%s')" % V4, V4, "dns"),
    ("socket.getnameinfo(('%s', 80), 0)" % V4, V4, "dns"),
    ("_socket.getaddrinfo('%s', 80)" % NAMED, NAMED, "dns"),
    ("socket.create_connection(('%s', 80), timeout=2)" % V6, V6, "dns"),
    ("socket.create_connection(('%s', 80), timeout=2)" % NAMED, NAMED, "dns"),
    ("socket.socket().connect(('%s', 80))" % V4, V4, "connect"),
    ("socket.socket().connect_ex(('%s', 80))" % V4, V4, "connect"),
    ("socket.socket(socket.AF_INET6).connect(('%s', 80, 0, 0))" % V6, V6, "connect"),
    ("socket.socket(type=socket.SOCK_DGRAM).sendto(b'x', ('%s', 9))" % V4, V4, "connect"),
    ("socket.socket(type=socket.SOCK_DGRAM).sendto(b'x', 0, ('%s', 9))" % V4, V4, "connect"),
    ("socket.socket(type=socket.SOCK_DGRAM).sendmsg([b'x'], [], 0, ('%s', 9))" % V4, V4, "connect"),
    # a name that merely starts like loopback, and a *.localhost name that a resolver would send out
    ("socket.getaddrinfo('127.example.invalid', 80)", "127.example.invalid", "dns"),
    ("socket.getaddrinfo('foo.localhost', 80)", "foo.localhost", "dns"),
    ("socket.socket().connect(('127.example.invalid', 80))", "127.example.invalid", "connect"),
    ("urllib.request.urlopen('https://%s/health', timeout=2)" % NAMED, NAMED, "dns"),
]


@pytest.mark.parametrize("call, host, kind", _REFUSED, ids=[c[0][:48] for c in _REFUSED])
def test_a_lookup_connect_or_send_to_another_host_is_refused_and_logged(tmp_path: Path, call: str, host: str, kind: str) -> None:
    code = f"import socket, _socket, urllib.request\ntry:\n    {call}\nexcept OSError:\n    print('refused')\nelse:\n    print('REACHED')\n"
    cp, log = _run(tmp_path, code)
    assert cp.stdout.split() == ["refused"], (cp.stdout, cp.stderr)
    assert log == [f"{kind}\t{host}"]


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
        code = ("import socket, urllib.request\n"
                f"print(urllib.request.urlopen('http://127.0.0.1:{srv.server_port}/', timeout=5).read().decode())\n"
                f"print(urllib.request.urlopen('http://localhost:{srv.server_port}/', timeout=5).read().decode())\n"
                "print(socket.getaddrinfo('127.0.0.2', 80)[0][0].name, socket.getaddrinfo('::1', 80)[0][0].name)\n")
        cp, log = _run(tmp_path, code)
    finally:
        srv.shutdown()
    assert cp.returncode == 0 and cp.stdout.split() == ["ok", "ok", "AF_INET", "AF_INET6"], (cp.stdout, cp.stderr)
    assert log == []


def test_only_the_named_edge_url_is_answered_locally(tmp_path: Path) -> None:
    code = ("import urllib.request\n"
            f"with urllib.request.urlopen(urllib.request.Request('{VERSION}'), timeout=5) as r:\n    print(r.read().decode())\n"
            f"try:\n    urllib.request.urlopen('https://{NAMED}/health', timeout=5)\nexcept OSError:\n    print('refused')\n")
    cp, log = _run(tmp_path, code, NX_TEST_EDGE_VERSION_URL=VERSION, NX_TEST_EDGE_VERSION_BODY='{"release_version": "1.0.0"}')
    assert cp.stdout.splitlines() == ['{"release_version": "1.0.0"}', "refused"], (cp.stdout, cp.stderr)
    assert log == [f"answered\t{VERSION}", f"dns\t{NAMED}"]


# ── installed or inert: the check is shown able to go red ───────────────────

_PATCHED = ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyname_ex", "socket.gethostbyaddr", "socket.getnameinfo",
            "_socket.getaddrinfo", "_socket.gethostbyname", "_socket.gethostbyname_ex", "_socket.gethostbyaddr", "_socket.getnameinfo",
            "socket.socket.connect", "socket.socket.connect_ex", "socket.socket.sendto", "socket.socket.sendmsg",
            "urllib.request.urlopen")
_WHICH = ("import json, socket, _socket, urllib.request\n"
          f"names = {list(_PATCHED)!r}\n"
          "def get(n):\n    o = globals()[n.split('.')[0]]\n    for part in n.split('.')[1:]:\n        o = getattr(o, part)\n    return o\n"
          "print(json.dumps([n for n in names if '_install' in get(n).__qualname__]))\n")


def test_without_the_log_variable_nothing_is_patched_and_nothing_is_written(tmp_path: Path) -> None:
    cp, log = _run(tmp_path, _WHICH, guard=False)
    assert cp.returncode == 0 and json.loads(cp.stdout) == [], (cp.stdout, cp.stderr)
    assert log == [] and not (tmp_path / "egress.log").exists()


def test_with_the_log_variable_every_call_the_guard_covers_is_patched(tmp_path: Path) -> None:
    cp, _ = _run(tmp_path, _WHICH)
    assert cp.returncode == 0 and json.loads(cp.stdout) == list(_PATCHED), (cp.stdout, cp.stderr)
    assert (tmp_path / "egress.log").read_text().startswith("ready\t")


def test_a_guard_that_did_not_install_fails_the_harness_check(tmp_path: Path) -> None:
    cp = subprocess.CompletedProcess([], 0, "", "")
    with pytest.raises(AssertionError, match="never installed"):
        check_egress(tmp_path, cp)
    (tmp_path / "egress.log").write_text("ready\t1\n")
    check_egress(tmp_path, cp)
    (tmp_path / "egress.log").write_text(f"ready\t1\nanswered\t{VERSION}\n")
    with pytest.raises(AssertionError, match="GET /version reads"):
        check_egress(tmp_path, cp)
    check_egress(tmp_path, cp, expect_answered=1)
    (tmp_path / "egress.log").write_text(f"ready\t1\ndns\t{NAMED}\nshim\tuv\n")
    with pytest.raises(AssertionError, match="not loopback"):
        check_egress(tmp_path, cp, refused_hosts=(NAMED,))
    check_egress(tmp_path, cp, refused_hosts=(NAMED, "uv"))


def test_a_sitecustomize_that_fails_to_install_leaves_no_ready_line(tmp_path: Path) -> None:
    # a log path whose directory does not exist makes the install raise at its first write: no ready line, a message on stderr
    cp = subprocess.run([sys.executable, "-c", "print('up')"], capture_output=True, text=True, timeout=60, cwd=tmp_path,
                        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(GUARD_DIR), "NX_TEST_EGRESS_LOG": str(tmp_path / "no" / "such" / "log")})
    assert cp.returncode == 0 and cp.stdout.strip() == "up" and "egress guard failed to install" in cp.stderr, cp.stderr
