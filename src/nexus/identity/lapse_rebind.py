# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""A holder's re-bind with no token: how a Claude process gets a fresh identity token after its own ran out.

The token lives an hour and the engine gives an expired one no grace, so a refresh needs a live token. A bind by the
process that already holds the identity does not: the engine reads the same host, pid and ``startedAt`` as the holder,
keeps the generation and answers a fresh token. The MCP server's lease calls this for a Claude-owned binding that
lapsed, and ``nx identity renew`` calls it by hand.

It only ever renews what the process still holds. An identity that was released, ended, taken over or moved to another
session raises :class:`NotHolder`, and nothing is bound in its place: a release clears the holder without bumping the
generation, so a blind ``start`` would take back a seat somebody freed on purpose. The next SessionStart decides.

The read that names the holder and the bind are two calls, so the bind compares too: a seat goes through
``resume-thread``, which compares the holder and the session index, and an ephemeral through
``bind-ephemeral-thread``, which compares the holder's session and the session index.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from nexus.identity.bind_client import IdentityApiError, evidence_body


@dataclass(frozen=True)
class HolderFacts:
    """The process asking: the engine reads host, pid and ``startedAt`` as one holder."""

    host: str | None
    pid: int
    started_at: int | None
    proc_start: str | None


class NotHolder(Exception):
    """The engine does not hold the identity for this process; the message says why."""


def _holds(holder: Mapping[str, Any], facts: HolderFacts) -> bool:
    if (holder.get("host"), holder.get("pid"), holder.get("started_at")) != (facts.host, facts.pid, facts.started_at):
        return False
    held_start = holder.get("proc_start")
    return not held_start or not facts.proc_start or held_start == facts.proc_start


def rebind_holder(client: Any, identity: str, generation: int, facts: HolderFacts, *,
                  client_version: str | None) -> dict[str, Any]:
    """Bind *identity* again as the process that holds it, sending no token; the answer is the identity view with a
    fresh ``identity_token`` at the same generation. :class:`NotHolder` when this process does not hold it. An engine
    that cannot be reached, or answers anything but a 404 or 409, raises as the client does."""
    try:
        view = client.show(identity)
    except IdentityApiError as exc:
        if exc.status == 404 and exc.code == "unknown_identity":
            raise NotHolder(f"the engine has no identity {identity}") from exc
        raise
    state, holder = view.get("state"), view.get("holder")
    if state not in ("live", "lapsed") or not isinstance(holder, Mapping):
        raise NotHolder(f"{identity} is {state}: no process holds it")
    if view.get("generation") != generation:
        raise NotHolder(f"{identity} is at generation {view.get('generation')}, not {generation}: another process took it over")
    if not _holds(holder, facts):
        raise NotHolder(f"{identity} is held by another process (pid {holder.get('pid')} on {holder.get('host')})")
    # the holder row's own values go back unchanged (session, pane, lease): a re-bind renews a token, nothing else
    evidence = evidence_body(session_id=holder.get("session_id"), host=holder.get("host"), pid=holder.get("pid"),
                             started_at=holder.get("started_at"), proc_start=holder.get("proc_start"),
                             pane=holder.get("pane"), lease=view.get("lease"), client_version=client_version)
    kind = view.get("kind")
    try:
        match kind:
            case "seat":
                return dict(client.resume_thread(identity, generation, holder, evidence))
            case "ephemeral":
                return dict(client.bind_ephemeral_thread(identity, "start", generation, evidence))
            case _:
                raise NotHolder(f"{identity} is {kind}: its dispatcher keeps its token, no process binds it again")
    except IdentityApiError as exc:
        if exc.status != 409:
            raise
        raise NotHolder(f"the engine would not bind {identity} again ({exc.code}: {exc.message})") from exc
