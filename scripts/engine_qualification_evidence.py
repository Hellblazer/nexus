# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-qouqu.1.12, RDR-272; scripts/engine_qualification.py
# class: U
"""Check what the files behind a qualification record say (RDR-272)."""
from __future__ import annotations

import json
from pathlib import Path

from engine_qualification import require


def verify(manifest_path: Path, root: Path) -> dict[str, object]:
    """Presence only: what the release checker looks at today."""
    manifest = json.loads(manifest_path.read_bytes())
    for row in manifest.get("linux-arm64", {}).values():
        for area in ("database", "modules", "recovery", "service", "indexes", "search"):
            ref = row.get("evidence", {}).get(area)
            require(isinstance(ref, str) and bool(ref.strip()), f"missing {area} evidence")
    return {}
