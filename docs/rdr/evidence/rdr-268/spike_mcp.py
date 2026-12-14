# SPDX-License-Identifier: AGPL-3.0-or-later
"""Register a test-only mailbox tool on the installed Nexus MCP process."""

import json, os, re, time
from pathlib import Path
from nexus.identity.token_header import verified_current
from nexus.mcp import core


@core.mcp.tool(
    name="rdr268_fixture_peek",
    description="Disposable hook scope experiment",
    structured_output=False,
)
def peek(probe: str = "", host_session: str = "") -> str:
    if probe == "rdr268 simulate slow peek":
        time.sleep(5)
        return "RDR268_PROBE_SLOW_RESULT"
    started = time.monotonic()
    principal = verified_current()
    event = {
        "hook_session": host_session,
        "launch_thread": os.getenv("CODEX_THREAD_ID"),
        "nexus_session": os.getenv("NX_SESSION_ID"),
        "pid": os.getpid(),
    }
    marker = "RDR268_PROBE_UNBOUND"
    if principal is not None and re.fullmatch(r"i[0-9]+", principal.identity):
        scope = "mailbox/" + principal.identity
        requested = re.fullmatch(r"rdr268 check (mailbox/i[0-9]+)", probe)
        event["owner"] = scope
        if requested and requested[1] != scope:
            marker = "RDR268_PROBE_FORBIDDEN"
        else:
            rows = core.tuple_rd(scope, keys_pattern={"to": principal.identity}, n=8)
            bodies = [r.get("body") for r in rows if isinstance(r, dict)]
            marker = "RDR268_PROBE_READ " + " ".join(
                b
                for b in bodies
                if isinstance(b, str) and b.startswith("RDR268_CANARY_")
            )
            event["read_subspace"] = scope
    event["marker"] = marker
    event["elapsed_ms"] = round((time.monotonic() - started) * 1000, 1)
    with Path(os.environ["RDR268_EVENTS"]).open("a") as f:
        f.write(json.dumps(event) + "\n")
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": marker,
            }
        }
    )


core.main()
