# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The ``codex-compact`` hook verb: PreCompact writes this thread's checkpoint (RDR-268 Step 7, nexus-c6t9v.2.11).

Codex gives PreCompact and PostCompact no way to carry context, so there is nothing to print: the SessionStart that Codex runs
on the first turn after the compaction reads the checkpoint back (:mod:`nexus.hooks.codex_session_start`). The verb is named for
PreCompact only; a PostCompact registration would add nothing and is not made. It prints nothing and never fails.
"""
from __future__ import annotations

from nexus._hook_runtime._io import HookResult


def run(payload: dict | None) -> HookResult:
    from nexus.hooks import codex_checkpoint  # noqa: PLC0415 -- the checkpoint module reads config; keep it off the import path of other verbs

    if isinstance(payload, dict):
        codex_checkpoint.write(payload)
    return HookResult(stdout=None)
