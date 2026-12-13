# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep scratch separate from Claude and other Codex threads."""
import os
import uuid

if __name__ == "__main__":
    # A parent lease takes precedence over NX_SESSION_ID in the MCP lifespan.
    os.environ.pop("NX_T1_SESSION", None)
    os.environ.pop("NX_T1_SESSION_ID", None)
    thread = os.getenv("CODEX_THREAD_ID")
    session = uuid.uuid5(uuid.NAMESPACE_URL, "codex:" + thread) if thread else uuid.uuid4()
    os.environ["NX_MCP_HOST"] = "codex"
    os.environ["NX_SESSION_ID"] = str(session)
    os.execvp("nx-mcp", ["nx-mcp"])
