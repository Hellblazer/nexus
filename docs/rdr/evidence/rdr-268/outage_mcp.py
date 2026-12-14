# SPDX-License-Identifier: AGPL-3.0-or-later
"""Argument-free MCP hook for the outage run, in a disposable Codex profile only.

The read is continuity_mcp.py's. Two research tools sit beside it: one sets
a fault that answers the mailbox read with a fixed HTTP status below the
client's retry code, and one reports the identity lease's state without
its token.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

# C4d: while the driver holds a credential file beside the events file, this process starts the way a managed install
# does, with NX_MINT_TOKEN and NX_MINT_TENANT and no NX_SERVICE_TOKEN. The packaged fixture's MCP environment lives in
# the installed plugin, so the swap happens here, before any nexus module reads a credential.
_C4D = Path(os.environ["RDR268_EVENTS"]).with_name("c4d-credential.json")
if _C4D.exists():
    _cred = json.loads(_C4D.read_text())
    os.environ.pop("NX_SERVICE_TOKEN", None)
    os.environ["NX_MINT_TOKEN"], os.environ["NX_MINT_TENANT"] = _cred["mint_token"], _cred["mint_tenant"]
CREDENTIAL_KIND = "mint" if _C4D.exists() else "service_token"

from nexus.identity import bind_client, token_contract, token_header
from nexus.mcp import core, identity_lease

if urlparse(os.environ["NX_SERVICE_URL"]).hostname != "127.0.0.1":
    raise SystemExit("Expected the loopback engine fixture")
# Route classification for this MCP process only, as in combined_mcp.py.
token_header._MAILBOX_CLAIMS = token_header._MAILBOX_CLAIMS | {"mailbox_peek"}

FAULT: dict[str, int | None] = {"status": None}

# Every identity bind this process makes, with its outcome: event, time, and the status and code of a refusal.
# A wrapper around the real call, which it makes unchanged; no token or credential is recorded.
BINDS: list[dict[str, Any]] = []
_real_bind = bind_client.IdentityClient.bind


def _recorded_bind(self: Any, identity: str, event: str, *args: Any, **kwargs: Any) -> Any:
    entry: dict[str, Any] = {"event": event, "identity": identity, "at": time.time(),
                             "scope": getattr(self, "scope", None), "sent_token": kwargs.get("token") is not None}
    BINDS.append(entry)
    try:
        view = _real_bind(self, identity, event, *args, **kwargs)
    except bind_client.IdentityApiError as exc:
        entry.update(status=exc.status, code=exc.code)
        raise
    except Exception as exc:
        entry.update(error=type(exc).__name__)
        raise
    entry.update(status=200, generation=view.get("generation"))
    return view


bind_client.IdentityClient.bind = _recorded_bind


class FaultTransport(httpx.BaseTransport):
    """Answer the mailbox read with FAULT's status when set; pass everything else through."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self.inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        status = FAULT["status"]
        if status is not None and request.url.path.endswith("/mailbox_peek"):
            return httpx.Response(status, json={"error": "rdr268_fault"}, request=request)
        return self.inner.handle_request(request)

    def close(self) -> None:
        self.inner.close()


@core.mcp.tool(name="rdr268_fault", description="Research fault injector", structured_output=False)
def fault(status: int = 0) -> str:
    FAULT["status"] = status or None
    return json.dumps({"fault": FAULT["status"]})


@core.mcp.tool(name="rdr268_clock", description="Research: step the identity lease's wall clock", structured_output=False)
def clock(offset_s: float = 0.0) -> str:
    """C4s: move the lease's wall clock forward by *offset_s* and leave its monotonic clock alone, which is what the
    lease sees after the machine sleeps. Only the lease's injected clock moves; the rest of the process keeps time."""
    lease = identity_lease.current()
    if lease is None:
        return json.dumps({"lease": None})
    real = time.time
    lease._clock = lambda: real() + offset_s
    return json.dumps({"offset_s": offset_s, "lease_clock": lease._clock(), "now": real(),
                       "monotonic_paired": lease._mono is not None})


@core.mcp.tool(name="rdr268_lease", description="Research identity lease state", structured_output=False)
def lease_state() -> str:
    lease = identity_lease.current()
    if lease is None:
        return json.dumps({"lease": None, "pid": os.getpid()})
    token = lease.token or ""
    return json.dumps({
        "pid": os.getpid(),
        "identity": lease.identity,
        "generation": lease.generation,
        "token_sha": hashlib.sha256(token.encode()).hexdigest()[:12] if token else None,
        "token_expires_at": lease.token_expires_at,
        "token_lapsed": getattr(lease, "_token_lapsed", None),
        "superseded": getattr(lease, "superseded", None),
        "scope": getattr(getattr(lease, "_client", None), "scope", None),
        "credential_kind": CREDENTIAL_KIND,
        "lease_clock": lease._clock(),
        "binds": BINDS,
        "now": time.time(),
    })


@core.mcp.tool(name="mailbox_peek", description="Test prompt-time mail references", structured_output=False)
def peek() -> str:
    tag = uuid.uuid4().hex[:12]
    notices: list[str] = []
    event: dict[str, Any] = {
        "pid": os.getpid(), "tag": tag, "started": time.time(), "fault": FAULT["status"],
        "requests": [], "request_times": [], "statuses": [], "ids": [], "t1_header": [], "identity_header": [],
    }

    def request(req: Any) -> None:
        if req.url.path.startswith("/v1/tuples/"):
            event["requests"].append(req.url.path)
            event["request_times"].append(round(time.time() - event["started"], 3))
            # Which headers each attempt carried, never their values.
            event["t1_header"].append("X-Nexus-T1-Session" in req.headers)
            event["identity_header"].append(token_contract.IDENTITY_TOKEN_HEADER in req.headers)

    def response(resp: Any) -> None:
        if resp.request.url.path.startswith("/v1/tuples/"):
            event["statuses"].append(resp.status_code)

    try:
        current = token_header.verified_current()
        event["bound"] = current is not None
        if current is not None:
            event.update(owner=current.identity, generation=current.generation)
            with core._t2_ctx() as db:
                client = db.tuples._client
                if not isinstance(client._transport, FaultTransport):
                    client._transport = FaultTransport(client._transport)
                hooks = client.event_hooks
                hooks["request"].append(request)
                hooks["response"].append(response)
                try:
                    result = db.tuples._post("/mailbox_peek", {}, mutates=False, timeout=2.0)
                finally:
                    hooks["request"].remove(request)
                    hooks["response"].remove(response)
            ids = result["message_ids"]
            if (
                set(result) == {"message_ids"} and isinstance(ids, list) and len(ids) <= 8
                and all(isinstance(x, str) and re.fullmatch("[a-f0-9]{64}", x) for x in ids)
            ):
                event["ids"] = ids
                notices = [f"Nexus mailbox reference {ref} delivery {tag}" for ref in ids]
                event["result"] = "ok"
    except Exception as error:  # noqa: BLE001 - never put transport errors into prompt context
        event["result"] = type(error).__name__
    event["notices"] = len(notices)
    event["finished"] = time.time()
    with Path(os.environ["RDR268_EVENTS"]).open("a") as stream:
        stream.write(json.dumps(event) + "\n")
    return json.dumps({
        "hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": "\n".join(notices)}
    })


core.main()
