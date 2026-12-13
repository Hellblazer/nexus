# SPDX-License-Identifier: AGPL-3.0-or-later
# /// script
# requires-python = ">=3.12"
# dependencies = ["packaging==26.3"]
# ///
"""Keep scratch separate from Claude and other Codex threads."""
import os
from pathlib import Path
import shutil
import subprocess
import uuid

from packaging.version import InvalidVersion, Version


def checked_server() -> str:
    """Check the CLI beside the selected MCP executable before enabling identity mail."""
    path = os.pathsep.join(d for d in os.get_exec_path() if d and Path(d).is_absolute() and Path(d) != Path.cwd())
    server = shutil.which("nx-mcp", path=path)
    if not server:
        raise SystemExit("Install or upgrade Nexus before starting the Codex plugin.")
    cli = Path(server).with_name("nx.exe" if os.name == "nt" else "nx")
    try:
        version = subprocess.check_output([str(cli), "--version"], text=True, timeout=5).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise SystemExit("Cannot check Nexus. Run nx upgrade and reconnect.") from exc
    prefix, _, reported = version.partition(", version ")
    try:
        installed = Version(reported)
    except InvalidVersion as exc:
        raise SystemExit("Cannot check Nexus. Run nx upgrade and reconnect.") from exc
    # Accept development and release candidates of newer releases, but not local builds of 8.7.1.
    if prefix != "nx" or Version(installed.base_version) <= Version("8.7.1"):
        raise SystemExit("This plugin needs Nexus session identities. Run nx upgrade and reconnect.")
    return server


if __name__ == "__main__":
    command = checked_server()
    # A parent lease takes precedence over NX_SESSION_ID in the MCP lifespan.
    os.environ.pop("NX_T1_SESSION", None)
    os.environ.pop("NX_T1_SESSION_ID", None)
    thread = os.getenv("CODEX_THREAD_ID")
    session = uuid.uuid5(uuid.NAMESPACE_URL, "codex:" + thread) if thread else uuid.uuid4()
    os.environ["NX_MCP_HOST"] = "codex"
    os.environ["NX_SESSION_ID"] = str(session)
    os.execv(command, [command])
