# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drive a real Codex binary through its hook engine with a scripted model, for the hook parser tests (RDR-268).

One lab is a throwaway ``CODEX_HOME`` holding a user-level ``hooks.json`` with a command hook per event. Each hook runs
``tests/_codex_hook_probe.py``, which records the payload Codex sends and prints a canned response, so a test decides
what a hook says with one file write and reads what Codex did through the app-server's ``hook/completed`` events (status
and entries: an unparseable response is an ``error`` entry, ``hook returned invalid ... JSON output``). The model is a
local HTTP stub that answers each request with the next scripted list of output items. Nothing here reaches the network or
reads the user's Codex configuration: ``HOME`` and ``CODEX_HOME`` are the lab's.

Codex binds a hook to a trust hash, so the lab starts an app-server once to read each hook's hash from ``hooks/list``,
writes the hashes to ``config.toml`` and starts it again (the way 268-research-2 did).
"""
from __future__ import annotations

import http.server
import json
import os
import queue
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROBE = Path(__file__).with_name("_codex_hook_probe.py")
TURN_SECONDS = 40
EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "Stop", "PreCompact", "PostCompact")


class FakeModel(http.server.BaseHTTPRequestHandler):
    """The Responses API as far as a hook test needs it: ``script`` is a list of lists of output items, one list a request."""

    script: list[list[dict[str, Any]]] = []
    requests: list[dict[str, Any]] = []
    lock = threading.Lock()
    #: When set, answers each request (the dict the model was sent) instead of ``script``: a turn with child agents asks the model on
    #: several threads, so the next scripted list is not the right answer to the next request.
    route: Any = None

    def log_message(self, *_args: object) -> None:
        pass

    def _json(self, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:  # noqa: N802 -- http.server's name
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        route = self.path.split("?")[0]
        if route.endswith("/responses/compact"):
            self._json({"id": "cmp", "object": "response.compaction", "created_at": 0,
                        "output": [{"id": "ci", "type": "compaction", "encrypted_content": "x"}],
                        "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3}})
            return
        with self.lock:
            type(self).requests.append(payload)
            router = type(self).route
            items = router(payload) if router else (type(self).script.pop(0) if type(self).script else [])
        reply = {"id": "resp_" + uuid.uuid4().hex, "object": "response", "created_at": 0, "output": [],
                 "model": payload["model"], "status": "in_progress"}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def event(name: str, data: dict[str, Any]) -> None:
            self.wfile.write(f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n".encode())

        event("response.created", {"response": reply})
        for index, item in enumerate(items):
            event("response.output_item.done", {"output_index": index, "item": item})
        usage = {"input_tokens": 12, "output_tokens": 0, "total_tokens": 12, "input_tokens_details": {"cached_tokens": 0},
                 "output_tokens_details": {"reasoning_tokens": 0}}
        event("response.completed", {"response": {**reply, "status": "completed", "output": items, "usage": usage}})
        self.wfile.flush()


def exec_command_call(cmd: str, workdir: Path) -> dict[str, Any]:
    """The model asks for one shell command (the tool a PreToolUse guard sees)."""
    return {"type": "function_call", "call_id": "call_" + uuid.uuid4().hex, "name": "exec_command",
            "arguments": json.dumps({"cmd": cmd, "workdir": str(workdir), "login": False, "yield_time_ms": 20000})}


def answer(text: str) -> dict[str, Any]:
    return {"type": "message", "role": "assistant", "id": "msg_" + uuid.uuid4().hex, "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


class AppServer:
    def __init__(self, codex: Path, env: dict[str, str], cwd: Path, log: Any) -> None:
        self.inbox: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self.events: list[dict[str, Any]] = []
        self.next_id = 0
        self.proc = subprocess.Popen([str(codex), "app-server", "--listen", "stdio://"], cwd=cwd, env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True, bufsize=1)
        threading.Thread(target=self._read, daemon=True).start()
        self.rpc("initialize", {"clientInfo": {"name": "nx-hook-test", "version": "1"},
                                "capabilities": {"experimentalApi": True}})
        self._send({"method": "initialized"})

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            try:
                self.inbox.put(json.loads(line))
            except ValueError:
                continue
        self.inbox.put(None)

    def _send(self, data: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(data) + "\n")
        self.proc.stdin.flush()

    def until(self, predicate: Any, seconds: float = TURN_SECONDS) -> dict[str, Any]:
        end = time.monotonic() + seconds
        while True:
            try:
                event = self.inbox.get(timeout=max(0.01, end - time.monotonic()))
            except queue.Empty as exc:
                raise TimeoutError("no app-server event in time") from exc
            if event is None:
                raise RuntimeError("the app-server closed")
            self.events.append(event)
            if predicate(event):
                return event

    def until_quiet(self, quiet: float) -> None:
        """Take every event that arrives until none has come for *quiet* seconds: the hooks of a turn report after ``turn/completed``,
        and a read on the event queue (not a sleep) is what waits for them."""
        while True:
            try:
                event = self.inbox.get(timeout=quiet)
            except queue.Empty:
                return
            if event is None:
                raise RuntimeError("the app-server closed")
            self.events.append(event)

    def rpc(self, method: str, params: dict[str, Any]) -> Any:
        self.next_id += 1
        ident = self.next_id
        self._send({"id": ident, "method": method, "params": params})
        reply = self.until(lambda e: e.get("id") == ident)
        if "error" in reply:
            raise RuntimeError(f"{method}: {reply['error']}")
        return reply["result"]

    def close(self) -> None:
        try:
            assert self.proc.stdin is not None
            self.proc.stdin.close()
            self.proc.wait(timeout=8)
        except Exception:  # noqa: BLE001 -- a test teardown
            self.proc.terminate()


@dataclass
class Turn:
    """What Codex did for one turn: every finished hook run, the model's requests, and the probe's captured payloads."""

    hooks: list[dict[str, Any]] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)

    def runs(self, event: str) -> list[dict[str, Any]]:
        return [h for h in self.hooks if h["eventName"].lower() == event.lower()]

    def errors(self) -> list[str]:
        return [e["text"] for h in self.hooks for e in h.get("entries", []) if e["kind"] == "error"]

    def model_text(self) -> str:
        return json.dumps(self.requests)


class Lab:
    """A throwaway Codex profile with the six probe hooks installed and trusted, and a scripted model."""

    def __init__(self, codex: Path, root: Path, *, extra_hooks: dict[str, Any] | None = None, config: str = "",
                 path_prefix: Path | None = None, sandbox: str = "danger-full-access",
                 model: str = "gpt-6.2-sol") -> None:
        self.codex = codex
        self.sandbox = sandbox
        self.root = root
        self.home = root / "home"
        self.work = root / "work"
        self.probe_dir = root / "probe"
        for directory in (self.home, self.work, self.probe_dir):
            directory.mkdir(parents=True, exist_ok=True)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        FakeModel.script, FakeModel.requests, FakeModel.route = [], [], None
        port = self.server.server_address[1]
        self.config = (f'model = "{model}"\nmodel_provider = "fixture"\n[model_providers.fixture]\nname = "local fixture"\n'
                       f'wire_api = "responses"\nbase_url = "http://127.0.0.1:{port}/v1"\nsupports_websockets = false\n'
                       f"[analytics]\nenabled = false\n[feedback]\nenabled = false\n{config}")
        self.env = {"HOME": str(self.home), "CODEX_HOME": str(self.home), "PATH": (f"{path_prefix}{os.pathsep}" if path_prefix else "") + os.environ.get("PATH", ""),
                    "NO_COLOR": "1", "TERM": "dumb"}
        hooks = {event: [{"hooks": [{"type": "command", "timeout": 10,
                                     "command": f'"{sys.executable}" "{PROBE}" {event} "{self.probe_dir}"'}]}]
                 for event in EVENTS}
        hooks.update(extra_hooks or {})
        (self.home / "hooks.json").write_text(json.dumps({"hooks": hooks}))
        self.log = (root / "app-server.stderr").open("w")
        self.app: AppServer | None = None
        self._trust()
        self.app = AppServer(codex, self.env, self.work, self.log)
        self.thread = ""

    def _trust(self) -> None:
        (self.home / "config.toml").write_text(self.config)
        first = AppServer(self.codex, self.env, self.work, self.log)
        try:
            listing = first.rpc("hooks/list", {"cwds": [str(self.work)]})
        finally:
            first.close()
        trust = "".join(f'\n[hooks.state.{json.dumps(h["key"])}]\ntrusted_hash = {json.dumps(h["currentHash"])}\n'
                        for group in listing["data"] for h in group["hooks"])
        (self.home / "config.toml").write_text(self.config + trust)

    def close(self) -> None:
        if self.app is not None:
            self.app.close()
        self.server.shutdown()
        self.log.close()

    # -- driving ------------------------------------------------------------------------------------------------------

    def say(self, event: str, text: str | None, *, once: bool = False) -> None:
        """What the *event* hook prints on its next run (None: nothing); *once* clears it after that run."""
        path = self.probe_dir / f"{event}.out"
        marker = self.probe_dir / f"{event}.once"
        marker.unlink(missing_ok=True)
        if text is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(text)
            if once:
                marker.write_text("")

    def payloads(self, event: str) -> list[dict[str, Any]]:
        path = self.probe_dir / f"{event}.in.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines() if line] if path.exists() else []

    def start(self) -> str:
        assert self.app is not None
        self.thread = self.app.rpc("thread/start", {"cwd": str(self.work), "sandbox": self.sandbox,
                                                    "approvalPolicy": "never"})["thread"]["id"]
        return self.thread

    def turn(self, prompt: str, *items: list[dict[str, Any]]) -> Turn:
        """Run one turn; *items* are the model's answers to its successive requests (an empty reply ends a turn)."""
        assert self.app is not None
        thread = self.thread or self.start()
        before = len(self.app.events)
        requests_before = len(FakeModel.requests)
        FakeModel.script = [list(group) for group in items] or [[answer("ok")]]
        self.app.rpc("turn/start", {"threadId": thread, "input": [{"type": "text", "text": prompt}]})
        self.app.until(lambda e: e.get("method") == "turn/completed" and e.get("params", {}).get("threadId") == thread)
        self.app.until_quiet(0.2)
        return self._collect(before, requests_before)

    def compact(self) -> Turn:
        assert self.app is not None
        thread = self.thread or self.start()
        before = len(self.app.events)
        requests_before = len(FakeModel.requests)
        self.app.rpc("thread/compact/start", {"threadId": thread})
        try:
            self.app.until(lambda e: e.get("method") in ("turn/completed", "thread/compacted"), 15)
        except TimeoutError:
            pass
        self.app.until_quiet(0.5)
        return self._collect(before, requests_before)

    def _collect(self, before: int, requests_before: int) -> Turn:
        assert self.app is not None
        completed = [e["params"]["run"] for e in self.app.events[before:] if e.get("method") == "hook/completed"]
        return Turn(hooks=completed, requests=list(FakeModel.requests[requests_before:]))
