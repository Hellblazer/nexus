# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: tests/scripts/test_cloud_leg.py,tests/scripts/test_cloud_leg_engine.py,tests/scripts/test_cloud_leg_egress_guard.py
# class: A
# ruff: noqa: PLC0415
"""Test-only egress guard for the cloud-leg shell tests (not shipped, not on any real run's path).

``tests/scripts/test_cloud_leg.py`` runs ``cloud-leg.sh`` in a subprocess, so a monkeypatch in the test process cannot
reach it. The test puts THIS directory on the subprocess's PYTHONPATH and Python imports ``sitecustomize`` at start in
every interpreter that inherits it: the leg's host-side Python (``$E2E_PYTHON``, one process per leg subcommand). It is
inert unless the test names ``NX_TEST_EGRESS_LOG``. With it set:

* every name lookup (``getaddrinfo``, ``gethostbyname``, ``gethostbyname_ex``, ``gethostbyaddr``, ``getnameinfo``) and
  every ``connect``, ``connect_ex``, ``sendto`` and ``sendmsg`` to a host that is not loopback (an IP address for which
  ``ipaddress`` says loopback, or the literal ``localhost``) is refused with an OSError, and one line
  ``<kind>\\t<host>`` is appended to the log. The test asserts the log holds nothing else.
* ``urllib.request.urlopen`` of the one URL ``NX_TEST_EDGE_VERSION_URL`` (the leg's single unauthenticated cloud contact,
  ``GET /version``) is answered locally with ``NX_TEST_EDGE_VERSION_BODY`` and logged as ``answered\\t<url>``.
* a ``ready\\t<pid>`` line is written once every patch is in place, so a guard that failed to install (Python prints
  "Error in sitecustomize" and carries on) is a missing line, not a silent pass.

What it does not cover, and the test harness covers otherwise: a process that is not a Python started from this
environment (``uv``, ``curl``, ``wget``, ``nc``: the harness puts logging shims for them on PATH), the sandbox runner
(``env -i``, its own PYTHONPATH), and code that calls the C type ``_socket.socket`` directly, which cannot be patched.
After installing, it runs the next ``sitecustomize`` on the path, as ``tests/_storage_touch_shim`` does.
"""
import io
import ipaddress
import os
import socket
import sys
import urllib.request

import _socket

_LOG = os.environ.get("NX_TEST_EGRESS_LOG", "")
_HERE = os.path.dirname(os.path.abspath(__file__))


def _loopback(host) -> bool:
    if isinstance(host, (bytes, bytearray)):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return True  # None, a unix socket path or an unnamed address is not network egress
    h = host.lower().strip("[]").split("%", 1)[0]
    if h in ("", "localhost"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _note(kind: str, what: str) -> None:
    with open(_LOG, "a", encoding="utf-8") as fh:
        fh.write(f"{kind}\t{what}\n")


def _install() -> None:
    real_urlopen = urllib.request.urlopen
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_sendto, real_sendmsg = socket.socket.sendto, socket.socket.sendmsg
    answer_url = os.environ.get("NX_TEST_EDGE_VERSION_URL", "")
    answer_body = os.environ.get("NX_TEST_EDGE_VERSION_BODY", "")

    def refuse_lookup(host) -> None:
        if not _loopback(host):
            _note("dns", str(host))
            raise socket.gaierror(socket.EAI_NONAME, "egress guard: non-loopback lookup refused")

    def lookup(real, first=lambda a: a[0]):
        def guarded(*a, **kw):
            refuse_lookup(first(a))
            return real(*a, **kw)
        return guarded

    for mod in (_socket, socket):
        for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
            setattr(mod, name, lookup(getattr(mod, name)))
        setattr(mod, "getnameinfo", lookup(getattr(mod, "getnameinfo"), lambda a: a[0][0] if a and isinstance(a[0], tuple) else None))

    def refuse_address(address) -> None:
        if isinstance(address, tuple) and address and not _loopback(address[0]):
            _note("connect", str(address[0]))
            raise OSError("egress guard: non-loopback address refused")

    def connect(self, address):
        refuse_address(address)
        return real_connect(self, address)

    def connect_ex(self, address):
        refuse_address(address)
        return real_connect_ex(self, address)

    def sendto(self, data, *rest):
        refuse_address(rest[-1] if rest else None)
        return real_sendto(self, data, *rest)

    def sendmsg(self, buffers, *rest, **kw):
        refuse_address(kw.get("address", rest[2] if len(rest) > 2 else None))
        return real_sendmsg(self, buffers, *rest, **kw)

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

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    socket.socket.sendto, socket.socket.sendmsg = sendto, sendmsg
    urllib.request.urlopen = urlopen
    _note("ready", str(os.getpid()))


def _chain() -> None:
    """Run the next ``sitecustomize`` on the path, which this one shadows."""
    for entry in sys.path:
        if not entry or os.path.abspath(entry) == _HERE:
            continue
        candidate = os.path.join(entry, "sitecustomize.py")
        if os.path.isfile(candidate):
            with open(candidate, encoding="utf-8") as fh:
                exec(compile(fh.read(), candidate, "exec"), {"__name__": "sitecustomize", "__file__": candidate})  # noqa: S102
            return


if _LOG:
    try:
        _install()
    except Exception as exc:  # noqa: BLE001 - say so on stderr; the test asserts the ready line
        sys.stderr.write(f"egress guard failed to install: {exc!r}\n")
try:
    _chain()
except Exception:  # noqa: BLE001 - never break interpreter startup
    pass
