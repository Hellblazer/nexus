# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one-line message for an engine identity-fence refusal of a write (GH #1686), and the one wording of the
way out of a lapsed identity token (:data:`RENEW_HINT`).

The engine fences the ``threads`` board entries to the identity that owns them (``IdentityFence``): a write is refused
with a status and a body ``{"error": <code>, "message": <why>, ...}``. The storage service is healthy when it says so, so
the CLI's "Check the storage service: nx doctor" and the MCP tool's bare ``HTTP 403: not_owner`` both mislead. This module
reads such a response (a ``httpx.HTTPStatusError`` the HTTP store raised) and says what happened. The CLI (``t2_handle``) and
the MCP ``memory_put`` share it, so the two cannot drift. Client side only: it reads what the engine already sends.

``not_owner`` does not say which check failed. ``/v1/memory/put`` checks the NEW title (its stored row, or the ``identity:``
line of its content when the title is new) and then, for a replacing put, the row it replaces; the 403 names the owner, not
the entry. So the message names every entry the request carried (the title, and the replaced one when there is one) and
never claims which of them is the owner's.

A token that lapsed reaches a person two ways: the engine answers ``403 identity_token_required``
(:func:`with_renew_hint`), or the client finds no token it may send and says the process holds no identity
(:func:`lapsed_reason`). Both name ``nx identity renew``.
"""
from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

from nexus.identity import token_contract

if TYPE_CHECKING:
    import httpx

    from nexus.identity.bind_client import IdentityApiError

__all__ = ["RENEW_HINT", "engine_said", "identity_refusal", "lapsed_reason", "with_renew_hint"]

#: What gets a session whose identity token lapsed a fresh one.
RENEW_HINT = "run `! nx identity renew` in the session to get a fresh token"

#: Engine refusal codes a memory write can meet from the identity fence, each answered with a plain reason.
_FENCE_CODES = frozenset({"not_owner", "identity_token_required", "identity_line_immutable", "generation_superseded", "identity_not_held"})


def _tuple_target(request: "httpx.Request") -> str | None:
    """What a refused tuple request named: its subspace (a claim), else ``this claim`` (an ack, nack, renew or release,
    which carry a claim id only). ``None`` for any other route."""
    if not request.url.path.startswith("/v1/tuples/"):
        return None
    try:
        body = json.loads(request.content or b"null")
    except Exception:  # noqa: BLE001 — as in :func:`_request_entry`
        body = None
    subspace = body.get("subspace") if isinstance(body, dict) else None
    return str(subspace) if subspace else "this claim"


def _request_entry(request: "httpx.Request") -> tuple[str, str, str] | None:
    """``(project, title, replaces)`` the refused request named, from its JSON body (put, put_replacing, import) or its
    query string (delete by project and title); ``replaces`` is ``""`` when none. ``None`` when it named no entry (an
    id-keyed route, a merge, a batch)."""
    project = title = replaces = None
    try:
        body = json.loads(request.content or b"null")
    except Exception:  # noqa: BLE001 — a non-JSON body, or httpx's RequestNotRead for a streamed one, names no entry
        body = None
    if isinstance(body, dict):
        project, title, replaces = body.get("project"), body.get("title"), body.get("replaces")
    if not (project and title):
        project, title = request.url.params.get("project"), request.url.params.get("title")
    return (str(project), str(title), str(replaces or "")) if project and title else None


def _renew_can_help() -> bool:
    """Whether ``nx identity renew`` can get this process a token: it runs under a Claude process. False for a delegated
    child (``NX_IDENTITY_TOKEN``), which renew refuses, and for a Codex server (``NX_MCP_HOST``), a Codex shell or a
    plain shell, which have no Claude ancestor for renew to act for."""
    if os.environ.get("NX_IDENTITY_TOKEN", "").strip():
        return False
    try:
        from nexus.identity import token_header  # noqa: PLC0415 — deferred: leaf import cost

        return token_header.has_claude_ancestor()
    except Exception:  # noqa: BLE001 — the hint never fails the refusal it follows
        return False


def with_renew_hint(message: str, code: object) -> str:
    """*message*, with :data:`RENEW_HINT` after it when *code* is the engine's ``identity_token_required``."""
    if code == token_contract.TOKEN_REQUIRED_CODE and _renew_can_help():
        return f"{message} ({RENEW_HINT})"
    return message


def engine_said(exc: "IdentityApiError") -> str:
    """The ``code: message`` line of an engine refusal, with the hint when it wants a token."""
    return with_renew_hint(f"{exc.code or exc.status}: {exc.message}", exc.code)


def lapsed_reason() -> str | None:
    """Why this process reads as holding no identity, when that is a token that ran out: its token file still names the
    identity. None when the file holds a token that may be sent, holds none, or there is no file."""
    if not _renew_can_help():
        return None
    try:
        from nexus.identity import token_header  # noqa: PLC0415 — deferred: leaf import cost

        record = token_header.recorded()
        if record is None or not record.token or token_contract.usable(record.token, record.expires_at):
            return None
    except Exception:  # noqa: BLE001 — the reason never fails the refusal it words
        return None
    return f"the identity token of {record.identity} has expired ({RENEW_HINT})"


def identity_refusal(exc: "httpx.HTTPStatusError") -> str | None:
    """The one-line message for an identity-fence refusal, else ``None`` (the caller keeps its generic handling).

    ``not_owner`` (403): ``refused: threads/x is fenced to identity i12; only its holder can write it (this session is i5)``,
    or ``refused: threads/x or the entry it replaces (old) is fenced to ...`` for a put that replaces. ``fenced to`` is true
    whether the title is already i12's or a new title whose content names i12. Without an owner in the body it says
    ``another identity``. The other fence codes carry the engine's own reason after the entry's name, and
    ``identity_token_required`` names ``nx identity renew`` after it."""
    response = exc.response
    try:
        body = response.json()
    except ValueError:
        return None
    code = body.get("error") if isinstance(body, dict) else None
    if code not in _FENCE_CODES or response.status_code not in (403, 409):
        return None
    entry = _request_entry(exc.request)
    if entry is None:
        name = _tuple_target(exc.request) or "this entry"
    elif entry[2]:
        name = f"{entry[0]}/{entry[1]} or the entry it replaces ({entry[2]})"
    else:
        name = f"{entry[0]}/{entry[1]}"
    if code == "not_owner":
        owner = body.get("identity")
        fenced = f"is fenced to identity {owner}" if owner else "is fenced to another identity"
        caller = body.get("token_identity")
        return f"refused: {name} {fenced}; only its holder can write it" + (f" (this session is {caller})" if caller else "")
    return f"refused: {name}: {with_renew_hint(str(body.get('message') or code).strip(), code)}"
