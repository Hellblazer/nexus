# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one-line message for an engine identity-fence refusal of a memory write (GH #1686).

The engine fences the ``threads`` board entries to the identity that owns them (``IdentityFence``): a write is refused
with a status and a body ``{"error": <code>, "message": <why>, ...}``. The storage service is healthy when it says so, so
the CLI's "Check the storage service: nx doctor" and the MCP tool's bare ``HTTP 403: not_owner`` both mislead. This module
reads such a response (a ``httpx.HTTPStatusError`` the HTTP store raised) and says what happened. The CLI (``t2_handle``) and
the MCP ``memory_put`` share it, so the two cannot drift. Client side only: it reads what the engine already sends.

``not_owner`` does not say which check failed. ``/v1/memory/put`` checks the NEW title (its stored row, or the ``identity:``
line of its content when the title is new) and then, for a replacing put, the row it replaces; the 403 names the owner, not
the entry. So the message names every entry the request carried (the title, and the replaced one when there is one) and
never claims which of them is the owner's.
"""
from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import httpx

__all__ = ["identity_refusal"]

#: Engine refusal codes a memory write can meet from the identity fence, each answered with a plain reason.
_FENCE_CODES = frozenset({"not_owner", "identity_token_required", "identity_line_immutable", "generation_superseded", "identity_not_held"})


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
        name = "this entry"
    elif entry[2]:
        name = f"{entry[0]}/{entry[1]} or the entry it replaces ({entry[2]})"
    else:
        name = f"{entry[0]}/{entry[1]}"
    if code == "not_owner":
        owner = body.get("identity")
        fenced = f"is fenced to identity {owner}" if owner else "is fenced to another identity"
        caller = body.get("token_identity")
        return f"refused: {name} {fenced}; only its holder can write it" + (f" (this session is {caller})" if caller else "")
    reason = str(body.get("message") or code).strip()
    if code == "identity_token_required":   # an expired token reads as none: the person can get a fresh one
        reason += " (run `! nx identity renew` in the session to get a fresh token)"
    return f"refused: {name}: {reason}"
