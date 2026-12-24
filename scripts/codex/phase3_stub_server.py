# SPDX-License-Identifier: AGPL-3.0-or-later
"""A fixture ``nexus`` MCP server for the Phase 3 turn parts (RDR-268, nexus-c6t9v). It runs under the product's Python and imports the
product's own mail rendering, sender rule and bind evidence; run as a script.

The build's own ``nx-mcp-codex`` has no ``mailbox_peek`` yet (RDR-268 Step 4 is on another branch), so no prompt-time check
can run against it. This server speaks the same contract so the turn parts can be exercised end to end against real Codex:

* a thread (``_meta.threadId``) is bound to an identity on its first call (the stand-in engine mints it);
* ``mailbox_peek`` follows ``src/nexus/mcp/mail_peek.py``: ``GET /version`` must say ``mailbox_peek_supported``, then
  ``POST /v1/tuples/mailbox_peek`` with a ``since`` cursor under a hard read deadline; any failure returns the one fixed notice,
  and ``failures`` in a row open a breaker that skips the read for ``skip_s``; the answer is the ``UserPromptSubmit`` hook
  response carrying one ``Nexus mailbox reference <64 hex>`` line per pending message;
* ``mailbox_send``, ``tuple_in`` and ``tuple_ack`` call the stand-in engine as the thread's identity; ``tuple_rd`` sends no identity
  token, as the real client does, and every answer is read by its wire key, so a drifted answer fails the call.

The environment sets it up: ``NX_SERVICE_HOST``/``NX_SERVICE_PORT`` (the stand-in engine), ``STUB_READ_DEADLINE``,
``STUB_BREAKER_FAILURES``, ``STUB_SKIP_S`` and ``STUB_LOG`` (a JSON line per call). Five variables switch on a DELIBERATE
defect, so a test can show that a check fails on a broken server: ``STUB_BREAKER=never`` (the breaker never opens),
``STUB_STRAGGLER=1`` (a failed read is retried after the read deadline), ``STUB_REMINT=1`` (every peek mints a new identity),
``STUB_REMINT_AFTER=N`` (the server loses its identity after N peeks, as a server that restarted would) and ``STUB_PEEK_CLAIMS=1``
(every peek also claims the mailbox with ``tuple_in``: a hook that consumes mail).
"""
from __future__ import annotations

import http.client
import json
import os
import re
import socket
import sys
import threading
import time
from datetime import UTC, datetime
from typing import Any

