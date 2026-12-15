# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx-mcp-codex``: the command a Codex package starts for the nexus server (RDR-268, nexus-hxa24).

It is ``nx-mcp`` with the Codex host chosen. ``NX_MCP_HOST`` has to be final before ``nexus.mcp`` is imported,
because the tool profile is applied when ``nexus.mcp.core`` loads, and importing any module of the ``nexus.mcp`` package
loads it. That is why this module sits beside the package and not in it. Identity is not set here: Codex sends the thread id in
``_meta.threadId`` on every call and the server binds from it (``nexus.mcp.thread_identity``), so a session id from
this environment would only mint a spare identity. The variables that name another host's session are cleared for
the same reason.

The entry point is also the capability check. A wheel older than the Codex support has no ``nx-mcp-codex``, so
the plugin's server cannot start on it, and no version number has to be compared.
"""
from __future__ import annotations

import os

#: Variables that tie a server to one session of another host; the thread binds its own.
_SESSION_VARIABLES: tuple[str, ...] = ("NX_SESSION_ID", "NX_T1_SESSION", "NX_T1_SESSION_ID")


def main() -> None:
    os.environ["NX_MCP_HOST"] = "codex"
    for name in _SESSION_VARIABLES:
        os.environ.pop(name, None)
    from nexus.mcp.core import main as serve  # noqa: PLC0415 — after the environment: the tool profile is chosen at import

    serve()
