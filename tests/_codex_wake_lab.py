# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-ti6rz; src/nexus/codex_wake/__init__.py
"""The parts of ``tests/test_codex_push_claim_wake_live.py`` that are not the scenario: a Codex app server on the control socket, so the
real wake watcher's ``codex queue`` can reach it, a driver for it, and a renewer for the lab's fake group seats.

``codex queue`` talks only to the app server listening on ``$CODEX_HOME/app-server-control/app-server-control.sock``. The stdio server
the other live labs use is private to its parent, and ``codex app-server daemon start`` needs a packaged CLI (chas has a bare binary:
"this CLI has no complete local package"). So the lab starts ``codex app-server --listen unix://`` under its own ``CODEX_HOME``, which
creates that socket (a symlink to ``/tmp/codex-daemon-<uid>/<hash>``). The socket speaks WebSocket (one JSON-RPC message a text frame; the
CLI's ``app-server proxy`` relays raw bytes, so a stdio client sees no JSON lines there), so :class:`SocketClient` is a minimal
WebSocket client with :class:`AppServer`'s interface. Connecting to the socket and closing at once makes the server drop its symlink, so
readiness is the symlink resolving, never a probe connection. Nothing is installed and no service is registered;
:meth:`SocketServer.close` ends the server by pid and removes the socket it made.
"""
from __future__ import annotations

import base64
import contextlib
import json
import os
import queue
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from tests._codex_hook_harness import AppServer

CONTROL = Path("app-server-control") / "app-server-control.sock"


class SocketClient(AppServer):
    """The :class:`AppServer` interface (``rpc``, ``until``, ``until_quiet``, ``events``, ``inbox``) over the control socket's WebSocket."""

    def __init__(self, link: Path) -> None:  # noqa: PLR0915 -- the handshake is one sequence
        self.inbox: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self.events: list[dict[str, Any]] = []
        self.next_id = 0
        self._lock = threading.Lock()
        self._sock = socket.socket(socket.AF_UNIX)
        self._sock.settimeout(10)
        self._sock.connect(str(link))
        key = base64.b64encode(os.urandom(16)).decode()
        self._sock.sendall(f"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self._sock.recv(1)
            if not chunk:
                raise RuntimeError(f"the control socket closed during the WebSocket handshake: {head!r}")
            head += chunk
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise RuntimeError(f"the control socket refused the WebSocket upgrade: {head!r}")
        self._sock.settimeout(None)
        threading.Thread(target=self._read, daemon=True).start()
        self.rpc("initialize", {"clientInfo": {"name": "nx-wake-test", "version": "1"}, "capabilities": {"experimentalApi": True}})
        self._send({"method": "initialized"})

    def _exact(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = self._sock.recv(n - len(data))
            if not chunk:
                raise EOFError
            data += chunk
        return data

    def _read(self) -> None:
        message = b""
        try:
            while True:
                first, second = self._exact(2)
                size = second & 0x7F
                if size == 126:
                    size = struct.unpack(">H", self._exact(2))[0]
                elif size == 127:
                    size = struct.unpack(">Q", self._exact(8))[0]
                payload = self._exact(size)
                opcode = first & 0x0F
                if opcode == 8:
                    break
                if opcode == 9:
                    self._write(0x8A, payload)
                    continue
                if opcode in (0, 1):
                    message += payload
                    if first & 0x80:
                        with contextlib.suppress(ValueError):
                            self.inbox.put(json.loads(message))
                        message = b""
        except (EOFError, OSError):
            pass
        self.inbox.put(None)

    def _write(self, head: int, payload: bytes) -> None:
        mask = os.urandom(4)
        n = len(payload)
        size = bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n)
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self._lock:
            self._sock.sendall(bytes([head]) + size + mask + body)

    def _send(self, data: dict[str, Any]) -> None:
        self._write(0x81, json.dumps(data).encode())

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._write(0x88, b"")
        with contextlib.suppress(OSError):
            self._sock.close()


class SocketServer:
    """One ``codex app-server --listen unix://`` process for one lab, and the clients that drive it."""

    def __init__(self, codex: Path, env: dict[str, str], cwd: Path, log: Any, *, up_seconds: float = 90) -> None:
        self.codex, self.env, self.cwd, self.log = codex, env, cwd, log
        self.home = Path(env["CODEX_HOME"])
        self.link = self.home / CONTROL
        self.target: Path | None = None
        self.clients: list[SocketClient] = []
        self.proc = subprocess.Popen([str(codex), "app-server", "--listen", "unix://"], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=log)
        end = time.monotonic() + up_seconds
        while True:
            if self.proc.poll() is not None:
                raise RuntimeError(f"the socket app server exited with {self.proc.returncode} before it listened")
            if self.link.is_symlink() and self.link.exists():
                self.target = Path(os.readlink(self.link))
                if not self.target.is_absolute():
                    self.target = self.link.parent / self.target
                return
            if time.monotonic() > end:
                alive = self.proc.poll() is None
                tail = ""
                with contextlib.suppress(Exception):
                    self.log.flush()
                    tail = Path(self.log.name).read_text(encoding="utf-8", errors="replace")[-1500:]
                self.close()
                raise TimeoutError(f"no app-server control socket at {self.link} in {up_seconds:g} s (server alive: {alive}; "
                                   f"dir: {sorted(p.name for p in self.link.parent.glob('*')) if self.link.parent.exists() else 'absent'}); stderr: {tail}")
            time.sleep(0.1)

    def client(self) -> SocketClient:
        assert self.target is not None
        app = SocketClient(self.target)   # the symlink's own path is over the 108 byte limit of a unix socket address
        self.clients.append(app)
        return app

    def close(self) -> None:
        for app in self.clients:
            with contextlib.suppress(Exception):
                app.close()
        self.clients.clear()
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=15)
        # the server's socket file is ours alone (its name is a hash of this CODEX_HOME); the directory is shared by the user's labs
        for path in (self.target, self.link):
            if path is not None:
                with contextlib.suppress(OSError):
                    path.unlink()

    def leftovers(self) -> list[str]:
        """What this server left behind: its pid if alive, its socket target, its symlink. Empty after a clean close."""
        out = [f"pid {self.proc.pid}"] if self.proc.poll() is None else []
        out += [str(p) for p in (self.target, self.link) if p is not None and (p.exists() or p.is_symlink())]
        return out