TOKEN_HEADER = "X-Nexus-Identity-Token"
#: This process's start, as the bind evidence names it (``started_at`` in milliseconds, ``proc_start`` to the second, UTC).
STARTED_AT_MS = int(time.time() * 1000)
PROC_START = datetime.fromtimestamp(STARTED_AT_MS / 1000, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
NOTICE_UNCHECKED = "Nexus: mail could not be checked."
NOTICE_ENGINE_OLD = "Nexus: this engine cannot list mailbox references, so mail could not be checked."
HEADER = "Nexus mailbox: {n} message reference{s} pending. Message bodies are not shown here: read and acknowledge them with tuple_in and tuple_ack."
REF_KEYS = {"id", "created_at", "from", "sender_session"}
HEX64 = re.compile(r"[a-f0-9]{64}")
CREATED_AT = re.compile(r"[0-9T:.+\-Z]{10,40}")  # mail_peek._CREATED_AT
TOOLS = {
    "mailbox_peek": {"type": "object", "properties": {}},
    "mailbox_send": {"type": "object", "properties": {"to": {"type": "string"}, "body": {"type": "string"}}, "required": ["to", "body"]},
    "tuple_rd": {"type": "object", "properties": {"subspace": {"type": "string"}, "keys_pattern": {"type": "object"}, "n": {"type": "integer"}},
                 "required": ["subspace"]},
    "tuple_in": {"type": "object", "properties": {"subspace": {"type": "string"}, "keys_pattern": {"type": "object"}, "claimant": {"type": "string"},
                                                  "lease_s": {"type": "integer"}}, "required": ["subspace", "keys_pattern", "claimant", "lease_s"]},
    "tuple_ack": {"type": "object", "properties": {"claim_id": {"type": "string"}, "claimant": {"type": "string"}}, "required": ["claim_id", "claimant"]},
}


class Server:
    def __init__(self, env: dict[str, str]) -> None:
        self.host = env.get("NX_SERVICE_HOST", "127.0.0.1")
        self.port = int(env.get("NX_SERVICE_PORT", "0") or 0)
        self.deadline = float(env.get("STUB_READ_DEADLINE", "1.5"))
        self.failures_to_open = int(env.get("STUB_BREAKER_FAILURES", "3"))
        self.skip_s = float(env.get("STUB_SKIP_S", "60"))
        self.never_opens = env.get("STUB_BREAKER") == "never"
        self.straggler = env.get("STUB_STRAGGLER") == "1"
        self.remint = env.get("STUB_REMINT") == "1"
        self.remint_after = int(env.get("STUB_REMINT_AFTER", "0") or 0)
        self.peek_claims = env.get("STUB_PEEK_CLAIMS") == "1"
        self.peeks = 0
        self.log_path = env.get("STUB_LOG")
        self.threads: dict[str, tuple[str, str]] = {}  # thread id -> (identity, token)
        self.cursors: dict[str, tuple[str, str]] = {}
        self.failures = 0
        self.open_until = 0.0
        self.capability: bool | None = None
        self.old_said = False
        self.lock = threading.Lock()  # guards ``threads`` (bind)
        self.state = threading.Lock()  # guards the counters, the breaker and the cursors: tool calls run on their own threads

    # -- the engine -----------------------------------------------------------------------------------------------------

    def call(self, method: str, path: str, payload: dict[str, Any] | None, token: str | None, timeout: float) -> Any:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=max(0.05, timeout))
        try:
            headers = {"Content-Type": "application/json", **({TOKEN_HEADER: token} if token else {})}
            conn.request(method, path, json.dumps(payload) if payload is not None else None, headers)
            resp = conn.getresponse()
            data = resp.read()
            if resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status}")
            return json.loads(data or b"{}")
        finally:
            conn.close()

    def bind(self, thread: str, timeout: float, *, look: bool = False) -> tuple[str, str] | None:
        """The identity and token of ``thread``: minted on its first tool call (a new one every time with ``STUB_REMINT``). A
        ``look`` (the prompt's mail check) takes up the identity on record and mints none, as the product does: None when there
        is none. An engine that cannot say is an error, not None."""
        with self.lock:
            known = self.threads.get(thread)
        with self.state:
            lost = self.remint or (self.remint_after and self.peeks > self.remint_after)
        if known and not lost:
            return known
        if not lost:  # a server started after a restart resumes the thread's identity (the product's resume path), when one is on record
            from nexus.identity import thread_session  # noqa: PLC0415 -- the product's thread-to-session rule
            from nexus.identity.bind_client import evidence_body  # noqa: PLC0415 -- the product's bind evidence

            sid = thread_session.thread_session_id(thread)
            try:
                found = self.call("GET", f"/v1/identity/sessions/{sid}", None, None, timeout)
                if found.get("state") == "ended":
                    # As the product: an ended identity is not resumed. A look has nothing to take up; a tool call mints below.
                    # (A released one is unheld and ephemeral, which the product resumes; the stand-in has no seats.)
                    if look:
                        return None
                else:
                    # The harness stopped the process that held the seat (this resume follows its unload), so its verdict names
                    # it gone. The generation the bind expects is the identity's current one, which the lookup reports too.
                    prior = found.get("holder")
                    gone = prior if isinstance(prior, dict) and prior.get("pid") != os.getpid() else None
                    body = {"event": "resume", "thread": thread, "expected_generation": found["current_generation"],
                            **evidence_body(session_id=sid, host=socket.gethostname(), pid=os.getpid(), started_at=STARTED_AT_MS,
                                            proc_start=PROC_START, holder_gone=gone)}
                    resumed = self.call("POST", f"/v1/identity/{found['identity']}/bind", body, None, timeout)
                    bound = (str(resumed["id"]), str(resumed["identity_token"]))
                    with self.lock:
                        self.threads[thread] = bound
                    return bound
            except RuntimeError as exc:  # HTTP 404 (nothing on record) or a refusal: mint, as a first call does
                if look:
                    if str(exc) == "HTTP 404":
                        return None
                    raise
        from nexus.identity import thread_session  # noqa: PLC0415 -- the product's thread-to-session rule
        from nexus.identity.bind_client import evidence_body  # noqa: PLC0415 -- the product's bind evidence

        mint = {"thread": thread, "event": "start",
                **evidence_body(session_id=thread_session.thread_session_id(thread), host=socket.gethostname(), pid=os.getpid(),
                                started_at=STARTED_AT_MS, proc_start=PROC_START)}
        view = self.call("POST", "/v1/identity", mint, None, timeout)
        bound = (str(view["id"]), str(view["identity_token"]))
        with self.lock:
            self.threads[thread] = bound
        return bound

    # -- mailbox_peek ----------------------------------------------------------------------------------------------------

    def peek(self, thread: str | None) -> str:
        started = time.monotonic()
        with self.state:
            self.peeks += 1
            skipping = self.open_until > started
            cursor = self.cursors.get(thread) if thread else None
        if skipping:
            return response(NOTICE_UNCHECKED)
        if not thread:
            return response(NOTICE_UNCHECKED)
        try:
            bound = self.bind(thread, self.deadline, look=True)
            if bound is None:  # no identity, so no mailbox: nothing to say, and the engine answered, so no run of failures
                with self.state:
                    self.failures, self.open_until = 0, 0.0
                return ""
            identity, token = bound
            with self.state:
                supported = self.capability
            if supported is None:
                supported = bool(self.call("GET", "/version", None, None, self.deadline - (time.monotonic() - started)).get("mailbox_peek_supported") is True)
                with self.state:
                    self.capability = supported
            if not supported:
                with self.state:
                    first, self.old_said = not self.old_said, True
                return response(NOTICE_ENGINE_OLD if first else "")
            payload: dict[str, Any] = {}
            if cursor:
                payload["since"] = {"created_at": cursor[0], "id": cursor[1]}
            answer = self.call("POST", "/v1/tuples/mailbox_peek", payload, token, self.deadline - (time.monotonic() - started))
            refs = valid(answer)
            if self.peek_claims and refs:  # the deliberate defect: the read takes what it shows
                self.call("POST", "/v1/tuples/in", {"subspace": f"mailbox/{identity}", "keys_pattern": {"to": identity}, "claimant": identity,
                                                    "lease_s": 30}, token, max(0.05, self.deadline - (time.monotonic() - started)))
        except Exception as exc:  # noqa: BLE001 -- the prompt stays usable, whatever went wrong here
            self.failed(exc)
            return response(NOTICE_UNCHECKED)
        with self.state:
            self.failures, self.open_until = 0, 0.0
            if refs:
                self.cursors[thread] = (refs[-1]["created_at"], refs[-1]["id"])
        def identity_of(session: str) -> str:
            """The identity the engine's session index names for *session*, or '' (a 404 or any failure is not resolved)."""
            from nexus import tuple_sender  # noqa: PLC0415 -- the product's own rule for an indexed identity (liveness, generation)

            try:
                view = self.call("GET", f"/v1/identity/sessions/{session}", None, token, self.deadline)
            except Exception:  # noqa: BLE001 -- an unresolved session stays unverified, as the product treats it
                return ""
            return tuple_sender._indexed_identity(session, view)

        return response(render(refs, identity_of))

    def failed(self, exc: Exception) -> None:
        with self.state:
            self.failures += 1
            count = self.failures
            if count >= self.failures_to_open and not self.never_opens:
                self.open_until = time.monotonic() + self.skip_s
        self.note({"event": "peek_failed", "why": type(exc).__name__, "failures": count})
        if self.straggler:  # the deliberate defect: a retry that starts after the read deadline
            threading.Timer(self.deadline + 0.6, self.straggle).start()

    def straggle(self) -> None:
        try:
            self.call("POST", "/v1/tuples/mailbox_peek", {}, None, 1.0)
        except Exception:  # noqa: BLE001
            pass

    # -- the other tools --------------------------------------------------------------------------------------------------

    def tool(self, name: str, args: dict[str, Any], thread: str | None) -> tuple[str, bool]:
        if name == "mailbox_peek":
            return self.peek(thread), False
        if not thread:
            return json.dumps({"error": "No active MCP session identity. Check tuple_subscriptions"}), True
        try:
            bound = self.bind(thread, 10)
            assert bound is not None, "only a look is answered None"
            identity, token = bound
            if name == "mailbox_send":
                to = str(args["to"])
                out = self.call("POST", "/v1/tuples/out", {"subspace": f"mailbox/{to}", "keys": {"to": to}, "dims": {"from": identity},
                                                          "body": args.get("body")}, token, 10)
                return json.dumps({"tuple_id": out["id"], "to": to, "from": identity}), False  # the engine answers {"id"}: indexed, so a drifted answer fails loud
            if name == "tuple_rd":  # the real client sends rd with no identity token: a read is never fenced (token_header.is_fenced)
                out = self.call("POST", "/v1/tuples/rd", {k: args[k] for k in ("subspace", "keys_pattern", "n") if k in args}, None, 10)
                return json.dumps(out["tuples"]), False  # indexed, not .get: an answer that drifts from the wire fails loud
            if name == "tuple_in":
                out = self.call("POST", "/v1/tuples/in", {k: args[k] for k in ("subspace", "keys_pattern", "claimant", "lease_s") if k in args}, token, 10)
                return json.dumps({"tuple": out["tuple"], "claim_id": out["claim_id"]} if out["tuple"] else None), False
            if name == "tuple_ack":
                if self.call("POST", "/v1/tuples/ack", {"claim_id": args["claim_id"], "claimant": args["claimant"]}, token, 10)["acked"] is not True:
                    raise ValueError("the engine did not say acked")
                return "acked", False
        except Exception as exc:  # noqa: BLE001
            return json.dumps({"error": f"{type(exc).__name__}: {exc}"}), True
        return json.dumps({"error": f"unknown tool {name}"}), True

    def note(self, record: dict[str, Any]) -> None:
        if self.log_path:
            with open(self.log_path, "a", encoding="utf-8") as out:
                out.write(json.dumps({"at": time.monotonic(), **record}) + "\n")


