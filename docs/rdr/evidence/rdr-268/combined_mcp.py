# SPDX-License-Identifier: AGPL-3.0-or-later
"""Argument-free MCP hook in a disposable Codex profile only."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from nexus.identity import token_header
from nexus.mcp import core

if urlparse(os.environ["NX_SERVICE_URL"]).hostname != "127.0.0.1":
    raise SystemExit("Expected the loopback engine fixture")
# Route classification for this MCP process only. Keep the installed HTTP
# transport, including its identity header selection and retry behavior.
token_header._MAILBOX_CLAIMS = token_header._MAILBOX_CLAIMS | {"mailbox_peek"}


@core.mcp.tool(
    name="mailbox_peek",
    description="Test prompt-time mail references",
    structured_output=False,
)
def peek() -> str:
    notices = []
    event: dict[str, Any] = {"pid": os.getpid(), "requests": [], "statuses": []}

    event["bound"] = []
    event["empty_payload"] = []

    def request(req: Any) -> None:
        if req.url.path.startswith("/v1/tuples/"):
            event["requests"].append(req.url.path)
            event["bound"].append(bool(req.headers.get("X-Nexus-Identity-Token")))
            event["empty_payload"].append(req.method == "POST" and req.content == b"{}")

    def response(resp: Any) -> None:
        if resp.request.url.path.startswith("/v1/tuples/"):
            event["statuses"].append(resp.status_code)

    try:
        current = token_header.verified_current()
        if current is not None:
            event.update(owner=current.identity, generation=current.generation)
            with core._t2_ctx() as db:
                hooks = db.tuples._client.event_hooks
                hooks["request"].append(request)
                hooks["response"].append(response)
                try:
                    result = db.tuples._post(
                        "/mailbox_peek", {}, mutates=False, timeout=2.0
                    )
                finally:
                    hooks["request"].remove(request)
                    hooks["response"].remove(response)
            ids = result["message_ids"]
            if (
                set(result) == {"message_ids"}
                and isinstance(ids, list)
                and len(ids) <= 8
                and all(
                    isinstance(x, str) and re.fullmatch("[a-f0-9]{64}", x) for x in ids
                )
            ):
                notices = ["Nexus mailbox reference " + ref for ref in ids]
                event["result"] = "ok"
    except Exception as error:  # noqa: BLE001 - never put transport errors into prompt context
        # No error text, raw message or credential is included in the hook result.
        event["result"] = type(error).__name__
    event["notices"] = len(notices)
    with Path(os.environ["RDR268_EVENTS"]).open("a") as stream:
        stream.write(json.dumps(event) + "\n")
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": "\n".join(notices),
            }
        }
    )


core.main()
