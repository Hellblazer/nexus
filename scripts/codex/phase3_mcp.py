# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stdio MCP client for the failure checks (RDR-268 Phase 3, nexus-c6t9v). The stand-in engines are in ``phase3_engine``.

Self-contained: the install gate's ``StdioServer`` discards a reply whose id it is not waiting for, and the hung-engine
check needs a call that stays pending while another request is answered.
"""
from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

STDERR_LINES = 400


class McpError(Exception):
    """The server did not answer, exited, or answered with a JSON-RPC error."""


class McpStdio:
    def __init__(self, command: list[str], env: Mapping[str, str], cwd: Path, *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        # A child never inherits the real home or config dir: a missing HOME or NEXUS_CONFIG_DIR is the run's own directory under cwd
        # (the product reads its wake receipts and config from there, so a fallback to the real ~/.config/nexus would write to it).
        child = dict(env)
        child.setdefault("HOME", str(cwd / "home"))
        child.setdefault("NEXUS_CONFIG_DIR", str(cwd / "nexus-config"))
        child.setdefault("NX_NO_TELEMETRY", "1")  # a run's own config dir is a fresh install to the install beacon (nexus-c6t9v)
        self.proc = subprocess.Popen(command, env=child, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, encoding="utf-8", start_new_session=True)
        self._out: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._stash: dict[int, dict[str, Any]] = {}
        self._err: list[str] = []
        self._next = 0
        self._pumps = [threading.Thread(target=self._pump_out, daemon=True), threading.Thread(target=self._pump_err, daemon=True)]
        for pump in self._pumps:
            pump.start()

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
            del self._err[:-STDERR_LINES]

    @property
    def stderr_tail(self) -> str:
        return "".join(self._err)[-800:]

    @property
    def stderr_text(self) -> str:
        """The server's log lines kept so far (the last :data:`STDERR_LINES`); complete once the server has exited."""
        return "".join(self._err)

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
            if "id" in message and "method" not in message:  # a server's own request (sampling, roots) can reuse an id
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

    def call_async(self, name: str, arguments: Mapping[str, Any] | None = None, *,
                   meta: Mapping[str, Any] | None = None) -> int:
        """A ``tools/call``. *meta* is its ``_meta``: Codex sends ``threadId`` there, and the server binds an identity from it."""
        params: dict[str, Any] = {"name": name, "arguments": dict(arguments or {})}
        if meta:
            params["_meta"] = dict(meta)
        return self.send("tools/call", params)

    def _signal_group(self, sig: int) -> None:
        """Signal the server's own process group (it was started with ``start_new_session``, so the group is its own and holds
        only it and its children, never this harness)."""
        try:
            os.killpg(self.proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                self.proc.wait(timeout=4)
                break
            except subprocess.TimeoutExpired:
                self._signal_group(sig)
        else:
            self.proc.wait()
        self._signal_group(signal.SIGKILL)  # a grandchild that outlived the server goes with its group
        for pump in self._pumps:
            pump.join(timeout=2)  # the exit's last log lines are read before a caller looks at them

    def __enter__(self) -> McpStdio:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def tool_text(result: Mapping[str, Any]) -> str:
    return " ".join(str(c.get("text", "")) for c in result.get("content", []) if isinstance(c, dict))
