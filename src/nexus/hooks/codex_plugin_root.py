# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Where the installed Codex plugin is: the one lookup the Codex hook verbs share (nexus-e7rm4).

Codex starts a plugin hook with ``PLUGIN_ROOT`` (and ``CLAUDE_PLUGIN_ROOT``) set to the installed plugin's directory. A repository
cannot change it: the probe in T2 ``nexus/codex-hook-plugin-root-probe-2026-12-20`` planted both names in a trusted repository's
``.codex/config.toml`` (``[shell_environment_policy.set]`` and ``[env]``), ``.codex/.env`` and ``.env``, and the hook still received the
installed directory while the agent's own shell saw the planted one; ``tests/test_codex_git_guard_live.py`` repeats that on every run.
"""
from __future__ import annotations

import os
from pathlib import Path


def plugin_root() -> Path | None:
    """The installed plugin: Codex sets ``PLUGIN_ROOT`` (and ``CLAUDE_PLUGIN_ROOT``) in a plugin hook's environment.

    A value that is empty, blank or not an absolute path counts as unset and the next name is tried: a relative one would be read
    against the hook's working directory, which is the repository the agent works in (nexus-e7rm4 review)."""
    for name in ("PLUGIN_ROOT", "CLAUDE_PLUGIN_ROOT"):
        value = os.environ.get(name, "").strip()
        if value and Path(value).is_absolute():
            return Path(value)
    return None


__all__ = ["plugin_root"]
