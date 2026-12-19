# SPDX-License-Identifier: AGPL-3.0-or-later
"""A local model provider for the turn parts of the Phase 3 harness (RDR-268 evidence: ``run.py``, class ``LocalModel``).

Codex is pointed at it with a ``[model_providers.fixture]`` entry, so a turn needs no credential and no network: the server
answers every ``/v1/responses`` with an empty completed response and keeps the ``input`` it was sent. That captured input is
what "reached the model": a mail reference or a notice the hook injected is in it, and the check reads it there. Every request
replays the whole conversation, so a check that asks what a prompt added reads ``new_since``, never the whole input.
"""
from __future__ import annotations

import json
import threading
import uuid
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

#: The five skills bead nexus-c6t9v.3.12 names; with the hooks disabled they must still load.
FIVE_SKILLS = ("mailbox", "peer-messaging", "nexus", "continuation", "review-code")
MODEL_NAME = "gpt-6.2-sol"
USAGE = {"input_tokens": 12, "output_tokens": 0, "total_tokens": 12, "input_tokens_details": {"cached_tokens": 0},
         "output_tokens_details": {"reasoning_tokens": 0}}


class FixtureModel:
    """A Responses-API stand-in on 127.0.0.1, port 0. ``captured`` holds the JSON ``input`` of each request, in order."""

    def __init__(self) -> None:
        self.captured: list[str] = []
        self.items: list[list[str]] = []  # the input items of each request, one JSON string per item
        self.compactions = 0  # requests to the remote-compaction route (Codex may also compact through a plain request)
        self._lock = threading.Lock()
        self._gate = threading.Event()  # set: replies go out at once; cleared by hold(): a request is recorded, then waits
        self._gate.set()

    def hold(self) -> None:
        """Record each model request as it arrives but answer none until :meth:`release` (an interrupt lands while a turn waits)."""
        self._gate.clear()

    def release(self) -> None:
        self._gate.set()

    def config(self) -> str:
        """The ``config.toml`` text that makes Codex use this server and nothing else."""
        return (f'model = "{MODEL_NAME}"\nmodel_provider = "fixture"\n[model_providers.fixture]\nname = "local fixture"\n'
                f'wire_api = "responses"\nbase_url = "http://127.0.0.1:{self.port}/v1"\nsupports_websockets = false\n'
                "[analytics]\nenabled = false\n[feedback]\nenabled = false\n")

    def inputs_since(self, count: int) -> str:
        with self._lock:
            return "\n".join(self.captured[count:])

    def new_since(self, count: int) -> str:
        """The input items of the latest request that the request before request ``count`` (the last one a prompt had not yet
        made) did not carry: what this prompt added to the conversation. An item that repeats (the same notice on two prompts)
        counts again, because the earlier copy is subtracted once."""
        with self._lock:
            if len(self.items) <= count:
                return ""
            left = Counter(self.items[-1]) - (Counter(self.items[count - 1]) if count else Counter())
            fresh: list[str] = []
            for item in self.items[-1]:
                if left.get(item, 0) > 0:
                    fresh.append(item)
                    left[item] -= 1
            return "\n".join(fresh)

    def __len__(self) -> int:
        with self._lock:
            return len(self.captured)

    def __enter__(self) -> FixtureModel:
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                return

            def do_POST(self) -> None:
                route = self.path.split("?")[0]
                payload: dict[str, Any] = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if route == "/v1/responses/compact":
                    with model._lock:
                        model.compactions += 1
                    self._json({"id": "cmp_fixture", "object": "response.compaction", "created_at": 0,
                                "output": [{"id": "cmp_item_fixture", "type": "compaction", "encrypted_content": "fixture"}],
                                "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3}})
                    return
                if route != "/v1/responses":
                    self.send_error(404)
                    return
                with model._lock:
                    given = payload.get("input")
                    model.captured.append(json.dumps(given))
                    model.items.append([json.dumps(i, sort_keys=True) for i in given] if isinstance(given, list) else [json.dumps(given)])
                model._gate.wait(120)
                reply = {"id": "resp_" + uuid.uuid4().hex, "object": "response", "created_at": 0, "output": [],
                         "model": payload.get("model", MODEL_NAME), "status": "in_progress"}
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for event, response in (("response.created", reply),
                                        ("response.completed", {**reply, "status": "completed", "usage": USAGE})):
                    self.wfile.write(f"event: {event}\ndata: {json.dumps({'type': event, 'response': response})}\n\n".encode())
                self.wfile.flush()

            def _json(self, data: dict[str, Any]) -> None:
                body = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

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


# ---------------------------------------------------------------------------------------------------------------------
# A plugin that declares what RDR-268 declares, served by the fixture server


def write_peek_marketplace(root: Path, stub: Path, *, python: str | None = None, timeout_s: int = 3, extra_hooks: bool = False) -> Path:
    """A one-plugin marketplace (``probe``): a ``UserPromptSubmit`` hook that calls the ``mailbox_peek`` tool of the MCP server
    ``nexus``, as the conexus Codex package declares it, and an ``mcp.json`` that declares that server as the fixture ``stub``.
    The turn parts install it the way they install a build and put their own ``[mcp_servers.nexus]`` over the plugin's. (Codex
    lists a plugin server only when its command is a bare name, so the command is ``sh`` and the stub is its argument.)
    With ``extra_hooks`` the plugin also declares a ``SessionStart`` command hook and a second ``UserPromptSubmit`` command hook
    ahead of the peek hook, as a build with more than one hook does (RDR-268 Steps 7 and 11 add more)."""
    import shlex  # noqa: PLC0415
    import sys  # noqa: PLC0415

    (root / ".agents/plugins").mkdir(parents=True)
    plugin = root / "probe"
    (plugin / "hooks").mkdir(parents=True)
    (root / ".agents/plugins/marketplace.json").write_text(json.dumps({
        "name": "p3-peek", "interface": {"displayName": "Phase 3 peek fixture"},
        "plugins": [{"name": "probe", "source": {"source": "local", "path": "./probe"},
                     "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": "Productivity"}]}))
    (plugin / "plugin.json").write_text(json.dumps({
        "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json", "name": "probe", "version": "0.0.1",
        "description": "Phase 3 peek fixture", "extensions": {"com.openai": {"hooks": "./hooks/hooks.json"}}}))
    (plugin / "mcp.json").write_text(json.dumps({"$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json", "mcpServers": {"nexus": {
        "type": "stdio", "command": "sh", "args": ["-c", f"exec {shlex.quote(python or sys.executable)} {shlex.quote(str(stub))}"]}}}))
    for name in FIVE_SKILLS:
        (plugin / "skills" / name).mkdir(parents=True)
        (plugin / "skills" / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Phase 3 fixture skill {name}.\n---\n\n{name}\n")
    peek = {"type": "mcp_tool", "server": "nexus", "tool": "mailbox_peek", "input": {}, "timeout": timeout_s}
    hooks: dict[str, Any] = {"UserPromptSubmit": [{"hooks": [peek]}]}
    if extra_hooks:
        (plugin / "hooks/other.sh").write_text("#!/bin/sh\necho '{}'\n")
        other = {"type": "command", "command": 'sh "${PLUGIN_ROOT}/hooks/other.sh"', "timeout": 3}
        hooks = {"SessionStart": [{"hooks": [dict(other)]}], "UserPromptSubmit": [{"hooks": [dict(other), peek]}]}
    (plugin / "hooks/hooks.json").write_text(json.dumps({"hooks": hooks}))
    return root