def valid(raw: Any) -> list[dict[str, Any]]:
    """The references of an engine answer, or ValueError: only ``messages``, at most eight, each with exactly the four keys."""
    if not isinstance(raw, dict) or set(raw) != {"messages"} or not isinstance(raw["messages"], list) or len(raw["messages"]) > 8:
        raise ValueError("unexpected answer shape")
    for ref in raw["messages"]:
        if (not isinstance(ref, dict) or set(ref) != REF_KEYS or not HEX64.fullmatch(str(ref["id"]))
                or not isinstance(ref["created_at"], str) or not CREATED_AT.fullmatch(ref["created_at"])):
            raise ValueError("unexpected reference shape")
    return raw["messages"]


def render(refs: list[dict[str, Any]], identity_of: Any) -> str:
    """The product's own notice (``nexus.mcp.mail_peek.render``): the sender label comes from its sender rules and the engine's
    session index, so a confirmed, unverified or unattested sender in the prompt is what the product would print."""
    if not refs:
        return ""
    from nexus.mcp import mail_peek  # noqa: PLC0415 -- the product's rendering, loaded on use

    return mail_peek.render(refs, identity_of)


def response(text: str) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}}) if text else ""


def serve(server: Server) -> None:
    """Newline-delimited JSON-RPC on stdin and stdout; a tool call runs on its own thread so ``tools/list`` is answered meanwhile."""
    out_lock = threading.Lock()

    def reply(ident: Any, result: dict[str, Any]) -> None:
        with out_lock:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": ident, "result": result}) + "\n")
            sys.stdout.flush()

    def run_call(ident: Any, params: dict[str, Any]) -> None:
        name = str(params.get("name"))
        thread = (params.get("_meta") or {}).get("threadId")
        text, error = server.tool(name, params.get("arguments") or {}, thread)
        server.note({"event": "call", "tool": name, "thread": thread, "error": error})
        reply(ident, {"content": [{"type": "text", "text": text}], "isError": error})

    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if "id" not in message or "method" not in message:
            continue
        method, ident = message["method"], message["id"]
        if method == "initialize":
            reply(ident, {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                          "serverInfo": {"name": "phase3-fixture-nexus", "version": "0.0.1"}})
        elif method == "tools/list":
            reply(ident, {"tools": [{"name": n, "description": n, "inputSchema": s} for n, s in TOOLS.items()]})
        elif method == "tools/call":
            threading.Thread(target=run_call, args=(ident, message.get("params") or {}), daemon=True).start()
        else:
            reply(ident, {})


if __name__ == "__main__":
    serve(Server(dict(os.environ)))
