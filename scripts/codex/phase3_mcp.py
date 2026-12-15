# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stdio MCP client and the stand-in engines the failure checks point it at (RDR-268 Phase 3, nexus-c6t9v).

Self-contained: the install gate's ``StdioServer`` discards a reply whose id it is not waiting for, and the hung-engine
check needs a call that stays pending while another request is answered.
"""
from __future__ import annotations

import json
import queue
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any


class McpError(Exception):
    """The server did not answer, exited, or answered with a JSON-RPC error."""


class McpStdio:
    def __init__(self, command: list[str], env: Mapping[str, str], cwd: Path, *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.proc = subprocess.Popen(command, env=dict(env), cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, encoding="utf-8", start_new_session=True)
        self._out: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._stash: dict[int, dict[str, Any]] = {}
        self._err: list[str] = []
        self._next = 0
        threading.Thread(target=self._pump_out, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()

    def _pump_out(self) -> None:
        assert self.proc.stdout
        for line in self.proc.stdout:
            try:
                self._out.put(json.loads(line))
            except ValueError:
                continue  # a stray line on stdout is not a response
        self._out.put(None)

    def _pump_err(self) -> None:
        assert self.proc.stderr
        for line in self.proc.stderr:
            self._err.append(line)
            del self._err[:-40]

    @property
    def stderr_tail(self) -> str:
        return "".join(self._err)[-800:]

    def _send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def send(self, method: str, params: Mapping[str, Any] | None = None) -> int:
        self._next += 1
        self._send({"jsonrpc": "2.0", "id": self._next, "method": method, "params": dict(params or {})})
        return self._next

    def notify(self, method: str) -> None:
        self._send({"jsonrpc": "2.0", "method": method})

    def reply(self, ident: int, timeout: float) -> dict[str, Any]:
        """The reply to request ``ident``; other replies that arrive first are kept for their own ``reply`` call."""
        deadline = self.clock() + timeout
        while ident not in self._stash:
            try:
                message = self._out.get(timeout=max(0.02, deadline - self.clock()))
            except queue.Empty:
                raise McpError(f"no reply to request {ident} in {timeout:g} s") from None
            if message is None:
                raise McpError(f"the server exited; stderr: {self.stderr_tail}")
            if "id" in message:
                self._stash[message["id"]] = message
            if self.clock() > deadline and ident not in self._stash:
                raise McpError(f"no reply to request {ident} in {timeout:g} s")
        message = self._stash.pop(ident)
        if "error" in message:
            raise McpError(f"JSON-RPC error: {message['error']}")
        return message["result"]

    def request(self, method: str, params: Mapping[str, Any] | None = None, timeout: float = 30.0) -> Any:
        return self.reply(self.send(method, params), timeout)

    def initialize(self, timeout: float = 30.0) -> dict[str, Any]:
        result = self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                             "clientInfo": {"name": "nexus-phase3-checks", "version": "1"}}, timeout)
        self.notify("notifications/initialized")
        return result

    def list_tools(self, timeout: float = 30.0) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            page = self.request("tools/list", {"cursor": cursor} if cursor else {}, timeout)
            tools += page["tools"]
            cursor = page.get("nextCursor")
            if not cursor:
                return tools

    def call_async(self, name: str, arguments: Mapping[str, Any] | None = None) -> int:
        return self.send("tools/call", {"name": name, "arguments": dict(arguments or {})})

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        for stop in (self.proc.terminate, self.proc.kill):
            try:
                self.proc.wait(timeout=4)
                return
            except subprocess.TimeoutExpired:
                stop()
        self.proc.wait()

    def __enter__(self) -> McpStdio:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def tool_text(result: Mapping[str, Any]) -> str:
    return " ".join(str(c.get("text", "")) for c in result.get("content", []) if isinstance(c, dict))


# ---------------------------------------------------------------------------------------------------------------------
# Stand-in engines


class SilentListener:
    """A local TCP port that accepts connections and never answers: a hung engine. Port 0, closed on exit."""

    def __enter__(self) -> SilentListener:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port: int = self.sock.getsockname()[1]
        self._conns: list[socket.socket] = []
        self._stop = threading.Event()
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def _accept(self) -> None:
        self.sock.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
                self._conns.append(conn)
            except (TimeoutError, OSError):
                continue

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        for conn in self._conns:
            conn.close()
        self.sock.close()


def closed_port() -> int:
    """A port with nothing listening: a refused engine."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def engine_env(state: str, port: int | None = None) -> dict[str, str]:
    """Environment that points a Nexus client at a stand-in engine. ``none`` leaves the endpoint unresolvable."""
    if state == "none":
        return {}
    return {"NX_SERVICE_HOST": "127.0.0.1", "NX_SERVICE_PORT": str(port), "NX_SERVICE_TOKEN": "phase3-unused",
            "NX_STORAGE_BACKEND": "service"}
