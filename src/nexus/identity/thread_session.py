# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""A Codex thread id as the session id its identity is indexed under, in a module a hook can import cheaply.

The MCP server (``nexus.mcp.thread_identity``) binds one identity per thread under this id, and the session hooks look it up under
the same id, so both must compute it the same way. ``nexus.mcp`` costs about half a second to import; this module imports nothing
of nexus.
"""
from __future__ import annotations

import re
import uuid

#: Fixed, so that a thread id maps to one session id across processes and releases.
NAMESPACE = uuid.UUID("5d0f3f0a-6c1e-5b53-9a61-0c0de7a1c0de")
THREAD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{5,127}")


def thread_session_id(thread_id: str) -> str:
    """The session id of a client thread: the same id in every process, a UUID as the identity index expects."""
    return str(uuid.uuid5(NAMESPACE, f"codex:{thread_id}"))
