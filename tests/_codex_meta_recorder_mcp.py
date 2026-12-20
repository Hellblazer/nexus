# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stdio MCP server for ``tests/_codex_guard_lab.py`` that writes the ``_meta`` of every ``tools/call`` it gets to ``$RECORDER_LOG``.

One tool, ``record``, read-only so Codex runs it without an approval prompt. Only the call's ``label`` argument and the keys ``threadId`` and ``sessionId`` are
written (one JSON line per call): the lab asks what Codex tells an MCP server about the thread a call comes from, for a parent, a
child, a child's child and a forked child (nexus-o5x5r). Newline-delimited JSON-RPC; no dependency beyond the standard library.
"""
from __future__ import annotations

import json
import os
import sys

TOOL = {"name": "record", "description": "Record the caller's thread.", "inputSchema": {"type": "object", "properties": {"label": {"type": "string"}}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}}


def _reply(msg_id: object, result: object) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}) + "\n")
    sys.stdout.flush()


def main() -> None:
    log = os.environ["RECORDER_LOG"]
    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        method, msg_id, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if method == "initialize":
            _reply(msg_id, {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                            "serverInfo": {"name": "recorder", "version": "0"}})
        elif method == "tools/list":
            _reply(msg_id, {"tools": [TOOL]})
        elif method == "tools/call":
            meta = params.get("_meta") or {}
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"label": (params.get("arguments") or {}).get("label"),
                                     **{k: meta.get(k) for k in ("threadId", "sessionId")}}) + "\n")
            _reply(msg_id, {"content": [{"type": "text", "text": "recorded"}], "isError": False})
        elif msg_id is not None:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": "no such method"}}) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
