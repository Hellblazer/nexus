# SPDX-License-Identifier: AGPL-3.0-or-later
"""A scripted model and an App Server driver for tests that run the real Codex binary (RDR-268, nexus-c6t9v.2.6, .2.7).

The model is a loopback HTTP server speaking the Responses API: each request the binary makes (the parent's turn, then
each child's) goes to ``script``, which returns the output items of that one response (a ``function_call`` or a message).
Nothing leaves the machine and no key is used. :class:`AppServer` starts ``codex app-server`` over stdio with a throwaway
``CODEX_HOME`` and speaks the few JSON-RPC calls the tests need.
"""
from __future__ import annotations

import http.server
import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tests._codex_telemetry import opt_out_of_telemetry

# RDR268_CODEX, else a codex on PATH (a lab host), else the ChatGPT app's bundled CLI (the laptop).
BINARY = (os.environ.get("RDR268_CODEX") or shutil.which("codex")
          or "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
GATE_ENV = "NX_CODEX_GATE_REQUIRED"


def require_binary(path: str | Path, reason: str) -> None:
    """Skip when *path* is not a file, and fail instead where ``NX_CODEX_GATE_REQUIRED=1`` says a binary is required."""
    if Path(path).is_file():
        return
    assert os.environ.get(GATE_ENV) != "1", f"{GATE_ENV}=1 and the Codex binary is absent: {reason}"
    import pytest  # noqa: PLC0415 -- the module is also imported outside a pytest run

    pytest.skip(reason)


def _under_dev(path: str | Path) -> bool:
    return Path(path).resolve().is_relative_to("/dev")


def sandbox_visible_tempdir() -> str | None:
    """A ``dir=`` for :func:`tempfile.mkdtemp` that Codex's sandboxed shell tools can see: ``None`` (the default tempdir) unless
    that lies under ``/dev``.

    Codex's Linux sandbox (bubblewrap) mounts a fresh ``/dev`` for every shell tool call, so nothing under ``/dev/shm`` exists
    inside it, and a ``workdir`` there silently falls back to ``$HOME`` or ``/``. Inside a lab-run grant ``tests/_tmp_root.py``
    puts ``TMPDIR`` and ``tmp_path`` on ``/dev/shm`` and keeps the real tempdir in ``NX_TEST_TMP_ORIG``; a tree that a sandboxed
    command must see goes there.
    """
    if not _under_dev(tempfile.gettempdir()):
        return None
    orig = os.environ.get("NX_TEST_TMP_ORIG")
    assert orig and not _under_dev(orig), (
        f"the tempdir {tempfile.gettempdir()} is under /dev, which Codex's Linux sandbox does not show, and "
        f"NX_TEST_TMP_ORIG={orig!r} names no directory outside it")
    return orig


def sandbox_visible_root(tmp_path: Path) -> Path:
    """*tmp_path*, or, where it lies under ``/dev`` (see :func:`sandbox_visible_tempdir`), a fresh directory in the run's
    original on-disk tempdir. The caller removes the returned directory when it is not *tmp_path*."""
    if not _under_dev(tmp_path):
        return tmp_path
    return Path(tempfile.mkdtemp(prefix="codex-loopback-", dir=sandbox_visible_tempdir())).resolve()


#: A model in the binary's bundled catalog (an unknown label rejects ``reasoning_effort``); nothing is sent to a model.
MODEL = os.environ.get("RDR268_MODEL", "gpt-5.5")


#: ``[features]`` lines that give the model the v2 multi-agent tools (``collaboration`` namespace: ``task_name``, ``fork_turns``,
#: ``agent_type``, ``reasoning_effort``), the schema the rendered dispatch text addresses.
V2 = "multi_agent_v2 = true\n"


def spawn_agent_schema(request: dict) -> dict:
    """The ``spawn_agent`` parameter schema the model was shown in *request*."""
    for tool in request.get("tools", []):
        for inner in tool.get("tools", []):
            if inner.get("name") == "spawn_agent":
                return inner["parameters"]
    raise AssertionError("the request lists no spawn_agent tool")


def config(port: int, *, projects: tuple[Path, ...] = (), features: str = "") -> str:
    """A ``config.toml`` that points the binary at the loopback model with every network feature off."""
    trusted = "".join(f"[projects.{json.dumps(str(p))}]\ntrust_level = \"trusted\"\n" for p in projects)
    return (f'model = "{MODEL}"\nmodel_provider = "fixture"\n[model_providers.fixture]\nname = "local fixture"\n'
            f'wire_api = "responses"\nbase_url = "http://127.0.0.1:{port}/v1"\nsupports_websockets = false\n'
            f"[analytics]\nenabled = false\n[feedback]\nenabled = false\n[features]\napps = false\nplugins = false\n{features}{trusted}")


def call(name: str, args: dict[str, Any], namespace: str | None = "collaboration") -> dict:
    """A ``function_call`` output item (the v2 multi-agent tools live in the ``collaboration`` namespace, a shell call in none)."""
    return {"type": "function_call", "call_id": "call_" + uuid.uuid4().hex, "name": name, "arguments": json.dumps(args),
            **({"namespace": namespace} if namespace else {})}


def answer(text: str) -> dict:
    return {"type": "message", "role": "assistant", "id": "msg_" + uuid.uuid4().hex, "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


class Loopback:
    """The scripted model. ``script(request) -> output items``; a script that raises is recorded in :attr:`errors`."""

    def __init__(self, script: Callable[[dict], list[dict]]) -> None:
        self.requests: list[dict] = []
        self.errors: list[str] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802 - the http.server hook name
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(payload)
                try:
                    items = script(payload)
                except Exception as exc:  # noqa: BLE001 - a fixture failure is reported to the test, not raised into the binary
                    outer.errors.append(f"{type(exc).__name__}: {str(exc)[:600]}")
                    items = [answer("FIXTURE_FAILED")]
                reply = {"id": "resp_" + uuid.uuid4().hex, "object": "response", "created_at": 0, "output": [],
                         "model": payload["model"], "status": "in_progress"}
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def send(kind: str, **event: Any) -> None:
                    self.wfile.write(f"event: {kind}\ndata: {json.dumps(dict(type=kind, **event))}\n\n".encode())

                send("response.created", response=reply)
                for i, item in enumerate(items):
                    send("response.output_item.done", output_index=i, item=item)
                usage = {"input_tokens": 12, "output_tokens": 0, "total_tokens": 12, "input_tokens_details": {"cached_tokens": 0},
                         "output_tokens_details": {"reasoning_tokens": 0}}
                send("response.completed", response={**reply, "output": items, "status": "completed", "usage": usage})
                self.wfile.flush()

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)

    @property
    def port(self) -> int:
        return self.server.server_port

    def __enter__(self) -> Loopback:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()


class AppServer:
    """``codex app-server --listen stdio://`` with *home* as CODEX_HOME and *work* as its directory."""

    def __init__(self, home: Path, work: Path, *, path: str = "/usr/bin:/bin", extra_env: dict[str, str] | None = None) -> None:
        self.home, self.work = home, work
        self.env = {"PATH": path, "HOME": str(home.parent), "CODEX_HOME": str(home), "LANG": "en_US.UTF-8", "TERM": "dumb",
                    "NO_COLOR": "1", **(extra_env or {}), **opt_out_of_telemetry(home=home.parent)}  # last: an extra cannot drop it
        self._events: queue.Queue[dict | None] = queue.Queue()
        self._id = 0
        self.stderr = home.parent / "app-server.stderr"

    def __enter__(self) -> AppServer:
        self._log = self.stderr.open("w")
        self.proc = subprocess.Popen([BINARY, "app-server", "--listen", "stdio://"], cwd=self.work, env=self.env, text=True,
                                     bufsize=1, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._log)
        threading.Thread(target=self._pump, daemon=True).start()
        self.rpc("initialize", {"clientInfo": {"name": "codex-loopback-test", "version": "1"},
                                "capabilities": {"experimentalApi": True}})
        self._send({"method": "initialized"})
        return self

    def _pump(self) -> None:
        for line in self.proc.stdout:
            try:
                self._events.put(json.loads(line))
            except ValueError:
                self._events.put({"error": {"message": "garbled app-server line"}})
        self._events.put(None)

    def _send(self, data: dict) -> None:
        self.proc.stdin.write(json.dumps(data) + "\n")
        self.proc.stdin.flush()

    def until(self, wanted: Callable[[dict], bool], seconds: float = 60) -> dict:
        deadline = time.monotonic() + seconds
        while True:
            try:
                event = self._events.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty as exc:
                raise TimeoutError("no matching app-server event") from exc
            if event is None:
                raise RuntimeError("the app-server closed")
            if wanted(event):
                return event

    def rpc(self, method: str, params: dict) -> Any:
        self._id += 1
        wanted = self._id
        self._send({"id": wanted, "method": method, "params": params})
        reply = self.until(lambda e: e.get("id") == wanted)
        if "error" in reply:
            raise RuntimeError(f"{method}: {reply['error']}")
        return reply["result"]

    def turn(self, prompt: str, *, sandbox: str = "read-only", seconds: float = 90) -> dict:
        """Start a thread, send *prompt*, wait for the turn to complete, and return the completed turn."""
        thread = self.rpc("thread/start", {"cwd": str(self.work), "sandbox": sandbox, "approvalPolicy": "never"})["thread"]["id"]
        self.rpc("turn/start", {"threadId": thread, "input": [{"type": "text", "text": prompt}]})
        done = self.until(lambda e: e.get("method") == "turn/completed" and e["params"]["threadId"] == thread, seconds)
        return done["params"]["turn"]

    def __exit__(self, *_exc: object) -> None:
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()
        self._log.close()

    def stderr_text(self) -> str:
        return self.stderr.read_text(encoding="utf-8", errors="replace")
