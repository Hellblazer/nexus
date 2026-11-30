# SPDX-License-Identifier: AGPL-3.0-or-later
"""A throwaway local engine for the behaviour leg's two data-backed fixtures (nexus-sby49).

The leg drives each hook with the data a user's machine would give it. Two hooks print text only when the engine has something
for the session: the mailbox drain (the sender legend, printed ahead of a message whose sender the engine could not confirm) and
the SessionStart board reminder (a ``threads`` entry with a thread whose ``due:`` has come). With no engine both are silent, so the
lexicon never read them. This serves exactly what they ask for, on a port the OS picks, and answers 404 to anything else:

* ``POST /v1/tuples/rd|in|ack``: one mailbox row per ``leg-*`` address, labelled (its ``from`` is a session id and the engine's
  stamp names another), claimed once and acked;
* ``POST /v1/memory/search``: one ``threads`` entry naming the session, with one thread past its due date.

``mailbox_scenarios`` and ``board_scenarios`` are the probes' payloads and what each output must carry. Stdlib only.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

#: What a mailbox row's ``from`` claims, and the other session the engine says wrote it: a labelled (unverified) sender.
CLAIMED = "3f2a9c1e-5b7d-4e8a-9c21-0a1b2c3d4e5f"
STAMPED = "9d8c7b6a-1111-4222-8333-444455556666"
MAIL_BODY = "leg mailbox body"
BOARD_THREAD = "Finish the leg migration"


def _row(to: str) -> dict[str, Any]:
    return {
        "id": "leg-" + to, "subspace": f"mailbox/{to}", "template": "mailbox", "keys": {"to": to},
        "dims": {"from": CLAIMED, "kind": "note", "correlation_id": "c-1"}, "body": MAIL_BODY, "sender_session": STAMPED,
        "claim_state": None, "claimant": None, "lease_until": None, "attempts": 0, "consumed_at": None, "consumed_by": None,
        "expires_at": None, "created_at": "2026-09-12T00:00:00Z",
    }


def _board(session_id: str) -> dict[str, Any]:
    content = f"session: {session_id}\n\n## {BOARD_THREAD}\nref: the migration\nstate: waiting\ndue: 2020-01-01\n"
    return {"id": 1, "project": "threads", "title": "leg board entry", "content": content, "tags": "", "ttl": None,
            "timestamp": "2026-09-12T00:00:00Z", "last_accessed": "", "access_count": 0}


class LegEngine:
    """The server. ``url`` is what a hook's ``NX_SERVICE_URL`` is set to; ``close`` stops it."""

    def __init__(self) -> None:
        self._rows: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        engine = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002 -- BaseHTTPRequestHandler's name
                pass

            def _json(self, status: int, body: Any) -> None:
                raw = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802 -- the session start also lists memory projects: none
                self._json(200, [])

            def do_POST(self) -> None:  # noqa: N802 -- BaseHTTPRequestHandler's name
                length = int(self.headers.get("Content-Length", "0"))
                try:
                    body = json.loads((self.rfile.read(length) if length else b"{}").decode("utf-8"))
                except ValueError:
                    body = {}
                status, answer = engine.answer(self.path, body if isinstance(body, dict) else {})
                self._json(status, answer)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def answer(self, path: str, body: dict[str, Any]) -> tuple[int, Any]:
        to = str((body.get("keys_pattern") or {}).get("to") or "")
        with self._lock:
            if path == "/v1/tuples/rd":
                if to.startswith("leg-") and to not in self._rows:
                    self._rows[to] = _row(to)
                return 200, {"tuples": [self._rows[to]] if to in self._rows and self._rows[to]["claim_state"] != "dead" else []}
            if path == "/v1/tuples/in":
                row = self._rows.get(to)
                if row is None or row["claim_state"] in ("claimed", "dead"):
                    return 200, {}
                row.update(claim_state="claimed", claimant=body.get("claimant"), lease_until=time.time() + 30)
                return 200, {"tuple": dict(row), "claim_id": "claim-" + row["id"]}
            if path == "/v1/tuples/ack":
                for key, row in list(self._rows.items()):
                    if "claim-" + row["id"] == body.get("claim_id"):
                        row["claim_state"] = "dead"
                        return 200, {}
                return 404, {"error": "ClaimNotFound"}
        if path == "/v1/memory/search" and body.get("project") == "threads":
            query = str(body.get("query") or "")
            return 200, [_board(query)] if query.startswith("leg-") else []
        return 404, {"error": "not found"}

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


Common = Callable[..., dict]


def mailbox_scenarios(fx_name: str, common: Common, fx: Any, url: str) -> list[dict]:
    """The prompt that drains a labelled message. The sender legend is declared for every user, so every fixture must see it, with
    no decision record's id in it."""
    return [{"name": "mailbox: a labelled sender", "expect": None, "env": {"NX_SERVICE_URL": url},
             "payload": common(fx, "UserPromptSubmit", prompt="what is the status"),
             "must": (MAIL_BODY, "A bracketed mark after from=", "[unverified]"), "forbid": ("JDR-",)}]


def board_scenarios(fx_name: str, common: Common, fx: Any, url: str) -> list[dict]:
    """The session start whose board entry has a thread past its due date: the reminder is product text for every user."""
    return [{"name": "board: a due thread", "expect": None, "env": {"NX_SERVICE_URL": url},
             "payload": common(fx, "SessionStart", source="startup", model="m"),
             "must": ("Due on your threads board", BOARD_THREAD), "forbid": ()}]
