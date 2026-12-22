# SPDX-License-Identifier: AGPL-3.0-or-later
"""``ci_owner_ack``: a Codex thread records, on the CI board, that it saw the red the engine named it the owner of (nexus-gpuil).

When a claimed push goes red the engine mails its owner one notice, and the owner's thread is woken to read it. Finishing that mail
(``tuple_ack``) does not touch the board, and the wake turn may call no tool but the mailbox tools, so nothing on the board said the owner
had seen the red. This tool is the one board write the wake turn may make: a wake ack, and nothing else (no push, no disclaim, no other
subspace, no other row kind).

What a wake ack means. Every ack this tool posts carries ``via=wake``; it takes no argument for that and the model cannot leave it out. An
engine that advertises ``ci_wake_ack_supported`` in ``GET /version`` counts it as seen, not taken: the original acknowledgement deadline
stands and the nudge to next up still fires, and only a hand ack (``nx ci ack``, no ``via``) holds the red for the stall window. On an
engine that does not advertise it, the tool writes nothing and answers ``engine predates wake acks``.

It trusts the board and not the mail. It never reads a mailbox: the notice's text is how the turn learns the base, the sha and the nonce, and
the tool checks all three against the engine's rows on ``board/ci/<base>--owner`` (``nexus.ci_reds.split``: the last red, not cleared). It
posts ``{kind: ack, sha, via: wake}`` with that nonce (plus ``-wake``) only when

* the red is open and its newest row is not an escalation, and names the caller's identity as ``owner``;
* ``sha`` is a tip of that red (the dim of any of its owner rows, as ``nx ci ack`` takes it);
* ``nonce`` is ``ack-<sha[:12]>-<base 36 of the newest row's episode_at in whole milliseconds>``, the ack line's nonce in ``OwnerNotice``.

The episode check is this tool's, not the engine's. The engine counts an ack whose kind is ack, whose sha is one of the red's tips and whose
sender session maps to the owner; it reads neither the nonce nor the episode (``OwnerDecision`` ``schedule``), so an ack of a stale episode
would count. The fail-safe escalation (``OwnerDecision.ownerAckAt``) counts only an ack on the current owner row's own tip, so an
ack on an older tip of the red may not hold that path off. The row is written under the checked nonce plus ``-wake``, so the notice's own nonce stays free for a hand ack (the same nonce with other dims is a conflict, whichever of the two comes second); the same wake nonce again is the same board row (the template's id is keys + nonce + ``from``), so a repeat call adds no row. After
the write the tool reads its row back and says whether the row's sender stamp maps to the owner, as ``ci_push_claim`` does for its claim.

Is the owner row one a client cannot have forged? The finding, from the engine's code and not a proof of anything. A row counts here only
when ``dims.from`` is ``engine`` and it has no sender-session stamp (``nexus.ci_reds._is_state``, the engine's own ``isState``). The
engine writes those rows through its repository (``OwnerStamper.post``). Every client write path refuses ``from=engine`` on a
``board/ci/<topic>`` subspace, whatever the credential's scope, a tenant token with no minted session included: ``TupleHandler.handleOut``
and the reply of ``handleAck`` call ``BoardCiGuard.reservedDimRefusal`` (403 ``reserved_dim``), and ``/out`` and ``/ack`` are the only
tuple routes that write a row. So a client holding only a tenant token cannot make a row this tool accepts as the engine's. What this
does not establish: the guard is the engine route's, so an engine older than the one that added it (nexus-igea9) does not refuse it; a
caller with access to the engine process or its database can write anything; and nothing in the row signs it, so the check is "the
engine's route would have refused this client", not a signature. A client can still write ``kind=owner``, ``clear`` and ``ack`` rows with
another ``from``; the tool ignores them.

Gaps that remain, and are not closed by anything here:

* The tool authenticates the red, not the notice. A call with the true base, sha and nonce gets its ack whatever prompted it: a peer's mail
  that carries the true values (mailbox ``from`` is free text) can lead a turn to make a true call. The ack is true; it is only a wake ack.
* The tool is callable in any Codex turn of the thread, not only a wake turn: nothing in a call says which kind of turn made it.
* The nonce is derived from rows anyone who can read the board can read, so anyone who can write the board can use it first. If the tool's
  row does not map to the owner it says so, and a retry changes nothing: ``nx ci ack`` is the route.
* Nothing verifies ``via``: the owner's session writes it. A woken turn that posts the ack itself with ``tuple_out`` and no ``via``
  makes a hand ack, which takes the full hold. The barrier against an injected turn doing that is ``mail-wake.md``'s tool list, not
  the engine. It adds no exposure: any turn of the owner could already hand-ack.
* The Codex tool specs together leave almost no room under the 60,000 byte plan (``codex_profile.PLAN_TOTAL_SPEC_BYTES``); the next
  Codex-only tool needs a larger tool's description trimmed first.

Refused, with a short reason and nothing written: no Codex thread, a delegated agent's thread, no bound identity, a base, sha or nonce
of the wrong shape, no open red, a red with no owner or already escalated, another owner, a sha that is no tip of the red, a nonce that is
not the red's current episode, and an engine without wake acks. Only registered under ``NX_MCP_HOST=codex`` (:func:`register_if_codex`).
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import structlog
from pydantic import Field

from nexus import ci_reds
from nexus.mcp.ci_push_claim import Deps as _PushDeps
from nexus.mcp.ci_push_claim import _T2Store, default_deps

_log = structlog.get_logger(__name__)

TOOL_NAME = "ci_owner_ack"
#: The dim every ack of this tool carries: a wake ack, which the engine counts as seen and not as taken.
VIA = "wake"
#: The wake ack is written under the notice's nonce plus this, so the notice's own nonce stays free for a hand ack (the same nonce with other
#: dims is a conflict, whichever of the two comes second).
NONCE_SUFFIX = "-wake"
#: Rows of the owner subspace one call reads, newest first (the push claim's own figure).
READ_ROWS = 300

_BASE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_NONCE = re.compile(r"ack-[0-9a-f]{1,12}-[0-9a-z]{1,13}")
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MILLISECOND = timedelta(milliseconds=1)


def engine_supports_wake_ack() -> bool:
    """Whether the engine advertises ``ci_wake_ack_supported`` in ``GET /version``, read as the other capability flags are
    (``mailbox_peek_supported``): true only for a literal true. A failed read raises, and the call answers ``failed``."""
    from nexus.db.http_vector_client import _get  # noqa: PLC0415 -- the one /version reader the capability flags use

    info = _get("/version", timeout=10)
    if not isinstance(info, dict):
        raise ValueError("/version did not answer an object")
    return info.get("ci_wake_ack_supported") is True


@dataclass
class Deps(_PushDeps):
    """The push claim's deps, and whether the engine counts a wake ack."""

    wake_ack_supported: Callable[[], bool] = field(default=engine_supports_wake_ack)


