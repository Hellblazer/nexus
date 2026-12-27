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

The read that names the holder and the bind are two calls, so the bind compares too. A seat goes through
``resume-thread``, which compares the generation, the holder (session and process) and the session index. An ephemeral
goes through ``bind-ephemeral-thread``, which compares the generation, the holder's session id and the session index:
not the holder's process, and an ephemeral released since the read is admitted and bound at the next generation, so a
caller writes no token from an answer at another generation than the one it asked for.

Both routes need the session index to name the identity. A second Claude process that resumes the same session id moves
the index to the ephemeral identity it gets, and the holder is then refused ``409 binding_changed`` although it still
holds the identity (RDR-253, a known limit).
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
    """The engine does not hold the identity for this process; the message says why. ``kind`` and ``name`` are the
    identity's (None for one the engine has no record of), ``state`` its state as read, and ``code`` the engine's 409
    when it refused the bind itself. ``binding_changed`` there means the read found this process the holder at this
    generation, so it is the session index that names another identity."""

    def __init__(self, message: str, *, kind: str | None = None, name: str | None = None, state: str | None = None,
                 code: str | None = None) -> None:
        super().__init__(message)
        self.kind, self.name, self.state, self.code = kind, name, state, code


def identity_label(identity: str, kind: object, name: object) -> str:
    """*identity* as a person reads it: ``seat alpha (i3)``, ``ephemeral identity i5``, else the id alone."""
    match kind:
        case "seat":
            return f"seat {name} ({identity})" if name else f"seat {identity}"
        case "ephemeral":
            return f"ephemeral identity {identity}"
        case _:
            return identity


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
    state, holder, kind = view.get("state"), view.get("holder"), view.get("kind")
    what = identity_label(identity, kind, view.get("name"))
    seen: dict[str, Any] = {"kind": kind, "name": view.get("name"), "state": state}
    if state not in ("live", "lapsed") or not isinstance(holder, Mapping):
        raise NotHolder(f"{what} is {state}: no process holds it", **seen)
    if view.get("generation") != generation:
        raise NotHolder(f"{what} is at generation {view.get('generation')}, not {generation}: another process took it over",
                        **seen)
    if not _holds(holder, facts):
        raise NotHolder(f"{what} is held by another process (pid {holder.get('pid')} on {holder.get('host')})", **seen)
    # the holder row's own values go back unchanged (session, pane, lease): a re-bind renews a token, nothing else
    evidence = evidence_body(session_id=holder.get("session_id"), host=holder.get("host"), pid=holder.get("pid"),
                             started_at=holder.get("started_at"), proc_start=holder.get("proc_start"),
                             pane=holder.get("pane"), lease=view.get("lease"), client_version=client_version)
    try:
        match kind:
            case "seat":
                return dict(client.resume_thread(identity, generation, holder, evidence))
            case "ephemeral":
                return dict(client.bind_ephemeral_thread(identity, "start", generation, evidence))
            case _:
                raise NotHolder(f"{what} is {kind}: it lasts only its dispatch, no process binds it again", **seen)
    except IdentityApiError as exc:
        if exc.status != 409:
            raise
        raise NotHolder(f"the engine would not bind {what} again ({exc.code}: {exc.message})", code=exc.code, **seen) from exc
