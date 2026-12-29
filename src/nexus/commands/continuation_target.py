# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where `nx command-context continuation` tells a session to write its handoff (nexus-7t5q1).

``<nexus config>/continuations/<identity id>/<nonce>.md``, never a temp directory, with the header and last line a
restart's start check reads (:mod:`nexus.identity.continuation`). With no identity the file goes under a directory named
for the session. Continuation files over 7 days old are removed when a new one is named.

In a cloud session (``CLAUDE_CODE_REMOTE``) that file is on one container's disk, where no other session can read it. So
when the memory service is one another session can reach, the block also names a copy in T2 memory, which expires from
reads after 7 days if nothing reads it (a read extends that; an expired row is hidden, not deleted). When the service is
inside the container, or none is configured, the block says that no copy is possible and asks for the whole handoff in
the chat response.
"""
from __future__ import annotations

import shlex
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import structlog

from nexus import config
from nexus.db.service_endpoint import is_loopback_host, resolve_service_endpoint
from nexus.identity import continuation, token_header
from nexus.session import resolve_explicit_session_id
from nexus.util.cloud_session import is_cloud_session

_log = structlog.get_logger(__name__)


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


def _service_is_shared() -> bool:
    """Whether another session can reach the memory service: a configured service URL resolves and it is not this
    machine. With no service URL the only service is the local one the lease names, which no other session reaches, so
    the lease is never read here."""
    from nexus.config import get_service_url  # noqa: PLC0415 — deferred, as resolve_service_endpoint does

    if not get_service_url():
        return False
    try:
        host = urlsplit(resolve_service_endpoint()[0]).hostname
    except Exception as exc:  # noqa: BLE001 — no resolvable service is an answer here, never a failed preamble
        _log.debug("continuation_no_shared_service", error_type=type(exc).__name__)
        return False
    return bool(host) and not is_loopback_host(host)


def _cloud_copy_lines(path: Path, nonce: str, repo: str) -> tuple[str, ...]:
    """The commands that store the handoff in T2 memory and read it back; in a cloud session with no shared service, the
    statement that there is no copy; outside a cloud session, nothing."""
    if not is_cloud_session():
        return ()
    if not _service_is_shared():
        return (
            "",
            "**No cloud copy**",
            "",
            "This is a cloud session with no Nexus service another session can reach: the target file and anything stored",
            "from here stay on this container. Store no copy. Say so in the chat response and print the whole handoff there.",
        )
    title = f"continuation-{time.strftime('%Y-%m-%d', time.gmtime())}-{nonce[:8]}"
    project = shlex.quote(f"{repo}_active")
    days = int(continuation.KEEP_S // (24 * 3600))
    return (
        "",
        "**Cloud copy**",
        "",
        "This is a cloud session: no other session can read the target file. After writing it, store a copy "
        f"(unread, it expires from reads after {days} days):",
        "",
        f"    nx memory put - --title {title} --project {project} --ttl {days}d < {shlex.quote(str(path))}",
        "",
        "The next session reads it with this. Give the user this command, not `cat <Target file>`, once the copy is stored:",
        "",
        f"    nx memory get --project {project} --title {title}",
    )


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
        f"After writing it, run `chmod 600 {shlex.quote(str(path))}`.",
        *_cloud_copy_lines(path, nonce, Path.cwd().name),
    )
    return Target(path=path, lines=lines)
