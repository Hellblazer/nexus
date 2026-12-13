# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: tests/scripts/test_cloud_leg.py,tests/scripts/test_cloud_leg_engine.py
# class: A
# ruff: noqa: PLC0415
"""Test-only egress guard for the cloud-leg shell tests (RDR-258 fixtures; not shipped, not on any real run's path).

``tests/scripts/test_cloud_leg.py`` runs ``cloud-leg.sh`` in a subprocess, so a monkeypatch in the test process cannot
reach it. The test puts THIS directory on the subprocess's PYTHONPATH (the way the leg's HTTP tap is installed) and
Python imports ``sitecustomize`` at start in every interpreter the leg starts. It does two things, both inert unless the
test names ``NX_TEST_EGRESS_LOG``:

* Every DNS lookup or socket connect to a host that is not loopback (127.0.0.0/8, ::1, localhost, a unix path) is
  refused with an OSError and one line ``<kind>\\t<host>`` is appended to the log. A test then asserts the log is empty,
  so a regression that reaches the network fails on any machine, connected or not.
* ``urllib.request.urlopen`` of the one pinned-edge URL ``NX_TEST_EDGE_VERSION_URL`` is answered locally with the body
  ``NX_TEST_EDGE_VERSION_BODY`` (the leg's single unauthenticated cloud contact, ``GET /version``), and one line
  ``answered\\t<url>`` is appended to the log. The leg's code still runs unchanged: its https and pinned-host checks are
  in front of this call, and the product script has no seam for it.
"""
import io
import os
import socket
import urllib.request

_LOG = os.environ.get("NX_TEST_EGRESS_LOG", "")
_LOOPBACK = {"localhost", "::1", "127.0.0.1", ""}


def _loopback(host) -> bool:
    if isinstance(host, (bytes, bytearray)):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return True  # a unix socket path or an unnamed address is not network egress
    h = host.lower().strip("[]")
    return h in _LOOPBACK or h.startswith("127.") or h.endswith(".localhost")


def _note(kind: str, what: str) -> None:
    with open(_LOG, "a", encoding="utf-8") as fh:
        fh.write(f"{kind}\t{what}\n")


def _install() -> None:
    real_getaddrinfo = socket.getaddrinfo
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_urlopen = urllib.request.urlopen
    answer_url = os.environ.get("NX_TEST_EDGE_VERSION_URL", "")
    answer_body = os.environ.get("NX_TEST_EDGE_VERSION_BODY", "")

    def getaddrinfo(host, *a, **kw):
        if not _loopback(host):
            _note("dns", str(host))
            raise socket.gaierror(socket.EAI_NONAME, "egress guard: non-loopback lookup refused")
        return real_getaddrinfo(host, *a, **kw)

    def _check(address):
        if isinstance(address, tuple) and address and not _loopback(address[0]):
            _note("connect", str(address[0]))
            raise OSError("egress guard: non-loopback connect refused")

    def connect(self, address):
        _check(address)
        return real_connect(self, address)

    def connect_ex(self, address):
        _check(address)
        return real_connect_ex(self, address)

    class _Answer(io.BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()

    def urlopen(url, *a, **kw):
        target = getattr(url, "full_url", url)
        if answer_url and target == answer_url:
            _note("answered", target)
            return _Answer(answer_body.encode("utf-8"))
        return real_urlopen(url, *a, **kw)

    socket.getaddrinfo = getaddrinfo
    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    urllib.request.urlopen = urlopen


if _LOG:
    _install()
