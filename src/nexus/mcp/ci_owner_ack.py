# SPDX-License-Identifier: AGPL-3.0-or-later
"""``ci_owner_ack``: a Codex thread acknowledges, on the CI board, the red the engine named it the owner of (nexus-gpuil).

When a claimed push goes red the engine mails its owner one notice, and the owner's thread is woken to read it. Finishing that mail
(``tuple_ack``) does not acknowledge the red, and the wake turn may call no tool but the mailbox tools, so the red sat until the
20-minute hand-off. This tool is the one board write the wake turn may make: the ack of the red, and nothing else (no push, no disclaim,
no other subspace, no other row kind).

It trusts the board and not the mail. It never reads a mailbox: the notice's text is how the turn learns the base, the sha and the nonce,
and the tool checks all three against the newest owner row the engine wrote on ``board/ci/<base>--owner`` (``nexus.ci_reds.split``: the
last red, not cleared, its last row). It posts ``{kind: ack, sha}`` with that nonce only when

* the red is open and its newest row is not an escalation, and names the caller's identity as ``owner``;
* ``sha`` is that row's tip;
* ``nonce`` is ``ack-<sha[:12]>-<base 36 of the row's episode_at in whole milliseconds>``, the nonce ``OwnerNotice`` names.

The episode check is this tool's, not the engine's. The engine counts an ack whose kind is ack, whose sha is one of the red's tips and
whose sender session maps to the owner; it reads neither the nonce nor the episode (``OwnerDecision`` ``schedule``), so an ack of a stale
episode would count, and a fresh nonce would add a row and move the stall clock later. The same nonce again is the same board row (the
template's id is keys + nonce), so a repeat call adds no row. After the write the tool reads its row back and says whether the row's
sender stamp maps to the owner, as ``ci_push_claim`` does for its claim.

Is the owner row one a client cannot have forged? The finding, from the engine's code and not a proof of anything. A row counts here only
when ``dims.from`` is ``engine`` and it has no sender-session stamp (``nexus.ci_reds._is_state``, the engine's own ``isState``). The
engine writes those rows through its repository (``OwnerStamper.post``). Every client write path refuses ``from=engine`` on a
``board/ci/<topic>`` subspace, whatever the credential's scope, a tenant token with no minted session included: ``TupleHandler.handleOut``
and the reply of ``handleAck`` call ``BoardCiGuard.reservedDimRefusal`` (403 ``reserved_dim``), and ``/out`` and ``/ack`` are the only
tuple routes that write a row. So a client holding only a tenant token cannot make a row this tool accepts as the engine's. What this
does not establish: the guard is the engine route's, so an engine older than the one that added it (nexus-igea9) does not refuse it; a
caller with access to the engine process or its database can write anything; and nothing in the row signs it, so the check is "the
engine's route would have refused this client", not a signature. A client can still write ``kind=owner``, ``clear`` and ``ack`` rows with
another ``from``; the tool ignores them. A notice in the mailbox proves nothing: mailbox ``from`` is free text, which is why the tool does
not read mail.

Refused, with a short reason and nothing written: no Codex thread, a delegated agent's thread, no bound identity, a base, sha or nonce
of the wrong shape, no open red, a red with no owner or already escalated, another owner, a sha that is not the newest row's tip, and a
nonce that is not the newest row's episode. Only registered under ``NX_MCP_HOST=codex`` (:func:`register_if_codex`).
"""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import structlog
from pydantic import Field

from nexus import ci_reds
from nexus.mcp.ci_push_claim import Deps, _T2Store, default_deps

_log = structlog.get_logger(__name__)

TOOL_NAME = "ci_owner_ack"
#: Rows of the owner subspace one call reads, newest first (the push claim's own figure).
READ_ROWS = 300

_BASE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_NONCE = re.compile(r"ack-[0-9a-f]{1,12}-[0-9a-z]{1,13}")
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MILLISECOND = timedelta(milliseconds=1)


class _OwnerStore(_T2Store):
    """The push claim's store, its write logged under this tool's name."""

    op = TOOL_NAME


def _default_deps() -> Deps:
    deps = default_deps()
    deps.store = _OwnerStore
    return deps


class Refused(Exception):
    """An ack the tool declines to write; its text is the whole answer."""


def _base36(n: int) -> str:
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = _DIGITS[r] + out
    return out or "0"


def episode_nonce(sha: str, episode_at: str | None) -> str | None:
    """The ack nonce ``OwnerNotice`` names for a red tip and an owner row's ``episode_at``: ``ack-<sha[:12]>-<base 36 of the
    episode in whole milliseconds since the epoch>``. None when the episode is not a readable instant."""
    at = ci_reds.instant(episode_at)
    if at is None:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return f"ack-{sha[:12]}-{_base36((at - _EPOCH) // _MILLISECOND)}"


def _open_red_row(store: Any, owner_sub: str, base: str) -> tuple[Any, dict[str, Any]] | None:
    """The newest row of the open red on *owner_sub* with its body, else None: the engine's rows only (``ci_reds.split``)."""
    reds, _ = ci_reds.split(list(store.rd(owner_sub, {"topic": f"{base}--owner"}, n=READ_ROWS, order="desc")))
    if not reds or reds[-1].cleared is not None:
        return None
    _at, row, body = reds[-1].rows[-1]
    return row, body


