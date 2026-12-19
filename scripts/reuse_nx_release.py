# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only eligibility check for reinstall-tool.sh --reuse-current."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

# Run with python3 -I, like the other checkout-only installer probes. The
# generation under inspection may be absent, stale or a development build.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/nexus/_install"))
import layout_core as layout  # noqa: E402

_COMMANDS: tuple[str, ...] = ("nx", "nx-hook", "nx-mcp", "nx-mcp-codex", "nx-mcp-catalog", "nx-session-end-launcher")


def reusable(generation: Path, version: str, extras: str) -> bool:
    """Require the same pinned registry install and working launch paths."""
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        return False
    tools = layout.tools_dir()
    if generation.parent != tools or not generation.name.startswith("gen-") or generation.is_symlink():
        return False
    if layout.current_generation() != generation:
        return False
    receipt = layout.read_receipt(generation)
    requested = sorted(set(filter(None, extras.split(","))))
    if (receipt.schema != layout.RECEIPT_SCHEMA or receipt.installer_schema != layout.INSTALLER_SCHEMA
            or receipt.source_kind != "registry" or receipt.source != "conexus"
            or receipt.version != version or receipt.extras != requested
            or receipt.spec != layout.build_spec("conexus", requested, version)
            or not re.fullmatch(r"3\.12(?:\.[0-9]+)?", receipt.python) or receipt.constraints != layout.CONSTRAINTS_APPLIED):
        return False
    optional = [name for name in layout.DEPENDENCY_SCRIPTS if (generation / "bin" / name).exists()]
    for name in (*_COMMANDS, *optional):
        launcher = generation / "bin" / name
        shim = layout.bin_dir() / name
        if not launcher.is_file() or not os.access(launcher, os.X_OK):
            return False
        if not shim.is_file() or not os.access(shim, os.X_OK):
            return False
        if shim.read_bytes() != layout.render_shim(name, tools=tools).encode():
            return False
    result = subprocess.run([str(generation / "bin/nx"), "--version"], capture_output=True, timeout=15, check=False)
    return (result.returncode == 0 and result.stdout.strip() == f"nx, version {version}".encode()
            and layout.current_generation() == generation)


if __name__ == "__main__":
    try:
        match = reusable(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
    except (OSError, layout.LayoutError, subprocess.TimeoutExpired) as exc:
        sys.stderr.write(f"Cannot verify current installation: {exc}\n")
        match = False
    sys.stdout.write("yes\n" if match else "no\n")
