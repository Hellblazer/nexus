# SPDX-License-Identifier: AGPL-3.0-or-later
"""What Claude Desktop hands the .mcpb launcher, derived from ``mcpb/manifest.json``.

The manifest maps each ``user_config`` setting to an environment variable through ``${user_config.<key>}``; Desktop
substitutes the setting's value (a boolean as ``true`` or ``false``, its default until the user changes it) before it
starts the launcher. A test that feeds this environment to the launcher exercises the whole chain, so a typo in the
variable name or the setting key leaves the setting without effect and the test fails.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_MANIFEST = Path(__file__).resolve().parent.parent / "mcpb" / "manifest.json"
_TEMPLATE = re.compile(r"\$\{user_config\.([^}]+)\}")


def desktop_environ(settings: dict[str, object] | None = None) -> dict[str, str]:
    """The ``mcp_config.env`` Desktop would pass with the user's ``settings`` over each setting's declared default.

    An unknown setting key raises ``KeyError``: a test naming a setting the manifest dropped fails loudly."""
    manifest = json.loads(_MANIFEST.read_text(encoding="utf-8"))
    declared = manifest["user_config"]
    values = {key: spec["default"] for key, spec in declared.items()}
    for key, value in (settings or {}).items():
        if key not in declared:
            raise KeyError(f"the manifest declares no user_config setting {key!r} (has {sorted(declared)})")
        values[key] = value

    def substitute(match: re.Match[str]) -> str:
        value = values[match.group(1)]
        return str(value).lower() if isinstance(value, bool) else str(value)

    return {name: _TEMPLATE.sub(substitute, template) for name, template in manifest["server"]["mcp_config"]["env"].items()}
