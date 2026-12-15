# SPDX-License-Identifier: AGPL-3.0-or-later
"""A local model provider for the turn parts of the Phase 3 harness (RDR-268 evidence: ``run.py``, class ``LocalModel``).

Codex is pointed at it with a ``[model_providers.fixture]`` entry, so a turn needs no credential and no network: the server
answers every ``/v1/responses`` with an empty completed response and keeps the ``input`` it was sent. That captured input is
what "reached the model": a mail reference or a notice the hook injected is in it, and the check reads it there.
"""
from __future__ import annotations

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MODEL_NAME = "gpt-6.2-sol"
USAGE = {"input_tokens": 12, "output_tokens": 0, "total_tokens": 12, "input_tokens_details": {"cached_tokens": 0},
         "output_tokens_details": {"reasoning_tokens": 0}}


class FixtureModel:
    """A Responses-API stand-in on 127.0.0.1, port 0. ``captured`` holds the JSON ``input`` of each request, in order."""

    def __init__(self) -> None:
        self.captured: list[str] = []
        self._lock = threading.Lock()

    def config(self) -> str:
        """The ``config.toml`` text that makes Codex use this server and nothing else."""
        return (f'model = "{MODEL_NAME}"\nmodel_provider = "fixture"\n[model_providers.fixture]\nname = "local fixture"\n'
                f'wire_api = "responses"\nbase_url = "http://127.0.0.1:{self.port}/v1"\nsupports_websockets = false\n'
                "[analytics]\nenabled = false\n[feedback]\nenabled = false\n")

    def inputs_since(self, count: int) -> str:
        with self._lock:
            return "\n".join(self.captured[count:])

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
                    self._json({"id": "cmp_fixture", "object": "response.compaction", "created_at": 0,
                                "output": [{"id": "cmp_item_fixture", "type": "compaction", "encrypted_content": "fixture"}],
                                "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3}})
                    return
                if route != "/v1/responses":
                    self.send_error(404)
                    return
                with model._lock:
                    model.captured.append(json.dumps(payload.get("input")))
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