def _ack(base: str, sha: str, nonce: str, deps: Deps) -> str:
    if deps.thread() is None:
        raise Refused("this is not a Codex thread's call: there is no thread to ack as")
    if deps.is_child():
        raise Refused("this call comes from a delegated agent's thread. Only the thread the user talks to acks a red")
    identity = deps.identity()
    if not identity:
        held = deps.held_by()
        raise Refused("this thread holds no identity, so the engine cannot count its ack"
                      + (f" (its identity is held by {held}; it is taken up here when that process ends)" if held else ""))
    base, sha, nonce = base.strip(), sha.strip().lower(), nonce.strip().lower()
    if not _BASE.fullmatch(base) or "--" in base:
        raise Refused("base is the CI board's topic of the branch, as the notice's tuple_out line names it")
    if not _SHA.fullmatch(sha):
        raise Refused("sha is the red's tip, 40 hex digits, as the notice names it")
    if not _NONCE.fullmatch(nonce):
        raise Refused("nonce is the notice's ack nonce, ack-<sha12>-<episode>")
    store = deps.store()
    owner_sub, topic = f"board/ci/{base}--owner", f"{base}--owner"
    found = _open_red_row(store, owner_sub, base)
    if found is None:
        raise Refused(f"there is no open red on {base}: nothing to acknowledge")
    row, body = found
    owner = body.get("owner")
    if body.get("reason") == "escalated":
        raise Refused(f"the red on {base} was escalated: it is no longer waiting for an ack from you")
    if not isinstance(owner, str) or not owner:
        raise Refused(f"the red on {base} has no owner")
    if owner != identity:
        raise Refused(f"the red on {base} is owned by {owner}, not by you ({identity})")
    tip = str((row.dims or {}).get("sha") or "").lower()
    if sha != tip:
        raise Refused(f"{sha[:7]} is not the current tip of the red on {base} ({tip[:7]}): the red has moved on, or the notice is old")
    if nonce != episode_nonce(tip, body.get("episode_at")):
        raise Refused(f"that nonce is not the ack nonce of the red's current episode on {base}: the red has been handed on or raised "
                      "again since that notice, or it was not the engine's")
    row_id = store.out(owner_sub, {"topic": topic}, {"kind": "ack", "sha": tip, "from": identity}, None, nonce=nonce)
    return _report(store, deps.resolver(), owner_sub, base, tip, identity, str(row_id))


def _report(store: Any, resolver: ci_reds.AckResolver, owner_sub: str, base: str, sha: str, identity: str, row_id: str) -> str:
    """What the write did, from a second read: whether the row's sender stamp maps to the owner, which is what the engine counts."""
    head = f"{sha[:12]} on {base}: row {row_id[:12]}"
    rows = store.rd(owner_sub, {"topic": f"{base}--owner"}, n=READ_ROWS, order="desc")
    mine = next((r for r in rows if str(getattr(r, "id", "")) == row_id), None)
    if mine is None:
        return f"ACK NOT CONFIRMED {head}: the row could not be read back, so whether it counts is not known"
    who, known = resolver.identity_of(mine)
    if not known:
        return f"ACK NOT CONFIRMED {head}: its stamp could not be looked up (the identity service did not answer), so whether it counts is not known"
    if who is None:
        return f"ACK NOT CONFIRMED {head}: its stamp maps to no identity, so the engine will not count it"
    if who != identity:
        return f"ACK NOT CONFIRMED {head}: its stamp maps to {who}, not to you ({identity}), so the engine will not count it"
    return f"ACKED {head}, stamped by {identity}."


def ack(base: str, sha: str, nonce: str, deps: Deps | None = None) -> str:
    """The tool's answer for one call. Never raises."""
    try:
        return _ack(base, sha, nonce, deps or _default_deps())
    except Refused as why:
        _log.info("ci_owner_ack_refused", base=str(base)[:64], sha=str(sha)[:12])
        return f"ci_owner_ack refused: {why}"
    except Exception as exc:  # noqa: BLE001 -- the tool boundary: the answer says what failed
        _log.warning("ci_owner_ack_failed", base=str(base)[:64], sha=str(sha)[:12], error_type=type(exc).__name__)
        return f"ci_owner_ack failed: {type(exc).__name__}: {str(exc)[:300]}"


def ci_owner_ack(
    base: Annotated[str, Field(description="Board topic, from the notice.")],
    sha: Annotated[str, Field(description="Red tip, from the notice.")],
    nonce: Annotated[str, Field(description="Ack nonce, from the notice.")],
) -> str:
    """Ack the CI red you own, once, from the engine's owner notice, before you ack the mail. Writes one row or refuses."""
    return ack(base, sha, nonce)


def register_if_codex(server: Any) -> bool:
    """Register the tool on *server* when ``NX_MCP_HOST`` names Codex; True when it did."""
    from nexus.mcp import codex_profile  # noqa: PLC0415 -- deferred: the profile module is a sibling

    if not codex_profile.is_codex_host():
        return False
    server.tool(title="Ack Red", annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
                structured_output=False)(ci_owner_ack)
    return True
