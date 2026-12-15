# SPDX-License-Identifier: AGPL-3.0-or-later
"""A verb that prints one line, for the ``nx-hook --codex`` seam tests."""
from __future__ import annotations

from nexus._hook_runtime._io import HookResult


def run(payload: dict | None) -> HookResult:
    return HookResult(stdout="{}")
