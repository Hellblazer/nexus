# SPDX-License-Identifier: AGPL-3.0-or-later
"""Argument-free MCP hook for the continuity run, in a disposable Codex profile only.

Same read as combined_mcp.py. Each notice also carries a per-invocation
delivery tag, so the driver can tell a reference this prompt's hook returned
from one the model saw only through inherited thread history.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from nexus.identity import token_header
from nexus.mcp import core

if urlparse(os.environ["NX_SERVICE_URL"]).hostname != "127.0.0.1":
    raise SystemExit("Expected the loopback engine fixture")
# Route classification for this MCP process only, as in combined_mcp.py.
token_header._MAILBOX_CLAIMS = token_header._MAILBOX_CLAIMS | {"mailbox_peek"}


@core.mcp.tool(
    name="mailbox_peek",
    description="Test prompt-time mail references",
    structured_output=False,
)
def peek() -> str:
    tag = uuid.uuid4().hex[:12]
    notices: list[str] = []
    event: dict[str, Any] = {
        "pid": os.getpid(),
        "tag": tag,
        "started": time.time(),
        "requests": [],
        "statuses": [],
        "ids": [],
    }

    def request(req: Any) -> None:
        if req.url.path.startswith("/v1/tuples/"):
            event["requests"].append(req.url.path)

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
                event["ids"] = ids
                notices = [
                    f"Nexus mailbox reference {ref} delivery {tag}" for ref in ids
                ]
                event["result"] = "ok"
    except Exception as error:  # noqa: BLE001 - never put transport errors into prompt context
        event["result"] = type(error).__name__
    event["notices"] = len(notices)
    event["finished"] = time.time()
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
