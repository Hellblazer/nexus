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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from phase3_model import IDENTITY_TOKEN_HEADER, EngineRequest, Issued


STDERR_LINES = 400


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

    def call_async(self, name: str, arguments: Mapping[str, Any] | None = None, *,
                   meta: Mapping[str, Any] | None = None) -> int:
        """A ``tools/call``. *meta* is its ``_meta``: Codex sends ``threadId`` there, and the server binds an identity from it."""
        params: dict[str, Any] = {"name": name, "arguments": dict(arguments or {})}
        if meta:
            params["_meta"] = dict(meta)
        return self.send("tools/call", params)

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        for stop in (self.proc.terminate, self.proc.kill):
            try:
                self.proc.wait(timeout=4)
                break
            except subprocess.TimeoutExpired:
                stop()
        else:
            self.proc.wait()
        for pump in self._pumps:
            pump.join(timeout=2)  # the exit's last log lines are read before a caller looks at them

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


class StubIdentityEngine:
    """A stand-in for the identity routes of the engine, with a token life the caller sets (nexus-c6t9v.3.10).

    The real engine's token life is the constant ``IdentityTokenStore.TTL_SECONDS`` (3600 s), with no setting, and the
    client takes the life from the engine's answer (``identity_token_expires_in_seconds``). A stand-in that answers a few
    seconds makes the real ``nx-mcp-codex`` lapse its lease in real time, with no hour-long wait and no clock to step.

    It answers what the server's lease and ``mailbox_send`` ask: the session lookup (404), the mint of an ephemeral
    identity, ``bind`` (a fresh token for the same identity), ``renew`` and ``tuples/out``; anything else is a 404. Like
    the engine it refuses (401) a request that carries an expired or unknown identity token. ``down`` makes the identity
    and tuple routes answer 503. Every request is recorded (:attr:`requests`), and every token issued (:attr:`issued`).
    The clock is injected so a test steps it. Port 0, closed on exit.
    """

    def __init__(self, *, life_s: float, clock: Callable[[], float] = time.monotonic, identity: str = "i101") -> None:
        self.life_s = life_s
        self.clock = clock
        self.identity = identity
        self.down = False
        self.requests: list[EngineRequest] = []
        self.issued: list[Issued] = []
        self._lock = threading.Lock()
        self._sends = 0

    # -- the routes, without a socket (a test calls this with a fake clock) ---------------------------------------------

    def handle(self, method: str, path: str, token: str | None, body: Mapping[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        now = self.clock()
        route = path.split("?")[0]
        with self._lock:
            event = (body or {}).get("event") if isinstance(body, Mapping) else None
            self.requests.append(EngineRequest(now, method, path, token, event if isinstance(event, str) else None))
            if self.down and route.startswith(("/v1/identity", "/v1/tuples")):
                return 503, {"error": "engine_down"}
            if token is not None:
                known = next((i for i in self.issued if i.token == token), None)
                if known is None or now >= known.expires_at_s:
                    return 401, {"error": "identity_token_expired" if known else "identity_token_unknown"}
            if route.startswith("/v1/identity/sessions/"):
                return 404, {"error": "unknown_session"}
            if (method == "POST" and route == "/v1/identity") or (method == "POST" and route.endswith("/bind")):
                return 200, self._view(now)
            if method == "POST" and route.endswith("/renew"):
                return 200, {"ok": True}
            if method == "POST" and route == "/v1/tuples/out":
                self._sends += 1
                return 200, {"id": f"t-{self._sends}", "tuple_id": f"t-{self._sends}"}
            return 404, {"error": "unrouted"}

    def _view(self, now: float) -> dict[str, Any]:
        token = f"tok-{len(self.issued) + 1}"
        self.issued.append(Issued(token, self.identity, now, now + self.life_s))
        return {"id": self.identity, "generation": 1, "state": "live", "kind": "ephemeral", "identity_token": token,
                "identity_token_expires_in_seconds": self.life_s}

    def latest_expiry(self) -> float | None:
        with self._lock:
            return max((i.expires_at_s for i in self.issued), default=None)

    # -- the socket ----------------------------------------------------------------------------------------------------

    def __enter__(self) -> StubIdentityEngine:
        engine = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                return

            def _serve(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length)) if length else {}
                except ValueError:
                    body = {}
                code, out = engine.handle(self.command, self.path, self.headers.get(IDENTITY_TOKEN_HEADER), body)
                data = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = _serve

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port: int = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)
