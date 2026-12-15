# SPDX-License-Identifier: AGPL-3.0-or-later
"""The project a Codex thread works in (RDR-268, nexus-hxa24).

``nx-mcp`` reads the project from its own working directory (``nexus.plans.active_project``: the saved-plan project of
``nx_answer``, the primary-checkout alias). Claude Code starts it in the session's project directory. Codex starts a plugin
server in the plugin's directory (``cwd`` of an Agent Plugin's ``mcp.json`` is ``${PLUGIN_ROOT}`` by default) and a
user-configured one wherever it likes, so the directory says nothing about the thread's project.

What Codex sends, as of rust-v0.177.4 (``codex-rs/core/src/mcp_tool_call.rs``, ``turn_metadata.rs``):

* no ``roots`` capability: ``initialize`` advertises elicitation, an experimental network-policy flag and extensions only
  (``codex-mcp/src/rmcp_client.rs``), so ``roots/list`` is not available and is not asked;
* on every ``tools/call``, ``_meta["x-codex-turn-metadata"]["workspaces"]``: a map keyed by the absolute path of the git
  repository root that holds the thread's working directory. It is collected in the background, so the first calls of a
  thread can carry it empty, and a thread outside a git repository never carries it.

:func:`install` reads that key on each call and keeps the last root seen for each thread, so a call that arrives before the
collection finished is still resolved. With no root known the answer is the process's working directory, as before.
"""
from __future__ import annotations

import contextvars
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from nexus.mcp import codex_profile, thread_identity

TURN_METADATA_KEY = "x-codex-turn-metadata"
WORKSPACES_KEY = "workspaces"
MAX_THREADS = 64

_ROOT: contextvars.ContextVar[Path | None] = contextvars.ContextVar("nx_mcp_client_workspace", default=None)
_LAST: OrderedDict[str, Path] = OrderedDict()
_LAST_LOCK = threading.Lock()


def workspace_of(params: Any) -> Path | None:
    """The repository root named by a ``tools/call``'s turn metadata: an absolute path of a directory that exists here,
    else None. With several roots the first in sort order (Codex sends the one holding the thread's directory)."""
    meta = params.get("_meta") if isinstance(params, Mapping) else None
    turn = meta.get(TURN_METADATA_KEY) if isinstance(meta, Mapping) else None
    workspaces = turn.get(WORKSPACES_KEY) if isinstance(turn, Mapping) else None
    if not isinstance(workspaces, Mapping):
        return None
    for key in sorted(k for k in workspaces if isinstance(k, str) and k):
        if os.path.isabs(key) and os.path.isdir(key):
            return Path(key)
    return None


def current_root() -> Path | None:
    """The workspace root of the call being served, else None."""
    return _ROOT.get()


def project_dir() -> Path:
    """The directory the call's project is read from: the thread's workspace root under Codex, else the working directory."""
    return _ROOT.get() or Path.cwd()


def _remember(thread_id: str | None, found: Path | None) -> Path | None:
    """*found*, or the last root seen for *thread_id* when this call carried none; records *found*."""
    if thread_id is None:
        return found
    with _LAST_LOCK:
        if found is not None:
            _LAST[thread_id] = found
            _LAST.move_to_end(thread_id)
            while len(_LAST) > MAX_THREADS:
                _LAST.popitem(last=False)
            return found
        return _LAST.get(thread_id)


async def _scoped_call(ctx: Any, call_next: Callable[[Any], Any]) -> Any:
    root = _remember(thread_identity.thread_of(ctx.params), workspace_of(ctx.params))
    token = _ROOT.set(root)
    try:
        return await call_next(ctx)
    finally:
        _ROOT.reset(token)


def install(server: Any) -> None:
    """Serve *server*'s tool calls with the workspace root of their thread: one middleware entry."""

    async def _client_workspace(ctx: Any, call_next: Any) -> Any:
        if ctx.method != "tools/call":
            return await call_next(ctx)
        return await _scoped_call(ctx, call_next)

    server.middleware.append(_client_workspace)


def install_if_codex(server: Any) -> bool:
    """:func:`install` under ``NX_MCP_HOST=codex``; True when installed."""
    if not codex_profile.is_codex_host():
        return False
    install(server)
    return True
