# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where `nx command-context continuation` tells a session to write its handoff (nexus-7t5q1).

``<nexus config>/continuations/<identity id>/<nonce>.md``, never a temp directory, with the header and last line a
restart's start check reads (:mod:`nexus.identity.continuation`). With no identity the file goes under a directory named
for the session. Continuation files over 7 days old are removed when a new one is named.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from nexus import config
from nexus.identity import continuation, token_header
from nexus.session import resolve_explicit_session_id


@dataclass(frozen=True)
class Target:
    """The handoff's path and the block that tells the session how to write it."""

    path: Path
    lines: tuple[str, ...]


def _owner() -> tuple[str, int]:
    """(directory name, generation) for this process: its identity, else its session, else ``unbound``."""
    record = token_header.recorded()
    if record is not None:
        return record.identity, record.generation
    try:
        return continuation.safe_name(f"session-{(resolve_explicit_session_id() or '')[:8]}".rstrip("-")), 0
    except ValueError:
        return "unbound", 0


def _requested_target(path: Path) -> Target:
    """The file a restart request named. The request carries its header and last line, so none are printed here: two
    sets would name two nonces."""
    root = continuation.continuations_root(config.nexus_config_dir())
    if path.parent.parent == root:
        try:
            continuation.ensure_dir(path.parent)
        except OSError:
            pass
    return Target(path=path, lines=(
        "### Continuation file",
        "",
        "The restart request names this file and gives its header and its last line: use those exactly.",
    ))


def continuation_target(requested: Path | None = None) -> Target:
    """Name a new handoff file for this session, or the one a restart *requested*. Never fails over housekeeping: a
    prune or mkdir that cannot run is left to the write itself to report."""
    if requested is not None:
        return _requested_target(requested)
    owner, generation = _owner()
    if owner == "session":
        owner = "unbound"
    root = continuation.continuations_root(config.nexus_config_dir())
    nonce = continuation.new_nonce()
    path = continuation.continuation_path(root, owner, nonce)
    try:
        continuation.prune(root, now=time.time())
        continuation.ensure_dir(path.parent)
    except OSError:
        pass
    header = continuation.header_lines(owner, generation, nonce, time.time() + continuation.REBOOT_TTL_S)
    lines = (
        "### Continuation file",
        "",
        "The handoff starts with these four lines exactly:",
        "",
        *(f"    {line}" for line in header),
        "",
        f"Its last line is exactly `{continuation.completion_line(owner, nonce)}`.",
        f"After writing it, run `chmod 600 {path}`.",
    )
    return Target(path=path, lines=lines)