class _OwnerStore(_T2Store):
    """The push claim's store, its write logged under this tool's name."""

    op = TOOL_NAME


def _default_deps() -> Deps:
    base = default_deps()
    return Deps(thread=base.thread, identity=base.identity, is_child=base.is_child, held_by=base.held_by, store=_OwnerStore,
                resolver=base.resolver)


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


def _open_red(store: Any, owner_sub: str, base: str) -> ci_reds.Episode | None:
    """The red open on *owner_sub*, else None: the engine's rows only, the last red unless a clear row ended it (``ci_reds.split``)."""
    reds, _ = ci_reds.split(list(store.rd(owner_sub, {"topic": f"{base}--owner"}, n=READ_ROWS, order="desc")))
    return reds[-1] if reds and reds[-1].cleared is None else None


def _tips(red: ci_reds.Episode) -> set[str]:
    """Every tip an owner row of *red* names in its ``sha`` dim, as ``nx ci ack`` reads them."""
    tips = {str((row.dims or {}).get("sha") or "").lower() for _at, row, _body in red.rows}
    return {t for t in tips if _SHA.fullmatch(t)}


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
    red = _open_red(store, owner_sub, base)
    if red is None:
        raise Refused(f"there is no open red on {base}: nothing to acknowledge")
    body = red.rows[-1][2]
    owner = body.get("owner")
    if body.get("reason") == "escalated":
        raise Refused(f"the red on {base} was escalated: it is no longer waiting for an ack from you")
    if not isinstance(owner, str) or not owner:
        raise Refused(f"the red on {base} has no owner")
    if owner != identity:
        raise Refused(f"the red on {base} is owned by {owner}, not by you ({identity})")
    tips = _tips(red)
    if sha not in tips:
        raise Refused(f"{sha[:7]} is not a tip of the open red on {base} ({', '.join(t[:7] for t in sorted(tips))}): the red has moved on, or "
                      "the notice is old")
    if nonce != episode_nonce(sha, body.get("episode_at")):
        raise Refused(f"that nonce is not the ack nonce of the red's current episode on {base}: the red has been handed on or raised "
                      "again since that notice")
    if not deps.wake_ack_supported():
        raise Refused("engine predates wake acks")
    row_id = store.out(owner_sub, {"topic": topic}, {"kind": "ack", "sha": sha, "from": identity, "via": VIA}, None, nonce=nonce + NONCE_SUFFIX)
    return _report(store, deps.resolver(), owner_sub, base, sha, identity, str(row_id))


def _report(store: Any, resolver: ci_reds.AckResolver, owner_sub: str, base: str, sha: str, identity: str, row_id: str) -> str:
    """What the write did, from a second read: whether the row's sender stamp maps to the owner, which is what the engine counts. A
    read that fails after the write is still a write, so it answers ``ACK NOT CONFIRMED``, never ``failed``."""
    head = f"{sha[:12]} on {base}: row {row_id[:12]}"
    # The nonce is fixed by the red, so a second call writes the same row: a retry cannot change what this one says.
    by_hand = "A retry does not change it; the owner acks by hand with `nx ci ack`."

    def unconfirmed(reason: str, counts: bool = False) -> str:
        """``ACK NOT CONFIRMED``, then one short reason with no full stop in it (the turn's trace quotes it), then what to do."""
        return f"ACK NOT CONFIRMED {sha[:12]} on {base} (row {row_id[:12]}): {reason}. {'The engine will not count it. ' if counts else ''}{by_hand}"

    try:
        rows = store.rd(owner_sub, {"topic": f"{base}--owner"}, n=READ_ROWS, order="desc")
        mine = next((r for r in rows if str(getattr(r, "id", "")) == row_id), None)
        if mine is None:
            return unconfirmed("the row could not be read back")
        who, known = resolver.identity_of(mine)
    except Exception as exc:  # noqa: BLE001 -- the row is written: say so, and say the check failed
        _log.warning("ci_owner_ack_readback_failed", base=base[:64], error_type=type(exc).__name__)
        return unconfirmed(f"written, but reading it back failed ({type(exc).__name__})")
    if not known:
        return unconfirmed("its stamp could not be looked up")
    if who is None:
        return unconfirmed("its stamp maps to no identity", counts=True)
    if who != identity:
        return unconfirmed(f"its stamp maps to {who}, not to you", counts=True)
    return f"ACKED {head}, stamped by {identity}, via wake: the engine has it as seen, and a hand ack (`nx ci ack`) is what holds the red."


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