class Watcher:
    """The real ``nx codex wake`` as a child process, its output kept with the wall-clock second each line arrived."""

    def __init__(self, argv: list[str], env: dict[str, str], cwd: Path) -> None:
        self.argv = argv
        self.lines: list[tuple[float, str]] = []
        self.proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, bufsize=1)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.lines.append((time.time(), line.rstrip("\n")))

    def first(self, text: str) -> tuple[float, str] | None:
        return next(((at, line) for at, line in list(self.lines) if text in line), None)

    def wait_for(self, text: str, seconds: float) -> tuple[float, str] | None:
        end = time.monotonic() + seconds
        gate = threading.Event()
        while (found := self.first(text)) is None and self.proc.poll() is None and time.monotonic() < end:
            gate.wait(0.25)
        return found or self.first(text)

    def text(self) -> str:
        return "\n".join(line for _, line in list(self.lines))

    def stop(self) -> None:
        """End the watcher by its pid (it is this run's own child)."""
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=15)


class Renewer:
    """Renews fake seats on a real clock. A fake process table never renews, and the engine lapses a seat 300 s after its last
    renewal; a run of 20 minutes needs the leader and the member alive at its end."""

    def __init__(self, renew: Any, seats: list[tuple[str, int]], every: float = 60) -> None:
        self.renew, self.seats, self.every = renew, seats, every
        self.errors: list[str] = []
        self.count = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> Renewer:
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.wait(self.every):
            for identity, generation in self.seats:
                try:
                    self.renew(identity, generation)
                    self.count += 1
                except Exception as exc:  # noqa: BLE001 -- kept for the evidence; a seat that stays unrenewed fails the run at its own check
                    self.errors.append(f"{identity}: {type(exc).__name__}: {exc}")

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)
